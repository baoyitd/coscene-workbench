"""CF-WO-002 R2-01：同一领域访问策略在会话读取、后续历史选择与公共数据查询
中一致生效（合成策略探针；不声称真实权限发生频率或真实模型验证）。

review_lab `visibility` 受限的资料：会话读取遮蔽其运行与来源消息（同一会话
其他有权对象历史保留）；新 Chat 请求的历史截点不选入被禁止对象的消息；
公共数据查询不返回受限行；允许对象行为不变。
"""

from __future__ import annotations

from conftest import login, new_session, wait_run
from test_history_access import set_visibility
from test_page_direct import DOC, DOC2

SESSION = "R2-01 会话"


async def chat_turn(client, session, request_id, scene_id, page_id, object_ref,
                    draft=None, prompt="chat"):
    page = {"page_id": page_id, "object": object_ref, "draft": draft or {}}
    if draft and object_ref:
        page["draft_base_version"] = object_ref["version"]
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": scene_id, "prompt": prompt,
        "page": page, "delay_ms": 10, "hold_result": False})
    assert response.status_code == 202, response.text
    return response.json()["id"]


async def test_session_read_masks_restricted_keeps_allowed(pair):
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice, SESSION)
    # 同一会话：对象 002 的候选运行 + 对象 001 的只读运行（跨对象历史）
    run_002 = await chat_turn(alice, session, "hc-1", "review_lab.suggest_note",
                              "review_lab.document", DOC2, {"note": "受限前候选"})
    await wait_run(alice, run_002, {"waiting_action"})
    run_001 = await chat_turn(alice, session, "hc-2", "review_lab.read_document",
                              "review_lab.list", DOC)
    await wait_run(alice, run_001, {"succeeded"})
    before = (await alice.get(f"/api/sessions/{session}")).json()
    ids_002 = {m["id"] for m in before["messages"] if m["run_id"] == run_002}
    assert ids_002 and any(r["id"] == run_001 for r in before["runs"])
    # 模拟权限变化：资料 002 受限
    await set_visibility(pair["apps"][0], "002", "restricted")
    after = (await alice.get(f"/api/sessions/{session}")).json()
    # 受限对象的运行与来源消息被遮蔽；允许对象的运行与消息保留
    assert all(r["id"] != run_002 for r in after["runs"]), "受限对象的运行不得返回"
    assert any(r["id"] == run_001 for r in after["runs"]), "允许对象的运行应保留"
    remaining = {m["id"] for m in after["messages"]}
    assert not (remaining & ids_002), "受限对象运行的来源消息不得返回"
    assert all(m["object_id"] != "002" for m in after["messages"])
    kept_001 = {m["id"] for m in before["messages"] if m["run_id"] == run_001}
    assert kept_001 <= remaining, "允许对象的消息应保留"
    # 受限对象上发起新 Chat：领域受理拒绝
    denied = await alice.post(f"/api/sessions/{session}/turns", json={
        "request_id": "hc-3", "scene_id": "review_lab.read_document", "prompt": "x",
        "page": {"page_id": "review_lab.list", "object": DOC2, "draft": {}},
        "delay_ms": 10, "hold_result": False})
    assert denied.status_code == 403
    # 恢复策略：会话历史重新可见
    await set_visibility(pair["apps"][0], "002", "normal")
    restored = (await alice.get(f"/api/sessions/{session}")).json()
    assert any(r["id"] == run_002 for r in restored["runs"])


async def test_chat_history_selection_respects_source_policy(pair):
    """后续同一会话请求另一个允许对象时，历史截点不选入受限对象的消息，
    但保留允许对象（含跨页）的历史。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice, SESSION)
    run_002 = await chat_turn(alice, session, "hc-h1", "review_lab.read_document",
                              "review_lab.list", DOC2)
    await wait_run(alice, run_002, {"succeeded"})
    run_001 = await chat_turn(alice, session, "hc-h2", "review_lab.suggest_note",
                              "review_lab.document", DOC, {"note": "允许对象候选"})
    await wait_run(alice, run_001, {"waiting_action"})
    before = (await alice.get(f"/api/sessions/{session}")).json()
    ids_002 = {m["id"] for m in before["messages"] if m["run_id"] == run_002}
    ids_001 = {m["id"] for m in before["messages"] if m["run_id"] == run_001}
    await set_visibility(pair["apps"][0], "002", "restricted")
    followup = await chat_turn(alice, session, "hc-h3", "review_lab.read_document",
                               "review_lab.list", DOC, prompt="后续请求")
    detail = (await alice.get(f"/api/runs/{followup}")).json()
    selected = set(detail["snapshot"]["history_ids"])
    assert not (selected & ids_002), "历史截点不得选入受限对象的消息"
    assert selected, "允许对象的历史不应被一律丢弃"
    assert selected <= ids_001 or not (selected - ids_001), \
        "选入的应都是允许来源的消息"
    await wait_run(alice, followup, {"succeeded"})


async def test_domain_query_respects_visibility(pair):
    """公共数据查询与领域策略一致：受限行不返回（含标题/备注），允许行可读。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    query = "/api/domain/query/review_lab.documents"
    before = (await alice.get(query)).json()
    assert {row["id"] for row in before["rows"]} == {"001", "002", "091", "092", "093", "094"}
    await set_visibility(pair["apps"][0], "002", "restricted")
    restricted = (await alice.get(query)).json()
    assert {row["id"] for row in restricted["rows"]} == {"001", "091", "092", "093", "094"}
    assert restricted["total"] == 5
    assert all("受限前" not in str(row) for row in restricted["rows"])
    # 同一查询的分页计数仍排除受限行；其他数据入口（reports）不受影响
    filtered = (await alice.get(query + "?limit=50")).json()
    assert filtered["total"] == 5
    reports = (await alice.get("/api/domain/query/review_lab.reports")).json()
    assert reports["total"] == 6
    await set_visibility(pair["apps"][0], "002", "normal")
    restored = (await alice.get(query)).json()
    assert {row["id"] for row in restored["rows"]} == {"001", "002", "091", "092", "093", "094"}
