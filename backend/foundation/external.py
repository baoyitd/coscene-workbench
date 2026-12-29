"""外部服务调用身份、生命周期与适配器（CF-WO-005）。

设计要点（docs/p0-design-20261203/03-confirmation-data-external.md §5）：

- `foundation_external_calls` 是本地调用记录的唯一权威：可信用户、原运行、
  原页面/对象、可选动作、效果声明、请求摘要与其哈希，以及可靠取得的远端任务
  编号都在**提交前**持久化；任务编号由服务端生成/保存，客户端不能替换。
- 网络调用期间不持有本地数据库事务；状态机：
  prepared（意图已持久化，发送未开始）→ submitting（发送已开始，先提交它再发请求）
  → accepted（异步：编号已可靠保存）/ succeeded / failed / needs_review。
  超时、断连、远端 5xx 或身份核验不一致一律 needs_review——不认定成功也不认定
  未发生，不自动重发。
- 提交只发生一次：重复发起同一运行被 `(run_id, call_key)` 与请求标识防重挡住；
  查询/刷新永远只查原任务/原请求，绝不重新提交。
- 适配器核验回包身份（request_id/payload_hash 回显、任务与请求关联、对象关联）；
  远端服务地址只来自服务端可信配置（装配期解析，见 contracts.resolve_services）。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import httpx
from sqlalchemy import (Boolean, Column, DateTime, ForeignKey, Index, Integer, JSON,
                        String, Text, UniqueConstraint, func)
from sqlalchemy.orm import Mapped, mapped_column

from .data import Base
from .safety import safe_error_text

# 提交路径由服务方式与效果决定（本项目 declared 的合成参考协议）。
SUBMIT_PATHS = {
    ("sync", "read"): "/invoke",
    ("sync", "compute"): "/invoke",
    ("sync", "formal_change"): "/exchange/publish",
    ("async", "compute"): "/tasks",
    ("async", "read"): "/tasks",
    ("async", "formal_change"): "/tasks",
}


class ExternalCall(Base):
    """一次外部调用的身份与状态（唯一权威）。"""

    __tablename__ = "foundation_external_calls"
    __table_args__ = (
        # 本地调用身份与请求身份防重：同一原运行的同一调用槽位只提交一次
        UniqueConstraint("run_id", "call_key"),
        UniqueConstraint("instance_id", "owner_id", "request_id"),
        Index("ix_external_calls_action", "action_id"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    instance_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    action_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    call_key: Mapped[str] = mapped_column(String(40), nullable=False)
    service_id: Mapped[str] = mapped_column(String(80), nullable=False)
    binding: Mapped[str] = mapped_column(String(40), nullable=False)     # 冻结的绑定键
    mode: Mapped[str] = mapped_column(String(12), nullable=False)        # sync | async
    effect: Mapped[str] = mapped_column(String(16), nullable=False)      # read|compute|formal_change
    lookup_by_request: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    page_id: Mapped[str] = mapped_column(String(80), nullable=False)
    object: Mapped[dict | None] = mapped_column(JSON, nullable=True)     # {type,id,version}
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)  # 服务端生成的请求身份
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)          # 必要请求摘要
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # 远端任务编号
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # prepared|submitting|accepted|succeeded|failed|needs_review
    on_complete: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # 冻结的结果处理器
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[Any] = mapped_column(DateTime(timezone=True), nullable=False,
                                            server_default=func.now())
    updated_at: Mapped[Any] = mapped_column(DateTime(timezone=True), nullable=False,
                                            server_default=func.now(), onupdate=func.now())


def payload_hash(payload: dict) -> str:
    """请求内容摘要：规范化 JSON 的 SHA-256（远端回显核验 / 冲突识别）。"""
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode()).hexdigest()


class ExternalRejected(Exception):
    """远端明确拒绝并说明效果未发生（如前提 409、内容规则 422）。"""
    def __init__(self, detail: str, *, receipt: dict | None = None):
        super().__init__(detail)
        self.detail, self.receipt = detail, receipt or {}


class ExternalUncertain(Exception):
    """提交是否发生或结果无法核验（超时/断连/5xx/身份不一致）：不认定成功或失败。"""

    def __init__(self, detail: str, *, task_id: str | None = None):
        super().__init__(detail)
        self.detail, self.task_id = detail, task_id


class ExternalQueryFailed(Exception):
    """查询原任务/原请求暂时失败：保留已知编号与既有状态，不任何重提。"""


class ExternalAdapter:
    """面向声明式外部服务的适配器（真实 HTTP，无其他副作用通道）。"""

    def __init__(self, services: dict[str, Any]):
        self.services = services  # service_id -> ResolvedService

    def service(self, service_id: str):
        service = self.services.get(service_id)
        if service is None:  # 调用记录冻结的服务必须在装配中
            raise ExternalRejected(f"外部服务未登记: {service_id}")
        return service

    @staticmethod
    def _verify_envelope(call: ExternalCall, body: dict, *, require_task: bool) -> dict:
        """核验回包身份：请求身份/摘要回显一致；异步受理必须携带任务编号。"""
        if not isinstance(body, dict):
            raise ExternalUncertain("远端回包形态无法核验")
        if body.get("request_id") != call.request_id \
                or body.get("payload_hash") != call.payload_hash:
            raise ExternalUncertain("远端回包身份与本地调用记录不一致（不采信该回执）",
                                    task_id=body.get("task_id") if isinstance(body, dict) else None)
        if require_task and not isinstance(body.get("task_id"), str):
            raise ExternalUncertain("远端受理回包缺少任务编号")
        return body

    async def submit(self, call: ExternalCall) -> dict:
        """发送一次提交；返回核验后的回包（调用者持久化）。失败分类：
        ExternalRejected=远端明确拒绝（效果未发生）；
        ExternalUncertain=提交是否到达/结果不明（不得重发）。"""
        service = self.service(call.service_id)
        path = SUBMIT_PATHS.get((call.mode, call.effect))
        if path is None:
            raise ExternalRejected(f"外部服务方式与效果组合未声明: {call.mode}/{call.effect}")
        body = {"request_id": call.request_id, "payload_hash": call.payload_hash,
                "payload": call.payload}
        try:
            async with httpx.AsyncClient(timeout=service.timeout) as client:
                response = await client.post(service.base_url + path, json=body)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise ExternalUncertain(f"远端提交是否到达不明（{type(exc).__name__}）；"
                                    "不认定成功或失败，待核对后处理") from exc
        if response.status_code == 409 or response.status_code == 422:
            raise ExternalRejected(
                f"远端明确拒绝（{response.status_code}）：{_brief(response)}，效果未发生")
        if response.status_code >= 400:
            raise ExternalUncertain(f"远端提交结果不明（HTTP {response.status_code}）；"
                                    "不认定成功或失败，待核对后处理")
        try:
            envelope = response.json()
        except ValueError as exc:
            raise ExternalUncertain("远端回包无法解析；提交是否发生不明") from exc
        return self._verify_envelope(call, envelope, require_task=call.mode == "async")

    async def query_task(self, call: ExternalCall) -> dict:
        """按已保存的原始任务编号查询（不重提）。返回核验后的任务信令。"""
        service = self.service(call.service_id)
        try:
            async with httpx.AsyncClient(timeout=service.timeout) as client:
                response = await client.get(f"{service.base_url}/tasks/{call.task_id}")
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise ExternalQueryFailed(f"远端任务查询暂时失败（{type(exc).__name__}）") from exc
        if response.status_code >= 500:
            raise ExternalQueryFailed(f"远端任务查询暂时失败（HTTP {response.status_code}）")
        if response.status_code == 404:
            # 远端明确查无该任务：是否与登记受理冲突→按待核对处理，不认定成功/失败
            raise ExternalUncertain("远端查无已登记的任务编号；提交是否生效不明，待人工核对")
        if response.status_code >= 400:
            raise ExternalQueryFailed(f"远端任务查询暂时失败（HTTP {response.status_code}）")
        self._verify_envelope(call, response.json(), require_task=True)
        body = response.json()
        if str(body.get("task_id")) != call.task_id:
            raise ExternalUncertain("远端任务编号与本地登记不一致（不采信该回执）")
        return body

    async def query_request(self, call: ExternalCall) -> dict:
        """按原请求身份查询（仅服务声明 lookup_by_request 时使用）。

        404 = 远端明确未受理该请求（确知未发生）；其余失败=查询暂时失败。
        """
        service = self.service(call.service_id)
        if not service.lookup_by_request:
            raise ExternalQueryFailed("该服务未声明按原请求查询；请按文档人工核对")
        try:
            async with httpx.AsyncClient(timeout=service.timeout) as client:
                response = await client.get(
                    f"{service.base_url}/requests/{call.request_id}")
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise ExternalQueryFailed(f"按原请求查询暂时失败（{type(exc).__name__}）") from exc
        if response.status_code >= 500:
            raise ExternalQueryFailed(f"按原请求查询暂时失败（HTTP {response.status_code}）")
        if response.status_code == 404:
            raise ExternalRejected("远端明确未受理该请求（确知未发生）；"
                                   "如需重新执行请重新核验授权、目标并重新发起人工确认")
        if response.status_code >= 400:
            raise ExternalQueryFailed(f"按原请求查询暂时失败（HTTP {response.status_code}）")
        return self._verify_envelope(call, response.json(), require_task=False)


def _brief(response) -> str:
    # CF-WO-012 R1（F01 同源加固）：先对完整响应内容脱敏、再限长——旧实现先
    # 截断（120/160）后由出口再脱敏，较长的带引号凭据值被切断后无法整体识别。
    try:
        detail = response.json().get("detail", "")
    except ValueError:
        detail = response.text
    return safe_error_text(str(detail), 160)


OPEN_STATUSES = ("prepared", "submitting", "accepted", "needs_review")


def call_view(call: ExternalCall) -> dict:
    """运行视图中的调用记录视图（只读；编号由服务端保存，不提供写入口）。"""
    return {"id": call.id, "service_id": call.service_id, "binding": call.binding,
            "mode": call.mode, "effect": call.effect, "call_key": call.call_key,
            "status": call.status, "task_id": call.task_id,
            "request_id": call.request_id,
            "object": call.object, "result": call.result, "error": call.error}
