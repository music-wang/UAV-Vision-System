#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把板端 `flight.jsonl` 变成可读的识别结论（无需 ROS、无需模型）。

`rknn_realtime.py --json flight.jsonl` 每帧写一行，本脚本统计：

  · 时长 / 帧数 / 单帧耗时（均值、中位、P95）—— 顺便复核是否真的 17 FPS
  · **有检出的帧占比**（最直观的"能不能认出来"）
  · 每类出现了多少帧、多少框、置信度分布（max / 中位）
  · **连续检出段**：同一类连续出现 ≥3 帧算一段，段数越多说明越稳；
    段内的断档就是漏检
  · 漏检间隙：两段之间 ≥5 帧无检出，单独列出（多为遮挡/曝光/距离）
  · 可选：从录像里给每类挑"最大最自信"的几帧做成拼图，方便肉眼确认

用法：
  python 01_vision/scripts/analyze_flight_log.py flight.jsonl
  python 01_vision/scripts/analyze_flight_log.py flight.jsonl --video flight.mp4 \
      --contact-sheet out/board_review.jpg
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path


def load(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def runs(flags: list[bool], min_len: int = 3) -> list[tuple[int, int]]:
    """把布尔序列切成连续 True 段，返回 [(start, end)]（含端点，0-based）。"""
    out, start = [], None
    for i, v in enumerate(flags):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if i - start >= min_len:
                out.append((start, i - 1))
            start = None
    if start is not None and len(flags) - start >= min_len:
        out.append((start, len(flags) - 1))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("jsonl", nargs="+", help="一个或多个 flight.jsonl")
    ap.add_argument("--video", default="", help="对应的 mp4，用于生成拼图")
    ap.add_argument("--contact-sheet", default="", help="拼图输出路径（需 --video）")
    ap.add_argument("--per-class", type=int, default=3, help="每类拼几张")
    ap.add_argument("--gap", type=int, default=5, help="多少帧无检出算一次漏检间隙")
    args = ap.parse_args()

    rows: list[dict] = []
    for p in args.jsonl:
        part = load(Path(p))
        print(f"[读入] {p}: {len(part)} 帧")
        rows.extend(part)
    if not rows:
        raise SystemExit("没有可分析的数据")

    n = len(rows)
    ms = [r["ms"] for r in rows if isinstance(r.get("ms"), (int, float))]
    span = (rows[-1]["t"] - rows[0]["t"]) if n > 1 else 0.0

    print("\n===== 总体 =====")
    print(f"  帧数        {n}")
    print(f"  时长        {span:.1f} s" + (f"  (实际 {n / span:.1f} FPS)" if span > 0 else ""))
    if ms:
        ms_sorted = sorted(ms)
        p95 = ms_sorted[int(len(ms_sorted) * 0.95) - 1]
        print(f"  单帧耗时    均值 {statistics.mean(ms):.1f} / 中位 "
              f"{statistics.median(ms):.1f} / P95 {p95:.1f} ms")

    hit = [bool(r.get("dets")) for r in rows]
    n_hit = sum(hit)
    print(f"  有检出帧    {n_hit}/{n} = {100.0 * n_hit / n:.1f}%")

    # 每类统计
    cls_frames: Counter = Counter()
    cls_confs: dict[str, list[float]] = defaultdict(list)
    cls_areas: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        seen = set()
        for d in r.get("dets", []):
            lab = d.get("label", "?")
            seen.add(lab)
            cls_confs[lab].append(float(d.get("conf", 0)))
            cls_areas[lab].append((float(d.get("x2", 0)) - float(d.get("x1", 0))) *
                                  (float(d.get("y2", 0)) - float(d.get("y1", 0))))
        for lab in seen:
            cls_frames[lab] += 1

    print("\n===== 每类 =====")
    print(f"  {'类别':<10}{'出现帧':>7}{'占比':>8}{'总框数':>8}{'最大conf':>10}{'中位conf':>10}")
    for lab in sorted(cls_confs, key=lambda k: -len(cls_confs[k])):
        confs = cls_confs[lab]
        print(f"  {lab:<10}{cls_frames[lab]:>7}{100.0 * cls_frames[lab] / n:>7.1f}%"
              f"{len(confs):>8}{max(confs):>10.2f}{statistics.median(confs):>10.2f}")

    # 连续段与断档
    print("\n===== 连续检出段（同一类连续 >=3 帧）=====")
    any_hit = hit
    segs = runs(any_hit, 3)
    print(f"  有检出的连续段: {len(segs)} 段"
          + (f"，最长 {max(e - s + 1 for s, e in segs)} 帧" if segs else ""))

    gaps = []
    prev_end = None
    for s, e in segs:
        if prev_end is not None and s - prev_end - 1 >= args.gap:
            gaps.append((prev_end + 1, s - 1))
        prev_end = e
    if gaps:
        print(f"  漏检间隙（>= {args.gap} 帧无检出）: {len(gaps)} 处")
        for a, b in gaps[:10]:
            print(f"    帧 {a+1}~{b+1}（{b - a + 1} 帧）  t={rows[a]['t']:.1f}s")
    else:
        print("  无长间隙：检出是连续的")

    # 拼图：每类挑「置信度 × 面积」最大的几帧
    if args.video and args.contact_sheet:
        try:
            import cv2
        except ImportError:
            raise SystemExit("需要 opencv 才能生成拼图：pip install opencv-python")
        picks: dict[str, list[tuple[float, int]]] = defaultdict(list)
        for idx, r in enumerate(rows):
            for d in r.get("dets", []):
                area = (float(d.get("x2", 0)) - float(d.get("x1", 0))) * \
                       (float(d.get("y2", 0)) - float(d.get("y1", 0)))
                score = float(d.get("conf", 0)) * area
                picks[d.get("label", "?")].append((score, idx))
        best = {lab: [i for _, i in sorted(v, reverse=True)[:args.per_class]]
                for lab, v in picks.items()}

        cap = cv2.VideoCapture(args.video)
        want = {i: lab for lab, idxs in best.items() for i in idxs}
        got: list[tuple[str, "cv2.Mat"]] = []
        idx = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if idx in want:
                got.append((want[idx], frame))
            idx += 1
        cap.release()
        if got:
            h, w = got[0][1].shape[:2]
            scale = 480.0 / w
            tw, th = int(w * scale), int(h * scale)
            cols = min(3, len(got))
            rows_n = (len(got) + cols - 1) // cols
            sheet = None
            import numpy as np
            sheet = np.zeros((th * rows_n, tw * cols, 3), dtype=np.uint8)
            for k, (lab, fr) in enumerate(got):
                small = cv2.resize(fr, (tw, th))
                cv2.putText(small, lab, (8, 24), cv2.FONT_HERSHEY_SIMPLEX,
                            0.7, (0, 255, 255), 2)
                r_, c_ = divmod(k, cols)
                sheet[r_ * th:(r_ + 1) * th, c_ * tw:(c_ + 1) * tw] = small
            out = Path(args.contact_sheet)
            out.parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(out), sheet)
            print(f"\n[拼图] {out}（{len(got)} 帧：每类取置信度×面积最大的几张）")
        else:
            print("\n[拼图] 视频里没找到对应帧（jsonl 与 mp4 是否同一次录制？）")

    print("\n提示：本报告只描述「模型输出了什么」。要算召回率还需要「真值」——"
          "即当场记录哪些靶标在镜头里。没有真值时，看拼图和有检出帧占比即可判断成败。")


if __name__ == "__main__":
    main()
