# Release provenance / 发布溯源清单

本仓库与封板冻结归档的关系：

> **本仓库 = 封板冻结归档 ＋ 下列逐项列明的发布工程增量。**

- 冻结归档：`cf-product-689ecdf3f5e5.tar.gz`（作为 `v1.0.0` Release 资产附发，不进入仓库）
- 原封板 SHA256：`41a113625c293bd8efea8fc07d051f626c363137c415339c57eac52c75d8d8ae`
- **Release 资产 SHA256**：`b2610511d81079d9e1e833df7598e81ddeb060099db16ee8608f6a687d61deae`
- **发布资产脱敏说明**：原封板 tar 头中 239 个成员均携带构建机本地用户名与组归属（个人标识，此处不复述）。为不暴露个人信息，Release 资产仅将 tar 头归属归一化为 `0/0/空/空`；239 个成员的文件名、内容、权限与修改时间逐字节一致（已比对），仅归档哈希因此变化。原封板哈希保留作溯源。
- 归档内 `VERSION.txt`：`package: cf-product-689ecdf3f5e5`，`source_commit: 689ecdf`（指向私有开发库，公开不可解析，仅作诚实溯源）
- 归档顶层结构：`cf-product-689ecdf3f5e5/product/...`；本仓库以 `product/` 内容作为仓库根

**产品代码零改动**：`backend/foundation/`、`backend/domains/`、`frontend/`、`config/`、`tools/` 中的既有实现文件、锁文件与测试文件均与冻结归档一致（除下方「待补齐项」）。

## 1. 替换的文件（文档层）

| 文件 | 变更 |
|---|---|
| `README.md` | 替换内部工程口径 README 为公开双语入口中的中文主版（双受众叙事、产品描述、机制、快速开始、验证状态、边界）；补充仓库徽章、双入口分流、参与反馈入口、语言范围说明，快速开始改为现成 `tools/bootstrap.sh` + `tools/dev-up.sh` 两命令，展示确认闭环示意动画与合成场景真实界面截图 |
| `README.en.md` | 英文 README；与中文版同步上述入口、启动、动画与界面截图 |
| `docs/scenario-story.md` | 业务方场景故事中插入资料详情页与待确认候选卡真实截图 |
| `CONTRIBUTING.md` | 增补 `good first issue` 领取方式与文档翻译入口（中英 README 同步、docs 中文为主） |
| `.github/workflows/ci.yml` | 增加最小权限声明、并发取消过时运行与任务超时；CI 范围不变 |
| `docs/README.md` | 重写为按读者入口组织的公开文档索引 |
| `docs/contract.md` | 中性化内部草案、内部角色称谓、切片措辞与悬空设计文档引用；保留验证事实与样本边界 |
| `docs/responsibilities.md` | 修正悬空设计文档引用；中性化「本切片」措辞 |
| `docs/install-maintenance.md` | 中性化标题、内部角色称谓、提交号标注为「开发库内部提交」、草案与「本切片」措辞；保留有限真实模型验证事实与样本边界 |
| `docs/runbook.md` | 中性化内部角色称谓与切片措辞；保留报价样本自相矛盾与未重跑说明 |
| `docs/domain-onboarding.md`、`docs/onboarding-exercise-s02.md`、`docs/onboarding-exercise-s08.md` | 中性化「内部草案/本切片」措辞 |
| `docs/dependencies-licenses.md` | 将内部复核措辞改为「正式法律意见请另行确认」；保留 psycopg LGPL 商业分发「未解决项」指针 |
| 11 个代码/脚本/文档文件（仅注释、测试文档字符串与一段说明文字） | 中性化 24 处内部协作痕迹（内部角色称谓、内部复验标识、旧包号、工单措辞等，此处不复述原值）；**零执行逻辑改动**，8 个 Python 文件经 AST（剔除文档字符串）比对与封板源码一致 |

## 2. 新增的文件（发布工程增量）

| 文件 | 用途 |
|---|---|
| `LICENSE` | Apache-2.0 完整许可文本 |
| `README.en.md` | 英文 README |
| `RELEASE-PROVENANCE.md` | 本清单 |
| `CONTRIBUTING.md` | 贡献指南与硬门/诚实状态原则 |
| `SECURITY.md` | 私下漏洞报告入口（含绕过确认门的高危判定与部署注记） |
| `.github/ISSUE_TEMPLATE/bug_report.md` | 缺陷报告模板 |
| `.github/ISSUE_TEMPLATE/feature_request.md` | 场景/机制提案模板 |
| `.github/PULL_REQUEST_TEMPLATE.md` | PR 模板 |
| `.github/workflows/ci.yml` | CI：PG16 service + `CF_DB_ADMIN_URL` + `uv sync --frozen` + pytest；`npm ci` + `tools/test-frontend.sh`；gitleaks |
| `docs/scenario-story.md` | 业务方场景故事与采纳说明 |
| `docs/verifiable-claims.md` | 「可验证承诺 ↔ 测试」对照表 |
| `docs/artifacts/confirm-loop.svg` | README 静态闭环示意图 |
| `docs/artifacts/confirm-loop.gif` | 15 秒 6 步确认闭环机制示意动画（合成场景，明确标注非真实运行录屏；不含任何企业或个人标识） |
| `docs/artifacts/screenshot-*.png`（4 张） | 本机默认合成环境真实运行截图：资料列表、资料详情、报价看板、AI 候选与人工确认门；仅含合成数据与合成账号，不含任何真实企业或个人信息 |
| `.gitleaksignore` | 忽略 6 处已知合成测试 fixture（`Synthetic-*` 本机合成账号与 `sk-abcdef0123456789` 脱敏测试占位值），非真实凭据 |
| `.gitattributes` | 统一 LF 行尾、标注二进制文件，并将闭环示意图标为文档资源 |
| `.github/ISSUE_TEMPLATE/config.yml` | 关闭空白 Issue，引导至 Discussions 与私密安全通告 |
| `.github/dependabot.yml` | 每周检查后端 uv、前端 npm 与 GitHub Actions 依赖更新（仅开 PR，不自动合并） |

**CI 边界说明**：`docs/runbook.md` 未给出前端 bundle 体积的数值预算门槛，因此 CI 不声称覆盖体积预算门禁，仅复现锁定安装、逐实例构建与产物存在性检查。

**仓库远端设置（非仓库内文件）**：公开可见（Public）、About 描述与 topics、启用 Issues / Discussions、禁用 Wiki / Projects、仅 Squash 合并与合并后删除分支、`main` 分支保护（禁止强推与删除、要求 CI 通过）、启用私密漏洞报告与依赖安全告警。以上为开源协作配置，不包含任何企业或个人内部信息。

## 3. 刻意未改动的代码文件（有意为之）

| 文件 | 说明 |
|---|---|
| `backend/pyproject.toml` | description 仍为封板时的内部口径描述；为保持产品代码零改动，仅在公开 README 说明定位 |
| `backend/foundation/identity.py` | `reset_password_token_secret` / `verification_token_secret` 保留占位合成值；部署注记见 `README.md` 与 `SECURITY.md` |
| `VERSION.txt` | 保留 `cf-product-689ecdf3f5e5` / `source_commit: 689ecdf` 溯源口径 |
| `tools/browser-step*.js`（60 个） | 保留原位（docs 与证据脚本有引用）；`PUBLISHING-GUIDE.md §2.5` 中「约 90 个」计数已更正为 60 |
| `backend/tests/test_cf_wo_*.py` | 保留原位；`CF-WO-*` 为不透明标识，全删会破坏交叉引用 |

## 4. 完整性与复扫记录

- 全部 217 个封板源码文件已就位（含从脱敏 Release 资产原样补回的 `backend/tests/test_remediation_r1.py`，与封板原件逐字节一致），另有 21 个新增发布工程文件，共 238 个文件。
- `gitleaks detect --source . --no-git`（v8.30.1）：原始命中 6 处，全部为合成测试 fixture，已在 `.gitleaksignore` 逐条登记；复核结果 **0 leaks**。
- 独立正则扫描（排除安装依赖目录）：本机用户主目录路径与 `api_key` 长字面量 **0 命中**。
- `npm ci`：181 packages，0 vulnerabilities；`tools/test-frontend.sh` 通过（两个实例 bundle 均生成）。
- 后端测试（PG16 + `uv sync --frozen --no-editable` + `tools/test-backend.sh`）：**492 passed, 2 failed**；2 项失败为本机沙箱策略阻止子进程读取 `tools/bootstrap.sh` 所致，非产品逻辑缺陷。
- 单次初始提交 `2113380`（tag `v1.0.0` 指向该提交；无私有历史导出）；`.gitignore` 已覆盖 `backend/build/`。
- 后续仅文档修订（如本行提交号校正）会新增提交，产品代码与封板源码的差异仍为零；以 Git 历史与 `v1.0.0` tag 为最终准据。
