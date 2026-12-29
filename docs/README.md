# 文档索引

**同景台 · CoScene Workbench** 是一套以「业务场景」为协作单元的人机协同工作台底座：人与 AI 在同一份事实与上下文里协同工作，每一次正式数据写入都经人工确认与领域规则校验后落账。

## 按读者入口

| 读者 | 推荐顺序 |
|---|---|
| 业务方 / 决策者 | [场景故事与采纳说明](scenario-story.md) → [一天的工作：演示脚本](demo-day-in-life.md) |
| 技术评估者 | [根 README](../README.md) → [可验证承诺 ↔ 测试对照](verifiable-claims.md) → [运行与复测说明](runbook.md) |
| 领域包开发者 | [领域接入指南](domain-onboarding.md) → [公共接入契约](contract.md) → [公共与领域职责](responsibilities.md) → [接入练习 S02](onboarding-exercise-s02.md) / [S08](onboarding-exercise-s08.md) |
| 运维与部署 | [安装与维护](install-maintenance.md) → [依赖与许可清单](dependencies-licenses.md) → [发布溯源清单](../RELEASE-PROVENANCE.md) |

## 全部文档

| 文档 | 内容 |
|---|---|
| [场景故事与采纳说明](scenario-story.md) | 业务视角的工作模式与五个痛点→五个机制 |
| [可验证承诺 ↔ 测试对照](verifiable-claims.md) | 关键不变量与对应测试文件 |
| [公共接入契约](contract.md) | 清单字段、运行上下文、外部服务接入、受限写辅助、动作状态机、页面直接运行与找回、对象绑定、公共接口摘要 |
| [领域接入指南](domain-onboarding.md) | 领域包结构、装配检查、页面组件、行级 AI、参考实现 |
| [公共与领域职责](responsibilities.md) | 公共核心与领域包的职责边界 |
| [安装与维护](install-maintenance.md) | 安装、模型资源接入、账号维护、升级、备份恢复、许可入口 |
| [运行与复测说明](runbook.md) | 环境、启动/停止/清理、自动化与浏览器夹具、合成账号与模型不可用处理 |
| [一天的工作：演示脚本](demo-day-in-life.md) | 端到端演示脚本 |
| [接入练习记录（S02）](onboarding-exercise-s02.md) | 新增无对象页面与只读代码场景的实际步骤与结果 |
| [接入练习记录（S08）](onboarding-exercise-s08.md) | 在归档安装副本上新增无对象页面与只读场景的练习 |
| [依赖与许可清单](dependencies-licenses.md) | 依赖版本 / 来源 / 许可、注意项与已知缺失（[机器可读版](licenses-inventory.json)） |

契约版本 `foundation/1.0-draft` 为草案；验证状态、样本边界与未覆盖项见 [根 README](../README.md) 的「验证状态」节。
