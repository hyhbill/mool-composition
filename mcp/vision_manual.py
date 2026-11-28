"""Observe each tube with a manually positioned camera and the existing ResNet18."""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path

from gradient import save_new, suggest_label, validate_plan
from vision import ResNet18

ROOT = Path(__file__).resolve().parent
MODEL = ROOT / 'models' / 'baseline' / 'fe_resnet18_v2.pth'
LABELS = ('before', 'near_end', 'after')
ZH = dict(before='终点前', near_end='接近终点', after='颜色已过渡', uncertain='需人工复核')
WINDOW = 'Fe-EDTA | Space: select tube | Esc: finish'
ROI_WINDOW = 'Select liquid only | Enter: confirm | C: cancel'


def tube_result(row, probabilities):
    label = suggest_label(probabilities)
    means = [sum(p[i] for p in probabilities) / len(probabilities) for i in range(3)] if probabilities else None
    if (label == 'uncertain' and len(probabilities) >= 20 and means[1] >= .70
            and sum(p[1] >= .70 for p in probabilities) >= .8 * len(probabilities)):
        label = 'near_end'
    dose = row['transfers']['edta']
    return dict(slot=row['slot'], edta_ml=dose['target_ml'], predicted_edta_ml=dose['predicted_ml'],
                model_suggestion=label, frame_count=len(probabilities),
                mean_scores=dict(zip(LABELS, means)) if means is not None else None)


def endpoint_summary(results, complete):
    ordered = sorted(results, key=lambda row: row['predicted_edta_ml'])
    confident = [row for row in ordered if row['model_suggestion'] != 'uncertain']
    before = [row for row in confident if row['model_suggestion'] == 'before']
    after = [row for row in confident if row['model_suggestion'] == 'after']
    near = [row for row in confident if row['model_suggestion'] == 'near_end']
    summary = dict(status='needs_review', near_end_slots=[row['slot'] for row in near],
                   uncertain_slots=[row['slot'] for row in ordered if row['model_suggestion'] == 'uncertain'])
    if not complete:
        return dict(summary, reason='尚未观察全部管位')
    ranks = [LABELS.index(row['model_suggestion']) for row in confident]
    if ranks != sorted(ranks):
        return dict(summary, reason='颜色分类随 EDTA 加量出现反转')
    if not before or not after or before[-1]['predicted_edta_ml'] >= after[0]['predicted_edta_ml']:
        return dict(summary, reason='当前梯度缺少可区分的终点前和颜色已过渡两侧')
    return dict(summary, status='model_bracket',
                before_slot=before[-1]['slot'], after_slot=after[0]['slot'],
                nominal_edta_interval_ml=[before[-1]['edta_ml'], after[0]['edta_ml']])


def frame_from(cap):
    ok, frame = cap.read()
    if not ok or frame is None or not frame.size:
        raise RuntimeError('摄像头读帧失败，请检查连接后再观察此管')
    return frame


def choose_liquid(cv2, cap, slot):
    while True:
        frame = frame_from(cap)
        preview = frame.copy()
        cv2.putText(preview, f'Tube {slot} | Space to select liquid', (10, 28),
                    cv2.FONT_HERSHEY_SIMPLEX, .65, (255, 255, 255), 2, cv2.LINE_AA)
        cv2.imshow(WINDOW, preview)
        key = cv2.waitKey(20) & 255
        if key == 27 or cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
            return None
        if key == 32:
            rect = tuple(map(int, cv2.selectROI(ROI_WINDOW, frame, False)))
            cv2.destroyWindow(ROI_WINDOW)
            if rect[2] and rect[3]:
                return rect


def capture_tube(cv2, cap, rect):
    from PIL import Image

    x, y, w, h = rect
    images = []
    start = time.monotonic()
    next_sample = start
    while time.monotonic() - start < 10:
        frame = frame_from(cap)
        now = time.monotonic()
        if now >= next_sample:
            crop = frame[y:y + h, x:x + w]
            if crop.shape[:2] != (h, w):
                raise RuntimeError('画面尺寸在取帧过程中变化，请重新选择液体区域')
            images.append(Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)))
            next_sample = now + .4
        cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 255, 0), 2)
        cv2.putText(frame, 'Hold camera still', (10, 28), cv2.FONT_HERSHEY_SIMPLEX, .65, (255, 255, 255), 2)
        cv2.imshow(WINDOW, frame)
        if cv2.waitKey(1) & 255 == 27 or cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
            return None
    return images


def analyze_images(model, images):
    probabilities = []
    for start in range(0, len(images), 8):
        probabilities.extend(model.predict(images[start:start + 8]))
    return probabilities


def store_images(folder, slot, images, rect, row):
    tube = folder / f'tube-{slot}'
    tube.mkdir(exist_ok=False)
    for index, image in enumerate(images, 1):
        image.save(tube / f'frame-{index:03}.png')
    save_new(tube / 'capture.json', dict(slot=slot, frame_count=len(images), roi=rect,
                                        edta_ml=row.get('transfers', {}).get('edta', {}).get('target_ml')))


def main():
    parser = argparse.ArgumentParser(description='手动移动摄像头，逐管观察 Fe–EDTA 变色')
    parser.add_argument('plan', nargs='?', type=Path, help='本轮 EDTA 阶段生成的 plan.json')
    parser.add_argument('--camera', type=int, required=True, help='已核对的外接摄像头 OpenCV 索引')
    parser.add_argument('--model', type=Path, default=MODEL)
    parser.add_argument('--out-dir', type=Path)
    parser.add_argument('--collect', metavar='BATCH', help='以独立批次名保存选中的液体图像')
    parser.add_argument('--capture-only', action='store_true', help='只采集，跳过模型推理')
    parser.add_argument('--tubes', type=int, default=10, help='无加样计划时的采集管数')
    args = parser.parse_args()
    from prepare_dataset import valid_batch_name

    if args.capture_only and not args.collect:
        parser.error('--capture-only 需要同时指定 --collect 批次名')
    if not args.capture_only and args.plan is None:
        parser.error('判读需要提供 EDTA 阶段的 plan.json')
    if args.tubes < 1 or (args.collect and not valid_batch_name(args.collect)):
        parser.error('管数必须为正整数，采集批次名须使用英文字母、数字、短横线或下划线')
    plan = None
    rows = [dict(slot=slot) for slot in range(1, args.tubes + 1)]
    if args.plan:
        plan = json.loads(args.plan.read_text(encoding='utf-8-sig'))
        validate_plan(plan)
        rows = plan['rows']
        if not all('edta' in row['transfers'] for row in rows):
            parser.error('请选择包含 EDTA 各管加量的计划')
    if args.camera < 0:
        parser.error('摄像头索引必须为非负整数')

    import cv2

    cap = cv2.VideoCapture(args.camera, cv2.CAP_DSHOW)
    try:
        if not cap.isOpened():
            raise RuntimeError(f'摄像头索引 {args.camera} 无法打开')
        frame_from(cap)
        model = None if args.capture_only else ResNet18(args.model)
        raw = ROOT / 'data' / 'raw' / args.collect if args.collect else None
        if raw:
            raw.mkdir(parents=True, exist_ok=False)
            save_new(raw / 'batch.json', dict(batch=args.collect, camera=args.camera,
                                               plan_id=plan['plan_id'] if plan else None))
            if plan:
                save_new(raw / 'plan.json', plan)
            print(f'采集图像将保存到 {raw}', flush=True)
        out = None
        if model:
            out = args.out_dir or ROOT / 'runs' / 'analysis' / datetime.now().strftime('vision-%Y%m%d-%H%M%S-%f')
            out.mkdir(parents=True, exist_ok=False)
            save_new(out / 'plan.json', plan)
        results = []
        for row in rows:
            slot = row['slot']
            dose = row['transfers']['edta']['target_ml'] if plan else None
            detail = f'（EDTA {dose:g} mL）' if dose is not None else ''
            print(f'请对准软件第 {slot} 管{detail}，在预览窗口按空格，框选液体并按 Enter。', flush=True)
            rect = choose_liquid(cv2, cap, slot)
            if rect is None:
                break
            images = capture_tube(cv2, cap, rect)
            if images is None:
                break
            if raw:
                store_images(raw, slot, images, rect, row)
                print(f'第 {slot} 管已保存 {len(images)} 帧', flush=True)
            if args.capture_only:
                continue
            probabilities = analyze_images(model, images)
            result = tube_result(row, probabilities)
            save_new(out / f'tube-{slot}.json', dict(plan_id=plan['plan_id'], roi=rect,
                                                     probabilities=probabilities, **result))
            results.append(result)
            print(f'第 {slot} 管 · {ZH[result["model_suggestion"]]} · {result["frame_count"]} 帧', flush=True)
        if args.capture_only:
            return
        summary = endpoint_summary(results, len(results) == len(rows))
        save_new(out / 'summary.json', dict(plan_id=plan['plan_id'], camera=args.camera,
                                             model=str(args.model), results=results, **summary))
        if summary['status'] == 'model_bracket':
            lo, hi = summary['nominal_edta_interval_ml']
            print(f'模型建议复核的变色区间为 {lo:g}～{hi:g} mL EDTA。', flush=True)
        else:
            print(f'请人工复核。{summary["reason"]}。', flush=True)
        print(f'逐管结果与汇总已保存到 {out}', flush=True)
    finally:
        cap.release()
        cv2.destroyAllWindows()


if __name__ == '__main__':
    main()
