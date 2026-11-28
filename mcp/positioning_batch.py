"""侧边反应管逐位纯定位验证（批量，仅定位，排除吸液/排液/清洗/下针）。

安全约束：
- 指令白名单写死：GRIP / ENABLE / RE / PZ / CU|<target> / STOP。
- 绝不发送 Z|（下针）、TC|（注射泵）、VIAL|（取液）、WA|（废液）、SERVO/CC。
- 初始化时执行一次 RE+PZ，再依次发送软件管位 CU|n。
- 逐条完整读取 END 帧并保存原始回执；任一管位返回"未知指令"/错误立即 STOP 并全面中止。
"""
from __future__ import annotations

import argparse
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from runtime_support import enable_local_dependencies
from controller import Protocol

enable_local_dependencies()
import serial

BASE_ALLOWED = {'GRIP', 'ENABLE', 'RE', 'PZ', 'STOP'}
UNKNOWN_PAT = re.compile(r'未知指令|知指令|不支持|unsupported|unknown\s*command', re.I)
FAIL_PAT = re.compile(r'\b(?:ERROR|ERR|FAIL|FAILED)\b', re.I)


class Journal:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.file = Path(path).open('x', encoding='utf-8')

    def event(self, name, **details):
        self.file.write(json.dumps(
            dict(time=datetime.now(timezone.utc).isoformat(), event=name, **details),
            ensure_ascii=False) + '\n')
        self.file.flush()

    def close(self):
        self.file.close()


def make_send(port, journal, allowed):
    protocol = Protocol(port, journal, timeout=30)
    def send(command, *, expect_identity=False):
        if command not in allowed:
            raise ValueError(f'指令不在白名单，拒绝发送: {command}')
        print(f'[TX] {command}', flush=True)
        response = protocol.send(command, reply='Mlabs' if expect_identity else 'END')
        print(f'[RX] {response!r}', flush=True)
        unknown = bool(UNKNOWN_PAT.search(response))
        failed = bool(FAIL_PAT.search(response))
        identity = expect_identity and 'Mlabs' in response
        # 关键修复：空回执 / 无 END 帧 = 设备未确认，绝不能判为成功
        no_reply = not response.strip() or 'END' not in response
        stoping = bool(re.search(r'STOPING|STOPPING', response, re.I))
        bad = unknown or failed or no_reply or stoping
        journal.event('reply_assessed', command=command, unknown=unknown,
                      failed=failed, no_reply=no_reply, stoping=stoping, bad=bad)
        return dict(command=command, response=response, unknown=unknown,
                    failed=failed, identity=identity, no_reply=no_reply,
                    stoping=stoping, bad=bad)
    return send


def main(argv=None):
    parser = argparse.ArgumentParser(description='侧边反应管逐位纯定位验证（仅定位）')
    parser.add_argument('--port', default='COM8')
    parser.add_argument('--tubes', default='1,2,3,4,5,6,7,8,9,10',
                        help='软件目标管位列表，逗号分隔；软件1号对应机架实物15号')
    args = parser.parse_args(argv)

    if not re.fullmatch(r'COM[1-9][0-9]*', args.port, re.I):
        raise ValueError('需要明确的真实 COM 口')
    raw_tubes = [t.strip() for t in args.tubes.split(',')]
    if not raw_tubes or any(not re.fullmatch(r'\d+', t) for t in raw_tubes):
        raise ValueError('管位必须是整数，逗号分隔')
    tubes = [str(int(t)) for t in raw_tubes]
    if len(set(tubes)) != len(tubes):
        raise ValueError('管位不能重复')

    allowed = BASE_ALLOWED | {f'CU|{t}' for t in tubes}

    base = Path(__file__).resolve().parent
    logdir = base / 'positioning_checks'
    logdir.mkdir(exist_ok=True)
    logpath = logdir / (datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '-batch.jsonl')
    journal = Journal(logpath)
    journal.event('run_started', port=args.port, targets=tubes,
                  mode='positioning_only', allowed=sorted(allowed))
    print(f'日志: {logpath}', flush=True)

    port = serial.Serial()
    port.port, port.baudrate = args.port, 115200
    port.timeout, port.write_timeout = .1, 2
    port.dtr = False
    port.rts = False
    send = make_send(port, journal, allowed)
    result = dict(port=args.port, targets=tubes, positions={},
                  aborted=False, abort_reason=None)

    def record(cmd_result, stage):
        keys = ('command', 'response', 'unknown', 'failed', 'no_reply', 'stoping', 'bad')
        return {k: cmd_result[k] for k in keys} | {'stage': stage}

    def abort_on(bad_result, reason, tube=None):
        journal.event('abort', reason=reason, tube=tube,
                      response=bad_result.get('response'))
        # 仅在串口似乎还活着时才尝试发 STOP 停机
        try:
            if not bad_result.get('no_reply'):
                send('STOP')
        except Exception as stop_error:
            journal.event('emergency_stop_failed', error=str(stop_error))
        result['aborted'] = True
        result['abort_reason'] = reason
        return result

    try:
        port.open()
        port.reset_input_buffer()
        # 1) 身份握手（GRIP 混带未知指令是厂家固有行为，仅作识别）
        r = send('GRIP', expect_identity=True)
        result['grip'] = record(r, 'handshake')
        if not r['identity']:
            journal.event('abort', reason='identity_not_confirmed')
            result['aborted'] = True
            result['abort_reason'] = '设备身份未确认'
            return result

        # 2) 使能
        r = send('ENABLE')
        result['enable'] = record(r, 'enable')
        if r['bad']:
            return abort_on(r, 'ENABLE 未获设备确认')

        # 3) 初始化一次，再顺序定位。固件回执与实物观察分别记录。
        result['initialization'] = []
        for command in ('RE', 'PZ'):
            r = send(command)
            result['initialization'].append(record(r, command))
            if r['bad']:
                return abort_on(r, f'{command} 初始化未获设备确认')
        for t in tubes:
            info = dict(steps=[])
            print(f'\n--- 软件管位 {t} ---', flush=True)

            r_cu = send(f'CU|{t}')  # 纯横向定位（无 Z|/TC|）
            info['steps'].append(record(r_cu, f'CU|{t}'))
            if r_cu['bad']:
                result['positions'][t] = info
                return abort_on(r_cu, f'CU|{t} 未获设备确认（未知指令/空回执/STOPING），已中止', t)

            # 两项确认严格分离：
            # - firmware_receipt_confirmed 由脚本依据完整 END 帧自动判定；
            # - physical_position_confirmed 只能由现场目视核对后填写，脚本禁止代填，恒为 false。
            info['command_acknowledged'] = True
            info['firmware_receipt_confirmed'] = True       # 固件回执已确认
            info['physical_position_confirmed'] = False      # 实物位置已确认：待现场核对，脚本不代填
            journal.event('position_command_acknowledged', tube=t, command=f'CU|{t}',
                          firmware_receipt_confirmed=True,
                          physical_position_confirmed=False,
                          note='固件回执已确认=收到匹配指令的完整END帧；实物位置已确认=false表示待现场目视核对，脚本禁止代填')
            result['positions'][t] = info

        # 全部定位完成后统一停机（针保持在最后一个管位上方）
        r_stop = send('STOP')
        result['final_stop'] = record(r_stop, 'STOP')
        return result
    except (OSError, ValueError) as error:
        result['aborted'] = True
        result['abort_reason'] = str(error)
        journal.event('abort', reason=str(error))
        if port.is_open:
            try:
                # One best-effort stop; do not resume or retry a failed movement.
                port.write(b'STOP\n')
                journal.event('stop_requested_without_completion_ack')
            except OSError as stop_error:
                journal.event('emergency_stop_failed', error=str(stop_error))
        return result
    finally:
        journal.event('run_finished', result=result)
        if port.is_open:
            port.close()
        journal.close()


if __name__ == '__main__':
    out = main()
    print('\n=== 结果摘要 ===')
    print(json.dumps(out, ensure_ascii=False, indent=2))
