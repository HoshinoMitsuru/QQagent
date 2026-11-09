# -*- coding: utf-8 -*-
"""
qq-mcp.py —— MCP 薄壳：把 qq-cu 六原语 + run/ask 包成 MCP server（stdio）

## 定位（2026-09-26 拍板：A+A）

- 手写 stdio JSON-RPC 子集（initialize / ping / tools/list / tools/call），
  **零新依赖**；不引入官方 mcp SDK（pydantic 依赖链不值当）。
- 本进程只做协议翻译，**绝不碰 UIA**：每次 tools/call 派一次性
  `<python> qq-cu.py <子命令>` 子进程（承「宿主进程里不要提前碰 UIA」铁律，
  UIA 坏状态随子进程退出消失），解析 JSON 信封后包成 MCP tool result。
- 交付形态：**源码直跑**。宿主（WorkBuddy / Claude Code）mcp.json 里配：

      "qq-cu": {
        "command": "<python.exe 全路径>",
        "args": ["D:\\...\\pc-agent-demo-cu\\qq-mcp.py"],
        "env": { "QQ_AGENT_HOME": "D:\\...\\pc-agent-demo-cu" }
      }

  注意：command 指向的 python 必须装了本项目依赖（psutil / uiautomation…）。
  想让壳转调 qq-cu.exe 而不是源码，设环境变量 QQ_CU_EXE 指向 exe 即可。

## 协议注意

- stdout 只准出协议帧（单行 JSON，无内嵌换行）；日志/诊断全走 stderr。
- 请求/响应按 id 配对；通知（无 id）不应答。
- qq-cu 的输出契约（{"ok", tool, result/answer/error} JSON 信封）原样透传，
  失败信封映射为 MCP 的 isError=true，错误码（E-QQ-*/E-CU-*）不翻译。

## 壳自身的错误码（仅在壳层失败时出现，正常失败来自子进程信封）

- E-MCP-001 子进程超时（可用环境变量 QQ_MCP_TIMEOUT_<工具大写名> 覆盖秒数）
- E-MCP-002 子进程拉起失败（python 路径不对 / 依赖缺失等）
- E-MCP-003 子进程 stdout 里找不到 JSON 信封（参数错/崩溃，stderr 附在 ctx）
- E-MCP-004 客户端凭据不通过（未提供 / 名字未知 / 已停用 / token 不匹配 / 无权调用该工具）
- E-MCP-005 服务端要求凭据但一个都没配（mcp.require_token=true 且 mcp.clients 为空）

## 多客户端凭据与审计（2026-10-21 加固）

一个 MCP server 会被多个 agent 同时接（WorkBuddy / Codex / Claude Code…），
共用一个无鉴权的进程等于「任何一个 agent 都能以你的身份发 QQ 消息」。所以：

- **凭据**：`config.json` 的 `mcp.clients[]`，每项 `{name, token_sha256, allow, enabled}`。
  **只存 sha256，不存明文**；明文只在 `--gen-token` 那一刻打印一次。
- **撤销**：删条目或 `enabled=false`，**下一次 tools/call 即生效**（每次调用重读配置，
  不缓存凭据），不需要重启客户端。
- **兼容**：`clients` 为空时不校验（旧 mcp.json 照常能跑），但审计里记 `anonymous`，
  且 `initialize` 的 `serverInfo.auth` 会显示 `open` —— 让"没加固"这件事**看得见**。
- **审计**：每次 tools/call 一行 JSONL，含 client / tool / ok / code / 耗时 / 脱敏后的参数。
  写失败只写 stderr，**绝不影响调用本身**。

CLI：

    python qq-mcp.py --gen-token workbuddy [--allow qq_health,qq_read_recent] [--force]
    python qq-mcp.py --selftest
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "qq-cu-mcp", "version": "1.0.0"}

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

# 每个工具的子进程超时（秒）；run 是完整任务循环，给最宽。
_DEFAULT_TIMEOUTS = {
    "qq_health": 90,
    "qq_list_sessions": 90,
    "qq_open_chat": 120,
    "qq_read_recent": 120,
    "qq_screenshot": 120,
    "qq_send_text": 120,
    "qq_run_task": 900,
    "qq_ask_server": 180,
}

# ---------------------------------------------------------------------------
# 工具定义（name 映射 qq-cu 子命令；schema 供宿主 agent 自文档）
# ---------------------------------------------------------------------------

_MODE_PROP = {
    "mode": {
        "type": "string",
        "enum": ["hosted", "attach"],
        "default": "hosted",
        "description": "执行面：hosted=隐藏桌面小号（全自主发送）；"
                       "attach=附着主号（fail-closed，非交互终端拒绝发送）",
    }
}


def _tooldefs() -> list[dict]:
    return [
        {
            "name": "qq_health",
            "description": "执行面体检：QQ 是否可操作、当前打开的会话等（只读）",
            "inputSchema": {"type": "object", "properties": dict(_MODE_PROP)},
        },
        {
            "name": "qq_list_sessions",
            "description": "读 QQ 会话列表（只读）",
            "inputSchema": {"type": "object", "properties": dict(_MODE_PROP)},
        },
        {
            "name": "qq_open_chat",
            "description": "打开指定会话（按名称或列表序号）。发送前必须先 open。"
                           "受目标闸 cu.open_chat_allow 约束：名单外/无授权书时拒绝（E-CU-004）",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "会话名（昵称/群名）"},
                    "index": {"type": "integer", "description": "会话列表序号（name 为空时用）"},
                    **_MODE_PROP,
                },
            },
        },
        {
            "name": "qq_read_recent",
            "description": "读当前会话最近 N 条消息（先 open 再 read）。"
                           "受读取闸 cu.read_allow 约束：非空=仅名单内会话可读（安全优先）；"
                           "留空=全可读（方便优先）",
            "inputSchema": {
                "type": "object",
                "properties": {"limit": {"type": "integer", "default": 12}, **_MODE_PROP},
            },
        },
        {
            "name": "qq_screenshot",
            "description": "抓当前 QQ 窗口截图，返回落盘路径。"
                           "受读取闸 cu.read_allow 约束（同 qq_read_recent）",
            "inputSchema": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "截图落盘路径（缺省进 state/）"},
                               **_MODE_PROP},
            },
        },
        {
            "name": "qq_send_text",
            "description": "向当前会话发送文本（先 open）。attach 面 fail-closed："
                           "非交互终端直接拒绝；hosted 面受目标闸 open_chat_allow 约束"
                           "（名单外拒绝，名单为空=fail-closed）。名单管理：qq-cu allow",
            "inputSchema": {
                "type": "object",
                "properties": {"text": {"type": "string"}, **_MODE_PROP},
                "required": ["text"],
            },
        },
        {
            "name": "qq_run_task",
            "description": "委托式：把整个任务（如『给XX发一句在吗』）交给 CU 内置 "
                           "Brain 走工具循环，返回完整 trace。需要 DeepSeek Key",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task": {"type": "string"},
                    "max_steps": {"type": "integer", "description": "覆盖 cu.max_steps"},
                    **_MODE_PROP,
                },
                "required": ["task"],
            },
        },
        {
            "name": "qq_ask_server",
            "description": "服务端大脑（纯 HTTP，不碰 QQ 执行面）：把用户消息交给 "
                           "ai-web-page /api/qq/agent 生成回复文本",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "array", "items": {"type": "string"},
                             "description": "用户消息，按时间序；多条构成聚合批"},
                    "qq": {"type": "string", "description": "小号 QQ 号"},
                    "scope": {"type": "string", "enum": ["private", "group"], "default": "private"},
                    "group_id": {"type": "string"},
                    "channel": {"type": "string", "enum": ["r4", "sealdice"], "default": "r4"},
                },
                "required": ["text"],
            },
        },
    ]


# ---------------------------------------------------------------------------
# 子进程调用（一次性，UIA 全在子进程里）
# ---------------------------------------------------------------------------

def _cli_base() -> list[str]:
    exe = os.environ.get("QQ_CU_EXE", "").strip()
    if exe:
        return [exe]
    return [sys.executable, os.path.join(HERE, "qq-cu.py")]


def _child_env() -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"  # 防 cp936 把中文信封弄花
    return env


def _timeout(tool: str) -> float:
    raw = os.environ.get(f"QQ_MCP_TIMEOUT_{tool.upper()}", "")
    try:
        return float(raw) if raw else float(_DEFAULT_TIMEOUTS[tool])
    except ValueError:
        return float(_DEFAULT_TIMEOUTS[tool])


def _build_args(tool: str, a: dict) -> list[str]:
    """MCP 工具名+参数 → qq-cu 子命令行。"""
    mode = a.get("mode") or "hosted"
    if tool == "qq_health":
        return ["health", "--mode", mode]
    if tool == "qq_list_sessions":
        return ["sessions", "--mode", mode]
    if tool == "qq_open_chat":
        args = ["open", "--mode", mode]
        if a.get("name"):
            args += ["--name", str(a["name"])]
        if a.get("index") is not None:
            args += ["--index", str(a["index"])]
        return args
    if tool == "qq_read_recent":
        return ["read", "--mode", mode, "--limit", str(int(a.get("limit") or 12))]
    if tool == "qq_screenshot":
        args = ["shot", "--mode", mode]
        if a.get("path"):
            args += ["--path", str(a["path"])]
        return args
    if tool == "qq_send_text":
        return ["send", "--mode", mode, "--text", str(a.get("text", ""))]
    if tool == "qq_run_task":
        args = ["run", "--mode", mode, "--task", str(a.get("task", ""))]
        if a.get("max_steps"):
            args += ["--max-steps", str(int(a["max_steps"]))]
        return args
    if tool == "qq_ask_server":
        args = ["ask"]
        for t in a.get("text") or []:
            args += ["--text", str(t)]
        if a.get("qq"):
            args += ["--qq", str(a["qq"])]
        if a.get("scope"):
            args += ["--scope", str(a["scope"])]
        if a.get("group_id"):
            args += ["--group-id", str(a["group_id"])]
        if a.get("channel"):
            args += ["--channel", str(a["channel"])]
        return args
    raise KeyError(tool)


def _extract_envelope(stdout: str) -> dict | None:
    """从子进程 stdout 里找 JSON 信封。

    真实 stdout 可能是「agent 日志行 + 多行缩进 JSON 信封」混合
    （2026-09-26 实测：E-CFG-005 日志块在信封前面）。所以不能只试
    整块或单行——从每个 '{' 起点（从后往前）尝试解析到串尾，
    第一個能解析且含 ok 键的 dict 即信封。"""
    s = stdout or ""
    starts = [i for i, ch in enumerate(s) if ch == "{"]
    for i in reversed(starts):
        try:
            obj = json.loads(s[i:])
        except Exception:
            continue
        if isinstance(obj, dict) and "ok" in obj:
            return obj
    return None


def call_tool(tool: str, arguments: dict) -> dict:
    """派一次性子进程执行 qq-cu 子命令，返回透传的 JSON 信封。"""
    try:
        args = _build_args(tool, arguments or {})
    except KeyError:
        return {"ok": False, "error": {"code": "E-MCP-003",
                                       "detail": f"未知工具：{tool}", "ctx": {}}}
    try:
        proc = subprocess.run(
            _cli_base() + args, cwd=HERE, capture_output=True,
            encoding="utf-8", errors="replace",
            timeout=_timeout(tool), creationflags=_NO_WINDOW,
            env=_child_env(),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": {
            "code": "E-MCP-001",
            "detail": f"子进程超时（>{_timeout(tool):.0f}s）：{tool}",
            "ctx": {"tool": tool,
                    "hint": f"可设环境变量 QQ_MCP_TIMEOUT_{tool.upper()} 调大"}}}
    except OSError as exc:
        return {"ok": False, "error": {
            "code": "E-MCP-002",
            "detail": f"子进程拉起失败：{exc}",
            "ctx": {"cmd": _cli_base(),
                    "hint": "mcp.json 的 command 必须指向装了项目依赖的 python"
                            "（或设 QQ_CU_EXE 指向 qq-cu.exe）"}}}
    env = _extract_envelope(proc.stdout or "")
    if env is None:
        return {"ok": False, "error": {
            "code": "E-MCP-003",
            "detail": "子进程 stdout 里没有 JSON 信封",
            "ctx": {"rc": proc.returncode, "tool": tool,
                    "stderr_tail": (proc.stderr or "")[-500:]}}}
    return env


# ---------------------------------------------------------------------------
# 多客户端凭据与审计（2026-10-21）
#
# 三条不变量，改动时不要破坏：
#   1. clients 非空 = 严格校验；为空 = 兼容放行，但身份记 anonymous 且 initialize 报 auth=open。
#   2. 盘上只有 sha256，没有明文；撤销靠 enabled=false / 删条目，下一次调用即生效。
#   3. 审计写失败只落 stderr，绝不影响调用本身。
# ---------------------------------------------------------------------------

AUDIT_DEFAULT_MAX_BYTES = 4 * 1024 * 1024
AUDIT_DEFAULT_PREVIEW = 40
# 需要脱敏的参数字段：这些是「用户原话」，日志里不该整段留存。
_TEXTY_FIELDS = ("text", "task")

# 仅供 --selftest 改指向；生产路径永远走 _config_path() 的解析。
_CONFIG_OVERRIDE = ""


def _config_path() -> str:
    """config.json 的唯一解析。

    只做两档：`QQ_AGENT_HOME` → 本源文件所在目录。
    这与 `app/paths.py: resolve_data_dir()` 的前两档逐字一致，但**刻意不 import app.paths**——
    那个模块在 import 期就会改 `os.environ[QQ_AGENT_HOME]`，而本文件要把环境原样传给子进程，
    多一次写入就会改变子进程解析到的数据目录。
    """
    if _CONFIG_OVERRIDE:
        return _CONFIG_OVERRIDE
    env = (os.environ.get("QQ_AGENT_HOME") or "").strip()
    if env:
        return os.path.join(env, "config.json")
    return os.path.join(HERE, "config.json")


def _load_config() -> dict:
    """读 config.json。读不出就返回空 dict —— 调用方一律按「没配置」处理。"""
    try:
        with open(_config_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _mcp_section(cfg: dict) -> dict:
    sec = cfg.get("mcp")
    return sec if isinstance(sec, dict) else {}


def _clients(cfg: dict) -> list[dict]:
    raw = _mcp_section(cfg).get("clients")
    if not isinstance(raw, list):
        return []
    return [c for c in raw if isinstance(c, dict) and str(c.get("name") or "").strip()]


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _err(code: str, detail: str, ctx: dict | None = None) -> dict:
    return {"ok": False, "error": {"code": code, "detail": detail, "ctx": ctx or {}}}


def authorize(cfg: dict, tool: str, client: str, token: str) -> dict | None:
    """判定这次调用是否放行。放行返回 None，否则返回错误信封。

    纯函数（不读 env、不碰磁盘），所以 --selftest 能把整个判定矩阵跑一遍。

    `allow` 的语义必须记牢，三种写法结果完全不同：
        键不存在    → 全部允许（新客户端默认不惊扰）
        []          → 全部禁止（显式收紧，fail-closed）
        ["*"]       → 全部允许
        其它列表    → 白名单
    """
    clients = _clients(cfg)
    if not clients:
        if _mcp_section(cfg).get("require_token") is True:
            return _err("E-MCP-005",
                        "服务端要求凭据，但 mcp.clients 是空的",
                        {"hint": "跑 python qq-mcp.py --gen-token <名字>，"
                                 "或把 mcp.require_token 设回 false"})
        return None

    if not client or not token:
        return _err("E-MCP-004", "未提供客户端凭据",
                    {"hint": "在客户端的 mcp 配置里设 env：QQ_MCP_CLIENT 与 QQ_MCP_TOKEN；"
                             "凭据用 python qq-mcp.py --gen-token <名字> 生成"})

    hit = next((c for c in clients if str(c.get("name")).strip() == client), None)
    if hit is None:
        return _err("E-MCP-004", f"未知客户端：{client}",
                    {"known": [str(c.get("name")).strip() for c in clients]})
    if hit.get("enabled") is False:
        return _err("E-MCP-004", f"客户端 {client} 已停用", {"client": client})

    want = str(hit.get("token_sha256") or "").strip().lower()
    got = _sha256_hex(token)
    # 定长比较，避免按字节提前返回泄露前缀。
    if not want or not hmac.compare_digest(want, got):
        return _err("E-MCP-004", "凭据不匹配",
                    {"client": client, "token_fp": got[:8]})

    allow = hit.get("allow")
    if isinstance(allow, list):
        if len(allow) == 0:
            return _err("E-MCP-004", f"客户端 {client} 的 allow 为空列表（显式全禁）",
                        {"client": client, "allow": []})
        if "*" not in allow and tool not in allow:
            return _err("E-MCP-004", f"客户端 {client} 无权调用 {tool}",
                        {"client": client, "allow": [str(x) for x in allow]})
    return None


def _auth_mode(cfg: dict) -> str:
    """给 initialize 用的粗粒度状态：required / open。"""
    if _clients(cfg):
        return "required"
    return "required" if _mcp_section(cfg).get("require_token") is True else "open"


def _preview(value: str, limit: int) -> str:
    """limit: >0 取前 N 字；0 不留位置；<0 全文。"""
    if limit < 0:
        return value
    if limit == 0:
        return ""
    return value[:limit] + ("…" if len(value) > limit else "")


def redact_args(args: dict, limit: int) -> dict:
    """审计用的参数脱敏：用户原话只留预览 + 长度，其余字段原样保留。"""
    out: dict = {}
    for key, value in (args or {}).items():
        if key in _TEXTY_FIELDS:
            if isinstance(value, str):
                out[key] = _preview(value, limit)
                out[f"{key}_len"] = len(value)
            elif isinstance(value, list):
                joined = " / ".join(str(x) for x in value)
                out[key] = _preview(joined, limit)
                out[f"{key}_len"] = len(joined)
            else:
                out[key] = value
        else:
            out[key] = value
    return out


def audit_record(cfg: dict, tool: str, args: dict, res: dict,
                 ms: int, client: str, token: str) -> dict:
    """组装一条审计记录（纯函数）。"""
    sec = _mcp_section(cfg)
    audit = sec.get("audit") if isinstance(sec.get("audit"), dict) else {}
    try:
        limit = int(audit.get("text_preview_chars", AUDIT_DEFAULT_PREVIEW))
    except (TypeError, ValueError):
        limit = AUDIT_DEFAULT_PREVIEW
    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "client": client or "anonymous",
        "tool": tool,
        "ok": bool(res.get("ok")),
        "ms": ms,
        "args": redact_args(args, limit),
    }
    if token:
        rec["token_fp"] = _sha256_hex(token)[:8]
    err = res.get("error")
    if isinstance(err, dict):
        rec["code"] = err.get("code")
        rec["detail"] = str(err.get("detail") or "")[:200]
    return rec


def write_audit(cfg: dict, record: dict) -> None:
    """追加一行审计。**永不抛**：这是旁路，不能因为它坏掉而让调用失败。"""
    try:
        sec = _mcp_section(cfg)
        audit = sec.get("audit") if isinstance(sec.get("audit"), dict) else {}
        if audit.get("enabled") is False:
            return
        path = str(audit.get("path") or "").strip()
        if not path:
            path = os.path.join(os.path.dirname(_config_path()), "logs", "mcp-audit.jsonl")
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        line = json.dumps(record, ensure_ascii=False) + "\n"
        try:
            cap = int(audit.get("max_bytes", AUDIT_DEFAULT_MAX_BYTES))
        except (TypeError, ValueError):
            cap = AUDIT_DEFAULT_MAX_BYTES
        if cap > 0:
            try:
                if os.path.getsize(path) + len(line.encode("utf-8")) > cap:
                    shutil.move(path, path + ".1")
            except FileNotFoundError:
                pass
        with open(path, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception as exc:                      # noqa: BLE001 - 旁路一律吞
        sys.stderr.write(f"[qq-mcp] 审计写入失败（不影响调用）：{exc}\n")
        sys.stderr.flush()


# ---------------------------------------------------------------------------
# CLI：生成凭据 / 自检
# ---------------------------------------------------------------------------

def _write_config(cfg: dict) -> None:
    """回写 config.json：先备份，再按 2 空格缩进重写（位置不丢，含 _xxx说明 键）。"""
    path = _config_path()
    try:
        shutil.copy2(path, path + ".bak")
    except OSError:
        pass
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")


def cmd_gen_token(name: str, allow: list[str] | None, force: bool) -> int:
    """生成一个客户端凭据：明文只打印这一次，盘上只留 sha256。"""
    name = (name or "").strip()
    if not name:
        sys.stderr.write("用法：python qq-mcp.py --gen-token <客户端名> "
                         "[--allow qq_health,qq_read_recent] [--force]\n")
        return 2
    cfg = _load_config()
    sec = dict(_mcp_section(cfg))
    clients = [dict(c) for c in _clients(cfg)]

    existing = next((c for c in clients if str(c.get("name")).strip() == name), None)
    if existing is not None and not force:
        sys.stderr.write(f"客户端 {name!r} 已存在。要轮换凭据请加 --force（旧凭据随即失效）。\n")
        return 1

    token = secrets.token_urlsafe(32)
    entry = {
        "name": name,
        "token_sha256": _sha256_hex(token),
        "enabled": True,
    }
    if allow is not None:
        entry["allow"] = allow
    elif existing is not None and "allow" in existing:
        entry["allow"] = existing["allow"]

    if existing is not None:
        clients[clients.index(existing)] = entry
    else:
        clients.append(entry)

    sec["clients"] = clients
    sec.setdefault("require_token", True)
    sec.setdefault("audit", {"enabled": True, "text_preview_chars": AUDIT_DEFAULT_PREVIEW})
    cfg["mcp"] = sec
    _write_config(cfg)

    data_dir = os.path.dirname(_config_path())
    allow_txt = "全部允许" if allow is None else (", ".join(allow) or "全部禁止（空列表）")
    print(f"[ok] 已写入 {_config_path()}")
    print(f"     客户端 {name}，允许工具：{allow_txt}")
    print()
    print("把下面这段放进该客户端的 MCP 配置（明文只出现这一次，请立刻保存）：")
    print()
    print('  "env": {')
    print(f'    "QQ_AGENT_HOME": {json.dumps(data_dir, ensure_ascii=False)},')
    print(f'    "QQ_MCP_CLIENT": {json.dumps(name, ensure_ascii=False)},')
    print(f'    "QQ_MCP_TOKEN": {json.dumps(token, ensure_ascii=False)}')
    print("  }")
    print()
    print("已有客户端需要重启才会读到新的 env。")
    return 0


def cmd_selftest() -> int:
    """离线自检：凭据判定矩阵 + 审计脱敏 + 写失败不打断调用。不碰真配置、不碰 QQ。"""
    global _CONFIG_OVERRIDE
    import tempfile

    passed = failed = 0

    def check(label: str, cond: bool, extra: str = "") -> None:
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"  [PASS] {label}")
        else:
            failed += 1
            print(f"  [FAIL] {label} {extra}")

    tok = "tok-A"
    other = "tok-B"
    sha = _sha256_hex(tok)

    base_cfg = {
        "mcp": {
            "require_token": False,
            "audit": {"enabled": True, "text_preview_chars": 10},
            "clients": [
                {"name": "wb", "token_sha256": sha, "enabled": True},
                {"name": "ro", "token_sha256": sha, "allow": ["qq_health", "qq_read_recent"]},
                {"name": "none", "token_sha256": sha, "allow": []},
                {"name": "off", "token_sha256": sha, "enabled": False},
                {"name": "star", "token_sha256": sha, "allow": ["*"]},
            ],
        }
    }

    print("[1] 兼容模式：clients 为空")
    check("空 clients + require_token=false → 放行",
          authorize({"mcp": {"clients": []}}, "qq_send_text", "", "") is None)
    e = authorize({"mcp": {"require_token": True, "clients": []}}, "qq_send_text", "", "")
    check("空 clients + require_token=true → E-MCP-005",
          bool(e) and e["error"]["code"] == "E-MCP-005", str(e))

    print("[2] 严格模式：凭据本身")
    e = authorize(base_cfg, "qq_send_text", "", "")
    check("不带凭据 → E-MCP-004", bool(e) and e["error"]["code"] == "E-MCP-004")
    e = authorize(base_cfg, "qq_send_text", "nobody", tok)
    check("未知客户端 → 拒绝", bool(e) and "未知客户端" in e["error"]["detail"])
    e = authorize(base_cfg, "qq_send_text", "wb", other)
    check("token 不匹配 → 拒绝", bool(e) and "不匹配" in e["error"]["detail"])
    check("token 正确 → 放行", authorize(base_cfg, "qq_send_text", "wb", tok) is None)
    e = authorize(base_cfg, "qq_send_text", "off", tok)
    check("enabled=false → 拒绝", bool(e) and "停用" in e["error"]["detail"])

    print("[3] 工具级白名单")
    check("白名单内 → 放行", authorize(base_cfg, "qq_health", "ro", tok) is None)
    e = authorize(base_cfg, "qq_send_text", "ro", tok)
    check("白名单外 → 拒绝", bool(e) and "无权调用" in e["error"]["detail"], str(e))
    e = authorize(base_cfg, "qq_health", "none", tok)
    check("allow=[] → 全禁（fail-closed）", bool(e) and "全禁" in e["error"]["detail"], str(e))
    check("allow=[\"*\"] → 全允许", authorize(base_cfg, "qq_send_text", "star", tok) is None)
    check("allow 缺键 → 全允许", authorize(base_cfg, "qq_send_text", "wb", tok) is None)

    print("[4] 审计脱敏")
    rec = audit_record(base_cfg, "qq_send_text",
                       {"text": "一二三四五六七八九十十一", "mode": "hosted"},
                       {"ok": True}, 12, "wb", tok)
    check("text 只留前 10 字并带省略号", rec["args"]["text"] == "一二三四五六七八九十…", rec["args"]["text"])
    check("同时记录原文长度", rec["args"]["text_len"] == 12, str(rec["args"].get("text_len")))
    check("非文本字段原样保留", rec["args"]["mode"] == "hosted")
    check("token 只留 8 位指纹", rec.get("token_fp") == sha[:8], str(rec.get("token_fp")))
    check("成功记录 ok=true 且无 code", rec["ok"] is True and "code" not in rec)
    rec0 = audit_record({"mcp": {"audit": {"text_preview_chars": 0}}}, "qq_send_text",
                        {"text": "秘密"}, {"ok": False, "error": {"code": "E-X", "detail": "d"}},
                        1, "wb", "")
    check("preview=0 → 不留位置只留长度",
          rec0["args"]["text"] == "" and rec0["args"]["text_len"] == 2)
    check("失败记录带 code", rec0.get("code") == "E-X")
    recall = audit_record({"mcp": {"audit": {"text_preview_chars": -1}}}, "qq_ask_server",
                          {"text": ["甲", "乙"]}, {"ok": True}, 1, "wb", "")
    check("preview<0 → 全文，且 list 拼成一行",
          recall["args"]["text"] == "甲 / 乙" and recall["args"]["text_len"] == 5)

    print("[5] 审计落盘与轮转")
    tmp = tempfile.mkdtemp(prefix="qqmcp-audit-")
    cfg_file = os.path.join(tmp, "config.json")
    audit_file = os.path.join(tmp, "logs", "mcp-audit.jsonl")
    with open(cfg_file, "w", encoding="utf-8") as f:
        json.dump({"mcp": {"audit": {"enabled": True, "max_bytes": 400}}}, f)
    _CONFIG_OVERRIDE = cfg_file
    try:
        for i in range(20):
            write_audit({"mcp": {"audit": {"enabled": True, "max_bytes": 400}}},
                        {"ts": "t", "client": "wb", "tool": "qq_health", "ok": True,
                         "ms": i, "args": {}})
        check("审计文件已生成", os.path.isfile(audit_file))
        check("超过上限后发生轮转", os.path.isfile(audit_file + ".1"))
        # 反向对照：关掉开关后不应再写
        before = os.path.getsize(audit_file)
        write_audit({"mcp": {"audit": {"enabled": False}}}, {"ts": "t"})
        check("enabled=false → 不写入", os.path.getsize(audit_file) == before)
        # 反向对照：路径不可写时不能抛
        bad = os.path.join(tmp, "nul", "\x00bad", "a.jsonl")
        ok = True
        try:
            write_audit({"mcp": {"audit": {"path": bad}}}, {"ts": "t"})
        except Exception:
            ok = False
        check("审计路径非法 → 吞掉异常、调用不受影响", ok)
    finally:
        _CONFIG_OVERRIDE = ""

    print()
    print(f"结果：{passed} 通过 / {failed} 失败")
    return 0 if failed == 0 else 1


# ---------------------------------------------------------------------------
# MCP stdio 协议帧处理
# ---------------------------------------------------------------------------

def _result(mid, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": code, "message": message}}


def handle(msg: dict) -> dict | None:
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        client_v = params.get("protocolVersion")
        ver = client_v if isinstance(client_v, str) and client_v else PROTOCOL_VERSION
        cfg = _load_config()
        mode = _auth_mode(cfg)
        info = dict(SERVER_INFO)
        info["auth"] = mode
        # 没加固这件事必须看得见：auth=open 会出现在 serverInfo 里，不是静默的。
        note = ("本服务要求客户端凭据：在 MCP 配置里设 env QQ_MCP_CLIENT 与 QQ_MCP_TOKEN"
                "（凭据用 qq-mcp.py --gen-token 生成）。"
                if mode == "required" else
                "本服务未启用客户端凭据（mcp.clients 为空）：任何能启动它的进程都能发 QQ 消息。")
        return _result(mid, {"protocolVersion": ver,
                             "capabilities": {"tools": {}},
                             "serverInfo": info,
                             "instructions": note})
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "ping":
        return _result(mid, {})
    if method == "tools/list":
        return _result(mid, {"tools": _tooldefs()})
    if method == "tools/call":
        name = params.get("name") or ""
        known = {t["name"] for t in _tooldefs()}
        if name not in known:
            return _error(mid, -32602, f"unknown tool: {name}")
        args = params.get("arguments") or {}
        client = (os.environ.get("QQ_MCP_CLIENT") or "").strip()
        token = os.environ.get("QQ_MCP_TOKEN") or ""
        cfg = _load_config()      # 每次重读：撤销 / 改白名单下一次调用即生效
        t0 = time.monotonic()

        deny = authorize(cfg, name, client, token)
        if deny is not None:
            ms = int((time.monotonic() - t0) * 1000)
            write_audit(cfg, audit_record(cfg, name, args, deny, ms, client, token))
            return _result(mid, {
                "content": [{"type": "text",
                             "text": json.dumps(deny, ensure_ascii=False)}],
                "isError": True,
            })

        try:
            res = call_tool(name, args)
        except Exception as exc:                      # noqa: BLE001
            # 壳层不该有未预期异常；真有也要变成可读信封，并把审计写下去。
            res = _err("E-MCP-003", f"壳层未预期异常：{exc}", {"tool": name})
        ms = int((time.monotonic() - t0) * 1000)
        write_audit(cfg, audit_record(cfg, name, args, res, ms, client, token))
        return _result(mid, {
            "content": [{"type": "text",
                         "text": json.dumps(res, ensure_ascii=False)}],
            "isError": not res.get("ok", False),
        })
    if mid is None:          # 未知通知：不应答
        return None
    return _error(mid, -32601, f"method not found: {method}")


def _send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    # stdout 是协议通道：强制 UTF-8 + 不做换行翻译
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")

    args = list(sys.argv[1:] if argv is None else argv)
    if "--selftest" in args:
        return cmd_selftest()
    if "--gen-token" in args:
        i = args.index("--gen-token")
        name = args[i + 1] if i + 1 < len(args) and not args[i + 1].startswith("--") else ""
        allow = None
        if "--allow" in args:
            j = args.index("--allow")
            raw = args[j + 1] if j + 1 < len(args) else ""
            allow = [x.strip() for x in raw.split(",") if x.strip()]
        return cmd_gen_token(name, allow, "--force" in args)

    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except Exception:
            _send(_error(None, -32700, "parse error"))
            continue
        if isinstance(msg, list):
            _send(_error(None, -32600, "batch requests not supported"))
            continue
        resp = handle(msg)
        if resp is not None:
            _send(resp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
