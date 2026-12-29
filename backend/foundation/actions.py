"""公共人工动作与同库确认事务（底座托管）。

设计要点（docs/p0-design-20261203/03-confirmation-data-external.md）：

- 公共动作记录是确认权威。候选含动作身份、原运行、目标、目标版本、操作与
  不可替换内容；确认请求只决定已有动作，不能携带新候选覆盖。
- 决定时在一个 PostgreSQL 事务内 `SELECT ... FOR UPDATE` 锁定动作，经
  ControlledSession 受控事务句柄调用领域处理器：领域在同一连接/事务内完成
  同库业务写入，但不能自行提交或回滚（`commit()`/`rollback()` 抛错并整体回滚）。
- 业务写入、动作回执、运行继续状态与成功留痕原子提交（提交由公共层的
  `begin()` 边界完成，不经 `session.commit()`）。
- 相同决定重放返回既有回执；相反决定冲突；拒绝不调用领域写入且之后不能改判。
- 状态可区分：pending / committed / rejected / stale / validation_failed；
  受控事务被破坏时动作保持 pending 并留痕（不伪装成功，不自动重试有副作用步骤）。
- 提交后响应丢失：再查询/重发同决定只回放原回执，不重复写入。

R4-01 受控接口支持范围（明确边界，执行前统一校验）：

- 公开入口 `execute` / `scalar` / `scalars` / `exec_driver_sql` 只接受：
  原始 SQL 字符串、`text()` 文本子句，以及可编译出 SQL 的 SQLAlchemy
  ClauseElement（含 TextualSelect、Select/Update/Delete 及后缀包装）。
  语句经 PostgreSQL 方言编译后走同一词法校验；DDL 及一切其他可执行对象
  （无法证明类型/文本安全的）在执行前明确拒绝。
- 原始 SQL 以按 PostgreSQL 词法的小型切分器拆成语句：E'' 反斜线转义字符串、
  U&/B/X 前缀字面量、普通字符串（'' 转义）、引号标识符、dollar-quoted
  字符串（仅词法合法位置，标识符内的 $tag$ 不是 dollar 引用）、行注释
  （CR/LF 均结束）与嵌套块注释都被正确跳过，只有顶层分号是语句边界。
  随后按语句首词允许清单放行：SELECT/INSERT/UPDATE/DELETE/WITH/VALUES/
  TABLE/EXPLAIN 数据读写；其余（COMMIT/ROLLBACK/BEGIN/DDL 等）一律拒绝。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Literal

from sqlalchemy import DateTime, Integer, JSON, String, Text, func
from sqlalchemy.dialects import postgresql as _pg_dialect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.sql.elements import TextClause

from .safety import safe_error_text

_ALLOWED_SQL_LEADING = {
    "select", "insert", "update", "delete", "with", "values", "table", "explain",
}
# dollar-quote 标签：$$ 或 $tag$（tag 以字母/下划线开头）；仅在词法允许的位置
# （前一个字符不是标识符字符）才是字符串起点，标识符内的 $tag$ 不识别。
# PostgreSQL 标识符允许非 ASCII 字母（如中文），因此判定 dollar-quote 起点时
# 必须把非 ASCII 字符也视作标识符字符（R5-01），否则合法 Unicode 标识符内
# 的 $tag$ 会被误当 dollar 字符串起点而隐藏后续语句。
_DOLLAR_QUOTE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*\$|\$\$")
_IDENT_CHAR = re.compile(r"[A-Za-z0-9_$]")


def _is_ident_char(char: str) -> bool:
    """PostgreSQL 标识符字符：ASCII 字母/数字/_/$ 与一切非 ASCII 字符。"""
    return bool(_IDENT_CHAR.fullmatch(char)) or ord(char) >= 128


def split_sql_statements(raw: str) -> list[str]:
    """按 PostgreSQL 词法切分 SQL 文本为语句列表（跳过字符串/引号/注释）。

    覆盖 E'' 反斜线转义、U&''、B''/X''、普通 '' 转义字符串、"" 引号标识符、
    dollar-quoted 字符串（词法合法位置才识别）、-- 行注释（CR 或 LF 结束）、
    /* */ 嵌套块注释；只有顶层分号拆分语句。
    """
    statements: list[str] = []
    current: list[str] = []
    i, n = 0, len(raw)
    while i < n:
        char = raw[i]
        if char in "'\"":
            # 字符串字面值或引号标识符：成对出现，双写为转义
            j = i + 1
            while j < n:
                if raw[j] == char:
                    if j + 1 < n and raw[j + 1] == char:
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            current.append(raw[i:j])
            i = j
        elif char == "e" or char == "E":
            # E'...' 反斜线转义字符串：\ 跳过下一字符，'' 仍为转义
            if i + 1 < n and raw[i + 1] == "'" and (i == 0 or not _is_ident_char(raw[i - 1])):
                j = i + 2
                while j < n:
                    if raw[j] == "\\":
                        j += 2
                        continue
                    if raw[j] == "'":
                        if j + 1 < n and raw[j + 1] == "'":
                            j += 2
                            continue
                        j += 1
                        break
                    j += 1
                current.append(raw[i:j])
                i = j
            else:
                current.append(char)
                i += 1
        elif char == "$":
            match = _DOLLAR_QUOTE.match(raw, i)
            if match and (i == 0 or not _is_ident_char(raw[i - 1])):
                tag = match.group(0)
                end = raw.find(tag, match.end())
                j = end + len(tag) if end != -1 else n
                current.append(raw[i:j])
                i = j
            else:
                current.append(char)
                i += 1
        elif raw.startswith("--", i):
            end_c, end_l = raw.find("\r", i), raw.find("\n", i)
            ends = [e for e in (end_c, end_l) if e != -1]
            i = min(ends) if ends else n
            current.append(" ")
        elif raw.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if raw.startswith("/*", j):
                    depth += 1
                    j += 2
                elif raw.startswith("*/", j):
                    depth -= 1
                    j += 2
                else:
                    j += 1
            i = j
            current.append(" ")
        elif char == ";":
            statements.append("".join(current))
            current = []
            i += 1
        else:
            current.append(char)
            i += 1
    tail = "".join(current)
    if tail.strip():
        statements.append(tail)
    return statements


def statement_sql(statement: Any) -> str:
    """提取受控接口将实际执行的 SQL 文本（R4-01 明确支持范围）。

    支持：str、TextClause、可编译的 SQLAlchemy ClauseElement（经 PostgreSQL
    方言编译，参数保持占位符形态）。其余类型/无法编译的对象一律拒绝，
    不允许"无法判断就放行"。
    """
    if isinstance(statement, str):
        return statement
    if isinstance(statement, TextClause):
        return statement.text
    from sqlalchemy.sql.base import Executable
    if isinstance(statement, Executable):
        try:
            return str(statement.compile(dialect=_pg_dialect.dialect()))
        except Exception as exc:
            raise DomainCommitNotAllowed(
                f"受控事务接口无法编译该语句（{type(statement).__name__}），"
                "拒绝执行来源不可判别的 SQL") from exc
    raise DomainCommitNotAllowed(
        f"受控事务接口不支持该语句类型: {type(statement).__name__}；"
        "只接受原始 SQL 字符串、text() 文本子句与 SQLAlchemy 数据读写子句")


def reject_tx_control_sql(statement: Any) -> None:
    """受控接口的语句只允许数据读写；其余形式在执行前明确拒绝（R3-01/R4-01）。

    允许：SELECT/INSERT/UPDATE/DELETE/WITH/VALUES/TABLE/EXPLAIN 开头的单条
    或多条数据语句（参数化读写照常可用，ORM select/update 照常可用）。
    拒绝：事务控制（COMMIT/ROLLBACK/BEGIN 等）、DDL 及其他一切语句类型——
    事务边界由公共层托管，不允许执行后再靠状态检查弥补。
    """
    raw = statement_sql(statement)
    for segment in split_sql_statements(raw):
        word = re.match(r"^\s*\(?\s*([A-Za-z]+)", segment)
        if word is None:
            continue  # 纯注释/空段：无可执行内容
        if word.group(1).lower() not in _ALLOWED_SQL_LEADING:
            raise DomainCommitNotAllowed(
                "受控事务接口只接受 SELECT/INSERT/UPDATE/DELETE/WITH/VALUES 等"
                "数据读写语句；事务控制、DDL 与其他语句类型由公共层处理")


class ActionBase(DeclarativeBase):
    pass


class ActionRecord(ActionBase):
    """公共动作：待确认候选的唯一权威记录。pending 期间 request 字段冻结。"""

    __tablename__ = "foundation_actions"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    instance_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    operation: Mapped[str] = mapped_column(String(80), nullable=False)
    target: Mapped[dict] = mapped_column(JSON, nullable=False)        # {type,id,version}
    package_id: Mapped[str] = mapped_column(String(40), nullable=False)
    package_version: Mapped[str] = mapped_column(String(20), nullable=False)
    contract: Mapped[str] = mapped_column(String(40), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)       # 冻结的候选内容
    display: Mapped[str] = mapped_column(Text, nullable=False)        # 领域提供的可读展示
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    decision: Mapped[str | None] = mapped_column(String(16), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    amended_from: Mapped[str | None] = mapped_column(String(40), nullable=True)
    amended_to: Mapped[str | None] = mapped_column(String(40), nullable=True)
    receipt: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class AuditRow(ActionBase):
    """事件留痕：实例、用户、运行/动作、事件、时间。密码/凭据不进入日志。"""

    __tablename__ = "foundation_audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    instance_id: Mapped[str] = mapped_column(String(40), nullable=False)
    actor: Mapped[str] = mapped_column(String(80), nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    action_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    event: Mapped[str] = mapped_column(String(32), nullable=False)
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                  server_default=func.now())


class ActionNotFound(Exception):
    """动作不存在、不属于该用户或不属于该实例（统一提示，避免探测）。"""


class ActionConflict(Exception):
    """相反决定、改判企图或候选不一致。"""


class ActionStale(Exception):
    """确认目标已过期（领域版本前提不成立），不写业务数据。"""


class ActionValidationFailed(Exception):
    """领域专业校验或授权拒绝，业务数据不变。"""


class DomainCommitNotAllowed(Exception):
    """领域处理器试图在受控事务内自行提交。"""


class DomainRollbackNotAllowed(Exception):
    """领域处理器试图在受控事务内自行回滚。"""


# CF-WO-005：已记录决定的远端写入动作状态集合（与 committed/rejected 同样
# 支持相同决定重放）：external_pending=已批准未发送/发送中；external_succeeded=
# 远端已核验完成；external_failed=远端明确失败；needs_review=待核对。
# 这些状态都不是本地业务已保存，不得显示为 committed。
DECIDED_STATES = {"committed", "rejected", "external_pending",
                  "external_succeeded", "external_failed", "needs_review"}


class ActionInfraFailed(Exception):
    """确认事务因基础设施/领域异常失败：业务未生效，动作保持 pending 并留痕。"""


class ControlledSession(AsyncSession):
    """交给实例装配层的受控事务会话：可查询/写入/flush，但不能提交或回滚。"""

    async def commit(self, *args: Any, **kwargs: Any):  # type: ignore[override]
        raise DomainCommitNotAllowed("同库确认事务由公共层提交；领域处理器不得自行提交")

    async def rollback(self, *args: Any, **kwargs: Any):  # type: ignore[override]
        raise DomainRollbackNotAllowed("同库确认事务由公共层控制回滚")


class ControlledTx:
    """领域处理器拿到的受控事务视图（F02：公开的受控接口）。

    只暴露白名单读写方法（get/execute/flush/refresh/add 等）。会话、连接与
    事务级操作（commit/rollback/connection/get_transaction/run_sync/get_bind、
    begin、close、sync_session 等）都不在该接口上：访问即抛
    DomainCommitNotAllowed，由公共层回滚整个确认事务并把动作保持 pending。
    原始事务控制 SQL（COMMIT/ROLLBACK 等）与 DDL 在 execute 处一并拒绝；
    execute/scalar/scalars 支持原始字符串、text() 与可编译的 SQLAlchemy
    数据子句（含 TextualSelect 等包装），exec_driver_sql 提供同保护的
    可用路径；来源不可判别的对象在执行前拒绝（R4-01）。

    领域代码按可信代码运行：本视图是契约与防误用，不是恶意代码沙箱；私有
    属性（如 _session）或另行取得的数据库句柄不在本接口的防护承诺内。
    """

    __slots__ = ("_session",)

    def __init__(self, session: AsyncSession):
        object.__setattr__(self, "_session", session)

    async def get(self, *args: Any, **kwargs: Any):
        return await self._session.get(*args, **kwargs)

    async def get_one(self, *args: Any, **kwargs: Any):
        return await self._session.get_one(*args, **kwargs)

    async def execute(self, statement: Any, params: Any = None, **kwargs: Any):
        reject_tx_control_sql(statement)
        return await self._session.execute(statement, params, **kwargs)

    async def exec_driver_sql(self, statement: str, params: Any = None, **kwargs: Any):
        # R4-01/S03：公开入口真正可用——经 text() 包装走与 execute 相同的
        # 词法保护；AsyncSession 没有原生 exec_driver_sql，不能留一个
        # 看似可用却 AttributeError 的方法。
        from sqlalchemy import text as _text
        if not isinstance(statement, str):
            raise DomainCommitNotAllowed(
                f"exec_driver_sql 只接受 SQL 字符串，收到 {type(statement).__name__}")
        return await self.execute(_text(statement), params, **kwargs)

    async def scalar(self, statement: Any, params: Any = None, **kwargs: Any):
        reject_tx_control_sql(statement)
        return await self._session.scalar(statement, params, **kwargs)

    async def scalars(self, statement: Any, params: Any = None, **kwargs: Any):
        reject_tx_control_sql(statement)
        return await self._session.scalars(statement, params, **kwargs)

    async def flush(self, *args: Any, **kwargs: Any):
        return await self._session.flush(*args, **kwargs)

    async def refresh(self, *args: Any, **kwargs: Any):
        return await self._session.refresh(*args, **kwargs)

    async def delete(self, *args: Any, **kwargs: Any):
        return await self._session.delete(*args, **kwargs)

    async def merge(self, *args: Any, **kwargs: Any):
        return await self._session.merge(*args, **kwargs)

    def add(self, instance: Any) -> None:
        self._session.add(instance)

    def add_all(self, instances: Any) -> None:
        self._session.add_all(instances)

    def expunge(self, instance: Any) -> None:
        self._session.expunge(instance)

    def __getattr__(self, name: str):
        # 会话/连接/事务级入口一律不在受控接口上（commit、rollback、connection、
        # begin、run_sync、get_transaction、get_bind、close、sync_session、
        # in_transaction、execute 的原始连接变体等）。
        raise DomainCommitNotAllowed(
            f"受控事务接口不提供 {name}；同库确认事务由公共层提交/回滚")


class _Failure:
    def __init__(self, kind: str, detail: str):
        self.kind, self.detail = kind, detail


class ConfirmationGate:
    """公共确认入口。

    - `domain_handler(tx, request)` 由实例装配层构造：核验候选绑定的实例/包/
      包版本/契约与原运行一致后，在受控事务 `tx` 内调用领域 `apply` 做授权、
      专业校验、对象版本检查与业务写入。
    - `on_finalize(session, record)` 在同一事务内把动作结果同步到运行状态与
      会话提示（提交前失败则一起回滚，不会出现动作已决定而运行状态错位）。
    - pre_commit/post_commit 仅供本机故障注入测试（提交前中断 / 提交后响应丢失）。
    """

    def __init__(self, sessions: async_sessionmaker, instance_id: str):
        # sessions 必须以 class_=ControlledSession 构造，领域才会拿到禁提交句柄
        self.sessions, self.instance_id = sessions, instance_id

    @staticmethod
    def request_of(record: ActionRecord) -> dict:
        return {
            "action_id": record.id, "instance_id": record.instance_id,
            "package_id": record.package_id, "package_version": record.package_version,
            "contract": record.contract, "run_id": record.run_id, "actor": record.owner_id,
            "operation": record.operation, "target": record.target, "payload": record.payload,
        }

    @staticmethod
    def build_request(*, action_id: str, instance_id: str, owner_id: str, run_id: str,
                      operation: str, target: dict, package_id: str, package_version: str,
                      contract: str, payload: dict, display: str) -> ActionRecord:
        """构造冻结候选的 ORM 对象（由运行处理器在同一事务内入库）。"""
        return ActionRecord(
            id=action_id, instance_id=instance_id, owner_id=owner_id, run_id=run_id,
            operation=operation, target=target, package_id=package_id,
            package_version=package_version, contract=contract,
            payload=payload, display=display, status="pending")

    async def _outcome(self, action_id: str, actor: str, status: str | None, event: str,
                       detail: str, on_finalize: Callable | None) -> tuple | None:
        """在独立短事务中记录失败/冲突状态；已回滚的业务写入不会随之复活。

        返回 None 表示本次失败状态已写入。若动作已被并发决定为终态
        （committed/rejected 或其他非 pending 状态），迟到失败不得改写权威
        状态（F03）：只追加留痕并返回 (status, decision, receipt) 供调用方
        按真实最终状态处理（相同决定重放，相反决定冲突）。
        """
        safe = safe_error_text(detail, 500)
        async with self.sessions() as session, session.begin():
            record = await session.get(ActionRecord, action_id, with_for_update=True)
            if record is None:
                return None
            if record.status != "pending":
                session.add(AuditRow(instance_id=record.instance_id, actor=actor,
                                     run_id=record.run_id, action_id=record.id,
                                     event="late_failure_ignored",
                                     detail={"ignored_event": event,
                                             "kept_status": record.status,
                                             "message": safe}))
                return (record.status, record.decision, record.receipt)
            if status is not None:
                record.status = status
            record.error = safe
            session.add(AuditRow(instance_id=record.instance_id, actor=actor,
                                 run_id=record.run_id, action_id=record.id, event=event,
                                 detail={"message": safe}))
            if on_finalize is not None:
                await on_finalize(session, record)
        return None

    async def decide(self, action_id: str, decision: Literal["confirm", "reject"],
                     actor: str, *, domain_handler: Callable,
                     reason: str | None = None,
                     on_finalize: Callable | None = None,
                     pre_commit: Callable[[], None] | None = None,
                     post_commit: Callable[[], None] | None = None) -> dict:
        if decision not in {"confirm", "reject"}:
            raise ActionConflict("不支持的决定")
        if reason is not None and decision != "reject":
            raise ActionConflict("原因仅可用于不采用候选")
        failure: _Failure | None = None
        response: dict | None = None
        try:
            async with self.sessions() as session, session.begin():
                record = await session.get(ActionRecord, action_id, with_for_update=True)
                if (record is None or record.owner_id != actor
                        or record.instance_id != self.instance_id):
                    raise ActionNotFound("未找到候选")
                if record.status != "pending":
                    if record.decision == decision and record.status in DECIDED_STATES:
                        session.add(AuditRow(instance_id=record.instance_id, actor=actor,
                                             run_id=record.run_id, action_id=record.id,
                                             event="replayed"))
                        response = {"action_id": record.id, "status": record.status,
                                    "decision": record.decision, "receipt": record.receipt,
                                    "replayed": True}
                    else:
                        raise ActionConflict(f"动作已处理为 {record.status}，相反决定冲突")
                else:
                    record.attempts += 1
                    if decision == "reject":
                        record.status, record.decision, record.decided_by = "rejected", "reject", actor
                        record.decided_at = datetime.now(timezone.utc)
                        record.receipt = {"decision": "rejected"}
                        if reason is not None:
                            record.receipt = {**record.receipt, "reason": reason}
                        session.add(AuditRow(instance_id=record.instance_id, actor=actor,
                                             run_id=record.run_id, action_id=record.id,
                                             event="rejected",
                                             detail={"reason": reason} if reason is not None else None))
                        if on_finalize is not None:
                            await on_finalize(session, record)
                        response = {"action_id": record.id, "status": "rejected",
                                    "decision": "reject", "receipt": record.receipt,
                                    "replayed": False}
                    else:
                        request = self.request_of(record)
                        try:
                            result = await domain_handler(session, request)
                        except ActionStale as exc:
                            failure = _Failure("stale", str(exc))
                            raise
                        except ActionValidationFailed as exc:
                            failure = _Failure("validation_failed", str(exc))
                            raise
                        if pre_commit is not None:
                            pre_commit()  # 测试注入：抛出即整体回滚
                        # CF-WO-005：远端正式写入——同库事务内只持久化"批准 + 发送意图"
                        # （调用记录 prepared），不调用网络、不显示为本地已保存；
                        # 真正的发送在提交后由发送调度执行且只发生一次
                        if isinstance(result, dict) and "__external_call_id__" in result:
                            record.status = "external_pending"
                            record.decision, record.decided_by = "confirm", actor
                            record.decided_at = datetime.now(timezone.utc)
                            record.receipt = {
                                "decision": "approved",
                                "external_call": result["__external_call_id__"],
                                "note": "已批准并持久化发送意图；远端变更尚未完成，"
                                        "本地业务数据未变化"}
                            session.add(AuditRow(
                                instance_id=record.instance_id, actor=actor,
                                run_id=record.run_id, action_id=record.id,
                                event="external_approved",
                                detail={"operation": record.operation,
                                        "target": record.target,
                                        "external_call": result["__external_call_id__"]}))
                            if on_finalize is not None:
                                await on_finalize(session, record)
                            response = {"action_id": record.id, "status": "external_pending",
                                        "decision": "confirm", "receipt": record.receipt,
                                        "replayed": False}
                        else:
                            record.status, record.decision, record.decided_by = "committed", "confirm", actor
                            record.decided_at = datetime.now(timezone.utc)
                            record.receipt = {"decision": "confirmed", "result": result}
                            session.add(AuditRow(instance_id=record.instance_id, actor=actor,
                                                 run_id=record.run_id, action_id=record.id,
                                                 event="committed",
                                                 detail={"operation": record.operation,
                                                         "target": record.target}))
                            if on_finalize is not None:
                                await on_finalize(session, record)
                            response = {"action_id": record.id, "status": "committed",
                                        "decision": "confirm", "receipt": record.receipt,
                                        "replayed": False}
        except (ActionStale, ActionValidationFailed) as exc:
            kind = failure.kind if failure is not None else "validation_failed"
            terminal = await self._outcome(
                action_id, actor, kind, kind,
                failure.detail if failure is not None else str(exc), on_finalize)
            if terminal is None:
                raise
            final_status, final_decision, final_receipt = terminal
            if final_decision == decision and final_status in DECIDED_STATES:
                # O01：相同决定的并发请求已成功——本次失败只留痕，
                # 按权威终态回放既有回执（与重复决定的重放语义一致）。
                return {"action_id": action_id, "status": final_status,
                        "decision": final_decision, "receipt": final_receipt,
                        "replayed": True}
            # 并发终态与本次决定相反：按真实最终状态冲突，不改写权威状态（F03）。
            raise ActionConflict(
                f"动作已被并发处理为 {final_status}，本次失败结果未改写权威状态") from exc
        except (DomainCommitNotAllowed, DomainRollbackNotAllowed) as exc:
            # 领域违反受控事务契约：业务写入随外层事务回滚，动作保持 pending 并留痕
            await self._outcome(action_id, actor, None, "infra_failed", str(exc), None)
            raise
        except ActionNotFound:
            raise
        except ActionConflict:
            raise
        except Exception as exc:
            # 领域处理器异常/基础设施故障：不留下成功状态，动作保持 pending 可追溯
            await self._outcome(action_id, actor, None, "infra_failed",
                                safe_error_text(f"确认事务异常：{type(exc).__name__}: {exc}", 500),
                                None)
            raise ActionInfraFailed(
                f"确认事务异常：{safe_error_text(str(exc) or type(exc).__name__, 300)}") from exc
        except ActionConflict as exc:
            if response is None:
                await self._outcome(action_id, actor, None, "conflict", str(exc), None)
                raise
        if failure is not None:  # pragma: no cover - 防御性
            raise ActionConflict(failure.detail)
        if response is None:  # pragma: no cover - 防御性
            raise ActionConflict("确认结果不可用")
        # 事务已提交；post_commit 模拟响应丢失（客户端未收到回执）
        if post_commit is not None:
            post_commit()
        return response
