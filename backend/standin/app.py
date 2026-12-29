"""外部服务本机合成替身应用（CF-WO-005）。

协议（本项目声明的合成参考协议，不是通用供应商协议）：

- 请求信封为 ``{"request_id", "payload_hash", "payload"}``；响应回显同一身份，
  请求身份相同但内容不同的重复提交明确冲突（不覆盖既有事实）。
- 同步读取/计算：``POST /invoke`` —— 立即返回完成或明确失败（4xx）。
- 异步任务：``POST /tasks`` 受理并返回任务编号；``GET /tasks/{task_id}`` 查询；
  ``GET /requests/{request_id}`` 按原请求身份查询（供"编号未保存"的找回路径，
  是否使用由底座对各个服务的声明决定）。
- 正式远端发布：``POST /exchange/publish`` —— 对象版本前提核查：既有发布版本
  不低于请求版本时以 409 `precondition_failed` 明确拒绝，不覆盖更新的合成事实。
  ``GET /exchange/entries/{object_id}`` 读取当前发布条目（合成远端业务事实）。
- 故障注入（仅本机合成验证，/test/*）：使响应冻结（屏障）、任务查询暂时 503、
  手工完成任务/明确失败、读取实际 POST/查询计数与存储概况。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

SUBMIT_PATHS = {"/invoke", "/tasks", "/exchange/publish"}


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str
    payload_hash: str
    payload: dict[str, Any]


def payload_hash(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode()).hexdigest()


def create_app() -> FastAPI:
    app = FastAPI(title="合成远端替身（本机，独立合成存储）")
    app.state.tasks = {}            # task_id -> task dict
    app.state.requests = {}         # request_id -> (payload_hash, task_id|None, response)
    app.state.entries = {}          # object_id -> 已发布条目（正式合成业务事实）
    app.state.posts = {path: 0 for path in SUBMIT_PATHS}
    app.state.gets = 0
    app.state.accepted = asyncio.Event()   # /test 屏障可以观察"远端已受理"
    app.state.hold = asyncio.Event()
    app.state.hold.set()                   # 置位后用 clear 表示冻结响应
    app.state.response_held = False
    app.state.block_query = False
    app.state.receipt_seq = 0
    app.state.query_sleep_ms = 0

    @app.post("/test/hold")
    async def test_hold():
        """冻结后续提交响应直到 /test/release（屏障：构造"远端已受理、响应未发"）。"""
        app.state.hold.clear()
        return {"hold": True}

    @app.post("/test/release")
    async def test_release():
        app.state.hold.set()
        return {"hold": False}

    @app.post("/test/query-block")
    async def test_query_block(enabled: bool = True):
        app.state.block_query = enabled
        return {"block_query": enabled}

    @app.post("/test/query-sleep")
    async def test_query_sleep(ms: int = 0):
        """合成注入：任务查询响应延迟 ms（屏障：确定性构造并发刷新同取一份完成
        结果的次序；只延迟查询，不改变任何合成效果或计数）。"""
        app.state.query_sleep_ms = max(0, min(int(ms), 10000))
        return {"query_sleep_ms": app.state.query_sleep_ms}

    @app.post("/test/corrupt-request/{request_id}")
    async def test_corrupt_request(request_id: str, object_id: str):
        """合成注入：把已受理请求的存储回执中的业务对象改为其他对象——
        用于验证"信封身份/摘要匹配但业务对象不符"的代表性回执被领域核验拒绝。
        只影响本替身测试接口，不改变已发生的合成效果（/exchange/entries 仍记录真实对象）。"""
        record = app.state.requests.get(request_id)
        if record is None:
            raise HTTPException(404, "请求不存在")
        stored_hash, task_id, stored_response = record
        if stored_response is None:
            raise HTTPException(409, "响应尚未发出，不能篡改")
        response = dict(stored_response)
        result = dict(response.get("result") or {})
        entry = dict(result.get("entry") or {})
        entry["object_id"] = object_id
        result["entry"] = entry
        response["result"] = result
        app.state.requests[request_id] = (stored_hash, task_id, response)
        return {"corrupted": request_id, "object_id": object_id}

    @app.get("/test/stats")
    async def test_stats():
        return {"posts": dict(app.state.posts), "gets": app.state.gets,
                "task_count": len(app.state.tasks),
                "request_count": len(app.state.requests),
                "entry_count": len(app.state.entries),
                "response_held": app.state.response_held,
                "block_query": app.state.block_query}

    def register_request(body: Body, response: dict | None) -> dict:
        existing = app.state.requests.get(body.request_id)
        if existing is not None:
            stored_hash, _task, stored_response = existing
            if stored_hash != body.payload_hash:
                raise HTTPException(409, "请求身份已被不同内容使用（不覆盖既有记录）")
            if stored_response is None:
                raise HTTPException(
                    409, "请求已受理但尚未发出响应（请按任务编号查询，不得重复提交）")
            return stored_response
        if body.payload_hash != payload_hash(body.payload):
            raise HTTPException(422, "payload_hash 与请求内容不一致")
        return None

    def remember(body: Body, response: dict, task_id: str | None) -> None:
        app.state.requests[body.request_id] = (body.payload_hash, task_id, dict(response))

    @app.middleware("http")
    async def test_controls(request: Request, call_next):
        if (app.state.block_query and request.method == "GET"
                and request.url.path.startswith("/tasks/")):
            app.state.gets += 1
            return JSONResponse({"detail": "合成查询中断故障"}, status_code=503)
        if (request.method == "GET" and request.url.path.startswith("/tasks/")
                and app.state.query_sleep_ms):
            await asyncio.sleep(app.state.query_sleep_ms / 1000)
        response = await call_next(request)
        if request.method == "POST" and request.url.path in SUBMIT_PATHS:
            path = request.url.path
            # 响应冻结屏障：远端已受理并可查证，但响应尚未发出（只确定次序）
            if not app.state.hold.is_set():
                app.state.response_held = True
                # 先记下"已受理但响应未发出"（供 /requests 查找可见受理事实）
                await app.state.hold.wait()
            return response
        return response

    @app.post("/invoke")
    async def invoke(body: Body):
        replay = register_request(body, None)
        if replay is not None:
            return replay
        app.state.posts["/invoke"] += 1
        payload = body.payload
        note = str(payload.get("note", ""))
        if "拒绝" in note:
            raise HTTPException(422, "术语校验明确拒绝：内容被远端规则拒绝")
        issues = []
        if "违禁" in note:
            issues.append("包含不合规词")
        if len(note) > 80:
            issues.append("超过 80 字符")
        result = {"verdict": "rejected" if issues else "accepted", "issues": issues,
                  "length": len(note),
                  "object_id": (payload.get("object") or {}).get("id")}
        response = {"request_id": body.request_id, "payload_hash": body.payload_hash,
                    "status": "completed", "result": result}
        remember(body, response, None)
        return response

    @app.post("/tasks")
    async def enqueue(body: Body):
        replay = register_request(body, None)
        if replay is not None:
            return replay
        app.state.posts["/tasks"] += 1
        task_id = uuid4().hex
        task = {"task_id": task_id, "request_id": body.request_id,
                "payload_hash": body.payload_hash, "payload": body.payload,
                "status": "pending", "result": None, "error": None}
        app.state.tasks[task_id] = task
        app.state.accepted.set()
        response = {"request_id": body.request_id, "payload_hash": body.payload_hash,
                    "task_id": task_id, "status": "pending"}
        remember(body, response, task_id)
        return response

    def envelope(task: dict) -> dict:
        return {"request_id": task["request_id"], "payload_hash": task["payload_hash"],
                "task_id": task["task_id"], "status": task["status"],
                "result": task["result"], "error": task["error"]}

    @app.get("/tasks/{task_id}")
    async def get_task(task_id: str):
        app.state.gets += 1
        task = app.state.tasks.get(task_id)
        if task is None:
            raise HTTPException(404, "任务不存在")
        return envelope(task)

    @app.get("/requests/{request_id}")
    async def find_request(request_id: str):
        record = app.state.requests.get(request_id)
        if record is None:
            raise HTTPException(404, "请求不存在")
        stored_hash, task_id, stored_response = record
        if task_id is not None and task_id in app.state.tasks:
            return envelope(app.state.tasks[task_id])
        return dict(stored_response)

    @app.post("/test/tasks/{task_id}/complete")
    async def complete_task(task_id: str, result: dict[str, Any] | None = None):
        task = app.state.tasks.get(task_id)
        if task is None:
            raise HTTPException(404, "任务不存在")
        payload = task["payload"]
        note = str(payload.get("note", ""))
        task["status"] = "completed"
        task["result"] = result if result is not None else {
            "suggested_note": f"[外部复核] {note}",
            "object_id": (payload.get("object") or {}).get("id"),
            "review_round": 1}
        return envelope(task)

    @app.post("/test/tasks/{task_id}/fail")
    async def fail_task(task_id: str):
        task = app.state.tasks.get(task_id)
        if task is None:
            raise HTTPException(404, "任务不存在")
        task["status"] = "failed"
        task["error"] = "远端任务明确失败（合成规则拒绝）"
        return envelope(task)

    @app.post("/exchange/publish")
    async def publish(body: Body):
        replay = register_request(body, None)
        if replay is not None:
            return replay
        app.state.posts["/exchange/publish"] += 1
        payload = body.payload
        target = payload.get("object")
        if not isinstance(target, dict) or not target.get("id") or not target.get("version"):
            raise HTTPException(422, "发布缺少对象身份与版本")
        object_id, version = str(target["id"]), int(target["version"])
        note = str(payload.get("note", ""))
        if not note.strip():
            raise HTTPException(422, "发布内容为空")
        existing = app.state.entries.get(object_id)
        if existing is not None and existing["published_version"] >= version:
            # 对象版本前提不成立：明确拒绝，不覆盖较新的合成远端业务事实
            raise HTTPException(
                409, f"precondition_failed: 对象已有较新发布版本 "
                     f"v{existing['published_version']}，拒绝 v{version}（不覆盖新事实）")
        app.state.receipt_seq += 1
        entry = {"object_id": object_id, "published_version": version, "note": note,
                 "receipt_id": f"rcpt-{app.state.receipt_seq:05d}"}
        app.state.entries[object_id] = entry
        response = {"request_id": body.request_id, "payload_hash": body.payload_hash,
                    "status": "completed", "result": {"entry": dict(entry)}}
        remember(body, response, None)
        return response

    @app.get("/exchange/entries/{object_id}")
    async def read_entry(object_id: str):
        entry = app.state.entries.get(object_id)
        if entry is None:
            raise HTTPException(404, "对象尚未发布")
        return dict(entry)

    return app
