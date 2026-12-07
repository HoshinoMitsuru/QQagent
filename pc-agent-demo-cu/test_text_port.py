# -*- coding: utf-8 -*-
"""
test_text_port.py — 离线冒烟测试：验证「小清澈3.0.js → PC 端」移植的三项文本能力。

不碰 QQ、不联网、不发送任何消息。跑法：

    python -X utf8 test_text_port.py

覆盖：
    1) 防抖聚合：连发多条 → 合并成一次模型调用；等待时长与插件的自适应算法一致
    2) 调教回插：调教条目立即写入后，被压在缓冲里的更早用户消息仍排在它前面
    3) 上下文持久化：按会话隔离、存档/重载一致、损坏文件不致命
    4) 连续对话：开口即激活、活跃期续期、超时自动退出
    5) 端到端（dry-run）：Agent.step() 只入队，flush() 才结算
    6) 对话内指令解析：`.ai reset` 的各种写法与别名，以及「不是指令」的反例
    7) `.ai reset` 端到端：清上下文 + 退连续对话 + 丢缓冲 + 排回执，且不转发给 AI
    8) 总读取路径：指令在 prepare 里被吃掉时不能撤单（否则回执会一起丢）
    10) 文本写入路径的选择：auto 在独立桌面上必须自己切到窗口消息
    11) 发送重试上限：到上限就撤单，不再无限空转
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import agent as A  # noqa: E402

PASS, FAIL = [], []


def check(name: str, cond: bool, extra: str = "") -> None:
    (PASS if cond else FAIL).append(name)
    print(f"    {'✓' if cond else '✗'} {name}" + (f"   {extra}" if extra else ""))


def make_cfg(tmpdir: str) -> dict:
    """一份完全不联网、状态写到临时目录的配置。"""
    cfg = A._deep_merge(A.DEFAULTS, {
        "persist": {"file": os.path.join(tmpdir, "conversations.json")},
        # 轮转状态也要隔离：它会记「哪些会话建过基线」，
        # 写到真实文件里会污染下一次运行（实测踩过）。
        "discovery": {"state_file": os.path.join(tmpdir, "rotation.json")},
        # 2026-12-07 新增常驻路径白名单闸（空名单 fail-closed）。
        # 这些是本节假 QQ 用到的测试标题，显式授权；闸的拒绝行为由 test_gate.py 覆盖。
        "cu": {"open_chat_allow": [
            "小明", "指令对象", "我方对照对象", "彩排对象",
            "总读取对象", "上限用例", "桌游群", "不存在的人", "早就超限的人"]},
    })
    cfg["llm"]["system_prompt"] = "（测试用 system prompt）"
    return cfg


def new_agent(cfg: dict, tmpdir: str, dry_run: bool = False, title: str = "小明"):
    """
    造一个不碰 QQ、不联网的 Agent：窗口用假的，QQ 号查询也短路掉。

    `title` 建议每个用例各不相同 —— 上下文文件是共用的，标题相同就会串味
    （scope 一样 = 同一个会话）。
    """
    import types
    ag = A.Agent(cfg, dry_run=dry_run)
    ag.qq = FakeQQ(title=title)
    ag._uid_store = types.SimpleNamespace(uin_of=lambda name: "")
    # 待发队列的落盘路径在 agent 里是写死的，测试里改到临时目录
    ag._pending_path = lambda: os.path.join(tmpdir, "pending-replies.json")
    ag.scope = ag.current_scope()
    return ag


# ------------------------------------------------------------------ 1. 防抖聚合
def test_debouncer(cfg: dict) -> None:
    print("\n[1] 防抖聚合（移植自 setupDebounceTimer）")
    d = A.Debouncer(cfg)

    check("默认基础等待 = 5s", d.base == 5000.0)

    t1 = time.time()
    w1 = d.add(A.PendingMessage("小明", "在吗", "k1", 1), "s")
    check("首条进入缓冲", len(d.pending) == 1 and not d.ready)
    # 插件的习惯初值是 lastTime = now-120s → 首条被判为冷启动，turns=1，惩罚 6000*(1-1/4)=4500
    check("首条等待 = 基础 5s + 冷启动 4.5s", abs(w1 - 9.5) < 0.01, f"实测 {w1}s")

    t2 = time.time()
    w2 = d.add(A.PendingMessage("小明", "你在干嘛", "k2", 2), "s")
    check("第二条继续进缓冲", len(d.pending) == 2)
    check("间隔很短 → 冷启动惩罚归零，只等基础 5s", abs(w2 - 5.0) < 0.01, f"实测 {w2}s")
    # 防抖的核心：「收到新消息就清掉旧定时器、从新消息重新起算」
    check("到期时间按最后一条重算（不是叠加）",
          abs((d.due_at - t2) - 5.0) < 0.2 and d.due_at < t1 + 9.5,
          f"due-t2={d.due_at - t2:.2f}s")

    # 习惯性额外停顿：模拟「上一轮间隔 14s」→ (14-5)*0.3 = 2.7s 额外等待（EMA）
    d3 = A.Debouncer(cfg)
    d3._habits["小明"] = {"last_ms": (time.time() - 14.0) * 1000.0, "extra": 0.0, "turns": 0}
    w3 = d3.add(A.PendingMessage("小明", "嗯", "k3", 1), "s")
    check("间隔 14s 的节奏 → 额外等待 2.7s（EMA 0.3）", abs(w3 - 7.7) < 0.2, f"实测 {w3}s")

    batch = d.take()
    check("结算后缓冲清空、位置完整",
          len(batch) == 2 and [p.content for p in batch] == ["在吗", "你在干嘛"])
    check("结算后 ready=False", not d.ready)

    # 关闭防抖 → 立即到期
    cfg_off = A._deep_merge(cfg, {"aggregate": {"enabled": False}})
    d2 = A.Debouncer(cfg_off)
    d2.add(A.PendingMessage("小明", "你好", "k9", 1), "s")
    check("enabled=false 时立即到期", d2.ready)


# ------------------------------------------------------------------ 1b. 两档自适应
def test_adaptive_base(cfg: dict) -> None:
    print("\n[1b] 基础等待两档自适应（连续 3 轮单条 → 2s）")
    d = A.Debouncer(cfg)
    check("初始为常规档 5s", d.current_base("s1") == 5000.0)

    d.note_round("s1", 1)
    d.note_round("s1", 1)
    check("连续 2 轮单条还没降档", d.current_base("s1") == 5000.0)
    check("计数进行中 2/3", d.summary("s1").endswith("2/3）"), d.summary("s1"))

    d.note_round("s1", 1)
    check("第 3 轮单条 → 降到 2s", d.current_base("s1") == 2000.0)
    check("另一个会话不受影响（按会话独立）", d.current_base("s2") == 5000.0)

    # 快档下的实际等待：新用户 + 冷启动 = 2000+4500
    w = d.add(A.PendingMessage("小红", "嗯", "kf", 1), "s1")
    check("快档 + 冷启动 = 6.5s", abs(w - 6.5) < 0.01, f"实测 {w}s")

    d.note_round("s1", 3)
    check("出现 3 条连发 → 回到 5s 且计数归零",
          d.current_base("s1") == 5000.0 and d.summary("s1").endswith("0/3）"), d.summary("s1"))

    d.note_round("s1", 1)
    d.note_round("s1", 1)
    check("重新计数（2/3 而非直接再降档）",
          d.current_base("s1") == 5000.0 and d.summary("s1").endswith("2/3）"), d.summary("s1"))


# ------------------------------------------------------------------ 2. 调教回插
def test_teach_reorder(cfg: dict) -> None:
    print("\n[2] 调教条目的因果回插（push_before_teach）")
    h = A.History(max_entries=40, system_prompt="sp")

    seq_a = h.next_seq()                     # 缓冲里的用户消息先占号
    seq_b = h.next_seq()
    h.push("assistant", "我在这儿呢", source="teach", teach=True)   # 调教立即写入
    h.push_before_teach(min(seq_a, seq_b), "user", "【小明】：在吗\n【小明】：你在干嘛")

    roles = [(it["role"], it["content"][:12]) for it in h._items]
    check("用户消息排在调教条目之前", roles[0][0] == "user", f"{roles}")
    check("调教条目仍在列表里", any(it.get("teach") for it in h._items))
    msgs = h.build_messages()
    check("build_messages 首条是 system", msgs[0]["role"] == "system")
    check("元数据不上行", all(set(m) == {"role", "content"} for m in msgs))

    h2 = A.History(max_entries=40, system_prompt="")
    h2.push("assistant", "教1", teach=True)
    h2.push("assistant", "教2", teach=True)
    check("drop_last_teach 摘的是最后一条", h2.drop_last_teach() == "教2")
    check("clear_teach 返回条数", h2.clear_teach() == 1)

    h3 = A.History(max_entries=3, system_prompt="")
    for i in range(6):
        h3.push("user", f"m{i}")
    check("按条数裁剪保留最近的", [it["content"] for it in h3._items] == ["m3", "m4", "m5"])


# ------------------------------------------------------------------ 3. 持久化
def test_persist(cfg: dict) -> None:
    print("\n[3] 上下文持久化（目录化：每会话一个档案）")
    # 2026-09-28 目录化：persist.file 若是 .json 单文件，派生同名目录；
    # 档案文件名 = scope 里的 Windows 非法字符替换成下划线
    conv_dir = cfg["persist"]["file"][:-len(".json")]
    fp_a = os.path.join(conv_dir, "private_小明.json")     # ":" 非法 → "_"
    fp_b = os.path.join(conv_dir, "group_桌游群.json")
    s1 = A.ConversationStore(cfg)
    check("首次构造即建档目录（且为空）",
          os.path.isdir(conv_dir) and not os.listdir(conv_dir))

    ha = s1.history("private:小明")
    ha.push("user", "你好", source="incoming")
    ha.push("assistant", "嗨～", source="auto")
    s1.history("group:桌游群").push("user", "【小红】：开团吗")
    s1.activate_continuous("private:小明", time.time())
    s1.save(force=True)

    check("档案已落盘（每会话一个文件）",
          os.path.isfile(fp_a) and os.path.isfile(fp_b))
    raw = json.load(open(fp_a, encoding="utf-8"))
    check("档案带 _scope 键", raw.get("_scope") == "private:小明")
    check("两个会话各自独立",
          json.load(open(fp_b, encoding="utf-8")).get("_scope") == "group:桌游群")

    s2 = A.ConversationStore(cfg)
    check("重载后消息条数一致", len(s2.history("private:小明")) == 2)
    check("重载后群会话未串味", len(s2.history("group:桌游群")) == 1)
    check("重载后位置一致",
          s2.history("private:小明")._items[1]["content"] == "嗨～")
    check("重载后 seq 接着涨", s2.history("private:小明").next_seq() == 3)
    check("重载后连续对话仍是激活态",
          s2.is_continuous("private:小明", time.time(), 1800))

    check("forget 能删掉一个会话", s2.forget("group:桌游群"))
    s3 = A.ConversationStore(cfg)
    check("forget 的结果已落盘", "group:桌游群" not in s3._book)
    check("forget 连档案文件一起删了", not os.path.isfile(fp_b))

    # 损坏档案：不崩、自动备份
    with open(fp_a, "w", encoding="utf-8") as f:
        f.write("{ 这不是合法 JSON")
    s4 = A.ConversationStore(cfg)
    check("损坏档案不致命（从空开始）", len(s4._book) == 0)
    check("损坏档案已备份", os.path.isfile(fp_a + ".bad"))


# ------------------------------------------------------------------ 4. 连续对话
def test_continuous(cfg: dict) -> None:
    print("\n[4] 连续对话状态机")
    s = A.ConversationStore(cfg)
    now = time.time()
    check("初始未激活", not s.is_continuous("private:小明", now, 1800))
    s.activate_continuous("private:小明", now)
    check("激活后命中", s.is_continuous("private:小明", now + 10, 1800))
    s.refresh_continuous("private:小明", now + 1000)
    check("续期后超时窗口顺延", s.is_continuous("private:小明", now + 2000, 1800))
    check("超过窗口自动退出", not s.is_continuous("private:小明", now + 1000 + 1801, 1800))
    check("退出后状态已落为 inactive",
          not s._book["private:小明"]["cont"]["active"])
    check("未激活时 refresh 不起作用",
          s.refresh_continuous("private:小明", now) is False)


# ---------------------------------------------------------- 4b. 连续对话常开
def test_continuous_forever(cfg: dict) -> None:
    """
    `timeout_seconds = 0`（或负数）= **常开**：一旦激活就一直保持，
    只有显式 `.ai reset` / 关掉总开关才退出。用途是「打开对话功能后就不想再管」。

    ## 为什么这一节必须存在（这是个已经踩过的坑）

    仓库里既有惯例是「取不到就用 `or <缺省>` 兜底」。而 `0` 在 Python 里是**假值**，
    于是 `cfg["continuous"].get("timeout_seconds") or 1800` 会把用户**认真填的 0**
    悄悄改回 1800 —— 配置看上去生效了，行为却完全没有。这类"假承诺"不会报错，
    只在真机上表现为「设了常开，30 分钟后它自己退出了」。

    所以两层都要钉：
      · 纯函数层 —— `cont_window()` 不许吞 0，`cont_expired()` 不许把 0 当"立刻过期"
      · 状态机层 —— 0 / 负数在 `is_continuous()` 里真的永不超时
    """
    print("\n[4b] 连续对话「常开」（timeout_seconds = 0 / 负数）")

    # --- 纯函数层 ---
    check("cont_window(0) == 0（不被 `or 1800` 吞掉）",
          A.cont_window({"timeout_seconds": 0}) == 0.0)
    check("cont_window(-1) == -1（负数原样透传）",
          A.cont_window({"timeout_seconds": -1}) == -1.0)
    check("cont_window(600) == 600", A.cont_window({"timeout_seconds": 600}) == 600.0)
    check("cont_window({}) 回落 1800", A.cont_window({}) == 1800.0)
    check("cont_window(None) 回落 1800", A.cont_window({"timeout_seconds": None}) == 1800.0)
    check("cont_window('abc') 回落 1800（坏配置不炸）",
          A.cont_window({"timeout_seconds": "abc"}) == 1800.0)

    check("cont_expired(0, ...) 恒不过期", A.cont_expired(0, 0.0, 10 ** 9) is False)
    check("cont_expired(-5, ...) 恒不过期", A.cont_expired(-5.0, 0.0, 10 ** 9) is False)
    check("cont_expired(600, last=0, now=600) 未到期",
          A.cont_expired(600.0, 0.0, 600.0) is False)
    check("cont_expired(600, last=0, now=601) 到期",
          A.cont_expired(600.0, 0.0, 601.0) is True)

    # --- 状态机层 ---
    s = A.ConversationStore(cfg)
    now = time.time()
    s.activate_continuous("private:小明", now)
    check("常开：一亿秒之后仍然是连续状态",
          s.is_continuous("private:小明", now + 10 ** 9, 0.0) is True)
    check("常开：没有被自动 deactivate",
          s._book["private:小明"]["cont"]["active"] is True)
    check("常开：负数同样不超时",
          s.is_continuous("private:小明", now + 10 ** 9, -1.0) is True)

    # --- 配置层最后一个会吞 0 的点 ---
    # `_cont_timeout()` 是主循环真正用的那个取值点，必须单独钉：
    # 它以前写作 `... .get("timeout_seconds") or 1800`，0 到不了状态机。
    fake = types.SimpleNamespace(cfg={"continuous": {"enabled": True,
                                                     "timeout_seconds": 0}})
    check("_cont_timeout() 读出 0（不许回落成 1800）",
          A.Agent._cont_timeout(fake) == 0.0, f"got={A.Agent._cont_timeout(fake)!r}")
    fake2 = types.SimpleNamespace(cfg={"continuous": {"enabled": True}})
    check("_cont_timeout() 未配时回落 1800", A.Agent._cont_timeout(fake2) == 1800.0)



# ------------------------------------------------------------------ 5. 端到端 dry-run
class FakeQQ:
    """假的 QQ 窗口：喂进去什么就按顺序吐出来。"""

    def __init__(self, title="小明", is_group=False):
        self.dialog_title = title
        self.is_group = False
        self.member_count = 0
        self.ml_list = object()
        self._msgs: list[A.Message] = []
        self._seen: dict[str, set] = {}     # scope -> 已读 key 集合（与真实实现一样按会话隔离）
        self.win = None                      # 发现路径不用它（本测试不跑 discover）

    def refresh_layout(self, force: bool = False) -> None:
        pass

    def _seen_of(self, scope: str = "") -> set:
        return self._seen.setdefault(scope or "", set())

    def has_seen(self, scope: str = "") -> bool:
        return (scope or "") in self._seen

    def baseline(self, skip_last: int = 0, scope: str = "") -> int:
        target = self._msgs[: len(self._msgs) - skip_last] if skip_last > 0 else self._msgs
        d = self._seen_of(scope)
        for m in target:
            d.add(m.key)
        return len(target)

    def feed(self, sender: str, content: str, direction="other", kind="text") -> None:
        self._msgs.append(A.Message(
            sender=sender, content=content, direction=direction,
            key=f"k{len(self._msgs)}", kind=kind))

    def read_messages(self, limit: int = 12) -> list[A.Message]:
        return self._msgs[-limit:]

    def split_new(self, msgs, scope: str = "") -> list[A.Message]:
        d = self._seen_of(scope)
        fresh = [m for m in msgs if m.key not in d]
        for m in msgs:
            d.add(m.key)
        return fresh

    def send_text(self, text: str) -> bool:
        raise AssertionError("dry-run 不应该走到发送")


def test_end_to_end(cfg: dict) -> None:
    print("\n[5] 端到端（dry-run，不联网不发送）")
    ag = A.Agent(cfg, dry_run=True)
    ag.qq = FakeQQ()
    ag.scope = ag.current_scope()

    ag.qq.feed("小明", "在吗")
    ag.qq.feed("小明", "你在干嘛")
    ag.qq.feed("小明", "图片一张", kind="nontext")

    n = ag.step()
    check("step 只入队，不调用模型", n == 2 and len(ag.deb.pending) == 2)
    check("非文本被跳过", not any(p.content == "图片一张" for p in ag.deb.pending))
    check("未到点时不结算", ag.flush() is False)

    did = ag.flush(force=True)
    hist = ag.store.history(ag.scope)
    check("flush 结算成功", did and not ag.deb.pending)
    check("合并成一条 user 消息（含双方格式）",
          len(hist) == 1 and "【小明】：在吗" in hist._items[0]["content"]
          and "你在干嘛" in hist._items[0]["content"])
    check("dry-run 不产生 assistant 回复", len(hist) == 1)

    # 调教：立即写入，不进缓冲
    ag.qq.feed("小明", "小清澈：我今天超开心的")
    ag.step()
    check("调教不触发模型", len(ag.deb.pending) == 0)
    check("调教以 assistant 写入并带标记",
          hist._items[-1]["role"] == "assistant" and hist._items[-1]["teach"])

    # 连续对话：dry-run 下不激活（因为没真的调模型）
    check("dry-run 不会激活连续对话", not ag._continuous_now(ag.scope))

    # 换会话 → 自动切 scope 并给新会话建基线
    ag.qq.dialog_title = "桌游群"
    ag.qq.is_group = True
    ag.step()
    check("换会话后 scope 跟着变", ag.scope == "group:桌游群")
    ag.qq.feed("小红", "开团吗")
    ag.step()
    check("新会话独立缓冲", len(ag.deb.pending) == 1)
    check("旧会话上下文没被污染", len(ag.store.history("private:小明")) == 2)

    # 两档自适应走完整链路：连续 3 轮「单条成一轮」→ 降档；出现连发 → 回档
    ag.flush(force=True)                      # 先把「开团吗」结算掉，别混进单条计数
    for i in range(3):
        ag.qq.feed("小红", f"单条第 {i} 轮")
        ag.step()
        ag.flush(force=True)
    check("连续 3 轮单条 → 基础等待降到 2s（端到端）",
          ag.deb.current_base(ag.scope) == 2000.0, ag.deb.summary(ag.scope))
    ag.qq.feed("小红", "又开始连发 1")
    ag.qq.feed("小红", "又开始连发 2")
    ag.step()
    ag.flush(force=True)
    check("出现连发 → 基础等待回到 5s（端到端）",
          ag.deb.current_base(ag.scope) == 5000.0, ag.deb.summary(ag.scope))


# ------------------------------------------------------------------ 6. 对话内指令
def test_command_parse(cfg: dict) -> None:
    print("\n[6] 对话内指令：解析")
    cases = [
        (".ai reset",            ("reset",  [], "reset")),
        (".ai clear",            ("clear",  [], "clear")),
        (".ai",                  ("help",   [], "")),
        (".ai help",             ("help",   [], "help")),
        ("。ai reset",            ("reset",  [], "reset")),   # 中文句号
        ("/ai   reset",          ("reset",  [], "reset")),   # 斜杠 + 多空格
        (".aichat reset",        ("reset",  [], "reset")),   # 别名
        (".AI RESET",            ("reset",  [], "RESET")),   # 大小写不敏感
        (".ai：reset",            ("reset",  [], "reset")),   # 全角冒号
        ("   .ai stop",          ("stop",   [], "stop")),
        (".ai 今天天气怎么样",      ("今天天气怎么样", [], "今天天气怎么样")),
        (".airest",              None),                       # 前缀后必须有分隔符
        ("小清澈：你好",           None),                       # 调教语句不是指令
        ("今天 .ai reset",        None),                       # 前缀必须在开头
        ("",                     None),
    ]
    for text, expect in cases:
        got = A.parse_command(text, cfg)
        check(f"{text!r} → {expect}", got == expect, f"实际 {got}")

    off = A._deep_merge(cfg, {"commands": {"enabled": False}})
    check("commands.enabled=false → 一律不认", A.parse_command(".ai reset", off) is None)


def test_command_reset(cfg: dict, tmpdir: str) -> None:
    print("\n[7] 对话内指令：.ai reset（端到端，离线）")
    ag = new_agent(cfg, tmpdir, title="指令对象")
    scope = ag.scope
    check("会话 scope 取自窗口标题", scope == "private:指令对象", scope)

    hist = ag.store.history(scope)
    hist.push("user", "【小明】：在吗", source="incoming")
    hist.push("assistant", "在的～", source="auto")
    hist.push("assistant", "以后要叫我小清澈", source="teach", teach=True)
    ag.store.activate_continuous(scope, time.time())
    check("前置：上下文 3 条 + 连续对话已激活",
          len(hist) == 3 and ag._continuous_now(scope))

    # 先塞一条还没结算的 —— reset 必须把它一起丢掉
    ag.qq.feed("小明", "我还在打字")
    ag.step()
    check("前置：缓冲里有 1 条未结算", len(ag.deb.pending) == 1)
    check("前置：普通消息照常进缓冲",
          ag.deb.pending[0].content == "我还在打字")

    ag.qq.feed("小明", ".ai reset")
    n = ag.step()
    check("指令被计入本轮处理（不是被跳过）", n == 1)
    check("上下文被清空（含被教过的话）", len(hist) == 0)
    check("连续对话已退出", not ag._continuous_now(scope))
    check("未结算的缓冲被一并丢掉", len(ag.deb.pending) == 0)

    item = ag.queue.get(scope)
    check("回执已排进发送队列", item is not None)
    check("回执位置 = commands.ack_reset",
          item is not None and item.reply == cfg["commands"]["ack_reset"])
    check("回执项已定稿（不会再调模型）", bool(item and item.prepared))
    check("回执项不带任何上下文正文", bool(item) and item.texts == [])
    check("reset 没有把自己写进上下文（长度仍为 0）", len(hist) == 0)

    # ---- 已知但未移植的指令：回绝，且不转发给 AI ----
    ag.qq.feed("小明", ".ai stop")
    ag.step()
    item = ag.queue.get(scope)
    check("未移植指令 → 回一句说明", bool(item) and "没移植" in (item.reply or ""),
          (item.reply[:40] if item else ""))
    check("未移植指令不写上下文", len(ag.store.history(scope)) == 0)

    # ---- `.ai 你的问题`：剥掉前缀按普通提问交给 AI（插件同款行为）----
    # 先把上一条回执当成「已经发出去了」，否则新消息会走「定稿待发 → 记进迟到桶」
    # 那条路（也对，但就不是这里要验的东西了）。
    ag.queue.drop(scope)
    ag.qq.feed("小明", ".ai 今天天气怎么样")
    ag.step()
    check("`.ai 问题` 进的是防抖缓冲（不是被吞掉）",
          len(ag.deb.pending) == 1 and ag.deb.pending[0].content == "今天天气怎么样",
          str([p.content for p in ag.deb.pending]))
    ag.flush(force=True)
    it2 = ag.queue.get(scope)
    check("交给 AI 的正文已剥掉 `.ai` 前缀",
          bool(it2) and any("今天天气怎么样" in t and ".ai" not in t for t in it2.texts),
          str(it2.texts) if it2 else "无队列项")

    # ---- _admit 层面的判定：指令绝不产生 user 写入 ----
    writes, _why = ag._admit(
        A.Message(sender="小明", content=".ai reset", direction="other", key="kzz"), scope)
    check("_admit 对指令返回哨兵而非 user 写入",
          bool(writes) and writes[0][0] == A.CMD_SENTINEL, str(writes))

    # ---- 谁能下指令 ----
    only_other = A._deep_merge(cfg, {"commands": {"accept_from": ["other"]}})
    ag3 = new_agent(only_other, tmpdir)
    check("accept_from=['other'] 时，我方手输的指令不生效",
          not ag3._command_allowed(
              A.Message(sender="我", content=".ai reset", direction="me", key="km")))
    check("accept_from=['other'] 时，对方仍可下指令",
          ag3._command_allowed(
              A.Message(sender="小明", content=".ai reset", direction="other", key="ko")))

    ag4 = new_agent(cfg, tmpdir, title="我方对照对象")
    ag4.store.history(ag4.scope).push("user", "【小明】：别忘了这条", source="incoming")
    ag4._own_sent.append(".ai reset")          # 模拟「我们自己刚发出去过这句」
    ag4.qq.feed("我", ".ai reset", direction="me")
    ag4.step()
    check("自己发出去的回复不会被当成指令（上下文没被动）",
          len(ag4.store.history(ag4.scope)) == 1)
    check("我方手输的指令仍然生效（默认 accept_from 含 self）",
          bool(ag4._command_allowed(
              A.Message(sender="我", content=".ai help", direction="me", key="kh"))))

    # ---- dry-run：照样清上下文，但绝不发送 ----
    ag5 = new_agent(cfg, tmpdir, dry_run=True, title="彩排对象")
    ag5.store.history(ag5.scope).push("user", "【小明】：x", source="incoming")
    ag5.qq.feed("小明", ".ai reset")
    ag5.step()
    check("dry-run 下 reset 依然生效（上下文清空）", len(ag5.store.history(ag5.scope)) == 0)
    check("dry-run 下不排任何待发回执", ag5.queue.get(ag5.scope) is None)


def test_command_total_read_path(cfg: dict, tmpdir: str) -> None:
    print("\n[8] 对话内指令：总读取路径（不撤单）")
    ag = new_agent(cfg, tmpdir, title="总读取对象")
    scope = ag.scope
    ag.store.history(scope).push("user", "【小明】：旧上下文", source="incoming")

    item, created = ag.queue.ensure_pending(scope, "小明", "", wait_seconds=0.0)
    check("占位队列项已建立（pending_read）", created and item.pending_read)

    # 第一次总读取会顺手建基线（把当前可见消息记成已读），
    # 所以要先把基线做掉，之后再喂进来的才算「新消息」。
    ag._read_into_history(item)
    ag.qq.feed("小明", ".ai reset")

    # 走真实时序：prepare → 切会话 → 总读取 → 在读取途中吃到指令
    ag._ensure_session = lambda it: True       # 不切会话（离线）
    ok = ag.prepare(item)
    check("prepare 不撤单（没按『没读到新消息』作废）", ok is True)
    check("队列项仍在（回执没被丢）", ag.queue.get(scope) is not None)
    check("上下文已被这次总读取清空", len(ag.store.history(scope)) == 0)
    check("回执已定稿且位置正确",
          item.prepared and item.reply == cfg["commands"]["ack_reset"], item.reply[:30])
    check("prepare 没有再去调模型（没有把回执顶掉）", item.texts == [])
    check("连续对话没有被这次读取激活（generate_reply 没跑）",
          not ag._continuous_now(scope))


# ------------------------------------------------------------------ main
def test_write_route(cfg: dict) -> None:
    """
    「文本往哪条路写」的判定 —— 这一条是补的回归测试。

    ## 为什么必须有

    `uia.write_mode` 原先**没有默认值**，`type_text` 缺省当 `clipboard`。
    于是走隐藏桌面（独立桌面）时，每次都去抢前台，而那张桌面上
    `SetForegroundWindow` 恒返 0 —— **每次发送都报 E-FG-001**，
    看着像偶发故障，其实是 100% 失败。

    判定依赖「当前在哪张桌面」，所以这里把三个桌面探针都换成假的来测
    （真调要看机器状态，测不出所有组合）。
    """
    print("\n[10] 文本写入路径的选择（auto / clipboard / wmchar × 桌面）")
    real_mine, real_input = A._current_thread_desktop_name, A._input_desktop_name

    def with_desktops(mine: str, inp: str):
        A._current_thread_desktop_name = lambda: mine
        A._input_desktop_name = lambda: inp

    def route(mode: str, mine: str, inp: str) -> tuple[str, bool]:
        c = A._deep_merge(cfg, {"uia": {"write_mode": mode}})
        q = A.QQWindow(c)
        return q._route_write_mode(), A._independent_desktop()

    try:
        # 普通桌面
        with_desktops("Default", "Default")
        check("普通桌面：auto → clipboard（V1 老路不变）",
              route("auto", "Default", "Default")[0] == "clipboard")
        check("普通桌面：显式 wmchar 照配执行",
              route("wmchar", "Default", "Default")[0] == "wmchar")

        # 独立桌面（R4）
        with_desktops("QQAgentHidden", "Default")
        r, indep = route("auto", "QQAgentHidden", "Default")
        check("独立桌面：auto → wmchar（不再抢前台）", r == "wmchar", r)
        check("独立桌面：判定为独立桌面", indep is True)
        r, _ = route("clipboard", "QQAgentHidden", "Default")
        check("独立桌面：显式 clipboard 也会改用 wmchar（那条路必然失败）",
              r == "wmchar", r)

        # 锁屏：输入桌面切到 Winlogon —— **不能**被当成独立桌面
        with_desktops("Default", "Winlogon")
        check("锁屏（输入桌面=Winlogon）不被误判成独立桌面",
              route("auto", "Default", "Winlogon")[1] is False)
        check("锁屏时 auto 仍走 clipboard（锁屏该报锁屏，不是换路径）",
              route("auto", "Default", "Winlogon")[0] == "clipboard")

        # 探针问不出来
        with_desktops("", "")
        check("桌面名问不出来时不乱猜（按普通桌面）",
              route("auto", "", "")[1] is False)

        # 值写错
        with_desktops("Default", "Default")
        check("write_mode 写了不认识的值 → 按 auto 处理",
              route("keyboard", "Default", "Default")[0] == "clipboard")
    finally:
        A._current_thread_desktop_name, A._input_desktop_name = real_mine, real_input


def test_give_up(cfg: dict, tmpdir: str) -> None:
    """
    [11] 发送重试上限：连续失败到达上限就**撤单**，不再无限空转。

    ## 为什么要有这条

    原来这里是「永不放弃」：项留在队列里，退避最长 10 分钟一次，无限重试。
    理由是 VM 场景下「这条消息永远没人回」不可接受 —— 那个理由对**真实消息**成立，
    但代价是：**一条永远不可能成功的回复会永久占着队列和日志**
    （实测遇到过重试到第 224 次、刷了两小时日志的）。

    现在按 `queue.max_attempts`（配置界面里本来就这么写的：连续失败这么多次后放弃）
    收口。这个测试盯的就是「到上限真的会撤单」以及「上限读坏了不会退回永不放弃」。
    """
    print("\n[11] 发送重试上限：到上限就放弃这一条")
    ag = new_agent(cfg, tmpdir, title="上限用例")
    cap = int(cfg["queue"]["max_attempts"])
    check(f"上限取自 queue.max_attempts（{cap}）", ag._send_retry_cap() == cap,
          str(ag._send_retry_cap()))
    check("上限不超过 5（用户要求）", cap <= 5, str(cap))

    # ⚠️ 这两条**在构造之后**再改配置：`ReplyQueue.__init__` 遇到非数字会直接抛
    # ValueError（既有行为，故意不动它 —— 启动期报错是可见的，比静默兜底好）。
    # 这里要测的是 `_send_retry_cap()` 自己的防御，不是队列构造的容错。
    bad = new_agent(cfg, tmpdir, title="上限用例-坏配置")
    bad.cfg = A._deep_merge(cfg, {"queue": {"max_attempts": "abc"}})
    check("配置读坏了退回 3，而不是变成永不放弃", bad._send_retry_cap() == 3,
          str(bad._send_retry_cap()))
    zero = new_agent(cfg, tmpdir, title="上限用例-零")
    zero.cfg = A._deep_merge(cfg, {"queue": {"max_attempts": 0}})
    check("上限写成 0 也至少留 1 次（不会一次都不试就丢）", zero._send_retry_cap() == 1,
          str(zero._send_retry_cap()))

    # ---- 造一条「已经生成好、但永远发不出去」的项 ----
    ag.queue.submit("private:1001", "不存在的人", "1001", text="在吗")
    item = ag.queue.get("private:1001")
    item.prepared = True
    item.reply = "这条永远发不出去"
    item.ready_at = 0.0                       # 跳过防抖窗口，直接可处理

    ag.deliver = lambda it, text: False       # 让发送必然失败
    cleaned: list = []
    # ⚠️ `_abort_cleanup` 是 **QQWindow** 的（不是 Agent 的）。第一版在生产里
    # 写成 `self._abort_cleanup(...)`，AttributeError 被兜底吞成一条 WARN ——
    # 撤单照常发生、草稿却永远没清掉。这里就从 `ag.qq` 上打桩，跟生产一致。
    ag.qq._abort_cleanup = lambda reason: cleaned.append(reason)

    for i in range(1, cap):
        ag.serve_queue()
        it = ag.queue.get("private:1001")
        check(f"第 {i} 次失败后仍在队列里（还没到上限）",
              it is not None and int(it.fail_count) == i,
              f"在队列={it is not None} fail_count={getattr(it, 'fail_count', None)}")
        if it is not None:
            it.ready_at = 0.0     # 跳过退避（生产里退避本身是对的，这里只是不想 sleep）

    ag.serve_queue()                          # 第 cap 次失败
    check(f"第 {cap} 次失败后已**撤单**", ag.queue.get("private:1001") is None)
    check("放弃时清理过草稿（走已有的收尾函数）", bool(cleaned), str(cleaned[:1]))
    check("撤单后再调也不会复活",
          ag.serve_queue() is False and ag.queue.get("private:1001") is None)
    check("落盘的待发队列里也没有它了",
          all(x.get("scope") != "private:1001"
              for x in (ag.queue.dump_state().get("items") or [])),
          str(ag.queue.dump_state())[:200])

    # ---- 失败次数是**累计且存盘**的：恢复一条早就超限的，第一次尝试就放弃 ----
    # （这是实测里真实发生的形态：那条测试残留恢复出来时 fail_count 已经是 9）
    ag2 = new_agent(cfg, tmpdir, title="上限用例-恢复超限")
    ag2.queue.submit("private:1002", "早就超限的人", "1002", text="在吗")
    old = ag2.queue.get("private:1002")
    old.prepared = True
    old.reply = "早该放弃了"
    old.ready_at = 0.0
    old.fail_count = cap + 4                  # 存盘里带过来的历史失败次数
    check("恢复出来的项带着历史失败次数", old.fail_count == cap + 4, str(old.fail_count))
    check("它一眼就该放弃（不用再试满 cap 次）", ag2._should_give_up(old) is True)
    ag2.deliver = lambda it, text: False
    ag2.qq._abort_cleanup = lambda reason: None
    ag2.serve_queue()
    check("恢复的超限项：一次尝试就撤单",
          ag2.queue.get("private:1002") is None)


def main() -> int:
    tmpdir = tempfile.mkdtemp(prefix="pcagent-test-")
    print("=" * 72)
    print(f"离线冒烟测试（临时目录 {tmpdir}）")
    print("=" * 72)
    try:
        cfg = make_cfg(tmpdir)
        test_debouncer(make_cfg(tmpdir))
        test_adaptive_base(cfg)
        test_teach_reorder(cfg)
        test_persist(cfg)
        test_continuous(cfg)
        test_continuous_forever(cfg)
        test_end_to_end(cfg)
        test_command_parse(cfg)
        test_command_reset(cfg, tmpdir)
        test_command_total_read_path(cfg, tmpdir)
        test_write_route(cfg)
        test_give_up(cfg, tmpdir)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    print("\n" + "=" * 72)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        for name in FAIL:
            print(f"  ✗ {name}")
    print("=" * 72)
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
