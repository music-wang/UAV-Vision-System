#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""假位姿发布节点：没有 GPS / 没有 PX4 时，用**预设轨迹**驱动 `/uav/pose`。

用途：把「归格 → 串口 → 地面站」这条链单独跑通并做回归测试，
     不依赖 SLAM、不依赖飞控，也不需要真机。

轨迹都在**场地坐标系**里（与 `cell_mapper.py` 完全一致）：
  场地 500×400 cm，四周 25 cm 留白，格区 450×350 cm，9×7 格，格心
  x = 25+(i+0.5)*50 = 50,100,...,450；y = 25+(j+0.5)*50 = 50,100,...,350

运行（需先 source 过 ROS 2 与工作空间；本脚本独立于 ROS 包，用 python3 直接跑）：
  python3 03_slam/tools/fake_pose_pub.py --ros-args -p mode:=zigzag

  # 验证"位姿失效不归格"：让它每秒丢一次
  python3 03_slam/tools/fake_pose_pub.py --ros-args -p dropout_pct:=100.0 -p dropout_period:=1.0

  # 零依赖自测（不需要 ROS，可在 PC 上跑）
  python3 03_slam/tools/fake_pose_pub.py --selftest
"""
from __future__ import annotations

import argparse
import math
import random
import time

# ---------------------------------------------------------------- 纯几何部分
# 与 01_vision/scripts/cell_mapper.py 保持同一套常量
MAT_W, MAT_H = 500.0, 400.0
MARGIN, GRID = 25.0, 50.0
NX, NY = 9, 7

# 格心坐标
X_CENTERS = [MARGIN + (i + 0.5) * GRID for i in range(NX)]   # 50..450
Y_CENTERS = [MARGIN + (j + 0.5) * GRID for j in range(NY)]   # 50..350


def cell_of(x_cm: float, y_cm: float):
    """场地坐标 -> 格号（与 cell_mapper.cell_of 同公式，仅用于日志核对）。"""
    i = math.floor((x_cm - MARGIN) / GRID)
    j = math.floor((y_cm - MARGIN) / GRID)
    if 0 <= i < NX and 0 <= j < NY:
        return f"A{i + 1}B{j + 1}"
    return None


def _seg(p0, p1, speed):
    length = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
    dur = length / speed if speed > 0 else 0.0
    return {"p0": p0, "p1": p1, "dur": dur, "len": length}


def build_path(mode: str, speed_cm_s: float, radius_cm: float = 100.0):
    """把模式展开成若干线段（一条完整循环）。返回 (segments, total_duration)。

    线段首尾相接，t 对总时长取模即可循环。
    """
    speed = max(speed_cm_s, 1e-6)
    segs = []

    if mode == "static":
        segs = [_seg((250.0, 200.0), (250.0, 200.0), 0.0)]
    elif mode == "lineA":
        y = Y_CENTERS[3]                                   # B4 行
        segs = [_seg((X_CENTERS[0], y), (X_CENTERS[-1], y), speed),
                _seg((X_CENTERS[-1], y), (X_CENTERS[0], y), speed)]
    elif mode == "lineB":
        x = X_CENTERS[4]                                   # A5 列
        segs = [_seg((x, Y_CENTERS[0]), (x, Y_CENTERS[-1]), speed),
                _seg((x, Y_CENTERS[-1]), (x, Y_CENTERS[0]), speed)]
    elif mode == "circle":
        cx, cy = MAT_W / 2, MAT_H / 2
        n = 72                                             # 72 段近似圆
        r = min(radius_cm, min(cx - MARGIN, cy - MARGIN) - 1.0)
        pts = [(cx + r * math.cos(2 * math.pi * k / n),
                cy + r * math.sin(2 * math.pi * k / n)) for k in range(n + 1)]
        segs = [_seg(pts[k], pts[k + 1], speed) for k in range(n)]
    elif mode == "zigzag":
        # 牛耕式：逐行扫，行间竖移 —— 与比赛航线同构
        for j in range(NY):
            y = Y_CENTERS[j]
            row = (_seg((X_CENTERS[0], y), (X_CENTERS[-1], y), speed)
                   if j % 2 == 0 else
                   _seg((X_CENTERS[-1], y), (X_CENTERS[0], y), speed))
            segs.append(row)
            if j < NY - 1:
                x_start = X_CENTERS[-1] if j % 2 == 0 else X_CENTERS[0]
                segs.append(_seg((x_start, y), (x_start, Y_CENTERS[j + 1]), speed))
    else:
        raise SystemExit(f"未知 mode：{mode}（可选 static/lineA/lineB/circle/zigzag）")

    total = sum(s["dur"] for s in segs)
    return segs, max(total, 1e-6)


def path_at(segs, total, t: float):
    """t 时刻的 (x, y, vx, vy)。"""
    if total <= 1e-9:
        p = segs[0]["p0"]
        return p[0], p[1], 0.0, 0.0
    t = t % total
    acc = 0.0
    for s in segs:
        if acc + s["dur"] >= t or s is segs[-1]:
            k = (t - acc) / s["dur"] if s["dur"] > 0 else 1.0
            k = min(max(k, 0.0), 1.0)
            x = s["p0"][0] + (s["p1"][0] - s["p0"][0]) * k
            y = s["p0"][1] + (s["p1"][1] - s["p0"][1]) * k
            vx = (s["p1"][0] - s["p0"][0]) / s["dur"] if s["dur"] > 0 else 0.0
            vy = (s["p1"][1] - s["p0"][1]) / s["dur"] if s["dur"] > 0 else 0.0
            return x, y, vx, vy
        acc += s["dur"]
    return segs[-1]["p1"][0], segs[-1]["p1"][1], 0.0, 0.0


def yaw_from_velocity(vx: float, vy: float) -> float:
    """速度方向 -> 图像系偏航角（deg，逆时针为正，y 轴向下）。

    图像系里 +x 向右、+y 向下，所以逆时针角 = atan2(-vy, vx)。
    与 cell_mapper 的 `t = radians(-yaw)` 约定一致。
    """
    return math.degrees(math.atan2(-vy, vx))


# ---------------------------------------------------------------- ROS 节点
def _run_node(args):
    import rclpy
    from rclpy.node import Node
    from uav_vision_interfaces.msg import UavPose

    class FakePosePub(Node):
        def __init__(self):
            super().__init__("fake_pose_pub")

            self.declare_parameter("mode", "zigzag")
            self.declare_parameter("rate", 10.0)
            self.declare_parameter("speed_cm_s", 30.0)
            self.declare_parameter("radius_cm", 100.0)
            self.declare_parameter("yaw_deg", 0.0)
            self.declare_parameter("yaw_follow", False)
            self.declare_parameter("alt_cm", 120.0)
            self.declare_parameter("valid", True)
            self.declare_parameter("noise_cm", 0.0)
            self.declare_parameter("dropout_pct", 0.0)
            self.declare_parameter("dropout_period", 2.0)

            self.mode = str(self.get_parameter("mode").value)
            rate = max(float(self.get_parameter("rate").value), 0.5)
            self.speed = float(self.get_parameter("speed_cm_s").value)
            self.yaw_fixed = float(self.get_parameter("yaw_deg").value)
            self.yaw_follow = bool(self.get_parameter("yaw_follow").value)
            self.alt = float(self.get_parameter("alt_cm").value)
            self.valid_always = bool(self.get_parameter("valid").value)
            self.noise = float(self.get_parameter("noise_cm").value)
            self.dropout_pct = float(self.get_parameter("dropout_pct").value)
            self.dropout_period = max(float(self.get_parameter("dropout_period").value), 0.1)

            self.segs, self.total = build_path(
                self.mode, self.speed, float(self.get_parameter("radius_cm").value))
            self.t0 = time.monotonic()
            self.n = 0

            self.pub = self.create_publisher(UavPose, "/uav/pose", 10)
            self.create_timer(1.0 / rate, self.tick)
            self.get_logger().info(
                f"假位姿：mode={self.mode} speed={self.speed}cm/s "
                f"周期={self.total:.1f}s rate={rate}Hz valid={self.valid_always}")

        def tick(self):
            t = time.monotonic() - self.t0
            x, y, vx, vy = path_at(self.segs, self.total, t)
            if self.noise > 0:
                x += random.gauss(0.0, self.noise)
                y += random.gauss(0.0, self.noise)

            yaw = yaw_from_velocity(vx, vy) if (self.yaw_follow and (vx or vy)) else self.yaw_fixed

            valid = self.valid_always
            if valid and self.dropout_pct > 0:
                # 周期性丢一段时间，模拟 GPS 掉星
                if (t % self.dropout_period) < (self.dropout_period * self.dropout_pct / 100.0):
                    valid = False

            msg = UavPose()
            msg.header.stamp = self.get_clock().now().to_msg()
            msg.header.frame_id = "map"
            msg.x_cm = float(x)
            msg.y_cm = float(y)
            msg.yaw_deg = float(yaw)
            msg.alt_cm = float(self.alt)
            msg.valid = bool(valid)
            self.pub.publish(msg)

            self.n += 1
            if self.n % 20 == 1:
                cell = cell_of(x, y)
                self.get_logger().info(
                    f"({x:6.1f},{y:6.1f}) yaw={yaw:6.1f} alt={self.alt:.0f} "
                    f"cell={cell or '--'} valid={valid}")

    rclpy.init(args=args)
    node = None
    try:
        node = FakePosePub()
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        if node is not None:
            node.destroy_node()
        rclpy.shutdown()


# ---------------------------------------------------------------- 自测
def _selftest() -> None:
    ok = True

    def check(label, cond, extra=""):
        nonlocal ok
        ok &= bool(cond)
        print(f"  [{'PASS' if cond else 'FAIL'}] {label} {extra}")

    print("=== 格心常量 ===")
    check("X 格心 50..450", X_CENTERS[0] == 50 and X_CENTERS[-1] == 450, str(X_CENTERS[:3]) + "…")
    check("Y 格心 50..350", Y_CENTERS[0] == 50 and Y_CENTERS[-1] == 350)

    print("=== cell_of 与格心自洽 ===")
    for cell in ("A1B1", "A5B4", "A9B7"):
        i, j = int(cell[1]) - 1, int(cell[3]) - 1
        got = cell_of(X_CENTERS[i], Y_CENTERS[j])
        check(f"{cell} 格心 -> {got}", got == cell)
    check("留白区不归格", cell_of(10, 10) is None and cell_of(490, 390) is None)

    print("=== lineA：x 单调、y 固定、能覆盖 9 列 ===")
    segs, total = build_path("lineA", 50.0)
    xs, ys, cells = [], [], []
    for k in range(200):
        x, y, vx, vy = path_at(segs, total, k * total / 200)
        xs.append(x); ys.append(y); cells.append(cell_of(x, y))
    check("y 恒定", max(ys) - min(ys) < 1e-6)
    check("x 覆盖 50~450", min(xs) <= 50.01 and max(xs) >= 449.99, f"{min(xs):.1f}~{max(xs):.1f}")
    seen = {c for c in cells if c}
    check("经过 9 个 A 列", len(seen) == 9, f"{sorted(seen)[:3]}…")

    print("=== zigzag：覆盖全部 63 格 ===")
    segs, total = build_path("zigzag", 60.0)
    seen = set()
    for k in range(4000):
        x, y, _, _ = path_at(segs, total, k * total / 4000)
        c = cell_of(x, y)
        if c:
            seen.add(c)
    check(f"覆盖格数 {len(seen)}/63", len(seen) == 63)
    check("包含 A1B1 与 A9B7", "A1B1" in seen and "A9B7" in seen)

    print("=== 偏航角约定（图像系，y 向下，逆时针为正）===")
    check("向右 -> 0°", abs(yaw_from_velocity(1, 0)) < 1e-9)
    check("向上(前) -> +90°", abs(yaw_from_velocity(0, -1) - 90) < 1e-9,
          f"{yaw_from_velocity(0, -1):.1f}")
    check("向下(后) -> -90°", abs(yaw_from_velocity(0, 1) + 90) < 1e-9,
          f"{yaw_from_velocity(0, 1):.1f}")
    check("向左 -> ±180°", abs(abs(yaw_from_velocity(-1, 0)) - 180) < 1e-9)

    print("=== circle 轨迹不出格区 ===")
    segs, total = build_path("circle", 40.0, radius_cm=100)
    out = 0
    for k in range(500):
        x, y, _, _ = path_at(segs, total, k * total / 500)
        if not (MARGIN <= x <= MAT_W - MARGIN and MARGIN <= y <= MAT_H - MARGIN):
            out += 1
    check("全部落在格区内", out == 0, f"越界 {out} 点")

    print("\n" + ("[PASS] 轨迹与坐标约定正确" if ok else "[FAIL] 有断言未通过"))
    raise SystemExit(0 if ok else 1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true", help="不需要 ROS，自测轨迹与坐标约定")
    args, ros_args = ap.parse_known_args()
    if args.selftest:
        _selftest()
    _run_node(ros_args)


if __name__ == "__main__":
    main()
