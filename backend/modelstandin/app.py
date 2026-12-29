"""OpenAI chat completions 协议的本机模型替身应用（CF-WO-006 W01）。

协议（OpenAI chat completions 的最小兼容子集，**不是**真实供应商）：

- ``POST /v1/chat/completions``：接收 ``{"model", "messages", "tools"?,
  "max_tokens"?}``，按脚本队列返回 ``chat.completion`` 形态响应；``usage``
  为字符近似的合成计数（仅供观察，不用于预算判定）。
- 响应脚本（``POST /test/script``，FIFO 队列，每次请求消耗一条）：
  - ``{"content": "..."}``：助手文本（路由响应应为其约定的 JSON 文本）；
  - ``{"tool_calls": [{"name": "...", "arguments": {...}}]}``：工具调用回合；
  - ``{"http_error": 500, "body": "..."}``：协议/可用性故障注入；
  - ``{"timeout_ms": n}``：响应延迟注入（配合客户端超时构造超时失败）；
  - ``{"invalid": true}``：返回非法 JSON 正文（协议形态故障注入）。
- 队列耗尽时的**确定性默认规则**（规则匹配，不是自然语言理解）：
  路由请求（系统消息含允许菜单）按用户文本对菜单 scene_id/name 做唯一子串
  命中则 select，否则 clarify；带 tools 的非路由请求回显一条如实文本。
- ``GET /test/requests``：实际收到的请求原文（协议证据）；``POST /test/reset``
  清空脚本与捕获。替身不访问实例数据库，不发起任何外发请求。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


def _synthetic_usage(payload: dict, completion: str) -> dict:
    prompt_chars = sum(len(str(m.get("content") or ""))
                       for m in payload.get("messages") or [])
    prompt = max(1, prompt_chars // 4)
    completion_tokens = max(1, len(completion) // 4)
    return {"prompt_tokens": prompt, "completion_tokens": completion_tokens,
            "total_tokens": prompt + completion_tokens,
            "note": "字符近似合成计数，非真实 tokenizer"}


def _completion(payload: dict, message: dict, finish: str) -> dict:
    return {"id": f"chatcmpl-syn-{uuid4().hex[:24]}", "object": "chat.completion",
            "created": int(time.time()), "model": payload.get("model") or "cf-synthetic-nl",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": _synthetic_usage(payload, str(message.get("content") or ""))}


ASSIST_MARKER = "CF_WORKBENCH_ASSISTANT"
_ASSIST_MENU_MARKER = "候选场景菜单（仅需要形成待确认修改时使用；menu 之外的选择无效）："
_ASSIST_INTENT_WORDS = ("解释", "试算", "候选", "建议", "汇总", "校验", "复核",
                        "发布", "读取", "检查", "修改", "调整")


def _assist_parse_json_block(text: str, marker: str) -> dict:
    """从当前请求文本中解析指定前缀行后的 JSON 对象（确定性文本规则）。"""
    if marker not in text:
        return {}
    tail = text.split(marker, 1)[1]
    # 事实/草稿 JSON 为单行紧凑形态，取前缀行后的第一行
    block = tail.strip().splitlines()[0].strip() if tail.strip() else ""
    try:
        value = json.loads(block)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _assist_menu(content: str) -> list[dict]:
    if _ASSIST_MENU_MARKER not in content:
        return []
    tail = content.split(_ASSIST_MENU_MARKER, 1)[1]
    block = tail.split("\n\n当前页面可调用", 1)[0].strip()
    try:
        menu = json.loads(block)
    except ValueError:
        return []
    return menu if isinstance(menu, list) else []


def _assist_current_input(payload: dict) -> str:
    """助手任务消息：HumanMessage 为约定 JSON，input 字段是当前请求文本。"""
    human = next((m for m in reversed(payload.get("messages") or [])
                  if m.get("role") == "user"), {})
    content = str(human.get("content") or "")
    try:
        body = json.loads(content)
        if isinstance(body, dict) and isinstance(body.get("input"), str):
            return body["input"]
    except ValueError:
        pass
    return content


def _assist_derive_args(tool: dict, text: str, facts: dict, draft: dict) -> dict | None:
    """按工具 input_schema 从当前请求文本确定性推导参数（可选键可推则填）；
    required 键推不出时返回 None。"""
    import re as _re
    function = tool.get("function") or {}
    schema = function.get("parameters") or {}
    properties = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    object_match = _re.search(r"当前对象：\S+?:(\S+?)（", text)

    def derive(key: str):
        if key == "id":
            return object_match.group(1) if object_match else None
        if key == "note":
            value = draft.get("note") or facts.get("note")
            return value if isinstance(value, str) and value else None
        if key == "discount":
            value = draft.get("discount", facts.get("discount"))
            return value if isinstance(value, int) else None
        if key == "current":
            value = facts.get("score", facts.get("discount"))
            return value if isinstance(value, int) else None
        if key == "draft":
            value = draft.get("score", draft.get("discount"))
            return value if isinstance(value, int) else None
        return None

    args: dict = {}
    for key in dict.fromkeys([*required, *properties]):
        value = derive(key)
        if value is None:
            if key in required:
                return None
            continue
        args[key] = value
    return args


def _default_assist_reply(payload: dict) -> dict:
    """工作助手请求的确定性默认行为（规则匹配，不是自然语言理解）：

    1. 当前请求含明确候选意图且菜单唯一命中 → select_scene 伪工具调用；
    2. 否则依次调用尚未有结果的只读/计算工具（参数从请求文本确定性推导）；
    3. 全部工具有结果后 → 如实回显工具结果的说明文本；
    4. 无法推导时 → 一个简短的确定性补问/说明。
    """
    messages = payload.get("messages") or []
    system = next((m for m in messages if m.get("role") == "system"), {})
    content = str(system.get("content") or "")
    menu = _assist_menu(content)
    tools = [t for t in (payload.get("tools") or [])
             if (t.get("function") or {}).get("name") != "select_scene"]
    # 已回包工具：tool 消息的 name 可能缺失，经 assistant tool_calls 的 id 反查
    call_names: dict[str, str] = {}
    for message in messages:
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            if call.get("id") and function.get("name"):
                call_names[str(call["id"])] = str(function["name"])
    answered = set()
    for message in messages:
        if message.get("role") != "tool":
            continue
        answered.add(str(message.get("name")
                       or call_names.get(str(message.get("tool_call_id") or "")) or ""))
    text = _assist_current_input(payload)
    facts = _assist_parse_json_block(text, "受理时对象事实（领域服务核验）：")
    draft = _assist_parse_json_block(text, "未保存草稿（仅本次请求可见，不是正式数据）：")
    # 1) 候选意图：命中且唯一才选择；多命中/未命中不落选择（不猜测）；
    #    select_scene 已记录过（其回包已存在）时不重复选择
    if (menu and "select_scene" not in answered
            and any(word in text for word in ("候选", "修改", "调整", "改成", "设为"))):
        import re as _re2
        hits = []
        for item in menu:
            # 名称去掉括号标注后参与意图词匹配（避免"（候选）"类标注造成歧义）
            name = _re2.sub(r"（[^）]*）", "", str(item.get("name") or ""))
            full_name = str(item.get("name") or "")
            score = sum(1 for word in _ASSIST_INTENT_WORDS
                        if word in text and word in name)
            if item.get("scene_id") and (item["scene_id"] in text
                                         or (full_name and full_name in text)):
                score += 2
            if score:
                hits.append((score, item))
        if hits:
            best = max(score for score, _ in hits)
            top = [item for score, item in hits if score == best]
            if len(top) == 1:
                chosen = top[0]
                # 用户明确给出数值时经受控参数传递（确定性规则：%/「」提取），
                # 冲突检测由领域在服务端执行（替身不做判断）
                import re as _re3
                scene_params: dict = {}
                declared = chosen.get("params") or []
                if "discount" in declared:
                    values = _re3.findall(r"(\d{1,2})\s*%", text)
                    if values:
                        scene_params["discount"] = int(values[0])
                if "note" in declared:
                    quoted = _re3.findall(r"「([^「」]{1,80})」", text)
                    if quoted:
                        scene_params["note"] = _re3.sub(r"^\[?审阅建议\]?\s*", "",
                                                        quoted[0]).strip()
                return _completion(
                    payload, {"role": "assistant", "content": "",
                              "tool_calls": [{"id": "call_syn_scene", "type": "function",
                                              "function": {"name": "select_scene",
                                                           "arguments": json.dumps(
                                                               {"scene_id": chosen["scene_id"],
                                                                "params": scene_params},
                                                               ensure_ascii=False)}}]},
                    "tool_calls")
    # 2) 尚有未回包的只读/计算工具 → 调用第一个（确定性顺序）；
    #    select_scene 已记录后直接进入如实汇总，不再调用其他工具
    if "select_scene" not in answered:
        for tool in tools:
            name = (tool.get("function") or {}).get("name")
            if not name or name in answered:
                continue
            args = _assist_derive_args(tool, text, facts, draft)
            if args is None:
                continue
            return _completion(
                payload, {"role": "assistant", "content": "",
                          "tool_calls": [{"id": f"call_syn_{name}", "type": "function",
                                          "function": {"name": name,
                                                       "arguments": json.dumps(
                                                           args, ensure_ascii=False)}}]},
                "tool_calls")
    # 3) 工具结果齐了 → 如实回显（工具输出真实进入回答）
    tool_results = [m for m in messages if m.get("role") == "tool"]
    if tool_results:
        lines = ["根据已完成的查询与试算（本机替身的确定性回显，不是自然语言理解）："]
        for message in tool_results:
            name = message.get("name") \
                or call_names.get(str(message.get("tool_call_id") or "")) or "tool"
            lines.append(f"- {name}: {message.get('content')}")
        lines.append("以上为工具实际返回内容；如需修改业务数据，请说明要调整的内容，"
                     "我会形成待确认候选（仍须你确认后才保存）。")
        return _completion(payload, {"role": "assistant", "content": "\n".join(lines)},
                           "stop")
    # 4) 无法推导 → 确定性说明/补问
    note = ("我可以围绕当前页面与对象查询、解释或试算；需要修改时会先形成待确认候选。"
            "请说明具体要做什么（本机替身的确定性默认回答，脚本队列为空）。")
    return _completion(payload, {"role": "assistant", "content": note}, "stop")


def _default_route_reply(payload: dict) -> dict:
    """确定性默认路由：唯一子串命中菜单 → select；否则 clarify（非 NLU）。"""
    system = next((m for m in payload.get("messages") or [] if m.get("role") == "system"), {})
    content = str(system.get("content") or "")
    marker = "允许菜单："
    menu: list[dict] = []
    if marker in content:
        try:
            menu = json.loads(content.split(marker, 1)[1].strip())
        except ValueError:
            menu = []
    last_user = next((m for m in reversed(payload.get("messages") or [])
                      if m.get("role") == "user"), {})
    text = str(last_user.get("content") or "")
    hits = [item for item in menu
            if item.get("scene_id") and
            (item["scene_id"] in text or (item.get("name") and item["name"] in text))]
    if len(hits) == 1:
        reply = {"kind": "select", "scene_id": hits[0]["scene_id"], "params": {}}
    else:
        reply = {"kind": "clarify",
                 "question": "我需要更明确的指示：要对当前对象做哪项工作？"
                             "（可说明：查询解释、用未保存草稿试算，或形成修改候选）"}
    return _completion(payload, {"role": "assistant",
                                 "content": json.dumps(reply, ensure_ascii=False)},
                       "stop")


def _default_reply(payload: dict) -> dict:
    messages = payload.get("messages") or []
    if any(ASSIST_MARKER in str(m.get("content") or "") for m in messages
           if m.get("role") == "system"):
        # CF-WO-011：工作助手请求的确定性默认行为（规则匹配，非自然语言理解）
        return _default_assist_reply(payload)
    if payload.get("tools"):
        note = ("模型替身默认回答：收到带工具定义的请求，但脚本队列为空，未调用工具"
                "（可用 /test/script 预置 tool_calls 回合）")
    elif any("允许菜单" in str(m.get("content") or "") for m in messages
             if m.get("role") == "system"):
        return _default_route_reply(payload)
    else:
        note = "模型替身默认回答：脚本队列为空（可用 /test/script 预置响应）"
    return _completion(payload, {"role": "assistant", "content": note}, "stop")


def create_app() -> FastAPI:
    app = FastAPI(title="模型协议替身（本机，非真实模型）")
    app.state.script = []        # FIFO 响应脚本
    app.state.requests = []      # 实际收到的请求捕获（最多保留 200 条）

    @app.post("/test/script")
    async def set_script(items: list[dict[str, Any]]):
        """替换响应脚本队列（FIFO）。"""
        app.state.script = [dict(item) for item in items]
        return {"queued": len(app.state.script)}

    @app.post("/test/script/append")
    async def append_script(items: list[dict[str, Any]]):
        app.state.script.extend(dict(item) for item in items)
        return {"queued": len(app.state.script)}

    @app.get("/test/requests")
    async def captured_requests():
        return {"count": len(app.state.requests), "requests": list(app.state.requests)}

    @app.get("/test/stats")
    async def stats():
        return {"scripted": len(app.state.script), "captured": len(app.state.requests)}

    @app.post("/test/reset")
    async def reset():
        app.state.script = []
        app.state.requests = []
        return {"reset": True}

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        try:
            payload = await request.json()
        except ValueError:
            return JSONResponse({"error": {"message": "请求体不是 JSON",
                                           "type": "invalid_request_error"}},
                                status_code=400)
        app.state.requests.append({"payload": payload})
        app.state.requests = app.state.requests[-200:]
        item = app.state.script.pop(0) if app.state.script else None
        if item is None:
            return _default_reply(payload)
        if "timeout_ms" in item:
            # 延迟注入：先冻结响应（供撤销窗口的次序构造），延迟后按本条内容应答
            await asyncio.sleep(max(0, min(int(item["timeout_ms"]), 60000)) / 1000)
            if "content" not in item and "tool_calls" not in item:
                return _default_reply(payload)
        if "http_error" in item:
            status = int(item["http_error"])
            body = item.get("body") or {"error": {"message": f"合成注入 HTTP {status}",
                                                  "type": "synthetic_error"}}
            return JSONResponse(body, status_code=status)
        if item.get("invalid"):
            from fastapi import Response
            return Response("这不是合法 JSON", media_type="text/plain")
        if "tool_calls" in item:
            calls = []
            for index, call in enumerate(item["tool_calls"] or []):
                calls.append({"id": f"call_syn_{index:02d}", "type": "function",
                              "function": {"name": str(call.get("name")),
                                           "arguments": json.dumps(call.get("arguments") or {},
                                                                   ensure_ascii=False)}})
            # CF-WO-012：同一条消息可携带文本内容与工具调用（OpenAI 协议允许；
            # 真实模型"边选择边说明"时的形态），未提供 content 时保持空串。
            return _completion(payload, {"role": "assistant",
                                         "content": str(item.get("content") or ""),
                                         "tool_calls": calls}, "tool_calls")
        content = str(item.get("content") or "")
        return _completion(payload, {"role": "assistant", "content": content}, "stop")

    return app
