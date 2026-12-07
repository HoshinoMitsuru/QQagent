#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""日志固化：启动时归档，而不是覆盖 / 只留一份 `.prev`。

## 为什么需要这个模块

2026-12-07 一场真实测试（`PC QQ` 私聊 90 条）之后要复盘「连发聚合是否生效」，
需要凌晨 01:27 那批 `BUF/AGG` 记录。但当时的轮转规则是：

- `pc-agent-demo-cu`：每次启动把 `hostd.log` 挪成 `hostd.log.prev`，**只留一份**；
- `pc-agent-demo-r4`：直接 `open(..., "w")` **覆盖**。

于是两次重启之后，那段日志永久消失，结论只能靠公式推演（见
`aichataligera/research/experience-diagnosis-2026-12-07.md` §2）。
代价对比很不对等：一份日志不过几十 KB，丢的却是唯一可复盘证据。

## 做法

启动时把上一份**非空**日志按 **mtime** 归档到
`<archive_dir>/<stem>-YYYYMMDD-HHMMSS<suffix>`，再清理超出 `keep` 份的旧归档。

用 mtime 而不是启动时刻：日志可能从别处拷贝过来，mtime 才反映它真实产生的时间；
用启动时刻会把「昨天失败的那份」标成今天。

## 为什么不做运行中切分

Windows 下对**已被打开**的文件做 `os.replace` 会失败（Python 的 `open()` 不带
`FILE_SHARE_DELETE`），而界面日志面板（`app/logtail.py`）正持有该句柄。
硬切的结果不是「日志分片」而是「日志直接写不进去」——为了修一个复盘问题
去制造一个运行问题，不划算。所以：运行中只告警，不切。

单份过大时的兜底是 `warn_bytes` 告警，以及 `keep` 份数本身提供的上限。
"""
from __future__ import annotations

import glob
import os
import time


def archive_path_for(path: str, archive_dir: str | None = None) -> tuple[str, str]:
    """返回 (归档目录, 归档文件路径)，尚未创建任何东西。"""
    base = os.path.dirname(os.path.abspath(path))
    stem, suffix = os.path.splitext(os.path.basename(path))
    adir = archive_dir or os.path.join(base, "archive")
    return adir, os.path.join(adir, stem)


def rotate_on_start(
    path: str,
    keep: int = 20,
    archive_dir: str | None = None,
    warn_bytes: int = 5 * 1024 * 1024,
    legacy_suffixes: tuple[str, ...] = (".prev",),
) -> dict:
    """把 `path`（若存在且非空）归档，并清理超出 `keep` 份的旧归档。

    触发点有两个，语义相同：
      - **启动时**（hostd）：把上一轮日志收进归档，再开新文件；
      - **按大小**（logbus）：当前文件超过阈值时调一次，等价于「切一份」。

    参数:
        path:            当前活动日志路径（例如 `logs/hostd.log`）
        keep:            归档最多保留几份；<=0 表示不清理
        archive_dir:     归档目录；缺省 `<日志目录>/archive`
        warn_bytes:      单份日志超过这个大小就给一条告警（不切分）；0 表示不检查
        legacy_suffixes: 旧版遗留的轮转后缀（如 `.prev`、`.1`），发现即收编进归档

    返回:
        {
          "archived": bool,          # 本次是否发生归档
          "archive": str | None,     # 归档后的完整路径
          "pruned": int,             # 删掉的旧归档份数
          "kept": int,               # 清理后剩余归档份数
          "warn": str | None,        # 需要提示的异常情况
          "error": str | None,       # 归档失败原因（失败不阻断调用方）
        }

    本函数**永不抛异常**：日志归档失败绝不该阻断宿主启动或 UI 写日志。
    """
    out = {"archived": False, "archive": None, "pruned": 0, "kept": 0,
           "warn": None, "error": None}

    adir, prefix = archive_path_for(path, archive_dir)
    stem, suffix = os.path.splitext(os.path.basename(path))

    # ---- 1) 归档上一份 ----
    try:
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            size = os.path.getsize(path)
            if size > warn_bytes:
                out["warn"] = (f"上一份日志 {size / 1024 / 1024:.1f} MB 超过 "
                               f"{warn_bytes / 1024 / 1024:.0f} MB；"
                               f"进程长时间未重启时会一直增长（本模块不做运行中切分）")

            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(os.path.getmtime(path)))
            os.makedirs(adir, exist_ok=True)
            target = f"{prefix}-{stamp}{suffix}"
            # 同一秒内多次归档（极少见）：加序号，绝不覆盖已有归档
            n = 2
            while os.path.exists(target):
                target = f"{prefix}-{stamp}-{n}{suffix}"
                n += 1
            os.replace(path, target)
            out["archived"] = True
            out["archive"] = target
    except Exception as exc:                     # noqa: BLE001 - 归档失败不能阻断启动
        out["error"] = f"{type(exc).__name__}: {exc}"

    # ---- 1b) 收编旧版遗留的轮转文件（`.prev` / `.1` …）----
    # 旧实现只留一份（hostd 是 `.prev`，ui 是 `.1`）。改版后不再产生它们，
    # 但已经存在的那份可能是唯一还有价值的历史，直接归进归档，不留在原地误导人。
    for lsfx in legacy_suffixes or ():
        try:
            legacy = path + lsfx
            if not (os.path.isfile(legacy) and os.path.getsize(legacy) > 0):
                continue
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(os.path.getmtime(legacy)))
            os.makedirs(adir, exist_ok=True)
            tag = lsfx.lstrip(".").replace(".", "-") or "legacy"
            target = f"{prefix}-{stamp}-{tag}{suffix}"
            n = 2
            while os.path.exists(target):
                target = f"{prefix}-{stamp}-{tag}-{n}{suffix}"
                n += 1
            os.replace(legacy, target)
            if not out["archived"]:
                out["archived"] = True
                out["archive"] = target
        except Exception:                        # noqa: BLE001
            pass

    # ---- 2) 清理超出 keep 的旧归档 ----
    try:
        pattern = os.path.join(adir, f"{stem}-*{suffix}")
        files = [p for p in glob.glob(pattern) if os.path.isfile(p)]
        files.sort(key=lambda p: os.path.getmtime(p), reverse=True)   # 新 → 旧
        if keep > 0 and len(files) > keep:
            for p in files[keep:]:
                try:
                    os.remove(p)
                    out["pruned"] += 1
                except Exception:
                    pass
            files = files[:keep]
        out["kept"] = len(files)
    except Exception as exc:                     # noqa: BLE001
        if not out["error"]:
            out["error"] = f"清理归档失败 {type(exc).__name__}: {exc}"

    return out


def describe(result: dict) -> str:
    """把 rotate_on_start 的结果压成一行人类可读的说明（供启动日志打印）。"""
    if result.get("error"):
        return f"日志归档失败（已忽略，继续启动）：{result['error']}"
    parts = []
    if result.get("archived"):
        parts.append(f"上一份已归档 → {os.path.basename(result['archive'] or '')}")
    else:
        parts.append("无历史日志需归档")
    if result.get("pruned"):
        parts.append(f"清理旧归档 {result['pruned']} 份")
    parts.append(f"现存归档 {result.get('kept', 0)} 份")
    if result.get("warn"):
        parts.append(result["warn"])
    return "；".join(parts)
