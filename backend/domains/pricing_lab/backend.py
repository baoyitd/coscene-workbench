"""合成渠道报价领域：不同的业务对象、专业规则与页面策略。

与资料审阅领域对比说明接入复用（公共核心不含任何本领域的业务分支）：

- 业务对象是"渠道报价"（渠道、基准价、成本、折扣、状态）。
- `pricing_lab.save_discount` 声明为 page_policy=confirm：普通页面直接保存入口
  会被公共层拒绝，折扣只能经候选 + 人工确认写入。
- `pricing_lab.mark_reviewed` 声明为 direct：页面复核标记可直接保存（同样执行
  领域规则），两者共用领域校验函数。
- 专业护栏：折扣必须在 (0, 50] 区间；折后毛利不得低于成本线的领域规则在
  check_margin 步骤与保存校验中一致执行。
- CF-WO-007：`pricing_lab_discount_rules`（折扣上限规则）是公共受限写辅助的
  最小接入示例：领域经 `RULE_SCOPE` 可信声明绑定自己的业务表/字段/版本列，
  新增/更新/删除由 `insert_row`/`update_row`/`delete_row` 在调用方事务内完成；
  行权限（仅创建者本人可操作）、业务规则（渠道唯一、1–50 整数上限、有草稿
  报价的渠道保留规则）与对象版本由本包负责。普通直存
  （create_rule/adjust_ceiling/delete_rule）与 AI 候选确认（save_ceiling）共用
  `save_ceiling` 等同一套领域校验。
"""

from __future__ import annotations

from uuid import uuid4

from fastapi import APIRouter, Depends
from sqlalchemy import Integer, JSON, String, UniqueConstraint, select, update
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from foundation.contracts import DomainError
from foundation.data import DataScope, WriteScope, delete_row, insert_row, update_row


class Base(DeclarativeBase):
    pass


class Quote(Base):
    __tablename__ = "pricing_lab_quotes"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    base_price: Mapped[int] = mapped_column(Integer, nullable=False)     # 分
    cost: Mapped[int] = mapped_column(Integer, nullable=False)           # 分
    discount: Mapped[int] = mapped_column(Integer, nullable=False)       # 百分比
    status: Mapped[str] = mapped_column(String(16), nullable=False)      # draft|reviewed
    product_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    price_context: Mapped[str | None] = mapped_column(String(80), nullable=True)


class DiscountRule(Base):
    """折扣上限规则（CF-WO-007 受限写辅助的合成业务表）。

    行权限（合成策略，模拟用户/对象授权）：owner_id 记录的创建者本人才能
    更新/删除；建立时归属由服务端身份确定（客户端不能自报归属）。
    业务规则：渠道名下唯一一条上限规则；上限为 1–50 的整数百分比。
    """

    __tablename__ = "pricing_lab_discount_rules"
    __table_args__ = (UniqueConstraint("channel"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), nullable=False)
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    ceiling: Mapped[int] = mapped_column(Integer, nullable=False)        # 百分比
    revision: Mapped[int] = mapped_column(Integer, nullable=False)


class PriceSyncTask(Base):
    """已批准的调价推送意图；完成事实以公共调用与核验回执为准。"""
    __tablename__ = "pricing_lab_sync_tasks"
    task_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    quote_id: Mapped[str] = mapped_column(String(32), nullable=False)
    quote_version: Mapped[str] = mapped_column(String(40), nullable=False)
    order: Mapped[dict] = mapped_column(JSON, nullable=False)
    receipt: Mapped[dict | None] = mapped_column(JSON, nullable=True)


def discount_value(value) -> int:
    if type(value) is not int or not 0 < value <= 50:
        raise DomainError("折扣必须是 1 至 50 的整数百分比")
    return value


def final_price(row: Quote) -> int:
    return row.base_price * (100 - row.discount) // 100


def margin_ok(row: Quote) -> bool:
    return final_price(row) >= row.cost


# CF-WO-013 W01：毛利过薄的领域保守阈值（分）——与建议折扣护栏
# （_propose_discount）使用同一既有阈值。"毛利过薄"与"低于成本（risk）"
# 是两个可区分的业务事实：过薄样本可能仍高于成本，不得混作一个指标，
# 也不得把任一者表达为审批结论（本领域没有审批通过状态）。
LOW_MARGIN_CENTS = 200


def margin_value(row: Quote) -> int:
    """折后毛利（分）= 折后价 − 成本；可为负（此时折后价低于成本）。"""
    return final_price(row) - row.cost


def margin_thin(row: Quote) -> bool:
    """毛利过薄：折后毛利低于领域保守阈值（与是否低于成本分别判断）。"""
    return margin_value(row) < LOW_MARGIN_CENTS


async def get_row(db, object_id: str, version: str | None = None, *, lock=False) -> Quote:
    row = await db.get(Quote, object_id, with_for_update=lock)
    if row is None:
        raise DomainError("报价不存在", 404)
    if version is not None and str(row.revision) != version:
        raise DomainError("报价已被更新，候选基于旧版本，请刷新后重新核对", 409)
    return row


def quote_view(row: Quote) -> dict:
    return {"id": row.id, "version": str(row.revision), "channel": row.channel,
            "base_price": row.base_price, "cost": row.cost, "discount": row.discount,
            "final_price": final_price(row), "margin_ok": margin_ok(row),
            "status": row.status, "status_label": quote_status_label(row.status),
            "product_name": row.product_name, "price_context": row.price_context}


# CF-WO-012 W02：已保存业务状态的语义由领域表达（公共底座不硬编码领域术语）。
# status 是"已保存在业务表中"的业务状态字段，与页面未保存草稿是不同概念：
# draft=草稿状态的已保存报价（可继续编辑或提交审阅），reviewed=已审阅。
# 注意：该文案会进入"当前请求"的对象事实 JSON，措辞须避免与助手意图词
# （修改/调整/候选/试算等）撞词，防止规则式模型把它误读为用户修改意图。
QUOTE_STATUS_LABELS = {
    "draft": "草稿（已保存的业务状态：该报价记录已存入业务表，可继续编辑或提交审阅；"
             "与页面上尚未保存的编辑内容是两个概念）",
    "reviewed": "已审阅（已保存的业务状态：仅是已审阅标记，表示该报价完成了审阅；"
                "本领域没有审批通过状态或后续流程规则，不得说成审批通过；"
                "与页面上尚未保存的编辑内容是两个概念）",
}
QUOTE_STATUS_NOTE = ("status/by_status 中的键是已保存的业务状态"
                     "（draft=草稿：报价已保存在业务表、可编辑或提交审阅；"
                     "reviewed=已审阅：仅是已审阅标记，本领域没有审批通过状态，"
                     "不得说成审批通过），与页面上尚未保存的编辑内容是两个概念")
# CF-WO-013 W01：汇总结果中毛利事实的语义说明——risk 保留既有"折后价低于
# 成本"含义；毛利过薄按领域既有阈值另行给出可核验事实，两者不混作一个指标。
# 措辞同样避免与助手意图触发词撞词（见上方注释）。
MARGIN_NOTE = ("risk=折后价低于成本（亏损报价）；low_margin=折后毛利低于 "
               f"{LOW_MARGIN_CENTS} 分（毛利过薄，领域保守阈值，可能仍不低于成本，"
               "亏损报价也会同时列入）；margins=各报价的折后毛利（分），"
               "可据此核验前两项判定；这些字段都不是审批结论")


def quote_status_label(status: str) -> str:
    return QUOTE_STATUS_LABELS.get(status, f"已保存的业务状态：{status}")


# ---------------------------------------------------------- 折扣上限规则（CF-WO-007）

# 领域可信声明：哪些字段允许经公共写辅助写入；表/标识/版本列与字段范围固定于此，
# 不接受浏览器或模型的任意表名/列名/SQL。行权限（owner）与版本前提在调用时叠加。
RULE_SCOPE = WriteScope(
    key="pricing_lab.discount_rules",
    table="pricing_lab_discount_rules",
    columns=["id", "owner_id", "channel", "ceiling", "revision"],
    key_column="id",
    version_column="revision",
    insertable=["id", "owner_id", "channel", "ceiling", "revision"],
    updatable=["ceiling"],
    deletable=True)


def ceiling_value(value) -> int:
    if type(value) is not int or not 0 < value <= 50:
        raise DomainError("折扣上限必须是 1 至 50 的整数百分比")
    return value


def _analyze_discount_text(text: str | None) -> dict:
    """从一段文本提取折扣意图（领域规则，仅用于一致性校验，不作候选依据）：

    - target：明确目标——"调到/调整为/改成/设为/定为/选/按/到/至 X%" 等指向
      一个确定值的表述（"从 10% 调到 15%"的目标是 15%，不是歧义）；
    - values：文本中明确提到的全部折扣值（数字+%，1–50）；
    - ambiguous：无法确定唯一目标——提到多个不同值且没有明确目标（如"15% 或
      30%"），或目标位置出现多个互斥选项（如"调到 15% 还是 20%"：目标与
      "还是/或者/或"引出的备选不是同一个值）。互斥选项即使与页面草稿或模型
      参数一致也须澄清，不得直接采用其中任何一个或第三个值。"""
    import re
    text = str(text or "")
    values = {int(match) for match in re.findall(r"(\d{1,2})\s*%", text)
              if 0 < int(match) <= 50}
    targets = [int(match) for match in re.findall(
        r"(?:调整到|调整为|调到|调至|调成|改成|改为|设为|设置为|定为|定在|"
        r"目标是|选|按|用|以|变为|变成|到|至)\s*(\d{1,2})\s*%", text)
        if 0 < int(match) <= 50]
    # CF-WO-011 R3（F07）：连词引出的并列备选同样是"目标位置"的候选——
    # 与目标不同的备选构成互斥选择，未明确选择前不得当作确定目标
    alternatives = [int(match) for match in re.findall(
        r"(?:还是|或者|或)\s*(\d{1,2})\s*%", text) if 0 < int(match) <= 50]
    target = targets[-1] if targets else None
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


async def _propose_discount(ctx, draft_discount: int, prefix: str,
                            source: str) -> dict:
    """折扣候选的共同路径（显式场景与工作请求场景共用同一领域护栏）。

    `source` 如实标注修改依据（页面草稿/当前正式值/对话目标）。"""
    draft_discount = discount_value(draft_discount)
    same_as_formal = ("（与当前正式值相同）" if source == "页面草稿"
                      and draft_discount == ctx.facts["discount"] else "")
    unsaved = "，草稿未保存" if ctx.draft or source == "修订值" else ""
    current = await ctx.call_tool("pricing_lab.read_quote", {"id": ctx.object_ref["id"]})
    trial = await ctx.call_tool("pricing_lab.check_margin",
                                {"id": current["id"], "discount": draft_discount})
    suggested = min(draft_discount, 50)
    adjustment = ""
    if trial["margin"] < LOW_MARGIN_CENTS:  # 领域保守护栏：毛利过薄时回退一档
        suggested = max(1, draft_discount - 5)
        await ctx.call_tool("pricing_lab.check_margin",
                            {"id": current["id"], "discount": suggested})
        if suggested != draft_discount:
            adjustment = f"，毛利过薄（{trial['margin']} 分），调整候选为 {suggested}%"
    return ctx.propose(
        operation="pricing_lab.save_discount",
        payload={"discount": suggested},
        # F01：候选目标固定为受理时的对象与版本；受理后对象若被更新，
        # 确认时按版本条件更新明确失败（stale），不覆盖新事实
        target={"type": ctx.object_ref["type"], "id": ctx.object_ref["id"],
                "version": ctx.object_ref["version"]},
        display=f"{prefix}：{current['discount']}% → {suggested}%"
                f"（以{source} {draft_discount}%{same_as_formal} 经毛利试算{adjustment}{unsaved}）")


def rule_view(row: dict) -> dict:
    return {"id": row["id"], "version": str(row["revision"]), "channel": row["channel"],
            "ceiling": row["ceiling"]}


def _channel_value(value) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 40:
        raise DomainError("渠道名必须为 1 至 40 个非空字符")
    return value.strip()


async def create_rule(db, actor: str, channel: str, ceiling) -> dict:
    """新增规则：归属由服务端身份确定（对象归属检查不可由客户端绕过）；
    渠道唯一约束冲突由写辅助转为 409。"""
    channel, ceiling = _channel_value(channel), ceiling_value(ceiling)
    saved = await insert_row(db, RULE_SCOPE, {
        "id": f"R{uuid4().hex[:10]}", "owner_id": actor, "channel": channel,
        "ceiling": ceiling, "revision": 1})
    return rule_view(saved)


async def save_ceiling(db, actor: str, rule_id: str, version: str, ceiling) -> dict:
    """普通页面直存与 AI 确认共用：领域校验 + 行权限 + 版本前提在同一次写入中有效。"""
    value = ceiling_value(ceiling)
    saved = await update_row(db, RULE_SCOPE, rule_id, {"ceiling": value},
                             expect_version=int(str(version)),
                             row_where="owner_id = :rule_owner",
                             row_where_params={"rule_owner": actor})
    return rule_view(saved)


async def delete_rule(db, actor: str, rule_id: str, version: str) -> dict:
    """删除规则：业务规则前提（该渠道仍有草稿报价时保留其上限规则）+ 行权限 +
    版本前提；业务前提失败时本次事务回滚，规则行保持不变。"""
    rule = await db.get(DiscountRule, rule_id)
    if rule is not None and rule.owner_id == actor:
        # 业务前提检查只在对象归属成立后进行（行权限由下同一次写入内的行约束保证）
        draft_quotes = (await db.execute(
            select(Quote).where(Quote.channel == rule.channel,
                                Quote.status == "draft"))).scalars().all()
        if draft_quotes:
            raise DomainError(
                f"渠道 {rule.channel} 仍有草稿报价（{len(draft_quotes)} 条），"
                "领域规则要求保留其折扣上限规则")
    await delete_row(db, RULE_SCOPE, rule_id,
                     expect_version=int(str(version)),
                     row_where="owner_id = :rule_owner",
                     row_where_params={"rule_owner": actor})
    return {"deleted": rule_id}


class PricingLabDomain:
    id = "pricing_lab"
    metadata = Base.metadata
    scene_ids = {"pricing_lab.board_summary", "pricing_lab.check_quote",
                 "pricing_lab.suggest_discount", "pricing_lab.suggest_ceiling", "pricing_lab.rules_overview",
                 "pricing_lab.nl_explain_quote", "pricing_lab.nl_trial_discount",
                 "pricing_lab.nl_propose_discount", "pricing_lab.propose_price_sync"}
    operation_ids = {"pricing_lab.save_discount", "pricing_lab.mark_reviewed",
                     "pricing_lab.create_rule", "pricing_lab.adjust_ceiling",
                     "pricing_lab.delete_rule", "pricing_lab.save_ceiling", "pricing_lab.push_price_order"}

    data_scopes = {
        "pricing_lab.quotes": DataScope(
            key="pricing_lab.quotes", table="pricing_lab_quotes",
            columns=["id", "revision", "channel", "base_price", "cost", "discount", "status"],
            searchable=["channel", "status"], order_by=["id"]),
    }
    resources = set(data_scopes)
    # CF-WO-007：受限写辅助的可信声明（装配期校验表属于本领域业务表）
    write_scopes = {RULE_SCOPE.key: RULE_SCOPE}

    @property
    def tools(self) -> dict:
        return {"pricing_lab.read_quote": self.read_quote,
                "pricing_lab.check_margin": self.check_margin,
                "pricing_lab.summarize_quotes": self.summarize_quotes,
                "pricing_lab.summarize_rules": self.summarize_rules,
                "pricing_lab.read_rule": self.read_rule}

    # ---------------------------------------------------------- 只读/计算步骤

    async def read_quote(self, db, actor: str, payload: dict) -> dict:
        view = quote_view(await get_row(db, str(payload["id"])))
        # CF-WO-011 R2（F04）：报告本次实际读取的对象来源（宿主取出记录，
        # 不向模型透传）；获准后又被撤权时派生内容不得继续提供
        view["_sources"] = [{"type": "pricing_lab.quote", "id": view["id"]}]
        return view

    async def check_margin(self, db, actor: str, payload: dict) -> dict:
        row = await get_row(db, str(payload["id"]))
        discount = int(payload.get("discount", row.discount))
        final = row.base_price * (100 - discount) // 100
        if final < row.cost:
            raise DomainError(f"毛利试算未通过：折后 {final} 分低于成本 {row.cost} 分")
        return {"final_price": final, "margin": final - row.cost, "discount": discount,
                # CF-WO-011 R2（F04）：试算结果派生自该报价的实际读取
                "_sources": [{"type": "pricing_lab.quote", "id": row.id}]}

    async def summarize_quotes(self, db, actor: str, payload: dict) -> dict:
        rows = (await db.execute(select(Quote).order_by(Quote.id))).scalars().all()
        return {"count": len(rows),
                "by_status": {status: sum(1 for r in rows if r.status == status)
                              for status in {r.status for r in rows}},
                # CF-WO-012 W02：状态语义随汇总结果表达（已保存业务状态，
                # 不是页面未保存草稿）；CF-WO-013 W01：reviewed 仅是已审阅
                # 标记（本领域没有审批通过状态），语义随注记提供给模型
                "status_note": QUOTE_STATUS_NOTE,
                # CF-WO-013 W01：risk 保留既有"折后价低于成本"含义（消费者
                # 兼容）；毛利过薄按领域既有阈值另行给出可核验事实
                # （low_margin + margins），语义由 margin_note 区分，
                # 不与 risk 混作一个指标，也不表达审批结论
                "risk": [r.id for r in rows if not margin_ok(r)],
                "low_margin": [r.id for r in rows if margin_thin(r)],
                "margins": {r.id: margin_value(r) for r in rows},
                "margin_note": MARGIN_NOTE,
                # CF-WO-011 R2（F04）：聚合工具的实际来源边界——逐一列出本次
                # 读取的报价（不以当前对象权限代替其他对象授权）
                "_sources": [{"type": "pricing_lab.quote", "id": row.id}
                             for row in rows]}

    async def read_rule(self, db, actor: str, payload: dict) -> dict:
        """只读步骤：读取本人一条折扣上限规则（行权限与写入路径一致）。"""
        rule = await self._get_own_rule(db, actor, str(payload["id"]))
        return {"id": rule.id, "version": str(rule.revision), "channel": rule.channel,
                "ceiling": rule.ceiling,
                # CF-WO-011 R2（F04）：实际读取来源（行权限对象同样纳入撤权判定）
                "_sources": [{"type": "pricing_lab.discount_rule", "id": rule.id}]}

    async def summarize_rules(self, db, actor: str, payload: dict) -> dict:
        rules = (await db.execute(select(DiscountRule).where(DiscountRule.owner_id == actor))).scalars().all()
        return {"count": len(rules), "_sources": [{"type": "pricing_lab.discount_rule", "id": row.id} for row in rules]}

    async def _get_own_rule(self, db, actor: str, rule_id: str) -> DiscountRule:
        rule = await db.get(DiscountRule, rule_id)
        if rule is None or rule.owner_id != actor:
            raise DomainError("规则不存在或不属于你", 404)
        return rule

    async def history_access(self, db, actor: str, ref: dict) -> bool:
        """历史内容访问规则（R1-01）：本合成领域当前允许两名测试用户访问
        报价样例数据；折扣上限规则遵循与写入一致的行权限（仅归属本人可读）。
        无对象页面允许。版本不参与判定。"""
        obj = ref.get("object")
        if obj is None:
            return True
        if obj["type"] == "pricing_lab.quote":
            return await db.get(Quote, obj["id"]) is not None
        if obj["type"] == "pricing_lab.discount_rule":
            rule = await db.get(DiscountRule, obj["id"])
            return rule is not None and rule.owner_id == actor
        return False

    # ---------------------------------------------------------- 领域自己的业务读取 API

    def router(self, sessions, active_user) -> APIRouter:
        router = APIRouter()

        @router.get("/quotes")
        async def list_quotes(user=Depends(active_user)):
            async with sessions() as db:
                rows = (await db.execute(select(Quote).order_by(Quote.id))).scalars().all()
                return [quote_view(row) for row in rows]

        @router.get("/quotes/{object_id}")
        async def get_quote(object_id: str, user=Depends(active_user)):
            async with sessions() as db:
                return quote_view(await get_row(db, object_id))

        @router.get("/rules")
        async def list_rules(user=Depends(active_user)):
            async with sessions() as db:
                # 行权限：只回本人创建的规则（与写入路径同一领域规则）
                rows = (await db.execute(
                    select(DiscountRule).where(DiscountRule.owner_id == str(user.id))
                    .order_by(DiscountRule.id))).scalars().all()
                return [rule_view({"id": row.id, "revision": row.revision,
                                   "channel": row.channel, "ceiling": row.ceiling})
                        for row in rows]

        @router.get("/rules/{rule_id}")
        async def read_rule_detail(rule_id: str, user=Depends(active_user)):
            async with sessions() as db:
                rule = await self._get_own_rule(db, str(user.id), rule_id)
                return {"id": rule.id, "version": str(rule.revision),
                        "channel": rule.channel, "ceiling": rule.ceiling}

        @router.get("/sync-tasks")
        async def list_sync_tasks(user=Depends(active_user)):
            # 公共动作/调用记录是状态权威；领域台账只保存批准意图与核验回执。
            from foundation.actions import ActionRecord
            from foundation.external import ExternalCall
            owner = str(user.id)
            async with sessions() as db:
                tasks = (await db.execute(select(PriceSyncTask).where(PriceSyncTask.owner_id == owner)
                                          .order_by(PriceSyncTask.task_id))).scalars().all()
                actions = (await db.execute(select(ActionRecord).where(
                    ActionRecord.owner_id == owner, ActionRecord.operation == "pricing_lab.push_price_order"))).scalars().all()
                by_local = {(item.payload or {}).get("local_task_id"): item for item in actions}
                result = []
                for task in tasks:
                    action = by_local.get(task.task_id)
                    call = (await db.execute(select(ExternalCall).where(
                        ExternalCall.action_id == action.id))).scalar_one_or_none() if action else None
                    result.append({"id": task.task_id, "quote_id": task.quote_id,
                                   "quote_version": task.quote_version, "order": task.order,
                                   "status": call.status if call else "needs_review",
                                   "action_status": action.status if action else "needs_review",
                                   "run_id": action.run_id if action else None,
                                   "task_id": call.task_id if call else None,
                                   "receipt": task.receipt})
                return result

        return router

    # ---------------------------------------------------------- 生命周期入口

    async def seed(self, db) -> None:
        if await db.get(Quote, "Q101") is None:
            db.add(Quote(id="Q101", revision=1, channel="华东直营", base_price=12000,
                         cost=9000, discount=10, status="draft"))
        if await db.get(Quote, "Q102") is None:
            db.add(Quote(id="Q102", revision=1, channel="华南经销", base_price=8000,
                         cost=7400, discount=5, status="reviewed"))
        # 仅新增虚构样例；已有记录即使被修改也不覆盖。
        samples = [
            ("Q901", "华东直营", 10000, 8500, 14, "draft", "谷物饮品 900ml", "年度调价复核"),
            ("Q902", "华北经销", 16000, 11000, 10, "draft", "原味发酵乳 12杯", "区域促销报价"),
            ("Q903", "西南零售", 13500, 10000, 12, "reviewed", "低糖乳饮 6瓶", "季度渠道报价"),
            ("Q904", "华中商超", 9000, 6500, 8, "draft", "常温乳品 8盒", "新品铺货报价"),
        ]
        for quote_id, channel, price, cost, discount, status, name, context in samples:
            if await db.get(Quote, quote_id) is None:
                db.add(Quote(id=quote_id, revision=1, channel=channel, base_price=price,
                             cost=cost, discount=discount, status=status,
                             product_name=name, price_context=context))

    async def prepare(self, db, actor: str, snapshot: dict) -> dict:
        page_id = snapshot["page_id"]
        target, draft = snapshot.get("object"), snapshot.get("draft") or {}
        if page_id == "pricing_lab.board":
            return {}
        if page_id == "pricing_lab.board_mixed":
            if target is None:
                if draft:
                    raise DomainError("未选报价时不接收草稿")
                return {}
            if set(draft) - {"discount"} or (draft and type(draft.get("discount")) is not int):
                raise DomainError("报价看板只允许整数折扣草稿")
            return quote_view(await get_row(db, target["id"], target["version"]))
        if page_id == "pricing_lab.rules":
            if target is not None or draft:
                raise DomainError("折扣规则列表页没有业务对象，也不接收草稿")
            return {}
        if page_id == "pricing_lab.rules_mixed" and target is None:
            if draft:
                raise DomainError("未选规则时不接收草稿")
            return {}
        if page_id == "pricing_lab.quote":
            if set(draft) - {"discount"}:
                raise DomainError("报价页只允许传递折扣草稿")
            if draft and type(draft.get("discount")) is not int:
                raise DomainError("折扣草稿必须是整数")
            return quote_view(await get_row(db, target["id"], target["version"]))
        if page_id in ("pricing_lab.rule", "pricing_lab.rules_mixed"):
            if target is None or target.get("type") != "pricing_lab.discount_rule":
                raise DomainError("页面和领域对象不匹配")
            if set(draft) - {"ceiling"}:
                raise DomainError("规则页只允许传递上限草稿")
            if draft and type(draft.get("ceiling")) is not int:
                raise DomainError("上限草稿必须是整数")
            rule = await self._get_own_rule(db, actor, target["id"])
            if str(rule.revision) != target["version"]:
                raise DomainError("对象已被更新，候选基于旧版本，请刷新后重新核对", 409)
            return {"id": rule.id, "version": str(rule.revision), "channel": rule.channel,
                    "ceiling": rule.ceiling}
        raise DomainError("页面和领域对象不匹配")

    async def run(self, scene_id: str, ctx) -> dict:
        """确定性场景代码（合成替身）。候选按输入与步骤输出计算。"""
        if scene_id == "pricing_lab.board_summary":
            summary = await ctx.call_tool("pricing_lab.summarize_quotes", {})
            # CF-WO-013 W01：展示措辞与字段语义一致——"低于成本"对应 risk，
            # "毛利过薄"对应 low_margin（不再把 risk 笼统说成"毛利风险"，
            # 也不把两个事实混作一个指标）
            facts = (f"低于成本报价：{', '.join(summary['risk'])}" if summary["risk"]
                     else "无低于成本报价")
            if summary["low_margin"]:
                facts += (f"；毛利过薄（低于 {LOW_MARGIN_CENTS} 分）报价："
                          f"{', '.join(summary['low_margin'])}")
            return ctx.value(
                display=f"看板汇总：共 {summary['count']} 条报价"
                        f"（{summary['by_status']}），{facts}",
                value=summary)
        if scene_id == "pricing_lab.rules_overview":
            summary = await ctx.call_tool("pricing_lab.summarize_rules", {})
            return ctx.value(display=f"本人可见规则共 {summary['count']} 条", value=summary)
        if scene_id == "pricing_lab.check_quote":
            quote = await ctx.call_tool("pricing_lab.check_margin",
                                        {"id": ctx.object_ref["id"]})
            return ctx.value(
                display=f"报价 {ctx.object_ref['id']} 当前折扣下折后 {quote['final_price']} 分，"
                        f"毛利 {quote['margin']} 分",
                value=quote)
        if scene_id == "pricing_lab.propose_price_sync":
            quote = await ctx.call_tool("pricing_lab.read_quote", {"id": ctx.object_ref["id"]})
            if quote["version"] != ctx.object_ref["version"]:
                raise DomainError("报价已被更新，请刷新后重新发起", 409)
            order = {key: quote[key] for key in ("id", "version", "channel", "base_price", "discount", "final_price")}
            return ctx.propose(operation="pricing_lab.push_price_order", payload={"order": order, "local_task_id": uuid4().hex},
                               target={"type": ctx.object_ref["type"], "id": ctx.object_ref["id"],
                                       "version": ctx.object_ref["version"]},
                               display=f"推送调价单：{order['id']} · 折扣 {order['discount']}% · 折后 {order['final_price']} 分（确认后提交远端异步任务）")
        if scene_id in ("pricing_lab.suggest_discount", "pricing_lab.nl_propose_discount"):
            if scene_id == "pricing_lab.suggest_discount":
                draft_discount = ctx.draft.get("discount", ctx.facts["discount"])
                return await _propose_discount(ctx, draft_discount, "折扣建议",
                                               source=("修订值" if ctx.is_amendment else
                                                       "页面草稿" if "discount" in ctx.draft else "当前正式值"))
            # CF-WO-011 R1（F02）/ R2（F05）：工作请求候选——具体修改须经领域
            # 可校验通道表达。用户明确目标不可被模型参数或页面草稿静默覆盖；
            # 多值歧义不得直接采用第三个值；冲突或信息不足时明确说明并请用户
            # 选择（clarify，无候选、零写入）；澄清后用户在同会话再次给出明确
            # 目标时以用户的选择为准（仍经领域规则校验与人工确认）。
            # 模型的文字说明不直接作为候选依据（仅作冲突检测与运行证据）。
            intended = ctx.nl_params.get("discount")
            if intended is not None:
                if isinstance(intended, bool) or not isinstance(intended, (int, float)):
                    raise DomainError("受控参数 discount 必须是整数百分比")
                intended = discount_value(int(intended))
            draft_discount = ctx.draft.get("discount")
            user = _analyze_discount_text(ctx.prompt)
            reply = _analyze_discount_text(ctx.assist_reply)
            after_clarify = _prior_clarify(ctx)
            user_target = user["target"]
            # 1) 用户明确给出多个可选值且无确定目标 → 歧义澄清（不采用第三个值）
            if user["ambiguous"]:
                options = "、".join(f"{value}%" for value in sorted(user["values"]))
                return ctx.clarify(
                    display=f"你提到了 {options} 等多个折扣，无法确定目标是哪一个；"
                            "请明确一个目标折扣（例如“选 15%”）后再试（未形成候选）")
            if user_target is not None:
                # 2) 用户有明确目标：与模型参数/页面草稿冲突时先澄清；澄清后
                #    用户再次确认同一目标，则以用户选择为准（草稿不使用）
                if not after_clarify and intended is not None \
                        and intended != user_target:
                    return ctx.clarify(
                        display=f"你明确要求 {user_target}%，但助手理解为 "
                                f"{intended}%。请确认以哪个为准——重述你的目标，"
                                f"或说明采用 {intended}%（未形成候选）")
                if not after_clarify and draft_discount is not None \
                        and draft_discount != user_target:
                    return ctx.clarify(
                        display=f"无法确定以哪个折扣为准：对话目标是 {user_target}%，"
                                f"页面上的未保存草稿是 {draft_discount}%。"
                                f"请确认要以哪个为准——把页面草稿改为 {user_target}% "
                                "后重试，再次明确同一目标，或说明以草稿为准（未形成候选）")
                basis = user_target
                source = "对话目标" if not after_clarify else "对话目标（澄清后确认）"
            elif intended is not None:
                # 3) 用户未给明确目标：模型参数与对话提到的值/页面草稿一致才可用
                if user["values"] and user["values"] != {intended}:
                    mentioned = "、".join(f"{value}%" for value in sorted(user["values"]))
                    return ctx.clarify(
                        display=f"你提到了 {mentioned}，但助手理解为 {intended}%。"
                                "请明确目标折扣后再试（未形成候选）")
                if draft_discount is not None and intended != draft_discount:
                    return ctx.clarify(
                        display=f"无法确定以哪个折扣为准：对话目标是 {intended}%，"
                                f"页面上的未保存草稿是 {draft_discount}%。"
                                f"请确认要以哪个为准——把页面草稿改为 {intended}% 后重试，"
                                "或说明以草稿为准（未形成候选）")
                basis = intended
                source = "对话目标"
            else:
                # 4) 无受控参数：对话文本（用户优先，其次模型说明）只用于检测
                #    与草稿的冲突；候选依据仍只是页面草稿
                mentioned = user["values"] or reply["values"]
                if draft_discount is not None and len(mentioned) == 1 \
                        and mentioned != {draft_discount}:
                    target = next(iter(mentioned))
                    return ctx.clarify(
                        display=f"无法确定以哪个折扣为准：对话中提到 {target}%，"
                                f"页面上的未保存草稿是 {draft_discount}%。"
                                f"请确认要以 {target}% 还是草稿 {draft_discount}% 为准"
                                "（未形成候选）")
                basis = draft_discount
                source = "页面草稿"
            if basis is None:
                return ctx.clarify(
                    display="要形成折扣候选，请说明目标折扣，或先在页面上填写折扣草稿"
                            "（未形成候选）")
            return await _propose_discount(ctx, basis, "折扣建议（按工作请求）",
                                           source=source)
        if scene_id == "pricing_lab.nl_explain_quote":
            # CF-WO-011 W03：报价领域的模型解释——标准 Agent 经公共模型接口
            # 真实调用已声明只读步骤；模型未配置/不可用时本场景明确失败
            analyst = await ctx.run_agent("pricing_lab.quote_analyst", {
                "goal_input": {"quote_id": ctx.object_ref["id"],
                               "question": ctx.prompt}})
            answer = analyst["answer"]
            return ctx.value(
                display=f"报价解释（模型资源）：{answer}",
                value={"answer": answer, "tool_results": analyst["tool_results"]})
        if scene_id == "pricing_lab.nl_trial_discount":
            # 草稿折扣试算：草稿不保存、无正式写入；未通过如实报告（不伪装成功）
            draft_discount = ctx.draft.get("discount")
            if draft_discount is None:
                raise DomainError("试算需要折扣草稿（页面尚未保存的内容）")
            try:
                trial = await ctx.call_tool("pricing_lab.check_margin",
                                            {"id": ctx.object_ref["id"],
                                             "discount": draft_discount})
            except DomainError as exc:
                return ctx.value(
                    display=f"草稿试算：折扣 {draft_discount}% 未通过毛利试算"
                            f"（{exc.detail}）；草稿未保存，正式数据未变化",
                    value={"trial": "failed", "reason": exc.detail})
            return ctx.value(
                display=f"草稿试算：折扣 {draft_discount}% 折后 {trial['final_price']} 分，"
                        f"毛利 {trial['margin']} 分，通过毛利试算；草稿未保存，正式数据未变化",
                value={"trial": "passed", **trial})
        if scene_id == "pricing_lab.suggest_ceiling":
            # CF-WO-007：折扣上限修改候选——起草稿上限生成候选；人工确认后由
            # 与普通直存完全相同的领域校验/行权限/版本前提写入（写辅助路径）
            draft_ceiling = ctx.draft.get("ceiling", ctx.facts["ceiling"])
            ceiling_value(draft_ceiling)  # 领域规则：不合法的草案不生成候选
            has_draft = "ceiling" in ctx.draft
            basis = (f"以页面草稿 {draft_ceiling}%"
                     + ("（与当前正式值相同）" if draft_ceiling == ctx.facts["ceiling"] else "")) \
                if has_draft else f"以当前正式值 {draft_ceiling}%"
            current = await ctx.call_tool("pricing_lab.read_rule",
                                          {"id": ctx.object_ref["id"]})
            return ctx.propose(
                operation="pricing_lab.save_ceiling",
                payload={"ceiling": draft_ceiling},
                target={"type": ctx.object_ref["type"], "id": ctx.object_ref["id"],
                        "version": ctx.object_ref["version"]},
                display=f"折扣上限建议：{current['ceiling']}% → {draft_ceiling}%"
                        f"（基于受理时规则 v{ctx.object_ref['version']}，{basis}；"
                        f"{'草稿未保存，' if has_draft else ''}须人工确认后写入）")
        raise DomainError("未注册的领域场景", 404)

    async def plan_remote_write(self, tx, actor: str, operation: str, target: dict, payload: dict) -> dict:
        if operation != "pricing_lab.push_price_order" or target.get("type") != "pricing_lab.quote" or set(payload) != {"order", "local_task_id"}:
            raise DomainError("调价推送候选不符合领域规则")
        task_id = payload["local_task_id"]
        if not isinstance(task_id, str) or len(task_id) != 32 or any(ch not in "0123456789abcdef" for ch in task_id):
            raise DomainError("调价任务标识无效")
        quote = quote_view(await get_row(tx, target["id"], target["version"], lock=True))
        order = {key: quote[key] for key in ("id", "version", "channel", "base_price", "discount", "final_price")}
        if payload["order"] != order:
            raise DomainError("候选与当前正式报价不一致，不能推送", 409)
        # 领域生成的任务身份已冻结在候选中；批准与台账意图同事务保存。
        tx.add(PriceSyncTask(task_id=task_id, owner_id=actor, quote_id=target["id"],
                             quote_version=target["version"], order=order))
        return {"service": "pricing_lab.dealer_sync", "body": {"object": target, "order": order, "local_task_id": task_id}}

    async def remote_write_precondition(self, db, actor: str, context: dict) -> None:
        target = context["target"]
        await get_row(db, target["id"], target["version"])
        task_id = (context.get("action", {}).get("payload") or {}).get("local_task_id")
        task = await db.get(PriceSyncTask, task_id) if task_id else None
        if task is None or task.owner_id != actor or task.quote_id != target["id"] \
                or task.quote_version != target["version"]:
            raise DomainError("批准的调价任务台账不匹配，拒绝发送", 409)

    async def interpret_remote_write(self, actor: str, context: dict) -> dict:
        from foundation.external import ExternalUncertain
        result = (context["envelope"].get("result") or {})
        target, payload = context["target"], context["payload"]
        if not isinstance(result, dict):
            raise ExternalUncertain("调价回执格式无法核验，保留待核对")
        if result.get("object_id") != target["id"] or str(result.get("version")) != str(target["version"]) \
                or result.get("order") != payload["order"] or not isinstance(result.get("receipt_id"), str) \
                or not result["receipt_id"].strip():
            raise ExternalUncertain("调价回执对象、版本或内容不一致，保留待核对")
        task_id = result.get("local_task_id")
        if task_id != payload["local_task_id"]:
            raise ExternalUncertain("调价回执与批准任务身份不一致，保留待核对")
        tx = context["tx"]
        task = await tx.get(PriceSyncTask, task_id)
        if task is None or task.owner_id != actor or task.quote_id != target["id"] or task.order != payload["order"]:
            raise ExternalUncertain("调价回执与批准台账不一致，保留待核对")
        task.receipt = result
        return {"display": f"调价单 {target['id']} 已获远端回执 {result['receipt_id']}（合成替身）",
                "receipt": result}

    async def apply(self, db, actor: str, operation: str, target: dict, payload: dict) -> dict:
        if operation == "pricing_lab.save_ceiling" \
                and target["type"] == "pricing_lab.discount_rule":
            # CF-WO-007：与页面直存共用同一 save_ceiling（领域校验+行权限+版本前提）
            if set(payload) != {"ceiling"}:
                raise DomainError("上限候选字段不符合领域规则")
            return await save_ceiling(db, actor, target["id"], target["version"],
                                      payload["ceiling"])
        if operation == "pricing_lab.save_discount" and target["type"] == "pricing_lab.quote":
            if set(payload) != {"discount"}:
                raise DomainError("折扣候选字段不符合领域规则")
            discount = discount_value(payload["discount"])
            row = await get_row(db, target["id"], None, lock=True)
            result = await db.execute(
                update(Quote)
                .where(Quote.id == target["id"], Quote.revision == int(target["version"]))
                .values(discount=discount, revision=Quote.revision + 1))
            if result.rowcount != 1:
                raise DomainError("报价已被更新，候选基于旧版本，不能覆盖新事实", 409)
            await db.refresh(row)
            if not margin_ok(row):
                # 同一事务内的领域终检失败 → 回滚（raise 使公共层回滚整个确认事务）
                raise DomainError("保存后毛利低于成本线，领域规则拒绝本次保存")
            return quote_view(row)
        raise DomainError("候选操作或对象不符合领域规则")

    async def page_direct(self, db, actor: str, operation: str, payload: dict) -> dict:
        """普通页面操作。save_discount/save_ceiling 未声明 direct，公共层已在路由处拒绝。"""
        if operation == "pricing_lab.mark_reviewed":
            if set(payload) != {"id", "version"}:
                raise DomainError("复核标记只接受 id/version 字段，无权字段被拒绝")
            row = await get_row(db, str(payload["id"]), str(payload["version"]), lock=True)
            if row.status != "draft":
                raise DomainError("只有草稿报价可以标记为已复核")
            row.status = "reviewed"
            row.revision += 1
            await db.flush()
            return quote_view(row)
        if operation == "pricing_lab.create_rule":
            # CF-WO-007 受限写辅助：新增——归属由服务端身份确定，不接受自报 owner/版本
            if set(payload) != {"channel", "ceiling"}:
                raise DomainError("新增规则只接受 channel/ceiling 字段，无权字段被拒绝")
            return await create_rule(db, actor, payload["channel"], payload["ceiling"])
        if operation == "pricing_lab.adjust_ceiling":
            # CF-WO-007 受限写辅助：更新——与 AI 确认候选共用同一 save_ceiling
            if set(payload) != {"id", "version", "ceiling"}:
                raise DomainError("上限调整只接受 id/version/ceiling 字段，无权字段被拒绝")
            return await save_ceiling(db, actor, str(payload["id"]),
                                      str(payload["version"]), payload["ceiling"])
        if operation == "pricing_lab.delete_rule":
            # CF-WO-007 受限写辅助：删除——业务前提与行权限、版本前提同事务生效
            if set(payload) != {"id", "version"}:
                raise DomainError("规则删除只接受 id/version 字段，无权字段被拒绝")
            return await delete_rule(db, actor, str(payload["id"]), str(payload["version"]))
        if operation == "pricing_lab.save_discount":
            raise DomainError("折扣调整须经人工确认后保存，不支持页面直接写入")
        raise DomainError("未知页面操作")


def make_domain():
    return PricingLabDomain()
