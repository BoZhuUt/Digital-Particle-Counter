# Digital Particle Counter

Windows x64 上位机测试包位于 `releases/`，解压后双击 EXE 即可使用。版本记录和打包方法见 [上位机发布说明](docs/上位机发布说明.md)。上位机与板卡固件分别编号。

自制 PCBA（2026-12-14）使用独立工程 `firmware/DigitalParticleCounterPCBA/`，执行 `tools/build.ps1 -Board PCBA` 编译、`tools/flash.ps1 -Board PCBA` 下载。适配和当前实测状态见 [PCBA 移植与调试](docs/PCBA移植与调试.md)。以下开发板记录继续保留。

基于正点原子 STM32H743IIT6 核心板与水星底板的颗粒信号采集项目。

第二阶段版本 `0.3.0-frame100k`：PA6 → 定时触发 ADC → 双缓冲 DMA → USB → Python 波形窗口。默认 **1 MS/s、100,000 点、100 ms**；每帧包含原始 uint16 数据、CRC32 和硬件触发计数，电脑验证后发送 ACK。

**第二阶段已下载并通过实板验收**：100 帧重复整帧采集及 ACK/NACK/超时恢复正常。上位机另加入正脉冲分析预览，用现有方波完成 20 帧核对；真实颗粒输入和模拟精度尚待验证。回来后的操作见 [回来先看这里](docs/回来先看这里.md)。

2026-11-24 更新：新增 **融合后的弱脉冲累计统计**，可设相对基线高度、脉宽上下限和目标脉冲数，自动刷新/保存、达标停止；独立窗口显示 N 个脉冲叠加、分布和检出率过程。见 [弱脉冲累计统计](docs/弱脉冲累计统计.md)。新增流程经模拟弱信号验证，需用实际颗粒信号调整筛选参数。

实现、验收状态和限制见 [第二阶段：100 ms 整帧采集](docs/第二阶段100ms整帧采集.md)。第一阶段记录保留在 `docs/第一阶段实测记录.md`。

## 看波形

双击根目录 **`启动上位机.cmd`**，选开发板串口（此前为 COM28），点击“连接”，保持默认的 1,000,000 点/秒、100,000 点，再点击“单次采集”或“开始刷新”。

- 显示窗口选“1 ms”看方波细节，选“全帧”查看完整 100 ms。
- 在主波形图中向上滚动放大时间轴，向下滚动缩小，左键双击恢复缩放前的窗口。光标对准想看的脉冲即可，纵轴电压和整帧统计保持不变。
- “融合”可选原始、2、4、8、16、32、64、128、256 点，默认 8 点：每组相邻点取均值，时间位于组中心；末组不足时不补零，移动显示窗口不改变分组。融合同时用于曲线和脉冲检测，1 MS/s 下 N 点融合的有效间隔为 N μs，脉宽/峰值按这一处理尺度解释。
- 原始 CSV 始终保留完整采样点，橙色标记改为融合后的合格脉冲峰值。均值可降低噪声，也可能压低窄脉冲峰值。
- 状态栏显示点数、硬件触发次数、DMA 段数、USB 发送时间及整帧耗时。
- 全帧绘制保留小区间峰谷，CSV 保存全部原始点；JSON 保存校验和时间信息。
- “停止刷新”后可缩放、保存 CSV 和图片。帧间存在传输空档。
- 参考电压默认 3.31 V，仅为手工换算参数，尚未校准。高端削顶会提示。
- “纵轴（绝对电压）”可手动设置上下限，点击“应用纵轴”或回车生效；默认 1.20～1.40 V，适合查看约 1.25 V 基线上的 100 mV 脉冲。设置后每帧保持，也可切换“全量程”。
- “回放波形”可打开 CSV（需同名 JSON）或累计统计的命中帧 NPZ，并检查 CRC；“DMA 衔接处”“帧尾”可跳转核查原始细节。
- “融合统计”按基线、检出/退出高度（mV）、脉宽下限/上限和退出确认时间筛选。CSV 保存时另导出 `.pulses.csv/.json`，不修改原始数据。
- 连接后点击“累计统计…”→设置目标数与保存目录→“开始累计”。参数锁定，达到 N 个完整合格脉冲后停止；每次刷新、实际采样时间、总耗时和命中帧均留档。检出率使用末帧全部检出数 / 全部实际采样时间，不将传输间隔当成观测时间。

其他电脑首次使用时：

```powershell
python -m pip install -r host/requirements.txt
python host/viewer.py
```

单次采集，导出完整 CSV/JSON 和概览加局部 PNG：

```powershell
python host/capture.py --rate 1000000 --samples 100000 --reference 3.31 --output captures/pa6.csv
python host/viewer.py --load captures/pa6.csv
python host/analyze.py captures/pa6.csv --high 1 --low 0.5 --min-width-us 2 --release-us 3
```

多个同类设备时使用 `--port COM28`。

## CubeIDE 工程

1. `File > Import > General > Existing Projects into Workspace`，选择 `firmware/DigitalParticleCounter`。
2. 编译 `DigitalParticleCounter` 的 Debug 配置。
3. 通过 ST-Link / SWD 下载；核心板 MicroUSB 同时接电脑，用于供电和 USB 数据。

也可以运行：

```powershell
.\tools\build.ps1
.\tools\flash.ps1
```

当前 `.ioc` 保留第一阶段已验证的 USB 基础配置。**ADC/DMA/TIM1/TIM2/TIM5 由 `adc.c`、`tim.c`、`dpc_adc.c` 手工维护，重新生成 CubeMX 代码前需要迁移设置，并核对中断与 HAL 模块开关。** CubeIDE 可直接编译。本机 CubeMX 6.18.1、STM32CubeH7 1.12.1、CubeIDE 实际 2.2.0（安装文件夹名为 1.15.1）。

## 目录

| 目录/文件 | 用途 |
|---|---|
| `firmware/DigitalParticleCounter/` | CubeIDE 工程、HAL、CMSIS、USB 中间件 |
| `host/viewer.py` | Python 桌面波形窗口 |
| `host/device.py` | 接收、完整性检查、ACK、CSV/JSON 保存 |
| `host/capture.py` | 单帧采集和导出 |
| `host/stage2_check.py` | 多采样率、重复整帧、ACK、NACK、超时恢复实板验收 |
| `host/test_device.py` | 不接硬件的协议和绘图回归 |
| `host/usb_smoke.py` | 基础 USB 命令回归 |
| `host/pulses.py` / `host/analyze.py` | 正脉冲识别、峰值/脉宽/面积，支持离线处理 |
| `host/pulse_check.py` / `host/test_pulses.py` | 方波实测与边界、毛刺等算法回归 |
| `docs/` | 接线、规划和分阶段记录 |

## 硬件与采集方式

- STM32H743IIT6，实测 Rev V、2 MB Flash；25 MHz HSE，CPU 400 MHz、AHB 200 MHz。
- PA6 / ADC1 通道 3，16 位单端、8.5 周期采样；Rev V 实际 ADC 时钟 25 MHz。
- TIM2 生成有限采集窗口；TIM1 受窗口门控，产生等间隔 ADC 触发；TIM5 独立计数实际触发边沿。均只使用内部连接，不占新增外部引脚。
- DMA1 Stream0 双缓冲模式：每段 50,000 半字，硬件自动切换两段，一帧总计 200,000 字节。4096 点短帧分为两段各 2048 点。
- 采集结束后检查触发次数、DMA 段数、流状态和数组边界，再冻结回传；ACK/NACK/5 秒确认超时后释放帧。
- 数据位于 AXI SRAM，32 字节对齐；I-Cache 开启，D-Cache 暂关闭，启动采集时检查这一条件。
- USB FS 使用 PA11/PA12、PLL3Q 48 MHz，无 PA9 VBUS 检测。PB0 为运行指示、PB1 为 USB 配置指示。
- 底板 P7 已清空，P4 保持用户确认的现有配置；信号接 PA6 并共地。

## 协议 2

ASCII 命令以 LF/CRLF 结束。USB CDC 的波特率设置不限制 USB 实际吞吐。

| 命令 | 返回 |
|---|---|
| `PING` / `INFO` / `STATS` | 连通性、配置、计数信息 |
| `CAPTURE 1000000 100000` | 一行 JSON 帧头，紧跟 200,000 字节 little-endian uint16 数据 |
| `ACK <sequence> <crc32>` | CRC 为十进制；确认收帧并释放缓存 |
| `NACK <sequence>` | 丢弃并释放当前帧 |
| `FRAMECHECK <sequence>` | 再算冻结缓存 CRC，供实板验收使用 |
| `ABORT` | 释放已冻结帧；不会在载荷中途插入响应 |
| `ECHO hello` / `HELP` | 调试命令 |

支持 100 k、250 k、500 k、1 M 点/秒，点数 4096 和 100000。省略点数时默认 100000；低采样率下记录时长增加。

本版脉冲分析在电脑执行，不是已校准的颗粒识别/粒径系统，也未实现跨帧无空档连续采集。ST 组件许可证保留在 `Drivers`、`Middlewares` 中。
