#!/usr/bin/env python3
"""浏览器证据夹具（F05）：只创建、使用并清理本子命令自己登记的随机临时资源。

- start：创建两个随机临时库（cf_product_brow_ 前缀）、把前端构建到独立临时
  目录、在随机端口启动两个实例子进程；全部记录到状态文件。
- restart-review：只强制结束并重启夹具自己启动的 review-lab 子进程（先核验
  进程命令行归属，防 PID 复用误杀），端口与临时库不变。
- stop：只停止状态文件登记的子进程（核验命令行后终止）、只删除状态文件登记
  的随机临时库（前缀断言），并移除夹具工作目录与状态文件。

不使用固定容器名、数据库名前缀或进程命令片段作为"本轮创建"的证明；
状态文件之外的任何资源一概不触碰。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql

PRODUCT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_PYTHON = PRODUCT_ROOT / "backend/.venv/bin/python"
RUN_DIR = PRODUCT_ROOT / "run"
ADMIN = os.environ.get("CF_DB_ADMIN_URL",
                       "postgresql://cf_product:cf_product_local@127.0.0.1:55441/postgres")
DB_PREFIX = "cf_product_brow_"
USERS = "alice:Synthetic-Alice-123,bob:Synthetic-Bob-123"

# macOS/Linux ps lstart 形态（日前可有双空格）；与 tools/ledger.py 同一解析规则
_PS_LINE = re.compile(
    r"^\s*(\w{3}\s+\w{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+\d{4})\s+(.*)$", re.DOTALL)


def ps_identity(pid: int):
    probe = subprocess.run(["ps", "-p", str(pid), "-o", "lstart=,command="],
                           capture_output=True, text=True)
    if probe.returncode != 0:
        return None
    match = _PS_LINE.match(probe.stdout.strip())
    if not match:
        return None
    return " ".join(match.group(1).split()), match.group(2).strip()


def database_url(name: str) -> str:
    # CF-WO-003：由 ADMIN（CF_DB_ADMIN_URL）的服务基址派生，支持重定向到
    # 自行新建的隔离服务；默认值与既往行为一致。
    base = ADMIN.rsplit("/", 1)[0]
    base = base.replace("postgresql://", "postgresql+psycopg://", 1)
    return f"{base}/{name}"


def launch(workdir: Path, instance: str, database: str, log, port: int = 0,
           standin_url: str | None = None, model_standin_url: str | None = None):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(128)
    port = sock.getsockname()[1]
    env = os.environ.copy()
    key = instance.replace("-", "_").upper()
    env[f"CF_DB_URL_{key}"] = database_url(database)
    env[f"CF_FRONTEND_DIR_{key}"] = str(workdir / "dist" / instance)
    env["CF_SYNTHETIC_USERS"] = USERS
    # CF-WO-005：可信外部服务地址由服务端环境变量提供（隔离夹具指向本轮
    # 自建的随机端口替身）；浏览器/模型不会获得或替换地址
    if standin_url:
        env["CF_EXTERNAL_DOC_EXCHANGE" if instance == "review-lab" else "CF_EXTERNAL_DEALER_SYNC"] = standin_url
    # CF-WO-006：可信模型端点同样只由服务端环境变量提供（本轮自建模型协议替身）
    if model_standin_url:
        env["CF_MODEL_DEFAULT_URL"] = model_standin_url
    try:
        process = subprocess.Popen(
            [str(BACKEND_PYTHON), "-m", "foundation.server", "--instance", instance,
             "--fd", str(sock.fileno())],
            cwd=PRODUCT_ROOT / "backend", env=env, stdout=log, stderr=subprocess.STDOUT,
            pass_fds=(sock.fileno(),), start_new_session=True)
    finally:
        sock.close()
    base = f"http://127.0.0.1:{port}"
    for _ in range(300):
        if process.poll() is not None:
            raise RuntimeError(f"{instance} 夹具实例启动失败（日志见状态文件）")
        try:
            with urllib.request.urlopen(base + "/api/health", timeout=1) as response:
                if response.status == 200:
                    return process, port
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            time.sleep(0.1)
    process.terminate()
    raise RuntimeError(f"{instance} 夹具实例启动超时")


def launch_standin(log, port: int = 0):
    """CF-WO-005：启动独立合成远端替身子进程（进程内合成存储，随机端口）。"""
    return _launch_module(log, "standin", "/test/stats", port)


def launch_model_standin(log, port: int = 0):
    """CF-WO-006：启动独立模型协议替身子进程（OpenAI chat completions 合成替身，
    进程内脚本队列与请求捕获，随机端口；不访问实例数据库、不外发请求）。"""
    return _launch_module(log, "modelstandin", "/test/stats", port)


def _launch_module(log, module: str, health_path: str, port: int = 0):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(128)
    port = sock.getsockname()[1]
    try:
        process = subprocess.Popen(
            [str(BACKEND_PYTHON), "-m", module, "--fd", str(sock.fileno())],
            cwd=PRODUCT_ROOT / "backend", env=os.environ.copy(), stdout=log,
            stderr=subprocess.STDOUT, pass_fds=(sock.fileno(),), start_new_session=True)
    finally:
        sock.close()
    base = f"http://127.0.0.1:{port}"
    for _ in range(300):
        if process.poll() is not None:
            raise RuntimeError(f"{module} 夹具子进程启动失败（日志见状态文件）")
        try:
            with urllib.request.urlopen(base + health_path, timeout=1) as response:
                if response.status == 200:
                    return process, port
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            time.sleep(0.1)
    process.terminate()
    raise RuntimeError(f"{module} 夹具子进程启动超时")


def verify_own(pid: int, instance: str, recorded_lstart: str | None = None) -> bool:
    """R2-03：进程归属核验 = 命令行特征 + 启动身份一致（防 PID 复用）。"""
    identity = ps_identity(pid)
    if identity is None:
        return False
    lstart, command = identity
    if f"foundation.server --instance {instance}" not in command:
        return False
    if recorded_lstart and lstart != recorded_lstart:
        return False
    return True


def verify_own_standin(pid: int, recorded_lstart: str | None = None) -> bool:
    """合成替身子进程归属核验（独立模块名 + 启动身份一致性）。"""
    return _verify_own_module(pid, "standin", recorded_lstart)


def verify_own_model_standin(pid: int, recorded_lstart: str | None = None) -> bool:
    """CF-WO-006：模型协议替身子进程归属核验（独立模块名 + 启动身份一致性）。"""
    return _verify_own_module(pid, "modelstandin", recorded_lstart)


def _verify_own_module(pid: int, module: str, recorded_lstart: str | None = None) -> bool:
    identity = ps_identity(pid)
    if identity is None:
        return False
    lstart, command = identity
    if f"-m {module}" not in command or "foundation.server" in command:
        return False
    if recorded_lstart and lstart != recorded_lstart:
        return False
    return True


def stop_standin(entry: dict) -> None:
    _stop_module(entry, verify_own_standin)


def stop_model_standin(entry: dict) -> None:
    _stop_module(entry, verify_own_model_standin)


def _stop_module(entry: dict, verify) -> None:
    pid = entry["pid"]
    if not verify(pid, entry.get("lstart")):
        print(f"跳过替身 pid {pid}：启动身份或命令不符，不处理")
        return
    os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        if subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode != 0:
            return
        time.sleep(0.1)
    os.kill(pid, signal.SIGKILL)


def stop_instance(instance: str, entry: dict) -> None:
    pid = entry["pid"]
    if not verify_own(pid, instance, entry.get("lstart")):
        print(f"跳过 pid {pid}：启动身份或命令行与登记不符（可能已退出或 PID 复用），不处理")
        return
    os.kill(pid, signal.SIGTERM)
    for _ in range(50):
        if subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode != 0:
            return
        time.sleep(0.1)
    os.kill(pid, signal.SIGKILL)


def load_state(path: Path) -> dict:
    return json.loads(path.read_text())


def save_state(path: Path, state: dict) -> None:
    path.write_text(json.dumps(state, ensure_ascii=False, indent=1))


def cmd_start(state_path: Path) -> None:
    tag = uuid4().hex[:10]
    workdir = RUN_DIR / f"browser-evidence-{tag}"
    workdir.mkdir(parents=True)
    logs = {}
    processes = {}
    dbs = []
    try:
        # 前端构建到夹具独立目录（不覆盖开发实例使用的 dist/）
        for instance, domain in (("review-lab", "review_lab"), ("pricing-lab", "pricing_lab")):
            env = os.environ.copy()
            env["CF_INSTANCE"] = instance
            env["CF_DIST_ROOT"] = str(workdir / "dist")
            env["CF_MANIFEST"] = str(PRODUCT_ROOT / f"backend/domains/{domain}/manifest.json")
            subprocess.run(["npm", "run", "build"], cwd=PRODUCT_ROOT / "frontend",
                           env=env, check=True, stdout=subprocess.DEVNULL)
        with psycopg.connect(ADMIN, autocommit=True) as admin:
            for suffix in ("review", "pricing"):
                name = DB_PREFIX + suffix + "_" + tag
                admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
                dbs.append(name)
        urls = {}
        # CF-WO-005：合成远端替身（独立进程与独立合成存储，随机端口）；以服务端
        # 环境变量把可信地址提供给 review-lab 实例
        standin_log = open(workdir / "standin.log", "w")
        logs["standin"] = standin_log
        standin_proc, standin_port = launch_standin(standin_log)
        standin_identity = ps_identity(standin_proc.pid)
        standin_url = f"http://127.0.0.1:{standin_port}"
        # CF-WO-006：模型协议替身（独立进程，随机端口）；同样只经服务端环境变量提供
        model_log = open(workdir / "modelstandin.log", "w")
        logs["modelstandin"] = model_log
        model_proc, model_port = launch_model_standin(model_log)
        model_identity = ps_identity(model_proc.pid)
        model_standin_url = f"http://127.0.0.1:{model_port}"
        for instance, db in zip(("review-lab", "pricing-lab"), dbs, strict=True):
            log = open(workdir / f"{instance}.log", "w")
            logs[instance] = log
            process, port = launch(workdir, instance, db, log,
                                   standin_url=standin_url,
                                   # CF-WO-011：两个领域都声明了模型资源（工作助手）；
                                   # 可信端点只经服务端环境变量提供
                                   model_standin_url=model_standin_url)
            identity = ps_identity(process.pid)
            processes[instance] = {"pid": process.pid, "port": port, "db": db,
                                   "lstart": identity[0] if identity else None,
                                   "log": str(workdir / f"{instance}.log")}
            urls[instance] = f"http://127.0.0.1:{port}"
        state = {"tag": tag, "workdir": str(workdir), "dbs": dbs, "instances": processes,
                 "standin": {"pid": standin_proc.pid, "port": standin_port,
                             "lstart": standin_identity[0] if standin_identity else None,
                             "log": str(workdir / "standin.log")},
                 "standin_url": standin_url,
                 "model_standin": {"pid": model_proc.pid, "port": model_port,
                                   "lstart": model_identity[0] if model_identity else None,
                                   "log": str(workdir / "modelstandin.log")},
                 "model_standin_url": model_standin_url}
        save_state(state_path, state)
        print(json.dumps({"state": str(state_path), "review_url": urls["review-lab"],
                          "pricing_url": urls["pricing-lab"],
                          "standin_url": standin_url,
                          "model_standin_url": model_standin_url}))
    except BaseException:
        for name, entry in processes.items():
            stop_instance(name, entry)
        for proc in (locals().get("standin_proc"), locals().get("model_proc")):
            if proc is not None and proc.poll() is None:
                os.kill(proc.pid, signal.SIGKILL)
        for log in logs.values():
            log.close()
        with psycopg.connect(ADMIN, autocommit=True) as admin:
            for name in dbs:
                assert name.startswith(DB_PREFIX)
                admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
        shutil.rmtree(workdir, ignore_errors=True)
        raise


def cmd_restart_review(state_path: Path) -> None:
    state = load_state(state_path)
    entry = state["instances"]["review-lab"]
    pid = entry["pid"]
    if not verify_own(pid, "review-lab", entry.get("lstart")):
        raise SystemExit(f"拒绝重启：pid {pid} 启动身份或命令行与夹具登记不符（疑似 PID 复用）")
    os.kill(pid, signal.SIGKILL)
    for _ in range(50):
        if subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode != 0:
            break
        time.sleep(0.1)
    log = open(entry["log"], "a")
    process, port = launch(Path(state["workdir"]), "review-lab", entry["db"], log,
                           port=entry["port"], standin_url=state.get("standin_url"),
                           model_standin_url=state.get("model_standin_url"))
    identity = ps_identity(process.pid)
    entry["pid"] = process.pid
    entry["lstart"] = identity[0] if identity else None
    save_state(state_path, state)
    print(json.dumps({"event": "review-restarted", "old_pid": pid, "new_pid": process.pid,
                      "review_url": f"http://127.0.0.1:{port}"}))


def cmd_stop(state_path: Path) -> None:
    if not state_path.is_file():
        print("状态文件不存在：无可清理的夹具资源")
        return
    state = load_state(state_path)
    for name, entry in state["instances"].items():
        stop_instance(name, entry)
    if state.get("standin"):
        stop_standin(state["standin"])
    if state.get("model_standin"):
        stop_model_standin(state["model_standin"])
    with psycopg.connect(ADMIN, autocommit=True) as admin:
        for name in state["dbs"]:
            assert name.startswith(DB_PREFIX), f"拒绝删除非夹具前缀数据库: {name}"
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                sql.Identifier(name)))
    shutil.rmtree(state["workdir"], ignore_errors=True)
    state_path.unlink()
    print("已清理本夹具登记的全部资源（子进程/随机临时库/工作目录）")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "restart-review", "stop"])
    parser.add_argument("--state", required=True)
    args = parser.parse_args()
    state_path = Path(args.state).resolve()
    if not str(state_path).startswith(str(RUN_DIR.resolve()) + os.sep):
        raise SystemExit("状态文件必须位于 product/run/ 内")
    if args.action == "start":
        cmd_start(state_path)
    elif args.action == "restart-review":
        cmd_restart_review(state_path)
    else:
        cmd_stop(state_path)


if __name__ == "__main__":
    main()
