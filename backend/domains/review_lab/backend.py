"""合成资料审阅领域：不同业务对象（资料/报告）、专业规则与场景计算。

说明：这是领域样例，不是公共核心的一部分。业务表、字段含义、专业校验、
版本表示、页面数据读取、普通保存与确认后的正式保存全部由本包提供。

规则要点（首批合成范围）：

- 备注：1–80 非空字符，禁止包含合成敏感词 "违禁"（合规检查步骤负责发现）。
- 评分：0–100 整数；建议分 = 当前分与草稿分的领域规则计算（取加权后四舍五入，
  并限制单次调整不超过 40 分——示例专业护栏，不代表真实业务）。
- 候选保存与普通保存共用同一套校验与版本条件更新。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import Integer, String, select, update
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from foundation.contracts import DomainError
from foundation.data import DataScope

FORBIDDEN = "违禁"


class Base(DeclarativeBase):
    pass


class Document(Base):
    __tablename__ = "review_lab_documents"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    note: Mapped[str] = mapped_column(String(80), nullable=False)
    # R1-01 合成访问策略：`normal` 之外的状态表示领域已限制该资料的新运行、
    # 正式写入与历史内容访问（合成策略探针，模拟权限变化；非通用权限平台）
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, default="normal")
    category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    source_context: Mapped[str | None] = mapped_column(String(80), nullable=True)


class Report(Base):
    __tablename__ = "review_lab_reports"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    score: Mapped[int] = mapped_column(Integer, nullable=False)


def note_value(value) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 80:
        raise DomainError("备注必须为 1 至 80 个非空字符")
    if FORBIDDEN in value:
        raise DomainError("备注包含不合规词，领域规则拒绝保存")
    return value


def score_value(value) -> int:
    if type(value) is not int or not 0 <= value <= 100:
        raise DomainError("评分必须为 0 至 100 的整数")
    return value


def _draft_basis(draft: dict, facts: dict, field: str, *, amendment: bool = False) -> tuple:
    """只按冻结的受理草稿与事实表述依据，不推断用户是否编辑。"""
    present = field in draft
    value = draft.get(field, facts[field])
    shown = f"「{value}」" if field == "note" else str(value)
    source = "修订值" if amendment else "页面草稿" if present else "当前正式值"
    same = "（与当前正式值相同）" if present and not amendment and value == facts[field] else ""
    return value, f"以{source} {shown}{same}"


def _note_texts(pattern: str, text: str) -> list[str]:
    """按模式提取「」引用文本并归一化（剥去领域建议前缀）。"""
    import re
    found = []
    for match in re.findall(pattern, str(text or "")):
        normalized = re.sub(r"^\[?审阅建议\]?\s*", "", match).strip()
        if normalized:
            found.append(normalized)
    return found


def _analyze_note_text(text: str | None) -> dict:
    """从一段文本提取备注修改意图（领域规则，仅用于一致性校验，不作候选依据）：

    - target：明确目标——"改成/改为/设为/换成「…」" 等指向一段确定文本的表述
      （"把「甲」改成「乙」"的目标是「乙」，不是歧义）；
    - values：文本中明确引用的全部备注内容（中文书名号「」内文本）；
    - ambiguous：无法确定唯一目标——引用多段不同文本且没有明确目标（如
      "「甲」或「乙」"），或目标位置出现多个互斥选项（如"改成「甲」还是
      「乙」"）。互斥选项即使与页面草稿或模型参数一致也须澄清。"""
    quoted = _note_texts(r"「([^「」]{1,80})」", text)
    targets = _note_texts(
        r"(?:改成|改为|设为|设置为|调整为|换成|变为|变成|用|选)\s*「([^「」]{1,80})」",
        text)
    # CF-WO-011 R3（F07）：连词引出的并列备选同样是"目标位置"的候选——
    # 与目标不同的备选构成互斥选择，未明确选择前不得当作确定目标
    alternatives = _note_texts(
        r"(?:还是|或者|或)\s*「([^「」]{1,80})」", text)
    target = targets[-1] if targets else None
    values = set(quoted)
    choice = set(targets) | set(alternatives)
    return {"target": target, "values": values,
            "ambiguous": len(choice) > 1 or (target is None and len(values) > 1)}


def _prior_clarify(ctx) -> bool:
    """本轮之前最近一次助手回应是否是"未形成候选"的澄清说明——用于识别用户
    随后的明确选择（同会话继续）：澄清后用户再次给出明确目标，即以用户的
    选择为准（仍经领域规则校验与人工确认）。"""
    for view in reversed(ctx.history or []):
        if view.get("role") == "assistant":
            return "（未形成候选）" in str(view.get("content") or "")
    return False


async def get_row(db, model, object_id: str, version: str | None = None, *, lock=False):
    row = await db.get(model, object_id, with_for_update=lock)
    if row is None:
        raise DomainError("领域对象不存在", 404)
    if version is not None and str(row.revision) != version:
        raise DomainError("对象已被更新，候选基于旧版本，请刷新后重新核对", 409)
    return row


async def get_document_for_write(db, object_id: str, version: str | None = None, *, lock=False):
    """涉及新运行/正式写入的资料读取：领域访问策略（visibility）同时生效。"""
    row = await get_row(db, Document, object_id, version, lock=lock)
    if row.visibility != "normal":
        raise DomainError("该资料已被领域规则限制访问", 403)
    return row


def document_view(row: Document) -> dict:
    return {"id": row.id, "version": str(row.revision), "title": row.title, "note": row.note,
            "category": row.category, "source_context": row.source_context}


def report_view(row: Report) -> dict:
    return {"id": row.id, "version": str(row.revision), "score": row.score}


async def apply_note(db, actor: str, object_id: str, version: str, value: str) -> dict:
    """普通保存与确认保存共用的领域规则 + 版本条件更新。"""
    value = note_value(value)
    row = await get_document_for_write(db, object_id, None, lock=True)
    result = await db.execute(
        update(Document)
        .where(Document.id == object_id, Document.revision == int(version))
        .values(note=value, revision=Document.revision + 1))
    if result.rowcount != 1:
        raise DomainError("对象已被更新，候选基于旧版本，不能覆盖新事实", 409)
    await db.refresh(row)
    return document_view(row)


async def apply_score(db, actor: str, object_id: str, version: str, value: int) -> dict:
    value = score_value(value)
    row = await get_row(db, Report, object_id, None, lock=True)
    result = await db.execute(
        update(Report)
        .where(Report.id == object_id, Report.revision == int(version))
        .values(score=value, revision=Report.revision + 1))
    if result.rowcount != 1:
        raise DomainError("对象已被更新，候选基于旧版本，不能覆盖新事实", 409)
    await db.refresh(row)
    return report_view(row)


class ReviewLabDomain:
    id = "review_lab"
    metadata = Base.metadata
    scene_ids = {"review_lab.read_document", "review_lab.suggest_note",
                 "review_lab.suggest_score", "review_lab.failing_demo",
                 "review_lab.overview_digest",
                 "review_lab.review_note_agent", "review_lab.suggest_score_agents",
                 "review_lab.remote_verify", "review_lab.remote_review_task",
                 "review_lab.propose_publish",
                 "review_lab.nl_explain", "review_lab.nl_trial_note",
                 "review_lab.nl_propose_note"}
    operation_ids = {"review_lab.save_note", "review_lab.save_score",
                     "review_lab.publish_exchange"}

    data_scopes = {
        "review_lab.documents": DataScope(
            key="review_lab.documents", table="review_lab_documents",
            columns=["id", "revision", "title", "note"],
            searchable=["title", "note"], order_by=["id"],
            # R2-01：公共数据查询遵守与业务读取/历史访问一致的领域策略
            where="visibility = 'normal'"),
        "review_lab.reports": DataScope(
            key="review_lab.reports", table="review_lab_reports",
            columns=["id", "revision", "score"], order_by=["id"]),
    }
    resources = set(data_scopes)

    # ---------------------------------------------------------- 已注册只读/计算步骤

    @property
    def tools(self) -> dict:
        return {"review_lab.read_document": self.read_document,
                "review_lab.check_compliance": self.check_compliance,
                "review_lab.read_report": self.read_report,
                "review_lab.calculate_score": self.calculate_score,
                "review_lab.digest_documents": self.digest_documents}

    async def read_document(self, db, actor: str, payload: dict) -> dict:
        # R2-01：必填字段缺失时按领域规则明确失败（模型可见的 input_schema
        # 已声明 required=["id"]；非法输入仍由领域处理器负责判定）。
        # CF-WO-011 R1（F01）：模型可经助手调用本步骤并给出任意 id——领域对
        # **实际读取的对象**执行与业务读取/历史访问一致的 visibility 授权；
        # 被限制的资料明确失败（403），内容绝不回传调用方（含模型）
        object_id = payload.get("id")
        if not isinstance(object_id, str) or not object_id.strip():
            raise DomainError("读取资料缺少必填的资料编号 id（字符串）")
        row = await get_row(db, Document, object_id)
        if row.visibility != "normal":
            raise DomainError("该资料已被领域规则限制访问", 403)
        view = document_view(row)
        # CF-WO-011 R2（F04）：报告本次实际读取的对象来源（宿主取出记录，
        # 不向模型透传）；获准后又被撤权时派生内容不得继续提供
        view["_sources"] = [{"type": "review_lab.document", "id": row.id}]
        return view

    async def check_compliance(self, db, actor: str, payload: dict) -> dict:
        """试算步骤：备注合规检查。输入非法时明确失败（供失败演示场景使用）。"""
        value = payload.get("note")
        if not isinstance(value, str) or not value.strip():
            raise DomainError("合规检查缺少待检查备注")
        issues = []
        if FORBIDDEN in value:
            issues.append("包含不合规词")
        if len(value) > 80:
            issues.append("超过 80 字符")
        if issues:
            raise DomainError(f"合规检查未通过: {'、'.join(issues)}")
        return {"passed": True, "length": len(value)}

    async def read_report(self, db, actor: str, payload: dict) -> dict:
        row = await get_row(db, Report, str(payload["id"]))
        view = report_view(row)
        # CF-WO-011 R2（F04）：实际读取来源报告（同 read_document）
        view["_sources"] = [{"type": "review_lab.report", "id": row.id}]
        return view

    async def history_access(self, db, actor: str, ref: dict) -> bool:
        """历史内容访问规则（R1-01 合成策略）：无对象页面允许；资料按领域
        visibility 策略（模拟权限变化）；报告存在即允许。版本不参与判定。"""
        obj = ref.get("object")
        if obj is None:
            return True
        if obj["type"] == "review_lab.document":
            row = await db.get(Document, obj["id"])
            return row is not None and row.visibility == "normal"
        if obj["type"] == "review_lab.report":
            return await db.get(Report, obj["id"]) is not None
        return False

    async def scene_access(self, db, actor: str, scene_id: str, ref: dict) -> bool:
        """CF-WO-006 R1-04/R2-03 场景级授权（合成策略，模拟领域按用户/对象
        状态限制场景）：用户 bob 不使用 nl_explain；alice 在所引对象（资料）
        被领域 visibility 限制时同样不使用 nl_explain（供授权变化时序验证）。
        仅作用于"由工作请求选择场景"的模型菜单与其服务端重校验——显式选
        场景与页面直接运行的既有规则（prepare/清单声明）不受影响。"""
        if scene_id == "review_lab.nl_explain":
            from uuid import UUID
            from foundation.data import Account
            try:
                account = await db.get(Account, UUID(str(actor)))
            except ValueError:
                account = None
            if account is not None and account.username == "bob":
                return False
            obj = ref.get("object")
            if obj and obj.get("type") == "review_lab.document":
                row = await db.get(Document, obj["id"])
                if row is not None and row.visibility != "normal":
                    return False
        return True

    async def digest_documents(self, db, actor: str, payload: dict) -> dict:
        """无对象只读步骤：汇总资料与报告状态（概览页场景使用）。"""
        documents = (await db.execute(
            select(Document).where(Document.visibility == "normal")
            .order_by(Document.id))).scalars().all()
        reports = (await db.execute(select(Report).order_by(Report.id))).scalars().all()
        flagged = [row.id for row in documents if FORBIDDEN in row.note]
        return {
            "documents": len(documents),
            "reports": len(reports),
            "flagged_documents": flagged,
            "average_score": (round(sum(row.score for row in reports) / len(reports))
                              if reports else None),
            # CF-WO-011 R2（F04）：聚合工具的实际来源边界——本次读取的全部
            # 资料/报告逐一列出（不以当前对象权限代替其他对象授权）
            "_sources": ([{"type": "review_lab.document", "id": row.id}
                          for row in documents]
                         + [{"type": "review_lab.report", "id": row.id}
                            for row in reports]),
        }

    async def calculate_score(self, db, actor: str, payload: dict) -> dict:
        current = score_value(payload["current"])
        draft = score_value(payload["draft"])
        suggested = int(round(0.5 * current + 0.5 * draft))
        if abs(suggested - current) > 40:  # 专业护栏：单次调整幅度限制
            suggested = current + (40 if suggested > current else -40)
        return {"current": current, "draft": draft, "suggested": suggested}

    # ---------------------------------------------------------- 领域自己的业务读取 API

    def router(self, sessions, active_user) -> APIRouter:
        """领域页面自主加载业务数据走这里；公共层不解释业务字段。"""
        router = APIRouter()

        @router.get("/documents")
        async def list_documents(user=Depends(active_user)):
            async with sessions() as db:
                # 领域业务读取同样遵守 visibility 策略：被限制的资料不出现在业务视图
                rows = (await db.execute(
                    select(Document).where(Document.visibility == "normal")
                    .order_by(Document.id))).scalars().all()
                return [document_view(row) for row in rows]

        @router.get("/documents/{object_id}")
        async def get_document(object_id: str, user=Depends(active_user)):
            async with sessions() as db:
                row = await get_row(db, Document, object_id)
                if row.visibility != "normal":
                    raise DomainError("该资料已被领域规则限制访问", 403)
                return document_view(row)

        @router.get("/reports")
        async def list_reports(user=Depends(active_user)):
            async with sessions() as db:
                rows = (await db.execute(select(Report).order_by(Report.id))).scalars().all()
                return [report_view(row) for row in rows]

        @router.get("/reports/{object_id}")
        async def get_report(object_id: str, user=Depends(active_user)):
            async with sessions() as db:
                return report_view(await get_row(db, Report, object_id))

        return router

    # ---------------------------------------------------------- 生命周期入口

    async def seed(self, db) -> None:
        if await db.get(Document, "001") is None:
            db.add(Document(id="001", revision=1, title="合成资料 A", note="原始备注"))
        if await db.get(Document, "002") is None:
            db.add(Document(id="002", revision=1, title="合成资料 B", note="第二份合成备注"))
        if await db.get(Report, "001") is None:
            db.add(Report(id="001", revision=1, score=42))
        if await db.get(Report, "002") is None:
            db.add(Report(id="002", revision=1, score=77))
        samples = [
            ("091", "年度渠道报价资料", "核对调价依据与版本", "报价资料", "渠道团队提交", 84),
            ("092", "新品上市资料", "确认规格及标识完整", "新品资料", "产品团队提交", 67),
            ("093", "促销执行复核", "补充活动有效期说明", "活动资料", "运营团队提交", 35),
            ("094", "合作资料归档", "资料齐备，可继续归档", "归档资料", "业务团队提交", 100),
        ]
        for doc_id, title, note, category, source, score in samples:
            if await db.get(Document, doc_id) is None:
                db.add(Document(id=doc_id, revision=1, title=title, note=note,
                                visibility="normal", category=category, source_context=source))
            if await db.get(Report, doc_id) is None:
                db.add(Report(id=doc_id, revision=1, score=score))

    async def prepare(self, db, actor: str, snapshot: dict) -> dict:
        """受理时核验：对象存在、类型匹配、版本可读、草稿字段白名单与基本合法性。"""
        page_id = snapshot["page_id"]
        target, draft = snapshot.get("object"), snapshot.get("draft") or {}
        if page_id == "review_lab.list":
            if draft:
                raise DomainError("列表页没有可传递的草稿")
            return document_view(await get_document_for_write(db, target["id"], target["version"]))
        if page_id == "review_lab.list_mixed":
            if target is None:
                if draft:
                    raise DomainError("未选资料时不接收草稿")
                return {}
            if set(draft) - {"note"} or (draft and not isinstance(draft.get("note"), str)):
                raise DomainError("资料列表只允许文本备注草稿")
            return document_view(await get_document_for_write(db, target["id"], target["version"]))
        if page_id == "review_lab.document":
            if set(draft) - {"note"}:
                raise DomainError("资料页只允许传递备注草稿")
            if draft and not isinstance(draft.get("note"), str):
                raise DomainError("备注草稿必须是文本")
            return document_view(await get_document_for_write(db, target["id"], target["version"]))
        if page_id == "review_lab.analysis":
            if set(draft) - {"score"}:
                raise DomainError("分析页只允许传递评分草稿")
            if draft and type(draft.get("score")) is not int:
                raise DomainError("评分草稿必须是整数")
            return report_view(await get_row(db, Report, target["id"], target["version"]))
        if page_id == "review_lab.overview":
            if target is not None or draft:
                raise DomainError("概览页没有业务对象，也不接收草稿")
            return {}
        raise DomainError("页面和领域对象不匹配")

    async def run(self, scene_id: str, ctx) -> dict:
        """确定性场景代码（合成替身，不是模型，也不理解自然语言）。

        候选依据受理时固定的输入、对象事实与已注册步骤计算，不是写死的展示文案。
        """
        fact = ctx.facts
        if scene_id == "review_lab.read_document":
            check = await ctx.call_tool("review_lab.check_compliance", {"note": fact["note"]})
            return ctx.value(
                display=f"资料 {fact['id']}《{fact['title']}》当前备注：{fact['note']}"
                        f"（合规通过，{check['length']} 字符，版本 v{fact['version']}）",
                value={"document": fact, "compliance": check})
        if scene_id == "review_lab.suggest_note":
            draft_note, basis = _draft_basis(ctx.draft, fact, "note", amendment=ctx.is_amendment)
            await ctx.call_tool("review_lab.check_compliance", {"note": draft_note})
            suggestion = f"[审阅建议] {draft_note}"
            if ctx.is_amendment:
                note_value(suggestion)  # 与最终保存的长度/合规规则一致；首次形成语义不变
            revision_detail = f"修订值：{draft_note}；" if ctx.is_amendment else ""
            return ctx.propose(
                operation="review_lab.save_note",
                payload={"note": suggestion},
                # F01：候选目标固定为受理时的对象与版本；受理后对象若被更新，
                # 确认时按版本条件更新明确失败（stale），不覆盖新事实
                target={"type": ctx.object_ref["type"], "id": ctx.object_ref["id"],
                        "version": ctx.object_ref["version"]},
                display=f"资料建议：{suggestion}（基于受理时对象 v{ctx.object_ref['version']}，"
                        f"{basis}并经合规检查，{revision_detail}"
                        f"{'草稿未保存' if 'note' in ctx.draft else '尚未保存候选'}）")
        if scene_id == "review_lab.suggest_score":
            current = await ctx.call_tool("review_lab.read_report", {"id": ctx.object_ref["id"]})
            draft_score, basis = _draft_basis(ctx.draft, fact, "score", amendment=ctx.is_amendment)
            calc = await ctx.call_tool("review_lab.calculate_score",
                                       {"current": current["score"], "draft": draft_score})
            return ctx.propose(
                operation="review_lab.save_score",
                payload={"score": calc["suggested"]},
                target={"type": ctx.object_ref["type"], "id": ctx.object_ref["id"],
                        "version": ctx.object_ref["version"]},
                display=f"评分建议：{current['score']} → {calc['suggested']}"
                        f"（{basis}与领域规则计算，"
                        f"{'草稿未保存' if 'score' in ctx.draft else '尚未保存候选'}）")
        if scene_id == "review_lab.review_note_agent":
            # CF-WO-004：标准 Agent（真实 LangChain Agent＋LangGraph＋本地确定性
            # 替身）：审阅角色真实调用已声明工具，工具返回值影响候选；确认后继续
            draft_note, basis = _draft_basis(ctx.draft, fact, "note", amendment=ctx.is_amendment)
            reviewer = await ctx.run_agent("review_lab.reviewer", {
                "goal_input": {"document_id": ctx.object_ref["id"], "draft_note": draft_note},
                "tool_calls": [
                    {"tool": "review_lab.read_document", "args": {"id": ctx.object_ref["id"]}},
                    {"tool": "review_lab.check_compliance", "args": {"note": draft_note}},
                ],
            })
            check = reviewer["tool_results"]["review_lab.check_compliance"]
            document = reviewer["tool_results"]["review_lab.read_document"]
            suggestion = f"[Agent 审阅建议] {draft_note}"
            return ctx.propose(
                operation="review_lab.save_note",
                payload={"note": suggestion},
                target={"type": ctx.object_ref["type"], "id": ctx.object_ref["id"],
                        "version": ctx.object_ref["version"]},
                display=f"资料建议（Agent）：{suggestion}（审阅角色真实读取《{document['title']}》"
                        f"并经合规检查 {check['length']} 字符通过后形成；{basis}；"
                        f"{'草稿未保存' if 'note' in ctx.draft else '尚未保存候选'}）",
                continuation={"handler": "review_lab.after_note_save",
                              "input": {"document_id": ctx.object_ref["id"]}})
        if scene_id == "review_lab.suggest_score_agents":
            # CF-WO-004：领域代码顺序调用两个角色（审阅 → 计算）
            draft_score, basis = _draft_basis(ctx.draft, fact, "score", amendment=ctx.is_amendment)
            reviewer = await ctx.run_agent("review_lab.reviewer", {
                "goal_input": {"report_id": ctx.object_ref["id"], "draft_score": draft_score},
                "tool_calls": [
                    {"tool": "review_lab.read_report", "args": {"id": ctx.object_ref["id"]}},
                ],
            })
            current = reviewer["tool_results"]["review_lab.read_report"]
            scorer = await ctx.run_agent("review_lab.scorer", {
                "goal_input": {"current": current["score"], "draft": draft_score},
                "tool_calls": [
                    {"tool": "review_lab.calculate_score",
                     "args": {"current": current["score"], "draft": draft_score}},
                ],
            })
            suggested = scorer["tool_results"]["review_lab.calculate_score"]["suggested"]
            return ctx.propose(
                operation="review_lab.save_score",
                payload={"score": suggested},
                target={"type": ctx.object_ref["type"], "id": ctx.object_ref["id"],
                        "version": ctx.object_ref["version"]},
                display=f"评分建议（Agent 两角色）：{current['score']} → {suggested}"
                        f"（审阅角色读取报告、计算角色{basis}计算；"
                        f"{'草稿未保存' if 'score' in ctx.draft else '尚未保存候选'}）",
                continuation={"handler": "review_lab.after_score_save",
                              "input": {"report_id": ctx.object_ref["id"]}})
        if scene_id == "review_lab.overview_digest":
            digest = await ctx.call_tool("review_lab.digest_documents", {})
            flagged = f"，其中 {len(digest['flagged_documents'])} 份含不合规词" \
                if digest["flagged_documents"] else ""
            return ctx.value(
                display=f"概览：{digest['documents']} 份资料{flagged}；"
                        f"{digest['reports']} 份报告，平均评分 {digest['average_score']}",
                value={"digest": digest})
        if scene_id == "review_lab.failing_demo":
            # 步骤失败即中止：ctx.call_tool 抛出后本函数不会返回候选
            await ctx.call_tool("review_lab.check_compliance",
                                {"note": ctx.draft.get("note", "违禁词示例")})
            return ctx.propose(operation="review_lab.save_note",
                               payload={"note": "不应到达这里"}, display="不应到达这里")
        if scene_id == "review_lab.remote_verify":
            # CF-WO-005：同步外部读取/计算——可信配置地址，请求摘要经形态检查；
            # 结果经领域核验后才进入原运行返回（不做任何正式写入）
            draft_note = ctx.draft.get("note") or fact["note"]
            outcome = await ctx.call_external(
                "review_lab.terminology",
                {"note": draft_note, "object": {"type": ctx.object_ref["type"],
                                                "id": ctx.object_ref["id"]}})
            result = outcome["result"] or {}
            if result.get("object_id") != ctx.object_ref["id"]:
                # 适配器核验之外，领域再核验对象关联：结果不能张冠李戴
                raise DomainError("远端术语校验结果与原对象不一致，已拒绝采信")
            verdict = "通过" if result.get("verdict") == "accepted" else "未通过"
            issues = f"，问题：{'、'.join(result['issues'])}" if result.get("issues") else ""
            return ctx.value(
                display=f"外部术语校验（同步）：备注「{draft_note}」{verdict}"
                        f"（长度 {result.get('length')} 字符{issues}）",
                value={"remote_verify": result})
        if scene_id == "review_lab.remote_review_task":
            # CF-WO-005：可查询异步外部任务——受理后立即返回任务编号；完成结果
            # 由领域结果处理器映射为候选，不自动保存（见 map_external_review）
            draft_note, basis = _draft_basis(ctx.draft, fact, "note", amendment=ctx.is_amendment)
            await ctx.call_tool("review_lab.check_compliance", {"note": draft_note})
            outcome = await ctx.call_external(
                "review_lab.review_tasks",
                {"note": draft_note,
                 "object": {"type": ctx.object_ref["type"], "id": ctx.object_ref["id"],
                            "version": ctx.object_ref["version"]}},
                on_complete={"handler": "review_lab.map_external_review",
                             "input": {"document_id": ctx.object_ref["id"]}})
            return {"kind": "external_wait",
                     "display": f"外部复核任务已提交：{basis}",
                    "call_id": outcome["call_id"], "task_id": outcome["task_id"]}
        if scene_id == "review_lab.propose_publish":
            # CF-WO-005：远端正式变更候选——把草稿备注发布到外部交换服务；
            # 确认前远端提交次数为零、远端合成事实不变（本函数不发起任何网络调用）
            draft_note, basis = _draft_basis(ctx.draft, fact, "note", amendment=ctx.is_amendment)
            await ctx.call_tool("review_lab.check_compliance", {"note": draft_note})
            return ctx.propose(
                operation="review_lab.publish_exchange",
                payload={"note": draft_note},
                target={"type": ctx.object_ref["type"], "id": ctx.object_ref["id"],
                        "version": ctx.object_ref["version"]},
                display=f"发布备注到外部交换：资料 {ctx.object_ref['id']}"
                        f"（v{ctx.object_ref['version']}）→ 「{draft_note}」（{basis}）"
                        "（远端正式变更；确认前远端不变更）")
        if scene_id == "review_lab.nl_explain":
            # CF-WO-006 W02①：查询/解释当前对象——标准 Agent 经公共模型接口
            # （服务端可信配置的模型资源）真实调用已声明只读步骤；不写正式数据；
            # 模型未配置/不可用/协议失败时本场景明确失败，其他功能不受影响
            explainer = await ctx.run_agent("review_lab.explainer", {
                "goal_input": {"document_id": ctx.object_ref["id"],
                               "question": ctx.prompt,
                               "focus": ctx.nl_params.get("focus")}})
            answer = explainer["answer"]
            return ctx.value(
                display=f"资料解释（模型资源）：{answer}",
                value={"answer": answer, "tool_results": explainer["tool_results"]})
        if scene_id == "review_lab.nl_trial_note":
            # CF-WO-006 W02②：基于未保存草稿的试算——草稿不保存、无正式写入、
            # 不需要人工确认；未通过如实报告（不伪装成功）
            draft_note = ctx.draft.get("note")
            if not draft_note:
                raise DomainError("试算需要资料备注草稿（页面尚未保存的内容）")
            try:
                check = await ctx.call_tool("review_lab.check_compliance",
                                            {"note": draft_note})
            except DomainError as exc:
                return ctx.value(
                    display=f"草稿试算：备注「{draft_note}」未通过合规检查"
                            f"（{exc.detail}）；草稿未保存，正式数据未变化",
                    value={"trial": "failed", "reason": exc.detail})
            return ctx.value(
                display=f"草稿试算：备注「{draft_note}」合规检查通过"
                        f"（{check['length']} 字符）；草稿未保存，正式数据未变化",
                value={"trial": "passed", "length": check["length"]})
        if scene_id == "review_lab.nl_propose_note":
            # CF-WO-006 W02③ + CF-WO-011 R1（F02）/ R2（F05）：工作请求候选——
            # 具体修改经领域可校验通道确定。用户明确目标不可被模型参数或页面
            # 草稿静默覆盖；多段引用无明确目标时澄清（不采用其中任何一段）；
            # 澄清后用户在同会话再次给出明确目标时以用户的选择为准（仍经领域
            # 规则校验与人工确认）。模型文字说明不直接作为候选依据。
            intended = ctx.nl_params.get("note")
            if intended is not None:
                if not isinstance(intended, str):
                    raise DomainError("受控参数 note 必须是文本")
                intended = note_value(intended)  # 领域规则校验（长度/禁词）
            draft_note = ctx.draft.get("note")
            user = _analyze_note_text(ctx.prompt)
            reply = _analyze_note_text(ctx.assist_reply)
            after_clarify = _prior_clarify(ctx)
            user_target = user["target"]
            # 1) 多段引用且无明确目标 → 歧义澄清
            if user["ambiguous"]:
                return ctx.clarify(
                    display="对话中提到了多段不同的备注内容，无法确定以哪段为准；"
                            "请明确一段（例如“改成「…」”）后再试（未形成候选）")
            if user_target is not None:
                # 2) 用户有明确目标：与模型参数/页面草稿冲突时先澄清；澄清后
                #    用户再次确认同一目标，则以用户选择为准（草稿不使用）
                if not after_clarify and intended is not None \
                        and intended != user_target:
                    return ctx.clarify(
                        display=f"你明确要求改成「{user_target}」，但助手理解为「"
                                f"{intended}」。请确认以哪段为准——重述你的目标，"
                                "或说明采用助手理解的内容（未形成候选）")
                if not after_clarify and draft_note and draft_note != user_target:
                    return ctx.clarify(
                        display="无法确定以哪段备注为准：对话目标是「"
                                f"{user_target}」，页面上的未保存草稿是「{draft_note}」。"
                                "请确认要以哪个为准——把页面草稿改为对话内容后重试，"
                                "再次明确同一目标，或说明以草稿为准（未形成候选）")
                basis = note_value(user_target)  # 与受控参数同一领域规则校验
            elif intended is not None:
                # 3) 用户未给明确目标：模型参数与对话引用的文本/草稿一致才可用
                if user["values"] and user["values"] != {intended}:
                    return ctx.clarify(
                        display="你引用的备注内容与助手理解不一致：对话中提到「"
                                f"{'、'.join(sorted(user['values']))}」，助手理解为「"
                                f"{intended}」。请明确目标备注后再试（未形成候选）")
                if draft_note and intended != draft_note:
                    return ctx.clarify(
                        display="无法确定以哪段备注为准：对话目标是「"
                                f"{intended}」，页面上的未保存草稿是「{draft_note}」。"
                                "请确认要以哪个为准——把页面草稿改为对话内容后重试，"
                                "或说明以草稿为准（未形成候选）")
                basis = intended
            else:
                # 4) 无受控参数：对话引用文本（用户优先，其次模型说明）只用于
                #    检测与草稿的冲突；候选依据仍只是页面草稿
                mentioned = user["values"] or reply["values"]
                if len(mentioned) > 1:
                    return ctx.clarify(
                        display="对话中提到了多段不同的备注内容，无法确定以哪段为准；"
                                "请确认后再试（未形成候选）")
                if len(mentioned) == 1 and mentioned != ({draft_note} if draft_note else set()):
                    return ctx.clarify(
                        display="无法确定以哪段备注为准：对话中提到「"
                                f"{next(iter(mentioned))}」，页面上的未保存草稿是"
                                f"「{draft_note or '（空）'}」。"
                                "请确认要以哪个为准（未形成候选）")
                basis = draft_note
            if not basis:
                return ctx.clarify(
                    display="要形成备注候选，请说明备注内容，或先在页面上填写备注草稿"
                            "（未形成候选）")
            await ctx.call_tool("review_lab.check_compliance", {"note": basis})
            suggestion = f"[审阅建议] {basis}"
            return ctx.propose(
                operation="review_lab.save_note",
                payload={"note": suggestion},
                target={"type": ctx.object_ref["type"], "id": ctx.object_ref["id"],
                        "version": ctx.object_ref["version"]},
                display=f"资料建议（按工作请求）：{suggestion}（基于受理时对象 "
                        f"v{ctx.object_ref['version']} 与未保存草稿的合规检查；"
                        "草稿未保存，须人工确认后才写入）")
        raise DomainError("未注册的领域场景", 404)

    # ---------------------------------------------------------- CF-WO-005 外部配套

    @property
    def external_handlers(self) -> dict:
        """与清单 external_handlers 声明一致：异步任务结果的领域核验与映射。"""
        return {"review_lab.map_external_review": self.map_external_review}

    async def map_external_review(self, db, actor: str, context: dict) -> dict:
        """异步复核结果的领域核验与映射：结果必须回指原对象，
        映射出的备注仍走与本地候选完全相同的专业规则（确认时才真正保存）。"""
        result = context["result"] or {}
        spec = context["spec_input"]
        document_id = str(spec["document_id"])
        if result.get("object_id") != document_id:
            raise DomainError("外部复核结果与原对象不一致，拒绝映射")
        suggested = result.get("suggested_note")
        if not isinstance(suggested, str):
            raise DomainError("外部复核结果缺少建议内容，拒绝映射")
        note_value(suggested)  # 领域规则核验：长度/禁词与本地候选完全一致
        row = await get_row(db, Document, document_id)
        # 候选绑定受理时固定的对象与版本（F01 同本地候选）：受理后对象已变化时，
        # 公共层明确拒绝，不靠旧版本静默绑定新版本
        base_version = context["snapshot"]["object"]["version"]
        _, basis = _draft_basis(context["snapshot"].get("draft") or {}, context["facts"], "note")
        return {"kind": "proposal",
                "operation": "review_lab.save_note",
                "payload": {"note": suggested},
                "target": {"type": "review_lab.document", "id": document_id,
                           "version": base_version},
                 "display": f"外部复核完成：建议备注「{suggested}」（基于受理时 "
                            f"v{base_version}，{basis}；当前 v{row.revision}）"}

    async def plan_remote_write(self, tx, actor: str, operation: str,
                                target: dict, payload: dict) -> dict:
        """人确认时的远端计划：重新核验授权与目标前提，构造远端请求映射。
        本函数只读本地数据，只返回请求内容，不发起任何网络副作用。"""
        if operation != "review_lab.publish_exchange" \
                or target.get("type") != "review_lab.document":
            raise DomainError("候选操作或对象不符合领域规则")
        if set(payload) != {"note"}:
            raise DomainError("发布候选字段不符合领域规则")
        note = note_value(payload["note"])
        row = await get_document_for_write(tx, target["id"], target["version"])
        return {"service": "review_lab.publish_service",
                "body": {"object": {"type": target["type"], "id": target["id"],
                                    "version": target["version"]},
                         "note": note}}

    async def remote_write_precondition(self, db, actor: str, context: dict) -> None:
        """适配器发送前的本地前提重检（授权/目标版本/可见性仍与批准时一致）。"""
        target = context.get("target") or {}
        if target.get("type") != "review_lab.document":
            raise DomainError("远端发布目标类型不符合领域规则")
        await get_document_for_write(db, target["id"], target["version"])

    async def interpret_remote_write(self, actor: str, context: dict) -> dict:
        """远端回执的领域核验：对象、版本与内容必须回指批准的原对象，
        否则视为无法核验（不采信，不显示为完成）。"""
        from foundation.external import ExternalUncertain
        envelope = context["envelope"]
        target = context["target"]
        entry = ((envelope or {}).get("result") or {}).get("entry") or {}
        if (entry.get("object_id") != target["id"]
                or str(entry.get("published_version")) != str(target["version"])):
            raise ExternalUncertain("远端发布回执与批准的对象/版本不一致，无法核验")
        if entry.get("note") != context["payload"]["note"]:
            raise ExternalUncertain("远端发布回执内容与批准内容不一致，无法核验")
        receipt = {"entry": dict(entry)}
        return {"display": f"外部交换发布完成：资料 {entry['object_id']} 已发布"
                           f"「{entry['note']}」（远端回执 {entry['receipt_id']}，"
                           f"基于 v{entry['published_version']}）",
                "receipt": receipt}

    async def apply(self, db, actor: str, operation: str, target: dict, payload: dict) -> dict:
        """人工确认后在公共受控事务内执行：授权、专业校验、版本检查、正式保存。"""
        # 本合成领域允许两名测试用户操作样例数据；真实领域在此做用户授权检查
        if operation == "review_lab.save_note" and target["type"] == "review_lab.document":
            if set(payload) != {"note"}:
                raise DomainError("备注候选字段不符合领域规则")
            return await apply_note(db, actor, target["id"], target["version"], payload["note"])
        if operation == "review_lab.save_score" and target["type"] == "review_lab.report":
            if set(payload) != {"score"}:
                raise DomainError("评分候选字段不符合领域规则")
            return await apply_score(db, actor, target["id"], target["version"], payload["score"])
        raise DomainError("候选操作或对象不符合领域规则")

    async def page_direct(self, db, actor: str, operation: str, payload: dict) -> dict:
        """普通页面直接保存：与确认保存共用同一规则集；无权字段一律拒绝。"""
        if operation == "review_lab.save_note":
            if set(payload) != {"id", "version", "note"}:
                raise DomainError("备注保存只接受 id/version/note 字段，无权字段被拒绝")
            return await apply_note(db, actor, str(payload["id"]), str(payload["version"]),
                                    payload["note"])
        if operation == "review_lab.save_score":
            if set(payload) != {"id", "version", "score"}:
                raise DomainError("评分保存只接受 id/version/score 字段，无权字段被拒绝")
            return await apply_score(db, actor, str(payload["id"]), str(payload["version"]),
                                     payload["score"])
        raise DomainError("未知页面操作")

    # ---------------------------------------------------------- CF-WO-004 确认后继续处理器

    @property
    def continuation_handlers(self) -> dict:
        """与清单 continuations 声明一致；只读/计算，不做正式写入。"""
        return {"review_lab.after_note_save": self.after_note_save,
                "review_lab.after_score_save": self.after_score_save}

    async def after_note_save(self, db, actor: str, context: dict) -> dict:
        """确认保存备注后的本地复查（只读/计算）：回读正式备注并核验合规。"""
        payload = context["spec_input"]
        if payload.get("test_error"):
            raise DomainError("合成故障注入：复查处理器显式失败（业务已保存）")
        delay = payload.get("test_delay_ms", 0)
        if delay:
            import asyncio
            await asyncio.sleep(delay / 1000)
        row = await get_row(db, Document, str(payload["document_id"]))
        check = await self.check_compliance(db, actor, {"note": row.note})
        return {"display": f"复查完成：资料 {row.id} 正式备注已保存（v{row.revision}），"
                           f"复查合规通过（{check['length']} 字符）",
                "value": {"document": document_view(row), "compliance": check}}

    async def after_score_save(self, db, actor: str, context: dict) -> dict:
        """确认保存评分后的汇总（只读/计算）：回读报告并汇总全局评分状态。"""
        payload = context["spec_input"]
        if payload.get("test_error"):
            raise DomainError("合成故障注入：汇总处理器显式失败（业务已保存）")
        delay = payload.get("test_delay_ms", 0)
        if delay:
            import asyncio
            await asyncio.sleep(delay / 1000)
        row = await get_row(db, Report, str(payload["report_id"]))
        digest = await self.digest_documents(db, actor, {})
        return {"display": f"汇总完成：报告 {row.id} 已保存（v{row.revision}，{row.score} 分）；"
                           f"当前 {digest['documents']} 份资料、{digest['reports']} 份报告，"
                           f"平均评分 {digest['average_score']}",
                "value": {"report": report_view(row), "digest": digest}}


def make_domain():
    return ReviewLabDomain()
