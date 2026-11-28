"""Build an ImageFolder dataset from reviewed capture batches."""
import argparse
import json
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
CLASSES = ('0_before', '1_near_end', '2_after')
SPLITS = ('train', 'val', 'test')


def valid_batch_name(name):
    return bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', name))


def prepare(labels_path, out):
    annotations = json.loads(labels_path.read_text(encoding='utf-8-sig'))
    batches = annotations['batches']
    if not batches or len({name.casefold() for name in batches}) != len(batches):
        raise ValueError('请先填写标注，且每个采集批次只能出现一次')
    items = []
    counts = {split: dict.fromkeys(CLASSES, 0) for split in SPLITS}
    for batch, review in batches.items():
        if not valid_batch_name(batch) or review['split'] not in SPLITS:
            raise ValueError(f'无效批次名或数据划分：{batch}')
        split = review['split']
        for slot, label in review['tubes'].items():
            if not re.fullmatch(r'[1-9][0-9]*', slot) or label not in CLASSES:
                raise ValueError(f'无效试管号或标签：{batch}/{slot}/{label}')
            tube = ROOT / 'data' / 'raw' / batch / f'tube-{slot}'
            images = sorted(tube.glob('frame-*.png'))
            meta = json.loads((tube / 'capture.json').read_text(encoding='utf-8'))
            if not images or len(images) != meta['frame_count']:
                raise ValueError(f'采集图像不完整：{tube}')
            counts[split][label] += len(images)
            items.extend((image, Path(split, label, batch, f'tube-{slot}', image.name)) for image in images)
    if not items:
        raise ValueError('没有已标注的试管图像')
    if out.exists():
        raise FileExistsError(f'数据集已存在，请使用新的输出目录：{out}')
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as temp:
        staging = Path(temp) / 'dataset'
        for split in SPLITS:
            for label in CLASSES:
                (staging / split / label).mkdir(parents=True)
        for image, relative in items:
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(image, destination)
        (staging / 'manifest.json').write_text(json.dumps(dict(counts=counts, batches=batches),
                                                          ensure_ascii=False, indent=2), encoding='utf-8')
        staging.rename(out)
    return counts


def main():
    parser = argparse.ArgumentParser(description='按采集批次划分人工标注的试管图像')
    parser.add_argument('--labels', type=Path, default=ROOT / 'data' / 'labels.json')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.labels, args.out), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
