# 领域接入指南（`foundation/1.0-draft` 草案）

本指南说明一个新领域包如何接入底座。契约版本 `foundation/1.0-draft` 为草案，
接口可能在后续版本迭代；不要把本格式当成已冻结的稳定 SDK。

## 1. 领域包结构

```
backend/domains/<your_pkg>/
├── manifest.json          # 清单（见下）
├── backend.py             # 领域后端入口：make_domain() 返回领域对象
├── migrations/            # 领域业务表的 Alembic 迁移（env.py + versions/）
└── web/                   # React 页面组件（清单 entry 指向的包内 .jsx）
```

在 `config/instances.json` 登记实例：`{"id": "your-lab", "package": "backend/domains/your_pkg", "port": 15203}`；
数据库绑定由环境变量 `CF_DB_URL_YOUR_LAB` 提供。实例身份由服务端配置决定，浏览器不能指定。

## 2. 清单字段（装配期强制检查）

| 字段 | 规则 |
|---|---|
| `contract` | 必须精确等于底座当前版本 `foundation/1.0-draft`，否则拒绝装配 |
| `id` / `name` / `version` | 包命名空间（小写字母数字 `_-`）、人类可读名称（1–80 字符）与 `数字.数字.数字`；页面/场景/步骤/操作/数据入口都必须以 `包id.` 开头 |
| `backend` | `"backend.py:make_domain"`；入口文件必须在包内 |
| `pages[]` | `id/label/route/entry/object_type?/default_scene?/draft_fields[]/chat_slot?/assistant_tools[]/object_optional?`；路由与 id 不重复；`object_type=null` 表示无对象页面；`draft_fields` 是允许随请求传递的草稿白名单；`chat_slot? ∈ side|bottom`（默认 `side`）；`object_optional?`（默认 `false`）允许声明了 `object_type` 的页面不选对象运行（列表/看板页行级 AI，见 §12）；CF-WO-011：`assistant_tools[]` 声明本页工作助手可调用的只读/计算步骤（必须已注册，仅 read/compute） |
| `scenes[]` | `name`（人类可读）/`pages[]`（归属页面，非空）/`implementation=code`/`effect=read|propose`/`requires_object?`；`propose` 必须关联已声明 `operation` 且不能绑定无对象页面；`tools[]` 只能引用已注册步骤；`public` 决定是否在 Chat 中可选；`requires_object?`（`bool|None`，默认 `None`）声明场景是否要求对象——绑定到 `object_optional` 页面的场景必须显式声明（整表场景 `false`、候选场景 `true`，见 §12）；CF-WO-011：`ui_listed`（默认 true）控制是否在页面"页面操作"按钮区列出（仅展示控制，不影响 API 可运行性） |
| `tools[]` | `name`（人类可读）/`entry`（领域后端对象上的属性名）/`effect=read|compute`；步骤级只读/试算，不能声明正式写入；可选声明模型可见的 `description` 与 `input_schema`（object 子集：`properties`/`required`，S09 R2），标准 Agent 按声明下发工具定义 |
| `operations[]` | `effect=local_write|remote_write`/`page_policy=direct|confirm`；`model_visible` 必须为 `false`；CF-WO-005：`effect=remote_write` 表示目标是远端正式变更，必须绑定 `formal_change` 外部服务且 `page_policy=confirm` |
| `resources[]` | 只读数据入口（对应后端 `data_scopes` 键），底座按声明提供查询/筛选/分页；`DataScope.where` 可声明行级约束使数据查询与领域访问规则一致 |
| `external_services[]`（CF-WO-005，可选） | `id/binding/mode(sync|async)/effect(read|compute|formal_change)/timeout_ms/lookup_by_request?`；**绑定键解引地址于服务端实例配置**（`instances.json` 或 `CF_EXTERNAL_<绑定键>`），本清单不出现地址 |
| `external_handlers[]`（CF-WO-005，可选） | 异步外部结果处理器的已注册标识（命名空间前缀；实现必须提供） |
| `model`（可选） | 清单级模型资源名（自然语言路由与工作助手使用）；场景预算和 Agent 角色各自声明资源，只引用实例级可信配置 |
| `assistant_instructions`（CF-WO-011，可选） | 领域给工作助手的专业说明（≤1500 字符；业务范围、字段含义、规则要点；不含凭据与内部诊断） |
| `theme`（可选） | 领域主题覆盖 `{accent, surface}`（色值）；不声明时用公共外壳默认主题。外壳内置三套预设（石墨蓝/苔绿/靛青，默认石墨蓝），用户可在「界面配色」切换；领域声明 `theme.accent` 时**默认选中领域主题**（以领域色为准逐域覆盖），用户仍可经「界面配色」选择器手动切回预设 |

重复标识、缺失声明、不兼容声明、入口越出包目录、写操作声明模型可见等，都会在
**装配期**以具体原因拒绝（见 `backend/tests/test_contract.py`）。

CF-WO-016：本地、公开、无模型/外部依赖的候选场景可选声明 `amend`：
`{"field":"discount","kind":"integer","label":"折扣","minimum":1,"maximum":50,"step":1}`，
或 `kind: "text"` 配 `max_length`。字段必须属于所有归属页面的 `draft_fields`；
范围/步长约束修订输入，不代替领域校验。未声明不提供修订入口；远端动作、
模型/Agent 和确认后继续场景不支持修订。领域代码仍按首次形成的 `prepare`/`run`
执行，修订时 `ctx.is_amendment` 只供领域如实标明输入来源。运行事务期间只用
声明的本地只读/计算步骤，不调用外部服务或模型，不产生写入。
**披露义务（CF-WO-016 补充 02）**：候选＝修订输入经与首次**完全相同的领域形成路径**
产出的结果；冻结 `request` 即该形成载荷（等值仅在形成路径为恒等映射时成立）。形成
路径含任何非恒等变换（前缀、回退、阈值调整等）时，必须在**预览、候选卡与修订链**
如实披露修订值（原始输入）、形成结果（实际候选）与领域给出的原因；不得为凑逐字
相等绕过或削弱首次形成规则。页面可选提供 `Page.candidateAmendInput(run, action,
field)` 还原编辑初值，但只供交互使用，不得更改冻结动作（例如资料备注场景只剥除
形成路径添加的一层前缀）。

## 3. 领域后端对象

`make_domain()` 返回的对象必须提供（公共层按这些入口调用，领域代码是可信代码）：

- `id`、`metadata`（业务表 MetaData，表名不得以 `foundation_` 开头）
- `scene_ids`、`operation_ids`、`resources`：装配期强制属性——`scene_ids`/`operation_ids`
  分别等于清单 `scenes[]`/`operations[]` 声明的全部标识，`resources` 覆盖清单
  `resources[]` 声明的每个数据入口（`data_scopes` 键与之一一对应）；任一与清单声明
  不一致都在装配期以具体原因拒绝
- `seed(db)`：幂等写入合成样例数据
- 领域业务表的附加展示字段可由领域自行新增可空列及域迁移；旧行允许为空，
  页面应处理缺省值。迁移对已有库与新建库均需验证，不修改底座契约或替换既有事实。
- `prepare(db, actor, snapshot) -> facts`：受理请求时核验对象存在、对象/页面类型匹配、
  版本可读、草稿字段白名单与基本合法性；失败抛 `DomainError`（`409` 表示版本过期）
- `run(scene_id, ctx) -> dict`：场景计算。`ctx` 是公共 `SceneContext`：
  `ctx.facts`（受理时固定的事实）、`ctx.draft`（未保存草稿，已标注）、`ctx.history`
  （受理时历史截点）、`ctx.call_tool(tool_id, payload)`（调用已注册只读/计算步骤，
  任一步失败即抛错，场景中止）、`ctx.propose(...)` / `ctx.value(...)`。
  **它不包含确认、动作改写或任何正式写入口。**
- `apply(tx, actor, operation, target, payload) -> dict`：人工确认后在公共受控事务
  内执行授权、专业校验、对象版本条件更新与正式写入；`tx` 禁止自行提交/回滚，
  违规整体回滚并拒绝
- `page_direct(db, actor, operation, payload) -> dict`：普通页面直接保存，
  与 `apply` 共用同一套规则；`page_policy=confirm` 的操作在此应明确拒绝
- `router(sessions, active_user)`：领域自己的业务读取 API（页面数据加载入口）
- `tools`：{tool_id: async 步骤}，签名 `(db, actor, payload) -> dict`
- `data_scopes`：{key: DataScope(key, table, columns, searchable, order_by)}——**只读**入口；
  声明 `WriteScope` 不会让它获得写入能力

可选入口（草案兼容，不实现时公共层默认允许）：

- `write_scopes`（CF-WO-007）：{key: WriteScope}——受限单表增删改的可信声明。
  绑定**自己 metadata 内**的一张业务表、单行标识列、可选版本列与允许写作字段
  （`insertable`/`updatable`/`deletable`）；装配期拒绝键不带领域命名空间或声明表
  不属于本领域的声明。调用 `insert_row`/`update_row`/`delete_row` 时传入**调用方
  事务**（普通直存的 `db` 或确认事务的 `ControlledTx`），数据值全部参数化，
  命中不为 1 明确 409；事务提交/回滚归属调用方。用户/对象授权、专业规则、
  对象版本与"直存还是确认"仍由领域代码负责——普通保存与 AI 确认应共用同一
  领域校验函数。最小示例见下节。

- `history_access(db, actor, ref) -> bool`：历史内容访问规则。ref 为
  `{"page_id", "object": {"type","id"}|None}`（不含版本）。页面找回、运行详情、
  动作详情与会话读取（含后续 Chat 历史选择）在返回历史内容前调用；
  返回 `False` 时公共层以 403 拒绝或按来源遮蔽，不返回内容。
  领域在此表达自己的历史访问策略（可与当前对象读权限不同）；新运行与正式写入
  的授权仍在 `prepare`/`apply` 中执行。公共数据查询的行级约束经
  `DataScope.where` 声明（如 `visibility = 'normal'`），应与历史/业务读取使用
  同一领域规则。

CF-WO-005 外部配套（声明了外部服务/远端写入时提供；场景经
`ctx.call_external(service_id, payload, call_key=, on_complete=)` 使用已声明
的服务；远端正式变更只经候选 + 人工确认，不提供直接提交入口）：

- `external_handlers`: {handler_id: async (db, actor, context) -> dict}——异步任务
  结果的业务核验与映射；返回与场景相同形态的 `{"kind": "value"}` 或
  `{"kind": "proposal", "operation", "payload", "target", "display"}`（候选仍须经
  人工确认；候选目标必须回指受理时固定的对象与版本）。
- `plan_remote_write(tx, actor, operation, target, payload) -> dict`：人确认时对
  授权与目标前提的重新核验（只读本地、不发起网络），返回
  `{"service": <已登记服务>, "body": <远端请求业务映射>}`。
- `remote_write_precondition(db, actor, context)`：原子认领发送前的本地前提
  重检（含授权/版本/可见性）；不满足时明确抛出——不发送，进待核对。
- `interpret_remote_write(actor, context) -> {"display", "receipt"}`：核验远端
  回执的业务语义（对象/版本/内容关联回指批准目标）后提供展示与回执；
  无法核验时抛 `ExternalUncertain`（待核对），明确拒绝效果时抛
  `ExternalRejected`（明确失败）。
- 领域回执映射如需写同库台账，应使用 `context["tx"]` 受控事务；自行另开连接、独立提交或网络副作用不承诺原子性。

## 4. 前端页面组件

每个页面组件 `default export` 一个 React 函数组件，接收：

- `api`（`get/post`）、`setPageSnapshot({object, draft} | null)`：页面把当前
  对象/草稿上报给公共桥接；发送时公共层复制并固化快照
- `runs`、`decide(action, decision)`、`changeToken`：本页相关运行、确认操作与变化信号
- `runScene(sceneId, prompt?)`（CF-WO-002）：**页面直接运行公共入口**——以当前
  已上报快照发起本页已注册场景，不经 Chat、不产生会话消息；快照由公共层在
  发起时复制固化，领域页面不自行拼装请求
- `pageScenes`（CF-WO-002）：当前页面可用的公开场景（来自装配目录）
- `pageRuns`、`PageActivity`（CF-WO-002）：本页面/对象的服务端权威运行与待确认
  事项，以及渲染它们的公共面板组件；领域页面只放置面板，不各自实现状态展示

页面自主决定布局、数据加载方式（领域 API 或底座数据辅助）与本地草稿管理；
正式数据永远从领域服务回读，不把候选当成已保存。

### E2 共享页面骨架与操作分区

宿主额外注入 `PageTemplates`（`List`、`Board`、`Detail`），接收 `title`、
`description`、可选 `context` 与 `children`。骨架为轻量语义 markup 与宿主
主题令牌，不增加清单字段；已有页面不使用时行为不变。列表可使用
`e2-table-wrap` / `e2-table` 样式与原生 `table`，自备数据、空态及行操作；
领域仍负责读写、对象选择和授权，模板不定义业务规则。

`PageOps` 的 `directOps` 为可选数组 `{id, label, onClick, hint?}`，呈现于
直显的「页面直接操作」分区；`id` 同时作为按钮 `data-testid`。不传或空数组
不渲染该分区。选中对象、定位及查看整表等上下文操作留在页面原处；直接写入
仍由领域和服务端 `page_policy` 决定。示例：

```jsx
function ListPage({ PageTemplates, PageOps, pageScenes, runScene, save }) {
  const List = PageTemplates.List;
  return <List title="资料列表" description="选择需要处理的资料" context="当前查看整表">
    <PageOps scenes={pageScenes} runScene={runScene}
      directOps={[{ id: "direct-save", label: "保存", onClick: save }]} />
    <div className="e2-table-wrap"><table className="e2-table">{/* 领域列与行 */}</table></div>
  </List>;
}
```

可选地，领域页面组件可声明 `candidateReadTypes`（对象类型数组）和
`candidateRead(api, target)`（返回该对象当前正式视图，至少含 `id` 和可比较
字段与 `version`（或 `revision`）。宿主仅在未遮蔽的待确认候选中使用该读取器
比对当前字段；未提供、读取失败、版本不匹配、字段不完整或不相等时不显示等值提示。读取器必须遵守领域现行
授权，不修改候选或替代服务端确认校验；受理时事实与当前回读不是同一时点。

## 5. 页面直接运行与找回（CF-WO-002）

领域页面可以在不打开、不选择、不绑定 Chat 会话的情况下直接发起场景：

- 页面按钮调用 `runScene(sceneId)`；服务端入口 `POST /api/runs` 与 Chat 共用
  注册校验、领域受理核验、快照固定与 `(owner, request_id)` 防重（跨入口同标识
  冲突返回 409）；场景没有任何确认/正式写入能力。
- 只读结果经 `PageActivity` 面板在页面展示；候选明确标记未保存，确认/不采用
  走同一公共动作与领域受控事务，确认后页面回读领域事实。
- 找回是服务端权威：外壳按当前页面/对象轮询 `GET /api/pages/{page_id}/runs`，
  刷新、重新登录、进程重启后同一页面/对象仍可找回在途、待确认、中断与最近
  完成运行；切换对象立即清空并只显示当前对象的运行，迟到结果不会显示成
  当前对象的结果。
- 无对象页面（`object_type: null`）可运行只读场景；携带对象或草稿会被 422 拒绝。
- 候选场景（`effect=propose`）带草稿运行时，`page` 快照必须带 `draft_base_version`
  （草稿的真实基础版本，等于该对象当前 `version`；缺失或落后于 `object.version`
  的旧草稿会被 422 拒绝，见[契约](contract.md)「页面直接运行与找回」）。示例：
  `{"page_id": "your_pkg.detail", "object": {"type": "your_pkg.item", "id": "001",
  "version": "3"}, "draft": {"rating": 9}, "draft_base_version": "3"}`。

新增页面/场景的最短路径（本单接入练习的实际步骤，证据见
[接入练习记录](onboarding-exercise-s02.md)）：

1. `manifest.json` 增加 `pages[]`/`scenes[]`/`tools[]` 条目（命名空间、归属、
   `effect`、`operation` 规则见第 2 节；无对象页面不能绑定 `propose` 场景）。
2. `backend.py` 实现步骤函数、`run` 分支与 `prepare` 分支，并登记进
   `scene_ids`/`tools`——清单与代码不一致会在装配期以具体原因拒绝。
3. `web/` 增加页面组件（用 `runScene`/`PageActivity` 接入直接运行与找回）。
4. `tools/build-frontend.sh` 重建 bundle；后端测试调用 `POST /api/runs` 与
   `GET /api/pages/{page_id}/runs` 验证受理、状态与隔离。

## 6. 装配与启动

```bash
tools/bootstrap.sh                 # 隔离 PostgreSQL + 锁定 Python/Node 依赖（锁定失败即中止）
backend/.venv/bin/python tools/db.py --instance your-lab create
backend/.venv/bin/python tools/db.py --instance your-lab migrate
tools/build-frontend.sh            # 按清单构建实例 bundle

# 启动前先导出实例环境变量（server 只认当前 shell 已导出的变量，不读 config/dev.env）
export CF_DB_URL_YOUR_LAB="postgresql+psycopg://cf_product:cf_product_local@127.0.0.1:55441/cf_product_your_lab"
export CF_FRONTEND_DIR_YOUR_LAB="frontend/dist/your-lab"
export CF_SYNTHETIC_USERS="alice:合成口令一,bob:合成口令二"
(cd backend && .venv/bin/python -m foundation.server --instance your-lab --port 15203)
```

环境变量名命名规则：实例名**大写**并把 `-` 换为 `_`（`your-lab` → `YOUR_LAB`）。三处要点：

- `CF_DB_URL_<实例>`：实例逻辑库地址；未导出时 server 直接退出（它只读已导出的
  环境变量，**不读** `config/dev.env`——`dev.env` 只被 `tools/accounts.py` 加载）。
- `CF_FRONTEND_DIR_<实例>`：该实例前端构建目录（`build-frontend.sh` 生成）；缺失时
  该实例 API 正常但浏览器根路径 404（无前端 bundle，无报错无指引）。
- `CF_SYNTHETIC_USERS`：逗号分隔的 `用户名:口令` 列表；server 启动时按它自动创建
  合成账号（幂等，仅首次建号）。也可改用 `tools/accounts.py` 手工建号
  （`--instance your-lab sync-dev` 或 `create <用户名> <口令>`，同样要求
  `CF_DB_URL_<实例>` 已可用），见 [安装与维护](install-maintenance.md) 第 3/4 节。

实例启动时会先执行公共 + 领域迁移并登记绑定；库已绑定其他实例或包版本不一致时拒绝启动。

## 7. 参考实现

`backend/domains/review_lab`（四页：列表/详情/分析/概览；备注与评分两套规则；
概览为 CF-WO-002 新增的无对象页面，含页面直接运行示例）与
`backend/domains/pricing_lab`（报价看板无对象页面 + 报价编辑；折扣 confirm 策略、
复核标记 direct 策略；CF-WO-007 另含折扣上限规则的受限写辅助最小接入，见 §10）。
两个包仅通过清单与上述入口接入，公共核心没有任何
`review_lab`/`pricing_lab` 字样（`test_core_has_no_domain_branches`）。

## 8. 标准 Agent 角色与确认后继续（CF-WO-004）

以 review_lab 为可复现例子（本产品内实际可运行；模型为本地确定性替身）：

1. **角色（manifest.agents）**：`review_lab.reviewer`（允许读取资料/合规检查/读取
   报告）、`review_lab.scorer`（允许计算建议分）；角色的工具必须同时是已注册
   只读/计算步骤，角色标识用领域命名空间。
2. **场景使用**：`run` 中 `await ctx.run_agent("review_lab.reviewer", {"goal_input":
   {...}, "tool_calls": [{"tool": 工具标识, "args": {...}}]})`——计划由领域代码决定，
   已声明工具经真实 LangChain Agent＋LangGraph 真实执行，返回值进入候选；
   `review_lab.suggest_score_agents` 展示代码顺序调用两个角色。
3. **确认后继续（manifest.continuations + continuation_handlers）**：`ctx.propose(
   ..., continuation={"handler": "review_lab.after_note_save", "input": {...}})`——
   公共层与候选同事务冻结处理器标识/领域包版本/输入；确认成功原子提交"可继续"
   并调度处理器（读回执与原运行上下文，只读/计算）；处理器缺失/版本不一致保留
   记录，进程重启恢复"已确认尚未开始"，已开始的中断不盲目重跑。
4. 契约细节（替身行为、上限、状态机、迁移 p0003）见[公共接入契约](contract.md)。

## 9. 模型资源与"由工作请求选择场景"（CF-WO-006）

以 review_lab 为可复现例子（示例配置把资源 `default` 指向本机协议替身，响应
不是真实模型理解证据；接入已审核的服务端模型资源见
[安装与维护](install-maintenance.md) 第 3.1 节）：

1. **引用模型资源**：清单级 `model: "default"` 供自然语言路由使用；Agent 角色
   可用 `agents[].model` 声明自己的模型资源（为空保持本机确定性替身路径）。
   领域只引用资源名——端点、容量、超时与凭据引用都在实例级可信配置
   （`instances.json` 的 `models` 段），领域包不含端点或凭据。
2. **进入路由菜单**：场景默认 `nl_selectable: true`（当前页面、公开场景进入
   模型可选菜单）；演示/内部场景可显式 `nl_selectable: false`。场景可声明
   `nl_params` 受控参数白名单，模型选择时只能提供这些参数（服务端重新校验）；
   场景代码经 `ctx.nl_params` 读取。
3. **三个合成场景示例**（清单与代码可查）：`review_lab.nl_explain`（查询/解释
   当前对象，Agent 经公共模型接口真实调用只读工具）、`review_lab.nl_trial_note`
   （未保存草稿试算，无写入）、`review_lab.nl_propose_note`（形成正式修改候选，
   仍须人工确认）。路由/工作助手的模型未配置或不可用时，不能经该入口选择这些
   场景。`nl_explain` 依赖角色模型，该模型缺失或不可用时直接发起也会明确失败；
   `nl_trial_note` 与 `nl_propose_note` 是代码场景，显式或页面直接发起不因路由
   模型缺失必然失败，仍须满足输入与领域规则（试算需要备注草稿；候选须人工确认）。
   资源名要与清单引用一致——只新增未被引用的资源不会切换调用对象，接入方式见
   [安装与维护](install-maintenance.md) 第 3.1 节。
4. **场景级授权（可选）**：实现 `scene_access(db, actor, scene_id, ref)` 按用户/
   对象限制场景进入模型菜单（不实现时默认允许；仅作用于"由工作请求选择场景"
   的菜单与其重校验，显式/页面入口仍由 prepare 与清单约束）。review_lab 的合成
   示例：bob 不使用 `review_lab.nl_explain`。
5. **工具输入说明（S09 R2）**：`tools[]` 可声明 `description` 与 `input_schema`
   （仅 object 形态：`properties`/`required`/`additionalProperties`），标准 Agent
   会把用途与必填字段一并下发给模型；未声明的工具保持中性说明与开放对象参数。
   字段业务语义与合法性仍由领域处理器校验，模型不能自定可信身份或调用未授权
   步骤。
6. 菜单过滤、补问、显式引用、近似 token 预算与裁剪提示、执行期授权复核
   （R1-01）、逐次预算闸（R1-02）与工具失败执行前停止（R1-03）的产品行为见
   [公共接入契约](contract.md) CF-WO-006/CF-WO-009 章节。模型资源可以指向
   服务端配置的网关（CF-WO-009 起支持含 `/v1` 路径前缀的基址，并显式固定
   Chat Completions）；本指南的示例与包内默认仍使用本机替身，其他供应商
   兼容与真实业务场景需按各自环境另行验证。

## 10. 受限单表增删改辅助（CF-WO-007）

以 pricing_lab 的折扣上限规则为最小可复现例子（`backend/domains/pricing_lab/backend.py`）：

1. **业务表与迁移**：`DiscountRule`（id/owner_id/channel/ceiling/revision，渠道唯一）
   与领域迁移 `g0002`（追加式 `create_all`；既有库升级保留全部数据，见
   [公共接入契约](contract.md) 版本与升级）。
2. **可信声明**：`RULE_SCOPE = WriteScope(key="pricing_lab.discount_rules", table=…,
   columns=[…], key_column="id", version_column="revision", updatable=["ceiling"],
   deletable=True)`，并以 `write_scopes = {RULE_SCOPE.key: RULE_SCOPE}` 暴露装配期检查。
   `key_column` 必须是全表可证明唯一的列（单列主键、单列唯一约束或**无条件**
   单列唯一索引；条件唯一索引不算全表唯一证明）——本例为主键 `id`；把普通
   字段（如 `owner_id`）或仅条件唯一的字段声明为标识会在装配期被拒绝。即使
   绕过装配，执行期也会按实际影响行数拒绝——辅助自身不回滚调用方事务，
   错误必须传播到事务边界由外层回滚（直存外层 `begin`／公共确认事务宿主），
   调用方捕获后继续提交则会留下部分写入；正常错误传播下多行误写不留业务
   效果（R1-01/R2-01）。
3. **共享领域规则函数**：`save_ceiling(db, actor, id, version, ceiling)` 依次执行
   字段校验（1–50 整数）→ `update_row(..., expect_version=…,
   row_where="owner_id = :rule_owner", row_where_params=…)`（行权限+版本前提在
   同一条 UPDATE 内）。普通直存（`page_direct` 的 `adjust_ceiling`）与 AI 确认
   （`apply` 的 `save_ceiling`，`page_policy=confirm`）共用这一个函数——两条
   入口的校验完全一致。
4. **其他操作**:新增 `create_rule`（归属由服务端身份确定，渠道唯一冲突 409）与
   `delete_rule`（业务前提：渠道仍有草稿报价时拒绝并且事务内无部分写入）。
5. **页面与场景**:无对象列表页 `pricing_lab.rules`（普通直存）与对象页
   `pricing_lab.rule`（候选场景 `pricing_lab.suggest_ceiling`；确认前零写入，
   确认后回读新版本）。
6. **不这样做的地方**:任意表/列/SQL、批量操作、多表编排、字段含义推导或
   `"update_row` 自己判断业务规则`"——这些仍写领域代码。

辅助返回与错误语义:成功返回回读行（dict）；字段/操作越出声明 `ValueError`；
影响 0 行（缺失对象/版本过期/行权限）`DomainError`(HTTP 409，确认流 stale)；
影响多于 1 行（单行前提被破坏）`DomainError`(500)——普通直存映射 HTTP 500，
确认入口映射为动作校验失败（响应 HTTP 409，动作 `validation_failed`）；辅助
不回滚调用方事务，异常传播到事务边界或由调用方显式回滚（正常传播路径无
部分写入，R1-01/R2-01）；数据库完整性冲突 `DomainError` 409；领域规则
拒绝 `DomainError`（如 422）。普通页面操作是否仍需人工确认按领域
`page_policy` 声明，不因用不用辅助改变。

## 11. 工作助手：自然多轮对话（CF-WO-011）

工作助手（`foundation.assist`）是 Chat 的默认工作方式：业务人员直接围绕当前
页面/对象自然提问、追问、试算或要求形成修改，不必先选择场景。领域团队需要
声明的内容：

1. **模型资源**：清单级 `model`（同第 9 节；助手入口要求领域声明模型资源）。
   未声明时助手入口不可用，显式选场景与普通页面不受影响。
2. **助手可用工具**：`pages[].assistant_tools` 列出本页助手可调用的只读/计算
   步骤；配合 `tools[].description`/`input_schema` 让模型理解用途与必填字段。
   正式写入与确认永远不下发模型；未声明工具的页面助手只基于页面事实/草稿/
   历史回答。**领域步骤必须对实际涉及的对象、当前用户与字段执行领域授权**
   （与业务读取/历史访问同一规则）——模型可以给出任意参数（如另一个对象
   id），被拒绝时步骤明确失败，内容绝不回传模型（CF-WO-011 R1）。读取/计算
   步骤还须在返回 dict 的保留键 `_sources` 中逐一报告本次**实际读取的对象**
   （聚合工具列出全部来源）；宿主记录后不向模型透传，用于来源撤权后的派生
   遮蔽与模型发送阻断（CF-WO-011 R2）。
3. **专业说明**：`assistant_instructions` 用业务语言说明领域对象、字段含义与
   规则要点（示例见两个合成领域清单），帮助模型在领域内解释与判断。
   CF-WO-012 起还建议：已保存的业务状态字段（如报价 `status`）由领域在
   对象事实/工具输出中附业务语言的状态说明（示例：pricing_lab 的
   `status_label`/汇总 `status_note`），并在 `assistant_instructions` 中
   解释其与页面未保存草稿的区别，避免模型把已保存状态说成草稿（或反之）。
   注意：这些文案会进入模型输入，措辞应避免与领域意图分析的触发词撞词
   （规则式替身会把它误读为用户意图；见 pricing_lab backend 内注释）。
4. **候选能力**：需要正式修改时，模型只能在授权菜单（与路由同一过滤）内选择
   一项候选场景（宿主伪工具 `select_scene`）；服务端重新校验后执行，候选仍走
   公共人工确认。领域应提供效果为 read 的解释/试算场景与 effect=propose 的
   候选场景（两个合成领域的 `nl_*` 场景为可复现例子）。**候选场景的
   `nl_params` 是修改意图的受控通道**（如折扣值、备注文本）：领域必须校验
   受控参数、页面草稿与对话文本（`ctx.prompt`、`ctx.assist_reply`）的一致性；
   冲突或信息不足时用 `ctx.clarify` 明确说明并请用户选择（无候选、无写入），
   模型选择场景时的自由说明不会并入候选消息（CF-WO-011 R1）。R2 起还须遵守：
   用户当前请求中明确表达的目标优先于模型参数与页面草稿（冲突必澄清）；多值
   歧义（"15% 或 30%"）澄清且零写入；有明确目标的多值表述（"从 10% 调到
   15%"）不误判为歧义；澄清后用户再次明确目标时以用户选择为准（CF-WO-011
   R2，两个合成领域的 `nl_propose_*` 场景为可复现实现）。R3 起：目标位置出现
   互斥选项（"调到 15% 还是 20%"、"改成「甲」还是「乙」"）同样必须澄清——
   即使某选项与草稿或模型参数一致（CF-WO-011 R3）。候选绑定的实际来源
   （引用/历史/工具读取对象）在确认前由服务端复核，撤权时遮蔽候选内容并
   阻止写入（CF-WO-011 R3）。CF-WO-012 起：`select_scene` 一经记录，本轮
   图即结束——**不会再有第二次模型请求**，模型的解释文字只会来自与选择
   同一条消息（`ctx.assist_reply` 即该前导说明，可为空）；领域一致性校验
   不得假设 assist_reply 非空。同轮不一致的多个选择由宿主明确失败（任何
   选择都不执行），领域无需自行处理多选择。
5. **模型故障体验**：模型未配置/不可用时助手请求明确失败并如实告知，普通页面
   与不依赖模型的场景保持可用；不要在领域代码里把模型失败包装成成功。
   CF-WO-012 起底座统一分类模型/传输失败（超时、连接失败、5xx、协议失败），
   用户可见文案说明失败类别、结果（未形成候选、业务数据未修改）与下一步，
   不回显内部异常原文；原始摘要（脱敏）经 `DomainError.diagnostic` 随审计
   与步骤留痕。领域抛出 `DomainError` 时同样建议：`detail` 写业务人员能
   理解的准确说明，定位信息放 `diagnostic`。

多轮历史、跨页来源、容量预算、草稿语义与读取遮蔽与路由同一套规则；产品行为
细节见 [公共接入契约](contract.md) "工作助手"章节。本机开发环境使用模型协议
替身（确定性规则，不是自然语言理解）；真实模型接入与验证按
[安装与维护](install-maintenance.md) 第 3.1 节与各自环境另行处理。

## 12. 列表/看板页行级 AI（可选对象绑定，CF-WO-018）

列表/看板页常需「整表浏览 + 选中某行就地 AI」。给页面声明 `object_type` 后加
`object_optional: true`，并给每个绑定场景显式声明 `requires_object`，即可在同一页面
既整表运行、又对选中行试算/形成候选——不用另造对象页或跳转。

- **页面声明示例**：`{"id": "pricing_lab.board_mixed", "object_type":
  "pricing_lab.quote", "object_optional": true, "default_scene":
  "pricing_lab.board_summary", "draft_fields": ["discount"], ...}`。
- **场景声明义务**：整表只读场景标 `"requires_object": false`（如
  `board_summary`、`overview_digest`）；行级候选场景标 `"requires_object": true`
  （如 `suggest_discount`、`suggest_note`）。可选页的默认场景必须
  `requires_object: false`、候选场景必须 `true`，两者都不得留空（装配期拒绝，见
  [契约](contract.md) 清单的 CF-WO-018 条目）。
- **受理与找回语义**：无对象＝整表（仅 `requires_object: false` 场景、不接收草稿）；
  带对象＝与必选页同一路径（类型匹配、草稿白名单、旧草稿规则）。找回无参＝整表
  运行、带参＝对象运行（两分支互斥）。
- **领域义务不变**：对象级工具授权、来源撤权与派生遮蔽、旧草稿拒绝在混合页逐条
  保持——助手工具须对实际对象执行领域授权（§11 第 2 点）；聚合工具须在 `_sources`
  逐源报告（撤权后候选遮蔽、整表不泄漏）；候选草稿仍须按对象保存基准。
- **015 退路保留**：既有的「行内操作 → 定位对象页」跳转路径保留可用（可选对象
  绑定是加法，不替代跳转）。

两个合成领域的混合页面（`review_lab.list_mixed`、`pricing_lab.board_mixed`、
`pricing_lab.rules_mixed`）为可复现例子（整表 `overview_digest`/`board_summary`/
`rules_overview` 与行级 `read_document`/`suggest_note`/`check_quote`/
`suggest_discount`/`suggest_ceiling` 的声明见各自 `manifest.json`）。
