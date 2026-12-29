"""CF-WO-005 W03：真实操作系统子进程与真实远端替身的外部调用恢复。

真实子进程（uvicorn）+ SIGKILL 真实退出，不用 in-process 近似代替。屏障
（/test/hold）只确定先后次序，不推断真实故障频率：

- A：编号已保存后退出重启——只按原编号查询原任务，不重复提交；
- B：提交已到远端但响应/编号未保存（response-hold）——声明按原请求查询的
      服务可安全查回并继续，不重复提交；
- C：同一窗口但服务未声明按原请求查询——保留待核对，不做远端调用、不假设
      成功或失败（远端实际已写入时绝不显示为无效）；
- D：远端查询暂时失败——已知编号保留、受理状态不变、任务不重提；
- E：已批准但发送未开始（武装屏障构造）的重启恢复——按已批准且前提仍有效
      的规则启动一次发送。
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import httpx
import pytest

from conftest import ADMIN_BASE, USERS, launch_standin, login, new_session

PRODUCT = Path(__file__).resolve().parents[2]
BACKEND = PRODUCT / "backend"

pytestmark = pytest.mark.asyncio


def launch_host(database: str, external_url: str, port: int = 0):
    sock = __import__("socket").socket(__import__("socket").AF_INET,
                                       __import__("socket").SOCK_STREAM)
    sock.setsockopt(__import__("socket").SOL_SOCKET,
                    __import__("socket").SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(128)
    port = sock.getsockname()[1]
    env = os.environ.copy()
    env["CF_DB_URL_REVIEW_LAB"] = (
        f"{ADMIN_BASE.replace('postgresql://', 'postgresql+psycopg://', 1)}/{database}")
    env["CF_SYNTHETIC_USERS"] = "alice:Synthetic-Alice-123,bob:Synthetic-Bob-123"
    env["CF_EXTERNAL_DOC_EXCHANGE"] = external_url
    process = subprocess.Popen(
        [sys.executable, "-m", "foundation.server", "--instance", "review-lab",
         "--fd", str(sock.fileno())],
        cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        pass_fds=(sock.fileno(),), start_new_session=True)
    sock.close()
    base = f"http://127.0.0.1:{port}"
    for _ in range(400):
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
    os.kill(process.pid, signal.SIGKILL)
    process.wait(timeout=10)


async def wait_run(client, run_id: str, states, timeout: float = 30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = (await client.get(f"/api/runs/{run_id}")).json()
        if run["status"] in states:
            return run
        await asyncio.sleep(0.1)
    raise AssertionError(f"运行 {run_id} 未达到 {states}：{(run['error'] or '')[:200]}")


async def wait_stats(client, key, value=1, timeout: float = 30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        stats = (await client.get("/test/stats")).json()
        if key == "response_held":
            if bool(stats["response_held"]) == bool(value):
                return stats
        elif stats["posts"].get(key, 0) >= value:
            return stats
        await asyncio.sleep(0.05)
    raise AssertionError(f"远端统计 {key} 未达到 {value}: {stats}")


async def propose_async(client, session, request_id, note, version):
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": "review_lab.remote_review_task",
        "prompt": "外部复核",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": "001", "version": version},
                 "draft": {"note": note}, "draft_base_version": version},
        "delay_ms": 5})
    assert response.status_code == 202, response.text
    return response.json()["id"]


async def propose_publish(client, session, request_id, note, version, doc_id="001"):
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": "review_lab.propose_publish",
        "prompt": "发布到外部交换",
        "page": {"page_id": "review_lab.document",
                 "object": {"type": "review_lab.document", "id": doc_id, "version": version},
                 "draft": {"note": note}, "draft_base_version": version},
        "delay_ms": 5})
    assert response.status_code == 202, response.text
    run = await wait_run(client, response.json()["id"], {"waiting_action"})
    return run


async def refresh(client, run_id):
    response = await client.post(f"/api/runs/{run_id}/external-refresh")
    assert response.status_code == 200, response.text
    return response.json()


async def test_process_restart_external_calls(db_names):
    database = db_names()
    ext_proc, ext_base = launch_standin()
    remote = httpx.AsyncClient(base_url=ext_base, timeout=30)
    try:
        # ================= A：编号已保存后真实退出，重启后只查原任务 ============
        host, port = launch_host(database, ext_base)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            session = await new_session(client, "外部恢复 A")
            run_id = await propose_async(client, session, "pa-1", "复核A", "1")
            run = await wait_run(client, run_id, {"waiting_external"})
            call = run["external_calls"][0]
            task_id_a = call["task_id"]
            assert call["status"] == "accepted" and task_id_a
        kill(host)

        host, port = launch_host(database, ext_base)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            run = (await client.get(f"/api/runs/{run_id}")).json()
            assert run["status"] == "waiting_external", "新进程仍按已保存编号查询原任务"
            assert run["external_calls"][0]["task_id"] == task_id_a
            result = await refresh(client, run_id)
            assert any("仍在处理中" in n for n in result["refresh"])
            before = (await remote.get("/test/stats")).json()["posts"]["/tasks"]
            await remote.post(f"/test/tasks/{task_id_a}/complete")
            result = await refresh(client, run_id)
            result = result["run"]
            assert result["status"] == "waiting_action"
            decided = await client.post(
                f"/api/actions/{result['action']['id']}/decision",
                json={"decision": "confirm"})
            assert decided.status_code == 200
            final = await wait_run(client, run_id, {"succeeded"})
            doc = (await client.get("/api/business/documents/001")).json()
            assert doc["note"] == "[外部复核] 复核A" and doc["version"] == "2"
            stats = (await remote.get("/test/stats")).json()
            assert stats["posts"]["/tasks"] == before == 1, "重启与恢复都不重复提交"
        kill(host)

        # ================= B：提交已到远端，响应/编号未保存——按原请求查回 ======
        await remote.post("/test/hold")
        host, port = launch_host(database, ext_base)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            session = await new_session(client, "外部恢复 B")
            version = (await client.get("/api/business/documents/001")).json()["version"]
            run_id_b = await propose_async(client, session, "pb-1", "复核B", version)
            await wait_stats(remote, "/tasks", 2)          # 远端已受理
            await wait_stats(remote, "response_held")      # 响应已冻结（编号未返回）
        kill(host)                                         # 在提交在途时真实退出
        await remote.post("/test/release")

        host, port = launch_host(database, ext_base)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            run = (await client.get(f"/api/runs/{run_id_b}")).json()
            call = next(c for c in run["external_calls"])
            assert run["status"] == "needs_review", "提交结果不明→待核对，不自动重提"
            assert call["task_id"] is None
            result = await refresh(client, run_id_b)
            assert any("查回" in n for n in result["refresh"])
            run = result["run"]
            task_id_b = run["external_calls"][0]["task_id"]
            assert task_id_b, "声明支撑原请求查询的服务可安全查回任务编号"
            assert run["status"] == "waiting_external"
            before = (await remote.get("/test/stats")).json()["posts"]["/tasks"]
            await remote.post(f"/test/tasks/{task_id_b}/complete")
            result = await refresh(client, run_id_b)
            assert result["run"]["status"] == "waiting_action"
            decided = await client.post(
                f"/api/actions/{result['run']['action']['id']}/decision",
                json={"decision": "confirm"})
            assert decided.status_code == 200
            await wait_run(client, run_id_b, {"succeeded"})
            doc = (await client.get("/api/business/documents/001")).json()
            assert doc["note"] == "[外部复核] 复核B"
            stats = (await remote.get("/test/stats")).json()
            assert stats["posts"]["/tasks"] == before == 2, "查回不重复提交（远端只受理一次）"
        kill(host)

        # ================= C：同一窗口但服务未声明原请求查询——保留待核对 =======
        await remote.post("/test/hold")
        host, port = launch_host(database, ext_base)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            version = (await client.get("/api/business/documents/001")).json()["version"]
            session = await new_session(client, "外部恢复 C")
            # 与 B/E 隔离的独立对象（远端前提规则按对象版本判定）
            run_c = await propose_publish(client, session, "pc-1", "发布C", "1", doc_id="002")
            action_c = run_c["action"]["id"]
            decided = await client.post(f"/api/actions/{action_c}/decision",
                                        json={"decision": "confirm"})
            assert decided.status_code == 200
            await wait_stats(remote, "/exchange/publish", 1)   # 远端已受理
            await wait_stats(remote, "response_held")          # 响应未返回
        kill(host)
        await remote.post("/test/release")

        host, port = launch_host(database, ext_base)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            run = (await client.get(f"/api/runs/{run_c['id']}")).json()
            assert run["status"] == "needs_review"
            action = (await client.get(f"/api/actions/{action_c}")).json()
            assert action["status"] == "needs_review", "不明确，不假设成功或失败"
            result = await refresh(client, run_c["id"])
            assert any("本地安全查看" in n and "不重发" in n for n in result["refresh"]), \
                "服务未声明原请求查询：刷新只做安全本地查看，不重新提交"
            entry = (await remote.get("/exchange/entries/002")).json()
            assert entry["note"] == "发布C", \
                "远端实际已生效——待核对如实保留，绝不显示为未发生"
            stats = (await remote.get("/test/stats")).json()
            assert stats["posts"]["/exchange/publish"] == 1
            # 相反决定与普通操作都不能把该状态改判为成功/失败
            conflict = await client.post(f"/api/actions/{action_c}/decision",
                                         json={"decision": "reject"})
            assert conflict.status_code == 409
        kill(host)

        # ================= D：远端查询暂时失败——编号保留、不重提 ==============
        host, port = launch_host(database, ext_base)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            version = (await client.get("/api/business/documents/001")).json()["version"]
            session = await new_session(client, "外部恢复 D")
            run_d = await propose_async(client, session, "pd-1", "复核D", version)
            run_d = await wait_run(client, run_d, {"waiting_external"})
            task_id_d = run_d["external_calls"][0]["task_id"]
            await remote.post("/test/query-block", params={"enabled": "true"})
            result = await refresh(client, run_d["id"])
            assert any("暂时失败" in n for n in result["refresh"])
            call = result["run"]["external_calls"][0]
            assert call["task_id"] == task_id_d and call["status"] == "accepted"
            await remote.post("/test/query-block", params={"enabled": "false"})
            before = (await remote.get("/test/stats")).json()["posts"]["/tasks"]
            await remote.post(f"/test/tasks/{task_id_d}/complete")
            result = await refresh(client, run_d["id"])
            assert result["run"]["status"] == "waiting_action"
            stats = (await remote.get("/test/stats")).json()
            assert stats["posts"]["/tasks"] == before, "查询暂失败期间的刷新不重新提交"
        kill(host)

        # ================= E：已批准未发送的真实重启恢复 ========================
        host, port = launch_host(database, ext_base)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            version = (await client.get("/api/business/documents/001")).json()["version"]
            session = await new_session(client, "外部恢复 E")
            run_e = await propose_publish(client, session, "pe-1", "发布E", version)
            action_e = run_e["action"]["id"]
            armed = await client.post(f"/api/test/actions/{action_e}/arm-send-hold")
            assert armed.status_code == 200
            decided = await client.post(f"/api/actions/{action_e}/decision",
                                        json={"decision": "confirm"})
            assert decided.status_code == 200
            assert decided.json()["status"] == "external_pending"
            run = (await client.get(f"/api/runs/{run_e['id']}")).json()
            assert run["status"] == "waiting_external"
            await asyncio.sleep(0.3)
            stats = (await remote.get("/test/stats")).json()
            assert stats["posts"]["/exchange/publish"] == 1, \
                "已批准但被屏障挡住：远端提交次数仍为零（不增加）"
        kill(host)   # 发送未开始即真实退出

        host, port = launch_host(database, ext_base)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            final = await wait_run(client, run_e["id"], {"succeeded"})
            entry = (await remote.get("/exchange/entries/001")).json()
            assert entry["note"] == "发布E"
            stats = (await remote.get("/test/stats")).json()
            assert stats["posts"]["/exchange/publish"] == 2, \
                "明确未开始的已批准意图按规则在新进程启动恰好一次"
        kill(host)
    finally:
        await remote.aclose()
        ext_proc.kill()          # 合成替身直接结束（独立合成存储随进程消失）
        ext_proc.wait(timeout=10)
