"""CF-WO-007 R2-01：准确判断唯一性并如实说明回滚。

- 条件唯一索引（PostgreSQL 部分索引）只保证满足条件的行唯一：真实 PG 中
  条件之外的两条记录可有相同值；该列不得被装配判断当作全表唯一。
- 全表单列主键、单列唯一约束、无条件单列唯一索引与列级 unique 继续可用。
- 执行期多行异常的提示如实描述事务责任：辅助不回滚调用方事务，错误必须
  传播到事务边界由外层回滚或调用方显式回滚；普通直存与受控确认的**正常
  错误传播**路径不留业务效果；确认入口的实际映射（validation_failed / HTTP
  409 语义）与文档一致。
"""

from __future__ import annotations

import psycopg
import pytest
from sqlalchemy import Column, Index, Integer, MetaData, String, Table, text

from conftest import sync_dsn
from foundation.actions import (ActionRecord, ActionValidationFailed,
                                ControlledTx)
from foundation.contracts import ContractError, DomainError, read_manifest, validate_write_scopes
from foundation.data import WriteScope, delete_row, unique_key_column, update_row
from conftest import ROOT
from pathlib import Path

PROBE = "cf_probe_r2_codes"


def _probe_scope(**overrides):
    options = dict(key="pricing_lab.probe_codes", table=PROBE,
                   columns=["id", "code", "active", "ceiling"], key_column="code",
                   version_column=None,
                   insertable=["id", "code", "active", "ceiling"],
                   updatable=["ceiling"], deletable=True)
    options.update(overrides)
    return WriteScope(**options)


def _create_probe_table(db_name: str) -> None:
    with psycopg.connect(sync_dsn(db_name), autocommit=True) as conn:
        conn.execute(f"DROP TABLE IF EXISTS {PROBE}")
        conn.execute(f"""CREATE TABLE {PROBE} (
            id varchar(32) PRIMARY KEY, code varchar(40), active varchar(8),
            ceiling integer)""")
        conn.execute(f"CREATE UNIQUE INDEX {PROBE}_code_partial "
                     f"ON {PROBE} (code) WHERE active = 'yes'")


def _probe_rows(db_name: str) -> list[tuple]:
    with psycopg.connect(sync_dsn(db_name), autocommit=True) as conn:
        return conn.execute(
            f"SELECT id, code, active, ceiling FROM {PROBE} ORDER BY id").fetchall()


def _meta_with_partial() -> MetaData:
    metadata = MetaData()
    table = Table(PROBE, metadata,
                  Column("id", String(32), primary_key=True),
                  Column("code", String(40)),
                  Column("active", String(8)),
                  Column("ceiling", Integer))
    Index("probe_code_partial", table.c.code, unique=True,
          postgresql_where=table.c.active == "yes")
    return metadata


# --------------------------------------------------------------- 唯一性判断

def test_partial_unique_index_is_not_full_uniqueness():
    """条件唯一索引不被当作全表唯一；全表唯一证明继续有效。"""
    metadata = _meta_with_partial()
    assert unique_key_column(metadata.tables[PROBE], "code") is False
    assert unique_key_column(metadata.tables[PROBE], "id") is True
    # 无条件单列唯一索引、单列唯一约束、列级 unique：均为全表唯一证明
    full = MetaData()
    t2 = Table("t2", full, Column("id", String(32), primary_key=True),
               Column("code", String(40)))
    Index("t2_code_full", t2.c.code, unique=True)
    assert unique_key_column(t2, "code") is True
    from sqlalchemy import UniqueConstraint
    t3 = Table("t3", MetaData(), Column("id", String(32), primary_key=True),
               Column("code", String(40)), UniqueConstraint("code"))
    assert unique_key_column(t3, "code") is True
    t4 = Table("t4", MetaData(), Column("id", String(32), primary_key=True),
               Column("code", String(40), unique=True))
    assert unique_key_column(t4, "code") is True
    # 装配期：条件唯一列声明被拒绝；同一检查函数（不另复刻逻辑）
    manifest = read_manifest(Path(ROOT / "backend/domains/pricing_lab"))

    class FakeDomain:
        id = "pricing_lab"

    fake = FakeDomain()
    fake.metadata = metadata
    fake.write_scopes = {"pricing_lab.probe_codes": _probe_scope()}
    with pytest.raises(ContractError, match="数据库可证明唯一"):
        validate_write_scopes(fake, manifest)


async def test_partial_index_allows_duplicates_in_real_db(pair):
    """真实 PG：部分唯一索引允许条件之外的两条记录同值（全表唯一不成立）。"""
    db_name = pair["names"][1]
    _create_probe_table(db_name)
    scope = _probe_scope()
    sessions = pair["apps"][1].state.sessions
    async with sessions() as db, db.begin():
        await db.execute(
            text(
                f"INSERT INTO {PROBE} (id, code, active, ceiling) VALUES "
                "('P1', 'X', 'no', 10), ('P2', 'X', 'no', 20)"))
    rows = _probe_rows(db_name)
    assert [row[1] for row in rows] == ["X", "X"], \
        "条件唯一索引不阻止条件之外的重复值（不是全表唯一证明）"


# --------------------------------------------------------------- 多行异常与事务提示

async def test_multirow_message_truth_and_normal_rollback(pair):
    """多行异常：提示如实说明调用方回滚责任（不声称已回滚）；正常错误传播下
    事务整体回滚、不留业务效果。"""
    db_name = pair["names"][1]
    _create_probe_table(db_name)
    sessions = pair["apps"][1].state.sessions
    async with sessions() as db, db.begin():
        await db.execute(text(
            f"INSERT INTO {PROBE} (id, code, active, ceiling) VALUES "
            "('P1', 'X', 'no', 10), ('P2', 'X', 'no', 20)"))
    before = _probe_rows(db_name)
    scope = _probe_scope()  # 误声明绕过装配的执行期兜底
    with pytest.raises(DomainError) as err:
        async with sessions() as db, db.begin():   # 与普通直存相同的外层 begin
            await update_row(db, scope, "X", {"ceiling": 99})
    detail = err.value.detail
    assert err.value.status == 500
    assert "已整体回滚" not in detail, "回滚发生前不得声称已回滚"
    assert "不回滚调用方事务" in detail and "传播到事务边界" in detail
    assert _probe_rows(db_name) == before, "正常传播（直存外层 begin 回滚）无业务效果"
    # ControlledTx 路径同一语义
    with pytest.raises(DomainError) as err:
        async with sessions() as db, db.begin():
            await delete_row(ControlledTx(db), scope, "X")
    assert err.value.status == 500 and "不回滚调用方事务" in err.value.detail
    assert _probe_rows(db_name) == before


async def test_helper_does_not_rollback_caller_transaction(pair):
    """如实核对：辅助自身不回滚调用方事务——捕获异常后继续提交的调用方
    会留下部分写入（这是领域事务责任，提示中如实说明，而非辅助的默认保护）。"""
    db_name = pair["names"][1]
    _create_probe_table(db_name)
    sessions = pair["apps"][1].state.sessions
    async with sessions() as db, db.begin():
        await db.execute(text(
            f"INSERT INTO {PROBE} (id, code, active, ceiling) VALUES "
            "('P1', 'X', 'no', 10), ('P2', 'X', 'no', 20)"))
    scope = _probe_scope()
    async with sessions() as db, db.begin():
        try:
            await update_row(db, scope, "X", {"ceiling": 99})
        except DomainError as exc:
            # 反例调用方：捕获错误并继续提交——多行写入真实持久化，
            # 证明提示如实（辅助未声称替调用方回滚）
            assert "已整体回滚" not in exc.detail
        # 继续提交（领域责任的边界演示）
    rows = _probe_rows(db_name)
    assert all(row[3] == 99 for row in rows), \
        "捕获并提交的多行写入会持久化——辅助不回滚调用方事务（如实说明）"


async def test_confirmation_flow_maps_multirow_and_rolls_back(pair):
    """受控确认的正常错误传播：多行异常映射为动作校验失败（动作
    validation_failed），业务写入随确认事务回滚，无业务效果。"""
    db_name = pair["names"][1]
    _create_probe_table(db_name)
    app = pair["apps"][1]
    sessions = app.state.sessions
    gate = app.state.gate
    async with sessions() as db, db.begin():
        await db.execute(text(
            f"INSERT INTO {PROBE} (id, code, active, ceiling) VALUES "
            "('P1', 'X', 'no', 10), ('P2', 'X', 'no', 20)"))
    before = _probe_rows(db_name)
    scope = _probe_scope()
    actor = "actor-probe"
    action_id = "action-probe-r2"
    async with sessions() as db, db.begin():
        db.add(ActionRecord(
            id=action_id, instance_id=app.state.instance.id, owner_id=actor,
            run_id="run-probe", operation="pricing_lab.probe_op",
            target={"type": "pricing_lab.probe", "id": "X", "version": "1"},
            package_id="pricing_lab", package_version="0.1.0",
            contract="foundation/1.0-draft",
            payload={"ceiling": 99}, display="探针动作", status="pending"))

    async def handler(session, request):
        # 与生产 domain_handler（instance.py）相同的错误映射：
        # DomainError(409)→ActionStale；其余 DomainError→ActionValidationFailed
        try:
            return await update_row(session, scope, "X", {"ceiling": 99})
        except DomainError as exc:
            if exc.status == 409:
                from foundation.actions import ActionStale
                raise ActionStale(exc.detail) from exc
            raise ActionValidationFailed(exc.detail) from exc

    with pytest.raises(ActionValidationFailed) as err:
        await gate.decide(action_id, "confirm", actor, domain_handler=handler)
    assert "单行标识前提不成立" in str(err.value)
    with psycopg.connect(sync_dsn(db_name), autocommit=True) as conn:
        row = conn.execute(
            "SELECT status FROM foundation_actions WHERE id=%s", (action_id,)).fetchone()
    assert row[0] == "validation_failed", "多行异常映射为动作校验失败"
    assert _probe_rows(db_name) == before, "确认事务回滚：多行误写无业务效果"


# --------------------------------------------------------------- 合法路径保持

async def test_full_unique_and_pk_still_single_row(pair):
    """全表唯一约束列与主键继续正常装配并单行写入。"""
    db_name = pair["names"][1]
    sessions = pair["apps"][1].state.sessions
    scope = _probe_scope(key_column="id")
    _create_probe_table(db_name)
    async with sessions() as db, db.begin():
        await db.execute(text(f"INSERT INTO {PROBE} (id, code, active, ceiling) "
                              "VALUES ('P1', 'X', 'yes', 10)"))
    async with sessions() as db, db.begin():
        saved = await update_row(db, scope, "P1", {"ceiling": 30})
        assert saved["ceiling"] == 30
    rows = _probe_rows(db_name)
    assert rows == [("P1", "X", "yes", 30)]
    async with sessions() as db, db.begin():
        assert await delete_row(db, scope, "P1") == 1
    assert _probe_rows(db_name) == []
