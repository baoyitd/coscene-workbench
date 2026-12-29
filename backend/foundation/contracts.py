"""领域接入契约（内部草案 foundation/1.0-draft）与装配期清单检查。

领域包 = `manifest.json` + Python 后端入口 + React 页面组件 + 业务表/迁移。
公共核心在装配期检查清单的完整性与兼容性：契约版本、标识命名空间、重复标识、
页面/场景/工具/操作关系、效果与写入策略声明、入口文件存在且在包内、后端处理入口齐全。
检查失败即拒绝装配并指明具体项目和原因。领域代码按契约作为可信代码运行；
清单检查不是任意代码沙箱。
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import CONTRACT

CONTRACT_RE = re.compile(r"^foundation/1(\.\d+)*(-draft)?$")


class ContractError(ValueError):
    """清单或后端入口不符合接入契约。"""


class DomainError(Exception):
    """领域业务错误。status=409 表示目标过期/前提不成立（转 stale），其余为校验拒绝。

    CF-WO-012 W03：`detail` 是面向用户的准确说明（进入了哪些结果、可采取的下一步）；
    可选 `diagnostic` 携带供维护者定位的原始异常摘要（已脱敏），只进入审计/步骤
    留痕，不作为用户可见文案，也不回显凭据。

    CF-WO-012 R1（F02）：`detail_safe` 仅由宿主对自身生成的**固定安全文案**
    （授权停止定位、模型失败分类、受理校验等不回显业务对象内容的文本）置
    True——来源撤权的读取遮蔽据此保留这些非敏感定位；领域/外部错误文本可能
    引用来源内容，保持默认 False，派生撤权时随读取遮蔽。领域代码构造本异常
    时不使用该标志。

    CF-WO-012 R2（F04）：宿主拼装的文本并不因此视为固定安全——插值了模型
    提供的名称/输入或从其他异常拼入的详情时不得标 True；动态部分应移入
    `diagnostic`（脱敏，撤权一律遮蔽，正常读取与审计留痕可见），detail 只
    保留固定文本。仅证明为固定安全、或插值来自独立可信来源（如授权菜单内
    校验过的登记标识、宿主计数整数）的文本才能保留该标志。
    """

    def __init__(self, detail: str, status: int = 422, diagnostic: str | None = None,
                 detail_safe: bool = False):
        super().__init__(detail)
        self.detail, self.status = detail, status
        self.diagnostic = diagnostic
        self.detail_safe = detail_safe


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Page(Strict):
    id: str
    label: str = Field(min_length=1, max_length=80)
    route: str
    entry: str
    object_type: str | None = None          # 无选中对象的页面允许为空
    object_optional: bool = False           # 仅声明 object_type 的页面可允许不选对象
    default_scene: str | None = None        # 页面默认场景，必须是 public 且归属该页面
    draft_fields: list[str] = Field(default_factory=list)  # 允许随请求传递的草稿字段白名单
    chat_slot: str = "side"                 # 领域自主安排的 Chat 基础位置：side | bottom
    # CF-WO-011：本页工作助手（自然对话入口）可调用的已注册只读/计算步骤。
    # 只读/计算能力经此显式声明后模型才可用；正式写入与确认永远不下发模型。
    assistant_tools: list[str] = Field(default_factory=list)


class AmendField(Strict):
    """领域声明的可修订草稿字段；界限用于输入控制，不代替领域校验。"""

    field: str = Field(pattern=r"^[a-z][a-z0-9_]{0,29}$")
    kind: Literal["integer", "text"]
    label: str = Field(min_length=1, max_length=80)
    minimum: int | None = None
    maximum: int | None = None
    step: int | None = Field(default=None, gt=0)
    max_length: int | None = Field(default=None, ge=1, le=500)
    # 显式承诺此场景仅使用声明的本地只读工具，不调用模型/外部服务。
    execution: Literal["local_code"] = "local_code"


class Scene(Strict):
    id: str
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    pages: list[str] = Field(min_length=1)
    effect: Literal["read", "propose"]      # 只读/试算 或 产生待人确认候选
    implementation: Literal["code"]         # 本切片只开放代码场景；Agent/外部流程后续切片
    operation: str | None = None            # propose 场景必须关联已声明操作
    tools: list[str] = Field(default_factory=list)  # 场景可调用的已注册只读/计算步骤
    external: list[str] = Field(default_factory=list)  # CF-WO-005：场景声明可用的已注册外部服务
    public: bool = True
    # CF-WO-011：是否在页面"页面操作"按钮区列出（默认列出）。仅影响页面按钮
    # 展示，不影响 API 可运行性——内部/演示场景可保留 public 但不面向业务人员列出
    ui_listed: bool = True
    # CF-WO-006：是否进入"由工作请求选择场景"的模型可选菜单（默认进入；
    # 演示/内部场景可显式排除）；nl_params 为模型选择时可提供的受控参数白名单
    nl_selectable: bool = True
    nl_params: list[str] = Field(default_factory=list)
    # CF-WO-006 R2-02：本场景（直接或经其 Agent 角色）使用的模型资源名；
    # 声明后 Chat 受理按该模型容量预算选择历史。领域只引用资源名，不含凭据
    model: str | None = None
    amend: AmendField | None = None
    requires_object: bool | None = None    # 可选页须显式声明，其他页面缺省沿用既有行为


class Tool(Strict):
    id: str
    name: str = Field(min_length=1, max_length=80)
    effect: Literal["read", "compute"]      # 步骤级只读或试算，不含正式写入
    entry: str                              # 领域后端对象上的属性名
    # R2-01（CF-WO-009）：领域可选声明的模型可见最小说明——步骤用途与输入字段
    # （JSON Schema 的 object 子集：properties/required/additionalProperties）。
    # 为空保持原行为（底座只下发中性"领域步骤 <id>"说明与开放对象参数），
    # 既有工具、代码场景与确定性替身兼容；字段业务语义与校验仍由领域处理器负责。
    description: str | None = Field(default=None, max_length=300)
    input_schema: dict | None = None

    @field_validator("input_schema")
    @classmethod
    def _check_input_schema(cls, value):
        if value is None:
            return value
        if not isinstance(value, dict) or value.get("type") != "object" \
                or not isinstance(value.get("properties", {}), dict):
            raise ValueError("工具 input_schema 仅支持 object 形态"
                             "（type=object 且 properties 为对象）")
        required = value.get("required", [])
        if not isinstance(required, list) \
                or not all(isinstance(item, str) for item in required):
            raise ValueError("工具 input_schema 的 required 必须是字符串数组")
        return value


class ExternalService(Strict):
    """CF-WO-005：外部服务/适配器的装配期登记。

    服务地址不进清单——`binding` 只引用服务端可信实例配置
    （instances.json 的 external_services 或 CF_EXTERNAL_<绑定> 环境变量），
    模型与浏览器都不能提供或替换地址。请求/结果的业务映射由领域代码负责。
    """

    id: str
    binding: str = Field(min_length=1, max_length=40)  # 实例配置中的绑定键（地址引用）
    mode: Literal["sync", "async"]              # 同步 或 返回编号后可查询的异步任务
    effect: Literal["read", "compute", "formal_change"]  # 效果声明（=远端正式变更）
    timeout_ms: int = Field(default=8000, ge=100, le=60000)
    lookup_by_request: bool = False             # 远端是否支持按原请求身份查询（编号未保存时找回）


class Operation(Strict):
    id: str
    # remote_write（CF-WO-005）：目标效果是远端正式变更；确认后先持久化批准与
    # 发送意图，再经适配器发送一次；不允许页面直接保存（必须先人工确认）。
    effect: Literal["local_write", "remote_write"]
    page_policy: Literal["direct", "confirm"]
    model_visible: Literal[False]           # 正式写入操作不得下发给模型/场景
    service: str | None = None              # remote_write 必填：绑定的外部服务（formal_change）


class AgentRole(Strict):
    """标准 Agent 的一个角色（CF-WO-004）：说明、允许工具由领域声明；
    业务顺序由领域代码决定，角色只是模型配套的一层能力。"""

    id: str
    name: str = Field(min_length=1, max_length=80)
    instructions: str = Field(min_length=1, max_length=500)  # 角色说明（确定性替身的输入之一）
    tools: list[str] = Field(default_factory=list)  # 角色允许调用的已注册只读/计算步骤
    # CF-WO-006：角色使用的模型资源名（引用实例级可信配置，领域不含凭据）；
    # 为空则本角色使用本机确定性替身（不接模型协议，不回退清单级 model——
    # 清单级 model 只用于自然语言路由；场景预算另见 scenes[].model）
    model: str | None = None


class ModelBinding(Strict):
    """CF-WO-006：实例级可信模型资源配置（仅服务端；浏览器/模型/领域代码
    不提供或替换端点）。凭据只经 api_key_env 命名的环境变量引用，不写入配置
    文件、领域包、历史、日志或 Git。"""

    protocol: Literal["openai-chat"] = "openai-chat"  # OpenAI chat completions 协议
    base_url: str | None = None  # 可信端点基址（http(s)，可含路径前缀如 /model/v1）；CF_MODEL_<名称>_URL 环境变量可覆盖
    model: str = "cf-synthetic-nl"      # 模型标识（本机替身用合成标识）
    context_capacity: int = Field(default=4096, ge=512, le=200000)  # 近似 token 容量
    output_reserve: int = Field(default=800, ge=0, le=100000)       # 输出预留
    timeout_ms: int = Field(default=8000, ge=100, le=60000)
    api_key_env: str | None = None      # 凭据环境变量名（值不入库/不留痕）


class Manifest(Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    name: str = Field(min_length=1, max_length=80)
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    contract: str
    backend: str                            # "文件名.py:工厂函数"
    pages: list[Page] = Field(min_length=1)
    scenes: list[Scene] = Field(min_length=1)
    tools: list[Tool] = Field(default_factory=list)
    operations: list[Operation] = Field(min_length=1)
    resources: list[str] = Field(default_factory=list)  # 领域声明的只读业务数据入口
    theme: dict[str, str] = Field(default_factory=dict)
    # CF-WO-004：标准 Agent 角色与显式注册的确认后继续处理器（可选，缺省为空）
    agents: list[AgentRole] = Field(default_factory=list)
    continuations: list[str] = Field(default_factory=list)  # 已注册的继续处理器标识
    # CF-WO-005：外部服务登记与显式注册的外部结果处理器（可选，缺省为空）
    external_services: list[ExternalService] = Field(default_factory=list)
    external_handlers: list[str] = Field(default_factory=list)  # 已注册的外部结果处理器标识
    # CF-WO-006：领域引用的模型资源名（自然语言路由、工作助手与声明模型的角色
    # 使用；只引用实例级可信配置，领域不持有端点或凭据）
    model: str | None = None
    # CF-WO-011：领域给工作助手的专业说明（业务范围、字段含义、规则要点）；
    # 进入助手系统消息，帮助模型在领域范围内解释与判断。不含凭据与内部诊断。
    assistant_instructions: str | None = Field(default=None, max_length=1500)


class InstanceConfig(Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    package: str
    port: int | None = None
    # CF-WO-005：可信外部服务地址绑定（绑定键 → 服务基址，仅服务端配置；
    # 浏览器/模型不提供或替换地址）。可用 CF_EXTERNAL_<绑定键大写> 环境变量覆盖。
    external_services: dict[str, str] = Field(default_factory=dict)
    # CF-WO-006：可信模型资源（资源名 → 端点/容量/凭据引用，仅服务端配置；
    # 领域按资源名引用）。可用 CF_MODEL_<资源名大写>_URL 环境变量覆盖端点。
    models: dict[str, ModelBinding] = Field(default_factory=dict)


def _inside(root: Path, entry: str) -> Path:
    target = (root / entry).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise ContractError(f"入口不存在或越出领域包: {entry}")
    return target


def read_manifest(root: Path) -> Manifest:
    """读取并检查一个领域包的清单；任何问题抛 ContractError 并指明项目与原因。"""
    root = Path(root).resolve()
    try:
        manifest = Manifest.model_validate_json((root / "manifest.json").read_text())
    except OSError as exc:
        raise ContractError(f"领域清单不可用: {exc}") from exc
    except ValueError as exc:
        raise ContractError(f"领域清单字段不符合契约: {exc}") from exc
    if manifest.contract != CONTRACT:
        if not CONTRACT_RE.fullmatch(manifest.contract):
            raise ContractError(f"不支持的契约版本: {manifest.contract}")
        raise ContractError(
            f"清单契约版本 {manifest.contract} 与底座 {CONTRACT} 不兼容（本切片要求精确一致）")
    for name, values in (
        ("页面", [page.id for page in manifest.pages]),
        ("路由", [page.route for page in manifest.pages]),
        ("场景", [scene.id for scene in manifest.scenes]),
        ("步骤", [tool.id for tool in manifest.tools]),
        ("操作", [op.id for op in manifest.operations]),
        ("数据入口", manifest.resources),
        ("角色", [role.id for role in manifest.agents]),
        ("继续处理器", manifest.continuations),
        ("外部服务", [service.id for service in manifest.external_services]),
        ("外部结果处理器", manifest.external_handlers),
    ):
        if len(values) != len(set(values)):
            raise ContractError(f"{name}标识重复")
    pages = {page.id: page for page in manifest.pages}
    scenes = {scene.id: scene for scene in manifest.scenes}
    tools = {tool.id: tool for tool in manifest.tools}
    operations = {op.id: op for op in manifest.operations}
    external_services = {service.id: service for service in manifest.external_services}
    namespace = manifest.id + "."
    if any(not item.startswith(namespace)
           for item in [*pages, *scenes, *tools, *operations, *manifest.resources,
                        *[role.id for role in manifest.agents], *manifest.continuations,
                        *external_services, *manifest.external_handlers]):
        raise ContractError("页面、场景、步骤、操作、数据入口、角色、继续处理器、"
                            "外部服务及外部结果处理器必须使用领域命名空间")
    for role in manifest.agents:
        for tool_id in role.tools:
            if tool_id not in tools:
                raise ContractError(f"角色 {role.id} 引用未注册的步骤: {tool_id}")
    for page in manifest.pages:
        if not re.fullmatch(r"/[a-z0-9][a-z0-9/_-]*", page.route):
            raise ContractError(f"页面路由不合法: {page.route}")
        if page.chat_slot not in {"side", "bottom"}:
            raise ContractError(f"页面 Chat 位置不合法: {page.chat_slot}")
        if page.object_type is not None and not page.object_type.startswith(namespace):
            raise ContractError("对象类型必须使用领域命名空间")
        if page.object_optional and (page.object_type is None or len(page.object_type) == len(namespace)):
            raise ContractError(f"可选对象页面必须声明对象类型: {page.id}")
        _inside(root, page.entry)
        if page.default_scene is not None:
            scene = scenes.get(page.default_scene)
            if scene is None or not scene.public or page.id not in scene.pages:
                raise ContractError(f"页面默认场景不可用: {page.id}")
            if scene.effect == "propose" and page.object_type is None:
                raise ContractError(f"候选场景不能设为无对象页面的默认场景: {page.id}")
            if page.object_optional and scene.requires_object is not False:
                raise ContractError(f"可选对象页面的默认场景必须支持无对象: {page.id}")
        for tool_id in page.assistant_tools:
            tool = tools.get(tool_id)
            if tool is None:
                raise ContractError(f"页面 {page.id} 的工作助手引用未注册的步骤: {tool_id}")
            # 助手只能获得只读/计算能力；正式写入与确认不下发模型（契约硬约束）
            if tool.effect not in {"read", "compute"}:
                raise ContractError(
                    f"页面 {page.id} 的工作助手步骤必须是只读/计算: {tool_id}")
    for scene in manifest.scenes:
        if len(set(scene.pages)) != len(scene.pages) or any(page not in pages for page in scene.pages):
            raise ContractError(f"场景页面归属无效: {scene.id}")
        for page_id in scene.pages:
            page = pages[page_id]
            if scene.effect == "propose" and page.object_type is None:
                raise ContractError(f"候选场景 {scene.id} 不能绑定无对象页面 {page_id}")
            if page.object_optional and scene.requires_object is None:
                raise ContractError(f"可选对象页面的场景必须声明对象要求: {scene.id} -> {page_id}")
            if page.object_optional and scene.effect == "propose" and scene.requires_object is not True:
                raise ContractError(f"可选对象页面的候选场景必须要求对象: {scene.id}")
            if scene.requires_object is True and page.object_type is None:
                raise ContractError(f"要求对象的场景不能绑定无对象页面: {scene.id} -> {page_id}")
        if scene.effect == "propose" and scene.operation not in operations:
            raise ContractError(f"候选场景缺少已声明操作: {scene.id}")
        if scene.effect == "read" and scene.operation is not None:
            raise ContractError(f"只读场景不能声明写操作: {scene.id}")
        if scene.amend is not None:
            field = scene.amend
            operation = operations.get(scene.operation)
            if (scene.effect != "propose" or not scene.public or scene.external or scene.model
                    or operation is None or operation.effect != "local_write"):
                raise ContractError(f"仅本地候选场景可声明修订: {scene.id}")
            if any(field.field not in pages[page_id].draft_fields for page_id in scene.pages):
                raise ContractError(f"修订字段必须属于页面草稿白名单: {scene.id}")
            if field.kind == "integer":
                if (field.minimum is None or field.maximum is None or field.step is None
                        or field.minimum > field.maximum or field.max_length is not None):
                    raise ContractError(f"整数修订参数声明无效: {scene.id}")
            elif (field.max_length is None or field.minimum is not None
                  or field.maximum is not None or field.step is not None):
                raise ContractError(f"文本修订参数声明无效: {scene.id}")
        for tool_id in scene.tools:
            if tool_id not in tools:
                raise ContractError(f"场景引用未注册的步骤: {scene.id} -> {tool_id}")
        if len(set(scene.nl_params)) != len(scene.nl_params) \
                or any(not re.fullmatch(r"[a-z][a-z0-9_]{0,29}", name)
                       for name in scene.nl_params):
            raise ContractError(f"场景受控参数名不合法或重复: {scene.id}")
        for service_id in scene.external:
            service = external_services.get(service_id)
            if service is None:
                raise ContractError(f"场景引用未注册的外部服务: {scene.id} -> {service_id}")
            # read 场景只能做读取/计算；远端正式变更必须经候选 + 人工确认
            if scene.effect == "read" and service.effect == "formal_change":
                raise ContractError(f"只读场景不能声明远端正式变更服务: {scene.id} -> {service_id}")
    for operation in manifest.operations:
        if operation.model_visible:
            raise ContractError(f"正式写入操作不能声明为模型可见: {operation.id}")
        if operation.effect == "remote_write":
            if operation.service not in external_services:
                raise ContractError(f"远端写入操作缺少已声明的外部服务: {operation.id}")
            if external_services[operation.service].effect != "formal_change":
                raise ContractError(f"远端写入操作的服务效果必须是 formal_change: {operation.id}")
            if operation.page_policy != "confirm":
                raise ContractError(f"远端写入操作必须先经人工确认（page_policy=confirm）: {operation.id}")
        elif operation.service is not None:
            raise ContractError(f"本地写入操作不声明外部服务: {operation.id}")
    module_path, separator, callable_name = manifest.backend.partition(":")
    if not separator or not callable_name.isidentifier():
        raise ContractError("后端入口格式应为 文件.py:工厂函数")
    _inside(root, module_path)
    return manifest


class DomainBackend(Protocol):
    """领域后端必须提供的处理入口（可信代码，按契约运行）。

    - metadata: 领域业务表 MetaData（表名不得以 foundation_ 开头）
    - seed(db): 写入合成样例业务数据（幂等）
    - prepare(db, actor, snapshot) -> facts: 受理请求时核验对象/授权/草稿白名单并返回事实
    - run(scene_id, ctx) -> dict: 场景计算；ctx 为公共 SceneContext（无确认/写入入口）
    - apply(tx, actor, operation, target, payload) -> dict: 人工确认后在受控事务内正式保存
    - page_direct(db, actor, operation, payload) -> dict: 普通页面直接保存（与 apply 共用规则）
    - tools: {tool_id: async 只读/计算步骤}
    - resources: 已声明数据入口标识集合；data_scopes: {key: DataScope}

    可选入口（CF-WO-007 受限写辅助）：

    - write_scopes: {key: WriteScope}——领域经可信声明绑定**自己 metadata 内**的
      业务表、单行标识、版本列与允许写入字段，`insert_row`/`update_row`/`delete_row`
      在此范围内做参数化单行增删改。装配期检查表名属于领域业务表；只读
      `DataScope` 入口不因此获得写入能力。用户／对象授权、专业校验、对象版本
      与事务归属仍由领域代码负责，辅助不做业务判断。

    可选入口（草案兼容；不实现时公共层按默认允许处理）：

    - history_access(db, actor, ref) -> bool：历史内容访问规则。ref 为
      {"page_id": str, "object": {"type","id"} | None}（不含版本——历史访问不按
      对象版本判定，版本变化不丢失待处理事项）。公共层在页面找回、运行详情与
      动作详情等历史读取链路调用；返回 False 时该请求以 403 拒绝且不返回
      快照/事实/结果/候选内容。确认处理仍由 apply 与公共动作事务决定。
    - scene_access(db, actor, scene_id, ref) -> bool：CF-WO-006 R1-04 场景级
      授权（最小领域策略接口）。ref 同上。仅作用于"由工作请求选择场景"的模型
      菜单过滤与模型选择的服务端重校验：未获准场景不进入该用户的模型菜单，
      伪造选择不会执行。显式选场景与页面直接运行的既有规则不变（由 prepare
      与清单声明约束）。不实现时菜单保持登记/公开/页面维度的既有行为。
    """

    id: str
    metadata: Any
    scene_ids: set[str]
    operation_ids: set[str]
    tools: dict[str, Callable]
    resources: set[str]
    data_scopes: dict[str, Any]


def load_domain(root: Path) -> tuple[Manifest, Any]:
    """加载领域后端并核对代码与清单声明一致。"""
    root = Path(root).resolve()
    manifest = read_manifest(root)
    module_path, callable_name = manifest.backend.split(":", 1)
    module_name = f"cf_domain_{manifest.id}"
    module: ModuleType
    if module_name in sys.modules:
        module = sys.modules[module_name]
    else:
        spec = importlib.util.spec_from_file_location(module_name, _inside(root, module_path))
        if spec is None or spec.loader is None:
            raise ContractError("无法加载领域后端入口")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(module_name, None)
            raise
    factory = getattr(module, callable_name, None)
    if not callable(factory):
        raise ContractError(f"领域后端工厂不存在: {callable_name}")
    domain = factory()
    if domain.id != manifest.id:
        raise ContractError("领域后端身份与清单不一致")
    if set(domain.scene_ids) != {scene.id for scene in manifest.scenes}:
        raise ContractError("领域代码场景与清单声明不一致")
    if set(domain.operation_ids) != {op.id for op in manifest.operations}:
        raise ContractError("领域代码操作与清单声明不一致")
    declared_tools = {tool.id for tool in manifest.tools}
    if declared_tools != set(domain.tools):
        raise ContractError("领域代码步骤与清单声明不一致")
    for resource in manifest.resources:
        if resource not in domain.resources:
            raise ContractError(f"领域代码缺少数据入口: {resource}")
    if set(domain.data_scopes) != set(manifest.resources):
        raise ContractError("领域代码 data_scopes 与清单数据入口声明不一致")
    for name in ("seed", "prepare", "run", "apply", "page_direct", "router"):
        if not callable(getattr(domain, name, None)):
            raise ContractError(f"领域缺少处理入口: {name}")
    if not hasattr(domain, "metadata"):
        raise ContractError("领域缺少数据结构（metadata）")
    # 可选入口：存在时必须可调用（缺失时公共层按契约默认允许处理）
    if getattr(domain, "history_access", None) is not None \
            and not callable(domain.history_access):
        raise ContractError("领域 history_access 存在但不可调用")
    # CF-WO-004：确认后继续处理器——清单声明与领域代码注册必须一致
    handlers = getattr(domain, "continuation_handlers", None) or {}
    if set(handlers) != set(manifest.continuations):
        raise ContractError("领域代码 continuation_handlers 与清单继续处理器声明不一致")
    if any(not callable(handlers.get(name)) for name in manifest.continuations):
        raise ContractError("继续处理器存在但不可调用")
    # CF-WO-005：外部结果处理器——清单声明与领域代码注册必须一致
    ext_handlers = getattr(domain, "external_handlers", None) or {}
    if set(ext_handlers) != set(manifest.external_handlers):
        raise ContractError("领域代码 external_handlers 与清单外部结果处理器声明不一致")
    if any(not callable(ext_handlers.get(name)) for name in manifest.external_handlers):
        raise ContractError("外部结果处理器存在但不可调用")
    # CF-WO-007：受限写辅助声明（可选）——键即入口标识且属于命名空间；
    # 声明表必须属于该领域自己的业务表（阻止底座辅助接触公共表/他领域表）；
    # 单行标识列必须是数据库可证明唯一的列（R1-01：非唯一标识会把多行误写
    # 伪报为单行成功，装配期直接拒绝该声明）。
    validate_write_scopes(domain, manifest)
    return manifest, domain


def validate_write_scopes(domain, manifest: Manifest) -> None:
    """装配期检查领域 `write_scopes` 声明（CF-WO-007 + R1-01 单行标识唯一性）。"""
    from .data import WriteScope, unique_key_column
    write_scopes = getattr(domain, "write_scopes", None) or {}
    for scope_key, scope in write_scopes.items():
        if not isinstance(scope, WriteScope):
            raise ContractError(f"写入口声明不是 WriteScope: {scope_key}")
        if scope.key != scope_key or not scope.key.startswith(manifest.id + "."):
            raise ContractError(f"写入口标识与声明键或领域命名空间不一致: {scope_key}")
        if scope.table not in domain.metadata.tables:
            raise ContractError(
                f"写入口声明的表不属于该领域业务表: {scope.key} -> {scope.table}")
        if not unique_key_column(domain.metadata.tables[scope.table], scope.key_column):
            raise ContractError(
                f"写入口的单行标识必须是数据库可证明唯一的列"
                f"（单列主键或单列唯一约束/索引）: {scope.key} -> {scope.key_column}")


class ResolvedService:
    """装配期解析后的外部服务：声明 + 可信地址（只对服务端可见）。"""

    def __init__(self, service: ExternalService, base_url: str):
        self.id = service.id
        self.binding = service.binding
        self.mode = service.mode
        self.effect = service.effect
        self.timeout = service.timeout_ms / 1000
        self.lookup_by_request = service.lookup_by_request
        self.base_url = base_url


def resolve_services(manifest: Manifest, instance: InstanceConfig) -> dict[str, ResolvedService]:
    """把清单登记的外部服务解析为可信地址。

    地址只来自服务端可信实例配置（instances.json `external_services` 绑定键
    或 `CF_EXTERNAL_<绑定键大写>` 环境变量，后者便于隔离测试指向临时替身）；
    清单、模型与浏览器都不能提供或替换地址。绑定缺失或地址形态非法时
    装配失败（ContractError），实例不启动。
    """
    import os

    resolved: dict[str, ResolvedService] = {}
    for service in manifest.external_services:
        env_key = "CF_EXTERNAL_" + re.sub(r"[^A-Z0-9]", "_", service.binding.upper())
        url = os.environ.get(env_key) or instance.external_services.get(service.binding)
        if not url:
            raise ContractError(
                f"外部服务 {service.id} 的绑定 {service.binding} 缺少服务端可信地址"
                f"（instances.json 或环境变量 {env_key}）")
        if not re.match(r"^https?://[^/:\s]+(:\d+)?$", url):
            raise ContractError(f"外部服务 {service.id} 的可信地址形态非法（仅支持 http(s) 基址）")
        resolved[service.id] = ResolvedService(service, url)
    return resolved


def read_instances(config_file: Path, search_roots: list[Path] | None = None) -> list[tuple[InstanceConfig, Path]]:
    """读取服务端实例配置并逐包做装配期检查。

    实例身份与领域包由服务端配置确定，浏览器不能指定。包路径可以相对配置文件
    目录或其上级目录（例如 `config/instances.json` 引用 `backend/domains/<pkg>`）。
    """
    path = Path(config_file).resolve()
    try:
        data = json.loads(path.read_text())
        items = [InstanceConfig.model_validate(item) for item in data["instances"]]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ContractError(f"实例配置无效: {exc}") from exc
    if not items or len({item.id for item in items}) != len(items):
        raise ContractError("实例必须非空且标识唯一")
    roots = [path.parent, path.parent.parent, *(search_roots or [])]
    result = []
    for item in items:
        candidates = [(root / item.package).resolve() for root in roots]
        root = next((c for c in candidates if c.is_dir()), None)
        if root is None:
            raise ContractError(f"领域包不存在: {item.package}")
        if not any(root.is_relative_to(r.resolve()) for r in roots):
            raise ContractError(f"领域包越出允许目录: {item.package}")
        read_manifest(root)
        result.append((item, root))
    return result
