"""CF-WO-005 R1：F01/F02/F03 定向整改证据。

- F01：编号已持久化、原运行同次中断时退出（确定性构造：受理完成且运行仍写为
  running 的落盘状态——与复验观察的窗口一致）→ 真实结束并重启宿主：运行按原
  编号恢复为远端等待，完成→候选→确认回读、会话删除保护、远端 POST 不增加。
- F02：声明支持原请求查询的远端正式变更——查回回执走与首次发送同一领域核验；
  信封身份匹配但业务对象不符的代表性回执被明确拒绝为待核对，不宣称成功。
- F03：结果映射失败→准确提示、保留待核对证据；修复后同一编号再查才完成；
  同步只读/计算查回回执不自动应用，保留证据与人工处理说明，不再现
  "已处理完成但无结果、会话又可删"的矛盾。
全部在本轮自建隔离服务与真实子进程/替身上验证；屏障只确定次序。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import httpx
import psycopg
import pytest

from conftest import (ADMIN_BASE, INSTANCES, USERS, dsn, launch_standin, login,
                      new_session)

PRODUCT = Path(__file__).resolve().parents[2]
BACKEND = PRODUCT / "backend"
DOMAIN_SRC = BACKEND / "domains" / "review_lab"

pytestmark = pytest.mark.asyncio


def kill(process: subprocess.Popen) -> None:
    os.kill(process.pid, signal.SIGKILL)
    process.wait(timeout=10)


def launch_child(database: str, external_url: str, pkg_root: Path,
                 external_services: dict, port: int = 0):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(128)
    port = sock.getsockname()[1]
    env = os.environ.copy()
    env["CF_CHILD_CONFIG"] = json.dumps(
        {"id": "review-lab", "package": str(pkg_root),
         "external_services": external_services})
    env["CF_CHILD_ROOT"] = str(pkg_root)
    env["CF_CHILD_BACKEND"] = str(BACKEND)
    env["CF_DB_URL_REVIEW_LAB"] = (
        f"{ADMIN_BASE.replace('postgresql://', 'postgresql+psycopg://', 1)}/{database}")
    env["CF_SYNTHETIC_USERS"] = "alice:Synthetic-Alice-123,bob:Synthetic-Bob-123"
    env["CF_EXTERNAL_DOC_EXCHANGE"] = external_url
    process = subprocess.Popen(
        [sys.executable, str(BACKEND / "tests" / "host_child_ext.py"),
         "--fd", str(sock.fileno())],
        cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        pass_fds=(sock.fileno(),), start_new_session=True)
    sock.close()
    base = f"http://127.0.0.1:{port}"
    for _ in range(400):
        if process.poll() is not None:
            raise RuntimeError("可配置宿主子进程启动失败")
        try:
            with urllib.request.urlopen(base + "/api/health", timeout=1) as response:
                if response.status == 200:
                    return process, port
        except (urllib.error.URLError, TimeoutError):
            time.sleep(0.1)
    process.terminate()
    raise RuntimeError("可配置宿主子进程启动超时")


def variant_package(standin_lookup: dict) -> Path:
    """复制领域包副本并按需改写清单中某服务的 lookup_by_request；副本即建即用，
    不修改产品原始包文件。"""
    target = Path(tempfile.mkdtemp(prefix="cf-r1-pkg-")) / "review_lab"
    shutil.copytree(DOMAIN_SRC, target, ignore=shutil.ignore_patterns("__pycache__"))
    manifest_path = target / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    for service in manifest.get("external_services", []):
        if service["id"] in standin_lookup:
            service["lookup_by_request"] = standin_lookup[service["id"]]
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
    return target


async def wait_run(client, run_id: str, states, timeout: float = 30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = (await client.get(f"/api/runs/{run_id}")).json()
        if run["status"] in states:
            return run
        await asyncio.sleep(0.1)
    raise AssertionError(f"运行 {run_id} 未达到 {states}：{(run['error'] or '')[:200]}")


async def refresh(client, run_id: str):
    response = await client.post(f"/api/runs/{run_id}/external-refresh")
    assert response.status_code == 200, response.text
    return response.json()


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


async def test_f01_accepted_run_interrupted_restart_recovers_and_saves(
        db_names):
    """F01: accepted+编号已保存、运行落盘仍为 running 时真实退出→重启恢复与删除保护。"""
    database = db_names()
    pkg = variant_package({})
    ext_proc, ext_base = launch_standin()
    remote = httpx.AsyncClient(base_url=ext_base, timeout=30)
    host = None
    try:
        host, port = launch_child(database, ext_base, pkg, {"doc_exchange": ext_base})
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            session = await new_session(client, "R1 F01")
            run_id = await propose_async(client, session, "r1-f01-1", "复核R1", "1")
            run = await wait_run(client, run_id, {"waiting_external"})
            call = run["external_calls"][0]
            task_id = call["task_id"]
            assert call["status"] == "accepted" and task_id
            # 确定性构造复验观察到的落盘窗口：编号已保存，运行落盘仍为 running
            with psycopg.connect(f"{ADMIN_BASE}/{database}", autocommit=True) as conn:
                conn.execute("UPDATE foundation_runs SET status='running' WHERE id=%s",
                             (run_id,))
        kill(host); host = None

        host, port = launch_child(database, ext_base, pkg, {"doc_exchange": ext_base})
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            run = (await client.get(f"/api/runs/{run_id}")).json()
            assert run["status"] == "waiting_external", \
                "编号已保存的受理调用在重启后按原编号恢复为等待远端（不丢弃）"
            call = run["external_calls"][0]
            assert call["task_id"] == task_id and call["status"] == "accepted"
            deletion = await client.delete(f"/api/sessions/{session}")
            assert deletion.status_code == 409, "未结束外部事项仍阻止会话删除（不丢孤儿）"
            assert "未结束外部事项" in deletion.json()["detail"]

            before = (await remote.get("/test/stats")).json()["posts"]["/tasks"]
            await remote.post(f"/test/tasks/{task_id}/complete")
            result = await refresh(client, run_id)
            assert any("待确认候选" in n for n in result["refresh"])
            run = result["run"]
            assert run["status"] == "waiting_action" and run["action"]
            assert run["external_calls"][0]["status"] == "succeeded"
            decided = await client.post(f"/api/actions/{run['action']['id']}/decision",
                                        json={"decision": "confirm"})
            assert decided.status_code == 200 and decided.json()["status"] == "committed"
            final = await wait_run(client, run_id, {"succeeded"})
            doc = (await client.get("/api/business/documents/001")).json()
            assert doc["note"] == "[外部复核] 复核R1" and doc["version"] == "2"
            stats = (await remote.get("/test/stats")).json()
            assert stats["posts"]["/tasks"] == before == 1, "重启/恢复/确认不重复提交"
            deletion = await client.delete(f"/api/sessions/{session}")
            assert deletion.status_code == 200, "已结束事项可正常删除"
    finally:
        if host is not None:
            kill(host)
        await remote.aclose()
        ext_proc.kill(); ext_proc.wait(timeout=10)
        shutil.rmtree(pkg, ignore_errors=True)


async def test_f03_async_mapping_failure_accurate_note_then_retry(db_names,
                                                                  standin):
    """F03(a)：映射失败时提示不实"已完成进入原运行"→ 保留待核对；处理后按原编号重查完成。"""
    import os
    os.environ["CF_EXTERNAL_DOC_EXCHANGE"] = standin["base"]
    name = db_names()
    instance, root = INSTANCES[0]
    from foundation.instance import create_instance_app
    app = create_instance_app(instance, root, dsn(name), synthetic_users=USERS)
    try:
        async with app.router.lifespan_context(app):
            from conftest import client_for
            async with await client_for(app) as client:
                await login(client, "alice")
                domain = app.state.domain
                handlers = dict(domain.external_handlers)
                original = handlers["review_lab.map_external_review"]
                state = {"fail": True}

                async def flaky(db, actor, context):
                    if state["fail"]:
                        from foundation.contracts import DomainError
                        raise DomainError("合成注入：结果处理器暂不可用")
                    return await original(db, actor, context)
                domain.map_external_review = flaky
                try:
                    session = await new_session(client, "R1 F03 异步")
                    run_id = await propose_async(client, session, "r1-f03-1", "复核映射R1", "1")
                    run = await wait_run(client, run_id, {"waiting_external"})
                    task_id = run["external_calls"][0]["task_id"]
                    await standin["client"].post(f"/test/tasks/{task_id}/complete")
                    result = await refresh(client, run_id)
                    assert any("无法安全落回" in n for n in result["refresh"]), \
                        "映射失败时明确说明，不再提示'结果已进入原运行'"
                    run = result["run"]
                    assert run["status"] == "needs_review"
                    assert run["external_calls"][0]["status"] == "needs_review"
                    assert run["action"] is None
                    deletion = await client.delete(f"/api/sessions/{session}")
                    assert deletion.status_code == 409, "待核对事项阻止会话删除"

                    state["fail"] = False
                    result = await refresh(client, run_id)
                    assert any("待确认候选" in n for n in result["refresh"])
                    run = result["run"]
                    assert run["status"] == "waiting_action" and run["action"] is not None
                    assert run["external_calls"][0]["status"] == "succeeded"
                    decided = await client.post(
                        f"/api/actions/{run['action']['id']}/decision",
                        json={"decision": "confirm"})
                    assert decided.status_code == 200
                    stats = (await standin["client"].get("/test/stats")).json()
                    assert stats["posts"]["/tasks"] == 1, "重查只按原编号查询，不重提"
                    deletion = await client.delete(f"/api/sessions/{session}")
                    assert deletion.status_code == 200
                finally:
                    domain.map_external_review = original
    finally:
        os.environ.pop("CF_EXTERNAL_DOC_EXCHANGE", None)


async def test_f02_recovery_runs_domain_verification_and_rejects_wrong_object(
        db_names):
    """F02：声明 lookup 的 remote_write，查回回执走同一领域核验；
    身份匹配但业务对象不符的代表性回执被拒绝（待核对，不宣称成功）。"""
    database = db_names()
    pkg = variant_package({"review_lab.publish_service": True})
    ext_proc, ext_base = launch_standin()
    remote = httpx.AsyncClient(base_url=ext_base, timeout=30)
    host = None
    bindings = {"doc_exchange": ext_base}
    try:
        # —— 首次构造：确认→远端真实发生一次发布→响应冻结→真实进程退出 ——
        await remote.post("/test/hold")
        host, port = launch_child(database, ext_base, pkg, bindings)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            session = await new_session(client, "R1 F02")
            response = await client.post(f"/api/sessions/{session}/turns", json={
                "request_id": "r1-f02-1", "scene_id": "review_lab.propose_publish",
                "prompt": "发布", 
                "page": {"page_id": "review_lab.document",
                         "object": {"type": "review_lab.document", "id": "001",
                                    "version": "1"},
                         "draft": {"note": "发布R1"}, "draft_base_version": "1"},
                "delay_ms": 5})
            run = await wait_run(client, response.json()["id"], {"waiting_action"})
            action_id = run["action"]["id"]
            decided = await client.post(f"/api/actions/{action_id}/decision",
                                        json={"decision": "confirm"})
            assert decided.status_code == 200 and \
                decided.json()["status"] == "external_pending"
            for _ in range(200):
                stats = (await remote.get("/test/stats")).json()
                if stats["response_held"] and stats["posts"]["/exchange/publish"] >= 1:
                    break
                await asyncio.sleep(0.05)
            run_id = run["id"]
            call_request_id = (await client.get(f"/api/runs/{run_id}")).json() \
                ["external_calls"][0]["request_id"]
        kill(host); host = None
        await remote.post("/test/release")

        host, port = launch_child(database, ext_base, pkg, bindings)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            run = (await client.get(f"/api/runs/{run_id}")).json()
            assert run["status"] == "needs_review"
            action = (await client.get(f"/api/actions/{action_id}")).json()
            assert action["status"] == "needs_review"
            deletion = await client.delete(f"/api/sessions/{session}")
            assert deletion.status_code == 409

            result = await refresh(client, run_id)
            assert any("领域核验" in n for n in result["refresh"]), \
                "查回回执必须经与首次发送相同的领域核验后才宣称完成"
            run = result["run"]
            action = run["action"]
            assert action["status"] == "external_succeeded", \
                "正确回执经领域核验后显示远端已完成"
            assert action["receipt"]["external"]["entry"]["note"] == "发布R1"
            entry = (await remote.get("/exchange/entries/001")).json()
            assert entry["note"] == "发布R1"
            stats = (await remote.get("/test/stats")).json()
            assert stats["posts"]["/exchange/publish"] == 1, "查回不重发"

        # 下一次 launch 会覆盖 host 变量，先结束上一轮已恢复的宿主，避免遗留孤儿。
        kill(host); host = None
        # —— 代表性错配回执：信封身份匹配但业务对象改为 002 —— 必须拒绝
        await remote.post("/test/hold")
        host, port = launch_child(database, ext_base, pkg, bindings)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            version = (await client.get("/api/business/documents/002")).json()["version"]
            session2 = await new_session(client, "R1 F02 错配")
            response = await client.post(f"/api/sessions/{session2}/turns", json={
                "request_id": "r1-f02-2", "scene_id": "review_lab.propose_publish",
                "prompt": "发布002",
                "page": {"page_id": "review_lab.document",
                         "object": {"type": "review_lab.document", "id": "002",
                                    "version": version},
                         "draft": {"note": "发布错配"}, "draft_base_version": version},
                "delay_ms": 5})
            run2 = await wait_run(client, response.json()["id"], {"waiting_action"})
            action2 = run2["action"]["id"]
            decided = await client.post(f"/api/actions/{action2}/decision",
                                        json={"decision": "confirm"})
            assert decided.json()["status"] == "external_pending"
            for _ in range(200):
                stats = (await remote.get("/test/stats")).json()
                if stats["response_held"] and stats["posts"]["/exchange/publish"] >= 2:
                    break
                await asyncio.sleep(0.05)
            run2_id = run2["id"]
            call2_request_id = (await client.get(f"/api/runs/{run2_id}")).json() \
                ["external_calls"][0]["request_id"]
        kill(host); host = None
        await remote.post("/test/release")
        # 注入"身份匹配、业务对象不符"的代表性回执（远端真实发布的是 002，回执被
        # 篡改为 001——与远端已生效效果相反方向的错配也要被领域核验拒绝）
        injected = await remote.post(f"/test/corrupt-request/{call2_request_id}",
                                     params={"object_id": "001"})
        assert injected.status_code == 200
        await remote.post("/test/release")

        host, port = launch_child(database, ext_base, pkg, bindings)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            result = await refresh(client, run2_id)
            assert any("无法核验" in n or "待核对" in n for n in result["refresh"]), \
                "错配回执必须被领域核验拒绝，不宣称成功"
            run2_view = (await client.get(f"/api/runs/{run2_id}")).json()
            assert run2_view["action"]["status"] == "needs_review"
            entry2 = (await remote.get("/exchange/entries/002")).json()
            assert entry2["note"] == "发布错配", "远端实际已生效的效果不被误显为未发生"
            # 且未把正确对象 001 的记录或 002 的提交计数扰乱
            entry1 = (await remote.get("/exchange/entries/001")).json()
            assert entry1["note"] == "发布R1"
            stats = (await remote.get("/test/stats")).json()
            assert stats["posts"]["/exchange/publish"] == 2, "全过程不重复发送"
    finally:
        if host is not None:
            kill(host)
        await remote.aclose()
        ext_proc.kill(); ext_proc.wait(timeout=10)
        shutil.rmtree(pkg, ignore_errors=True)


async def test_f03_sync_recovered_result_kept_for_review_not_auto_applied(
        db_names):
    """F03(b)：声明 lookup 的同步只读服务查回回执——结果与证据保留为待核对，
    不自动应用、不终结事项；提示与状态一致；不重复提交。"""
    database = db_names()
    pkg = variant_package({"review_lab.terminology": True})
    ext_proc, ext_base = launch_standin()
    remote = httpx.AsyncClient(base_url=ext_base, timeout=30)
    host = None
    bindings = {"doc_exchange": ext_base}
    try:
        await remote.post("/test/hold")
        host, port = launch_child(database, ext_base, pkg, bindings)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            session = await new_session(client, "R1 F03 同步")
            response = await client.post(f"/api/sessions/{session}/turns", json={
                "request_id": "r1-f03s-1", "scene_id": "review_lab.remote_verify",
                "prompt": "同步待核对",
                "page": {"page_id": "review_lab.document",
                         "object": {"type": "review_lab.document", "id": "001",
                                    "version": "1"},
                         "draft": {"note": "待核对同步"}, "draft_base_version": "1"},
                "delay_ms": 5})
            for _ in range(200):
                stats = (await remote.get("/test/stats")).json()
                if stats["response_held"] and stats["posts"]["/invoke"] >= 1:
                    break
                await asyncio.sleep(0.05)
            run_id = response.json()["id"]
        kill(host); host = None
        await remote.post("/test/release")

        host, port = launch_child(database, ext_base, pkg, bindings)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",
                                     timeout=30) as client:
            await login(client, "alice")
            run = (await client.get(f"/api/runs/{run_id}")).json()
            assert run["status"] == "needs_review"
            call = run["external_calls"][0]
            assert call["status"] == "needs_review" and call["task_id"] is None

            result = await refresh(client, run_id)
            assert any("待核对" in n for n in result["refresh"]), \
                "查回已完成回执后明确保留待核对与人工处理说明"
            assert any("不重复提交" in n for n in result["refresh"])
            run = result["run"]
            call = run["external_calls"][0]
            assert run["status"] == "needs_review" and call["status"] == "needs_review", \
                "不把无法安全应用的结果标成使事项无法处理的完成终态"
            assert call["result"]["recovered_result"]["verdict"] == "accepted", \
                "查回结果作为证据保留可供人工核对"
            deletion = await client.delete(f"/api/sessions/{session}")
            assert deletion.status_code == 409, "待核对事项仍阻止会话删除"
            stats = (await remote.get("/test/stats")).json()
            assert stats["posts"]["/invoke"] == 1, "不重复提交"
    finally:
        if host is not None:
            kill(host)
        await remote.aclose()
        ext_proc.kill(); ext_proc.wait(timeout=10)
        shutil.rmtree(pkg, ignore_errors=True)
