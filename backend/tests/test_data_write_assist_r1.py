"""CF-WO-007 R1-01：单行写辅助不能多行生效并伪报成功。

- 装配期：`key_column` 必须是数据库可证明唯一的列（单列主键/单列唯一约束/索引/
  列级 unique）；非唯一误声明（如把普通 owner_id 当标识）拒绝装配。
- 执行期（纵深防御，即使误声明绕过装配）：可写 CTE 核验实际影响行数——多于
  1 行明确拒绝（不取第一条 RETURNING 当数量核验），调用方事务整体回滚，
  不留下部分业务写入；直接保存与 ControlledTx／确认同一事务边界。
- 合法唯一标识的正常更新/删除、缺失目标、版本过期、行权限不匹配保持原语义。
"""

from __future__ import annotations

import psycopg
import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table

from conftest import INSTANCES, ROOT, sync_dsn
from foundation.actions import ControlledTx
from foundation.contracts import (ContractError, DomainError, load_domain,
                                  read_manifest, validate_write_scopes)
from foundation.data import (WriteScope, delete_row, insert_row,
                             unique_key_column, update_row)

RULE_COLUMNS = ["id", "owner_id", "channel", "ceiling", "revision"]


def _scope(**overrides):
    options = dict(key="pricing_lab.discount_rules", table="pricing_lab_discount_rules",
                   columns=RULE_COLUMNS, key_column="id", version_column="revision",
                   insertable=["id", "owner_id", "channel", "ceiling", "revision"],
                   updatable=["ceiling"], deletable=True)
    options.update(overrides)
    return WriteScope(**options)


def table_rows(db_name: str) -> list[dict]:
    with psycopg.connect(sync_dsn(db_name), autocommit=True) as conn:
        rows = conn.execute(
            "SELECT id, owner_id, channel, ceiling, revision "
            "FROM pricing_lab_discount_rules ORDER BY id").fetchall()
    return [{"id": r[0], "owner_id": r[1], "channel": r[2], "ceiling": r[3],
             "revision": r[4]} for r in rows]


async def _seed_two_same_owner(db) -> None:
    scope = _scope()
    for index in (1, 2):
        await insert_row(db, scope, {"id": f"R{index}", "owner_id": "owner-shared",
                                     "channel": f"渠道{index}", "ceiling": 10 + index,
                                     "revision": 1})


# --------------------------------------------------------------- 装配期拒绝

def test_unique_key_column_verifier():
    metadata = MetaData()
    table = Table("t", metadata,
                  Column("id", String(32), primary_key=True),
                  Column("owner", String(36)),
                  Column("channel", String(40)))
    assert unique_key_column(table, "id") is True
    assert unique_key_column(table, "owner") is False
    # 单列唯一约束（含列级 unique）通过；复合约束不保证单值唯一
    from sqlalchemy import UniqueConstraint
    uniq = Table("u", MetaData(),
                 Column("id", String(32), primary_key=True),
                 Column("channel", String(40), unique=True))
    assert unique_key_column(uniq, "channel") is True
    composite = Table("c", MetaData(),
                      Column("a", String(32)),
                      Column("b", String(32)),
                      UniqueConstraint("a", "b"))
    assert unique_key_column(composite, "a") is False
    idx_meta = MetaData()
    idx_table = Table("i", idx_meta, Column("id", String(32), primary_key=True),
                      Column("code", String(40)))
    from sqlalchemy import Index
    Index("i_code_unique", idx_table.c.code, unique=True)
    assert unique_key_column(idx_table, "code") is True


class _FakeDomain:
    id = "pricing_lab"

    def __init__(self, scope: WriteScope):
        self.write_scopes = {scope.key: scope}
        self.metadata = MetaData()
        Table(scope.table, self.metadata,
              Column("id", String(32), primary_key=True),
              Column("owner_id", String(36)),
              Column("channel", String(40), unique=True),
              Column("ceiling", Integer),
              Column("revision", Integer))


def test_assembly_rejects_nonunique_key_declaration():
    """领域误把非唯一字段（owner_id）声明为单行标识：装配期明确拒绝
    （与 load_domain 同一检查函数，不另复刻逻辑）。"""
    from pathlib import Path
    manifest = read_manifest(Path(ROOT / "backend/domains/pricing_lab"))
    bad = _scope(key_column="owner_id")
    domain = _FakeDomain(bad)
    with pytest.raises(ContractError, match="数据库可证明唯一"):
        validate_write_scopes(domain, manifest)
    # 唯一声明（含合法唯一约束列 channel）通过同一检查
    for ok_key in ("id", "channel"):
        ok_domain = _FakeDomain(_scope(key_column=ok_key))
        validate_write_scopes(ok_domain, manifest)


async def test_real_packages_load_with_unique_keys(pair):
    """既有两个合成领域的声明均通过装配（id 为主键）。"""
    from foundation.contracts import load_domain
    for _cfg, root in INSTANCES:
        manifest, domain = load_domain(root)
        for scope in (getattr(domain, "write_scopes", None) or {}).values():
            assert unique_key_column(domain.metadata.tables[scope.table],
                                     scope.key_column)


# --------------------------------------------------------------- 执行期纵深防御

async def test_execution_rejects_multirow_update_and_delete(pair):
    """误声明的非唯一标识在执行期被可写 CTE 数量核验明确拒绝：
    更新/删除均无错误持久化（调用方事务整体回滚），不以第一条 RETURNING 当数量。"""
    db_name = pair["names"][1]
    sessions = pair["apps"][1].state.sessions
    misdeclared = _scope(key_column="owner_id")   # 绕过装配的误声明（执行期兜底）
    async with sessions() as db, db.begin():
        await _seed_two_same_owner(db)
    before = table_rows(db_name)
    assert len(before) == 2
    # 更新：实际影响 2 行 → 明确拒绝且整体回滚
    with pytest.raises(DomainError) as err:
        async with sessions() as db, db.begin():
            await update_row(db, misdeclared, "owner-shared", {"ceiling": 99})
    assert err.value.status == 500 and "单行标识前提不成立" in err.value.detail
    assert table_rows(db_name) == before, "多行误更新未留下任何业务写入"
    # 删除：实际影响 2 行 → 明确拒绝且整体回滚
    with pytest.raises(DomainError) as err:
        async with sessions() as db, db.begin():
            await delete_row(db, misdeclared, "owner-shared")
    assert err.value.status == 500 and "单行标识前提不成立" in err.value.detail
    assert table_rows(db_name) == before, "多行误删除未留下任何业务写入"


async def test_execution_rejects_multirow_inside_controlled_tx(pair):
    """同一防御在公共确认事务的受控事务句柄（ControlledTx）内同样生效。"""
    db_name = pair["names"][1]
    sessions = pair["apps"][1].state.sessions
    misdeclared = _scope(key_column="owner_id")
    async with sessions() as db, db.begin():
        await _seed_two_same_owner(db)
    before = table_rows(db_name)
    with pytest.raises(DomainError) as err:
        async with sessions() as db, db.begin():
            await update_row(ControlledTx(db), misdeclared, "owner-shared",
                             {"ceiling": 99}, expect_version=None)
    assert err.value.status == 500 and "单行标识前提不成立" in err.value.detail
    with pytest.raises(DomainError) as err:
        async with sessions() as db, db.begin():
            await delete_row(ControlledTx(db), misdeclared, "owner-shared")
    assert err.value.status == 500 and "单行标识前提不成立" in err.value.detail
    assert table_rows(db_name) == before, "受控事务路径同样不留部分业务写入"


async def test_single_row_paths_unchanged(pair):
    """合法唯一标识：正常更新/删除、缺失目标 409、版本过期 409、行权限 409。"""
    db_name = pair["names"][1]
    sessions = pair["apps"][1].state.sessions
    scope = _scope()
    async with sessions() as db, db.begin():
        await insert_row(db, scope, {"id": "R100", "owner_id": "owner-a",
                                     "channel": "正常渠道", "ceiling": 10,
                                     "revision": 1})
    async with sessions() as db, db.begin():
        saved = await update_row(db, scope, "R100", {"ceiling": 20}, expect_version=1)
        assert saved["ceiling"] == 20 and saved["revision"] == 2
    async with sessions() as db:
        with pytest.raises(DomainError) as err:
            await update_row(db, scope, "不存在", {"ceiling": 1})
        assert err.value.status == 409
        with pytest.raises(DomainError) as err:
            await update_row(db, scope, "R100", {"ceiling": 1}, expect_version=1)
        assert err.value.status == 409
        with pytest.raises(DomainError) as err:
            await delete_row(db, scope, "R100", expect_version=2,
                             row_where="owner_id = :who",
                             row_where_params={"who": "other"})
        assert err.value.status == 409
    rows = table_rows(db_name)
    assert rows[0]["ceiling"] == 20 and rows[0]["revision"] == 2
    async with sessions() as db, db.begin():
        assert await delete_row(db, scope, "R100", expect_version=2) == 1
    assert table_rows(db_name) == []


# --------------------------------------------------------------- 普通页面直存事务边界

async def test_direct_save_still_works_and_readback(pair, pricing):
    """正常增删改经普通直存与业务读取回读：行为与 R0 一致（数据库权威核对）。"""
    db_name = pair["names"][1]
    created = await pricing.post("/api/domain/operations/pricing_lab.create_rule",
                                 json={"channel": "R1回归渠道", "ceiling": 20})
    assert created.status_code == 200, created.text
    rule = created.json()
    saved = await pricing.post("/api/domain/operations/pricing_lab.adjust_ceiling",
                               json={"id": rule["id"], "version": "1", "ceiling": 25})
    assert saved.status_code == 200 and saved.json()["version"] == "2"
    rows = table_rows(db_name)
    assert rows[0]["channel"] == "R1回归渠道" and rows[0]["ceiling"] == 25
    removed = await pricing.post("/api/domain/operations/pricing_lab.delete_rule",
                                 json={"id": rule["id"], "version": "2"})
    assert removed.status_code == 200
    assert table_rows(db_name) == []
