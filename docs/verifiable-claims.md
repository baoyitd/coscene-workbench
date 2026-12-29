# 可验证承诺 ↔ 测试对照

同景台对「机制正确」的承诺，每一条都对应可复跑的自动化测试或浏览器夹具。以下为 entry points；完整测试套件见 [运行与复测说明](runbook.md)。

| # | 可验证承诺 | 实现位置 | 对应测试 |
|---|---|---|---|
| 1 | 模型 / 场景侧拿不到确认与正式写入口（`excluded` 恒含 `confirm_action`、`reject_action`、`direct_formal_write`） | `backend/foundation/instance.py`（`SceneContext.capabilities` 与 `GET /api/scenes/{scene_id}/capabilities`） | [`test_contract.py`](../backend/tests/test_contract.py)、[`test_pages_scenes.py`](../backend/tests/test_pages_scenes.py) |
| 2 | 未确认候选绝不写正式数据；确认后按候选回读 | `backend/foundation/actions.py`、`ControlledSession` | [`test_confirmation.py::test_unconfirmed_does_not_write_and_confirm_saves`](../backend/tests/test_confirmation.py) |
| 3 | 候选确认后不可被 AI 改写；伪造字段、覆盖 payload 被拒 | `backend/foundation/actions.py` | [`test_confirmation.py::test_confirm_rejects_candidate_override_and_fake_fields`](../backend/tests/test_confirmation.py) |
| 4 | 并发重复确认只产生一次业务效果；相反决策、竞争版本明确冲突 | `backend/foundation/actions.py` | [`test_confirmation.py`](../backend/tests/test_confirmation.py)（`test_concurrent_duplicate_confirm_single_effect`、`test_opposite_decision_conflicts`、`test_two_actions_competing_same_version`） |
| 5 | 页面事实变化后旧候选变 `stale`，不覆盖新事实；领域校验失败不留部分写入 | `backend/foundation/actions.py`、领域 `apply` | [`test_confirmation.py`](../backend/tests/test_confirmation.py)（`test_page_change_makes_old_candidate_stale`、`test_domain_validation_failure_not_partial`） |
| 6 | 错绑库、包版本不一致、契约不兼容、重复标识、非法声明在装配期拒绝 | `backend/foundation/instance.py`、`migrator.py` | [`test_assembly_isolation.py`](../backend/tests/test_assembly_isolation.py)、[`test_contract.py`](../backend/tests/test_contract.py) |
| 7 | 公共核心零领域业务字段分支 | `backend/foundation/` | [`test_contract.py::test_core_has_no_domain_branches`](../backend/tests/test_contract.py) |
| 8 | 外部异步任务先落发送意图再发网络；查询故障保留原编号、不重新提交 | `backend/foundation/external.py`（六态状态机） | [`test_external_async.py`](../backend/tests/test_external_async.py)、[`test_external_process.py`](../backend/tests/test_external_process.py) |
| 9 | 异步回执经领域语义核验；目标已过期或远端未收到不冒充完成 | `backend/foundation/external.py`、领域 `external_handlers` | [`test_external_async.py`](../backend/tests/test_external_async.py)（`test_async_result_stale_target_does_not_overwrite`、`test_async_uncertain_then_remote_confirms_never_received`） |
| 10 | 来源撤权即遮蔽历史与派生候选，按人按实例隔离 | `backend/foundation/data.py`、`instance.py` | [`test_history_access.py`](../backend/tests/test_history_access.py)、[`test_identity_sessions.py`](../backend/tests/test_identity_sessions.py) |
| 11 | 受限写辅助只执行声明范围内参数化单行写入，不开放任意表/列/SQL | `backend/foundation/data.py`（`WriteScope`） | [`test_data_write_assist.py`](../backend/tests/test_data_write_assist.py) |
| 12 | 普通页面直存与 AI 确认保存共用同一套领域规则 | `backend/foundation/routing.py`、领域 `backend.py` | [`test_page_direct.py`](../backend/tests/test_page_direct.py)、[`test_data_write_assist.py`](../backend/tests/test_data_write_assist.py) |

> 浏览器侧端到端闭环另由 60 个 Playwright 夹具（`tools/browser-step*.js`）与 `tools/browser-evidence*.sh` 覆盖；复跑方式见 [runbook.md](runbook.md)。
