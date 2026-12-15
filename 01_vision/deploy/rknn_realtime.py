#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板端实时推理：MIPI/USB 相机 → RKNN → 屏幕 + 录像 + JSONL。

解码逻辑**直接 import** `rknn_inference.py` 里的 letterbox / decode / draw / run_npu，
保证与离线脚本、ROC 侧 ROS 节点同源（不会出现第二套 decode 慢慢漂移）。

STATUS：参数与流程依据 2026-12-04 板上实测（tiger 0.84 / wolf 0.81）。
        相机采集走**多路回退**，按板上实际能力自动选：
          ① v4l2-ctl 子进程读 NV12（板上 OpenCV 4.9.0 **没有 GStreamer**，这是主路径）
          ② GStreamer 管线（若 OpenCV 编译了 GStreamer）
          ③ cv2.VideoCapture + V4L2（仅部分驱动可用）

用法（板上）：
  python3 rknn_realtime.py --model best_int8_split.rknn --source mipi \\
      --core 0 --exposure 1200 --gain 60 --conf 0.25

  # 飞行录制版（--json 是 --jsonl 的别名，两版脚本都能用）
  python3 rknn_realtime.py --model best_int8_split.rknn --source mipi \\
      --core 0 --exposure 1200 --gain 60 --crop 0.5 --conf 0.20 \\
      --no-show --save-video flight.mp4 --json flight.jsonl --snapshot-every 30

分辨率：默认 **3840×2160**（IMX415 原生）。请求更小尺寸需要 ISP 缩放，可能失败或
        返回非预期尺寸；要用小尺寸请先 `v4l2-ctl --list-formats-ext` 确认。

注意 crop：
  --crop 0.5 会把视场角减半（66° → 36°）。**归格时必须把 fov_deg 一并改小**，
  否则 cell_mapper 会把地面覆盖算成 2 倍，所有格子错位。脚本会打印应使用的 fov。
"""
from __future__ import annotations

import argparse
import glob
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

class MipiCapture:
    """用 `v4l2-ctl` 子进程读 MIPI 的 NV12 流。

    为什么不用 OpenCV：板上 OpenCV 4.9.0 **没有编译 GStreamer**（CAP_GSTREAMER=False），
    而 V4L2 后端读 NV12 会退化成 640×480 且出不了图。
    `v4l2-ctl --stream-to=-` 直接吐裸 NV12，自己做 NV12→BGR 最稳。

    接口与 cv2.VideoCapture 对齐（isOpened / read / release），便于上层无差别使用。
    """

    def __init__(self, dev: str = "/dev/video11", w: int = 3840, h: int = 2160):
        self.w, self.h = int(w), int(h)
        self.fsize = self.w * self.h * 3 // 2          # NV12 = Y + 半尺寸 UV
        self.proc = subprocess.Popen(
            ["v4l2-ctl", "-d", dev,
             f"--set-fmt-video=width={self.w},height={self.h},pixelformat=NV12",
             "--stream-mmap", "--stream-count=0", "--stream-to=-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)

    def isOpened(self) -> bool:                          # noqa: N802 - 对齐 cv2 命名
        return self.proc.poll() is None

    def read(self):
        """读满一帧 NV12 -> (ok, BGR)。管道可能返回短读，这里循环凑满。"""
        chunks, need = [], self.fsize
        while need > 0:
            buf = self.proc.stdout.read(need)
            if not buf:
                return False, None
            chunks.append(buf)
            need -= len(buf)
        yuv = np.frombuffer(b"".join(chunks), np.uint8).reshape(self.h * 3 // 2, self.w)
        return True, cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_NV12)

    def get(self, prop):                                 # 兼容 cv2 接口
        return 0.0

    def set(self, prop, val):                            # 兼容 cv2 接口
        return False

    def release(self) -> None:
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                self.proc.wait(timeout=2)
        except Exception:                                # noqa: BLE001
            try:
                self.proc.kill()
            except Exception:                            # noqa: BLE001
                pass


def _find_exposure_subdev(verbose: bool = True):
    """找出哪个 v4l-subdev 上有 exposure 控件（RK3588 上通常是 /dev/v4l-subdev2）。

    为什么必须找 subdev：曝光/增益控件挂在 ISP 的 subdev 节点上，
    **不在 /dev/videoX 上**。对着 video 节点设 exposure 只会静默失败，
    摄像头继续跑 3A 自动曝光 —— 看起来"设了"，其实没生效。
    """
    for d in sorted(glob.glob("/dev/v4l-subdev*")):
        try:
            r = subprocess.run(["v4l2-ctl", "-d", d, "--list-ctrls"],
                               capture_output=True, text=True, timeout=5)
            if "exposure" in r.stdout.lower():
                if verbose:
                    print(f"[ISP] 曝光控件在 {d}")
                return d
        except Exception:                        # noqa: BLE001
            continue
    return None


def apply_isp(exposure: int, gain: int, subdev: str = "", verbose: bool = True) -> None:
    """设置曝光/增益。

    - 控件在 **subdev**（`/dev/v4l-subdev*`）上，不在 `/dev/video*` 上
    - imx415 的增益名是 **`analogue_gain`**，不是 `gain`；失败自动回退试 `gain`
    - 设置成功后再用 `--get-ctrl` 读回，确认真的生效（而不是"以为设了"）
    - 失败不致命：打印可用控件，现场可手改
    """
    if exposure <= 0 and gain <= 0:
        return
    dev = subdev or _find_exposure_subdev(verbose)
    if not dev:
        print("[ISP] 找不到带 exposure 控件的 subdev，跳过（摄像头将用 3A 自动曝光）")
        return

    for gain_name in ("analogue_gain", "gain"):
        ctrl = []
        if exposure > 0:
            ctrl.append(f"exposure={exposure}")
        if gain > 0:
            ctrl.append(f"{gain_name}={gain}")
        cmd = ["v4l2-ctl", "-d", dev, "-c", ",".join(ctrl)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                print(f"[ISP] {dev}  {' '.join(ctrl)}")
                if verbose:
                    # 注意：rkaiq_3A 在跑时，--get-ctrl 读到的是**驱动静态默认值**（常为 203），
                    # 不是实际生效的曝光值。这里仅作参考，真正的判据是开流后的"画面亮度"。
                    try:
                        back = subprocess.run(
                            ["v4l2-ctl", "-d", dev, "--get-ctrl", ctrl[0].split("=")[0]],
                            capture_output=True, text=True, timeout=5)
                        val = back.stdout.strip() or back.stderr.strip()
                        print(f"[ISP] 读回(仅供参考，3A 运行时常为默认值)：{val}")
                    except Exception:             # noqa: BLE001
                        pass
                return
        except Exception:                        # noqa: BLE001
            continue

    print("[ISP] 设置失败（exposure / analogue_gain 都不被接受）")
    print(f"[ISP] 查可用控件：v4l2-ctl -d {dev} --list-ctrls | grep -Ei 'exposure|gain'")
    try:
        r = subprocess.run(["v4l2-ctl", "-d", dev, "--list-ctrls"],
                           capture_output=True, text=True, timeout=5)
        for ln in r.stdout.splitlines():
            if any(k in ln.lower() for k in ("exposure", "gain")):
                print("      ", ln.strip())
    except Exception:                            # noqa: BLE001
        pass


def open_capture(args):
    src = str(args.source)

    # ① MIPI：v4l2-ctl 主路径 -> GStreamer -> OpenCV V4L2
    if src == "mipi":
        try:
            cap = MipiCapture(args.dev, args.width, args.height)
            ok, frame = cap.read()                       # 立刻验证能出帧
            if ok and frame is not None:
                print(f"[CAM] v4l2-ctl 打开 {args.dev}  {args.width}x{args.height} NV12")
                cap._first_frame = frame                 # 省掉第一帧，避免丢
                return cap
            print("[CAM] v4l2-ctl 未出帧，尝试 GStreamer")
            cap.release()
        except FileNotFoundError:
            print("[CAM] 系统没有 v4l2-ctl（apt install v4l-utils），尝试其它方式")
        except Exception as exc:                         # noqa: BLE001
            print(f"[CAM] v4l2-ctl 失败：{exc}")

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
            raise SystemExit(
                f"打不开 MIPI 设备 {args.dev}（v4l2-ctl / GStreamer / V4L2 都失败）\n"
                f"排查：ls -l /dev/video*；v4l2-ctl --list-devices；"
                f"v4l2-ctl -d {args.dev} --list-formats-ext")
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        print(f"[CAM] V4L2 打开 {args.dev}（可能在缩放或读不到帧，优先用 v4l2-ctl）")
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
        apply_isp(args.exposure, args.gain, subdev=args.subdev)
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


def frame_luma(frame) -> float:
    """一帧的平均亮度（灰度均值）。用来确认曝光/增益真的生效。

    为什么不用 4l2-ctl --get-ctrl exposure：rkaiq_3A 在跑时它读到的是驱动静态
    默认值（常为 203），与实际曝光无关。**亮度随曝光单调变化才是真证据**。

    参考：训练集亮度基线 124（中位），板端可用区间约 90~140。
    """
    g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return float(g.mean())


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
    ap.add_argument("--width", type=int, default=3840, help="IMX415 原生 3840")
    ap.add_argument("--height", type=int, default=2160, help="IMX415 原生 2160")
    ap.add_argument("--core", default="0", help="NPU 核心 0/1/2/012（小模型单核更快）")
    ap.add_argument("--exposure", type=int, default=0, help="曝光（0=不动）；实测 1200")
    ap.add_argument("--gain", type=int, default=0, help="增益（0=不动）；实测 60")
    ap.add_argument("--subdev", default="",
                    help="曝光控件所在的 v4l-subdev；留空则自动查找（通常 /dev/v4l-subdev2）")
    ap.add_argument("--crop", type=float, default=1.0, help="中心裁剪比例；0.5=边长减半")
    ap.add_argument("--fov", type=float, default=66.0, help="不裁剪时的水平视场角，用于换算提示")
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--iou", type=float, default=0.45)
    ap.add_argument("--no-show", action="store_true", help="不弹窗（无桌面/SSH 时用）")
    ap.add_argument("--save-video", default="", help="录制成 mp4")
    ap.add_argument("--jsonl", "--json", dest="jsonl", default="",
                    help="每帧检测结果写一行 JSON（--json 为别名，兼容板上旧脚本）")
    ap.add_argument("--snapshot-every", type=int, default=0, help="每 N 帧存一张带框图")
    ap.add_argument("--save-det", default="",
                    help="存『有目标』的带框图到该目录；只存置信度 > --save-det-conf 的帧")
    ap.add_argument("--save-det-conf", type=float, default=0.5,
                    help="触发存图的最低置信度（默认 0.5）")
    ap.add_argument("--save-det-interval", type=float, default=1.0,
                    help="两次存图最短间隔（秒，默认 1.0 = 最多 1 张/秒）")
    ap.add_argument("--save-det-max", type=int, default=300,
                    help="最多存多少张（0 = 不限）")
    ap.add_argument("--max-frames", type=int, default=0, help="跑 N 帧后退出（0=不限）")
    args = ap.parse_args()

    if not (0.05 < args.crop <= 1.0):
        raise SystemExit("--crop 取值应在 (0.05, 1.0]")

    from rknnlite.api import RKNNLite

    rknn = RKNNLite()
    if rknn.load_rknn(args.model) != 0:
        raise SystemExit(f"load_rknn 失败：{args.model}")
    mask_name = CORE_MASK.get(str(args.core), "NPU_CORE_0")
    mask = getattr(RKNNLite, mask_name, None)
    if mask is None:                                  # 老版本 rknnlite 可能没有对应常量
        print(f"[NPU] 该 rknnlite 没有 {mask_name}，退回自动选择核心")
        ret = rknn.init_runtime()
    else:
        ret = rknn.init_runtime(core_mask=mask)
    if ret != 0:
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
        apply_isp(args.exposure, args.gain, subdev=args.subdev)

    cap = open_capture(args)
    pending = getattr(cap, "_first_frame", None)     # v4l2-ctl 开流时预读了一帧，别丢
    if pending is not None:
        cap._first_frame = None

    # 目标帧保存：只在有 conf > 阈值的检测时存，限频
    save_det_dir = (Path(args.save_det) if args.save_det else None)
    if save_det_dir is not None:
        save_det_dir.mkdir(parents=True, exist_ok=True)
        print(f"[DET] 存带框图 → {save_det_dir}  "
              f"(conf>{args.save_det_conf}, 间隔 {args.save_det_interval}s, 最多 {args.save_det_max} 张)")
    det_saved = 0
    det_last_t = 0.0

    # 曝光是否真的生效：只看画面亮度，不看 --get-ctrl 读回值
    if pending is not None and (args.source in ("mipi", "usb") or args.exposure > 0):
        luma = frame_luma(pending)
        print(f"[ISP] 曝光生效后画面亮度 = {luma:.1f}（训练集基线 124，可用区间约 90~140）")
        if luma < 60:
            print("[ISP] 偏暗：目标对比度可能不足，适量加大 --exposure")
        elif luma > 170:
            print("[ISP] 偏亮：白纸可能过曝（过曝 >2% 就丢轮廓），适量减小 --exposure")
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
            if pending is not None:
                ok, frame = True, pending
                pending = None
            else:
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

            # 只在「有目标且置信度 > 阈值」时存，且限频
            if save_det_dir is not None and dets:
                strong = [d for d in dets if d[4] > args.save_det_conf]
                now = time.time()
                if strong and (now - det_last_t) >= args.save_det_interval:
                    if args.save_det_max > 0 and det_saved >= args.save_det_max:
                        pass                                   # 到上限，静默跳过
                    else:
                        name = time.strftime("det_%Y%m%d_%H%M%S", time.localtime(now))
                        path = save_det_dir / f"{name}_{det_saved:04d}.jpg"
                        cv2.imwrite(str(path), vis, [cv2.IMWRITE_JPEG_QUALITY, 88])
                        det_saved += 1
                        det_last_t = now
                        print(f"[DET] {path.name}  {len(strong)} 个目标  "
                              f"最高 conf={max(d[4] for d in strong):.2f}")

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
        if save_det_dir is not None:
            print(f"[DET] 共保存 {det_saved} 张目标帧 → {save_det_dir}")


if __name__ == "__main__":
    main()
