"""Fine-tune the existing three-class ResNet18 on reviewed competition images."""
import argparse
import json
from datetime import datetime
from pathlib import Path

import torch
from torch import nn
from torch.utils.data import DataLoader
from torchvision.datasets import ImageFolder

from gradient import save_new
from prepare_dataset import CLASSES
from vision import ResNet18
from vision_manual import MODEL, ROOT


def evaluate(model, loader, device):
    matrix = torch.zeros((len(CLASSES), len(CLASSES)), dtype=torch.int64)
    model.eval()
    with torch.inference_mode():
        for images, labels in loader:
            predicted = model(images.to(device)).argmax(dim=1).cpu()
            matrix += torch.bincount(labels * len(CLASSES) + predicted,
                                     minlength=len(CLASSES) ** 2).reshape(matrix.shape)
    return dict(accuracy=float(matrix.diag().sum() / matrix.sum()), confusion_matrix=matrix.tolist())


def main():
    parser = argparse.ArgumentParser(description='训练比赛用的三分类 ResNet18')
    parser.add_argument('dataset', type=Path)
    parser.add_argument('--base-model', type=Path, default=MODEL)
    parser.add_argument('--epochs', type=int, default=20)
    parser.add_argument('--batch-size', type=int, default=16)
    parser.add_argument('--out-dir', type=Path)
    args = parser.parse_args()
    if args.epochs < 1 or args.batch_size < 1:
        parser.error('训练轮数和批量大小须为正整数')

    torch.manual_seed(42)
    network = ResNet18(args.base_model)
    datasets = {split: ImageFolder(args.dataset / split, transform=network.transform)
                for split in ('train', 'val')}
    test_dir = args.dataset / 'test'
    if test_dir.is_dir() and any(test_dir.rglob('*.png')):
        datasets['test'] = ImageFolder(test_dir, transform=network.transform)
    for split, dataset in datasets.items():
        if tuple(dataset.classes) != CLASSES:
            parser.error(f'{split} 必须包含三类人工复核图像：{", ".join(CLASSES)}')
    loaders = {split: DataLoader(dataset, batch_size=args.batch_size, shuffle=split == 'train')
               for split, dataset in datasets.items()}
    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    model = network.model.to(device)
    criterion = nn.CrossEntropyLoss()
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-4)
    folder = args.out_dir or ROOT / 'models' / 'trained' / datetime.now().strftime('run-%Y%m%d-%H%M%S-%f')
    folder.mkdir(parents=True, exist_ok=False)
    checkpoint = folder / 'best.pth'
    best, history = -1.0, []

    for epoch in range(1, args.epochs + 1):
        model.train()
        loss_sum = 0.0
        for images, labels in loaders['train']:
            optimizer.zero_grad()
            loss = criterion(model(images.to(device)), labels.to(device))
            loss.backward()
            optimizer.step()
            loss_sum += loss.item() * len(labels)
        validation = evaluate(model, loaders['val'], device)
        entry = dict(epoch=epoch, train_loss=loss_sum / len(datasets['train']), validation=validation)
        history.append(entry)
        print(json.dumps(entry), flush=True)
        if validation['accuracy'] > best:
            best = validation['accuracy']
            torch.save(dict(model_state_dict=model.state_dict(), class_names=list(CLASSES),
                            num_classes=len(CLASSES), best_val_accuracy=best, epoch=epoch), checkpoint)

    report = dict(dataset=str(args.dataset.resolve()), base_model=str(args.base_model.resolve()),
                  classes=list(CLASSES), device=str(device), image_counts={k: len(v) for k, v in datasets.items()},
                  best_validation_accuracy=best, history=history)
    if 'test' in loaders:
        fitted = ResNet18(checkpoint).model.to(device)
        report['test'] = evaluate(fitted, loaders['test'], device)
    save_new(folder / 'metrics.json', report)
    print(f'最佳权重已保存到 {checkpoint.resolve()}', flush=True)


if __name__ == '__main__':
    main()
