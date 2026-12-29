"""CF-WO-004 R2 整改：后续未完成事项仍能从原页面找回。

"业务已保存、后续未完成"的继续终态（failed/interrupted/unavailable）与普通最近
成功分开保留，不因后续成功记录被静默挤出（首版按受理时间保留最近 20 条，
见契约）；成功最近列表规则不变。屏障/注入与直接状态构造仅用于确定状态，
不推断真实发生频率；本人、原页面/对象与历史授权约束不变。
"""

from __future__ import annotations

from conftest import client_for, login, new_session
from foundation.instance import UNFINISHED_LIMIT
from foundation.data import Run
from sqlalchemy import update
from test_continuation import decide, patch_continuation, propose_agent, wait_status
from test_page_direct import DOC, page_run
from test_r1_remediation import activity


async def doc_version(client) -> str:
    return (await client.get("/api/business/documents/001")).json()["version"]


async def propose_and_finish(client, request_id, decision="reject", note=None):
    doc = (await client.get("/api/business/documents/001")).json()
    response = await page_run(client, request_id, "review_lab.review_note_agent",
                              "review_lab.document", {**DOC, "version": doc["version"]},
                              {"note": note or f"普通成功草稿 {request_id}"})
    run = await wait_status(client, response["id"], {"waiting_action"})
    await client.post(f"/api/actions/{run['action']['id']}/decision",
                      json={"decision": decision})
    status = "succeeded" if decision == "confirm" else "rejected"
    return await wait_status(client, response["id"], {status})


async def make_unfinished_failure(app, client, request_id):
    """确定性构造一个"业务已保存、后续失败"的运行（真实确认路径 + 注入）。"""
    doc = (await client.get("/api/business/documents/001")).json()
    response = await page_run(client, request_id, "review_lab.review_note_agent",
                              "review_lab.document", {**DOC, "version": doc["version"]},
                              {"note": "未完成草稿"})
    run = await wait_status(client, response["id"], {"waiting_action"})
    await patch_continuation(app, response["id"],
                           input={"document_id": "001", "test_error": True})
    await decide(client, run["action"]["id"])
    await wait_status(client, response["id"], {"continuation_failed"})
    return (await client.get(f"/api/runs/{response['id']}")).json()


async def test_unfinished_kept_after_ten_successes(pair):
    """后续失败的运行：完成 5 次确认成功 + 5 次不采用后仍能从原页面找回，
    状态与原因保持可理解；按运行 ID 的记录与业务事实一致。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    failing = await make_unfinished_failure(pair["apps"][0], alice, "r2-retain-1")
    saved = (await alice.get("/api/business/documents/001")).json()
    assert saved["note"] == "[Agent 审阅建议] 未完成草稿", "失败确认时已保存的业务事实"
    # 再完成 10 次普通运行（成功/不采用各半；正常业务流量等价合成）
    for index in range(5):
        await propose_and_finish(alice, f"r2-ok-c{index}", "confirm")
        await propose_and_finish(alice, f"r2-ok-r{index}", "reject")
    runs = await activity(alice)
    by_id = {item["id"]: item for item in runs}
    assert failing["id"] in by_id, "较早的失败事项不得被随后的成功记录挤出原页面"
    assert by_id[failing["id"]]["status"] == "continuation_failed"
    assert by_id[failing["id"]]["error"], "失败原因保留（业务已保存与后续未完成可区分）"
    # 最近成功按既有规则展示（不超过 10 条其他终态）
    finished_like = [item for item in runs
                     if item["status"] in ("succeeded", "failed", "rejected", "stale")]
    assert len(finished_like) <= 10, "普通最近成功仍按最近 10 条规则展示"
    # 按运行 ID 的记录与业务事实一致；日常工作继续推进不被挤出或回退
    record = (await alice.get(f"/api/runs/{failing['id']}")).json()
    assert record["status"] == "continuation_failed" and record["result"] is None
    assert record["action"]["status"] == "committed"
    doc = (await alice.get("/api/business/documents/001")).json()
    assert doc["version"] == "7", "失败事项已保存一次 + 随后 5 次确认成功，事实正常推进"
    # 其他用户看不到该未完成事项
    async with await client_for(pair["apps"][0], base="http://127.0.0.1:15201") as bob:
        await login(bob, "bob")
        assert await activity(bob) == []


async def test_same_rule_for_interrupted_and_unavailable(pair):
    """中断（直接状态构造，等价进程标记语义）与处理器不可用（真实确认路径）
    遵循同一找回规则。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    app = pair["apps"][0]
    # 处理器不可用（真实路径）
    doc = (await alice.get("/api/business/documents/001")).json()
    broken = await page_run(alice, "r2-retain-2", "review_lab.review_note_agent",
                            "review_lab.document", {**DOC, "version": doc["version"]},
                            {"note": "不可用草稿"})
    broken = await wait_status(alice, broken["id"], {"waiting_action"})
    await patch_continuation(app, broken["id"], handler="review_lab.no_such_handler")
    await decide(alice, broken["action"]["id"])
    await wait_status(alice, broken["id"], {"continuation_unavailable"})
    # 中断（确定性状态构造：等价进程中断标记，不推断频率）
    doc = (await alice.get("/api/business/documents/001")).json()
    held = await page_run(alice, "r2-retain-3", "review_lab.review_note_agent",
                          "review_lab.document", {**DOC, "version": doc["version"]},
                          {"note": "中断草稿"})
    held = await wait_status(alice, held["id"], {"waiting_action"})
    await decide(alice, held["action"]["id"])
    await wait_status(alice, held["id"], {"succeeded", "continuation_ready",
                                          "continuation_running"}, timeout=5.0)
    async with app.state.sessions() as db, db.begin():
        await db.execute(update(Run).where(Run.id == held["id"])
                         .values(status="continuation_interrupted",
                                 error="进程重启时继续步骤未完成（合成状态构造）",
                                 result=None))
    # 随后 10 次成功流量
    for index in range(10):
        await propose_and_finish(alice, f"r2-ok2-{index}", "confirm")
    runs = await activity(alice)
    by_id = {item["id"]: item for item in runs}
    assert by_id[broken["id"]]["status"] == "continuation_unavailable"
    assert by_id[held["id"]]["status"] == "continuation_interrupted"
    assert by_id[held["id"]]["result"] is None and by_id[held["id"]]["error"]
    # 运行 ID 记录与业务事实一致；日常工作继续推进不被未完成事项阻塞或回退
    broken_record = (await alice.get(f"/api/runs/{broken['id']}")).json()
    assert broken_record["action"]["status"] == "committed"
    held_record = (await alice.get(f"/api/runs/{held['id']}")).json()
    assert held_record["action"]["status"] == "committed"
    doc = (await alice.get("/api/business/documents/001")).json()
    assert "普通成功草稿" in doc["note"], "随后的正常工作继续推进（业务事实不回退于较新成功）"


async def test_unfinished_bounded_at_documented_limit(pair):
    """历史边界：未完成事项按受理时间保留最近 UNFINISHED_LIMIT 条（首版简化边界；
    直接状态构造批量失败项，不模拟真实频率）。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    app = pair["apps"][0]
    from foundation.data import Run
    run_ids = []
    for index in range(UNFINISHED_LIMIT + 5):
        doc = (await alice.get("/api/business/documents/001")).json()
        response = await page_run(alice, f"r2-cap-{index}", "review_lab.review_note_agent",
                                  "review_lab.document", {**DOC, "version": doc["version"]},
                                  {"note": "上限草稿"})
        run = await wait_status(alice, response["id"], {"waiting_action"})
        run_ids.append(response["id"])
    async with app.state.sessions() as db, db.begin():
        await db.execute(update(Run)
                         .where(Run.id.in_(run_ids))
                         .values(status="continuation_failed",
                                 error="合成状态构造：批量未完成"))
    runs = await activity(alice)
    unfinished = [item for item in runs if item["status"] == "continuation_failed"]
    assert len(unfinished) == UNFINISHED_LIMIT, \
        f"未完成事项按契约边界保留最近 {UNFINISHED_LIMIT} 条（当前 {len(unfinished)}）"
    kept_ids = {item["id"] for item in unfinished}
    assert set(run_ids[-UNFINISHED_LIMIT:]) == kept_ids, "保留的是最近的未完成事项"
    # 成功/拒绝最近列表不受影响（独立边界）
    await propose_and_finish(alice, "r2-cap-ok", "confirm")
    runs2 = await activity(alice)
    assert len([item for item in runs2 if item["status"] == "continuation_failed"]) \
        == UNFINISHED_LIMIT
    assert any(item["status"] == "succeeded" for item in runs2)


async def test_delete_protection_and_normal_completion_regress(pair):
    """回归：待继续/在执行继续会话删除保护与正常完成分类保持（R1 语义不变）。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice, "R2 回归保护")
    from test_continuation import propose_agent
    held = await propose_agent(alice, session, "r2-reg-hold",
                               draft={"note": "回归保护草稿"})
    await patch_continuation(app=pair["apps"][0], run_id=held["id"],
                             input={"document_id": "001", "test_hold": True})
    await decide(alice, held["action"]["id"])
    blocked = await alice.delete(f"/api/sessions/{session}")
    assert blocked.status_code == 409
    await alice.post(f"/api/test/runs/{held['id']}/release")
    await wait_status(alice, held["id"], {"succeeded"})
    assert (await alice.delete(f"/api/sessions/{session}")).status_code == 200
    runs = await activity(alice)
    assert any(item["id"] == held["id"] and item["status"] == "succeeded"
               for item in runs), "正常完成分类不受影响（成功最近列表）"
