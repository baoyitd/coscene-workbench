"""CF-WO-006 W03：模型预算计数与路由解析/校验的单元检查（确定性、可复算）。

计数口径：cl100k_base 编码 + 每消息固定开销 +4、回复引导 +3、工具定义按 JSON
文本计数 +12。这里用代表性中文与工具消息**核验该口径的确定性上界关系**
（中文按字计数显著高于英文按词），并说明误差性质：对非 OpenAI 模型/替身是
近似值而非供应商精确值——预算配置应留余量，裁剪结果必须可见（见契约文档）。
"""

from __future__ import annotations

import json

import pytest
import tiktoken

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from foundation.contracts import DomainError  # noqa: E402
from foundation.models import (TOKENS_PER_MESSAGE, TOKENS_REPLY_PRIMING,
                               ContextOverBudget, count_tokens)  # noqa: E402
from foundation.routing import (assemble_route_messages, parse_route_response,
                                system_message, validate_selection)  # noqa: E402


def test_count_tokens_matches_encoding_formula():
    messages = [{"role": "system", "content": "你是分诊器"},
                {"role": "user", "content": "帮我看看当前资料还缺哪些信息"}]
    encoding = tiktoken.get_encoding("cl100k_base")
    expected = (2 * TOKENS_PER_MESSAGE
                + len(encoding.encode("system")) + len(encoding.encode("你是分诊器"))
                + len(encoding.encode("user"))
                + len(encoding.encode("帮我看看当前资料还缺哪些信息"))
                + TOKENS_REPLY_PRIMING)
    assert count_tokens(messages) == expected


def test_count_tokens_representative_chinese_and_tool_messages():
    """代表性核验：中文内容逐字计数（不是按字符数/消息条数冒充 token），
    工具调用与工具回包参与计数；同内容计数确定。"""
    chinese = "资料备注需要复核" * 10          # 80 个汉字
    english = "document note needs review " * 10
    encoding = tiktoken.get_encoding("cl100k_base")
    # 中文 token 数与汉字数同量级（cl100k_base 下约 0.75 token/字），
    # 明显大于等长英文——说明计数确实按编码而非字符数/条数
    assert len(encoding.encode(chinese)) >= 60
    assert len(encoding.encode(chinese)) > len(encoding.encode(english))
    tool_messages = [
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "call_1", "type": "function",
                         "function": {"name": "review_lab__read_document",
                                      "arguments": "{\"id\": \"001\"}"}}]},
        {"role": "tool", "tool_call_id": "call_1", "name": "review_lab__read_document",
         "content": json.dumps({"id": "001", "title": "合成资料 A"}, ensure_ascii=False)},
    ]
    with_tools = count_tokens(tool_messages)
    without_calls = count_tokens([{"role": "assistant", "content": ""},
                                  {"role": "user", "content": ""}])
    assert with_tools > without_calls
    # 工具定义计数：同一 tools 列表计数确定，且随定义内容增长
    tools_small = [{"type": "function", "function": {"name": "a", "parameters": {}}}]
    tools_big = [{"type": "function",
                  "function": {"name": "a", "description": "读取资料" * 20,
                               "parameters": {}}}]
    assert count_tokens([], tools_small) < count_tokens([], tools_big)
    assert count_tokens(tool_messages, tools_big) == count_tokens(tool_messages) \
        + count_tokens([], tools_big) - TOKENS_REPLY_PRIMING


def test_parse_route_response_accepts_select_and_clarify():
    assert parse_route_response('{"kind": "select", "scene_id": "a.b", "params": {}}') \
        == {"kind": "select", "scene_id": "a.b", "params": {}}
    clarified = parse_route_response('{"kind": "clarify", "question": "要处理哪份资料？"}')
    assert clarified["kind"] == "clarify" and clarified["question"]
    fenced = parse_route_response('```json\n{"kind": "select", "scene_id": "a.b"}\n```')
    assert fenced["params"] == {}


def test_parse_route_response_rejects_garbage():
    for bad in ("好的", "[]", '{"kind": "execute"}', '{"kind": "select"}',
                '{"kind": "clarify", "question": ""}', '{"kind": "select", "scene_id": 1}'):
        with pytest.raises(DomainError):
            parse_route_response(bad)


def _menu() -> list[dict]:
    return [{"scene_id": "review_lab.nl_explain", "name": "解释", "description": "",
             "effect": "read_only_or_trial", "params": ["focus"]},
            {"scene_id": "review_lab.nl_trial_note", "name": "试算", "description": "",
             "effect": "read_only_or_trial", "params": []}]


def test_validate_selection_allows_only_menu_and_declared_params():
    scene_id, params = validate_selection(
        _menu(), {"kind": "select", "scene_id": "review_lab.nl_explain",
                  "params": {"focus": "缺失信息"}})
    assert scene_id == "review_lab.nl_explain" and params == {"focus": "缺失信息"}
    with pytest.raises(DomainError):  # 菜单外场景
        validate_selection(_menu(), {"kind": "select", "scene_id": "review_lab.save_note",
                                     "params": {}})
    with pytest.raises(DomainError):  # 未声明参数
        validate_selection(_menu(), {"kind": "select", "scene_id": "review_lab.nl_trial_note",
                                     "params": {"note": "注入"}})
    with pytest.raises(DomainError):  # 参数形态非法
        validate_selection(_menu(), {"kind": "select", "scene_id": "review_lab.nl_explain",
                                     "params": {"focus": {"nested": 1}}})
    with pytest.raises(DomainError):  # 参数超长
        validate_selection(_menu(), {"kind": "select", "scene_id": "review_lab.nl_explain",
                                     "params": {"focus": "长" * 200}})


def test_assemble_route_messages_budget_and_over_budget():
    menu = _menu()
    current = {"role": "user", "content": "当前请求"}
    history = [[{"role": "user", "content": "较早片段" * 50}],
               [{"role": "user", "content": "最近片段"},
                {"role": "assistant", "content": "最近回答"}]]
    fixed_tokens = count_tokens([system_message(menu), current])
    # 预算只够最近片段 → 截断较早片段，标记可见
    capacity = fixed_tokens + 800 + count_tokens(history[1]) + 5
    messages, meta = assemble_route_messages(
        menu=menu, history=history, references=[], current=current,
        capacity=capacity, output_reserve=800)
    assert meta["truncated"] is True and meta["omitted_allowed"] == 1
    assert messages[0]["role"] == "system" and messages[-1] is current
    assert any(m["content"] == "最近片段" for m in messages)
    assert not any("较早片段" in m["content"] for m in messages)
    # 固定内容本身超预算 → 明确失败，不静默丢弃
    with pytest.raises(ContextOverBudget):
        assemble_route_messages(menu=menu, history=history, references=[],
                                current=current, capacity=512, output_reserve=800)
