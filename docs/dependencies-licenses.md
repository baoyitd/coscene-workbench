# 依赖与许可清单（CF-WO-008）

与拟交付物一致的后端、前端（含构建产物所打包组件）依赖版本、来源与许可。
来源：后端 `backend/uv.lock`（默认官方 PyPI 索引锁定安装，本次实测
`uv sync --frozen`，Python 3.13.13 venv）；前端 `frontend/package-lock.json`
（`npm ci`，Node v22.22.0）。安装来源可按组织镜像替换，但须以相同锁文件
核验版本与哈希后另行记录。本清单是工程核验记录，**不是法律意见**；
许可文本以各包随附 LICENSE/NOTICE 文件为准。

分发方式：**全部第三方依赖都由使用方在安装时经锁文件安装**（后端 `uv sync
--frozen`、前端 `npm ci` 后本地构建 bundle）；交付包只包含本项目源码、锁文件、
配置模板与文档，不内嵌第三方二进制或源码。前端构建产物（安装时本地生成）
会把 npm 依赖编译进 bundle——涉及这些组件的分发义务见下表及其许可文件。
若将来改为随包分发编译产物或依赖目录，须重新核验相应义务。

## 需要注意的项目（工程判断；正式法律意见请另行确认）

| 项目 | 版本 | 许可 | 注意点 |
|---|---|---|---|
| psycopg / psycopg-binary / psycopg-pool | 3.3.9 / 3.3.9 / 3.3.3 | LGPL-3.0-only | 数据库驱动。以动态库/可导入包形式被使用方安装；本项目未修改其源码。`psycopg-binary` 内嵌 libpq（PostgreSQL License，宽松）。LGPL 对商业分发的影响须按实际分发形态复核，列为**未解决项，正式法律意见请另行确认** |
| certifi | 2026.11.20 | MPL-2.0 | 弱 copyleft；按文件级义务处理（未修改其文件） |
| lightningcss / lightningcss-darwin-arm64 | 1.33.0 | MPL-2.0 | Vite 构建链；仅构建期使用（其原生二进制**会**随使用方环境安装，不进交付包） |
| meteorjson | 3.13.0 | MPL-2.0 AND (Apache-2.0 OR MIT) | 弱 copyleft（未修改）；AND 表示同时适用两组条款 |
| sniffio | 1.3.1 | MIT OR Apache-2.0 | 双许可**任选其一**（OR），清单与机器清单均已如实标注 |
| regex | 2026.12.10 | Apache-2.0 AND CNRI-Python | 双许可条款同时适用，按文本核验 |
| fastapi-users / fastapi-users-db-sqlalchemy / pwdlib | 15.0.5 / 7.0.0 / 0.3.0 | MIT（元数据无许可字段，按随包 LICENSE 文件文本认定） | 元数据缺 License-Expression/License 字段；已核对随包文本为 MIT |
| tiktoken | 0.14.0 | 按随包许可证文本（元数据 License 为完整 MIT 文本） | 元数据 License 字段即完整许可证文本 |

未发现 GPL（非 LGPL）或 SSPL/AGPL 类组件。3 个前端包没有随包 LICENSE 文件
（见下节如实标记）；其余组件均有随包 LICENSE 文件佐证（元数据缺失项按文件）。

CF-WO-011（产品界面与自然协作）未新增任何第三方依赖（后端沿用既有
LangChain/LangGraph/tiktoken，前端沿用 React/Assistant UI/Vite，锁文件不变）；
界面图标为项目自绘内联 SVG，字体使用用户系统字体栈（PingFang SC/Noto Sans SC/
Microsoft YaHei/system-ui 回退），不引入外部图标库、字体文件或运行时外链资产。

## 许可文件定位（交付包接收者可核验）

机器可读清单**随包提供**：[`licenses-inventory.json`](licenses-inventory.json)
（含每个包随附 LICENSE/COPYING/NOTICE/THIRD-PARTY-LICENSE 文件的相对路径）。
许可标签依据按序：**License-Expression 元数据 → License 元数据字段 →
随包许可证文本（元数据无字段时按文件文本认定并注明）→ Classifier 或
“待核对（证据不足，未认定）”如实标记**——不以“无 License-Expression”直接
认定 MIT，双许可按 OR/AND 如实表达。定位约定（相对包根 `product/`）：

- 后端：`uv sync --frozen` 后，`backend/.venv/lib/python3.13/site-packages/<分发名>-<版本>.dist-info/licenses/`（清单按本轮安装产物逐项记录实际相对路径）；
- 前端：`npm ci` 后，`frontend/node_modules/<包>/LICENSE*`（清单逐项记录实际相对路径；`rolldown` 另附 `THIRD-PARTY-LICENSE` 已定位）。

扫描结果（本轮实际安装产物，2026-12-18 复核修正）：后端 77 个第三方包
**全部**有随包许可文件；前端 110 个包中 107 个有随包许可文件，**3 个没有
随包 LICENSE 文件**（`@rolldown/binding-darwin-arm64`、`react-remove-scroll-bar`、
`use-composed-ref`——其 package.json 的 license 字段为 MIT，许可文本需按包仓库
获取；如实标记，不以空记录声称已定位）。

## 后端依赖（Python，77 个第三方 + 本项目自身 `cf-product-backend` 未列；直接依赖标注）

| 包 | 版本 | 直接/传递 | 许可 |
|---|---|---|---|
| alembic | 1.16.5 | 直接 | MIT |
| annotated-doc | 0.0.7 | 传递 | MIT |
| annotated-types | 0.8.0 | 传递 | MIT |
| anyio | 4.16.0 | 传递 | MIT |
| argon2-cffi | 25.1.0 | 传递 | MIT |
| argon2-cffi-bindings | 26.2.0 | 传递 | MIT |
| bcrypt | 5.1.0 | 传递 | Apache-2.0 |
| certifi | 2026.11.20 | 传递 | MPL-2.0 |
| cffi | 2.1.1 | 传递 | MIT-0 |
| charset-normalizer | 3.5.3 | 传递 | MIT |
| click | 8.5.1 | 传递 | BSD-3-Clause |
| cryptography | 51.0.1 | 传递 | Apache-2.0 OR BSD-3-Clause |
| distro | 1.9.0 | 传递 | Apache License, Version 2.0 |
| dnspython | 2.9.2 | 传递 | ISC |
| email-validator | 2.3.0 | 传递 | Unlicense |
| fastapi | 0.165.0 | 直接 | MIT |
| fastapi-users | 15.0.5 | 直接 | MIT（元数据无许可字段，按随包 LICENSE 文件文本） |
| fastapi-users-db-sqlalchemy | 7.0.0 | 传递 | MIT（元数据无许可字段，按随包 LICENSE 文件文本） |
| greenlet | 3.5.6 | 传递 | MIT AND PSF-2.0 |
| h11 | 0.16.0 | 传递 | MIT |
| httpcore | 1.0.9 | 传递 | BSD-3-Clause |
| httpcore2 | 2.18.1 | 传递 | BSD-3-Clause |
| httpx | 0.29.0 | 直接 | BSD-3-Clause |
| httpx2 | 2.18.1 | 传递 | BSD-3-Clause |
| idna | 3.21 | 传递 | BSD-3-Clause |
| iniconfig | 2.3.1 | 传递 | MIT |
| jiter | 0.19.0 | 传递 | MIT |
| jsonpatch | 1.48 | 传递 | BSD-3-Clause |
| jsonpointer | 3.12 | 传递 | BSD-3-Clause |
| langchain | 1.6.0 | 直接 | MIT |
| langchain-core | 1.9.4 | 直接 | MIT |
| langchain-openai | 1.8.10 | 直接 | MIT |
| langchain-protocol | 0.0.22 | 传递 | MIT |
| langgraph | 1.3.3 | 直接 | MIT |
| langgraph-checkpoint | 4.3.2 | 传递 | MIT |
| langgraph-prebuilt | 1.1.3 | 传递 | MIT |
| langgraph-sdk | 0.4.17 | 传递 | MIT |
| langsmith | 0.16.12 | 传递 | MIT |
| makefun | 1.16.0 | 传递 | BSD 3-Clause |
| Mako | 1.4.3 | 传递 | MIT |
| MarkupSafe | 3.0.4 | 传递 | BSD-3-Clause |
| meteorjson | 3.13.0 | 传递 | MPL-2.0 AND (Apache-2.0 OR MIT) |
| openai | 3.69.1 | 传递 | Apache-2.0 |
| opentelemetry-api | 1.45.3 | 传递 | Apache-2.0 |
| ormsgpack | 1.13.1 | 传递 | Apache-2.0 OR MIT |
| packaging | 26.4 | 传递 | Apache-2.0 OR BSD-2-Clause |
| pluggy | 1.7.0 | 传递 | MIT |
| psycopg | 3.3.9 | 直接 | LGPL-3.0-only |
| psycopg-binary | 3.3.9 | 传递 | LGPL-3.0-only |
| psycopg-pool | 3.3.3 | 传递 | LGPL-3.0-only |
| pwdlib | 0.3.0 | 传递 | MIT（元数据无许可字段，按随包 LICENSE 文件文本） |
| pycparser | 3.12 | 传递 | BSD-3-Clause |
| pydantic | 2.14.4 | 直接 | MIT |
| pydantic_core | 2.50.5 | 传递 | MIT |
| Pygments | 2.21.0 | 传递 | BSD-2-Clause |
| PyJWT | 2.15.1 | 传递 | MIT |
| pytest | 9.2.0 | 直接 | MIT |
| pytest-asyncio | 1.5.0 | 直接 | Apache-2.0 |
| python-multipart | 0.0.34 | 传递 | Apache-2.0 |
| PyYAML | 6.0.4 | 传递 | MIT |
| regex | 2026.12.10 | 传递 | Apache-2.0 AND CNRI-Python |
| requests | 2.34.2 | 传递 | Apache-2.0 |
| requests-toolbelt | 1.0.0 | 传递 | Apache 2.0 |
| sniffio | 1.3.1 | 传递 | MIT OR Apache-2.0 |
| SQLAlchemy | 2.0.58 | 直接 | MIT |
| starlette | 1.10.0 | 传递 | BSD-3-Clause |
| tenacity | 9.2.1 | 传递 | Apache-2.0 |
| tiktoken | 0.14.0 | 传递 | 按随包许可证文本（元数据 License 为完整文本） |
| truststore | 0.10.5 | 传递 | MIT |
| typing-inspection | 0.4.5 | 传递 | MIT |
| typing_extensions | 4.16.0 | 传递 | PSF-2.0 |
| urllib3 | 2.8.0 | 传递 | MIT |
| uuid_utils | 0.20.0 | 传递 | BSD-3-Clause |
| uvicorn | 0.55.0 | 直接 | BSD-3-Clause |
| websockets | 17.4 | 传递 | BSD-3-Clause |
| xxhash | 4.1.0 | 传递 | BSD-2-Clause |
| zstandard | 0.26.0 | 传递 | BSD-3-Clause |

## 前端依赖（npm，110 个；构建产物所打包组件包含其中运行时依赖）

| 包 | 版本 | 直接/传递 | 许可 |
|---|---|---|---|
| @assistant-ui/core | 0.3.38 | 传递 | MIT |
| @assistant-ui/react | 0.15.38 | 直接 | MIT |
| @assistant-ui/store | 0.3.25 | 传递 | MIT |
| @assistant-ui/tap | 0.9.27 | 传递 | MIT |
| @babel/runtime | 7.29.17 | 传递 | MIT |
| @floating-ui/core | 1.8.0 | 传递 | MIT |
| @floating-ui/dom | 1.8.0 | 传递 | MIT |
| @floating-ui/react-dom | 2.1.9 | 传递 | MIT |
| @floating-ui/utils | 0.2.12 | 传递 | MIT |
| @oxc-project/types | 0.160.0 | 传递 | MIT |
| @radix-ui/number | 1.1.3 | 传递 | MIT |
| @radix-ui/primitive | 1.2.0 | 传递 | MIT |
| @radix-ui/react-accessible-icon | 1.2.0 | 传递 | MIT |
| @radix-ui/react-accordion | 1.3.1 | 传递 | MIT |
| @radix-ui/react-alert-dialog | 1.2.1 | 传递 | MIT |
| @radix-ui/react-arrow | 1.1.17 | 传递 | MIT |
| @radix-ui/react-aspect-ratio | 1.2.0 | 传递 | MIT |
| @radix-ui/react-avatar | 1.3.1 | 传递 | MIT |
| @radix-ui/react-checkbox | 1.4.1 | 传递 | MIT |
| @radix-ui/react-collapsible | 1.2.1 | 传递 | MIT |
| @radix-ui/react-collection | 1.2.0 | 传递 | MIT |
| @radix-ui/react-compose-refs | 1.1.5 | 传递 | MIT |
| @radix-ui/react-context | 1.3.0 | 传递 | MIT |
| @radix-ui/react-context-menu | 2.4.1 | 传递 | MIT |
| @radix-ui/react-dialog | 1.3.1 | 传递 | MIT |
| @radix-ui/react-direction | 1.2.0 | 传递 | MIT |
| @radix-ui/react-dismissable-layer | 1.2.1 | 传递 | MIT |
| @radix-ui/react-dropdown-menu | 2.2.1 | 传递 | MIT |
| @radix-ui/react-focus-guards | 1.2.0 | 传递 | MIT |
| @radix-ui/react-focus-scope | 1.3.1 | 传递 | MIT |
| @radix-ui/react-form | 0.3.0 | 传递 | MIT |
| @radix-ui/react-hover-card | 1.2.1 | 传递 | MIT |
| @radix-ui/react-id | 1.1.4 | 传递 | MIT |
| @radix-ui/react-label | 2.1.17 | 传递 | MIT |
| @radix-ui/react-menu | 2.2.1 | 传递 | MIT |
| @radix-ui/react-menubar | 1.2.1 | 传递 | MIT |
| @radix-ui/react-navigation-menu | 1.4.1 | 传递 | MIT |
| @radix-ui/react-one-time-password-field | 0.2.1 | 传递 | MIT |
| @radix-ui/react-password-toggle-field | 0.2.1 | 传递 | MIT |
| @radix-ui/react-popover | 1.3.1 | 传递 | MIT |
| @radix-ui/react-popper | 1.4.0 | 传递 | MIT |
| @radix-ui/react-portal | 1.2.0 | 传递 | MIT |
| @radix-ui/react-presence | 1.1.11 | 传递 | MIT |
| @radix-ui/react-primitive | 2.2.0 | 传递 | MIT |
| @radix-ui/react-progress | 1.2.1 | 传递 | MIT |
| @radix-ui/react-radio-group | 1.5.1 | 传递 | MIT |
| @radix-ui/react-roving-focus | 1.2.1 | 传递 | MIT |
| @radix-ui/react-scroll-area | 1.4.0 | 传递 | MIT |
| @radix-ui/react-select | 2.4.1 | 传递 | MIT |
| @radix-ui/react-separator | 1.2.0 | 传递 | MIT |
| @radix-ui/react-slider | 1.6.1 | 传递 | MIT |
| @radix-ui/react-slot | 1.5.0 | 传递 | MIT |
| @radix-ui/react-switch | 1.4.1 | 传递 | MIT |
| @radix-ui/react-tabs | 1.2.1 | 传递 | MIT |
| @radix-ui/react-toast | 1.3.1 | 传递 | MIT |
| @radix-ui/react-toggle | 1.2.1 | 传递 | MIT |
| @radix-ui/react-toggle-group | 1.2.1 | 传递 | MIT |
| @radix-ui/react-toolbar | 1.2.1 | 传递 | MIT |
| @radix-ui/react-tooltip | 1.4.1 | 传递 | MIT |
| @radix-ui/react-use-callback-ref | 1.1.5 | 传递 | MIT |
| @radix-ui/react-use-controllable-state | 1.3.0 | 传递 | MIT |
| @radix-ui/react-use-effect-event | 0.0.5 | 传递 | MIT |
| @radix-ui/react-use-escape-keydown | 1.1.6 | 传递 | MIT |
| @radix-ui/react-use-is-hydrated | 0.1.3 | 传递 | MIT |
| @radix-ui/react-use-layout-effect | 1.1.4 | 传递 | MIT |
| @radix-ui/react-use-previous | 1.1.4 | 传递 | MIT |
| @radix-ui/react-use-rect | 1.1.4 | 传递 | MIT |
| @radix-ui/react-use-size | 1.1.5 | 传递 | MIT |
| @radix-ui/react-visually-hidden | 1.2.13 | 传递 | MIT |
| @radix-ui/rect | 1.1.3 | 传递 | MIT |
| @rolldown/binding-darwin-arm64 | 1.3.4 | 传递 | MIT |
| @rolldown/pluginutils | 1.1.1 | 传递 | MIT |
| @standard-schema/spec | 1.1.0 | 传递 | MIT |
| @types/json-schema | 7.0.15 | 传递 | MIT |
| aria-hidden | 1.2.6 | 传递 | MIT |
| assistant-cloud | 0.2.13 | 传递 | MIT |
| assistant-stream | 0.3.59 | 传递 | MIT |
| detect-libc | 2.1.2 | 传递 | Apache-2.0 |
| detect-node-es | 1.1.0 | 传递 | MIT |
| fdir | 6.5.0 | 传递 | MIT |
| fsevents | 2.3.3 | 传递 | MIT |
| get-nonce | 1.0.1 | 传递 | MIT |
| lightningcss | 1.33.0 | 传递 | MPL-2.0 |
| lightningcss-darwin-arm64 | 1.33.0 | 传递 | MPL-2.0 |
| nanoid | 6.0.2 | 传递 | MIT |
| picocolors | 1.1.1 | 传递 | ISC |
| picomatch | 4.0.7 | 传递 | MIT |
| postcss | 8.5.34 | 传递 | MIT |
| radix-ui | 1.8.1 | 传递 | MIT |
| react | 19.3.1 | 直接 | MIT |
| react-dom | 19.3.1 | 直接 | MIT |
| react-remove-scroll | 2.7.2 | 传递 | MIT |
| react-remove-scroll-bar | 2.3.8 | 传递 | MIT |
| react-style-singleton | 2.2.3 | 传递 | MIT |
| react-textarea-autosize | 8.5.9 | 传递 | MIT |
| rolldown | 1.3.4 | 传递 | MIT |
| safe-content-frame | 0.0.34 | 传递 | MIT |
| scheduler | 0.28.0 | 传递 | MIT |
| secure-json-parse | 4.1.1 | 传递 | BSD-3-Clause |
| source-map-js | 1.3.0 | 传递 | BSD-3-Clause |
| tinyglobby | 0.2.17 | 传递 | MIT |
| tslib | 2.9.1 | 传递 | 0BSD |
| use-callback-ref | 1.3.3 | 传递 | MIT |
| use-composed-ref | 1.4.0 | 传递 | MIT |
| use-isomorphic-layout-effect | 1.2.1 | 传递 | MIT |
| use-latest | 1.3.0 | 传递 | MIT |
| use-sidecar | 1.1.3 | 传递 | MIT |
| vite | 8.4.0 | 直接 | MIT |
| zod | 4.6.7 | 传递 | MIT |
| zustand | 5.1.0 | 传递 | MIT |
