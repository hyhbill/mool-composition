"""Run existing image model in its existing Python environment, with no camera IO."""
import json
import sys
from pathlib import Path
from PIL import Image
from vision import ResNet18


def main():
    request = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
    model = ResNet18(request['model'])
    rows = []
    for item in request['images']:
        with Image.open(item['path']) as image:
            probabilities = model.predict([image])[0]
        label = ['before', 'near_end', 'after'][max(range(3), key=lambda i: probabilities[i])]
        rows.append(dict(plan_id=request['plan_id'], slot=item['slot'], image=item['path'],
                         probabilities=dict(zip(['before', 'near_end', 'after'], probabilities)),
                         single_frame_label=label, model_suggestion='uncertain',
                         reviewed_label='', reviewer=''))
    result = dict(rows=rows, sustained_endpoint_verified=False,
                  notice='单帧分类仅供参考；未进行10秒持续观察，人工复核字段为空。原图场景性能不能代表新容器准确率。')
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode('utf-8'))


if __name__ == '__main__':
    main()
