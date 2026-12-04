#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线回归：假位姿 + 假检测 → 真实 `cell_mapper_node` → 比对格子。

为什么需要它：`cell_mapper` 的几何（像素→地面）一旦改错，静态截图测不出来，
必须让"相机在动、目标固定在地上"，看归格结果是否正确。本工具就是那个闭环：

  本节点                                外部
  ┌────────────────────────────┐
  │ ① 按 zigzag 发 /uav/pose   │
  │ ② 把每个动物的场地坐标      │──► /vision/detection ──► cell_mapper_node
  │    **反投影**成像素坐标      │                              │
  │ ③ 订阅 /vision/cells 收集   │◄─────────────────────────────┘
  │ ④ 与"应该出现的格"比对      │
  └────────────────────────────┘

反投影是 `cell_mapper.px_to_map` 的严格逆运算，所以理想情况下每个动物都应回到它自己的格。
跑完打印 缺失/多余/总数，退出码 0=PASS、1=FAIL。

一键（自动拉起 cell_mapper_node）：
  python3 03_slam/tools/offline_regression.py --spawn

分开跑（先自己起 cell_mapper）：
  ros2 run uav_vision_control cell_mapper_node --ros-args -p fov_deg:=66.0
  python3 03_slam/tools/offline_regression.py

零依赖自测（不需要 ROS）：
  python3 03_slam/tools/offline_regression.py --selftest
"""
from __future__ import annotations

import argparse
import math
import time

# ---- 场地常量（与 cell_mapper 一致）----
MAT_W, MAT_H = 500.0, 400.0
MARGIN, GRID = 25.0, 50.0
NX, NY = 9, 7
SPECIES = ["peacock", "wolf", "monkey", "elephant", "tiger"]


def cell_center(cell: str):
    i, j = int(cell[1]) - 1, int(cell[3]) - 1
    return MARGIN + (i + 0.5) * GRID, MARGIN + (j + 0.5) * GRID


def all_cells():
    return [f"A{i + 1}B{j + 1}" for j in range(NY) for i in range(NX)]


def project_to_pixel(x_cm, y_cm, pose, fov_deg, size, alt_cm):
    """场地坐标 -> 像素坐标（`px_to_map` 的逆运算）。超出画面返回 None。

    正向（cell_mapper.px_to_map）:
        gw = 2*alt*tan(fov/2);  gh = gw*h/w
        dx = (u-w/2)/w*gw ;     dy = (v-h/2)/h*gh
        t  = radians(-yaw)
        rx = dx*cos t + dy*sin t
        ry = -dx*sin t + dy*cos t
        map = pose + (rx, ry)
    这里把上面整条链路反解回去。
    """
    px, py, yaw = pose
    w, h = size
    gw = 2.0 * alt_cm * math.tan(math.radians(fov_deg / 2.0))
    gh = gw * h / w

    rx, ry = x_cm - px, y_cm - py
    t = math.radians(-yaw)
    c, s = math.cos(t), math.sin(t)
    # [rx, ry] = [[c, s], [-s, c]] @ [dx, dy]  ->  逆矩阵 [[c, -s], [s, c]]
    dx = rx * c - ry * s
    dy = rx * s + ry * c

    u = w / 2.0 + dx / gw * w
    v = h / 2.0 + dy / gh * h
    if not (0.0 <= u < w and 0.0 <= v < h):
        return None
    return u, v


def zigzag_pose(t, speed_cm_s):
    """牛耕式轨迹上 t 时刻的 (x, y, yaw_deg)。

    与 fake_pose_pub 同构；行内沿 x 走，行间沿 y 移，yaw 跟随运动方向。
    """
    xs = [MARGIN + (i + 0.5) * GRID for i in range(NX)]
    ys = [MARGIN + (j + 0.5) * GRID for j in range(NY)]
    row_len = xs[-1] - xs[0]
    row_t = row_len / speed_cm_s
    step_t = GRID / speed_cm_s
    total = NY * row_t + (NY - 1) * step_t

    t = t % total
    for j in range(NY):
        y = ys[j]
        if t < row_t:                                    # 行内
            k = t / row_t
            x = xs[0] + (xs[-1] - xs[0]) * k if j % 2 == 0 else xs[-1] - (xs[-1] - xs[0]) * k
            yaw = 0.0 if j % 2 == 0 else 180.0           # 向右 / 向左
            return x, y, yaw
        t -= row_t
        if j < NY - 1:
            if t < step_t:                               # 行间竖移
                k = t / step_t
                x = xs[-1] if j % 2 == 0 else xs[0]
                return x, y + GRID * k, (-90.0 if j % 2 == 0 else 90.0)
            t -= step_t
    return xs[0], ys[-1], 0.0


# ---------------------------------------------------------------- 自测
def _selftest() -> None:
    import importlib.util
    import sys
    from pathlib import Path

    # 直接加载真实的 cell_mapper（只用标准库），做正反向闭环验证
    cm_path = Path(__file__).resolve().parents[2] / "01_vision" / "scripts" / "cell_mapper.py"
    spec = importlib.util.spec_from_file_location("cell_mapper", str(cm_path))
    cm = importlib.util.module_from_spec(spec)
    sys.modules["cell_mapper"] = cm
    spec.loader.exec_module(cm)

    ok = True

    def check(label, cond, extra=""):
        nonlocal ok
        ok &= bool(cond)
        print(f"  [{'PASS' if cond else 'FAIL'}] {label} {extra}")

    fov, size, alt = 66.0, (1280, 960), 120.0
    mapper = cm.CellMapper(fov_deg=fov, alt_cm=alt, size=size)

    print("=== 投影往返：反投影 -> cell_mapper.px_to_map 应还原原坐标 ===")
    worst = 0.0
    for cell in all_cells():
        tx, ty = cell_center(cell)
        for pose in ((tx, ty, 0.0), (tx - 60, ty + 40, 37.0), (tx + 80, ty - 30, -120.0)):
            uv = project_to_pixel(tx, ty, pose, fov, size, alt)
            if uv is None:
                continue
            bx, by = mapper.px_to_map(uv[0], uv[1], pose)
            worst = max(worst, math.hypot(bx - tx, by - ty))
    check("往返最大误差 < 1e-6 cm", worst < 1e-6, f"实际 {worst:.3e} cm")

    print("=== 反投影出的像素确实落在该格 ===")
    pose = (MARGIN + 50, MARGIN + 50, 0.0)               # 站在 A1B1 附近
    uv = project_to_pixel(*cell_center("A2B1"), pose, fov, size, alt)
    check("A2B1 可见", uv is not None, f"uv={uv}")
    if uv:
        bx, by = mapper.px_to_map(uv[0], uv[1], pose)
        check("映射回 A2B1", cm.cell_of(bx, by) == "A2B1", cm.cell_of(bx, by))

    print("=== 视野外的目标应返回 None ===")
    far = project_to_pixel(10.0, 10.0, (400.0, 300.0, 0.0), fov, size, alt)
    check("远处目标不可见", far is None)

    print("=== zigzag 覆盖 63 格 ===")
    seen = set()
    total = 7 * 400 / 60.0 + 6 * 50 / 60.0
    for k in range(3000):
        x, y, _ = zigzag_pose(k * total / 3000, 60.0)
        c = cm.cell_of(x, y)
        if c:
            seen.add(c)
    check(f"轨迹覆盖 {len(seen)}/63", len(seen) == 63)

    print("\n" + ("[PASS] 投影与轨迹数学正确" if ok else "[FAIL] 有断言未通过"))
    raise SystemExit(0 if ok else 1)


# ---------------------------------------------------------------- ROS 节点
def _run(args):
    import rclpy
    from rclpy.node import Node
    from uav_vision_interfaces.msg import (CellReport, Detection, DetectionArray,
                                           UavPose)

    cam_fov = args.fov
    size = (args.width, args.height)
    alt = args.alt

    # 场景：默认每个格子放一只动物，类别轮转
    animals = []
    for idx, cell in enumerate(all_cells()):
        x, y = cell_center(cell)
        animals.append((SPECIES[idx % len(SPECIES)], cell, x, y))

    expected = {cell for _, cell, _, _ in animals}

    class OfflineRegression(Node):
        def __init__(self):
            super().__init__("offline_regression")
            self.pub_pose = self.create_publisher(UavPose, "/uav/pose", 10)
            self.pub_det = self.create_publisher(DetectionArray, "/vision/detection", 10)
            self.create_subscription(CellReport, "/vision/cells", self.cb_cells, 10)

            self.t0 = time.monotonic()
            self.found = {}                                  # cell -> {species: count}
            self.served = 0
            self.timer = self.create_timer(1.0 / args.rate, self.tick)
            self.get_logger().info(
                f"回归开始：{len(animals)} 只动物 / 期望 {len(expected)} 格，"
                f"跑 {args.duration:.0f}s（fov={cam_fov} size={size} alt={alt}）")

        def cb_cells(self, msg: CellReport):
            self.served = max(self.served, int(msg.served_frames))
            for it in msg.cells:
                self.found.setdefault(it.cell, {})
                self.found[it.cell][it.label] = int(it.count)

        def tick(self):
            elapsed = time.monotonic() - self.t0
            if elapsed >= args.duration:
                self.finish()
                return

            x, y, yaw = zigzag_pose(elapsed, args.speed)
            pose_msg = UavPose()
            pose_msg.header.stamp = self.get_clock().now().to_msg()
            pose_msg.header.frame_id = "map"
            pose_msg.x_cm = float(x)
            pose_msg.y_cm = float(y)
            pose_msg.yaw_deg = float(yaw)
            pose_msg.alt_cm = float(alt)
            pose_msg.valid = True
            self.pub_pose.publish(pose_msg)

            dets = DetectionArray()
            dets.header.stamp = pose_msg.header.stamp
            dets.image_width = size[0]
            dets.image_height = size[1]
            for species, cell, ax, ay in animals:
                uv = project_to_pixel(ax, ay, (x, y, yaw), cam_fov, size, alt)
                if uv is None:
                    continue
                d = Detection()
                d.label = species
                d.class_id = SPECIES.index(species)
                d.confidence = 0.9
                half = 20.0                                # 40px 框，只是占位
                d.x1, d.y1 = uv[0] - half, uv[1] - half
                d.x2, d.y2 = uv[0] + half, uv[1] + half
                d.cx, d.cy = uv
                dets.detections.append(d)
            self.pub_det.publish(dets)

        def finish(self):
            self.timer.cancel()
            missing = sorted(expected - set(self.found))
            extra = sorted(set(self.found) - expected)
            print()
            print("=" * 56)
            print(f"服务帧数 {self.served} | 期望 {len(expected)} 格 | 实际 {len(self.found)} 格")
            if missing:
                print(f"缺失 {len(missing)}: {' '.join(missing[:12])}"
                      + (" …" if len(missing) > 12 else ""))
            if extra:
                print(f"多余 {len(extra)}: {' '.join(extra[:12])}"
                      + (" …" if len(extra) > 12 else ""))
            for cell in sorted(self.found)[:5]:
                print(f"  {cell}: {self.found[cell]}")
            passed = not missing and not extra
            print("=" * 56)
            print("[PASS] 归格完全正确" if passed else "[FAIL] 归格有偏差，见上")
            raise SystemExit(0 if passed else 1)

    rclpy.init()
    node = OfflineRegression()
    code = 0
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        code = 130
    except SystemExit as exc:                 # finish() 用 SystemExit 传递判定结果
        code = int(exc.code or 0)
    finally:
        node.destroy_node()
        rclpy.shutdown()
    raise SystemExit(code)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true", help="不需要 ROS，自测投影与轨迹")
    ap.add_argument("--duration", type=float, default=90.0, help="运行时长（秒）")
    ap.add_argument("--speed", type=float, default=60.0, help="巡航线速度 cm/s")
    ap.add_argument("--rate", type=float, default=10.0, help="发布频率 Hz")
    ap.add_argument("--fov", type=float, default=66.0, help="必须与 cell_mapper 的 fov_deg 一致")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=960)
    ap.add_argument("--alt", type=float, default=120.0)
    ap.add_argument("--spawn", action="store_true", help="同时拉起 cell_mapper_node")
    args = ap.parse_args()

    if args.selftest:
        _selftest()

    proc = None
    if args.spawn:
        import subprocess
        cmd = ["ros2", "run", "uav_vision_control", "cell_mapper_node", "--ros-args",
               "-p", f"fov_deg:={args.fov}", "-p", f"alt_default_cm:={args.alt}"]
        print("拉起:", " ".join(cmd))
        proc = subprocess.Popen(cmd)
        time.sleep(2.0)                                    # 等它建好订阅
    try:
        _run(args)
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:                              # noqa: BLE001
                proc.kill()


if __name__ == "__main__":
    main()
