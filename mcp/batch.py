"""Ten-tube preparation split by a mandatory human checkpoint.

Stage "fe"   : grouped aspiration of the sample, 10 tube dispenses, one needle rinse,
               then the arm is homed and the device is stopped. The process exits.
               Nothing runs between the two stages, so no aspiration or dispense
               command can be issued while the operator adds the indicator.
Stage "edta" : refuses to start unless a confirmation record exists for this batch
               and this exact EDTA plan. There is no timeout and no resume-on-restart.

The confirmation is deliberately a separate, explicit command; a restart can never
satisfy it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path

from controller import run
from gradient import make_plan, save_new

ROOT = Path(__file__).resolve().parent

# Workflow constants, not chemistry: which reagent each stage carries.
STAGE_SPECS = {
    'fe': dict(stages=['sample'], checkpoint='indicator', rinse=True, prior_ml=0.0),
    'edta': dict(stages=['edta'], checkpoint=None, rinse=False, prior_ml=None),
}


def normalize_phrase(text):
    """Compare the confirmation phrase while ignoring spacing, brackets and comma width."""
    text = text or ''
    for char in '「」“”"\'`':
        text = text.replace(char, '')
    text = re.sub(r'[\s\u3000]+', '', text)
    return text.replace(',', '，').upper()


def state_root(mode):
    return ROOT / ('handoff_mock' if mode == 'mock' else 'handoff')


def load_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    tmp.replace(path)


def file_sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_stage_config(base, stage):
    config = json.loads(json.dumps(base))
    spec = STAGE_SPECS[stage]
    config['stages'] = list(spec['stages'])
    config['checkpoint'] = spec['checkpoint']
    config['rinse_after_sample'] = base['rinse_after_sample'] if spec['rinse'] else None
    # The EDTA stage starts from tubes that already hold the sample volume.
    config['prior_ml'] = base['sample_ml'] if stage == 'edta' else 0.0
    return config


def journal_for(out_dir, mode, plan_id):
    return Path(out_dir) / f'{"mock" if mode == "mock" else "hardware"}-{plan_id}.jsonl'


def audit_journal(path, *, sample_expected, edta_expected, need_checkpoint, need_rinse, need_mix):
    events = [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]
    transfers = [e['transfer_finished'] for e in events if 'transfer_finished' in e]
    checks = dict(
        sample_transfers=sum(1 for t in transfers if t['reagent'] == 'sample'),
        edta_transfers=sum(1 for t in transfers if t['reagent'] == 'edta'),
        checkpoint=any(e['event'] == 'checkpoint_reached' for e in events),
        rinse=any('needle_rinse_finished' in e for e in events),
        mix_cycles=sum(1 for e in events if e.get('command') == 'TC|huangdang'),
        completed=any(e['event'] == 'completed' for e in events),
        aborted=any(e['event'] in {'aborted_unknown_state',
                                   'emergency_stop_sent_without_completion_ack'} for e in events),
        repeat_warnings=[e for e in events if e['event'] == 'repeat_guard_overridden'],
    )
    problems = []
    if checks['aborted']:
        problems.append('日志中存在中止或异常停机事件')
    if not checks['completed']:
        problems.append('日志中没有正常完成记录')
    if checks['sample_transfers'] != sample_expected:
        problems.append(f'样本排液 {checks["sample_transfers"]} 次，应为 {sample_expected} 次')
    if checks['edta_transfers'] != edta_expected:
        problems.append(f'EDTA 排液 {checks["edta_transfers"]} 次，应为 {edta_expected} 次')
    if checks['checkpoint'] != need_checkpoint:
        problems.append('暂停标记与阶段不符')
    if checks['rinse'] != need_rinse:
        problems.append('洗针记录与阶段不符')
    if need_mix and checks['mix_cycles'] < 1:
        problems.append('缺少振荡混匀指令')
    if not need_mix and checks['mix_cycles']:
        problems.append('暂停阶段不应有振荡指令')
    return dict(ok=not problems, problems=problems, checks=checks)


def no_command_sent(journal):
    """True when the run failed before a single command reached the device."""
    path = Path(journal)
    if not path.exists():
        return True
    for line in path.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        if json.loads(line).get('event') in {'command_sent', 'mock_command'}:
            return False
    return True


def refuse(message, code=2):
    print(json.dumps(dict(status='refused', reason=message), ensure_ascii=False, indent=2))
    sys.exit(code)


def print_prompt(state, phrase, mode):
    manual = state['manual_checkpoint']
    print(json.dumps(dict(
        status='paused_for_operator',
        batch_id=state['batch_id'],
        stage_done='Fe 待测液 10×1.00 mL + 洗针 + 归位停机',
        device='归位停机，串口已释放，无任何指令在队列中',
        manual_step=manual['instruction'],
        acid_added=False,
        next_stage='EDTA 10 管（0.6→1.5 mL，同一分组，不重复 Fe、不重复洗针）',
        how_to_continue=(f'只有在操作者明确回复「{phrase}」后，才可运行: '
                         f'batch.py --confirm-indicator "{phrase}" --batch {state["batch_id"]} --mode {mode}，'
                         f'随后 batch.py --stage edta --batch {state["batch_id"]} --mode {mode}'),
        auto_resume=False,
    ), ensure_ascii=False, indent=2))


def do_confirm(args, base_config):
    if args.mode == 'preview':
        refuse('确认必须显式指定 --mode hardware 或 --mode mock')
    if not args.batch:
        refuse('确认需要 --batch 批次号')
    sdir = state_root(args.mode) / args.batch
    state_path, confirm_path = sdir / 'state.json', sdir / 'confirm.json'
    if not state_path.exists():
        refuse(f'批次 {args.batch} 不存在')
    state = load_json(state_path)
    phrase = base_config['manual_checkpoint']['confirmation_phrase']
    if state['stage'] == 'complete':
        refuse('该批次已完成，无需再确认')
    if state['stage'] != 'fe_complete_awaiting_indicator':
        refuse(f'当前阶段为 {state["stage"]}，不接受指示剂确认')
    if confirm_path.exists():
        refuse('该批次已存在确认记录，拒绝重复确认')
    audit = audit_journal(state['fe_journal'], sample_expected=len(base_config['slots']),
                          edta_expected=0, need_checkpoint=True, need_rinse=True, need_mix=False)
    if not audit['ok']:
        refuse('Fe 阶段日志未通过核对，不能接受确认: ' + '；'.join(audit['problems']))
    if normalize_phrase(args.confirm_indicator) != normalize_phrase(phrase):
        refuse(f'确认语句不匹配。需要逐字回复「{phrase}」')
    config = build_stage_config(base_config, 'edta')
    plan = make_plan(config, config['edta_doses_ml'])
    record = dict(batch_id=state['batch_id'], phrase=phrase,
                  phrase_sha256=hashlib.sha256(normalize_phrase(phrase).encode()).hexdigest(),
                  confirmed_at=datetime.now().isoformat(timespec='seconds'),
                  confirmation_source='operator message, recorded manually',
                  fe_journal=state['fe_journal'], fe_journal_sha256=file_sha256(state['fe_journal']),
                  plan_id_edta=plan['plan_id'], mode=args.mode)
    save_json(confirm_path, record)
    state.update(stage='edta_authorized', confirmed_at=record['confirmed_at'],
                 plan_id_edta=plan['plan_id'], manual_checkpoint=base_config['manual_checkpoint'])
    save_json(state_path, state)
    print(json.dumps(dict(status='confirmed', batch_id=state['batch_id'],
                          recorded_phrase=phrase, plan_id_edta=plan['plan_id'],
                          next=f'batch.py --stage edta --batch {state["batch_id"]} --mode {args.mode}'),
                     ensure_ascii=False, indent=2))


def do_stage_fe(args, base_config):
    config = build_stage_config(base_config, 'fe')
    plan = make_plan(config, config['edta_doses_ml'])
    if args.mode == 'preview':
        result = run(plan, 'preview', ROOT / 'batch_runs' / 'preview', args.port)
        print(json.dumps(dict(mode='preview', plan_id=plan['plan_id'],
                              stages=plan['stages'], checkpoint=plan.get('checkpoint'),
                              aspiration_groups=plan['aspiration_groups'],
                              liquid_handling=plan['liquid_handling'],
                              commands=[s for s in result['commands']]), ensure_ascii=False, indent=2))
        return
    sdir = state_root(args.mode) / (args.batch or (datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:4]))
    state_path = sdir / 'state.json'
    if state_path.exists():
        state = load_json(state_path)
        if state['stage'] != 'created':
            refuse(f'批次 {state["batch_id"]} 的 Fe 阶段已执行（阶段 {state["stage"]}），拒绝重复加 Fe')
    else:
        state = dict(batch_id=sdir.name, created_at=datetime.now().isoformat(timespec='seconds'),
                     stage='created', mode=args.mode,
                     manual_checkpoint=base_config['manual_checkpoint'], confirmation=None)
        save_json(state_path, state)
    out = ROOT / 'batch_runs' / uuid.uuid4().hex
    save_new(out / 'plan.json', plan)
    save_json(state_path, dict(state, stage='fe_running', plan_id_fe=plan['plan_id'], fe_run=str(out)))
    journal = journal_for(out, args.mode, plan['plan_id'])
    try:
        result = run(plan, args.mode, out, args.port)
    except BaseException as exc:
        if no_command_sent(journal):
            save_json(state_path, dict(state, stage='created'))
            refuse(f'预检未通过，设备未收到任何指令，批次已回到未执行状态：{exc}')
        raise
    save_new(out / 'result.json', result)
    audit = audit_journal(journal,
                          sample_expected=len(config['slots']), edta_expected=0,
                          need_checkpoint=True, need_rinse=True, need_mix=False)
    state = load_json(state_path)
    if not audit['ok']:
        save_json(state_path, dict(state, stage='fe_incomplete', audit=audit))
        print(json.dumps(dict(status='fe_incomplete', batch_id=state['batch_id'],
                              audit=audit, run=str(out)), ensure_ascii=False, indent=2))
        sys.exit(3)
    state.update(stage='fe_complete_awaiting_indicator', fe_journal=str(journal_for(out, args.mode, plan['plan_id'])),
                 fe_completed_at=datetime.now().isoformat(timespec='seconds'), audit=audit)
    save_json(state_path, state)
    print_prompt(state, base_config['manual_checkpoint']['confirmation_phrase'], args.mode)


def do_stage_edta(args, base_config):
    if not args.batch:
        refuse('EDTA 阶段需要 --batch 批次号（Fe 阶段结束时给出）')
    config = build_stage_config(base_config, 'edta')
    plan = make_plan(config, config['edta_doses_ml'])
    sdir = state_root(args.mode) / args.batch
    state_path, confirm_path = sdir / 'state.json', sdir / 'confirm.json'
    if not state_path.exists():
        refuse(f'批次 {args.batch} 不存在')
    state = load_json(state_path)
    if state['stage'] == 'complete':
        refuse('该批次 EDTA 阶段已完成，拒绝重复加 EDTA')
    interrupted = state['stage'] in {'edta_running', 'edta_incomplete'}
    if interrupted and not args.allow_repeat:
        refuse('该批次的 EDTA 阶段已启动过且未正常结束；请先核查日志，确认管内未加 EDTA 后再用 --allow-repeat')
    if state['stage'] != 'edta_authorized' and not (interrupted and args.allow_repeat):
        refuse(f'未收到指示剂确认（当前阶段 {state["stage"]}）。等待期间不允许继续，也不支持超时或重启自动续跑')
    if not confirm_path.exists():
        refuse('缺少确认记录，拒绝进入 EDTA 阶段')
    confirm = load_json(confirm_path)
    if confirm.get('plan_id_edta') != plan['plan_id']:
        refuse('确认记录对应的 EDTA 计划与本轮计划不一致，请重新确认')
    if confirm.get('phrase_sha256') != hashlib.sha256(
            normalize_phrase(base_config['manual_checkpoint']['confirmation_phrase']).encode()).hexdigest():
        refuse('确认记录内容无效')
    if args.mode == 'preview':
        result = run(plan, 'preview', ROOT / 'batch_runs' / 'preview', args.port)
        print(json.dumps(dict(mode='preview', plan_id=plan['plan_id'], stages=plan['stages'],
                              aspiration_groups=plan['aspiration_groups'],
                              liquid_handling=plan['liquid_handling'], commands=result['commands']),
                         ensure_ascii=False, indent=2))
        return
    out = ROOT / 'batch_runs' / uuid.uuid4().hex
    save_new(out / 'plan.json', plan)
    state.update(stage='edta_running', plan_id_edta=plan['plan_id'], edta_run=str(out),
                 edta_started_at=datetime.now().isoformat(timespec='seconds'))
    if args.allow_repeat:
        state['repeat_guard_overridden'] = datetime.now().isoformat(timespec='seconds')
    save_json(state_path, state)
    journal = journal_for(out, args.mode, plan['plan_id'])
    try:
        result = run(plan, args.mode, out, args.port)
    except BaseException as exc:
        if no_command_sent(journal):
            previous = 'edta_authorized' if state.get('edta_started_at') else state['stage']
            save_json(state_path, dict(state, stage=previous))
            refuse(f'预检未通过，设备未收到任何指令，阶段已回退为 {previous}：{exc}')
        raise
    save_new(out / 'result.json', result)
    audit = audit_journal(journal,
                          sample_expected=0, edta_expected=len(config['slots']),
                          need_checkpoint=False, need_rinse=False, need_mix=True)
    state = load_json(state_path)
    if not audit['ok']:
        save_json(state_path, dict(state, stage='edta_incomplete', audit=audit))
        print(json.dumps(dict(status='edta_incomplete', batch_id=state['batch_id'],
                              audit=audit, run=str(out)), ensure_ascii=False, indent=2))
        sys.exit(3)
    state.update(stage='complete', edta_completed_at=datetime.now().isoformat(timespec='seconds'), audit=audit)
    save_json(state_path, state)
    print(json.dumps(dict(status='complete', batch_id=state['batch_id'], run=str(out),
                          audit=audit, tubes=[dict(slot=r['slot'],
                              edta_ml=r['transfers']['edta']['target_ml'],
                              total_ml=r['predicted_total_ml']) for r in plan['rows']]),
                     ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description='10管配液：Fe 阶段 → 人工加指示剂暂停 → EDTA 阶段')
    parser.add_argument('--config', type=Path, default=ROOT / 'config.ten_tubes.json')
    parser.add_argument('--stage', choices=['fe', 'edta'], default='fe')
    parser.add_argument('--batch', help='批次号；Fe 阶段可省略（自动新建），EDTA 阶段必填')
    parser.add_argument('--confirm-indicator', metavar='PHRASE',
                        help='记录操作者对指示剂环节的确认；必须是配置中的原句')
    parser.add_argument('--mode', choices=['preview', 'mock', 'hardware'], default='preview')
    parser.add_argument('--port', help='实体运行时使用的COM端口')
    parser.add_argument('--allow-repeat', action='store_true',
                        help='仅在确认管内未加过 EDTA 时使用，用于解除重复加液封锁')
    args = parser.parse_args()
    base_config = json.loads(args.config.read_text(encoding='utf-8-sig'))
    if args.confirm_indicator is not None:
        do_confirm(args, base_config)
    elif args.stage == 'fe':
        do_stage_fe(args, base_config)
    else:
        do_stage_edta(args, base_config)


if __name__ == '__main__':
    main()
