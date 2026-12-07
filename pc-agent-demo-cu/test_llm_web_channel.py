# -*- coding: utf-8 -*-
"""
test_llm_web_channel.py —— 陪伴通道（LLMClient → /api/chat/stream/web）离线自测

背景：2026-12-07 通道统一（ai-web-page/docs/companion-channel-refactor-2026-12-07.md）。
QQ 不再走 relay 的 /v1/chat/completions 透传，改调 Web/桌面端共用的
/api/chat/stream/web。这里离线验证：

    1. URL 构造（含生产旧配置 /v1 后缀兼容、尾斜杠）
    2. payload 形状：尾部 user 提取（镜像 _server_texts）、client_time、
       conversation_id 有则带 / 无则不带、stream=True、Bearer 头
    3. SSE 拼接：conv/delta/done；未知事件忽略；坏帧忽略；stopped 终止
    4. conv 持久化与回带：首帧落 store → save → 重载仍在 → 下轮 payload 带上；
       done 兜底持久化；reset 清空后不再带
    5. HTTP 分类：401/403→004（带掩码）、404/400→005、422→013、429→006、5xx→007
    6. 连接异常分类：002/003/012（与旧通道同口径）
    7. 断流：迭代中 ChunkedEncodingError/ConnectionError/ReadTimeout → E-LLM-014，
       半截内容不返回；流尽无 done → E-LLM-014
    8. 无 scope / 无 conv_store（selftest、replay 路径）不持久化也能跑

全部离线：requests.post 替身，不碰网络、不碰 QQ。

运行：
    python test_llm_web_channel.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

TMP = tempfile.mkdtemp(prefix="qqagent-webchan-")
os.environ["QQ_AGENT_HOME"] = TMP

import agent                       # noqa: E402
import error_codes as EC           # noqa: E402
import requests                    # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {name}")
    else:
        FAIL += 1
        print(f"FAIL  {name}  {detail}")


def section(title: str) -> None:
    print(f"\n== {title} ==")


def make_cfg(home: str, api_base: str = "https://aligera.website",
             key: str = "sk-test-12345678") -> dict:
    return {
        "llm": {"api_base": api_base, "api_key": key, "api_key_file": "",
                "channel": "companion",
                "model": "deepseek-flash", "timeout_seconds": 5,
                "system_prompt": "SP"},
        "chat": {"max_history_entries": 40, "min_llm_interval_seconds": 0},
        "persist": {"enabled": True, "save_interval_seconds": 0,
                    "file": os.path.join(home, "state", "conversations.json")},
    }


def make_store(home: str) -> "agent.ConversationStore":
    return agent.ConversationStore(make_cfg(home))


def sse(obj: dict) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False)


def ok_lines(conv: str = "c-1", text: str = "收到") -> list[str]:
    return [
        sse({"type": "conv", "conversation_id": conv, "turn_id": "t-1", "mode": "chat"}),
        sse({"type": "delta", "content": text}),
        sse({"type": "done", "conversation_id": conv, "turn_id": "t-1",
             "truncated": False, "stopped": False}),
    ]


class FakeResp:
    """requests.Response 替身：status/text/iter_lines/close/json。"""

    def __init__(self, status=200, lines=None, text="", raise_after=None, payload=None):
        self.status_code = status
        self.text = text
        self.encoding = None
        self._lines = list(lines or [])
        self._raise_after = raise_after   # 迭代完这些行后抛的异常（模拟断流）
        self._payload = payload           # openai 通道的 JSON 响应体
        self.closed = False

    def iter_lines(self, decode_unicode=False):
        for ln in self._lines:
            yield ln
        if self._raise_after is not None:
            raise self._raise_after

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload

    def close(self):
        self.closed = True


class PostStub:
    def __init__(self, resp=None, exc=None):
        self.resp = resp
        self.exc = exc
        self.calls: list[tuple] = []

    def __call__(self, url, **kw):
        self.calls.append((url, kw))
        if self.exc is not None:
            raise self.exc
        return self.resp


def run_chat(client, messages, scope=None, resp=None, exc=None):
    """装替身跑一次 chat()，返回 (reply, AppError|None, stub)。"""
    stub = PostStub(resp=resp, exc=exc)
    orig = agent.requests.post
    agent.requests.post = stub
    try:
        reply = client.chat(messages, scope=scope)
        return reply, None, stub
    except EC.AppError as e:
        return None, e, stub
    finally:
        agent.requests.post = orig


# ---------------------------------------------------------------- §1 URL
section("§1 URL 构造")
c = agent.LLMClient(make_cfg(os.path.join(TMP, "u1")))
check("标准地址", c.url == "https://aligera.website/api/chat/stream/web", c.url)
c = agent.LLMClient(make_cfg(os.path.join(TMP, "u2"),
                             api_base="https://aligera.website/v1"))
check("生产旧配置 /v1 后缀被剥掉",
      c.url == "https://aligera.website/api/chat/stream/web", c.url)
c = agent.LLMClient(make_cfg(os.path.join(TMP, "u3"),
                             api_base="https://aligera.website/"))
check("尾斜杠归一", c.url == "https://aligera.website/api/chat/stream/web", c.url)

# ---------------------------------------------------------------- §1b 默认 openai
section("§1b 默认通道 = 通用 openai（独立项目行为不变）")


def openai_cfg(api_base="https://api.deepseek.com", channel=None):
    cfg = make_cfg(os.path.join(TMP, "oa"), api_base=api_base)
    if channel is None:
        cfg["llm"].pop("channel", None)     # 缺省 = 不写 channel
    else:
        cfg["llm"]["channel"] = channel
    return cfg


c = agent.LLMClient(openai_cfg())
check("缺省 channel → openai", c.channel == "openai", c.channel)
check("缺省 url = /chat/completions",
      c.url == "https://api.deepseek.com/chat/completions", c.url)
c = agent.LLMClient(openai_cfg(channel="openai"))
check("显式 openai url = /chat/completions",
      c.url == "https://api.deepseek.com/chat/completions", c.url)
c = agent.LLMClient(openai_cfg(api_base="https://api.deepseek.com/v1"))
check("openai 不剥 /v1（保留通用兼容写法）",
      c.url == "https://api.deepseek.com/v1/chat/completions", c.url)

# openai 功能：上行 model/messages/temperature/max_tokens/stream=False，解析 choices
oa_client = agent.LLMClient(openai_cfg())
reply, err, stub = run_chat(
    oa_client, [{"role": "system", "content": "SP"}, {"role": "user", "content": "hi"}],
    resp=FakeResp(payload={"choices": [{"message": {"content": "  收到  "}}]}))
check("openai 正常 JSON → 解析 choices 并 strip",
      err is None and reply == "收到", f"{err} {reply!r}")
url, kw = stub.calls[0]
payload = kw["json"]
check("openai url = /chat/completions", url.endswith("/chat/completions"), url)
check("openai 上行 model/messages/temperature/max_tokens",
      all(k in payload for k in ("model", "messages", "temperature", "max_tokens")),
      str(payload))
check("openai stream=False", kw.get("stream") is False, str(kw.get("stream")))
check("openai timeout 是标量", kw.get("timeout") == 5.0, str(kw.get("timeout")))
check("openai 不上行 message/client_time/conversation_id",
      not any(k in payload for k in ("message", "client_time", "conversation_id")),
      str(payload))
# 无 choices → E-LLM-008
_, err, _ = run_chat(oa_client, [{"role": "user", "content": "hi"}],
                     resp=FakeResp(payload={"choices": []}))
check("openai 无 choices → E-LLM-008",
      err is not None and err.code == "E-LLM-008", str(err)[:120])
# 非法 JSON → E-LLM-008
_, err, _ = run_chat(oa_client, [{"role": "user", "content": "hi"}],
                     resp=FakeResp(text="not json"))
check("openai 响应非 JSON → E-LLM-008",
      err is not None and err.code == "E-LLM-008", str(err)[:120])

# ---------------------------------------------------------------- §2 payload
section("§2 payload 形状与尾部 user 提取")
home2 = os.path.join(TMP, "p1")
store = make_store(home2)
client = agent.LLMClient(make_cfg(home2), conv_store=store)
msgs = [
    {"role": "system", "content": "SP"},
    {"role": "user", "content": "旧问题"},
    {"role": "assistant", "content": "旧回复"},
    {"role": "user", "content": "在吗"},
    {"role": "user", "content": "你在干嘛"},
]
reply, err, stub = run_chat(client, msgs, scope="private:10001",
                            resp=FakeResp(lines=ok_lines(text="在的")))
check("正常流返回拼接正文", err is None and reply == "在的", f"{err} {reply!r}")
url, kw = stub.calls[0]
payload = kw["json"]
check("只取最后一条 assistant 之后的 user，按序换行拼接",
      payload["message"] == "在吗\n你在干嘛", str(payload))
check("client_time 是带时区的 ISO 秒级时间",
      isinstance(payload.get("client_time"), str) and "T" in payload["client_time"]
      and ("+" in payload["client_time"] or payload["client_time"].endswith("Z")),
      str(payload.get("client_time")))
check("store 无 conv 时不带 conversation_id", "conversation_id" not in payload, str(payload))
check("stream=True", kw.get("stream") is True, str(kw.get("stream")))
check("timeout 是 (连接, 读取) 二元组", kw.get("timeout") == (5.0, 5.0), str(kw.get("timeout")))
check("Bearer 鉴权头", kw["headers"]["Authorization"] == "Bearer sk-test-12345678",
      str(kw["headers"]))
check("不再上行 model/temperature/max_tokens/messages",
      not any(k in payload for k in ("model", "temperature", "max_tokens", "messages")),
      str(payload))

# ---------------------------------------------------------------- §3 conv 持久化
section("§3 conv 持久化与回带")
check("conv 帧立即写入 store",
      store.server_conversation_id("private:10001") == "c-1",
      store.server_conversation_id("private:10001"))
store.save(force=True)
fp = os.path.join(store.dir, store._scope_file("private:10001"))
row = json.load(open(fp, encoding="utf-8"))
check("档案文件里有 server_conv", row.get("server_conv") == "c-1", str(row.get("server_conv")))
store2 = make_store(home2)          # 模拟重启：从盘上重载
check("重载后 conv 仍在", store2.server_conversation_id("private:10001") == "c-1")
client2 = agent.LLMClient(make_cfg(home2), conv_store=store2)
_, err, stub = run_chat(client2, [{"role": "user", "content": "又是我"}],
                        scope="private:10001", resp=FakeResp(lines=ok_lines(conv="c-1")))
check("下一轮 payload 回带 conversation_id",
      err is None and stub.calls[0][1]["json"].get("conversation_id") == "c-1",
      str(stub.calls[0][1]["json"]))

# done 兜底：没有 conv 帧，done 里带 conversation_id
home3 = os.path.join(TMP, "p2")
store3 = make_store(home3)
client3 = agent.LLMClient(make_cfg(home3), conv_store=store3)
lines = [sse({"type": "delta", "content": "嗯"}),
         sse({"type": "done", "conversation_id": "c-fallback", "turn_id": "t"})]
_, err, _ = run_chat(client3, [{"role": "user", "content": "hi"}],
                     scope="private:20002", resp=FakeResp(lines=lines))
check("conv 帧缺失时 done 兜底持久化",
      err is None and store3.server_conversation_id("private:20002") == "c-fallback")

# reset 清空 → 不再带
store3.set_server_conversation_id("private:20002", "")
check("清空后读取为空", store3.server_conversation_id("private:20002") == "")
_, err, stub = run_chat(client3, [{"role": "user", "content": "重新开始"}],
                        scope="private:20002", resp=FakeResp(lines=ok_lines(conv="c-new")))
check("清空后 payload 不带 conversation_id",
      err is None and "conversation_id" not in stub.calls[0][1]["json"])
check("新 conv 帧重新写入", store3.server_conversation_id("private:20002") == "c-new")

# ---------------------------------------------------------------- §4 SSE 细节
section("§4 SSE 细节：未知事件 / 坏帧 / stopped / 空行")
home4 = os.path.join(TMP, "p3")
client4 = agent.LLMClient(make_cfg(home4))     # 无 conv_store
lines = [
    ": keep-alive 注释行",
    "",
    sse({"type": "mode", "mode": "learn"}),
    "data: {坏 JSON",
    sse(["不是字典"]),
    sse({"type": "tool", "name": "x"}),
    sse({"type": "conv", "conversation_id": "c-4", "turn_id": "t", "mode": "chat"}),
    sse({"type": "delta", "content": "第一句"}),
    sse({"type": "assistant_emotion", "emotion": "happy"}),
    sse({"type": "delta", "content": "第二句"}),
    sse({"type": "stopped", "turn_id": "t"}),
    sse({"type": "delta", "content": "不该被收到"}),
]
reply, err, _ = run_chat(client4, [{"role": "user", "content": "hi"}],
                         resp=FakeResp(lines=lines))
check("坏帧/未知事件忽略，正文只拼 delta",
      err is None and reply == "第一句第二句", f"{err} {reply!r}")
check("stopped 即终止（其后的 delta 不收）", "不该被收到" not in (reply or ""))
check("无 conv_store 时不崩（selftest/replay 路径）", err is None)

# 多段 delta 拼接后 strip
reply, err, _ = run_chat(client4, [{"role": "user", "content": "hi"}],
                         resp=FakeResp(lines=[
                             sse({"type": "delta", "content": "  你好"}),
                             sse({"type": "delta", "content": "呀  "}),
                             sse({"type": "done", "conversation_id": "c-5"})]))
check("拼接后去首尾空白", err is None and reply == "你好呀", f"{err} {reply!r}")

# ---------------------------------------------------------------- §5 HTTP 分类
section("§5 HTTP 状态码分类")
home5 = os.path.join(TMP, "p4")
client5 = agent.LLMClient(make_cfg(home5))
cases = [
    (401, "E-LLM-004"), (403, "E-LLM-004"),
    (404, "E-LLM-005"), (400, "E-LLM-005"),
    (422, "E-LLM-013"), (429, "E-LLM-006"),
    (500, "E-LLM-007"), (503, "E-LLM-007"),
]
for status, want in cases:
    resp = FakeResp(status=status, text=f"err {status}")
    _, err, stub = run_chat(client5, [{"role": "user", "content": "hi"}], resp=resp)
    check(f"{status} → {want}", err is not None and err.code == want,
          str(err)[:120])
    check(f"{status} 响应已关闭", resp.closed)
_, err, _ = run_chat(client5, [{"role": "user", "content": "hi"}],
                     resp=FakeResp(status=401, text="bad key"))
check("401 现场带密钥掩码", err is not None and "本次所用密钥(掩码)" in err.context,
      str(getattr(err, "context", {})))
_, err, _ = run_chat(client5, [{"role": "user", "content": "hi"}],
                     resp=FakeResp(status=422, text="String should have at most 8000 characters"))
check("422 detail 保留服务端回显",
      err is not None and "8000" in err.detail_text and err.context.get("HTTP") == 422,
      str(getattr(err, "detail_text", "")))

# ---------------------------------------------------------------- §6 连接异常
section("§6 连接异常分类（与旧通道同口径）")
exc_cases = [
    (requests.exceptions.ConnectionError("dns"), "E-LLM-002"),
    (requests.exceptions.SSLError("tls"), "E-LLM-002"),
    (requests.exceptions.ProxyError("proxy"), "E-LLM-002"),
    (requests.exceptions.ConnectTimeout("connect"), "E-LLM-003"),
    (requests.exceptions.ReadTimeout("read"), "E-LLM-003"),
    (ValueError("完全无关"), "E-LLM-012"),
]
for exc, want in exc_cases:
    _, err, _ = run_chat(client5, [{"role": "user", "content": "hi"}], exc=exc)
    check(f"{type(exc).__name__} → {want}", err is not None and err.code == want,
          str(err)[:120])

# 无密钥
cfg_nok = make_cfg(os.path.join(TMP, "p5"), key="")
client_nok = agent.LLMClient(cfg_nok)
_, err, stub = run_chat(client_nok, [{"role": "user", "content": "hi"}],
                        resp=FakeResp(lines=ok_lines()))
check("无密钥 → E-LLM-001 且不发请求",
      err is not None and err.code == "E-LLM-001" and not stub.calls, str(err)[:120])

# ---------------------------------------------------------------- §7 断流
section("§7 断流与无 done（E-LLM-014，半截不发送）")
partial = [sse({"type": "conv", "conversation_id": "c-7", "turn_id": "t"}),
           sse({"type": "delta", "content": "半截回复"})]
for exc in (requests.exceptions.ChunkedEncodingError("peer closed"),
            requests.exceptions.ConnectionError("reset"),
            requests.exceptions.ReadTimeout("idle")):
    resp = FakeResp(lines=partial, raise_after=exc)
    reply, err, _ = run_chat(client5, [{"role": "user", "content": "hi"}],
                             scope="private:30003", resp=resp)
    check(f"迭代中 {type(exc).__name__} → E-LLM-014",
          err is not None and err.code == "E-LLM-014", str(err)[:120])
    check(f"{type(exc).__name__} 半截内容不返回", reply is None)
    check(f"{type(exc).__name__} 现场带已收字数",
          err is not None and err.context.get("已收字数") == 4,
          str(getattr(err, "context", {})))
    check(f"{type(exc).__name__} 响应已关闭", resp.closed)
home7 = os.path.join(TMP, "p6")
store7 = make_store(home7)
client7 = agent.LLMClient(make_cfg(home7), conv_store=store7)
_, err, _ = run_chat(client7, [{"role": "user", "content": "hi"}],
                     scope="private:30003",
                     resp=FakeResp(lines=partial,
                                   raise_after=requests.exceptions.ConnectionError("reset")))
check("断流前 conv 帧已落 store",
      err is not None and store7.server_conversation_id("private:30003") == "c-7")

resp = FakeResp(lines=partial)      # 流正常结束但没有 done
reply, err, _ = run_chat(client5, [{"role": "user", "content": "hi"}], resp=resp)
check("流尽无 done → E-LLM-014", err is not None and err.code == "E-LLM-014", str(err)[:120])
check("流尽无 done 半截不返回", reply is None)
check("流尽无 done 响应已关闭", resp.closed)

# ---------------------------------------------------------------- §8 目录自检
section("§8 新错误码目录完整性")
check("E-LLM-013/014 已入目录且自检通过",
      "E-LLM-013" in EC.CATALOG and "E-LLM-014" in EC.CATALOG and not EC.audit(),
      str(EC.audit())[:200])

print(f"\n{'=' * 40}\n通过 {PASS} / 失败 {FAIL}")
sys.exit(1 if FAIL else 0)