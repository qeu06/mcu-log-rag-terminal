# 阶段五实板闭环验证与求职交付指南

## 一、 你需要配合完成的 4 步实操

### 1. 硬件连接与工程集成
1. 用 USB 转 TTL 模块连接开发板 `USART1`（`PA9 -> RX`, `PA10 -> TX`, `GND -> GND`），在固件中初始化 `USART1` 为 `115200` 或 `921600` bps（8N1）。
2. 将本项目 [stm32f103_fault_probe.h](../firmware/stm32f103_fault_probe.h) 与 [stm32f103_fault_probe.c](../firmware/stm32f103_fault_probe.c) 加入你的 Keil MDK / STM32CubeIDE 工程：
   - 注释掉工程原有 `stm32f1xx_it.c` 里的 `HardFault_Handler(void)`（避免重定义冲突）；
   - 在 `main()` 初始化完成串口后调用 `FaultProbe_Init()`；
   - 在 `while (1)` 主循环中调用 `FaultProbe_PollUartCommand()`。

### 2. 打开桌面软件并配置 DeepSeek
1. 双击桌面图标 **`MCU智能诊断终端`** 启动软件。
2. 切换到右侧 **`AI 诊断`** 标签页 → 点击 **`⚙️ 配置 Key`** → 填入你的 DeepSeek API Key 并保存。
3. 在左上角 **Port / Source** 下拉框选择真实串口（如 `COM3`），波特率选与固件一致的 `115200` 或 `921600`，点击 **连接串口**。

### 3. 现场制造 3 类经典故障并记录量化对比数据
连接后，可以直接在软件底部的指令框依次发送以下命令触发真实板卡故障（或按复位键重启后再测下一类）：

| 测试指令 | 触发的硬件/固件故障 | 终端侧预期观察现象 | 建议记录的对比指标 |
| :--- | :--- | :--- | :--- |
| `TEST_BUSFAULT` | 访问未初始化总线区域 `0x60000000` | 秒级捕获 `HardFault` → 本地解码 `CFSR.PRECISERR + BFARVALID` → DeepSeek 流式报告 + `[P.xx]` 跳页 | 人工翻手册定位耗时 vs 工具定位耗时 |
| `TEST_DIV0` | 开启 `DIV_0_TRP` 后整数除零 | 本地解码 `CFSR.DIVBYZERO` + `HFSR.FORCED` + `PC` 地址 → DeepSeek 给出防御代码 | 记录 TTFT 首字延迟与总定位时间 |
| `TEST_I2C_HANG` | I2C1 `BUSY` 卡死 + `assert_failed` | 捕获断言文件名与行号 → 混合检索召回 `I2C_CR1.SWRST` 与 `I2C_SR1` 原页 `[P.505]/[P.510]` | 记录端到端排查时间 |

### 4. 录制 60 秒无剪辑演示 GIF
建议用 **ScreenToGif** 或 **OBS** 录制一条完整 60 秒流：
`连接真实串口 -> 发送 TEST_BUSFAULT -> 串口高亮崩溃 -> 右侧毫秒级展开寄存器位域 -> 点击 DeepSeek 智能诊断流式生成报告 -> 点击 [P.xx] 弹窗预览 RM0008 原页`。

---

## 二、 简历项目描述参考模板（STAR 法则）

> 注：请将括号内的实板耗时替换为你自己实际测量的数据；下方技术指标来自本地实测基准 `scripts/stage5_benchmark.py`。

* **项目名称**：面向嵌入式调试的串口日志与芯片手册 RAG 智能诊断终端（独立开发）
* **项目描述**：
  * **S/T**：针对嵌入式开发调试 `HardFault`/外设死锁时频繁手工计算寄存器位域与翻阅数百页芯片手册效率低下的痛点，设计并实现“确定性底层解析 + 混合检索 + DeepSeek 受约束诊断”的本地桌面工具（FastAPI + WebSocket + PyWebView）。
  * **A**：
    1. 采用“独立串口线程 + `collections.deque` 定长环形缓冲区 + 异步 `.bin/.log` 双落盘”解耦 I/O 与前端渲染，实现 25Hz 批量增量推送与断线重连；
    2. 实现环形缓冲区独立消费者与流式状态机，在本地毫秒级完成 Cortex-M3 `CFSR`/`HFSR`/`BFAR` 位域展开、外设地址映射及崩溃前 50 行上下文打包；
    3. 基于 PyMuPDF 书签与版面坐标切分《STM32F10xxx 参考手册》（755 页提取 1,337 个结构化块），结合 `SQLite FTS5 (BM25)` 与本地语义向量 `RRF` 融合重排，避免跨页表格腰斩与 `TIM1/TIM2` 混淆；
    4. 接入 DeepSeek 流式推理并强制输出寄存器偏差分析、C 修复建议与可点击原页预览 `[P.页码]` 溯源。
  * **R**：在 24 组 STM32F103 寄存器/故障评测集上取得 **Top-1 91.7%、Top-3 95.8%、Top-5 100%（MRR 0.948）**；在实体 STM32F103 开发板上将故障定位时间从人工排查约 **X 分钟** 缩短至 **Y 秒**。
