# PCBA 移植与调试

日期：2026-12-14。固件 `0.4.0-pcba`，板号 `DPC-PCBA-V0.1`，USB 协议 2。

## 最新结果：返修后采样链路通过（2026-12-14）

用户同时拆除 D2 ESD 器件并重焊 U13 USB 隔离芯片，随后正常枚举为 COM4，蓝灯常亮。两项返修同时实施，无法单独归因于 D2 故障或 U13 焊接。固件仍为此前下载的版本。

**测试条件：未连接 PD。** 本次波形是无 PD 时的模拟前端基线与噪声，不能作为真实颗粒检出或粒径验证。

- USB 基础验收通过：100次PING、拆分/合并命令、长响应、非法输入恢复、三次串口重开。
- 四档采样率与两种帧长的8项组合通过；另完成100次1 MS/s、100000点整帧采集。报告记录108帧，CRC、实际触发计数、DMA两段及错误标志检查正常。
- 错误ACK拒绝、冻结期拒绝重采、冻结CRC保持、NACK及ACK超时恢复通过。
- 完整帧USB发送179～205 ms，中位182 ms；仍为分帧采集，帧间有传输空档。
- Tk上位机实际自动连接、自动选用3.0 V标称参考、刷新与保存通过，检查期间接收10帧，随后已关闭并释放端口。
- 首帧100ms数据以3.0 V标称参考换算约为1.24463～1.25452 V，基线约1.25 V；这是该帧原始数据范围，不是经校准的模拟精度或带宽噪声指标。
- 09:53再次确认COM4在线、设备状态OK，读取固件信息并收到PING回复PONG。

结果：`docs/validation/pcba/usb-smoke-after-d2.json`、`docs/validation/pcba/stage2-after-rework.json`；波形：`captures/pcba/first.csv/.json/.png`；上位机保存：`captures/pcba/viewer-first.*`。仍待已知波形下的DMA交界连续性、模拟幅值/参考标定、真实PD信号与长时间/拔插稳定性验证。当前D2未装，后续需核对器件和焊接后恢复ESD保护。

## 工程入口

原开发板工程 `firmware/DigitalParticleCounter/` 保留。自制板使用 `firmware/DigitalParticleCounterPCBA/`，目标 STM32H743VIT6 / LQFP100 / 2 MB Flash。首次实施依据 2026-12-10 提供的三页原理图，实装丝印仍应人工核对。

```powershell
.\tools\build.ps1 -Board PCBA
.\tools\flash.ps1 -Board PCBA -StLinkSerial 50FF6D064853875037102267
```

脚本省略 `-Board` 时仍选择原开发板。PCBA 使用软件复位，适用于 H3 未引出 NRST 的连接；下载前必须确认目标芯片和调试器。下载脚本会临时复制 ELF，以兼容 CubeProgrammer 2.16 对中文路径的限制。

## 板级适配

- 25 MHz 有源时钟，HSE bypass；保持 CPU 400 MHz、AHB 200 MHz、USB 48 MHz 和原采样定时器方案。
- PA6 / ADC1 通道 3、16 位单端；DMA1 Stream0 两段各 50000 半字，默认 1 MS/s / 100000 点。
- I-Cache 开启、D-Cache 关闭，采样缓存位于 AXI SRAM，保留内存/保护字/实际触发计数检查。
- PB14 绿灯为运行心跳，PB12 蓝灯为 USB 已配置，PB13 红灯为 ADC 初始化/采样错误；三灯低电平有效。时钟等致命初始化错误时红灯常亮。
- PA11/PA12 经 ISOUSB111 接 Type-C。PA9 未接检测信号，保留关闭专用 VBUS sensing。USB 断开回调加入现有延迟清帧流程；拔插恢复仍需实板验收，不能只凭代码认定通过。
- INFO 增加 PCBA 板号、固件版本和 `reference_nominal_v=3.0`。这只是换算初值，不是参考实测或 ADC 标定结果。

## 上位机

原启动上位机方式继续可用，连接 PCBA 后参考电压自动初始设为 3.0 V；可在界面填入实测 VREF+。老开发板仍默认 3.31 V，旧文件回放使用其保存的参考值。

```powershell
python host/capture.py --port COMx --reference 3.0 --output captures/pcba/first.csv
python host/usb_smoke.py --port COMx --report docs/validation/pcba/usb-smoke.json
python host/stage2_check.py --port COMx --repeat 100 --reference 3.0 --report docs/validation/pcba/stage2-check.json
python -m unittest discover -s host -p "test_*.py" -v
```

将 COMx 换成实际枚举的 STM32 CDC 端口。协议默认自动查找 VID:PID `0483:5740`。首次调试看到的 COM21 是 `0403:6001` 的 FTDI 串口转换器，不应据此认定 MCU USB CDC 已枚举。

融合和累计统计保持原算法。基线 1.25 V 是初始参数，应根据当前模拟输入实测；仅支持正脉冲，采样与传输之间有盲区。

## 已完成的验证

- CubeIDE PCBA Debug 编译：0 errors、0 warnings；text 80944 B、data 348 B、BSS 218384 B。
- map：采样结构位于 `0x24000260`，32 B 对齐，保护字和原始缓存整体位于 AXI SRAM。
- 32 项离线回归通过，含协议、脉冲、融合累计统计及新增新旧板参考值、保存回放兼容测试。上位机 GUI 初始化及连接新板后应用 3.0 V 初始参考的检查通过。
- ST-Link `50FF6D064853875037102267`，目标 Device ID `0x450`、Rev V、Flash 2 MB、目标供电约 3.26～3.27 V。
- 下载前已完整备份 2097152 B Flash；SHA256 `4BDA3A28F4FFE603C0EC1258C0034D65A1A0D35AB7BD523A834608ADABF03CC5`。备份位于本次工作区 `tmp/pcba-port/before-pcba-flash.bin`，并另归档到工作区 output 的实测资料目录。
- PCBA 固件下载、回读校验和软件复位成功；原开发板源代码保持不变。

Flash 备份检查为全 `0xFF`，即下载前芯片程序区为空。运行寄存器确认 `SystemCoreClock=400000000`、ADC initialized=1、ADC/DMA error=0；用户观察绿灯闪烁、红灯熄灭。

## 实板待完成（返修前历史记录，最新结果见文首）

用户确认 Windows 提示板子的 USB 无法识别，并非 COM21。直连电脑曾成功枚举 COM4，并通过 100 次 PING、拆分/合并命令、长响应及三次串口重开检查；随后用户未拔插时端口消失，尚未进行电脑收帧验证。软件复位 MCU 后端口未恢复，等待测量 USB 隔离器两侧供电。后续按序完成：

1. MCU 正常运行及 ADC 初始化已确认；USB 曾枚举成功，稳定性仍未通过。
2. 短帧、四档采样率/两种帧长矩阵、100 帧完整采样和 CRC/实际触发数检查。
3. ACK/NACK/超时、传输中拔插及重新枚举后的恢复。
4. 已知电平/波形的模拟精度、DMA 交界和实际基线对照。
5. GUI、保存回放及真实弱脉冲统计。

尚未取得的新板采样/模拟/拔插结果不作为已通过项。`.ioc` 保留板级基础配置，ADC/DMA/TIM 的现有 C 实现仍手工维护，重新生成前须迁移全部配置。


## 供电检查补充（2026-12-14）

用户确认 U13 的 1/3/14/16 脚供电电压均符合此前给出的目标值。该反馈为直流测量，未取得掉线瞬间的纹波/瞬态波形。

## USB 重连检查补充（2026-12-14）

电脑当前无 STM32 CDC 端口；ST-Link 仍可稳定连接，目标约 3.26 V。USB DSTS 显示挂起，DCTL 的 soft-disconnect 位为 0。已检查本工程 HAL 源码：软件连接/断开前须恢复 PHY 时钟；初次仅操作 DCTL 的试验不足以判断重连效果。随后按库的顺序清除 PCGCCTL 的时钟门控，再分别拉起/释放 soft-disconnect，电脑仍未重新枚举。本次未修改 Flash 或采样固件。

待测：U13 的 10脚 DD+、11脚 DD− 对 DGND，7脚 UD+、6脚 UD− 对 USB_0V 的电压，用于比较隔离器两侧连接信号。当前不能仅凭供电正常或先前短暂通信成功，就排除数据线/焊接/隔离器或固件时序问题。

引脚及连接检测机制按 TI ISOUSB111 数据手册的 **DWX 封装**核对：https://www.ti.com/lit/ds/symlink/isousb111.pdf 。DW 与 DWX 的部分控制脚定义不同，不能混用。

## 隔离器两侧数据电压对照（2026-12-14）

用户测得：U13 的 10脚 DD+ 对 DGND 约3 V、11脚 DD− 对 DGND 约0 V；6脚 UD−、7脚 UD+ 对 USB_0V 均约0.6～0.8 V。该结果将排查重点缩到隔离器上游侧及外部数据网络，但万用表平均读数不能区分稳定钳位与动态流量，尚不能判断 U13 或 D2 损坏。

已对照 onsemi ESDR0502N 原厂资料，D2 原理图针号为1 GND、6 VBUS、4 D−、5 D+，与原厂引脚表一致；实装方向、焊接及漏电仍需另查。来源：https://www.onsemi.com/download/data-sheet/pdf/esdr0502n-d.pdf 。

本次通过 SWD 清除 PHY 时钟门控并置 DCTL.SDIS=1，临时关闭 MCU USB 上拉，等待断开状态下的电压对照。此操作不改变 Flash，复位恢复原固件启动状态；测量后需清除 SDIS 恢复连接。

断开状态下用户测得：6脚约1.1 V、7脚约0.3 V、10脚为0 V、11脚读数跳动。随后已清除 DCTL.SDIS 恢复连接（寄存器回读0），用户反馈6/7脚读数均跳动。该现象不能仅凭万用表判断为稳定钳位；后续需示波器区分正常包、重复复位或振荡。固件未改动，USB 连接上拉已恢复。

## 示波器观测补充（2026-12-14）

用户明确确认：U13 上游 UD+、UD− 在示波器上均持续为约2.8 V的平直高电平，并非万用表平均读数。两线同时高属于 USB 非法总线状态，需优先排查6/7脚之间短接、焊桥、保护器件/接口附近短接或异常驱动；单凭电平仍不能判定 U13 已损坏。下一步在移除 USB、24V、ST-Link 等全部供电连接后测6↔7脚电阻，并结合D2的4↔5脚定位。固件未修改。

