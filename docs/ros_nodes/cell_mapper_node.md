# cell_mapper_node

## 一句话

**把检测结果和无人机位姿合成“某格 × 某类 × 几只”**，发布 `/vision/cells`，供地面站和后续任务层使用。

## 节点身份

| 项 | 值 |
|---|---|
| 所属包 | `uav_vision_control`（`ament_python`） |
| 可执行文件 | `cell_mapper_node` |
| 节点名 | `cell_mapper_node` |
| 类 | `CellMapperNode(rclpy.node.Node)` |
| 源文件 | `02_control_ros2/src/uav_vision_control/uav_vision_control/cell_mapper_node.py` |
| 算法模块 | `cell_mapper.py`（与 `01_vision/scripts/cell_mapper.py` 同步维护） |
| 启动 | `mission.launch.py` 会与 `vision_detector` 一起起；也可以 `ros2 run` 单独起 |

## 用途

1. 用相机 FOV、离地高度、机身位置和 yaw，把检测框中心从像素坐标投到场地厘米坐标；
2. 把场地坐标换成 `AnBm` 格号；
3. 对同一目标做跨帧跟踪/确认，避免一帧误检和重复计数；
4. 按 `(格号, 类别)` 汇总只数，同时生成五类合计；
5. 定时发布 `CellReport`，供 `serial_bridge` 发往地面站。

### 处理前提

- `DetectionArray` 必须带 `image_width`/`image_height`；
- `/uav/pose` 必须是新鲜、`valid=true` 的；
- 没有新鲜位姿时，**整帧跳过，不做“瞎猜”**，并输出节流告警；
- 图像尺寸变化会重建统计，原有统计清零。

## 输入与输出

### 订阅

| 话题 | 类型 | 来源 | 说明 |
|---|---|---|---|
| `/vision/detection` | `uav_vision_interfaces/DetectionArray` | `vision_detector`（测试时可为 `offline_regression`） | 每帧的检测框和图像尺寸 |
| `/uav/pose` | `uav_vision_interfaces/UavPose` | 当前为 `fake_pose_pub` / `offline_regression`；未来为 GPS/SLAM 位姿节点 | 场地坐标 `x_cm/y_cm/yaw_deg/alt_cm/valid` |

### 发布

| 话题 | 类型 | 频率 | 说明 |
|---|---|---|---|
| `/vision/cells` | `uav_vision_interfaces/CellReport` | 默认 2 Hz | `served_frames`、`confirmed_cells`、逐格 `cells`、全场合计 `totals` |

消息定义：[CellReport.msg](../../02_control_ros2/src/uav_vision_interfaces/msg/CellReport.msg) / [CellCount.msg](../../02_control_ros2/src/uav_vision_interfaces/msg/CellCount.msg)。

### 服务

| 服务 | 类型 | 调用方 | 说明 |
|---|---|---|---|
| `~/reset`（默认 `/cell_mapper_node/reset`） | `std_srvs/srv/Trigger` | `serial_bridge` 收到地面站 `RESET` 时调用 | 清空归格统计 |

## 与其他节点的关系

```text
vision_detector ──/vision/detection──┐
                                     ├──► cell_mapper_node ──/vision/cells──► serial_bridge
/uav/pose（假位姿 / 未来 GPS/SLAM）──┘
```

| 关系 | 节点 | 说明 |
|---|---|---|
| 上游 | `vision_detector` | 提供检测框 |
| 上游 | `fake_pose_pub` / 未来位姿节点 | 提供 `/uav/pose`；没有位姿时本节点不工作 |
| 下游 | `serial_bridge` | 订阅 `/vision/cells`，把新增计数发到 STM32 地面站 |
| 服务调用 | `serial_bridge` | 收到 `RESET` 时调用本节点的 `~/reset` |
| 无直接关系 | `flight_control` | `flight_control` 不订阅 `/vision/cells`，不消费归格结果 |
| 无关系 | `/gcs/command`、`/fmu/*` | 本节点不发布/不订阅 |

> 注意：`cell_mapper_node` 目前**没有真实 `/uav/pose` 来源**；真实场景下它只有接了 GPS/SLAM 位姿节点才会输出有效统计。

## 关键参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `fov_deg` | 66.0 | 相机水平视场角，影响像素→地面换算 |
| `alt_default_cm` | 120.0 | 位姿没给高度时使用 |
| `match_cm` | 25.0 | 同一目标的地面距离阈值（跨帧去重） |
| `confirm_hits` | 3 | 至少出现多少次才算确认 |
| `max_miss` | 3 | 连续丢帧后允许新建轨迹 |
| `min_conf` | 0.25 | 低于此值的框不参与归格 |
| `pose_timeout` | 0.5 | 位姿超时（秒）；超时跳帧 |
| `publish_rate` | 2.0 | `/vision/cells` 发布频率 |

## 当前边界

- 没有真实定位源，真实归格链路未闭环；
- 固定 FOV / 定高假设，尚未做相机内参和畸变标定；
- 没有输出 `map`→`base_link` TF，位置只通过 `UavPose` 消息传递；
- `cell_mapper.py` 在 `01_vision/scripts` 和 ROS 包中各有一份，改算法要同步两份；
- 不直接控制飞控、不产生航线、不处理地面站命令。

## 启动示例

```bash
# 与 vision_detector 一起（mission.launch.py 只起这两个）
ros2 launch uav_vision_control mission.launch.py \
  backend:=onnx model_path:=$HOME/uav/best_2out.onnx video_source:=0

# 单独起归格节点
ros2 run uav_vision_control cell_mapper_node --ros-args -p fov_deg:=66.0

# 清空统计
ros2 service call /cell_mapper_node/reset std_srvs/srv/Trigger
```
