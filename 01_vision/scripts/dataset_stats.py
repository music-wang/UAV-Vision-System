#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据集统计：每类图片数/框数、模型输入下的框尺寸分布、背景粗分类。

用来回答这类问题：
  · 某类是不是样本太少？
  · 目标在 640 输入里到底多大？训练分布是不是真的 90~200px？
  · 训练图背景是白的还是彩色的？

用法：
  python 01_vision/scripts/dataset_stats.py
  python 01_vision/scripts/dataset_stats.py --root D:\\UAV_Dataset --imgsz 640
"""
from __future__ import annotations

import argparse
import statistics
from collections import Counter, defaultdict
from pathlib import Path

from PIL import Image
import numpy as np

HERE = Path(__file__).resolve().parent
DEFAULT_ROOT = "D:/UAV_Dataset"
NAMES = ["peacock", "wolf", "monkey", "elephant", "tiger"]


def load_names(root: Path) -> list[str]:
    cfg = HERE.parent / "configs" / "classes.txt"
    if cfg.is_file():
        names = [ln.strip() for ln in cfg.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if names:
            return names
    return NAMES


def classify_background(img: Image.Image) -> str:
    """很粗的背景分类：蓝垫 / 白纸桌 / 其他（绿垫、木桌等）。"""
    im = img.convert("RGB").resize((160, 120))
    hsv = np.asarray(im.convert("HSV")) / 255.0
    sat, val, hue = hsv[..., 1], hsv[..., 2], hsv[..., 0] * 360
    blue = ((hue > 180) & (hue < 260) & (sat > 0.25)).mean()
    white = ((sat < 0.18) & (val > 0.55)).mean()
    if blue > 0.35:
        return "蓝色"
    if white > 0.45:
        return "白色/浅灰"
    return "其他（绿/木/杂）"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=DEFAULT_ROOT, help="数据集根目录（含 images/ labels/）")
    ap.add_argument("--imgsz", type=int, default=640, help="模型输入尺寸（框大小换算用）")
    args = ap.parse_args()

    root = Path(args.root)
    names = load_names(root)
    all_sizes: dict[int, list[float]] = defaultdict(list)
    bg = Counter()

    for split in ("train", "val"):
        img_dir, lbl_dir = root / "images" / split, root / "labels" / split
        if not lbl_dir.is_dir():
            continue
        imgs_per, boxes = Counter(), Counter()
        n_imgs, n_lbl, n_neg = 0, 0, 0
        for lf in sorted(lbl_dir.glob("*.txt")):
            n_lbl += 1
            lines = [l for l in lf.read_text(encoding="utf-8").splitlines() if l.strip()]
            if not lines:
                n_neg += 1
                continue
            img_path = None
            for ext in (".jpg", ".jpeg", ".png", ".bmp"):
                p = img_dir / (lf.stem + ext)
                if p.exists():
                    img_path = p
                    break
            if img_path is None:
                continue
            n_imgs += 1
            with Image.open(img_path) as im:
                W, H = im.size
                bg[classify_background(im)] += 1
            scale = args.imgsz / max(W, H)              # letterbox 后长边 = imgsz
            seen = set()
            for ln in lines:
                p = ln.split()
                if len(p) < 5:
                    continue
                c = int(p[0])
                bw, bh = float(p[3]) * W * scale, float(p[4]) * H * scale
                boxes[c] += 1
                seen.add(c)
                all_sizes[c].append(max(bw, bh))
            for c in seen:
                imgs_per[c] += 1

        print(f"\n[{split}] 标签文件 {n_lbl} | 有标注图 {n_imgs} | 负样本 {n_neg}")
        print(f"  {'类别':<10}{'出现图片':>8}{'框数':>8}{'平均每图':>8}")
        for c in range(len(names)):
            if boxes[c]:
                print(f"  {names[c]:<10}{imgs_per[c]:>8}{boxes[c]:>8}"
                      f"{boxes[c] / max(imgs_per[c], 1):>8.2f}")

    print(f"\n框「长边」在 {args.imgsz} 输入里的分布（像素，train+val）：")
    print(f"  {'类别':<10}{'n':>5}{'min':>8}{'P10':>8}{'中位':>8}{'P90':>8}{'max':>8}")
    for c in range(len(names)):
        v = sorted(all_sizes[c])
        if not v:
            continue
        q = lambda p: v[max(int(len(v) * p) - 1, 0)]
        print(f"  {names[c]:<10}{len(v):>5}{v[0]:>8.1f}{q(0.10):>8.1f}"
              f"{statistics.median(v):>8.1f}{q(0.90):>8.1f}{v[-1]:>8.1f}")

    if bg:
        total = sum(bg.values())
        print("\n训练/验证图背景粗分类（白色/浅灰 = 白纸桌面）：")
        for k, v in bg.most_common():
            print(f"  {k:<12} {v:>4} 张  {100 * v / total:>5.1f}%")
        print("  注：即便背景是绿/蓝垫，抽查的训练图里每只动物都贴在一张白纸卡上（带白边）。")


if __name__ == "__main__":
    main()
