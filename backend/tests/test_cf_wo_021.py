"""CF-WO-021：空草稿、已提交草稿来源和冻结候选的合成回归。"""
from __future__ import annotations

import pytest

from conftest import new_session, wait_run
from test_assistant_r2 import select_scene
from test_page_direct import DOC, REPORT, page_run

pytestmark = pytest.mark.asyncio
QUOTE = {"type": "pricing_lab.quote", "id": "Q101", "version": "1"}


@pytest.mark.parametrize("scene,page,obj,field,formal,edited,expected", [
    ("pricing_lab.suggest_discount", "pricing_lab.board_mixed", QUOTE, "discount", 10, 15, 15),
    ("review_lab.suggest_note", "review_lab.list_mixed", DOC, "note", "原始备注", "新备注", "[审阅建议] 新备注"),
    ("review_lab.suggest_note", "review_lab.document", DOC, "note", "原始备注", "新备注", "[审阅建议] 新备注"),
    ("review_lab.review_note_agent", "review_lab.document", DOC, "note", "原始备注", "新备注", "[Agent 审阅建议] 新备注"),
    ("review_lab.suggest_score", "review_lab.analysis", REPORT, "score", 42, 70, 56),
    ("review_lab.suggest_score_agents", "review_lab.analysis", REPORT, "score", 42, 70, 56),
    ("review_lab.propose_publish", "review_lab.document", DOC, "note", "原始备注", "新备注", "新备注"),
])
async def test_empty_same_and_edited_draft(pair, scene, page, obj, field, formal, edited, expected):
    client = pair["clients"][1 if scene.startswith("pricing") else 0]
    from conftest import login
    await login(client, "alice")
    for label, draft in (("empty", {}), ("same", {field: formal}), ("edited", {field: edited})):
        response = await page_run(client, f"wo021-{scene}-{label}", scene, page, obj, draft)
        run = await wait_run(client, response["id"], {"waiting_action"})
        action = run["action"]
        display = action["display"]
        shown = f"「{formal}」" if field == "note" else f"{formal}{'%' if field == 'discount' else ''}"
        if label == "empty":
            assert f"以当前正式值 {shown}" in display and "页面草稿" not in display
            assert run["snapshot"]["draft"] == {}
        elif label == "same":
            assert f"以页面草稿 {shown}（与当前正式值相同）" in display
        else:
            assert "以页面草稿" in display and "与当前正式值相同" not in display
            assert action["payload"][field] == expected
        assert action["target"] == obj and action["status"] == "pending"
    url = "/api/business/quotes/Q101" if scene.startswith("pricing") else (
        "/api/business/reports/001" if field == "score" else "/api/business/documents/001")
    assert (await client.get(url)).json()[field] == formal


async def test_mixed_rule_empty_and_explicit_ceiling(pricing):
    created = await pricing.post("/api/domain/operations/pricing_lab.create_rule",
                                 json={"channel": "合成渠道", "ceiling": 20})
    assert created.status_code == 200, created.text
    rule = created.json()
    target = {"type": "pricing_lab.discount_rule", "id": rule["id"], "version": rule["version"]}
    for index, (draft, text) in enumerate((({}, "以当前正式值 20%"), ({"ceiling": 20}, "以页面草稿 20%（与当前正式值相同）"),
                                            ({"ceiling": 25}, "以页面草稿 25%"))):
        response = await page_run(pricing, f"wo021-rule-{index}", "pricing_lab.suggest_ceiling",
                                  "pricing_lab.rules_mixed", target, draft)
        run = await wait_run(pricing, response["id"], {"waiting_action"})
        assert text in run["action"]["display"]
        assert run["action"]["payload"]["ceiling"] == draft.get("ceiling", 20)
    assert (await pricing.get(f"/api/business/rules/{rule['id']}")).json()["ceiling"] == 20


@pytest.mark.parametrize("discount", [0, 51, 999, -1])
async def test_out_of_range_discount_fails_before_proposal(pricing, discount):
    response = await page_run(pricing, f"wo021-invalid-{discount}", "pricing_lab.suggest_discount",
                              "pricing_lab.board_mixed", QUOTE, {"discount": discount})
    run = await wait_run(pricing, response["id"], {"failed"})
    assert "折扣必须是 1 至 50 的整数百分比" in run["error"]
    assert run["action"] is None and (await pricing.get("/api/business/quotes/Q101")).json()["discount"] == 10


async def test_stale_and_whitelist_still_rejected(pair):
    from conftest import login
    for client, page, scene, obj, field, value in (
        (pair["clients"][0], "review_lab.list_mixed", "review_lab.suggest_note", DOC, "note", "旧备注"),
        (pair["clients"][1], "pricing_lab.board_mixed", "pricing_lab.suggest_discount", QUOTE, "discount", 15),
    ):
        await login(client, "alice")
        body = {"request_id": "wo021-stale", "scene_id": scene, "page": {"page_id": page,
                "object": obj, "draft": {field: value}, "draft_base_version": "old"}}
        assert (await client.post("/api/runs", json=body)).status_code == 422
        body["request_id"] = "wo021-unauthorized-field"
        body["page"]["draft"] = {"unauthorized": value}
        body["page"]["draft_base_version"] = "1"
        assert (await client.post("/api/runs", json=body)).status_code == 422


async def test_present_empty_note_and_zero_score_are_not_missing(review):
    empty = await page_run(review, "wo021-empty-note", "review_lab.suggest_note",
                           "review_lab.document", DOC, {"note": ""})
    failed = await wait_run(review, empty["id"], {"failed"})
    assert "合规检查缺少待检查备注" in failed["error"] and failed["action"] is None
    zero = await page_run(review, "wo021-zero-score", "review_lab.suggest_score",
                          "review_lab.analysis", REPORT, {"score": 0})
    run = await wait_run(review, zero["id"], {"waiting_action"})
    assert run["action"]["payload"] == {"score": 21}
    assert "以页面草稿 0" in run["action"]["display"] and "与当前正式值相同" not in run["action"]["display"]


async def test_empty_draft_uses_acceptance_time_facts_not_later_update(review):
    response = await page_run(review, "wo021-held-fact", "review_lab.suggest_note",
                              "review_lab.document", DOC, {}, hold=True)
    saved = await review.post("/api/domain/operations/review_lab.save_note",
                              json={"id": "001", "version": "1", "note": "后续正式更新"})
    assert saved.status_code == 200
    await review.post(f"/api/test/runs/{response['id']}/release")
    run = await wait_run(review, response["id"], {"waiting_action"})
    assert run["action"]["payload"] == {"note": "[审阅建议] 原始备注"}
    assert "以当前正式值 「原始备注」" in run["action"]["display"]
    assert run["action"]["target"]["version"] == "1"
    decision = await review.post(f"/api/actions/{run['action']['id']}/decision", json={"decision": "confirm"})
    assert decision.status_code == 409
    assert (await review.get("/api/business/documents/001")).json()["note"] == "后续正式更新"


async def test_empty_explicit_chat_and_nl_clarify(pricing_model_env):
    client, model = pricing_model_env["client"], pricing_model_env["model"]
    session = await new_session(client)
    page = {"page_id": "pricing_lab.quote", "object": QUOTE, "draft": {}}
    response = await client.post(f"/api/sessions/{session}/turns", json={"request_id": "wo021-chat-empty",
        "scene_id": "pricing_lab.suggest_discount", "prompt": "形成建议", "page": page, "delay_ms": 5})
    assert response.status_code == 202
    run = await wait_run(client, response.json()["id"], {"waiting_action"})
    assert "以当前正式值 10%" in run["action"]["display"]
    await select_scene(model, "pricing_lab.nl_propose_discount", reply="")
    response = await client.post(f"/api/sessions/{session}/turns", json={"request_id": "wo021-chat-clarify",
        "scene_id": "foundation.assist", "prompt": "形成建议", "page": page, "delay_ms": 5})
    assert response.status_code == 202
    run = await wait_run(client, response.json()["id"], {"succeeded"})
    assert run["result"]["value"]["kind"] == "clarify" and "请说明目标折扣" in run["result"]["display"]
    assert run["action"] is None


async def test_external_task_empty_draft_keeps_basis_through_completion(review_env):
    client, standin = review_env["client"], review_env["standin"]["client"]
    response = await page_run(client, "wo021-async-empty", "review_lab.remote_review_task",
                              "review_lab.document", DOC, {})
    run = await wait_run(client, response["id"], {"waiting_external"})
    task = run["external_calls"][0]["task_id"]
    assert (await standin.post(f"/test/tasks/{task}/complete")).status_code == 200
    refreshed = await client.post(f"/api/runs/{run['id']}/external-refresh")
    assert refreshed.status_code == 200, refreshed.text
    action = refreshed.json()["run"]["action"]
    assert action["payload"]["note"] == "[外部复核] 原始备注"
    assert "以当前正式值 「原始备注」" in action["display"] and "页面草稿" not in action["display"]
    assert (await client.get("/api/business/documents/001")).json()["note"] == "原始备注"
