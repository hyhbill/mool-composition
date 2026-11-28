# 智滴寻终——Fe–EDTA 梯度滴定与图像辅助判读系统

| 团队资料 | 内容 |
|---|---|
| 学校 | 上海交通大学 |
| 成员 | 韩郡琦、黄奕涵 |
| 指导教师 | 宋朝宇、宰建陶 |
| 队名（拟用） | 智滴寻终队 |

成员具体分工尚未指定。

![项目示意封面](assets/cover.svg)

面向智能化学实验挑战赛的WorkBuddy专家与Python MCP项目。用工作站向10支试管分组加入等量Fe试液和梯度EDTA，洗针后暂停等待人工添加指示剂，再用既有ResNet18辅助人工判断视觉变色区间。

本仓库是本项目自身实现。赛事[示例仓库](https://gitee.com/fingoq/llmcw-example)仅用于了解目录和展示方式，没有复制其参赛内容或实验结果。

## 作品组成

| 目录 | 内容 |
|---|---|
| `agent/` | WorkBuddy专用专家、流程技能、插件元数据 |
| `mcp/` | 5个规划分析MCP工具、分阶段实体控制程序、测试与原模型 |
| `docs/PROJECT.md` | 化学实验问题、方案、特点和能力边界 |
| `docs/CONFIG.md` | 环境安装、WorkBuddy配置、无硬件复现与实体入口 |
| `assets/` | 原创流程示意图、4张实拍原图及来源校验记录 |
| `docs/DEMO.md` | 实拍演示图集及图片说明 |
| `manifest.json` | 作品展示清单、团队资料与提交版本标签 |
| `scripts/` | 仓库自检和专家ZIP打包 |

## 实拍演示

![工作站反应管中的颜色差异](assets/photos/experiment-01-color-gradient.jpg)

参赛者提供的实验现场原图。查看[完整实拍图集](docs/DEMO.md)，包括工作站、反应管颜色、ROI采集界面和指示剂人工确认环节。照片用于展示装置与操作，不据此推定各管剂量或终点准确率。

## 无硬件复现

Windows PowerShell，进入仓库根目录：

```powershell
py -3.10 -m venv mcp/.venv
& ./mcp/.venv/Scripts/python.exe -m pip install -r mcp/requirements.txt
& ./mcp/.venv/Scripts/python.exe mcp/verify_submission.py
& ./mcp/.venv/Scripts/python.exe scripts/selfcheck.py
& ./mcp/.venv/Scripts/python.exe scripts/package_expert.py
```

`verify_submission.py`在临时目录运行61项测试、完整两阶段mock及MCP stdio交互，不打开串口或相机。已有验证记录位于 `mcp/validation/`，软件验证不能证明实体配液精度。纯结构自检只需标准库。

## 最新实验流程

Fe每管1mL，分两次各吸5mL，分别供1～5与6～10管；随后用水洗针3次，每次5mL。设备归位停止，等待人工向各管加入等量磺基水杨酸指示剂，本暂停环节不加酸。

本轮操作者明确回复“10 管的指示剂已加完，确认加 EDTA”后，才继续EDTA阶段。1～10管EDTA依次0.6～1.5mL，步长0.1mL；分三次吸4.0、5.0、1.5mL，每管一次排液。混匀3次、静置10秒后，由人移动相机逐管采集。

## MCP工具

| 工具 | 功能 |
|---|---|
| `gradient_get_setup` | 查看配置和模型环境 |
| `gradient_create_plan` | 生成体积和管位计划 |
| `gradient_mock_plan` | 模拟命令序列 |
| `gradient_classify_images` | 用原ResNet18分析已裁剪单管图片 |
| `gradient_assess_reviews` | 根据真实人工复核建议缩小视觉区间 |

这些MCP工具不直接控制机器。完整实体流程由WorkBuddy调用 `mcp/batch.py` 的分阶段CLI执行；不能把一次mock完成称为真实加液完成。未来细化梯度是待人工审核的新实验方案，不自动追加试剂。

## 证据与限制

原模型权重随仓库保存，未训练新模型。已完成软件测试、stdio测试和合成图片推理检查；尚未提供本次比赛场景的独立准确率数据。手工指示剂体积需额外计入容量，实际酸度和计量终点由实验验证。

仓库准备不触发真实实验。提交副本的现场验证标记为false，运行前需按真实装置核对。作品名称、队伍资料及实拍演示材料的补充状态见 `manifest.json` 和 [提交核对](docs/SUBMISSION.md)。

来源和授权说明见 [NOTICE.md](NOTICE.md)。厂家基础代码位于 `mcp/vendor/`，不作为本项目原创功能申报。
