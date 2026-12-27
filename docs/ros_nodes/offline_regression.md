# offline_regression

## 一句话

**归格链路的离线回归测试工具**：自己同时发假位姿和 63 个动物的假检测框，订阅 `cell_mapper_node` 的 `/vision/cells`，检查 63 个格是否都归对。

## 节点身份

| 项 | 值 |
|---|---|
| 位置 | `03_slam/tools/offline_regression.py`（独立脚本，不在 ROS 包内） |
| 节点名 | `offline_regression` |
| 类 | `OfflineRegression(rclpy.node.Node)` |
| 是否安装 | 否；手动 `python3` 运行 |
| 性质 | 离线测试/回归工具，不是运行时节点 |

## 用途

1. 按 zigzag 轨迹发布 `/uav/pose`（模拟相机在移动）；
2. 把 63 个动物的场地坐标（每格一只）**反投影**成像素坐标，发布 `/vision/detection`；
3. 订阅 `/vision/cells`，与期望的 63 格/类别进行比对；
4. 可以 `--spawn` 自动拉起一个真实的 `cell_mapper_node`；
5. 退出码 0 = PASS，1 = 有缺失/多余/类别错误；
6. `--selftest` 可在不装 ROS 时验证几何和常量。

## 输入与输出

### 订阅

| 话题 | 类型 | 来源 | 说明 |
|---|---|---|---|
| `/vision/cells` | `uav_vision_interfaces/CellReport` | `cell_mapper_node` | 收集归格结果，和期望比对 |

### 发布

| 话题 | 类型 | 说明 |
|---|---|---|
| `/uav/pose` | `uav_vision_interfaces/UavPose` | 模拟无人机位姿 |
| `/vision/detection` | `uav_vision_interfaces/DetectionArray` | 模拟 63 只动物的检测框（反投影） |

### 服务

无。

## 与其他节点的关系

```text
offline_regression
   ├──/uav/pose──────────────┐
   └──/vision/detection──────┤
                             ▼
                      cell_mapper_node ──/vision/cells──► offline_regression（比对）
```

| 关系 | 节点 | 说明 |
|---|---|---|
| 下游 | `cell_mapper_node` | 本工具是它的假输入源，并订阅它的输出；可用 `--spawn` 自动启动 |
| 替代 | `fake_pose_pub` + `vision_detector` | 测试归格时不需要这两个，本工具同时包办两种假输入 |
| 无关系 | `serial_bridge` / `flight_control` | 不直接通信；不做串口上报或飞控控制 |
| 无关系 | 真实相机 | 不读取相机，不依赖板端/AE/MIPI |

## 关键参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--duration` | 90 | 运行时长（秒） |
| `--speed` | 60.0 | 巡航线速度 cm/s |
| `--rate` | 10.0 | 发布频率 Hz |
| `--fov` | 66.0 | 必须与 `cell_mapper_node` 的 `fov_deg` 一致 |
| `--width` / `--height` | 1280 / 960 | 图像尺寸；需与 FOV 匹配 |
| `--alt` | 120.0 | 高度 cm |
| `--spawn` | 关 | 自动拉起 `cell_mapper_node` |

## 启动示例

```bash
# 一键：自动拉起 cell_mapper_node
python3 03_slam/tools/offline_regression.py --spawn

# 先起归格节点，再跑回归
ros2 run uav_vision_control cell_mapper_node --ros-args -p fov_deg:=66.0
python3 03_slam/tools/offline_regression.py

# 零依赖自测
python3 03_slam/tools/offline_regression.py --selftest
```

## 当前边界

- 只验证 `/vision/detection` + `/uav/pose` → `/vision/cells` 的数学/算法链路；
- 不验证真实相机、模型检测、串口、PX4 或整机任务；
- 假检测是严格反投影生成，理想条件下结果偏乐观；
- 仍在 `03_slam` 目录下，但不是正式定位节点。
