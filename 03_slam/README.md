# 03_slam — 定位与建图

## 职责

在**没有 GPS、没有外部摄像头的室内场地**里，给控制系统提供 ≤10cm 级的位置与航向，
让无人机知道自己在 9×7 网格的哪一格、离航线偏了多少。

## 硬约束（决定方案边界）

- 无人机以外**不得有其他摄像头**（赛题说明 1(6)）。
- 若用辅助定位装置，**必须放在地图区域及其上方空间之外**（赛题说明 1(7)）——UWB 锚点、外部标记、反光标靶都不能吊在地图上方。
- 可用线索：巡查区上方长边、右侧短边各一条 **1.8cm 黑线**（说明 1(6)）；地面 50cm 灰色虚线网格（线宽仅 0.05cm，很难直接探测）。
- 高度 120±10cm，视角固定向下，画面尺度变化小。

## 候选方案（待评估）

| 方案 | 优点 | 风险 |
|---|---|---|
| 下视相机 + 黑线/网格线检测 | 只用机载相机，天然对齐地图坐标系 | 0.05cm 虚线太细，主要靠 1.8cm 黑边；光变与阴影干扰 |
| 2D 激光雷达 + 扫描匹配 | 不依赖纹理，航向稳 | 120cm 高度扫地面网格可能扫不到；地面是哑光喷绘布，反射弱 |
| 视觉标签 / AprilTag（贴在地图外围） | 精度高、易实现 | 标签是否属于"改变测试环境"需谨慎，且要贴在地图区域内侧才行 |
| UWB / 超声信标 | 不依赖视线 | 锚点必须在地图区域及上方空间之外，几何构型差、精度可能不够 ±10cm |
| 光流 + IMU 里程计 | 无需外部设施 | 累积漂移，需要地图约束做回环校正 |

> 现实做法通常是**组合**：下视视觉给绝对格点约束，IMU/光流给短时平滑，二者松耦合。

## 需要先回答的问题

1. 定位基准坐标系选哪个（地图左下角格点 / 第一条黑线）？
2. 允许在地图外围（安全网外）放置什么装置？现场是否允许提前布置？
3. 精度是否够 10cm 级——先做静态打点实测，再谈滤波器。

## 现状

- 骨架，**无真实定位代码**（`gps_pose_node` 未写，等 PX4↔ROS2 的 `/fmu/*` 诊断结果）。
- 已有一个**假位姿工具** `tools/fake_pose_pub.py`，可在没有 GPS/雷达时驱动 `/uav/pose`。

> 两个测试工具的独立节点说明：[fake_pose_pub.md](../docs/ros_nodes/fake_pose_pub.md)、[offline_regression.md](../docs/ros_nodes/offline_regression.md)。

## tools/fake_pose_pub.py —— 假位姿发布

发布 `/uav/pose`（`uav_vision_interfaces/UavPose`），轨迹在**场地坐标系**里生成，
常量与 `01_vision/scripts/cell_mapper.py` 完全一致（格区 450×350，格心 50..450 / 50..350）。

| 参数 | 默认 | 说明 |
|---|---|---|
| `mode` | `zigzag` | `static` / `lineA` / `lineB` / `circle` / `zigzag` |
| `rate` | `10.0` | 发布频率 Hz |
| `speed_cm_s` | `30.0` | 线速度 cm/s |
| `radius_cm` | `100.0` | `circle` 半径 |
| `yaw_deg` | `0.0` | 固定偏航（deg，图像系逆时针为正） |
| `yaw_follow` | `false` | 按速度方向自动算偏航 |
| `alt_cm` | `120.0` | 高度 |
| `valid` | `true` | 置 `false` 可测「位姿失效不归格」 |
| `noise_cm` | `0.0` | 加性高斯噪声（模拟 GPS 抖动） |
| `dropout_pct` | `0.0` | 周期性丢点百分比（模拟掉星） |
| `dropout_period` | `2.0` | 丢点周期（秒） |

```bash
# 牛耕式扫全场（覆盖 63 格），回归测试用
python3 03_slam/tools/fake_pose_pub.py --ros-args -p mode:=zigzag -p speed_cm_s:=60

# 模拟 GPS 抖 ±30cm
python3 03_slam/tools/fake_pose_pub.py --ros-args -p mode:=lineA -p noise_cm:=30

# 模拟每 2 秒掉 1 秒（验证失效帧不归格）
python3 03_slam/tools/fake_pose_pub.py --ros-args -p dropout_pct:=50 -p dropout_period:=2.0

# 零依赖自测（不装 ROS 也能跑）
python3 03_slam/tools/fake_pose_pub.py --selftest
```

自测覆盖：格心常量、`cell_of` 自洽、`lineA` 覆盖 9 列、`zigzag` 覆盖全部 63 格、
偏航四方向（右 0° / 上 +90° / 下 -90° / 左 ±180°）、`circle` 不出格区。

> 偏航约定与 `cell_mapper` 一致：图像系 y 向下、逆时针为正，`yaw = atan2(-vy, vx)`。

## tools/offline_regression.py —— 归格一键回归

把「相机在动、动物在地上不动」这个场景**离线复现**：本工具按 zigzag 发 `/uav/pose`，
同时把 63 只动物（每格一只）的场地坐标**反投影**成像素坐标发到 `/vision/detection`，
再订阅 `/vision/cells` 与期望的 63 格比对。

```
本工具 ── /uav/pose ──────┐
        ── /vision/detection ──► cell_mapper_node ──► /vision/cells ──► 本工具比对
```

反投影是 `cell_mapper.px_to_map` 的**严格逆运算**，理想情况下每个动物都回到自己的格。

```bash
# 一键（自动拉起 cell_mapper_node，跑 90s 后给结论）
python3 03_slam/tools/offline_regression.py --spawn

# 分开跑
ros2 run uav_vision_control cell_mapper_node --ros-args -p fov_deg:=66.0
python3 03_slam/tools/offline_regression.py

# 零依赖自测（不需要 ROS）
python3 03_slam/tools/offline_regression.py --selftest
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--duration` | 90 | 运行时长（秒）；60cm/s 跑完一圈约 52s |
| `--speed` | 60.0 | 巡航线速度 cm/s |
| `--rate` | 10.0 | 发布频率 Hz |
| `--fov` | 66.0 | **必须与 `cell_mapper` 的 `fov_deg` 一致** |
| `--width/--height` | 1280/960 | 图像尺寸（需与 fov 匹配） |
| `--alt` | 120.0 | 高度 cm |
| `--spawn` | 关 | 自动 `ros2 run ... cell_mapper_node` |

输出示例：

```
服务帧数 517 | 期望 63 格 | 实际 63 格
  A1B1: {'peacock': 1}
  ...
[PASS] 归格完全正确
```

退出码 0 = PASS，1 = 有缺失/多余格。

> **离线已验证**：用真实 `CellMapper` 跑同一条 zigzag，518 帧后得到 **63 条轨迹 / 63 格**，
> 类别与数量全部正确；反投影往返误差 **0.0 cm**。ROS 路径上应该得到同样结果。

## 待办

- [ ] 场地实测：黑线/网格线在不同光照下的可探测性
- [ ] 选定主方案 + 备份方案，写方案对比到 `docs/`
- [x] 假位姿工具 `tools/fake_pose_pub.py`（无 GPS 时驱动归格链路）
- [ ] `gps_pose_node`：PX4 `VehicleLocalPosition` → 场地坐标 → `/uav/pose`（等 `/fmu/*` 诊断）
- [ ] 输出 `map`→`base_link` 的 TF
- [ ] 静态/动态精度测试（打点误差、漂移率）
