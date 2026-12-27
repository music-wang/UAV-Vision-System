# 未来计划节点 / 模块（尚未实现）

> 这里列的是**根据当前 `02_control_ros2`、`03_slam`、`01_vision` 的 TODO 和接口职责整理出的计划项**，不是已存在节点。
> 仓库还没有给多数未来节点定名、定包、定消息类型；下面明确标出“已有名称”与“未定名”。

## 1. `gps_pose_node`（名称已明确，未实现）

- 依据：`03_slam/README.md` 待办；
- 目标：把 PX4 的 `VehicleLocalPosition` 换算成场地坐标，发布 `/uav/pose`；
- 预期输入：`/fmu/out/vehicle_local_position`（经 MicroXRCEAgent）；
- 预期输出：`/uav/pose`（`UavPose`）；
- 预期关系：`cell_mapper_node` 的上游；未来可能同时发 `map`→`base_link` TF；
- 状态：没有源码，等 `/fmu/*` 诊断结果；室内 GPS 不可用，真实定位方案仍未定。

## 2. 真实 SLAM / MID-360 位姿节点（未定名）

- 依据：`03_slam` 方案；MID-360S 尚未到货；
- 目标：用 MID-360/LIO 或视觉定位提供全局 x/y/yaw；
- 预期输出：`/uav/pose`，可能还有 `map`→`base_link` TF；
- 预期关系：`cell_mapper_node` 的真实位姿上游；
- 状态：**无代码**；未到货，节点名和接口未定。

## 3. 任务 / 航线执行节点（未定名）

- 依据：`02_control_ros2` 待办“航线执行器 + 禁飞区绕行”；
- 预期职责：
  - 订阅 `/gcs/command`，处理 `TAKEOFF / LAND / ESTOP / RESET / PING`；
  - 根据场地坐标/格号执行航线，避让禁飞区；
  - 接收 `/uav/pose`，可能使用 `/vision/cells` 做进度/统计；
  - 发布飞行进度/状态给地面站；
  - 控制 45° 斜降和 LED；
- 预期接口：
  - 输入：`/gcs/command`、`/uav/pose`、`/fmu/out/*`；
  - 输出：可能通过 `/fmu/in/trajectory_setpoint` 控制，或者扩展 `flight_control`；
- 状态：**没有代码**；名字/包/消息类型都未定。

> 当前 `flight_control` 已经每 30Hz 写 `/fmu/in/trajectory_setpoint` 和心跳。未来任务节点要么成为唯一写者，要么和 `flight_control` 合并/模式切换；**不能两个节点同时抢写**。

## 4. LED 控制（未定名）

- 依据：`02_control_ros2` 待办“LED 灯效”、赛题发挥项；
- 目标：开始降落时闪烁；
- 预期：可能并入任务节点或 `flight_control`，也可能单独一个 LED 驱动节点；目前未定；
- 状态：无代码。

## 5. 光斑检测 / 偏差估计（未定名）

- 依据：`01_vision/README.md` 待办；`02_control_ros2` 的输入里提到“光斑偏差”；
- 目标：检测激光光斑，输出其相对动物轮廓/画面中心的偏差，供视觉伺服闭环；
- 预期：属于视觉侧模块/节点，需新增消息；
- 状态：无代码、无消息定义。

## 6. `map`→`base_link` TF 发布（可能并入位姿节点）

- 依据：`03_slam/README.md` 待办；
- 目标：把位置/姿态接入 ROS TF 树；
- 现状：没有 TF 发布；`/uav/pose` 只是消息，不是 TF。

## 7. 不是节点但会一起补的基础件

- **航线/进度/光斑等新消息**：当前 `uav_vision_interfaces` 只有 `Detection*`、`Cell*`、`UavPose`、`GcsCommand`；`GcsCommand` 只有命令+一个 `arg`，不能承载整条航线；
- **MIPI/IMX415 采集接入 ROS**：代码已加入 `vision_detector`（`video_source:=mipi`），独立脚本 `01_vision/deploy/rknn_realtime.py` 仍保留；还差板端用 ROS 节点复测；
- **`/fmu/*` 实机验证**：`px4_msgs` 版本对齐了，但 MicroXRCEAgent 与飞控话题还没实测；
- **地面站航线下传/无线联调**：地面站 README 的“下一步联调”还包含亿佰特 E34-2G4D27D 无线透传、航线下传、CMD/ACK 闭环。

## 8. 未来拓扑示意

```text
GCS 串口 ──► serial_bridge ──► /gcs/command ──► 任务/航线节点（未来）
                                                ├─ /uav/pose
                                                │     ▲
                                                │     └─ GPS/SLAM 位姿节点（未来）
                                                ├─ /fmu/out/*
                                                ├─ /vision/cells?
                                                └─ /fmu/in/* 或交给扩展后的 flight_control
```

与当前相比，完整任务链路至少还需要：

1. 真实定位节点 → `/uav/pose`；
2. 任务/航线执行节点 → 消费 `/gcs/command`，产生航线和状态；
3. 解决 `/fmu/in/trajectory_setpoint` 的唯一写者；
4. 任务/进度/航线消息和地面站联调。
