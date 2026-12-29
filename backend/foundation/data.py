"""公共持久层：身份/实例绑定/会话/消息/运行 及受控数据辅助。

一个领域实例绑定一个 PostgreSQL 逻辑数据库；公共表使用 `foundation_` 前缀。
领域包提供自己的业务表与迁移；公共核心检查领域表不占用公共命名空间。

数据辅助（REQ-024 部分）：底座按领域声明的 `DataScope` 提供常见查询、筛选、
分页；不能绕开领域声明访问任意业务表。只读入口不含任何写入能力
（`scoped_query` 只构造 SELECT）。

受限写辅助（CF-WO-007，REQ-018 部分）：领域经可信声明 `WriteScope` 绑定一张
自己的业务表、单行标识、可选版本列与允许写入的字段集，`insert_row` /
`update_row` / `delete_row` 在此范围内做参数化的单行新增／更新／删除：

- 数据值全部参数化；表名／列名经标识符校验（同 DataScope），不接受任意 SQL 或
  事务控制；辅助不自行 commit/rollback，复用调用方传入的事务（普通页面直存的
  普通会话或公共人工确认事务内的 `ControlledTx`），失败交由调用方处理。
- 更新／删除必须给定单行标识（`key_column`）的值；装配期要求该列在领域
  metadata 中是**数据库可证明唯一**的（单列主键或单列唯一约束/索引）。执行
  用可写 CTE 核验实际影响行数：为 0 明确失败（`DomainError`，status=409），
  大于 1 同样明确拒绝（status=500，声明/接入缺陷）——缺失条件不被静默解释为
  批量操作，误声明的非唯一标识不会把多行误写伪报为单行成功（R1-01）。
- 领域可按声明叠加自己的版本前提（`expect_version` 自动带上版本递增）与
  参数化的行约束（`row_where` + `row_where_params`）。
- 辅助不做业务判断：字段取值、用户／对象行权限、专业规则与何时调用由领域代码
  负责（最小接入示例见领域包源码与 product/docs/contract.md）。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi_users import schemas
from fastapi_users.db import SQLAlchemyBaseUserTableUUID
from fastapi_users_db_sqlalchemy.access_token import SQLAlchemyBaseAccessTokenTableUUID
from fastapi_users_db_sqlalchemy.generics import GUID
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import (Boolean, Column, DateTime, ForeignKey, Integer, JSON, String,
                        Text, UniqueConstraint, delete as sa_delete, func, insert,
                        select, table as sa_table, text as sa_text,
                        update as sa_update)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .contracts import DomainError

SAFE_IDENT = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


class Base(DeclarativeBase):
    pass


class InstanceBinding(Base):
    """实例与领域包/数据库的绑定。库首次使用时由本实例登记；配置把实例指向已绑定另一实例的库时拒绝启动。"""

    __tablename__ = "foundation_instance_binding"
    singleton: Mapped[int] = mapped_column(Integer, primary_key=True)
    instance_id: Mapped[str] = mapped_column(String(40), nullable=False)
    package_id: Mapped[str] = mapped_column(String(40), nullable=False)
    package_version: Mapped[str] = mapped_column(String(20), nullable=False)
    contract: Mapped[str] = mapped_column(String(40), nullable=False)


class Account(SQLAlchemyBaseUserTableUUID, Base):
    __tablename__ = "foundation_users"
    username: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)


class LoginToken(SQLAlchemyBaseAccessTokenTableUUID, Base):
    __tablename__ = "foundation_access_tokens"
    user_id: Mapped[UUID] = mapped_column(
        GUID, ForeignKey("foundation_users.id", ondelete="cascade"), nullable=False)


class Conversation(Base):
    __tablename__ = "foundation_conversations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("foundation_users.id"), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    next_seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class Run(Base):
    """一次场景运行。发起时复制并持久化页面/对象/草稿快照与会话历史截点；
    之后页面、对象或会话变化不改变原运行。`(owner_id, request_id)` 唯一防重。
    `conversation_id` 为空表示页面直接运行（无会话历史、不产生 Chat 消息）。"""

    __tablename__ = "foundation_runs"
    __table_args__ = (UniqueConstraint("owner_id", "request_id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("foundation_users.id"), index=True, nullable=False)
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("foundation_conversations.id"), index=True, nullable=True)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    page_id: Mapped[str] = mapped_column(String(80), nullable=False)
    scene_id: Mapped[str] = mapped_column(String(80), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    request_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    # 受理时间序（页面找回按原页面/对象排序最近直接运行结果；p0002 迁移补列）
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                 server_default=func.now())
    snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)   # {page_id, object|None, draft, history_ids}
    facts: Mapped[dict] = mapped_column(JSON, nullable=False)     # 受理时领域核验的对象事实
    history_cut: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # 会话历史截点（消息 seq）
    steps: Mapped[list] = mapped_column(JSON, nullable=False, default=list)  # 场景调用的步骤记录
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    # accepted|running|waiting_action|continuation_ready|continuation_running|succeeded|
    # failed|rejected|stale|interrupted|continuation_failed|continuation_interrupted|
    # continuation_unavailable|waiting_external|needs_review（CF-WO-005 外部调用）
    action_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # CF-WO-004 W02：显式注册的确认后继续边界（领域处理器标识 + 冻结的领域包版本
    # + 可序列化输入），与候选在同一事务保存；无后续步骤的旧场景为 NULL。
    continuation: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class Message(Base):
    __tablename__ = "foundation_messages"
    __table_args__ = (UniqueConstraint("conversation_id", "seq"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("foundation_conversations.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("foundation_runs.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    page_id: Mapped[str] = mapped_column(String(80), nullable=False)
    object_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    object_id: Mapped[str | None] = mapped_column(String(80), nullable=True)


class UserCreate(schemas.BaseUserCreate):
    username: str


# ---------------------------------------------------------------- 请求模型

class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SessionCreate(Strict):
    title: str = Field(default="新会话", min_length=1, max_length=80)


class SessionRename(Strict):
    """会话改名（CF-WO-003 W01）：只接受新名称；身份与归属由服务端确定。
    端点内对去除首尾空白后为空的名称明确拒绝（422），超长由 max_length 拒绝。"""

    title: str = Field(min_length=1, max_length=80)


class ObjectRef(Strict):
    type: str = Field(min_length=1, max_length=80)
    id: str = Field(min_length=1, max_length=80)
    version: str = Field(min_length=1, max_length=40)


class PageSnapshot(Strict):
    page_id: str = Field(min_length=1, max_length=80)
    object: ObjectRef | None = None
    draft: dict[str, Any] = Field(default_factory=dict)
    # 草稿的真实基础版本（R3-04/R4-05）：页面在有用户草稿时如实上报。
    # 涉及正式写入的候选场景要求非空且与 object.version 一致；缺失/null
    # 明确拒绝（不能默认视为当前版本），不一致的旧草稿同样拒绝，须经用户
    # 核对后重新提交；只读/试算场景不强制。
    draft_base_version: str | None = Field(default=None, max_length=20)


class RunReferences(Strict):
    """CF-WO-006 W03：显式引用入口——同会话、受理截点前且当前有权的消息 ID。
    服务端逐项校验；无权/不存在的引用明确拒绝（422），不悄悄指向别的内容。"""

    message_ids: list[str] = Field(default_factory=list, max_length=8)


class RunCreate(Strict):
    request_id: str = Field(min_length=1, max_length=64)
    scene_id: str = Field(min_length=1, max_length=80)
    prompt: str = Field(min_length=1, max_length=500)
    page: PageSnapshot
    delay_ms: int = Field(default=120, ge=0, le=4000)   # 合成处理时长（本机验证用可控延迟）
    hold_result: bool = False                           # 测试屏障：挂起结果直至释放（验证用）
    references: RunReferences | None = None             # CF-WO-006：显式引用（路由请求）


class Decision(Strict):
    decision: Literal["confirm", "reject"]
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def reject_reason_only(self):
        if self.decision != "reject" and "reason" in self.model_fields_set:
            raise ValueError("原因仅可用于不采用候选")
        return self


class Amendment(Strict):
    parameters: dict[str, Any]


class PageRunCreate(Strict):
    """页面直接运行（无会话）：同一请求标识 + 相同输入找回同一运行；
    同标识不同输入或不同入口（Chat/页面）冲突。prompt 可选（按钮类发起）。"""

    request_id: str = Field(min_length=1, max_length=64)
    scene_id: str = Field(min_length=1, max_length=80)
    prompt: str = Field(default="", max_length=500)
    page: PageSnapshot
    delay_ms: int = Field(default=120, ge=0, le=4000)
    hold_result: bool = False


# ---------------------------------------------------------------- 数据辅助

class DataScope(Strict):
    """领域声明的一个只读数据入口：一张业务表上允许查询的列、筛选列与默认排序。

    `where`（可选）：领域自己声明的行级约束 SQL 片段（可信代码，如
    `visibility = 'normal'`），使公共数据查询与领域访问规则一致；
    不接受请求输入，浏览器不能绕过。"""

    key: str                                  # 领域命名空间下的入口标识
    table: str
    columns: list[str] = Field(min_length=1)
    searchable: list[str] = Field(default_factory=list)
    order_by: list[str] = Field(default_factory=list)
    where: str | None = None


class QuerySpec(Strict):
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0, le=100000)
    filters: dict[str, str] = Field(default_factory=dict)    # 精确匹配（声明列）
    contains: dict[str, str] = Field(default_factory=dict)   # 子串筛选（searchable 列）
    order_desc: list[str] = Field(default_factory=list)


def _ident(name: str, kind: str) -> str:
    if not SAFE_IDENT.fullmatch(name):
        raise ValueError(f"{kind}不合法: {name}")
    return name


def build_scope_statement(scope: DataScope, spec: QuerySpec):
    """在领域声明的表与列范围内构造 SELECT；不接受任意表名、列名或 SQL。"""

    _ident(scope.table, "表名")
    for column in scope.columns:
        _ident(column, "列名")
    rel = sa_table(scope.table, *[Column(c, String) for c in scope.columns])
    columns = {c.key: c for c in rel.columns}
    stmt = select(*[columns[c] for c in scope.columns])
    if scope.where:
        # R2-01：领域声明的行级约束（可信代码，如 visibility 策略）先行收窄
        from sqlalchemy import text as _text
        stmt = stmt.where(_text(scope.where))
    for column, value in spec.filters.items():
        if column not in scope.columns:
            raise ValueError(f"未声明的筛选列: {column}")
        stmt = stmt.where(columns[column] == value)
    for column, value in spec.contains.items():
        if column not in scope.searchable:
            raise ValueError(f"未声明的模糊筛选列: {column}")
        stmt = stmt.where(columns[column].ilike(f"%{value}%"))
    ordered = [c for c in scope.order_by if c in columns] + [c for c in spec.order_desc if c in columns]
    for column in spec.order_desc:
        if column not in scope.columns:
            raise ValueError(f"未声明的排序列: {column}")
    for column in ordered:
        stmt = stmt.order_by(columns[column].desc() if column in spec.order_desc else columns[column].asc())
    return stmt


async def scoped_query(db: AsyncSession, scope: DataScope, spec: QuerySpec) -> dict:
    total = (await db.execute(select(func.count()).select_from(build_scope_statement(scope, spec).subquery()))).scalar_one()
    rows = (await db.execute(build_scope_statement(scope, spec).limit(spec.limit).offset(spec.offset))).mappings().all()
    return {"rows": [dict(row) for row in rows], "total": int(total),
            "limit": spec.limit, "offset": spec.offset}


# ---------------------------------------------------------------- 受限写辅助（CF-WO-007）

class WriteScope(Strict):
    """领域可信声明的一张业务表上的受限单行写入入口。

    - `key_column`：单行标识列——必须是该表**数据库可证明唯一**的列（单列主键
      或单列唯一约束/索引），装配期拒绝不满足此约束的声明（R1-01）；更新／删除
      必须给定该列的具体值，实际影响行不为 1 即失败——缺失的对象范围不会被静默
      解释为批量操作，非唯一标识误声明不会把多行误写伪报为单行成功。
    - `version_column`（可选）：领域版本列。`update_row(expect_version=…)` 在同一
      语句内做版本条件更新并递增版本，过期前提不落库（HTTP/确认层 409→stale）。
    - `insertable` / `updatable` / `deletable`：允许写入的字段与操作集；未声明
      的字段或操作在辅助层明确拒绝（ValueError，领域代码的防误用边界）。
    - `where`（可选）：领域声明的行级约束 SQL 片段（可信代码，同 DataScope），
      更新／删除无条件叠加；不接受请求输入。
    """

    key: str                                  # 领域命名空间下的写入口标识
    table: str
    columns: list[str] = Field(min_length=1)  # 该入口认识的全部列（回读白名单）
    key_column: str = Field(default="id")     # 单行标识列
    version_column: str | None = None
    insertable: list[str] = Field(default_factory=list)
    updatable: list[str] = Field(default_factory=list)
    deletable: bool = False
    where: str | None = None


def unique_key_column(table, column: str) -> bool:
    """该列是否**全表**可证明唯一（R1-01/R2-01 装配检查）：单列主键、单列唯一
    约束、**无条件**单列唯一索引或列级 unique=True 之一。

    复合主键/复合唯一约束不能保证单值唯一；条件唯一索引（PostgreSQL 部分
    索引等带 `where` 的索引）只保证满足条件的行唯一——条件之外的行可以有
    相同值，**不能**当作全表单行标识唯一的证明（R2-01）。
    """
    primary = list(table.primary_key.columns)
    if len(primary) == 1 and primary[0].name == column:
        return True
    from sqlalchemy import UniqueConstraint
    for constraint in table.constraints:
        if isinstance(constraint, UniqueConstraint) \
                and len(constraint.columns) == 1 \
                and constraint.columns[0].name == column:
            return True
    for index in table.indexes:
        if not (index.unique and len(index.columns) == 1
                and index.columns[0].name == column):
            continue
        # 条件唯一索引（任何方言的 where 谓词）不是全表唯一证明
        partial = any(
            options.get("where") is not None
            for options in (index.dialect_options.get(dialect)
                            for dialect in index.dialect_options.keys())
            if options is not None and hasattr(options, "get"))
        if not partial:
            return True
    found = table.c.get(column)
    return bool(found is not None and found.unique)


def _scope_relation(scope: WriteScope):
    """构造受限写入的 SQLAlchemy 表对象；表名/列名走与 DataScope 相同的标识符校验。"""
    _ident(scope.table, "表名")
    for column in scope.columns:
        _ident(column, "列名")
    referenced = [scope.key_column, *(value for value in [scope.version_column] if value),
                  *scope.insertable, *scope.updatable]
    unknown = [name for name in referenced if name not in scope.columns]
    if unknown:
        raise ValueError(f"写入口 {scope.key} 引用了未声明的列: {sorted(set(unknown))}")
    return sa_table(scope.table, *[Column(c) for c in scope.columns])


def _row_conditions(rel, scope: WriteScope, key_value: Any, expect_version: Any,
                    row_where: str | None) -> tuple[list, dict]:
    """单行匹配条件：标识列等值 + 可选版本前提 + 声明/领域行约束（参数化）。"""
    conditions = [rel.c[scope.key_column] == key_value]
    assignments: dict = {}
    if expect_version is not None:
        if scope.version_column is None:
            raise ValueError(f"写入口 {scope.key} 未声明版本列，不能使用版本前提")
        vcolumn = scope.version_column
        conditions.append(rel.c[vcolumn] == expect_version)
        assignments[vcolumn] = rel.c[vcolumn] + 1   # 同一次写入内前提有效并递增版本
    if scope.where:
        conditions.append(sa_text(scope.where))      # 领域声明行约束（可信代码）
    if row_where:
        conditions.append(sa_text(row_where))        # 领域调用时行约束（参数化值）
    return conditions, assignments


def _raise_mismatch() -> None:
    # 命中行不为 1：目标不存在、版本前提过期或行权限不满足——业务数据不变；
    # 409 在确认流中为 stale（候选基于旧版本），在普通直存中为冲突提示
    raise DomainError("目标不存在或不满足领域声明的写入条件（含版本前提/行权限）", 409)


def _raise_multirow(count: int) -> None:
    # R1-01/R2-01：单行前提被破坏（标识声明不唯一或对象范围不满足单行）——明确
    # 拒绝并抛出。辅助自身不回滚调用方事务：异常必须传播到事务边界由外层回滚
    # （普通直存的外层 begin、公共确认事务的宿主），或由调用方显式回滚；在回滚
    # 实际发生前不能说已经回滚。500 表示声明/接入缺陷，非业务校验失败或目标过期
    # （普通直存映射 HTTP 500；确认入口按 DomainError 映射为动作校验失败，
    # 响应 HTTP 409，动作标记 validation_failed——业务写入随确认事务回滚）。
    raise DomainError(
        f"单行标识前提不成立：一次写入实际影响 {count} 行（声明或对象范围有误），"
        "写入已拒绝；本辅助不回滚调用方事务，错误必须传播到事务边界由外层回滚"
        "或由调用方显式回滚，否则可能留下部分写入", 500)


def _write_and_verify_single(statement):
    """把 DML 包装成“影响行数 + 回读行”的可写 CTE 查询（R1-01）。

    返回可执行 SELECT：`_cf_write_n` 列为实际影响行数（数据库权威，不依赖
    驱动 rowcount 或“取第一条 RETURNING”）；调用方据此核验单行前提。
    """
    affected = statement.cte("affected")
    return (select(*affected.c,
                   select(func.count()).select_from(affected)
                   .scalar_subquery().label("_cf_write_n"))
            .select_from(affected))


def _single_row_of(rows: list) -> dict:
    """核验影响行数恰好为 1 并返回回读行；0 行按目标缺失/前提不满足拒绝。"""
    if not rows:
        _raise_mismatch()
    count = rows[0]["_cf_write_n"]
    if count != 1:
        _raise_multirow(count)
    row = dict(rows[0])
    row.pop("_cf_write_n", None)
    return row


async def insert_row(db, scope: WriteScope, row: dict[str, Any]) -> dict:
    """在领域声明字段范围内新增一行并返回回读结果；不提交/回滚事务。

    `db` 是领域调用方的事务句柄（普通 `AsyncSession` 或公共确认事务的
    `ControlledTx`）；`row` 只接受 `insertable` 内的字段且必须包含标识列。
    违反数据库唯一约束等完整性失败转为 `DomainError`（409）。
    """
    if not scope.insertable:
        raise ValueError(f"写入口 {scope.key} 未声明任何可新增字段")
    if not isinstance(row, dict) or not row:
        raise ValueError("新增内容必须是非空字段映射")
    unknown = set(row) - set(scope.insertable)
    if unknown:
        raise ValueError(f"未声明的写入字段: {sorted(unknown)}")
    if scope.key_column not in row or row.get(scope.key_column) in (None, ""):
        raise ValueError("新增内容缺少单行标识")
    rel = _scope_relation(scope)
    statement = insert(rel).values({column: row[column] for column in row}).returning(*rel.columns)
    try:
        result = await db.execute(statement)
    except IntegrityError as exc:
        raise DomainError("新增违反数据库完整性约束（标识或唯一约束冲突）", 409) from exc
    saved = result.mappings().first()
    assert saved is not None  # RETURNING 成功必有行
    return dict(saved)


async def update_row(db, scope: WriteScope, key_value: Any, values: dict[str, Any],
                     *, expect_version: Any | None = None,
                     row_where: str | None = None,
                     row_where_params: dict[str, Any] | None = None) -> dict:
    """在领域声明字段范围内更新单行并返回回读结果；命中不为 1 即失败。

    `row_where` 是领域调用时声明的行约束 SQL 片段（可信代码，如
    `owner_id = :owner`），值经 `row_where_params` 参数化；不接受请求输入。
    """
    if not scope.updatable:
        raise ValueError(f"写入口 {scope.key} 未声明任何可更新字段")
    if not isinstance(values, dict) or not values:
        raise ValueError("更新内容必须是非空字段映射")
    unknown = set(values) - set(scope.updatable)
    if unknown:
        raise ValueError(f"未声明的写入字段: {sorted(unknown)}")
    if key_value is None or key_value == "":
        raise ValueError("更新必须给定明确的单行标识")
    rel = _scope_relation(scope)
    conditions, version_assignment = _row_conditions(rel, scope, key_value,
                                                     expect_version, row_where)
    assignments = {column: values[column] for column in values}
    if assignments.keys() & version_assignment.keys():
        raise ValueError("版本列由版本前提统一管理，不能同时出现在更新内容中")
    assignments.update(version_assignment)
    statement = sa_update(rel).where(*conditions).values(**assignments).returning(*rel.columns)
    params = dict(row_where_params or {}) if row_where else {}
    result = await db.execute(_write_and_verify_single(statement), params) \
        if params else await db.execute(_write_and_verify_single(statement))
    return _single_row_of(result.mappings().all())


async def delete_row(db, scope: WriteScope, key_value: Any,
                     *, expect_version: Any | None = None,
                     row_where: str | None = None,
                     row_where_params: dict[str, Any] | None = None) -> int:
    """在领域声明范围内删除单行；命中不为 1 即失败（数据不变）。返回删除行数。"""
    if not scope.deletable:
        raise ValueError(f"写入口 {scope.key} 未声明允许删除")
    if key_value is None or key_value == "":
        raise ValueError("删除必须给定明确的单行标识")
    rel = _scope_relation(scope)
    conditions, _ = _row_conditions(rel, scope, key_value, expect_version, row_where)
    statement = sa_delete(rel).where(*conditions).returning(rel.c[scope.key_column])
    params = dict(row_where_params or {}) if row_where else {}
    result = await db.execute(_write_and_verify_single(statement), params) \
        if params else await db.execute(_write_and_verify_single(statement))
    _single_row_of(result.mappings().all())
    return 1
