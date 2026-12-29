#!/usr/bin/env python3
"""本工具创建资源的登记账本（F05/R2-03：只清理可核验属于本工具创建的对象）。

账本文件：product/run/ledger.json（不入库、不共享；删除即放弃自动清理权）。

资源身份核验（不得仅凭名称、通用标签或 PID/命令片段）：
- processes:  pid + 规范化启动时间 + 完整命令行。macOS 的 ps lstart 含不定宽
              空格（"Sun Dec  6 ..."），用正则按固定形态解析并归一化空白，
              可区分同一 PID 被不同进程复用（R2-03）。
- databases:  名称 + 实例 + 数据库服务定位（host:port）+ 数据库 oid。
              drop 前重新核对服务定位与 oid，可识别同名替换或换服务后的误删。
- containers: 名称 + 镜像 + 不可变容器 ID。删除前重新核对 .Id 与镜像标签，
              可识别同名替换的容器。

用法：
    ledger.py list
    ledger.py record-db <name> <instance> <admin-locator> <oid>
    ledger.py db-entry <name>          # 打印登记项 JSON（无记录输出空）
    ledger.py has-db <name>
    ledger.py forget-db <name>
    ledger.py record-process <key> <pid> <expected-command-substring>
    ledger.py verify-process <key>     # 现场核验：存活 + 启动身份一致 + 命令匹配
    ledger.py forget-process <key>
    ledger.py record-container <name> <image> <container-id>
    ledger.py container-id <name>      # 打印登记的容器 ID（无记录输出空）
    ledger.py has-container <name>
    ledger.py forget-container <name>
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

PRODUCT_ROOT = Path(__file__).resolve().parents[1]
LEDGER = Path(__import__("os").environ.get("CF_LEDGER_FILE",
                                           PRODUCT_ROOT / "run" / "ledger.json"))

# macOS/Linux ps lstart 形态："Sun Dec  6 12:11:14 2026"（日前可有双空格）
_PS_LINE = re.compile(
    r"^\s*(\w{3}\s+\w{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+\d{4})\s+(.*)$", re.DOTALL)


def _normalize(text: str) -> str:
    return " ".join(text.split())


def ps_identity(pid: int) -> tuple[str, str] | None:
    """返回 (规范化启动时间, 命令行)；进程不存在或输出形态异常返回 None。"""
    probe = subprocess.run(["ps", "-p", str(pid), "-o", "lstart=,command="],
                           capture_output=True, text=True)
    if probe.returncode != 0:
        return None
    match = _PS_LINE.match(probe.stdout.strip())
    if not match:
        return None
    return _normalize(match.group(1)), match.group(2).strip()


def load() -> dict:
    if not LEDGER.is_file():
        return {"databases": {}, "processes": {}, "containers": {}}
    data = json.loads(LEDGER.read_text())
    for key in ("databases", "processes", "containers"):
        data.setdefault(key, {})
    return data


def save(data: dict) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True))


def record_process(key: str, pid: int, expect: str) -> None:
    identity = ps_identity(pid)
    if identity is None:
        raise SystemExit(f"无法登记进程：pid {pid} 当前不存在或启动身份不可读")
    lstart, command = identity
    data = load()
    data["processes"][key] = {"pid": pid, "lstart": lstart, "command": command,
                              "expect": expect,
                              "recorded": time.strftime("%Y-%m-%d %H:%M:%S")}
    save(data)
    print(f"已登记进程 {key} (pid {pid})")


def verify_process(key: str) -> int:
    """现场核验进程归属：存活、启动身份与登记一致、命令行匹配（防 PID 复用）。"""
    entry = load()["processes"].get(key)
    if entry is None:
        print(f"账本无进程记录: {key}")
        return 1
    pid = int(entry["pid"])
    identity = ps_identity(pid)
    if identity is None:
        print(f"进程已退出: {key} (pid {pid})")
        return 2
    lstart, command = identity
    if not entry.get("lstart") or lstart != entry["lstart"]:
        print(f"启动身份与登记不一致（疑似 PID 复用），保留不处理: {key} (pid {pid})")
        return 3
    if entry["expect"] not in command:
        print(f"命令行与登记特征不符，保留不处理: {key} (pid {pid})")
        return 3
    print(str(pid))
    return 0


def main() -> None:
    args = sys.argv[1:]
    if not args:
        raise SystemExit(__doc__)
    action, rest = args[0], args[1:]
    if action == "list":
        print(json.dumps(load(), ensure_ascii=False, indent=1, sort_keys=True))
    elif action == "record-db":
        data = load()
        data["databases"][rest[0]] = {
            "instance": rest[1], "admin": rest[2], "oid": int(rest[3]),
            "system_id": rest[4] if len(rest) > 4 else None,
            "created": time.strftime("%Y-%m-%d %H:%M:%S")}
        save(data)
    elif action == "db-entry":
        entry = load()["databases"].get(rest[0])
        if entry:
            print(json.dumps(entry, ensure_ascii=False, sort_keys=True))
    elif action == "has-db":
        raise SystemExit(0 if rest[0] in load()["databases"] else 1)
    elif action == "forget-db":
        data = load()
        data["databases"].pop(rest[0], None)
        save(data)
    elif action == "record-process":
        record_process(rest[0], int(rest[1]), rest[2])
    elif action == "verify-process":
        raise SystemExit(verify_process(rest[0]))
    elif action == "forget-process":
        data = load()
        data["processes"].pop(rest[0], None)
        save(data)
    elif action == "record-container":
        data = load()
        entry = {"image": rest[1], "container_id": rest[2],
                 "created": time.strftime("%Y-%m-%d %H:%M:%S")}
        # 可选第 4/5 参数：创建时记录的数据库服务定位与标识（R5-04）
        if len(rest) > 3:
            entry["admin"] = rest[3]
        if len(rest) > 4:
            entry["system_id"] = rest[4]
        data["containers"][rest[0]] = entry
        save(data)
    elif action == "record-service":
        # 为已登记容器补记其数据库服务定位与标识（创建容器时确定，R5-04）
        data = load()
        entry = data["containers"].get(rest[0])
        if entry is None:
            raise SystemExit(f"账本无容器记录: {rest[0]}")
        entry["admin"], entry["system_id"] = rest[1], rest[2]
        save(data)
    elif action == "container-entry":
        entry = load()["containers"].get(rest[0])
        if entry:
            print(json.dumps(entry, ensure_ascii=False, sort_keys=True))
    elif action == "container-id":
        entry = load()["containers"].get(rest[0])
        if entry and entry.get("container_id"):
            print(entry["container_id"])
    elif action == "has-container":
        raise SystemExit(0 if rest[0] in load()["containers"] else 1)
    elif action == "forget-container":
        data = load()
        data["containers"].pop(rest[0], None)
        save(data)
    else:
        raise SystemExit(f"未知操作: {action}")


if __name__ == "__main__":
    main()
