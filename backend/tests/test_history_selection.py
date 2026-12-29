"""CF-WO-003 W02/W03：跨页历史来源、受理时截点、简化预算与截断说明。

验证方式是测试替身（spy 包装领域 `run` 入口）直接捕获**实际传给场景的
`ctx.history`** 的内容、顺序、来源与截点，以及受理时冻结的 `history_meta`；
不以消息 ID 或展示页面替代运行上下文验证，不连接真实模型。

简化预算语义（与契约文档一致）：先按会话/用户/领域历史规则确定允许内容，再按
消息数（HISTORY_MAX_MESSAGES）与内容字符数（HISTORY_MAX_CHARS）双上限，从最近
向前以完整"请求/回答"片段（run_id 分组）整段选取，遇第一个放不下的片段即停止。
这是明确记录的会话级简化规则，不是真实模型 token 容量，也不做 token 计算。
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from copy import deepcopy

from conftest import client_for, login, new_session, wait_run
from foundation.instance import HISTORY_MAX_CHARS, HISTORY_MAX_MESSAGES
from test_history_access import set_visibility
from test_page_direct import DOC, DOC2

REPORT = {"type": "review_lab.report", "id": "001", "version": "1"}


async def chat(client, session, request_id, scene="review_lab.read_document",
               prompt="读取资料", page_id="review_lab.list", object_ref=DOC,
               draft=None, delay_ms=10, hold=False):
    page = {"page_id": page_id, "object": object_ref, "draft": draft or {}}
    if draft and object_ref:
        page["draft_base_version"] = object_ref["version"]
    response = await client.post(f"/api/sessions/{session}/turns", json={
        "request_id": request_id, "scene_id": scene, "prompt": prompt,
        "page": page, "delay_ms": delay_ms, "hold_result": hold})
    assert response.status_code == 202, response.text
    return response.json()["id"]


@contextmanager
def capture_scene(app):
    """测试替身：包装领域 run 入口，原样记录场景实际收到的运行上下文。

    不改变产品代码路径——SceneContext 由公共层构造后原封传入；记录的是
    `ctx.history`（含来源）、`ctx.history_meta`、草稿与未保存标识的深拷贝。
    """
    domain = app.state.domain
    original = domain.run
    captured: dict = {}

    async def spy(scene_id, ctx):
        captured[ctx.run_id] = {
            "scene_id": scene_id,
            "history": deepcopy(ctx.history),
            "history_meta": deepcopy(ctx.history_meta),
            "draft": deepcopy(ctx.draft),
            "draft_is_unsaved": ctx.draft_is_unsaved,
            "page": ctx.page,
            "object_ref": deepcopy(ctx.object_ref),
            "prompt": ctx.prompt,
        }
        return await original(scene_id, ctx)

    domain.run = spy
    try:
        yield captured
    finally:
        del domain.run  # 移除实例属性，恢复类方法（不影响其他测试）


@contextmanager
def long_display_scene(app, length: int = 1500):
    """测试替身：只读场景返回超长 display，用于触发字符数预算（不接真实模型）。"""
    domain = app.state.domain
    original = domain.run

    async def long_run(scene_id, ctx):
        if scene_id == "review_lab.read_document":
            return ctx.value(display="长" * length, value={})
        return await original(scene_id, ctx)

    domain.run = long_run
    try:
        yield
    finally:
        del domain.run  # 移除实例属性，恢复类方法


# --------------------------------------------------------------- 来源与截点

async def test_scene_receives_actual_history_with_sources(pair):
    """多页/对象同会话：场景实际收到的 ctx.history 内容、顺序、来源与展示一致；
    用户与助手消息都可辨认页面/对象/所属运行；草稿标为未保存。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice, "跨页来源")
    # 历史：列表页只读（001）→ 分析页候选并确认（report 001）→ 详情页候选并拒绝（002）
    run_list = await chat(alice, session, "hs-src-1", prompt="列表页请求")
    await wait_run(alice, run_list, {"succeeded"})
    run_score = await chat(alice, session, "hs-src-2", scene="review_lab.suggest_score",
                           prompt="分析页请求", page_id="review_lab.analysis",
                           object_ref=REPORT, draft={"score": 88})
    score = await wait_run(alice, run_score, {"waiting_action"})
    await alice.post(f"/api/actions/{score['action']['id']}/decision",
                     json={"decision": "confirm"})
    run_note = await chat(alice, session, "hs-src-3", scene="review_lab.suggest_note",
                          prompt="详情页请求", page_id="review_lab.document",
                          object_ref=DOC2, draft={"note": "来源验证"})
    note = await wait_run(alice, run_note, {"waiting_action"})
    await alice.post(f"/api/actions/{note['action']['id']}/decision",
                     json={"decision": "reject"})
    view_before = (await alice.get(f"/api/sessions/{session}")).json()
    # 第四次请求（带草稿）：替身捕获实际传入场景的内容
    with capture_scene(pair["apps"][0]) as captured:
        run_last = await chat(alice, session, "hs-src-4",
                              scene="review_lab.suggest_note", prompt="最后一次请求",
                              page_id="review_lab.document", object_ref=DOC,
                              draft={"note": "最终草稿"})
        last = await wait_run(alice, run_last, {"waiting_action"})
    got = captured[run_last]
    # 草稿与未保存标识
    assert got["draft"] == {"note": "最终草稿"} and got["draft_is_unsaved"] is True
    assert got["page"] == "review_lab.document"
    assert got["object_ref"] == DOC
    # 历史 = 截点前本会话全部有权消息（此时无领域遮蔽、未超预算），按 seq 升序
    history = got["history"]
    assert [m["seq"] for m in history] == sorted(m["seq"] for m in history)
    assert [m["id"] for m in history] == [m["id"] for m in view_before["messages"]]
    assert [m["content"] for m in history] == [m["content"] for m in view_before["messages"]]
    # 截点：本次请求的用户消息 seq == history_cut，历史不包含它自身
    assert last["history_cut"] == max(m["seq"] for m in history) + 1
    assert all(m["seq"] < last["history_cut"] for m in history)
    # 每条消息都可辨认来源：页面、对象类型/ID（无对象时为 None）、所属运行
    by_run = {}
    for message in history:
        origin = message["origin"]
        assert origin["run_id"] == message["run_id"]
        assert origin["page_id"] == message["page_id"]
        if message["object_id"]:
            assert origin["object"] == {"type": message["object_type"],
                                        "id": message["object_id"]}
        else:
            assert origin["object"] is None
        by_run.setdefault(message["run_id"], []).append(message)
    # 三个历史运行都在，且用户/助手消息都能辨认来源页面
    assert {run_list, run_score, run_note} <= set(by_run)
    list_msgs = by_run[run_list]
    assert {m["role"] for m in list_msgs} == {"user", "assistant"}
    assert all(m["origin"]["page_label"] == "资料列表" for m in list_msgs)
    assert all(m["origin"]["page_id"] == "review_lab.list" for m in list_msgs)
    assert all(m["origin"]["object"] == {"type": DOC["type"], "id": "001"}
               for m in list_msgs)
    score_msgs = by_run[run_score]
    assert any(m["origin"]["page_label"] == "审阅分析" for m in score_msgs)
    # 确认提示消息归属原运行与原对象（片段完整）
    assert any("已确认保存" in m["content"] for m in score_msgs)
    note_msgs = by_run[run_note]
    assert any("已不采用" in m["content"] for m in note_msgs)
    assert all(m["origin"]["object"]["id"] == "002" for m in note_msgs)
    # 未保存候选在历史中标明未保存（草稿不是正式事实）
    pending_msg = [m for m in note_msgs if "待确认" in m["content"]][0]
    assert "未保存" in pending_msg["content"]
    # 预算说明随上下文下发且明确非 token 语义；本次未超限不误报
    meta = got["history_meta"]
    assert meta["budget"]["max_messages"] == HISTORY_MAX_MESSAGES
    assert meta["budget"]["max_chars"] == HISTORY_MAX_CHARS
    assert "不是真实模型 token" in meta["budget"]["note"]
    assert meta["truncated"] is False and meta["omitted_allowed"] == 0
    assert meta["selected_messages"] == len(history)


async def test_cut_frozen_against_late_and_interleaved(pair):
    """A、B 受理和完成交错：B 不包含 A 受理后才出现的回答；A 的在途片段只含
    截点前已存在的请求消息（不臆造回答）；迟到结果仍归 A 的原对象和会话；
    A 完成后 B 已冻结的历史选择不变。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice, "截点冻结")
    with capture_scene(pair["apps"][0]) as captured:
        # A：详情页候选，挂起（受理时已产生 A 的用户消息）
        run_a = await chat(alice, session, "hs-cut-a", scene="review_lab.suggest_note",
                           prompt="A 请求", page_id="review_lab.document",
                           object_ref=DOC, draft={"note": "A 草稿"}, hold=True)
        await asyncio.sleep(0.2)
        # B：列表页只读，在 A 完成之前受理
        run_b = await chat(alice, session, "hs-cut-b", prompt="B 请求")
        await wait_run(alice, run_b, {"succeeded"})
        b_history = captured[run_b]["history"]
        # B 的历史含 A 的既有请求消息，但不含 A 尚未产生的回答
        assert any(m["run_id"] == run_a and m["role"] == "user" for m in b_history)
        assert not any(m["run_id"] == run_a and m["role"] == "assistant"
                       for m in b_history), "不得为在途请求臆造回答"
        b_ids = [m["id"] for m in b_history]
        # 释放 A：迟到回答归属 A 的原页面/对象/会话
        await alice.post(f"/api/test/runs/{run_a}/release")
        done_a = await wait_run(alice, run_a, {"waiting_action"})
        assert done_a["conversation_id"] == session
        assert done_a["page_id"] == "review_lab.document"
        assert done_a["snapshot"]["object"] == DOC
        view = (await alice.get(f"/api/sessions/{session}")).json()
        a_assistant = [m for m in view["messages"]
                       if m["run_id"] == run_a and m["role"] == "assistant"][0]
        assert a_assistant["page_id"] == "review_lab.document"
        assert a_assistant["object_id"] == "001" and a_assistant["seq"] > done_a["history_cut"]
        # B 已冻结的历史选择不因 A 迟到完成而改变
        b_detail = (await alice.get(f"/api/runs/{run_b}")).json()
        assert b_detail["snapshot"]["history_ids"] == b_ids
        # A 受理时冻结的截点早于 B 的用户消息
        assert done_a["history_cut"] < min(
            m["seq"] for m in view["messages"] if m["run_id"] == run_b)


# --------------------------------------------------------------- 简化预算与截断

async def test_allowance_first_keeps_older_permitted_crosspage(pair):
    """近期多条历史被领域规则遮蔽时，较早的有权跨页历史仍在简化预算内可选入
    （先过滤后预算；旧的"先截 20 条再过滤"会得到空历史）。权限恢复后可再选入。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice, "先过滤后预算")
    # 早期：有权跨页历史——列表页 2 次只读（对象 001，4 条消息）+ 分析页
    # 候选并确认（报告 001，用户/候选/确认提示 3 条），共 7 条、跨 2 个页面
    early_run_ids = []
    for index in range(2):
        run_id = await chat(alice, session, f"hs-early-list-{index}",
                            prompt=f"早期列表请求 {index}")
        await wait_run(alice, run_id, {"succeeded"})
        early_run_ids.append(run_id)
    run_score = await chat(alice, session, "hs-early-score",
                           scene="review_lab.suggest_score", prompt="早期分析请求",
                           page_id="review_lab.analysis", object_ref=REPORT,
                           draft={"score": 66})
    score = await wait_run(alice, run_score, {"waiting_action"})
    await alice.post(f"/api/actions/{score['action']['id']}/decision",
                     json={"decision": "confirm"})
    early_run_ids.append(run_score)
    # 近期：对象 002 的 11 次运行（22 条消息，超过消息预算）
    recent_run_ids = []
    for index in range(11):
        run_id = await chat(alice, session, f"hs-recent-{index}", prompt=f"近期请求 {index}",
                            object_ref=DOC2)
        await wait_run(alice, run_id, {"succeeded"})
        recent_run_ids.append(run_id)
    view = (await alice.get(f"/api/sessions/{session}")).json()
    early_messages = [m for m in view["messages"] if m["run_id"] in early_run_ids]
    recent_messages = [m for m in view["messages"] if m["run_id"] in recent_run_ids]
    assert len(early_messages) == 7 and len(recent_messages) == 22
    # 遮蔽近期来源（002 受限）
    await set_visibility(pair["apps"][0], "002", "restricted")
    with capture_scene(pair["apps"][0]) as captured:
        probe = await chat(alice, session, "hs-after-restrict", prompt="遮蔽后请求")
        await wait_run(alice, probe, {"succeeded"})
    history = captured[probe]["history"]
    meta = captured[probe]["history_meta"]
    # 较早的有权跨页历史全部选入（7 条 ≤ 预算），被遮蔽的 22 条不占预算
    assert [m["id"] for m in history] == [m["id"] for m in early_messages]
    assert {m["origin"]["page_id"] for m in history} == {"review_lab.list",
                                                         "review_lab.analysis"}
    assert meta["denied_by_domain"] == 22
    assert meta["truncated"] is False and meta["omitted_allowed"] == 0
    assert meta["selected_messages"] == 7
    # 权限恢复：近期历史重新可选；此时超过消息预算 → 最近 20 条 + 明确截断说明
    await set_visibility(pair["apps"][0], "002", "normal")
    with capture_scene(pair["apps"][0]) as captured2:
        probe2 = await chat(alice, session, "hs-after-restore", prompt="恢复后请求")
        await wait_run(alice, probe2, {"succeeded"})
    history2 = captured2[probe2]["history"]
    meta2 = captured2[probe2]["history_meta"]
    assert meta2["denied_by_domain"] == 0
    assert meta2["selected_messages"] == HISTORY_MAX_MESSAGES
    # 截点前共 31 条有权消息（早期 7 + 近期 22 + 遮蔽后探针 2）；选入最近 20 条
    # （探针片段 + 002 的后 9 次运行），截断其余 11 条
    assert meta2["truncated"] is True and meta2["omitted_allowed"] == 11
    # 选入的是最近的有权消息（升序）：最近 10 个完整片段
    all_messages = (await alice.get(f"/api/sessions/{session}")).json()["messages"]
    before_probe2 = [m for m in all_messages if m["run_id"] != probe2]
    tail = before_probe2[-HISTORY_MAX_MESSAGES:]
    assert {m["run_id"] for m in history2} == set(recent_run_ids[-9:]) | {probe}
    assert [m["id"] for m in history2] == [m["id"] for m in tail]
    assert [m["seq"] for m in history2] == sorted(m["seq"] for m in history2)


async def test_message_budget_truncation_notice_and_no_false_alarm(pair):
    """消息数预算：超过 20 条时按完整片段截断并记录明确说明；未超限不误提示。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice, "消息预算")
    # 12 次只读运行 = 24 条消息（12 个完整片段）
    run_ids = []
    for index in range(12):
        run_id = await chat(alice, session, f"hs-fill-{index}", prompt=f"填充请求 {index}")
        await wait_run(alice, run_id, {"succeeded"})
        run_ids.append(run_id)
        detail = (await alice.get(f"/api/runs/{run_id}")).json()
        meta = detail["snapshot"]["history_meta"]
        if index < 10:
            assert meta["truncated"] is False, f"第 {index} 次未超限不得误报截断"
    # 第 13 次：选入最近 10 个完整片段（20 条），截断 2 个较早片段（4 条）
    probe = await chat(alice, session, "hs-over-budget", prompt="超预算请求")
    await wait_run(alice, probe, {"succeeded"})
    detail = (await alice.get(f"/api/runs/{probe}")).json()
    meta = detail["snapshot"]["history_meta"]
    assert meta["truncated"] is True
    assert meta["selected_messages"] == HISTORY_MAX_MESSAGES == 20
    assert meta["omitted_allowed"] == 4 and meta["denied_by_domain"] == 0
    assert meta["selected_chars"] <= HISTORY_MAX_CHARS
    selected = detail["snapshot"]["history_ids"]
    assert len(selected) == 20
    # 选入的是最近的片段（run_ids 后 10 个），片段完整不拆散
    view = (await alice.get(f"/api/sessions/{session}")).json()
    by_id = {m["id"]: m for m in view["messages"]}
    assert {by_id[i]["run_id"] for i in selected} == set(run_ids[-10:])
    for run_id in run_ids[-10:]:
        fragment = [m for m in view["messages"] if m["run_id"] == run_id]
        assert all(m["id"] in selected for m in fragment), "完整片段必须整段选入"
    # 会话读取（UI 数据源）同样能看到该说明，用于截断提示展示
    runs = {run["id"]: run for run in view["runs"]}
    assert runs[probe]["snapshot"]["history_meta"]["truncated"] is True
    # 最早两次运行的消息确实被截断（不在选入集合中）
    early = [m["id"] for m in view["messages"] if m["run_id"] in run_ids[:2]]
    assert not (set(early) & set(selected))


async def test_char_budget_stops_before_message_budget(pair):
    """字符数预算：消息条数未达上限但内容字符超限时同样截断（双上限取先者）。"""
    alice = pair["clients"][0]
    await login(alice, "alice")
    session = await new_session(alice, "字符预算")
    # 每片段 ≈ 1500+ 字符：6 次运行后总字符超过 8000，而消息数只有 12 < 20
    with long_display_scene(pair["apps"][0], length=1500):
        for index in range(6):
            run_id = await chat(alice, session, f"hs-char-{index}", prompt=f"字符 {index}")
            await wait_run(alice, run_id, {"succeeded"})
        probe = await chat(alice, session, "hs-char-probe", prompt="字符预算探针")
        await wait_run(alice, probe, {"succeeded"})
    detail = (await alice.get(f"/api/runs/{probe}")).json()
    meta = detail["snapshot"]["history_meta"]
    assert meta["truncated"] is True
    assert meta["selected_messages"] < HISTORY_MAX_MESSAGES, "字符上限先于消息上限生效"
    assert meta["selected_chars"] <= HISTORY_MAX_CHARS
    assert meta["omitted_allowed"] >= 2
    # 选入的是最近片段且按 seq 升序
    view = (await alice.get(f"/api/sessions/{session}")).json()
    by_id = {m["id"]: m for m in view["messages"]}
    seqs = [by_id[i]["seq"] for i in detail["snapshot"]["history_ids"]]
    assert seqs == sorted(seqs)
    assert sum(len(by_id[i]["content"]) for i in detail["snapshot"]["history_ids"]) \
        == meta["selected_chars"]


# --------------------------------------------------------------- 隔离

async def test_history_never_mixes_users_or_instances(pair):
    """其他用户、实例和其他会话的内容不得进入本次历史选择。"""
    alice, pricing = pair["clients"][0], pair["clients"][1]
    await login(alice, "alice")
    await login(pricing, "alice")
    alice_session = await new_session(alice, "alice 会话")
    run_id = await chat(alice, alice_session, "hs-iso-a", prompt="alice 的请求")
    await wait_run(alice, run_id, {"succeeded"})
    # bob 自己的会话：历史只有自己（首请求为空），alice 的消息不进入
    async with await client_for(pair["apps"][0], base="http://127.0.0.1:15201") as bob:
        await login(bob, "bob")
        bob_session = await new_session(bob, "bob 会话")
        with capture_scene(pair["apps"][0]) as captured:
            first = await chat(bob, bob_session, "hs-iso-b1", prompt="bob 第一次")
            await wait_run(bob, first, {"succeeded"})
            second = await chat(bob, bob_session, "hs-iso-b2", prompt="bob 第二次")
            await wait_run(bob, second, {"succeeded"})
        assert captured[first]["history"] == []
        bob_history = captured[second]["history"]
        assert len(bob_history) == 2, "bob 第二次请求只带自己会话的首个片段"
        assert bob_history[0]["role"] == "user" and bob_history[0]["content"] == "bob 第一次"
        assert bob_history[1]["role"] == "assistant"
        assert all("alice 的请求" != m["content"] for m in bob_history), \
            "其他用户的消息不得进入历史"
        # bob 不能读取 alice 的会话
        assert (await bob.get(f"/api/sessions/{alice_session}")).status_code == 404
    # 另一实例：alice 在 pricing 的会话与 review 的会话彼此独立（独立数据库）
    pricing_session = await new_session(pricing, "pricing 会话")
    assert (await pricing.get(f"/api/sessions/{alice_session}")).status_code == 404
    with capture_scene(pair["apps"][1]) as captured_pricing:
        pricing_run = await chat(pricing, pricing_session, "hs-iso-p",
                                 scene="pricing_lab.check_quote",
                                 prompt="pricing 请求", page_id="pricing_lab.quote",
                                 object_ref={"type": "pricing_lab.quote", "id": "Q101",
                                             "version": "1"})
        await wait_run(pricing, pricing_run, {"succeeded"})
    assert captured_pricing[pricing_run]["history"] == []
    # alice 在 review 的历史不受 pricing 活动影响
    with capture_scene(pair["apps"][0]) as captured_review:
        next_run = await chat(alice, alice_session, "hs-iso-a2", prompt="alice 第二次")
        await wait_run(alice, next_run, {"succeeded"})
    contents = [m["content"] for m in captured_review[next_run]["history"]]
    assert "alice 的请求" in contents
    assert not any("pricing" in content for content in contents)
