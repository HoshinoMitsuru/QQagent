"""跨进程 UI 发送锁。

## 为什么需要
QQ 是**一个有状态的单窗口应用**：切会话、打字、点发送这三步之间，界面随时可能
被另一个进程改掉。两个进程同时操作时，A 打完字、B 把会话切走、A 的 Invoke 落在
B 切过去的会话上 —— 表现就是"消息发错对象"，而且每一步单独看都"成功"。

所以凡是会动 UI 的动作（open_chat / send_text）都必须先抢同一把**跨进程锁**。

## 锁文件位置
`QQ_UI_LOCK` 环境变量 > `QQ_AGENT_HOME/state/qq-ui.lock` > 系统临时目录。
多个会话要互斥，就必须解析到**同一个路径** —— 本项目的会话都设了 QQ_AGENT_HOME。

## 语义
- 拿不到锁就等（默认 30s，`QQ_UI_LOCK_TIMEOUT` 可覆盖），等到就干；
- 等到超时还不放，抛 `E-CU-009` 明确报错，**绝不硬闯**；
- 锁跟着文件句柄走：进程崩了 OS 会释放，不会留下死锁。
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import time

from cu.base import ExecutorError


def lock_path() -> str:
    p = os.environ.get("QQ_UI_LOCK", "").strip()
    if p:
        return p
    home = os.environ.get("QQ_AGENT_HOME", "").strip()
    base = os.path.join(home, "state") if home else tempfile.gettempdir()
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, "qq-ui.lock")


def _timeout() -> float:
    try:
        return float(os.environ.get("QQ_UI_LOCK_TIMEOUT", "30"))
    except ValueError:
        return 30.0


@contextlib.contextmanager
def ui_lock(action: str = ""):
    """独占 QQ 窗口的写操作权。用法：`with ui_lock("send_text"): ...`"""
    import msvcrt

    path = lock_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fh = open(path, "a+", encoding="utf-8")
    deadline = time.time() + _timeout()
    waited = False
    try:
        while True:
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.time() >= deadline:
                    raise ExecutorError(
                        "E-CU-009",
                        f"{action or 'UI 操作'} 等锁超时：另一个进程正占着 QQ 窗口",
                        {"锁文件": path, "等待秒数": round(_timeout(), 1)})
                waited = True
                time.sleep(0.2)
        yield {"waited": waited, "lock": path}
    finally:
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except Exception:                 # noqa: BLE001
            pass
        fh.close()
