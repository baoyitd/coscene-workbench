"""实例装配：同一套公共宿主 + 后端工厂，按服务端配置装配一个领域实例。

- 实例身份、领域包与 PostgreSQL 逻辑库由服务端配置决定；首次使用时在库中登记
  绑定，配置把实例指向已绑定另一实例的库时拒绝启动。
- 公共层提供：登录/身份、会话与消息权威、页面桥接与请求快照、场景注册与运行、
  人工确认动作与同库事务、事件留痕、按声明的数据辅助。
- 领域包提供：业务表与迁移、数据读取、专业规则与授权、场景计算、普通直存与
  确认后的正式保存。公共核心不包含任何领域业务字段分支。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, inspect as sa_inspect, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from . import CONTRACT
from .actions import (ActionConflict, ActionInfraFailed, ActionNotFound, ActionRecord,
                      ActionStale, ActionValidationFailed, AuditRow, ConfirmationGate,
                      ControlledSession, ControlledTx, DomainCommitNotAllowed,
                      DomainRollbackNotAllowed)
from .contracts import (ContractError, DomainError, InstanceConfig, load_domain,
                        resolve_services)
from .data import (Account, Amendment, Conversation, DataScope, Decision, Message,
                   PageRunCreate, QuerySpec, Run, RunCreate, SessionCreate,
                   SessionRename, scoped_query)
from .external import (ExternalAdapter, ExternalCall, ExternalQueryFailed,
                       ExternalRejected, ExternalUncertain, call_view, payload_hash)
from .identity import attach_identity
from .migrator import bootstrap_binding, check_existing_binding, run_migrations
from .models import (ContextOverBudget, ModelUnavailable, build_chat_model,
                     chat_completion, count_tokens, get_model_resource,
                     require_route_shape, resolve_models)
from .routing import (ROUTE_SCENE_ID, build_menu, current_request_message,
                      history_message_view, parse_route_response, system_message,
                      validate_selection)
from .assistant import (ASSIST_SCENE_ID, SELECT_SCENE_SPEC, SELECT_SCENE_TOOL,
                        assist_available, assist_system_message,
                        validate_assist_answer)
from .safety import safe_error_detail, safe_error_text, sanitize_value

# CF-WO-003 W02：简化历史预算——按消息条数与内容字符数双上限选取。
# 这是明确记录的会话级简化规则，**不是真实模型 token 容量**，不做 token 计数；
# 按实际模型容量裁剪与显式引用优先是后续 V1 事项。
HISTORY_MAX_MESSAGES = 20
HISTORY_MAX_CHARS = 8000
# CF-WO-004 R2-01：页面活动中"业务已保存、后续未完成"继续终态的保留条数
# （首版简化历史边界；在途与成功最近列表的规则不变）
UNFINISHED_LIMIT = 20
HERE = Path(__file__).resolve().parent
# CF-WO-006 R2-02：声明模型的场景在受理期为其 Agent 角色说明/工具定义预留的
# 固定内容估算（近似 token；执行期每轮预算闸按真实计数为权威）
AGENT_FIXED_RESERVE = 400


class StaleDraftRejection(HTTPException):
    """CF-WO-013 W02：草稿基准版本与当前正式版本不一致的受理拒绝（旧草稿）。

    `detail` 保留动态版本号等定位细节（受理 API 同步响应、步骤 error 与
    审计 diagnostic 照常使用）；`safe_detail` 是宿主固定文案（不含版本号等
    动态内容），供模型选择场景后的运行级用户可见错误使用——正常运行读取
    可见原因与下一步（012-F05），且可如实标记 detail_safe（派生撤权时定位
    仍可用）；不改变遮蔽、脱敏、失败即停与人工确认语义。
    """

    safe_detail = ("草稿基于旧版本，请先在页面上核对最新数据后再提交；"
                   "本次未形成候选，正式业务数据未修改")


def identity() -> str:
    return uuid4().hex


def make_history_allowance(domain, db, actor: str):
    """R2-01：领域历史规则的按请求缓存判定（模块级，供宿主与 SceneContext
    共用）；领域未实现 `history_access` 时全部允许（草案兼容）。"""
    checker = getattr(domain, "history_access", None)
    cache: dict = {}

    async def allowed(page_id: str, object_type: str | None, object_id: str | None) -> bool:
        if checker is None:
            return True
        key = (page_id, object_type, object_id)
        if key not in cache:
            ref = {"page_id": page_id,
                   "object": ({"type": object_type, "id": object_id}
                              if object_type else None)}
            cache[key] = bool(await checker(db, actor, ref))
        return cache[key]

    return allowed


async def run_derived_denied(db, allowed, snapshot: dict,
                             found: dict | None = None) -> bool:
    """R4-01（F11）：统一的派生撤权判定（现行授权）。

    覆盖该运行实际记录的冻结显式引用（references/route_references）与受理
    时已选历史来源（history_ids）；**不能**因某个被撤权来源已从候选消息
    中过滤或当前预算没选到它，就把来源缺失当作有权——来源消息缺失或无法
    确认时保守按撤权处理。供历史选择、显式引用校验与读取遮蔽共用。
    """
    for key in ("references", "route_references"):
        for item in snapshot.get(key) or []:
            origin = item.get("origin") or {}
            obj = origin.get("object") or {}
            if not await allowed(item.get("page_id"), obj.get("type"),
                                 obj.get("id")):
                return True
    history_ids = snapshot.get("history_ids") or []
    if history_ids:
        if found is None:
            rows = (await db.execute(
                select(Message).where(Message.id.in_(history_ids)))).scalars().all()
            found = {row.id: row for row in rows}
        for message_id in history_ids:
            source = found.get(message_id)
            if source is None:
                return True  # 来源无法确认 → 保守按撤权
            if not await allowed(source.page_id, source.object_type,
                                 source.object_id):
                return True
    # CF-WO-011 R2（F04）：助手/Agent 工具调用**实际读取的对象**同样是派生
    # 来源——获准读取后又被撤权时，其派生内容（回答、运行结果、工具输出）
    # 不得继续提供给用户或模型；来源缺失/无法确认时保守按撤权
    for item in snapshot.get("tool_sources") or []:
        if not isinstance(item, dict) or not item.get("type") or not item.get("id"):
            return True
        if not await allowed(None, item.get("type"), item.get("id")):
            return True
    return False


def collect_tool_sources(steps: list[dict]) -> list[dict]:
    """CF-WO-011 R2（F04）：从步骤记录汇总本次运行工具调用实际读取的对象
    来源（随运行快照持久化，供读取遮蔽与历史/模型发送的派生撤权判定）。"""
    seen: dict[tuple, dict] = {}
    for step in steps:
        if not isinstance(step, dict):
            continue
        for item in step.get("sources") or []:
            if (isinstance(item, dict) and isinstance(item.get("type"), str)
                    and isinstance(item.get("id"), str)):
                seen[(item["type"], item["id"])] = {"type": item["type"],
                                                    "id": item["id"]}
    return list(seen.values())


async def conversation_derived_tainted(domain, db, actor: str,
                                       conversation_id: str) -> set[str]:
    """R5-01（F12）：同一会话内按统一现行授权判定的派生撤权运行集合。

    种子：冻结引用或已选历史来源被撤权/无法确认（R4-01 同函数）。
    传播：某运行的已选历史来源本身是**派生撤权运行的助手消息**时同样
    撤权——连续对话中"用了上一条派生回答的回答"不能因为最早来源已被
    容量裁剪退出输入就当作有权。只使用本会话已持久化消息/运行记录，
    不做语义识别或跨系统血缘。
    """
    allowed = make_history_allowance(domain, db, actor)
    messages = (await db.execute(
        select(Message).where(Message.conversation_id == conversation_id)
        .order_by(Message.seq))).scalars().all()
    run_ids = {row.run_id for row in messages if row.run_id}
    if not run_ids:
        return set()
    runs = (await db.execute(
        select(Run).where(Run.id.in_(run_ids)))).scalars().all()
    all_ids = {message_id for run in runs
               for message_id in (run.snapshot or {}).get("history_ids") or []}
    found = {row.id: row for row in (await db.execute(
        select(Message).where(Message.id.in_(all_ids)))).scalars().all()} \
        if all_ids else {}
    assistant_run_by_message: dict[str, str] = {}
    for row in [*messages, *found.values()]:
        if row.role == "assistant" and row.run_id:
            assistant_run_by_message.setdefault(row.id, row.run_id)
    tainted: set[str] = set()
    for run in runs:
        if await run_derived_denied(db, allowed, run.snapshot or {}, found):
            tainted.add(run.id)
    # 链式传播（迭代至收敛；会话规模内有限步）
    changed = True
    while changed:
        changed = False
        for run in runs:
            if run.id in tainted:
                continue
            for message_id in (run.snapshot or {}).get("history_ids") or []:
                source_run = assistant_run_by_message.get(message_id)
                if source_run and source_run in tainted:
                    tainted.add(run.id)
                    changed = True
                    break
    return tainted


def message_view(row: Message, page_label: str | None = None) -> dict:
    """消息的只读视图。

    CF-WO-003 W02：附带结构化来源 `origin`（页面、对象类型/ID——无对象时为
    None、所属运行），用户与助手消息都可辨认来源；平铺字段保留兼容。
    """
    return {"id": row.id, "seq": row.seq, "run_id": row.run_id, "role": row.role,
            "content": row.content, "page_id": row.page_id,
            "object_type": row.object_type, "object_id": row.object_id,
            "origin": {"page_id": row.page_id,
                       "page_label": page_label or row.page_id,
                       "object": ({"type": row.object_type, "id": row.object_id}
                                  if row.object_type else None),
                       "run_id": row.run_id}}


def action_view(record: ActionRecord) -> dict:
    return {"id": record.id, "status": record.status, "decision": record.decision,
            "operation": record.operation, "target": record.target, "display": record.display,
            "payload": record.payload,  # 冻结候选只读视图，确认不接受替换
            "receipt": record.receipt, "error": record.error, "run_id": record.run_id,
            "decided_by": record.decided_by,
            "decided_at": record.decided_at.isoformat() if record.decided_at else None,
            "amended_from": record.amended_from, "amended_to": record.amended_to}


def masked_action_view(record: ActionRecord) -> dict:
    """CF-WO-011 R3（F06）：候选**实际来源**（引用/历史/工具读取对象）被撤权
    或无法确认时的保守动作视图——遮蔽候选内容（payload/display/receipt），
    保留状态与非敏感定位（id/状态/操作/目标）；恢复授权后随读取还原。"""
    return {"id": record.id, "status": record.status, "decision": record.decision,
            "operation": record.operation, "target": record.target,
            "display": "【该候选内容已按来源对象现行授权遮蔽，恢复权限后可见】",
            "payload": {"masked": True}, "receipt": None, "error": record.error,
            "run_id": record.run_id, "masked": True}


def run_view(run: Run, action: ActionRecord | None,
             calls: list[ExternalCall] | None = None) -> dict:
    return {"id": run.id, "conversation_id": run.conversation_id, "page_id": run.page_id,
            "scene_id": run.scene_id, "prompt": run.prompt, "request_seq": run.request_seq,
            "snapshot": run.snapshot, "facts": run.facts, "history_cut": run.history_cut,
            "status": run.status, "result": run.result, "steps": run.steps, "error": run.error,
            "continuation": run.continuation,
            "created_at": run.created_at.isoformat() if run.created_at else None,
            # CF-WO-005：本地调用记录（含已保存任务编号）随运行下发；客户端不能替换
            "external_calls": [call_view(call) for call in (calls or [])],
            "action": None if action is None else action_view(action)}


class SceneContext:
    """运行期交给领域场景的可信上下文。

    只提供：可信身份/实例、原页面与对象快照、受理时固定的事实与历史截点、声明
    允许的只读/计算步骤调用，以及"提出候选"。它不包含确认、动作改写或任何正式
    写入入口；正式写入只能经公共动作 + 人工确认 + 领域 apply 完成。
    """

    def __init__(self, *, instance_id: str, actor: str, run_id: str, scene_id: str,
                 snapshot: dict, facts: dict, history: list, prompt: str,
                 manifest, domain, steps: list, sessions, external_executor=None,
                 nl_params: dict | None = None, model_resources: dict | None = None,
                 references: list | None = None,
                 foundation_tools: list | None = None,
                 assist_reply: str | None = None, tool_session=None, amendment=False):
        self.instance_id = instance_id
        self.actor = actor
        self.run_id = run_id
        self.scene_id = scene_id
        self.snapshot = deepcopy(snapshot)
        self.facts = deepcopy(facts)
        self.history = deepcopy(history)
        # CF-WO-003 W02：受理时固定的历史选择说明（预算、选入/截断计数）。
        # 简化预算按消息数/字符数，不是真实模型 token；旧运行无该字段时为空 dict。
        self.history_meta = deepcopy(snapshot.get("history_meta") or {})
        self.prompt = prompt
        self.page = snapshot["page_id"]
        self.object_ref = snapshot.get("object")
        self.draft = snapshot.get("draft") or {}
        self.draft_is_unsaved = bool(snapshot.get("draft"))
        # CF-WO-006：受控自然语言选择下发给场景的受控参数（服务端已按白名单校验）
        self.nl_params = dict(nl_params or {})
        # CF-WO-011 R1（F02）：助手选择本场景时模型给出的说明原文（**未经核验的
        # 模型表述**，仅作为领域一致性校验的输入与运行证据；不得当作业务事实）
        self.assist_reply = str(assist_reply or "") or None
        # CF-WO-006 R1-02：受理时冻结并经执行期现行授权复核的显式引用（仅供模型输入）
        self.references = deepcopy(references or [])
        self._model_resources = model_resources or {}
        self._manifest = manifest
        self._domain = domain
        self._steps = steps
        self._sessions = sessions
        self._tool_session = tool_session
        self._amendment = amendment
        self.is_amendment = amendment  # 供领域如实标识输入来源，不改变形成路径
        self._external_executor = external_executor
        # CF-WO-011 R2（F04）：本次运行工具调用实际读取的对象来源（撤权复核用）
        self._tool_sources: list[dict] = []
        if foundation_tools is not None:
            # CF-WO-011：公共入口（工作助手）的工具集来自页面 assistant_tools 声明，
            # 不经领域场景查找；外部服务不对公共入口开放
            self.declared_tools = list(foundation_tools)
            self.declared_external = []
        else:
            scene = {s.id: s for s in manifest.scenes}[scene_id]
            self.declared_tools = list(scene.tools)
            # CF-WO-005：场景声明允许使用的外部服务（读取/计算）；
            # 远端正式变更永远不在场景能力内（必须经候选 + 人工确认）
            self.declared_external = list(getattr(scene, "external", []) or [])

    def capabilities(self) -> dict:
        """本次场景可使用的能力（供检查断言不含确认/正式写入）。"""
        return {
            "scene_id": self.scene_id,
            "tools": self.declared_tools,
            "external": self.declared_external,
            "actions": ["propose_candidate"],
            "excluded": ["confirm_action", "reject_action", "direct_formal_write"],
        }

    async def call_external(self, service_id: str, payload: dict, *,
                            call_key: str = "main",
                            on_complete: dict | None = None) -> dict:
        """CF-WO-005：调用清单登记的外部服务（同步读取/计算或异步任务受理）。

        调用身份、原运行/用户/页面/对象、效果与请求摘要在提交前持久化；
        发送只发生一次——同一槽位重复发起被防重约束明确拒绝。返回同步核验
        结果或异步受理（含任务编号）；结果的业务核验由领域场景代码负责。
        失败分类：ExternalRejected=远端明确失败（未发生）；
        ExternalUncertain=结果不明（待核对，不自动重发）。
        """
        if self._amendment:
            raise DomainError("修订场景不允许调用外部服务")
        if self._external_executor is None:
            raise DomainError("本装配未提供外部服务配套")
        declaration = {service.id: service
                       for service in self._manifest.external_services}.get(service_id)
        if declaration is None or service_id not in self.declared_external:
            raise DomainError(f"场景未声明该外部服务: {service_id}")
        if declaration.effect == "formal_change":
            raise DomainError("远端正式变更必须经候选与人工确认，场景不能直接提交")
        if on_complete is not None and declaration.mode != "async":
            raise DomainError("结果处理器只适用于异步任务服务")
        step = {"external": service_id, "mode": declaration.mode, "call_key": call_key,
                "status": "running", "input": sanitize_value(payload, 400)}
        self._steps.append(step)
        try:
            outcome = await self._external_executor(self, service_id, payload,
                                                 call_key=call_key,
                                                 on_complete=on_complete)
        except (ExternalRejected, ExternalUncertain) as exc:
            step["status"] = "needs_review" if isinstance(exc, ExternalUncertain) else "failed"
            step["error"] = safe_error_detail(exc, 300)
            step["call_status"] = (getattr(exc, "receipt", None) or {}).get("call_status")
            raise
        except Exception as exc:
            step["status"] = "failed"
            step["error"] = safe_error_detail(exc, 300)
            # CF-WO-012 R1（F02）：宿主固定安全文案可保留；领域/远端错误文本
            # 可能引用来源内容，派生撤权时随读取遮蔽
            step["error_safe"] = bool(getattr(exc, "detail_safe", False))
            raise
        step["status"] = "succeeded"
        step["output"] = sanitize_value(outcome, 400)
        return outcome

    async def run_agent(self, role_id: str, run_input: dict) -> dict:
        """CF-WO-004：以已声明角色调用标准 Agent（真实框架 + 本地确定性替身）。

        角色经领域清单声明（说明与允许工具），其允许工具必须同时属于本场景
        声明的工具集；工具经 `call_tool` 走领域处理器与步骤记录，模型侧没有
        确认或正式写入入口。次数上限、未知工具与执行失败都由 Agent 配套明确
        抛出，场景在本调用处得到失败（不会拿到伪成功结果）。
        """
        if self._amendment:
            raise DomainError("修订场景不允许调用模型或 Agent")
        from .agents import run_role_agent, tool_model_spec

        declaration = {role.id: role for role in self._manifest.agents}.get(role_id)
        if declaration is None:
            raise DomainError(f"未注册的角色: {role_id}")
        if not isinstance(run_input, dict):
            raise DomainError("Agent 输入必须是对象")
        # 计划内每个工具必须同时属于角色声明与场景声明（双重收窄）；
        # 未知或不允许的工具明确拒绝，不静默继续
        for item in run_input.get("tool_calls") or []:
            name = item.get("tool")
            if name not in declaration.tools:
                raise DomainError(f"计划调用了角色未声明的工具: {name}")
            if name not in self.declared_tools:
                raise DomainError(f"计划调用了场景未声明的工具: {name}")
        # CF-WO-004 R1-03：实际绑定给模型的工具集 = 场景声明 ∩ 角色允许集
        # （角色拥有的其他工具不向模型提供）；执行端 call_tool 的授权检查保留
        effective_tools = [tool for tool in declaration.tools
                           if tool in self.declared_tools]
        record = {"agent": role_id, "status": "running",
                  "input": sanitize_value(run_input.get("goal_input") or run_input, 400)}
        self._steps.append(record)
        sources_before = len(self._tool_sources)  # CF-WO-011 R2（F04）
        # CF-WO-006：角色声明模型资源时使用公共模型接口（ChatOpenAI 协议适配 →
        # 服务端可信端点，实际请求可在替身侧捕获）；未声明角色保持本机确定性
        # 替身路径（既有合成行为，不联网）。模型未配置/不可用/协议失败在此明确
        # 抛出（ModelUnavailable/ModelProtocolError），不影响无关功能。
        model_name = declaration.model
        chat_model = None
        from .agents import AGENT_MODEL_NOTE
        model_note = AGENT_MODEL_NOTE
        if model_name:
            resource = get_model_resource(self._model_resources, model_name,
                                          purpose=f"角色 {role_id}")
            # R1-02：输出预留即 max_tokens；每轮请求预算闸在 run_role_agent 内包上
            chat_model = build_chat_model(resource,
                                          max_tokens=resource.output_reserve)
            # CF-WO-009 W02：使用实际配置的协议模型时按中性“模型资源”表述——
            # 不无条件声称替身或非真实模型；是否真实以服务端可信配置为准
            model_note = (f"模型资源（{resource.model} @ {resource.base_url}，"
                          f"{resource.protocol}）")
            # R1-01：实际组装模型请求前按现行领域规则复核当前对象与每条显式引用；
            # 已撤权内容不发送模型（当前对象/引用无权时明确失败，不改指其他对象）
            await self._recheck_model_authorization()
        try:
            result = await run_role_agent(
                role_id=role_id, instructions=declaration.instructions,
                tool_names=effective_tools,
                call_tool=self.call_tool, run_input=run_input,
                chat_model=chat_model, model_note=model_note,
                history=self.history, references=self.references,
                resource=resource if model_name else None,
                pre_send=self._assert_model_authorization if model_name else None,
                tool_specs={tool.id: tool_model_spec(tool)
                            for tool in self._manifest.tools
                            if tool.id in effective_tools})
        except Exception as exc:
            record["status"] = "failed"
            record["error"] = safe_error_detail(exc, 300)
            # CF-WO-012 R1（F02）：错误文本安全性标记（见 call_tool 同名字段）
            record["error_safe"] = bool(getattr(exc, "detail_safe", False))
            # CF-WO-012 W03：分类失败的原始摘要（已脱敏）随步骤留痕供维护者定位
            if getattr(exc, "diagnostic", None):
                record["diagnostic"] = exc.diagnostic
            raise
        record["status"] = "succeeded"
        record["tool_results"] = sanitize_value(result.get("tool_results", {}), 400)
        # CF-WO-011 R2（F04）：本 Agent 期间工具实际读取的来源（撤权后遮蔽
        # 工具结果摘要与派生回应）
        agent_sources = self._tool_sources[sources_before:]
        if agent_sources:
            record["sources"] = sanitize_value(agent_sources)
        if result.get("history_trim") and result["history_trim"].get("truncated"):
            # R2-02：本次实际使用的预算与裁剪情况随运行记录对用户可见
            record["history_trim"] = result["history_trim"]
        self._steps.append({"agent_model": model_note, "role": role_id})
        return result

    async def _recheck_model_authorization(self) -> None:
        """R1-01/R2-03：模型调用前的现行授权复核（当前对象 + 显式引用 + 历史）。

        每次实际向模型发送前核验（含路由等待结束进入 Agent 的时刻）：对象或
        引用不再获准时明确停止（不改指其他对象）；历史片段按现行规则剔除并
        记录遮蔽计数（领域未实现 history_access 时按契约默认允许）。
        """
        checker = getattr(self._domain, "history_access", None)
        if checker is None:
            return
        async with self._sessions() as db:
            if self.object_ref:
                ref = {"page_id": self.page,
                       "object": {"type": self.object_ref["type"],
                                  "id": self.object_ref["id"]}}
                if not await checker(db, self.actor, ref):
                    raise DomainError(
                        "受理后当前对象的访问已被领域规则限制：模型请求未发送；"
                        "请核对最新权限后重新发起（未改指其他对象）", 403, detail_safe=True)
            for item in self.references:
                origin = item.get("origin") or {}
                obj = origin.get("object") or {}
                ref = {"page_id": item.get("page_id") or self.page,
                       "object": {"type": obj.get("type"), "id": obj.get("id")}
                                if obj.get("type") else None}
                if not await checker(db, self.actor, ref):
                    raise DomainError(
                        "受理后显式引用的内容已被领域规则限制：模型请求未发送；"
                        "请移除该引用后重新提交", 403, detail_safe=True)
            kept = []
            masked = 0
            for view in self.history:
                ref = {"page_id": view.get("page_id") or self.page,
                       "object": ({"type": view["object_type"], "id": view["object_id"]}
                                  if view.get("object_type") else None)}
                if await checker(db, self.actor, ref):
                    kept.append(view)
                else:
                    masked += 1
            # R3-01（F09）：已遮蔽的派生助手消息同样从 Agent 历史剔除
            tainted = await self._derived_tainted(db, checker, kept)
            kept = [view for view in kept
                    if not (view.get("role") == "assistant"
                            and view.get("run_id") in tainted)]
            if masked or tainted:
                self.history = kept
                self._steps.append({"agent_history_recheck": {
                    "masked_before_model_call": masked,
                    "derived_tainted_runs": len(tainted),
                    "rule": "execution_time_domain_access"}})

    async def _derived_tainted(self, db, checker, views: list[dict]) -> set[str]:
        """R3-01/R4-01/R5-01：history 视图集合中派生撤权的运行集合——与选择/
        引用/读取遮蔽共用会话级链式判定（冻结引用、已选历史来源及其链式派生；
        来源缺失或无法确认时保守按撤权）。checker 参数保留以兼容既有调用。"""
        run = await db.get(Run, self.run_id)
        conversation_id = run.conversation_id if run is not None else None
        if conversation_id is None:
            return set()
        return await conversation_derived_tainted(self._domain, db, self.actor,
                                                  conversation_id)

    async def _assert_model_authorization(self) -> None:
        """R3-01（F10）：每轮实际模型发送前的现行授权断言。

        Agent 工具回合之间发生撤权时，明确停止后续模型请求并提示重新发起
        （已发送的请求不承诺撤回；不做静默过滤或自动恢复）。
        """
        checker = getattr(self._domain, "history_access", None)
        if checker is None:
            return
        async with self._sessions() as db:
            if self.object_ref:
                ref = {"page_id": self.page,
                       "object": {"type": self.object_ref["type"],
                                  "id": self.object_ref["id"]}}
                if not await checker(db, self.actor, ref):
                    raise DomainError(
                        "模型等待期间当前对象的访问已被领域规则限制：已停止后续"
                        "模型请求，请核对权限后重新发起", 403, detail_safe=True)
            for item in self.references:
                origin = item.get("origin") or {}
                obj = origin.get("object") or {}
                ref = {"page_id": item.get("page_id") or self.page,
                       "object": ({"type": obj.get("type"), "id": obj.get("id")}
                                  if obj.get("type") else None)}
                if not await checker(db, self.actor, ref):
                    raise DomainError(
                        "模型等待期间显式引用的访问已被领域规则限制：已停止后续"
                        "模型请求，请核对权限后重新发起", 403, detail_safe=True)
            for view in self.history:
                ref = {"page_id": view.get("page_id") or self.page,
                       "object": ({"type": view["object_type"], "id": view["object_id"]}
                                  if view.get("object_type") else None)}
                if not await checker(db, self.actor, ref):
                    raise DomainError(
                        "模型等待期间历史来源的访问已被领域规则限制：已停止后续"
                        "模型请求，请核对权限后重新发起", 403, detail_safe=True)
            # CF-WO-011 R2（F04）：工具结果与下一次模型发送之间发生撤权时，
            # 不得把已读取来源的内容继续发给模型——明确停止并提示重新发起
            for source in self._tool_sources:
                ref = {"page_id": self.page,
                       "object": {"type": source["type"], "id": source["id"]}}
                if not await checker(db, self.actor, ref):
                    raise DomainError(
                        "模型等待期间工具读取的来源对象已被领域规则限制：已停止后续"
                        "模型请求，请核对权限后重新发起", 403, detail_safe=True)

    async def call_tool(self, tool_id: str, payload: dict) -> dict:
        """调用清单中已注册且本场景声明允许的只读/计算步骤。

        任一步失败记录状态并抛出；场景代码不会继续拿到失败输出。
        """
        declaration = {tool.id: tool for tool in self._manifest.tools}.get(tool_id)
        if declaration is None or tool_id not in self.declared_tools:
            raise DomainError(f"场景未声明该步骤: {tool_id}")
        handler = self._domain.tools[tool_id]
        # R2-05：步骤遥测（input/output）入步骤记录与审计前统一脱敏
        record = {"tool": tool_id, "effect": declaration.effect, "status": "running",
                  "input": sanitize_value(payload)}
        self._steps.append(record)
        try:
            if self._tool_session is not None:
                value = await handler(self._tool_session, self.actor, payload)
            else:
                async with self._sessions() as db:
                    value = await handler(db, self.actor, payload)
        except Exception as exc:
            record["status"] = "failed"
            record["error"] = safe_error_detail(exc, 300)
            # CF-WO-012 W03：分类失败的原始摘要（已脱敏）随步骤留痕供维护者定位
            if getattr(exc, "diagnostic", None):
                record["diagnostic"] = exc.diagnostic
            raise
        # CF-WO-011 R2（F04）：领域工具经保留键 `_sources` 报告本次实际读取的
        # 对象来源（宿主取出后不向调用方/模型透传）；来源随步骤记录并累计到
        # 本次运行，供撤权后的读取遮蔽与模型发送复核
        sources: list[dict] = []
        if isinstance(value, dict) and "_sources" in value:
            value = dict(value)
            raw = value.pop("_sources")
            if isinstance(raw, list):
                for item in raw:
                    if (isinstance(item, dict) and isinstance(item.get("type"), str)
                            and isinstance(item.get("id"), str)):
                        sources.append({"type": item["type"], "id": item["id"]})
        if sources:
            record["sources"] = sanitize_value(sources)
            known = {(s["type"], s["id"]) for s in self._tool_sources}
            for source in sources:
                if (source["type"], source["id"]) not in known:
                    self._tool_sources.append(source)
                    known.add((source["type"], source["id"]))
        record["status"] = "succeeded"
        record["output"] = sanitize_value(value if isinstance(value, dict) else {"value": value})
        return value if isinstance(value, dict) else {"value": value}

    def propose(self, *, operation: str, payload: dict, display: str,
                target: dict | None = None,
                continuation: dict | None = None) -> dict:
        """返回候选描述；真正冻结入库由公共运行处理器完成。

        `continuation`（可选，CF-WO-004）：显式注册的确认后继续边界，形如
        {"handler": 领域处理器标识, "input": 可序列化输入}；公共层在同一事务
        保存后继续所需的标识、领域包版本与输入，确认后驱动已注册处理器。
        """
        candidate_target = dict(target or self.object_ref or {})
        return {"kind": "proposal", "operation": operation, "target": candidate_target,
                "payload": payload, "display": display, "continuation": continuation}

    def value(self, *, display: str, value: dict | None = None) -> dict:
        return {"kind": "value", "display": display, "value": value or {}}

    def clarify(self, *, display: str, value: dict | None = None) -> dict:
        """CF-WO-011 R1（F02）：领域判定意图冲突/信息不足时的明确说明结果。

        不产生候选、不产生任何正式写入；运行以 succeeded 结束并向用户展示领域
        给出的说明（与路由补问同类：属于同会话可继续的对话）。"""
        return {"kind": "clarify", "display": display, "value": value or {}}


def create_instance_app(instance: InstanceConfig, package_root: Path, database_url: str,
                        *, frontend_dir: Path | None = None,
                        synthetic_users: dict[str, str] | None = None) -> FastAPI:
    if not database_url.startswith("postgresql+psycopg://"):
        raise ValueError("产品实例只支持独立 PostgreSQL（V1 不支持 SQLite）")
    manifest, domain = load_domain(package_root)
    # CF-WO-005：装配期解析可信外部服务地址（缺失或非法即拒绝装配，不启动）
    resolved_services = resolve_services(manifest, instance)
    external_adapter = ExternalAdapter(resolved_services)
    # CF-WO-006：装配期解析可信模型资源（未配置端点的资源不进入集合——使用时
    # 明确失败为"模型未配置"，装配与其他功能不受影响；地址形态非法则拒绝装配）
    model_resources = resolve_models(instance)
    pages = {page.id: page for page in manifest.pages}
    scenes = {scene.id: scene for scene in manifest.scenes}
    operations = {op.id: op for op in manifest.operations}
    for table in domain.metadata.tables.values():
        if table.name.startswith("foundation_"):
            raise ContractError(f"领域表不能使用公共命名空间: {table.name}")
    synthetic_users = synthetic_users or {}
    engine = create_async_engine(database_url, pool_pre_ping=True)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    # 受控会话工厂：领域处理器拿到的句柄禁止提交/回滚（同库确认事务由公共层提交）
    controlled = async_sessionmaker(engine, class_=ControlledSession, expire_on_commit=False)
    gate = ConfirmationGate(controlled, instance.id)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            # F04/R2-02：任何迁移/初始化写入之前确定库归属——错绑快速拒绝；
            # 未绑定库在串行保护下核验空库/不完整初始化并登记唯一绑定；
            # 未绑定且已有非底座对象的库拒绝接管，不做任何写入。
            await asyncio.to_thread(check_existing_binding, database_url, instance.id,
                                    manifest.id, manifest.version, CONTRACT)
            await asyncio.to_thread(bootstrap_binding, database_url, instance.id,
                                    manifest.id, manifest.version, CONTRACT,
                                    HERE / "migrations", "cf_foundation_alembic_version")
            # 已绑定库的公共命名空间升级（幂等）；新建库在 bootstrap 内已完成
            await asyncio.to_thread(run_migrations, database_url, HERE / "migrations",
                                    "cf_foundation_alembic_version")
            # F04：绑定核验通过后才执行领域命名空间迁移（错绑库不会被写入领域表）
            await asyncio.to_thread(run_migrations, database_url, package_root / "migrations",
                                    f"cf_domain_{manifest.id}_alembic_version")
            async with sessions() as db, db.begin():
                # 上一进程遗留的进行中运行标为 interrupted；已持久化的待确认动作保留可找回
                await db.execute(update(Run).where(Run.status.in_(("accepted", "running")))
                                 .values(status="interrupted",
                                         error="进程重启时该运行未完成；未自动继续"))
                # CF-WO-004 W02：已开始的继续步骤在进程中断时明确标为中断，不盲目
                # 重跑（业务数据已保存，后续未完成可区分）；已确认尚未开始的继续
                # （continuation_ready）按明确规则恢复（见下方启动后调度）
                await db.execute(update(Run).where(Run.status == "continuation_running")
                                 .values(status="continuation_interrupted",
                                         error="进程重启时继续步骤未完成；业务数据已保存，"
                                               "后续未自动重跑"))
            async with sessions() as db, db.begin():
                # CF-WO-005：进程在"发送已开始"（submitting）期间退出——提交是否
                # 到达远端不明：标为待核对，不在重启后当作未发送自动重提。
                # 同步动作仍处于已批准（external_pending）：一同标为待核对，
                # 保留证据提供安全查询入口与人工核对说明。
                stuck = (await db.execute(
                    select(ExternalCall).where(ExternalCall.status == "submitting"))
                ).scalars().all()
                for call in stuck:
                    call.status = "needs_review"
                    call.error = ("进程重启时提交结果不明（是否到达远端未知）；"
                                  "不自动重提，可安全查询原请求/原任务或按文档人工核对")
                    if call.action_id:
                        action = await db.get(ActionRecord, call.action_id)
                        if action is not None and action.status == "external_pending":
                            action.status = "needs_review"
                            action.error = call.error
                    run = await db.get(Run, call.run_id)
                    # 运行可能在同次启动已被标 interrupted（场景中断时的在途提交）：
                    # 其外部结果依然不明，统一按待核对呈现，不自动重提
                    if run is not None and run.status in {"waiting_external", "interrupted"}:
                        run.status = "needs_review"
                        run.error = call.error
                    db.add(AuditRow(instance_id=instance.id, actor=call.owner_id,
                                    run_id=call.run_id, action_id=call.action_id,
                                    event="external_restart_needs_review",
                                    detail={"call": call.id, "request_id": call.request_id}))
                # 非确认路径的 prepared 残留（发送步骤在认领前进程退出）：不动用
                # 重启自动发送（重启只恢复"已批准且未开始"的确认意图），标待核对
                orphan_prepared = (await db.execute(
                    select(ExternalCall).where(ExternalCall.status == "prepared",
                                               ExternalCall.action_id.is_(None)))
                ).scalars().all()
                for call in orphan_prepared:
                    call.status = "needs_review"
                    call.error = ("进程在发送认领前退出，提交是否发生不明；"
                                  "不自动重提，可安全查询或按文档人工核对")
                    db.add(AuditRow(instance_id=instance.id, actor=call.owner_id,
                                    run_id=call.run_id, action_id=None,
                                    event="external_restart_needs_review",
                                    detail={"call": call.id, "request_id": call.request_id}))
                # CF-WO-005 R1-01：编号已可靠保存但原运行在同次中断时退出（窗口：
                # 受理已落库、运行尚未转等待）——这不是"普通代码中断可删除"：
                # 按原编号继续查询，运行恢复为等待远端，未完成事项受删除保护
                for call in ((await db.execute(
                        select(ExternalCall).where(ExternalCall.status == "accepted"))
                ).scalars().all()):
                    run = await db.get(Run, call.run_id)
                    if run is not None and run.status == "interrupted":
                        run.status = "waiting_external"
                        run.error = None
                        db.add(AuditRow(instance_id=instance.id, actor=call.owner_id,
                                        run_id=run.id, action_id=call.action_id,
                                        event="external_restart_recovered_wait",
                                        detail={"call": call.id, "task_id": call.task_id,
                                                "previous_status": "interrupted"}))
            async with sessions() as db, db.begin():
                await domain.seed(db)
            await app.state.ensure_accounts()
            app.state.tasks = set()
            app.state.holds = {}
            app.state.armed_send_holds = set()   # 本机验证屏障：武装下次发送（测试专用）
            # CF-WO-004 W02：已确认但尚未开始的可继续步骤按明确规则恢复
            async with sessions() as db:
                ready_run_ids = (await db.execute(
                    select(Run.id).where(Run.status == "continuation_ready"))).scalars().all()
            for ready_run_id in ready_run_ids:
                schedule_continuation(ready_run_id)
            # CF-WO-005：明确未开始发送的已批准意图（prepared）可按已批准且前提
            # 仍有效的规则启动一次（发送前由领域重新核验本地前提；与其他路径的
            # 发送调度共享原子认领，不重复提交）
            async with sessions() as db:
                prepared_calls = (await db.execute(
                    select(ExternalCall.id, ExternalCall.action_id)
                    .where(ExternalCall.status == "prepared",
                           ExternalCall.action_id.is_not(None)))).all()
            for call_id, _action_id in prepared_calls:
                schedule_external_send(call_id)
            yield
        finally:
            for task in tuple(getattr(app.state, "tasks", ())):
                task.cancel()
            if getattr(app.state, "tasks", None):
                await asyncio.gather(*app.state.tasks, return_exceptions=True)
            await engine.dispose()

    app = FastAPI(title=f"领域工作台实例 {instance.id}", version=CONTRACT, lifespan=lifespan)
    app.state.instance, app.state.manifest, app.state.domain = instance, manifest, domain
    app.state.sessions, app.state.controlled = sessions, controlled
    app.state.gate = gate
    app.state.external_adapter = external_adapter
    app.state.model_resources = model_resources
    active_user, _manager = attach_identity(app, instance_id=instance.id, sessions=sessions,
                                           synthetic_users=synthetic_users)
    # 领域自己的业务读取 API（页面数据加载走领域服务，不走公共旁路）
    app.include_router(domain.router(sessions, active_user), prefix="/api/business")

    @app.exception_handler(DomainError)
    async def domain_error_handler(_request, exc: DomainError):
        # R4-05/L06：领域受理/普通保存的 409/422 等错误响应同样脱敏，
        # 不回显已知密码或凭据完整值，保留可诊断的状态与定位信息。
        return JSONResponse({"detail": safe_error_text(exc.detail, 300)},
                            status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_request, exc: RequestValidationError):
        # R4-05/L06：请求模型校验 422 的 input/字段路径不回显凭据完整值。
        # extra_forbidden 等错误的 input 是多余字段的裸值：结合 loc 末段字段名
        # 判断是否已知敏感字段；其余 input 走结构化脱敏。
        from .safety import _sensitive_key
        errors = []
        for item in exc.errors():
            loc = [str(part) for part in item.get("loc", ())]
            raw_input = item.get("input")
            if loc and _sensitive_key(loc[-1]):
                rendered_input = "【已脱敏:敏感字段】"
            else:
                rendered_input = sanitize_value(raw_input, 200)
            errors.append({
                "type": item.get("type"),
                "loc": loc,
                "msg": safe_error_text(str(item.get("msg", "")), 200),
                "input": rendered_input,
            })
        return JSONResponse({"detail": errors}, status_code=422)

    # ------------------------------------------------------------ 公共目录

    @app.get("/api/health")
    async def health():
        return {"status": "ok", "instance": instance.id, "package": manifest.id,
                "package_version": manifest.version, "contract": CONTRACT,
                "scope": "synthetic-product-slice-1"}

    @app.get("/api/catalog")
    async def catalog():
        return {"instance_id": instance.id, "package_id": manifest.id,
                "package_version": manifest.version, "contract": CONTRACT,
                "name": manifest.name, "theme": manifest.theme,
                # CF-WO-011：工作助手入口可用性（领域声明模型资源）与当前配置状态
                # （只回布尔，不回任何端点/凭据）
                "assistant": assist_available(manifest),
                "assistant_model_configured": bool(
                    manifest.model and model_resources.get(manifest.model)),
                "pages": [{"id": page.id, "label": page.label, "route": page.route,
                           "object_type": page.object_type, "object_optional": page.object_optional,
                           "default_scene": page.default_scene,
                           "chat_slot": page.chat_slot, "draft_fields": page.draft_fields,
                           "assistant": assist_available(manifest),
                           # CF-WO-006：该页面是否提供"由工作请求选择场景"入口
                           "nl_route": bool(build_menu(manifest, page.id))}
                          for page in manifest.pages],
                "scenes": [{"id": scene.id, "name": scene.name, "description": scene.description,
                            "pages": scene.pages, "effect": scene.effect,
                            "implementation": scene.implementation,
                            "requires_object": scene.requires_object,
                            "amend": scene.amend.model_dump() if scene.amend else None,
                            "ui_listed": scene.ui_listed}
                           for scene in manifest.scenes if scene.public]}

    @app.get("/api/me")
    async def me(user=Depends(active_user)):
        return {"id": str(user.id), "username": user.username, "instance_id": instance.id}

    # ------------------------------------------------------------ 会话权威

    async def owned_conversation(db: AsyncSession, conversation_id: str, user, *, lock=False):
        query = select(Conversation).where(Conversation.id == conversation_id,
                                           Conversation.owner_id == user.id,
                                           Conversation.deleted.is_(False))
        if lock:
            query = query.with_for_update()
        conversation = (await db.execute(query)).scalar_one_or_none()
        if conversation is None:
            raise HTTPException(404, "未找到会话")
        return conversation

    @app.post("/api/sessions", status_code=201)
    async def create_session(payload: SessionCreate, user=Depends(active_user)):
        async with sessions() as db, db.begin():
            conversation = Conversation(id=identity(), owner_id=user.id, title=payload.title)
            db.add(conversation)
            await db.flush()
            return {"id": conversation.id, "title": conversation.title}

    @app.get("/api/sessions")
    async def list_sessions(user=Depends(active_user)):
        async with sessions() as db:
            rows = (await db.execute(
                select(Conversation)
                .where(Conversation.owner_id == user.id, Conversation.deleted.is_(False))
                .order_by(Conversation.id))).scalars().all()
            return [{"id": row.id, "title": row.title, "next_seq": row.next_seq} for row in rows]

    @app.patch("/api/sessions/{conversation_id}")
    async def rename_session(conversation_id: str, payload: SessionRename,
                             user=Depends(active_user)):
        """CF-WO-003 W01：本人会话改名。

        身份与归属由服务端确定：他人或另一实例的会话返回 404（不泄露存在性）。
        去除首尾空白后为空的名称明确拒绝；长度上限由请求模型校验（80）。
        """
        title = payload.title.strip()
        if not title:
            raise HTTPException(422, "会话名称不能为空")
        async with sessions() as db, db.begin():
            conversation = await owned_conversation(db, conversation_id, user, lock=True)
            previous = conversation.title
            conversation.title = title
            db.add(AuditRow(instance_id=instance.id, actor=str(user.id), run_id=None,
                            action_id=None, event="session_renamed",
                            detail={"conversation": conversation_id,
                                    "from": previous, "to": title}))
            return {"id": conversation.id, "title": conversation.title}

    @app.delete("/api/sessions/{conversation_id}")
    async def delete_session(conversation_id: str, user=Depends(active_user)):
        """CF-WO-003 W01：本人会话删除（服务端强制，不依赖前端禁用按钮）。

        - 删除只隐藏该对话容器（软删除）：消息、运行与审计记录保留，已确认
          写入领域表的正式业务事实不受影响，仍可从领域服务读取。
        - 会话存在在途请求（accepted/running）、待确认动作（waiting_action，
          公共动作 pending 与运行状态同事务流转）或确认后仍在执行的继续步骤
          （continuation_ready/continuation_running，CF-WO-004 R1-01）时拒绝删除并
          明确提示先处理；处理完成（确认/不采用/失败/中断终态，含后续失败/中断/
          处理器不可用的终态）后可正常删除，删除后相关记录仍能从原页面找回。
        - 与受理入口（accept_run）共用同一会话行锁，删除与发起新运行交错时
          串行化：运行先受理则删除被拒绝；删除先提交则该会话不能再作为新
          Chat 请求目标（404），在途工作与候选不会变成无处找回的孤儿。
        - interrupted 是进程重启留下的终态（不自动继续），不阻止删除；其运行
          记录仍保留，页面直接运行经页面找回入口处理，与会话删除无关。
        """
        async with sessions() as db, db.begin():
            conversation = await owned_conversation(db, conversation_id, user, lock=True)
            statuses = (await db.execute(
                select(Run.status)
                .where(Run.conversation_id == conversation_id,
                       Run.status.in_(("accepted", "running", "waiting_action",
                                       "continuation_ready", "continuation_running",
                                       "waiting_external", "needs_review")))
            )).scalars().all()
            inflight = sum(1 for status in statuses if status in ("accepted", "running"))
            waiting = sum(1 for status in statuses if status == "waiting_action")
            continuing = sum(1 for status in statuses
                             if status in ("continuation_ready", "continuation_running"))
            # CF-WO-005：未结束的外部事项（处理中/待核对）同样阻止删除，
            # 不让会话变成无从找回的孤儿；已结束事项不受保护
            external_open = sum(1 for status in statuses
                                if status in ("waiting_external", "needs_review"))
            if inflight or waiting or continuing or external_open:
                parts = []
                if inflight:
                    parts.append(f"{inflight} 个在途请求")
                if waiting:
                    parts.append(f"{waiting} 个待确认动作")
                if continuing:
                    parts.append(f"{continuing} 个在执行确认后继续")
                if external_open:
                    parts.append(f"{external_open} 个未结束外部事项（处理中或待核对）")
                raise HTTPException(
                    409, f"会话存在{'与'.join(parts)}，请先处理完成后再删除会话")
            conversation.deleted = True
            db.add(AuditRow(instance_id=instance.id, actor=str(user.id), run_id=None,
                            action_id=None, event="session_deleted",
                            detail={"conversation": conversation_id,
                                    "title": conversation.title}))
            return {"id": conversation_id, "deleted": True}

    async def history_allowance(db, actor: str):
        """R2-01：领域历史规则的按请求缓存判定；领域未实现 `history_access`
        时全部允许（草案兼容，与 check_history_access 同一约定）。"""
        checker = getattr(domain, "history_access", None)
        cache: dict = {}

        async def allowed(page_id: str, object_type: str | None, object_id: str | None) -> bool:
            if checker is None:
                return True
            key = (page_id, object_type, object_id)
            if key not in cache:
                ref = {"page_id": page_id,
                       "object": ({"type": object_type, "id": object_id}
                                  if object_type else None)}
                cache[key] = bool(await checker(db, actor, ref))
            return cache[key]

        return allowed

    page_labels = {page_id: page.label for page_id, page in pages.items()}

    async def derived_tainted_run_ids(db, actor: str,
                                      rows: list) -> set[str]:
        """R3-01/R4-01/R5-01：候选消息中，哪些运行按统一判定为派生撤权。

        它们的助手消息在读取路径已被遮蔽（R2-04），同样不能再通过新一轮历史
        选择送给模型——否则遮蔽会被绕过。用户自己的**消息**不在此列（仍按
        来源规则判定，可正常引用，见 load_references 的 F13 区分）。
        """
        conversation_ids = {row.conversation_id for row in rows}
        tainted: set[str] = set()
        for conversation_id in conversation_ids:
            tainted |= await conversation_derived_tainted(
                domain, db, actor, conversation_id)
        return tainted

    def exclude_derived_assistant(rows: list, tainted: set[str]) -> tuple[list, int]:
        """R3-01：把派生撤权运行的助手消息从历史候选剔除（保留用户消息）。"""
        kept = []
        dropped = 0
        for row in rows:
            if row.role == "assistant" and row.run_id in tainted:
                dropped += 1
            else:
                kept.append(row)
        return kept, dropped

    async def scene_allowed(db, actor: str, scene_id: str, page_id: str,
                            object_ref: dict | None) -> bool:
        """R1-04：领域场景级授权（可选入口 scene_access；未实现时默认允许，
        与既有行为兼容）。ref 为 {"page_id", "object": {"type","id"}|None}。"""
        checker = getattr(domain, "scene_access", None)
        if checker is None:
            return True
        ref = {"page_id": page_id,
               "object": ({"type": object_ref["type"], "id": object_ref["id"]}
                          if object_ref else None)}
        return bool(await checker(db, actor, scene_id, ref))

    async def authorized_menu(db, actor: str, page_id: str,
                              object_ref: dict | None) -> list[dict]:
        """R1-04：模型可选菜单 = 登记/公开/页面/可选择过滤后，再经领域场景级
        授权过滤；仅当前获准场景进入模型菜单（服务端在选择后仍重新校验）。"""
        menu = build_menu(manifest, page_id)
        page = pages[page_id]
        if page.object_optional and object_ref is None:
            menu = [item for item in menu if scenes[item["scene_id"]].requires_object is False]
        result = []
        for item in menu:
            if await scene_allowed(db, actor, item["scene_id"], page_id, object_ref):
                result.append(item)
        return result

    def history_budget() -> dict:
        """简化预算的公开说明（随运行记录下发；标明非模型 token 语义）。"""
        return {"max_messages": HISTORY_MAX_MESSAGES, "max_chars": HISTORY_MAX_CHARS,
                "unit": "message_count_and_content_char_count",
                "note": "会话级简化预算上限；不是真实模型 token 容量，也不做 token 计算"}

    def budget_view_dict(capacity: int, output_reserve: int,
                         fixed_tokens: int, history_tokens: int) -> dict:
        """CF-WO-006：模型请求的预算方法说明（随运行记录下发；近似 token，
        非供应商精确值；计数口径见 foundation.models 模块说明与契约文档）。"""
        return {"unit": "approx_token",
                "method": "cl100k_base 编码近似计数（每消息固定开销 +4、回复引导 +3；"
                          "非供应商精确值）",
                "capacity": capacity, "output_reserve": output_reserve,
                "fixed_tokens": fixed_tokens, "history_tokens": history_tokens,
                "history_budget": max(0, capacity - output_reserve - fixed_tokens)}

    async def select_history(db, conversation, actor: str) -> tuple[list[str], dict]:
        """CF-WO-003 W02：受理时固定本次请求的历史选择。

        顺序：

        1. 先按会话（仅本会话）、用户（仅本人）与领域历史规则确定允许内容——
           被领域禁止来源的消息不进入候选集，也不占用预算；
        2. 再把允许消息按 run_id 分成完整"请求/回答"片段，从最近向前整段
           选取：整段能同时放入消息数与字符数预算才选入，遇到第一个放不下的
           片段即停止（不拆散片段，也不越过它挑更早的片段）；
        3. 在途运行只包含截点前已存在的消息（如其已有的请求消息），不臆造
           尚未产生的回答。

        返回 (按 seq 升序的选入消息 id, 选择说明 history_meta)。
        """
        rows = (await db.execute(
            select(Message).where(Message.conversation_id == conversation.id,
                                  Message.seq <= conversation.next_seq)
            .order_by(Message.seq))).scalars().all()
        allowed = await history_allowance(db, actor)
        permitted: list[Message] = []
        denied = 0
        for row in rows:
            if await allowed(row.page_id, row.object_type, row.object_id):
                permitted.append(row)
            else:
                denied += 1
        # R3-01（F09）：已遮蔽的派生助手消息同样不能进入模型输入
        tainted = await derived_tainted_run_ids(db, actor, permitted)
        permitted, denied_derived = exclude_derived_assistant(permitted, tainted)
        fragments: dict[str, list[Message]] = {}
        order: list[str] = []
        for row in permitted:
            key = row.run_id or f"message:{row.id}"
            if key not in fragments:
                fragments[key] = []
                order.append(key)
            fragments[key].append(row)
        selected: list[Message] = []
        selected_chars = 0
        truncated = False
        for key in reversed(order):  # order 按 seq 升序，reversed = 最近片段优先
            fragment = fragments[key]
            added_chars = sum(len(message.content) for message in fragment)
            if (len(selected) + len(fragment) <= HISTORY_MAX_MESSAGES
                    and selected_chars + added_chars <= HISTORY_MAX_CHARS):
                selected = fragment + selected
                selected_chars += added_chars
            else:
                truncated = True
                break
        selected.sort(key=lambda message: message.seq)
        chosen = {message.id for message in selected}
        meta = {"budget": history_budget(),
                "selected_messages": len(selected),
                "selected_chars": selected_chars,
                "truncated": truncated,
                "omitted_allowed": sum(1 for row in permitted if row.id not in chosen),
                "denied_by_domain": denied,
                "denied_derived": denied_derived}
        return [message.id for message in selected], meta

    async def load_references(db, conversation, actor: str,
                              message_ids: list[str]) -> list[dict]:
        """CF-WO-006 W03：显式引用校验——只允许同会话、受理截点前且当前有权的
        消息；无权/不存在/重复引用明确拒绝（422），不悄悄指向别的对象。"""
        if not message_ids:
            return []
        if len(set(message_ids)) != len(message_ids):
            raise HTTPException(422, "引用消息重复，请去重后重新提交")
        rows = (await db.execute(
            select(Message).where(Message.id.in_(message_ids)))).scalars().all()
        by_id = {row.id: row for row in rows}
        allowed = await history_allowance(db, actor)
        views = []
        for message_id in message_ids:
            row = by_id.get(message_id)
            if row is None or row.conversation_id != conversation.id \
                    or row.seq > conversation.next_seq:
                raise HTTPException(422, f"引用消息不存在或不在当前会话: {message_id}")
            if not await allowed(row.page_id, row.object_type, row.object_id):
                raise HTTPException(422, f"引用消息已被领域规则限制访问: {message_id}")
            views.append(message_view(row, page_labels.get(row.page_id)))
        # R4-01/R5-02：引用与历史选择共用同一判定——指向"派生撤权"运行的
        # **助手回答**（读取中已遮蔽）不能作为引用把原文再送给模型，服务端明确
        # 拒绝；用户**自己写的消息**不是派生回答——即使其运行曾选择过后来被撤权
        # 的历史，仍可按原有权规则引用（F13，不误拒本人有权请求）
        tainted = await derived_tainted_run_ids(db, actor, rows)
        for row, view in zip(rows, views):
            if row.role == "assistant" and row.run_id in tainted:
                raise HTTPException(
                    422, f"引用的消息属于来源已被撤权（或无法确认）的回答，"
                         f"读取中已遮蔽，不能作为引用: {message_view(row)['id']}"
                         f"；请改用其他有权内容，或恢复权限后重新引用")
        return views

    async def select_history_route(db, conversation, actor: str, *,
                                   fixed_messages: list[dict],
                                   capacity: int, output_reserve: int,
                                   extra_reserve: int = 0) -> tuple[list[str], dict]:
        """CF-WO-006 W03：模型请求的会话历史选择（近似 token 预算）。

        与简化预算同一授权顺序：先按会话（仅本会话）、用户（仅本人）与领域历史
        规则确定允许内容，再按 run_id 组成完整"请求/回答"片段；预算 = 模型容量
        − 输出预留 − 固定内容（场景说明/菜单/当前请求/明确引用）− extra_reserve
        （R2-02：声明模型的场景为其 Agent 说明/工具定义预留的估算）近似 token；
        整段由近及远选取，遇到第一个放不下的片段即停止（不拆散、不越过）。
        固定内容本身放不下时抛 ContextOverBudget——明确要求缩减，不静默裁剪。
        返回 (按 seq 升序的选入消息 id, 选择说明 history_meta)。
        """
        fixed_tokens = count_tokens(fixed_messages)
        budget = capacity - output_reserve - fixed_tokens - extra_reserve
        if budget < 0:
            raise ContextOverBudget(
                f"固定内容（场景说明/允许菜单/当前请求/引用）约 {fixed_tokens} token，"
                f"已超出模型容量 {capacity} 减输出预留 {output_reserve}；"
                "请缩短请求或引用后重新提交（未静默丢弃当前对象或请求）")
        rows = (await db.execute(
            select(Message).where(Message.conversation_id == conversation.id,
                                  Message.seq <= conversation.next_seq)
            .order_by(Message.seq))).scalars().all()
        allowed = await history_allowance(db, actor)
        permitted: list[Message] = []
        denied = 0
        for row in rows:
            if await allowed(row.page_id, row.object_type, row.object_id):
                permitted.append(row)
            else:
                denied += 1
        # R3-01（F09）：已遮蔽的派生助手消息同样不能进入模型输入
        tainted = await derived_tainted_run_ids(db, actor, permitted)
        permitted, denied_derived = exclude_derived_assistant(permitted, tainted)
        fragments: dict[str, list[Message]] = {}
        order: list[str] = []
        for row in permitted:
            key = row.run_id or f"message:{row.id}"
            if key not in fragments:
                fragments[key] = []
                order.append(key)
            fragments[key].append(row)
        selected: list[Message] = []
        used_tokens = 0
        truncated = False
        for key in reversed(order):  # order 按 seq 升序，reversed = 最近片段优先
            fragment = fragments[key]
            fragment_tokens = count_tokens(
                [history_message_view(message_view(m, page_labels.get(m.page_id)))
                 for m in fragment])
            if used_tokens + fragment_tokens <= budget:
                selected = fragment + selected
                used_tokens += fragment_tokens
            else:
                truncated = True
                break
        selected.sort(key=lambda message: message.seq)
        chosen = {message.id for message in selected}
        meta = {"budget": budget_view_dict(capacity, output_reserve,
                                           fixed_tokens + extra_reserve, used_tokens),
                "selected_messages": len(selected),
                "selected_chars": sum(len(m.content) for m in selected),
                "selected_tokens": used_tokens,
                "truncated": truncated,
                "omitted_allowed": sum(1 for row in permitted if row.id not in chosen),
                "denied_by_domain": denied,
                "denied_derived": denied_derived}
        return [message.id for message in selected], meta

    @app.get("/api/sessions/{conversation_id}")
    async def read_session(conversation_id: str, user=Depends(active_user)):
        async with sessions() as db:
            conversation = await owned_conversation(db, conversation_id, user)
            messages = (await db.execute(
                select(Message).where(Message.conversation_id == conversation_id)
                .order_by(Message.seq))).scalars().all()
            runs = (await db.execute(
                select(Run).where(Run.conversation_id == conversation_id)
                .order_by(Run.request_seq))).scalars().all()
            # R2-01：同一领域历史规则在会话读取一致生效——遮蔽被禁止对象的
            # 运行及其来源消息；同一会话中其他有权页面/对象的历史保留
            allowed = await history_allowance(db, str(user.id))
            kept_runs = []
            for run in runs:
                obj = run.snapshot.get("object") or {}
                if await allowed(run.page_id, obj.get("type"), obj.get("id")):
                    kept_runs.append(run)
            denied_ids = {run.id for run in runs} - {run.id for run in kept_runs}
            if denied_ids:
                messages = [m for m in messages if m.run_id not in denied_ids]
            runs = kept_runs
            ids = [run.action_id for run in runs if run.action_id]
            actions = (await db.execute(
                select(ActionRecord).where(ActionRecord.id.in_(ids)))).scalars().all() if ids else []
            by_id = {a.id: a for a in actions}
            all_calls = (await db.execute(
                select(ExternalCall).where(ExternalCall.run_id.in_([r.id for r in runs]))
            )).scalars().all() if runs else []
            calls_by_run: dict[str, list] = {}
            for call in all_calls:
                calls_by_run.setdefault(call.run_id, []).append(call)
            run_views = []
            for run in runs:
                view = run_view(run, by_id.get(run.action_id),
                                calls_by_run.get(run.id))
                run_views.append(await mask_run_view_for_read(db, str(user.id), view))
            # R2-04：派生遮蔽——受影响运行（其模型输入来源已撤权）的关联助手
            # 消息同样不明文展示（保留角色/来源；用户自己的请求消息不动）
            derived_masked_runs = {run.id for run, view in zip(runs, run_views)
                                   if view.get("derived_masked")}
            masked_messages = []
            for m in messages:
                view = message_view(m, page_labels.get(m.page_id))
                if m.run_id in derived_masked_runs and m.role == "assistant":
                    view = dict(view)
                    view["content"] = "【该回答可能包含已按源对象现行授权遮蔽的内容】"
                masked_messages.append(view)
            return {"id": conversation.id, "title": conversation.title,
                    "messages": masked_messages,
                    "runs": run_views}

    # ------------------------------------------------------------ 页面桥接与运行

    def validate_request(page_id: str, scene_id: str, snapshot: dict) -> None:
        page = pages.get(page_id)
        foundation_entry = scene_id in (ROUTE_SCENE_ID, ASSIST_SCENE_ID)
        scene = None if foundation_entry else scenes.get(scene_id)
        if page is None or (not foundation_entry
                            and (scene is None or not scene.public)):
            raise HTTPException(422, "页面或场景未注册")
        if scene_id == ROUTE_SCENE_ID:
            # CF-WO-006：由工作请求选择场景——页面必须存在且存在可选择场景；
            # 场景归属/效果/草稿基准等场景级规则在模型选择后按所选场景重新校验
            if not build_menu(manifest, page_id):
                raise HTTPException(422, "该页面没有可由工作请求选择的已登记场景")
        elif scene_id == ASSIST_SCENE_ID:
            # CF-WO-011：工作助手——领域须声明模型资源；具体模型是否配置在执行
            # 阶段明确失败（清楚告知，不影响普通页面）；草稿基准校验按通用规则
            if not assist_available(manifest):
                raise HTTPException(422, "该领域未声明模型资源，工作助手不可用；"
                                         "普通页面与明确选择场景不受影响")
        else:
            if page_id not in scene.pages:
                raise HTTPException(422, f"场景 {scene.id} 未声明可用于页面 {page_id}")
            if scene.effect == "propose" and scene.operation not in operations:
                raise HTTPException(422, f"候选场景 {scene.id} 缺少已注册操作")
        if snapshot["object"] is None:
            if page.object_type is not None and not page.object_optional:
                raise HTTPException(422, "该页面需要选中业务对象")
            if page.object_optional and scene is not None and scene.requires_object is not False:
                raise HTTPException(422, "该场景需要选中业务对象")
            if page.object_optional and scene_id == ROUTE_SCENE_ID and not any(
                    item.public and item.nl_selectable and page_id in item.pages
                    and item.requires_object is False for item in manifest.scenes):
                raise HTTPException(422, "当前无对象时没有可选择的场景")
            if snapshot["draft"]:
                raise HTTPException(422, "无对象页面不接收草稿")
        else:
            if page.object_type is None:
                raise HTTPException(422, "该页面不绑定业务对象，请求不能携带对象")
            if snapshot["object"]["type"] != page.object_type:
                raise HTTPException(422, "页面与对象类型不匹配")
        extra = set(snapshot["draft"]) - set(page.draft_fields)
        if extra:
            raise HTTPException(422, f"草稿字段不在页面白名单: {', '.join(sorted(extra))}")
        # R3-04/R4-05：候选场景涉及正式写入；旧草稿（基础版本与当前对象版本
        # 不一致）须经用户核对后重新提交，不得静默搭配新版本形成候选。只读
        # 场景不强制。非空草稿缺失/null 基准时不能静默视为当前对象版本
        # （L01）：涉及正式写入必须携带可核验的真实基准，缺失明确拒绝。
        draft_base = snapshot.get("draft_base_version")
        if (scene is not None and scene.effect == "propose" and snapshot["draft"]
                and snapshot["object"] is not None):
            if draft_base is None:
                raise HTTPException(
                    422, "非空草稿缺少真实基础版本（draft_base_version），"
                         "不能默认视为当前对象版本；请由页面如实上报草稿基准后重新提交")
            if draft_base != snapshot["object"]["version"]:
                # CF-WO-013 W02：专用异常类型——detail 保留动态版本号供受理
                # 响应与步骤留痕定位；safe_detail（宿主固定文案）供选择场景后
                # 的运行级用户可见错误说明原因与下一步
                raise StaleDraftRejection(
                    422, f"草稿基于旧版本（v{draft_base}），当前正式版本 "
                         f"v{snapshot['object']['version']}；请先核对最新数据后再提交候选")
        if snapshot["draft"] and scene is not None and scene.effect == "read" and not scene.tools:
            # 只读场景带草稿是允许的（试算输入），不做限制；此处仅保留检查点说明
            pass

    def validate_continuation(spec: dict | None) -> dict | None:
        """CF-WO-004：确认后继续边界的受理期校验。

        继续处理器必须经领域清单注册且领域代码提供实现；输入必须可 JSON
        序列化且在大小上限内。版本由公共层按受理时领域包版本冻结——
        领域返回的 version 字段不得欺骗（以公共层值为准）。
        """
        if spec is None:
            return None
        if not isinstance(spec, dict) or not isinstance(spec.get("handler"), str):
            raise DomainError("确认后继续声明缺少处理器标识")
        handler = spec["handler"]
        if handler not in manifest.continuations:
            raise DomainError(f"继续处理器未在清单注册: {handler}")
        if not callable(getattr(domain, "continuation_handlers", {}).get(handler)):
            raise DomainError(f"领域缺少继续处理器实现: {handler}")
        run_input = spec.get("input") or {}
        if not isinstance(run_input, dict):
            raise DomainError("继续输入必须是对象")
        try:
            encoded = json.dumps(run_input, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise DomainError(f"确认后继续输入不可序列化: {safe_error_detail(exc, 200)}") from exc
        if len(encoded) > 2048:
            raise DomainError("确认后继续输入超出大小上限（2048 字符）")
        return {"handler": handler, "version": manifest.version, "input": run_input}

    async def claim_continuation(run_id: str) -> dict | None:
        """按可继续状态原子认领运行：只有第一个认领者（确认后调度、重放调度或
        重启恢复）能开始继续，避免重复业务效果。

        返回继续所需上下文；已被其他路径认领或状态不符时返回 None。
        """
        async with sessions() as db, db.begin():
            run = await db.get(Run, run_id, with_for_update=True)
            if run is None or run.status != "continuation_ready" or not run.continuation:
                return None
            run.status = "continuation_running"
            return {"owner": str(run.owner_id), "conversation_id": run.conversation_id,
                    "page_id": run.page_id, "action_id": run.action_id,
                    "snapshot": deepcopy(run.snapshot), "facts": deepcopy(run.facts),
                    "continuation": deepcopy(run.continuation)}

    async def process_continuation(run_id: str, *, test_hold: bool = False) -> None:
        """执行已认领的确认后继续步骤。

        - test_hold（本机验证屏障）：在认领前挂起，用于确定性构造"已确认但
          尚未开始"的可继续状态；重启恢复路径不使用该屏障。
        - 处理器缺失或登记的领域包版本不匹配：明确标为 continuation_unavailable
          （业务已保存的记录保留，不执行错误的处理器）。
        - 处理器失败：标为 continuation_failed——业务已保存与后续未完成可区分；
          不盲目重试有副作用步骤。
        - 完成：运行置为 succeeded，并把后续展示与审计写入同一事务。

        等待与执行期间不持有数据库事务。
        """
        if test_hold:
            hold = app.state.holds.setdefault(run_id, asyncio.Event())
            await hold.wait()
        claimed = await claim_continuation(run_id)
        if claimed is None:
            return  # 已被确认后调度/重放/恢复等路径认领，不重复继续
        spec = claimed["continuation"]
        page = pages.get(claimed["page_id"])
        detail = ""
        failure_status: str | None = None
        outcome_display = ""
        outcome_value: dict = {}
        try:
            handler = getattr(domain, "continuation_handlers", {}).get(spec["handler"])
            if handler is None:
                raise DomainError("continuationspec-missing")
            if spec["version"] != manifest.version:
                raise DomainError("continuationspec-mismatch")
            async with sessions() as db:
                action = await db.get(ActionRecord, claimed["action_id"])
                receipt = action.receipt if action else None
                context = {"run_id": run_id, "page_id": claimed["page_id"],
                           "owner": claimed["owner"],
                           "snapshot": claimed["snapshot"], "facts": claimed["facts"],
                           "spec_input": spec["input"], "receipt": receipt}
                result = await handler(db, claimed["owner"], context)
            if not isinstance(result, dict) or not isinstance(result.get("display"), str):
                raise DomainError("继续处理返回不符合契约（缺少 display）")
            outcome_display, outcome_value = result["display"], result.get("value") or {}
        except DomainError as exc:
            if str(exc) in ("continuationspec-missing", "continuationspec-mismatch"):
                detail = (f"继续处理器缺失或登记的领域包版本不一致（登记 {spec['version']}"
                          f"，当前 {manifest.version}）；保留记录，不执行错误处理器")
                failure_status = "continuation_unavailable"
            else:
                detail = safe_error_detail(exc, 400)
                failure_status = "continuation_failed"
        except Exception as exc:
            detail = safe_error_detail(exc, 400)
            failure_status = "continuation_failed"
        async with sessions() as db, db.begin():
            run = await db.get(Run, run_id, with_for_update=True)
            if run is None or run.status != "continuation_running":
                return
            if failure_status is None:
                run.status = "succeeded"
                run.result = {"display": outcome_display, "value": outcome_value,
                              "continuation": True}
                event = "run_continued"
                body = f"后续已完成：{outcome_display}（已保存的业务数据未变化）"
            else:
                run.status = failure_status
                run.error = detail
                event = failure_status
                body = f"业务已保存，但确认后的后续未完成：{detail}"
            if claimed["conversation_id"] is not None:
                conversation = await db.get(Conversation, claimed["conversation_id"],
                                            with_for_update=True)
                if conversation is not None:
                    conversation.next_seq += 1
                    target = claimed["snapshot"].get("object") or {}
                    label = page.label if page else claimed["page_id"]
                    db.add(Message(id=identity(), conversation_id=claimed["conversation_id"],
                                   run_id=run_id, seq=conversation.next_seq,
                                   role="assistant", page_id=claimed["page_id"],
                                   object_type=target.get("type"),
                                   object_id=target.get("id"),
                                   content=f"{label} · {body}"))
            db.add(AuditRow(instance_id=instance.id, actor=claimed["owner"], run_id=run_id,
                            action_id=claimed["action_id"], event=event,
                            detail={"handler": spec["handler"]}))

    def schedule_continuation(run_id: str, *, test_hold: bool = False) -> None:
        task = asyncio.create_task(process_continuation(run_id, test_hold=test_hold))
        app.state.tasks.add(task)

        def finished(done):
            app.state.tasks.discard(done)
            app.state.holds.pop(run_id, None)

        task.add_done_callback(finished)

    # ------------------------------------------------------------ 外部服务（CF-WO-005）

    def validate_on_complete(spec: dict | None) -> dict | None:
        """异步任务结果处理器的受理期校验（同名清单注册 + 领域代码实现；
        版本由公共层按受理时领域包版本冻结）。"""
        if spec is None:
            return None
        if not isinstance(spec, dict) or not isinstance(spec.get("handler"), str):
            raise DomainError("结果处理器声明缺少处理器标识")
        handler = spec["handler"]
        if handler not in manifest.external_handlers:
            raise DomainError(f"结果处理器未在清单注册: {handler}")
        if not callable((getattr(domain, "external_handlers", None) or {}).get(handler)):
            raise DomainError(f"领域缺少结果处理器实现: {handler}")
        run_input = spec.get("input") or {}
        if not isinstance(run_input, dict):
            raise DomainError("结果处理器输入必须是对象")
        try:
            encoded = json.dumps(run_input, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise DomainError(f"结果处理器输入不可序列化: {safe_error_detail(exc, 200)}") from exc
        if len(encoded) > 2048:
            raise DomainError("结果处理器输入超出大小上限（2048 字符）")
        return {"handler": handler, "version": manifest.version, "input": run_input}

    async def claim_call_submit(call_id: str, *, expect_action: bool) -> ExternalCall | None:
        """原子认领发送：只有第一个认领者能把状态推进到 submitting；
        "发送已开始"先提交到本地数据库，再允许任何网络请求。"""
        async with sessions() as db, db.begin():
            call = await db.get(ExternalCall, call_id, with_for_update=True)
            if call is None or call.status != "prepared":
                return None
            if expect_action:
                action = await db.get(ActionRecord, call.action_id, with_for_update=True) \
                    if call.action_id else None
                if action is None or action.status != "external_pending":
                    return None
                # 适配器提交前重新核验本地授权与目标前提（领域 read-only 检查）
                try:
                    await domain.remote_write_precondition(
                        db, call.owner_id,
                        {"call": call_view(call), "target": call.object,
                         "action": {"id": action.id, "operation": action.operation,
                                    "target": action.target, "payload": action.payload}})
                except DomainError as exc:
                    # 批准后本地前提失效：不发送，也不应瞒报为成功/失败——待核对
                    call.status = "needs_review"
                    call.error = f"批准后目标前提失效，远端请求未发送：{exc.detail}"
                    action.status = "needs_review"
                    action.error = call.error
                    run = await db.get(Run, call.run_id, with_for_update=True)
                    if run is not None:
                        run.status = "needs_review"
                        run.error = call.error
                    db.add(AuditRow(instance_id=instance.id, actor=call.owner_id,
                                    run_id=call.run_id, action_id=call.action_id,
                                    event="external_presend_rejected",
                                    detail={"call": call.id, "reason": exc.detail}))
                    return None
            call.status = "submitting"
            db.add(AuditRow(instance_id=instance.id, actor=call.owner_id,
                            run_id=call.run_id, action_id=call.action_id,
                            event="external_submitting",
                            detail={"call": call.id, "request_id": call.request_id,
                                    "service": call.service_id}))
            await db.flush()
            await db.refresh(call)
            return call

    async def execute_scene_call(ctx: SceneContext, service_id: str, payload: dict,
                                 *, call_key: str, on_complete: dict | None) -> dict:
        """场景期外部调用：身份/效果/请求摘要先持久化，再提交一次（真实 HTTP）。
        调用期间不持有本地数据库事务。"""
        frozen_complete = validate_on_complete(on_complete)
        service = resolved_services[service_id]
        call_id = identity()
        request_id = identity()
        digest = payload_hash(payload)
        async with sessions() as db, db.begin():
            db.add(ExternalCall(
                id=call_id, instance_id=instance.id, owner_id=str(ctx.actor),
                run_id=ctx.run_id, action_id=None, call_key=call_key,
                service_id=service.id, binding=service.binding, mode=service.mode,
                effect=service.effect, lookup_by_request=service.lookup_by_request,
                page_id=ctx.page, object=deepcopy(ctx.object_ref),
                request_id=request_id, payload=deepcopy(payload), payload_hash=digest,
                task_id=None, status="prepared", on_complete=frozen_complete))
        claimed = await claim_call_submit(call_id, expect_action=False)
        if claimed is None:
            raise DomainError("外部调用认领失败（同一槽位不能重复提交）")
        try:
            envelope = await external_adapter.submit(claimed)
        except ExternalRejected as exc:
            await _finalize_scene_call(call_id, "failed", None, exc.detail)
            exc.receipt = {"call_status": "failed"}
            raise
        except ExternalUncertain as exc:
            await _finalize_scene_call(call_id, "needs_review", exc.task_id, exc.detail)
            raise
        if claimed.mode == "async":
            await _finalize_scene_call(call_id, "accepted", envelope["task_id"], None,
                                       result={"accepted": True})
            return {"accepted": True, "task_id": envelope["task_id"], "call_id": call_id}
        if envelope.get("status") == "failed":
            detail = f"远端任务明确失败：{envelope.get('error') or '远端返回失败'}"
            await _finalize_scene_call(call_id, "failed", None, detail)
            raise ExternalRejected(detail, receipt={"call_status": "failed"})
        await _finalize_scene_call(call_id, "succeeded", envelope.get("task_id"), None,
                                   result=envelope.get("result"))
        return {"completed": True, "result": envelope.get("result"), "call_id": call_id}

    async def _finalize_scene_call(call_id: str, status: str, task_id: str | None,
                                   error: str | None, result: dict | None = None) -> None:
        async with sessions() as db, db.begin():
            call = await db.get(ExternalCall, call_id, with_for_update=True)
            if call is None:
                return
            call.status = status
            if task_id:
                call.task_id = task_id
            if result is not None:
                call.result = result
            if error:
                call.error = safe_error_text(error, 300)
            db.add(AuditRow(instance_id=instance.id, actor=call.owner_id,
                            run_id=call.run_id, action_id=call.action_id,
                            event=f"external_{status}",
                            detail={"call": call.id, "service": call.service_id,
                                    "task_id": call.task_id}))

    async def apply_external_completion(run: Run, call: ExternalCall, raw_result: dict) -> str | None:
        """异步任务完成的领域结果映射：结果经领域核验后进入原运行；
        形成正式本地业务变更时使用既有公共候选与同库人工确认——不自动保存。

        重复刷新幂等（R2-01）：返回 "already" 表示同一调用的同一份完成结果
        已由并行路径落为同一候选/结果（每运行同槽位至多一次场景外部调用，
        waiting_action/succeeded 只能来自该调用本身），不重复构建、不回退。
        """
        spec = deepcopy(call.on_complete)
        if not spec:
            raise DomainError("缺少结果处理器登记，结果不能进入原运行")
        handler = (getattr(domain, "external_handlers", None) or {}).get(spec["handler"])
        if handler is None or spec["version"] != manifest.version:
            raise DomainError("结果处理器缺失或登记的领域包版本不一致；"
                              "保留记录，不执行错误的处理器")
        async with sessions() as db:
            mapped = await handler(db, str(call.owner_id),
                                   {"run_id": run.id, "snapshot": deepcopy(run.snapshot),
                                    "facts": deepcopy(run.facts),
                                    "call": call_view(call), "spec_input": spec["input"],
                                    "result": deepcopy(raw_result)})
        if not isinstance(mapped, dict) or "kind" not in mapped:
            raise DomainError("结果处理器返回不符合契约")
        if mapped["kind"] == "proposal" \
                and (not isinstance(mapped.get("payload"), dict) or not mapped["payload"]):
            raise DomainError("结果处理器返回的候选内容无效")
        target = run.snapshot.get("object") or {}
        async with sessions() as db, db.begin():
            run_fresh = await db.get(Run, run.id, with_for_update=True)
            if run_fresh is None:
                raise DomainError("原运行不存在，结果无法落回")
            # R1-01：编号已保存但运行在同次中断时退出（或先前映射失败留下的
            # 待核对——再次完成查询时结果与编号仍是同一份），可安全按原编号继续；
            # 其余非等待状态既不丢弃结果也不产生不存在的候选——向上标为待核对
            if run_fresh.status == "interrupted" and call.status == "accepted":
                run_fresh.status = "waiting_external"
                run_fresh.error = None
                db.add(AuditRow(instance_id=instance.id, actor=str(run.owner_id),
                                run_id=run_fresh.id, action_id=call.action_id,
                                event="external_recovered_wait",
                                detail={"call": call.id, "task_id": call.task_id}))
            # R2-01：同一运行的重复/并发刷新各自取得同一份完成结果；先到者已
            # 将结果落为候选或值——后到者幂等返回（同一槽位至多一次场景调用，
            # waiting_action/succeeded 只能来自该调用本身），不再构建新候选、
            # 也不把已处理调用误标为待核对
            if run_fresh.status in {"waiting_action", "succeeded"}:
                return "already"
            # R3-01：候选随后经人工处理（不采用/过期）：迟到刷新属于同一完成
            # 结果的同一调用——以调用与原运行/候选的关联判定幂等，不改变决定、
            # 不重映射、不覆盖拒绝决定、不误标待核对（泛化终态不代替关联核验）
            if run_fresh.action_id is not None and \
                    run_fresh.status in {"rejected", "stale"}:
                return "already"
            if run_fresh.status not in {"waiting_external", "needs_review"}:
                raise DomainError(
                    f"原运行当前状态 {run_fresh.status}，远端结果无法安全落回："
                    "结果与编号保留为待核对证据，不自动应用、不重发，"
                    "请按 runbook 人工核对处理")
            if run_fresh.action_id is not None:
                # 状态矛盾防御：waiting_external/needs_review 却有候选动作，
                # 不为错布——保留待核对人工核对
                raise DomainError("原运行已有候选动作但状态不一致：保留待核对人工核对")
            scene = scenes[run_fresh.scene_id]
            if mapped["kind"] == "value":
                run_fresh.status = "succeeded"
                run_fresh.result = {"display": mapped["display"], "value": mapped.get("value")}
                event = "run_succeeded"
                body = mapped["display"]
            else:
                if scene.effect != "propose" or mapped.get("operation") != scene.operation:
                    raise DomainError("异步结果映射的候选操作与场景声明不一致")
                candidate_target = mapped.get("target") or dict(target)
                if (candidate_target.get("type") != target.get("type")
                        or candidate_target.get("id") != target.get("id")
                        or candidate_target.get("version") != target.get("version")):
                    raise DomainError("异步结果映射的候选目标与受理时固定的原对象不一致，已拒绝")
                action_id = identity()
                db.add(ConfirmationGate.build_request(
                    action_id=action_id, instance_id=instance.id, owner_id=str(run.owner_id),
                    run_id=run_fresh.id, operation=scene.operation,
                    target=candidate_target, package_id=manifest.id,
                    package_version=manifest.version, contract=CONTRACT,
                    payload=mapped["payload"], display=mapped["display"]))
                run_fresh.action_id, run_fresh.status = action_id, "waiting_action"
                event = "run_waiting_action"
                body = f"{mapped['display']}（远端结果未保存，待确认）"
            if run_fresh.conversation_id is not None:
                conversation = await db.get(Conversation, run_fresh.conversation_id,
                                            with_for_update=True)
                if conversation is not None:
                    conversation.next_seq += 1
                    db.add(Message(id=identity(), conversation_id=run_fresh.conversation_id,
                                   run_id=run_fresh.id, seq=conversation.next_seq,
                                   role="assistant", page_id=run_fresh.page_id,
                                   object_type=target.get("type"), object_id=target.get("id"),
                                   content=f"{pages[run_fresh.page_id].label} · {body}"))
            db.add(AuditRow(instance_id=instance.id, actor=str(run.owner_id), run_id=run.id,
                            action_id=run_fresh.action_id, event=event,
                            detail={"call": call.id, "task_id": call.task_id}))
        return None

    async def apply_call_outcome(call_id: str, envelope: dict | None, *,
                                 kind: str, error: str | None = None,
                                 message: str | None = None, tx: AsyncSession | None = None) -> bool:
        """把一次远端查询/提交的核验结果落到调用记录、动作与原运行（同事务，
        可选会话提示；远端受理/已完成绝不显示为本地已保存业务事实）。"""
        async def apply(db: AsyncSession) -> bool:
            call = await db.get(ExternalCall, call_id, with_for_update=True)
            if call is None:
                return False
            # 正式远端调用一旦结束，迟到查询不得覆盖终态、重复消息或留痕。
            if call.effect == "formal_change" and call.status in {"succeeded", "failed"}:
                return False
            run = await db.get(Run, call.run_id, with_for_update=True)
            action = await db.get(ActionRecord, call.action_id, with_for_update=True) \
                if call.action_id else None
            if kind == "succeeded":
                call.status, call.result, call.error = "succeeded", envelope, None
                if action is not None:
                    action.status = "external_succeeded"
                    action.receipt = {"decision": "confirmed",
                                      "external": envelope.get("result", envelope)}
                if run is not None and action is not None:
                    # 远端正式变更完成：展示适配器核验后的远端回执（不是本地保存）
                    run.status = "succeeded"
                    run.result = {"display": envelope.get("display")
                                  or f"远端变更已完成（回执已核验）",
                                  "value": envelope.get("result", envelope)}
                event = "external_succeeded"
            elif kind == "failed":
                call.status, call.error = "failed", safe_error_text(error or "远端明确失败", 300)
                if action is not None:
                    action.status = "external_failed"
                    action.error = call.error
                if run is not None and run.status in {"waiting_external", "needs_review"}:
                    run.status = "failed"
                    run.error = call.error
                event = "external_failed"
            else:
                call.status = "needs_review"
                call.error = safe_error_text(error or "远端结果不明", 300)
                if action is not None and action.status in {"external_pending", "external_failed"}:
                    action.status = "needs_review"
                    action.error = call.error
                if run is not None and run.status == "waiting_external":
                    run.status = "needs_review"
                    run.error = call.error
                event = "external_uncertain"
            if message is not None and run is not None and run.conversation_id is not None:
                conversation = await db.get(Conversation, run.conversation_id,
                                            with_for_update=True)
                if conversation is not None:
                    conversation.next_seq += 1
                    target = run.snapshot.get("object") or {}
                    page = pages.get(run.page_id)
                    db.add(Message(id=identity(), conversation_id=run.conversation_id,
                                   run_id=run.id, seq=conversation.next_seq,
                                   role="assistant", page_id=run.page_id,
                                   object_type=target.get("type"),
                                   object_id=target.get("id"),
                                   content=f"{page.label if page else run.page_id} · {message}"))
            db.add(AuditRow(instance_id=instance.id, actor=call.owner_id,
                             run_id=call.run_id, action_id=call.action_id, event=event,
                             detail={"call": call.id, "task_id": call.task_id,
                                     "request_id": call.request_id}))
            return True
        if tx is not None:
            return await apply(tx)
        async with sessions() as db, db.begin():
            return await apply(db)

    async def finalize_scene_completion(call_id: str, task_body: dict,
                                        *, recovered: bool = False) -> str:
        """异步任务完成：核验回执 → 领域结果映射 → 原运行（候选须经人工确认）。

        只有结果真实落回原运行（值或待确认候选）才把调用标为完成；
        映射失败/无法安全落回时保留待核对证据，返回准确状态的提示文本。
        """
        async with sessions() as db:
            call = await db.get(ExternalCall, call_id)
            if call is None:
                return "调用不存在"
            run = await db.get(Run, call.run_id)
        if run is None:
            return "原运行不存在"
        source_note = "按原请求查回远端受理，" if recovered else ""
        # R3-01：先以同事务锁定调用与运行——若该调用已完成处理（succeeded/
        # failed）或结果已落为候选/值，迟到的刷新立即幂等返回（不重复构建、
        # 不覆盖人工决定，不误报"无法落回"）；真正失败/未知路径不受影响
        async with sessions() as db, db.begin():
            lock_call = await db.get(ExternalCall, call_id, with_for_update=True)
            if lock_call is None:
                return "调用不存在"
            lock_run = await db.get(Run, lock_call.run_id, with_for_update=True)
            if lock_call.status == "failed":
                return f"{source_note}该远端结果处理已记录为失败（重复刷新不改变，不重发）"
            if lock_call.status == "succeeded":
                action = (await db.get(ActionRecord, lock_run.action_id)
                          if lock_run and lock_run.action_id else None)
                if lock_run is not None and action is not None:
                    labels = {"pending": "待确认", "committed": "已确认保存",
                              "rejected": "已不采用", "stale": "已过期",
                              "external_pending": "已批准远端处理中",
                              "external_succeeded": "远端已完成",
                              "external_failed": "远端明确失败",
                              "needs_review": "待核对"}
                    label = labels.get(action.status, action.status)
                    return (f"{source_note}远端任务已按原编号完成处理；候选当前为"
                            f"「{label}」——重复/迟到刷新不改变既有处理，不重提")
                return (f"{source_note}远端任务已按原编号完成处理"
                        f"（重复刷新不改变既有状态，不重提）")
            if lock_run is not None and \
                    (lock_run.status in {"waiting_action", "succeeded"}
                     or (lock_run.action_id is not None
                         and lock_run.status in {"rejected", "stale"})):
                return (f"{source_note}远端任务已完成并已落为同一候选/结果"
                        "（重复/迟到刷新不重构建、不误标待核对）")
        try:
            applied = await apply_external_completion(run, call, task_body.get("result") or {})
        except ExternalRejected as exc:
            await apply_call_outcome(call_id, None, kind="failed", error=str(exc),
                                     message=f"远端结果被领域核验拒绝："
                                             f"{safe_error_text(str(exc), 200)}（未生效）")
            return (f"{source_note}远端结果被领域核验拒绝：效果未发生；"
                    "如需重作请重新发起（仍须经人工确认）")
        except DomainError as exc:
            await apply_call_outcome(call_id, None, kind="needs_review", error=str(exc),
                                     message=f"远端结果映射暂不可用（待核对）："
                                             f"{safe_error_text(str(exc), 200)}")
            return (f"{source_note}远端任务已完成，但结果无法安全落回原运行："
                    "编号与结果保留为待核对证据，不自动应用也不重发；"
                    "请按 runbook 人工核对处理")
        await _finalize_scene_call(call_id, "succeeded", call.task_id, None,
                                   result=task_body.get("result"))
        async with sessions() as db:
            refreshed = await db.get(Run, call.run_id)
        if applied == "already":
            return (f"{source_note}远端任务已完成并已落为同一候选/结果"
                    "（重复刷新不重构建、不误标待核对）")
        if refreshed is not None and refreshed.status == "waiting_action":
            return (f"{source_note}远端任务已完成：结果经领域核验已形成待确认候选"
                    "（本地业务数据未变化，需人工确认）")
        if refreshed is not None and refreshed.status == "succeeded":
            return f"{source_note}远端任务已完成，结果经领域核验进入原运行"
        return f"{source_note}远端任务已完成"

    async def process_external_send(call_id: str, *, test_hold: bool = False) -> None:
        """执行已批准的远端正式发送（只发生一次）。

        - test_hold（本机验证屏障）：认领前挂起，构造"已批准未发送"状态供真实
          进程退出/重启验证；不使用真实语义。
        - 认领（prepared→submitting）以同事务先提交"发送已开始"，才真正发网络请求。
        - 远端回执经适配器核验身份、领域核验业务语义后落库；明确失败不视为成功，
          不明确一律待核对，绝不自动重发。
        """
        if test_hold:
            hold = app.state.holds.setdefault(call_id, asyncio.Event())
            await hold.wait()
        try:
            claimed = await claim_call_submit(call_id, expect_action=True)
        except Exception as exc:
            # 认领阶段异常（含数据库故障）：不发送，保留证据
            async with sessions() as db, db.begin():
                call = await db.get(ExternalCall, call_id, with_for_update=True)
                if call is not None and call.status == "prepared":
                    call.status = "needs_review"
                    call.error = safe_error_text(f"发送认领异常：{type(exc).__name__}", 300)
                    if call.action_id:
                        action = await db.get(ActionRecord, call.action_id)
                        if action is not None and action.status == "external_pending":
                            action.status = "needs_review"
                            action.error = call.error
                    run = await db.get(Run, call.run_id)
                    if run is not None:
                        run.status = "needs_review"
                        run.error = call.error
            return
        if claimed is None:
            return  # 已被发送/重启恢复/并发路径认领，不重复发送
        if resolved_services.get(claimed.service_id) is None:
            await apply_call_outcome(call_id, None, kind="needs_review",
                                     error=f"外部服务未登记: {claimed.service_id}")
            return
        try:
            envelope = await external_adapter.submit(claimed)
        except ExternalRejected as exc:
            await apply_call_outcome(
                call_id, None, kind="failed", error=exc.detail,
                message=f"远端变更明确拒绝：{safe_error_text(exc.detail, 200)}"
                        f"（远端未写入，未覆盖新事实）")
            return
        except ExternalUncertain as exc:
            await apply_call_outcome(
                call_id, None, kind="needs_review", error=exc.detail,
                message=f"远端提交结果不明（待核对）：{safe_error_text(exc.detail, 200)}；"
                        "不自动重发，可用『刷新状态』安全查询原请求")
            return
        if claimed.mode == "async":
            if not envelope.get("task_id", "").strip() or envelope.get("status") != "pending":
                await apply_call_outcome(
                    call_id, None, kind="needs_review",
                    error="异步受理响应缺少有效任务编号或状态不可核验；不自动重发")
                return
            # 提交响应仅证明受理，不等于业务回执。任务编号与三方状态同事务保存；
            # 状态不明或进程退出时既有 submitting 恢复路径保守进入待核对。
            async with sessions() as db, db.begin():
                call = await db.get(ExternalCall, call_id, with_for_update=True)
                if call is None or call.status != "submitting":
                    return
                action = await db.get(ActionRecord, call.action_id, with_for_update=True)
                run = await db.get(Run, call.run_id, with_for_update=True)
                if action is None or action.status != "external_pending" or run is None:
                    call.status = "needs_review"
                    call.error = "远端已受理，但本地动作或运行状态不一致；不自动重发"
                    call.task_id = envelope["task_id"]
                    return
                call.task_id, call.status, call.error = envelope["task_id"], "accepted", None
                run.status, run.error = "waiting_external", None
                db.add(AuditRow(instance_id=instance.id, actor=call.owner_id,
                                run_id=call.run_id, action_id=call.action_id,
                                event="external_accepted",
                                detail={"call": call.id, "task_id": call.task_id,
                                        "request_id": call.request_id}))
            return
        await complete_remote_send(call_id, envelope)

    async def complete_remote_send(call_id: str, envelope: dict) -> str:
        """远端正式变更回执的领域核验（首次发送与查回共用同一核验路径）。

        不能仅凭请求身份/摘要回显即宣称"已核验完成"：领域必须还核验对象、
        版本与内容等业务语义（R1-02），失效即保留待核对或明确失败，绝不伪称成功。
        """
        # 先锁定调用，再进入领域映射；锁与成功落库同事务提交，重复查询只读终态。
        # 领域若需同库台账，应使用 context["tx"]，不可自行提交或发起网络副作用。
        async with sessions() as db, db.begin():
            call = await db.get(ExternalCall, call_id, with_for_update=True)
            if call is None:
                return "missing"
            if call.status in {"succeeded", "failed"}:
                return "already"
            action = await db.get(ActionRecord, call.action_id)
            snapshot_view = call_view(call)
            if action is None:
                await apply_call_outcome(call_id, None, kind="needs_review", tx=db,
                                         error="远端正式变更缺少关联批准动作：保留待核对")
                return "needs_review"
            try:
                # savepoint 防止领域映射失败后部分台账与待核对状态同时提交。
                async with db.begin_nested():
                    interpretation = await domain.interpret_remote_write(
                        call.owner_id,
                        {"call": snapshot_view, "action_id": action.id,
                         "operation": action.operation, "target": action.target,
                         "payload": action.payload, "envelope": envelope,
                         "tx": ControlledTx(db)})
                    if not isinstance(interpretation, dict) or not isinstance(interpretation.get("display"), str):
                        raise ExternalUncertain("领域回执核验返回不符合契约")
            except ExternalRejected as exc:
                await apply_call_outcome(
                    call_id, None, kind="failed", error=exc.detail, tx=db,
                    message=f"远端变更被领域核验拒绝：{safe_error_text(exc.detail, 200)}（未生效）")
                return "failed"
            except ExternalUncertain as exc:
                await apply_call_outcome(
                    call_id, None, kind="needs_review", error=exc.detail, tx=db,
                    message=f"远端回执无法核验（待核对）：{safe_error_text(exc.detail, 200)}；"
                            f"不自动重发")
                return "needs_review"
            await apply_call_outcome(
                call_id, {"result": interpretation.get("receipt", envelope.get("result")),
                          "display": interpretation["display"]}, tx=db,
                kind="succeeded", message=interpretation["display"])
            return "succeeded"

    def schedule_external_send(call_id: str, *, test_hold: bool = False) -> None:
        task = asyncio.create_task(process_external_send(call_id, test_hold=test_hold))
        app.state.tasks.add(task)

        def finished(done):
            app.state.tasks.discard(done)
            app.state.holds.pop(call_id, None)

        task.add_done_callback(finished)

    async def refresh_external_call(call: ExternalCall) -> str:
        """显式"刷新状态"：只查询已知任务/原请求，绝不重新提交。
        返回本次刷新动作说明（成功重查、暂失败保留、或无需远端调用）。"""
        service = resolved_services.get(call.service_id)
        if service is None:
            return "外部服务未登记，保留证据人工核对"
        if call.status == "accepted" or (call.status == "needs_review" and call.task_id):
            try:
                body = await external_adapter.query_task(call)
            except ExternalQueryFailed:
                return "远端查询暂时失败：已知任务编号保留，未重新提交，可稍后再次刷新"
            except ExternalUncertain as exc:
                updated = await apply_call_outcome(call.id, None, kind="needs_review", error=exc.detail)
                if call.effect == "formal_change" and not updated:
                    return "远端结果已处理（重复/迟到刷新不改变既有状态，不重发）"
                return "查询结果无法核验：已标为待核对，不重发"
            status = body.get("status")
            if status == "completed":
                if call.mode == "async" and call.on_complete is not None:
                    return await finalize_scene_completion(call.id, body)
                return await apply_recovered_completion(call, body, recovered=False)
            if status == "failed":
                updated = await apply_call_outcome(call.id, None, kind="failed",
                                         error=body.get("error") or "远端任务明确失败",
                                         message=f"远端任务明确失败：{body.get('error')}（效果未发生）")
                if call.effect == "formal_change" and not updated:
                    return "远端结果已处理（重复/迟到刷新不改变既有状态，不重发）"
                return "远端任务明确失败，效果未发生"
            return "远端任务仍在处理中（编号已保存，未重复提交）"
        if call.status == "needs_review" and not call.task_id \
                and service.lookup_by_request:
            try:
                body = await external_adapter.query_request(call)
            except ExternalRejected as exc:
                updated = await apply_call_outcome(call.id, None, kind="failed", error=exc.detail,
                                         message="按原请求查询：远端明确未受理该请求（确知未发生）；"
                                                 "如需执行请重新发起，仍须经人工确认")
                if call.effect == "formal_change" and not updated:
                    return "远端结果已处理（重复/迟到刷新不改变既有状态，不重发）"
                return "远端明确未受理该请求；如需执行请重新发起（仍须经人工确认）"
            except ExternalQueryFailed:
                return "远端查询暂时失败：待核对保留，未重新提交，可稍后再次刷新"
            except ExternalUncertain as exc:
                updated = await apply_call_outcome(call.id, None, kind="needs_review", error=exc.detail)
                if call.effect == "formal_change" and not updated:
                    return "远端结果已处理（重复/迟到刷新不改变既有状态，不重发）"
                return "查询结果无法核验：仍为待核对，不重发"
            status = body.get("status")
            task_id = body.get("task_id")
            async with sessions() as db, db.begin():
                locked = await db.get(ExternalCall, call.id, with_for_update=True)
                if (locked is not None and locked.status not in {"succeeded", "failed"}
                        and locked.task_id is None and task_id):
                    locked.task_id = task_id
                    locked.status = "accepted"
                    # 提交已确凿受理且编号找回：运行回到受控等待状态（继续按原
                    # 编号查询；不再显示为待核对；与动作/RNA 的同事务一致性）
                    run = await db.get(Run, locked.run_id, with_for_update=True)
                    if run is not None and run.status == "needs_review":
                        run.status = "waiting_external"
                        run.error = None
                    action = await db.get(ActionRecord, locked.action_id) \
                        if locked.action_id else None
                    if action is not None and action.status == "needs_review":
                        action.status = "external_pending"
                        action.error = None
                    db.add(AuditRow(instance_id=instance.id, actor=locked.owner_id,
                                    run_id=locked.run_id, action_id=locked.action_id,
                                    event="external_recovered",
                                    detail={"call": locked.id, "task_id": task_id,
                                            "request_id": locked.request_id}))
            if status == "completed":
                if call.mode == "async" and call.on_complete is not None:
                    return await finalize_scene_completion(call.id, body, recovered=True)
                return await apply_recovered_completion(call, body, recovered=True)
            if status == "failed":
                updated = await apply_call_outcome(call.id, None, kind="failed",
                                         error=body.get("error") or "远端任务明确失败",
                                         message=f"按原请求查回：远端任务明确失败："
                                                 f"{body.get('error')}（效果未发生）")
                if call.effect == "formal_change" and not updated:
                    return "远端结果已处理（重复/迟到刷新不改变既有状态，不重发）"
                return "按原请求查回：远端任务明确失败，效果未发生"
            return "按原请求查回远端受理（任务编号已保存），任务仍在处理中"
        # prepared/submitting/终态（以及未声明 lookup 的待核对）：不做远端调用，
        # 只做本地安全查看；待核对状态按 runbook 人工核对（发送/提交不自动重发）
        return ("本次只做本地安全查看（状态以本地记录为准，不重发、不提交）；"
                "若为待核对事项请按 runbook 人工核对处理")

    async def apply_recovered_completion(call: ExternalCall, body: dict,
                                         *, recovered: bool) -> str:
        """查回的已完成回执的处理入口（R1-02/R1-03-F03）：

        - 远端正式变更（formal_change）：走与首次发送完全相同的领域业务语义核验
          （`complete_remote_send`），不能仅凭请求身份/摘要回显宣称已核验完成；
        - 同步只读/计算：运行场景已在收口（或中断）时完成过领域核验流程——
          结果无法安全重新应用到原运行时，保留待核对证据并给出人工处理说明，
          不把调用标成让原事项无法再处理的终态。
        """
        if call.effect == "formal_change":
            outcome = await complete_remote_send(call.id, body)
            if outcome == "already":
                return "远端结果已处理（重复/迟到刷新不改变既有状态，不重发）"
            async with sessions() as db:
                fresh = await db.get(ExternalCall, call.id)
            if fresh.status == "succeeded":
                return ("按原请求查回远端受理，回执经适配器与领域核验完成（同一核验路径）"
                        if recovered else "远端变更回执经适配器与领域核验完成")
            if fresh.status == "failed":
                return "查回回执被领域核验拒绝：效果未发生，不重发"
            return "查回回执无法核验：保留待核对，不重发，供人工核对"
        # 同步只读/计算：保存已查回的结果作证据，不自动应用、不终结事项
        async with sessions() as db, db.begin():
            fresh = await db.get(ExternalCall, call.id, with_for_update=True)
            if fresh is None:
                return "调用不存在"
            if fresh.status in ("failed", "succeeded"):
                return "该调用已处理完成，无需重查"
            fresh.result = {"recovered_result": body.get("result"),
                            "envelope_status": body.get("status")}
            fresh.status = "needs_review"
            fresh.error = ("查回已完成回执；但原运行场景无法安全继续应用该结果："
                           "证据保留，供人工核对；如需该结果，请以新请求重新发起场景"
                           "（涉及正式变更仍须经人工确认）")
            db.add(AuditRow(instance_id=instance.id, actor=fresh.owner_id,
                            run_id=fresh.run_id, action_id=fresh.action_id,
                            event="external_recovered_kept",
                            detail={"call": fresh.id, "request_id": fresh.request_id}))
        return ("按原请求查回远端已完成回执：结果与证据已留存（不重复提交）；"
                "原运行场景无法安全继续应用，保留待核对供人工处理（见 runbook）")

    async def route_scene_selection(run_id: str, pending: dict,
                                    history_views: list[dict],
                                    steps: list[dict]) -> tuple[str, dict] | None:
        """CF-WO-006 W02：由工作请求选择场景的执行阶段。

        模型只可选择受理时过滤出的菜单内场景与受控参数；服务端重新校验（含所选
        场景的完整受理校验与草稿基准）后才执行。补问作为本次运行结果提交
        （未执行任何场景，不产生正式业务写入），返回 None。
        """
        snapshot = pending["snapshot"]
        page = pages[pending["page_id"]]
        references = snapshot.get("references") or []
        async with sessions() as db:
            # R1-04：菜单按现行领域场景级授权过滤（受理与执行两处都过滤；
            # 授权在受理后变化时以执行时为准）
            menu = await authorized_menu(db, pending["owner"], pending["page_id"],
                                         snapshot.get("object"))
            # R1-01：实际组装模型请求前复核当前对象与每条显式引用
            allowed_exec = await history_allowance(db, pending["owner"])
            object_ref = snapshot.get("object")
            if object_ref and not await allowed_exec(
                    pending["page_id"], object_ref["type"], object_ref["id"]):
                raise DomainError(
                    "受理后当前对象的访问已被领域规则限制：模型请求未发送；"
                    "请核对最新权限后重新发起（未改指其他对象）", 403, detail_safe=True)
            for item in references:
                origin = item.get("origin") or {}
                ref_object = origin.get("object") or {}
                if not await allowed_exec(item.get("page_id") or pending["page_id"],
                                          ref_object.get("type"),
                                          ref_object.get("id")):
                    raise DomainError(
                        "受理后显式引用的内容已被领域规则限制：模型请求未发送；"
                        "请移除该引用后重新提交", 403, detail_safe=True)
        if not menu:
            raise DomainError("当前没有获准的可选场景（领域场景级授权过滤后为空）；"
                              "请改用明确选择场景入口或联系领域管理员", 422, detail_safe=True)
        resource = get_model_resource(model_resources, manifest.model,
                                      purpose="由工作请求选择场景")
        messages = [system_message(menu)]
        messages.extend(history_message_view(view) for view in history_views)
        messages.append(current_request_message(
            prompt=pending["prompt"], page_label=page.label, page_id=page.id,
            object_ref=snapshot.get("object"), facts=pending["facts"],
            draft=snapshot.get("draft") or {}, references=references))
        # R1-01：步骤证据同时记录送出的消息与来源定位（history/reference），
        # 读取路径按来源对象的现行授权遮蔽内容，保留非敏感定位信息
        record = {"route": ROUTE_SCENE_ID, "status": "running",
                  "model": resource.public_view(),
                  "request": {
                      "sent": sanitize_value(messages, 400),
                      "history_items": [{"message_id": view["id"],
                                         "page_id": view["page_id"],
                                         "object_type": view["object_type"],
                                         "object_id": view["object_id"]}
                                        for view in history_views],
                      "reference_items": [
                          {"page_id": item.get("page_id"),
                           "object_type": ((item.get("origin") or {}).get("object") or {})
                           .get("type"),
                           "object_id": ((item.get("origin") or {}).get("object") or {})
                           .get("id")}
                          for item in references]}}
        steps.append(record)
        try:
            response = await chat_completion(resource, messages)
            record["response"] = sanitize_value(response, 400)
            record["request_tokens"] = response.get("request_tokens")
            content = require_route_shape(response)
            selection = parse_route_response(content)
        except Exception as exc:
            record["status"] = "failed"
            record["error"] = safe_error_detail(exc, 300)
            # CF-WO-012 R1（F02）：错误文本安全性标记（见 call_tool 同名字段）
            record["error_safe"] = bool(getattr(exc, "detail_safe", False))
            # CF-WO-012 W03：分类失败的原始摘要（已脱敏）随步骤留痕供维护者定位
            if getattr(exc, "diagnostic", None):
                record["diagnostic"] = exc.diagnostic
            raise
        if selection["kind"] == "clarify":
            question = selection["question"]
            record["status"] = "succeeded"
            record["decision"] = {"kind": "clarify", "question": question[:200]}
            async with sessions() as db, db.begin():
                run = await db.get(Run, run_id, with_for_update=True)
                if run is None or run.status != "running":
                    return None
                run.steps = deepcopy(steps)
                run.status = "succeeded"
                run.result = {"display": question,
                              "value": {"kind": "clarify", "question": question}}
                conversation = (await db.get(Conversation, run.conversation_id,
                                             with_for_update=True)
                                if run.conversation_id is not None else None)
                if conversation is not None:
                    conversation.next_seq += 1
                    target = run.snapshot.get("object") or {}
                    db.add(Message(id=identity(), conversation_id=run.conversation_id,
                                   run_id=run.id, seq=conversation.next_seq,
                                   role="assistant", page_id=run.page_id,
                                   object_type=target.get("type"),
                                   object_id=target.get("id"),
                                   content=f"{page.label} · 需要补充信息：{question}"
                                           "（未执行任何场景，不产生业务写入）"))
                db.add(AuditRow(instance_id=instance.id, actor=str(run.owner_id),
                                run_id=run.id, action_id=None, event="run_clarified",
                                detail={"scene": ROUTE_SCENE_ID}))
            return None
        scene_id, params = validate_selection(menu, selection)
        # R2-03：模型给出选择后、实际执行领域场景前，按可信用户和页面/对象
        # 重新核验所选场景的现行授权（等待期间被撤权的选择不得执行）
        async with sessions() as db:
            allowed_now = await scene_allowed(db, pending["owner"], scene_id,
                                              pending["page_id"], snapshot.get("object"))
        if not allowed_now:
            record["status"] = "failed"
            record["error"] = safe_error_text(
                f"选择后场景 {scene_id} 的授权已变化或未获准（未执行）", 300)
            # CF-WO-012 R1（F02）宿主固定安全文案；R2（F04）审计：scene_id 已经
            # validate_selection 在现行授权菜单内校验（宿主登记标识，独立可信来源），
            # 其余为固定文本——保持安全标记
            record["error_safe"] = True
            raise DomainError(
                f"模型给出选择后，场景 {scene_id} 的授权已变化或未获准；"
                "本次未执行该场景，未形成候选，业务数据未修改"
                "（已发出的模型请求不承诺撤回），请重新核对后发起", 403, detail_safe=True)
        # 服务端按所选场景重新执行完整受理校验（含候选场景的草稿基准版本核验）
        try:
            validate_request(pending["page_id"], scene_id, snapshot)
        except HTTPException as exc:
            record["status"] = "failed"
            record["error"] = safe_error_text(f"所选场景未通过受理校验（未执行）: {exc.detail}", 300)
            # CF-WO-012 R2（F04）：步骤错误拼入受理校验异常详情（可能含请求草稿
            # 字段/版本等动态内容，无法证明固定安全）——不标安全，派生撤权时保守
            # 遮蔽（正常读取可见，定位不丢失）
            record["error_safe"] = False
            # 运行级文案只保留宿主固定文本（可证明安全，撤权时定位仍可用）；
            # 校验详情脱敏后进 diagnostic（撤权一律遮蔽，审计留痕保留）。
            # CF-WO-013 W02（012-F05）：旧草稿类拒绝改用其宿主固定安全文案
            # （原因＋下一步＋结果，不含版本号等动态内容）——正常运行时对话
            # 与运行读取可见可理解反馈；版本号等定位仍在步骤 error 与
            # diagnostic，遮蔽/脱敏/失败即停/确认语义不变
            fixed_detail = getattr(exc, "safe_detail", None) or (
                "所选场景未通过受理校验（未执行）；"
                "未形成候选，业务数据未修改")
            raise DomainError(
                fixed_detail, 422,
                diagnostic=safe_error_text(f"受理校验失败: {exc.detail}", 300),
                detail_safe=True) from exc
        record["status"] = "succeeded"
        record["decision"] = {"kind": "select", "scene_id": scene_id,
                              "params": sanitize_value(params, 200)}
        return scene_id, params

    async def assist_turn(run_id: str, pending: dict,
                          history_views: list[dict],
                          steps: list[dict]) -> tuple[str, dict, str] | None:
        """CF-WO-011 W02：工作助手（自然多轮对话）的执行阶段。

        模型在页面声明的只读/计算助手步骤内真实调用工具后生成回答；需要正式
        修改时只经宿主伪工具 select_scene 在授权菜单内选择候选场景，服务端按
        与路由相同的规则重新校验后执行（候选仍走公共人工确认）。直接回答作为
        本次运行结果提交时返回 None；选择场景时返回 (scene_id, params, 前导说明)。
        """
        from .agents import run_role_agent, tool_model_spec

        snapshot = pending["snapshot"]
        page = pages[pending["page_id"]]
        references = snapshot.get("references") or []
        async with sessions() as db:
            # 菜单按现行领域场景级授权过滤（与路由同一规则；授权在受理后变化时
            # 以执行时为准）
            menu = await authorized_menu(db, pending["owner"], pending["page_id"],
                                         snapshot.get("object"))
            # 实际组装模型请求前复核当前对象与每条显式引用（同路由 R1-01）
            allowed_exec = await history_allowance(db, pending["owner"])
            object_ref = snapshot.get("object")
            if object_ref and not await allowed_exec(
                    pending["page_id"], object_ref["type"], object_ref["id"]):
                raise DomainError(
                    "受理后当前对象的访问已被领域规则限制：模型请求未发送；"
                    "请核对最新权限后重新发起（未改指其他对象）", 403, detail_safe=True)
            for item in references:
                origin = item.get("origin") or {}
                ref_object = origin.get("object") or {}
                if not await allowed_exec(item.get("page_id") or pending["page_id"],
                                          ref_object.get("type"),
                                          ref_object.get("id")):
                    raise DomainError(
                        "受理后显式引用的内容已被领域规则限制：模型请求未发送；"
                        "请移除该引用后重新提交", 403, detail_safe=True)
        resource = get_model_resource(model_resources, manifest.model,
                                      purpose="工作助手")
        # 助手步骤上下文：只含本页声明的只读/计算步骤（不含任何写入/确认/外部服务）
        ctx = SceneContext(instance_id=instance.id, actor=pending["owner"], run_id=run_id,
                           scene_id=ASSIST_SCENE_ID, snapshot=snapshot,
                           facts=pending["facts"], history=history_views,
                           prompt=pending["prompt"], manifest=manifest, domain=domain,
                           steps=steps, sessions=sessions,
                           foundation_tools=list(page.assistant_tools),
                           references=references)
        # 宿主伪工具 select_scene 只记录选择（不执行任何场景）。
        # CF-WO-012 W01：选择被记录后图随即终止（terminate_tools），不再等待一次
        # 额外模型回复；全部选择收集在 selection_box["all"]，同轮出现不一致的
        # 多个选择时明确失败（不静默取第一个），完全重复的相同选择按一次处理。
        selection_box: dict = {}

        async def assist_call_tool(tool_id: str, payload: dict) -> dict:
            if tool_id == SELECT_SCENE_TOOL:
                scene_id = payload.get("scene_id")
                params = payload.get("params", {})
                if not isinstance(scene_id, str) or not isinstance(params, dict):
                    raise DomainError("select_scene 的参数形态非法（已拒绝，未执行）", 422)
                selection_box.setdefault("all", []).append(
                    {"kind": "select", "scene_id": scene_id, "params": params})
                steps.append({"host_tool": SELECT_SCENE_TOOL, "status": "recorded",
                              "input": sanitize_value(payload, 400)})
                return {"recorded": True,
                        "note": "选择已记录：工作台将立即校验该场景并形成待确认候选，"
                                "仍须人工确认才会保存。"}
            return await ctx.call_tool(tool_id, payload)

        system = assist_system_message(manifest, page, menu)
        record = {"assist": ASSIST_SCENE_ID, "status": "running",
                  "model": resource.public_view(),
                  "request": {
                      "system_preview": system["content"][:400],
                      "history_items": [{"message_id": view["id"],
                                         "page_id": view["page_id"],
                                         "object_type": view["object_type"],
                                         "object_id": view["object_id"]}
                                        for view in history_views],
                      "reference_items": [
                          {"page_id": item.get("page_id"),
                           "object_type": ((item.get("origin") or {}).get("object") or {})
                           .get("type"),
                           "object_id": ((item.get("origin") or {}).get("object") or {})
                           .get("id")}
                          for item in references]}}
        steps.append(record)
        chat_model = build_chat_model(resource, max_tokens=resource.output_reserve)
        try:
            result = await run_role_agent(
                role_id=ASSIST_SCENE_ID,
                instructions="按系统说明完成用户当前工作请求",
                tool_names=[*page.assistant_tools, SELECT_SCENE_TOOL],
                call_tool=assist_call_tool,
                run_input={"goal_input": current_request_message(
                    prompt=pending["prompt"], page_label=page.label, page_id=page.id,
                    object_ref=snapshot.get("object"), facts=pending["facts"],
                    draft=snapshot.get("draft") or {},
                    references=references)["content"]},
                chat_model=chat_model,
                model_note=(f"模型资源（{resource.model} @ {resource.base_url}，"
                            f"{resource.protocol}）"),
                history=history_views, references=references, resource=resource,
                pre_send=ctx._assert_model_authorization,
                system_message=system["content"],
                tool_specs={**{tool.id: tool_model_spec(tool)
                               for tool in manifest.tools
                               if tool.id in page.assistant_tools},
                            SELECT_SCENE_TOOL: SELECT_SCENE_SPEC},
                # CF-WO-012 W01：选择记录后图立即结束，不为无业务用途的额外
                # 自然语言回复再等待模型（校验与候选生成由下方宿主逻辑继续）
                terminate_tools=[SELECT_SCENE_TOOL])
        except Exception as exc:
            record["status"] = "failed"
            record["error"] = safe_error_detail(exc, 300)
            # CF-WO-012 R1（F02）：错误文本安全性标记（见 call_tool 同名字段）
            record["error_safe"] = bool(getattr(exc, "detail_safe", False))
            # CF-WO-012 W03：分类失败的原始摘要（已脱敏）随步骤留痕供维护者定位
            if getattr(exc, "diagnostic", None):
                record["diagnostic"] = exc.diagnostic
            raise
        selections = selection_box.get("all") or []
        if not selections:
            answer = validate_assist_answer(result.get("answer"))
            record["status"] = "succeeded"
            record["decision"] = {"kind": "answer",
                                  "answer_preview": answer[:200]}
            async with sessions() as db, db.begin():
                run = await db.get(Run, run_id, with_for_update=True)
                if run is None or run.status != "running":
                    return None
                # CF-WO-011 R2（F04）：工具实际读取来源随快照持久化（派生撤权判定）
                tool_sources = collect_tool_sources(steps)
                if tool_sources:
                    run.snapshot = {**run.snapshot, "tool_sources": tool_sources}
                run.steps = deepcopy(steps)
                run.status = "succeeded"
                run.result = {"display": answer,
                              "value": {"kind": "answer",
                                        "tool_results": sanitize_value(
                                            result.get("tool_results", {}), 800)}}
                conversation = (await db.get(Conversation, run.conversation_id,
                                             with_for_update=True)
                                if run.conversation_id is not None else None)
                if conversation is not None:
                    conversation.next_seq += 1
                    target = run.snapshot.get("object") or {}
                    db.add(Message(id=identity(), conversation_id=run.conversation_id,
                                   run_id=run.id, seq=conversation.next_seq,
                                   role="assistant", page_id=run.page_id,
                                   object_type=target.get("type"),
                                   object_id=target.get("id"),
                                   content=f"{page.label} · {answer}"))
                db.add(AuditRow(instance_id=instance.id, actor=str(run.owner_id),
                                run_id=run.id, action_id=None, event="run_succeeded",
                                detail={"scene": ASSIST_SCENE_ID}))
            return None
        # CF-WO-012 W01：同轮多个不一致选择——明确失败（不静默取第一个，任何
        # 选择都不执行）；完全相同的重复选择按一次处理（步骤仍逐条留痕）。
        first = selections[0]
        if any(item["scene_id"] != first["scene_id"] or item["params"] != first["params"]
               for item in selections[1:]):
            record["status"] = "failed"
            record["error"] = safe_error_text(
                f"模型同轮给出 {len(selections)} 个不一致的候选选择（均未执行）", 300)
            # CF-WO-012 R1（F02）宿主固定安全文案；R2（F04）审计：插值仅为
            # 宿主计数（整数）——保持安全标记
            record["error_safe"] = True
            raise DomainError(
                f"模型在本轮给出了 {len(selections)} 个不一致的候选选择，无法确定以哪个"
                "为准；均未执行，未形成候选，业务数据未修改。请明确目标后重新发起", 422, detail_safe=True)
        selection = first
        # 模型选择了候选场景：与路由同一规则重新校验（菜单/参数白名单），
        # 再按现行场景级授权与所选场景的完整受理校验后执行。
        # CF-WO-012 W01：图已在选择记录后立即结束——前导说明只取与选择同一条
        # 模型消息的文本内容（可为空），不再依赖一次额外的模型回复。
        preamble = ""
        raw_answer = result.get("answer")
        if isinstance(raw_answer, str) and raw_answer.strip():
            preamble = validate_assist_answer(raw_answer)
        scene_id, params = validate_selection(menu, selection)
        async with sessions() as db:
            allowed_now = await scene_allowed(db, pending["owner"], scene_id,
                                              pending["page_id"], snapshot.get("object"))
        if not allowed_now:
            record["status"] = "failed"
            record["error"] = safe_error_text(
                f"选择后场景 {scene_id} 的授权已变化或未获准（未执行）", 300)
            # CF-WO-012 R1（F02）宿主固定安全文案；R2（F04）审计：scene_id 已经
            # validate_selection 在现行授权菜单内校验（宿主登记标识）——保持安全标记
            record["error_safe"] = True
            raise DomainError(
                f"模型给出选择后，场景 {scene_id} 的授权已变化或未获准；"
                "本次未执行该场景，未形成候选，业务数据未修改"
                "（已发出的模型请求不承诺撤回），请重新核对后发起", 403, detail_safe=True)
        try:
            validate_request(pending["page_id"], scene_id, snapshot)
        except HTTPException as exc:
            record["status"] = "failed"
            record["error"] = safe_error_text(f"所选场景未通过受理校验（未执行）: {exc.detail}", 300)
            # CF-WO-012 R2（F04）：同路由分支——拼接的校验详情不标安全，撤权时
            # 保守遮蔽；运行级只保留宿主固定文本，详情脱敏后进 diagnostic。
            # CF-WO-013 W02（012-F05）：旧草稿类拒绝用其宿主固定安全文案
            # （原因＋下一步＋结果），同路由分支
            record["error_safe"] = False
            fixed_detail = getattr(exc, "safe_detail", None) or (
                "所选场景未通过受理校验（未执行）；"
                "未形成候选，业务数据未修改")
            raise DomainError(
                fixed_detail, 422,
                diagnostic=safe_error_text(f"受理校验失败: {exc.detail}", 300),
                detail_safe=True) from exc
        record["status"] = "succeeded"
        record["decision"] = {"kind": "select", "scene_id": scene_id,
                              "params": sanitize_value(params, 200),
                              # CF-WO-012 W01：证据——本轮记录的选择次数与图早终止
                              "selections_recorded": len(selections),
                              "early_terminated": bool(result.get("early_terminated")),
                              # CF-WO-011 R1（F02）：模型说明原文留存为证据（未经核验，
                              # 展示以领域校验后的结果/候选为准）
                              "preamble_preview": preamble[:200] if preamble else None}
        return scene_id, params, preamble

    async def process_run(run_id: str, delay_ms: int) -> None:
        """执行一个已受理的运行。

        场景计算不在持有数据库事务的情况下进行（步骤调用使用独立的只读会话）；
        结果、候选与消息在一个短事务内一起提交。失败不伪装成功，也不自动重试。
        """
        await asyncio.sleep(delay_ms / 1000)
        hold = app.state.holds.get(run_id)
        if hold is not None:
            await hold.wait()
        steps: list[dict] = []
        detail = ""
        try:
            async with sessions() as db, db.begin():
                run = await db.get(Run, run_id, with_for_update=True)
                if run is None or run.status not in {"accepted", "running"}:
                    return
                run.status = "running"
                pending = {"conversation_id": run.conversation_id, "scene_id": run.scene_id,
                           "page_id": run.page_id, "owner": str(run.owner_id),
                           "snapshot": deepcopy(run.snapshot), "facts": deepcopy(run.facts),
                           "prompt": run.prompt}
                history_ids = list(run.snapshot.get("history_ids", []))
            async with sessions() as db:
                history_rows = (await db.execute(
                    select(Message).where(Message.id.in_(history_ids))
                    .order_by(Message.seq))).scalars().all() if history_ids else []
                # R1-01：实际组装模型请求前，按现行领域规则复核受理时冻结的已选
                # 历史——受理后被撤权的来源不进入模型输入（遮蔽计数保留，不改指
                # 其他对象）；当前对象与显式引用在路由/模型调用处另行复核
                allowed_exec = await history_allowance(db, pending["owner"])
                kept_rows = []
                exec_masked = 0
                for message_row in history_rows:
                    if await allowed_exec(message_row.page_id, message_row.object_type,
                                          message_row.object_id):
                        kept_rows.append(message_row)
                    else:
                        exec_masked += 1
                # R3-01（F09）：执行期同样剔除派生撤权运行的助手消息
                tainted_exec = await derived_tainted_run_ids(db, pending["owner"],
                                                             kept_rows)
                kept_rows, derived_masked = exclude_derived_assistant(
                    kept_rows, tainted_exec)
                exec_masked += derived_masked
            if exec_masked:
                steps.append({"history_recheck": {"masked_after_accept": exec_masked,
                                                  "rule": "execution_time_domain_access"}})
            history_views = [message_view(m, page_labels.get(m.page_id))
                             for m in kept_rows]
            # CF-WO-006：受控自然语言选择——先由模型在授权菜单内选择场景（或补问），
            # 服务端重新校验后执行所选场景；补问已在路由阶段提交为本次结果。
            # CF-WO-011：工作助手——模型先使用页面声明的只读/计算工具形成回答，
            # 或经 select_scene 选择候选场景（同一校验后执行）；直接回答已提交
            nl_params: dict = {}
            assist_preamble = ""
            if pending["scene_id"] == ROUTE_SCENE_ID:
                routed = await route_scene_selection(run_id, pending, history_views, steps)
                if routed is None:
                    return
                pending["scene_id"], nl_params = routed
            elif pending["scene_id"] == ASSIST_SCENE_ID:
                assisted = await assist_turn(run_id, pending, history_views, steps)
                if assisted is None:
                    return
                pending["scene_id"], nl_params, assist_preamble = assisted
                # CF-WO-011 R1（F02）：模型说明原文随运行交给领域做一致性校验
                # （未经核验，仅作校验输入与证据）；不再并入候选消息冒充候选
                pending["assist_reply"] = assist_preamble or None
            declaration = scenes[pending["scene_id"]]
            ctx = SceneContext(instance_id=instance.id, actor=pending["owner"], run_id=run_id,
                               scene_id=pending["scene_id"], snapshot=pending["snapshot"],
                               facts=pending["facts"],
                               history=history_views,
                               prompt=pending["prompt"], manifest=manifest, domain=domain,
                               steps=steps, sessions=sessions,
                               external_executor=execute_scene_call,
                               nl_params=nl_params, model_resources=model_resources,
                               references=pending["snapshot"].get("references"),
                               assist_reply=pending.get("assist_reply"))
            result = await domain.run(pending["scene_id"], ctx)
            if not isinstance(result, dict) or not isinstance(result.get("display"), str):
                raise DomainError("场景返回不符合契约（缺少 display）")
            async with sessions() as db, db.begin():
                run = await db.get(Run, run_id, with_for_update=True)
                if run is None or run.status != "running":
                    return
                # 页面直接运行没有会话：结果只入运行记录，不产生任何 Chat 消息
                conversation = (await db.get(Conversation, run.conversation_id,
                                               with_for_update=True)
                                if run.conversation_id is not None else None)
                target = run.snapshot.get("object") or {}
                page = pages[run.page_id]
                # CF-WO-006：路由运行的场景在执行阶段由模型选择、服务端校验后确定
                run.scene_id = pending["scene_id"]
                # CF-WO-011 R2（F04）：工具实际读取来源随快照持久化（派生撤权判定）
                tool_sources = collect_tool_sources(steps)
                if tool_sources:
                    run.snapshot = {**run.snapshot, "tool_sources": tool_sources}
                run.steps = deepcopy(steps)
                run.continuation = None
                if result.get("kind") == "external_wait":
                    # CF-WO-005：异步外部任务已受理（编号已持久化）；等待期间为
                    # waiting_external，完成后经显式"刷新状态"由领域结果处理器
                    # 映射回原运行/候选，不自动保存正式业务变更
                    call_id = result.get("call_id")
                    task_id = result.get("task_id")
                    if not call_id or not task_id:
                        raise DomainError("外部等待返回缺少调用/任务编号")
                    run.status = "waiting_external"
                    body = (f"{result['display']}（远端任务已受理，处理中；"
                            f"编号 {task_id}；完成后经『刷新状态』取回结果）")
                elif result.get("kind") == "clarify":
                    # CF-WO-011 R1（F02）：领域判定意图冲突/信息不足，明确说明并
                    # 请用户选择（未形成候选、无正式写入；属同会话可继续的对话）
                    run.status = "succeeded"
                    run.result = {"display": result["display"],
                                  "value": result.get("value") or {"kind": "clarify"}}
                    body = result["display"]
                elif declaration.effect == "propose":
                    if result.get("kind") != "proposal":
                        raise DomainError("候选场景未返回候选")
                    if result.get("operation") != declaration.operation:
                        raise DomainError("场景候选操作与声明不一致")
                    candidate_target = result.get("target") or dict(target)
                    if set(candidate_target) - {"type", "id", "version"}:
                        raise DomainError("候选目标包含未知字段")
                    # F01：候选目标必须是受理时固定的那个对象（类型+ID），
                    # 版本必须是受理时版本——受理后对象已变化时，旧草稿不得
                    # 静默绑定新版本（运行明确失败）；领域误返回其他对象同样
                    # 拒绝，不会生成可误写其他对象的动作。
                    if (candidate_target.get("type") != target.get("type")
                            or candidate_target.get("id") != target.get("id")):
                        raise DomainError(
                            "候选目标与受理时固定的原对象不一致，已拒绝生成候选")
                    if "version" not in candidate_target:
                        raise DomainError("候选缺少目标版本")
                    if candidate_target.get("version") != target.get("version"):
                        raise DomainError(
                            "受理后对象版本已变化，候选不绑定新版本；请基于最新数据重新发起")
                    if not isinstance(result.get("payload"), dict) or not result["payload"]:
                        raise DomainError("候选内容无效")
                    # CF-WO-004 W02：显式注册的确认后继续边界——处理器必须已注册、
                    # 输入必须可序列化；冻结标识/领域包版本/输入，与候选同事务保存
                    continuation = validate_continuation(result.get("continuation"))
                    action_id = identity()
                    display = result["display"]
                    db.add(ConfirmationGate.build_request(
                        action_id=action_id, instance_id=instance.id, owner_id=str(run.owner_id),
                        run_id=run.id, operation=declaration.operation, target=candidate_target,
                        package_id=manifest.id, package_version=manifest.version,
                        contract=CONTRACT, payload=result["payload"], display=display))
                    run.action_id, run.status = action_id, "waiting_action"
                    run.continuation = continuation
                    body = f"{display}（未保存，待确认）"
                elif declaration.effect == "read":
                    if result.get("kind") != "value" or "operation" in result:
                        raise DomainError("只读场景返回了写入候选")
                    run.status = "succeeded"
                    run.result = {"display": result["display"], "value": result.get("value")}
                    body = result["display"]
                else:
                    raise DomainError("场景效果未受支持")
                if conversation is not None:
                    conversation.next_seq += 1
                    db.add(Message(id=identity(), conversation_id=run.conversation_id,
                                   run_id=run.id, seq=conversation.next_seq, role="assistant",
                                   page_id=page.id, object_type=target.get("type"),
                                   object_id=target.get("id"),
                                   content=f"{page.label} · {body}"))
                db.add(AuditRow(instance_id=instance.id, actor=str(run.owner_id), run_id=run.id,
                                action_id=run.action_id, event=f"run_{run.status}",
                                detail={"scene": run.scene_id}))
        except Exception as exc:
            # F08：错误信息统一脱敏 + 限长 + 显式标记；留痕保留定位信息。
            # CF-WO-005：远端明确失败与"结果不明（待核对）"可区分，
            # 待核对不伪装成功或失败，也不自动重发。
            # CF-WO-012 W03：用户可见文案准确说明结果与下一步——领域/外部/HTTP
            # 异常使用其自身的准确说明；其余非预期异常不直接回显内部原始文本，
            # 原始摘要（已脱敏）转入 diagnostic 随审计与步骤留痕供维护者定位。
            uncertain = isinstance(exc, ExternalUncertain)
            diagnostic = getattr(exc, "diagnostic", None)
            detail = safe_error_detail(exc, 400)
            brief = safe_error_detail(exc, 180)
            # CF-WO-012 R1（F02）：运行级错误文本安全性标记——宿主固定安全文案
            # （非预期异常兜底、宿主授权停止定位、模型失败分类、受理校验）不回显
            # 来源内容，派生撤权的读取遮蔽予以保留；领域/外部错误文本可能引用
            # 来源内容，撤权后随读取遮蔽（审计留痕不变，供维护者定位）。
            if not isinstance(exc, (DomainError, ExternalRejected, ExternalUncertain,
                                    ExternalQueryFailed, HTTPException)):
                diagnostic = diagnostic or f"{type(exc).__name__}: {detail}"
                detail = brief = (
                    "本次处理未完成，未形成候选，业务数据未修改；"
                    "可稍后重试，若反复出现请联系维护者查看运行记录")
                error_safe = True
            else:
                # CF-WO-012 R2（F04）：HTTPException 不再一律视为安全——其 detail
                # 可能拼接请求草稿字段名等动态内容（如 validate_request 的白名单
                # 文案），无法证明固定安全；统一按 detail_safe 标记判定，无法确认
                # 的动态内容保守遮蔽（正常读取不受影响）
                error_safe = bool(getattr(exc, "detail_safe", False))
            terminal = "needs_review" if uncertain else "failed"
            label = "远端结果不明（待核对）：" if uncertain else "处理失败："
            async with sessions() as db, db.begin():
                run = await db.get(Run, run_id, with_for_update=True)
                if run is not None and run.status in {"accepted", "running"}:
                    run.status, run.error = terminal, detail
                    # CF-WO-011 R2（F04）：失败运行同样持久化工具实际来源；
                    # CF-WO-012 R1（F02）：错误文本安全性标记随快照持久化，
                    # 供读取遮蔽区分宿主固定安全文案与可能含来源内容的错误
                    snapshot_update: dict = {"error_safe": error_safe}
                    tool_sources = collect_tool_sources(steps)
                    if tool_sources:
                        snapshot_update["tool_sources"] = tool_sources
                    run.snapshot = {**run.snapshot, **snapshot_update}
                    run.steps = deepcopy(steps)
                    conversation = (await db.get(Conversation, run.conversation_id,
                                                 with_for_update=True)
                                    if run.conversation_id is not None else None)
                    if conversation is not None:
                        conversation.next_seq += 1
                        target = run.snapshot.get("object") or {}
                        db.add(Message(id=identity(), conversation_id=run.conversation_id,
                                       run_id=run.id, seq=conversation.next_seq,
                                       role="assistant", page_id=run.page_id,
                                       object_type=target.get("type"), object_id=target.get("id"),
                                       content=f"{label}{brief}"))
                    db.add(AuditRow(instance_id=instance.id, actor=str(run.owner_id),
                                    run_id=run_id, action_id=None, event=f"run_{terminal}",
                                    detail={"message": detail,
                                            # CF-WO-012 W03：原始异常摘要（已脱敏）
                                            # 只入审计留痕，不作用户可见文案
                                            "diagnostic": diagnostic,
                                            "steps": steps[-3:]}))

    async def accept_run(user, *, entry: str, scene_id: str, snapshot: dict, prompt: str,
                         request_id: str, digest: str,
                         conversation_id: str | None,
                         reference_ids: list[str] | None = None) -> tuple[dict, bool]:
        """受理一次运行（Chat 会话内或页面直接）：同一套注册校验、身份权威、
        领域核验、快照固定与 `(owner, request_id)` 防重。

        同一请求标识 + 相同输入（同一入口）找回原运行；同标识不同输入或不同
        入口（摘要含入口标记）明确冲突。页面直接运行无会话历史、不产生消息。
        CF-WO-006：scene_id 为 foundation.route 时（仅 Chat 入口）为受控自然语言
        选择——受理时按模型容量预算固定历史选择、校验显式引用并冻结引用视图；
        模型未配置/不可用或必要内容超预算在受理期明确失败。
        """
        async with sessions() as db, db.begin():
            # 账号行锁串行化同一用户的受理（防重检查的读改写）
            await db.get(Account, user.id, with_for_update=True)
            conversation = (await owned_conversation(db, conversation_id, user, lock=True)
                            if conversation_id is not None else None)
            old = (await db.execute(
                select(Run).where(Run.owner_id == user.id, Run.request_id == request_id)
            )).scalar_one_or_none()
            if old is not None:
                if old.payload_hash != digest:
                    raise HTTPException(
                        409, "请求标识已被不同输入使用（同一标识不能换输入或跨入口复用）")
                return {"id": old.id, "replayed": True}, False
            if scene_id == ROUTE_SCENE_ID and conversation_id is None:
                raise HTTPException(422, "由工作请求选择场景只在 Chat 会话内可用")
            if scene_id == ASSIST_SCENE_ID and conversation_id is None:
                raise HTTPException(422, "工作助手只在 Chat 会话内可用")
            facts = await domain.prepare(db, str(user.id), snapshot)
            if snapshot.get("object") is None and facts:
                raise HTTPException(422, "无对象页面不应返回对象事实")
            if conversation is not None:
                # CF-WO-006 R1-02：显式引用在任何 Chat 入口都经同一校验并冻结
                # （同会话、截点前、当前有权；无权/不存在引用受理期 422）
                refs = await load_references(db, conversation, str(user.id),
                                             reference_ids or [])
                if refs:
                    snapshot["references"] = refs
                if scene_id == ROUTE_SCENE_ID:
                    # CF-WO-006 W02/W03：受理时冻结——可信用户/实例/页面/对象/草稿、
                    # 显式引用（同会话、截点前、有权）与按模型容量预算选择的历史；
                    # 用户随后切页/另发请求或迟到回答都不改变本次已选内容
                    resource = get_model_resource(model_resources, manifest.model,
                                                  purpose="由工作请求选择场景")
                    menu = await authorized_menu(db, str(user.id),
                                                 snapshot["page_id"],
                                                 snapshot.get("object"))
                    page = pages[snapshot["page_id"]]
                    fixed = [system_message(menu),
                             current_request_message(
                                 prompt=prompt, page_label=page.label, page_id=page.id,
                                 object_ref=snapshot.get("object"), facts=facts,
                                 draft=snapshot.get("draft") or {}, references=refs)]
                    history_ids, history_meta = await select_history_route(
                        db, conversation, str(user.id), fixed_messages=fixed,
                        capacity=resource.context_capacity,
                        output_reserve=resource.output_reserve)
                elif scene_id == ASSIST_SCENE_ID:
                    # CF-WO-011：工作助手受理时同样冻结历史选择与引用——按模型容量
                    # 预算并为系统说明/工具定义预留固定估算；执行期逐轮预算闸为权威
                    resource = get_model_resource(model_resources, manifest.model,
                                                  purpose="工作助手")
                    menu = await authorized_menu(db, str(user.id),
                                                 snapshot["page_id"],
                                                 snapshot.get("object"))
                    page = pages[snapshot["page_id"]]
                    fixed = [assist_system_message(manifest, page, menu),
                             current_request_message(
                                 prompt=prompt, page_label=page.label, page_id=page.id,
                                 object_ref=snapshot.get("object"), facts=facts,
                                 draft=snapshot.get("draft") or {}, references=refs)]
                    history_ids, history_meta = await select_history_route(
                        db, conversation, str(user.id), fixed_messages=fixed,
                        capacity=resource.context_capacity,
                        output_reserve=resource.output_reserve,
                        extra_reserve=AGENT_FIXED_RESERVE)
                else:
                    scene_decl = scenes.get(scene_id)
                    if scene_decl is not None and scene_decl.model:
                        # CF-WO-006 R2-02：声明模型的显式场景同样按模型容量预算
                        # 选择历史（近似口径；角色说明/工具定义按固定预留估算，
                        # 执行期逐次预算闸为权威），不能选完再整个失败
                        resource = get_model_resource(model_resources, scene_decl.model,
                                                      purpose=f"场景 {scene_id}")
                        page = pages[snapshot["page_id"]]
                        fixed = [current_request_message(
                            prompt=prompt, page_label=page.label, page_id=page.id,
                            object_ref=snapshot.get("object"), facts=facts,
                            draft=snapshot.get("draft") or {}, references=refs)]
                        history_ids, history_meta = await select_history_route(
                            db, conversation, str(user.id), fixed_messages=fixed,
                            capacity=resource.context_capacity,
                            output_reserve=resource.output_reserve,
                            extra_reserve=AGENT_FIXED_RESERVE)
                    else:
                        # CF-WO-003 W02：受理时固定历史截点——先按会话/用户/领域规则
                        # 确定允许内容，再按简化预算（消息数/字符数）从最近向前整段选取；
                        # 选择结果与说明一并冻结进快照，后续切页/编辑草稿/切会话或迟到
                        # 回答都不改变本次已选历史。
                        history_ids, history_meta = await select_history(db, conversation,
                                                                         str(user.id))
                snapshot["history_ids"] = history_ids
                snapshot["history_meta"] = history_meta
                conversation.next_seq += 1
                request_seq, history_cut = conversation.next_seq, conversation.next_seq
            else:
                request_seq, history_cut = 0, 0
            run = Run(id=identity(), owner_id=user.id, conversation_id=conversation_id,
                      request_id=request_id, payload_hash=digest,
                      page_id=snapshot["page_id"], scene_id=scene_id,
                      prompt=prompt, request_seq=request_seq,
                      snapshot=snapshot, facts=facts, history_cut=history_cut,
                      status="accepted")
            db.add(run)
            await db.flush()
            if conversation is not None:
                target = snapshot.get("object") or {}
                db.add(Message(id=identity(), conversation_id=conversation_id, run_id=run.id,
                               seq=conversation.next_seq, role="user", content=prompt,
                               page_id=snapshot["page_id"], object_type=target.get("type"),
                               object_id=target.get("id")))
            db.add(AuditRow(instance_id=instance.id, actor=str(user.id), run_id=run.id,
                            action_id=None, event="run_accepted",
                            detail={"scene": scene_id, "page": snapshot["page_id"],
                                    "entry": entry}))
            return {"id": run.id, "replayed": False}, True

    def schedule_run(run_id: str, delay_ms: int, hold_result: bool) -> None:
        if hold_result:
            app.state.holds[run_id] = asyncio.Event()
        task = asyncio.create_task(process_run(run_id, delay_ms))
        app.state.tasks.add(task)

        def finished(done):
            app.state.tasks.discard(done)
            app.state.holds.pop(run_id, None)

        task.add_done_callback(finished)

    @app.post("/api/sessions/{conversation_id}/turns", status_code=202)
    async def start_turn(conversation_id: str, payload: RunCreate, user=Depends(active_user)):
        """Chat 请求：服务端确定用户/实例，受理时固化页面快照与历史截点。

        scene_id 为 foundation.route（CF-WO-006）时是"由工作请求选择场景"入口：
        同一受理/冻结/防重管线，模型在授权菜单内选择场景或补问。"""
        snapshot = payload.page.model_dump(mode="json")
        validate_request(payload.page.page_id, payload.scene_id, snapshot)
        encoded = json.dumps({"session": conversation_id, "body": payload.model_dump()},
                             ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        entry = ("chat_route" if payload.scene_id == ROUTE_SCENE_ID
                 else "chat_assist" if payload.scene_id == ASSIST_SCENE_ID
                 else "chat")
        reference_ids = (payload.references.message_ids if payload.references else None)
        response, created = await accept_run(
            user, entry=entry, scene_id=payload.scene_id, snapshot=snapshot,
            prompt=payload.prompt, request_id=payload.request_id, digest=digest,
            conversation_id=conversation_id, reference_ids=reference_ids)
        if created:
            schedule_run(response["id"], payload.delay_ms, payload.hold_result)
        return response

    @app.post("/api/runs", status_code=202)
    async def start_page_run(payload: PageRunCreate, user=Depends(active_user)):
        """页面直接运行（无会话）：领域页面经公共入口直接发起已注册场景。

        与 Chat 请求共用注册校验、领域核验、快照固定与防重；不创建/绑定会话，
        不产生任何 Chat 消息；结果归属受理时固定的页面与对象，经
        `GET /api/pages/{page_id}/runs` 或 `GET /api/runs/{id}` 找回。
        """
        snapshot = payload.page.model_dump(mode="json")
        validate_request(payload.page.page_id, payload.scene_id, snapshot)
        encoded = json.dumps({"entry": "page", "body": payload.model_dump()},
                             ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        response, created = await accept_run(
            user, entry="page", scene_id=payload.scene_id, snapshot=snapshot,
            prompt=payload.prompt, request_id=payload.request_id, digest=digest,
            conversation_id=None)
        if created:
            schedule_run(response["id"], payload.delay_ms, payload.hold_result)
        return response

    @app.get("/api/pages/{page_id}/runs")
    async def page_runs(page_id: str, object_type: str | None = None,
                        object_id: str | None = None, user=Depends(active_user)):
        """页面找回：本人 + 原页面 + 原对象（类型与 ID 一起匹配）的服务端权威状态。

        不依赖浏览器内存或当前 Chat 会话：返回在途（accepted/running）、待确认
        （waiting_action）与中断（interrupted）运行，以及最近完成的运行
        （含页面直接运行的已保存结果与失败）。多个待确认候选分别列出、可分别处理。
        """
        page = pages.get(page_id)
        if page is None:
            raise HTTPException(404, "页面未在领域包注册")
        if page.object_type is None or (page.object_optional and object_type is None and object_id is None):
            if object_type is not None or object_id is not None:
                raise HTTPException(422, "该页面不绑定业务对象，查询不能携带对象")
            object_filter = func.json_extract_path_text(Run.snapshot, "object").is_(None)
        else:
            if not object_type or not object_id:
                raise HTTPException(422, "该页面的运行查询需要对象类型与对象标识")
            if object_type != page.object_type:
                raise HTTPException(422, "页面与对象类型不匹配")
            object_filter = (
                (func.json_extract_path_text(Run.snapshot, "object", "type") == object_type)
                & (func.json_extract_path_text(Run.snapshot, "object", "id") == object_id))
        async with sessions() as db:
            # R1-01：找回链路先过领域历史访问规则，不能仅凭运行属于当前用户就返回
            await check_history_access(
                db, str(user.id), page_id,
                {"type": object_type, "id": object_id} if object_type and object_id else None)
            attention = (await db.execute(
                select(Run).where(Run.owner_id == user.id, Run.page_id == page_id,
                                  object_filter,
                                  Run.status.in_(("accepted", "running", "waiting_action",
                                                  "continuation_ready",
                                                  "continuation_running",
                                                  "waiting_external", "needs_review",
                                                  "interrupted")))
                .order_by(Run.created_at.desc()))).scalars().all()
            # CF-WO-004 R2-01："业务已保存、后续未完成"的继续终态是需留意事项：
            # 与普通最近成功分开保留，不因后续成功记录被静默挤出；
            # 首版按受理时间保留最近 UNFINISHED_LIMIT 条（历史边界，见契约）。
            unfinished = (await db.execute(
                select(Run).where(Run.owner_id == user.id, Run.page_id == page_id,
                                  object_filter,
                                  Run.status.in_((("continuation_failed",
                                                   "continuation_interrupted",
                                                   "continuation_unavailable"))))
                .order_by(Run.created_at.desc()).limit(UNFINISHED_LIMIT))).scalars().all()
            finished = (await db.execute(
                select(Run).where(Run.owner_id == user.id, Run.page_id == page_id,
                                  object_filter,
                                  Run.status.in_((("succeeded", "failed",
                                                   "rejected", "stale"))))
                .order_by(Run.created_at.desc()).limit(10))).scalars().all()
            runs = list(attention) + list(unfinished) + list(finished)
            ids = [run.action_id for run in runs if run.action_id]
            actions = (await db.execute(
                select(ActionRecord).where(ActionRecord.id.in_(ids)))).scalars().all() if ids else []
            by_id = {a.id: a for a in actions}
            # CF-WO-005：随运行下发其本地调用记录（含已保存任务编号），
            # 页面/会话均据此展示处理中、明确失败与待核对状态
            all_calls = (await db.execute(
                select(ExternalCall).where(ExternalCall.run_id.in_([r.id for r in runs]))
            )).scalars().all() if runs else []
            calls_by_run: dict[str, list] = {}
            for call in all_calls:
                calls_by_run.setdefault(call.run_id, []).append(call)
            run_views = []
            for run in runs:
                view = run_view(run, by_id.get(run.action_id),
                                calls_by_run.get(run.id))
                run_views.append(await mask_run_view_for_read(db, str(user.id), view))
            return {"page_id": page_id, "runs": run_views}

    async def check_history_access(db, actor: str, page_id: str, object_ref: dict | None) -> None:
        """R1-01：历史内容访问由领域规则决定。领域未实现 `history_access` 时
        默认允许（草案兼容，见契约文档）；拒绝时 403，不返回快照/事实/结果/候选。
        ref 只含对象类型与 ID——历史访问不按对象版本判定，版本变化不丢失
        待处理事项。"""
        checker = getattr(domain, "history_access", None)
        if checker is None:
            return
        ref = {"page_id": page_id,
               "object": ({"type": object_ref["type"], "id": object_ref["id"]}
                          if object_ref else None)}
        if not await checker(db, actor, ref):
            raise HTTPException(403, "领域规则不允许访问该对象的历史内容")

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str, user=Depends(active_user)):
        async with sessions() as db:
            run = await db.get(Run, run_id)
            if run is None or str(run.owner_id) != str(user.id):
                raise HTTPException(404, "未找到运行")
            await check_history_access(db, str(user.id), run.page_id,
                                       run.snapshot.get("object"))
            action = await db.get(ActionRecord, run.action_id) if run.action_id else None
            external_calls = (await db.execute(
                select(ExternalCall).where(ExternalCall.run_id == run.id)
                .order_by(ExternalCall.created_at))).scalars().all()
            return await mask_run_view_for_read(
                db, str(user.id), run_view(run, action, external_calls))

    @app.get("/api/scenes/{scene_id}/capabilities")
    async def scene_capabilities(scene_id: str, user=Depends(active_user)):
        """场景可用能力公开清单；模型/场景侧永远不含确认与正式写入入口。"""
        scene = scenes.get(scene_id)
        if scene is None or not scene.public:
            raise HTTPException(404, "未找到场景")
        return {"scene_id": scene.id, "effect": scene.effect, "tools": scene.tools,
                "external": list(getattr(scene, "external", []) or []),
                "actions": ["propose_candidate"] if scene.effect == "propose" else ["read_result"],
                "operation": scene.operation if scene.effect == "propose" else None,
                "excluded": ["confirm_action", "reject_action", "direct_formal_write"]}

    # CF-WO-006 R2-01（F05）：R0 路由步骤的 request 是直接的消息列表（R1 起为
    # 带 sent/history_items/reference_items 的对象）。旧记录的历史条目按内容中的
    # "[来源:页面 · 对象 类型:id]" 前缀尽力定位来源；无法定位时按保守遮蔽处理。
    import re as _re
    OLD_ORIGIN_RE = _re.compile(r"^\[来源:[^\]]* · 对象 (\S+):(\S+)\]")

    async def mask_run_view_for_read(db, actor: str, view: dict) -> dict:
        """R1-01/R2-01/R2-04：运行视图读取遮蔽（按来源对象**现行**领域规则）。

        - 冻结的显式引用（references/route_references）逐条遮蔽（保留定位）；
        - 路由步骤中的历史消息（R1 对象形态与 R0 列表形态）按来源遮蔽；
        - R2-04：使用了历史/引用的运行，其来源撤权后对模型回应、执行结果做
          保守遮蔽（保留状态与非敏感定位；恢复权限后随读取还原），关联助手
          消息在会话读取处一并遮蔽。不向其他会话或用户开放任何内容。
        - CF-WO-012 R1（F02）：派生撤权时运行级错误与步骤 error/diagnostic
          同样遮蔽（旧版 run.error 与 W03 新增 diagnostic 都证实可回显来源
          内容）；审计留痕不随读取遮蔽变化，供维护者定位。
        """
        snapshot = view.get("snapshot") or {}
        steps_view = view.get("steps") or []
        has_refs = bool(snapshot.get("references") or snapshot.get("route_references"))
        has_route = any(isinstance(step, dict) and step.get("route") == ROUTE_SCENE_ID
                        for step in steps_view)
        # CF-WO-011：工作助手步骤同样把历史/引用送入模型，读取遮蔽一视同仁
        has_assist = any(isinstance(step, dict) and step.get("assist") == ASSIST_SCENE_ID
                         for step in steps_view)
        has_agent = any(isinstance(step, dict) and step.get("agent")
                        for step in steps_view)
        # CF-WO-011 R2（F04）：工具实际读取来源纳入读取遮蔽判定
        has_tool_sources = bool(snapshot.get("tool_sources")) or any(
            isinstance(step, dict) and step.get("sources") for step in steps_view)
        if not (has_refs or has_route or has_assist or has_agent or has_tool_sources):
            return view
        allowed = await history_allowance(db, actor)
        derived_denied = False
        # 1) 冻结的显式引用（新旧两种键名）
        for key in ("references", "route_references"):
            items = snapshot.get(key)
            if not items:
                continue
            masked_items = []
            for item in items:
                origin = item.get("origin") or {}
                obj = origin.get("object") or {}
                if await allowed(item.get("page_id"), obj.get("type"), obj.get("id")):
                    masked_items.append(item)
                else:
                    derived_denied = True
                    masked_items.append({"masked": True, "role": item.get("role"),
                                         "content": "【已按源对象现行授权遮蔽】",
                                         "origin": origin})
            snapshot[key] = masked_items
        # 2) 路由步骤中的历史与引用内容（R1 对象形态 / R0 列表形态兼容）
        for step in steps_view:
            if not isinstance(step, dict) or step.get("route") != ROUTE_SCENE_ID:
                continue
            request = step.get("request")
            if isinstance(request, list):
                # R0 形态：sent[0]=system、末条=当前请求，中间为历史（来源前缀定位）
                sent = [dict(entry) for entry in request]
                for index in range(1, max(1, len(sent) - 1)):
                    content = str(sent[index].get("content") or "")
                    match = OLD_ORIGIN_RE.match(content)
                    if match and not await allowed(None, match.group(1), match.group(2)):
                        sent[index]["content"] = "【该历史内容已按源对象现行授权遮蔽】"
                        derived_denied = True
                if derived_denied and sent:
                    sent[-1]["content"] = ("【本次请求消息含已按源对象现行授权遮蔽的"
                                           "引用（旧格式记录，无法逐条定位）】")
                step["request"] = sent
            elif isinstance(request, dict):
                sent = list(request.get("sent") or [])
                history_items = request.get("history_items") or []
                reference_items = request.get("reference_items") or []
                if history_items and len(sent) >= len(history_items) + 2:
                    for index, item in enumerate(history_items):
                        if not await allowed(item.get("page_id"),
                                             item.get("object_type"),
                                             item.get("object_id")):
                            entry = dict(sent[1 + index])
                            entry["content"] = "【该历史内容已按源对象现行授权遮蔽】"
                            sent[1 + index] = entry
                            derived_denied = True
                reference_denied = False
                for item in reference_items:
                    if not await allowed(item.get("page_id"),
                                         item.get("object_type"),
                                         item.get("object_id")):
                        reference_denied = True
                if reference_denied and sent:
                    entry = dict(sent[-1])
                    entry["content"] = ("【本次请求消息含已按源对象现行授权遮蔽的引用；"
                                        "引用定位见同步骤 reference_items】")
                    sent[-1] = entry
                    derived_denied = True
                request["sent"] = sent
        # 2b) CF-WO-011 R2（F04）：工具调用实际读取的来源对象被撤权时，该工具
        #     步骤的输出与 Agent 工具结果摘要一并遮蔽（保留步骤定位）；派生
        #     判定（3）会同时遮蔽运行结果与模型回应
        for step in steps_view:
            if not isinstance(step, dict):
                continue
            step_sources = step.get("sources")
            if not step_sources:
                continue
            source_denied = False
            for item in step_sources:
                if not await allowed(None, item.get("type"), item.get("id")):
                    source_denied = True
                    break
            if source_denied:
                if "output" in step:
                    step["output"] = {"masked": True,
                                      "note": "【该工具结果已按来源对象现行授权遮蔽】"}
                if "tool_results" in step:
                    step["tool_results"] = {"masked": True,
                                            "note": "【该工具结果已按来源对象现行授权遮蔽】"}
                derived_denied = True
        # 3) R2-04/R4-01/R5-01：派生遮蔽——与历史选择/显式引用共用同一会话级
        #    链式判定：该运行模型输入所用来源（引用、已选历史及其链式派生）被
        #    撤权或无法确认时，其模型回应与执行结果不再以明文展示（保守遮蔽，
        #    保留状态与非敏感定位）
        if not derived_denied and (has_route or has_assist or has_agent
                                   or has_tool_sources):
            conversation_id = view.get("conversation_id")
            if conversation_id:
                tainted = await conversation_derived_tainted(domain, db, actor,
                                                             conversation_id)
                derived_denied = view.get("id") in tainted
            else:
                derived_denied = await run_derived_denied(db, allowed, snapshot)
        if derived_denied:
            # CF-WO-012 R1（F02）：运行级错误可能回显来源内容（旧版 run.error
            # 已被证实存在此通道）——派生撤权时遮蔽；宿主固定安全文案
            # （snapshot.error_safe：授权停止定位、模型失败分类等）属非敏感
            # 定位，保留原样。审计留痕不随读取遮蔽变化，供维护者定位。
            if view.get("error") and not snapshot.get("error_safe"):
                view["error"] = ("【该错误信息可能包含已按源对象现行授权遮蔽的内容"
                                 "（运行状态与步骤定位保留）】")
            result = view.get("result")
            if isinstance(result, dict) and result.get("display"):
                view["result"] = {
                    "display": "【该结果可能包含已按源对象现行授权遮蔽的内容（保留运行状态）】",
                    "value": {"masked": True}}
            # CF-WO-011 R3（F06）：运行视图中的**候选动作**同样按实际来源遮蔽——
            # 撤权后不得经会话/运行/页面找回读到候选内容（保留状态与定位）
            action = view.get("action")
            if isinstance(action, dict):
                view["action"] = {
                    "id": action.get("id"), "status": action.get("status"),
                    "decision": action.get("decision"),
                    "operation": action.get("operation"),
                    "target": action.get("target"),
                    "display": "【该候选内容已按来源对象现行授权遮蔽，恢复权限后可见】",
                    "payload": {"masked": True}, "receipt": None,
                    "error": action.get("error"), "run_id": action.get("run_id"),
                    "masked": True}
            for step in steps_view:
                # CF-WO-012 R1（F02）：步骤错误与 diagnostic（W03 新增留痕）可能
                # 回显来源内容（如供应商错误回显已读对象、领域异常消息引用对象
                # 内容）——派生撤权时遮蔽；宿主固定安全文案（error_safe）保留。
                # diagnostic 是原始异常摘要通道，撤权时一律遮蔽。审计留痕不随
                # 读取遮蔽变化，仍供维护者按现行授权规则定位。
                if isinstance(step, dict):
                    if step.get("error") and not step.get("error_safe"):
                        step["error"] = "【该步骤错误信息已按来源对象现行授权遮蔽】"
                    if step.get("diagnostic"):
                        step["diagnostic"] = "【该诊断信息已按来源对象现行授权遮蔽】"
                if isinstance(step, dict) and (step.get("route") == ROUTE_SCENE_ID
                                               or step.get("assist") == ASSIST_SCENE_ID):
                    if isinstance(step.get("response"), dict):
                        response = dict(step["response"])
                        if response.get("content"):
                            response["content"] = "【该模型回应已按源对象现行授权遮蔽】"
                        step["response"] = response
                    if isinstance(step.get("decision"), dict):
                        # 选择/补问/回答记录同样可能直接引用来源内容：按种类保留，遮蔽文本
                        step["decision"] = {"kind": step["decision"].get("kind"),
                                            "masked": True,
                                            "note": "【已按源对象现行授权遮蔽】"}
                # CF-WO-011 R3（F06）：宿主 select_scene 记录的受控参数同样是
                # 派生候选内容——来源撤权时一并遮蔽（保留步骤定位）
                if isinstance(step, dict) and step.get("host_tool") == SELECT_SCENE_TOOL:
                    step["input"] = {"masked": True,
                                     "note": "【该选择参数已按来源对象现行授权遮蔽】"}
                # CF-WO-011 R3（F06）：派生撤权运行中，工具步骤的入参与结果都
                # 可能携带来源内容（含无来源标记的纯计算步骤）——保守一并遮蔽
                if isinstance(step, dict) and step.get("tool"):
                    if isinstance(step.get("input"), dict):
                        step["input"] = {"masked": True,
                                         "note": "【该工具入参已按来源对象现行授权遮蔽】"}
                    if "output" in step:
                        step["output"] = {"masked": True,
                                          "note": "【该工具结果已按来源对象现行授权遮蔽】"}
                if isinstance(step, dict) and step.get("agent") \
                        and "tool_results" in step:
                    step["tool_results"] = {"masked": True,
                                            "note": "【该工具结果已按来源对象现行授权遮蔽】"}
            view["derived_masked"] = True
        view["snapshot"] = snapshot
        return view

    # ------------------------------------------------------------ 人工确认

    async def domain_handler(tx: AsyncSession, request: dict) -> dict:
        if (request["instance_id"] != instance.id or request["package_id"] != manifest.id
                or request["package_version"] != manifest.version or request["contract"] != CONTRACT):
            raise ActionConflict("候选绑定的领域版本与当前实例不一致，不得按新版本执行")
        operation = operations.get(request["operation"])
        if operation is None or operation.model_visible:
            raise ActionConflict("候选操作未注册或不允许写入")
        run = await tx.get(Run, request["run_id"], with_for_update=True)
        if run is None or run.action_id != request["action_id"]:
            raise ActionConflict("候选与原运行不一致")
        # CF-WO-011 R3（F06）：确认前以该候选绑定的**实际来源**（冻结引用、
        # 已选历史来源、工具实际读取对象）按**现行**领域授权复核——无权或
        # 无法确认时不得产生正式写入或远端副作用；动作保持待确认（本次冲突
        # 明确告知），恢复授权后可再次确认。不承诺跨库/远端原子性。
        if run.conversation_id is not None:
            tainted = await conversation_derived_tainted(
                domain, tx, str(request["actor"]), run.conversation_id)
            source_denied = run.id in tainted
        else:
            allowed_confirm = await history_allowance(tx, str(request["actor"]))
            source_denied = await run_derived_denied(tx, allowed_confirm,
                                                     run.snapshot or {})
        if source_denied:
            raise ActionConflict(
                "候选的实际来源（引用/历史/工具读取对象）已被领域规则限制或无法"
                "确认：已阻止本次正式写入，候选保持待确认；请核对权限后重新确认，"
                "或不采用该候选")
        try:
            if operation.effect == "remote_write":
                # CF-WO-005：远端正式变更的批准——同库事务内只持久化发送意图
                # （prepared），绝不在本事务内发起网络副作用；发送在提交后
                # 由发送调度执行，明确开始的意图可按规则启动或待核对。
                if operation.service not in resolved_services:
                    raise ActionConflict("远端写入操作的适配器未登记，拒绝批准")
                plan = await domain.plan_remote_write(
                    ControlledTx(tx), request["actor"], request["operation"],
                    request["target"], request["payload"])
                if (not isinstance(plan, dict)
                        or plan.get("service") != operation.service
                        or not isinstance(plan.get("body"), dict) or not plan["body"]):
                    raise ActionConflict("领域远端计划与候选声明不一致，拒绝执行")
                service = resolved_services[operation.service]
                call_id = identity()
                db_call = ExternalCall(
                    id=call_id, instance_id=instance.id, owner_id=str(request["actor"]),
                    run_id=run.id, action_id=request["action_id"], call_key="approved",
                    service_id=service.id, binding=service.binding, mode=service.mode,
                    effect=service.effect, lookup_by_request=service.lookup_by_request,
                    page_id=run.page_id, object=deepcopy(request["target"]),
                    request_id=identity(), payload=plan["body"],
                    payload_hash=payload_hash(plan["body"]),
                    task_id=None, status="prepared")
                tx.add(db_call)
                return {"__external_call_id__": call_id}
            # F02：领域处理器只拿到受控事务视图（白名单读写，无提交/连接入口）
            result = await domain.apply(ControlledTx(tx), request["actor"],
                                        request["operation"], request["target"],
                                        request["payload"])
        except DomainError as exc:
            if exc.status == 409:
                raise ActionStale(exc.detail) from exc
            raise ActionValidationFailed(exc.detail) from exc
        return result

    @app.get("/api/actions/{action_id}")
    async def read_action(action_id: str, user=Depends(active_user)):
        async with sessions() as db:
            record = await db.get(ActionRecord, action_id)
            if record is None or record.owner_id != str(user.id) or record.instance_id != instance.id:
                raise HTTPException(404, "未找到候选")
            run = await db.get(Run, record.run_id)
            if run is not None:
                # R1-01：动作详情同样走领域历史访问规则（候选内容属历史内容）
                await check_history_access(db, str(user.id), run.page_id,
                                           run.snapshot.get("object"))
                # CF-WO-011 R3（F06）：动作详情还须遵守候选**实际来源**（冻结
                # 引用、已选历史、工具实际读取对象）的现行领域授权——派生来源
                # 撤权或无法确认时遮蔽候选内容（保留状态与定位，恢复后可见）
                if run.conversation_id is not None:
                    tainted = await conversation_derived_tainted(
                        domain, db, str(user.id), run.conversation_id)
                    derived_denied = run.id in tainted
                else:
                    allowed = await history_allowance(db, str(user.id))
                    derived_denied = await run_derived_denied(db, allowed,
                                                              run.snapshot or {})
                if derived_denied:
                    return masked_action_view(record)
            return action_view(record)

    @app.get("/api/actions/{action_id}/history")
    async def action_history(action_id: str, user=Depends(active_user)):
        """同一运行的修订链；逐次动作读取沿用本人及现行来源授权。"""
        async with sessions() as db:
            current = await db.get(ActionRecord, action_id)
            if current is None or current.owner_id != str(user.id) or current.instance_id != instance.id:
                raise HTTPException(404, "未找到候选")
            run = await db.get(Run, current.run_id)
            if run is None:
                raise HTTPException(404, "未找到候选")
            await check_history_access(db, str(user.id), run.page_id, run.snapshot.get("object"))
            if run.conversation_id:
                denied = run.id in await conversation_derived_tainted(domain, db, str(user.id),
                                                                       run.conversation_id)
            else:
                denied = await run_derived_denied(db, await history_allowance(db, str(user.id)),
                                                  run.snapshot or {})
            records = (await db.execute(select(ActionRecord).where(
                ActionRecord.run_id == run.id, ActionRecord.owner_id == str(user.id),
                ActionRecord.instance_id == instance.id))).scalars().all()
            by_id = {item.id: item for item in records}
            first = current
            seen = set()
            while first.amended_from:
                if first.id in seen or first.amended_from not in by_id:
                    raise HTTPException(409, "修订链不完整，无法展示")
                seen.add(first.id)
                first = by_id[first.amended_from]
            chain, seen = [], set()
            while first:
                if first.id in seen:
                    raise HTTPException(409, "修订链不完整，无法展示")
                seen.add(first.id)
                chain.append(masked_action_view(first) if denied else action_view(first))
                if first.amended_to and first.amended_to not in by_id:
                    raise HTTPException(409, "修订链不完整，无法展示")
                first = by_id.get(first.amended_to) if first.amended_to else None
            return {"actions": chain}

    async def run_amendment(action_id: str, payload: Amendment, user, *, preview: bool):
        """预览和修订均调用原领域场景；仅修订事务替换动作。"""
        actor = str(user.id)
        async def source_denied(db, run) -> bool:
            allowed = await history_allowance(db, actor)
            if await run_derived_denied(db, allowed, run.snapshot or {}):
                return True
            if run.conversation_id:
                return run.id in await conversation_derived_tainted(domain, db, actor,
                                                                    run.conversation_id)
            return False
        try:
            async with controlled() as db, db.begin():
                previous = await db.get(ActionRecord, action_id, with_for_update=True)
                if previous is None or previous.owner_id != actor or previous.instance_id != instance.id:
                    raise HTTPException(404, "未找到候选")
                if previous.status != "pending":
                    raise HTTPException(409, "只有本地待确认候选可以修订")
                run = await db.get(Run, previous.run_id, with_for_update=True)
                if run is None or run.action_id != previous.id or run.status != "waiting_action":
                    raise HTTPException(409, "候选已变化，请刷新后重新操作")
                scene = scenes.get(run.scene_id)
                spec = scene.amend if scene else None
                operation = operations.get(previous.operation)
                if (spec is None or scene.operation != previous.operation or operation is None
                        or operation.effect != "local_write" or scene.external
                        or previous.package_id != manifest.id
                        or previous.package_version != manifest.version or previous.contract != CONTRACT
                        or run.continuation is not None):
                    raise HTTPException(409, "该候选未声明支持修订")
                if set(payload.parameters) != {spec.field}:
                    raise HTTPException(422, "修订参数必须且只能包含领域声明的字段")
                value = payload.parameters[spec.field]
                if spec.kind == "integer":
                    if (type(value) is not int or not spec.minimum <= value <= spec.maximum
                            or (value - spec.minimum) % spec.step):
                        raise HTTPException(422, "修订参数超出领域声明的范围或步长")
                elif not isinstance(value, str) or len(value) > spec.max_length:
                    raise HTTPException(422, "修订文本超出领域声明的长度")
                if (previous.target != (run.snapshot.get("object") or {})
                        or run.page_id not in scene.pages):
                    raise HTTPException(409, "候选与原对象不一致，无法修订")
                await check_history_access(db, actor, run.page_id, run.snapshot.get("object"))
                if await source_denied(db, run):
                    raise HTTPException(409, "候选来源已受限制，无法修订；请核对权限")
                revised_snapshot = deepcopy(run.snapshot)
                revised_snapshot["draft"] = {**(revised_snapshot.get("draft") or {}), spec.field: value}
                validate_request(run.page_id, run.scene_id, revised_snapshot)
                # 执行领域计算时由 PostgreSQL 强制只读；回滚保存点恢复写权限，
                # 外层动作/运行锁与最终替换仍在同一事务。领域只读步骤不可误写。
                nested = await db.begin_nested()
                try:
                    await db.execute(text("SET LOCAL transaction_read_only = on"))
                    facts = await domain.prepare(ControlledTx(db), actor, revised_snapshot)
                    steps: list[dict] = []
                    context = SceneContext(instance_id=instance.id, actor=actor, run_id=run.id,
                                           scene_id=run.scene_id, snapshot=revised_snapshot, facts=facts,
                                           history=[], prompt=run.prompt, manifest=manifest, domain=domain,
                                           steps=steps, sessions=sessions, tool_session=ControlledTx(db),
                                           amendment=True)
                    result = await domain.run(run.scene_id, context)
                except DBAPIError as exc:
                    if getattr(exc.orig, "sqlstate", None) == "25006":
                        raise DomainError("修订计算只能读取数据，未修改原候选或正式数据") from exc
                    raise
                finally:
                    await nested.rollback()
                if (not isinstance(result, dict) or result.get("kind") != "proposal"
                        or result.get("operation") != previous.operation
                        or result.get("target") != previous.target
                        or not isinstance(result.get("payload"), dict) or not result["payload"]
                        or not isinstance(result.get("display"), str)
                        or result.get("continuation") is not None):
                    raise DomainError("领域修订结果与原候选不一致，请重新发起候选")
                sources = collect_tool_sources(steps)
                # 领域计算之后再次检查来源；结果不能因计算窗口内撤权而返回或落库。
                # SQLAlchemy identity map 可能缓存先前读取的对象；先失效缓存，
                # 让重新校验取得数据库当前可见版本，避免复用第一次授权判断。
                for entity in list(db.identity_map.values()):
                    if sa_inspect(entity).mapper.local_table.metadata is domain.metadata:
                        db.expire(entity)
                await check_history_access(db, actor, run.page_id, run.snapshot.get("object"))
                # 再用同一领域受理校验核对对象版本；计算期间若对象被别的操作
                # 更新，旧候选保持不变，不能提交或预览过期的修订结果。
                await domain.prepare(ControlledTx(db), actor, revised_snapshot)
                if await source_denied(db, run):
                    raise HTTPException(409, "候选来源已受限制，无法修订；请核对权限")
                allowed = await history_allowance(db, actor)
                for source in sources:
                    if not await allowed(run.page_id, source.get("type"), source.get("id")):
                        raise HTTPException(409, "修订所需来源已受限制，请核对权限")
                if preview:
                    return {"candidate": {"target": result["target"], "payload": result["payload"],
                                          "display": result["display"]}, "steps": steps}
                new_id = identity()
                replacement = ConfirmationGate.build_request(
                    action_id=new_id, instance_id=instance.id, owner_id=actor, run_id=run.id,
                    operation=previous.operation, target=deepcopy(previous.target),
                    package_id=previous.package_id, package_version=previous.package_version,
                    contract=previous.contract, payload=result["payload"], display=result["display"])
                replacement.amended_from = previous.id
                previous.status, previous.amended_to = "superseded", new_id
                run.action_id = new_id
                if sources:
                    existing = list(run.snapshot.get("tool_sources") or [])
                    known = {(s.get("type"), s.get("id")) for s in existing if isinstance(s, dict)}
                    existing.extend(s for s in sources if (s.get("type"), s.get("id")) not in known)
                    run.snapshot = {**run.snapshot, "tool_sources": existing}
                # 旧运行的遥测不追加修订输入：这次形成数据随新候选 display
                # 进入修订链；预览/响应中的试算由领域临时返回，不改写原运行。
                db.add(replacement)
                db.add(AuditRow(instance_id=instance.id, actor=actor, run_id=run.id,
                                action_id=new_id, event="amended",
                                detail={"amended_from": previous.id}))
                await db.flush()
                return {"action": action_view(replacement), "previous": action_view(previous),
                        "steps": steps}
        except DomainError as exc:
            return JSONResponse(status_code=exc.status if exc.status in (403, 409, 422) else 422,
                                content={"reason": safe_error_detail(exc, 300),
                                         "next_step": "请核对输入或最新数据后再修订；原候选保持不变"})
        except HTTPException as exc:
            if exc.status_code == 404:
                raise
            return JSONResponse(status_code=exc.status_code,
                                content={"reason": safe_error_text(str(exc.detail), 300),
                                         "next_step": "请核对输入或最新数据后再修订；原候选保持不变"})

    @app.post("/api/actions/{action_id}/amend/preview")
    async def preview_amendment(action_id: str, payload: Amendment, user=Depends(active_user)):
        return await run_amendment(action_id, payload, user, preview=True)

    @app.post("/api/actions/{action_id}/amend")
    async def amend_action(action_id: str, payload: Amendment, user=Depends(active_user)):
        return await run_amendment(action_id, payload, user, preview=False)

    @app.post("/api/actions/{action_id}/decision")
    async def decide_action(action_id: str, payload: Decision, user=Depends(active_user)):
        """确认请求只包含已有动作与决定；不接受候选内容覆盖（模型无此字段）。

        动作状态、运行继续状态、会话提示与成功留痕在同一事务提交，
        不会出现动作已决定而运行状态错位。
        """

        async def on_finalize(db: AsyncSession, record: ActionRecord) -> None:
            run = await db.get(Run, record.run_id, with_for_update=True)
            if run is None:
                return
            # CF-WO-005：批准远端变更（同事务持久化发送意图）——尚未发送网络请求；
            # 远端受理/完成绝不显示为本地业务已保存
            if record.status == "external_pending" and run.status == "waiting_action":
                run.status = "waiting_external"
                if run.conversation_id is not None:
                    conversation = await db.get(Conversation, run.conversation_id,
                                                with_for_update=True)
                    if conversation is not None:
                        conversation.next_seq += 1
                        target = run.snapshot.get("object") or {}
                        db.add(Message(id=identity(), conversation_id=run.conversation_id,
                                       run_id=run.id, seq=conversation.next_seq,
                                       role="assistant", page_id=run.page_id,
                                       object_type=target.get("type"),
                                       object_id=target.get("id"),
                                       content=f"已批准远端变更 · {record.display}"
                                               "（发送意图已持久化，远端尚未完成；"
                                               "本地业务数据未变化）"))
            # 页面直接运行（无会话）同样必须更新运行状态——不能因无会话跳过；
            # 只是不产生 Chat 消息，页面经找回入口读取真实状态。
            elif record.status in {"committed", "rejected"} and run.status == "waiting_action":
                # CF-WO-004 W02：确认成功且有注册继续 → 同一事务提交"可继续"状态
                # （尚未开始）；无继续步骤的旧场景保持原 succeeded 语义。
                if record.status == "committed":
                    run.status = "continuation_ready" if run.continuation else "succeeded"
                else:
                    run.status = "rejected"
                if run.conversation_id is not None:
                    conversation = await db.get(Conversation, run.conversation_id,
                                                with_for_update=True)
                    if conversation is not None:
                        conversation.next_seq += 1
                        target = run.snapshot.get("object") or {}
                        if record.status == "committed":
                            body = (f"已确认保存 · {record.display}（正式数据已写入，后续步骤已登记）"
                                    if run.continuation
                                    else f"已确认保存 · {record.display}（正式数据已写入，页面回读）")
                        else:
                            body = f"已不采用 · {record.display}（正式数据未变化）"
                        db.add(Message(id=identity(), conversation_id=run.conversation_id,
                                       run_id=run.id, seq=conversation.next_seq,
                                       role="assistant", page_id=run.page_id,
                                       object_type=target.get("type"),
                                       object_id=target.get("id"), content=body))
            elif record.status in {"stale", "validation_failed"}:
                run.status = "stale" if record.status == "stale" else "failed"
                run.error = record.error

        async def authorize_replay(db: AsyncSession, record: ActionRecord) -> None:
            if record is None:
                raise ActionConflict("动作来源不可确认，无法读取回执")
            run = await db.get(Run, record.run_id)
            if run is None:
                raise ActionConflict("动作来源不可确认，无法读取回执")
            try:
                await check_history_access(db, str(user.id), run.page_id, run.snapshot.get("object"))
                if run.conversation_id:
                    denied = run.id in await conversation_derived_tainted(domain, db, str(user.id),
                                                                           run.conversation_id)
                else:
                    denied = await run_derived_denied(db, await history_allowance(db, str(user.id)),
                                                      run.snapshot or {})
            except Exception as exc:
                raise ActionConflict("动作来源当前不可访问，无法读取回执") from exc
            if denied:
                raise ActionConflict("动作来源当前不可访问，无法读取回执")

        try:
            response = await gate.decide(action_id, payload.decision, str(user.id),
                                         reason=payload.reason,
                                         domain_handler=domain_handler, on_finalize=on_finalize)
        except ActionNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except (DomainCommitNotAllowed, DomainRollbackNotAllowed, ActionInfraFailed) as exc:
            # 领域违反受控事务契约或处理器异常：业务写入未生效，动作保持待确认并留痕
            raise HTTPException(503, f"确认事务未完成：{safe_error_text(str(exc), 300)}") from exc
        except (ActionConflict, ActionStale, ActionValidationFailed) as exc:
            # R2-05：业务校验/过期错误的响应同样脱敏（审计已在留痕处处理）
            raise HTTPException(409, safe_error_text(str(exc), 300)) from exc
        # CF-WO-004 W02：确认成功且注册了继续 → 调度领域继续处理器。
        # 调度以"可继续"状态认领（重放/恢复/并发重复路径被原子认领挡住，不重复继续）；
        # test_hold 仅为本机确定性验证屏障（来自继续输入，不影响真实语义）。
        if response.get("decision") == "confirm" and response.get("status") == "committed":
            async with sessions() as db:
                run = (await db.execute(
                    select(Run).where(Run.action_id == action_id))).scalar_one_or_none()
                continuation = deepcopy(run.continuation) if run else None
            if continuation:
                schedule_continuation(run.id,
                                      test_hold=bool(continuation.get("input", {}).get("test_hold")))
        # CF-WO-005：批准远端变更 → 调度发送（原子认领 prepared→submitting；
        # 重复确认/重放/恢复路径被认领挡住，远端提交只发生一次）。
        # 发送意图在确认事务内持久化后才此步提交网络调用，无事务期间网络调用。
        if response.get("decision") == "confirm" \
                and response.get("status") == "external_pending" \
                and not response.get("replayed"):
            call_id = (response.get("receipt") or {}).get("external_call")
            if call_id:
                schedule_external_send(call_id,
                                       test_hold=action_id in app.state.armed_send_holds)
        # 决定接口的正常响应和重放也必须遵循现行来源遮蔽，不能通过回执绕开读取规则。
        if payload.decision == "reject" and (response.get("receipt") or {}).get("reason") is not None:
            async with sessions() as db:
                try:
                    record = await db.get(ActionRecord, action_id)
                    await authorize_replay(db, record)
                except Exception:
                    response = {**response, "receipt": {"decision": "rejected"}}
        return response

    # ------------------------------------------------------------ 数据辅助与普通页面操作

    @app.get("/api/domain/query/{resource_key}")
    async def domain_query(resource_key: str, limit: int = 50, offset: int = 0,
                           user=Depends(active_user)):
        scope: DataScope | None = domain.data_scopes.get(resource_key)
        if scope is None:
            raise HTTPException(404, "未声明的数据入口")
        spec = QuerySpec(limit=min(limit, 200), offset=offset)
        async with sessions() as db:
            return await scoped_query(db, scope, spec)

    @app.post("/api/domain/operations/{operation_id}")
    async def page_direct_operation(operation_id: str, payload: dict,
                                    user=Depends(active_user)):
        """普通页面直存入口：服务端按清单 page_policy 决定是否允许，不产生 Chat 消息。

        AI/模型侧永远拿不到该入口；伪造来源无效，因为入口类型由服务端路由确定，
        且领域规则与确认保存共用同一套校验。
        """
        operation = operations.get(operation_id)
        if operation is None:
            raise HTTPException(404, "未注册的业务操作")
        if operation.page_policy != "direct":
            raise HTTPException(403, "该业务操作未声明允许页面直接保存，须经人工确认")
        if not isinstance(payload, dict):
            raise HTTPException(422, "操作载荷必须是对象")
        try:
            async with sessions() as db, db.begin():
                result = await domain.page_direct(db, str(user.id), operation_id, payload)
        except DomainError as exc:
            raise HTTPException(exc.status, safe_error_text(exc.detail, 300)) from exc
        async with sessions() as db, db.begin():
            # R4-05/L05：普通页面成功审计保存结构化结果的脱敏副本（留痕），
            # 功能态返回值不回写
            db.add(AuditRow(instance_id=instance.id, actor=str(user.id), run_id=None,
                            action_id=None, event="page_direct_save",
                            detail={"operation": operation_id,
                                    "result": sanitize_value(result)}))
        return result

    # ------------------------------------------------------------ 维护入口（本机验证用）

    @app.post("/api/test/runs/{run_id}/release")
    async def release_run(run_id: str, user=Depends(active_user)):
        async with sessions() as db:
            run = await db.get(Run, run_id)
            if run is None or str(run.owner_id) != str(user.id):
                raise HTTPException(404, "未找到运行")
        hold = app.state.holds.get(run_id)
        if hold is None:
            raise HTTPException(409, "该运行没有使用测试屏障")
        hold.set()
        return {"released": True}

    # CF-WO-005：显式"刷新状态"——只按已保存的任务编号/原请求身份查询，
    # 绝不重新提交任务或补发请求；编号由服务端保存，客户端不能替换。
    @app.post("/api/runs/{run_id}/external-refresh")
    async def refresh_run_external(run_id: str, user=Depends(active_user)):
        async with sessions() as db:
            run = await db.get(Run, run_id)
            if run is None or str(run.owner_id) != str(user.id):
                raise HTTPException(404, "未找到运行")
            await check_history_access(db, str(user.id), run.page_id,
                                       run.snapshot.get("object"))
            calls = (await db.execute(
                select(ExternalCall).where(ExternalCall.run_id == run.id)
                .order_by(ExternalCall.created_at))).scalars().all()
        if not calls:
            raise HTTPException(404, "该运行没有外部调用记录")
        notes = []
        open_calls = [call for call in calls
                      if call.status in ("accepted", "submitting", "needs_review")]
        for call in open_calls:
            notes.append(await refresh_external_call(call))
        if not open_calls:
            notes.append("无处理中的外部调用，无需刷新")
        async with sessions() as db:
            run = await db.get(Run, run_id)
            action = await db.get(ActionRecord, run.action_id) if run.action_id else None
            updated = (await db.execute(
                select(ExternalCall).where(ExternalCall.run_id == run.id)
                .order_by(ExternalCall.created_at))).scalars().all()
            return {"run": await mask_run_view_for_read(
                db, str(user.id), run_view(run, action, updated)), "refresh": notes}

    # 本机验证用：只读回显装配期解析的可信外部服务绑定（合成替身地址）；
    # 只用于浏览器/进程级证据步骤定位替身，不作为运行语义的一部分
    @app.get("/api/test/external/services")
    async def test_external_services(user=Depends(active_user)):
        return {service.id: {"binding": service.binding, "mode": service.mode,
                             "effect": service.effect}
                for service in resolved_services.values()} | \
               {"__base_urls__": {service.binding: service.base_url
                                  for service in resolved_services.values()}}

    # CF-WO-006：本机验证用——只读回显可信模型资源的非敏感视图（不含凭据）；
    # 只用于浏览器/进程级证据步骤定位模型协议替身
    @app.get("/api/test/model/resources")
    async def test_model_resources(user=Depends(active_user)):
        return {name: resource.public_view()
                for name, resource in model_resources.items()}

    # 本机验证屏障：武装某个动作的下次远端发送（确认后发送调度挂起）；
    # 只用于确定性构造"已批准未发送"状态，真实验证中不注入真实故障时序。
    @app.post("/api/test/actions/{action_id}/arm-send-hold")
    async def arm_send_hold(action_id: str, user=Depends(active_user)):
        async with sessions() as db:
            record = await db.get(ActionRecord, action_id)
            if record is None or record.owner_id != str(user.id) \
                    or record.instance_id != instance.id:
                raise HTTPException(404, "未找到候选")
        app.state.armed_send_holds.add(action_id)
        return {"armed": True}

    @app.post("/api/test/external/calls/{call_id}/release")
    async def release_send_hold(call_id: str, user=Depends(active_user)):
        async with sessions() as db:
            call = await db.get(ExternalCall, call_id)
            if call is None or call.owner_id != str(user.id) \
                    or call.instance_id != instance.id:
                raise HTTPException(404, "未找到外部调用")
        hold = app.state.holds.get(call_id)
        if hold is None:
            raise HTTPException(409, "该调用没有使用测试屏障")
        hold.set()
        return {"released": True}

    # ------------------------------------------------------------ 前端托管

    if frontend_dir is not None:
        frontend_dir = Path(frontend_dir).resolve()
        if not (frontend_dir / "index.html").is_file():
            raise ValueError(f"缺少本实例的前端构建: {instance.id}")
        app.mount("/assets", StaticFiles(directory=frontend_dir / "assets"), name="assets")

        @app.get("/{page_path:path}")
        async def frontend(page_path: str):
            allowed = {page.route.strip("/") for page in manifest.pages} | {"", "login"}
            if page_path not in allowed:
                raise HTTPException(404, "页面未在领域包注册")
            return FileResponse(frontend_dir / "index.html")

    return app
