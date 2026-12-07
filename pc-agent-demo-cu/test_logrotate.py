"""端到端验证：模拟 hostd 启动时的日志归档。

不启动 UIA、不碰真实数据目录：用 QQ_AGENT_HOME 把 DATA_DIR 重定向到临时目录。
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def build_fixture(root: str) -> str:
    logs = os.path.join(root, "logs")
    os.makedirs(logs, exist_ok=True)
    # 上一轮日志（会被归档）
    with open(os.path.join(logs, "hostd.log"), "w", encoding="utf-8") as f:
        f.write("[12:00:00] AGG   聚合 3 条消息 -> 1 个待回复项入队\n")
        f.write("[12:00:09] SEND  -> 测试回复\n")
    # 旧版遗留的 .prev（会被收编）
    with open(os.path.join(logs, "hostd.log.prev"), "w", encoding="utf-8") as f:
        f.write("[11:00:00] HOST  legacy prev content\n")
    # 最小 config，避免 paths 解析时抱怨
    with open(os.path.join(root, "config.json"), "w", encoding="utf-8") as f:
        json.dump({}, f)
    return logs


def run_child(root: str) -> str:
    code = (
        "import sys\n"
        "from app import hostd\n"
        "hostd._install_stdio()\n"
        "print('CHILD_OK')\n"
    )
    env = dict(os.environ)
    env["QQ_AGENT_HOME"] = root
    r = subprocess.run([sys.executable, "-c", code], cwd=HERE, env=env,
                       capture_output=True, text=True, timeout=90)
    return f"rc={r.returncode}\nSTDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr[-1500:]}"


def main() -> int:
    root = tempfile.mkdtemp(prefix="logrot-e2e-")
    logs = build_fixture(root)
    print("临时 DATA_DIR:", root)

    out = run_child(root)
    print(out)

    print("--- logs/ 目录结构 ---")
    for dirpath, _, files in os.walk(logs):
        for name in sorted(files):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, logs)
            print(f"  {rel:<48} {os.path.getsize(full):>5} B")

    archive = os.path.join(logs, "archive")
    arch = sorted(os.listdir(archive)) if os.path.isdir(archive) else []
    print("\n归档目录:", arch)

    checks = {
        "子进程正常退出": "rc=0" in out,
        "旧 hostd.log 已归档": any(n.startswith("hostd-") and "legacy" not in n for n in arch),
        "旧 .prev 已收编": any("prev" in n for n in arch),
        "原地 .prev 已清空": not os.path.exists(os.path.join(logs, "hostd.log.prev")),
        "新 hostd.log 已建立": os.path.isfile(os.path.join(logs, "hostd.log")),
        "启动日志含归档说明": "日志固化" in out,
    }
    print("\n--- 断言 ---")
    ok = True
    for k, v in checks.items():
        print(f"  {'PASS' if v else 'FAIL'}  {k}")
        ok = ok and v

    print("\n" + ("ALL OK" if ok else "存在失败项"))
    # 失败时保留现场便于排查，成功才清理
    if ok:
        import shutil
        shutil.rmtree(root, ignore_errors=True)
    else:
        print("临时目录未清理，便于排查:", root)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
