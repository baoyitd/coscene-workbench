"""可选对象绑定：同页面整表/单对象、权限与草稿基准合成回归。"""
from __future__ import annotations

import json

import psycopg
import pytest

from conftest import captured_model_requests, client_for, login, new_session, sync_dsn, wait_run
from test_assistant_r2 import script
from test_page_direct import page_run

pytestmark = pytest.mark.asyncio

REVIEW = "review_lab.list_mixed"
PRICING = "pricing_lab.board_mixed"
DOC = {"type": "review_lab.document", "id": "001", "version": "1"}
QUOTE = {"type": "pricing_lab.quote", "id": "Q101", "version": "1"}


async def submit(client, scene, page, obj=None, draft=None, base=None, request_id="wo018"):
    snapshot = {"page_id": page, "object": obj, "draft": draft or {}}
    if base is not None:
        snapshot["draft_base_version"] = base
    return await client.post("/api/runs", json={"request_id": request_id, "scene_id": scene,
                                                "page": snapshot, "delay_ms": 5})


async def test_optional_page_matrix_and_page_recovery(pair):
    client = pair["clients"][1]
    await login(client, "alice")
    summary = await submit(client, "pricing_lab.board_summary", PRICING)
    assert summary.status_code == 202, summary.text
    summary_run = await wait_run(client, summary.json()["id"], {"succeeded"})
    assert summary_run["snapshot"]["object"] is None and summary_run["result"]["value"]["count"] == 6
    for scene in ("pricing_lab.check_quote", "pricing_lab.suggest_discount"):
        assert (await submit(client, scene, PRICING, request_id="missing-" + scene)).status_code == 422
    assert (await submit(client, "pricing_lab.board_summary", PRICING, draft={"discount": 15}, request_id="no-object-draft")).status_code == 422
    assert (await submit(client, "pricing_lab.check_quote", PRICING, {**QUOTE, "type": "pricing_lab.discount_rule"}, request_id="wrong-type")).status_code == 422
    assert (await submit(client, "pricing_lab.suggest_discount", PRICING, QUOTE, {"discount": 15}, "old", "stale")).status_code == 422
    proposal = await submit(client, "pricing_lab.suggest_discount", PRICING, QUOTE, {"discount": 15}, "1", "valid")
    assert proposal.status_code == 202, proposal.text
    run = await wait_run(client, proposal.json()["id"], {"waiting_action"})
    assert run["action"]["target"] == QUOTE
    whole = await client.get(f"/api/pages/{PRICING}/runs")
    row = await client.get(f"/api/pages/{PRICING}/runs", params={"object_type": QUOTE["type"], "object_id": QUOTE["id"]})
    assert [item["id"] for item in whole.json()["runs"]] == [summary_run["id"]]
    assert [item["id"] for item in row.json()["runs"]] == [run["id"]]
    assert (await client.get(f"/api/pages/{PRICING}/runs", params={"object_type": QUOTE["type"]})).status_code == 422
    assert (await client.get(f"/api/business/quotes/Q101")).json()["discount"] == 10
    assert (await client.post(f"/api/actions/{run['action']['id']}/decision", json={"decision": "confirm"})).status_code == 200
    assert (await client.get(f"/api/business/quotes/Q101")).json()["discount"] == 15


async def test_review_mixed_objects_and_domain_authorization(pair):
    client = pair["clients"][0]
    await login(client, "alice")
    whole = await submit(client, "review_lab.overview_digest", REVIEW)
    assert whole.status_code == 202
    assert (await wait_run(client, whole.json()["id"], {"succeeded"}))["result"]["value"]["digest"]["documents"] == 6
    assert (await submit(client, "review_lab.read_document", REVIEW, request_id="missing-review")).status_code == 422
    item = await submit(client, "review_lab.read_document", REVIEW, DOC, request_id="selected-review")
    assert item.status_code == 202
    assert (await wait_run(client, item.json()["id"], {"succeeded"}))["facts"]["id"] == "001"
    async with pair["apps"][0].state.sessions() as db, db.begin():
        from sqlalchemy import update
        from domains.review_lab.backend import Document
        await db.execute(update(Document).where(Document.id == "002").values(visibility="restricted"))
    assert (await submit(client, "review_lab.read_document", REVIEW, {**DOC, "id": "002"}, request_id="restricted")).status_code == 403
    assert (await client.get(f"/api/pages/{REVIEW}/runs", params={"object_type": DOC["type"], "object_id": "002"})).status_code == 403


async def test_same_page_late_result_and_candidate_stay_with_original_object(pair):
    client = pair["clients"][0]
    await login(client, "alice")
    held = await page_run(client, "wo018-late", "review_lab.read_document", REVIEW, DOC, hold=True)
    other = await submit(client, "review_lab.read_document", REVIEW, {**DOC, "id": "002"}, request_id="other-row")
    assert other.status_code == 202
    await wait_run(client, other.json()["id"], {"succeeded"})
    await client.post(f"/api/test/runs/{held['id']}/release")
    completed = await wait_run(client, held["id"], {"succeeded"})
    assert completed["snapshot"]["object"] == DOC
    params = {"object_type": DOC["type"], "object_id": "002"}
    other_rows = (await client.get(f"/api/pages/{REVIEW}/runs", params=params)).json()["runs"]
    assert held["id"] not in [run["id"] for run in other_rows]
    assert (await client.get(f"/api/pages/{REVIEW}/runs")).json()["runs"] == []


async def test_aggregate_source_revoked_in_mixed_session_is_masked_and_restored(pair):
    client = pair["clients"][0]
    await login(client, "alice")
    session = await new_session(client)
    whole = await client.post(f"/api/sessions/{session}/turns", json={"request_id": "aggregate-before",
        "scene_id": "review_lab.overview_digest", "prompt": "整表", "page": {"page_id": REVIEW,
        "object": None, "draft": {}}, "delay_ms": 5})
    assert whole.status_code == 202
    original = await wait_run(client, whole.json()["id"], {"succeeded"})
    assert {"type": "review_lab.document", "id": "002"} in original["snapshot"]["tool_sources"]
    row = await client.post(f"/api/sessions/{session}/turns", json={"request_id": "selected-before",
        "scene_id": "review_lab.read_document", "prompt": "当前行", "page": {"page_id": REVIEW,
        "object": DOC, "draft": {}}, "delay_ms": 5})
    assert row.status_code == 202
    await wait_run(client, row.json()["id"], {"succeeded"})
    async with pair["apps"][0].state.sessions() as db, db.begin():
        from sqlalchemy import update
        from domains.review_lab.backend import Document
        await db.execute(update(Document).where(Document.id == "002").values(visibility="restricted"))
    hidden = (await client.get(f"/api/runs/{original['id']}" )).json()
    assert hidden["derived_masked"] and hidden["result"]["value"]["masked"]
    hidden_whole = (await client.get(f"/api/pages/{REVIEW}/runs")).json()["runs"]
    assert next(run for run in hidden_whole if run["id"] == original["id"])["derived_masked"]
    async with pair["apps"][0].state.sessions() as db, db.begin():
        await db.execute(update(Document).where(Document.id == "002").values(visibility="normal"))
    restored = (await client.get(f"/api/runs/{original['id']}" )).json()
    assert not restored.get("derived_masked") and restored["result"]["value"]["digest"]["documents"] == 6


async def test_mixed_assistant_filters_scenes_and_masks_revoked_tool_source(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as db:
        db.execute("UPDATE review_lab_documents SET note=%s WHERE id='002'", ("WO018_PRIVATE_SOURCE",))
    session = await new_session(client)
    await script(model, [{"tool_calls": [{"name": "review_lab__read_document", "arguments": {"id": "002"}}]},
                         {"content": "派生 WO018_PRIVATE_SOURCE"}])
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "mixed-source", "scene_id": "foundation.assist", "prompt": "查看第二份",
        "page": {"page_id": REVIEW, "object": None, "draft": {}}, "delay_ms": 5})
    assert response.status_code == 202, response.text
    run = await wait_run(client, response.json()["id"], {"succeeded"})
    requests = await captured_model_requests(model)
    assert "WO018_PRIVATE_SOURCE" in json.dumps(requests, ensure_ascii=False)
    first_request = json.dumps(requests[0], ensure_ascii=False)
    assert "review_lab.suggest_note" not in first_request
    with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as db:
        db.execute("UPDATE review_lab_documents SET visibility='restricted' WHERE id='002'")
    for endpoint in (f"/api/runs/{run['id']}", f"/api/sessions/{session}", f"/api/pages/{REVIEW}/runs"):
        assert "WO018_PRIVATE_SOURCE" not in (await client.get(endpoint)).text
    denied = await client.post("/api/runs", json={"request_id": "mixed-denied", "scene_id": "review_lab.read_document",
        "page": {"page_id": REVIEW, "object": {**DOC, "id": "002"}, "draft": {}}, "delay_ms": 5})
    assert denied.status_code == 403
    with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as db:
        db.execute("UPDATE review_lab_documents SET visibility='normal' WHERE id='002'")
    assert "WO018_PRIVATE_SOURCE" in (await client.get(f"/api/runs/{run['id']}")).text


async def test_optional_review_stale_draft_after_same_page_whole_request(review_model_env):
    from test_assistant_r2 import select_scene
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    no_object = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "mixed-whole", "scene_id": "review_lab.overview_digest", "prompt": "整表",
        "page": {"page_id": REVIEW, "object": None, "draft": {}}, "delay_ms": 5})
    assert no_object.status_code == 202
    await wait_run(client, no_object.json()["id"], {"succeeded"})
    saved = await client.post("/api/domain/operations/review_lab.save_note",
                              json={"id": "001", "version": "1", "note": "其他更新"})
    assert saved.status_code == 200
    stale = {"page_id": REVIEW, "object": {**DOC, "version": "2"},
             "draft": {"note": "旧草稿"}, "draft_base_version": "1"}
    explicit = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "mixed-stale-explicit", "scene_id": "review_lab.suggest_note",
        "prompt": "形成候选", "page": stale, "delay_ms": 5})
    assert explicit.status_code == 422 and "草稿基于旧版本" in explicit.text
    # 助手选择后再次校验（与 WO-013 相同语义）需要该场景在 optional 页可选择。
    await select_scene(model, "review_lab.suggest_note")
    assisted = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "mixed-stale-assist", "scene_id": "foundation.assist",
        "prompt": "按草稿形成候选", "page": stale, "delay_ms": 5})
    assert assisted.status_code == 202
    run = await wait_run(client, assisted.json()["id"], {"failed"})
    assert "草稿基于旧版本" in run["error"] and run["action"] is None
    assert (await client.get("/api/business/documents/001")).json()["note"] == "其他更新"


async def test_optional_review_stale_draft_route_fails_after_model_selection(review_model_env):
    from test_nl_routing import select
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    saved = await client.post("/api/domain/operations/review_lab.save_note",
                              json={"id": "001", "version": "1", "note": "版本前移"})
    assert saved.status_code == 200
    await select(model, "review_lab.suggest_note")
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "mixed-stale-route", "scene_id": "foundation.route", "prompt": "按草稿形成候选",
        "page": {"page_id": REVIEW, "object": {**DOC, "version": "2"}, "draft": {"note": "旧草稿"},
                 "draft_base_version": "1"}, "delay_ms": 5})
    assert response.status_code == 202
    run = await wait_run(client, response.json()["id"], {"failed"})
    assert "草稿基于旧版本" in run["error"] and run["action"] is None
    assert (await client.get("/api/business/documents/001")).json()["note"] == "版本前移"


async def test_optional_assistant_tool_cannot_read_restricted_object(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as db:
        db.execute("UPDATE review_lab_documents SET visibility='restricted',note='DENIED_TOOL_MARKER' WHERE id='002'")
    session = await new_session(client)
    await script(model, [{"tool_calls": [{"name": "review_lab__read_document", "arguments": {"id": "002"}}]}])
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "mixed-denied-tool", "scene_id": "foundation.assist", "prompt": "查资料002",
        "page": {"page_id": REVIEW, "object": None, "draft": {}}, "delay_ms": 5})
    assert response.status_code == 202
    run = await wait_run(client, response.json()["id"], {"failed"})
    assert run["action"] is None
    assert "DENIED_TOOL_MARKER" not in json.dumps(await captured_model_requests(model), ensure_ascii=False)


async def test_optional_object_requirement_cannot_be_bypassed_by_model(review_model_env):
    from test_assistant_r2 import select_scene
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    await select_scene(model, "review_lab.suggest_note")
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "mixed-forged-selection", "scene_id": "foundation.assist", "prompt": "修改资料",
        "page": {"page_id": REVIEW, "object": None, "draft": {}}, "delay_ms": 5})
    assert response.status_code == 202
    run = await wait_run(client, response.json()["id"], {"failed"})
    assert run["action"] is None and (await client.get("/api/business/documents/001")).json()["version"] == "1"


async def test_optional_route_filters_object_scene_before_model_selection(review_model_env):
    client, model = review_model_env["client"], review_model_env["model"]
    session = await new_session(client)
    await script(model, [{"content": json.dumps({"kind": "select", "scene_id": "review_lab.suggest_note", "params": {}})}])
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "route-no-object", "scene_id": "foundation.route", "prompt": "修改资料",
        "page": {"page_id": REVIEW, "object": None, "draft": {}}, "delay_ms": 5})
    assert response.status_code == 202
    run = await wait_run(client, response.json()["id"], {"failed"})
    assert run["action"] is None
    captured = json.dumps(await captured_model_requests(model), ensure_ascii=False)
    assert "review_lab.suggest_note" not in captured


async def test_optional_candidate_is_masked_when_actual_source_is_revoked(review_model_env):
    env = review_model_env
    client, model = env["client"], env["model"]
    marker = "WO018候选实际来源"
    with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as db:
        db.execute("UPDATE review_lab_documents SET note=%s WHERE id='002'", (marker,))
    session = await new_session(client)
    await script(model, [{"tool_calls": [{"name": "review_lab__read_document", "arguments": {"id": "002"}}]},
                         {"tool_calls": [{"name": "select_scene", "arguments": {"scene_id": "review_lab.suggest_note", "params": {}}}]}])
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": "mixed-derived-candidate", "scene_id": "foundation.assist", "prompt": "参考002形成建议",
        "page": {"page_id": REVIEW, "object": DOC, "draft": {"note": "当前行建议"}, "draft_base_version": "1"}, "delay_ms": 5})
    assert response.status_code == 202
    run = await wait_run(client, response.json()["id"], {"waiting_action", "failed"})
    assert run["status"] == "waiting_action", run
    action = run["action"]["id"]
    with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as db:
        db.execute("UPDATE review_lab_documents SET visibility='restricted' WHERE id='002'")
    masked = (await client.get(f"/api/actions/{action}")).json()
    assert masked["masked"] and masked["payload"] == {"masked": True}
    assert (await client.post(f"/api/actions/{action}/decision", json={"decision": "confirm"})).status_code == 409
    assert (await client.get("/api/business/documents/001")).json()["version"] == "1"
    assert marker not in (await client.get(f"/api/sessions/{session}")).text
    with psycopg.connect(sync_dsn(env["db"]), autocommit=True) as db:
        db.execute("UPDATE review_lab_documents SET visibility='normal' WHERE id='002'")
    assert (await client.post(f"/api/actions/{action}/decision", json={"decision": "confirm"})).status_code == 200


async def test_pricing_mixed_source_revocation_masks_aggregate_and_preserves_other_row(pair):
    client = pair["clients"][1]
    await login(client, "alice")
    session = await new_session(client)
    whole = await client.post(f"/api/sessions/{session}/turns", json={"request_id": "price-whole",
        "scene_id": "pricing_lab.board_summary", "prompt": "整表", "page": {"page_id": PRICING,
        "object": None, "draft": {}}, "delay_ms": 5})
    assert whole.status_code == 202
    whole_run = await wait_run(client, whole.json()["id"], {"succeeded"})
    row = await client.post(f"/api/sessions/{session}/turns", json={"request_id": "price-row",
        "scene_id": "pricing_lab.check_quote", "prompt": "当前行", "page": {"page_id": PRICING,
        "object": QUOTE, "draft": {}}, "delay_ms": 5})
    assert row.status_code == 202
    await wait_run(client, row.json()["id"], {"succeeded"})
    with psycopg.connect(sync_dsn(pair["names"][1]), autocommit=True) as db:
        db.execute("DELETE FROM pricing_lab_quotes WHERE id='Q102'")
    masked = (await client.get(f"/api/runs/{whole_run['id']}" )).json()
    assert masked["derived_masked"] and masked["result"]["value"]["masked"]
    assert (await client.get(f"/api/runs/{row.json()['id']}" )).status_code == 200
    assert (await submit(client, "pricing_lab.check_quote", PRICING, {**QUOTE, "id": "Q102"}, request_id="missing-price")).status_code == 404


async def test_pricing_mixed_rule_assistant_rejects_other_user_row(pricing_model_env):
    from conftest import USERS
    env = pricing_model_env
    client, model = env["client"], env["model"]
    own = (await client.post("/api/domain/operations/pricing_lab.create_rule", json={"channel": "本人的渠道", "ceiling": 20})).json()
    async with await client_for(env["app"]) as bob:
        await login(bob, "bob", USERS["bob"])
        other = (await bob.post("/api/domain/operations/pricing_lab.create_rule", json={"channel": "WO018他人渠道", "ceiling": 30})).json()
    session = await new_session(client)
    whole = await client.post(f"/api/sessions/{session}/turns", json={"request_id": "rules-whole",
        "scene_id": "pricing_lab.rules_overview", "prompt": "本人规则", "page": {"page_id": "pricing_lab.rules_mixed",
        "object": None, "draft": {}}, "delay_ms": 5})
    assert whole.status_code == 202
    assert (await wait_run(client, whole.json()["id"], {"succeeded"}))["result"]["value"]["count"] == 1
    await script(model, [{"tool_calls": [{"name": "pricing_lab__read_rule", "arguments": {"id": other["id"]}}]}])
    run = await client.post(f"/api/sessions/{session}/turns", json={"request_id": "rules-denied",
        "scene_id": "foundation.assist", "prompt": "读取另一条规则", "page": {"page_id": "pricing_lab.rules_mixed",
        "object": {"type": "pricing_lab.discount_rule", "id": own["id"], "version": own["version"]}, "draft": {}}, "delay_ms": 5})
    assert run.status_code == 202
    failed = await wait_run(client, run.json()["id"], {"failed"})
    assert failed["action"] is None
    assert "WO018他人渠道" not in json.dumps(await captured_model_requests(model), ensure_ascii=False)
    blocked = await submit(client, "pricing_lab.suggest_ceiling", "pricing_lab.rules_mixed",
        {"type": "pricing_lab.discount_rule", "id": other["id"], "version": other["version"]},
        {"ceiling": 25}, other["version"], "other-rule")
    assert blocked.status_code == 404


async def test_optional_object_candidate_stale_draft_pricing(pair):
    client = pair["clients"][1]
    await login(client, "alice")
    saved = await client.post("/api/domain/operations/pricing_lab.mark_reviewed", json={"id": "Q101", "version": "1"})
    assert saved.status_code == 200
    current = {**QUOTE, "version": saved.json()["version"]}
    rejected = await submit(client, "pricing_lab.suggest_discount", PRICING, current,
                            {"discount": 20}, "1", "price-old-draft")
    assert rejected.status_code == 422 and "草稿基于旧版本" in rejected.text
    latest = (await client.get("/api/business/quotes/Q101")).json()
    assert latest["version"] == current["version"] and latest["discount"] == 10


async def test_optional_manifest_declarations_reject_ambiguous_combinations(tmp_path):
    from test_contract import REVIEW as ROOT, patched
    from foundation.contracts import ContractError, read_manifest
    def mutate_missing_type(data):
        page = next(p for p in data["pages"] if p["id"] == REVIEW)
        page["object_type"] = None
    with pytest.raises(ContractError):
        read_manifest(patched(tmp_path / "a", ROOT, mutate_missing_type))
    def mutate_missing_requirement(data):
        scene = next(s for s in data["scenes"] if s["id"] == "review_lab.read_document")
        del scene["requires_object"]
    with pytest.raises(ContractError):
        read_manifest(patched(tmp_path / "b", ROOT, mutate_missing_requirement))
    def mutate_proposal_without_object(data):
        scene = next(s for s in data["scenes"] if s["id"] == "review_lab.suggest_note")
        scene["requires_object"] = False
    with pytest.raises(ContractError):
        read_manifest(patched(tmp_path / "c", ROOT, mutate_proposal_without_object))


async def test_unchanged_legacy_manifests_keep_binary_object_behavior(tmp_path, db_names):
    """剔除新增页面及声明，使用基线清单形态重新装配同一底座。"""
    from contextlib import AsyncExitStack
    from conftest import INSTANCES, USERS, dsn
    from foundation.instance import create_instance_app
    from test_contract import patched
    def legacy(data):
        data["pages"] = [p for p in data["pages"] if not p["id"].endswith(("list_mixed", "board_mixed", "rules_mixed"))]
        for scene in data["scenes"]:
            scene["pages"] = [p for p in scene["pages"] if not p.endswith(("list_mixed", "board_mixed", "rules_mixed"))]
            if scene["id"] == "pricing_lab.rules_overview":
                scene["pages"] = ["pricing_lab.rules"]
            scene.pop("requires_object", None)
    async with AsyncExitStack() as stack:
        clients = []
        for index, (instance, root) in enumerate(INSTANCES):
            copied = patched(tmp_path / str(index), root, legacy)
            app = create_instance_app(instance, copied, dsn(db_names()), synthetic_users=USERS)
            await stack.enter_async_context(app.router.lifespan_context(app))
            client = await stack.enter_async_context(await client_for(app, base=f"http://127.0.0.1:{15201+index}"))
            await login(client, "alice")
            clients.append(client)
        review, pricing = clients
        assert (await submit(review, "review_lab.read_document", "review_lab.list", request_id="legacy-missing")).status_code == 422
        assert (await submit(review, "review_lab.read_document", "review_lab.list", DOC, request_id="legacy-valid")).status_code == 202
        assert (await submit(pricing, "pricing_lab.board_summary", "pricing_lab.board", QUOTE, request_id="legacy-extra")).status_code == 422
        assert (await submit(pricing, "pricing_lab.board_summary", "pricing_lab.board", request_id="legacy-whole")).status_code == 202
