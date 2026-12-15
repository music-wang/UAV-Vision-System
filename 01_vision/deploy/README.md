# 01_vision/deploy — RK3588（鲁班猫 4）部署

把 `runs/2025h_real_v2/weights/best.onnx` 转成 `.rknn`，并在板子上跑推理。

| 脚本 | 跑在哪 | 作用 |
|---|---|---|
| `split_output_onnx.py` | PC | 把单输出拆成 `boxes` + `scores`，解决 int8 分数被量化吃掉（§10） |
| `convert_rknn.py` | Ubuntu x86 | ONNX → RKNN（FP16 / int8） |
| `rknn_inference.py` | 板子 | 单图/目录/视频推理，`--benchmark` 测纯推理耗时 |
| `rknn_realtime.py` | 板子 | 实时相机推理，录像 + JSONL + 裁剪 + 曝光控制（§11） |
| `board_test.ps1` | Windows | 一键推送 + 校验 + 跑通（§8） |

## 0. 先看清这个模型的实际输出

用你导出的 `best.onnx`（10.2 MB）实测：

```
INPUT   images  [1, 3, 640, 640]   float32, RGB, 0~1
OUTPUT  output0 [1, 9, 8400]       float32
        通道 0~3 = xywh，单位是 640 输入下的**像素**（不是归一化、不是格子）
        通道 4~8 = 5 类分数，**已经过 sigmoid**（0~1）
```

也就是说 `simplify=True` 导出时 **DFL 和 sigmoid 已经烘进图里**了。板端**不需要再解 DFL**，
只差四步：转置 → 阈值筛选 → xywh→xyxy → NMS。`rknn_inference.py` 就是按这个写的，
并且已经和 ultralytics 的结果逐框对齐验证过（同一张图：elephant 0.95 / peacock 0.95 /
tiger 0.94 / peacock 0.92，坐标误差 ≤2px）。

> 如果你的 ONNX 输出是 `[1, 84, 8400]` 之外的其他形状（比如多输出、或带 NMS 的 3 输出），
> 用 `netron` 打开确认；本脚本只按上面这一种写。

## 1. 转换环境（Ubuntu x86_64）

`rknn-toolkit2` 只有 **x86_64 Linux** 的轮子，Windows / ARM 上都装不了。

```bash
# 建议独立环境，python 3.10（2.3.x 支持 3.8~3.12）
conda create -n rknn python=3.10 -y
conda activate rknn

# 方式一：从 airockchip 仓库拿对应版本的 whl（推荐，版本要对齐板端 runtime）
git clone https://github.com/airockchip/rknn-toolkit2
pip install rknn-toolkit2/packages/rknn_toolkit2-2.3.*-cp310-cp310-linux_x86_64.whl

# 方式二：pip 直装
pip install rknn-toolkit2==2.3.2

# 转换过程要读图片做校准，装个 opencv
pip install opencv-python-headless numpy
```

## 2. 准备量化校准集

**优先用真实场地照片**（打印好的喷绘布 + 真实光照），没有就先拿合成集：

```bash
mkdir -p ~/calib && cp <你的实拍照片>/*.jpg ~/calib/     # 100~300 张
# 或者：
cp -r datasets/yolo/images/val ~/calib
```

校准集要覆盖：不同格子的地貌（森林/河流/干裂地）、有无动物、不同亮度。

## 3. 转换

```bash
# 先不量化，确认能转、精度不掉 —— 这一步排除"算子不支持"的问题
python convert_rknn.py --onnx best.onnx --out best_fp.rknn --no-quant

# 再开 int8 量化
python convert_rknn.py --onnx best.onnx --out best.rknn --calib-dir ~/calib --calib-n 200
```

关键参数（脚本里已固定，别改错）：

| 项 | 值 | 原因 |
|---|---|---|
| `mean_values` | `[[0,0,0]]` | 训练时只做了 /255，没有减均值 |
| `std_values` | `[[255,255,255]]` | 等价于输入 /255 |
| `quant_img_RGB2BGR` | `False` | 训练用 RGB，不能转 BGR |
| `target_platform` | `rk3588` | 鲁班猫 4 |
| batch | 1 | RKNN 动态 batch 不支持 |

## 4. 量化掉点怎么办

```bash
python convert_rknn.py --onnx best.onnx --out best.rknn --calib-dir ~/calib --analysis
# 会在 ./snapshot 生成逐层误差报告，看哪几层误差大
```

- 误差集中在检测头（最后几层 Conv）→ 用 hybrid 量化，把敏感层留在 FP16；
- 换更多真实照片做校准（合成图只有 15 种动物 + 1 张地貌，分布偏窄）；
- 实在不行就 `--no-quant` 出 FP16 模型：速度慢一些，但精度稳。

## 5. 板端运行（鲁班猫 4 / RK3588）

```bash
# rknn_toolkit_lite2 一般出厂镜像自带；没有就装对应 aarch64 whl
python3 -c "from rknnlite.api import RKNNLite; print('ok')"

python3 rknn_inference.py --model best.rknn --source test.jpg
python3 rknn_inference.py --model best.rknn --source ~/photos --out ~/result
python3 rknn_inference.py --model best.rknn --source test.jpg --benchmark 100
```

`--core 0/1/2/012` 选 NPU 核心，默认三核。yolo11n 640 int8 在 RK3588 上大致是
**每帧十几到几十毫秒**（跟核心数、散热、内存带宽有关，以 `--benchmark` 实测为准）。

## 6. 两个必踩的坑

1. **BGR / RGB**：`cv2.imread` 读的是 BGR，模型要 RGB。不转换的话框还能对上、类别会全错
   —— 我在验证时就踩了：同一批框，`peacock 0.76` vs 正确的 `elephant 0.95`。
   `rknn_inference.py` 里已经 `cv2.cvtColor(img, cv2.COLOR_BGR2RGB)`。
2. **letterbox 要还原**：模型在 640×640 上推理，框是 letterbox 后的坐标。
   脚本里按 `ratio` 和 `(dw, dh)` 反算回原图，漏了这步框会整体偏移+缩放。

## 7. 接到比赛链路

`rknn_inference.py` 的输出是 `(x1, y1, x2, y2, score, cls)` 原图像素坐标，
取框心 `((x1+x2)/2, (y1+y2)/2)` 加上 SLAM 位姿，直接喂 `01_vision/scripts/cell_mapper.py`：

```python
from cell_mapper import CellMapper
mapper = CellMapper(fov_deg=你的视场角, alt_cm=120, size=(1280, 960))
mapper.update([(cls, cx, cy, score)], (x_cm, y_cm, yaw_deg), alt_cm=alt)
...
mapper.report()   # -> {'A3B5': {'elephant': 1}, ...}
```

这就是赛题基本要求 3 要发给地面站的"格号 + 类别 + 数量"。

## 8. 板上验证清单

目标：确认「这个 .rknn 在鲁班猫 4 上能加载、推理结果与 PC 一致、速度够 30fps」。

### 8.0 一次配好免密（只需做一次）

板子挂同一网段时先确认能通：

```powershell
ping 192.168.137.2
ssh cat@192.168.137.2 "echo ok"     # 要输一次密码
```

把本仓库准备的部署公钥装进板子（之后所有 scp/ssh 都不再要密码）：

```powershell
type "D:\deepseek harness work space\deploy_key.pub" | ssh cat@192.168.137.2 "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys"

# 验证免密
ssh -i "D:\deepseek harness work space\_deploy_key" -o BatchMode=yes cat@192.168.137.2 "echo key-ok"
```

### 8.1 在 Ubuntu x86 上产出 .rknn

```bash
python convert_rknn.py --onnx best.onnx --out best_fp.rknn --no-quant      # 先 FP16
python convert_rknn.py --onnx best.onnx --out best.rknn --calib-dir ~/calib --calib-n 200
```

### 8.2 一键推送 + 验证（PC 上跑）

```powershell
cd "D:\deepseek harness work space\UAV-Vision-System"
powershell -ExecutionPolicy Bypass -File 01_vision\deploy\board_test.ps1 `
  -Rknn "E:\best_fp16_rk3588.rknn" `
  -Image "01_vision\assets\predict_demo.jpg"
```

脚本会自动做完：连通性 → 传文件 → 版本与 md5 校验 → 单图推理（出 json）→ 三核 benchmark，
最后打印一张 `PASS / FAIL` 汇总表。

### 8.3 手工执行（脚本挂了时的兜底）

```bash
# ① 环境：三样版本必须能对上
cat /sys/kernel/debug/rknpu/version                     # NPU 驱动
strings /usr/lib/librknnrt.so | grep -E "^2\.[0-9]+\.[0-9]+"   # runtime
python3 -c "import rknnlite, sys; print(rknnlite.__file__)"    # lite

# ② 文件完整性
md5sum best_fp.rknn                                    # 与 PC 端对比

# ③ 单图推理（同时产出 json 供与 PC 逐框比对）
python3 rknn_inference.py --model best_fp.rknn --source test.jpg --json board.json

# ④ 三核速度（先 warmup 再计时，避免把首次加载算进去）
python3 rknn_inference.py --model best_fp.rknn --source test.jpg --core 012 --benchmark 200
for c in 0 1 2; do
  echo "--- core $c ---"
  python3 rknn_inference.py --model best_fp.rknn --source test.jpg --core $c --benchmark 200
done

# ⑤ 是否降频
cat /sys/class/thermal/thermal_zone*/temp
cat /sys/kernel/debug/rknpu/load
```

### 8.4 判定标准

| 检查项 | 通过标准 | 不通过怎么办 |
|---|---|---|
| 版本 | runtime / lite 均 ≥ 2.3.x，与转模型用的 toolkit 同版本 | 换 rknn-toolkit-lite2 版本，或回 x86 用同版本重转 |
| md5 | 与 PC 端一致 | 重新 scp（别用二进制模式被改写的 FTP） |
| 单图检出 | 类别/数量与 PC 上 `best.onnx` 一致（差 1 个框可接受） | 见 8.5 |
| 速度（纯推理，`--benchmark`） | FP16 三核 ≤ 40 ms/帧；int8 三核目标 ≤ 20 ms/帧（**估算值，未实测**） | 走 int8，或降到 512 输入 |
| 速度（端到端，实时脚本） | int8 单核 **实测 43.9 ms/帧 ≈ 22.8 FPS**（含采集/编码/显示，见 `docs/2026-12-04-板端首通.md`） | 小模型优先试单核；单核常比三核快 |
| 温度 | benchmark 前后温差 < 10°C，未触发降频 | 加散热/风扇，缩短连续推理 |

> **两个口径别混**：`--benchmark` 报的是纯推理时间；`rknn_realtime.py` 的 FPS 是端到端
> （采集 + 预处理 + 推理 + 后处理 + 绘制/编码）。做巡查节奏设计时用端到端那个数。

### 8.5 板端对不上 PC 时的排查顺序

1. **类别全错但框对** → 几乎一定是 **BGR/RGB**（§6 第 1 条）。
2. **框整体偏移/缩放** → letterbox 没还原，或 `data_format` 传错（`nhwc` vs `nchw`）。
3. **全 0 检出** → 多半是 **int8 量化把 sigmoid 输出压成 0**：换 FP16 验证；
   要 int8 就用 `export.py --format rknn` 重导（后处理进图，输出变成小张量）。
4. **检出数量少一半** → 置信度阈值不同（PC 上 0.25，板上默认也是 0.25，检查是否被 `--conf` 改过）。
5. **速度只有单核的 1/3** → `--core` 没生效，或模型不支持多核切分（小模型正常）。

## 9. 相机曝光与训练分布的匹配

模型对**亮度/对比度/边缘锐度**敏感，板端曝光一变，输入就偏离训练分布。实测基线
（D:\\UAV_Dataset\\images\\train，150 张中位数）：

| 指标 | 训练集基线 |
|---|---|
| 平均亮度 | **124** |
| 对比度（灰度 std） | **46** |
| 高光 P95 | **200** |
| 边缘密度 | **5.8** |

已知可用的一组板端参数（2026-11-13 实测，剪影/彩印卡都能出框）：

`
exposure = 2200     gain = 30/50      # 画面偏暗，但亮度落在训练分布内
`

比这更亮的设置会让白纸过曝、卡片糊成一块高亮，检测反而变差。

用脚本量化对比，而不是靠眼睛：

```powershell
# 训练集基线
python 01_vision/scripts/domain_stats.py --ref D:\UAV_Dataset\images\train --n 150

# 板端抓 20~30 张图放一个目录，再比
python 01_vision/scripts/domain_stats.py --ref D:\UAV_Dataset\images\train --test D:\frames
```

判定：**平均亮度、对比度、边缘密度三项都在 ±15% 以内**，说明相机设置进入了训练分布；
某一项偏得多就对应调曝光（亮度）/光照均匀性（对比度）/对焦（边缘密度）。

## 10. INT8 分数全 0 的根治：把输出拆成两个张量

### 病因

原模型最后一个节点是 `Concat(box[0~640px], score[0~1]) -> output0`。
RKNN 对输出做 **per-tensor** 量化，框的量程把整张张量的 scale 撑到约 640/127≈5，
于是分数 0.46 先除以 5 再取整就是 **0** —— 这就是 int8 下"框还在、类别分数全 0"的机制。
FP16 没有量化，所以一切正常。

### 解法（不改模型、不用 hybrid 量化）

拆成两个张量，各用各的刻度：`boxes[1,4,8400]` 精度约 ±2.5px，`scores[1,5,8400]` 约 ±0.004。

```powershell
# Windows 上（一次性）
python 01_vision/deploy/split_output_onnx.py --onnx best.onnx --verify
# -> best_2out.onnx，输出 boxes[1,4,8400] + scores[1,5,8400]
```

脚本会用 onnxruntime 对比拆分前后的数值，**必须看到 `[OK] ... 完全一致`** 再用。

```bash
# Ubuntu 上重新转 int8
python convert_rknn.py --onnx best_2out.onnx --out best_int8.rknn --calib-dir ~/uav/calib --calib-n 200

# 建议同时出一份 FP16 作为对照基线
python convert_rknn.py --onnx best_2out.onnx --out best_fp_2out.rknn --no-quant
```

### 板端不用改

`rknn_inference.py` 会看 `rknn.inference()` 返回几个数组：1 个按单输出解码，
2 个按 `boxes + scores` 解码。两种模型同一个命令。

```bash
python3 rknn_inference.py --model best_int8.rknn --source test.jpg --json int8.json
python3 rknn_inference.py --model best_fp_2out.rknn --source test.jpg --json fp.json
```

### 验收

| 检查 | 通过标准 |
|---|---|
| 分数是否恢复 | int8 输出里有 `peacock 0.8x` 这种分数，而不是全 0 |
| 与 FP16 一致 | 同一张图 `--json` 的类别/数量相同，分数差 < 0.05 |
| 速度 | 纯推理 `--benchmark`：int8 目标 ≤ 20 ms/帧（**估算**）；端到端 `rknn_realtime.py`：**实测 43.9 ms/帧 ≈ 22.8 FPS（单核）** |

> 该方案已在板上端到端验证：`best_int8_split.rknn` 在 RK3588S 上检出
> tiger 0.84 / wolf 0.81，框贴合。完整记录见 `docs/2026-12-04-板端首通.md`。
> 若 int8 分数仍异常，再用 `--analysis` 看逐层误差，多半是校准集太少或与场景差异太大。

## 11. 板端实时推理：`rknn_realtime.py`

离线脚本（`rknn_inference.py`）是"验证一张图"，`rknn_realtime.py` 是"边跑边看 / 边录"。
两者**共用同一套 decode**（直接 import），不会出现两份实现漂移。

```bash
# 实时预览
python3 rknn_realtime.py --model best_int8_split.rknn --source mipi \
    --core 0 --exposure 1200 --gain 60 --conf 0.25

# 飞行录制（无桌面 / SSH 时用 --no-show）
python3 rknn_realtime.py --model best_int8_split.rknn --source mipi \
    --core 0 --exposure 1200 --gain 60 --crop 0.5 --conf 0.20 \
    --no-show --save-video flight.mp4 --jsonl flight.jsonl --snapshot-every 30
```

| 参数 | 实测 / 建议值 | 说明 |
|---|---|---|
| `--source` | `mipi` / `usb` / 序号 / 视频文件 | `mipi` 依次尝试 **v4l2-ctl** → GStreamer → OpenCV V4L2 |
| `--dev` | `/dev/video11` | MIPI 设备节点 |
| `--width` / `--height` | **3840 / 2160** | IMX415 原生；请求更小尺寸需 ISP 缩放，可能失败 |
| `--core` | **0** | 小模型单核比三核快（三核切分有开销） |
| `--exposure` / `--gain` | **1200 / 60** | 实测亮度 92.7、过曝 1.81%；控件在 **subdev** 上，见下 |
| `--subdev` | 空（自动找） | 曝光控件所在的 `v4l-subdev`，RK3588 上通常是 `/dev/v4l-subdev2` |
| `--crop` | `1.0`（默认）/ `0.5` | 居中裁剪；**会改变等效 FOV**，见下 |
| `--jsonl` / `--json` | — | 等价别名；每帧一行，坐标已换算回整帧 |
| `--snapshot-every` | `30` | 每 N 帧存一张带框图到 `snapshots/` |
| `--save-video` | — | mp4 录制（尺寸按裁剪后） |
| `--save-det` | 空（关） | 存带框图到该目录：**只存有目标且 conf > 阈值的帧** |
| `--save-det-conf` | `0.5` | 触发存图的最低置信度 |
| `--save-det-interval` | `1.0` | 两次存图最短间隔秒（默认最多 1 张/秒） |
| `--save-det-max` | `300` | 最多存多少张；0=不限 |

> **板上 OpenCV 4.9.0 没有编译 GStreamer**（`CAP_GSTREAMER` 不可用），而 V4L2 后端读
> NV12 会退化成 640×480 且出不了图。所以 MIPI 走 `v4l2-ctl --stream-to=-` 子进程拿裸
> NV12、自己转 BGR —— 脚本里 `MipiCapture` 就是这个，**这是板上唯一可靠的路**。
> 需要 `v4l-utils`（`apt install v4l-utils`）。

### 曝光必须设在 subdev 上（踩过的坑）

`exposure` / `analogue_gain` 挂在 **ISP 的 `/dev/v4l-subdev*`** 上，**不在 `/dev/videoX`**。
对着 video 节点设曝光会静默失败，摄像头继续跑 3A 自动曝光——终端没报错，你以为设了。

另外 imx415 的增益控件名是 **`analogue_gain`**，不是 `gain`。脚本现在的做法：

1. `--subdev` 没给就扫 `/dev/v4l-subdev*`，找带 `exposure` 控件的那个
2. 先试 `analogue_gain`，失败回退 `gain`
3. 设完用 `--get-ctrl` **读回确认**，打印实际值

成功时应该看到：

```
[ISP] 曝光控件在 /dev/v4l-subdev2
[ISP] /dev/v4l-subdev2  exposure=1200 analogue_gain=60
[ISP] 读回(仅供参考，3A 运行时常为默认值)：exposure: 203
[ISP] 曝光生效后画面亮度 = 76.9（训练集基线 124，可用区间约 90~140）
```

**判据是最后那行「画面亮度」，不是读回值。** `rkaiq_3A` 在跑时走自己的通道控制曝光，
`--get-ctrl exposure` 读到的是驱动静态默认值（实测恒为 203），与真实曝光无关。

实测对照（同一场景，只改 exposure）：

| `--exposure` | 画面亮度 |
|---|---|
| 300 | 45.8 |
| 1200 | 76.9 |
| 2000 | **92.7** |

**亮度随曝光单调变化**，才是曝光真正生效的证据。

若看到 `找不到带 exposure 控件的 subdev`，说明这块板的 ISP 没暴露该控件，只能靠打光。

### 两个口径别混（性能）

| 口径 | 实测 |
|---|---|
| 纯 NPU 推理（`--benchmark`，core 0） | **43.9 ms/帧** |
| 端到端稳态（crop 0.5） | **57.8 ms ≈ 17.3 FPS**（40 帧去预热均值） |
| 端到端（不裁切） | ≈ 55 ms ≈ 18 FPS |

> 早期的「22.8 FPS」= 1000/43.9（换算值，未实测）；「39 ms」是单帧瞬时快读。
> **只用 JSONL 里 `ms` 的均值/中位**，不要用 HUD 单帧数。规划 300s 节奏用端到端稳态值。

### 降采集分辨率：实测**不提速**（别折腾）

```bash
# 实测过：1920×1080 采集 + crop 0.5
python3 rknn_realtime.py --model best_int8_split.rknn --source mipi \
    --core 0 --exposure 1200 --gain 60 --crop 0.5 --conf 0.20 --no-show \
    --width 1920 --height 1080 --max-frames 40
```

| 采集分辨率 | 端到端 | FPS |
|---|---|---|
| 3840×2160（原生） | 57.8 ms | 17.3 |
| 1920×1080 | 58.5 ms | 17.1 |

**反而略慢**。原因：NV12→BGR 的耗时与「等下一帧」重叠掉了，不在关键路径上。

#### FOV 也不变

4K 与 2K 同场景两帧：原始灰度相关 **0.9939**、亮度 71.2 vs 69.3（差 1.8，曝光一致），
取景完全对应 —— ISP 走的是**全幅缩放**（binning/scaler），不是裁剪。
（边缘图相关只有 0.50，是因为 2K 更模糊、边缘更少，**不代表 FOV 变了**。）

**结论：保持 4K。** 降分辨率既不提速、也不影响 FOV，纯属白折腾。

### crop 与 fov 的耦合（务必成对改）

| crop | 等效 FOV（原始 66°） | 1.2 m 处地面宽 |
|---|---|---|
| 1.0 | 66.0° | 1.559 m |
| **0.5** | **36.0°** | **0.779 m** |

用 `--crop 0.5` 时，归格必须传 `-p fov_deg:=36.0`（`cell_mapper_node` 默认是 66）。
若忘记改，地面覆盖会算成 2 倍，所有目标错位约 1.5 格。脚本启动时会打印应使用的 fov 值。

> 采集与 ISP 控制部分（`open_capture()` / `apply_isp()`）按 RK3588 常规做法实现，
> 与原板上文件若不一致，以板上实测为准；这两个函数与解码逻辑解耦，改它们不影响精度。
