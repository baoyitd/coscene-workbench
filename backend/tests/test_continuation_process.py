"""CF-WO-004 W02：真实操作系统子进程的等待找回与继续恢复。

真实子进程（uvicorn 独立进程）+ SIGKILL 真实退出，不用 in-process 近似代替：
- 已确认尚未开始（test_hold 屏障构造的可继续状态）在新进程中恢复并完成；
- 已开始后中断：SIGKILL 后新进程明确标为中断，不盲目重跑；
- 已保存等待在新进程找回并确认继续；其他用户读取不到不属于自己的等待。
屏障与注入只用于确定性构造，不推断真实故障频率。
"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import httpx
import pytest
import psycopg
from sqlalchemy import update

from conftest import ADMIN_DSN, ADMIN_BASE, USERS, dsn, login, new_session
from foundation.data import Run

PRODUCT = Path(__file__).resolve().parents[2]
BACKEND = PRODUCT / "backend"
PYTHON = BACKEND / ".venv/bin/python"
SYNTHETIC = "alice:Synthetic-Alice-123,bob:Synthetic-Bob-123"


def launch(database: str, port: int = 0) -> tuple[subprocess.Popen, int]:
    """以 --fd 传接真实监听套接字启动一个实例子进程（随机端口）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(128)
    port = sock.getsockname()[1]
    env = os.environ.copy()
    env["CF_DB_URL_REVIEW_LAB"] = f"{ADMIN_BASE.replace('postgresql://', 'postgresql+psycopg://', 1)}/{database}"
    env["CF_SYNTHETIC_USERS"] = SYNTHETIC
    process = subprocess.Popen(
        [str(PYTHON), "-m", "foundation.server", "--instance", "review-lab",
         "--fd", str(sock.fileno())],
        cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        pass_fds=(sock.fileno(),), start_new_session=True)
    sock.close()
    base = f"http://127.0.0.1:{port}"
    for _ in range(300):
        if process.poll() is not None:
            raise RuntimeError("实例子进程启动失败")
        try:
            with urllib.request.urlopen(base + "/api/health", timeout=1) as response:
                if response.status == 200:
                    return process, port
        except (urllib.error.URLError, TimeoutError):
            time.sleep(0.1)
    process.terminate()
    raise RuntimeError("实例子进程启动超时")


def kill(process: subprocess.Popen) -> None:
    """真实强制退出（SIGKILL），等待子进程退出。"""
    os.kill(process.pid, signal.SIGKILL)
    process.wait(timeout=10)


async def agent_propose(client, session, request_id, version, draft_note):
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": "review_lab.review_note_agent",
        "prompt": "Agent 候选",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001",
                            "version": version},
                 "draft": {"note": draft_note}, "draft_base_version": version},
        "delay_ms": 10})
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    for _ in range(200):
        run = (await client.get(f"/api/runs/{run_id}")).json()
        if run["status"] == "waiting_action":
            return run
        await asyncio.sleep(0.05)
    raise AssertionError("未进入待确认")


async def wait_status(client, run_id, states, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = (await client.get(f"/api/runs/{run_id}")).json()
        if run["status"] in states:
            return run
        await asyncio.sleep(0.1)
    raise AssertionError(f"运行未达到 {states}")


def patch_continuation(database: str, run_id: str, **changes) -> None:
    with psycopg.connect(f"{ADMIN_BASE}/{database}", autocommit=True) as conn:
        spec = conn.execute(
            "SELECT continuation FROM foundation_runs WHERE id=%s", (run_id,)).fetchone()[0]
        spec = dict(spec)
        spec.update(changes)
        conn.execute("UPDATE foundation_runs SET continuation=%s WHERE id=%s",
                     (psycopg.types.json.Json(spec), run_id))


async def test_real_process_restart_recovers_saved_wait_and_continuation(db_names):
    """真实子进程：已保存等待 + 已确认尚未开始的继续，经真实退出/重启恢复。"""
    database = db_names()

    # ---- 进程 P1：候选 → 确认（以屏障构造"已确认尚未开始"）→ 真实强制退出 ----
    p1, port1 = launch(database)
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port1}",
                                     timeout=30) as alice:
            await login(alice, "alice")
            session = await new_session(alice, "真实进程恢复")
            run = await agent_propose(alice, session, "cp-1", "1", "真实恢复草稿")
            patch_continuation(database, run["id"],
                               input={"document_id": "001", "test_hold": True})
            decided = await alice.post(f"/api/actions/{run['action']['id']}/decision",
                                       json={"decision": "confirm"})
            assert decided.status_code == 200 and decided.json()["status"] == "committed"
            held = await wait_status(alice, run["id"], {"continuation_ready"})
            assert held["result"] is None, "已确认但继续尚未开始（屏障持有）"
            run_id = run["id"]
            action_id = run["action"]["id"]
            session_id = session
    finally:
        kill(p1)

    # ---- 进程 P2（新进程，同库）：继续按明确规则恢复；等待动作可确认 ----
    p2, port2 = launch(database)
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port2}",
                                     timeout=30) as alice:
            await login(alice, "alice")
            final = await wait_status(alice, run_id, {"succeeded"})
            assert "复查完成" in final["result"]["display"], \
                "已确认尚未开始的继续在新进程中恢复并完成（不依赖旧进程内存）"
            doc = (await alice.get("/api/business/documents/001")).json()
            assert doc["version"] == "2" and doc["note"] == "[Agent 审阅建议] 真实恢复草稿"
            view = (await alice.get(f"/api/sessions/{session_id}")).json()
            assert any("后续已完成" in m["content"] for m in view["messages"])
            assert any(m["object_id"] == "001" for m in view["messages"])
            # 已保存等待在新进程找回并确认（另一个新候选跨进程）
            doc_now = (await alice.get("/api/business/documents/001")).json()
            run2 = await agent_propose(alice, session_id, "cp-2", doc_now["version"],
                                       "跨进程候选")
            action2 = (await alice.get(f"/api/actions/{run2['action']['id']}")).json()
            assert action2["status"] == "pending"
            decided2 = await alice.post(f"/api/actions/{action2['id']}/decision",
                                        json={"decision": "confirm"})
            assert decided2.status_code == 200
            final2 = await wait_status(alice, run2["id"], {"succeeded"})
            assert "复查完成" in final2["result"]["display"]
            # 其他用户读不到不属于自己的等待
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port2}",
                                         timeout=30) as bob:
                await login(bob, "bob")
                assert (await bob.get(f"/api/actions/{action_id}")).status_code == 404
                assert (await bob.get(f"/api/sessions/{session_id}")).status_code == 404
    finally:
        kill(p2)

    # ---- 进程 P3：继续已开始后强制退出 → 新进程标为中断、不重跑 ----
    p3, port3 = launch(database)
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port3}",
                                     timeout=30) as alice:
            await login(alice, "alice")
            doc_now = (await alice.get("/api/business/documents/001")).json()
            run3 = await agent_propose(alice, session_id, "cp-3", doc_now["version"],
                                       "中断候选")
            patch_continuation(database, run3["id"],
                               input={"document_id": "001", "test_delay_ms": 1500})
            decided3 = await alice.post(f"/api/actions/{run3['action']['id']}/decision",
                                        json={"decision": "confirm"})
            assert decided3.status_code == 200
            running = await wait_status(alice, run3["id"], {"continuation_running"})
            assert running["result"] is None
            run3_id = run3["id"]
    finally:
        kill(p3)  # 在继续步骤已开始、未完成时真实强制退出

    p4, port4 = launch(database)
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port4}",
                                     timeout=30) as alice:
            await login(alice, "alice")
            marked = (await alice.get(f"/api/runs/{run3_id}")).json()
            assert marked["status"] == "continuation_interrupted", \
                "已开始的继续步骤在新进程中标为中断"
            assert marked["result"] is None and "未自动重跑" in marked["error"]
            await asyncio.sleep(2.0)
            stayed = (await alice.get(f"/api/runs/{run3_id}")).json()
            assert stayed["status"] == "continuation_interrupted", \
                "中断的继续步骤不被盲目重跑"
            assert stayed["result"] is None
            doc = (await alice.get("/api/business/documents/001")).json()
            assert doc["note"] == "[Agent 审阅建议] 中断候选", \
                "中断不影响已保存的业务事实（业务已保存，后续未完成可区分）"
    finally:
        kill(p4)
