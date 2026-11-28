"""Generate an MCP configuration fragment; never edits WorkBuddy settings."""
import argparse
import json
import sys
from pathlib import Path


def main():
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--vision-python', type=Path, default=Path(sys.executable))
    args = parser.parse_args()
    vision = args.vision_python.resolve()
    if not vision.is_file():
        parser.error('视觉Python路径不存在')
    config = {'mcpServers': {'fe-edta-gradient': {
        'type': 'stdio', 'command': str(Path(sys.executable).resolve()),
        'args': ['-X', 'utf8', str(root / 'mcp_gradient.py')],
        'description': 'Fe–EDTA规划、软件演练与原ResNet18图像辅助分析',
        'env': {'PYTHONIOENCODING': 'utf-8', 'FE_EDTA_VISION_PYTHON': str(vision),
                'FE_EDTA_MODEL': str(root / 'models/baseline/fe_resnet18_v2.pth')}
    }}}
    dest = root / 'workbuddy.mcp.generated.json'
    dest.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'已生成 {dest}；请合并连接器条目，不覆盖其他连接器。')


if __name__ == '__main__':
    main()
