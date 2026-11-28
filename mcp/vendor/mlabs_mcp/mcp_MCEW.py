# mcp_MCEW.py
import os
import sys
import io
import json
import logging
import asyncio
import threading
import uuid
from datetime import datetime
from fastmcp import FastMCP, Context
from connection_preflight import select_pico_port

# ========== 强制 stdout 为 UTF-8 ==========
if sys.stdout.encoding != 'utf-8':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

# ========== 导入依赖 ==========
try:
    import pandas as pd
except ImportError:
    pd = None
    print("[WARN] pandas 未安装，将无法读取 Excel 文件，使用默认布局。")

# ========== 导入电机控制 ==========
try:
    from devices.LLM_2 import MotorController
except ImportError:
    MotorController = None
    print("[WARN] 未找到 LLM_2.py，真实执行模式将不可用")

# ========== 路径与日志配置 ==========
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(SCRIPT_DIR, "logging")
os.makedirs(LOG_DIR, exist_ok=True)

startup_flag = os.path.join(LOG_DIR, "mcp_started.txt")
with open(startup_flag, "w", encoding="utf-8") as f:
    f.write(f"MCP 服务器启动于 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
    f.write(f"脚本路径: {__file__}\n")
    f.write(f"工作目录: {os.getcwd()}\n")
    f.write(f"日志目录: {LOG_DIR}\n")

log_file = os.path.join(LOG_DIR, "mcp_test.log")
logging.basicConfig(
    filename=log_file,
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    encoding="utf-8"
)
logging.info("=== MCP 服务器启动 ===")
logging.info(f"日志文件路径: {log_file}")


# ========== 幂等保护（已按用户要求于 2026-08-27 移除） ==========
# 原逻辑：拦截 5 分钟窗口内的相同 move_list（防连接器超时后杀进程+自动重放导致
# 重复加样）。现 execute_moves 已支持 async_exec=True（秒回 job_id + 轮询），
# 客户端不再因超时杀进程重放，该保护不再需要，已整体移除。
# 注意：若未来回退为同步长调用模式，建议恢复此保护，否则重放会导致设备重复执行。


# ========== 异步任务执行（根治客户端超时杀进程+重放） ==========
# 实测单条"滴加"需要约 3 分钟，而客户端对单次工具调用的容忍时间有限（观察到
# 56 秒即强杀服务进程并自动重放同一指令，由幂等保护拦下，但实验被打断）。
# async_exec=True 时，execute_moves 在后台线程执行设备指令并立即返回 job_id，
# 客户端通过 get_execution_status(job_id) 轮询进度与结果，彻底避开超时问题。
JOB_STATE_FILE = os.path.join(LOG_DIR, "job_state.json")
MAX_JOB_RECORDS = 50
_jobs = {}
_jobs_lock = threading.Lock()


def _load_jobs():
    global _jobs
    try:
        with open(JOB_STATE_FILE, "r", encoding="utf-8") as f:
            _jobs = json.load(f)
    except Exception:
        _jobs = {}
    # 本进程刚启动：状态为 running 的任务必然已随上个进程死亡（被杀/崩溃）
    for j in _jobs.values():
        if isinstance(j, dict) and j.get("status") == "running":
            j["status"] = "aborted"
            j["result"] = "[WARN] 服务进程在任务执行期间被终止，任务实际状态未知"


_load_jobs()


def _persist_jobs():
    try:
        with open(JOB_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(_jobs, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logging.warning(f"任务状态保存失败: {e}")


def _job_snapshot(job_id):
    info = dict(_jobs.get(job_id, {}))
    info["job_id"] = job_id
    return info


def _run_job(job_id, move_list, mock):
    """在后台线程中执行设备指令（由 execute_moves 以 async_exec=True 启动）。"""
    motor = None
    try:
        def job_progress(step_index, total_steps, action, params):
            try:
                with _jobs_lock:
                    if job_id in _jobs:
                        _jobs[job_id]["progress"] = round((step_index + 1) / total_steps, 4)
                        _jobs[job_id]["current_step"] = f"第 {step_index + 1}/{total_steps} 步: {action}"
                _persist_jobs()
            except Exception as e:
                logging.warning(f"任务进度记录异常: {e}")

        if MotorController is None:
            raise ImportError("MotorController 未导入，请检查 LLM_2.py 是否存在。")
        motor = MotorController(mock=mock, pico_port=None if mock else select_pico_port(), progress_callback=job_progress)
        if not mock and motor.pico_ser is None:
            raise ConnectionError("未找到 Pico 串口，请检查连接。")
        motor.main_Control_auto(move_list)
        motor.Stop_Control()
        with _jobs_lock:
            if job_id in _jobs:
                if mock:
                    _jobs[job_id]["result"] = f"[OK] 模拟执行完成！共 {len(move_list)} 步。"
                else:
                    _jobs[job_id]["result"] = f"[OK] 真实执行完成！共 {len(move_list)} 步。已发送串口指令。"
                _jobs[job_id]["status"] = "completed"
        _persist_jobs()
        logging.info(f"任务 {job_id} 执行完成")
    except Exception as e:
        logging.error(f"任务 {job_id} 执行异常: {e}")
        try:
            if motor is not None:
                motor.Stop_Control()
        except Exception:
            pass
        with _jobs_lock:
            if job_id in _jobs:
                _jobs[job_id]["status"] = "failed"
                _jobs[job_id]["result"] = f"[ERR] 执行异常: {e}"
        _persist_jobs()


# ========== 加载药品布局 ==========
def load_reagents_from_excel(excel_path: str):
    if pd is None:
        return None
    try:
        df = pd.read_excel(excel_path, engine='openpyxl')
        required_cols = ['位置', '药品名称']
        if not all(col in df.columns for col in required_cols):
            logging.warning("Excel 缺少 '位置' 或 '药品名称' 列，使用默认布局。")
            return None

        layout = {}
        for _, row in df.iterrows():
            if pd.isna(row['药品名称']) or str(row['药品名称']).strip() == '':
                continue
            name = str(row['药品名称']).strip()
            pos = str(row['位置']).strip()
            try:
                x_str, y_str = pos.split(',')
                x = int(x_str)
                y = int(y_str)
            except:
                logging.warning(f"位置格式错误: {pos}，跳过该行")
                continue

            conc = row['浓度'] if '浓度' in df.columns and not pd.isna(row['浓度']) else None
            left = row['余量'] if '余量' in df.columns and not pd.isna(row['余量']) else None

            layout[name] = {
                "X": x,
                "Y": y,
                "Z": 5,
                "浓度": str(conc) if conc is not None else None,
                "余量": str(left) if left is not None else None
            }

        logging.info(f"从 Excel 读取到 {len(layout)} 种试剂。")
        return layout
    except Exception as e:
        logging.error(f"读取 Excel 失败: {e}")
        return None


EXCEL_PATH = os.path.join(SCRIPT_DIR, "drug_data.xlsx")
reagent_layout = load_reagents_from_excel(EXCEL_PATH)

if reagent_layout is None:
    reagent_layout = {
        "硝酸铅": {"X": 1, "Y": 2, "Z": 5},
        "碘化钾": {"X": 2, "Y": 2, "Z": 5},
        "标准铁": {"X": 3, "Y": 1, "Z": 3},
        "盐酸羟胺": {"X": 4, "Y": 1, "Z": 3},
    }
    logging.info("使用硬编码默认布局。")

MOCK_LAYOUT = {
    "reagents": reagent_layout,
    "特殊位置": {
        "清洗位": "CU",
        "废液位": "WA"
    },
    "坐标范围": {
        "X": [0, 6],
        "Y": [0, 8],
        "Z": [0, 5]
    }
}

# ========== FastMCP 初始化 ==========
mcp = FastMCP("Test-Chemistry-Robot")


# ---------- 工具1：查询布局 ----------
@mcp.tool()
def query_lab_layout() -> str:
    logging.info("工具 'query_lab_layout' 被调用")
    return json.dumps(MOCK_LAYOUT, ensure_ascii=False, indent=2)


# ---------- 工具2：执行流程（带精确进度回调） ----------
@mcp.tool()
async def execute_moves(move_list: list, confirm: bool = False, mock: bool = True, async_exec: bool = True, ctx: Context = None) -> str:
    """
    执行实验流程（通过串口发送指令到 Pico）。
    参数:
        move_list: 标准格式的流程列表
        confirm: 必须为 True 才会实际执行
        mock: True=模拟模式（不发送串口指令），False=真实串口
        async_exec: True=异步执行（立即返回 job_id，用 get_execution_status 轮询结果，
                    推荐——可彻底避免客户端因单条指令耗时长而超时杀进程+重放）
        ctx: FastMCP 上下文，用于报告进度
    返回:
        执行结果
    """
    logging.info(f"execute_moves 被调用，confirm={confirm}, mock={mock}")
    logging.info(f"接收到的 move_list: {json.dumps(move_list, ensure_ascii=False)}")

    # ---------- 1. 基础格式校验 ----------
    if not isinstance(move_list, list) or len(move_list) == 0:
        msg = "[ERR] 校验失败：move_list 不能为空或格式错误。"
        logging.warning(msg)
        return msg

    allowed_actions = ['启动', '添加', '滴加', '滴定', '清洗', '加水', 'UV', '振荡', '等待']
    allowed_movement_types = ['up', 'down', 'push', 'pull', 'water', 'wait']
    special_x_values = ['CU', 'WA']

    for idx, step in enumerate(move_list):
        if not isinstance(step, list) or len(step) < 7:
            msg = f"[ERR] 校验失败：第 {idx + 1} 步格式错误，长度不足 7。"
            logging.warning(msg)
            return msg

        action = step[0]
        x_val = step[1]
        y_val = step[2]
        z_val = step[3]
        move_type_or_volume = step[4]
        target_tube = step[5]
        wash_count = step[6]

        if action not in allowed_actions:
            msg = f"[ERR] 校验失败：第 {idx + 1} 步行动 '{action}' 不在允许列表中。"
            logging.warning(msg)
            return msg

        is_x_special = str(x_val).upper() in special_x_values
        if not is_x_special:
            try:
                x_int = int(x_val)
                if not (0 <= x_int <= 6):
                    msg = f"[ERR] 校验失败：第 {idx + 1} 步 X 坐标 {x_val} 超出范围 (0-6)。"
                    logging.warning(msg)
                    return msg
            except (ValueError, TypeError):
                msg = f"[ERR] 校验失败：第 {idx + 1} 步 X 坐标 '{x_val}' 既非数字也非 'CU'/'WA'。"
                logging.warning(msg)
                return msg

        try:
            y_int = int(y_val)
            if not (0 <= y_int <= 8):
                msg = f"[ERR] 校验失败：第 {idx + 1} 步 Y 坐标 {y_val} 超出范围 (0-8)。"
                logging.warning(msg)
                return msg
        except (ValueError, TypeError):
            msg = f"[ERR] 校验失败：第 {idx + 1} 步 Y 坐标 '{y_val}' 不是有效数字。"
            logging.warning(msg)
            return msg

        try:
            z_int = int(z_val)
            if not (0 <= z_int <= 5):
                msg = f"[ERR] 校验失败：第 {idx + 1} 步 Z 坐标 {z_val} 超出范围 (0-5)。"
                logging.warning(msg)
                return msg
        except (ValueError, TypeError):
            msg = f"[ERR] 校验失败：第 {idx + 1} 步 Z 坐标 '{z_val}' 不是有效数字。"
            logging.warning(msg)
            return msg

        is_movement_str = isinstance(move_type_or_volume, str) and move_type_or_volume in allowed_movement_types
        is_volume_num = isinstance(move_type_or_volume, (int, float))
        if not (is_movement_str or is_volume_num):
            msg = f"[ERR] 校验失败：第 {idx + 1} 步运动类型/体积 '{move_type_or_volume}' 格式错误。"
            logging.warning(msg)
            return msg
        if is_volume_num and (move_type_or_volume < 0 or move_type_or_volume > 10):
            msg = f"[ERR] 校验失败：第 {idx + 1} 步体积 {move_type_or_volume} ml 超出允许范围 (0-10)。"
            logging.warning(msg)
            return msg

        try:
            target_int = int(target_tube)
            if target_int < 0:
                msg = f"[ERR] 校验失败：第 {idx + 1} 步目标值 {target_tube} 不能为负数。"
                logging.warning(msg)
                return msg
        except (ValueError, TypeError):
            msg = f"[ERR] 校验失败：第 {idx + 1} 步目标值 '{target_tube}' 不是有效数字。"
            logging.warning(msg)
            return msg

        try:
            wash_int = int(wash_count)
            if not (0 <= wash_int <= 5):
                msg = f"[ERR] 校验失败：第 {idx + 1} 步清洗次数 {wash_count} 超出范围 (0-5)。"
                logging.warning(msg)
                return msg
        except (ValueError, TypeError):
            msg = f"[ERR] 校验失败：第 {idx + 1} 步清洗次数 '{wash_count}' 不是有效数字。"
            logging.warning(msg)
            return msg

    # ---------- 2. 确认标志 ----------
    if not confirm:
        msg = ("[STOP] 拦截：流程未执行。请将 confirm 设为 True 以确认执行。\n"
               "生成的流程如下（请人工复核）：\n" + json.dumps(move_list, ensure_ascii=False))
        logging.info("拦截执行，等待用户确认")
        return msg

    # ---------- 2.6 异步模式：后台线程执行，立即返回 job_id ----------
    if async_exec:
        with _jobs_lock:
            running_jobs = [k for k, v in _jobs.items() if v.get("status") == "running"]
        if running_jobs:
            return (f"[STOP] 拦截：已有异步任务在执行中（job_id={running_jobs[0]}），"
                    f"请先用 get_execution_status 轮询其结束后再提交新指令，避免双线程驱动同一设备。")
        job_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
        with _jobs_lock:
            _jobs[job_id] = {
                "status": "running",
                "move_list": move_list,
                "progress": 0.0,
                "current_step": "",
                "result": "",
                "start_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
            while len(_jobs) > MAX_JOB_RECORDS:
                oldest = min(_jobs, key=lambda k: _jobs[k].get("start_time", ""))
                _jobs.pop(oldest, None)
        _persist_jobs()
        threading.Thread(target=_run_job, args=(job_id, move_list, mock), daemon=True).start()
        logging.info(f"[OK] 异步任务已受理 job_id={job_id}")
        return (f"[OK] 任务已受理（异步执行中）job_id={job_id}，共 {len(move_list)} 步。\n"
                f"请调用 get_execution_status(job_id=\"{job_id}\") 轮询进度与结果；"
                f"status 为 completed/failed/aborted 表示已结束。")

    # ---------- 3. 执行（使用精确进度回调） ----------
    logging.info(f"[OK] 开始执行（mock={mock}）")

    # 用于在协程和线程之间传递进度的队列
    progress_queue = asyncio.Queue()

    # 缓存主事件循环引用（供线程中的进度回调使用，线程内 get_running_loop 会失败）
    loop = asyncio.get_running_loop()

    # 定义进度回调函数（将在 MotorController 的线程中被调用）
    def progress_callback(step_index, total_steps, action, params):
        """由 MotorController 在每一步执行前调用"""
        try:
            # 计算进度（0~1）
            progress = (step_index + 1) / total_steps
            message = f"执行第 {step_index + 1}/{total_steps} 步: {action}"
            # 将进度放入队列，供主协程消费（线程安全）
            asyncio.run_coroutine_threadsafe(
                progress_queue.put((progress, message)),
                loop
            )
        except Exception as e:
            logging.warning(f"进度回调异常: {e}")

    motor = None
    total_steps = len(move_list)
    try:
        if MotorController is None:
            raise ImportError("MotorController 未导入，请检查 LLM_2.py 是否存在。")

        # 实例化 MotorController，传入 progress_callback
        motor = MotorController(mock=mock, pico_port=None if mock else select_pico_port(), progress_callback=progress_callback)

        if not mock and motor.pico_ser is None:
            raise ConnectionError("未找到 Pico 串口，请检查连接。")

        # 在线程中执行阻塞的 main_Control_auto
        exec_task = asyncio.create_task(
            asyncio.to_thread(motor.main_Control_auto, move_list)
        )

        # 从队列中读取进度并报告，直到任务完成
        while not exec_task.done() or not progress_queue.empty():
            try:
                # 等待最多 5 秒，如果队列为空则继续循环检查任务状态
                progress, message = await asyncio.wait_for(progress_queue.get(), timeout=5.0)
                await ctx.report_progress(progress=progress, total=1.0, message=message)
                logging.info(f"进度报告: {progress * 100:.1f}% - {message}")
            except asyncio.TimeoutError:
                # 超时未收到新进度，检查任务是否还在运行
                if exec_task.done():
                    break
                # 发送一个保活通知（进度不变，仅刷新超时）
                await ctx.report_progress(
                    progress=min(0.95, (total_steps - 1) / total_steps if total_steps > 0 else 0.5),
                    total=1.0,
                    message="执行中，等待下一步..."
                )
                logging.info("保活进度通知已发送")

        # 检查任务是否有异常
        if exec_task.exception():
            raise exec_task.exception()

        motor.Stop_Control()

        if mock:
            result_msg = f"[OK] 模拟执行完成！共 {total_steps} 步。"
        else:
            result_msg = f"[OK] 真实执行完成！共 {total_steps} 步。已发送串口指令。"

        logging.info(result_msg)
        return result_msg

    except Exception as e:
        error_msg = f"[ERR] 执行异常: {str(e)}"
        logging.error(error_msg)
        if motor is not None:
            try:
                motor.Stop_Control()
            except:
                pass
        return error_msg
    finally:
        if motor is not None:
            del motor


# ---------- 工具3：查询异步任务状态 ----------
@mcp.tool()
def get_execution_status(job_id: str = "") -> str:
    """
    查询异步执行任务（execute_moves 以 async_exec=True 提交）的进度与结果。
    参数:
        job_id: 任务 ID（execute_moves 返回值中给出）；留空则返回最近任务列表。
    返回:
        任务状态 JSON（status: running/completed/failed/aborted）。
    """
    logging.info(f"工具 'get_execution_status' 被调用，job_id='{job_id}'")
    with _jobs_lock:
        if job_id:
            job = _job_snapshot(job_id)
            if not job.get("status"):
                return f"[ERR] 未找到任务 {job_id}"
            return json.dumps(job, ensure_ascii=False, indent=2)
        recent = [_job_snapshot(k) for k in
                  sorted(_jobs, key=lambda k: _jobs[k].get("start_time", ""), reverse=True)[:10]]
    return json.dumps(recent, ensure_ascii=False, indent=2)


# ========== 启动服务器 ==========
if __name__ == "__main__":
    logging.info("=== MCP 服务器就绪，等待连接 ===")
    mcp.run()