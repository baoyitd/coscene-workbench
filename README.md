# 同景台 · CoScene Workbench

[![CI](https://github.com/baoyitd/coscene-workbench/actions/workflows/ci.yml/badge.svg)](https://github.com/baoyitd/coscene-workbench/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/baoyitd/coscene-workbench)](https://github.com/baoyitd/coscene-workbench/releases)
[![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-blue.svg)](backend/pyproject.toml)
[![Node 20.19+ / 22.12+](https://img.shields.io/badge/node-20.19%2B%20%7C%2022.12%2B-green.svg)](frontend/package.json)

> **别人做的是确认门；我们把确认门之后那一段——原子落账、防漂移、重启不重发、回执核验——做成了工作台底座。**
>
> 围绕同一个业务场景，让人与 AI 在同一份事实与上下文里协同工作；AI 提建议、人拍板、系统留痕，且状态不说谎。

[English](README.en.md) · [业务方场景故事](docs/scenario-story.md) · [可验证承诺与测试对照](docs/verifiable-claims.md) · [发布溯源清单](RELEASE-PROVENANCE.md)

> **我是业务用户 / 决策者** → [场景故事与采纳说明](docs/scenario-story.md) · [一天的工作：端到端演示](docs/demo-day-in-life.md)
>
> **我是开发者 / 二次开发** → [快速开始](#快速开始) · [领域接入指南](docs/domain-onboarding.md) · [可验证承诺 ↔ 测试](docs/verifiable-claims.md)

---

## 这是什么

**同景台是一套以「业务场景」为协作单元的人机协同工作台底座**：一套底座装配多个彼此隔离的场景实例，每个实例拥有自己的专业业务页面与共享工作助手。

- **协作单元是场景，不是聊天窗或页面**：业务页面只是场景的可视化呈现与操作入口，同一场景可有多个页面视图（列表 / 看板 / 详情 / 分析），共享同一套业务对象、规则、草稿、历史与台账。
- **人与 AI 在同一上下文里协同**：业务人员围绕当前场景、选中的业务对象与未保存的页面草稿，让 AI 查询、分析、试算或提出修改；AI 与页面守同一套领域规则。
- **正式落账由人把关**：AI 只能提出冻结候选，确认与正式写入口在代码级不下发给模型；人确认后经领域规则校验与同库事务落账，外部异步任务显示编号 / 同步中 / 回执核验，全程留痕。

它不是通用 Agent/Chat 框架，也不是低代码搭建平台：领域团队只写四样东西——`manifest.json`（声明）、`backend.py`（业务规则）、`web/*.jsx`（页面）、`migrations/`（领域表），底座托管交互宿主、身份会话、人工确认事务、数据库迁移与外部任务机制。

两个合成示例场景开箱可跑：**资料复核**（`review_lab`）与**渠道报价**（`pricing_lab`），含种子数据、演示脚本与浏览器验证夹具，完整演示「AI 候选 → 人工确认 → 领域规则校验 → 正式落账 → 页面回读 → 外部异步任务 → 回执核验」闭环。默认配置全部指向本机模型协议替身、本机外部服务替身与本机 PostgreSQL，**不需要任何真实模型密钥即可完整体验**。

![确认闭环示意动画（合成场景，非真实运行录屏）](docs/artifacts/confirm-loop.gif)

*机制示意动画（合成场景，非真实运行录屏）；[静态版闭环图](docs/artifacts/confirm-loop.svg)。*

### 界面一览（默认合成场景真实截图）

| 资料复核 · 资料列表 + 共享 Chat | 渠道报价 · 报价看板 + 共享 Chat |
|---|---|
| ![资料复核列表页](docs/artifacts/screenshot-review-list.png) | ![渠道报价看板页](docs/artifacts/screenshot-pricing-board.png) |

**AI 候选与人工确认门**（右侧待确认候选卡：差异预览 / 影响说明 / 依据 / 确认保存 · 修改建议 · 不采用；左侧正式值仍为 10%，页面草稿 18% 未写入正式数据）：

![AI 候选与人工确认门](docs/artifacts/screenshot-confirm-candidate.png)

*以上均为本机默认合成环境的真实运行截图，仅含合成数据，不含任何真实企业或个人信息。*

---

## 为什么值得关注

**对业务方 / 最终用户**（五个痛点 → 五个机制）：

| 痛点 | 机制 |
|---|---|
| AI 只会聊天，结果要人肉搬运 | 围绕当前场景就地形成业务动作，回到业务页面沉淀 |
| 不敢让 AI 碰正式账 | 写入权攥在人手里：冻结候选 + 人工确认门是代码级硬门 |
| 建议不懂行、越界 | AI 与页面遵守同一套领域规则，越界候选就地拦截并给出理由 |
| 看不懂、不敢担责 | 候选四段（差异 / 影响 / 依据 / 操作）+ 全程台账 |
| 异步任务黑箱 | 状态措辞诚实：编号 / 同步中 / 回执核验，不把「已受理」冒充「已完成」 |

详见 [业务方场景故事与采纳说明](docs/scenario-story.md)。

**对开发与二次开发团队**：

- **四步接入**：清单声明 + 后端实现 + 页面 JSX + 领域迁移；公共核心零领域分支，有测试守护；
- **装配期强校验**：契约版本、入口越界、错绑库拒绝启动、非法声明直接拒绝；
- **硬门有代码级证据**：`backend/foundation/instance.py` 的 `SceneContext.capabilities()` 与 `GET /api/scenes/{scene_id}/capabilities` 中，`excluded` 恒含 `confirm_action`、`reject_action`、`direct_formal_write`；`backend/foundation/actions.py` 的 `ControlledSession` 禁用提交句柄，提交边界只在公共层；
- **状态机可核验**：`backend/foundation/external.py` 的六态外部调用（`prepared / submitting / accepted / succeeded / failed / needs_review`），先落发送意图再发网络，重启不自动重发，按原任务编号 / 原请求身份查回，回执需适配器与领域双重核验；
- **测试即证据**：[可验证承诺 ↔ 测试对照表](docs/verifiable-claims.md) 把关键不变量逐条对应到测试文件。

---

## 快速开始

环境要求：Docker、Python `>=3.13,<3.15`（uv 锁定安装）、Node `^20.19 || >=22.12`（npm 锁定安装）。**不需要任何真实模型密钥**——默认装配使用本机确定性模型协议替身与本机外部服务替身。

两条命令即可跑通两个场景实例：

```bash
tools/bootstrap.sh   # 创建隔离 PostgreSQL 16 容器 + 锁定安装 Python/Node 依赖（失败即中止）
tools/dev-up.sh      # 建库 → 迁移 → 构建前端 → 启动两个场景实例与两个本机替身
```

启动后访问：

- **资料复核**（`review_lab`）：http://127.0.0.1:15201
- **渠道报价**（`pricing_lab`）：http://127.0.0.1:15202

`tools/bootstrap.sh` 默认在 `127.0.0.1:55441` 创建带管理标签的本机隔离容器，并自动生成 `config/dev.env`（本机合成默认值）；需要自定义端口或指向已有隔离服务时见 [安装与维护](docs/install-maintenance.md) §3。停止用 `tools/dev-down.sh`（加 `--drop-databases` 可同时删库）。

随后：

- 走一遍 [一天的工作：端到端演示脚本](docs/demo-day-in-life.md)（全替身闭环）；
- 按 [运行与复测说明](docs/runbook.md) 运行后端测试套件与前端构建检查；
- 开发自己的领域包：[领域接入指南](docs/domain-onboarding.md)（附 [接入练习 S02](docs/onboarding-exercise-s02.md)、[接入练习 S08](docs/onboarding-exercise-s08.md)）。

> 登录端点是表单编码，不是 JSON；合成账号见 `config/dev.env.example`（仅本机合成口令，非生产凭据）。

---

## 文档地图

| 文档 | 内容 |
|---|---|
| [业务方场景故事与采纳说明](docs/scenario-story.md) | 给非技术读者的场景与工作模式说明 |
| [可验证承诺 ↔ 测试对照](docs/verifiable-claims.md) | 关键机制不变量与对应测试文件 |
| [公共接入契约](docs/contract.md) | 清单字段、运行上下文、外部服务、受限写辅助、动作状态机、页面对象绑定、公共接口摘要 |
| [领域接入指南](docs/domain-onboarding.md) | 领域包结构、装配检查、页面组件、行级 AI、参考实现 |
| [公共与领域职责](docs/responsibilities.md) | 底座与领域包的职责边界 |
| [安装与维护](docs/install-maintenance.md) | 安装、模型资源接入、升级、备份恢复、维护 |
| [运行与复测说明](docs/runbook.md) | 环境与验证操作入口 |
| [一天的工作：演示脚本](docs/demo-day-in-life.md) | 端到端演示 |
| [依赖与许可清单](docs/dependencies-licenses.md) | 依赖版本 / 来源 / 许可与义务标注（[机器可读版](docs/licenses-inventory.json)） |
| [文档索引](docs/README.md) | 全部文档入口 |
| [发布溯源清单](RELEASE-PROVENANCE.md) | 本仓库与封板冻结归档的逐项差异 |

> 语言范围：中英 README 与核心入口同步；`docs/` 下的详细文档目前以中文为主，英文文档翻译欢迎贡献。

---

## 验证状态（如实表述）

- 后端 **494 项自动化测试**（确认事务、隔离与授权、外部任务、备份恢复、升级幂等、对象绑定等）；封板版本在独立隔离环境按安装文档字面步骤完成 **8/8 项验收**（安装 → 运行 → 多用户隔离 → 确认事务 → 外部任务 → 备份恢复 → 升级路径 → 对象绑定）。
- 前端与端到端流程经真实浏览器（Playwright 夹具 `tools/browser-step*.js`，共 60 个）验证。
- **有限真实模型样本验证**（合成数据、合成账号、OpenAI chat completions 兼容协议，开发库内部提交 `7d8f279` / `ab66a99`）；其中报价样本有一处自相矛盾，不能认定全文逐项一致。**单次 / 有限样本不构成对任何模型普遍表现的承诺**。默认装配使用本机确定性模型协议替身。
- **未覆盖**：真实业务系统对接、生产部署、高并发规模、多租户、SSO / 复杂组织权限。本版本定位是**作为基础底座进行新领域项目开发使用**，不是生产环境开箱即用。

---

## 边界与可能方向

- 不是通用 Agent/Chat 框架，不是低代码搭建平台；「统一契约」不等于任意实现自动即插即用，领域场景按契约接入。
- 数据库仅支持 PostgreSQL；不含多租户 / 复杂组织权限 / SSO、知识库 / RAG、可视化编排、Excel/CSV 专用导入。
- 契约 `foundation/1.0-draft` 仍为草案，接口可能在后续版本迭代；页面观感仍在打磨，第一版有意取舍是**机制正确优先于观感打磨**。
- **可能方向（非 roadmap 承诺）**：把治理层进一步解耦，便于嵌入既有业务系统；更丰富的场景案例与页面设计。

---

## 许可与溯源

本项目采用 [Apache-2.0](LICENSE)。第三方依赖均在使用者安装时经锁文件安装，完整依赖许可清单与义务标注见 [docs/dependencies-licenses.md](docs/dependencies-licenses.md)；其中 psycopg 的 LGPL 商业分发形态复核仍列为**未解决项**，正式法律意见请另行确认。

**部署注记**：`backend/foundation/identity.py` 中 `reset_password_token_secret` / `verification_token_secret` 为占位合成值 `"local-synthetic-unused"`（对应流程未启用）。**真实部署前须以环境变量覆盖并启用相应流程**。`VERSION.txt` 中的 `source_commit` 指向私有开发库，公开不可解析，仅作诚实溯源。

本仓库 = 封板冻结归档（`cf-product-689ecdf3f5e5.tar.gz`，Release 资产 SHA256 `b2610511d81079d9e1e833df7598e81ddeb060099db16ee8608f6a687d61deae`；原封板 SHA256 `41a113625c293bd8efea8fc07d051f626c363137c415339c57eac52c75d8d8ae`）＋ 逐项列明的发布工程增量，详见 [RELEASE-PROVENANCE.md](RELEASE-PROVENANCE.md)。安全漏洞（尤其是绕过确认门的方式）请按 [SECURITY.md](SECURITY.md) 私下报告。

---

## 参与与反馈

- 使用问答、领域包接入与场景讨论：[Discussions](https://github.com/baoyitd/coscene-workbench/discussions)
- 缺陷报告与机制提案：[Issues](https://github.com/baoyitd/coscene-workbench/issues/new/choose)
- 贡献前请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)；安全漏洞请按 [SECURITY.md](SECURITY.md) 私下报告，勿公开提交 Issue。
