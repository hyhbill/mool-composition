# WorkBuddy 专家

角色入口为 `.codebuddy-plugin/plugin.json`，技能位于 `skills/mool-fe-edta-workflow/`。
在仓库根目录运行 `python scripts/package_expert.py`，将生成的 `dist/mool-fe-edta.zip` 导入WorkBuddy。
专家包和Python依赖分别安装，连接器配置见 [配置说明](../docs/CONFIG.md)。对话时说明本仓库 `mcp` 文件夹的实际绝对路径。

示例请求：“读取本仓库配置，展示十管Fe–EDTA完整流程，先运行verify_submission.py进行软件演练，不连接设备。”

实体流程由batch.py执行；规划MCP不直接驱动设备。专家中保留了必须等待本批次人工加指示剂确认的环节。图像分类沿用原模型，结果需人工复核。
插件结构和头像来自既有厂家专家包，流程说明为本项目编写。当前专家名称mool-fe-edta，与原mlabs-chemist不同。
