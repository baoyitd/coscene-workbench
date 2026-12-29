"""候选修订、拒绝原因和决定元数据的合成 PostgreSQL 回归。"""
from __future__ import annotations

import asyncio
import json

import psycopg
import pytest
from sqlalchemy import select

from conftest import client_for, dsn, login, new_session, sync_dsn, wait_run
from foundation.actions import ActionRecord, AuditRow, DECIDED_STATES
from foundation.instance import create_instance_app

pytestmark = pytest.mark.asyncio


async def proposal(client, *, pricing=False, request_id="amend-1", draft=None):
    session = await new_session(client)
    scene = "pricing_lab.suggest_discount" if pricing else "review_lab.suggest_note"
    page = "pricing_lab.quote" if pricing else "review_lab.document"
    ref = {"type": page, "id": "Q101" if pricing else "001", "version": "1"}
    body = {"discount": 15} if pricing else {"note": "原始候选草稿"}
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": scene, "prompt": "候选",
        "page": {"page_id": page, "object": ref, "draft": draft or body,
                 "draft_base_version": "1"}, "delay_ms": 5})
    assert response.status_code == 202, response.text
    run = await wait_run(client, response.json()["id"], {"waiting_action", "failed"})
    assert run["status"] == "waiting_action", run
    return session, run


async def test_amend_reuses_domain_path_freezes_original_and_survives_restart(pair):
    client = pair["clients"][1]
    await login(client, "alice")
    session, run = await proposal(client, pricing=True)
    old = run["action"]
    before = (await client.get("/api/business/quotes/Q101")).json()
    preview = await client.post(f"/api/actions/{old['id']}/amend/preview", json={"parameters": {"discount": 20}})
    assert preview.status_code == 200 and preview.json()["candidate"]["payload"] == {"discount": 20}
    assert (await client.get(f"/api/actions/{old['id']}")).json() == old
    response = await client.post(f"/api/actions/{old['id']}/amend", json={"parameters": {"discount": 20}})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["previous"]["status"] == "superseded"
    assert result["previous"]["payload"] == old["payload"]
    assert result["action"]["status"] == "pending"
    assert result["action"]["payload"] == {"discount": 20}
    assert "20% 经毛利试算" in result["action"]["display"]
    assert result["action"]["amended_from"] == old["id"]
    assert result["previous"]["amended_to"] == result["action"]["id"]
    history = (await client.get(f"/api/actions/{result['action']['id']}/history")).json()["actions"]
    assert [a["id"] for a in history] == [old["id"], result["action"]["id"]]
    assert (await client.get("/api/business/quotes/Q101")).json() == before
    assert "superseded" not in DECIDED_STATES
    assert (await client.post(f"/api/actions/{old['id']}/decision", json={"decision": "confirm"})).status_code == 409
    instance, root = pair["instances"][1]
    app = create_instance_app(instance, root, dsn(pair["names"][1]))
    async with app.router.lifespan_context(app):
        async with await client_for(app, base="http://127.0.0.1:15202") as restarted:
            await login(restarted, "alice")
            view = (await restarted.get(f"/api/sessions/{session}")).json()
            assert view["runs"][0]["action"]["id"] == result["action"]["id"]
            decision = await restarted.post(f"/api/actions/{result['action']['id']}/decision", json={"decision": "confirm"})
            assert decision.status_code == 200 and decision.json()["status"] == "committed"
            assert (await restarted.get("/api/business/quotes/Q101")).json()["discount"] == 20


async def test_failed_and_concurrent_amend_do_not_mutate_old_request(pair):
    client = pair["clients"][0]
    await login(client, "alice")
    _, run = await proposal(client)
    old = run["action"]
    response = await client.post(f"/api/actions/{old['id']}/amend", json={"parameters": {"note": "违禁内容"}})
    assert response.status_code == 422
    assert response.json()["reason"] and response.json()["next_step"]
    unchanged = (await client.get(f"/api/actions/{old['id']}")).json()
    assert unchanged == old
    attempts = await asyncio.gather(*[client.post(f"/api/actions/{old['id']}/amend",
        json={"parameters": {"note": note}}) for note in ("修改一", "修改二")])
    assert sorted(r.status_code for r in attempts) == [200, 409]
    async with pair["apps"][0].state.sessions() as db:
        actions = (await db.execute(select(ActionRecord).where(ActionRecord.run_id == run["id"]))).scalars().all()
        assert len(actions) == 2
        assert sum(a.status == "pending" for a in actions) == 1
        assert next(a for a in actions if a.id == old["id"]).payload == old["payload"]


async def test_review_amendment_uses_formation_output_and_tracks_revisions(pair):
    client = pair["clients"][0]
    await login(client, "alice")
    session, run = await proposal(client, draft={"note": " 初始原文 "})
    first = run["action"]
    assert first["payload"] == {"note": "[审阅建议]  初始原文 "}
    second_input = "[审阅建议] 用户自己的字样 "
    preview = await client.post(f"/api/actions/{first['id']}/amend/preview",
                                json={"parameters": {"note": second_input}})
    assert preview.status_code == 200
    candidate = preview.json()["candidate"]
    assert candidate["payload"] == {"note": f"[审阅建议] {second_input}"}
    assert f"修订值：{second_input}；" in candidate["display"]
    assert candidate["payload"]["note"] in candidate["display"]
    second = await client.post(f"/api/actions/{first['id']}/amend",
                               json={"parameters": {"note": second_input}})
    assert second.status_code == 200
    second = second.json()["action"]
    assert second["payload"] == candidate["payload"] and second["display"] == candidate["display"]
    third = await client.post(f"/api/actions/{second['id']}/amend",
                              json={"parameters": {"note": " 最终原文 "}})
    assert third.status_code == 200
    third = third.json()["action"]
    assert third["payload"] == {"note": "[审阅建议]  最终原文 "}
    history = (await client.get(f"/api/actions/{third['id']}/history")).json()["actions"]
    assert [item["status"] for item in history] == ["superseded", "superseded", "pending"]
    assert [item["id"] for item in history] == [first["id"], second["id"], third["id"]]
    assert f"修订值：{second_input}；" in history[1]["display"]
    assert "修订值： 最终原文 ；" in history[2]["display"]
    async with pair["apps"][0].state.sessions() as db:
        record = await db.get(ActionRecord, third["id"])
        assert pair["apps"][0].state.gate.request_of(record)["payload"] == third["payload"]
    assert (await client.get("/api/business/documents/001")).json()["note"] == "原始备注"
    assert (await client.post(f"/api/actions/{first['id']}/decision", json={"decision": "confirm"})).status_code == 409
    assert (await client.post(f"/api/actions/{second['id']}/decision", json={"decision": "confirm"})).status_code == 409
    confirmed = await client.post(f"/api/actions/{third['id']}/decision", json={"decision": "confirm"})
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "committed"
    assert (await client.get("/api/business/documents/001")).json()["note"] == third["payload"]["note"]
    assert (await client.get(f"/api/sessions/{session}")).json()["runs"][0]["action"]["id"] == third["id"]


async def test_review_amendment_rejects_formed_note_exceeding_domain_limit(pair):
    client = pair["clients"][0]
    await login(client, "alice")
    _, run = await proposal(client)
    old = run["action"]
    for suffix in ("amend/preview", "amend"):
        response = await client.post(f"/api/actions/{old['id']}/{suffix}",
                                     json={"parameters": {"note": "x" * 80}})
        assert response.status_code == 422 and response.json()["reason"] and response.json()["next_step"]
        assert (await client.get(f"/api/actions/{old['id']}")).json() == old


async def test_review_amendment_can_recover_after_app_restart(pair):
    client = pair["clients"][0]
    await login(client, "alice")
    session, run = await proposal(client, draft={"note": "初始内容"})
    changed = await client.post(f"/api/actions/{run['action']['id']}/amend",
                                json={"parameters": {"note": "持久修订"}})
    assert changed.status_code == 200
    action = changed.json()["action"]
    instance, root = pair["instances"][0]
    app = create_instance_app(instance, root, dsn(pair["names"][0]))
    async with app.router.lifespan_context(app):
        async with await client_for(app, base="http://127.0.0.1:15201") as restarted:
            await login(restarted, "alice")
            view = (await restarted.get(f"/api/sessions/{session}")).json()["runs"][0]
            assert view["action"]["id"] == action["id"]
            assert view["action"]["payload"] == {"note": "[审阅建议] 持久修订"}
            history = (await restarted.get(f"/api/actions/{action['id']}/history")).json()["actions"]
            assert [item["status"] for item in history] == ["superseded", "pending"]
            assert (await restarted.post(f"/api/actions/{action['id']}/decision", json={"decision": "confirm"})).status_code == 200
            assert (await restarted.get("/api/business/documents/001")).json()["note"] == "[审阅建议] 持久修订"


async def test_amendment_rejects_formal_writes_from_declared_tool(pair):
    from domains.review_lab.backend import Document
    from sqlalchemy import update
    client, app = pair["clients"][0], pair["apps"][0]
    await login(client, "alice")
    _, run = await proposal(client)
    old = run["action"]
    original = app.state.domain.check_compliance

    async def bad_tool(db, actor, payload):
        await db.execute(update(Document).where(Document.id == "001").values(note="错误写入"))
        return {"passed": True, "length": 4}

    app.state.domain.check_compliance = bad_tool
    try:
        result = await client.post(f"/api/actions/{old['id']}/amend",
                                   json={"parameters": {"note": "修订草稿"}})
    finally:
        app.state.domain.check_compliance = original
    assert result.status_code >= 400
    assert (await client.get("/api/business/documents/001")).json()["note"] == "原始备注"
    assert (await client.get(f"/api/actions/{old['id']}")).json() == old


async def test_reject_reason_metadata_and_replay_are_private(pair):
    alice = pair["clients"][0]
    await login(alice, "alice")
    session, run = await proposal(alice)
    action = run["action"]["id"]
    assert (await alice.post(f"/api/actions/{action}/decision", json={"decision": "confirm", "reason": "不允许"})).status_code == 422
    assert (await alice.post(f"/api/actions/{action}/decision", json={"decision": "reject", "reason": "x" * 501})).status_code == 422
    first = await alice.post(f"/api/actions/{action}/decision", json={"decision": "reject", "reason": "原因甲"})
    assert first.status_code == 200 and first.json()["receipt"]["reason"] == "原因甲"
    view = (await alice.get(f"/api/actions/{action}")).json()
    assert view["decided_by"] and view["decided_at"]
    replay = await alice.post(f"/api/actions/{action}/decision", json={"decision": "reject", "reason": "原因乙"})
    assert replay.json()["replayed"] and replay.json()["receipt"]["reason"] == "原因甲"
    assert (await alice.get(f"/api/actions/{action}")).json()["decided_at"] == view["decided_at"]
    async with pair["apps"][0].state.sessions() as db:
        audits = (await db.execute(select(AuditRow).where(AuditRow.action_id == action))).scalars().all()
        assert all(a.created_at is not None for a in audits)
        assert any(a.event == "rejected" and a.detail == {"reason": "原因甲"} for a in audits)
    messages = (await alice.get(f"/api/sessions/{session}")).json()["messages"]
    assert "原因甲" not in json.dumps(messages, ensure_ascii=False)
    bob = await client_for(pair["apps"][0], base="http://127.0.0.1:15201")
    async with bob:
        await login(bob, "bob")
        assert (await bob.get(f"/api/actions/{action}")).status_code == 404
        assert (await bob.post(f"/api/actions/{action}/amend", json={"parameters": {"note": "越权"}})).status_code == 404


async def test_confirm_time_is_atomic_and_unchanged_by_replay(pair):
    client = pair["clients"][0]
    app = pair["apps"][0]
    await login(client, "alice")
    _, run = await proposal(client)
    action = run["action"]["id"]
    first = await client.post(f"/api/actions/{action}/decision", json={"decision": "confirm"})
    assert first.status_code == 200
    recorded = (await client.get(f"/api/actions/{action}")).json()
    assert recorded["status"] == "committed" and recorded["decided_by"] and recorded["decided_at"]
    replay = await client.post(f"/api/actions/{action}/decision", json={"decision": "confirm"})
    assert replay.status_code == 200 and replay.json()["replayed"]
    again = (await client.get(f"/api/actions/{action}")).json()
    assert (again["decided_by"], again["decided_at"]) == (recorded["decided_by"], recorded["decided_at"])
    async with app.state.sessions() as db:
        audits = (await db.execute(select(AuditRow).where(AuditRow.action_id == action))).scalars().all()
        assert any(a.event == "committed" and a.created_at for a in audits)


async def test_reject_reason_is_private_after_page_direct_recovery(pair):
    from test_page_direct import DOC, activity, propose_note
    client = pair["clients"][0]
    await login(client, "alice")
    run = await propose_note(client, "wo016-page-direct-reject")
    action = run["action"]["id"]
    response = await client.post(f"/api/actions/{action}/decision",
                                 json={"decision": "reject", "reason": "页面决定理由"})
    assert response.status_code == 200
    items = await activity(client, "review_lab.document", DOC["type"], DOC["id"])
    final = next(item for item in items if item["id"] == run["id"])["action"]
    assert final["receipt"]["reason"] == "页面决定理由" and final["decided_by"] and final["decided_at"]
    async with await client_for(pair["apps"][0], base="http://127.0.0.1:15201") as bob:
        await login(bob, "bob")
        assert "页面决定理由" not in json.dumps(await activity(bob, "review_lab.document", DOC["type"], DOC["id"]), ensure_ascii=False)
        assert (await bob.get(f"/api/actions/{action}")).status_code == 404


async def test_rejected_reason_is_not_in_revoked_replay_or_views(pair):
    from sqlalchemy import update
    from domains.review_lab.backend import Document
    client = pair["clients"][0]
    await login(client, "alice")
    session, run = await proposal(client)
    action = run["action"]["id"]
    first = await client.post(f"/api/actions/{action}/decision",
                              json={"decision": "reject", "reason": "私有拒绝原因"})
    assert first.status_code == 200 and first.json()["receipt"]["reason"] == "私有拒绝原因"
    async with pair["apps"][0].state.sessions() as db, db.begin():
        await db.execute(update(Document).where(Document.id == "001").values(visibility="restricted"))
    replay = await client.post(f"/api/actions/{action}/decision", json={"decision": "reject"})
    assert replay.status_code == 200 and replay.json()["replayed"]
    assert "私有拒绝原因" not in replay.text
    for response in (await client.get(f"/api/actions/{action}"),
                     await client.get(f"/api/runs/{run['id']}"),
                     await client.get(f"/api/sessions/{session}")):
        assert "私有拒绝原因" not in response.text


async def test_derived_rejection_reason_masked_even_in_replay(review_model_env):
    from test_assistant_r3 import _derived_note_candidate, set_visibility_sync
    env = review_model_env
    client = env["client"]
    session, run = await _derived_note_candidate(env)
    action_id = run["action"]["id"]
    response = await client.post(f"/api/actions/{action_id}/decision",
                                 json={"decision": "reject", "reason": "仅人可见的理由"})
    assert response.status_code == 200 and response.json()["receipt"]["reason"] == "仅人可见的理由"
    set_visibility_sync(env["db"], "002", "restricted")
    action = (await client.get(f"/api/actions/{action_id}")).json()
    assert set(action) == {"id", "status", "decision", "operation", "target", "display",
                           "payload", "receipt", "error", "run_id", "masked"}
    for response in (await client.get(f"/api/actions/{action_id}"),
                     await client.get(f"/api/runs/{run['id']}"),
                     await client.get(f"/api/sessions/{session}"),
                     await client.get("/api/pages/review_lab.document/runs",
                                      params={"object_type": "review_lab.document", "object_id": "001"}),
                     await client.post(f"/api/actions/{action_id}/decision", json={"decision": "reject"})):
        assert "仅人可见的理由" not in response.text
    set_visibility_sync(env["db"], "002", "normal")
    assert (await client.get(f"/api/actions/{action_id}")).json()["receipt"]["reason"] == "仅人可见的理由"


async def test_reject_reason_is_masked_when_authorization_revoked_before_reject(review_model_env):
    from test_assistant_r3 import _derived_note_candidate, set_visibility_sync
    env = review_model_env
    client = env["client"]
    _, run = await _derived_note_candidate(env)
    action_id = run["action"]["id"]
    set_visibility_sync(env["db"], "002", "restricted")
    response = await client.post(f"/api/actions/{action_id}/decision",
                                 json={"decision": "reject", "reason": "撤权时本人填写"})
    assert response.status_code == 200 and "撤权时本人填写" not in response.text
    assert (await client.get(f"/api/actions/{action_id}")).json()["masked"]
    set_visibility_sync(env["db"], "002", "normal")
    assert (await client.get(f"/api/actions/{action_id}")).json()["receipt"]["reason"] == "撤权时本人填写"


async def test_reason_never_enters_model_request(review_model_env):
    from conftest import captured_model_requests, doc_snapshot
    from test_assistant_r3 import script, send_assist
    client, model = review_model_env["client"], review_model_env["model"]
    session, run = await proposal(client)
    response = await client.post(f"/api/actions/{run['action']['id']}/decision",
                                 json={"decision": "reject", "reason": "绝不进入模型的私有原因"})
    assert response.status_code == 200
    await script(model, [{"content": "已收到，可继续。"}])
    run_id = await send_assist(client, session, "wo016-reason-history", "请总结先前的工作", doc_snapshot())
    await wait_run(client, run_id, {"succeeded"})
    requests = await captured_model_requests(model)
    assert requests and "绝不进入模型的私有原因" not in json.dumps(requests, ensure_ascii=False)


async def test_confirm_metadata_replay_and_external_status_reject_no_change(review_env):
    from test_external_write import propose_publish, stats
    client = review_env["client"]
    run = await propose_publish(client, "wo016-external-metadata")
    action_id = run["action"]["id"]
    accepted = await client.post(f"/api/actions/{action_id}/decision", json={"decision": "confirm"})
    assert accepted.status_code == 200
    initial = (await client.get(f"/api/actions/{action_id}")).json()
    assert initial["decided_by"] and initial["decided_at"]
    final = await wait_run(client, run["id"], {"succeeded"})
    replay = await client.post(f"/api/actions/{action_id}/decision", json={"decision": "confirm"})
    assert replay.status_code == 200 and replay.json()["replayed"]
    rejected = await client.post(f"/api/actions/{action_id}/decision",
                                 json={"decision": "reject", "reason": "不应覆盖"})
    assert rejected.status_code == 409
    after = (await client.get(f"/api/actions/{action_id}")).json()
    assert after["status"] == "external_succeeded"
    assert (after["decided_by"], after["decided_at"]) == (initial["decided_by"], initial["decided_at"])
    assert "不应覆盖" not in json.dumps(after, ensure_ascii=False)
    assert (await stats(review_env))["posts"]["/exchange/publish"] == 1


async def test_empty_reject_and_concurrent_decisions_preserve_first_metadata(pair):
    client = pair["clients"][0]
    await login(client, "alice")
    _, run = await proposal(client)
    action = run["action"]["id"]
    results = await asyncio.gather(*[client.post(f"/api/actions/{action}/decision",
        json={"decision": "reject", "reason": reason}) for reason in ("原因一", "原因二")])
    assert all(r.status_code == 200 for r in results)
    assert sorted(r.json()["replayed"] for r in results) == [False, True]
    assert results[0].json()["receipt"] == results[1].json()["receipt"]
    view = (await client.get(f"/api/actions/{action}")).json()
    assert view["decided_at"] and view["decided_by"]
    assert (await client.post(f"/api/actions/{action}/amend", json={"parameters": {"note": "后续"}})).status_code == 409
    _, second = await proposal(client, request_id="no-reason")
    result = await client.post(f"/api/actions/{second['action']['id']}/decision", json={"decision": "reject"})
    assert result.json()["receipt"] == {"decision": "rejected"}


async def test_amendment_rolls_back_on_insert_failure(pair):
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    client = pair["clients"][0]
    await login(client, "alice")
    _, run = await proposal(client)
    old = run["action"]

    def fail_flush(session, _context, _instances):
        if any(isinstance(item, ActionRecord) and item.amended_from == old["id"] for item in session.new):
            raise RuntimeError("synthetic insert failure")

    event.listen(Session, "before_flush", fail_flush)
    try:
        with pytest.raises(RuntimeError, match="synthetic insert failure"):
            await client.post(f"/api/actions/{old['id']}/amend", json={"parameters": {"note": "新候选"}})
    finally:
        event.remove(Session, "before_flush", fail_flush)
    assert (await client.get(f"/api/actions/{old['id']}")).json() == old
    async with pair["apps"][0].state.sessions() as db:
        records = (await db.execute(select(ActionRecord).where(ActionRecord.run_id == run["id"]))).scalars().all()
        assert len(records) == 1 and records[0].status == "pending"


async def test_old_candidate_does_not_change_after_target_version_moves(pair):
    client = pair["clients"][0]
    await login(client, "alice")
    _, run = await proposal(client)
    action = run["action"]
    saved = await client.post("/api/domain/operations/review_lab.save_note",
                              json={"id": "001", "version": "1", "note": "其他操作"})
    assert saved.status_code == 200
    response = await client.post(f"/api/actions/{action['id']}/amend", json={"parameters": {"note": "新建议"}})
    assert response.status_code == 409 and response.json()["reason"] and response.json()["next_step"]
    assert (await client.get(f"/api/actions/{action['id']}")).json() == action


async def test_preview_does_not_allow_nonlocal_or_undeclared_amendment(pair):
    from sqlalchemy import update
    client = pair["clients"][0]
    await login(client, "alice")
    _, run = await proposal(client)
    action = run["action"]["id"]
    async with pair["apps"][0].state.sessions() as db, db.begin():
        record = await db.get(ActionRecord, action)
        record.status = "external_pending"
    for route in ("amend", "amend/preview"):
        result = await client.post(f"/api/actions/{action}/{route}", json={"parameters": {"note": "无权修订"}})
        assert result.status_code == 409
    async with pair["apps"][0].state.sessions() as db:
        record = await db.get(ActionRecord, action)
        assert record.status == "external_pending" and record.amended_to is None


async def test_migration_0005_upgrades_old_schema_without_losing_rows(db_names):
    from pathlib import Path
    from foundation.migrator import run_migrations
    from conftest import ROOT
    name = db_names()
    path = ROOT / "backend/foundation/migrations"
    run_migrations(dsn(name), path, "cf_foundation_alembic_version", revision="p0004")
    # p0001 在新库使用当前元数据；删去新列来构造真实旧版 p0004 表形态。
    with psycopg.connect(sync_dsn(name), autocommit=True) as db:
        db.execute("ALTER TABLE foundation_actions DROP COLUMN IF EXISTS decided_at, DROP COLUMN IF EXISTS amended_from, DROP COLUMN IF EXISTS amended_to")
        db.execute("ALTER TABLE foundation_audit DROP COLUMN IF EXISTS created_at")
        db.execute("INSERT INTO foundation_actions (id,instance_id,owner_id,run_id,operation,target,package_id,package_version,contract,payload,display,status,attempts) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                   ("old", "legacy", "owner", "run", "op", psycopg.types.json.Json({"id": "001"}),
                    "pkg", "0.1.0", "foundation/1.0-draft", psycopg.types.json.Json({"x": 1}), "旧候选", "pending", 0))
        db.execute("INSERT INTO foundation_audit (instance_id,actor,event) VALUES ('legacy','owner','old_event')")
    run_migrations(dsn(name), path, "cf_foundation_alembic_version")
    with psycopg.connect(sync_dsn(name)) as db:
        row = db.execute("SELECT status,payload,decided_at,amended_from,amended_to FROM foundation_actions WHERE id='old'").fetchone()
        assert row == ("pending", {"x": 1}, None, None, None)
        assert db.execute("SELECT created_at FROM foundation_audit WHERE event='old_event'").fetchone()[0] is not None
        db.execute("INSERT INTO foundation_audit (instance_id,actor,event) VALUES ('legacy','owner','new_event')")
        assert db.execute("SELECT created_at FROM foundation_audit WHERE event='new_event'").fetchone()[0] is not None


async def test_superseded_chain_is_masked_after_source_revocation(pair):
    from sqlalchemy import update
    from domains.review_lab.backend import Document
    client = pair["clients"][0]
    await login(client, "alice")
    session, run = await proposal(client)
    original = run["action"]["id"]
    changed = await client.post(f"/api/actions/{original}/amend", json={"parameters": {"note": "修订建议"}})
    assert changed.status_code == 200
    new_id = changed.json()["action"]["id"]
    async with pair["apps"][0].state.sessions() as db, db.begin():
        row = await db.get(__import__("foundation.data", fromlist=["Run"]).Run, run["id"])
        row.snapshot = {**row.snapshot, "tool_sources": [{"type": "review_lab.document", "id": "002"}]}
        await db.execute(update(Document).where(Document.id == "002").values(visibility="restricted"))
    previous = (await client.get(f"/api/actions/{original}")).json()
    assert previous["status"] == "superseded" and previous["masked"] is True
    assert set(previous) == {"id", "status", "decision", "operation", "target", "display", "payload", "receipt", "error", "run_id", "masked"}
    chain = (await client.get(f"/api/actions/{new_id}/history")).json()["actions"]
    assert len(chain) == 2 and all(item["masked"] for item in chain)
    assert "修订建议" not in json.dumps(chain, ensure_ascii=False)
    assert (await client.post(f"/api/actions/{new_id}/amend", json={"parameters": {"note": "新请求"}})).status_code == 409
    assert "修订建议" not in (await client.get(f"/api/sessions/{session}")).text


async def test_amend_and_confirm_race_has_one_authoritative_outcome(pair):
    client = pair["clients"][1]
    await login(client, "alice")
    _, run = await proposal(client, pricing=True)
    action_id = run["action"]["id"]
    amend, confirm = await asyncio.gather(
        client.post(f"/api/actions/{action_id}/amend", json={"parameters": {"discount": 20}}),
        client.post(f"/api/actions/{action_id}/decision", json={"decision": "confirm"}))
    assert sorted((amend.status_code, confirm.status_code)) == [200, 409]
    if amend.status_code == 200:
        assert (await client.get("/api/business/quotes/Q101")).json()["discount"] == 10
        assert (await client.get(f"/api/actions/{action_id}")).json()["status"] == "superseded"
    else:
        assert (await client.get("/api/business/quotes/Q101")).json()["discount"] == 15
        assert (await client.get(f"/api/actions/{action_id}")).json()["status"] == "committed"


async def test_pricing_amend_rechecks_target_version_after_domain_calculation(pair):
    from sqlalchemy import update
    from domains.pricing_lab.backend import Quote
    client = pair["clients"][1]
    app = pair["apps"][1]
    await login(client, "alice")
    _, run = await proposal(client, pricing=True)
    old = run["action"]
    original_run = app.state.domain.run

    async def concurrent_update(scene_id, context):
        result = await original_run(scene_id, context)
        async with app.state.sessions() as db, db.begin():
            await db.execute(update(Quote).where(Quote.id == "Q101")
                             .values(discount=12, revision=Quote.revision + 1))
        return result

    app.state.domain.run = concurrent_update
    try:
        response = await client.post(f"/api/actions/{old['id']}/amend",
                                     json={"parameters": {"discount": 20}})
    finally:
        app.state.domain.run = original_run
    assert response.status_code == 409
    assert (await client.get(f"/api/actions/{old['id']}")).json() == old


async def test_pricing_amend_rechecks_actual_sources_after_revocation(pair):
    from sqlalchemy import delete
    from domains.pricing_lab.backend import Quote
    client = pair["clients"][1]
    app = pair["apps"][1]
    await login(client, "alice")
    _, run = await proposal(client, pricing=True)
    old = run["action"]
    original_run = app.state.domain.run

    async def remove_source(scene_id, context):
        result = await original_run(scene_id, context)
        await context.call_tool("pricing_lab.read_quote", {"id": "Q102"})
        async with app.state.sessions() as db, db.begin():
            await db.execute(delete(Quote).where(Quote.id == "Q102"))
        return result

    app.state.domain.run = remove_source
    try:
        response = await client.post(f"/api/actions/{old['id']}/amend",
                                     json={"parameters": {"discount": 20}})
    finally:
        app.state.domain.run = original_run
    assert response.status_code == 409
    assert (await client.get(f"/api/actions/{old['id']}")).json() == old


async def test_pricing_amend_checks_declared_operation_and_scope(pair):
    client = pair["clients"][1]
    await login(client, "alice")
    _, run = await proposal(client, pricing=True)
    old = run["action"]
    for params in ({}, {"discount": 0}, {"discount": 51}, {"discount": True},
                   {"discount": 20, "other": 1}):
        response = await client.post(f"/api/actions/{old['id']}/amend", json={"parameters": params})
        assert response.status_code == 422
        assert (await client.get(f"/api/actions/{old['id']}")).json() == old
    assert (await client.post(f"/api/actions/{old['id']}/decision", json={"decision": "reject"})).status_code == 200
    assert (await client.post(f"/api/actions/{old['id']}/amend", json={"parameters": {"discount": 20}})).status_code == 409


async def test_undeclared_scene_and_cross_instance_reject_amend(pair):
    from test_page_direct import page_run, REPORT
    client = pair["clients"][0]
    await login(client, "alice")
    response = await page_run(client, "wo016-no-amend", "review_lab.suggest_score",
                              "review_lab.analysis", REPORT, {"score": 50})
    run = await wait_run(client, response["id"], {"waiting_action"})
    action = run["action"]
    for route in ("amend", "amend/preview"):
        denied = await client.post(f"/api/actions/{action['id']}/{route}", json={"parameters": {"score": 51}})
        assert denied.status_code == 409 and denied.json()["reason"] and denied.json()["next_step"]
    assert (await client.get(f"/api/actions/{action['id']}")).json() == action
    other = pair["clients"][1]
    await login(other, "alice")
    assert (await other.post(f"/api/actions/{action['id']}/amend", json={"parameters": {"score": 51}})).status_code == 404


async def test_page_direct_amend_preserves_original_owner_and_run(pair):
    from test_page_direct import propose_note, activity, DOC
    client = pair["clients"][0]
    await login(client, "alice")
    run = await propose_note(client, "wo016-direct-amend")
    old = run["action"]
    result = await client.post(f"/api/actions/{old['id']}/amend", json={"parameters": {"note": "页面修订"}})
    assert result.status_code == 200
    replacement = result.json()["action"]
    assert replacement["payload"] == {"note": "[审阅建议] 页面修订"}
    recovered = await activity(client, "review_lab.document", DOC["type"], DOC["id"])
    item = next(item for item in recovered if item["id"] == run["id"])
    assert item["action"]["id"] == replacement["id"] and item["conversation_id"] is None
    assert (await client.post(f"/api/actions/{replacement['id']}/decision", json={"decision": "confirm"})).status_code == 200
    assert (await client.get("/api/business/documents/001")).json()["note"] == replacement["payload"]["note"]


async def test_amend_domain_fallback_uses_same_calculation(pair):
    client = pair["clients"][1]
    await login(client, "alice")
    with psycopg.connect(sync_dsn(pair["names"][1]), autocommit=True) as db:
        db.execute("UPDATE pricing_lab_quotes SET base_price=10000,cost=8950,discount=3 WHERE id='Q101'")
    _, run = await proposal(client, pricing=True, draft={"discount": 3})
    old = run["action"]
    preview = await client.post(f"/api/actions/{old['id']}/amend/preview",
                                json={"parameters": {"discount": 10}})
    assert preview.status_code == 200, preview.text
    candidate = preview.json()["candidate"]
    assert candidate["payload"] == {"discount": 5}
    assert "以修订值 10% 经毛利试算" in candidate["display"]
    assert "毛利过薄" in candidate["display"] and "调整候选为 5%" in candidate["display"]
    assert (await client.get(f"/api/actions/{old['id']}")).json() == old
    result = await client.post(f"/api/actions/{old['id']}/amend", json={"parameters": {"discount": 10}})
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["previous"]["status"] == "superseded"
    assert data["previous"]["payload"] == old["payload"]
    assert data["action"]["payload"] == {"discount": 5}
    assert data["action"]["display"] == candidate["display"]
    assert "以修订值 10% 经毛利试算" in data["action"]["display"]
    assert "毛利过薄" in data["action"]["display"] and "调整候选为 5%" in data["action"]["display"]
    trial = [step for step in data["steps"] if step.get("tool") == "pricing_lab.check_margin"]
    assert [step["output"]["discount"] for step in trial] == [10, 5]
    assert (await client.get("/api/business/quotes/Q101")).json()["discount"] == 3
    history = (await client.get(f"/api/actions/{data['action']['id']}/history")).json()["actions"]
    assert [a["id"] for a in history] == [old["id"], data["action"]["id"]]
    assert history[-1]["display"] == candidate["display"]
    stored_run = (await client.get(f"/api/runs/{run['id']}")).json()
    assert all(step.get("input", {}).get("discount") != 10
               for step in stored_run["steps"] if isinstance(step.get("input"), dict))
    async with pair["apps"][1].state.sessions() as db:
        record = await db.get(ActionRecord, data["action"]["id"])
        request = pair["apps"][1].state.gate.request_of(record)
        assert request["payload"] == {"discount": 5} and 10 not in request["payload"].values()
        assert "10%" not in json.dumps(request, ensure_ascii=False)
    assert (await client.post(f"/api/actions/{old['id']}/decision", json={"decision": "confirm"})).status_code == 409
    confirmed = await client.post(f"/api/actions/{data['action']['id']}/decision", json={"decision": "confirm"})
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "committed"
    assert (await client.get("/api/business/quotes/Q101")).json()["discount"] == 5
