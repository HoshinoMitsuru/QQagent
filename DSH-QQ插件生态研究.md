# QQ 接入 DSH 的插件生态：可迁移到本项目的工程经验

> 研究时间：2026-10-21　｜　研究对象：GitHub 上把 QQ 接到 DeepSeek Harness（dsh）的插件
> ｜　对照基线：`pc-agent-demo-r4`（三树同源代码以 r4 为准，差异处单独标注）

---

## 0. 结论

**一、生态里没有和我们同路线的项目。** 31 个仓库全部走协议（腾讯官方 Bot API，或 NapCat/OneBot），
没有一个像我们这样用 UIAutomation 操作本机 QQ 客户端。所以能搬的不是架构，是**工程纪律**。

**二、真正值钱的是三样制度**，不是功能：
事故档案（每个真实失败记一条）、检查器必须带反向对照、文档里的数字必须由脚本从实跑输出读取。

**三、顺手实测出本项目四个现存问题**，都不是假想，都复现了：

| 编号 | 问题 | 实测结果 | 优先级 |
|---|---|---|---|
| D1 | `.bat` 工作区行尾是 LF，且没有 `.gitattributes` | LF 版脚本被 cmd 吃掉字符，实测崩坏 | P0 |
| D2 | `QQ_AGENT_HOME` 填坏路径会让程序起不来 | `FileNotFoundError WinError 3` / `OSError WinError 123` | P0 |
| D3 | 文档里的测试数无闸，已漂移 | 文档 571，实跑 660，差 89 | P1 |
| D4 | 回复超 500 字直接截断 | 代码实证，非实测崩坏 | P2 |

---

## 1. 研究范围与方法

| 项 | 位置 |
|---|---|
| 检索 | GitHub Search API，关键词 `dsh-plugin-qq` / `qq dsh` / `deepseek-harness qq` |
| 命中 | 31 个仓库（`dsh-plugin-qq` 全集） |
| 深读 | 6 个（按 star、描述信息量、与桌面场景的相关度筛选），浅克隆全部源码 |
| 许可 | 深读的均为 MIT |
| 时间窗 | 生态起于 2026-08-13（dsh v0.1 发布），最新提交 2026-10-21 |

深读清单：

| 仓库 | star | 路线 | 为什么选它 |
|---|---|---|---|
| `xcisxc29/dsh-qq-plugin` | 33 | 腾讯官方 Bot API | 唯一带事故档案 + 4 个常设检查器 + 8k 行自检的项目；场景是"手机遥控这台电脑"，与我们的桌面场景重叠 |
| `TomoyoNatsume/dsh-qq-bridge` | 16 | NapCat/OneBot + 官方 Bot 双路径 | 第二热，双通道抽象 |
| `std-microblock/orange-bot` | 5 | Koishi 桥 + dsh 插件 | 分层最完整（bot/store/tools/stickers/prompts 分离），但含大图，浅克隆失败，只读了文件树 |
| `zjlljx123/dsh-qqbot` | 2 | NapCat/OneBot v11 | 极少数带测试（bridge/protobuf/nng/e2e）的项目，且带 ASR |
| `Chr1sut1na/dsh-qqbot-guard` | 1 | 策略层 | 工具收窄 + 注意力闸，与我们的 GatedExecutor 同类 |
| `sayasaikou/saya-qqbot` | 1 | 官方 Bot + 自研记忆插件 | 跨会话记忆 + 识图工具链 + 部署细节，踩坑记录最实在 |

---

## 2. 生态全景

| 路线 | 代表 | 传输 | 会话模型 | 与我们的关系 |
|---|---|---|---|---|
| 腾讯官方 Bot API | `xcisxc29/dsh-qq-plugin`、`saya-qqbot`、`23bear/dsh-plugin-qq-bot` | `api.bot.qq.com`，扫码创建机器人，无需公网 IP | 一个 QQ 对话映射多个 agent 会话，`/new` `/list` `/switch` | **不同路线**。它没有登录态风险，但有被动回复窗口限制；我们没有窗口限制，但有账号风控 |
| NapCat / OneBot 协议端 | `TomoyoNatsume/dsh-qq-bridge`、`zjlljx123/dsh-qqbot`、`arrow1031/dsh-qq-bot` | 本地起 NapCat，OneBot v11 WS | 一 QQ 聊天一个 agent session | **不同路线**，但"会话映射"这一层的设计可直接对照 |
| 多平台 IM 桥 | `173787247/dsh-wsl-im`、`hzhz314159/openclaw-dsh-bridge`、`yunhuantian/dsh-connector` | 飞书/企微/钉钉/QQ 统一抽象 | 按 channel+peer 建会话 | 传输层抽象，参考价值有限 |
| 策略层 | `Chr1sut1na/dsh-qqbot-guard` | 挂在官方 Bot 插件之上 | 不改传输 | **可迁移**：工具收窄与注意力判定 |
| 周边 | `sq8161/dsh-qq-notify`、`condaThinker/dsh-image-inline`、`cheesewoo/dsh-qqbot-dafeiyu` | —— | —— | 单点功能，价值低 |

一句话：**这个生态解决的是"怎么把消息送进 agent"，我们解决的是"怎么在没有协议的前提下读写一个真实客户端"。**
前者是通道问题，后者是设备问题。所以功能层面几乎没有可抄的，工程层面可抄的很多。

---

## 3. 最值得迁移的七条（前三条最重要）

### 3.1 事故档案：每个真实失败记一条，并写清"为什么没被测出来"

`xcisxc29/dsh-qq-plugin` 的 `docs/POSTMORTEM.md` 有 7 条，格式固定：
症状 / 根因 / 为什么没测出来 / 修复 / 教训 / 复现成本。

我把 7 条逐条映射到我们踩过的坑：

| 他们的编号 | 他们的事故 | 我们对应的坑 | 判断 |
|---|---|---|---|
| 001 | `readFile` 从 `node:fs` 导入（回调版），`await` 得到 undefined，异常被 catch 当成"文件不存在"，回复静默丢弃 | `m.get(k) or 5` 把合法值 0 吞掉；`agent_defaults()` 返回模块级对象本体被就地改写 | 同一族：**错误被降级成缺省值** |
| 002 | 凭据记录的 `kind` 写了非法值，导致宿主整个起不来；恢复按钮连带禁用了无关插件 | 写坏共享配置文件无自校验 | 同一族：**共享文件写入前不校验** |
| 003 | 未处理的 rejection / 定时器同步抛出 → 宿主致命 | 宿主启动失败 rc=2 无人收尾 | 同一族：**脱离 await 链的异常没人接** |
| 004 | 客户端插件顶层作用域被所有插件共享，`const PREFIX` 撞车 → 整个应用起不来 | `hostagent.py` 里两个同名 `_find_all_by`，后定义者静默覆盖 | **完全同构**：命名空间共享 + 静默覆盖 |
| 005 | 忘了 import 一个常量，带附件的消息整条被丢弃，表现为三个互不相干的症状 | 我们已用"扫源码统计顶层 def 重名"守门 | 同一族，**我们已有对应防线** |
| 006 | 工具名与另一插件撞车，某功能"从头到尾没生效过"，只留一行 ERROR | 同上（同名覆盖） | 同一族 |
| 007 | 参数传下去了但从没人用，功能"看起来在工作" | "连续对话设了 0 却 30 分钟后自己退了"（`or 1800` 兜底） | **完全同构**：接口存在、调用发生、作用没发生 |

**结论：七条里六条与我们踩过的坑同构。** 这不是巧合，是这类系统的通病：静默失败、共享命名空间、假承诺。

值得抄的不是位置，是**制度**：把每次真机踩坑写成固定格式的一条，尤其是 **"为什么没被测出来"** 这一栏。
我们目前的事故记述散在 `技术核实文档.md` 与 `.workbuddy/memory/*.md` 里，没有统一入口，也没有这一栏。

### 3.2 检查器必须带反向对照

对方的原话，值得原样抄进我们的测试规范：

> 每个检查器都带反向对照：它必须能抓住它为之而写的那次故障，抓不住就判定为不可信并以非零码退出。
> **一个永远报「通过」的检查器，比没有检查器更糟——它让人以为已经验过了。**

我们的现状：16 个 `test_*.py` 全部是正向断言（正确的输入 → 期望的输出），
**没有一个验证"把 bug 放回去，这套测试会不会红"**。

他们为此写了 `tools/check-unbound.mjs`，并且自己踩了三个坑（假阴性最危险：第一版把调用实参当成参数绑定，
对它本该抓的 bug 报了通过），最后做了双向对照才收工。

落地建议：不必给 16 套都加，挑三个"守门闸"加 `--mutate` 自检：
`test_errors.py` 的"无码失败"扫描、`test_paths.py` 的防误采用、`test_ui.py` 的配置键比对。

### 3.3 文档里的数字必须从实跑输出读，不能手写

对方的 `tools/check-doc-counts.mjs` 从三个测试套件的实际输出里读数字，和 README/RELEASING 里写的比，
对不上就 CI 失败并点名是哪个文件。

我们正好有这个病，而且现在就在漂：

| 套件 | 文档写 | 实跑 |
|---|---|---|
| `test_errors.py` | 252 | **257** |
| `test_ui.py` | 104 | **131** |
| `test_text_port.py` | 104 | **143** |
| `test_discovery.py` | 43 | **61** |
| `reply_queue.py --selftest` | 68 | 68 |
| **合计** | **571** | **660** |

差 89 项（15.6%）。`技术核实文档.md` 里有 4 处写死 571，其中一处还是汇报用的口径
（"73 条错误码 + 反假诊断 + 571 项测试"）。这类数字一旦对外讲，就是可被当场证伪的。

### 3.4 坏输入永远只是"没生效"，绝不能是"起不来"

对方的 `lib/paths.js` 把这个当铁律写在函数注释里：

> 所以这里的铁律是：**坏路径永远只是"没生效"，绝不是"起不来"**。
> 校验不过就回落到默认位置，并留下一条能被看见的理由。

而且它补了一条我们自己没想到的：**回落目标也必须真的建出来并写一次**。
他们的审计发现 `resolveWorkspaceDir` 的契约是"永不抛"，于是它可以返回一个**不存在**的路径，
调用方拿到之后才发现——"到这里'回落目标一定可用'才是真不变量"。

我们在这一点上做对了一半，另一半是坏的（见 D2）：

| 我们已有的 | 我们缺的 |
|---|---|
| `app/paths.py: _writable()` 是真写探针，不是 `os.access` | `resolve_data_dir()` 的**环境变量分支没有异常兜底** |
| `_has_our_config()` 防误采用别人的 config.json | 回落失败时不会有"理由"，因为直接抛了 |
| `DATA_DIR_REASON` 给每条决策留了理由，且在 UI 与诊断报告里都显示（`app/web/index.html`、`app/diagnose.py`） | 环境变量填坏时，这个理由根本来不及产生 |

对比一下：他们的 `resolveWorkspaceDir` 返回 `{path, fellBack, reason}`，永不抛；
我们的 `resolve_data_dir()` 返回 `(path, reason)`，**结构一样，但环境变量那条分支会抛**。

### 3.5 单一事实源：加一项设置 = 加一行

对方的 `lib/settings.js` 只有一张 `SETTINGS_SCHEMA`，每项一个校验器 + 一个 default，
加载归一、落盘、设置页快照、往返测试全部由它派生。理由写得很直白：

> 纯 JS 没有编译器能拦住"加了设置却忘了加校验器"，所以 `verify.mjs` 里有一条断言：
> schema 的键集、"运行时此刻实际持有"的键集、以及**真正写到盘上**的键集必须是同一个集合——
> 那条断言就是我们没有的那个编译器。

（微信版踩过：三份手抄名单各改各的，加设置时漏掉一份就静默丢字段，而且每次写盘把丢失持久化了。）

我们对应的是 `agent.py: DEFAULTS` + `app/settings.py` 的副本，靠 `test_ui.py` 的比对闸兜。
**这条我们已经有等价物，不必重做。** 可以加强的一点是把断言从"两处相等"扩到"三处"：
DEFAULTS 的键集、settings.py 的键集、以及**实际落盘 config.json 出现的键集**。

### 3.6 平台限流的真实量级，以及"参数要有出处"

`saya-qqbot` 的 README 把平台约束摆在最前面（社区自述，非官方文档原文）：

> 群聊被动回复窗口 5 分钟 / 5 次，单聊 60 分钟 / 4 次；发消息要求 WebSocket 在线。

这是官方 Bot 路线的硬约束，**不适用于我们的个人号 UIA 路线**（我们的约束是账号风控，不是平台配额）。
但它暴露了我们一个短板：`agent.py` 里 `queue.max_replies_per_minute = 12`、`min_interval_seconds = 5.0`
是**自估的经验值**，文档里没有写清"这两个数是怎么来的"。

`reply_queue.py` 的注释已经诚实地写了"调大之前请先读《并发能力评估与优化方向.md》§9.5：
对个人号，C=28 意味着每分钟约 28 条，几乎必然触发风控"——这已经比对方强。
建议只是补齐一句：**这两个数没有任何平台依据，是保守估值**，避免后来人当成硬规则。

### 3.7 部署细节里两条可以直接抄的（`saya-qqbot` 实测）

> 计划任务脚本**必须纯 ASCII**（PS 5.1 按 ANSI 读无 BOM 的 UTF-8）
> `.cmd` 包装器**必须 CRLF**（裸 LF 会让 cmd 吃掉下一行首字符）

第二条正是我们 D1 的病根，而且他们给出了**机制解释**（吃掉首字符），
和我们实测到的 `SET` → `T_PY` 完全吻合。

第一条值得自查：我们的仓库里有中文注释（`build.bat` 的头部注释就是纯英文，写着
"keep this file ASCII-only"，说明这个坑早就知道并规避了；但 `run_ui.bat` 的注释是中文）。
`.bat` 里的中文注释在 OEM 代码页下会乱码，虽然不影响执行（注释行），但一旦出现在 `echo` 里就会显示成乱码。

---

## 4. 对表：我们已经有的，不要重复造

| 能力 | 对方实现 | 我们的实现 | 判断 |
|---|---|---|---|
| 待发队列 | `lib/pending.js`：上限 50 条、6 小时过期、补发排在回答之前、文件不存在时丢弃不重试 | `reply_queue.py: ReplyQueue`：风控预算、静默窗硬上限、定稿冻结、late 桶、落盘恢复、失败降权 | **我们更细**。唯一可补：队列没有条数上限与 TTL，理论上可无限堆积 |
| 长回复 | `lib/reply-limit.js`：超阈值**不截断**，转 `.md` 文件发回 | `agent.py: DEFAULTS["chat"]["max_reply_chars"]=500`，超过**截断**并报 `E-LLM-010` | **我们更差**（见 D4） |
| 路径解析 | `lib/paths.js`：三级回退 + 永不抛 + 回落目标也验证 | `app/paths.py`：五级回退 + 写探针 + 防误采用 + 决策理由 | 我们更强，**但环境变量分支会抛** |
| 设置单一来源 | `SETTINGS_SCHEMA` + 键集三处一致断言 | `DEFAULTS` + `settings.py` 副本 + `test_ui.py` 比对闸 | 等价，可加强到三处 |
| 命名冲突 | `check-cross-plugin.mjs`（客户端作用域 + 工具名） | 扫源码统计顶层 `def` 重名 | 等价 |
| 事故档案 | `docs/POSTMORTEM.md` 7 条，含"为什么没测出来" | 散落在技术文档与 memory 里 | **我们缺** |
| 检查器自检 | 每个检查器带反向对照，抓不住就判不可信 | 无 | **我们缺** |
| 文档数字 | `check-doc-counts.mjs` 从实跑输出读 | 手写，已漂移 | **我们缺** |
| 引用消息当上下文 | QQ `msg_elements` 直接给被引正文 | UIA 路线读不到引用结构 | 路线限制，不可移植 |
| 语音转写 | 服务端给 `asr_refer_text` | QQ 客户端自己会显示"语音转文字"（若用户开启） | 不可移植，需另想 |

---

## 5. 实测发现（四个，均可复现）

### D1 · `.bat` 工作区行尾不统一，且无 `.gitattributes`（P0）

**事实**：

| 文件 | CR / LF 计数 | 行尾 |
|---|---|---|
| `pc-agent-demo-r4/build.bat` | 0 / 192 | LF-only |
| `pc-agent-demo-cu/build.bat` | 0 / 192 | LF-only |
| `pc-agent-demo-cu/build-cu.bat` | 0 / 77 | LF-only |
| `pc-agent-demo-vm/build.bat` | 0 / 140 | LF-only |
| `pc-agent-demo-vm/run_ui.bat` | 0 / 25 | **LF-only** |
| `pc-agent-demo-r4/run_ui.bat` | 34 / 34 | CRLF（正常） |
| `pc-agent-demo-cu/run_ui.bat` | 34 / 34 | CRLF（正常） |

`git ls-files --eol` 显示索引里是 `i/lf`（正常），工作区是 `w/lf` —— 问题在工作区。
仓库**没有 `.gitattributes`**，`core.autocrlf=true`，所以工作区行尾取决于"文件是怎么落到盘上的"：
重新检出会转 CRLF，脚本改写/补丁写入则保持 LF。这就是同一个文件在三棵树里行尾不同的原因。

**实测**（把 `vm/run_ui.bat` 的最后一行换成 `echo RESULT_PY=[%PY%]`，其余不动）：

```
=== LF-only ===
'...T_PY' 不是内部或外部命令
'LEVEL' 不是内部或外部命令
'o' 不是内部或外部命令
（系统找不到文件 / 请按任意键继续）
=== CRLF ===
RESULT_PY=[python]
```

机制和他们说的一致：cmd 在 LF-only 下解析多行括号块时会吃掉行首字符，
`set "PY=..."` 变成 `T_PY`，`%ERRORLEVEL%` 变成 `LEVEL`。

**影响面**：`vm/run_ui.bat` 现在就坏（含 `if exist (... ) else (...)` 括号块）。
三棵树的 `build.bat` 是 LF-only，且 `r4/build.bat` 含 37 处括号、4 个标签，**风险面更大**，
但"是否已经踩中"未实测（真跑会触发一次完整构建）。按机制推断：只要走到括号块或标签就会坏。

**修法**：加 `.gitattributes`（`*.bat text eol=crlf`、`*.sh text eol=lf`），
`git add --renormalize .` 后重新检出，再加一条检查器。

### D2 · 坏 `QQ_AGENT_HOME` 让程序起不来（P0）

**事实**（子进程隔离实测，仅 import 就失败）：

| 输入 | 结果 |
|---|---|
| 不设环境变量 | `IMPORT_OK`，`data_dir = pc-agent-demo-r4`，理由"exe 所在目录里已有 config.json（便携模式）" |
| `QQ_AGENT_HOME=Z:\qqagent-should-not-exist` | `IMPORT_FAILED FileNotFoundError [WinError 3] 系统找不到指定的路径。: 'Z:\\'` |
| `QQ_AGENT_HOME=C:\qq*agent?bad<>|` | `IMPORT_FAILED OSError [WinError 123] 文件名、目录名或卷标语法不正确。: 'C:\\qq*agent?bad<>|'` |

**根因**：`app/paths.py: resolve_data_dir()` 的环境变量分支直接 `os.makedirs(path, exist_ok=True)`，
无 try/except；而 `DATA_DIR, DATA_DIR_REASON = resolve_data_dir()` 是**模块级执行**，
所以任何 `import app.paths` 的入口都会在 import 期炸掉，界面、宿主、CLI 全部起不来。
错误信息指向盘符，**不会提到这是 `QQ_AGENT_HOME` 造成的**。

这正是对方那条铁律要防的场景，且我们的失败半径更大：他们是"插件起不来"，
我们是"整个程序起不来"。

### D3 · 文档里的测试数已漂移 89 项（P1）

见 §3.3 表格。5 套里 4 套对不上，合计 571 → 660。

### D4 · 回复超 500 字直接截断（P2）

**事实**：`agent.py` 的 `DEFAULTS["chat"]["max_reply_chars"] = 500`，
`_prepare` 路径里 `if len(reply) > limit:` → 截断 + 报 `E-LLM-010`。

对比 `reply-limit.js: planReply()` 的语义：

| limit | 对方行为 | 我们 |
|---|---|---|
| `<= 0` | 不限制 | 不适用 |
| 超限 | 先发一句 caption，正文写 `.md` 当附件发，**不截断** | 截断，回复后半段丢失 |

500 字对 QQ 单条消息偏保守（QQ 自身可容纳数千字）。截断意味着稍长的回答会被砍在半句上。
**但这不一定该照搬**：我们走 UIA 粘贴长文本，长文本的粘贴耗时与触发风控的概率都要实测。
所以这条给的是"值得评估"，不是"直接改"。

---

## 6. 建议改动清单

| 编号 | 优先级 | 改什么 | 锚点 | 验收 |
|---|---|---|---|---|
| A1 | P0 | 加 `.gitattributes`，`.bat` 强制 CRLF；`git add --renormalize` 后重新检出 | 仓库根 | 三树 `*.bat` 的 `CR == LF`；`git ls-files --eol` 工作区为 `w/crlf` |
| A2 | P0 | 新增行尾检查器，且带反向对照（把某个 bat 改成 LF 必须报错） | 建议 `tools/check_eol.py` | 正常 0 退出；人为改坏 1 退出并点名文件 |
| A3 | P0 | `resolve_data_dir()` 环境变量分支加兜底：不可用则记原因并回落，绝不抛 | `app/paths.py: resolve_data_dir()` | 注入 `QQ_AGENT_HOME=Z:\x` 仍能启动，`DATA_DIR_REASON` 写明"环境变量不可用，已回落" |
| A4 | P1 | 新增 `tools/check_doc_counts.py`：从实跑输出读断言数，与文档里的数字比对 | 仓库根 `tools/` | 文档改为占位符或自动生成；数字不符时非零退出 |
| A5 | P1 | 建立 `POSTMORTEM.md`，固定六栏（症状/根因/为何没测出/修复/教训/复现成本），先补写已知的 8 条 | 仓库根 | 至少覆盖 `or 1800`、同名函数覆盖、路径分叉、行尾、DPI、登录按钮、残留僵死、数据目录 |
| A6 | P1 | 给三个守门闸加 `--mutate` 反向对照 | `test_errors.py` / `test_paths.py` / `test_ui.py` | 摘掉被保护的那行代码后，测试必须转红 |
| A7 | P2 | 评估长回复降级：不截断，改为"摘要 + 完整位置落盘"或"分条发送" | `agent.py: DEFAULTS["chat"]["max_reply_chars"]` | 需先实测 UIA 粘贴 3000 字的耗时与稳定性 |
| A8 | P2 | 给 `reply_queue` 的待发队列加条数上限与 TTL | `reply_queue.py: ReplyQueue.dump_state()` | 上限触发时丢最旧并计数，与 `pending.js` 同语义 |
| A9 | P2 | 配置注释里标明风控参数是经验估值、无平台依据 | `agent.py: DEFAULTS["queue"]` | 文档与代码注释一致 |

A1 与 A2 是同一件事的两半：**声明式契约 + 检查器**。只加 `.gitattributes` 不加重检，
下次仍会有人用脚本写文件绕过检出；只加检查器不加 `.gitattributes`，每次检出都会重新变红。

---

## 7. 不建议照搬的

| 做法 | 出处 | 为什么不要 |
|---|---|---|
| 默认 `danger-full-access`（不询问直接执行） | `xcisxc29/dsh-qq-plugin` 的 `permissionPreset` 默认值 | 他们的理由是"权限提示会发到手机，任务就卡在那里等你"。我们的场景是本人坐在电脑前，`GatedExecutor` 的三名单是资产，不该退化 |
| fail-open 的策略层 | `Chr1sut1na/dsh-qqbot-guard` 自述"上游改名会静默失效且不报错" | 对安全闸，fail-open 等于没有闸。我们的 `GatedExecutor` 在 hosted 空名单时是 fail-closed，**这一点我们是对的** |
| "未认证机器人仅管理员可用，所以不需要白名单" | `xcisxc29/dsh-qq-plugin` 安全章节 | 官方 Bot 的隔离由平台保证；我们是本机客户端，没有这层保证，白名单不能省 |
| 把 `notify` 做成跨会话默认可推 | 同上 `allowCrossSessionNotify` 默认开 | 我们回复的目标是"当前会话"，跨会话推送一旦有 bug 就是发错人 |

---

## 8. 复现方式

```bash
# D1 行尾
cd <仓库根目录>
for f in pc-agent-demo-*/build*.bat pc-agent-demo-*/run_ui.bat; do
  printf "%-45s CR=%s LF=%s\n" "$f" "$(tr -cd '\r' <"$f" | wc -c)" "$(tr -cd '\n' <"$f" | wc -c)"
done
git ls-files --eol pc-agent-demo-r4/build.bat pc-agent-demo-vm/run_ui.bat

# D2 坏路径（子进程隔离，不污染当前环境）
QQ_AGENT_HOME='Z:\nope' "$PY" -c "import sys;sys.path.insert(0,r'pc-agent-demo-r4');import app.paths"

# D3 测试数
cd pc-agent-demo-r4
"$PY" -X utf8 test_errors.py     | tail -3
"$PY" -X utf8 test_ui.py         | tail -3
"$PY" -X utf8 test_text_port.py  | tail -3
"$PY" -X utf8 test_discovery.py  | tail -3
"$PY" -X utf8 reply_queue.py --selftest | tail -3
```

`$PY` 取 `%USERPROFILE%\.workbuddy\binaries\python\envs\default\Scripts\python.exe`
（本机 bash 里的裸 `python` 缺 uiautomation，会让 `test_ui` 假报失败）。

---

## 9. 数据来源

| 位置 | 出处 |
|---|---|
| 31 个仓库清单、star、推送时间 | GitHub Search API，`q=dsh-plugin-qq`，2026-10-21 |
| 事故档案 7 条 | `xcisxc29/dsh-qq-plugin`，`docs/POSTMORTEM.md` |
| 检查器反向对照、文档数字闸 | 同上，`README.md` 的「开发」与「常设检查器」两节 |
| 路径铁律、回落目标验证 | 同上，`lib/paths.js` 的 `resolveWorkspaceDir` / `ensureUsable` |
| 长回复降级语义 | 同上，`lib/reply-limit.js` 的 `planReply` |
| 队列上限与 TTL | 同上，`lib/pending.js` 的 `PENDING_QUEUE_LIMIT` / `PENDING_MAX_AGE_MS` |
| 工具收窄、注意力闸 | `Chr1sut1na/dsh-qqbot-guard`，`index.mjs`、`patches/attention-gate/attention-gate.js` |
| 平台限流数字、CRLF/ASCII 部署坑、三条"静默不加载" | `sayasaikou/saya-qqbot`，`README.md` |

外部结论均标注了出处仓库与文件；凡是我自己的推断（例如"`build.bat` 大概也会坏"）都写明了是推断而非实测。

