# -*- coding: utf-8 -*-
"""
hostagent.py —— **宿主进程**（被启动到隐藏桌面上的那个）

## 为什么非得有这么一个进程

`EnumWindows` 只枚举**调用者所在桌面**的窗口。壳活在用户桌面上，
于是它对隐藏桌面上那个 QQ 是彻底瞎的：找不到窗口、抓不了图、读不了界面。

唯一能碰它的办法，是派一个进程**同样被启动到那张桌面上**——
`desktop.spawn(..., desktop=NAME)` 干的就是这件事。本模块是那个进程跑的代码。

## 它做什么

    1. 自报「我到底落在哪张桌面」        —— 验证 lpDesktop 真的生效
    2. 在这张桌面上枚举窗口，找 QQ 主窗口 —— 只有在这里才找得到
    3. PrintWindow 抓画面并落盘           —— 非活动桌面唯一的抓图路径
    4. 可选：读 UIA 树，回答「登录了没有」
    5. 把全部结果写进 JSON 文件

## 为什么结果走文件而不是 stdout

`desktop.spawn` 用的是 `CreateProcessW`，**没有接管 stdout 管道**
（`subprocess.Popen` 不暴露 `lpDesktop`，必须自己调 Win32 API）。
所以子进程没法把结果 print 回来 —— 它写文件，父进程读文件。
这条约束反过来也是好事：父子生命周期彻底解耦，父进程崩了不影响这边跑完。

同理：**任何异常都必须写进 JSON 的 traceback 字段**。否则父进程只能看到
「文件没生成」，然后去查根本不存在的问题。

用法（由 host.grab 调用，一般不手跑）：
    python -m app.hostagent --out <json路径> --png <图片路径> [--uia] [--wait 秒]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback

# 作为被 spawn 的子进程，sys.path[0] 未必是仓库根 —— 显式补上，
# 否则 `from . import winmsg` 这类相对导入根本不成立（本模块是包内模块）。
_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from app import desktop, winmsg  # noqa: E402

QQ_CLASSES = ("Chrome_WidgetWin_1", "TXGuiFoundation")


def find_qq_window() -> dict:
    """在本桌面里找 QQ 主窗口：类名匹配 + 面积最大。"""
    cands = []
    for hwnd in winmsg.enum_windows():
        cls = winmsg.win_class(hwnd)
        if cls not in QQ_CLASSES:
            continue
        r = winmsg.win_rect(hwnd)
        area = max(0, r[2] - r[0]) * max(0, r[3] - r[1])
        if area < 300 * 200:
            continue  # QQ 会开一堆 32x37 的隐藏壳窗口，按面积滤掉
        cands.append({
            "hwnd": hwnd, "class": cls, "title": winmsg.win_text(hwnd),
            "pid": winmsg.pid_of(hwnd), "rect": r, "area": area,
            "visible": winmsg.is_visible(hwnd), "iconic": winmsg.is_iconic(hwnd),
        })
    cands.sort(key=lambda c: c["area"], reverse=True)
    return {"main": cands[0] if cands else None, "candidates": cands[:12],
            "count": len(cands)}


def probe_uia(hwnd: int) -> dict:
    """
    读一下界面，回答「这个 QQ 是登录了还是在等扫码」。

    失败不影响主流程 —— 抓图才是硬需求，这是附赠的信息。
    """
    out = {"ok": False, "error": ""}
    try:
        import uiautomation as auto
    except Exception as exc:
        out["error"] = f"uiautomation 不可用：{type(exc).__name__}: {exc}"
        return out
    try:
        win = auto.ControlFromHandle(hwnd)
        out["window_name"] = win.Name or ""
        marks = {"nickname": "", "has_recent_list": False, "has_ml_list": False,
                 "text_count": 0}
        samples: list[str] = []
        stack = [(win, 0)]
        n = 0
        while stack and n < 6000:
            ctrl, d = stack.pop()
            if d > 22:
                continue
            n += 1
            try:
                cls = ctrl.ClassName or ""
                ctype = ctrl.ControlTypeName or ""
                name = (ctrl.Name or "").strip()
            except Exception:
                continue
            if "profile-nickname__text" in cls and not marks["nickname"]:
                try:
                    for ch in ctrl.GetChildren():
                        t = (ch.Name or "").strip()
                        if t:
                            marks["nickname"] = t
                            break
                except Exception:
                    pass
            if "recent-contact-list" in cls:
                marks["has_recent_list"] = True
            if "ml-list" in cls:
                marks["has_ml_list"] = True
            if ctype == "TextControl" and name and len(samples) < 30:
                marks["text_count"] += 1
                samples.append(name[:40])
            try:
                for ch in ctrl.GetChildren():
                    stack.append((ch, d + 1))
            except Exception:
                pass
        out.update(marks)
        out["text_samples"] = samples[:20]
        out["nodes_scanned"] = n
        out["ok"] = True
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-400:]}"
    return out


def dump_tree(hwnd: int, path: str, maxdepth: int = 30,
              limit: int = 20000) -> dict:
    """
    把整棵 UIA 树 dump 成人可读的缩进文本。

    为什么要有它：登录页这种界面元素很少（实测 38 个节点），
    但它决定了「能不能免手动登录」—— 值得完整看一遍而不是只报统计。
    """
    out = {"ok": False, "path": path, "nodes": 0, "error": ""}
    try:
        import uiautomation as auto
        win = auto.ControlFromHandle(hwnd)
        lines: list[str] = []
        stack = [(win, 0)]
        n = 0
        while stack and n < limit:
            ctrl, d = stack.pop()
            if d > maxdepth:
                continue
            n += 1
            try:
                cls = ctrl.ClassName or ""
                aid = getattr(ctrl, "AutomationId", "") or ""
                name = (ctrl.Name or "").replace("\n", "\\n")
                ctype = ctrl.ControlTypeName or ""
                r = ctrl.BoundingRectangle
                rect = [r.left, r.top, r.right, r.bottom]
                en = ctrl.IsEnabled
            except Exception:
                continue
            lines.append(f"{'  ' * d}[{ctype}] name={name!r} class={cls!r} "
                         f"aid={aid!r} en={int(en)} rect={rect}")
            try:
                for ch in reversed(ctrl.GetChildren()):
                    stack.append((ch, d + 1))
            except Exception:
                pass
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        out.update({"ok": True, "nodes": n})
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-400:]}"
    return out


#: 登录按钮的类名（实测 2026-09-24：`q-button q-button--primary q-button--middle login-btn`）
LOGIN_BTN_CLASS = "login-btn"
#: 「自动登录」复选框的类名（`q-checkbox`，Name 就是 '自动登录'）
AUTO_LOGIN_CLASS = "q-checkbox"


def _patterns_available(ctrl) -> dict:
    """
    读 Pattern 可用性。

    ⚠️ 这里为什么不用 `GetCurrentPattern`：Chromium 对它的回答**会谎报**
    —— 实测 QQ 输入框上 `GetCurrentPattern(ValuePattern)` 看起来「能用」，
    真调下去才发现 `IsValuePatternAvailable=False`。
    唯一可信的是 `IsXxxPatternAvailable` **属性投影**，所以逐个读属性。
    """
    ids = {
        "invoke": "IsInvokePatternAvailableProperty",
        "legacy": "IsLegacyIAccessiblePatternAvailableProperty",
        "toggle": "IsTogglePatternAvailableProperty",
        "value": "IsValuePatternAvailableProperty",
        "scroll": "IsScrollPatternAvailableProperty",
    }
    out = {}
    for key, prop in ids.items():
        pid = getattr(_auto().PropertyId, prop, None)
        if pid is None:
            out[key] = None
            continue
        try:
            out[key] = bool(ctrl.GetPropertyValue(pid))
        except Exception:
            out[key] = None
    return out


_AUTO_MOD = None


def _auto():
    """惰性导入 uiautomation —— 只有真的要读界面时才把它拉进来。"""
    global _AUTO_MOD
    if _AUTO_MOD is None:
        import uiautomation as _m
        _AUTO_MOD = _m
    return _AUTO_MOD


def _find_by(hwnd: int, *, cls_has: str = "", name_eq: str = "") -> object:
    """在窗口树里找第一个匹配的节点（类名含 / 名字等）。"""
    auto = _auto()
    win = auto.ControlFromHandle(hwnd)
    stack = [(win, 0)]
    n = 0
    while stack and n < 8000:
        ctrl, d = stack.pop()
        if d > 26:
            continue
        n += 1
        try:
            cls = ctrl.ClassName or ""
            nm = (ctrl.Name or "").strip()
            hit = (cls_has and cls_has in cls) or (name_eq and nm == name_eq)
        except Exception:
            hit = False
        if hit:
            return ctrl
        try:
            for ch in ctrl.GetChildren():
                stack.append((ch, d + 1))
        except Exception:
            pass
    return None


def _collect_by(hwnd: int, *, cls_has: str = "", name_eq: str = "",
                limit: int = 40) -> list:
    """收集窗口树里**所有**匹配的节点（`_find_by` 只返回第一个）。

    ⚠️ 名字刻意不叫 `_find_all_by` —— 那个名字在本模块里**已经被占用**了
    （一个只看 `cls_has`、命中即不下探的旧版本，给聊天页锚点用）。
    Python 里后定义的同名函数会静默覆盖前面的，这种冲突不会报错、
    只会在调用时以「参数不对」的形式炸出来，所以从一开始就分开命名。

    ## 为什么必须要有它（这是一个真机事故的根因）

    QQ 登录页上，真正的按钮外面包了一层容器，类名是 `login-btn-wrap` ——
    **它含有 `login-btn` 这个子串**。`_find_by(cls_has="login-btn")` 先访问父节点、
    命中即返回，于是永远拿到那个容器（GroupControl）。容器没有默认动作，
    `DoDefaultAction` 必抛 COMError，表现出来就是「程序不去按登录键、卡在登录页」。
    要挑出真正的按钮，前提是**先能看见全部候选**。
    """
    auto = _auto()
    win = auto.ControlFromHandle(hwnd)
    out: list = []
    stack = [(win, 0)]
    n = 0
    while stack and n < 8000 and len(out) < limit:
        ctrl, d = stack.pop()
        if d > 26:
            continue
        n += 1
        try:
            cls = ctrl.ClassName or ""
            nm = (ctrl.Name or "").strip()
            hit = (cls_has and cls_has in cls) or (name_eq and nm == name_eq)
        except Exception:
            hit = False
        if hit:
            out.append(ctrl)
        # ⚠️ 命中之后**还要继续往下**：真正的按钮正是容器的子节点（wrap > btn）。
        try:
            for ch in ctrl.GetChildren():
                stack.append((ch, d + 1))
        except Exception:
            pass
    return out


def _find_login_button(hwnd: int) -> tuple:
    """挑出「真正的登录按钮」，而不是它外面的容器。

    排序优先级（先满足者胜，从「最像真按钮」往下排）：

      1. 类名**按空格切分后**有一项**恰好**等于 `login-btn`（不是 `login-btn-wrap`）
      2. 「像个能点的控件」：有 LegacyIAccessible 且类型不是 GroupControl
      3. 支持 `InvokePattern`
      4. 支持 `LegacyIAccessiblePattern`

    ⚠️ 第 1 条必须**按 token 比**，不能拿整串 `ClassName` 去 `== "login-btn"`：
    真按钮的 ClassName 实测是 `q-button q-button--primary q-button--middle login-btn`
    一整串，整串比较的结果是「谁都不精确命中」，于是胜负全落到后面的条件上 ——
    真机上就会挑到容器（出现过，由 test_login.py §3b 钉住）。

    把 `clickable` 排在 `invoke` 前面也是有意的：容器完全可能实现 Invoke，
    但点它没用；「有 Legacy 且不是 GroupControl」才更像一个真的能按的按钮。

    返回 `(ctrl, 候选现场)`；一个都没有时 `(None, [])`。

    候选现场要一路带进结果 JSON —— 登录页只在无人值守的时候存在，
    事后复盘只能靠这份现场回答「它当时到底看到了什么」。
    """
    cands = _collect_by(hwnd, cls_has=LOGIN_BTN_CLASS)
    for c in _collect_by(hwnd, name_eq="登录"):
        if not any(c is x for x in cands):
            cands.append(c)
    if not cands:
        return None, []
    scored = []
    for c in cands:
        d = _describe(c)
        try:
            pats = _patterns_available(c)
        except Exception:
            pats = {}
        tokens = str(d.get("class") or "").split()
        exact = 1 if LOGIN_BTN_CLASS in tokens else 0
        invoke = 1 if pats.get("invoke") else 0
        # 「像按钮」= 有 Legacy 且不是 GroupControl（容器类型没有默认动作）
        clickable = 1 if (pats.get("legacy") and d.get("type") != "GroupControl") else 0
        legacy = 1 if pats.get("legacy") else 0
        scored.append(((exact, clickable, invoke, legacy), c, d, pats))
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[0][1], [{"desc": s[2], "patterns": s[3]} for s in scored]


def _describe(ctrl) -> dict:
    try:
        r = ctrl.BoundingRectangle
        return {
            "name": ctrl.Name or "",
            "class": ctrl.ClassName or "",
            "type": ctrl.ControlTypeName or "",
            "enabled": bool(ctrl.IsEnabled),
            "rect": [r.left, r.top, r.right, r.bottom],
        }
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


#: 聊天页的两个锚点。它们**只存在于聊天页**，会话列表页上一个都没有 ——
#: 这就是「没打开会话」与「无障碍参数没生效」症状相同的原因（见 E-QQ-008）。
ML_LIST_TOKEN = "ml-list"
EDITOR_TOKEN = "ExEditor-qq-msg-editor"
#: 会话列表里的单个条目
SESSION_ITEM_TOKEN = "recent-contact-item"
#: 聊天页顶部的会话标题（open_chat 用它核对「打开的到底是不是要的那个」）
CHAT_TITLE_TOKEN = "chat-header__contact-name"


def _find_all_by(hwnd: int, *, cls_has: str, limit: int = 200) -> list:
    """找出**所有**类名含 `cls_has` 的节点（`_find_by` 只给第一个，不够用）。"""
    auto = _auto()
    win = auto.ControlFromHandle(hwnd)
    out: list = []
    stack = [(win, 0)]
    n = 0
    while stack and n < 8000 and len(out) < limit:
        ctrl, d = stack.pop()
        if d > 26:
            continue
        n += 1
        try:
            if cls_has in (ctrl.ClassName or ""):
                out.append(ctrl)
                continue
        except Exception:
            pass
        try:
            for ch in ctrl.GetChildren():
                stack.append((ch, d + 1))
        except Exception:
            pass
    return out


def _ctrl_text(ctrl, depth: int = 3) -> str:
    """把控件下面几层的文本拼起来（会话条目的昵称/预览不在自己身上，在子节点里）。"""
    parts: list[str] = []
    stack = [(ctrl, 0)]
    n = 0
    while stack and n < 60:
        c, d = stack.pop()
        n += 1
        try:
            t = (c.Name or "").strip()
            if t:
                parts.append(t)
        except Exception:
            pass
        if d >= depth:
            continue
        try:
            for ch in c.GetChildren():
                stack.append((ch, d + 1))
        except Exception:
            pass
    return " ".join(parts)


def open_chat(hwnd: int, *, want: str = "", index: int = 0,
              dry_run: bool = False) -> dict:
    """
    在会话列表里点开一个会话 —— 这是「能不能跑起来」的最后一道门。

    ## 为什么必须有这一步（2026-09-25 实测）

    QQ 登录完停在**起始页/会话列表页**，而 `ml-list`、`ExEditor-qq-msg-editor`、
    `send-msg`、`chat-header__contact-name` 这些锚点**只存在于聊天页**。
    实测树里：`recent-contact-list` 有 1 个、`recent-contact-item` 有若干个，
    而 `ml-list` / `ExEditor-qq-msg-editor` **各 0 个**。

    于是 `QQWindow.dom_exposed()` 为 False，常驻直接以 `E-QQ-004` 退出 ——
    但那个码说的是「无障碍参数没生效」，按它去重启 QQ 是**白折腾一轮**。
    真实原因只是「没人点开过任何会话」。

    在用户桌面上这件事一直是用户顺手做的（打开 QQ 自然会点进某个聊天），
    所以这个坑藏了很久。隐藏桌面上没人能点，于是它变成了硬性前提。

    ## 为什么 Invoke 就够，不需要前台

    会话条目是 Chromium 里的可 Invoke 元素，`InvokePattern` 是控件级调用，
    **不经过输入队列**，所以它在非活动桌面上照样生效（这是 R4 的地基之一）。

    ## 为什么「点第一条」不算完，还要能换下一条

    实测（2026-09-25）：某台的会话列表第一条是 `QQ游戏中心` —— 点开之后
    `chat-header__contact-name` 出现了，看起来「进了聊天页」，但消息列表和输入框
    一个都没有：那其实是个**公众号 webview 页面**（`game-center-webview-wrapper`）。
    也就是说「点开了某个会话」与「进了可用的聊天页」不是同一件事。

    所以 `index` 是必需的：调用方点一条、看判据（`ml-list` 在不在），
    不在就换下一条。**判据永远是界面上客观存在的东西**，不是「点成功了没有」。

    返回 `{ok, already_open, clicked, target, candidates, patterns, error}`。
    """
    out: dict = {"ok": False, "already_open": False, "clicked": False,
                 "target": "", "index": int(index), "patterns": {}, "error": ""}
    try:
        title_ctrl = _find_by(hwnd, cls_has=CHAT_TITLE_TOKEN)
        cur_title = _ctrl_text(title_ctrl).strip() if title_ctrl is not None else ""
        if _find_by(hwnd, cls_has=ML_LIST_TOKEN) is not None:
            # 「有会话打开」≠「要的那个会话已打开」。只凭 ml-list 存在就短路，
            # 换会话会被静默吞掉：请求 A 实际仍停在 B，却回 ok/already_open=true
            # （2026-11-25 实测：连开三个不同群全部回 already_open）。
            if not want or want in cur_title:
                out["ok"] = True
                out["already_open"] = True
                out["target"] = cur_title
                return out

        items = _find_all_by(hwnd, cls_has=SESSION_ITEM_TOKEN)
        if not items:
            out["error"] = ("E-QQ-008 会话列表里一个会话条目都找不到"
                            "（recent-contact-item 0 个）—— 连列表都没渲染出来，"
                            "或者这个号还没有任何会话")
            return out
        out["candidates"] = len(items)

        chosen = items[0]
        matched = False
        if want:
            for it in items:
                if want in _ctrl_text(it):
                    chosen = it
                    matched = True
                    break
            if not matched:
                # 目标不在会话列表当前可见项里（会话多时要翻页）——改走顶栏搜索直达。
                # 以前这里会退化成「点第一条」，点错的后果比报错严重得多。
                sr = open_chat_via_search(hwnd, want)
                sr["candidates"] = len(items)
                sr["list_visible"] = len(items)
                sr["fallback_from"] = "recent-contact-list"
                return sr
        elif index > 0:
            if index >= len(items):
                out["error"] = (f"E-QQ-008 会话列表只有 {len(items)} 条，"
                                f"取不到第 {index + 1} 条 —— 每一条都试过了")
                return out
            chosen = items[index]
        out["target"] = _ctrl_text(chosen)[:120]
        out["patterns"] = _patterns_available(chosen)
        if dry_run:
            out["ok"] = True
            out["error"] = ""
            out["note"] = "dry-run：只报了会点哪一个，没有点击"
            return out

        pats = out["patterns"]
        if pats.get("invoke"):
            chosen.GetPattern(_auto().PatternId.InvokePattern).Invoke()
            out["clicked"] = "InvokePattern"
        elif pats.get("legacy"):
            chosen.GetLegacyIAccessiblePattern().DoDefaultAction()
            out["clicked"] = "LegacyIAccessible.DoDefaultAction"
        else:
            out["error"] = ("E-UIA-003 会话条目既不支持 Invoke 也不支持 "
                            "LegacyIAccessible，两条点击路径都断了")
            return out
        # Invoke 返回 ≠ UI 已切换。等到标题真的变成目标再报成功，
        # 否则「点了但没切过去」会被上层当成打开成功（假通过）。
        if want:
            cur = ""
            deadline = time.time() + 3.0
            while time.time() < deadline:
                c = _find_by(hwnd, cls_has=CHAT_TITLE_TOKEN)
                cur = _ctrl_text(c).strip() if c is not None else ""
                if want in cur:
                    out["target"] = cur
                    out["ok"] = True
                    return out
                time.sleep(0.2)
            out["error"] = (f"E-QQ-008 点击后 3s 内标题没变成目标"
                            f"（当前='{cur}'，期望含 '{want}'）")
            return out
        out["ok"] = True
        return out
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        out["traceback"] = traceback.format_exc()[-600:]
        return out


#: 顶栏搜索框的容器类名（QQNT 9.x 实测：q-search__input 下面挂一个 EditControl，
#: Name 是占位符"搜索"）
SEARCH_BOX_TOKEN = "q-search__input"


def _search_edit(hwnd: int):
    """顶栏搜索输入框（EditControl）；找不到返回 None。"""
    holder = None
    for c in _find_all_by(hwnd, cls_has=SEARCH_BOX_TOKEN, limit=5):
        holder = c
        break
    if holder is None:
        return None
    stack, n = [holder], 0
    while stack and n < 60:
        c = stack.pop()
        n += 1
        try:
            # 用 ControlTypeName 字符串判定：uiautomation 的 ControlType 返回 int，
            # 拿 `auto.ControlType.Edit` 比对在部分版本上不成立（静默不命中，踩过）
            if getattr(c, "ControlTypeName", "") == "EditControl":
                return c
        except Exception:
            pass
        try:
            stack.extend(c.GetChildren())
        except Exception:
            pass
    return None


def _set_search(hwnd: int, text: str) -> tuple[bool, str]:
    """把搜索框写成 `text`（空串=清空）。返回 (是否成功, 用了哪条路径/错误)。"""
    edit = _search_edit(hwnd)
    if edit is None:
        return False, ("E-UIA-004 找不到顶栏搜索输入框"
                       f"（{SEARCH_BOX_TOKEN} 下没有 EditControl）")
    auto = _auto()
    pats = _patterns_available(edit)
    try:
        if pats.get("value"):
            edit.GetPattern(auto.PatternId.ValuePattern).SetValue(text)
            return True, "ValuePattern.SetValue"
        if pats.get("legacy"):
            edit.GetLegacyIAccessiblePattern().SetValue(text)
            return True, "LegacyIAccessible.SetValue"
    except Exception as exc:
        return False, f"E-UIA-004 写搜索框异常 {type(exc).__name__}: {exc}"
    return False, "E-UIA-004 搜索框既不支持 ValuePattern 也不支持 Legacy SetValue"


def probe_search(hwnd: int, text: str, tree_path: str = "") -> dict:
    """
    诊断：把顶栏搜索框写成 `text`，等结果渲染，再把树 dump 出来。**只写搜索框，不点结果**。

    用途是回答「会话列表要翻页时，能不能靠搜索直达」这个前置问题：
    搜索框在 UIA 里只是一个 Edit，能不能写、结果条目长什么样，都要实测拿证据。
    """
    out: dict = {"ok": False, "text": text, "via": "", "dump": "", "error": ""}
    try:
        edit = _search_edit(hwnd)
        if edit is None:
            out["error"] = ("E-UIA-004 找不到顶栏搜索输入框"
                            f"（{SEARCH_BOX_TOKEN} 下没有 EditControl）")
            return out
        out["edit_name"] = _ctrl_text(edit, depth=0)
        out["patterns"] = _patterns_available(edit)
        ok, via = _set_search(hwnd, text)
        out["via"] = via
        if not ok:
            out["error"] = via
            return out
        time.sleep(1.5)          # 等下拉结果渲染
        if tree_path:
            out["dump"] = dump_tree(hwnd, tree_path)
        out["ok"] = True
        return out
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        out["traceback"] = traceback.format_exc()[-600:]
        return out


#: 搜索下拉里的结果条目（实测：`list-item search-result-item`，Name 里混着
#: 「来自: 我的好友」「(4人) 包含：xxx」「N条相关聊天记录」这类元信息）
SEARCH_RESULT_TOKEN = "search-result-item"


def _search_result_names(items) -> list[str]:
    out = []
    for it in items:
        try:
            out.append((it.Name or "").strip())
        except Exception:
            out.append("")
    return out


def open_chat_via_search(hwnd: int, want: str, timeout: float = 4.0) -> dict:
    """
    用顶栏搜索直达会话，绕开「会话列表要翻页/目标不在首屏」的问题。

    ## 为什么需要这条备用路线

    `open_chat` 只能在 `recent-contact-list` 的**当前子节点**里找目标。
    会话多到要滚动时，目标根本不在树里（或不在首屏），按名字找不到就直接失败。
    顶栏搜索是 QQ 自带的定位方式：写进关键字 → 结果列表里有该会话 → 点它。

    ## 结果条目怎么认

    实测 Name 形如：
      · `Claritas-小清澈 来自: 我的好友`          （联系人）
      · `小清澈教研室 (4人) 包含： Claritas-小清澈`（群）
      · `示例昵称 2条相关聊天记录`                （聊天记录命中，不是会话）

    所以排除含「相关聊天记录」的条目；再按「Name 前缀/包含 want」打分选最像的。
    点完仍然用「标题含 want」做验收 —— 与 `open_chat` 同一条判据。
    """
    out = {"ok": False, "via": "search", "target": "", "clicked": "",
           "candidates": [], "error": ""}
    try:
        ok, via = _set_search(hwnd, want)
        if not ok:
            out["error"] = via
            return out
        deadline = time.time() + timeout
        items = []
        while time.time() < deadline:
            items = _find_all_by(hwnd, cls_has=SEARCH_RESULT_TOKEN, limit=20)
            if items:
                break
            time.sleep(0.2)
        names = _search_result_names(items)
        out["candidates"] = names[:10]
        if not items:
            _set_search(hwnd, "")
            out["error"] = f"E-QQ-008 搜索 '{want}' 没有结果（结果面板没渲染）"
            return out

        def _kind(nm: str) -> str:
            """搜索结果条目类型：只有 group/contact 才是"打开会话"。"""
            if "相关聊天记录" in nm:
                return "record"
            if nm.startswith("创建新的群聊"):
                return "create"
            if re.search(r"\(\s*\d+\s*人\s*\)", nm):
                return "group"
            if "来自:" in nm:
                return "contact"
            return "other"

        def _score(nm: str) -> int:
            if nm.startswith(want):
                return 4
            if want in nm:
                return 3
            if len(want) >= 6 and nm.startswith(want[:6]):
                # 长群名在搜索结果里会被截断成「来自北交的好伙伴，苦...」
                return 2
            if nm and nm in want:
                return 1
            return 0

        best, best_score = None, -1
        # 先用「群 / 联系人」条目；都没有再退回 other（聊天记录/创建群聊一律不点）
        for kinds in (("group", "contact"), ("other",)):
            for it, nm in zip(items, names):
                if _kind(nm) not in kinds:
                    continue
                sc = _score(nm)
                if sc > best_score:
                    best, best_score = it, sc
            if best is not None:
                break
        if best is None or best_score <= 0:
            _set_search(hwnd, "")
            out["error"] = (f"E-QQ-008 搜索 '{want}' 只出聊天记录/其他结果，"
                            f"没有会话条目：{names[:6]}")
            return out
        out["target"] = (best.Name or "")[:120]
        pats = _patterns_available(best)
        if pats.get("invoke"):
            best.GetPattern(_auto().PatternId.InvokePattern).Invoke()
            out["clicked"] = "InvokePattern"
        elif pats.get("legacy"):
            best.GetLegacyIAccessiblePattern().DoDefaultAction()
            out["clicked"] = "LegacyIAccessible.DoDefaultAction"
        else:
            _set_search(hwnd, "")
            out["error"] = "E-UIA-003 搜索结果条目既不支持 Invoke 也不支持 Legacy"
            return out
        # 验收：标题真的切到目标；顺手清空搜索框，把界面还原成列表态
        cur = ""
        deadline = time.time() + 4.0
        while time.time() < deadline:
            c = _find_by(hwnd, cls_has=CHAT_TITLE_TOKEN)
            cur = _ctrl_text(c).strip() if c is not None else ""
            if want in cur:
                _set_search(hwnd, "")
                out.update({"ok": True, "error": ""})
                out["target"] = cur
                return out
            time.sleep(0.2)
        _set_search(hwnd, "")
        out["error"] = (f"E-QQ-008 搜索结果点击后标题没变成目标"
                        f"（当前='{cur}'，期望含 '{want}'）")
        return out
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        out["traceback"] = traceback.format_exc()[-600:]
        return out


def login_state(hwnd: int) -> dict:
    """
    回答一个常驻进程必须回答的问题：**这个 QQ 现在是登录页，还是已经登录了**。

    ## 判据为什么是两条并用

    单独用任何一条都会误判：

      · 只看「有没有登录按钮」—— 登录后那个按钮就没了，看起来是对的；
        但登录页在**加载中**的那几秒里按钮也还没渲染出来，会被判成「已登录」。
      · 只看「有没有会话列表」—— 登录页上没有 `recent-contact-list`，
        这条单独用其实更准；可一旦 QQ 停在「正在进入」的中间态，两边都没有，
        只看它就分不出「还没画完」和「真的在等登录」。

    所以两条一起看，并且把两句原始证据都留在返回里 —— 常驻宿主是无人值守的，
    它给出的结论必须能被事后复核，而不是一句「没登录」。

    返回：`{ok, is_login_page, logged_in, nickname, button, uia, error}`
    """
    out: dict = {"ok": False, "is_login_page": False, "logged_in": False,
                 "nickname": "", "button": None, "uia": {}, "error": ""}
    try:
        # 定位必须用 _find_login_button（而不是 _find_by）：登录页上
        # `login-btn` 是**子串**匹配的陷阱，外层容器 login-btn-wrap 也含这个子串，
        # _find_by 会命中容器。判据与点击必须用**同一个**元素，否则两处会打架。
        btn, cands = _find_login_button(hwnd)
        out["is_login_page"] = btn is not None
        out["button"] = _describe(btn) if btn is not None else None
        if cands:
            out["button_candidates"] = cands

        uia = probe_uia(hwnd)
        out["uia"] = uia
        if uia.get("ok"):
            out["nickname"] = uia.get("nickname") or ""
            has_main = bool(uia.get("has_recent_list") or uia.get("has_ml_list"))
            out["logged_in"] = has_main and not out["is_login_page"]
        out["ok"] = True
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        out["traceback"] = traceback.format_exc()[-600:]
    return out


def do_login(hwnd: int, *, dry_run: bool = False,
             check_auto: bool = True) -> dict:
    """
    在登录页上把「登录」按掉，目标是**免扫码自动登录**。

    ## 为什么这一步值得单独实现

    隐藏桌面上的 QQ 是看不见的，二维码没人扫得到。但实测发现：只要这台机器
    之前登录过这个号，QQ 的登录页会直接列出账号 + 一个「登录」按钮
    （`archive` 抓的图里就是头像 + `Susurrus-本人` + 自动登录勾选项）。
    把这个按钮按掉，就完成了「免手动登录」——全程不需要用户、不需要前台。

    ## 顺序

      1. 定位**真正的**登录按钮（`_find_login_button`，避开 `login-btn-wrap` 容器）
      2. 抓 `IsInvokePatternAvailable` / `IsLegacyIAccessiblePatternAvailable`（只读）
      3. `dry_run=True` 就在这里返回 —— 先说清楚能不能点，再决定点不点
      4. 先勾「自动登录」（勾上之后下次冷启动能自己登录，不用再点）
      5. 按「登录」，三条路依次试，前一条断了就走下一条：
         ① `InvokePattern.Invoke()`
         ② `LegacyIAccessible.DoDefaultAction()`
         ③ 窗口消息点击 `winmsg.click_at()`（不要求元素支持任何 Pattern）

    ⚠️ 调用方要清楚一件事：**同一个 QQ 号在两处登录会互相挤下线**。
    所以点这个按钮之前，桌面上那个同号实例应该先退出。
    """
    out: dict = {"ok": False, "dry_run": bool(dry_run), "error": ""}
    try:
        # 用 _find_login_button 而不是 _find_by：见该函数的说明
        # （login-btn 是子串匹配的陷阱，会命中 login-btn-wrap 容器）
        btn, cands = _find_login_button(hwnd)
        if cands:
            out["button_candidates"] = cands
        if btn is None:
            out["error"] = ("E-QQ-004 没找到「登录」按钮。可能这个 QQ 不是登录页"
                            "（已经登录了？），或界面结构变了。")
            return out
        out["button"] = _describe(btn)
        out["patterns"] = _patterns_available(btn)

        chk = _find_by(hwnd, cls_has=AUTO_LOGIN_CLASS) if check_auto else None
        if chk is not None:
            out["auto_login_checkbox"] = _describe(chk)
            out["auto_login_patterns"] = _patterns_available(chk)

        if dry_run:
            out["ok"] = True
            out["note"] = "dry-run：只报可行性，没有点击任何东西"
            return out

        # --- 勾「自动登录」---
        if chk is not None and out.get("auto_login_patterns", {}).get("toggle"):
            try:
                chk.GetPattern(_auto().PatternId.TogglePattern).Toggle()
                out["auto_login_toggled"] = True
            except Exception as exc:
                out["auto_login_toggled"] = False
                out["auto_login_error"] = f"{type(exc).__name__}: {exc}"

        # --- 按「登录」---
        # 三条路依次试，前一条断了就走下一条：
        #   ① InvokePattern —— 最干净，但很多元素不实现
        #   ② LegacyIAccessible.DoDefaultAction —— 备用
        #   ③ 窗口消息点击 —— UIA 两条都断时唯一的希望
        # 真机实测（2026-10-10）：QQ 登录页的按钮外层是 `login-btn-wrap`
        # （GroupControl），既没有 Invoke，DoDefaultAction 也抛 COMError(-2146233079)。
        # 窗口消息不要求元素支持任何 Pattern，只要坐标对 —— 所以它能兜住这种情况。
        out["click_attempts"] = []
        clicked = ""
        pats = out["patterns"]
        if pats.get("invoke"):
            try:
                btn.GetPattern(_auto().PatternId.InvokePattern).Invoke()
                clicked = "InvokePattern"
            except Exception as exc:
                out["click_attempts"].append(
                    f"InvokePattern: {type(exc).__name__}: {exc}")
        if not clicked and pats.get("legacy"):
            try:
                btn.GetLegacyIAccessiblePattern().DoDefaultAction()
                clicked = "LegacyIAccessible.DoDefaultAction"
            except Exception as exc:
                out["click_attempts"].append(
                    f"DoDefaultAction: {type(exc).__name__}: {exc}")
        if not clicked:
            rect = (out.get("button") or {}).get("rect") or []
            if len(rect) == 4:
                cx = (int(rect[0]) + int(rect[2])) // 2
                cy = (int(rect[1]) + int(rect[3])) // 2
                cl = winmsg.click_at(hwnd, cx, cy)
                out["click_at"] = cl
                if cl.get("ok"):
                    clicked = "WM_LBUTTON(窗口消息)"
                else:
                    out["click_attempts"].append(f"click_at: {cl.get('error')}")
            else:
                out["click_attempts"].append("click_at: 拿不到按钮矩形，无法换算坐标")

        if clicked:
            out["clicked_via"] = clicked
            out["ok"] = True
            return out
        # ⚠️ 注意：Invoke 报错时元素**可能已经点中了**（登录页正在被销毁，
        # Chromium 的 provider 在调用途中失效）。所以这里只是「调用没成功」，
        # 真正的判据在下一轮界面（_ensure_login 全程以此为准）。
        out["error"] = ("E-QQ-004 找到「登录」按钮但三条点击路径都没走通："
                        + "；".join(out["click_attempts"]))
        return out
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
        out["traceback"] = traceback.format_exc()[-600:]
        return out


def _title_ok(want: str, cur: str) -> bool:
    """目标与当前会话标题互为子串即命中（聚合会话标题带成员数/后缀）。"""
    w, c = (want or "").strip(), (cur or "").strip()
    return bool(w and c and (w in c or c in w))


def _cu_actions(a: argparse.Namespace) -> dict:
    """
    CU 执行面的读写动作（--list-sessions / --read-messages / --send-text）。

    ## 为什么复用 agent.QQWindow 而不是另写一套轻量读取

    读消息的锚点扫描（ml-list / ExEditor / 发送按钮）、方向判定、读回验证，
    agent.QQWindow 里全都有且**经过真机验证**。另写一套 = 把同样的坑再踩一遍。
    本进程是一次性的，agent 的导入开销与 UIA 坏状态都会随进程退出一起消失，
    正好符合「宿主进程里不要提前碰 UIA」的铁律：UIA 只活在这个子进程里。

    注意：这里不做任何风控/审计决策 —— hosted 面的发送策略收在
    cu.hosted.HostedExecutor（require_confirmation=False），本函数只执行。
    """
    import agent as _agent
    import qqid as _qqid
    from dataclasses import asdict

    out: dict = {"attached": False, "error": "", "code": ""}
    cfg = _agent.load_config()
    qw = _agent.QQWindow(cfg)
    # 一次性宿主进程是 cu/hosted.py 和 CLI 共用的发送落点。
    # cu 那条路上面还有 GatedExecutor，但 `--send-text` 可以被直接调用 ——
    # 所以底层这一层必须自己再挡一次（白名单唯一来源仍是 config 的 cu 节）。
    qw.set_send_allow([s.strip() for s in
                       ((cfg.get("cu") or {}).get("open_chat_allow") or [])
                       if isinstance(s, str) and s.strip()])
    if not qw.attach():
        code, ctx = qw.diagnose_attach()
        out["code"] = code or "E-QQ-003"
        out["error"] = "附着 QQ 主窗口失败"
        out["ctx"] = ctx
        return out
    out["attached"] = True
    out["title"] = qw.title_now()

    if a.list_sessions:
        try:
            cards = _qqid.list_sessions(qw.win)
            out["sessions"] = [{"index": c.index, "name": c.display_name,
                                "unread": c.unread, "is_group": c.looks_group}
                               for c in cards]
        except Exception as exc:
            out["sessions"] = []
            out["error"] = f"读会话列表失败 {type(exc).__name__}: {exc}"

    if a.read_messages > 0:
        try:
            t_before = qw.title_now()
            out["read_titles"] = [t_before]
            if a.expect_title and not _title_ok(a.expect_title, t_before):
                # 读前：当前会话不是目标，直接作废，不读、不返回任何消息
                out["read_stable"] = False
                out["error"] = f"读取前会话不是目标（当前「{t_before}」）"
            else:
                out["messages"] = [asdict(m) for m in qw.read_messages(a.read_messages)]
                t_after = qw.title_now()
                out["read_titles"].append(t_after)
                out["read_stable"] = (t_after == t_before) and (
                    not a.expect_title or _title_ok(a.expect_title, t_after))
                if not out["read_stable"]:
                    out["messages"] = []      # 中途被切：读数一律丢弃
                    out["error"] = f"读取期间标题变化（{t_before} → {t_after}）"
        except Exception as exc:
            out["messages"] = []
            out["read_stable"] = False
            out["error"] = f"读消息失败 {type(exc).__name__}: {exc}"

    if a.send_text:
        try:
            ok = qw.send_text(a.send_text, resume=a.send_resume,
                              expect_title=a.expect_title)
        except Exception as exc:
            ok = False
            out["error"] = f"发送异常 {type(exc).__name__}: {exc}"
        out["send"] = {"ok": ok, "route": qw.last_write_plan,
                       "title": qw.title_now(),
                       "code": getattr(qw, "last_send_code", "")}
        if not ok and not out["error"]:
            out["error"] = "发送未成功（精确根因看子进程日志里的错误码）"
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="结果 JSON 写到这里")
    ap.add_argument("--png", default="", help="画面落盘路径")
    ap.add_argument("--shot-rect", dest="shot_rect", default="",
                    help="配合 --png：只裁这块屏幕物理矩形（x0,y0,x1,y1），"
                         "用于取某条消息里的图片/表情")
    ap.add_argument("--uia", action="store_true", help="顺便读一下界面")
    ap.add_argument("--tree", default="", help="把整棵 UIA 树 dump 到这个文件")
    ap.add_argument("--state", action="store_true",
                    help="报一次登录态（登录页 / 已登录 + 昵称），只读")
    ap.add_argument("--open-chat", action="store_true",
                    help="点开会话列表里的一个会话（没有打开会话时 agent 跑不起来）")
    ap.add_argument("--chat", default="",
                    help="配合 --open-chat：优先点开名字含这个串的会话（留空=按 index 取）")
    ap.add_argument("--chat-index", dest="chat_index", type=int, default=0,
                    help="配合 --open-chat：取会话列表的第几条（0 起）。"
                         "第一条可能是公众号这类没有聊天区的条目，所以要能换下一条")
    ap.add_argument("--login", action="store_true",
                    help="在登录页上按「登录」（免扫码自动登录）")
    ap.add_argument("--dry-run", action="store_true",
                    help="配合 --login：只报可行性，不点击任何东西")
    ap.add_argument("--wait", type=float, default=0.0,
                    help="启动后先等几秒，给 QQ 把窗口画出来")
    # ---- CU 执行面动作（cu.hosted 一次性派发用；结果写进 res["cu"]）----
    ap.add_argument("--list-sessions", dest="list_sessions", action="store_true",
                    help="CU：列出会话列表（只读，不点击不切换）")
    ap.add_argument("--read-messages", dest="read_messages", type=int, default=0,
                    help="CU：读当前打开会话的最近 N 条消息")
    ap.add_argument("--send-text", dest="send_text", default="",
                    help="CU：往当前打开会话发送这条文本（仅 hosted 小号面）")
    ap.add_argument("--send-resume", dest="send_resume", action="store_true",
                    help="CU：输入框里若仍是这句话就跳过重新写入，直接重试发送")
    ap.add_argument("--expect-title", dest="expect_title", default="",
                    help="CU 发送：写入前要求当前会话标题持续命中它；不命中就中止，"
                         "避免点开后被别的消费者切走、把位置发到上一个会话")
    ap.add_argument("--probe-search", dest="probe_search", default="",
                    help="诊断：把顶栏搜索框写成这个串并 dump 结果树（不点结果）")
    ap.add_argument("--search-open", dest="search_open", default="",
                    help="强制走顶栏搜索打开这个会话（验证搜索直达路线）")
    a = ap.parse_args()

    # `at` 必须由子进程自己打：父进程读到的可能是**上一次**留下的结果文件，
    # 而「这张图是什么时候抓的」决定了它能不能当现状用。
    res: dict = {"ok": False, "error": "", "traceback": "",
                 "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        # ⚠️ 必须在碰任何窗口之前把 DPI 感知定下来。
        # 不做这一步时，本进程的 win32 坐标是**系统虚拟化**过的逻辑像素
        # （实测本机 150% 缩放：物理 2560x1600 → 读到 1707x1067），
        # 而 UIA 的 BoundingRectangle 永远返回物理像素 —— 两套坐标差 1.5 倍，
        # 表现为「按 UIA 矩形算出来的点击位置跑到别处去」和「抓图尺寸是 640x424
        # 而窗口实际 960x636」。
        # （注：曾经把「抓图全黑」也归因到这里，**是错的** —— 那是渲染进程死了，
        #  见 winmsg.enable_dpi_awareness 里那段更正。）
        res["dpi"] = winmsg.enable_dpi_awareness()

        # 1. 自报桌面 —— 这是「lpDesktop 真的生效」的唯一可信证据
        res["desktop"] = desktop.current_name()
        res["pid"] = os.getpid()

        if a.wait > 0:
            time.sleep(a.wait)

        # 2. 在本桌面里找 QQ 窗口
        found = find_qq_window()
        res["windows"] = found
        main = found["main"]
        if not main:
            res["error"] = ("本桌面里没有 QQ 主窗口"
                            "（QQ 可能还没起来，或窗口还没画出来）")
            return _write(a.out, res)

        res["hwnd"] = main["hwnd"]
        res["window"] = main

        # 3. 抓图
        if a.png:
            cap = winmsg.capture(main["hwnd"])
            res["capture"] = {k: v for k, v in cap.items() if k != "buf"}
            if cap.get("blank"):
                # 单色图 = 没抓到位置（真实界面不可能只有一种颜色）。
                # 说清楚「这不是坐标系问题」，免得下一个人沿着 DPI 那条路白查一遍
                # （2026-10-10 真踩过）。
                res["capture_note"] = (
                    "抓到的是一张单色图（只有 1 种颜色，PrintWindow 没取到位置，"
                    f"printwindow_ret={cap.get('printwindow_ret')}）——"
                    "多半是这个窗口已经没有可渲染的位置（渲染进程退出/窗口正在销毁），"
                    "不是坐标算错了。")
            if cap.get("ok"):
                if a.shot_rect:
                    # 按元素矩形裁：整窗抓一次 + 裁剪（坐标与 UIA 同为物理像素）
                    try:
                        rc = [int(v) for v in a.shot_rect.split(",")]
                        if len(rc) != 4:
                            raise ValueError("需要 4 个数 x0,y0,x1,y1")
                    except Exception as exc:      # noqa: BLE001
                        res["saved"] = {"ok": False,
                                        "error": f"--shot-rect 非法：{exc}"}
                    else:
                        cr = winmsg.crop_buf(cap, main["rect"], rc)
                        res["crop"] = {k: v for k, v in cr.items() if k != "buf"}
                        if not cr.get("ok"):
                            res["saved"] = {"ok": False, "error": cr.get("error")}
                        else:
                            import hashlib
                            cr["fingerprint"] = hashlib.sha1(cr["buf"]).hexdigest()
                            saved = winmsg.save_png(cr, a.png)
                            if not saved.get("ok"):
                                saved = winmsg.save_bmp(
                                    cr, os.path.splitext(a.png)[0] + ".bmp")
                            saved.update({"w": cr["w"], "h": cr["h"],
                                          "fingerprint": cr["fingerprint"]})
                            res["saved"] = saved
                else:
                    saved = winmsg.grab_any(main["hwnd"], a.png)
                    res["saved"] = saved
            else:
                res["saved"] = {"ok": False, "error": cap.get("error") or "抓图失败"}

        # 4. 可选：读界面
        if a.uia:
            res["uia"] = probe_uia(main["hwnd"])
        if a.tree:
            res["tree"] = dump_tree(main["hwnd"], a.tree)
        # 登录态要在**点击之前**读，否则拿到的是点完之后的状态，
        # 「它当时到底是不是登录页」这个判断就没了依据。
        if a.state:
            res["login_state"] = login_state(main["hwnd"])
        if a.login:
            res["login"] = do_login(main["hwnd"], dry_run=a.dry_run)
        # 打开会话排在登录之后：登录前会话列表根本还没渲染出来
        if a.open_chat:
            res["open_chat"] = open_chat(main["hwnd"], want=a.chat,
                                         index=a.chat_index, dry_run=a.dry_run)

        # CU 执行面的一次性读写（惰性导入 agent —— 只有用到才付这份开销）
        if a.list_sessions or a.read_messages > 0 or a.send_text:
            res["cu"] = _cu_actions(a)
        if a.probe_search:
            # 搜索要排在 open_chat 之后：先确保聊天页/列表已渲染
            res["probe_search"] = probe_search(
                main["hwnd"], a.probe_search,
                tree_path=a.tree.replace(".", "-search.", 1) if a.tree else "")
        if a.search_open:
            res["search_open"] = open_chat_via_search(main["hwnd"], a.search_open)

        res["ok"] = True
        return _write(a.out, res)
    except Exception:
        res["traceback"] = traceback.format_exc()
        res["error"] = "宿主进程自身异常（见 traceback）"
        return _write(a.out, res)


def _write(path: str, res: dict) -> int:
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
