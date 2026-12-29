"""CF-WO-006 W01：公共模型协议适配检查（ChatOpenAI → 本机协议替身）。

- 实际 HTTP 只指向本轮自建的 127.0.0.1 模型替身；验证消息、工具定义、工具
  回包与必要错误在真实协议形态下往返（替身侧捕获为证）。
- 端点与凭据只来自服务端可信配置/指定环境变量：即使环境存在 OPENAI_API_KEY /
  OPENAI_BASE_URL，请求也只发往可信端点，不读取那些变量。
- 失败分类：5xx/超时/断连 → ModelUnavailable；4xx/非法响应 → ModelProtocolError；
  均未隐式重试（替身捕获计数可证）。
"""

from __future__ import annotations

import os

import pytest

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from foundation.contracts import DomainError, InstanceConfig, ModelBinding  # noqa: E402
from foundation.models import (ModelProtocolError, ModelUnavailable,  # noqa: E402
                               api_base_url, chat_completion, get_model_resource,
                               resolve_models, require_route_shape)  # noqa: E402
from conftest import captured_model_requests  # noqa: E402


def _resource(base: str, **overrides):
    config = InstanceConfig(id="review-lab", package="backend/domains/review_lab",
                            models={"default": ModelBinding(
                                base_url=base,
                                model=overrides.pop("model", "cf-synthetic-nl"),
                                context_capacity=4096, output_reserve=800,
                                timeout_ms=overrides.pop("timeout_ms", 3000),
                                **overrides)})
    return resolve_models(config)["default"]


async def test_chat_completion_roundtrip_and_capture(model_standin):
    model = model_standin
    await model["client"].post("/test/script", json=[
        {"content": "{\"kind\": \"clarify\", \"question\": \"要处理哪份资料？\"}"}])
    resource = _resource(model["base"])
    messages = [{"role": "system", "content": "你是分诊器。允许菜单：[]"},
                {"role": "user", "content": "帮我处理当前资料"}]
    response = await chat_completion(resource, messages)
    assert response["finish_reason"] == "stop"
    assert "要处理哪份资料" in response["content"]
    # 替身侧捕获：实际协议形态（model/messages/role/content 原样到达）
    captured = await captured_model_requests(model)
    assert len(captured) == 1
    payload = captured[0]["payload"]
    assert payload["model"] == "cf-synthetic-nl"
    assert payload["messages"] == messages
    assert "tools" not in payload


async def test_tool_definitions_and_tool_calls_roundtrip(model_standin):
    model = model_standin
    await model["client"].post("/test/script", json=[
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "001"}}]},
        {"content": "资料 001 已读取"}])
    resource = _resource(model["base"])
    tools = [{"type": "function",
              "function": {"name": "review_lab__read_document",
                           "description": "领域步骤",
                           "parameters": {"type": "object", "additionalProperties": True}}}]
    first = await chat_completion(resource, [{"role": "user", "content": "读取资料"}],
                                  tools=tools)
    assert first["finish_reason"] == "tool_calls"
    assert first["tool_calls"][0]["function"]["name"] == "review_lab__read_document"
    # 工具回包以 tool 角色回传后得到最终回答
    followup = [{"role": "user", "content": "读取资料"},
                {"role": "assistant", "content": "", "tool_calls": first["tool_calls"]},
                {"role": "tool",
                 "tool_call_id": first["tool_calls"][0]["id"],
                 "name": "review_lab__read_document",
                 "content": "{\"id\": \"001\", \"title\": \"合成资料 A\"}"}]
    second = await chat_completion(resource, followup, tools=tools)
    assert "合成资料 A" in second["content"] or "资料 001" in second["content"]
    captured = await captured_model_requests(model)
    assert len(captured) == 2
    # 第二次请求包含工具定义与工具回包（协议形态可捕获）
    assert captured[0]["payload"]["tools"][0]["function"]["name"] \
        == "review_lab__read_document"
    roles = [m["role"] for m in captured[1]["payload"]["messages"]]
    assert "tool" in roles


async def test_model_error_classification(model_standin):
    model = model_standin
    resource = _resource(model["base"], timeout_ms=1500)
    # 5xx → 不可用
    await model["client"].post("/test/script", json=[{"http_error": 500}])
    with pytest.raises(ModelUnavailable):
        await chat_completion(resource, [{"role": "user", "content": "x"}])
    # 超时 → 不可用（替身延迟 5s，客户端 1.5s）
    await model["client"].post("/test/script", json=[{"timeout_ms": 5000}])
    with pytest.raises(ModelUnavailable):
        await chat_completion(resource, [{"role": "user", "content": "x"}])
    # 4xx → 协议失败
    await model["client"].post("/test/script", json=[{"http_error": 400}])
    with pytest.raises(ModelProtocolError):
        await chat_completion(resource, [{"role": "user", "content": "x"}])
    # 非法响应体 → 协议失败
    await model["client"].post("/test/script", json=[{"invalid": True}])
    with pytest.raises(ModelProtocolError):
        await chat_completion(resource, [{"role": "user", "content": "x"}])
    # 每次失败恰好一次请求（无隐式重试）
    assert len(await captured_model_requests(model)) == 4


async def test_endpoint_and_credentials_only_from_trusted_config(model_standin):
    """环境存在 OPENAI_API_KEY/OPENAI_BASE_URL 时也不读取：请求仍只发往可信端点；
    api_key_env 指定时凭据只出现在 Authorization 头（不落盘/不留痕）。"""
    model = model_standin
    os.environ["OPENAI_API_KEY"] = "sk-bogus-should-not-be-used-12345"
    os.environ["OPENAI_BASE_URL"] = "https://api.openai.com/v1"
    os.environ["CF_MODEL_DEFAULT_KEY"] = "synthetic-key-for-standin"
    try:
        await model["client"].post("/test/script", json=[{"content": "ok"}])
        resource = _resource(model["base"], api_key_env="CF_MODEL_DEFAULT_KEY")
        assert resource.api_key == "synthetic-key-for-standin"
        response = await chat_completion(resource, [{"role": "user", "content": "hi"}])
        assert response["content"] == "ok"
        captured = await captured_model_requests(model)
        assert len(captured) == 1  # 只到达替身，没有流向外部地址
    finally:
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("OPENAI_BASE_URL", None)
        os.environ.pop("CF_MODEL_DEFAULT_KEY", None)
    # 非敏感视图不含凭据值
    view = resource.public_view()
    assert "synthetic-key-for-standin" not in str(view)


async def test_unconfigured_and_invalid_model_resources():
    # 未配置端点 → 集合中不存在 → 使用时明确失败
    config = InstanceConfig(id="review-lab", package="backend/domains/review_lab",
                            models={"default": ModelBinding(base_url=None)})
    resources = resolve_models(config)
    assert resources == {}
    with pytest.raises(ModelUnavailable):
        get_model_resource(resources, "default", purpose="测试用途")
    with pytest.raises(ModelUnavailable):
        get_model_resource(resources, None, purpose="测试用途")
    # 地址形态非法 → 拒绝装配
    bad = InstanceConfig(id="review-lab", package="backend/domains/review_lab",
                         models={"default": ModelBinding(base_url="ftp://x")})
    with pytest.raises(Exception):
        resolve_models(bad)


async def test_route_shape_requires_text(model_standin):
    with pytest.raises(ModelProtocolError):
        require_route_shape({"content": "", "tool_calls": [
            {"function": {"name": "x", "arguments": "{}"}}]})
    with pytest.raises(ModelProtocolError):
        require_route_shape({"content": "  ", "tool_calls": []})


# ---------------------------------------------------------------- CF-WO-009 W01/W02

_TOOLS = [{"type": "function",
           "function": {"name": "review_lab__read_document",
                        "description": "领域步骤",
                        "parameters": {"type": "object", "additionalProperties": True}}}]


def test_base_url_validation_accepts_path_prefix(monkeypatch):
    """CF-WO-009 W01：基址允许 http(s) 主机 + 可选路径前缀（含 `/v1` 结尾）；
    拒绝缺主机、用户信息、查询、片段、空白与非 http(s) 方案。"""
    monkeypatch.delenv("CF_MODEL_DEFAULT_URL", raising=False)

    def config(base: str) -> InstanceConfig:
        return InstanceConfig(id="review-lab",
                              package="backend/domains/review_lab",
                              models={"default": ModelBinding(base_url=base)})

    for base in ["http://127.0.0.1:15211",
                 "http://127.0.0.1:15211/",
                 "https://gateway.example/model/v1",
                 "https://gateway.example/a/b/v1",
                 "https://gateway.example:8443/model/v1/",
                 "http://127.0.0.1:8080/model"]:
        resolved = resolve_models(config(base))
        assert resolved["default"].base_url == base, base
    for base in ["ftp://x", "notaurl", "http://", "https:///model/v1",
                 "https://user:pass@gateway.example/v1",
                 "https://gateway.example/v1?key=1",
                 "https://gateway.example/v1#frag",
                 "http://gate way/v1"]:
        with pytest.raises(DomainError) as excinfo:
            resolve_models(config(base))
        # R1-02：报错说明原因但不回显原始地址
        assert base not in str(excinfo.value)
        assert "模型资源 default 配置无效" in str(excinfo.value)


def test_api_base_url_keeps_path_prefix(monkeypatch):
    """CF-WO-009 W01：基址已含 `/v1`（可无或有路径前缀）时不重复附加；未含时
    统一补一个 `/v1`——无路径基址的既有兼容行为不变。"""
    monkeypatch.delenv("CF_MODEL_DEFAULT_URL", raising=False)
    cases = {
        "https://gateway.example/model/v1": "https://gateway.example/model/v1",
        "https://gateway.example/model/v1/": "https://gateway.example/model/v1",
        "https://gateway.example/model": "https://gateway.example/model/v1",
        "http://127.0.0.1:15211": "http://127.0.0.1:15211/v1",
        "http://127.0.0.1:15211/": "http://127.0.0.1:15211/v1",
    }
    for base, expected in cases.items():
        assert api_base_url(_resource(base)) == expected, base


async def test_path_prefix_base_reaches_receiver(prefixed_model_receiver,
                                                 monkeypatch):
    """CF-WO-009 W01：含路径前缀且以 `/v1` 结尾的基址——实际 HTTP 访问路径必须是
    `/model/v1/chat/completions`（不丢路径、不重复 `/v1`）；模型消息、输出上限
    与工具回包经含前缀接收端 + 替身捕获核对。"""
    monkeypatch.delenv("CF_MODEL_DEFAULT_URL", raising=False)
    receiver = prefixed_model_receiver
    client = receiver["client"]
    # 经前缀路径预置替身响应脚本（证明 /model 前缀下的控制面也可用）
    response = await client.post("/model/test/script", json=[
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "001"}}]},
        {"content": "资料 001 已读取"}])
    assert response.status_code == 200, response.text
    resource = _resource(receiver["base"] + "/model/v1")
    messages = [{"role": "user", "content": "读取资料"}]
    first = await chat_completion(resource, messages, tools=_TOOLS)
    assert first["finish_reason"] == "tool_calls"
    assert first["tool_calls"][0]["function"]["name"] == "review_lab__read_document"
    followup = messages + [
        {"role": "assistant", "content": "", "tool_calls": first["tool_calls"]},
        {"role": "tool", "tool_call_id": first["tool_calls"][0]["id"],
         "name": "review_lab__read_document",
         "content": "{\"id\": \"001\", \"title\": \"合成资料 A\"}"}]
    second = await chat_completion(resource, followup, tools=_TOOLS)
    assert "合成资料 A" in second["content"] or "资料 001" in second["content"]
    # 实际 HTTP 访问路径：保留前缀、恰好一个 /v1，无丢失、无重复
    # （控制面 /model/test/* 同样经前缀转发，只核对 chat completions 路径）
    chat_paths = [p for p in receiver["paths"] if p.endswith("/chat/completions")]
    assert chat_paths == ["/model/v1/chat/completions",
                          "/model/v1/chat/completions"]
    # 替身侧捕获：消息与工具定义按协议形态到达，输出上限即输出预留
    # （适配层按当前 openai 线协议以 max_completion_tokens 发送）
    captured = (await client.get("/model/test/requests")).json()["requests"]
    assert len(captured) == 2
    assert captured[0]["payload"]["model"] == "cf-synthetic-nl"
    assert captured[0]["payload"]["messages"] == messages
    assert captured[0]["payload"]["max_completion_tokens"] == 800
    assert captured[1]["payload"]["max_completion_tokens"] == 800
    assert captured[0]["payload"]["tools"][0]["function"]["name"] \
        == "review_lab__read_document"
    assert "tool" in [m["role"] for m in captured[1]["payload"]["messages"]]


async def test_path_prefix_base_env_override(prefixed_model_receiver,
                                             monkeypatch):
    """CF-WO-009 W01：`CF_MODEL_<名称>_URL` 环境覆盖同样接受含前缀基址。"""
    monkeypatch.setenv("CF_MODEL_DEFAULT_URL",
                       prefixed_model_receiver["base"] + "/model/v1")
    resolved = resolve_models(InstanceConfig(
        id="review-lab", package="backend/domains/review_lab",
        models={"default": ModelBinding(base_url=None)}))
    assert resolved["default"].base_url \
        == prefixed_model_receiver["base"] + "/model/v1"
    client = prefixed_model_receiver["client"]
    await client.post("/model/test/script", json=[{"content": "ok"}])
    response = await chat_completion(
        resolved["default"], [{"role": "user", "content": "hi"}])
    assert response["content"] == "ok"
    chat_paths = [p for p in prefixed_model_receiver["paths"]
                  if p.endswith("/chat/completions")]
    assert chat_paths == ["/model/v1/chat/completions"]


def test_invalid_base_url_error_does_not_echo_secrets(monkeypatch):
    """R1-02：无效地址（用户信息/查询/片段）的报错只说明原因，不回显原始地址
    或其中可能夹带的虚构凭据；配置与环境覆盖两条路径一致。"""
    monkeypatch.delenv("CF_MODEL_DEFAULT_URL", raising=False)
    fictional = "sk-fictional-7f2c-9d4e"
    bad_urls = [
        f"https://user:{fictional}@gateway.example/model/v1",      # 用户信息
        f"https://gateway.example/model/v1?api_key={fictional}",   # 查询
        f"https://gateway.example/model/v1#{fictional}",           # 片段
        f"https://user:{fictional}@gateway.example/v1?k={fictional}",  # 组合
    ]
    for base in bad_urls:
        config = InstanceConfig(id="review-lab",
                                package="backend/domains/review_lab",
                                models={"default": ModelBinding(base_url=base)})
        with pytest.raises(DomainError) as excinfo:
            resolve_models(config)
        text = str(excinfo.value)
        assert fictional not in text, text
        assert base not in text, text
        assert "模型资源 default 配置无效" in text
        assert any(key in text for key in ("用户信息", "查询或片段")), text
    # 环境变量覆盖路径同样不回显
    monkeypatch.setenv("CF_MODEL_DEFAULT_URL",
                       f"https://user:{fictional}@gateway.example/v1")
    with pytest.raises(DomainError) as excinfo:
        resolve_models(InstanceConfig(id="review-lab",
                                      package="backend/domains/review_lab",
                                      models={"default": ModelBinding()}))
    assert fictional not in str(excinfo.value)
    assert "模型资源 default 配置无效" in str(excinfo.value)


async def test_declared_openai_chat_pins_chat_completions(prefixed_model_receiver,
                                                          monkeypatch):
    """R1-01：声明 openai-chat 时，无工具路由与带工具 Agent 都实际使用
    Chat Completions——即使模型标识会触发 SDK 的 Responses 启发式
    （gpt-6* 系 + tools）。含前缀基址下实际 HTTP 路径均为
    `/model/v1/chat/completions`，工具调用与回包按受控 chat completions
    协议形态往返（模型标识仅用于复现 SDK 行为，不是产品默认或指定模型）。"""
    monkeypatch.delenv("CF_MODEL_DEFAULT_URL", raising=False)
    receiver = prefixed_model_receiver
    client = receiver["client"]
    await client.post("/model/test/script", json=[
        {"tool_calls": [{"name": "review_lab__read_document",
                         "arguments": {"id": "001"}}]},
        {"content": "资料 001 已读取"}])
    resource = _resource(receiver["base"] + "/model/v1", model="gpt-6.1-sol")
    # 带工具 Agent：一轮工具调用 + 工具回包后的最终回答
    tools = _TOOLS
    first = await chat_completion(resource, [{"role": "user", "content": "读取资料"}],
                                  tools=tools)
    assert first["finish_reason"] == "tool_calls"
    followup = [{"role": "user", "content": "读取资料"},
                {"role": "assistant", "content": "", "tool_calls": first["tool_calls"]},
                {"role": "tool", "tool_call_id": first["tool_calls"][0]["id"],
                 "name": "review_lab__read_document",
                 "content": "{\"id\": \"001\", \"title\": \"合成资料 A\"}"}]
    second = await chat_completion(resource, followup, tools=tools)
    assert "合成资料 A" in second["content"] or "资料 001" in second["content"]
    # 无工具路由： clar­ify/select 文本回合
    await client.post("/model/test/script", json=[
        {"content": "{\"kind\": \"clarify\", \"question\": \"要处理哪份资料？\"}"}])
    routed = await chat_completion(resource, [
        {"role": "system", "content": "你是分诊器。允许菜单：[]"},
        {"role": "user", "content": "帮我处理当前资料"}])
    assert "要处理哪份资料" in routed["content"]
    # 实际 HTTP 路径：全部为 chat completions（未被 SDK 切到 /responses）
    chat_paths = [p for p in receiver["paths"] if p.endswith("/chat/completions")]
    assert len(chat_paths) == 3
    assert set(chat_paths) == {"/model/v1/chat/completions"}
    captured = (await client.get("/model/test/requests")).json()["requests"]
    assert len(captured) == 3
    # 带工具回合以 chat completions 协议形态携带工具定义与工具回包
    agent_payload = captured[0]["payload"]
    assert agent_payload["model"] == "gpt-6.1-sol"
    assert agent_payload["tools"][0]["function"]["name"] == "review_lab__read_document"
    assert "tool" in [m["role"] for m in captured[1]["payload"]["messages"]]
    # 载荷不含 Responses API 专属形态（store 等），证明未走 Responses
    for item in captured:
        assert "store" not in item["payload"]
