# vision_detector

## 一句话

**机载视觉的入口节点**：从摄像头/视频/图片读帧，做 YOLO11 推理，把检测框发布到 `/vision/detection`。

## 节点身份

| 项 | 值 |
|---|---|
| 所属包 | `uav_vision_control`（`ament_python`） |
| 可执行文件 | `vision_detector` |
| 节点名 | `vision_detector` |
| 类 | `VisionDetector(rclpy.node.Node)` |
| 源文件 | `02_control_ros2/src/uav_vision_control/uav_vision_control/vision_detector.py` |
| 推理模块 | `yolo_onnx.py`（ONNX 与 RKNN 共用解码） |
| 启动 | `ros2 launch uav_vision_control vision_detector.launch.py ...` 或 `ros2 run` |

## 用途

1. **采集**：用 OpenCV 打开摄像头序号、视频文件或静态图片；
2. **推理**：YOLO11n@640，5 类（peacock / wolf / monkey / elephant / tiger）；
3. **发布**：每帧转换成 `DetectionArray`，包含原图尺寸、每个框的 `class_id/label/confidence/x1,y1,x2,y2/cx,cy`；
4. **可选存图**：检测到高置信度目标时按间隔保存带框图（调 `save_det_*` 参数）。

### 两种推理后端

| `backend` | 运行位置 | 用途 |
|---|---|---|
| `onnx`（默认） | PC / Ubuntu，onnxruntime CPU | 调试、无板环境 |
| `rknn` | 鲁班猫 4，RKNN NPU | 实机部署 |

后端通过 `yolo_onnx.create_backend()` 选择，**节点的话题和消息不变**；模型路径传 `.onnx` 或 `.rknn`。单输出 `[1,4+nc,8400]` 和双输出 `boxes + scores` 都支持。

## 输入与输出

### 订阅

**无 ROS 话题订阅。**

它自己用 `cv2.VideoCapture` 打开 `video_source`；这不是 ROS 图像话题，也没有 `sensor_msgs/Image` 或 `cv_bridge`。

### 发布

| 话题 | 类型 | 频率 | 说明 |
|---|---|---|---|
| `/vision/detection` | `uav_vision_interfaces/DetectionArray` | `publish_rate`，默认 10 Hz | `header.frame_id` 默认 `camera`；带本帧 `image_width/image_height` |

消息定义：[DetectionArray.msg](../../02_control_ros2/src/uav_vision_interfaces/msg/DetectionArray.msg) / [Detection.msg](../../02_control_ros2/src/uav_vision_interfaces/msg/Detection.msg)。

### 服务

无。

## 与其他节点的关系

```text
相机 / 视频 / 图片
        │（节点自己采集，不是 ROS 话题）
        ▼
   vision_detector
        │ /vision/detection (DetectionArray)
        ├──────────────► cell_mapper_node  （统计格号、数量）
        └──────────────► flight_control    （视觉伺服）
```

| 关系 | 节点 | 说明 |
|---|---|---|
| 下游 | `cell_mapper_node` | 订阅 `/vision/detection`，负责归格和计数 |
| 下游 | `flight_control` | 也订阅 `/vision/detection`，拿框心做视觉伺服 |
| 测试替代 | `offline_regression` | 测试时它会**直接伪造** `/vision/detection`；此时 `vision_detector` 可以不开 |
| 无关系 | `serial_bridge` / `fake_pose_pub` | 不直接收发彼此的话题 |

`vision_detector` **不发布 `/uav/pose`、`/vision/cells`、`/gcs/command`**，也不订阅这些话题。

## 关键参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `backend` | `onnx` | `onnx` / `rknn` |
| `model_path` | 必填 | `.onnx` 或 `.rknn` |
| `video_source` | `0` | 摄像头序号 / 视频路径 / 图片路径 |
| `conf_threshold` | 0.25 | 置信度阈值 |
| `iou_threshold` | 0.45 | NMS 阈值 |
| `publish_rate` | 10.0 | 发布频率 Hz |
| `rknn_core` | `012` | RKNN NPU 核心 |
| `frame_id` | `camera` | Header frame_id |
| `save_det_dir` / `save_det_conf` / `save_det_interval` / `save_det_max` | 关 | 可选保存带框图 |

完整参数见 [uav_vision_control/README.md](../../02_control_ros2/src/uav_vision_control/README.md)。

## 当前边界

- **板端 MIPI 采集未接入本节点**：本节点用 OpenCV 打开设备；鲁班猫 4 上已验证的 MIPI/IMX415 采集在独立的 [rknn_realtime.py](../../01_vision/deploy/rknn_realtime.py) 中（`v4l2-ctl --stream-to=-` 读 NV12），不是 ROS 节点；
- 没有订阅 `sensor_msgs/Image`，因此目前不能通过“相机驱动节点 → ROS 图像话题”的方式替换采集；
- 不输出 TF，不计算激光光斑偏差；
- 板上 ROS 节点实际使用 USB 摄像头还是 MIPI，仍需在机载环境确认。

## 启动示例

```bash
# PC：ONNX
ros2 launch uav_vision_control mission.launch.py \
  backend:=onnx model_path:=$HOME/uav/best_2out.onnx video_source:=0

# 鲁班猫：RKNN（当前节点采集方式支持的情况下）
ros2 run uav_vision_control vision_detector --ros-args \
  -p backend:=rknn -p model_path:=$HOME/uav/best_int8_split_v5.rknn -p video_source:=0
```
