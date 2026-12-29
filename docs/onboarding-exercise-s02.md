# 接入练习记录（CF-WO-002 / W03）：新增无对象页面与只读代码场景

状态：本机合成环境的实际执行记录，不是效率或即插即用声明。契约版本
`foundation/1.0-draft`（草案），领域包 `review_lab 0.1.0`。

## 任务

按[领域接入指南](domain-onboarding.md)为 `review_lab` 新增一个**无对象页面**
（资料概览）和一个**只读代码场景**（概览摘要），完成登记、页面直接调用与
相关测试，验证接入资料与实际代码一致、错误可定位。

## 实际阅读的路径

- `product/docs/domain-onboarding.md`（第 1–4 节：包结构、清单字段、后端入口、页面组件）
- `product/docs/contract.md`（接口摘要、SceneContext、动作状态）
- `backend/domains/review_lab/manifest.json`、`backend/domains/review_lab/backend.py`、
  `backend/domains/review_lab/web/List.jsx`（既有最小参照）
- `backend/foundation/contracts.py`（装配期检查）、`backend/foundation/instance.py`
  （受理与找回入口）、`backend/tests/test_page_direct.py`（调用样例）

## 所用版本

- 底座契约 `foundation/1.0-draft`；公共迁移 `p0001`→`p0002`（本单新增 `created_at`）
- `review_lab` 包版本 `0.1.0`（追加式清单变化，草案期不升号；策略见 contract.md
  「版本与升级」）；前端 `@assistant-ui/react 0.15.38`、React 19.3.1、Vite 8.4.0
  （`frontend/package-lock.json` 锁定）；Python 依赖 `backend/uv.lock` 锁定

## 执行步骤与结果

1. `manifest.json` 增加页面 `review_lab.overview`（`object_type: null`、路由
   `/overview`、入口 `web/Overview.jsx`）、场景 `review_lab.overview_digest`
   （`effect: read`、绑定概览页、声明步骤）、步骤 `review_lab.digest_documents`
   （`effect: read`）。
2. `backend.py` 实现 `digest_documents` 步骤（汇总资料/报告数量、不合规资料、
   平均评分）、`run` 的 `overview_digest` 分支与 `prepare` 的概览页分支
   （无对象、不收草稿、返回空事实）；登记进 `scene_ids` 与 `tools`。
3. 新增 `web/Overview.jsx`：经 `runScene` 发起场景、`PageActivity` 展示状态；
   前端 `tools/build-frontend.sh` 重建两个实例 bundle 成功。
4. 装配期校验：实例启动与 `load_domain` 通过（清单/代码一致性由契约检查把关）；
   反例由既有 `backend/tests/test_contract.py` 的装配拒绝用例覆盖（未注册页面、
   命名空间不符、无对象页面绑定候选场景等）。
5. 运行验证（真实 PostgreSQL）：
   - `backend/tests/test_page_direct.py::test_no_object_page_direct_run`：
     `POST /api/runs` 在概览页（无对象）运行 `overview_digest` → `succeeded`，
     结果含 2 份资料的汇总；`GET /api/pages/review_lab.overview/runs` 找回同一运行；
     同文件内另有携带对象/草稿被 422 拒绝的检查。命令与完整结果见
     `output/backend-tests.txt`（197 项全部通过）。
   - 真实浏览器：`tools/browser-step9-page-direct.js` D 段——概览页点击
     「资料概览摘要」页面操作按钮，页面展示只读结果（`output/browser/step9.json`
     26 项通过，含该段；CF-WO-011 起按钮区按"主要操作 + 更多页面操作"分组）。

## 命令

```bash
cd product
tools/build-frontend.sh
backend/.venv/bin/python -m pytest backend/tests/test_page_direct.py -q   # 15 项通过
tools/evidence.sh browser                                                # step9 含概览页段
```

## 结论与限制

- 按指南第 5 节的最短路径可以完成页面＋代码场景的登记、页面直接调用与测试；
  遇到的唯一既有文档缺口是「页面直接运行」入口在 S01 文档中不存在（本单已补入
  指南第 4/5 节与契约文档）。
- 本练习不声明 AI 开发效率、Token 节省或任意领域即插即用；仅证明本版本资料
  与实际代码一致、该合成任务可按资料完成。
