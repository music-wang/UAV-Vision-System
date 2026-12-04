#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板端实时推理：MIPI/USB 相机 → RKNN → 屏幕 + 录像 + JSONL。

解码逻辑**直接 import** `rknn_inference.py` 里的 letterbox / decode / draw / run_npu，
保证与离线脚本、ROC 侧 ROS 节点同源（不会出现第二套 decode 慢慢漂移）。

STATUS：参数与流程依据 2026-12-04 板上实测（tiger 0.84 / wolf 0.81），
        但**相机采集与 ISP 控制部分是按 RK3588 常规做法重建的**，
        与原板上文件若有差异，以板上实测为准；差异点集中在
        `open_capture()` 与 `apply_isp()` 两个函数，改它们不影响解码。

用法（板上）：
  python3 rknn_realtime.py --model best_int8_split.rknn --source mipi \\
      --core 0 --exposure 1200 --gain 60 --conf 0.25

  # 飞行录制版
  python3 rknn_realtime.py --model best_int8_split.rknn --source mipi \\
      --core 0 --exposure 1200 --gain 60 --crop 0.5 --conf 0.20 \\
      --no-show --save-video flight.mp4 --jsonl flight.jsonl --snapshot-every 30

注意 crop：
  --crop 0.5 会把视场角减半（66° → 36°）。**归格时必须把 fov_deg 一并改小**，
  否则 cell_mapper 会把地面覆盖算成 2 倍，所有格子错位。脚本会打印应使用的 fov。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rknn_inference import (CLASSES, INPUT_SIZE, decode, draw,  # noqa: E402
                            letterbox, run_npu)

CORE_MASK = {"0": "NPU_CORE_0", "1": "NPU_CORE_1", "2": "NPU_CORE_2", "012": "NPU_CORE_0_1_2"}


# ---------------- 相机 ----------------

def apply_isp(dev: str, exposure: int, gain: int, verbose: bool = True) -> None:
    """用 v4l2-ctl 设置曝光/增益（RK3588 ISP 上通常叫 exposure / analogue_gain 或 gain）。

    设置失败不致命：打印可用控件名，让现场能自己改。曝光是"亮度落在训练分布"的关键，
    但不能因为控件名对不上就让整个脚本退出。
    """
    if exposure <= 0 and gain <= 0:
        return
    ctrl = []
    if exposure > 0:
        ctrl.append(f"exposure={exposure}")
    if gain > 0:
        ctrl.append(f"gain={gain}")
    cmd = ["v4l2-ctl", "-d", dev, "-c", ",".join(ctrl)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip()[:120])
        if verbose:
            print(f"[ISP] {' '.join(cmd)}")
    except Exception as exc:                     # noqa: BLE001
        print(f"[ISP] 设置失败（{exc}）")
        print("[ISP] 查可用控件：v4l2-ctl -d %s --list-ctrls | grep -Ei 'exposure|gain'" % dev)
        try:
            r = subprocess.run(["v4l2-ctl", "-d", dev, "--list-ctrls"],
                               capture_output=True, text=True, timeout=5)
            for ln in r.stdout.splitlines():
                if any(k in ln.lower() for k in ("exposure", "gain")):
                    print("      ", ln.strip())
        except Exception:                        # noqa: BLE001
            pass


def open_capture(args) -> cv2.VideoCapture:
    src = str(args.source)

    # ① MIPI：先试 GStreamer（RK3588 上最稳），再退 v4l2
    if src == "mipi":
        pipelines = [
            f"v4l2src device={args.dev} io-mode=4 ! "
            f"video/x-raw,format=NV12,width={args.width},height={args.height},framerate=30/1 ! "
            f"videoconvert ! video/x-raw,format=BGR ! appsink drop=1 max-buffers=1 sync=false",
            f"v4l2src device={args.dev} ! "
            f"video/x-raw,width={args.width},height={args.height} ! "
            f"videoconvert ! appsink drop=1 max-buffers=1 sync=false",
        ]
        for pipe in pipelines:
            cap = cv2.VideoCapture(pipe, cv2.CAP_GSTREAMER)
            if cap.isOpened():
                print(f"[CAM] GStreamer 打开 {args.dev}")
                return cap
            cap.release()
        cap = cv2.VideoCapture(args.dev, cv2.CAP_V4L2)
        if not cap.isOpened():
            raise SystemExit(f"打不开 MIPI 设备 {args.dev}（GStreamer 与 v4l2 都失败）\n"
                             f"查：ls -l /dev/video*；v4l2-ctl --list-devices")
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        print(f"[CAM] V4L2 打开 {args.dev}")
        return cap

    # ② USB 摄像头（序号）或 ③ 视频文件
    if src == "usb":
        src = "0"
    cap = cv2.VideoCapture(int(src)) if src.isdigit() else cv2.VideoCapture(src)
    if not cap.isOpened():
        raise SystemExit(f"打不开视频源 {src}")
    if src.isdigit():
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
        cap.set(cv2.CAP_PROP_FPS, 30)
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:                        # noqa: BLE001
            pass
        apply_isp(f"/dev/video{src}", args.exposure, args.gain)
    print(f"[CAM] 打开 {src}")
    return cap


def center_crop(img: np.ndarray, ratio: float):
    """居中裁掉一部分边长。返回 (裁剪图, (x0, y0))。"""
    if ratio >= 0.999:
        return img, (0, 0)
    h, w = img.shape[:2]
    cw, ch = int(w * ratio), int(h * ratio)
    x0, y0 = (w - cw) // 2, (h - ch) // 2
    return img[y0:y0 + ch, x0:x0 + cw], (x0, y0)


def effective_fov(fov_deg: float, crop: float) -> float:
    """中心裁剪后的等效水平视场角。"""
    if crop >= 0.999:
        return fov_deg
    return 2.0 * math.degrees(math.atan(crop * math.tan(math.radians(fov_deg / 2.0))))


# ---------------- 主流程 ----------------

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, help="best_int8_split.rknn / best_fp.rknn")
    ap.add_argument("--source", default="mipi", help="mipi | usb | 摄像头序号 | 视频文件")
    ap.add_argument("--dev", default="/dev/video11", help="MIPI 设备节点")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=960)
    ap.add_argument("--core", default="0", help="NPU 核心 0/1/2/012（小模型单核更快）")
    ap.add_argument("--exposure", type=int, default=0, help="曝光（0=不动）；实测 1200")
    ap.add_argument("--gain", type=int, default=0, help="增益（0=不动）；实测 60")
    ap.add_argument("--crop", type=float, default=1.0, help="中心裁剪比例；0.5=边长减半")
    ap.add_argument("--fov", type=float, default=66.0, help="不裁剪时的水平视场角，用于换算提示")
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--iou", type=float, default=0.45)
    ap.add_argument("--no-show", action="store_true", help="不弹窗（无桌面/SSH 时用）")
    ap.add_argument("--save-video", default="", help="录制成 mp4")
    ap.add_argument("--jsonl", default="", help="每帧检测结果写一行 JSON")
    ap.add_argument("--snapshot-every", type=int, default=0, help="每 N 帧存一张带框图")
    ap.add_argument("--max-frames", type=int, default=0, help="跑 N 帧后退出（0=不限）")
    args = ap.parse_args()

    if not (0.05 < args.crop <= 1.0):
        raise SystemExit("--crop 取值应在 (0.05, 1.0]")

    from rknnlite.api import RKNNLite

    rknn = RKNNLite()
    if rknn.load_rknn(args.model) != 0:
        raise SystemExit(f"load_rknn 失败：{args.model}")
    mask_name = CORE_MASK.get(str(args.core), "NPU_CORE_0")
    if rknn.init_runtime(core_mask=getattr(RKNNLite, mask_name)) != 0:
        raise SystemExit("init_runtime 失败（NPU 驱动/runtime 版本是否匹配？）")
    print(f"[NPU] {args.model}  core={args.core}")

    fov_eff = effective_fov(args.fov, args.crop)
    if args.crop < 0.999:
        gw = 2 * 1.2 * math.tan(math.radians(fov_eff / 2))
        print(f"[裁剪] crop={args.crop} -> 等效 FOV {fov_eff:.1f}°（1.2m 处地面宽约 {gw:.3f} m）")
        print(f"[裁剪] 归格请用 -p fov_deg:={fov_eff:.1f}，不要用 {args.fov:.0f}")
        print(f"[裁剪] 若仍按 {args.fov:.0f}° 计算，地面覆盖会被算成 "
              f"{2 * 1.2 * math.tan(math.radians(args.fov / 2)) / gw:.2f} 倍，格子必错位")

    if args.source == "mipi":
        apply_isp(args.dev, args.exposure, args.gain)

    cap = open_capture(args)
    writer = None
    jsonl_f = None
    if args.save_video:
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")
        cw = int(args.width * args.crop)
        ch = int(args.height * args.crop)
        writer = cv2.VideoWriter(args.save_video, fourcc, 25.0, (cw, ch))
        print(f"[REC] {args.save_video}  {cw}x{ch}@25")
    if args.jsonl:
        jsonl_f = open(args.jsonl, "a", encoding="utf-8")

    if args.snapshot_every > 0:
        os.makedirs("snapshots", exist_ok=True)

    n, fps, t_prev = 0, 0.0, time.time()
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                print("[CAM] 读帧失败，退出")
                break
            t0 = time.time()

            img, (x0, y0) = center_crop(frame, args.crop)
            rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
            lb, ratio, pad = letterbox(rgb)
            out = run_npu(rknn, lb[None, ...])
            dets = decode(out, args.conf, args.iou, ratio, pad, img.shape[:2])
            ms = (time.time() - t0) * 1000

            n += 1
            fps = 0.9 * fps + 0.1 * (1000.0 / max(ms, 1e-3)) if n > 1 else 1000.0 / max(ms, 1e-3)

            vis = img.copy()
            if not args.no_show or writer is not None or args.snapshot_every > 0 or jsonl_f:
                text = f"{ms:.0f}ms  {fps:.1f}FPS  objs={len(dets)}"
                draw(vis, dets, CLASSES)
                cv2.putText(vis, text, (8, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)

            if jsonl_f is not None:
                rec = {
                    "frame": n,
                    "t": round(t0, 3),
                    "ms": round(ms, 1),
                    "crop": [x0, y0, img.shape[1], img.shape[0]],
                    "dets": [
                        {"cls": int(c), "label": CLASSES[c] if c < len(CLASSES) else str(c),
                         # 坐标换算回整帧，方便与 ROS 侧 / 视觉对齐
                         "x1": round(x1 + x0, 1), "y1": round(y1 + y0, 1),
                         "x2": round(x2 + x0, 1), "y2": round(y2 + y0, 1),
                         "conf": round(s, 3)}
                        for x1, y1, x2, y2, s, c in dets
                    ],
                }
                jsonl_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                jsonl_f.flush()

            if writer is not None:
                writer.write(vis)
            if args.snapshot_every > 0 and n % args.snapshot_every == 0:
                p = f"snapshots/f{n:06d}.jpg"
                cv2.imwrite(p, vis)
                print(f"[SNAP] {p}  objs={len(dets)}")

            if not args.no_show:
                cv2.imshow("rknn_realtime", vis)
                if (cv2.waitKey(1) & 0xFF) == ord("q"):
                    break

            if args.max_frames and n >= args.max_frames:
                break
    except KeyboardInterrupt:
        pass
    finally:
        cap.release()
        if writer is not None:
            writer.release()
        if jsonl_f is not None:
            jsonl_f.close()
        cv2.destroyAllWindows()
        rknn.release()
        print(f"\n[统计] {n} 帧，平均 {fps:.1f} FPS")


if __name__ == "__main__":
    main()
