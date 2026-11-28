"""Run only the configured syringe rinse, then home and stop the workstation."""
import argparse
import json
import os
import re
from datetime import datetime
from pathlib import Path

from controller import Journal, MockProtocol, Protocol, execute_stream, syringe_rinse_commands
from gradient import finite, rinse_cycles
from runtime_support import enable_local_dependencies

ROOT = Path(__file__).resolve().parent
TIMEOUTS = {'GRIP': 10, 'ENABLE': 20, 'RE': 180, 'STOP': 20, 'VIAL': 90, 'WA': 90}


def main():
    parser = argparse.ArgumentParser(description='单独洗针，完成后归位停机')
    parser.add_argument('--config', type=Path, default=ROOT / 'config.ten_tubes.json')
    parser.add_argument('--mode', choices=['preview', 'mock', 'hardware'], default='hardware')
    parser.add_argument('--port')
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding='utf-8-sig'))
    rinse = config['rinse_after_sample']
    if rinse.get('method', 'syringe') != 'syringe':
        parser.error('单独冲洗请使用配置中的 syringe 洗针方式')
    num_cycles = rinse_cycles(rinse)
    volume = finite(rinse['volume_ml'], 'rinse volume', .01)
    commands = [dict(command='GRIP', reply='Mlabs')]
    commands += [dict(command=c, reply='END') for c in ('ENABLE', 'RE', 'PZ')]
    commands += syringe_rinse_commands(rinse)
    commands += [dict(command=c, reply='END') for c in ('RE', 'PZ', 'STOP')]
    result = dict(cycles=num_cycles, rinse_ml=volume, waste=f"WA|{rinse['waste_address']}")
    if args.mode == 'preview':
        print(json.dumps(dict(result, commands=commands), indent=2, ensure_ascii=False))
        return 0

    port_name = args.port or config.get('port')
    if args.mode == 'hardware':
        if not isinstance(port_name, str) or not re.fullmatch(r'COM[1-9][0-9]*', port_name, re.I):
            parser.error('请指定实际 COM 端口')
        capacity = config.get('syringe_capacity_ml')
        if capacity is None or finite(capacity, 'syringe_capacity_ml') < volume:
            parser.error(f'洗针每轮取水 {volume:g} mL，超过已确认的注射泵容量')

    stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    name = 'shutdown' if args.mode == 'hardware' else 'shutdown-mock'
    journal_path = ROOT / 'batch_runs' / f'{name}-{stamp}.jsonl'
    journal = Journal(journal_path)
    port, lock, lock_path = None, None, None
    try:
        if args.mode == 'mock':
            protocol = MockProtocol(journal)
        else:
            enable_local_dependencies()
            import serial
            lock_path = ROOT / 'port_locks' / f'{port_name.upper()}.lock'
            lock_path.parent.mkdir(exist_ok=True)
            lock = lock_path.open('x')
            lock.write(str(os.getpid()))
            lock.flush()
            port = serial.Serial()
            port.port, port.baudrate = port_name, 115200
            port.timeout, port.write_timeout = .1, 5
            port.dtr = port.rts = False
            port.open()
            port.reset_input_buffer()
            protocol = Protocol(port, journal)
        for step in commands:
            if port is not None:
                protocol.timeout = TIMEOUTS.get(step['command'].split('|', 1)[0], 60)
            execute_stream([step], protocol, journal, mock=args.mode == 'mock')
        journal.event('shutdown_complete', **result)
        print(f'完成 {num_cycles} 轮洗针，每轮 {volume:g} mL。日志文件 {journal_path}')
        return 0
    except (Exception, KeyboardInterrupt) as error:
        journal.event('error', message=str(error))
        if port is not None and port.is_open:
            try:
                port.write(b'STOP\n')
                journal.event('emergency_stop_sent_without_completion_ack')
            except OSError as stop_error:
                journal.event('emergency_stop_failed', error=str(stop_error))
        print(f'洗针中止。{error}。日志文件 {journal_path}')
        return 1
    finally:
        if port is not None:
            port.close()
        if lock is not None:
            lock.close()
            lock_path.unlink()
        journal.close()


if __name__ == '__main__':
    raise SystemExit(main())
