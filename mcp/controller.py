"""Explicit serial controller based on the supplied LLM_2.py command protocol.

Hardware semantics still require a water-only commissioning run on the actual device.
No camera, pump or heater capability is inferred from a command being acknowledged.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
from datetime import datetime, timezone
from decimal import Decimal
from itertools import groupby
from pathlib import Path

from gradient import finite, validate_plan, tube_address, iter_transfers, rinse_cycles, aspiration_group_size, aspiration_batches
from runtime_support import enable_local_dependencies


class Journal:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.file = Path(path).open('x', encoding='utf-8')

    def event(self, name, **details):
        self.file.write(json.dumps(dict(time=datetime.now(timezone.utc).isoformat(),
                                       event=name, **details), ensure_ascii=False) + '\n')
        self.file.flush()
        os.fsync(self.file.fileno())

    def close(self):
        self.file.close()


class Protocol:
    def __init__(self, serial_port, journal, timeout=60):
        self.port, self.journal, self.timeout = serial_port, journal, timeout
        self.buffer = b''

    def send(self, command, *, reply='END'):
        if not isinstance(command, str) or '\n' in command or '\r' in command:
            raise ValueError('One serial command per call')
        self.journal.event('command_intent', command=command, expected_reply=reply)
        # Never retry: loss of acknowledgement does not prove loss of the action.
        count = self.port.write((command + '\n').encode('ascii'))
        if count != len(command) + 1:
            raise IOError('Partial serial write; device state is unknown')
        self.journal.event('command_sent', command=command)
        if reply is None:
            self.journal.event('sent_without_completion_ack', command=command)
            return ''
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            terminal = re.search(rb'\bEND\b', self.buffer)
            if terminal:
                response = self.buffer[:terminal.end()].decode('utf-8', errors='replace')
                self.buffer = self.buffer[terminal.end():]
                self.journal.event('reply_received', command=command, response=response)
                opcode = command.split('|', 1)[0]
                if not re.search(rf'(?m)^\s*{re.escape(opcode)}\s*$', response):
                    raise IOError(f'Reply does not match {opcode}: {response[-1000:]}')
                # This firmware returns its identity plus an unknown-command message
                # for GRIP. Consume the entire frame before issuing ENABLE.
                identity = command == 'GRIP' and 'Mlabs' in response
                stopped = re.search(r'STOPING|STOPPING', response, re.I)
                if stopped:
                    raise IOError(f'Device is stopping during {command}: {response[-1000:]}')
                failed = re.search(r'\b(?:ERROR|ERR|FAIL|FAILED)\b|未知指令|知指令|不支持|unknown\s+command', response, re.I)
                if failed and not identity:
                    raise IOError(f'Device reported failure for {command}: {response[-1000:]}')
                if reply == 'Mlabs' and not identity:
                    raise IOError(f'Unexpected device identity: {response[-1000:]}')
                if identity and failed:
                    self.journal.event('identity_firmware_warning', response=response)
                return response
            if re.search(rb'STOPING|STOPPING', self.buffer, re.I):
                response = self.buffer.decode('utf-8', errors='replace')
                self.journal.event('reply_incomplete', command=command, response=response,
                                   raw_hex=self.buffer.hex(), reason='stopping_state')
                raise IOError(f'Device is stopping during {command}: {response[-1000:]}')
            try:
                self.buffer += self.port.read(max(1, self.port.in_waiting))
            except OSError as error:
                self.journal.event('reply_incomplete', command=command,
                                   response=self.buffer.decode('utf-8', errors='replace'),
                                   raw_hex=self.buffer.hex(), reason='transport_error', error=str(error))
                raise
            if len(self.buffer) > 65536:
                raise IOError('Oversized device response')
        response = self.buffer.decode('utf-8', errors='replace')
        self.journal.event('reply_incomplete', command=command, response=response,
                           raw_hex=self.buffer.hex(), reason='timeout', timeout_seconds=self.timeout)
        raise TimeoutError(f'No {reply} reply to {command}; no automatic retry; partial response={response[-1000:]!r}')


class MockProtocol:
    def __init__(self, journal):
        self.journal = journal

    def send(self, command, *, reply='END'):
        self.journal.event('mock_command', command=command, expected_reply=reply)
        return 'Mlabs MOCK END'


def format_ml(value):
    """Send 3 rather than 3.0: only integer and fractional forms seen on the device."""
    text = format(value, 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def peristaltic_rinse_commands(location, depth):
    """Position the needle, perform the vendor water cycle and retract it."""
    commands = [location]
    if depth:
        commands.append(f'Z|{depth}')
    commands.append('WATER|1')
    if depth:
        commands.append(f'Z|-{depth}')
    return [dict(command=command, reply='END') for command in commands]


def syringe_rinse_commands(rinse):
    x, y, z = rinse['source']
    if (any(type(v) is not int for v in (x, y, z)) or not 0 <= x <= 6
            or not 0 <= y <= 8 or not 1 <= z <= 5 or (x, y) == (0, 0)):
        raise ValueError('Invalid rinse water source position')
    waste, depth = rinse['waste_address'], rinse['waste_z']
    if type(waste) is not int or waste < 1 or type(depth) is not int or not 0 <= depth <= 5:
        raise ValueError('Invalid rinse waste position or depth')
    volume = finite(rinse['volume_ml'], 'rinse volume', .01)
    if volume > 10:
        raise ValueError('Invalid rinse volume')
    cycle = [dict(command=f'VIAL|{x},{y}', reply='END'),
             dict(command=f'Z|{z}', reply='END'),
             dict(command=f'TC|{volume:g}', reply='END', expected_syringe_ml=volume),
             dict(command=f'Z|-{z}', reply='END'),
             dict(command=f'WA|{waste}', reply='END')]
    if depth:
        cycle.append(dict(command=f'Z|{depth}', reply='END'))
    cycle.append(dict(command=f'TC|-{volume:g}', reply='END', expected_syringe_ml=0))
    if depth:
        cycle.append(dict(command=f'Z|-{depth}', reply='END'))
    return cycle * rinse_cycles(rinse)


def compile_commands(plan, *, allow_unmapped=False):
    """Produce a reviewable command stream; no IO happens here."""
    validate_plan(plan)
    config = plan['config']
    cycles = config['mix_cycles']
    if isinstance(cycles, bool) or not isinstance(cycles, int) or not 1 <= cycles <= 20:
        raise ValueError('mix_cycles must be an integer in 1..20')
    settle = finite(config['settle_seconds'], 'settle_seconds')
    if settle > 3600:
        raise ValueError('settle_seconds exceeds supported range')
    rinse = config.get('rinse_after_sample')
    if rinse is not None:
        if config.get('transfer_order') != 'per_reagent':
            raise ValueError('rinse_after_sample requires per_reagent transfer order')
        rinse_method = rinse.get('method', 'syringe')
        if rinse_method not in {'syringe', 'peristaltic'}:
            raise ValueError('Unknown needle rinse method')
        waste = rinse['waste_address']
        waste_z = rinse['waste_z']
        if (type(waste) is not int or waste < 0 or type(waste_z) is not int
                or not 0 <= waste_z <= 5):
            raise ValueError('Invalid rinse waste position or depth')
        if rinse_method == 'syringe':
            if any(rinse['source'][:2] == list(source[:2]) for source in config['sources'].values()):
                raise ValueError('Rinse water requires a separate valid source position')
    commands = []
    def add(command, reply='END', **details):
        commands.append(dict(command=command, reply=reply, **details))
    def move(location, z, quantity, **details):
        add(location)
        if z:
            add(f'Z|{z}')
        add(f'TC|{quantity}', **details)
        if z:
            add(f'Z|-{z}')
    add('GRIP', 'Mlabs')
    add('ENABLE'); add('RE'); add('PZ')
    remaining = {row['slot']: sum(bool(d['command_ml']) for d in row['transfers'].values())
                 for row in plan['rows']}
    def dispense(row, reagent, dose, **details):
        slot = row['slot']
        address = tube_address(config, slot, allow_unmapped=allow_unmapped)
        volume = format(dose['command_ml'], '.10g')
        if config.get('transfer_actions', {}).get(reagent, '添加') == '滴加':
            add(f'CU|{address}')
            add('Z|1')
            portion = format(dose['command_ml'] / 10, '.10g')
            for _ in range(10):
                add(f'TC|-{portion}')
                commands.append(dict(wait_seconds=1))
            add('Z|-1')
        else:
            move(f'CU|{address}', 1, '-' + volume, **details)
        commands.append(dict(transfer_finished=dict(slot=slot, reagent=reagent,
                                                    **dose)))
        remaining[slot] -= 1
        if remaining[slot] == 0:
            commands.append(dict(tube_prepared=slot))

    transfers = iter_transfers(plan['rows'], config)
    for reagent, reagent_transfers in groupby(transfers, key=lambda item: item[1]):
        group_size = aspiration_group_size(config, reagent)
        doses = [(row, dose) for row, _, dose in reagent_transfers]
        x, y, z = config['sources'][reagent]
        for batch_index, batch in enumerate(aspiration_batches(config, reagent, doses)):
            volumes = [Decimal(format(dose['command_ml'], '.10g')) for _, dose in batch]
            loaded = sum(volumes)
            if loaded > 10:
                raise ValueError(f'{reagent} aspiration {loaded} mL exceeds the 10 mL command range')
            if group_size > 1 and config.get('transfer_actions', {}).get(reagent, '添加') != '添加':
                raise ValueError('Grouped aspiration requires the 添加 transfer action')
            prepare_once = group_size > 1 and reagent in config.get('aspiration_group_limits_ml', {})
            if batch_index == 0 or not prepare_once:
                add('SERVO|90')
                commands.append(dict(wait_seconds=.5))
            address = tube_address(config, batch[0][0]['slot'], allow_unmapped=allow_unmapped)
            if config.get('position_camera', True) and group_size == 1:
                add(f'CC|{address}')
            if config.get('clear_before_transfer', True):
                move(f'WA|{address}', 2, 'clear')
            expected = {'expected_syringe_ml': float(loaded)} if group_size > 1 else {}
            move(f'VIAL|{x},{y}', z, format_ml(loaded), **expected)
            for (row, dose), volume in zip(batch, volumes):
                if config.get('position_camera', True) and group_size > 1:
                    add(f'CC|{tube_address(config, row["slot"], allow_unmapped=allow_unmapped)}')
                loaded -= volume
                expected = {'expected_syringe_ml': float(loaded)} if group_size > 1 else {}
                dispense(row, reagent, dose, **expected)
        if reagent == 'sample' and rinse is not None:
            repeats = rinse_cycles(rinse)
            if rinse_method == 'peristaltic':
                commands.extend(peristaltic_rinse_commands(f'WA|{waste}', waste_z) * repeats)
                commands.append(dict(needle_rinse_finished=True, rinse_method=rinse_method, cycles=repeats))
            else:
                commands.extend(syringe_rinse_commands(rinse))
                commands.append(dict(needle_rinse_finished=True, rinse_method=rinse_method,
                                     rinse_ml=rinse['volume_ml'], cycles=repeats))
    checkpoint = config.get('checkpoint')
    for _ in range(cycles):
        if checkpoint is not None:
            break
        move('VIAL|0,0', 0, 'huangdang')
    if checkpoint is None:
        commands.append(dict(wait_seconds=settle))
    # Return to the documented home position before the observation window.
    # Imaging must cover the whole row or use an independently validated camera route.
    add('RE'); add('PZ'); add('STOP')
    if checkpoint is not None:
        # The arm is retracted and the axes are homed, so the rack is clear for the
        # operator. This is the last command of the stage: the process then releases
        # the port and exits, and nothing can resume without an explicit confirmation.
        manual = config['manual_checkpoint']
        commands.append(dict(checkpoint_reached=dict(
            checkpoint_name=checkpoint, stage=config.get('stages'), tube_count=len(plan['rows']),
            parked_at='home (RE+PZ)', device_stopped=True,
            instruction=manual['instruction'], confirmation_phrase=manual['confirmation_phrase'],
            acid_added=False, waiting_for_operator=True, auto_resume=False)))
        commands.append(dict(batch_paused=True))
    else:
        commands.append(dict(batch_prepared=True))
    return commands


def execute_stream(commands, protocol, journal, *, mock=False):
    for step in commands:
        if 'command' in step:
            response = protocol.send(step['command'], reply=step['reply'])
            if not mock and 'expected_syringe_ml' in step:
                expected = step['expected_syringe_ml']
                matches = re.findall(r'(?m)^now_volume:[ \t]*(\S+)[ \t\r]*$', response)
                if len(matches) != 1 or not abs(float(matches[0]) - expected) <= .01:
                    raise IOError(f'Syringe volume mismatch for {step["command"]}: '
                                  f'expected {expected:g} mL, device reported {matches or "no volume"}')
        elif 'wait_seconds' in step:
            journal.event('wait', seconds=step['wait_seconds'], skipped=mock)
            if not mock:
                time.sleep(step['wait_seconds'])
        elif 'checkpoint_reached' in step:
            journal.event('checkpoint_reached', **step['checkpoint_reached'])
        else:
            journal.event('stage', **step)


def run(plan, mode, output_dir, port_override=None):
    if mode not in {'preview', 'mock', 'serial-simulator', 'hardware'}:
        raise ValueError('Unknown execution mode')
    commands = compile_commands(plan, allow_unmapped=mode in {'preview', 'mock'})
    if mode == 'preview':
        return dict(mode=mode, plan_id=plan['plan_id'], commands=commands)
    config = plan['config']
    if mode == 'hardware':
        if config.get('dispensing_protocol_verified') is False:
            raise ValueError('加液定位尚待验证，请先恢复设备响应并核对软件管位与机架实物位置')
        if plan['example_only'] or not all(config.get(k) is True for k in
                ['layout_verified', 'calibration_verified', 'chemistry_verified']):
            raise ValueError('Actual geometry, calibration and chemistry must replace the demonstration configuration')
        if any(aspiration_group_size(config, reagent) > 1 for reagent in plan['rows'][0]['transfers']):
            peak = max(step['expected_syringe_ml'] for step in commands if 'expected_syringe_ml' in step)
            capacity = config.get('syringe_capacity_ml')
            if capacity is None or finite(capacity, 'syringe_capacity_ml') < peak:
                raise ValueError(f'请核实注射泵可用容量并填写 syringe_capacity_ml，本方案单次吸液最高 {peak:g} mL')
    port_name = port_override or config.get('port')
    if mode != 'mock' and (not isinstance(port_name, str) or not re.fullmatch(r'COM[1-9][0-9]*', port_name, re.I)):
        raise ValueError('An explicit actual COM port is required; automatic probing is disabled')
    timeout = finite(config['command_timeout_seconds'], 'command_timeout_seconds', .1)
    if timeout > 300:
        raise ValueError('Command timeout exceeds 300 seconds')
    output_dir = Path(output_dir)
    journal = Journal(output_dir / f'{mode}-{plan["plan_id"]}.jsonl')
    serial_port, lock_file, lock_handle, protocol = None, None, None, None
    try:
        journal.event('run_started', mode=mode, plan_id=plan['plan_id'])
        if mode == 'mock':
            protocol = MockProtocol(journal)
        else:
            enable_local_dependencies()
            import serial
            lock_file = Path(__file__).resolve().parent / 'port_locks' / f'{port_name.upper()}.lock'
            lock_file.parent.mkdir(exist_ok=True)
            lock_handle = lock_file.open('x')
            lock_handle.write(str(os.getpid())); lock_handle.flush()
            # Match the identity and positioning entry points' control-line settings.
            serial_port = serial.Serial()
            serial_port.port, serial_port.baudrate = port_name, 115200
            serial_port.timeout, serial_port.write_timeout = .1, 2
            serial_port.dtr = False
            serial_port.rts = False
            serial_port.open()
            journal.event('serial_opened', port=port_name, dtr=False, rts=False)
            serial_port.reset_input_buffer()
            protocol = Protocol(serial_port, journal, timeout)
        execute_stream(commands, protocol, journal, mock=mode == 'mock')
        journal.event('completed', meaning='command sequence finished; no volume or chemical outcome measured')
    except BaseException as exc:
        journal.event('aborted_unknown_state', error=str(exc))
        if serial_port is not None and serial_port.is_open:
            try:
                serial_port.write(b'STOP\n')
                journal.event('emergency_stop_sent_without_completion_ack')
            except Exception as stop_error:
                journal.event('emergency_stop_failed', error=str(stop_error))
        raise
    finally:
        if serial_port is not None:
            serial_port.close()
        if lock_handle is not None:
            lock_handle.close()
            lock_file.unlink()
        journal.close()
    return dict(mode=mode, plan_id=plan['plan_id'], status='command_sequence_finished')


def main():
    parser = argparse.ArgumentParser(description='MLabs gradient controller; preview is the default')
    parser.add_argument('plan')
    parser.add_argument('--mode', choices=['preview', 'mock', 'serial-simulator', 'hardware'], default='preview')
    parser.add_argument('--port')
    parser.add_argument('--out-dir', default='runs')
    args = parser.parse_args()
    plan = json.loads(Path(args.plan).read_text(encoding='utf-8'))
    print(json.dumps(run(plan, args.mode, args.out_dir, args.port), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
