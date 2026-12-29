"""CF-WO-002 R1-01：领域历史访问规则与页面找回（合成策略探针）。

review_lab 领域以 `visibility` 表达合成访问策略（模拟权限变化，非真实项目
权限系统）：被限制的资料不能发起新运行、不能正式写入，页面找回／运行详情／
动作详情不能返回其历史内容；允许访问的对象保持原有行为；对象版本变化
不丢失待处理事项。权限变化通过直接 UPDATE 业务表模拟。
"""

from __future__ import annotations

from sqlalchemy import update

from conftest import USERS, client_for, login, wait_run
from test_page_direct import DOC, DOC2, activity, page_run, propose_note


async def set_visibility(app, document_id: str, visibility: str) -> None:
    """模拟权限变化：直接改领域业务表的策略字段（合成策略探针）。"""
    from domains.review_lab.backend import Document
    async with app.state.sessions() as db, db.begin():
        await db.execute(update(Document).where(Document.id == document_id)
                         .values(visibility=visibility))


async def test_history_revoked_blocks_recovery_and_details(pair):
    """权限变化（合成）：找回、运行详情、动作详情均不泄露被禁止的历史内容；
    新运行与确认仍由领域规则拒绝；同实例另一用户同样受限。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    # 权限变化前：正常运行只读与候选
    read = await page_run(alice, "ha-1", "review_lab.read_document",
                          "review_lab.list", DOC2)
    read_run = await wait_run(alice, read["id"], {"succeeded"})
    proposal = await propose_note(alice, "ha-2", "历史候选", DOC2)
    action_id = proposal["action"]["id"]
    # 模拟权限变化：领域策略限制资料 002
    await set_visibility(pair["apps"][0], "002", "restricted")
    # 新运行：领域受理拒绝（403）
    denied = await pair["clients"][0].post("/api/runs", json={
        "request_id": "ha-3", "scene_id": "review_lab.read_document", "prompt": "",
        "page": {"page_id": "review_lab.list", "object": DOC2, "draft": {}},
        "delay_ms": 10, "hold_result": False})
    assert denied.status_code == 403
    # 页面找回：两个页面都拒绝且不返回快照/事实
    for page_id in ("review_lab.list", "review_lab.document"):
        response = await alice.get(f"/api/pages/{page_id}/runs",
                                   params={"object_type": DOC2["type"],
                                           "object_id": DOC2["id"]})
        assert response.status_code == 403, response.text
        assert "002" not in response.text.replace("领域规则不允许访问该对象的历史内容", "")
    # 运行详情：拒绝且不泄露 facts
    for run_id in (read_run["id"], proposal["id"]):
        detail = await alice.get(f"/api/runs/{run_id}")
        assert detail.status_code == 403
        assert detail.json().get("facts") is None
    # 动作详情：拒绝且不泄露候选内容
    action_detail = await alice.get(f"/api/actions/{action_id}")
    assert action_detail.status_code == 403
    # 确认仍走领域规则与公共动作事务：被拒绝（validation_failed），业务数据不变
    decided = await alice.post(f"/api/actions/{action_id}/decision",
                               json={"decision": "confirm"})
    assert decided.status_code == 409
    doc2 = await alice.get("/api/business/documents/002")
    assert doc2.status_code == 403, "领域业务读取同样遵守策略"
    # 同实例另一用户：同样不能通过找回/详情获取被限制的历史内容
    async with await client_for(pair["apps"][0], base="http://127.0.0.1:15201") as bob:
        await login(bob, "bob")
        response = await bob.get("/api/pages/review_lab.list/runs",
                                 params={"object_type": DOC2["type"],
                                         "object_id": DOC2["id"]})
        assert response.status_code == 403
    # 恢复策略后：原历史可再次访问（策略可逆，不是删除）
    await set_visibility(pair["apps"][0], "002", "normal")
    runs = await activity(alice, "review_lab.list", DOC2["type"], DOC2["id"])
    assert any(item["id"] == read_run["id"] for item in runs)


async def test_history_allowed_keeps_original_behavior(pair):
    """允许历史访问的对象：找回、详情、确认与版本变化下的待处理事项保持原行为。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    # 对象 001 允许访问、对象 002 被限制：001 的找回与处理不受影响
    await set_visibility(pair["apps"][0], "002", "restricted")
    proposal = await propose_note(alice, "ha-keep-1", "允许的对象", DOC)
    runs = await activity(alice, "review_lab.document", DOC["type"], DOC["id"])
    found = [item for item in runs if item["id"] == proposal["id"]]
    assert found and found[0]["action"]["status"] == "pending"
    detail = await alice.get(f"/api/runs/{proposal['id']}")
    assert detail.status_code == 200 and detail.json()["facts"]["id"] == "001"
    action_detail = await alice.get(f"/api/actions/{proposal['action']['id']}")
    assert action_detail.status_code == 200
    decided = await alice.post(f"/api/actions/{proposal['action']['id']}/decision",
                               json={"decision": "confirm"})
    assert decided.status_code == 200 and decided.json()["status"] == "committed"
    assert (await alice.get("/api/business/documents/001")).json()["version"] == "2"
    # 对象版本变化不等于失去访问：候选产生后对象被更新，
    # 找回仍列出该待处理事项（不丢失），确认按领域版本规则判 stale
    doc_v2 = {**DOC, "version": "2"}
    proposal2 = await propose_note(alice, "ha-keep-2", "版本变化", doc_v2)
    await alice.post("/api/domain/operations/review_lab.save_note",
                     json={"id": "001", "version": "2", "note": "他人更新"})
    runs = await activity(alice, "review_lab.document", DOC["type"], DOC["id"])
    found2 = [item for item in runs if item["id"] == proposal2["id"]]
    assert found2 and found2[0]["action"]["status"] == "pending", \
        "对象版本变化不得丢失待处理事项"
    decided2 = await alice.post(f"/api/actions/{proposal2['action']['id']}/decision",
                                json={"decision": "confirm"})
    assert decided2.status_code == 409
    assert (await alice.get(f"/api/runs/{proposal2['id']}")).json()["status"] == "stale"


async def test_history_no_object_page_and_overview_allowed(review):
    """无对象页面的找回按领域规则允许（无对象可判定）。"""
    run = await page_run(review, "ha-ovw-1", "review_lab.overview_digest",
                         "review_lab.overview")
    await wait_run(review, run["id"], {"succeeded"})
    runs = await activity(review, "review_lab.overview")
    assert [item["id"] for item in runs] == [run["id"]]
    detail = await review.get(f"/api/runs/{run['id']}")
    assert detail.status_code == 200


async def test_pricing_history_allow_rule(pricing):
    """pricing_lab 显式允许规则：存在的报价可找回，不存在对象的运行无法产生。"""
    run = await page_run(pricing, "ha-pr-1", "pricing_lab.check_quote",
                         "pricing_lab.quote",
                         {"type": "pricing_lab.quote", "id": "Q101", "version": "1"})
    await wait_run(pricing, run["id"], {"succeeded"})
    runs = await activity(pricing, "pricing_lab.quote", "pricing_lab.quote", "Q101")
    assert [item["id"] for item in runs] == [run["id"]]
