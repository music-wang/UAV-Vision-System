# fake_pose_pub

## 一句话

**没有真实 GPS/SLAM 时的假位姿测试工具**：按预设轨迹持续发布 `/uav/pose`，让 `cell_mapper_node` 可以在没有真实定位的情况下跑通归格逻辑。

## 节点身份

| 项 | 值 |
|---|---|
| 位置 | `03_slam/tools/fake_pose_pub.py`（**独立脚本，不在 ROS 包内**） |
| 节点名 | `fake_pose_pub` |
| 类 | `FakePosePub(rclpy.node.Node)` |
| 是否安装 | 否；没有 `setup.py` / `console_scripts`，需手动 `python3` 运行 |
| 性质 | 测试/开发工具，不是运行时依赖 |

## 用途

1. 在 `03_slam` 尚未有真实定位节点时，驱动 `/uav/pose`；
2. 生成多种场地轨迹：`static`（静止）、`lineA`、`lineB`、`circle`、`zigzag`（覆盖全场）；
3. 模拟 GPS 抖动（`noise_cm`）和掉点（`dropout_pct/dropout_period`）；
4. 配合 `cell_mapper_node` 验证“位姿失效不归格”“航向符号”“鱼骨扫场”等行为；
5. 零依赖自测：`--selftest` 不启动 ROS 也能验证轨迹/格号常量。

## 输入与输出

### 订阅

无。

### 发布

| 话题 | 类型 | 频率 | 说明 |
|---|---|---|---|
| `/uav/pose` | `uav_vision_interfaces/UavPose` | 默认 10 Hz | 场地坐标、yaw、高度、`valid` |

### 服务

无。

## 与其他节点的关系

```text
fake_pose_pub ──/uav/pose──► cell_mapper_node ──/vision/cells──► ...
```

| 关系 | 节点 | 说明 |
|---|---|---|
| 下游 | `cell_mapper_node` | 本工具是 `/uav/pose` 的测试发布者；没有别的输入时，归格节点仍需 `/vision/detection` 才能工作 |
| 配合 | `vision_detector` | 若要单独测试归格，需另外有检测话题（例如 `vision_detector` 或 `offline_regression` 直接伪造） |
| 同类工具 | `offline_regression` | 后者同时发假检测和假位姿，适合一键回归 |
| 无关系 | `serial_bridge` / `flight_control` | 不直接订阅本工具话题；`flight_control` 使用 PX4 local position |
| 未来替代 | GPS/SLAM 位姿节点 | 真实定位节点上线后，本工具只保留给离线测试 |

## 关键参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `mode` | `zigzag` | `static` / `lineA` / `lineB` / `circle` / `zigzag` |
| `rate` | 10.0 | 发布频率 Hz |
| `speed_cm_s` | 30.0 | 线速度 cm/s |
| `radius_cm` | 100.0 | `circle` 半径 |
| `yaw_deg` | 0.0 | 固定偏航（图像系逆时针为正） |
| `yaw_follow` | false | 按速度方向自动计算 yaw |
| `alt_cm` | 120.0 | 高度 |
| `valid` | true | 置 false 可测试“失效帧不归格” |
| `noise_cm` | 0.0 | 加性高斯噪声，模拟抖动 |
| `dropout_pct` | 0.0 | 周期性丢点百分比 |
| `dropout_period` | 2.0 | 丢点周期（秒） |

## 启动示例

```bash
# 牛耕式扫场，供 cell_mapper 回归
python3 03_slam/tools/fake_pose_pub.py --ros-args -p mode:=zigzag -p speed_cm_s:=60

# 模拟每 2 秒掉 1 秒位姿
python3 03_slam/tools/fake_pose_pub.py --ros-args \
  -p dropout_pct:=50 -p dropout_period:=2.0

# 不依赖 ROS 的自测
python3 03_slam/tools/fake_pose_pub.py --selftest
```

## 当前边界

- 只是测试工具，不提供真实定位，不是比赛运行方案；
- 不在任何 launch 文件里；
- 轨迹常数和 `cell_mapper` 共用同一套：格区 450×350 cm，格心 50..450 / 50..350；
- 没有 TF；只发 `UavPose` 消息。
