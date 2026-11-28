"""Parallel Fe/EDTA batch planning; quantities in mL unless explicitly named.

No imports from the vendor program: importing it can initialise hardware.
All volumes in reports are commands or calibration predictions, never measurements.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path


def finite(value, name, minimum=0.0):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")
    number = float(value)
    if not math.isfinite(number) or number < minimum:
        raise ValueError(f"Invalid {name}: {value}")
    return number


def rinse_cycles(rinse):
    cycles = rinse.get('cycles', 1)
    if type(cycles) is not int or cycles < 1:
        raise ValueError('Rinse cycles must be a positive integer')
    return cycles


def aspiration_group_size(config, reagent):
    overrides = config.get('aspiration_group_sizes', {})
    if not isinstance(overrides, dict):
        raise ValueError('aspiration_group_sizes must be a reagent-to-size mapping')
    size = overrides.get(reagent, config.get('aspiration_group_size', 1))
    if type(size) is not int or size < 1:
        raise ValueError(f'Invalid aspiration group size for {reagent}')
    return size


def aspiration_batches(config, reagent, transfers):
    size = aspiration_group_size(config, reagent)
    limits = config.get('aspiration_group_limits_ml', {})
    if not isinstance(limits, dict):
        raise ValueError('aspiration_group_limits_ml must be a reagent-to-volume mapping')
    limit = None
    if reagent in limits:
        limit = Decimal(str(finite(limits[reagent], 'aspiration group volume limit', .01)))
    batch, volume = [], Decimal('0')
    for row, dose in transfers:
        amount = Decimal(format(dose['command_ml'], '.10g'))
        if limit is not None and amount > limit:
            raise ValueError(f'{reagent} single transfer exceeds its aspiration volume limit')
        if batch and (len(batch) == size or (limit is not None and volume + amount > limit)):
            yield batch
            batch, volume = [], Decimal('0')
        batch.append((row, dose))
        volume += amount
    if batch:
        yield batch


def quantize(value, step):
    return float((Decimal(str(value)) / Decimal(str(step))).quantize(
        Decimal('1'), rounding=ROUND_HALF_UP) * Decimal(str(step)))


def calibrated_dose(target, calibration):
    target = finite(target, 'target')
    if target == 0:
        return dict(target_ml=0., command_ml=0., predicted_ml=0., u_ml=0.)
    gain = finite(calibration['gain'], 'gain', 1e-12)
    offset = float(calibration['offset_ml'])
    if not math.isfinite(offset):
        raise ValueError('offset must be finite')
    step = finite(calibration['command_step_ml'], 'command_step_ml', 1e-12)
    command = quantize((target - offset) / gain, step)
    lo = finite(calibration['min_command_ml'], 'min_command_ml', step)
    hi = finite(calibration['max_command_ml'], 'max_command_ml', lo)
    if not lo <= command <= min(hi, 10.0):
        raise ValueError(f'Dose {target} outside calibrated transfer range')
    predicted = gain * command + offset
    if predicted <= 0:
        raise ValueError('Nonpositive calibration prediction')
    return dict(target_ml=target, command_ml=command, predicted_ml=predicted,
                u_ml=finite(calibration['u_ml'], 'u_ml'))


def tube_address(config, slot, *, allow_unmapped=False):
    """Resolve a left-to-right logical slot to the vendor CU/WA coordinate."""
    mapping = config.get('tube_positions')
    if mapping is None:
        return slot  # Legacy plans already contain device positions.
    address = mapping.get(str(slot))
    if address is None:
        if allow_unmapped:
            return f'UNMAPPED_TUBE_{slot}'
        raise ValueError(f'请填写从左到右第 {slot} 管的 tube_positions 设备坐标')
    number = finite(address, 'tube position')
    return int(number) if number.is_integer() else number


def iter_transfers(rows, config):
    """Use the same transfer order for exported plans and serial commands."""
    order = config.get('transfer_order', 'per_tube')
    if order == 'per_tube':
        for row in rows:
            for reagent, dose in row['transfers'].items():
                if dose['command_ml']:
                    yield row, reagent, dose
    elif order == 'per_reagent':
        for reagent in rows[0]['transfers']:
            for row in rows:
                dose = row['transfers'][reagent]
                if dose['command_ml']:
                    yield row, reagent, dose
    else:
        raise ValueError('transfer_order must be per_tube or per_reagent')


def plan_stages(config):
    """A stage plan may carry only one reagent; the other is dosed in another run."""
    stages = config.get('stages', ['sample', 'edta'])
    if (not isinstance(stages, list) or not stages
            or any(s not in ('sample', 'edta') for s in stages)
            or len(set(stages)) != len(stages)):
        raise ValueError('stages must list sample and/or edta without repetition')
    return stages


def make_plan(config, doses):
    slots = config['slots']
    if len(set(slots)) != len(slots) or not slots:
        raise ValueError('Reaction positions must be unique')
    if 'tube_positions' in config:
        if any(type(s) is not int for s in slots) or slots != list(range(1, len(slots) + 1)):
            raise ValueError('Logical slots must be numbered from 1 in left-to-right order')
        mapping = config['tube_positions']
        if not isinstance(mapping, dict) or set(mapping) != {str(s) for s in slots}:
            raise ValueError('tube_positions must contain every logical slot')
        addresses = [tube_address(config, s, allow_unmapped=True) for s in slots]
        if len(set(addresses)) != len(addresses):
            raise ValueError('Reaction tube device coordinates must be unique')
    elif any(isinstance(s, bool) or not isinstance(s, int) or not 0 <= s <= 8 for s in slots):
        raise ValueError('Legacy positions must be integers in 0..8; use tube_positions for a new rack')
    if len(doses) != len(slots):
        raise ValueError('One dose is required for each configured reaction position')
    volume_mode = config.get('volume_mode', 'constant_total')
    if volume_mode not in {'constant_total', 'no_diluent'}:
        raise ValueError('Unknown volume_mode')
    total = finite(config['total_ml'], 'total_ml', 1e-12) if volume_mode == 'constant_total' else None
    sample = finite(config['sample_ml'], 'sample_ml', 1e-12)
    cap = finite(config['working_capacity_ml'], 'working_capacity_ml', total or sample)
    concentration = finite(config['edta_mol_l'], 'edta_mol_l', 1e-12)
    stages = plan_stages(config)
    include_sample, include_edta = 'sample' in stages, 'edta' in stages
    if volume_mode == 'constant_total' and not (include_sample and include_edta):
        raise ValueError('constant_total requires both reagents in one stage')
    # Liquid already in the tube from an earlier stage still counts against capacity.
    prior = finite(config.get('prior_ml', 0.0), 'prior_ml')
    rows = []
    for slot, volume in zip(slots, doses):
        edta = calibrated_dose(volume, config['calibration']['edta'])
        sample_dose = calibrated_dose(sample, config['calibration']['sample'])
        transferred = dict(sample=sample_dose) if include_sample else {}
        if volume_mode == 'constant_total':
            diluent_target = total - edta['predicted_ml'] - sample_dose['predicted_ml']
            if diluent_target < -1e-9:
                raise ValueError('Sample + EDTA exceeds total volume')
            transferred['diluent'] = calibrated_dose(max(0., diluent_target), config['calibration']['diluent'])
        if include_edta:
            transferred['edta'] = edta
        expected = prior + sum(v['predicted_ml'] for v in transferred.values())
        if expected + sum(v['u_ml'] for v in transferred.values()) > cap + 1e-9:
            raise ValueError('Volume plus configured allowance exceeds working capacity')
        if total is not None and abs(expected - total) > finite(config['total_tolerance_ml'], 'total_tolerance_ml') + 1e-9:
            raise ValueError('Quantisation prevents a sufficiently constant final volume')
        rows.append(dict(slot=slot, transfers=transferred, predicted_total_ml=expected,
                         edta_umol=concentration * edta['predicted_ml'] * 1000 if include_edta else 0.0))
    ordered = sorted(r['transfers']['edta']['predicted_ml'] for r in rows) if include_edta else []
    if include_edta and config.get('require_distinct_doses', True) and len(set(ordered)) < 2:
        raise ValueError('No distinct EDTA doses remain after quantisation')
    moves = []
    for row, reagent, dose in iter_transfers(rows, config):
        xyz = config['sources'][reagent]
        if (len(xyz) != 3 or any(isinstance(v, bool) or not isinstance(v, int) for v in xyz)
                or not 0 <= xyz[0] <= 6 or not 0 <= xyz[1] <= 8 or not 1 <= xyz[2] <= 5
                or xyz[:2] == [0, 0]):
            raise ValueError('Invalid reagent coordinates (00 is reserved)')
        column = config.get('source_column_y')
        if column is not None and xyz[1] != column:
            raise ValueError('All reagents must use the configured sample-rack column')
        address = tube_address(config, row['slot'], allow_unmapped=True)
        action = config.get('transfer_actions', {}).get(reagent, '添加')
        if action not in {'添加', '滴加'}:
            raise ValueError('Transfer action must be 添加 or 滴加')
        moves.append([action, *xyz, dose['command_ml'], address, 0])
    size = config.get('aspiration_group_size', 1)
    if isinstance(size, bool) or not isinstance(size, int) or size < 1:
        raise ValueError('aspiration_group_size must be a positive integer')
    groups = {}
    if any(aspiration_group_size(config, reagent) > 1 for reagent in rows[0]['transfers']):
        for reagent in rows[0]['transfers']:
            selected = [(r, r['transfers'][reagent]) for r in rows if r['transfers'][reagent]['command_ml']]
            sequence = []
            for chunk in aspiration_batches(config, reagent, selected):
                dispense = [dose['command_ml'] for _, dose in chunk]
                sequence.append(dict(slots=[r['slot'] for r, _ in chunk],
                                     aspirate_ml=float(round(sum(dispense), 10)),
                                     dispense_ml=dispense))
            groups[reagent] = sequence
        peak = max(g['aspirate_ml'] for seq in groups.values() for g in seq)
        capacity = config.get('syringe_capacity_ml')
        if capacity is None:
            if peak > 4.6 + 1e-9:
                raise ValueError('单次吸液量超过假定容量 4.6 mL，请先确认并填写 syringe_capacity_ml')
        elif finite(capacity, 'syringe_capacity_ml', 1e-12) + 1e-9 < peak:
            raise ValueError('单次吸液量超过 syringe_capacity_ml')
    rinse = config.get('rinse_after_sample')
    if rinse is not None:
        rinse_cycles(rinse)
        if config.get('transfer_order', 'per_reagent') != 'per_reagent':
            raise ValueError('洗针步骤只支持 per_reagent 顺序')
        method = rinse.get('method', 'syringe')
        if method not in {'syringe', 'peristaltic'}:
            raise ValueError('Unknown needle rinse method')
        if method == 'syringe':
            rxyz = rinse.get('source')
            if (not isinstance(rxyz, list) or len(rxyz) != 3
                    or any(isinstance(v, bool) or not isinstance(v, int) for v in rxyz)
                    or not 0 <= rxyz[0] <= 6 or not 0 <= rxyz[1] <= 8 or not 1 <= rxyz[2] <= 5
                    or rxyz[:2] == [0, 0]):
                raise ValueError('Invalid rinse source coordinates')
            finite(rinse.get('volume_ml'), 'rinse volume_ml', 1e-12)
        waste = rinse.get('waste_address')
        if isinstance(waste, bool) or not isinstance(waste, int) or waste < 1:
            raise ValueError('rinse waste_address must be a positive integer')
    checkpoint = config.get('checkpoint')
    if checkpoint is not None:
        manual = config.get('manual_checkpoint')
        if checkpoint != 'indicator' or not isinstance(manual, dict):
            raise ValueError('checkpoint requires the indicator manual-step definition')
        if not isinstance(manual.get('instruction'), str) or not manual['instruction'].strip():
            raise ValueError('manual_checkpoint.instruction is required')
        if not isinstance(manual.get('confirmation_phrase'), str) or not manual['confirmation_phrase'].strip():
            raise ValueError('manual_checkpoint.confirmation_phrase is required')
        if manual.get('acid_added') is not False:
            raise ValueError('The indicator checkpoint must not add acid')
    payload = dict(schema_version=1, purpose='visual-transition bracketing, not a certified equivalence point',
                   example_only=bool(config.get('example_only', True)), config=config,
                   stages=stages, prior_ml=prior,
                   rows=rows, vendor_move_list=moves)

    if 'tube_positions' in config:
        payload['device_mapping_complete'] = all(v is not None for v in config['tube_positions'].values())
        if not payload['device_mapping_complete']:
            payload['vendor_move_list'] = None
    if (config.get('clear_before_transfer', True) is False or groups
            or config.get('rinse_after_sample') is not None or checkpoint is not None
            or len(stages) == 1):
        # High-level vendor moves cannot encode this liquid-handling sequence,
        # the stop-and-wait checkpoint, or a stage split across two runs.
        payload['vendor_move_list'] = None
        payload['execution_entrypoint'] = 'batch.py'
    if checkpoint is not None:
        payload['checkpoint'] = checkpoint
        payload['manual_checkpoint'] = dict(config['manual_checkpoint'])
    if groups:
        payload['aspiration_groups'] = groups
        payload['liquid_handling'] = dict(
            reagent_aspirations=sum(len(v) for v in groups.values()),
            tube_dispenses=sum(bool(r['transfers'][reagent]['command_ml'])
                               for reagent in rows[0]['transfers'] for r in rows),
            needle_washes=rinse_cycles(rinse) if rinse is not None else 0)
    if rinse is not None:
        payload['rinse_after_sample'] = rinse
    payload['plan_id'] = plan_digest(payload)
    return payload


def plan_digest(plan):
    payload = {k: v for k, v in plan.items() if k != 'plan_id'}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()


def validate_plan(plan):
    if plan_digest(plan) != plan['plan_id']:
        raise ValueError('Plan changed; regenerate it before executing')
    rebuilt = make_plan(plan['config'],
                        [r['transfers'].get('edta', {}).get('target_ml', 0.0) for r in plan['rows']])
    if rebuilt != plan:
        raise ValueError('Plan contents do not match configuration')


def suggest_label(probabilities, min_samples=20, threshold=.70, fraction=.8):
    """Input must cover a separately timed, post-mixing observation window.

    Class order: before, near_end, after. Probability is NOT chemical accuracy.
    """
    if len(probabilities) < min_samples:
        return 'uncertain'
    for p in probabilities:
        if len(p) != 3 or any(not math.isfinite(x) or not 0 <= x <= 1 for x in p) or abs(sum(p) - 1) > .001:
            raise ValueError('Invalid probability vector')
    for i, label in [(0, 'before'), (2, 'after')]:
        mean = sum(p[i] for p in probabilities) / len(probabilities)
        support = sum(p[i] >= threshold for p in probabilities) / len(probabilities)
        if mean >= threshold and support >= fraction:
            return label
    return 'uncertain'  # near_end is not assumed to be below the chemical endpoint


def assess(plan, observations):
    validate_plan(plan)
    def review(reason):
        return dict(status='review', reason=reason, next_doses_ml=[])
    by_slot = {}
    for ob in observations:
        if ob.get('plan_id') != plan['plan_id']:
            return review('Observation belongs to a different plan')
        slot = int(ob['slot'])
        if slot in by_slot:
            return review('Duplicate observation for a reaction position')
        by_slot[slot] = ob
    if set(by_slot) != {r['slot'] for r in plan['rows']}:
        return review('Missing or unexpected reaction positions')
    samples = []
    for row in plan['rows']:
        ob = by_slot[row['slot']]
        label = ob.get('reviewed_label', '').strip()
        if label not in {'before', 'after', 'uncertain'} or not ob.get('reviewer', '').strip():
            return review('Human review is required for this assisted workflow')
        if label == 'uncertain':
            return review('Re-observe uncertain tubes before narrowing the interval')
        samples.append((row['transfers']['edta']['predicted_ml'], label))
    lower = [v for v, label in samples if label == 'before']
    upper = [v for v, label in samples if label == 'after']
    if not lower or not upper:
        return review('No two-sided bracket; expand the range after reviewing chemistry and capacity')
    lo, hi = max(lower), min(upper)
    if lo >= hi:
        return review('Nonmonotonic or conflicting results; check mixing, imaging, dosing and sample identity')
    config = plan['config']
    cal = config['calibration']['edta']
    width = hi - lo
    # This stopping allowance is a design guard, NOT a confidence interval.
    floor = max(finite(config['target_width_ml'], 'target_width_ml', 1e-12),
                2 * finite(cal['u_ml'], 'u_ml'),
                finite(cal['command_step_ml'], 'command_step_ml', 1e-12) * cal['gain'])
    n = len(plan['rows'])
    candidates = [lo + (hi - lo) * i / (n - 1) for i in range(n)]
    next_pred = [calibrated_dose(v, cal)['predicted_ml'] for v in candidates]
    current_pred = sorted(v for v, _ in samples)
    stopped = width <= floor + 1e-9 or len(set(next_pred)) != n or next_pred == current_pred
    return dict(status='resolution_limit' if stopped else 'refine',
                lower_ml=lo, upper_ml=hi, width_ml=width,
                midpoint_ml=(lo + hi) / 2, stopping_allowance_ml=floor,
                interpretation='reviewed visual transition interval; not a statistical confidence interval',
                next_doses_ml=[] if stopped else candidates)


def save_new(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)


def observation_template(plan, path):
    with Path(path).open('x', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=['plan_id', 'slot', 'model_suggestion', 'reviewed_label', 'reviewer', 'notes'])
        writer.writeheader()
        writer.writerows(dict(plan_id=plan['plan_id'], slot=r['slot']) for r in plan['rows'])


def main():
    parser = argparse.ArgumentParser(description='Gradient titration planning and reviewed refinement')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('plan')
    p.add_argument('config'); p.add_argument('--doses', nargs='+', type=float, required=True)
    p.add_argument('--out', required=True)
    p = sub.add_parser('assess')
    p.add_argument('plan'); p.add_argument('observations'); p.add_argument('--out', required=True)
    p.add_argument('--next-plan', help='Write the next round only if the reviewed interval can be refined')
    args = parser.parse_args()
    if args.command == 'plan':
        config = json.loads(Path(args.config).read_text(encoding='utf-8-sig'))
        plan = make_plan(config, args.doses)
        save_new(args.out, plan)
        observation_template(plan, str(args.out) + '.review.csv')
        print(json.dumps({'plan_id': plan['plan_id'], 'tubes': len(plan['rows']),
                          'example_only': plan['example_only']}, ensure_ascii=False))
    else:
        plan = json.loads(Path(args.plan).read_text(encoding='utf-8'))
        with Path(args.observations).open(encoding='utf-8-sig', newline='') as f:
            result = assess(plan, list(csv.DictReader(f)))
        save_new(args.out, result)
        if args.next_plan and result['status'] == 'refine':
            next_plan = make_plan(plan['config'], result['next_doses_ml'])
            save_new(args.next_plan, next_plan)
            observation_template(next_plan, args.next_plan + '.review.csv')
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
