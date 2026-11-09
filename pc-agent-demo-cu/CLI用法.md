# qq-cu CLI 用法（F6 · Agent 可调用接口）

> 定位（2026-09-25 拍板）：调用方是 **Agent 应用**（Codex / Claude Code / WorkBuddy），
> 不是人。CU 没有操作面板，只有可被 agent 稳定调用的命令行接口。

## 两种运行方式

| 方式 | 调用 | 说明 |
| --- | --- | --- |
| exe（交付形态，F7） | `dist\qq-cu.exe <子命令>` | 免安装、免 UAC、控制台程序；agent 非提权 shell 可直接拉起 |
| 源码 | `python qq-cu.py <子命令>` | 开发迭代用 |

exe 的**数据目录**按 `QQ_AGENT_HOME` 环境变量 → exe 所在目录 逐级解析：
把 `config.json` + `secrets.local.json` 放 exe 旁边，或设 `QQ_AGENT_HOME`
指向它们所在目录（与源码运行共享状态时就设成源码根）。

| 形态 | 命令 | 适合 |
| --- | --- | --- |
| 委托式（内置 Brain） | `qq-cu run --task "..."` | 一步下发整个任务，CU 自己走工具循环 |
| 工具式（调用方编排） | `qq-cu health / sessions / open / read / shot / send` | 调用方 agent 自己决定每一步 |
| 服务端大脑（P1） | `qq-cu ask --text "..."` | 生成回复交给 ai-web-page 服务端（ECS）；纯 HTTP，不碰 QQ 执行面 |
| MCP server（P2 薄壳） | `qq-mcp.py`（stdio） | WorkBuddy / Claude Code 等宿主**原生**调用，不用手写命令行 |

## MCP 薄壳（qq-mcp.py）

手写 stdio JSON-RPC 子集（initialize / ping / tools/list / tools/call），
**零新依赖**。壳只做协议翻译，**绝不碰 UIA**——每次工具调用派一次性
`<python> qq-cu.py <子命令>` 子进程，UIA 坏状态随子进程退出消失。

宿主 mcp.json 配置示例（command 必须指向**装了本项目依赖**的 python）：

```json
{
  "mcpServers": {
    "qq-cu": {
      "command": "C:\\...\\python.exe",
      "args": ["D:\\Psyche\\Sealdice-AIChat\\pc-agent-demo-cu\\qq-mcp.py"],
      "env": {
        "QQ_AGENT_HOME": "D:\\Psyche\\Sealdice-AIChat\\pc-agent-demo-cu",
        "QQ_MCP_CLIENT": "workbuddy",
        "QQ_MCP_TOKEN": "<用 --gen-token 生成，只显示一次>"
      }
    }
  }
}
```

### 多客户端凭据（2026-10-21 加固）

一个 server 会被多个 agent 同时接（WorkBuddy / Codex / Claude Code…）。
共用一个无鉴权进程，等于「任何一个 agent 都能以你的身份发 QQ 消息」。所以：

```bash
python qq-mcp.py --gen-token workbuddy --allow qq_health,qq_read_recent
python qq-mcp.py --gen-token codex --force     # 轮换：旧凭据随即失效
python qq-mcp.py --selftest                    # 离线自检（24 项，不碰 QQ）
```

`--gen-token` 会把凭据写进 `config.json` 的 `mcp.clients`，**明文只打印这一次**，
盘上只存 sha256；同时输出可直接粘贴的 env 片段。

| 情形 | 行为 |
|---|---|
| `clients` 为空 | 不校验（旧配置照常能跑），但 `initialize` 回报 `auth=open`，不静默 |
| `clients` 非空 | 每次 `tools/call` 严格校验 |
| `allow` 键不写 | 全部允许 |
| `allow` 为空列表 `[]` | **全部禁止**（fail-closed） |
| `allow` 为 `["*"]` | 全部允许 |
| 撤销 | `enabled` 改 false 或删条目，**下一次调用即生效**，不用重启客户端 |

审计：每次 `tools/call` 一行 JSONL 到 `logs/mcp-audit.jsonl`（已被 `.gitignore` 覆盖），
含 `client / tool / ok / code / ms / token_fp`，参数里的 `text`、`task` 默认只留前 40 字 + 长度
（`mcp.audit.text_preview_chars`：`0` 不记位置、负数记全文）。
审计写失败只落 stderr，**绝不影响调用本身**。

- 8 个工具：`qq_health / qq_list_sessions / qq_open_chat / qq_read_recent /
  qq_screenshot / qq_send_text / qq_run_task / qq_ask_server`
- qq-cu 的 JSON 信封**原样透传**（含错误码 E-QQ-*/E-CU-*），失败映射 MCP `isError`
- 壳自身错误码：E-MCP-001 子进程超时（`QQ_MCP_TIMEOUT_<工具大写名>` 可调）/
  E-MCP-002 拉起失败 / E-MCP-003 stdout 无信封 /
  **E-MCP-004 凭据不通过** / **E-MCP-005 要求凭据但一个都没配**
- 想让壳转调 exe：设环境变量 `QQ_CU_EXE` 指向 qq-cu.exe
- 自检：`python test_mcp.py`（34 项，不碰 QQ）

## 输出契约

- stdout 输出 **JSON 信封**（缺省即是；`--human` 切人话）：
  - 成功 `{"ok": true, "tool": "...", "result"/"answer": ...}`
  - 失败 `{"ok": false, "error": {"code", "detail", "ctx"}}`
  - `run` 额外带 `"usage_steps"` 与 `"steps"`（完整 trace）
- 退出码：**0** 成功 / **1** 动作失败（细节看 JSON）/ **2** 配置参数错
- `--json` / `--human` 放在子命令前后都可以（`qq-cu health --json` ✅）

## 命令示例

```powershell
# 委托式：一步完成任务（hosted 全自主发送）
qq-cu.exe run --task "给「测试目标A」发一句『在吗』" --json

# 工具式：调用方 agent 自己编排
qq-cu.exe health --json
qq-cu.exe sessions --json
qq-cu.exe open --name "测试目标A" --json

# 服务端大脑（P1）：生成回复交给 ECS；--text 可重复构成聚合批
qq-cu.exe ask --text "在吗" --qq <小号QQ号> --channel r4 --json
qq-cu.exe read --limit 10 --json
qq-cu.exe send --text "你好" --json
```

## 安全模型（不随调用方变化）

安全闸收在**执行面**（cu/gate.py，A1 拍板）：CLI / MCP / Brain 三条路径同一收口，名单唯一来源 = 本地 config.json（可用 `qq-cu allow` 管理）。

| 闸 | 键 | 留空（默认） | 非空 |
| --- | --- | --- | --- |
| 目标闸（open/send） | `cu.open_chat_allow` | hosted：**fail-closed**（不发不开）；attach：放行（确认锁兜底） | 两面 open_chat / send_text 仅名单内（发送前探当前会话标题，探不到也拒） |
| 读取闸（read/shot） | `cu.read_allow` | **B1 方便优先**：全可读 | **B2 安全优先**：仅名单内会话可读/可截屏；list_sessions 永不拦（只暴露会话名） |
| 确认锁（发送） | 执行面内建 | attach 面：非交互终端一律拒绝，交互终端逐条 y/n；**无预授权通道** | — |
| run 入口闸 | 同上名单 | 名单为空 = run 直接拒绝执行（fail-closed） | Brain 预检 + 执行面硬闸双层 |

名单管理（真名只落本机 config.json，不入库）：

```powershell
qq-cu allow list  --list open          # 看目标闸名单（open/read/attach 三份）
qq-cu allow add   --name "测试目标A" --list open
qq-cu allow remove --name "测试群B" --list open
```

| 执行面 | 发送策略 |
| --- | --- |
| `--mode hosted`（默认） | 独立桌面小号，**全自主发送**（用户已授权），但目标必须在 `open_chat_allow` 名单内 |
| `--mode attach` | 附着主号，**永远 fail-closed**：非交互终端直接拒绝（E-CU-004 信封），交互终端逐条 y/n。**不提供预授权通道** |

- `run --mode attach` 在 agent shell（非交互 stdin）里被确认回调拒绝 → 任务失败而不是误发

## 前置条件

- `config.json` 里有 DeepSeek Key（`run` 需要；六原语只读不需要 Key）
- hosted：小号 QQ 已在隐藏桌面登录（`python host_setup.py start` / `status`）
- attach：本机 QQ 已登录主号且窗口未收进托盘

## 相关工具

| 工具 | 用途 |
| --- | --- |
| `host_setup.py` | hosted 小号的 start / qr / status / stop |
| `test_live_brain.py` | 真机联调 harness（attach 逐条确认、trace 打印更详细） |
| `qq-cu.py` | 本文：正式 CLI 入口（F7 打包 exe 的目标形态） |
