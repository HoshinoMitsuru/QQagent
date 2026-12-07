# 小清澈 · AI 聊天工作区

**作者**：bilibili@嗅尘紫蝶 　**许可证**：木兰宽松许可证，第 2 版（`LICENSE`）

这个仓库的主体是**一条 QQ-UIA 工具链**：不碰 QQ 协议、不装协议端，直接操作用户本机那个真实
QQ 客户端窗口，把 QQ 变成一个可被程序与 Agent 读写的标准外设。

海豹骰子 JS 插件（`小清澈*.js`）是另一条线，**已冻结维护**——能跑、留档、不再推进新功能。

---

## 三条线一张表

| 线 | 是什么 | 状态 | 在仓库里的位置 |
|---|---|---|---|
| **QQ-UIA 工具链** | 读写本机 QQ 客户端，做自动回复 / Agent 外设 | **当前全部工作重心** | `pc-agent-demo-*/`（三棵并列树） |
| **QQ 接入方案研究** | 生态调研与 Agent 接入矩阵 | 2026-10-21 成文，指导后续落地 | `Agent工具接入QQ-方案矩阵.md`、`DSH-QQ插件生态研究.md` |
| **海豹骰子 JS 插件** | 群聊/私聊 AI 陪伴，直连 DeepSeek | v3.0.0 可用，**冻结维护** | `sealdiceextension/` |
| 冒烟测试 | 插件的 Node 冒烟脚本 | 可用 | `test/` |

---

## ① QQ-UIA 工具链（主线）

### 为什么是 UIA

| 路 | 代价 |
|---|---|
| 协议接入（NapCat / OneBot） | 需要第二个号、有封号风险、要额外维护协议端进程 |
| 腾讯官方 Bot API | 有被动回复窗口限制，公网接入要备案域名 |
| **UIA（本项目）** | 程序做的只是**读控件、写文字、触发发送按钮** —— 绕开协议风控，代价是必须有一个可登录的真实客户端 |

这条路的独有价值：**执行面不依赖对方开放任何 API**，只要能读写一个真实窗口。
所以 QQ 可以成为任何 Agent 的标准外设（见 `Agent工具接入QQ-方案矩阵.md` 第 10 节）。

### 三棵并列的目录树

不是同一份代码加开关，而是**三种不同的运行前提**，所以拆成三个目录独立演进
（`pc-agent-demo*/archive/` 存当时的探针脚本与原始数据，**归档不删**）：

| | **V1 · 附着式** | **V2 · 独立桌面托管** | **V3 · Agent 工具化** |
|---|---|---|---|
| 目录 | [`pc-agent-demo-vm/`](pc-agent-demo-vm/) | [`pc-agent-demo-r4/`](pc-agent-demo-r4/) | [`pc-agent-demo-cu/`](pc-agent-demo-cu/) |
| 定位 | 虚拟机 / 专用机无人值守 | 用户自己机器上后台常驻 | **给 Agent 应用调用的 QQ 操作工具** |
| 运行前提 | 附着到**已登录**的桌面上的 QQ | 自建**用户看不见的桌面**，把 QQ 启动上去 | 双执行面：hosted（隐藏桌面小号，全自主）/ attach（附着主号，发送需人工确认） |
| 写文本 | 抢前台 → 剪贴板 → 按键 → 归还前台 | 窗口消息直投（那张桌面上没有前台可抢） | 同 V2 |
| 打扰用户 | 会（写入期间抢前台） | 不会 | hosted 不会；attach 会 |
| 交付 | `dist\qq-agent.exe` | 同左，含 `-noadmin` 变体 | `dist\qq-cu.exe`（CLI）+ `qq-mcp.py`（MCP 薄壳） |
| 状态 | 可用，tag `v1.0-vm-attach` | 机制 + 常驻 + 控制台 + 打包均已实机验证，tag `v2.0-r4-mechanism` | F1–F7 完成：双执行面真机验收 + WorkBuddy 框架内实调验证 |

**V3 不是 V1/V2 的替代品**：V1/V2 是**消息驱动**的自动回复代理，V3 是**任务驱动**的操作工具。
V3 把读写 QQ 的能力收成六个原语，交给调用方 Agent 自己编排。

### V3 的四个调用入口

| 形态 | 命令 | 适合 |
|---|---|---|
| 委托式（内置 Brain） | `qq-cu run --task "..."` | 一句话下发整个任务，CU 自己走工具循环 |
| 工具式（六原语） | `qq-cu health / sessions / open / read / shot / send` | 调用方 Agent 决定每一步 |
| 服务端大脑 | `qq-cu ask --text "..."` | 生成交给 ECS 服务端；纯 HTTP，不碰执行面 |
| MCP server | `qq-mcp.py`（stdio） | WorkBuddy / Codex / Claude Code **原生**调用 |

`qq-mcp.py` 暴露 **8 个工具**：`qq_health` / `qq_list_sessions` / `qq_open_chat` /
`qq_read_recent` / `qq_screenshot` / `qq_send_text` / `qq_run_task` / `qq_ask_server`。
手写 stdio JSON-RPC，零新依赖；壳只做协议翻译、**绝不碰 UIA**，每次调用派一次性子进程，
UIA 坏状态随子进程退出消失。

### 安全模型

不靠"无人值守策略"，靠闸门：

- **三名单**（`config.json` 唯一来源，`qq-cu allow` 管理）：`open_chat_allow` / `read_allow` / `attach`。
  hosted 面空名单 = fail-closed；探不到当前会话标题 = fail-closed。
- **每客户端一个 Token**：`qq-mcp.py --gen-token` 签发，可单独撤销、可限定工具子集。
- **步数上限 + 每工具超时**：`QQ_MCP_TIMEOUT_*` 逐工具配置，错误码不翻译。

### 该读哪一份

| 想干什么 | 读这个 |
|---|---|
| 只想把 exe 跑起来 | `pc-agent-demo-*/EXE使用说明.md` |
| 让 Agent 调用 QQ（CLI 契约） | `pc-agent-demo-cu/CLI用法.md` |
| 搞懂 V3 的机制与安全设计 | `pc-agent-demo-cu/CLI用法.md` + `cu/` 源码注释（`pc-agent-demo-cu/README.md` 是误置的 V2 旧文，开头已加勘误，仅作史料） |
| 搞懂 V2 的机制与踩过的坑 | `pc-agent-demo-r4/README.md`（常驻化、坑对照表） |
| 搞懂 V1 的技术难点 | `pc-agent-demo-vm/技术核实文档.md` |
| 虚拟后台方案的调研与实测 | `pc-agent-demo-*/虚拟后台方案调研.md` |
| 看当时的验证过程与原始证据 | `pc-agent-demo-*/archive/`（**只入库脚本与 README**） |

> 三个 `pc-agent-demo-*/` 目录里各有完整的 `README.md` / `EXE使用说明.md` / `技术核实文档.md`
> —— **那一层才是各自主文档**，本文件只做导航。

---

## ② 两份研究文档（2026-10-21）

| 文档 | 回答什么问题 | 一句结论 |
|---|---|---|
| [`Agent工具接入QQ-方案矩阵.md`](Agent工具接入QQ-方案矩阵.md) | Codex / Claude Code / WorkBuddy / QwenWork 各能怎么接 QQ | 三条范式（钩子通知 / 无头进程 / MCP 服务端）。**我们已有的 C 路线领先，不要重写**；真正的增量是 B 的引擎适配器 + A 的通知脚本 |
| [`DSH-QQ插件生态研究.md`](DSH-QQ插件生态研究.md) | 生态里 31 个项目踩过什么坑 | 没有一个走 UIA 路线，能搬的是**工程纪律**：事故档案、反向对照、文档数字由脚本读取。顺带实测出本项目 4 个现存问题 |

两份的关系：后者讲 dsh 插件生态的工程纪律，前者讲**多种 Agent 的接入形态**。

---

## ③ 海豹骰子 JS 插件（冻结维护）

**当前版本：`小清澈3.0.js` —— v3.0.0，`EXT_NAME = "AiChat"`**
直连 DeepSeek / OpenAI 兼容接口，**不依赖任何本地服务器**。

| 能力 | 说明 |
|---|---|
| `.ai` 指令 | `reset` / `stop` / `list` / `on` / `off` / `teach` 系列 |
| 自动唤起 | 中文前缀触发词（默认 `小清澈，`，中文逗号） |
| 连续对话 | 活跃期内免触发词，默认 30 分钟超时 |
| 多人格切换 | 仅预设人格 |
| 图片识别 | 视觉 API 直连；群聊走**图片白名单**（须由本轮触发过的用户发出） |
| URL 网页读取 | —— |
| 用户主动调教 | 以「小清澈：」开头的消息以 `assistant` 角色写入历史 |
| 沉浸式陪伴 | 私聊恒免触发词且不拼 `@昵称`；群聊默认需触发词 |

### 版本谱系

按 `EXT_NAME` 分三代，**同名版本彼此互斥**（加载时 `seal.ext.find` 提前返回）：

| 文件 | 版本 | EXT_NAME | 说明 |
|---|---|---|---|
| `小清澈3.0.js` | 3.0.0 | `AiChat` | **当前版**，在 2.3 上加「用户主动调教上下文」 |
| `小清澈2.3.js` | 2.3.0 | `AiChat` | 合并直连版的 4 项修复（fetch 超时保护等） |
| `小清澈2.2.js` | 2.2.0 | `AiChat` | 人格提示词 / 对话文案主分支 |
| `小清澈2.0.js` | 2.0.0 | `Mitsuru-AiChat-Companion` | QQ 陪伴特化版，可与 1.7 共存 |
| `小清澈1.7.js` / `小清澈.js` | 1.7.0 | `Mitsuru-AiChat` | 通用版（两者位置相同） |
| `小清澈1.3 ~ 1.6.js` | 1.3–1.6 | `Mitsuru-AiChat` | 历史留档 |

### 使用与测试

安装：把目标 `.js` 放进海豹骰子的插件目录，重载插件。配置项内置且已封好。

| 指令 | 作用 |
|---|---|
| `小清澈，<位置>` | 唤起（中文逗号） |
| `.ai reset` / `.ai stop` | 清空历史 / 退出连续对话 |
| `.ai list` / `.ai on` / `.ai off` | 人格列表 / 群聊免触发词开关 |
| `.ai teach` / `undo` / `clear` | 查看 / 撤销 / 清空调教记录 |

```bash
node --check sealdiceextension/小清澈3.0.js
node test/teach-smoke-test.js        # 调教机制专项（32 项）
node test/plugin-smoke-test.js       # 插件整体（含图片白名单场景）
```

详细机制见 [`sealdiceextension/小清澈3.0-调教机制说明.md`](sealdiceextension/小清澈3.0-调教机制说明.md)。

---

## ④ 目录导航

```
.
├── pc-agent-demo-vm/                    V1 附着式（tag v1.0-vm-attach）
├── pc-agent-demo-r4/                    V2 独立桌面托管（tag v2.0-r4-mechanism）
├── pc-agent-demo-cu/                    V3 Agent 工具化（CLI + MCP）← 当前重心
│   ├── qq-cu.py                           CLI 入口（四种形态）
│   ├── qq-mcp.py                          MCP 薄壳（8 个工具）
│   └── cu/                                六原语 + GatedExecutor + Brain
├── Agent工具接入QQ-方案矩阵.md            Agent 接入形态矩阵
├── DSH-QQ插件生态研究.md                  dsh 插件生态调研
├── sealdiceextension/                   JS 插件全部版本与配套文档（已冻结）
│   ├── 小清澈3.0.js                       当前版
│   ├── overview.md                        版本概览（较早，以本文件为准）
│   ├── plugin-configs.json                插件配置
│   └── review-2.2-*.md / review-2.3-*.md  代码评审留档
├── test/                                Node 冒烟测试
├── tools/
│   ├── check_sensitive.py                 提交前敏感词检查
│   ├── sensitive-words.example.txt        词表模板
│   └── sensitive-words.local.txt          真实片段（gitignored）
├── .githooks/pre-commit                 脱敏闸
├── .workbuddy/memory/                   项目日志与长期笔记（要入库）
├── seal.d.ts                            海豹骰子插件 API 类型定义
└── LICENSE
```

> 根目录可能残留 `build-*.log`（三树批量打包的汇总日志），已被 `.gitignore` 覆盖，可随时重新生成。

---

## ⑤ 工程约定

**脱敏**：真名 / QQ 昵称 / 备注名 / 群名只落 `.workbuddy/memory-local/`（gitignored）；
仓库里一律用占位符 —— `本人`（叙述）、`小明`（测试语料）、`测试目标A`（资料卡昵称）、
`测试备注C`（备注名）、`测试群B`（群名）。提交前 `tools/check_sensitive.py` + pre-commit 闸会拦。
**绝不要 `git add -f` 本地值目录**——`-f` 绕过 ignore 等于直接入库。

**密钥**：`config.json` 是唯一主存储且必须 gitignored；`secrets.local.json` 仅作只读兜底。
接口与状态只回掩码；仓库里只留 `*.example.json` 模板。

**三树同步**：同一处功能改动要同步到所有适用的树，同步后各树独立回归。
多版本并列存放，**从不覆盖、不删除**。

**改完必跑**（各树目录内）：

```bash
python test_errors.py && python test_ui.py && build.bat && python test_exe.py
```

> 跑测试要用**装齐依赖**的解释器（本机 bash 的裸 `python` 不带 uiautomation，会假报失败）。

---

## 附：这个仓库之外

小清澈还有**服务器版**（微信小程序 / 微信 + QQ 多端共享上下文、自定义人格），属于另一个仓库。
本仓库的 JS 插件是**直连版**：共享上下文与自定义人格两项**不提供**。
