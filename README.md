# MCU Log & Manual RAG Terminal

> **面向嵌入式开发的“确定性底层取证 + CMSIS-SVD 外设体检 + 本地手册混合 RAG + DeepSeek 受约束 AI 诊断”桌面终端**

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-WebSocket%20%2B%20SSE-009688?logo=fastapi&logoColor=white)](app/main.py)
[![ARM Cortex-M](https://img.shields.io/badge/Target-ARM%20Cortex--M%20%2F%20CMSIS--SVD-0091BD)](profiles/svd/STM32F103xx_core.svd)

---

## 界面预览

### 1. 桌面工作台总览与零硬件快速演示入口
![桌面工作台总览](docs/images/01_overview.jpg)

### 2. 高速串口采集与 Cortex-M 故障寄存器毫秒级解码
![高速串口采集与 Cortex-M 故障解码](docs/images/02_fault_decoder.jpg)

### 3. CMSIS-SVD 通用芯片导入与 SWD 外设寄存器实时体检
![CMSIS-SVD 与 SWD 外设体检](docs/images/03_svd_peripheral_audit.jpg)

---

## 为什么做这个工具？

在 STM32 / ARM Cortex-M 实际调试过程中，往往会遇到四个高频痛点：
1. **死机现场难读**：`HardFault` 只吐出一串 `CFSR` / `HFSR` / `BFAR` / `PC` 十六进制数，手动拆位域和翻上千页 PDF 参考手册极耗时间；
2. **直接问大模型容易“幻觉”**：把裸日志扔给通用 LLM，模型常会编造不存在的寄存器位号、偏移地址或手册页码；
3. **卡死时打不出串口日志**：固件彻底挂死或还没初始化 UART 时，传统串口工具完全抓不到崩溃现场；
4. **70% 的日常问题并非崩溃，而是外设配错**：比如忘了开 `RCC` 时钟门控、I2C 总线 `BUSY` 死锁、USART 接收溢出 `ORE=1`。

本项目通过 **“确定性底层硬件解析 + 标准 CMSIS-SVD 字典 + 本地芯片手册混合检索 + 受约束大模型推理”**，把排障链路闭环在一个免安装的本地桌面端中。

---

## 系统架构

```mermaid
flowchart LR
    MCU["STM32 / ARM Cortex-M"] -->|UART 高速日志| Serial["SerialEngine + StreamLineFramer<br/>50k RingBuffer + 异步落盘"]
    MCU -->|SWD ST-Link| OpenOCD["OpenOCD SWD 探针<br/>无侵入读 SCB/栈帧 + 外设寄存器"]
    ELF[".elf + addr2line"] --> Sym["ElfSymbolizer<br/>PC/LR 映射至 C 源码行"]
    SVD["CMSIS-SVD (.svd)"] --> Catalog["SvdCatalogStore<br/>外设地址映射 + 位域字典"]

    Serial --> Parser["FaultPreParser<br/>Cortex-M 确定性位域解码"]
    OpenOCD --> Parser
    OpenOCD --> Audit["PeripheralInspector<br/>RCC/USART/I2C/SPI/TIM/ADC 体检"]
    Catalog --> Audit
    Sym --> Parser

    PDF["芯片官方 PDF 手册"] --> RAG["HybridKnowledgeStore<br/>PyMuPDF + SQLite FTS5(BM25) + 本地 LSA 向量 + RRF"]

    Parser --> LLM["RagDiagnostician (DeepSeek SSE / 离线兜底)<br/>强制 [P.页码] 溯源 + 原页 PNG 弹窗核验"]
    Audit --> LLM
    RAG --> LLM
```

---

## 核心功能演进（Stage 1 ～ Stage 6）

| 阶段 | 模块 | 核心能力 |
| :--- | :--- | :--- |
| **Stage 1** | 高速串口底座 | `pyserial` 独立采集线程、跨包 UTF-8 / CRLF 状态机分帧、`50,000` 行环形缓冲、`.bin`/`.log` 异步双落盘、断线自动重连、25Hz WebSocket 增量推流、内置虚拟串口仿真器 |
| **Stage 2** | 确定性故障预解析 | 独立消费者捕获多行崩溃转储与崩溃前 50 行上下文；毫秒级展开 `CFSR` / `HFSR` / `DFSR` / `BFAR` / `MMFAR` / `EXC_RETURN` 位域并反查芯片外设地址映射 |
| **Stage 3** | 芯片手册混合 RAG | 基于 `PyMuPDF` 书签与坐标切分跨页寄存器章节；融合 `SQLite FTS5 (BM25)`（保留寄存器下划线与中文 bigram）+ 离线零下载 `TF-IDF/TruncatedSVD` 语义检索 + 外设前置过滤消歧（如 `TIM1`/`TIM2` 同名 `TIMx_CR1`）+ `RRF` 重排 + 手册原页 PNG 预览 |
| **Stage 4** | 受约束 AI 诊断 | 接入 `DeepSeek`（`deepseek-chat` / `deepseek-reasoner` 及任意 OpenAI 兼容接口）SSE 流式报告，亦支持无 API Key 离线确定性报告兜底；强制输出 `[P.页码]` 可点击直跳原手册页面 |
| **Stage 5** | ELF 源码定位 & SWD 抓故障 | 集成 `arm-none-eabi-addr2line` 将异常 `PC`/`LR` 自动回溯至精确 C 函数、`文件:行号` 及前后代码切片并注入 AI 上下文；封装 `OpenOCD + ST-Link` 两段式 SWD 读取，无需修改固件或串口打印即可恢复 `SCB` 与 `MSP`/`PSP` 异常栈帧 |
| **Stage 6** | **CMSIS-SVD 通用芯片导入 & SWD 外设实时体检** | 支持上传任意标准 ARM **CMSIS-SVD (`.svd`)** 文件（兼容 `derivedFrom` 外设继承、`bitOffset/bitWidth`、`lsb/msb`、`bitRange` 及枚举值），自动生成芯片档案与完整寄存器字典；内置 STM32F103 核心 SVD 与 3 组零硬件仿真体检场景，一键通过 SWD 批量读取外设与 `RCC` 寄存器，自动检出“忘开时钟 / I2C `BUSY` 死锁 / USART `ORE` 溢出”等配置偏差并直连 AI 诊断 |

---

## 快速开始

### 1. 环境安装

需要 Python 3.11+：

```powershell
git clone https://github.com/qeu06/mcu-log-rag-terminal.git
cd mcu-log-rag-terminal
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

### 2. 启动方式

**方式一：原生桌面窗口模式（PyWebView / WebView2，推荐）**

```powershell
.\.venv\Scripts\python.exe desktop_app.py
```

**方式二：本地 Web 终端模式**

```powershell
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
```

浏览器访问 `http://127.0.0.1:8000`。

### 3. 零硬件快速体验（无需开发板与 API Key）

启动后即使没有接 STM32 开发板、没有配 DeepSeek Key，也可以立刻体验全流程：
1. **虚拟故障流**：左上角端口选择 `[虚拟仿真] VIRTUAL_STM32F103` → 点击 **连接串口** → 点击底部 `BusFault` / `Div0` / `I2C死锁` 触发故障解码；
2. **外设实时体检仿真**：切换到右侧 **`外设体检 / 芯片`** 标签页 → 点击 **`🧪 仿真: 忘开USART时钟`** 或 **`🧪 仿真: I2C死锁`** → 查看 SVD 位域展开与告警 → 点击 **`🤖 AI 诊断外设`**；
3. **CMSIS-SVD 导入**：在同一页上传任意厂商 `.svd` 文件（例如仓库内置的 [`profiles/svd/STM32F103xx_core.svd`](profiles/svd/STM32F103xx_core.svd) 或 STM32F4/G4/GD32 官方 SVD）即可自动扩展新芯片。

---

## 打包免 Python 环境的独立 Windows `.exe`

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1
# 如需顺带复制本地已建好的手册索引（自动排除 llm_config.json API Key）：
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1 -CopyLocalKnowledge
```

打包脚本会自动执行 PyInstaller 构建并对生成的 `dist\MCU_RAG_Terminal\MCU_RAG_Terminal.exe` 运行 `--smoke-test` 接口自检。

---

## 测试验证

```powershell
.\.venv\Scripts\pytest.exe -v
```

测试套件覆盖 26 项单元与集成测试：
- 串口 12,000 行高速分片灌入零丢行、UTF-8 跨块断帧、断线自动重连；
- ARM Cortex-M `CFSR`/`HFSR`/`BFAR` 位域边界、`BFARVALID=0` 过滤、`EXC_RETURN` 与 HAL 断言解析；
- PDF 跨页章节拼接、外设同名寄存器（`TIM1`/`TIM2` `TIMx_CR1`）消歧与原页 PNG 渲染；
- DeepSeek SSE 流式与离线确定性报告生成；
- `addr2line` 符号化与源码切片、`OpenOCD` SWD 故障栈帧恢复；
- `CMSIS-SVD` `derivedFrom` 解析、多格式位域提取、SWD 批量外设体检与 AI 上下文注入。

---

## 项目目录结构

```text
mcu-log-rag-terminal/
├── app/
│   ├── api/                 # FastAPI REST 路由与 WebSocket 推送
│   ├── core/                # 串口采集引擎、环形缓冲、故障状态机、Cortex-M 解码器、CMSIS-SVD 解析器
│   ├── debug/               # ELF/addr2line 源码定位、OpenOCD SWD 故障读取、SWD 外设体检器
│   ├── llm/                 # DeepSeek 流式客户端、防幻觉 Prompt、离线确定性诊断合成
│   ├── rag/                 # PyMuPDF 分块 ETL、混合分词、SQLite FTS5 + 本地 LSA 向量检索
│   └── static/              # 原生无框架前端 UI (index.html / styles.css / app.js)
├── profiles/
│   ├── chips/               # 声明式芯片外设映射与 OpenOCD Target 配置
│   └── svd/                 # 内置 STM32F103 核心 CMSIS-SVD 描述文件
├── firmware/                # STM32F103 可选故障探针固件示例
├── scripts/                 # PyInstaller 打包脚本、RAG 召回评测脚本
├── tests/                   # 26 项 pytest 自动化测试
├── desktop_app.py           # PyWebView 桌面入口与 --smoke-test 自检
└── mcu_terminal.spec        # PyInstaller 独立打包配置
```

> **安全说明**：`.gitignore` 已默认排除 `knowledge/llm_config.json`（API Key）、`knowledge/debug_tools.json`（本机工具路径）、`knowledge/knowledge.db`、运行日志及打包产物，提交代码不会泄露本地密钥或隐私路径。
