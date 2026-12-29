"""标准 Agent 配套（CF-WO-004 W01）：LangChain Agent＋LangGraph＋本机确定性模型替身。

- 实际使用受支持版本的 LangChain `create_agent`（LangGraph 图执行）与
  `langchain_core.language_models.chat_models.BaseChatModel`；不是把固定代码
  或自写替身命名为 Agent。
- 模型接口可注入：本切片只交付 `SyntheticChatModel` 本地确定性替身——不联网、
  不调用真实供应商、不读取真实凭据；实例没有任何真实模型配置。真实供应商
  适配是后续 V1 事项。
- 领域以少量角色跑 Agent：角色（说明、允许工具）经领域清单声明，业务顺序由
  领域代码决定；工具经 `SceneContext.call_tool` 走既有声明授权与步骤记录，
  模型/场景侧没有确认、拒绝或正式写入入口。
- 一次 Agent 的工具调用次数受明确上限约束；未知或不允许的工具、空计划之外的
  输出异常与工具失败都明确报错并停止，不静默继续、不伪称成功、不隐式重试
  （本切片工具均为只读/计算，失败即中止）。
"""

from __future__ import annotations

import json
import os
from typing import Any

from pydantic import ConfigDict, Field

# CF-WO-004：本切片无任何外部追踪/遥测上传——强制关闭 LangSmith 类追踪；
# 本地替身不发起任何网络请求（真实模型暂未接入，见契约限制）。
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from .contracts import DomainError
from .routing import history_message_view
from .safety import safe_error_detail, safe_error_text

# 一次 Agent 运行允许的最大工具调用次数与图递归上限（双保险：先显式检查；
# recursion_limit 防止意外循环）。
AGENT_MAX_TOOL_CALLS = 8
AGENT_MODEL_NOTE = "本地确定性模型替身（cf-synthetic，非真实模型）"


def mapped_tool_name(tool_id: str) -> str:
    """LangChain 工具名合法化（工具标识含域名空间点号）。"""
    return tool_id.replace(".", "__")


class SyntheticChatModel(BaseChatModel):
    """本地确定性模型替身（真实 BaseChatModel 实现）。

    约定输入（HumanMessage 内容为 JSON）：{"role": str, "goal": str,
    "tool_calls": [{"tool": str, "args": dict}]}：

    1. 首次生成：按计划逐条发出真实 tool_calls（工具名映射后为图可执行形式）；
       计划中的工具不在本 Agent 允许集合内时**明确报错**（不静默继续）；无计划
       时直接进入如实汇总。
    2. 工具结果返回后：最终回答如实嵌入每条工具输出（JSON 文本），不做任何
       臆造补全。整个替身不发起网络请求、不读取环境凭据。
    """

    model_config = ConfigDict(extra="forbid")
    available: dict[str, str] = Field(default_factory=dict)  # 映射名 -> 领域工具标识

    @property
    def _llm_type(self) -> str:
        return "cf-synthetic-deterministic"

    def bind_tools(self, tools: Any, **kwargs: Any) -> "SyntheticChatModel":
        # 保留构造时的"映射名 -> 领域工具标识"还原表（create_agent 会调用本方法）
        mapping = {}
        for tool in tools:
            name = getattr(tool, "name", None)
            if name:
                mapping[name] = self.available.get(name, name)
        return SyntheticChatModel(available=mapping)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        human = next((m for m in reversed(messages) if isinstance(m, HumanMessage)), None)
        if human is None:
            raise DomainError("替身模型缺少请求消息", detail_safe=True)
        try:
            payload = json.loads(human.content)
        except (TypeError, ValueError) as exc:
            raise DomainError(f"替身模型输入不是约定 JSON 格式：{safe_error_detail(exc, 200)}") from exc
        tool_messages = [m for m in messages if isinstance(m, ToolMessage)]
        if not tool_messages:
            planned = payload.get("tool_calls") or []
            calls = []
            for index, item in enumerate(planned):
                tool_id = item.get("tool")
                mapped = mapped_tool_name(str(tool_id))
                if mapped not in self.available:
                    # CF-WO-012 R2（F04）：tool_id 来自替身脚本（等效模型侧输出），
                    # 可能携带来源内容——不再拼入安全文案。detail 只保留固定文本与
                    # 宿主登记的允许集合（独立可信来源）；动态名脱敏后进入
                    # diagnostic（撤权一律遮蔽，正常读取与审计留痕可见）。
                    raise DomainError(
                        "替身指示调用未允许的工具（本 Agent 只允许: "
                        f"{', '.join(sorted(self.available))}）——明确拒绝，不静默继续",
                        diagnostic=safe_error_text(f"未允许的工具名: {tool_id}", 300),
                        detail_safe=True)
                args = item.get("args") or {}
                if not isinstance(args, dict):
                    # R2（F04）审计：此处 tool_id 已通过上面的允许集合校验，属宿主
                    # 登记标识（独立可信来源）而非自由文本——保持固定安全文案
                    raise DomainError(f"工具参数必须是对象: {tool_id}", detail_safe=True)
                calls.append({"name": mapped, "args": args, "id": f"call_{index}"})
            if calls:
                return ChatResult(generations=[ChatGeneration(
                    message=AIMessage(content="", tool_calls=calls))])
            # 无工具计划的角色：直接如实汇总（不含任何工具结果）
            return ChatResult(generations=[ChatGeneration(message=AIMessage(
                content=self._summarize(payload, [])))])
        return ChatResult(generations=[ChatGeneration(
            message=AIMessage(content=self._summarize(payload, tool_messages)))])

    def _summarize(self, payload: dict, tool_messages: list[ToolMessage]) -> str:
        results: dict[str, Any] = {}
        for message in tool_messages:
            try:
                value = json.loads(message.content)
            except (TypeError, ValueError):
                value = {"raw": str(message.content)}
            # 映射名还原为领域工具标识（可追踪真实来源）
            dotted = self.available.get(message.name or "", message.name or "")
            results[dotted] = value
        # CF-WO-004 R1-02：如实回显收到的领域任务输入（不经臆造转换），与工具结果
        # 一起使任务输入对输出可追踪——替身不做自然语言理解，也不虚构输入
        return json.dumps(
            {"role": payload.get("role"), "goal": payload.get("goal"),
             "input": payload.get("input"),
             "tool_results": results, "model": AGENT_MODEL_NOTE},
            ensure_ascii=False, indent=1)


# 领域工具的自由形态参数：JSON-Schema dict 形式会原样透传（langchain-core 的
# BaseModel args_schema 路径会把未声明字段过滤为空对象，见 _to_args_and_kwargs）；
# 参数合法性由领域处理器按领域规则校验。
GENERIC_TOOL_SCHEMA: dict = {"type": "object", "additionalProperties": True}


def tool_model_spec(declaration) -> dict:
    """R2-01（CF-WO-009）：把领域声明的工具说明转成模型可见定义。

    领域未声明 description/input_schema 时保持原行为（中性说明 + 开放对象），
    代码场景与确定性替身输入约定不受影响；声明时下发用途说明与输入字段
    （properties/required），底座只透传声明、不做 Schema 管理平台。
    """
    spec: dict = {"description": f"领域步骤 {declaration.id}"}
    if declaration.description:
        spec["description"] = declaration.description
    spec["input_schema"] = declaration.input_schema or GENERIC_TOOL_SCHEMA
    return spec


def _build_agent_graph(model, lc_tools: list, allowed_mapped: set[str],
                       counter: dict, terminate_tools: frozenset[str] = frozenset()):
    """组装执行图（真实 LangGraph StateGraph 执行，非固定代码模拟）：

    - model 节点调用（可带预算闸的）chat model；
    - validate 节点在任何工具**真正执行前**生效：模型请求未允许工具、或本轮使
      累计调用超过上限时明确失败（不执行任何新工具、不进入下一轮）；
    - ToolNode 关闭错误吞没（handle_tool_errors=False）：桥接回场景的授权检查
      与领域步骤失败原样抛出，后续模型/工具不默认继续。
    - CF-WO-012 W01：`terminate_tools`（映射名集合）内的工具在本轮**全部执行
      成功**后，图直接结束，不再回到 model 节点等待一次额外回复——用于宿主
      伪工具（如 select_scene）：其结果不依赖模型解释，选择校验与候选生成由
      宿主继续完成。任一工具失败仍原样抛出（失败即停，不丢失败）；集合为空时
      图结构与既有行为完全一致（标准领域 Agent 不受影响）。
    """
    async def call_model(state):
        return {"messages": [await model.ainvoke(state["messages"])]}

    def validate(state):
        last = state["messages"][-1]
        calls = getattr(last, "tool_calls", None) or []
        if not calls:
            return {}
        if counter["calls"] + len(calls) > AGENT_MAX_TOOL_CALLS:
            # R2（F04）审计：插值仅为主机常量与主机计数（整数），无自由文本——
            # 保持固定安全文案
            raise DomainError(
                f"工具调用将超过上限 {AGENT_MAX_TOOL_CALLS}（本轮 {len(calls)} 个、"
                f"此前已 {counter['calls']} 个）；已在任何工具执行前停止，"
                "不执行本轮工具也不进入下一轮", detail_safe=True)
        for call in calls:
            name = call.get("name")
            if name not in allowed_mapped:
                # CF-WO-012 R2（F04，合成探针证实）：name 由模型提供，可把来源
                # 内容塞进工具名——旧实现将其拼入 detail_safe 文案，撤权后仍可经
                # 运行/会话/页面读取。现在 detail 只保留宿主固定文本（撤权时非敏感
                # 定位仍可用）；动态名脱敏后进 diagnostic，按 R1 规则撤权一律遮蔽、
                # 正常读取与审计留痕可见。失败即停、无候选、不隐式重试语义不变。
                raise DomainError(
                    "模型请求了未允许的工具；已在任何工具执行前停止，"
                    "不做静默降级也不进入下一轮",
                    diagnostic=safe_error_text(f"未允许的工具名: {name}", 300),
                    detail_safe=True)
        counter["calls"] += len(calls)
        return {}

    def after_tools(state):
        # CF-WO-012 W01：本轮工具中含终止工具（已全部执行成功，失败早已抛出）
        # → 图结束；否则回到 model 节点继续既有循环。
        last_ai = next((m for m in reversed(state["messages"])
                        if isinstance(m, AIMessage)), None)
        calls = getattr(last_ai, "tool_calls", None) or []
        if any(call.get("name") in terminate_tools for call in calls):
            return END
        return "model"

    builder = StateGraph(MessagesState)
    builder.add_node("model", call_model)
    builder.add_node("validate", validate)
    builder.add_edge(START, "model")
    builder.add_edge("model", "validate")
    if lc_tools:
        builder.add_node("tools", ToolNode(lc_tools, handle_tool_errors=False))
        builder.add_conditional_edges(
            "validate",
            lambda state: "tools" if (getattr(state["messages"][-1], "tool_calls", None)
                                      or []) else END,
            {"tools": "tools", END: END})
        if terminate_tools:
            builder.add_conditional_edges("tools", after_tools,
                                          {"model": "model", END: END})
        else:
            builder.add_edge("tools", "model")
    else:
        builder.add_edge("validate", END)
    return builder.compile()


async def run_role_agent(*, role_id: str, instructions: str, tool_names: list[str],
                         call_tool, run_input: dict,
                         chat_model: Any | None = None,
                         model_note: str = AGENT_MODEL_NOTE,
                         history: list[dict] | None = None,
                         references: list[dict] | None = None,
                         resource: Any | None = None,
                         pre_send: Any | None = None,
                         tool_specs: dict[str, dict] | None = None,
                         system_message: str | None = None,
                         terminate_tools: list[str] | None = None) -> dict:
    """用真实 LangChain＋LangGraph 图执行一个角色。

    - `tool_names` 是本角色允许的领域工具（已由场景声明层收窄）；每个工具经
      StructuredTool 桥接回 `call_tool`（SceneContext 的受控入口，含步骤记录
      与失败即抛）。模型侧没有确认、拒绝或正式写入入口。
    - R2-01：`tool_specs`（可选）按领域声明下发模型可见的工具用途与输入字段
      （properties/required）；未提供的工具保持中性说明与开放对象。
    - R1-02：`history`（受理固定、执行期按现行授权复核过的同会话片段，带来源）
      与 `references` 进入角色实际模型消息——执行工作任务的角色能理解"继续上
      一问"；草稿按未保存语义随场景输入提供。代码场景/页面直接入口不传（为空）。
    - `chat_model` 为空：本机确定性替身（SyntheticChatModel，不联网），按领域
      提供的 tool_calls 计划执行（既有合成路径）。
    - `chat_model` 非空（CF-WO-006）：公共模型接口（协议适配 → 服务端可信端点，
      实际 HTTP 请求可在替身侧捕获）；应已套预算闸（每轮超限不发送）。
    - R1-03：未知/不允许工具、超限与工具失败都在执行前/即时生效（见
      _build_agent_graph），不以最后报告代替。
    - CF-WO-012 W01：`terminate_tools`（可选，领域工具标识）内的工具在本轮全部
      执行成功后图直接结束，不再等待一次额外的模型回复（用于 select_scene 等
      宿主伪工具；校验与候选生成由宿主继续）。返回 {"role","answer",
      "tool_results","history_trim","early_terminated"}；早终止时 answer 取与
      终止工具同一条模型消息的文本内容（如有），否则为空串。
    """
    plan = run_input.get("tool_calls") or []
    if chat_model is None and len(plan) > AGENT_MAX_TOOL_CALLS:
        raise DomainError(
            f"Agent 计划工具调用 {len(plan)} 次，超过上限 {AGENT_MAX_TOOL_CALLS}；"
            "已拒绝执行（不隐式重试、不部分继续）", detail_safe=True)

    def make_bridge(tool_id: str):
        async def bridge(**kwargs):
            # 桥接回场景受控入口：授权、步骤记录、失败即抛与真实领域处理器一致
            try:
                return await call_tool(tool_id, kwargs)
            except DomainError:
                raise
            except Exception as exc:
                # CF-WO-012 R1（F03）：工具执行的意外异常**不是**模型调用失败——
                # 旧实现让原始异常冒泡到图级 except，被 classify_model_error 误称
                # "模型调用未成功（RuntimeError）"并向业务用户暴露内部异常类型。
                # 现在包装为准确的通用失败说明（不暴露异常类型），原始摘要脱敏后
                # 进入 diagnostic 供维护者定位；失败即停、无候选、不隐式重试与
                # 步骤留痕（call_tool 已记录）语义不变。detail_safe：本文案为
                # 宿主固定文本，不回显来源内容（F02 读取遮蔽保留该定位）。
                raise DomainError(
                    f"工具 {tool_id} 执行时发生意外错误，本次执行已停止："
                    "本次交互未完成，未形成候选，业务数据未修改；"
                    "未隐式重试，可稍后重新发起，或在页面上手动完成操作；"
                    "若反复出现请联系维护者查看运行记录",
                    diagnostic=safe_error_text(
                        f"{type(exc).__name__}: {safe_error_detail(exc, 300)}", 400),
                    detail_safe=True) from exc

        return bridge

    lc_tools = []
    for tool_id in tool_names:
        spec = (tool_specs or {}).get(tool_id) or {}
        lc_tools.append(StructuredTool(
            name=mapped_tool_name(tool_id),
            description=spec.get("description") or f"领域步骤 {tool_id}",
            args_schema=spec.get("input_schema") or GENERIC_TOOL_SCHEMA,
            func=None, coroutine=make_bridge(tool_id)))
    model = chat_model or SyntheticChatModel(
        available={mapped_tool_name(name): name for name in tool_names})
    history_trim: dict | None = None
    history = list(history or [])
    tool_payloads: list[dict] = []
    if chat_model is not None and resource is not None:
        # R1-02：每轮实际请求发送前的容量预算闸（工具回包增长后的轮次同样生效）
        from langchain_core.utils.function_calling import convert_to_openai_tool
        from .models import budgeted_chat_model, count_tokens
        tool_payloads = [convert_to_openai_tool(tool) for tool in lc_tools]
        model = budgeted_chat_model(
            model, resource, tool_payloads,
            purpose=f"角色 {role_id}", pre_send=pre_send)
        # R2-02：受理后的执行期再次按真实计数裁剪可选历史——优先保留当前任务、
        # 显式引用与最近完整"请求/回答"片段；放不下的旧片段裁剪并记录（不静默
        # 丢弃当前任务或引用；裁剪与预算情况随运行记录可见）
        fragments: dict[str, list[dict]] = {}
        order: list[str] = []
        for view in history:
            key = str(view.get("run_id") or view.get("id"))
            if key not in fragments:
                fragments[key] = []
                order.append(key)
            fragments[key].append(view)
        payload_tokens = count_tokens(
            ([{"role": "system", "content": system_message}] if system_message else [])
            + [{"role": "user",
                "content": json.dumps({"role": role_id, "goal": instructions,
                                       "input": run_input.get("goal_input"),
                                       "references": references or [],
                                       "model": model_note}, ensure_ascii=False)}])
        fixed_total = payload_tokens + count_tokens([], tool_payloads)
        if fixed_total > resource.context_capacity - resource.output_reserve:
            from .models import ContextOverBudget
            raise ContextOverBudget(
                f"角色 {role_id} 的必要内容（任务载荷与工具定义）约 {fixed_total} "
                f"token，已超出模型容量 {resource.context_capacity} 减输出预留 "
                f"{resource.output_reserve}；请求未发送（不静默丢弃当前任务或引用），"
                "请缩短任务输入或减少工具后重试")
        budget_left = resource.context_capacity - resource.output_reserve - fixed_total
        kept: list[dict] = []
        used = 0
        omitted = 0
        for key in reversed(order):
            fragment = fragments[key]
            fragment_tokens = count_tokens([history_message_view(v) for v in fragment])
            if used + fragment_tokens <= budget_left:
                kept = fragment + kept
                used += fragment_tokens
            else:
                omitted += len(fragment)
                break
        history_trim = {"role": role_id, "budget": {
                            "unit": "approx_token", "capacity": resource.context_capacity,
                            "output_reserve": resource.output_reserve,
                            "fixed_tokens": fixed_total, "history_tokens": used},
                        "kept_messages": len(kept), "omitted_messages": omitted,
                        "truncated": omitted > 0}
        history = kept
    # R1-02：同会话/截点/现行授权的历史片段（带来源）先于本次任务消息进入模型；
    # 明确引用随任务载荷提供（原样，不臆造转换）
    messages: list = []
    if system_message:
        # CF-WO-011：可选系统说明（工作助手角色规则与菜单），先于历史进入模型
        from langchain_core.messages import SystemMessage
        messages.append(SystemMessage(content=system_message))
    for view in history or []:
        entry = history_message_view(view)
        messages.append(HumanMessage(content=entry["content"]) if entry["role"] == "user"
                        else AIMessage(content=entry["content"]))
    payload = {"role": role_id, "goal": instructions,
               "input": run_input.get("goal_input"), "model": model_note}
    if references:
        payload["references"] = [
            {"role": str(ref.get("role")), "content": str(ref.get("content")),
             "origin": ref.get("origin")} for ref in references]
    if chat_model is None:
        payload["tool_calls"] = plan
    messages.append(HumanMessage(content=json.dumps(payload, ensure_ascii=False)))
    if lc_tools:
        model = model.bind_tools(lc_tools)
    allowed_mapped = {mapped_tool_name(name) for name in tool_names}
    terminate_mapped = frozenset(mapped_tool_name(name)
                                 for name in (terminate_tools or []))
    counter = {"calls": 0}
    try:
        graph = _build_agent_graph(model, lc_tools, allowed_mapped, counter,
                                   terminate_mapped)
        result = await graph.ainvoke(
            {"messages": messages},
            config={"recursion_limit": max(6, 2 * AGENT_MAX_TOOL_CALLS + 6)})
    except DomainError:
        raise
    except Exception as exc:
        # CF-WO-012 W03：图/框架/底层模型失败——按类别给出用户可理解的准确文案
        # （超时/连接失败/服务不可用/协议失败），不把工具调用上限说成失败原因；
        # 原始异常摘要经脱敏进入 diagnostic，随审计/步骤留痕供维护者定位。
        # 明确失败、不包装为成功、不隐式重试的语义不变。
        # CF-WO-012 R1（F03）：工具执行的意外异常已在桥接层包装为 DomainError
        # （准确的工具失败说明），不会再进入本分支被误分类为模型调用失败。
        from .models import classify_model_error
        raise classify_model_error(exc) from exc
    final = result["messages"][-1]
    early_terminated = isinstance(final, ToolMessage)
    if early_terminated:
        # CF-WO-012 W01：终止工具已记录、图随即结束——不再等待额外模型回复；
        # 前导说明只取与该轮工具调用同一条模型消息的文本内容（如有）。
        last_ai = next((m for m in reversed(result["messages"])
                        if isinstance(m, AIMessage)), None)
        answer = (last_ai.content if last_ai is not None
                  and isinstance(last_ai.content, str) else "")
    else:
        answer = final.content if isinstance(final.content, str) \
            else json.dumps(final.content)
    tool_results: dict = {}
    if chat_model is None:
        try:
            parsed = json.loads(answer)
            tool_results = parsed.get("tool_results", {})
        except (TypeError, ValueError):
            tool_results = {}
    else:
        # CF-WO-006：模型接口路径——从图消息中的真实工具回包重建可追踪结果
        for message in result["messages"]:
            if isinstance(message, ToolMessage):
                try:
                    value = json.loads(message.content)
                except (TypeError, ValueError):
                    value = {"raw": str(message.content)}
                dotted = next((name for name in tool_names
                               if mapped_tool_name(name) == message.name),
                              message.name or "")
                tool_results[dotted] = value
    return {"role": role_id, "answer": answer, "tool_results": tool_results,
            "history_trim": history_trim, "early_terminated": early_terminated}
