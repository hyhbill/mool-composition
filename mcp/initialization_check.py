"""Record one initialization attempt without liquid-transfer commands."""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from controller import Journal, Protocol
from check_connection import device_list
import serial


def main():
    parser = argparse.ArgumentParser(description='单次初始化诊断，保存完整或未完成的串口回复')
    parser.add_argument('--port', required=True)
    args = parser.parse_args()
    devices = device_list()
    if not any(p['port'].upper() == args.port.upper() and p['vid'] == 0x2E8A
               and p['pid'] == 0x0005 for p in devices):
        raise ValueError('指定端口未识别为Pico控制板')

    root = Path(__file__).resolve().parent
    logfile = root / 'connection_checks' / ('initialization-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.jsonl')
    journal = Journal(logfile)
    port = serial.Serial()
    port.port, port.baudrate = args.port, 115200
    port.timeout, port.write_timeout = .1, 2
    port.dtr = False
    port.rts = False
    result = dict(status='started', port=args.port, log=str(logfile), steps=[])
    motion_requested = False
    try:
        port.open()
        port.reset_input_buffer()
        protocol = Protocol(port, journal, timeout=4)
        for command in ('GRIP', 'ENABLE', 'RE', 'PZ', 'GRIP'):
            protocol.timeout = 4 if command == 'GRIP' else 60
            print(json.dumps(dict(sending=command)), flush=True)
            if command == 'RE':
                motion_requested = True
            response = protocol.send(command, reply='Mlabs' if command == 'GRIP' else 'END')
            step = dict(command=command, response=response)
            result['steps'].append(step)
            print(json.dumps(step, ensure_ascii=False), flush=True)
        result['status'] = 'initialization_acknowledged'
        journal.event('initialization_diagnostic_completed', result=result)
    except BaseException as error:
        result.update(status='failed', error=str(error))
        journal.event('initialization_diagnostic_failed', result=result)
        if motion_requested and port.is_open:
            try:
                port.write(b'STOP\n')
                journal.event('stop_requested_without_completion_ack')
            except OSError as stop_error:
                journal.event('stop_request_failed', error=str(stop_error))
    finally:
        if port.is_open:
            port.close()
        journal.close()
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    return 0 if result['status'] == 'initialization_acknowledged' else 1


if __name__ == '__main__':
    raise SystemExit(main())
