"""Observe a fixed whole-row camera using explicit per-tube ROIs.

Existing ResNet18 weights may require new labelled workstation images and validation.
This program records model suggestions; reviewed labels are deliberately left empty.
"""
import argparse
import csv
import json
import time
from pathlib import Path

from gradient import save_new, suggest_label, validate_plan


class ResNet18:
    def __init__(self, path):
        import torch
        from torchvision import models, transforms
        self.torch = torch
        checkpoint = torch.load(path, map_location='cpu', weights_only=True)
        names = checkpoint.get('class_names')
        required = ['0_before', '1_near_end', '2_after']
        if names != required or checkpoint.get('num_classes') != 3:
            raise ValueError(f'Unexpected checkpoint labels: {names}; expected {required}')
        self.model = models.resnet18(weights=None)
        self.model.fc = torch.nn.Linear(self.model.fc.in_features, 3)
        self.model.load_state_dict(checkpoint['model_state_dict'], strict=True)
        self.model.eval()
        self.transform = transforms.Compose([
            transforms.Resize((224, 224)), transforms.ToTensor(),
            transforms.Normalize([.485, .456, .406], [.229, .224, .225])])

    def predict(self, images):
        batch = self.torch.stack([self.transform(im.convert('RGB')) for im in images])
        with self.torch.inference_mode():
            return self.model(batch).softmax(dim=1).tolist()


def validate_rois(rois, slots, width, height):
    if set(rois) != set(map(str, slots)):
        raise ValueError('Assign exactly one ROI for each reaction tube')
    for slot, rect in rois.items():
        if len(rect) != 4 or any(isinstance(v, bool) or not isinstance(v, int) for v in rect):
            raise ValueError('ROI must contain four integer pixel coordinates')
        x, y, w, h = rect
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > width or y + h > height:
            raise ValueError(f'ROI {slot} is outside the camera frame')
    boxes = list(rois.items())
    for i, (a, (x, y, w, h)) in enumerate(boxes):
        for b, (xx, yy, ww, hh) in boxes[i + 1:]:
            if max(x, xx) < min(x+w, xx+ww) and max(y, yy) < min(y+h, yy+hh):
                raise ValueError(f'ROIs {a} and {b} overlap')


def main():
    parser = argparse.ArgumentParser(description='Timed ResNet18 observation after mixing and settling')
    parser.add_argument('plan'); parser.add_argument('--out-dir', required=True)
    parser.add_argument('--select-rois', action='store_true')
    args = parser.parse_args()
    plan = json.loads(Path(args.plan).read_text(encoding='utf-8'))
    validate_plan(plan)
    cfg = plan['config']['vision']
    camera_id = cfg['camera_id']
    if isinstance(camera_id, bool) or not isinstance(camera_id, int) or camera_id < 0:
        raise ValueError('Select and verify the external camera index first')
    duration = float(cfg['seconds'])
    if not 1 <= duration <= 120 or not 2 <= int(cfg['min_samples']) <= 10000:
        raise ValueError('Invalid observation duration or sample count')
    import cv2
    from PIL import Image
    cap = cv2.VideoCapture(camera_id, cv2.CAP_DSHOW)
    try:
        if not cap.isOpened():
            raise RuntimeError('Selected camera did not open')
        for _ in range(15):
            ok, frame = cap.read()
        if not ok:
            raise RuntimeError('No image from selected camera')
        slots = [row['slot'] for row in plan['rows']]
        rois = cfg['rois']
        if args.select_rois:
            rois = {str(slot): list(map(int, cv2.selectROI(f'Tube {slot}', frame, False))) for slot in slots}
            cv2.destroyAllWindows()
        validate_rois(rois, slots, frame.shape[1], frame.shape[0])
        out = Path(args.out_dir)
        out.mkdir(parents=True, exist_ok=False)
        save_new(out/'observation_metadata.json', dict(plan_id=plan['plan_id'], rois=rois,
                 camera_id=camera_id, model=cfg['model'], duration_seconds=duration,
                 note='Start only after row preparation, mixing and settling; no hardware state was inferred.'))
        model = ResNet18(cfg['model'])
        start = time.monotonic()
        samples, probabilities = [], {slot: [] for slot in slots}
        while True:
            elapsed = time.monotonic() - start
            if elapsed >= duration:
                break
            ok, frame = cap.read()
            if not ok:
                raise RuntimeError('Camera frame lost; discard this incomplete observation')
            images = []
            for slot in slots:
                x, y, w, h = rois[str(slot)]
                images.append(Image.fromarray(cv2.cvtColor(frame[y:y+h, x:x+w], cv2.COLOR_BGR2RGB)))
            result = model.predict(images)
            for slot, p in zip(slots, result):
                probabilities[slot].append(p)
                samples.append(dict(elapsed_s=elapsed, slot=slot, before=p[0], near_end=p[1], after=p[2]))
            if not cv2.imwrite(str(out/f'frame-{len(probabilities[slots[0]]):05}.jpg'), frame):
                raise IOError('Could not save observation image')
            time.sleep(.1)
        with (out/'probabilities.csv').open('x', newline='', encoding='utf-8-sig') as f:
            writer=csv.DictWriter(f, fieldnames=['elapsed_s','slot','before','near_end','after'])
            writer.writeheader(); writer.writerows(samples)
        with (out/'review.csv').open('x', newline='', encoding='utf-8-sig') as f:
            writer=csv.DictWriter(f, fieldnames=['plan_id','slot','model_suggestion','reviewed_label','reviewer','notes'])
            writer.writeheader()
            for slot in slots:
                writer.writerow(dict(plan_id=plan['plan_id'], slot=slot,
                   model_suggestion=suggest_label(probabilities[slot], int(cfg['min_samples']))))
        save_new(out/'completed.json', dict(plan_id=plan['plan_id'], samples_per_tube=len(probabilities[slots[0]])))
        print(f'Observation saved to {out}; fill reviewed_label and reviewer in review.csv.')
    finally:
        cap.release()
        cv2.destroyAllWindows()


if __name__ == '__main__':
    main()
