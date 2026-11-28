# mool-composition：Fe–EDTA 梯度滴定与MCP项目

Python项目，配套WorkBuddy专家包。10支试管等量Fe、梯度EDTA，Fe后洗针并暂停等待人工添加指示剂，沿用原ResNet18辅助判断视觉变色区间。

## 组成

| 入口 | 用途 |
|---|---|
| `mcp_gradient.py` | FastMCP stdio服务器，5个规划、mock和分析工具，不打开串口 |
| `batch.py`、`controller.py`、`gradient.py` | 两阶段运行、串口执行、体积与分组校验 |
| `config.ten_tubes.json` | 当前实验参数；现场验证标记在提交副本中重置为false |
| `vision_manual.py`、`vision.py` | 人工移动相机、逐管采集并用原模型分析 |
| `models/baseline/fe_resnet18_v2.pth` | 原ResNet18三分类权重 |
| `prepare_dataset.py`、`train_resnet18.py` | 未来采集后训练的可选入口，当前不用 |
| `vendor/mlabs_mcp/` | 当前安装的厂家基础Python MCP源码与试剂表示例 |
| `verify_submission.py` | 两阶段mock、人工断点和MCP stdio验收，不连接设备 |

## 安装与连接WorkBuddy

在Windows PowerShell进入解压后的项目目录。核心环境使用Python 3.10以上，本机验收版本见validation/软件验证记录.json。

```powershell
py -3.10 -m venv .venv
& ./.venv/Scripts/python.exe -m pip install -r requirements.txt
& ./.venv/Scripts/python.exe configure_workbuddy.py
& ./.venv/Scripts/python.exe verify_submission.py
```

`configure_workbuddy.py` 生成 `workbuddy.mcp.generated.json`，其中含该电脑的绝对路径。把其中 `fe-edta-gradient` 条目合并到WorkBuddy的MCP设置，保留其他连接器，然后重新加载。脚本不改动WorkBuddy设置、不启动设备。

需要图像推理时可在同一环境安装 `requirements-vision.txt`。也可使用单独的视觉Python环境，并重新生成配置：

```powershell
& ./.venv/Scripts/python.exe configure_workbuddy.py --vision-python '视觉环境python.exe的绝对路径'
```

原机器控制与视觉使用两个Python环境，详见验证记录；安装其他版本组合需重新验收。权重随项目携带，无需重新训练。使用图像工具前，视觉环境须安装torch、torchvision、Pillow；相机采集还需opencv-python。

## 实验运行

完整操作见 [操作指南](docs/操作指南.md)。先mock，真实运行读取现场核对与标定结果。Fe结束必须等待本批次人工指示剂确认，然后同批次运行EDTA，禁止用旧批次或超时自动续跑。

厂家MCP可以在独立环境安装 `vendor/mlabs_mcp/requirements.txt`，以 `vendor/mlabs_mcp/mcp_MCEW.py` 为stdio入口；本次十管分组实验仍使用batch.py，不交给厂家的execute_moves。不要同时打开两个实体控制程序。

## 复核和提交

`validation/`保存本次软件验证结论。`source_manifest.json`记录源文件指纹，`FILE_MANIFEST.json`记录提交文件指纹。原始来源及限制见 [来源与改动](docs/来源与改动.md)。本包未包含真实批次原图与实验准确率报告，不能据此声称达到某一终点精度。
