# 接入练习记录（CF-WO-008 / W03）：为 pricing_lab 新增无对象页面与只读场景

状态：本机合成环境的实际执行记录，不是接入效率或即插即用声明。契约版本
`foundation/1.0-draft`（草案）；练习在**冻结归档安装出的副本**上进行
（与产品工作区分离），不是在产品仓库工作区直接修改。

## 任务

按最终版[领域接入指南](domain-onboarding.md)与[公共接入契约](contract.md)，
为 `pricing_lab` 新增一个**无对象页面**（规则概览）和一个**只读代码场景**
（规则概览摘要，含一个只读步骤），完成登记、装配检查、页面直接调用与
实际运行验证；领域继续拥有专业页面与规则。

## 实际阅读的路径

- `product/docs/domain-onboarding.md`（包结构、清单字段、后端对象、前端页面组件、
  §10 受限写辅助示例）
- `product/docs/contract.md`（装配期检查、SceneContext、动作状态、版本与升级）
- `backend/domains/pricing_lab/manifest.json`、`backend.py`、`web/Board.jsx`
  （既有无对象页面最小参照）、`backend/foundation/contracts.py`（装配期检查）

## 所用版本

- 交付包 `cf-product-689ecdf3f5e5`（源码 `689ecdf`，契约 `foundation/1.0-draft`；
  `pricing_lab 0.1.0`，草案期追加式清单变化不升号）
- 后端锁定依赖（`uv.lock`）；前端 `@assistant-ui/react 0.15.38`、React 19.3.1、
  Vite 8.4.0（`package-lock.json`）

## 实际修改的文件（安装副本内）

1. `backend/domains/pricing_lab/manifest.json`：新增页面 `pricing_lab.rules_overview`
   （`object_type: null`、路由 `/rules-overview`、入口 `web/RulesOverview.jsx`）、
   场景 `pricing_lab.rules_overview_digest`（`effect: read`、声明步骤）与步骤
   `pricing_lab.digest_rules`（`effect: read`）。
2. `backend/domains/pricing_lab/backend.py`：实现 `digest_rules` 步骤（汇总本人
   规则数与上下限，行权限与业务读取一致）、`run` 的 `rules_overview_digest`
   分支（`ctx.value` 只读返回，不产生候选）、`prepare` 的概览页分支
   （无对象、不收草稿）；登记进 `scene_ids` 与 `tools`。
3. 新增 `web/RulesOverview.jsx`（经 `runScene` 发起、`PageActivity` 展示）。

## 执行与结果（真实命令与输出）

```bash
# 装配期检查（清单/代码一致性）
.venv/bin/python -c "from foundation.contracts import load_domain; load_domain(...)"
# → [PASS] onboard-load-domain

tools/build-frontend.sh      # 两实例 bundle 重建成功
# 启动 pricing-lab 实例（端口 16012，独立隔离库），页面直接运行新场景：
curl -X POST /api/runs -d '{"scene_id": "pricing_lab.rules_overview_digest",
  "page": {"page_id": "pricing_lab.rules_overview"}, ...}'
GET /api/runs/{id}  → status=succeeded
GET /api/catalog    → 页面清单含 pricing_lab.rules_overview
```

证据（`product/output/cf-wo-008/install/onboarding-exercise.txt`）：

- 装配检查通过（清单与代码不一致会以具体原因拒绝装配——本次一次性通过）；
- `POST /api/runs` 在无对象页面运行新只读场景 → `succeeded`，结果
  「规则概览：本人 1 条折扣上限规则（上下限 30–30%）」（真实按库中本人
  规则数计算，与安装验证阶段创建的规则一致）；
- `GET /api/catalog` 返回的页面清单包含新页面；
- 前端 bundle 重建成功，页面可挂载（`GET /` 与挂载 id 一致）。

## 结论与边界

按文档可在既有合成领域上完成一个页面 + 一个只读场景的有限接入：步骤为
清单声明 → 后端实现 → 页面组件 → 构建 → 装配/运行验证，错误可定位
（装配期检查给出具体项目与原因）。本练习为单次执行记录，不构成接入效率
估算或任意领域即插即用的验证；propose 场景、写辅助与确认路径的接入
未在本次练习中新增（沿用既有示例）。
