# MLabs 元素化学工作站 · 自动化控制

一个面向 **MLabs 元素化学工作站** 的 Python 控制程序，支持通过 **MCP（Model Context Protocol）** 协议接入 AI 助手（如 WorkBuddy），实现自然语言驱动的化学实验自动化；也支持独立脚本方式直接调用电机控制器执行实验流程。

程序支持 **手动指定 Pico 串口**，因而不仅可以连接真实硬件，还能通过虚拟串口对（如 com0com、VSPD）**连接串口模拟软件**，在不接硬件的情况下完成联调与测试。

---

## 目录

- [功能简介](#功能简介)
- [项目结构](#项目结构)
- [环境要求](#环境要求)
- [安装步骤](#安装步骤)
- [硬件连接](#硬件连接)
- [模拟软件联调](#模拟软件联调)
- [配置说明](#配置说明)
- [使用方式](#使用方式)
  - [1. MCP 服务模式（推荐）](#1-mcp-服务模式推荐)
  - [2. 独立脚本模式](#2-独立脚本模式)
- [move_list 指令格式](#move_list-指令格式)
- [MCP 工具说明](#mcp-工具说明)
- [日志与任务状态](#日志与任务状态)
- [常见问题排查](#常见问题排查)

---

## 功能简介

- 🧪 **实验流程自动化**：按顺序执行 `move_list`，完成添加、滴加、滴定、清洗、加水、UV 采集、振荡、等待等操作。
- 🤖 **AI 助手接入**：通过 MCP 协议暴露 `query_lab_layout`、`execute_moves`、`get_execution_status` 三个工具，让 AI 可以查询药品布局并下发实验流程。
- ⚡ **异步任务执行**：长时间指令（例如单条「滴加」需约 3 分钟）可在后台线程执行，立即返回 `job_id`，客户端通过轮询获取进度，避免超时被强杀或重放。
- 🎯 **精确进度回调**：`MotorController` 支持 `progress_callback`，可实时上报每一步的执行状态。
- 📋 **药品布局管理**：从 `drug_data.xlsx` 读取试剂位置（X, Y, Z）、浓度、余量等信息。
- 🔌 **串口灵活指定**：支持手动传入 Pico 串口号（如 `COM33`），也支持按描述关键字或全部串口 GRIP 握手自动探测。
- 🧪 **支持模拟软件**：通过虚拟串口对连接串口模拟器，实现无硬件调试。

---

## 项目结构

```text
LLM_UV/
├── main.py                     # 独立脚本入口（无 MCP，直接执行 move_list）
├── mcp_MCEW.py                 # MCP 服务主程序（对外暴露 3 个工具）
├── drug_data.xlsx              # 药品布局数据（位置、浓度、余量）
├── requirement.txt             # Python 依赖清单
├── devices/
│   ├── LLM_2.py                # 电机控制器（核心驱动，支持进度回调 / pico_port 指定）
│   ├── linear_ccd.py           # CCD 光谱控制（如需光谱功能请保留）
│   └── Find_COM.py             # 串口自动查找工具
├── logging/                    # 运行时自动创建
│   ├── mcp_test.log            # MCP 服务运行日志
│   ├── mcp_started.txt         # 最近一次启动信息
│   └── job_state.json          # 异步任务状态持久化
└── data/                       # 运行时自动创建，存放实验日志
    └── YYYY-MM-DD_HH_MM_SS_log.txt
```

---

## 环境要求

| 项目 | 要求 |
|------|------|
| 操作系统 | Windows 10/11、Linux（串口名不同） |
| Python | 3.9 及以上 |
| 硬件 | MLabs 元素化学工作站（Pico 主控 + 电机驱动 + 注射泵） |
| 驱动 | CH340 / USB 串口驱动（视设备而定） |

**Python 主要依赖**：

- `fastmcp` — MCP 服务框架
- `pyserial` — 串口通信
- `PySide6` — Qt 信号槽（`MotorController` 内部使用）
- `pandas` + `openpyxl` — 读取 `drug_data.xlsx`（可选）

---

## 安装步骤

### 1. 获取代码

```bash
git clone http://git.mools.net/moolsnet/llw_mcp.git LLM_UV
cd LLM_UV
```

或直接从内部仓库下载 ZIP 解压。

### 2. 创建虚拟环境并安装依赖

```bash
# 创建虚拟环境
python -m venv .venv

# 激活（Windows）
.venv\Scripts\activate

# 激活（Linux / macOS）
source .venv/bin/activate

# 安装依赖（国内镜像）
pip install -r requirement.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 3. 验证运行

```bash
python mcp_MCEW.py
```

若日志目录 `logging/` 下出现 `mcp_started.txt` 且控制台无报错，说明环境就绪。

---

## 硬件连接

1. 用 USB 线将 MLabs 工作站 Pico 主控板连接到上位机。
2. 打开「设备管理器」（Windows）或 `ls /dev/tty*`（Linux）确认串口号：
   - Windows 常见：`COM3`、`COM33` 等
   - Linux 常见：`/dev/ttyACM0`、`/dev/ttyUSB0`
3. 记录该串口号，稍后用于配置。

> ⚠️ 若使用 `com0com` 等虚拟串口对，端口描述可能不含关键字，程序会回退到逐口 GRIP 握手探测。

---

## 模拟软件联调

在没有真实硬件、或需要离线演练实验流程时，可以通过 **手动指定串口** 将程序连接到串口模拟软件（例如 com0com、Virtual Serial Port Driver、串口调试助手等）。

### 原理

虚拟串口对会创建两个互通的端口，例如：

```
COM33 <── 虚拟串口对 ──> COM34
   │                        │
   │                        └── 串口模拟软件监听此端口，
   │                            收到 GRIP / VIAL / Z / TC 等指令后，
   │                            按协议回复 "Mlabs ... END" 模拟真实 Pico。
   │
   └── 本程序连接此端口（在代码中手动指定 pico_port='COM33'）
```

### 使用步骤

#### 1. 创建虚拟串口对

- 使用 [com0com](https://sourceforge.net/projects/com0com/) 或 VSPD 创建一对虚拟串口，例如 `COM33` ↔ `COM34`。
- 记住这两个端口号。

#### 2. 启动串口模拟软件

- 打开串口调试助手 / 自定义模拟器，**监听虚拟串口对的另一端**（例如 `COM34`）。
- 波特率设置为 `115200`（与 `LLM_2.py` 中一致）。
- 配置模拟器对以下指令进行应答：
  - `GRIP` → 返回包含 `Mlabs` 的字符串（例如 `Mlabs Pico V1.0 END`），用于握手识别
  - `ENABLE` / `STOP` / `RE` / `PZ` → 返回以 `END` 结尾的确认
  - `VIAL|x,y` / `CU|y` / `WA|y` / `UV|y` / `Z|z` / `TC|push` / `TC|pull` / `WATER|1` → 返回以 `END` 结尾的完成确认

> 💡 最小可用模拟器只需保证 `GRIP` 应答包含 `Mlabs`、其余指令应答包含 `END` 即可被程序正常识别。

#### 3. 手动指定端口

在 **`main.py`** 或 **`mcp_MCEW.py`** 中将端口指定为虚拟串口对中连接本程序的一端：

```python
# main.py
scheduler = ExperimentScheduler(
    mock=False,
    pico_port="COM33",   # ← 指向虚拟串口对的本端
)
```

```python
# mcp_MCEW.py 中的 _run_job 或同步执行分支
motor = MotorController(mock=False, pico_port="COM33", progress_callback=job_progress)
```

#### 4. 运行并观察

- 启动本程序（`python main.py` 或 `python mcp_MCEW.py`）。
- 模拟软件端应能看到程序发送的指令序列，并作出应答。
- 本程序控制台会打印每一步的进度，等同于真实硬件执行。

### 注意事项

- **务必使用手动指定端口**：自动查找逻辑依赖串口描述含 `ACM` 或 `串行设备` 关键字，或通过 GRIP 握手识别；若模拟器未实现握手或虚拟串口描述不符，自动查找会失败。
- **避免端口占用**：模拟软件与本程序必须各占虚拟串口对的一端，不能同时打开同一端口。
- **协议对齐**：模拟器必须回复以 `END` 结尾的应答，否则 `Send_and_Receive_Messages` 会阻塞直到 20 秒超时。
- **无需修改 `mock` 参数**：连接模拟软件时 `mock=False`，因为指令需要真正走串口；`mock=True` 则完全不打开串口（纯内部模拟），两者用途不同：
  - `mock=True` — 不打开任何串口，仅在程序内走逻辑（最快，但不验证串口协议）。
  - `mock=False + pico_port=虚拟串口` — 真实走串口协议，联调模拟软件（推荐用于协议验证）。

---

## 配置说明

### 1. 指定 Pico 串口

**方式 A：在 `mcp_MCEW.py` 中硬编码（当前默认）**

```python
motor = MotorController(mock=mock, pico_port='COM33', progress_callback=job_progress)
```

**方式 B：在 `main.py` 中传入**

```python
scheduler = ExperimentScheduler(
    mock=False,
    pico_port="COM33",
)
```

**方式 C：`pico_port=None` 时自动查找**（见 `LLM_2.py` 的 `Find_COM` 逻辑，适合真实硬件）。

### 2. 药品布局 `drug_data.xlsx`

Excel 需包含以下列（至少前两列）：

| 位置 | 药品名称 | 浓度 | 余量 |
|------|---------|------|------|
| 1,2  | 硝酸铅  | 0.1  | 50   |
| 2,2  | 碘化钾  | 2    | 50   |

- `位置` 格式：`X,Y`（整数），Z 坐标默认 5。
- 若文件缺失，程序将回退到硬编码的默认布局。

### 3. WorkBuddy MCP 配置

在用户级配置文件 `C:/Users/<用户名>/.workbuddy/mcp.json` 中添加：

```json
{
  "mcpServers": {
    "mlabs-chemist": {
      "type": "stdio",
      "command": "<项目目录>/.venv/Scripts/python.exe",
      "args": ["<项目目录>/mcp_MCEW.py"],
      "description": "MLabs 元素化学工作站 - 63种试剂库 + 串口控制",
      "env": {
        "PYTHONIOENCODING": "utf-8"
      },
      "disabled": false
    }
  }
}
```

> ⚠️ JSON 中所有路径必须使用 `/` 作为分隔符，不能用 `\`。

保存后完全重启 WorkBuddy，在「连接器 → 自定义连接器」中信任并启用 `mlabs-chemist`。

---

## 使用方式

### 1. MCP 服务模式（推荐）

#### 启动服务

**由 WorkBuddy 自动拉起**（通过上面配置的 `mcp.json`），无需手动运行。

**手动调试启动**：

```bash
python mcp_MCEW.py
```

#### 与 AI 对话示例

```text
用户：查询当前实验台药品布局
AI：调用 query_lab_layout，返回 63 种试剂的坐标。

用户：帮我设计黄金雨实验的流程：用 Pb(NO3)2(0.1) 和 KI(2)，1 号试管，各取 1ml
AI：生成 move_list，展示并等待人工复核。

用户：确认执行，使用真实硬件模式
AI：调用 execute_moves(..., confirm=True, mock=False, async_exec=True)，返回 job_id。

用户：查询任务状态 job_id=20260827_143022_abc123
AI：调用 get_execution_status，返回实时进度与最终结果。
```

#### 参数速查

| 参数 | 说明 | 默认值 |
|------|------|--------|
| `confirm` | 必须为 `True` 才实际下发指令（防止误触发） | `False` |
| `mock` | `True` = 模拟执行（不打开串口） | `True` |
| `async_exec` | `True` = 后台异步执行、立即返回 `job_id` | `True` |

> 💡 想联调串口模拟软件：设 `mock=False` 并在 `pico_port` 中指定虚拟串口。

### 2. 独立脚本模式

适用于调试和无人值守的固定流程。编辑 `main.py`：

```python
move_list_1 = [
    ['滴加', 1, 2, 5, 0.8, 4, 0],   # 盐酸羟胺
]

tasks = [move_list_1]

scheduler = ExperimentScheduler(
    mock=False,
    pico_port="COM33",   # 真实硬件或虚拟串口（模拟软件联调）
)

try:
    scheduler.run(tasks)
finally:
    scheduler.cleanup()
```

---

## move_list 指令格式

每一步为长度 ≥ 7 的列表：

```python
['行动', X, Y, Z, 运动类型/体积, 目标试管编号, 清洗次数]
```

| 字段 | 说明 | 取值范围                                                             |
|------|------|------------------------------------------------------------------|
| **行动** | 操作类型 | `启动` / `添加` / `滴加` / `滴定` / `清洗` / `加水` / `UV` / `振荡` / `等待`     |
| **X** | 药品 X 坐标或特殊指令 | `0–6` / `'CU'`（试管位） / `'WA'`（废液位）                                |
| **Y** | 药品 Y 坐标 | `0–8`                                                            |
| **Z** | Z 轴高度 | `0–5`                                                            |
| **运动类型/体积** | 运动指令或抽拉体积（ml） | `'up'`/`'down'`/`'push'`/`'pull'`/`'water'`/`'wait'` / 数字 `0–10` |
| **目标试管编号** | 目标试管（振荡时为次数，等待时为秒数） | `0–8`                                                            |
| **清洗次数** | 循环清洗次数 | `0–5`                                                            |

### 示例

```python
# 加入 1 ml 盐酸羟胺到 4 号试管
['滴加', 1, 2, 5, 1, 4, 0]

# 振荡 5 次
['振荡', 1, 5, 2, 5, 5, 0]

# 等待 120 秒
['等待', 1, 5, 0, 0, 120, 0]
```

---

## MCP 工具说明

### `query_lab_layout()`

返回当前实验台布局 JSON，包含：

- `reagents` — 各试剂的 `X`、`Y`、`Z`、`浓度`、`余量`
- `特殊位置` — 清洗位 / 废液位的映射
- `坐标范围` — X/Y/Z 的合法区间

### `execute_moves(move_list, confirm, mock, async_exec, ctx)`

校验并执行流程。`async_exec=True` 时立即返回 `job_id`。执行结果可通过 `get_execution_status` 轮询。

**返回示例**：

```text
[OK] 任务已受理（异步执行中）job_id=20260827_143022_abc123，共 3 步。
请调用 get_execution_status(job_id="20260827_143022_abc123") 轮询进度与结果。
```

### `get_execution_status(job_id)`

返回任务状态 JSON：

| 字段 | 说明 |
|------|------|
| `status` | `running` / `completed` / `failed` / `aborted` |
| `progress` | 0.0 – 1.0 |
| `current_step` | 当前步骤描述，例如「第 2/3 步: 滴加」 |
| `result` | 完成或失败信息 |
| `start_time` | 任务开始时间 |

若 `job_id` 留空，则返回最近 10 条任务列表。

---

## 日志与任务状态

| 路径 | 内容 |
|------|------|
| `logging/mcp_test.log` | MCP 服务运行日志（工具调用、校验结果、异常） |
| `logging/mcp_started.txt` | 服务最近一次启动信息（PID、路径、时间） |
| `logging/job_state.json` | 异步任务持久化状态（进程重启后 `running` 会标记为 `aborted`） |
| `data/YYYY-MM-DD_HH_MM_SS_log.txt` | 每次实验开始后生成的操作日志（由 `MotorController` 内部创建） |

---

## 常见问题排查

| 问题 | 可能原因 | 解决方法 |
|------|----------|----------|
| MCP 服务状态为红色 | 路径错误或依赖缺失 | 检查 `mcp.json` 路径是否使用 `/`；确认 `fastmcp` 已安装 |
| `pandas` 导入失败 | 未安装 pandas | `pip install pandas openpyxl` |
| 找不到 `LLM_2.py` | 模块路径问题 | 确保 `devices/` 目录与 `mcp_MCEW.py` 同级 |
| 串口连接失败（真实硬件） | 端口错误 / 被占用 / 驱动缺失 | 检查 USB 连接；确认 CH340 驱动；更换端口号 |
| 串口连接失败（模拟软件） | 未指定虚拟串口 / 端口被占用 / 未实现 GRIP 应答 | 手动指定 `pico_port` 为虚拟串口本端；确认模拟器另一端已打开；确保握手应答含 `Mlabs` |
| 指定端口后仍连不上 | 自动回退到逐口探测，误连了别的串口 | 在 `main.py` / `mcp_MCEW.py` 中明确写死 `pico_port`，并关闭其他无关串口程序 |
| 模拟软件不响应 | 波特率不对 / 未回复 `END` | 波特率改为 `115200`；确保所有指令应答以 `END` 结尾 |
| `pico_port` 指定无效 | 端口号写错 | 用「设备管理器」再次确认；或改为 `None` 自动探测 |
| 药品列表只有 4 种 | `drug_data.xlsx` 未找到或列名不符 | 确认文件与 `mcp_MCEW.py` 同级，且包含 `位置`、`药品名称` 列 |
| 任务超时被杀 | 使用同步执行模式 | 使用 `async_exec=True` 异步模式 |
| 编码错误（GBK） | Windows 默认编码 | 已在代码中强制 `sys.stdout` 为 UTF-8；如仍报错设置 `PYTHONIOENCODING=utf-8` |
| 异步任务被标记 `aborted` | 服务进程在任务中崩溃或被重启 | 检查 `mcp_test.log`；重新提交任务 |
| 提示「已有异步任务在执行」 | 上一任务未结束即提交新任务 | 先 `get_execution_status` 确认结束后再提交 |

---

## 相关文档

- 📘 [`配置完整指南.md`](./配置完整指南.md) — WorkBuddy 端到端配置与专家包安装
- 🧩 `devices/LLM_2.py` — 电机控制器详细注释与指令表
- 🔬 `devices/linear_ccd.py` — CCD 光谱采集接口

---

## 许可与致谢

Copyright © 2025 慕乐网络科技（大连）有限公司 · [www.mools.net](http://www.mools.net)

如有问题请联系：`moolsnet@126.com`