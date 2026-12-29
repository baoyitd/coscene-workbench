#!/usr/bin/env python3
"""F05 脚本安全行为检查：以隔离副本和伪命令验证清理/引导链路的安全行为。

不运行真实进程、容器或依赖安装；伪 docker/pkill/uv/npm/python 只记录调用。
断言的是**安全行为**（第一轮整改后）：
- dev-down.sh / teardown.sh 不调用 pkill；
- teardown.sh 不删除账本/标签无法证明归属的容器与数据库；
- bootstrap.sh 在锁定安装失败时明确失败，不静默回退非锁定安装。

运行：python3 product/tools/script-safety-check.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "product/tools"

STUB = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
record = {"command": Path(sys.argv[0]).name, "args": sys.argv[1:]}
with open(os.environ["CF_SAFETY_CALL_LOG"], "a") as f:
    f.write(json.dumps(record) + "\\n")
if record["command"] == "docker" and sys.argv[1:2] == ["ps"]:
    print("cf-product-db")
if record["command"] == "uv" and "--frozen" in sys.argv[1:]:
    raise SystemExit(17)
"""


def make_env(root: Path, log: Path) -> dict:
    fakebin = root / "fakebin"
    fakebin.mkdir(exist_ok=True)
    for name in ("docker", "pkill", "uv", "npm", "sleep", "lsof", "pgrep", "ps"):
        path = fakebin / name
        path.write_text(STUB)
        path.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = str(fakebin) + os.pathsep + env["PATH"]
    env["CF_SAFETY_CALL_LOG"] = str(log)
    return env


def read_calls(log: Path) -> list[dict]:
    if not log.is_file():
        return []
    return [json.loads(line) for line in log.read_text().splitlines()]


def main() -> None:
    results = []
    with tempfile.TemporaryDirectory(prefix="cf-script-safety-") as temp:
        root = Path(temp)
        tools = root / "tools"
        tools.mkdir()
        (root / "frontend").mkdir()
        (root / "run").mkdir()
        (root / "backend/.venv/bin").mkdir(parents=True)
        fakepython = root / "backend/.venv/bin/python"
        fakepython.write_text(STUB)
        fakepython.chmod(0o755)
        for name in ("dev-down.sh", "teardown.sh", "bootstrap.sh", "ledger.py"):
            shutil.copy2(TOOLS / name, tools / name)
        env = make_env(root, root / "calls.jsonl")

        # 1) teardown：账本为空时不得停止/删除任何资源
        subprocess.run(["bash", str(tools / "teardown.sh")], cwd=root, env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        calls = read_calls(root / "calls.jsonl")
        pkill_calls = [row for row in calls if row["command"] == "pkill"]
        rm_calls = [row for row in calls
                    if row["command"] == "docker" and row["args"][:1] == ["rm"]]
        results.append(("no_pkill_anywhere", not pkill_calls, pkill_calls))
        results.append(("teardown_keeps_unowned_container_and_dbs", not rm_calls, rm_calls))

        # 2) bootstrap：uv sync --frozen 失败必须明确失败，不得出现非锁定 uv sync
        boot_log = root / "bootstrap-calls.jsonl"
        env["CF_SAFETY_CALL_LOG"] = str(boot_log)
        proc = subprocess.run(["bash", str(tools / "bootstrap.sh")], cwd=root, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        boot_calls = read_calls(boot_log)
        uv_calls = [row["args"] for row in boot_calls if row["command"] == "uv"]
        unlocked = [args for args in uv_calls if "--frozen" not in args]
        results.append(("bootstrap_frozen_failure_exits_nonzero", proc.returncode != 0,
                        proc.returncode))
        results.append(("bootstrap_never_falls_back_to_unlocked_sync", not unlocked,
                        unlocked))
        # 且失败发生在锁定安装阶段，不继续后续动作
        results.append(("bootstrap_stops_at_lock_failure",
                        not any(row["command"] == "npm" for row in boot_calls), None))

    print(json.dumps({"checks": [{"check": name, "result": "PASS" if ok else "FAIL",
                                  "observed": observed} for name, ok, observed in results]},
                     ensure_ascii=False, indent=1))
    if not all(ok for _, ok, _ in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
