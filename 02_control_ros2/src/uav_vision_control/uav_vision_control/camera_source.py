#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""相机源封装：OpenCV 设备/视频 + 鲁班猫 MIPI(IMX415) 的 v4l2-ctl NV12 读取。

MIPI 路径与 `01_vision/deploy/rknn_realtime.py` 中已验证的实现保持一致：
- 板上 OpenCV 4.9.0 没有 GStreamer，V4L2 读 NV12 会失败；
- 用 `v4l2-ctl --stream-to=-` 读裸 NV12，再自己转 BGR；
- 曝光/增益控件在 `/dev/v4l-subdev*` 上，不在 `/dev/video*` 上。
"""
from __future__ import annotations

import glob
import subprocess

import cv2
import numpy as np


class MipiCapture:
    """用 `v4l2-ctl` 子进程读 MIPI 的 NV12 流，接口对齐 cv2.VideoCapture。"""

    def __init__(self, dev: str = "/dev/video11", width: int = 3840, height: int = 2160):
        self.width, self.height = int(width), int(height)
        self.fsize = self.width * self.height * 3 // 2       # NV12 = Y + UV/2
        self.proc = subprocess.Popen(
            ["v4l2-ctl", "-d", dev,
             f"--set-fmt-video=width={self.width},height={self.height},pixelformat=NV12",
             "--stream-mmap", "--stream-count=0", "--stream-to=-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)

    def isOpened(self) -> bool:                              # noqa: N802 - 对齐 cv2 接口
        return self.proc is not None and self.proc.poll() is None

    def read(self):
        """读满一帧 NV12 -> (ok, BGR)。处理 v4l2-ctl 管道的短读。"""
        chunks, need = [], self.fsize
        while need > 0:
            buf = self.proc.stdout.read(need)
            if not buf:
                return False, None
            chunks.append(buf)
            need -= len(buf)
        yuv = np.frombuffer(b"".join(chunks), np.uint8).reshape(self.height * 3 // 2,
                                                                self.width)
        return True, cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_NV12)

    def get(self, prop):                                     # 兼容 cv2 接口
        return 0.0

    def set(self, prop, val):                                # 兼容 cv2 接口
        return False

    def release(self) -> None:
        try:
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()
                self.proc.wait(timeout=2)
        except Exception:                                    # noqa: BLE001
            try:
                if self.proc is not None:
                    self.proc.kill()
            except Exception:                                # noqa: BLE001
                pass


def center_crop(img: np.ndarray, ratio: float):
    """居中裁剪；ratio=1.0 不裁。返回 (裁剪图, (x0, y0))。"""
    if ratio >= 0.999:
        return img, (0, 0)
    h, w = img.shape[:2]
    cw, ch = int(w * ratio), int(h * ratio)
    x0, y0 = (w - cw) // 2, (h - ch) // 2
    return img[y0:y0 + ch, x0:x0 + cw], (x0, y0)


def _log(logger, msg: str) -> None:
    if logger is not None:
        try:
            logger.info(msg)
            return
        except Exception:                                    # noqa: BLE001
            pass
    print(msg)


def find_exposure_subdev(logger=None):
    """找到带 exposure 控件的 v4l-subdev；RK3588/IMX415 通常是 /dev/v4l-subdev2。"""
    for dev in sorted(glob.glob("/dev/v4l-subdev*")):
        try:
            r = subprocess.run(["v4l2-ctl", "-d", dev, "--list-ctrls"],
                               capture_output=True, text=True, timeout=5)
            if "exposure" in r.stdout.lower():
                _log(logger, f"[ISP] 曝光控件在 {dev}")
                return dev
        except Exception:                                    # noqa: BLE001
            continue
    return None


def apply_isp(exposure: int, gain: int, subdev: str = "", logger=None) -> bool:
    """设置曝光/增益；exposure/gain 均 <=0 时保持 3A 自动曝光。

    IMX415 的增益控件名是 analogue_gain，不是 gain；设置失败不致命。
    """
    if exposure <= 0 and gain <= 0:
        return False
    dev = subdev or find_exposure_subdev(logger)
    if not dev:
        _log(logger, "[ISP] 找不到带 exposure 控件的 subdev，跳过（用 3A 自动曝光）")
        return False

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
                _log(logger, f"[ISP] {dev} {' '.join(ctrl)}")
                return True
        except Exception:                                    # noqa: BLE001
            continue

    _log(logger, "[ISP] 设置失败（exposure / analogue_gain 都不被接受）")
    try:
        r = subprocess.run(["v4l2-ctl", "-d", dev, "--list-ctrls"],
                           capture_output=True, text=True, timeout=5)
        for line in r.stdout.splitlines():
            if any(k in line.lower() for k in ("exposure", "gain")):
                _log(logger, f"[ISP] {line.strip()}")
    except Exception:                                        # noqa: BLE001
        pass
    return False
