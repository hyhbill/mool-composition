"""
    元素工作站 MLabs版_v2.3.2
    2.3.2
    添加UV蠕动泵控制到电机板2的4号
Author: moolsnet
Email: moolsnet@126.com
Date: 2026/6/9
Copyright: 2025 慕乐网络科技(大连）有限公司
        www.mools.net
Description: 皮带版本的运动控制程序，主要区别是使用四轴控制板控制三轴平台运动，以应对不同的意义系统需求
            另外一个五轴的控制器用于控制摄像头、试管以及可能的移液系统等设备

"""
import logging

import serial
import time
import threading
import tkinter as tk
import queue
from queue import Queue

from PySide6.QtCore import Signal, QObject


def Find_COM(key_word=''):
    import serial.tools.list_ports
    ports = serial.tools.list_ports.comports()
    ports_list = []
    for port in ports:
        if key_word in port.description or key_word in port.device:
            ports_list.append(port.device)
    if ports_list:
        # print(f"Found {key_word} ports:", ports_list)
        return ports_list
    else:
        return None
        #raise IOError(f"No {key_word} ports found.")

def re_data(ser):
    start_time = time.time()
    while 1:
        try:
            if not ser or not ser.is_open:
                return ''
            redata = ser.readall().decode('UTF-8').strip()
            if redata:
                # print(redata)
                return redata
            time.sleep(0.01)
            if time.time() - start_time >= 20:
                return ''
        except Exception as e:
            # print(f"读取数据异常: {e}")
            return ''

class MotorController(QObject):
    # 定义信号
    on_AllTask_Finish_signal = Signal()
    on_Log_signal = Signal(str)
    on_step_signal = Signal(int)
    def __init__(self, mock=False, progress_callback=None, pico_port=None):
        """
        新增参数:
            pico_port: 可选，指定元素工作站 Pico 的串口号（如 'COM3' 或 '/dev/ttyACM0'）
                       如果为 None，则自动查找。
        """
        super().__init__()
        self.mock = mock
        self.progress_callback = progress_callback
        self.pico_ser = None

        if not self.mock:
            # 如果传入了指定端口，直接使用
            if pico_port:
                print(f"使用指定端口: {pico_port}")
                self.pico_ser = self.test_pico([pico_port])
                if not self.pico_ser:
                    print(f"⚠️ 指定端口 {pico_port} 连接失败，尝试自动查找...")
                    # 若指定端口无效，回退到自动查找
                    port_list = Find_COM('ACM') or Find_COM('串行设备')
                    self.pico_ser = self.test_pico(port_list)
                if not self.pico_ser:
                    # 修复：指定端口失效（例如端口号写错、或 com0com 虚拟串口
                    # 对的另一端被模拟器占用）且按描述关键字也找不到时，逐个用
                    # GRIP 握手探测本机全部串口，避免"配置写错=直接连不上"。
                    import serial.tools.list_ports
                    all_ports = [p.device for p in serial.tools.list_ports.comports()]
                    print(f"⚠️ 指定端口与关键字均未命中，回退逐个探测全部串口: {all_ports}")
                    self.pico_ser = self.test_pico(all_ports)
            else:
                # 原有自动查找逻辑
                port_list = Find_COM('ACM') or Find_COM('串行设备')
                self.pico_ser = self.test_pico(port_list)
                if not self.pico_ser:
                    # 修复：兼容 com0com 等虚拟串口对——其描述
                    # (如 "com0com - serial port emulator") 既不含 'ACM'
                    # 也不含 '串行设备'，按关键字永远找不到。
                    # 回退方案：逐个用 GRIP 握手探测本机全部串口。
                    import serial.tools.list_ports
                    all_ports = [p.device for p in serial.tools.list_ports.comports()]
                    print(f"⚠️ 按描述未匹配到 Pico，回退逐个探测全部串口: {all_ports}")
                    self.pico_ser = self.test_pico(all_ports)

            if self.pico_ser:
                print(f"✅ 元素工作站 Pico 已连接: {self.pico_ser.port}")
                self.Enable_Control()
            else:
                print("❌ 未找到元素工作站 Pico")

        self.main_window = None
        self.last_params = [0,0,0,0]
        self.lastAcion="" #上一个操作
        self.dosing_lock = None

        # 配置日志
        # 获取当前时间的秒数
        timestamp = time.time()
        # 将秒数转换为本地时间结构
        local_time = time.localtime(timestamp)
        now_time = time.strftime('%Y-%m-%d_%H_%M_%S', local_time)
        # print(now_time)
        logging.basicConfig(
            filename=f"data/{now_time}_log.txt",  # 日志文件名
            filemode="a",  # 追加模式
            format="%(asctime)s - %(levelname)s - %(message)s",  # 日志格式
            level=logging.INFO,  # 日志级别
            encoding="utf-8"
        )
        logging.info("实验开始")


        # print('实验初始化中')
        if self.mock:
            # print("⚠️ 模拟模式启动，未连接设备")
            self.TA_ser = None
            self.PUMP_ser = None
            self.pico_ser = None
            self.CCS = [0, 0]
            self.camera = 0
            self.now_volume = 0
            self.Z = 0
            self.stop_flag = False
            self.thread_running = False
            self.camera_thread = None
            self.condition = threading.Condition()
            self.gui_queue = queue.Queue()
            self.root = None
            self.dosing_queue = Queue()
            self.dosing_thread = None
            self.dosing_lock = threading.Lock()
            return

        self.camera = 0

        self.Stop_Control()
        self.Enable_Control()
        # self.re_zero()
        self.now_volume = 0
        self.Z = 0
        self.stop_flag = False  # 用于判断是否收到停止信号
        self.thread_running = False  # 用于判断线程是否在运行
        self.camera_thread = None  # 用于保存摄像头线程引用
        self.condition = threading.Condition()
        self.gui_queue = queue.Queue()  # 用于在线程之间传递 GUI 操作
        self.root = None  # 主线程中的 tkinter 窗口
        self.dosing_queue = Queue()  # 用于存放滴定任务的队列
        self.dosing_thread = None  # 用于保存当前滴定线程引用
        self.dosing_lock = threading.Lock()  # 用于确保滴定线程顺序执行

    def test_pico(self,port_list):
        data = 'GRIP\n'
        # 修复：port_list 为 None（未按关键字找到串口）时直接返回，避免
        # TypeError: 'NoneType' object is not iterable
        if not port_list:
            return None
        for port in port_list:
            ser = None
            try:
                # # print(port)
                ser = serial.Serial(port, 115200, timeout=0.5)
                ser.write(data.encode('ascii'))
                redata = self.re_data_safe(ser)
                if 'Mlabs' in redata:
                    # print(f'find Mlabs pico {ser}')
                    return ser
                else:
                    ser.close()
            except Exception as e:
                # 修复：端口被占用/不存在时跳过，不再中断整个探测流程
                print(f"⚠️ 串口 {port} 探测失败，跳过: {e}")
                try:
                    if ser is not None and getattr(ser, 'is_open', False):
                        ser.close()
                except Exception:
                    pass
        return None

    def Send_and_Receive_Messages(self,message):
        # 修复：未连接设备时直接返回，避免 NoneType.write 把"未找到串口"
        # 这个真实原因掩盖成一个看不懂的类型错误。
        if self.pico_ser is None:
            return
        self.PicoSend(f'{message}\n'.encode())
        while True:
            data = self.re_data_safe(self.pico_ser)
            if 'END' in data:
                break

    def Enable_Control(self):
        try:
            data = 'ENABLE'
            self.Send_and_Receive_Messages(data)
        except:
            raise KeyError("Can't connect to the motor")

    def re_zero(self):
        if self.mock:
            return
        data = 'RE'
        self.Send_and_Receive_Messages(data)
        data = 'PZ'
        self.Send_and_Receive_Messages(data)

    def ready_Control(self):
        self.Enable_Control()

    def Control(self, ctrl):
        """
        :param ctrl:X目标位置，Y目标位置，Z相对位置，运动指令类型(若数字则为注射泵抽推体积)
        :return:
        """
        logging.info(f"{ctrl}")

        max_retries = 3
        for attempt in range(max_retries):
            # print("attempt:",ctrl)
            try:
                X, Y, Z, pull_or_push = ctrl
                if X == 'CU':
                    data = f'CU|{Y}'
                elif X == 'WA':
                    data = f'WA|{Y}'
                elif X == 'UV':
                    data = f'UV|{Y}'
                    self.Send_and_Receive_Messages(data)
                    break
                else:
                    data = f'VIAL|{X},{Y}'
                # print(data)
                self.Send_and_Receive_Messages(data)

                if pull_or_push == 'down':
                    if Z:
                        data = f'Z|{Z}'
                        self.Send_and_Receive_Messages(data)
                elif pull_or_push == 'up':
                    if Z:
                        data = f'Z|-{Z}'
                        self.Send_and_Receive_Messages(data)
                elif pull_or_push == 'push':
                    data = f'TC|{pull_or_push}'
                    self.Send_and_Receive_Messages(data)
                elif pull_or_push == 'water':
                    data = f'WATER|1'
                    self.Send_and_Receive_Messages(data)
                elif pull_or_push == 'wait':
                    time.sleep(float(Z))
                    break
                else:
                    if Z:
                        data = f'Z|{Z}'
                        self.Send_and_Receive_Messages(data)
                    if pull_or_push:
                        data = f'TC|{pull_or_push}'
                        self.Send_and_Receive_Messages(data)
                    if Z:
                        data = f'Z|-{Z}'
                        self.Send_and_Receive_Messages(data)
                break  # 成功则退出重试循环

            except Exception as e:
                pass
                # print(f"控制命令执行失败 (尝试 {attempt + 1}/{max_retries}): {e}")
                # if attempt < max_retries - 1:
                #     # 尝试重新连接串口
                #     self.reconnect_serial()
                #     time.sleep(1)
                # else:
                #     raise

    def reconnect_serial(self):
        """重新连接串口"""
        # print("尝试重新连接串口...")
        try:
            if self.pico_ser and self.pico_ser.is_open:
                self.pico_ser.close()
            time.sleep(0.5)

            # 重新查找并连接
            port_list = Find_COM('ACM') or Find_COM('串行设备')
            self.pico_ser = self.test_pico(port_list)
            if self.pico_ser:
                # print("✓ 串口重新连接成功")
                # 重新使能控制
                self.Enable_Control()
            else:
                pass
                # print("✗ 串口重新连接失败")
        except Exception as e:
            pass
            # print(f"重连失败: {e}")

    def Stop_Control(self):
        data = 'STOP'
        self.Send_and_Receive_Messages(data)

    def clear_Control(self):
        # 清理操作的步骤
        data = 'STOP'
        self.Send_and_Receive_Messages(data)

    def Clean_syringe(self):
        # 清洗注射器的步骤
        self.Control([3, 4, '', 'push'])  # Step 1
        self.Control([1, 4, 1, 'pull'])  # Step 2
        self.Control([3, 4, '', 'push'])  # Step 3
        return self.CCS

    def main_Control(self):
        # 主控制逻辑
        self.ready_Control()
        try:
            while True:
                X = input('X (or "exit" to quit): ')
                if X.lower() == 'exit':
                    break
                Y = input('Y: ')
                Z = input('Z: ')
                pull_or_push = input('Ctrl (pull/push/fall/clear/up/down/number): ')
                self.Control([float(X), float(Y), Z, pull_or_push])
        finally:
            self.Stop_Control()

    def camera_ctrl(self,Target_Y):
        data = f'CC|{Target_Y}'
        self.Send_and_Receive_Messages(data)
        return Target_Y

    def main_Control_auto(self, move_list, main_window=None):
        """
        执行流程，支持进度回调
        新增: 在执行每一步时调用 progress_callback
        """
        try:
            self.Enable_Control()
            self.re_zero()
            self.main_window = main_window
            total_steps = len(move_list)

            for step_index, move in enumerate(move_list):
                # -------- 新增：报告进度 --------
                if self.progress_callback is not None:
                    try:
                        # 回调参数: 当前步索引(从0开始), 总步数, 动作, 参数列表
                        self.progress_callback(step_index, total_steps, move[0], move[1:])
                    except Exception as e:
                        pass
                        # print(f"[WARN] 进度回调执行失败: {e}")

                # -------- 原有逻辑 --------
                # 在执行每个动作前清空缓冲区
                if self.pico_ser and self.pico_ser.is_open:
                    self.pico_ser.reset_input_buffer()
                    self.pico_ser.reset_output_buffer()

                action = move[0]
                params = move[1:]

                # 反馈当前第几步
                self.on_step_signal.emit(step_index)

                # self.camera = self.camera_ctrl(7.3, self.camera)
                if action == '启动':

                    self.re_zero()
                    self.CCS = [0, 0]
                    self.Control(params[0:4])
                    # self.CCS = self.Control([7.5, self.CCS[1], 2, 'clear'])
                if action == '等待':
                    # print(f"Waiting for {params[4]} seconds...")
                    self.Control([0,0,params[4],'wait'])
                    # print("End of Waiting...")
                elif action == '添加':

                    self.PicoSend('SERVO|90\n'.encode())
                    time.sleep(0.5)
                    self.camera = self.camera_ctrl(params[4])
                    # print(params)
                    # print(self.last_params)
                    # self.CCS = self.Control([7.5, 7.3, 2, -params[3]])
                    if params[0:2] == self.last_params[0:2] or self.lastAcion=="加水":
                        pass
                    else:
                        self.Control(["WA", params[4], 2, 'clear'])
                    self.Control(params[0:4])
                    self.last_params = params
                    self.Control(['CU', params[4], 1, -params[3]])
                    #循环清洗
                    loop_times = int(params[5])
                    for _ in range(loop_times):
                        self.Control(['WA', params[4], 2, 'clear'])
                        time.sleep(0.5)                  # 循环间隔，可按需修改

                    time.sleep(1)
                elif action == '滴定':

                    self.PicoSend('SERVO|90\n'.encode())
                    time.sleep(0.5)
                    self.camera = self.camera_ctrl(params[4])
                    # 将滴定任务加入队列
                    self.dosing_queue.put((params, main_window))
                    # 如果没有正在运行的滴定线程，启动一个新的
                    if not self.dosing_thread or not self.dosing_thread.is_alive():
                        self.dosing_thread = threading.Thread(target=self.process_dosing_queue)
                        self.dosing_thread.start()
                        self.dosing_thread.join()  # 等待前一个线程结束
                    else:
                        # print("前一个滴定线程尚未完成，等待其结束...")
                        self.dosing_thread.join()  # 等待前一个线程结束
                        self.dosing_thread = threading.Thread(target=self.dosing_procedure, args=(params, main_window))
                        self.dosing_thread.start()
                elif action == '滴加':

                    self.PicoSend('SERVO|90\n'.encode())
                    time.sleep(0.5)
                    self.camera = self.camera_ctrl(params[4])
                    # print(params)
                    # print(self.last_params)
                    # self.CCS = self.Control([7.5, 7.3, 2, -params[3]])
                    if params[0:2] == self.last_params[0:2] or self.lastAcion=="加水":
                        pass
                    else:
                        self.Control(["WA", params[4], 2, 'clear'])
                    self.Control(params[0:4])
                    self.last_params = params
                    self.Control(["CU", params[4], 1, 'down'])
                    for _ in range(10):
                        self.Control(["CU", params[4], '', -params[3] / 10])
                        time.sleep(1)
                    self.Control(["CU", params[4], 1, 'up'])

                    #循环清洗
                    loop_times = int(params[5])
                    for _ in range(loop_times):
                        self.Control(["WA", params[4], 0, 'clear'])
                        time.sleep(0.5)                  # 循环间隔，可按需修改
                elif action == '清洗':
                    time.sleep(0.5)
                    self.camera = self.camera_ctrl(params[4])
                    # print(params)
                    # print(self.last_params)
                    self.last_params = params
                    loop_times = int(params[5])
                    for _ in range(loop_times):
                        self.PicoSend('SERVO|0\n'.encode())
                        self.Control(["CU", params[4], '', 5])
                        self.PicoSend('SERVO|90\n'.encode())
                        self.Control(["CU", params[4], 1, -5])
                        self.Control([0, 0, '', 'fall'])
                    time.sleep(1)
                elif action == '加水':
                    self.PicoSend('0\n'.encode())
                    time.sleep(0.5)
                    self.camera = self.camera_ctrl(params[4])
                    # print(params)
                    # print(self.last_params)
                    self.last_params = params
                    self.Control(["CU", params[4], '', params[3]])
                    self.PicoSend('SERVO|90\n'.encode())
                    self.Control(["CU", params[4], '', -params[3]])
                    time.sleep(1)

                elif action == 'UV':
                    # for _ in range(2):
                    #     self.Control(['CU', params[4], 3, params[3]])
                    #     self.Control([1, 0, 2, -params[3]])
                    self.Control(["UV", params[5], 0, 0])

                elif action == '振荡':
                    for _ in range(int(params[4])):
                        self.Control([0, 0, 0, 'huangdang'])
                else:
                    pass
                    # print("实验步骤输出有误")
                self.lastAcion = action

        finally:
            self.on_step_signal.emit(-1)
            self.re_zero()
            self.on_AllTask_Finish_signal.emit()
            pass

    def process_dosing_queue(self):
        """处理滴定任务队列"""
        while True:
            # 使用线程锁确保任务获取的线程安全
            with self.dosing_lock:
                if self.dosing_queue.empty():
                    break
                params, main_window = self.dosing_queue.get()

            self.dosing_procedure(params, main_window)

            # 检查是否还有更多任务
            with self.dosing_lock:
                if self.dosing_queue.empty():
                    continue

        # 标记所有任务为完成
        with self.dosing_lock:
            while not self.dosing_queue.empty():
                self.dosing_queue.task_done()

    def dosing_procedure(self, params, main_window):
        """执行滴定过程"""
        try:
            # 启动一个线程，用于监听用户输入的停止信号
            self.camera_thread = threading.Thread(target=self.listen_stop_signal, args=(main_window,))
            self.camera_thread.start()
            self.thread_running = True  # 标记线程为运行状态
            # print("参数：",params)
            # print(self.last_params)
            if params[0:2] == self.last_params[0:2] or self.lastAcion=="加水":
                pass
            else:
                self.Control(["WA", params[4], 2, 'clear'])
            self.Control(params[0:4])
            self.last_params = params
            self.Control(['CU', params[4], 0, ''])
            volume = params[3]
            while self.thread_running:
                self.Control(['CU', params[4], '', -0.05])
                volume -= 0.05
                time.sleep(1)
                self.Control(['CU', params[4], '', 'huangdang'])
                time.sleep(2)
                # print('volume',volume)
                if volume <= 0:
                    self.stop_flag = True
                    time.sleep(0.2)
                if self.stop_flag:
                    self.stop_flag = False  # 重置停止信号
                    self.Control([7.9, params[4], 2, -volume])
                    time.sleep(3)
                    # print('----滴定完成----')
                    break

            #循环清洗 
            loop_times = int(params[5])
            for _ in range(loop_times):
                self.Control([7.9, params[4], 2, 'clear'])
                time.sleep(0.5)                  # 循环间隔，可按需修改


            if self.camera_thread and self.camera_thread.is_alive():
                self.camera_thread.join()

            # 确保摄像头被正确释放
            with self.condition:
                self.condition.notify_all()
        finally:
            # 任务完成后从队列中移除
            # 使用线程锁确保 task_done() 不会被重复调用
            with self.dosing_lock:
                if not self.dosing_queue.empty():
                    self.dosing_queue.task_done()

    def listen_stop_signal(self, main_window):
        """监听用户输入的停止信号，并通过主线程更新 GUI"""
        # 使用 PySide6 的信号槽机制来通知主线程创建窗口
        main_window.show_tkinter_window_signal.emit()

    def create_tkinter_window(self):
        """在主线程中创建 tkinter 窗口"""
        if self.root is None:
            self.root = tk.Tk()
            self.root.title("滴定进行中")
            self.root.geometry("300x150")

            # 设置弹窗内容
            label = tk.Label(self.root, text="正在滴定...", font=('Arial', 14))
            label.pack(pady=20)

            # 添加停止按钮
            stop_button = tk.Button(self.root, text="停止", command=self.stop_dosing)
            stop_button.pack(pady=20)
            self.root.protocol("WM_DELETE_WINDOW", self.stop_dosing)

            # 启动弹窗
            self.root.mainloop()
    def TASend(self, message):
        """发送消息给TA"""
        if not self.mock:
            self.TA_ser.write(message)
        else:
            pass
            # print(f"[MOCK] 模拟发送: {message}")

    def PUMPSend(self, msg):
        if not self.mock:
            self.PUMP_ser.write(msg)
        else:
            pass
            # print(f"[MOCK] PUMP → {msg}")
    def PicoSend(self, msg):
        if not self.mock:
            self.pico_ser.write(msg)
        else:
            pass
            # print(f"[MOCK] PICO → {msg}") 
    def re_data_safe(self, ser):
        if self.mock:
            return "[MOCK] END*00*"
        return re_data(ser)
    def readline_safe(self, ser):
        if self.mock:
            return "[MOCK] OK*00*"
        return ser.readline().decode('ascii').strip()

    def parseCMDtoLog(self, cmd: str):
        from datetime import datetime
        timestamp = datetime.now().strftime("[%Y-%m-%d %H:%M:%S]")
        self.on_Log_signal.emit(f"{timestamp} {cmd}")

    def stop_dosing(self):
        """停止滴定并执行下一步"""
        self.stop_flag = True
        if self.root:
            self.root.destroy()
            self.root = None  # 重置 root 以便后续重新创建
        # 执行下一步操作，例如执行清理操作
        self.CCS = self.Control([6.5, 6, 2, 'push'])

    def __del__(self):
        if not self.mock:
            self.Stop_Control()
        self.Stop_Control()
            # if self.TA_ser:
            #     self.TA_ser.close()
            # if self.PUMP_ser:
            #     self.PUMP_ser.close()



if __name__ == "__main__":
    controller = MotorController()
    # print(controller.pico_ser)
    # start_time = time.time()
    # controller.main_window.isrunning = True
    """
    自动控制逻辑
    move_list = [ ['行动', X, Y, Z, 运动类型指令(若为数字则为抽拉体积), 目标试管编号, 清洗次数 ], .... ]
    可选行动包括：
    启动，添加，滴加，滴定，清洗，加水，UV，振荡，等待
    可选运动类型指令包括：
    'up', 'down', 'push', 'pull', 'water', 数字(抽拉体积), 'wait'
    特殊的X指令包括：
    'CU', 'WA'
    """
    move_list =[
        # ['添加', 1, 1, 3, 1, 4, 0],
        ['滴加', 1, 2, 3, 1, 2, 0],
        # ['滴定', 1, 4, 3, 1, 3, 0],
        # ['加水', 1, 5, 3, 1, 4, 0],
        # ['UV', 1, 5, 2, 5, 4, 0],
        # ['振荡', 1, 5, 2, 5, 4, 0],
        # ['等待', 1, 5, 0, 0, 30, 0],
        # ['清洗', 1, 5, 0, 1, 4, 1],
        # ['清洗', 1, 5, 0, 1, 4, 1],

        ]

    # 启动一个主线程来处理 GUI 任务
    controller.main_Control_auto(move_list)
    #
    # controller.main_Control()
    # controller.Enable_Control()
    # # for _ in range(10):
    # #     controller.Control([6.5,5.5,2,'clear'])
    # #     # print(1)
    # #     time.sleep(1)
    # end_time = time.time()
    # # print(f"Total time elapsed: {end_time - start_time} seconds")
    # [7.9, 7.1, 6.5, 5.8, 5.2, 4.6, 3.9, 3.4 ,2.9, 2.2, 1.7, 1.2]
