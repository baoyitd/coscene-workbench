# 安装与维护

面向技术人员的安装与维护方案。本文件的安装与检查步骤默认在本机合成环境
执行：合成数据、确定性替身场景、本机隔离 PostgreSQL；示例配置全部指向本机替身
（见第 3.1 节如何改为可信的服务端模型资源）。真实业务系统/数据、真实凭据、
生产部署不在本文件承诺范围。**模型接入本身已经可用**：开发库内部提交
`7d8f279` 与 `ab66a99` 上分别以合成数据进行过有限真实模型验证（各版范围与
未验证项见 [README.md](../README.md) 的“验证状态”）；单次/有限样本不构成对任何
模型普遍表现的承诺。本文件的默认替身表述只说明示例配置，不表示产品不能
接入已配置的真实模型资源。本版本**不是**一键安装器、跨平台全覆盖、
在线升级或通用灾备平台；契约 `foundation/1.0-draft` 为草案版本，接口可能在后续版本演进，
不是已冻结的稳定 SDK。

## 1. 交付物与版本记录

交付包由 `tools/package.sh` 从固定源码提交构建（可复现的手工归档）：

```bash
cd product
tools/package.sh --commit <源码提交> --output <输出目录>
# 产物：<输出目录>/cf-product-<short12>.tar.gz（顶层 cf-product-<short12>/product/...）
```

**“可复现”的准确含义**：按同一源码提交重建，**源码文件内容**一致（可用解包
比对验证）；但自动生成的 `VERSION.txt` 含**构建时间**（也可能不同），归档
字节级不一定相同（gzip 时间戳、打包顺序等元信息），因此**每份归档记录自己的
SHA256**，以归档内的 `VERSION.txt` 源码提交与每份各自的哈希为准。本单不建设
字节级确定性构建平台；macOS 构建已关闭 AppleDouble（`._*`）元数据条目的写入
（`COPYFILE_DISABLE=1`）。

| 内容 | 说明 |
|---|---|
| `product/backend/` | 公共核心（foundation/）、两个合成领域包（domains/）、外部与模型协议替身（standin/、modelstandin/）、`pyproject.toml`、`uv.lock`、后端测试（tests/，可用于包级自验） |
| `product/config/` | `instances.json`（实例/包/端口/外部绑定/模型资源模板）与 `dev.env.example`（环境模板，**不是**凭据文件） |
| `product/frontend/` | 前端源码与 `package.json`/`package-lock.json`（构建产物 `dist/` 不随包，安装时构建） |
| `product/tools/` | 维护入口：`db.py`（建库/迁移/清理守卫）、`accounts.py`（账号维护）、`package.sh`、`build-frontend.sh`、开发用 `bootstrap.sh`/`dev-up.sh`/`dev-down.sh`/`teardown.sh` 及验证脚本 |
| `product/docs/` | 契约、接入指南、本安装维护说明、依赖许可清单等 |
| `product/README.md` | 产品工程入口：切片状态、模型来源与验证状态、目录、快速开始与复测入口 |
| `product/VERSION.txt` | 包身份：源码提交、契约版本、Python/Node/PostgreSQL 要求、构建时间 |

**不随包**：数据库及运行账本（`run/`）、`.env` 及任何凭据、`node_modules`/`.venv`/
`frontend/dist` 等本地依赖与构建物、`output/` 历史输出，以及仓库中 `product/`
之外的资料。合成账号与替身仅作为合成示例，不是生产默认配置。

每份归档的身份以**包内** `VERSION.txt` 与本文件同包的交付记录为准；本单实际
构建并验证过的归档（源码提交、SHA256 与验证范围）记录在工单 CF-WO-008 的
实施报告与状态中（不在本文档内写死包身份，避免文档与归档版本脱节）。

## 2. 已验证环境与限制

| 组件 | 本次验证值 | 说明 |
|---|---|---|
| 操作系统/架构 | macOS 26.7.3（arm64，Apple Silicon） | 仅此一项实际验证；其他系统/架构**不作**未经验证的支持承诺 |
| Python | 最低/最高约束 `>=3.13,<3.15`（`pyproject.toml` 的 `requires-python`；见包内 VERSION.txt）；**实际验证** 3.13.13（uv 管理的 `.venv`） | 需要 `uv sync --frozen`（锁定安装）；最低/最高约束是依赖声明，不等于约束内其他版本已实测 |
| Node.js | 最低约束 `^20.19.0 \|\| >=22.12.0`（按锁定的 Vite 8.4.0 / Rolldown 1.3.4 engines；见包内 VERSION.txt）；**实际验证** v22.22.0 / npm 10.9.4 | 需要 `npm ci`（锁定安装）与 `vite build`；最低约束是依赖声明，不等于其他版本已实测 |
| PostgreSQL | 16（`postgres:16-alpine` 容器） | 独立数据库服务（本机或独立运行均可）；首版不支持 SQLite/MySQL |
| 迁移/备份工具 | Alembic 1.16.5；`pg_dump`/`psql`（容器内客户端，与服务同版） | 备份恢复经实际演练（见第 6 节） |

安装来源：默认官方 PyPI 与 npm registry（本次验证路径）。离线或镜像条件按
实际另行记录并重新核验（可替换镜像后执行相同锁定安装并核对版本/哈希），
本文件不假定必须使用某个特定地区的源。

## 3. 从包到可运行实例（手工步骤）

以下命令均以解压后的包目录为工作根（下称 `$PKG`）。

```bash
tar -xzf cf-product-<short12>.tar.gz -C <安装目录>
export PKG=<安装目录>/cf-product-<short12>/product

# 1) 依赖锁定安装（失败即中止，不静默回退非锁定安装）
cd $PKG/backend && uv sync --frozen            # 全新环境约十数分钟（下载全部依赖）
cd $PKG/frontend && npm ci

# 2) 配置：复制模板并修改数据库服务地址（实例/端口/库名均可配置）
cp $PKG/config/dev.env.example $PKG/config/dev.env
#   修改 CF_DB_ADMIN_URL 与 CF_DB_URL_REVIEW_LAB / CF_DB_URL_PRICING_LAB
#   指向你自己的 PostgreSQL 服务与逻辑库（不同实例不得共用同一逻辑库）。
#   CF_FRONTEND_DIR_<实例> 指向该实例前端构建目录（build-frontend.sh 生成）；
#   变量名大写、实例名 "-" 换 "_"（如 review-lab → CF_FRONTEND_DIR_REVIEW_LAB）。
#   缺失时该实例 API 正常但浏览器根路径 404（无前端 bundle，无报错无指引）。

# 3) 空库创建、绑定与迁移（本工具创建才登记账本；拒绝接管来源不明的库）。
#    **默认名称与自定义名称二选一，按所选路径执行；选择自定义路径时
#    不要先执行默认 create/migrate（默认命令只按实例派生默认库名，与
#    自定义 CF_DB_URL 不一致会导致迁移失败）。**
cd $PKG
export CF_DB_ADMIN_URL="postgresql://cf_product:cf_product_local@<host>:<port>/postgres"

#   路径 A（默认名称）：dev.env 保持默认 CF_DB_URL_*（cf_product_review_lab /
#   cf_product_pricing_lab），直接执行：
backend/.venv/bin/python tools/db.py --instance review-lab create
backend/.venv/bin/python tools/db.py --instance pricing-lab create
backend/.venv/bin/python tools/db.py --instance review-lab migrate
backend/.venv/bin/python tools/db.py --instance pricing-lab migrate

#   路径 B（自定义名称）：先把 dev.env 的 CF_DB_URL_* 改为自定义库名，
#   再对每个实例执行**与该库名一致**的 --database 命令（三个位置——
#   dev.env 的 CF_DB_URL_<实例>、create --database、migrate --database——
#   必须指向同一个库；库名须匹配 ^cf_product_[a-z0-9_]{1,40}$，
#   前缀用于归属保护，不满足会被工具拒绝）：
#   CF_DB_URL_REVIEW_LAB=postgresql+psycopg://cf_product:cf_product_local@<host>:<port>/cf_product_<自定义后缀>
#   backend/.venv/bin/python tools/db.py --instance review-lab --database cf_product_<自定义后缀> create
#   backend/.venv/bin/python tools/db.py --instance review-lab --database cf_product_<自定义后缀> migrate

# 4) 账号（合成示例；生产账号策略另行确定）
backend/.venv/bin/python tools/accounts.py --instance review-lab sync-dev
backend/.venv/bin/python tools/accounts.py --instance pricing-lab sync-dev
#   或单独创建：accounts.py --instance review-lab create <用户名> <密码>

# 5) 前端构建（按清单为每个实例出 bundle）
tools/build-frontend.sh

# 6) 启动（实例/端口可经命令行覆盖；外部替身与模型替身可选）。
#    在**当前 shell** 后台启动并立即记录 PID（不要用子 shell 包住启动命令——
#    子 shell 的 $! 记录的是中间壳进程，实际服务进程存活时会停错对象）：
set -a; source config/dev.env; set +a
export CF_EXTERNAL_DOC_EXCHANGE="http://127.0.0.1:<替身端口>"   # 可选：指向本机合成替身
cd $PKG/backend
nohup .venv/bin/python -m standin --port <替身端口> \
  > /tmp/cf-standin.log 2>&1 & echo $! > /tmp/cf-standin.pid
#    模型相关能力（自然语言路由/工作助手）需另启动模型协议替身 modelstandin——
#    这是可选步骤：不启动时实例仍可运行，但依赖模型的场景/助手会明确失败
#    （catalog 的 assistant_model_configured 只表示配置存在，不代表端点存活，见第 3.1 节）。
#    随包实例配置把资源 default 指向 127.0.0.1:15211，与下方端口保持一致：
nohup .venv/bin/python -m modelstandin --port 15211 \
  > /tmp/cf-modelstandin.log 2>&1 & echo $! > /tmp/cf-modelstandin.pid
nohup .venv/bin/python -m foundation.server --instance review-lab --port 16011 \
  > /tmp/cf-review-lab.log 2>&1 & echo $! > /tmp/cf-review-lab.pid
nohup .venv/bin/python -m foundation.server --instance pricing-lab --port 16012 \
  > /tmp/cf-pricing-lab.log 2>&1 & echo $! > /tmp/cf-pricing-lab.pid
cd $PKG

# 7) 检查
curl -fsS http://127.0.0.1:16011/api/health
curl -fsS http://127.0.0.1:16012/api/health
#    可按命令行核对记录与现场一致（只处理本次归属进程）：
ps -p "$(cat /tmp/cf-review-lab.pid)" -o command=

# 8) 停止（只停止本次记录的进程；开发环境的 dev-down.sh 只管理账本登记进程，
#    不要把它当作停止这些手工进程的工具）：
kill "$(cat /tmp/cf-review-lab.pid)" "$(cat /tmp/cf-pricing-lab.pid)" \
     "$(cat /tmp/cf-standin.pid)" "$(cat /tmp/cf-modelstandin.pid)" 2>/dev/null || true
```

约束与行为：

- 实例身份与数据库绑定在启动时核对；库已绑定其他实例/包/契约或包版本不一致
  时拒绝启动，且不对该库做任何写入。两个实例不得指向同一逻辑库。
- 数据库创建、清理只操作本工具账本登记且身份一致的库；来源不明的库被拒绝
  并提示人工核对（详见 `tools/db.py --help` 与 runbook 的资源归属章节）。
- 浏览器访问 `http://127.0.0.1:<端口>/` 使用前端 bundle；Cookie 按实例区分。

### 3.1 模型资源接入（实例级可信配置，标准入口）

技术人员使用模型只需要改服务端可信配置——**不需要**任何测试脚本或内部注入。
模型资源写在 `config/instances.json` 的 `models` 段（段内每个键是一个**资源名**），
端点也可用环境变量覆盖；浏览器、聊天输入与领域代码都不能提供或替换地址，
除实例配置与环境变量外没有额外的模型配置入口。

**先确认领域引用了哪个资源名**：资源名在引用它的位置分别生效，三处可引用不同
资源，路由与 Agent 可以使用不同资源（示例领域 `review_lab` 的引用可在包内
`backend/domains/review_lab/manifest.json` 直接核对）：

| 引用位置 | 作用 | 示例领域的当前值 |
|---|---|---|
| 清单级 `model` | "由工作请求选择场景"的**路由**与 CF-WO-011 **工作助手**使用它；未配置该资源时路由/助手明确失败（不自动降级为替身） | 两个示例领域均为 `"default"` |
| 场景级 `scenes[].model` | 该场景受理时的**历史预算**按此资源的容量计算（不声明则用会话级简化预算） | `review_lab.nl_explain`、`pricing_lab.nl_explain_quote` 为 `"default"` |
| 角色级 `agents[].model` | 该角色经标准 Agent 调用此资源；**为空时该角色走本地确定性替身**，不接模型协议 | `review_lab.explainer`、`pricing_lab.quote_analyst` 为 `"default"`；`reviewer`/`scorer` 为空 |

场景级引用用于 Chat 受理期历史预算，不决定实际模型调用；应结合该场景实际执行
模型的容量配置，不承诺自动匹配。

因此：

- **最短切换路径 = 替换领域已引用的资源内容**。只改 `default` 的 `base_url`、
  `model`、容量、超时与 `api_key_env`，上述三处引用不必改动即全部生效。
- **另增一个新资源名不会自动切换**：例如只添加 `review-gw` 而领域仍引用
  `default`，实际请求仍到达 `default` 的端点。要把路由和相关角色**全部**切换到
  `review-gw`，将清单级 `model` 与相关角色的 `agents[].model` 改为 `review-gw`；
  同时结合实际执行模型容量调整相关场景的 `model`。各引用可分别配置（改领域清单
  属于领域改动，需重新构建前端与装配核验）。
- 资源名、供应商与模型标识都由部署方决定；产品不内置任何厂商默认值、型号或
  推理档位。

以下片段为**含注释的示意**——实际 `instances.json` 必须是标准 JSON，不带注释
与占位值（虚构地址仅用于说明字段）。

```jsonc
// config/instances.json 的 models 段（地址、名称与标识均为虚构示例）
{
  "default": {
    "protocol": "openai-chat",              // 当前唯一声明的协议：Chat Completions
    "base_url": "http://127.0.0.1:15211",   // 本机替身；不含 /v1 时适配层自动补
    "model": "cf-synthetic-nl",             // 替身标识（不是真实模型）
    "context_capacity": 4096,               // 近似 token 容量（cl100k_base 口径）
    "output_reserve": 800,                  // 输出预留（单次请求的输出上限）
    "timeout_ms": 8000,                     // 单次请求超时（不隐式重试）
    "api_key_env": "CF_MODEL_DEFAULT_KEY"   // 只引用变量名；替身无需真实凭据
  },
  "review-gw": {                            // 备用资源（虚构）：仅当领域改引用它才生效
    "protocol": "openai-chat",
    "base_url": "https://gateway.example.invalid/llm/v1",  // 可含路径前缀，以 /v1 结尾
    "model": "your-vendor-model-id",        // 按实际供应商的模型标识填写
    "context_capacity": 32768,
    "output_reserve": 2048,
    "timeout_ms": 20000,
    "api_key_env": "CF_MODEL_REVIEW_GW_KEY" // 值只在服务进程环境中 export
  }
}
```

要点：

- **字段含义**：`protocol` 目前只支持 `openai-chat`（Chat Completions，实际请求
  为 `{base_url}/chat/completions`；基址未以 `/v1` 结尾时统一补一个，已含不
  重复，路径前缀不丢失）；`model` 是发给端点的模型标识；
  `context_capacity`/`output_reserve` 用于近似 token 预算与每轮超限即失败；
  `timeout_ms` 为单次超时，失败明确上报、**不隐式重试**；`api_key_env` 只写
  **环境变量名**，凭据值不进配置、清单、历史、日志、Git 或报告。
- **谁使用**：见上表——路由取清单级 `model`，场景预算取场景级 `model`，
  Agent 角色取角色级 `model`。角色级为空即保持该角色的本地确定性替身路径
  （不联网、不调用模型协议），不会因清单级已配置而自动改用模型资源。
- **端点覆盖的变量命名**：`CF_MODEL_<资源名>_URL`，其中资源名**大写**并把
  非字母数字字符替换为**下划线**——例如 `default` → `CF_MODEL_DEFAULT_URL`、
  `review-gw` → `CF_MODEL_REVIEW_GW_URL`。覆盖只改端点，不改领域引用的资源名。
  配置与覆盖同样经校验：仅 http(s)、必须有主机、允许路径前缀，拒绝用户信息/
  查询/片段（错误提示不回显原地址）。不读取 `OPENAI_API_KEY`/`OPENAI_BASE_URL`
  等外部环境变量；遥测关闭。
- **模型缺失或不可用时**：自然语言路由与工作助手（清单级 `model` 未配置或
  端点故障）明确失败——受理期 503 或运行 `failed`，**不会**自动改用确定性
  替身；Chat 显式场景的受理预算需要所声明的场景资源，实际依赖不可用模型的场景
  与角色同样明确失败并如实显示原因（含页面直接发起的这类场景，如
  `review_lab.nl_explain`、`pricing_lab.nl_explain_quote`）。
  仍可用的是**不依赖模型**的功能：登录、普通页面保存、不引用模型的代码场景
  （含其页面直接入口）与外部任务入口。CF-WO-011 起两个示例实例都声明了
  `default` 资源（`config/instances.json`），助手入口的可用与配置状态经
  `GET /api/catalog` 的 `assistant`/`assistant_model_configured` 布尔回显
  （不含端点与凭据）。
- **`assistant_model_configured` 的语义**：该布尔只表示**配置存在**——领域
  `manifest.model` 声明了资源且该实例配置了对应资源；**不代表模型端点存活**。
  端点未启动或不可用时该布尔仍为 `true`，实际模型调用（路由/助手）会明确失败。
  判断模型能力是否可用需实际启动模型替身/端点并按「接入核验的证据边界」实测，
  不能只凭 catalog 回显。
- **接入核验的证据边界**：自行启动本机替身
  （`backend/.venv/bin/python -m modelstandin --port <空闲端口>`，或
  `tools/dev-up.sh` 默认 15211），把被引用资源的 `base_url`（或覆盖变量）指向它。
  替身的 `GET /test/requests` 每条记录**只有请求载荷** `payload`（模型标识、
  消息、工具定义、输出上限等），**不记录 HTTP 路径**；实例的
  `GET /api/test/model/resources` 只读回显非敏感视图（含资源名、协议、基址、
  容量与 `api_key: configured|none`，不含凭据值）。需要直接留痕访问路径时，
  可临时用自行新建的本机接收端/转发代理记录 `path`（一次性排查手段，不属于
  产品能力）；否则依据"替身仅提供 `POST /v1/chat/completions` 且返回 200"作
  推断，并在报告中如实说明推断边界。

## 4. 账号维护（合成环境实测行为）

维护入口 `tools/accounts.py --instance <实例> <create|disable|enable|reset|sync-dev>`。
账号、Argon2 密码哈希与登录令牌全部在实例数据库；**不在任何地方记录实际秘密**。

本次实测（合成用户）：

| 操作 | 实测行为 |
|---|---|
| 登录 | 成功签发数据库令牌 Cookie（`cf_<实例>`） |
| 停用（disable） | 旧登录态**立即失效**：随后请求返回 401（每次请求重新检查 is_active） |
| 启用（enable） | 重新启用后，原令牌**恢复有效**（停用不撤销令牌，只拒绝期间请求） |
| 重置密码（reset） | 旧密码登录被拒（400）；新密码可登录；**已签发的旧令牌仍然有效**（本版本 reset 不撤销既有令牌——维护人员如需踢下线应停用/另行管理令牌，这是当前边界，不是安全承诺） |
| 退出（logout） | 数据库令牌撤销，旧 Cookie 立即失效 |

不扩展为组织权限/单点登录；多人业务授权由领域定义（当前合成领域按
对象归属演示）。

## 5. 升级

首版维护顺序（全部手工）：

1. **停止接受业务写入**（停实例或明确维护窗口），备份实例数据库与配置（第 6 节）。
2. 核对目标包源码/契约/包版本（`VERSION.txt`、各包 `manifest.json`、契约
   `foundation/1.0-draft`）；候选记录冻结受理时的包版本，版本不一致的候选在
   确认时明确拒绝（见 contract.md「版本与升级」）。存在待确认/待核对运行时
   先处理这些事项。
3. 在同一实例库按入口执行迁移：`tools/db.py --instance <实例> migrate`
   （公共 + 领域命名空间分别记录版本；空库在串行保护下登记唯一绑定；
   迁移前校验绑定，未绑定非空库拒绝接管）。正常启动实例也会自动执行同一
   迁移路径。
4. 启动对应版本并检查：健康端点、领域事实回读、待处理事项状态。
5. 失败时保留日志，不显示为升级成功；首版不承诺任意版本自动降级/在线热更新。

本次演练证据（本机合成，详见 implementation-report）：

- 从更早输入 `e67adcd`（S06 基线，无 `g0002` 迁移）升级到当前版本：
  **28/28 通过**（用户、会话、待确认动作、领域数据、外部事项保留；旧候选按
  原规则确认；新能力同库工作）。
- 同版本迁移幂等：停止实例 → `migrate` 重跑 → 重启 → 领域事实保留。

## 6. 备份与恢复（PostgreSQL + 实例配置，手工）

备份内容：实例逻辑库（`pg_dump`）+ 实例配置（`config/instances.json`、
`config/dev.env`，**注意 dev.env 含合成口令——备份文件同样按秘密保管，
实际秘密不进入任何记录/仓库**）。归属前提：**恢复前停止原实例写入**
（恢复用于替换/演练，不能让两个活实例同时操作同一外部任务）。

```bash
# 备份（容器内客户端与服务同版；也可使用等版本本机客户端）
docker exec <pg容器> pg_dump -U cf_product <实例库> > backup-<实例>.sql
cp config/instances.json config/dev.env <备份目录>/

# 恢复：新建**空**目标库 → 导入（错误即停，非零退出不得当成功）→ 以**同一实例身份**启动
docker exec <pg容器> psql -U cf_product -d postgres -c "CREATE DATABASE <新库>"
docker exec -i <pg容器> psql -U cf_product -d <新库> -v ON_ERROR_STOP=1 -q \
  < backup-<实例>.sql
#   导入遇 SQL 错误时 psql 以非零退出：此时**不要**继续启动实例当恢复成功；
#   失败目标库保留现场，由维护人员核对备份与错误后处理（首版不做自动灾备）。
export CF_DB_URL_<实例：大写、- 换 _>="postgresql+psycopg://cf_product:cf_product_local@<host>:<port>/<新库>"
#   环境变量先 export（赋值不能放在子 shell 前缀），再按第 3 节方式在当前 shell
#   后台启动并记录 PID：
cd $PKG/backend
nohup .venv/bin/python -m foundation.server --instance <实例> --port <端口> \
  > /tmp/cf-<实例>-restored.log 2>&1 & echo $! > /tmp/cf-<实例>-restored.pid
cd $PKG
```

本次演练证据（本机合成）：

- 备份前制造合成用户、会话、领域事实、一个待确认动作与一个已受理的异步
  外部任务；停止实例后备份。
- 恢复到本轮新建空目标库，以同一实例身份启动：用户登录、会话/消息、领域
  事实均回读；**原待确认事项可处理**——先处理的外部候选确认保存，另一个
  基于旧版本的候选被正确判 `stale` 拒绝且不覆盖新事实。
- **恢复前后外部事项不因恢复自动重提远端写操作**：替身提交计数在恢复启动
  与后续处理中保持不变（`/tasks` 提交次数为 1）；任务完成后按编号查询并落成
  候选、确认保存。
- 以**不同实例身份**（pricing-lab）指向恢复库启动被拒绝（绑定不一致，
  不对该库做任何写入）。

## 7. 契约、包版本与维护入口

- 契约：`foundation/1.0-draft`（**草案版本**，接口可在后续版本迭代；不是已
  冻结的稳定 SDK）。领域包 `review_lab 0.1.0`、`pricing_lab 0.1.0`；草案期追加式
  清单变化（新增页面/场景/步骤/操作）保持包版本号，破坏性变化应升号——
  候选记录冻结受理时的包版本，确认时版本不一致明确拒绝执行。
- 支持组合：单一公共核心 + 经装配检查的声明式领域包（两实例已验证共用同一
  核心）；数据库 PostgreSQL 16；交互 React＋Assistant UI（前端构建产物随实例）。
- 维护入口：`tools/db.py`（库/迁移/守卫）、`tools/accounts.py`（账号）、
  `tools/package.sh`（归档）、`tools/build-frontend.sh`（前端）、
  开发用 `bootstrap.sh`/`dev-up.sh`/`dev-down.sh`/`teardown.sh`（账本守卫）、
  `evidence.sh`/`browser-evidence.sh`（验证）、迁移由各命名空间 Alembic 目录。
- **不支持项**（首版）：SQLite/MySQL、一键安装器、跨平台全覆盖、在线升级/
  热更新、集群高可用、多表编排、任意表/SQL 写入口、通用灾备、生产部署与发布。
- **验证边界**：已进行有限真实模型验证，范围与未验证项见产品 README 的
  “模型来源与验证状态”；广泛供应商兼容、生产规模与真实业务系统未验证。

## 8. 依赖与许可

直接/传递依赖的版本、来源与许可见[依赖与许可清单](dependencies-licenses.md)；
其中 LGPL/MPL 等需注意项已单列，缺失元数据的以许可文件为准并注明。
