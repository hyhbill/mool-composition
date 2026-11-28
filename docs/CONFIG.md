# 安装与配置

## 核心环境

已在Windows与Python3.10.11的既有环境完成核心软件验证。FastMCP4.1.0、MCP2.3.0、pyserial3.5由mcp/requirements.txt固定。安装与mock复现见仓库首页。真实控制面向Windows COM端口；不声称已验证其他系统的硬件连接。

## 导入WorkBuddy专家

1. 仓库根目录运行 `python scripts/package_expert.py`。
2. 将生成的 `dist/mool-fe-edta.zip` 导入WorkBuddy专家管理。
3. 为MCP创建环境后运行：

```powershell
& ./mcp/.venv/Scripts/python.exe mcp/configure_workbuddy.py
```

脚本生成mcp/workbuddy.mcp.generated.json；把其中fe-edta-gradient条目合并到WorkBuddy的MCP设置，保留其他条目后重新加载。生成器不会修改WorkBuddy配置。启动入口也可直接使用 `python mcp/src/server.py`，服务器通过stdio通信。

## 图像环境

原权重位于mcp/models/baseline/fe_resnet18_v2.pth，SHA256见mcp/validation/软件验证记录.json。可在核心环境安装mcp/requirements-vision.txt，或使用已安装torch、torchvision、Pillow、opencv-python的独立视觉环境：

```powershell
& ./mcp/.venv/Scripts/python.exe mcp/configure_workbuddy.py --vision-python '视觉环境python.exe的绝对路径'
```

已有视觉环境版本和合成图片测试见mcp/validation/model_smoke.json。环境变量FE_EDTA_VISION_PYTHON和FE_EDTA_MODEL可覆盖解释器和模型位置。.env.example仅说明变量，程序不自动加载.env。模型已经包含，不用重新训练。

## 现场运行

完整步骤见 [十管操作指南](../mcp/docs/操作指南.md)。从mcp目录调用batch.py：先Fe阶段，等本批次操作者指示剂确认，再确认并启动同批次EDTA。配置文件为mcp/config.ten_tubes.json。软件管位、实际容量、出液标定与化学条件由现场核对后填写，不为绕过报错而修改验证标记。

摄像头索引按实际画面核对，不将原设备索引1视为新电脑固定值。判读时提供本轮EDTA计划路径，由人移动相机并选择ROI。每次新采集使用新批次名。

## 常见问题

- 无设备也可以运行verify_submission.py和MCP规划工具，不需连接串口。
- 图片工具找不到依赖：检查配置生成时选择的视觉解释器，而不只是系统PATH里的python。
- 串口被占用：核对是否存在另一个真实控制进程，不直接删锁续跑。
- 初始化超时或加液中断：读取该批次日志并核对实物液量，禁止自动重发。
- 模型建议反序或缺少前后两侧：输出需复核，不报告已获得精确终点。

## 厂家代码

mcp/vendor/mlabs_mcp为当前安装的厂家基础代码及既有修改，默认自定义MCP无需导入它。需要使用厂家通用服务器时单独安装其requirements.txt并启动mcp_MCEW.py。不要同时运行两个实体控制入口。本十管分组流程不转成厂家的execute_moves。
