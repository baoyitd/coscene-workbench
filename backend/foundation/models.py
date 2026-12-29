"""公共模型资源配置、供应商协议适配与容量预算计数（CF-WO-006 W01/W03）。

- 实例级可信配置：模型标识、端点／协议、上下文容量、输出预留、超时与凭据引用
  （`instances.json` 的 `models` 段；`CF_MODEL_<名称>_URL` 环境变量可覆盖端点，
  便于隔离测试指向本轮自建替身）。端点为 http(s) 服务基址，可含路径前缀且
  以 `/v1` 结尾（CF-WO-009 W01，如 `https://gateway.example/model/v1`）；
  以常规 URL 解析拒绝缺主机、用户信息、查询及片段等语义冲突输入。浏览器、
  模型输入与领域代码都不能提供或替换地址；领域只引用资源名。凭据只从
  `api_key_env` 命名的环境变量读取，不进领域
  包、浏览器、历史、日志、Git 或报告；本层**不读取** `OPENAI_API_KEY` 等外部
  环境变量，默认运行不因外部环境意外连接真实供应商。
- 供应商协议适配路线（评估结论，详见产品契约文档）：采用 LangChain 官方
  `ChatOpenAI`（langchain-openai，MIT）的 OpenAI chat completions 协议适配；
  默认开发配置只指向本机模型协议替身（CF-WO-009 起支持含 `/v1` 路径前缀的
  已授权网关基址）；本模块仍不读取真实凭据、不主动连接未配置的端点。
  兼容协议不等于所有供应商兼容。
- 容量计数：以适配器同源 tokenizer（tiktoken cl100k_base）做**近似计数**——
  OpenAI 官方对 chat 消息的计数口径含每消息固定开销；对非 OpenAI 模型（含本机
  替身）该值是保守估算，代表性中文／工具消息核验与误差说明见
  tests/test_model_budget.py 与契约文档。不得把消息条数／字符数称为 token。
- 外部追踪／遥测保持关闭（LANGCHAIN_TRACING_V2=false）。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

# CF-WO-006：本切片无任何外部追踪/遥测上传——强制关闭 LangSmith 类追踪。
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from .contracts import DomainError, InstanceConfig, ModelBinding
from .safety import safe_error_brief, safe_error_text

# 计数口径（估算）：cl100k_base 编码 + 每条消息固定开销 4 + 回复引导 3；
# 工具定义按其 JSON 文本计数另加固定开销。该口径与 ChatOpenAI 系适配一致，
# 对其他供应商/替身是保守近似（实际值以供应商返回 usage 为准时不用于裁剪）。
TOKENS_PER_MESSAGE = 4
TOKENS_REPLY_PRIMING = 3
TOKENS_TOOLS_OVERHEAD = 12


def _validate_model_base_url(url: str) -> str:
    """可信基址形态校验（CF-WO-009 W01，常规 URL 解析）。

    允许 http(s) 服务基址包含路径前缀（如已授权网关的
    `https://gateway.example/model/v1`）；拒绝缺主机、用户信息、查询、
    片段、空白字符与非 http(s) 方案等与此配置语义冲突的输入。

    R1-02（CF-WO-009）：错误提示只说明原因类别，**不回显原始地址**——
    无效地址可能夹带用户误填的口令或 token 查询，原值不得进入异常、
    日志或报告（凭据不进留痕面）。
    """
    from urllib.parse import urlsplit

    candidate = url.strip()
    if not candidate or any(ch.isspace() for ch in candidate):
        raise DomainError(
            "模型资源的可信端点形态非法（仅支持 http(s) 基址，且不得含空白字符）",
            500)
    try:
        parts = urlsplit(candidate)
        scheme = parts.scheme.lower()
        host = parts.hostname
        user = parts.username
        password = parts.password
    except ValueError as exc:
        raise DomainError("模型资源的可信端点形态非法（URL 解析失败）",
                          500) from exc
    if scheme not in ("http", "https") or not host:
        raise DomainError(
            "模型资源的可信端点形态非法（仅支持含主机的 http(s) 基址）", 500)
    if user is not None or password is not None:
        raise DomainError(
            "模型资源的可信端点不允许包含用户信息（凭据请放在 api_key_env "
            "命名的环境变量，不写入端点地址）", 500)
    if parts.query or parts.fragment:
        raise DomainError(
            "模型资源的可信端点不允许包含查询或片段（凭据请放在 api_key_env "
            "命名的环境变量）", 500)
    return candidate


class ModelUnavailable(DomainError):
    """模型端点不可达、超时或 5xx：相关请求明确失败，不影响普通页面/代码场景。

    CF-WO-012 R1（F02）：本类文案全部由宿主按固定分类模板生成（不回显业务
    对象内容），detail_safe=True——来源撤权的读取遮蔽保留该定位文本。
    """

    def __init__(self, detail: str, diagnostic: str | None = None):
        super().__init__(detail, 503, diagnostic=diagnostic, detail_safe=True)


class ModelProtocolError(DomainError):
    """协议失败：响应形态非法、4xx 或内容无法解析（不认定成功、不隐式重试）。

    CF-WO-012 R1（F02）：detail_safe 语义同 ModelUnavailable（宿主固定分类文案）。
    """

    def __init__(self, detail: str, diagnostic: str | None = None):
        super().__init__(detail, 502, diagnostic=diagnostic, detail_safe=True)


class ContextOverBudget(DomainError):
    """必要内容（固定说明／当前请求／对象／明确引用）本身超出容量预算：
    明确要求缩减，不静默丢弃当前对象或用户请求。

    CF-WO-012 R1（F02）：detail_safe 语义同 ModelUnavailable（宿主固定文案，
    只含 token 计数与角色/用途定位，不回显业务对象内容）。
    """

    def __init__(self, detail: str, diagnostic: str | None = None):
        super().__init__(detail, 422, diagnostic=diagnostic, detail_safe=True)


@dataclass(frozen=True)
class ModelResource:
    """装配期解析后的模型资源：声明 + 可信端点 + 容量 + 凭据（仅服务端可见）。"""

    name: str
    protocol: str           # openai-chat（OpenAI chat completions）
    model: str
    base_url: str
    context_capacity: int   # 近似 token 容量（计数口径见模块说明）
    output_reserve: int     # 输出预留
    timeout_s: float
    api_key: str | None     # 来自 api_key_env 环境变量；绝不落盘/下发/留痕

    def public_view(self) -> dict:
        """可留痕的非敏感视图（不含凭据，不含可连接串之外的敏感信息）。"""
        return {"name": self.name, "protocol": self.protocol, "model": self.model,
                "base_url": self.base_url, "context_capacity": self.context_capacity,
                "output_reserve": self.output_reserve,
                "api_key": "configured" if self.api_key else "none"}


def model_env_key(name: str) -> str:
    return "CF_MODEL_" + re.sub(r"[^A-Z0-9]", "_", name.upper()) + "_URL"


def resolve_models(instance: InstanceConfig) -> dict[str, ModelResource]:
    """把实例配置的模型资源解析为可信端点；未配置端点的资源不出现在结果中
    （使用时明确失败为"模型未配置"，装配不因此失败——模型不可用时登录、
    普通页面与无需模型的代码场景仍可用）。"""
    resolved: dict[str, ModelResource] = {}
    for name, binding in instance.models.items():
        binding: ModelBinding
        url = os.environ.get(model_env_key(name)) or binding.base_url
        if not url:
            continue
        try:
            url = _validate_model_base_url(url)
        except DomainError as exc:
            # R1-02：报错只说明原因并保留资源名定位，不回显原始地址（可能夹带秘密）
            raise DomainError(f"模型资源 {name} 配置无效：{exc.detail}", 500) from exc
        api_key = os.environ.get(binding.api_key_env) if binding.api_key_env else None
        resolved[name] = ModelResource(
            name=name, protocol=binding.protocol, model=binding.model, base_url=url,
            context_capacity=binding.context_capacity,
            output_reserve=binding.output_reserve,
            timeout_s=binding.timeout_ms / 1000, api_key=api_key)
    return resolved


def get_model_resource(resources: dict[str, ModelResource], name: str | None,
                       *, purpose: str) -> ModelResource:
    """按领域声明取模型资源；未声明/未配置时明确失败（其他功能不受影响）。"""
    if not name:
        raise ModelUnavailable(f"{purpose}需要模型，但领域包未声明模型资源；"
                               "普通页面、明确选择场景与无需模型的代码场景不受影响")
    resource = resources.get(name)
    if resource is None:
        raise ModelUnavailable(
            f"模型资源 {name} 未配置可信端点（instances.json 或环境变量 "
            f"{model_env_key(name)}）；{purpose}不可用，其余功能不受影响")
    return resource


def count_tokens(messages: list[dict], tools: list[dict] | None = None) -> int:
    """chat completions 消息的近似 token 计数（口径见模块说明，确定性可复算）。"""
    import tiktoken

    encoding = tiktoken.get_encoding("cl100k_base")

    def count_text(text: str) -> int:
        return len(encoding.encode(text))

    total = 0
    for message in messages:
        total += TOKENS_PER_MESSAGE
        total += count_text(str(message.get("role") or ""))
        content = message.get("content")
        if isinstance(content, str):
            total += count_text(content)
        elif content is not None:
            total += count_text(json.dumps(content, ensure_ascii=False))
        if message.get("name"):
            total += count_text(str(message["name"]))
        if message.get("tool_calls"):
            total += count_text(json.dumps(message["tool_calls"], ensure_ascii=False))
    if tools:
        total += TOKENS_TOOLS_OVERHEAD
        total += count_text(json.dumps(tools, ensure_ascii=False))
    return total + TOKENS_REPLY_PRIMING


def budget_view(resource: ModelResource, *, fixed_tokens: int, history_tokens: int) -> dict:
    """预算方法的可留痕说明（随运行记录下发；近似 token，非供应商精确值）。"""
    return {"unit": "approx_token",
            "method": "cl100k_base 编码近似计数（每消息固定开销 +4、回复引导 +3；"
                      "工具定义按 JSON 文本计数；非供应商精确值，详见契约文档）",
            "capacity": resource.context_capacity,
            "output_reserve": resource.output_reserve,
            "fixed_tokens": fixed_tokens,
            "history_tokens": history_tokens,
            "history_budget": max(0, resource.context_capacity
                                  - resource.output_reserve - fixed_tokens)}


def api_base_url(resource: ModelResource) -> str:
    """chat completions 的 API 基址约定（CF-WO-009 W01）：可信配置给服务基址，
    可含路径前缀且以 `/v1` 结尾（如 `https://gateway.example/model/v1`——
    实际请求为 `/model/v1/chat/completions`，不丢路径、不重复附加 `/v1`）；
    基址未以 `/v1` 结尾时适配层统一补 `/v1`（无路径基址的既有行为不变）。
    记录于契约文档。"""
    base = resource.base_url.rstrip("/")
    return base if base.endswith("/v1") else base + "/v1"


def build_chat_model(resource: ModelResource, *, max_tokens: int | None = None):
    """构造 LangChain 官方 ChatOpenAI 适配实例。

    端点与凭据全部显式传入（不读取 OPENAI_API_KEY/OPENAI_BASE_URL 等外部环境
    变量）；max_retries=0——协议失败明确上报，不作未经验证的隐式重试；
    不使用任何追踪/遥测回调。

    R1-01（CF-WO-009）：显式 `use_responses_api=False`——底座声明的协议是
    openai-chat（Chat Completions），不得因模型标识（如 gpt-6* 系）被 SDK
    自动切换到 Responses API（Responses 会携带 temperature 并被部分网关拒绝；
    路由与 Agent 必须走同一受控协议形态）。
    """
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=resource.model,
        base_url=api_base_url(resource),
        api_key=resource.api_key or "cf-synthetic-standin-no-key",
        timeout=resource.timeout_s,
        max_retries=0,
        temperature=0,
        max_tokens=max_tokens,
        use_responses_api=False,
    )


def _to_lc_messages(messages: list[dict]) -> list:
    from langchain_core.messages import (AIMessage, HumanMessage, SystemMessage,
                                         ToolMessage)

    converted = []
    for message in messages:
        role = message.get("role")
        content = message.get("content") or ""
        if role == "system":
            converted.append(SystemMessage(content=content))
        elif role == "assistant":
            converted.append(AIMessage(
                content=content,
                tool_calls=[{"name": call["function"]["name"],
                             "args": json.loads(call["function"].get("arguments") or "{}"),
                             "id": call.get("id")}
                            for call in message.get("tool_calls") or []]))
        elif role == "tool":
            converted.append(ToolMessage(content=content,
                                         tool_call_id=message.get("tool_call_id") or "",
                                         name=message.get("name")))
        else:
            converted.append(HumanMessage(content=content))
    return converted


def enforce_context_budget(resource: ModelResource, messages: list[dict],
                           tools: list[dict] | None = None, *, purpose: str) -> int:
    """R1-02：每次实际模型调用前的容量预算闸—— messages+tools 近似 token 超过
    （容量 − 输出预留）时明确失败，**不发送超限请求**；优先保留当前任务与必要
    内容，放不下时要求缩短，不静默丢关键任务。返回本次近似 token 数（可留痕）。"""
    used = count_tokens(messages, tools)
    if used > resource.context_capacity - resource.output_reserve:
        raise ContextOverBudget(
            f"{purpose}的模型输入约 {used} token，超出该模型容量 "
            f"{resource.context_capacity} 减输出预留 {resource.output_reserve}；"
            "请求未发送（不静默丢弃当前任务或对象），请缩短历史/引用/工具后重试")
    return used


def budgeted_chat_model(inner, resource: ModelResource,
                        tool_payloads: list[dict] | None, *, purpose: str,
                        pre_send=None):
    """R1-02/R3-01：包一层预算闸的 chat model——图内**每一轮**实际请求发送前
    都按容量预算检查（工具回包增长后的后续轮次同样生效），超限明确失败且不
    发送该轮请求；`pre_send`（可选异步回调）在每轮发送前执行现行授权断言，
    撤权即明确停止。不改动内层模型的协议行为。"""
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage, ToolMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from pydantic import ConfigDict, Field

    def lc_to_dicts(messages) -> list[dict]:
        converted = []
        for message in messages:
            if isinstance(message, AIMessage):
                converted.append({
                    "role": "assistant", "content": message.content,
                    "tool_calls": [{"id": call.get("id"), "type": "function",
                                    "function": {"name": call.get("name"),
                                                 "arguments": json.dumps(
                                                     call.get("args") or {},
                                                     ensure_ascii=False)}}
                                   for call in (message.tool_calls or [])]})
            elif isinstance(message, ToolMessage):
                converted.append({"role": "tool", "content": message.content,
                                  "name": message.name,
                                  "tool_call_id": message.tool_call_id})
            else:
                converted.append({"role": getattr(message, "type", "user")
                                  .replace("human", "user"),
                                  "content": message.content})
        return converted

    class Budgeted(BaseChatModel):
        model_config = ConfigDict(arbitrary_types_allowed=True)
        inner_model: object = Field()
        last_tokens: int = 0

        @property
        def _llm_type(self) -> str:
            return "cf-budgeted-chat"

        def bind_tools(self, tools, **kwargs):
            # 保持预算闸：绑定工具返回的仍是带闸包装（不会绕回未包装的模型）
            return Budgeted(inner_model=self.inner_model.bind_tools(tools, **kwargs))

        def _check(self, messages) -> None:
            self.last_tokens = enforce_context_budget(
                resource, lc_to_dicts(messages), tool_payloads, purpose=purpose)

        async def _agenerate(self, messages, stop=None, run_manager=None,
                             **kwargs) -> ChatResult:
            if pre_send is not None:
                # R3-01（F10）：每轮发送前的现行授权断言（撤权即停止）
                await pre_send()
            self._check(messages)
            answer = await self.inner_model.ainvoke(messages, stop=stop, **kwargs)
            return ChatResult(generations=[ChatGeneration(message=answer)])

        def _generate(self, messages, stop=None, run_manager=None,
                      **kwargs) -> ChatResult:
            self._check(messages)
            answer = self.inner_model.invoke(messages, stop=stop, **kwargs)
            return ChatResult(generations=[ChatGeneration(message=answer)])

    return Budgeted(inner_model=inner)


async def chat_completion(resource: ModelResource, messages: list[dict], *,
                          tools: list[dict] | None = None,
                          max_tokens: int | None = None) -> dict:
    """经 ChatOpenAI 适配执行一次 chat completion；返回协议化结果视图。

    失败分类：ModelUnavailable（超时/断连/5xx）、ModelProtocolError（4xx/形态非法）。
    不隐式重试；工具定义只来自服务端登记的允许工具。R1-02：发送前按容量预算
    检查（ContextOverBudget 时不发送请求），输出预留下限即 max_tokens（默认取
    资源配置的输出预留）。
    """
    model = build_chat_model(resource,
                             max_tokens=max_tokens or resource.output_reserve)
    if tools:
        model = model.bind_tools(tools)
    used = enforce_context_budget(resource, messages, tools, purpose="本次调用")
    try:
        answer = await model.ainvoke(_to_lc_messages(messages))
    except DomainError:
        raise
    except Exception as exc:
        raise _classify_model_error(exc) from exc
    content = answer.content if isinstance(answer.content, str) \
        else json.dumps(answer.content, ensure_ascii=False)
    tool_calls = [{"id": call.get("id"), "type": "function",
                   "function": {"name": call.get("name"),
                                "arguments": json.dumps(call.get("args") or {},
                                                        ensure_ascii=False)}}
                  for call in (answer.tool_calls or [])]
    metadata = getattr(answer, "response_metadata", None) or {}
    return {"role": "assistant", "content": content, "tool_calls": tool_calls,
            "finish_reason": metadata.get("finish_reason") or "stop",
            "model": metadata.get("model_name") or resource.model,
            "request_tokens": used}


def _classify_model_error(exc: BaseException) -> DomainError:
    """把底层异常归入明确失败类别（不包装为成功）。保留旧名供既有引用。"""
    return classify_model_error(exc)


# CF-WO-012 W03：失败的用户可见结果说明——准确说明未完成、无候选、无业务修改
# 与可采取的下一步；具体失败类别（超时/不可用/协议）在前半句如实表达。
_FAILURE_OUTCOME = ("本次交互未完成，未形成候选，业务数据未修改；"
                    "未隐式重试，可稍后重新发起，或在页面上手动完成操作")


def classify_model_error(exc: BaseException) -> DomainError:
    """把底层模型/传输异常归入明确失败类别，并给出用户可理解的准确文案。

    - `detail`（用户可见）：失败类别 + 结果说明 + 下一步；**不把工具调用上限
      说成失败原因**，不暴露内部执行细节或英文原始错误；
    - `diagnostic`（维护者定位）：原始异常类型与首行摘要（已按脱敏规则处理），
      随审计/步骤留痕，不进用户可见文案；
    - 分类：超时/断连 → ModelUnavailable；5xx → ModelUnavailable；4xx/响应形态
      非法/其他 → ModelProtocolError。不隐式重试，不包装为成功。
    """
    name = type(exc).__name__
    status = getattr(exc, "status_code", None)
    if status is None and hasattr(exc, "response"):
        status = getattr(exc.response, "status_code", None)
    # CF-WO-012 R1（F01）：先对完整异常内容脱敏、再取首行限长——旧实现先截断
    # 200 字符再脱敏，较长的带引号凭据值被切断后无法整体识别，片段会进入
    # diagnostic 与审计；截断/脱敏均带明确标记（见 safe_error_brief）。
    brief = safe_error_brief(str(exc), 200) or name
    diagnostic = safe_error_text(f"{name}: {brief}", 300)
    if "Timeout" in name:
        return ModelUnavailable(f"模型服务响应超时（超过配置时限未答复）：{_FAILURE_OUTCOME}",
                                diagnostic=diagnostic)
    if "Connect" in name or "Connection" in name:
        return ModelUnavailable(f"模型服务连接失败（端点不可达）：{_FAILURE_OUTCOME}",
                                diagnostic=diagnostic)
    if isinstance(status, int):
        if status >= 500:
            return ModelUnavailable(f"模型服务暂时不可用（HTTP {status}）：{_FAILURE_OUTCOME}",
                                    diagnostic=diagnostic)
        return ModelProtocolError(
            f"模型服务拒绝了本次请求（HTTP {status}）：{_FAILURE_OUTCOME}；"
            "若反复出现请联系维护者查看运行记录", diagnostic=diagnostic)
    return ModelProtocolError(
        f"模型调用未成功（{name}）：{_FAILURE_OUTCOME}；若反复出现请联系维护者查看运行记录",
        diagnostic=diagnostic)


def require_route_shape(response: dict[str, Any]) -> str:
    """路由响应必须是含文本内容的消息（不接收工具调用作为路由结果）。"""
    if response.get("tool_calls"):
        raise ModelProtocolError("模型在路由响应中返回了工具调用（路由只允许选择场景或补问）")
    content = response.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ModelProtocolError("模型路由响应缺少文本内容")
    return content.strip()
