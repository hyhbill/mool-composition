"""List serial devices or send only the vendor's GRIP identification query.

Does not import MotorController or send ENABLE, RE, PZ, STOP, motion or liquid commands.
An identity response is not proof of the accuracy or mechanical readiness of the device.
"""
import argparse
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from runtime_support import enable_local_dependencies
enable_local_dependencies()
import serial
from serial.tools import list_ports


def device_list():
    return [dict(port=p.device, description=p.description, hwid=p.hwid,
                 vid=p.vid, pid=p.pid,
                 kind='usb' if p.vid is not None else ('bluetooth' if 'BTHENUM' in p.hwid.upper() else 'other'))
            for p in sorted(list_ports.comports(), key=lambda p:p.device)]


def identify(port_name, devices, timeout=4):
    if not re.fullmatch(r'COM[1-9][0-9]*', port_name, re.I):
        raise ValueError('请输入实际的 COM 口，例如 COM8。')
    entry=next((p for p in devices if p['port'].upper()==port_name.upper()), None)
    if entry is None:
        raise ValueError('该串口未出现在 Windows 设备列表中。')
    if entry['kind'] != 'usb':
        raise ValueError('此检查入口仅识别实际 USB 串口，不向蓝牙或其他端口探测。')
    if not 0 < timeout <= 10:
        raise ValueError('Invalid timeout')
    port=serial.Serial()
    port.port=entry['port']
    port.baudrate=115200
    port.timeout=.1
    port.write_timeout=2
    port.dtr=False
    port.rts=False
    try:
        port.open()
        time.sleep(.3)
        port.reset_input_buffer()
        query=b'GRIP\n'
        if port.write(query) != len(query):
            raise IOError('识别指令没有完整发出。')
        response_bytes=b''
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            data=port.read(max(1,port.in_waiting))
            if data:
                response_bytes+=data
                if len(response_bytes)>4096:
                    raise IOError('识别回复过长。')
                response=response_bytes.decode('utf-8',errors='replace')
                if 'Mlabs' in response and re.search(rb'\bEND\b',response_bytes):
                    return dict(port=entry['port'],status='identified',response=response,
                                sent_commands=['GRIP'],motion_sent=False)
        response=response_bytes.decode('utf-8',errors='replace')
        status='incomplete_identity' if 'Mlabs' in response else 'no_expected_identity'
        return dict(port=entry['port'],status=status,response=response,
                    sent_commands=['GRIP'],motion_sent=False)
    finally:
        if port.is_open:
            port.close()


def main():
    parser=argparse.ArgumentParser(description='工作站连接检查，仅查询身份，不执行动作')
    parser.add_argument('--port',help='仅对指定USB串口发送GRIP识别查询')
    parser.add_argument('--watch-seconds',type=int,default=0,choices=range(0,61))
    args=parser.parse_args()
    start=time.monotonic()
    old=None
    while True:
        devices=device_list()
        if devices!=old:
            print(json.dumps(devices,ensure_ascii=False,indent=2),flush=True)
            if not any(p['kind']=='usb' for p in devices):
                print('当前未发现 USB 串口；显示的蓝牙端口不能当作工作站端口。',flush=True)
            old=devices
        if time.monotonic()-start>=args.watch_seconds:
            break
        time.sleep(1)
    result=dict(checked_at=datetime.now(timezone.utc).isoformat(),devices=devices,
                status='usb_port_present' if any(p['kind']=='usb' for p in devices) else 'no_usb_serial',
                motion_sent=False)
    if args.port:
        try:
            result['identification']=identify(args.port,devices)
            print(json.dumps(result['identification'],ensure_ascii=False,indent=2))
        except (ValueError,OSError,serial.SerialException) as exc:
            result['identification']=dict(status='failed',error=str(exc),motion_sent=False)
            print(str(exc))
    logs=Path(__file__).resolve().parent/'connection_checks'
    logs.mkdir(exist_ok=True)
    path=logs/(datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'.json')
    path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(f'检查记录：{path}')


if __name__=='__main__':
    main()
