"""Single software-position check using the shared positioning executor."""
from __future__ import annotations

import argparse
import json

from positioning_batch import main as run_positions


def main():
    parser = argparse.ArgumentParser(description='单个软件管位定位检查')
    parser.add_argument('--port', default='COM8')
    parser.add_argument('--tube', default='1', help='软件管位编号，软件1号对应机架实物15号')
    args = parser.parse_args()
    return run_positions(['--port', args.port, '--tubes', args.tube])


if __name__ == '__main__':
    print(json.dumps(main(), ensure_ascii=False, indent=2))
