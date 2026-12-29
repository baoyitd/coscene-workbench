"""受控自然语言场景选择（CF-WO-006 W02/W03）。

- 入口标识 `foundation.route`：Chat 内"由工作请求选择场景"。它不是领域场景，
  不进领域清单；受理走与显式选场景相同的注册校验、快照固定、历史截点与防重。
- 给模型的可选菜单只来自**当前页面已登记、公开且声明可选择的场景**（实例 /
  页面／已登记能力过滤）；用户与对象授权在受理期已由领域 prepare 核验，历史
  内容另按领域历史规则过滤。菜单不含确认、拒绝或任何正式写入入口。
- 模型响应只可选择菜单内场景与受控参数（JSON：select / clarify）；服务端重新
  校验：未知场景、未声明参数、参数形态非法一律明确失败，不执行任何场景。
  补问（clarify）不产生正式业务写入，属于同会话可继续的对话——后续回答与
  原问题同在受理截点前的历史中，模型可基于二者完成一次选择。
- 上下文组装：固定场景说明、菜单、当前请求与获准页面／对象先占预算；明确
  引用（同会话、截点前、当前有权的消息）优先，其后从当前用户当前会话按
  完整"请求/回答"片段由近及远选取；近似 token 预算裁剪，超出明确失败
  （ContextOverBudget），不静默丢弃当前对象或用户请求。
"""

from __future__ import annotations

import json
from typing import Any

from .contracts import DomainError, Manifest
from .models import ContextOverBudget, count_tokens

ROUTE_SCENE_ID = "foundation.route"
ROUTE_SCENE_LABEL = "由工作请求选择场景"

ROUTE_INSTRUCTIONS = """你是领域工作台的工作请求分诊器。你只能从下方"允许菜单"中选择一项已登记的工作场景，或在信息不足时提出一个补问。
规则：
1. 只能选择允许菜单中的 scene_id；不得编造菜单外的场景、对象、工具或参数。
2. 意图、引用对象或必要参数不明确时返回补问（clarify），不要猜测目标。
3. 参数只能使用该场景 params 白名单内的键；不需要参数时给空对象。
4. 确认、保存与正式业务写入由人决定，不由你执行；你只形成选择或补问。
5. 草稿是未保存内容；涉及草稿的结果必须按未保存对待。
6. 输出必须是一个 JSON 对象，且只输出该对象：
   {"kind": "select", "scene_id": "<菜单内场景>", "params": {...}}
   或 {"kind": "clarify", "question": "<向用户提出的一个补问>"}"""

PARAM_VALUE_MAX = 120
PARAMS_JSON_MAX = 600


def build_menu(manifest: Manifest, page_id: str) -> list[dict]:
    """当前页面的模型可选菜单（实例/页面/已登记能力过滤后的最小能力集）。"""
    menu = []
    for scene in manifest.scenes:
        if not scene.public or not scene.nl_selectable or page_id not in scene.pages:
            continue
        menu.append({"scene_id": scene.id, "name": scene.name,
                     "description": scene.description,
                     "effect": "read_only_or_trial" if scene.effect == "read"
                               else "proposal_requires_human_confirmation",
                     "params": list(scene.nl_params)})
    return menu


def menu_view_text(menu: list[dict]) -> str:
    return json.dumps(menu, ensure_ascii=False, indent=1)


def system_message(menu: list[dict]) -> dict:
    return {"role": "system",
            "content": f"{ROUTE_INSTRUCTIONS}\n\n允许菜单：\n{menu_view_text(menu)}"}


def history_message_view(message: dict) -> dict:
    """历史消息进入模型输入的形式：保留角色与跨页来源，不注入其他会话。"""
    origin = message.get("origin") or {}
    label = origin.get("page_label") or message.get("page_id") or ""
    obj = origin.get("object")
    source = f"{label} · 对象 {obj['type']}:{obj['id']}" if obj else f"{label} · 无对象"
    return {"role": message.get("role") or "user",
            "content": f"[来源:{source}] {message.get('content') or ''}"}


def current_request_message(*, prompt: str, page_label: str, page_id: str,
                            object_ref: dict | None, facts: dict,
                            draft: dict, references: list[dict]) -> dict:
    """当前请求消息：获准页面/对象、受理时事实、未保存草稿与明确引用优先呈现。"""
    parts = [f"当前页面：{page_label}（{page_id}）"]
    if object_ref:
        parts.append(
            f"当前对象：{object_ref['type']}:{object_ref['id']}（版本 v{object_ref['version']}）")
        if facts:
            parts.append("受理时对象事实（领域服务核验）："
                         + json.dumps(facts, ensure_ascii=False))
    else:
        parts.append("当前页面无业务对象。")
    if draft:
        parts.append("未保存草稿（仅本次请求可见，不是正式数据）："
                     + json.dumps(draft, ensure_ascii=False))
    if references:
        refs = [f"[引用:{item.get('origin', {}).get('page_label') or item.get('page_id')}] "
                f"{item.get('role')}: {item.get('content')}" for item in references]
        parts.append("用户明确引用的同会话消息（优先参考）：\n" + "\n".join(refs))
    parts.append(f"本次工作请求：{prompt}")
    return {"role": "user", "content": "\n".join(parts)}


def assemble_route_messages(*, menu: list[dict], history: list[dict],
                            references: list[dict], current: dict,
                            capacity: int, output_reserve: int) -> tuple[list[dict], dict]:
    """组装路由模型输入并执行容量预算。

    固定内容（系统说明+菜单+当前请求）先占预算；明确引用次之（已是当前请求的
    一部分，随固定内容计数）；历史片段按近似 token 预算由近及远整段选取。
    固定内容本身放不下时明确失败（ContextOverBudget），不静默裁剪关键内容。

    history 为按时间升序的候选片段列表，每片段是若干 history_message_view
    消息的列表（片段不可拆散）。返回 (messages, 选择说明 meta)。
    """
    fixed = [system_message(menu), current]
    fixed_tokens = count_tokens(fixed)
    budget = capacity - output_reserve - fixed_tokens
    if budget < 0:
        raise ContextOverBudget(
            f"固定内容（场景说明/菜单/当前请求）约 {fixed_tokens} token，已超出"
            f"模型容量 {capacity} 减输出预留 {output_reserve}；请缩短请求或减少菜单后重试"
            "（未静默丢弃当前对象或请求）")
    selected: list[list[dict]] = []
    used = 0
    truncated = False
    stop_index = len(history)
    for index in range(len(history) - 1, -1, -1):  # 最近片段优先
        fragment_tokens = count_tokens(history[index])
        if used + fragment_tokens <= budget:
            selected.insert(0, history[index])
            used += fragment_tokens
        else:
            truncated = True
            stop_index = index + 1
            break
    # 被预算裁掉的更早片段消息数（片段不拆散；停在第一个放不下的片段）
    omitted = sum(len(fragment) for fragment in history[:stop_index]) if truncated else 0
    messages = fixed[:1]
    for fragment in selected:
        messages.extend(fragment)
    messages.append(current)
    meta = {"fixed_tokens": fixed_tokens, "history_tokens": used,
            "truncated": truncated, "omitted_allowed": omitted}
    return messages, meta


def parse_route_response(content: str) -> dict:
    """解析模型路由响应：必须是单个 JSON 对象（select/clarify），其余明确失败。"""
    text = content.strip()
    if text.startswith("```"):
        # 容忍模型替身/供应商常见的代码块包裹：剥去围栏后仍须是单个 JSON 对象
        lines = [line for line in text.splitlines() if not line.strip().startswith("```")]
        text = "\n".join(lines).strip()
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise DomainError(f"模型路由响应不是可解析的 JSON 对象（未执行任何场景）: {exc}",
                          502) from exc
    if not isinstance(value, dict) or value.get("kind") not in {"select", "clarify"}:
        raise DomainError("模型路由响应缺少 kind=select/clarify（未执行任何场景）", 502)
    if value["kind"] == "clarify":
        question = value.get("question")
        if not isinstance(question, str) or not question.strip() or len(question) > 500:
            raise DomainError("模型补问内容无效（未执行任何场景）", 502)
        return {"kind": "clarify", "question": question.strip()}
    scene_id = value.get("scene_id")
    params = value.get("params", {})
    if not isinstance(scene_id, str) or not isinstance(params, dict):
        raise DomainError("模型选择的场景或参数形态非法（未执行任何场景）", 502)
    return {"kind": "select", "scene_id": scene_id, "params": params}


def validate_selection(menu: list[dict], selection: dict) -> tuple[str, dict]:
    """服务端重新校验模型选择：只允许菜单内场景与受控参数。

    未知场景、未声明参数、参数形态/大小非法一律明确失败（DomainError），
    不执行任何场景；候选类场景此后仍走既有公共人工确认。
    """
    entry = next((item for item in menu if item["scene_id"] == selection["scene_id"]), None)
    if entry is None:
        raise DomainError(
            f"模型选择了菜单外或未授权的场景: {selection['scene_id']}"
            "（已拒绝，未执行；未形成候选，业务数据未修改）", 422)
    params = selection["params"]
    extra = set(params) - set(entry["params"])
    if extra:
        raise DomainError(
            f"模型提供了场景未声明的参数: {', '.join(sorted(extra))}"
            "（已拒绝，未执行；未形成候选，业务数据未修改）", 422)
    for key, value in params.items():
        if not isinstance(value, (str, int, float, bool)) or value is None:
            raise DomainError(f"受控参数 {key} 的值形态非法（已拒绝）", 422)
        if isinstance(value, str) and len(value) > PARAM_VALUE_MAX:
            raise DomainError(f"受控参数 {key} 超过长度上限（已拒绝）", 422)
    if len(json.dumps(params, ensure_ascii=False)) > PARAMS_JSON_MAX:
        raise DomainError("受控参数整体超出大小上限（已拒绝）", 422)
    return entry["scene_id"], params
