# serial_bridge

## 一句话

**机载 ROS 2 与 STM32 地面站之间的串口桥**：上行把归格结果编成 EV 帧，下行解析地面站 CMD 帧并发布 `/gcs/command`。

## 节点身份

| 项 | 值 |
|---|---|
| 所属包 | `uav_vision_control`（虽然是通信节点，代码放在该包） |
| 可执行文件 | `serial_bridge` |
| 节点名 | `serial_bridge` |
| 类 | `SerialBridge(rclpy.node.Node)` |
| 源文件 | `02_control_ros2/src/uav_vision_control/uav_vision_control/serial_bridge_node.py` |
| 协议模块 | `serial_proto.py`（CRC-8、EV/CMD/ACK 编解码） |
| 启动 | 无 launch 文件，手动 `ros2 run` |

## 用途

1. **上行（机载 → 地面站）**：订阅 `/vision/cells`；某个 `(格号, 类别)` 的计数**增大**时，发送 `$EV,<seq>,<cell>,<cls>,<cnt>,<conf>*<CRC8>`；重复不变不重发；
2. **下行（地面站 → 机载）**：串口线程接收字节流，20Hz 定时器取出完整行、校验 CRC，解析 `$CMD,<NAME>,<ARG>*<CRC8>`，然后发布 `/gcs/command`；
3. **ACK**：对 CMD 回 `$ACK,<NAME>*<CRC8>`；
4. **RESET 联动**：收到 `RESET` 时清空自身发送缓存/序号，并调用 `/cell_mapper_node/reset` 服务；
5. 没有硬件时可以 `-p simulate:=true`，只打印 TX，不占串口。

## 输入与输出

### 订阅

| 话题 | 类型 | 来源 | 说明 |
|---|---|---|---|
| `/vision/cells` | `uav_vision_interfaces/CellReport` | `cell_mapper_node` | 只处理逐格 `cells`，且只发计数增大的项 |

### 发布

| 话题 | 类型 | 触发 | 说明 |
|---|---|---|---|
| `/gcs/command` | `uav_vision_interfaces/GcsCommand` | 收到合法地面站 CMD | `TAKEOFF/ESTOP/LAND/RESET/PING` 的枚举和原始 name/arg |

### 服务调用

| 服务 | 类型 | 说明 |
|---|---|---|
| `/cell_mapper_node/reset` | `std_srvs/srv/Trigger` | 收到 `RESET` 时异步调用；服务不可用会告警 |

### 串口 I/O

| 接口 | 说明 |
|---|---|
| 物理串口 | 默认 `/dev/ttyUSB0`，`115200 8N1`（参数可改） |
| 上行帧 | `$EV,...*CRC8\n` |
| 下行帧 | `$CMD,NAME,ARG*CRC8\n` |
| 回执 | `$ACK,NAME*CRC8\n` |

协议细节、帧格式和测试向量见 [05_ground_station/README.md](../../05_ground_station/README.md)。

## 与其他节点的关系

```text
STM32 地面站 ──串口 EV/CMD/ACK── serial_bridge
                                      │ 订阅 /vision/cells
                                      │ 发布 /gcs/command ──► [当前没有订阅者]
                                      └──服务调用──► cell_mapper_node: reset
```

| 关系 | 节点 | 说明 |
|---|---|---|
| 上游 | `cell_mapper_node` | 订阅 `/vision/cells`；`RESET` 时调用其 `reset` 服务 |
| 外部对端 | STM32 地面站 | 串口物理连接，不是 ROS 节点 |
| 下游 | 未来的任务/航线节点 | 预期订阅 `/gcs/command`；**现在没有订阅者** |
| 无直接关系 | `vision_detector` / `fake_pose_pub` / `flight_control` | 不互相直接订阅 |

**目前的关键缺口**：`TAKEOFF / ESTOP / LAND / RESET / PING` 中，只有 `RESET`（调用归格 reset）和 `PING`（回 ACK）有实际效果；`TAKEOFF/LAND/ESTOP` 只被发布到 `/gcs/command`，**没有被任何节点执行**，`flight_control` 目前也不订阅 `/gcs/command`。

## 关键参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `port` | `/dev/ttyUSB0` | 串口设备 |
| `baud` | 115200 | 波特率 |
| `simulate` | false | true 时不占串口，只打印 |
| `min_conf` | 0.25 | 低于此平均置信度的格项不上报 |
| `send_ack` | true | 是否回 ACK |
| `mapper_reset_service` | `/cell_mapper_node/reset` | RESET 时调用的服务 |

## 启动示例

```bash
ros2 run uav_vision_control serial_bridge --ros-args \
  -p port:=/dev/ttyUSB0 -p baud:=115200
```

没有硬件时：

```bash
ros2 run uav_vision_control serial_bridge --ros-args -p simulate:=true
```

## 当前边界

- 没有 launch 文件；没有被 `mission.launch.py` 包含；
- 没有命令执行端；
- 串口桥只做协议/设备 I/O，不维护任务状态；
- 无线数传（亿佰特 E34-2G4D27D）和地面站之间的实际参数尚未联调。
