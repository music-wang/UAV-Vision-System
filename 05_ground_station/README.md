# 地面站实物进度

**2026-12-18** · STM32 地面站已能脱离电脑独立开机，通过实体按键设置禁飞区并在中文串口屏上生成航线。动物记录和统计使用电脑模拟机载端发送的 EV 帧完成测试。尚未接入真实无人机。

本目录提供通信协议、模拟器和实测记录。STM32 固件及屏幕工程目前保存在本地，本次仅更新文档和实物图。

## 实物演示

### 独立供电与禁飞区设置

![STM32 开发板与串口屏独立运行，禁飞区为 A3B3 至 A5B3](standalone.jpg)

开发板接外部电源，串口屏显示横向三格禁飞区 A3B3 至 A5B3。右下角红点标记起点 A9B1。

### 航线与动物统计

![绿色航线绕开禁飞区，右侧显示五类动物合计 9 只](animal-stats.jpg)

电脑通过串口模拟机载端发送识别事件。红点标记最后一条记录的位置 A7B4（猴子 1 只）。屏幕显示 6 条记录、9 只动物、0 个异常帧。

## 验证范围

| 功能 | 已验证内容 | 边界 |
|---|---|---|
| G1 禁飞区 | KEY0 切换列，KEY1 切换行，KEY2 切换横向或纵向 | 三格连续，覆盖 A9B1 时拒绝规划 |
| G2 航线 | WK_UP 生成 9×7 地图航线。规划逻辑离线检查了 94 种布局，92 种覆盖全部 60 个可巡查格，2 种占用起点 | 允许重复经过，未验证实际飞行轨迹 |
| G3 实时显示 | STM32 经 USART1 接收 v1 EV 帧，校验 CRC-8，显示格码、动物名称和数量 | 使用有线串口模拟，红点可标记事件格，不能据此判断飞机实时位置 |
| G4 历史查询 | KEY0 进入回看并向前翻，KEY1 查看较新记录，KEY2 返回实时界面 | RAM 保留最近 512 条有效更新，复位或断电清空 |
| G5 分类汇总 | 收到记录后按 WK_UP 查看五类数量和总数 | 手动查看，尚无机载巡查结束通知 |
| G6 机载联调 | 仓库已有机载串口桥和协议定义 | 航线下传、飞行进度及地面站 CMD/ACK 闭环仍待联调 |

## 硬件与台架测试

- 正点原子探索者 ATK-DNF407 V3.5，STM32F407ZGT6。12 V 适配器接开发板 DC_IN，屏幕由板上 5 V 输出供电，已验证脱离电脑启动。未验证增加数传后的供电余量。
- 淘晶驰 TJC1060X570_011C_I，7 英寸、1024×600，使用 0 号 GBK 中文字库。USART3 的 PB10 接屏幕 RX，115200、8N1。
- 电脑仅在台架测试时通过 CH340 接 USART1。正式运行由板载按键操作，地面站无需电脑键盘。

### 动物事件模拟结果

本次串口测试采用默认禁飞区 A3B3 至 A5B3。发送 7 帧，得到 **6 条有效记录、9 只动物、0 个异常帧**。

| 格码 | 上报内容 | 计入汇总 |
|---|---|---|
| A3B5 | 大象先报 1 只，更新为 2 只，再重复发送 2 只 | 大象 2 只 |
| A1B7 | 孔雀 2 只 | 孔雀 2 只 |
| A9B3 | 老虎 1 只 | 老虎 1 只 |
| A2B2 | 狼 3 只 | 狼 3 只 |
| A7B4 | 猴子 1 只 | 猴子 1 只 |

当前固件按格码和类别维护累计值，仅在数量增加时记入历史，并将差额计入总数。重复或更小的值不增加计数。

## 下一步联调

- [ ] 核对两端亿佰特 E34-2G4D27D 的供电、工作模式、地址、信道和串口参数，验证无线透传。
- [ ] 与机载端统一禁飞区、航线顺序、实时位置和巡查结束消息，核对实际执行路线。
- [ ] 用真实视觉事件核对显示、回看和汇总，验证丢帧和重连行为。

## 通信协议（v1）

机载侧实现：`02_control_ros2/src/uav_vision_control/uav_vision_control/serial_bridge_node.py`，
协议纯逻辑在 `serial_proto.py`（可单测）。**本文档是给单片机同学的唯一依据。**

### 物理层

| 项 | 值 |
|---|---|
| 波特率 | 115200，8 数据位、无校验、1 停止位（8N1），无流控 |
| 编码 | 全 ASCII 可见字符 |
| 帧结束 | `\n`（0x0A）。MCU 侧按行缓冲，收到 `\n` 再解析 |
| 大小写 | 命令字/类型字**大写**，格号大写 |

### 帧格式

```
$<body>*<CRC8>\n
```

CRC 的计算范围是 **`$` 与 `*` 之间的 `body`**（不含 `$`、`*` 和换行），
按 body 的 ASCII 字节逐个计算。

### CRC-8（单片机照抄这段即可）

- 多项式 **0x07**，初值 **0x00**，输入/输出**不反转**，结果**不异或**（等价 CRC-8/ATM）
- **标准校验：`crc8("123456789") == 0xF4`** —— 先跑通这条再对接

```c
#include <stdint.h>
#include <stddef.h>

/* CRC-8: poly=0x07, init=0x00, 不反转, 无 xorout */
uint8_t crc8(const uint8_t *data, size_t len) {
    uint8_t crc = 0x00;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int b = 0; b < 8; b++) {
            if (crc & 0x80) crc = (uint8_t)((crc << 1) ^ 0x07);
            else            crc = (uint8_t)(crc << 1);
        }
    }
    return crc;
}
```

解析一行的建议流程：

```c
// line = 收到的一行（已去掉 '\n'），以 '$' 开头
// 1) 找到 '*'，它后面必须正好 2 位大写十六进制
// 2) body = line[1] .. '*' 之前（不含两端）
// 3) 若 crc8(body, len) != 收到的值 -> 整帧丢弃，不要回 ACK
// 4) 否则按 ',' 切分 body：第 0 段是类型（EV / ACK / CMD）
```

### 上行：机载 → 地面站

**检测事件**（只在某格计数**变大**时发送，不会重复刷同一格）：

```
$EV,<seq>,<cell>,<cls>,<cnt>,<conf>*<crc>\n
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `seq` | 1~65535 | 事件序号，循环递增。地面站可用于去重/发现丢帧 |
| `cell` | 字符串 | `AnBm`，如 `A3B5`；A1~A9 横向、B1~B7 纵向 |
| `cls` | 0~4 | 0 孔雀 / 1 狼 / 2 猴 / 3 象 / 4 虎（与 `01_vision/configs/classes.txt` 一致） |
| `cnt` | 整数 | 该格该类**当前累计**数量（不是增量） |
| `conf` | 0.00~1.00 | 该类目标的平均置信度，两位小数 |

**命令确认**（收到下行 CMD 后回一帧）：

```
$ACK,<CMD_NAME>*<crc>\n
```

### 下行：地面站 → 机载

```
$CMD,<NAME>,<ARG>*<crc>\n
```

| NAME | 含义 | ARG |
|---|---|---|
| `TAKEOFF` | 一键起飞（收到后开始自主巡查） | 0 |
| `ESTOP` | 急停（立即悬停/降落，最高优先级） | 0 |
| `LAND` | 返航降落（45° 俯角降回起飞区） | 0 |
| `RESET` | 清空统计与序号，准备下一次飞行 | 0 |
| `PING` | 心跳/链路检查，机载回 ACK 即可 | 0 |

约定：

- MCU 发出 CMD 后 **1 秒内**收不到 `ACK` 就重发，最多 3 次；3 次都失败按链路故障处理（屏上报警）。
- `ESTOP` 不做重发等待，连发 3 帧（间隔 20ms）更稳。
- 机载收到未知 NAME 时回 `$ACK,UNKNOWN*<crc>`，并在日志里告警。

### 测试向量（两边对拍用）

| body | CRC | 完整帧 |
|---|---|---|
| `123456789`（标准校验） | `0xF4` | —— |
| `EV,1,A3B5,3,1,0.88` | `0x18` | `$EV,1,A3B5,3,1,0.88*18` |
| `EV,2,A1B7,0,2,0.91` | `0xCE` | `$EV,2,A1B7,0,2,0.91*CE` |
| `EV,3,A9B3,4,1,0.74` | `0xC0` | `$EV,3,A9B3,4,1,0.74*C0` |
| `ACK,TAKEOFF` | `0xF1` | `$ACK,TAKEOFF*F1` |
| `CMD,TAKEOFF,0` | `0x66` | `$CMD,TAKEOFF,0*66` |
| `CMD,ESTOP,0` | `0xD1` | `$CMD,ESTOP,0*D1` |
| `CMD,LAND,0` | `0x96` | `$CMD,LAND,0*96` |
| `CMD,RESET,0` | `0x67` | `$CMD,RESET,0*67` |
| `CMD,PING,0` | `0x47` | `$CMD,PING,0*47` |

> 单片机同学只要保证：这几个 body 算出来的 CRC 与表中一致，就能和机载端互通。
> 两侧代码都有自测：机载侧 `python .../serial_proto.py` 会打印同样的向量。

### 速率与容量

- EV 帧平均 25 字节，115200 下约 4.6 ms/帧；一分钟最多约 200 条事件足够用。
- 地面站按 `(cell, cls)` 存表，`cnt` 用**覆盖**而不是累加（机载发的是累计值）。

## 联调（没有单片机时）

`scripts/gcs_sim.py` 就是"假单片机"：它收 EV/ACK、维护事件表、发 CMD 并按约定等 ACK，
**协议用的是机载侧同一份 `serial_proto.py`**，所以不会出现两边 CRC 不一致。

### ① 零硬件自测（先做这个 30 秒）

```powershell
python 05_ground_station/scripts/gcs_sim.py --self-test
```

会打印本文上面那张测试向量表并逐条比对，全 `OK` 且最后出现 `[PASS]` 才继续。

### ② 本机虚拟串口（Linux / 板端，推荐，不用装 socat）

```bash
python3 05_ground_station/scripts/gcs_sim.py --loopback
# [OK] 本机虚拟串口：/dev/pts/3
#      让机载节点连这个路径：
#       ros2 run uav_vision_control serial_bridge --ros-args -p port:=/dev/pts/3
```

另开一个终端，把上面那行 `serial_bridge` 跑起来，两边就通了。敲 `t` 发 TAKEOFF，
机载侧会回 ACK，本脚本打印 `[OK] TAKEOFF 已确认`。

### ③ socat 手工建串口对（Linux）

```bash
sudo apt install socat
socat -d -d pty,raw,echo=0,link=/tmp/ttyGCS pty,raw,echo=0,link=/tmp/ttyUAV

# 终端 A（机载侧）
ros2 run uav_vision_control serial_bridge --ros-args -p port:=/tmp/ttyUAV
# 终端 B（地面站模拟）
python3 05_ground_station/scripts/gcs_sim.py --port /tmp/ttyGCS
```

### ④ Windows：com0com

装 [com0com](https://sourceforge.net/projects/com0com/)，建一对（如 `COM10 <-> COM11`），
`gcs_sim.py --port COM11`。另一端 `COM10` 给机载节点——但 ROS 2 一般跑在 Linux，
Windows 这边通常只用来做 `--self-test` 和看帧格式。

### 交互与自动化

| 按键 | 作用 |
|---|---|
| `t` / `e` / `l` / `r` / `p` | 发 TAKEOFF / ESTOP / LAND / RESET / PING |
| `s` | 打印事件表与汇总 |
| `q` | 退出（退出时自动打统计与汇总） |

```bash
# 自动跑一遍流程：2 秒后起飞，15 秒后降落
python3 gcs_sim.py --loopback --auto --auto-land 15
```

### 期望输出

```
[OK] 本机虚拟串口：/dev/pts/3
[TX] b'$CMD,TAKEOFF,0*66\n'
[RX] ACK TAKEOFF（无待确认命令）        ← 机载侧回了 ACK
[OK] TAKEOFF 已确认（第 1 次发送）
[RX] #1    A3B5 elephant ×1 (conf 0.88)
[RX] #2    A1B7 peacock ×2 (conf 0.91)
[RX] #4    A9B3 tiger ×5 (conf 0.70)
```

`s` 打印：

```
---- 事件表（格号 / 类别 / 数量 / 置信度）----
   A1B7  peacock   ×2   conf=0.91
   A3B5  elephant  ×1   conf=0.88
   A9B3  tiger     ×5   conf=0.70
   汇总: peacock×2  elephant×1  tiger×5
   序号 last=4 丢帧=0 重复=1
```

### 换真单片机时改什么

**什么都不用改**：把 `--port` 从虚拟串口换成真实串口（`/dev/ttyUSB0`）即可，
协议、重发、表格逻辑全部不变。
