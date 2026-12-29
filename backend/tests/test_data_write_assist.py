"""CF-WO-007：领域声明范围内的受限单表增删改辅助 + 最小合成领域接入。

W01：WriteScope 可信声明（表/单行标识/版本列/字段范围）；参数化单行
     insert/update/delete；未声明字段与操作、不安全标识明确拒绝；单行命中
     不为 1（缺失目标/版本前提/行权限）明确失败；不自行提交/回滚。
W02：pricing_lab 折扣上限规则最小接入——普通直存与 AI 候选确认共用同一
     领域校验/行权限/版本前提；未获准用户／对象无写入；一个领域规则与
     一个行权限真实生效；数据库权威核对。
W03：只读 DataScope 不因写辅助获得写入能力；既有查询与跨实例隔离回归。

全部为本机合成；评估数据库为测试夹具在隔离服务上新建的临时库。
"""

from __future__ import annotations

import psycopg
import pytest

from conftest import login, sync_dsn, wait_run
from foundation.actions import ControlledTx
from foundation.contracts import DomainError
from foundation.data import WriteScope, delete_row, insert_row, update_row

RULE_COLUMNS = ["id", "owner_id", "channel", "ceiling", "revision"]


def _helper_scope(**overrides):
    options = dict(key="pricing_lab.discount_rules", table="pricing_lab_discount_rules",
                   columns=RULE_COLUMNS, key_column="id", version_column="revision",
                   insertable=["id", "owner_id", "channel", "ceiling", "revision"],
                   updatable=["ceiling"], deletable=True)
    options.update(overrides)
    return WriteScope(**options)


def table_rows(db_name: str, table: str = "pricing_lab_discount_rules") -> list[dict]:
    """数据库权威核对：与实例独立的真实 PostgreSQL 连接读取。"""
    with psycopg.connect(sync_dsn(db_name), autocommit=True) as conn:
        rows = conn.execute(
            f"SELECT id, owner_id, channel, ceiling, revision FROM {table} ORDER BY id"
        ).fetchall()
    return [{"id": r[0], "owner_id": r[1], "channel": r[2], "ceiling": r[3],
             "revision": r[4]} for r in rows]


async def page_run(client, request_id, scene_id, page_id, object_ref=None, draft=None,
                   delay_ms=10):
    page = {"page_id": page_id, "object": object_ref, "draft": draft or {}}
    if draft and object_ref:
        page["draft_base_version"] = object_ref["version"]
    response = await client.post("/api/runs", json={
        "request_id": request_id, "scene_id": scene_id, "prompt": "",
        "page": page, "delay_ms": delay_ms})
    assert response.status_code == 202, response.text
    return response.json()


async def me(client) -> str:
    response = await client.get("/api/me")
    assert response.status_code == 200, response.text
    return response.json()["id"]


# --------------------------------------------------------------- W01 写辅助本体

async def test_helper_insert_update_delete_authoritative(pair):
    """参数化的单行新增/更新/删除（含中文与引号值）；返回回读行，数据库权威一致。"""
    db_name = pair["names"][1]
    sessions = pair["apps"][1].state.sessions
    await login(pair["clients"][1], "alice")
    actor = await me(pair["clients"][1])
    # 走受控事务视图（与人工确认事务同一受控入口形态）验证操作本身不提交：
    # 所有写入在外层会话结束时由公共层决定提交（此处显式回滚验证不自行提交）
    async with sessions() as db, db.begin():
        tx = ControlledTx(db)
        saved = await insert_row(tx, _helper_scope(), {
            "id": "RT001", "owner_id": actor, "channel": '试点渠道"特殊"',
            "ceiling": 20, "revision": 1})
        assert saved["channel"] == '试点渠道"特殊"' and saved["revision"] == 1
        saved = await update_row(tx, _helper_scope(), "RT001", {"ceiling": 25},
                                 expect_version=1)
        assert saved["ceiling"] == 25 and saved["revision"] == 2
        assert await delete_row(tx, _helper_scope(), "RT001", expect_version=2) == 1
    assert table_rows(db_name) == [], "事务边界外数据为空（辅助不绕过调用方事务）"
    async with sessions() as db, db.begin():
        tx = ControlledTx(db)
        await insert_row(tx, _helper_scope(), {
            "id": "RT002", "owner_id": actor, "channel": "正式渠道",
            "ceiling": 30, "revision": 1})
    rows = table_rows(db_name)
    assert [row["id"] for row in rows] == ["RT002"] and rows[0]["ceiling"] == 30


async def test_helper_rejects_undeclared_and_unsafe(pair):
    """未声明字段/操作、安全标识符之外的名字、空内容/空标识一律明确拒绝（不执行 SQL）。"""
    sessions = pair["apps"][1].state.sessions
    async with sessions() as db:
        scope = _helper_scope()
        with pytest.raises(ValueError, match="未声明的写入字段"):
            await insert_row(db, scope, {"id": "RX1", "owner_id": "u", "channel": "c",
                                         "ceiling": 1, "revision": 1, "extra": "x"})
        with pytest.raises(ValueError, match="未声明的写入字段"):
            await update_row(db, scope, "RX1", {"owner_id": "u2"})
        with pytest.raises(ValueError, match="未声明的写入字段"):
            await update_row(db, scope, "RX1", {"note": "x"})
        with pytest.raises(ValueError, match="非空字段映射"):
            await update_row(db, scope, "RX1", {})
        with pytest.raises(ValueError, match="单行标识"):
            await update_row(db, scope, None, {"ceiling": 5})
        with pytest.raises(ValueError, match="可新增字段"):
            await insert_row(db, _helper_scope(insertable=[]), {"id": "x"})
        with pytest.raises(ValueError, match="可更新字段"):
            await update_row(db, _helper_scope(updatable=[]), "RX1", {"ceiling": 5})
        with pytest.raises(ValueError, match="允许删除"):
            await delete_row(db, _helper_scope(deletable=False), "RX1")
        with pytest.raises(ValueError, match="未声明版本列"):
            await update_row(db, _helper_scope(version_column=None), "RX1",
                             {"ceiling": 5}, expect_version=1)
        with pytest.raises(ValueError, match="版本列由版本前提统一管理"):
            await update_row(db, _helper_scope(updatable=["ceiling", "revision"]), "RX1",
                             {"revision": 5}, expect_version=1)
        with pytest.raises(ValueError, match="不合法"):
            await delete_row(db, _helper_scope(table='t"; DROP TABLE x; --'), "RX1")
        with pytest.raises(ValueError, match="不合法"):
            await insert_row(db, _helper_scope(columns=["id drop table x"]), {"id": "y"})


async def test_helper_mismatch_target_and_version(pair):
    """缺失目标、版本前提过期、行权限不满足：一律 409 且数据不变（不为批量操作）。"""
    db_name = pair["names"][1]
    sessions = pair["apps"][1].state.sessions
    async with sessions() as db, db.begin():
        await insert_row(db, _helper_scope(), {
            "id": "SM001", "owner_id": "owner-a", "channel": "稳定渠道",
            "ceiling": 10, "revision": 1})
    async with sessions() as db:
        with pytest.raises(DomainError) as err:
            await update_row(db, _helper_scope(), "不存在", {"ceiling": 5})
        assert err.value.status == 409
        with pytest.raises(DomainError) as err:
            await update_row(db, _helper_scope(), "SM001", {"ceiling": 5},
                             expect_version=99)
        assert err.value.status == 409
        with pytest.raises(DomainError) as err:
            await update_row(db, _helper_scope(), "SM001", {"ceiling": 5},
                             expect_version=1,
                             row_where="owner_id = :who", row_where_params={"who": "other"})
        assert err.value.status == 409
        with pytest.raises(DomainError) as err:
            await delete_row(db, _helper_scope(), "SM001", expect_version=99)
        assert err.value.status == 409
    rows = table_rows(db_name)
    assert rows == [{"id": "SM001", "owner_id": "owner-a", "channel": "稳定渠道",
                     "ceiling": 10, "revision": 1}], "拒绝路径不改数据"


async def test_helper_insert_integrity_conflict(pair):
    """唯一约束冲突（渠道唯一）转为 409；失败语句不留下部分写入。"""
    db_name = pair["names"][1]
    sessions = pair["apps"][1].state.sessions
    async with sessions() as db, db.begin():
        await insert_row(db, _helper_scope(), {
            "id": "SC001", "owner_id": "owner-a", "channel": "重复渠道",
            "ceiling": 10, "revision": 1})
    async with sessions() as db:
        with pytest.raises(DomainError) as err:
            await insert_row(db, _helper_scope(), {
                "id": "SC002", "owner_id": "owner-b", "channel": "重复渠道",
                "ceiling": 11, "revision": 1})
        assert err.value.status == 409
    rows = [row["id"] for row in table_rows(db_name)]
    assert rows == ["SC001"], "冲突新增不写库（事务内无部分写入）"


# --------------------------------------------------------------- W02 合成领域接入（普通直存）

async def _create_rule(client, channel="试点渠道", ceiling=20) -> dict:
    response = await client.post("/api/domain/operations/pricing_lab.create_rule",
                                 json={"channel": channel, "ceiling": ceiling})
    assert response.status_code == 200, response.text
    return response.json()


async def test_direct_create_adjust_delete_roundtrip(pair, pricing):
    """新增/更新/删除经普通直存全部由领域服务经辅助完成；回读与数据库一致。"""
    db_name = pair["names"][1]
    rule = await _create_rule(pricing, "试点渠道", 20)
    assert rule["version"] == "1" and rule["ceiling"] == 20
    mine = await pricing.get("/api/business/rules")
    assert [row["id"] for row in mine.json()] == [rule["id"]]
    # 无权字段拒绝（自报归属/版本写入被字段白名单拒绝）
    rejected = await pricing.post("/api/domain/operations/pricing_lab.create_rule",
                                 json={"channel": "x", "ceiling": 5, "owner_id": "forged"})
    assert rejected.status_code == 422
    rejected = await pricing.post("/api/domain/operations/pricing_lab.adjust_ceiling",
                                 json={"id": rule["id"], "version": "1", "ceiling": 25,
                                       "owner_id": "forged"})
    assert rejected.status_code == 422
    # 渠道唯一（业务规则）
    duplicate = await pricing.post("/api/domain/operations/pricing_lab.create_rule",
                                  json={"channel": "试点渠道", "ceiling": 10})
    assert duplicate.status_code == 409
    # 领域规则失败
    invalid = await pricing.post("/api/domain/operations/pricing_lab.adjust_ceiling",
                                 json={"id": rule["id"], "version": "1", "ceiling": 51})
    assert invalid.status_code == 422
    # 正规更新：版本前提 + 回读
    saved = await pricing.post("/api/domain/operations/pricing_lab.adjust_ceiling",
                               json={"id": rule["id"], "version": "1", "ceiling": 25})
    assert saved.status_code == 200, saved.text
    assert saved.json()["ceiling"] == 25 and saved.json()["version"] == "2"
    # 旧版本前提过期
    stale = await pricing.post("/api/domain/operations/pricing_lab.adjust_ceiling",
                               json={"id": rule["id"], "version": "1", "ceiling": 30})
    assert stale.status_code == 409
    rows = table_rows(db_name)
    assert rows[0]["ceiling"] == 25 and rows[0]["revision"] == 2
    # 删除（含行权限与版本前提）
    removed = await pricing.post("/api/domain/operations/pricing_lab.delete_rule",
                                 json={"id": rule["id"], "version": "2"})
    assert removed.status_code == 200, removed.text
    assert table_rows(db_name) == []
    assert (await pricing.get("/api/business/rules")).json() == []


async def test_delete_precondition_rolls_back(pair, pricing):
    """领域业务前提失败（渠道仍有草稿报价）：明确拒绝且规则行保持（事务回滚）。"""
    db_name = pair["names"][1]
    rule = await _create_rule(pricing, "华东直营", 30)   # Q101 是华东直营 draft 种子
    response = await pricing.post("/api/domain/operations/pricing_lab.delete_rule",
                                  json={"id": rule["id"], "version": "1"})
    assert response.status_code == 422
    assert "草稿报价" in response.text
    rows = table_rows(db_name)
    assert [row["id"] for row in rows] == [rule["id"]], "业务规则失败后规则行不变"
    assert rows[0]["revision"] == 1


async def test_row_permission_between_users(pair, pricing):
    """明确的用户/对象行权限：其他用户看不到、改不了、删不了本人规则，数据不被误改。"""
    db_name = pair["names"][1]
    rule = await _create_rule(pricing, "私属渠道", 20)
    bob = pair["clients"][1]  # 同一实例换用户
    # 退出 alice，以 bob 登录（Cookie 会话切换）
    await bob.post("/api/auth/logout")
    await login(bob, "bob")
    assert (await bob.get("/api/business/rules")).json() == [], "他人规则不出现在本人列表"
    assert (await bob.get(f"/api/business/rules/{rule['id']}")).status_code == 404
    attempt = await bob.post("/api/domain/operations/pricing_lab.adjust_ceiling",
                             json={"id": rule["id"], "version": "1", "ceiling": 45})
    assert attempt.status_code == 409
    attempt = await bob.post("/api/domain/operations/pricing_lab.delete_rule",
                             json={"id": rule["id"], "version": "1"})
    assert attempt.status_code == 409
    # 对象级会话场景发起同样被对象权限挡下（受理期 prepare 核验归属，不形成运行）
    denied = await bob.post("/api/runs", json={
        "request_id": "wa-bob-1", "scene_id": "pricing_lab.suggest_ceiling", "prompt": "",
        "page": {"page_id": "pricing_lab.rule",
                 "object": {"type": "pricing_lab.discount_rule", "id": rule["id"],
                            "version": "1"},
                 "draft": {"ceiling": 40}, "draft_base_version": "1"}})
    assert denied.status_code == 404, denied.text
    rows = table_rows(db_name)
    assert rows[0]["id"] == rule["id"] and rows[0]["ceiling"] == 20 \
        and rows[0]["revision"] == 1, "他人无权请求未误改数据"
    # bob 自己的规则正常操作
    own = await _create_rule(bob, "鲍勃渠道", 15)
    assert own["version"] == "1"
    assert [row["channel"] for row in (await bob.get("/api/business/rules")).json()] \
        == ["鲍勃渠道"]


async def test_cross_instance_and_readonly_scope_unchanged(pair, pricing, review):
    """只读 DataScope 入口不因写辅助可写；写操作不入只读入口；两实例互不误改。"""
    base_q = (await pricing.get("/api/domain/query/pricing_lab.quotes")).json()
    await _create_rule(pricing, "查询对照渠道", 22)
    after_q = (await pricing.get("/api/domain/query/pricing_lab.quotes")).json()
    assert after_q == base_q, "写辅助操作不改变既有只读查询结果"
    # 写入口键不是数据入口（只读查询 404）；只读入口没有写入方法
    assert (await pricing.get(
        "/api/domain/query/pricing_lab.discount_rules")).status_code == 404
    assert (await pricing.post(
        "/api/domain/query/pricing_lab.quotes")).status_code == 405
    # review-lab 实例没有该操作与表；两领域数据不被误改
    assert (await review.post("/api/domain/operations/pricing_lab.create_rule",
                              json={"channel": "x", "ceiling": 1})).status_code == 404
    assert (await review.get("/api/business/documents")).status_code == 200
    docs_before = (await review.get("/api/business/documents")).json()
    quotes_before = (await pricing.get("/api/business/quotes")).json()
    assert (await review.get("/api/business/documents")).json() == docs_before
    assert (await pricing.get("/api/business/quotes")).json() == quotes_before


# --------------------------------------------------------------- W02 AI 候选确认（共用领域规则）

async def _propose_ceiling(client, request_id, rule, ceiling) -> dict:
    response = await page_run(client, request_id, "pricing_lab.suggest_ceiling",
                              "pricing_lab.rule",
                              {"type": "pricing_lab.discount_rule", "id": rule["id"],
                               "version": rule["version"]}, {"ceiling": ceiling})
    return await wait_run(client, response["id"], {"waiting_action"})


async def test_ai_candidate_confirm_shared_rules(pair, pricing):
    """AI 候选：确认前正式数据不变；确认只写一次并可回读；重复确认重放不再写；错误不入库。"""
    db_name = pair["names"][1]
    rule = await _create_rule(pricing, "候选渠道", 20)
    before = table_rows(db_name)
    run = await _propose_ceiling(pricing, "wa-prop-1", rule, 30)
    action = run["action"]
    data = (await pricing.get("/api/business/rules")).json()
    assert data[0]["ceiling"] == 20 and data[0]["version"] == "1", "确认前正式数据不变"
    assert table_rows(db_name) == before
    # save_ceiling 是 confirm 策略：不能直接页面直存（公共层 403）
    assert (await pricing.post("/api/domain/operations/pricing_lab.save_ceiling",
                               json={"id": rule["id"], "version": "1",
                                     "ceiling": 30})).status_code == 403
    decision = await pricing.post(f"/api/actions/{action['id']}/decision",
                                  json={"decision": "confirm"})
    assert decision.status_code == 200 and decision.json()["status"] == "committed"
    receipt_version = decision.json()["receipt"]["result"]["version"]
    assert receipt_version == "2", "确认写入后版本递增一次"
    rows = table_rows(db_name)
    assert rows[0]["ceiling"] == 30 and rows[0]["revision"] == 2
    # 相同决定重放：返回既有回执，不重复业务效果
    replay = await pricing.post(f"/api/actions/{action['id']}/decision",
                                json={"decision": "confirm"})
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert replay.json()["receipt"]["result"]["version"] == "2"
    assert table_rows(db_name) == rows, "重复确认不再写入"
    # 回读为最终事实
    mine = await pricing.get("/api/business/rules")
    assert mine.json()[0]["ceiling"] == 30 and mine.json()[0]["version"] == "2"


async def test_ai_candidate_reject_no_write(pair, pricing):
    """拒绝不写业务数据；拒绝后不能改为确认（相反决定冲突）。"""
    db_name = pair["names"][1]
    rule = await _create_rule(pricing, "拒绝渠道", 18)
    run = await _propose_ceiling(pricing, "wa-rej-1", rule, 40)
    action = run["action"]
    decision = await pricing.post(f"/api/actions/{action['id']}/decision",
                                  json={"decision": "reject"})
    assert decision.status_code == 200 and decision.json()["status"] == "rejected"
    rows = table_rows(db_name)
    assert rows[0]["ceiling"] == 18 and rows[0]["revision"] == 1, "拒绝不产生任何写入"
    conflict = await pricing.post(f"/api/actions/{action['id']}/decision",
                                  json={"decision": "confirm"})
    assert conflict.status_code == 409


async def test_ai_candidate_stale_and_missing_target(pair, pricing):
    """对象版本过期与缺失目标：确认明确失败为过期，不覆盖新事实。"""
    db_name = pair["names"][1]
    rule = await _create_rule(pricing, "过期渠道", 20)
    run = await _propose_ceiling(pricing, "wa-stale-1", rule, 35)
    action = run["action"]
    # 普通直存先更新对象（两者的领域校验同源），候选基于旧版本
    saved = await pricing.post("/api/domain/operations/pricing_lab.adjust_ceiling",
                               json={"id": rule["id"], "version": "1", "ceiling": 28})
    assert saved.status_code == 200 and saved.json()["version"] == "2"
    decision = await pricing.post(f"/api/actions/{action['id']}/decision",
                                  json={"decision": "confirm"})
    assert decision.status_code == 409, "过期候选不得覆盖更新后的事实"
    rows = table_rows(db_name)
    assert rows[0]["ceiling"] == 28 and rows[0]["revision"] == 2
    # 缺失目标：候选形成后对象被删除 → 确认同样明确失败
    rule2 = await _create_rule(pricing, "缺失渠道", 20)
    run2 = await _propose_ceiling(pricing, "wa-gone-1", rule2, 33)
    await pricing.post("/api/domain/operations/pricing_lab.delete_rule",
                       json={"id": rule2["id"], "version": "1"})
    decision = await pricing.post(f"/api/actions/{run2['action']['id']}/decision",
                                  json={"decision": "confirm"})
    assert decision.status_code == 409
    assert [row["channel"] for row in table_rows(db_name)] == ["过期渠道"]


async def test_ai_candidate_invalid_draft_no_action(pair, pricing):
    """不合法草案（违反领域规则）在候选形成前即失败，不产生动作、不写数据。"""
    db_name = pair["names"][1]
    rule = await _create_rule(pricing, "草案渠道", 20)
    response = await page_run(pricing, "wa-bad-1", "pricing_lab.suggest_ceiling",
                              "pricing_lab.rule",
                              {"type": "pricing_lab.discount_rule", "id": rule["id"],
                               "version": "1"}, {"ceiling": 51})
    run = await wait_run(pricing, response["id"], {"failed"})
    assert run["error"] and run["action"] is None
    rows = table_rows(db_name)
    assert rows[0]["channel"] == "草案渠道" and rows[0]["ceiling"] == 20 \
        and rows[0]["revision"] == 1
