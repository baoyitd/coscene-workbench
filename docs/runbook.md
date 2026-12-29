# 运行与复测说明（本机合成环境）

本仓库的自动化与证据脚本只使用合成数据、确定性场景替身与本机隔离 PostgreSQL；
自测过程不连接真实模型/业务系统，不使用真实数据，不做生产部署或对外发布。
这描述的是**验证条件**，不是产品能力上限：模型资源可按
[安装与维护](install-maintenance.md) 第 3.1 节指向服务端配置的网关（有限真实
验证的范围与未验证项见 [../README.md](../README.md)）。

> CF-WO-008 起，面向技术人员的**最小交付包安装、账号维护、升级与备份恢复**见
> [安装与维护](install-maintenance.md)；依赖与许可见[依赖与许可清单](dependencies-licenses.md)。
> 本文件仍描述开发工作区的快速开始与验证。

## 环境

| 组件 | 版本 | 说明 |
|---|---|---|
| PostgreSQL | 16 (postgres:16-alpine) | 本机 Docker 容器 `cf-product-db`，端口 55441，账号 `cf_product` / `cf_product_local`（仅本机合成，非生产凭据） |
| Python | 3.13 | uv 管理的 `.venv`（`backend/uv.lock`） |
| Node.js | 22 | npm 安装前端（`frontend/package-lock.json`） |
| 浏览器 | Playwright | 真实浏览器检查（playwright-cli） |
| LangChain / LangGraph | langchain 1.6.0 / langchain-core 1.9.4 / langgraph 1.3.3（MIT） | CF-WO-004 标准 Agent 配套；模型接口注入本机确定性替身 `SyntheticChatModel`（不联网、不用真实凭据）。遥测关闭：`LANGCHAIN_TRACING_V2=false`（模块加载时强制，不上传数据）；锁文件见 `backend/uv.lock` |
| 外部服务合成替身 | 本仓库 `backend/standin/`（无第三方新增依赖；HTTP 客户端 `httpx==0.29.0` 为既有锁定直接依赖） | CF-WO-005：独立进程的远端替身（内存合成存储，与实例数据库彼此独立），默认端口 15210；`dev-up.sh` 自动启动并登记进账本 |
| 模型协议适配 | `langchain-openai==1.8.10`（MIT；随附 `openai` Apache-2.0、`tiktoken` MIT） | CF-WO-006：公共模型资源的 OpenAI chat completions 协议适配（ChatOpenAI）；仅指向服务端可信端点，本版本为 127.0.0.1 模型替身；`max_retries=0`、遥测关闭、不读取 `OPENAI_*` 环境变量 |
| 模型协议替身 | 本仓库 `backend/modelstandin/`（无第三方新增依赖） | CF-WO-006：独立进程的 chat completions 合成替身（`/test/script` 可控响应队列、`/test/requests` 捕获实际请求；非真实模型），默认端口 15211；`dev-up.sh` 自动启动并登记进账本 |

## 快速开始

```bash
cd product
tools/bootstrap.sh        # 创建容器（带管理标签并登记） + 锁定依赖安装（失败即中止）
tools/dev-up.sh           # 建库 → 迁移 → 构建前端 → 启动两实例（15201/15202）+ 外部合成替身（15210）+ 模型协议替身（15211，进程登记入账本）
tools/dev-down.sh         # 只停止账本登记且现场核验一致的实例/替身进程（可选 --drop-databases）
tools/teardown.sh         # 只清理账本登记的数据库与容器
```

## 资源归属与清理边界（第一轮整改 F05 / 第二轮 R2-03）

所有创建/停止/删除动作都以 `run/ledger.json` 账本为唯一"本轮创建"证明，
不使用固定容器名、数据库名前缀或进程命令片段：

- `tools/db.py create` 实际建库时登记（含数据库服务定位与数据库 oid）；
  `drop` 只删除账本有登记且服务定位、oid 与库内绑定/空库状态一致、且无
  未核验客户端连接的库（不使用 FORCE，未知连接不被断开），其余一律拒绝
  并说明（人工确认归属后先 `adopt` 再删除）。
- `tools/dev-up.sh` 登记进程 pid＋规范化启动时间＋完整命令行；
  `tools/dev-down.sh` 只在现场核验启动身份与命令一致后停止（防 PID 复用），
  不使用 pkill。macOS 的 `ps lstart` 双空格形态按固定格式正则解析。
- `tools/bootstrap.sh` 创建的容器带 `cf.product.managed=product-tools` 标签并登记
  不可变容器 ID；同名替换或无登记的容器一律保留。锁定安装失败即报错退出，
  不静默回退非锁定安装。
- `tools/browser-evidence.sh` 通过 `tools/browser-fixture.py` 自建随机临时库、
  随机端口与夹具子进程（同样核验进程启动身份），结束只清理本轮登记的资源。
- `tools/script-safety-check.py` 以伪命令环境验证上述安全行为（不触碰真实资源）。
- 迁移入口（服务启动与 `tools/db.py migrate`）在任何迁移前验证实例/包绑定；
  空库在咨询锁内串行登记唯一绑定；未绑定且已有**任何**用户对象的库一律
  拒绝认领并提示人工核对——空表名、版本标记或完整形状都不构成归属证明
  （R6-01：本版本不自动恢复来源不明的中断残留；确属本轮创建的临时库可按
  上述资源保护约定人工处理后重试）。

账号（仅本机合成）：`alice / Synthetic-Alice-123`、`bob / Synthetic-Bob-123`
（在 `config/dev.env.example` 的 `CF_SYNTHETIC_USERS` 中；维护入口 `tools/accounts.py`）。

## 复测与证据

| 命令 | 覆盖 | 证据输出 |
|---|---|---|
| `tools/evidence.sh backend` | 后端自动化（契约、身份、会话、场景、确认、并发、重启、响应丢失、各轮整改回归 + CF-WO-002 页面直接运行/找回/领域历史访问 + CF-WO-003 会话管理/历史选择 + CF-WO-004 标准 Agent/确认后继续/真实子进程重启恢复 + CF-WO-005 同步/异步外部调用、远端确认写入、隔离与真实子进程/替身恢复），真实 PostgreSQL | `output/backend-tests.txt`（可用 `CF_TEST_OUTPUT` 重定向） |
| `tools/evidence.sh frontend` | 锁定依赖前端构建（两个实例 bundle） | `output/frontend-build.txt`（可用 `CF_FRONTEND_OUT` 重定向） |
| `tools/evidence.sh browser` | 真实浏览器：登录、四页面+Chat、普通保存不进 Chat、候选确认回读、草稿保留、真实进程重启找回、第二领域、双实例 Cookie、整改回归 + CF-WO-002 步骤9–12 + CF-WO-003 会话管理/历史（13/14）+ R1/R2 界面（15/16）+ CF-WO-004 Agent 闭环与重启恢复（17a/17b）+ CF-WO-005 外部闭环与真实重启找回（20a/20b）+ CF-WO-006 由工作请求选择场景（21：补问/继续/候选确认/切页归属/显式入口/模型失败） | `output/browser/step*.json`、截图（可用 `CF_BROWSER_OUT` 重定向） |
| `python3 tools/script-safety-check.py` | 脚本安全行为（伪命令环境） | 标准输出 |

依赖锁定安装（含 CF-WO-004 新增 langchain/langgraph，MIT）：`uv sync --frozen`。
干净环境核验方式（不借用已有缓存冒充干净安装）：把 `backend/pyproject.toml` 与
`backend/uv.lock` 复制到隔离目录，用全新 `UV_CACHE_DIR` 执行 `uv sync --frozen`
（默认官方 PyPI 索引；若不可达，可在隔离副本替换镜像并核验相同版本与哈希，
分别记录实际验证的安装路径）。

**在自行新建的隔离服务上复测**（CF-WO-003 起，全部测试与脚本的库地址都从
`CF_DB_ADMIN_URL` 派生，不再固定 55441）：

```bash
docker run -d --name <my-isolated-db> -e POSTGRES_USER=cf_product \
  -e POSTGRES_PASSWORD=cf_product_local -e POSTGRES_DB=postgres \
  -p 127.0.0.1:<free-port>:5432 postgres:16-alpine
export CF_DB_ADMIN_URL="postgresql://cf_product:cf_product_local@127.0.0.1:<free-port>/postgres"
tools/evidence.sh backend    # 全部库操作只发生在该隔离服务上
```

临时资源只带 `cf_product_` 前缀（数据库）与 `cf-product-db`（容器），
由本工具创建并登记后才会被清理；归属不可核验的既有资源一律保留。

## 待核对人工核对（CF-WO-005 runbook）

外部调用状态为 `needs_review`（待核对）时的处置路径：

1. **先判断类型**：调用记录（页面活动/`GET /api/runs/{id}` 的 `external_calls`）
   给出编号是否已保存（`task_id`）、服务与请求身份（`request_id`）。
2. **安全重查**：显式 `POST /api/runs/{id}/external-refresh`。已保存编号只按原
   编号查询；编号未保存且服务声明 `lookup_by_request` 时按**原请求身份**查询；
   两者都只是查询，绝不重新提交。查询暂时失败保留既有状态，可稍后再次刷新。
3. **查回已完成回执但原运行无法安全应用**（如同步只读/计算场景已中断）：
   结果与证据保留在调用记录（`result.recovered_result`）中，运行保持待核对；
   请按该回执人工核对。如需该结果，以**新请求**重新发起场景并走必要的人工
   确认——不是把旧回执补齐为成功。
4. **服务未声明按原请求查询且编号未保存**：保留待核对证据（运行/调用/审计），
   由有权人员按远端系统的人工渠道核对远端合成事实（如替身的
   `/exchange/entries/{对象}`）后人工决定。
5. **确知未发生且仍需执行**：以**新请求**重新核验授权、目标与人工确认
   （重新发起场景与确认）；不能用刷新/重复确认隐式再次写入。
6. 远端实际已生效时不显示为未发生；本地事实与远端事实的不一致按领域人工
   流程处理（本版本不承诺自动补偿）。

## 模型不可用与路由失败（CF-WO-006 runbook）

- **模型未配置/不可用**：`由工作请求选择场景`与声明模型资源的 Agent 角色明确
  失败（受理期 503 或运行 `failed`），**路由不会自动降级为确定性替身**；页面
  直接发起的、实现上依赖模型的场景（如 `review_lab.nl_explain`）同样失败。仍
  可用的是不依赖模型的功能：登录、普通页面保存、不引用模型的代码场景及其页面
  直接入口、外部任务入口；未声明模型资源的标准 Agent 角色按其原有逻辑使用本地
  确定性替身。核对实例 `models` 配置与 `CF_MODEL_<资源名>_URL`
  （资源名大写、非字母数字替换为下划线，如 `review-gw` → `CF_MODEL_REVIEW_GW_URL`）
  是否指向本轮自建替身；资源名必须与领域清单引用一致，只新增未被引用的资源不会
  生效（详见 [install-maintenance.md](install-maintenance.md) 第 3.1 节）。
- **路由明确失败**（运行 `failed`，无场景执行、无候选）：模型选择菜单外或未
  获准场景（含领域 `scene_access` 策略拒绝）、未声明参数、伪造工具调用、响应
  非 JSON、端点 4xx/5xx/超时、固定内容超预算，或受理后当前对象/引用已被领域
  规则限制。运行 `steps` 含脱敏限长的模型请求/响应摘要、预算说明与来源定位，
  可据此定位；不要把失败重新提交当成新工作——修正输入后以新请求发起。
  CF-WO-012 起用户可见失败文案只说明类别（超时/连接失败/不可用/协议失败）、
  结果与下一步；原始异常摘要（脱敏限长）在失败步骤记录与 `run_failed` 审计
  detail 的 `diagnostic` 字段中，维护者定位以此为准。
- **执行期撤权（R1-01/R2-03/R3-01/R4-01）**：受理后（含模型等待期间）对象/
  历史来源/引用被领域规则限制的，模型请求不发送并明确失败（`failed` 含
  "受理后…已被领域规则限制"）；模型给出选择后场景授权被撤的，所选场景不
  执行（`failed` 含"未执行"）；Agent 工具回合之间撤权的，下一轮模型请求
  发送前明确停止（`failed` 含"已停止后续模型请求"）；指向已遮蔽回答的引用
  在受理期 422（"读取中已遮蔽，不能作为引用"）。读取遮蔽与派生剔除遵循
  同一现行规则（含 `history_meta.denied_derived` 计数）；恢复权限后引用与
  历史按现行规则还原可用。
- **读取遮蔽（R2-01/R2-04）**：运行详情/会话/页面找回按来源对象现行授权
  遮蔽冻结引用、路由步骤历史与撤权来源的直接派生内容（结果展示、模型回应、
  关联助手消息），保留状态与非敏感定位；R0 旧格式记录同样兼容可读（来源
  前缀定位或保守遮蔽）。权限恢复后随读取还原。边界：保守遮蔽不识别文本
  语义，不是全局数据血缘平台。
- **补问**：运行结果为 `kind=clarify` 的可见提问，未执行任何场景；在同会话
  直接补充回答即可继续（原问题与补问都在截点前历史中）。
- **协议证据**：替身的 `GET /test/requests` 每条记录只有请求载荷 `payload`
  （模型标识、消息、工具定义、输出上限），**不含 HTTP 路径**；它是实际模型输入
  的权威记录（浏览器证据与后端测试均以载荷为准，而非最终回答文案）。需要直接
  留痕访问路径时，用自行新建的本机接收端/转发代理记录 `path`（一次性排查手段，
  非产品能力），或依据替身仅有的 `POST /v1/chat/completions` 路由与 200 响应推断
  并说明边界。

## 主要限制（本版本）

- 场景与 Agent 角色默认使用**本地确定性替身**；CF-WO-006 起，"由工作请求选择
  场景"与声明模型资源的角色（如 `review_lab.explainer`）经公共模型接口调用
  配置的模型资源（开发默认为**本机模型协议替身**，OpenAI chat completions
  合成子集）——替身的固定/脚本化响应**不是真实模型理解证据**。开发库内部提交
  `7d8f279` 上曾完成有限真实模型场景验证，也在 `ab66a99` 上检查候选确认回读
  与报价样本；报价样本有一处自相矛盾，不能认定全文逐项一致。各版本的范围、
  未覆盖项与文档修订未重跑的说明见 [../README.md](../README.md) 的
  “验证状态”；单次/有限样本不推广为普遍结论，其他模型/供应商、真实业务与生产环境未验证。
  接入方式见 [install-maintenance.md](install-maintenance.md) 第 3.1 节。
  确认后继续仅支持本地只读/计算处理器，不承诺远端
  或跨库原子性、任意图内中断恢复或跨框架自动适配。
- CF-WO-006 的容量预算是**近似 token 计数**（cl100k_base 口径，见契约文档），
  不是供应商精确值；自然语言选择只覆盖授权菜单内的单轮选择/补问，不做自由
  规划、任意业务写入代理、语义检索或通用对话管理。
- CF-WO-005 覆盖本项目明确声明协议的**本机合成外部服务**（独立进程替身）；
  真实供应商认证、字段映射与联调、远端服务自身崩溃恢复、跨系统原子事务/
  自动补偿、任务调度平台、通用人工裁决平台均不在本版本范围。
  外部服务地址一律由服务端可信配置提供。
- CF-WO-003 的历史预算是明确记录的会话级简化规则（消息数/字符数上限），
  **不是真实模型 token 容量，也不做 token 计算**；它继续用于显式选场景的代码
  场景。CF-WO-006 起，"由工作请求选择场景"的模型请求改用近似 token 预算、
  显式引用优先与歧义补问（见契约文档对应章节）。
- 页面直接运行（CF-WO-002）覆盖无会话的只读/候选场景；页面发起后主动关联
  会话并产生 Chat 消息的可选模式不在本版本。
- 不承诺完整安装升级/备份恢复的全环境覆盖、生产身份安全
  （HTTPS/CSRF）——这些属后续 V1 P0 切片；模型路由已在合成环境验证并有
  有限真实模型样本（见 README“模型来源与验证状态”），但不推广为
  任意供应商或生产规模已支持。
- 本机 HTTP 开发验证：Cookie 未启用 Secure；生产配置另验。
- 同一实例两个合成用户共享业务数据；领域授权仅是合成样例。
- 远端替身为进程内合成存储：替身进程不重启本身不属演示范围；其数据丢失
  不影响底座侧待核对/恢复语义的正确性（远端效果不可推断）。
