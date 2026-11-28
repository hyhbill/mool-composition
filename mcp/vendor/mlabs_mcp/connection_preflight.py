"""Select an available Pico before starting motor initialization."""
import os


def select_pico_port(ports=None):
    if ports is None:
        from serial.tools.list_ports import comports
        ports = list(comports())
    configured = os.environ.get("MLABS_PICO_PORT", "").strip()
    if configured:
        matches = [port.device for port in ports if port.device.upper() == configured.upper()]
        if not matches:
            raise ConnectionError(f"指定工作站串口 {configured} 未出现在系统中，请检查USB连接。")
        return matches[0]
    matches = [port.device for port in ports
               if getattr(port, "vid", None) == 0x2E8A and getattr(port, "pid", None) == 0x0005]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise ConnectionError("未识别到Pico USB工作站。请检查电源和USB数据线；已在初始化前结束任务。")
    raise ConnectionError("识别到多台Pico，请用MLABS_PICO_PORT指定工作站端口。")
