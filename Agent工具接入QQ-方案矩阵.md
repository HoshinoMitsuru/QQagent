# Agent 工具接入 QQ：方案矩阵

> 研究时间：2026-10-21　｜　目标：为「小清澈」补一条"通用 agent 接入层"，把 Codex / WorkBuddy / QwenWork 等接进 QQ
> ｜　与 `DSH-QQ插件生态研究.md` 的关系：那份讲 dsh 插件生态的工程纪律，这份讲**多种 agent 的接入形态**

---

## 0. 结论

**一、这件事已经有三种成熟范式，且都有人做成了产品。** 不是"要不要做"，而是"我们站哪一层"：

| 范式 | 谁发起 | 代表 | 我们的现状 |
|---|---|---|---|
| A 钩子通知 | agent → QQ（只出不进） | codex `notify` / claude `hooks.Stop` | 无 |
| B 无头进程 | QQ 用户 → agent | `qq-ai-bridge`、`QQ-Agent-Bridge` | 无（我们现在是自研 LLM 调用，不是调外部 agent） |
| C MCP 服务端 | agent → QQ（完整读写） | `Tulpa` 409★、**我们的 `qq-mcp.py`** | **已有，且比多数项目完整** |

**二、我们不该重做 C，该把 C 产品化 + 补 B。** `qq-mcp.py` 已经提供了 7 个工具（`qq_health` / `qq_list_sessions` / `qq_open_chat` / `qq_read_recent` / `qq_screenshot` / `qq_send_text` / `qq_run_task` / `qq_ask_server`），
stdio JSON-RPC 零依赖、子进程隔离 UIA、每工具超时、fail-closed 的 attach 面 —— 这套比 Tulpa 的"读资料"更偏"能操作"，是我们独有的资产。

**三、QwenWork 只能走 C，且是间接的。** 它没有公开的"驱动其 agent 会话"的 API；
它能做的是**作为 MCP 客户端调用我们的 qq_send**（企业版连接器），或退一步用钉钉做间接桥。**不要对外宣称"QwenWork 支持接入 QQ"。**

**推荐主线**：以 C 为地基（已有）、补 B（引擎适配层）、A 作为零侵入的补充（Codex/Claude 用户不必装桥也能收通知）。

---

## 1. 事实基础（先核过，不含推测）

### 1.1 四个 agent 的接口形态

| 工具 | 有没有 CLI | 有没有 MCP | 有没有"完成通知"钩子 | 证据强度 |
|---|---|---|---|---|
| **Codex** | 有：`codex exec`（非交互）、`codex exec resume <thread>`、`codex fork`、`--output-schema`、`-o` | 有：`~/.codex/config.toml` 的 `[mcp_servers.*]`，支持 url + Bearer；`codex mcp add/list` | 有：`config.toml` 的 `notify = [...]`，回合结束触发外部命令 | 高（社区 MCP 包装 `codex-mcp` / `codex-terminal` 的文档均以此为前提） |
| **Claude Code** | 有：`claude -p` 无头模式 | 有：`claude mcp add --transport http --scope user <name> <url> --header "Authorization: Bearer ..."`，原生支持 HTTP MCP，无需 stdio 转接 | 有：`~/.claude/settings.json` 的 `hooks.Stop` | 高（Tulpa 的 `doc/AGENT_SETUP.md` 逐条写了配置，且标注了核对过的扩展版本 2.1.289） |
| **WorkBuddy** | 有（本机即运行环境） | 有：MCP 配置在 `~/.workbuddy/mcp.json` | 未核实 | 中（本机事实） |
| **QwenWork** | 无公开 CLI | **有，但方向相反**：它的"连接器"是 MCP **客户端**能力（企业版可配 MCP 服务地址 + OAuth2.1 DCR / API Key），不是可被外部驱动的服务端 | 无公开钩子 | 中（阿里云帮助中心「连接器」页 + 第三方实测文章，后者注明"需企业版开通连接器权限，个人版不开放"） |

### 1.2 QwenWork 到底是什么（避免概念混淆）

据阿里云官方帮助中心与官方新闻稿（2026-08-03 公测）：

- 定位：面向个人与组织的 AI 工作平台，**整合了 QoderWork、MuleRun、悟空**三款产品
- 形态：Windows 桌面客户端 + 网页（qwenwork.cn）+ 钉钉内置入口；移动 App 待发
- 核心概念：**Agent 会话**、技能、**连接器（MCP）**、定时任务（Cron）、网页、工作空间
- 关键事实：**原生打通钉钉 IM**；Cron 任务的结果推送到**钉钉群**

**这意味着什么**：QwenWork 自己就是"带 IM 入口的 agent 平台"，它的 IM 侧已经绑死钉钉。
要它跟 QQ 发生关系，只有两条路：

| 路子 | 做法 | 可行性 | 代价 |
|---|---|---|---|
| C 变体（推荐表述） | 在 QwenWork 的企业连接器里登记一个 MCP 服务，指向我们的 `qq-bridge-mcp`，暴露 `send_qq` 工具 | 企业版可行，个人版不开放 | 只能"QwenWork 往外发"，QQ 用户不能驱动 QwenWork 会话 |
| 钉钉间接桥 | QQ 消息 → 我们的桥 → 钉钉机器人 → QwenWork | 技术上可行 | 两跳、有损（钉钉侧限流、身份映射、消息格式），且依赖 QwenWork 的钉钉入口策略 |

**结论**：QwenWork 在我们方案里的位置是"**被接入方（作为 MCP client）**"，不是"可被 QQ 驱动的执行后端"。
把它写成"支持 QwenWork 接入 QQ"会是虚假宣传。

### 1.3 已有项目：谁做到了什么程度

| 项目 | star | 范式 | 传输 | 关键做法 |
|---|---|---|---|---|
| `Derpyu520/qq-bridge` | 1576 | B | OneBot v11 | dsh 生态里最大的独立桥（不在 dsh 插件搜索范围内，容易漏） |
| `KroMiose/nekro-agent` | 1153 | B | 多平台 | Claude Code 沙箱执行 + 工作区编排 + 结构化 MCP |
| `fumingyang2004/Tulpa` | 409 | **C** | OneBot + 本机 MCP 服务（HTTP + Bearer） | 一个 MCP 服务同时接 Codex / Claude Code / DSH / Antigravity；按会话/日期授权；写操作另行授权；每个客户端单独建连接、可单独撤销 |
| `Wang-Yeah623/qq-ai-bridge` | 6 | B + A | NapCat OneBot 11 | `codex exec` / `claude -p` 双引擎、`@目录` 路由、`继续` 多轮、任务存 Markdown、看门狗免扫码重登 |
| `wkj2333666/QQ-Agent-Bridge` | 3 | B | OneBot v11 reverse WS | **命令分层**（普通用户只读 `ask/plan/search`，owner 才有 `code/approve/stop`）、队列与并发上限、群聊环境记忆、GIF/APNG 采样、bubblewrap 沙箱 |

一句话：**C 路线已有 409 星的产品级实现，B 路线有多个小而全的实现，A 是零散的钩子脚本。**
这三条我们都还没站上去——我们现在是"自研 LLM 代理"，不在这个坐标系里。

---

## 2. 三条接入范式

```
                        QQ 侧（唯一不变的部分）
         UIA 执行面：读会话 / 读消息 / 发文本 / 抓图 / 切会话
              已有：qq-cu 六原语 + GatedExecutor 三名单
                                │
                统一消息总线：会话键 · 去重 · 队列 · 风控 · 落盘
                                │
        ┌───────────────────────┼───────────────────────┐
        │                       │                       │
   范式 A 钩子              范式 B 无头进程          范式 C MCP 服务端
   只出不进                 双向、进程级              双向、协议级
   codex notify             codex exec               qq-mcp.py（已有）
   claude hooks.Stop        claude -p                Tulpa 同款形态
   零侵入                   要写引擎适配器            一次开发，所有 MCP 客户端通用
```

### 范式 A：钩子通知（只出不进）

**做什么**：agent 干完活，通过它自带的钩子把结果推到 QQ。用户不下指令，只收结果。

**怎么接**：

```toml
# ~/.codex/config.toml
notify = ["python", "D:\\...\\notify_qq.py"]
```

```json
// ~/.claude/settings.json
{ "hooks": { "Stop": [{ "hooks": [{ "type": "command", "command": "python D:\\...\\notify_qq.py" }] }] } }
```

**代价**：几乎为零，不改 agent，不占端口，不碰登录态。
**限制**：单向。用户不能在 QQ 里下指令，只能收"干完了"。

**对我们最有价值的地方**：这是**唯一能在"用户不想装桥"时仍然提供价值**的形态。
而且它复用了我们已有的 `qq_send_text` —— 通知脚本只需要一行调用。

### 范式 B：无头进程（双向）

**做什么**：QQ 消息变成一次 agent 进程调用，结果回 QQ。这是 `qq-ai-bridge` 与 `QQ-Agent-Bridge` 的形态。

**核心抽象**（两个 B 路线项目殊途同归）：

```
一条入站消息
  → 解析：指令前缀（@目录 / codex: / claude:）
  → 路由：选引擎 + 选工作目录 + 选审批档位
  → 执行：起子进程，stdout 走文件重定向（不要用管道）
  → 抽取：从 stdout / JSONL 事件流里取最终答复
  → 回传：分段发 QQ（超长降级）
  → 记账：任务存档、thread id 供"继续"用
```

**四个必须解决的工程问题，B 路线都踩过**：

| 问题 | 现象 | 解 |
|---|---|---|
| 子进程攥住管道 | 只回"执行中"再无下文 | **stdout 重定向到文件**，不要用 PIPE 读（`qq-ai-bridge` 的实测结论） |
| 首次调用特别慢 | 像卡死 | 先回执"执行中"，给足超时；不要重复触发 |
| 多轮接不上 | `继续` 从头开始 | 存 `thread_id`，用 `codex exec resume` / `claude --resume` |
| 掉线/多开 | 机器人失联 | 看门狗：清僵尸进程 + 免扫码重启 + 退避（3 分钟） |

**代价**：每个引擎要写一个适配器；要让用户装 NapCat 或接受我们的 UIA 方案。
**限制**：引擎必须有无头模式；GUI-only 的 agent（比如 QwenWork 桌面版）接不了。

### 范式 C：MCP 服务端（双向，协议级）

**做什么**：把 QQ 能力暴露成 MCP 工具，任何支持 MCP 的 agent 自己来接。

**我们已经有的**（`pc-agent-demo-cu/qq-mcp.py`）：

| 工具 | 语义 | 面 |
|---|---|---|
| `qq_health` | 体检：QQ 是否可操作、当前会话 | 只读 |
| `qq_list_sessions` | 读会话列表 | 只读 |
| `qq_open_chat` | 打开会话（发送前必须先 open） | 只读→切换 |
| `qq_read_recent` | 读当前会话最近 N 条 | 只读 |
| `qq_screenshot` | 抓当前窗口 | 只读 |
| `qq_send_text` | 发文本 | **写，fail-closed** |
| `qq_run_task` | 委托式整任务 | 写 |
| `qq_ask_server` | 服务端大脑（纯 HTTP） | 只读 |

这套的工程约束比多数开源项目严格：stdio JSON-RPC 手写零依赖、每次 `tools/call` 派一次性子进程（UIA 坏状态随子进程退出消失）、每工具独立超时（`QQ_MCP_TIMEOUT_*`）、错误码 `E-MCP-001/002/003` 不翻译。

**Tulpa 证明了这条路的天花板**：一个 MCP 服务，四种客户端各建各的连接：

| 客户端 | 配置位置 | 形态 |
|---|---|---|
| Codex | `%USERPROFILE%\.codex\config.toml` | `[mcp_servers.<name>]` + `url` + `http_headers` + `tool_timeout_sec` |
| Claude Code | `claude mcp add --transport http --scope user` | 原生 HTTP MCP + Bearer，无需 stdio 转接器 |
| DSH | 各自 profile 配置 | 独立条目 |
| 其它 | 任意 MCP 客户端 | 同一地址、不同 Token |

**关键设计**：**每个客户端一个 Token、可单独撤销**。这是多 agent 共存的前提——不能所有 agent 共用一个万能 Token。

---

## 3. 接入档案矩阵

这张表是这份方案的核心交付物：**每个 agent 能走哪几条路、走到什么程度**。

| Agent | A 钩子 | B 无头 | C MCP | 建议接入方式 | 备注 |
|---|---|---|---|---|---|
| **Codex** | 可（`notify`） | 可（`codex exec` / `resume`） | 可（`config.toml`） | **A + C 优先，B 可选** | 三条路全通，是最好接的一个 |
| **Claude Code** | 可（`hooks.Stop`） | 可（`claude -p`） | 可（原生 HTTP MCP） | **A + C 优先** | 国内直连常被墙，B 路线要提示网络风险（`qq-ai-bridge` 实测） |
| **WorkBuddy** | 未核实 | 有 CLI，能力待核 | **可，且已实现** | **C（现状即是）** | `qq-mcp.py` 就是为它写的；这是我们唯一已跑通的组合 |
| **DSH** | 插件可发通知 | 有 headless runner | 可（插件自带） | **C 或 A** | 上一份报告已覆盖其插件形态 |
| **QwenWork** | 无 | **不可**（无 CLI、无驱动 API） | **只能作为 client**（企业版连接器） | **C 变体：QwenWork → 我们的 qq_send** | 不能宣称"QQ 驱动 QwenWork" |
| **其它 CLI agent** | 看有没有钩子 | 有 CLI 就能接 | 有 MCP 就能接 | 按能力就近选 | `QQ-Agent-Bridge` 的 `custom runner` 形态可参考 |

**读法**：横着看是"一个 agent 有几条路"，竖着看是"一条路能覆盖几个 agent"。
A 覆盖最广（有钩子就行），C 最通用（有 MCP 就行），B 最强但最贵（每个都要适配）。

---

## 4. 统一内核：五件事必须收在一处

三条范式共用同一个 QQ 侧。这五件事如果各写一遍，就是我们在上一份报告里骂过的"同名函数静默覆盖"。

| 能力 | 现状 | 要不要新建 |
|---|---|---|
| **会话键** | 我们已有 `conversations/` 目录化 | 复用，不要另建一套 |
| **去重与队列** | `reply_queue.py` 已有风控预算、late 桶、落盘恢复 | 复用 |
| **执行面** | `qq-cu` 六原语 + `GatedExecutor` 三名单 | 复用 |
| **引擎适配器** | 无 | **新建**：一个 `EngineAdapter` 协议，`run(prompt, cwd, thread_id) -> (text, thread_id)` |
| **任务台账** | `reply_queue` 有发送台账，无"任务"概念 | **新建**：`job` 表（id / 引擎 / cwd / 状态 / 开始时间 / thread_id / 结果摘要） |

**引擎适配器的最小契约**（从 B 路线的几个实现里抽出来的交集）：

```python
class EngineAdapter:
    name: str                  # "codex" / "claude" / "generic"
    def available(self) -> bool: ...          # 装没装、能不能跑
    def run(self, prompt: str, cwd: str,
            thread_id: str | None,
            timeout_s: int) -> JobResult: ... # 阻塞或返回 job_id
    def cancel(self, job_id: str) -> None: ...
```

`JobResult` 至少要有：`ok` / `text` / `thread_id` / `exit_code` / `duration_ms` / `truncated`。

**为什么必须有 `thread_id`**：B 路线的实现里"继续"这个功能全靠它。`codex exec resume` 与 `claude --resume` 都吃这个 id，丢了就只能重开一轮。

---

## 5. 我们已有 vs 要新建

| 层 | 已有 | 缺口 |
|---|---|---|
| QQ 执行面 | 六原语、三名单、隐藏桌面、DPI、剪贴板/消息双路径 | —— |
| MCP 服务端 | `qq-mcp.py` 7 工具、stdio、超时、错误码 | **多 Token 鉴权**（现在是单实例无鉴权）；**审计日志**（谁在什么时候发了什么） |
| 消息队列 | `reply_queue.py` 全套 | 与"任务台账"打通（任务完成 → 入队 → 发送） |
| 引擎接入 | 无 | **`EngineAdapter` + Codex/Claude/通用 CLI 三个实现** |
| 通知钩子 | 无 | **`notify_qq.py`**（一行调用，给 A 范式用） |
| 审批回流 | `GatedExecutor` | 任务级审批（QQ 里回"允许/拒绝"→ 放行某个 job） |

**关键判断**：C 这条我们已经领先，**不要为了"丰富"去重写它**。
真正的增量是 B 的引擎适配器 + A 的通知脚本，两者加起来大约是一个 `adapters/` 目录 + 一个 `notify_qq.py`。

---

## 6. 分阶段落地

| 阶段 | 位置 | 验收 | 依赖 |
|---|---|---|---|
| **P0** | `notify_qq.py` + Codex `notify` / Claude `hooks.Stop` 两个配置样例 | 在真实 Codex 回合结束后，QQ 收到一条带任务摘要的通知 | 需要本机装 Codex（当前未装） |
| **P1** | `EngineAdapter` 协议 + `CodexAdapter`（`codex exec` / `resume`） | QQ 发一句 → codex 在指定目录干活 → 结果回 QQ；`继续` 能接上 thread | 同上 |
| **P2** | `ClaudeAdapter` + 通用 `CliAdapter`（自定义命令行模板） | 同上，换引擎不改桥 | 需要 `claude` 可连通 |
| **P3** | 任务台账 + 进度心跳 + 长任务超时分级 | 长任务每 N 秒回一条进度；超时给明确失败而不是静默 | 无 |
| **P4** | `qq-mcp.py` 多 Token + 审计日志 | 每个 agent 一个 Token，可单独撤销；每次写操作留审计 | 无 |
| **P5** | QwenWork 企业连接器接入文档（只写"它能调我们"，不写"我们能驱动它"） | 一份如实的配置说明 | 企业版权限 |

**P0 现在就能做吗**：能，但**本机没装 Codex**（`where codex` 为空），所以 P0 的验收只能是"钩子脚本本身跑通 + 用假事件触发"，真机验收要等装了 Codex。
这一点必须先说清楚，不能拿"脚本能跑"冒充"接 Codex 成功"。

---

## 7. 风险与红线

| 风险 | 出处/依据 | 我们的对策 |
|---|---|---|
| **远程执行 = 远程控制整台电脑** | `qq-ai-bridge` 明写：默认 `--dangerously-skip-permissions`，并警告"一旦 QQ 被盗，对方即可控制你的电脑" | 我们的 `GatedExecutor` 三名单必须前置；B 范式默认**不开**全权限，按命令分层（照 `QQ-Agent-Bridge` 的 `ask/plan/search` vs `code/approve/stop`） |
| 个人号协议端有封号风险 | `QQ-Agent-Bridge` 的免责声明明写"Personal QQ gateways may violate platform rules" | 我们走 UIA 不碰协议，这一点反而是优势；方案里要把"我们不需要 NapCat"作为卖点 |
| 多 agent 共用 Token | Tulpa 的做法是每个客户端单独建连接、单独撤销 | 必须做，不能省 |
| 输出污染 QQ 会话 | 长回复刷屏、多段消息 | 复用 `reply_queue` 的合并窗；超长走"摘要 + 落盘"，不截断（参见上一份报告 D4） |
| 群聊里"每条都接话" | `Chr1sut1na/dsh-qqbot-guard` 的注意力闸 | 群聊默认只在被 @ 或命中触发词时唤醒 |

---

## 8. 不能照搬的

| 做法 | 出处 | 为什么不要 |
|---|---|---|
| 默认 `--dangerously-skip-permissions` | `qq-ai-bridge` | 它的使用前提是"只有你自己用"，且明确警告。我们有 GatedExecutor，没理由退化 |
| 用 QQ 小号跑协议端（NapCat） | 多数 B 路线项目 | 封号风险 + 需要两个号 + 要维护 NapCat 进程。我们的 UIA 路线恰好绕开这些 |
| 把"完成通知"做成唯一能力 | 部分 A 路线项目 | 只出不进，用户会立刻问"那我能发指令吗" |
| 宣称"支持 QwenWork 接入 QQ" | 无 | 事实是它只能作为 MCP 客户端调我们，不能反向驱动 |

---

## 9. 数据来源

| 位置 | 出处 | 强度 |
|---|---|---|
| Codex 的 `exec` / `resume` / `--output-schema` | 社区 MCP 包装 `codex-mcp`（npm）、`@cynosure-mcp/codex-terminal` 的工具清单 | 高（两者都以真实 CLI 行为为前提，且后者给了 job 轮询模型） |
| Codex 的 `notify` 钩子 | `qq-ai-bridge` README 的配置段 | 中（第三方项目实测） |
| Claude Code 的 `hooks.Stop` | 同上 | 中 |
| Claude Code 原生 HTTP MCP + Bearer | `Tulpa` 的 `doc/AGENT_SETUP.md`（标注核对过扩展 2.1.289） | 高 |
| Codex `[mcp_servers.*]` 的 `url` + `http_headers` + `tool_timeout_sec` | 同上 | 高 |
| QwenWork 的定位、整合来源、钉钉入口 | 阿里云官方帮助中心「千问办公简介」、阿里官方新闻稿（2026-08） | 高 |
| QwenWork 连接器是 MCP 客户端、企业版才开放 | 阿里云帮助中心「连接器」页 + 第三方实测文（注明个人版不开放） | 中高 |
| QwenWork 无公开"驱动会话"API | **反向结论**：检索未见任何公开文档提供此类入口 | 中（"没找到"不等于"不存在"，需在企业版环境再核） |
| B 路线的四个工程坑 | `qq-ai-bridge` README「常见坑 & 排错」 | 高（作者自述真踩过） |
| 命令分层与并发上限 | `QQ-Agent-Bridge` 的 `config.example.yaml` | 高（配置即事实） |
| 一个 MCP 服务接四种客户端 | `Tulpa` README + `AGENT_SETUP.md` | 高 |
| 本机未装 codex / claude / dsh | `where` 实测 | 高 |

**存疑项**（需要后续核实，不作为结论）：
1. QwenWork 企业版连接器能否调用"外部自定义 MCP 服务"，还是只能从市场选。帮助中心写的是"按实际协议填写服务地址或内部启动命令"，看起来支持自定义，但未实测。
2. WorkBuddy 的"完成通知"钩子是否存在。本机有 MCP 配置，但没查到 hook 机制。
3. Codex `notify` 的触发时机（回合结束 vs 每次工具调用结束）需实测。

---

## 10. 一句话给产品

别人做的是"把某个 agent 接进 QQ"；我们能做的是"**让 QQ 成为任何 agent 的一个标准外设**"——
因为我们的执行面不依赖协议、不依赖对方开放 API，只要能读写一个真实客户端窗口。
这是 `qq-mcp.py` 已经证明过的位置，B 范式只是把这个位置从"agent 来调我们"扩展到"用户来调 agent"。
