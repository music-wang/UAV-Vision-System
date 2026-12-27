# ROS 2 节点文档

> 对应仓库 `main` 的 ROS 代码（2026-12-27 读取）。以源码为准；这里解释节点用途、封装方式和订阅关系。
>
> **节点**是独立进程；**话题**是发布/订阅的命名数据流；**服务**是请求/响应。话题名默认全局，不加 namespace。

## 一、当前运行时节点

由 `colcon build` 安装、可从 ROS 2 启动的节点共 **4 个**：

| 节点 | 包 | 类型 | 一句话 | 详细文档 |
|---|---|---|---|---|
| `vision_detector` | `uav_vision_control` | 运行时 | 抓相机/视频/图片，YOLO11 推理，发布检测框 | [vision_detector.md](vision_detector.md) |
| `cell_mapper_node` | `uav_vision_control` | 运行时 | 检测框 + 位姿 → 9×7 格号，跨帧去重计数 | [cell_mapper_node.md](cell_mapper_node.md) |
| `serial_bridge` | `uav_vision_control` | 运行时 | ROS 2 ↔ STM32 地面站串口桥；发 EV、收 CMD、回 ACK | [serial_bridge.md](serial_bridge.md) |
| `flight_control` | `uav_flight_control` | 运行时 | PX4 uXRCE-DDS 接口：视觉伺服 + Offboard 安全起飞 | [flight_control.md](flight_control.md) |

## 二、测试工具节点

以下两个虽然用 `rclpy` 实现，但**不是** `console_scripts`，不在正式启动链路里：

| 节点 | 文件 | 用途 | 详细文档 |
|---|---|---|---|
| `fake_pose_pub` | `03_slam/tools/fake_pose_pub.py` | 没有真实位姿时，用预设轨迹发布 `/uav/pose` | [fake_pose_pub.md](fake_pose_pub.md) |
| `offline_regression` | `03_slam/tools/offline_regression.py` | 假位姿 + 假检测 → 真实 `cell_mapper_node`，回归归格正确性 | [offline_regression.md](offline_regression.md) |

外部组件（**不是本仓库 ROS 节点**）：PX4 飞控、MicroXRCEAgent、STM32 地面站、`01_vision/deploy/rknn_realtime.py` 独立板端程序、`05_ground_station/scripts/gcs_sim.py`。

## 三、当前拓扑

```text
                       /vision/detection
                        (DetectionArray)
                   ┌──────────┴──────────┐
                   ▼                     ▼
          cell_mapper_node          flight_control
                   │                     │
/uav/pose ─────────┤                     ├─ /fmu/out/vehicle_status
(UavPose)          │                     ├─ /fmu/out/vehicle_local_position
                   ▼                     ├─ /fmu/in/offboard_control_mode
             /vision/cells               ├─ /fmu/in/trajectory_setpoint
               (CellReport)              └─ /fmu/in/vehicle_command
                   │                            │
                   ▼                            ▼
             serial_bridge ──串口──► STM32 地面站          PX4
                   ▲
                   └─ /gcs/command (GcsCommand) 当前没有订阅者
```

- `vision_detector` 是唯一一个**没有 ROS 订阅**、只从设备/文件读输入的节点；
- `/vision/detection` 同时被 `cell_mapper_node` 和 `flight_control` 订阅，这是有意设计：一条做统计，一条做视觉伺服；
- `cell_mapper_node` 目前依赖的 `/uav/pose` 只有测试工具发布，没有真实定位节点；
- `serial_bridge` 发布的 `/gcs/command` 目前没有订阅者。

## 四、launch 文件

| launch | 启动内容 |
|---|---|
| `uav_vision_control/launch/vision_detector.launch.py` | `vision_detector` |
| `uav_vision_control/launch/mission.launch.py` | `vision_detector` + `cell_mapper_node`（**不是完整任务 launch**） |
| `uav_flight_control/launch/flight_control.launch.py` | `flight_control` |

`serial_bridge` 目前没有 launch 文件，手动 `ros2 run`。

## 五、当前缺口

- 无真实 `/uav/pose` 发布者；`03_slam` 只有假位姿工具，真实定位节点未写；
- 无任务/航线执行节点，`/gcs/command` 无订阅者；`TAKEOFF/LAND/ESTOP` 目前不会被执行；
- 无 `/uav/pose` 对应的 TF（`map`→`base_link`）；
- `/fmu/*` 话题尚未在实机验证；
- ROS 视觉节点使用 `cv2.VideoCapture`，板端 MIPI 采集仍留在 [rknn_realtime.py](../../01_vision/deploy/rknn_realtime.py)，尚未接进 `vision_detector`；
- `03_slam` 的真实 SLAM/GPS 定位方案尚未定稿。

## 六、未来节点

详见 [future_nodes.md](future_nodes.md)：`gps_pose_node`、真实 SLAM/MID-360 位姿节点、任务/航线执行节点（未定名）、LED、光斑偏差估计、TF 发布等。
