"""CF-WO-004 W02：显式注册的公共等待与确认后继续。

覆盖：确认后同库保存并继续、拒绝不继续、重复确认/响应丢失不重复业务效果、
已确认尚未开始（test_hold 屏障）与释放、处理器缺失/版本不一致保留记录、
处理器失败区分"业务已保存/后续未完成"、重启恢复（同库重建应用）、
旧场景无继续步骤不回归。故障点由本机测试屏障确定，不推断真实故障频率。
"""

from __future__ import annotations

import asyncio

from sqlalchemy import update

from conftest import (INSTANCES, USERS, client_for, dsn, login, new_session,
                      wait_run)
from foundation.data import Run
from foundation.instance import create_instance_app
from test_page_direct import DOC
from test_standard_agent import chat_agent


async def propose_agent(client, session, request_id, scene="review_lab.review_note_agent",
                        object_ref=DOC, draft=None):
    run_id = await chat_agent(client, session, request_id, scene, "Agent 候选",
                              "review_lab.document", object_ref,
                              draft or {"note": "继续草稿"})
    return await wait_run(client, run_id, {"waiting_action"})


async def decide(client, action_id, decision="confirm"):
    response = await client.post(f"/api/actions/{action_id}/decision",
                                 json={"decision": decision})
    assert response.status_code in (200, 409), response.text
    return response


async def patch_continuation(app, run_id: str, **changes) -> None:
    """测试注入：直接修改冻结的继续声明（模拟 handler/版本/输入异常）。"""
    async with app.state.sessions() as db, db.begin():
        run = await db.get(Run, run_id, with_for_update=True)
        spec = dict(run.continuation)
        spec.update(changes)
        await db.execute(update(Run).where(Run.id == run_id)
                         .values(continuation=spec))


async def wait_status(client, run_id, states, timeout=20.0):
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = (await client.get(f"/api/runs/{run_id}")).json()
        if run["status"] in states:
            return run
        await asyncio.sleep(0.05)
    raise AssertionError(f"运行 {run_id} 未达到 {states}")


async def test_confirm_saves_and_continues_with_visible_result(review):
    """确认成功：业务写入、公共动作与继续结果可见；聊天显示确认与后续完成。"""
    session = await new_session(review, "继续闭环")
    run = await propose_agent(review, session, "co-1")
    assert run["continuation"]["handler"] == "review_lab.after_note_save"
    assert run["continuation"]["version"] == "0.1.0"
    decided = await decide(review, run["action"]["id"])
    assert decided.status_code == 200 and decided.json()["status"] == "committed"
    final = await wait_status(review, run["id"], {"succeeded"})
    assert final["result"]["continuation"] is True
    assert "复查完成" in final["result"]["display"]
    doc = (await review.get("/api/business/documents/001")).json()
    assert doc["version"] == "2" and doc["note"] == "[Agent 审阅建议] 继续草稿"
    view = (await review.get(f"/api/sessions/{session}")).json()
    texts = [m["content"] for m in view["messages"]]
    assert any("已确认保存" in t and "后续步骤已登记" in t for t in texts)
    assert any("后续已完成" in t and "复查完成" in t for t in texts), \
        "确认后的继续结果在会话中可见且归属原对象"
    follow = next(m for m in view["messages"] if "后续已完成" in m["content"])
    assert follow["object_id"] == "001" and follow["page_id"] == "review_lab.document"


async def test_reject_never_saves_or_continues(review):
    """拒绝：不写业务数据、不执行确认后步骤；运行显示拒绝而非完成。"""
    session = await new_session(review)
    run = await propose_agent(review, session, "co-rej")
    decided = await decide(review, run["action"]["id"], "reject")
    assert decided.json()["status"] == "rejected"
    final = (await review.get(f"/api/runs/{run['id']}")).json()
    assert final["status"] == "rejected" and final["result"] is None
    doc = (await review.get("/api/business/documents/001")).json()
    assert doc["version"] == "1", "拒绝不得写业务数据"
    await asyncio.sleep(0.5)
    assert (await review.get(f"/api/runs/{run['id']}")).json()["status"] == "rejected", \
        "拒绝后不得继续后续步骤"


async def test_duplicate_decide_replays_without_double_effects(pair):
    """重复确认（含响应丢失后重发）：回放既有回执，业务写入与继续效果各一次。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice)
    run = await propose_agent(alice, session, "co-dup")
    first = await decide(alice, run["action"]["id"])
    assert first.json()["status"] == "committed"
    again = await decide(alice, run["action"]["id"])
    assert again.json()["replayed"] is True, "相同决定重放既有回执"
    final = await wait_status(alice, run["id"], {"succeeded"})
    doc = (await alice.get("/api/business/documents/001")).json()
    assert doc["version"] == "2", "业务写入只发生一次"
    # 继续只执行一次：会话中"后续已完成"恰好一条
    await asyncio.sleep(0.5)
    view = (await alice.get(f"/api/sessions/{session}")).json()
    done_messages = [m for m in view["messages"] if "后续已完成" in m["content"]]
    assert len(done_messages) == 1, "继续效果只发生一次（原子认领挡住重复调度）"
    assert final["result"]["continuation"] is True


async def test_ready_hold_then_release(pair):
    """已确认尚未开始（test_hold 屏障）：动作已提交、运行可继续；释放后完成。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice)
    run = await propose_agent(alice, session, "co-hold")
    await patch_continuation(pair["apps"][0], run["id"], input={"document_id": "001",
                                                                "test_hold": True})
    decided = await decide(alice, run["action"]["id"])
    assert decided.json()["status"] == "committed"
    await asyncio.sleep(0.5)
    held = (await alice.get(f"/api/runs/{run['id']}")).json()
    assert held["status"] == "continuation_ready", "动作已提交但继续尚未开始"
    assert held["result"] is None
    # 业务已保存，业务回读可见
    assert (await alice.get("/api/business/documents/001")).json()["version"] == "2"
    await alice.post(f"/api/test/runs/{run['id']}/release")
    final = await wait_status(alice, run["id"], {"succeeded"})
    assert "复查完成" in final["result"]["display"]


async def test_missing_or_mismatched_handler_marked_unavailable(pair):
    """继续处理器缺失或登记版本不一致：保留记录并给出可理解状态，不执行错误处理器。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    for marker, changes in (
            ("co-miss", {"handler": "review_lab.no_such_handler"}),
            ("co-ver", {"version": "9.9.9"})):
        session = await new_session(alice)
        doc = (await alice.get("/api/business/documents/001")).json()
        run = await propose_agent(alice, session, marker,
                                  object_ref={**DOC, "version": doc["version"]})
        await patch_continuation(pair["apps"][0], run["id"], **changes)
        decided = await decide(alice, run["action"]["id"])
        assert decided.json()["status"] == "committed"
        final = await wait_status(alice, run["id"], {"continuation_unavailable"})
        assert "不执行错误处理器" in final["error"], final["error"]
        assert final["result"] is None, "处理器不可用时不得伪造继续结果"
    # 两个运行的业务都已保存（区分业务事实与后续状态）
    doc = (await alice.get("/api/business/documents/001")).json()
    assert doc["version"] == "3"


async def test_handler_failure_distinguishes_saved_business(pair):
    """处理器失败：业务已保存与后续未完成可区分，运行不显示为已完成。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice)
    run = await propose_agent(alice, session, "co-fail")
    await patch_continuation(pair["apps"][0], run["id"],
                             input={"document_id": "001", "test_error": True})
    decided = await decide(alice, run["action"]["id"])
    assert decided.json()["status"] == "committed"
    final = await wait_status(alice, run["id"], {"continuation_failed"})
    assert final["status"] != "succeeded", "继续失败不得显示为已完成"
    assert "业务已保存" in final["error"] or "合成故障注入" in final["error"]
    assert (await alice.get("/api/business/documents/001")).json()["version"] == "2", \
        "业务事实已保存"
    view = (await alice.get(f"/api/sessions/{session}")).json()
    assert any("业务已保存，但确认后的后续未完成" in m["content"]
               for m in view["messages"])


async def test_restart_recovers_ready_and_marks_interrupted(pair):
    """同库重建应用（进程重启等价）：
    - 已确认尚未开始（continuation_ready）：恢复并完成（无需屏障释放）；
    - 已开始后中断（continuation_running）：标为中断，不盲目重跑；
    - 等待动作跨重启仍可确认并继续。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    instance, root = INSTANCES[0]

    async def current_doc_ref():
        doc = (await alice.get("/api/business/documents/001")).json()
        return {**DOC, "version": doc["version"]}

    # ---- 情形一：已确认尚未开始 → 重建后恢复执行 ----
    session = await new_session(alice, "重启恢复-待继续")
    run = await propose_agent(alice, session, "co-rst-ready",
                              object_ref=await current_doc_ref())
    await patch_continuation(pair["apps"][0], run["id"], input={"document_id": "001",
                                                                "test_hold": True})
    await decide(alice, run["action"]["id"])
    assert (await alice.get(f"/api/runs/{run['id']}")).json()["status"] == "continuation_ready"
    restarted = create_instance_app(instance, root, dsn(pair["names"][0]),
                                    synthetic_users=USERS)
    async with restarted.router.lifespan_context(restarted):
        async with await client_for(restarted) as fresh:
            await login(fresh, "alice")
            final = await wait_status(fresh, run["id"], {"succeeded"})
            assert "复查完成" in final["result"]["display"], \
                "已确认尚未开始的继续在新进程（重建应用）中恢复执行"
            doc = (await fresh.get("/api/business/documents/001")).json()
            assert doc["version"] == "2"

    # ---- 情形二：已开始后中断 → 标为中断，不重跑 ----
    session2 = await new_session(alice, "重启恢复-中断")
    run2 = await propose_agent(alice, session2, "co-rst-run",
                               object_ref=await current_doc_ref(),
                               draft={"note": "中断草稿"})
    await patch_continuation(pair["apps"][0], run2["id"],
                             input={"document_id": "001", "test_delay_ms": 800})
    await decide(alice, run2["action"]["id"])
    await wait_status(alice, run2["id"], {"continuation_running"}, timeout=5.0)
    # 直接重建（不等待完成）：上一应用中的 continuation_running 在新应用中标中断
    restarted2 = create_instance_app(instance, root, dsn(pair["names"][0]),
                                     synthetic_users=USERS)
    async with restarted2.router.lifespan_context(restarted2):
        async with await client_for(restarted2) as fresh:
            await login(fresh, "alice")
            marked = await wait_status(fresh, run2["id"],
                                       {"continuation_interrupted", "succeeded"}, timeout=5.0)
            assert marked["status"] == "continuation_interrupted", \
                "已开始的继续步骤在重启后明确标为中断"
            assert marked["result"] is None and "未自动重跑" in marked["error"]
            await asyncio.sleep(1.2)
            stayed = (await fresh.get(f"/api/runs/{run2['id']}")).json()
            assert stayed["status"] == "continuation_interrupted", \
                "中断的继续步骤不被盲目重跑（保持中断状态）"
            assert stayed["result"] is None

    # ---- 情形三：待确认动作跨重启找回 → 确认并继续 ----
    session3 = await new_session(alice, "重启恢复-等待")
    run3 = await propose_agent(alice, session3, "co-rst-wait",
                               object_ref=await current_doc_ref(),
                               draft={"note": "等待草稿"})
    restarted3 = create_instance_app(instance, root, dsn(pair["names"][0]),
                                     synthetic_users=USERS)
    async with restarted3.router.lifespan_context(restarted3):
        async with await client_for(restarted3) as fresh:
            await login(fresh, "alice")
            action = (await fresh.get(f"/api/actions/{run3['action']['id']}")).json()
            assert action["status"] == "pending", "已保存等待在新进程中可找回"
            decided = await fresh.post(f"/api/actions/{action['id']}/decision",
                                       json={"decision": "confirm"})
            assert decided.status_code == 200
            final3 = await wait_status(fresh, run3["id"], {"succeeded"})
            assert "复查完成" in final3["result"]["display"]
            doc = (await fresh.get("/api/business/documents/001")).json()
            assert doc["note"] == "[Agent 审阅建议] 等待草稿"


async def test_continuation_isolation_other_user_cannot_decide(pair):
    """其他用户不能读取/处理不属于自己的等待动作（确认与继续归属不变）。"""
    alice, pricing = pair["clients"][0], pair["clients"][1]
    await login(alice, "alice")
    await login(pricing, "alice")
    session = await new_session(alice)
    run = await propose_agent(alice, session, "co-iso")
    action_id = run["action"]["id"]
    async with await client_for(pair["apps"][0], base="http://127.0.0.1:15201") as bob:
        await login(bob, "bob")
        assert (await bob.get(f"/api/actions/{action_id}")).status_code == 404
        assert (await bob.post(f"/api/actions/{action_id}/decision",
                               json={"decision": "confirm"})).status_code == 404
        assert (await bob.get(f"/api/sessions/{session}")).status_code == 404
    # 另一实例（独立库）：动作标识不存在
    assert (await pricing.get(f"/api/actions/{action_id}")).status_code == 404
    decided = await decide(alice, action_id)
    assert decided.json()["status"] == "committed"
    await wait_status(alice, run["id"], {"succeeded"})
    assert (await pricing.get("/api/business/quotes")).status_code == 200, \
        "另一实例业务不受影响"
