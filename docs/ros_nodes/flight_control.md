# flight_control

## 一句话

**PX4 的 uXRCE-DDS 接口节点**：持续发 Offboard 心跳/速度 setpoint，处理“先切 Offboard 再解锁”的安全起飞，并做基于 `/vision/detection` 的视觉伺服。

## 节点身份

| 项 | 值 |
|---|---|
| 所属包 | `uav_flight_control`（`ament_python`） |
| 可执行文件 | `flight_control` |
| 节点名 | `flight_control` |
| 类 | `FlightControl(rclpy.node.Node)` |
| 源文件 | `02_control_ros2/src/uav_flight_control/uav_flight_control/flight_control_node.py` |
| 依赖 | `px4_msgs`（`release/1.17`，对应 PX4 v1.17.0）、`uav_vision_interfaces` |
| 启动 | `ros2 launch uav_flight_control flight_control.launch.py ...` |

## 用途

1. **视觉伺服**：订阅 `/vision/detection`，选离画面中心最近的框（可切 `conf`/`largest`），按像素偏差 → 米 → NED 速度，限幅后发给 PX4；
2. **Offboard 心跳**：30Hz 发 `OffboardControlMode(velocity=True)`；
3. **安全起飞序列**：心跳持续 ≥1s → 切 Offboard → 2s 内确认 `nav_state==14` → 解锁；
4. **失效保护**：视觉丢目标超过 1s 或没有框时输出零速度悬停；**不会自动降落**；
5. 退出时补发一帧零速度。

## 输入与输出

### 订阅

| 话题 | 类型 | 来源 | 说明 |
|---|---|---|---|
| `/vision/detection` | `uav_vision_interfaces/DetectionArray` | `vision_detector`（测试时可是 `offline_regression`） | 框心用于视觉伺服；默认选离画面中心最近的目标 |
| `/fmu/out/vehicle_status` | `px4_msgs/VehicleStatus` | PX4，经 MicroXRCEAgent | `arming_state`、`nav_state` |
| `/fmu/out/vehicle_local_position` | `px4_msgs/VehicleLocalPosition` | PX4，经 MicroXRCEAgent | 高度 `z` 和 `heading`，用于像素→米的换算 |

### 发布

| 话题 | 类型 | 频率 | 说明 |
|---|---|---|---|
| `/fmu/in/offboard_control_mode` | `px4_msgs/OffboardControlMode` | 30Hz 默认 | Offboard 心跳，`velocity=True` |
| `/fmu/in/trajectory_setpoint` | `px4_msgs/TrajectorySetpoint` | 30Hz 默认 | NED 速度；位置/加速度设为 NaN |
| `/fmu/in/vehicle_command` | `px4_msgs/VehicleCommand` | 状态机触发 | `DO_SET_MODE(176,1,6)`、`COMPONENT_ARM_DISARM(400,1,0)` |

### 服务

| 服务 | 类型 | 说明 |
|---|---|---|
| `~/start`（默认 `/flight_control/start`） | `std_srvs/srv/Trigger` | 手动启动安全起飞序列；目前没有节点自动调用 |

## 与其他节点的关系

```text
vision_detector ──/vision/detection──► flight_control ──/fmu/in/*──► PX4
                                             ▲                        │
/fmu/out/vehicle_status ─────────────────────┤                        │
/fmu/out/vehicle_local_position ─────────────┘◄───────────────────────┘
                                             │
                                       MicroXRCEAgent（外部）
```

| 关系 | 节点/组件 | 说明 |
|---|---|---|
| 上游 | `vision_detector`（或测试用 `offline_regression`） | 提供检测框，作为视觉伺服目标 |
| 对端 | PX4（经 MicroXRCEAgent） | 通过 `/fmu/in/*`、`/fmu/out/*` 通信 |
| 无直接关系 | `cell_mapper_node` | 不订阅 `/vision/cells`；不知道当前格号/航线 |
| 无直接关系 | `serial_bridge` | 不订阅 `/gcs/command`；地面站命令目前接不到它 |
| 无直接关系 | `fake_pose_pub` | 不使用 `/uav/pose`；高度/yaw 直接取 PX4 的 local position |
| 外部 | MTF-01 / 光流 | 不是 ROS 节点；PX4 内部融合，结果体现在 `/fmu/out/vehicle_local_position` |

**注意**：现在的 `flight_control` 只做“视觉追一个目标 + 安全起飞”，**不是航线执行器**；没有航点、禁飞区、45° 降落、LED、任务状态机。

## 安全起飞时序（代码写死）

1. 等 `vehicle_status` 和 `vehicle_local_position` 有数据；
2. 持续发 Offboard 心跳，至少 `prestream_sec=1s` 且确实发出过心跳；
3. 发 `DO_SET_MODE(main_mode=6)` 请求切 Offboard；
4. 最多等 `OFFBOARD_CONFIRM_TIMEOUT_S=2s`，确认 `nav_state==14`；
5. 确认后才发解锁命令；
6. 解锁且 Offboard 后进入视觉引导。

如果第 4 步超时，会停止解锁流程，不会“以为在 Offboard”而继续解锁。

## 关键参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `fx` / `fy` | 985.6 | 相机焦距（像素） |
| `alt_default` | 1.20 | 拿不到飞控高度时的替代高度（米） |
| `camera_top_is_forward` | true | 画面“上”是否对应机身前 |
| `kp` | 0.8 | 速度 = kp × 偏差（1/s） |
| `max_vel` | 0.5 | 速度限幅 m/s |
| `vision_timeout` | 1.0 | 视觉超时（秒）→ 零速度悬停 |
| `target_select` | center | `center` / `conf` / `largest` |
| `min_conf` | 0.25 | 参与控制的检测置信度下限 |
| `setpoint_rate` | 30.0 | 心跳/setpoint 频率 |
| `desired_alt` | -1.0 | ≤0 时高度环关闭（vz=0） |
| `auto_arm` | false | 启动即开始安全起飞序列 |
| `dry_run` | false | 只发零速度，不切模式、不解锁 |

## QoS 与外部依赖

- `/fmu/in/*`、`/fmu/out/*` 用 **BEST_EFFORT + VOLATILE + depth 1**；
- `/vision/detection` 用默认 QoS（reliable、depth 10）；
- PX4 侧需要 `UXRCE_DDS_CFG`、串口波特率与 `MicroXRCEAgent` 对齐；
- `/fmu/*` 话题尚未在实机验证。

## 当前边界

- 不订阅 `/uav/pose`、`/vision/cells`、`/gcs/command`；
- 不执行航线/禁飞区；
- 不做 45° 斜降、LED、任务结束逻辑；
- 视觉目标是“离画面中心最近的任何一类”，不按格号/类别筛选；
- 目前是 `/fmu/in/trajectory_setpoint` 的唯一写者；未来增加任务节点时必须解决写权冲突。

## 启动示例

```bash
# 只发零速度，联调话题和频率
ros2 launch uav_flight_control flight_control.launch.py dry_run:=true

# 手动触发安全起飞序列
ros2 service call /flight_control/start std_srvs/srv/Trigger
```
