# CoScene Workbench · 同景台

[![CI](https://github.com/baoyitd/coscene-workbench/actions/workflows/ci.yml/badge.svg)](https://github.com/baoyitd/coscene-workbench/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/baoyitd/coscene-workbench)](https://github.com/baoyitd/coscene-workbench/releases)
[![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-blue.svg)](backend/pyproject.toml)
[![Node 20.19+ / 22.12+](https://img.shields.io/badge/node-20.19%2B%20%7C%2022.12%2B-green.svg)](frontend/package.json)

> **Others build the confirmation gate; we built what comes after it — atomic domain commits, drift protection, no resend on restart, and receipt verification — into a workbench foundation.**
>
> People and AI collaborate on the same business scenario with shared facts and context. AI proposes, humans decide, the system keeps the ledger, and statuses never lie.

[中文](README.md) · [Business scenario story](docs/scenario-story.md) · [Verifiable claims ↔ tests](docs/verifiable-claims.md) · [Release provenance](RELEASE-PROVENANCE.md)

> **I'm a business user / decision maker** → [Business scenario story](docs/scenario-story.md) · [A day in life: end-to-end demo](docs/demo-day-in-life.md)
>
> **I'm a developer / extension author** → [Quick start](#quick-start) · [Domain onboarding guide](docs/domain-onboarding.md) · [Verifiable claims ↔ tests](docs/verifiable-claims.md)

---

## What it is

**CoScene Workbench is a human–AI collaborative workbench foundation organized around a business scenario.** One foundation hosts multiple isolated scenario instances, each with its own professional business pages and a shared work assistant.

- **The unit of collaboration is the scenario, not a chat window or a page.** Business pages are visualizations and entry points of the scenario; multiple views (list / board / detail / analysis) share one set of business objects, rules, drafts, history and ledger.
- **People and AI work in the same context.** Users ask the assistant to query, analyze, simulate, or propose modifications against the current scenario, selected object and unsaved page draft. AI and pages obey the same domain rules.
- **Formal writes are human-gated.** AI can only produce a frozen candidate; confirm and formal-write capabilities are withheld from the model at the code level. After human confirmation, domain rules are validated and the write commits in the same database transaction. External async tasks show task ID / syncing / verified receipt, with a full audit trail.

It is not a generic Agent/Chat framework or a low-code builder. Domain teams write four things: `manifest.json` (declarations), `backend.py` (business rules), `web/*.jsx` (pages), and `migrations/` (domain tables). The foundation hosts the interaction shell, identity and sessions, human-confirmation transactions, database migrations, and external task mechanics.

Two synthetic example scenarios run out of the box: **document review** (`review_lab`) and **channel pricing** (`pricing_lab`), with seed data, a demo script and browser fixtures covering the full loop: *AI candidate → human confirmation → domain rule validation → formal commit → page readback → external async task → receipt verification*. All defaults point to local stand-ins and local PostgreSQL — **no real model API key is required**.

![Confirmation loop animation (synthetic mechanism illustration, not a live screen recording)](docs/artifacts/confirm-loop.gif)

*Mechanism illustration using synthetic data, not a live screen recording; [static diagram](docs/artifacts/confirm-loop.svg).*

### UI at a glance (real screenshots of the default synthetic scenarios)

| Document review · List + shared Chat | Channel pricing · Board + shared Chat |
|---|---|
| ![Document review list](docs/artifacts/screenshot-review-list.png) | ![Channel pricing board](docs/artifacts/screenshot-pricing-board.png) |

**AI candidate and human confirmation gate** (right-hand pending card: diff preview / impact / evidence / Confirm · Revise · Reject; the formal value on the left is still 10% while the page draft of 18% has not been written to formal data):

![AI candidate and confirmation gate](docs/artifacts/screenshot-confirm-candidate.png)

*All screenshots are real captures from the local default synthetic environment; they contain synthetic data only, with no real company or personal information.*

---

## Why it matters

**For business users** (five pain points → five mechanisms):

| Pain point | Mechanism |
|---|---|
| AI only chats; results are copied by hand | Actions are formed in place within the scenario and persist back to business pages |
| Afraid to let AI touch formal records | Write authority stays with humans: frozen candidate + code-level confirmation gate |
| Suggestions ignore domain rules | AI and pages share the same domain rules; out-of-bounds candidates are rejected with readable reasons |
| Hard to understand or justify | Four-part candidate card (diff / impact / basis / action) + full ledger |
| Async work is a black box | Honest statuses: task ID / syncing / verified receipt; "accepted" never impersonates "completed" |

See the [business scenario story](docs/scenario-story.md).

**For developers and second-party builders**:

- **Four-step onboarding**: manifest + backend + page JSX + domain migrations; zero domain branches in the core, guarded by tests;
- **Assembly-time validation**: contract version, entry boundaries, cross-instance database binding refusal, invalid declarations;
- **Code-level proof of the hard gate**: `backend/foundation/instance.py` (`SceneContext.capabilities` and `GET /api/scenes/{scene_id}/capabilities`) always excludes `confirm_action`, `reject_action`, `direct_formal_write`; `ControlledSession` in `backend/foundation/actions.py` forbids commit/rollback;
- **Verifiable state machine**: six external-call states in `backend/foundation/external.py` (`prepared / submitting / accepted / succeeded / failed / needs_review`), intent persisted before network send, no automatic resend on restart, lookup by original task ID / request identity, dual adapter + domain receipt verification;
- **Tests as evidence**: [verifiable claims ↔ tests](docs/verifiable-claims.md).

---

## Quick start

Requirements: Docker, Python `>=3.13,<3.15` (locked via `uv`), Node `^20.19 || >=22.12` (locked via `npm`). **No real model API key is required** — the default assembly uses local deterministic stand-ins for both the model protocol and external services.

Two commands bring up both scenario instances:

```bash
tools/bootstrap.sh   # Creates an isolated PostgreSQL 16 container + locked Python/Node install (aborts on failure)
tools/dev-up.sh      # Creates DBs → migrates → builds frontend → starts two instances and two local stand-ins
```

Then open:

- **Document review** (`review_lab`): http://127.0.0.1:15201
- **Channel pricing** (`pricing_lab`): http://127.0.0.1:15202

`tools/bootstrap.sh` creates a labeled local container on `127.0.0.1:55441` by default and generates `config/dev.env` with local synthetic defaults. To customize the port or point to an existing isolated service, see §3 of [Installation & Maintenance](docs/install-maintenance.md). Stop with `tools/dev-down.sh` (add `--drop-databases` to also drop the databases).

Next: run the [end-to-end demo script](docs/demo-day-in-life.md), the backend test suite per [Runbook](docs/runbook.md), or build your own domain package with the [Domain Onboarding Guide](docs/domain-onboarding.md).

> The login endpoint expects form-encoded data, not JSON. Synthetic accounts are in `config/dev.env.example` (local synthetic credentials only, not production credentials).

---

## Documentation map

| Document | Content |
|---|---|
| [Business scenario story](docs/scenario-story.md) | Non-technical introduction |
| [Verifiable claims ↔ tests](docs/verifiable-claims.md) | Key invariants mapped to tests |
| [Public contract](docs/contract.md) | Manifest, SceneContext, external services, constrained write helpers, action state machine, object binding |
| [Domain onboarding](docs/domain-onboarding.md) | Package structure, assembly checks, page components, row-level AI |
| [Core vs domain responsibilities](docs/responsibilities.md) | Boundary of foundation and domain packages |
| [Installation & maintenance](docs/install-maintenance.md) | Install, model resources, upgrade, backup/restore |
| [Runbook](docs/runbook.md) | Environment and verification entry points |
| [Demo day in life](docs/demo-day-in-life.md) | End-to-end demo script |
| [Dependency licenses](docs/dependencies-licenses.md) | Versions, sources, licenses and obligations ([machine-readable](docs/licenses-inventory.json)) |
| [Docs index](docs/README.md) | All documents |
| [Release provenance](RELEASE-PROVENANCE.md) | Differences from the sealed frozen archive |

> Language scope: Chinese and English READMEs and core entry points are synchronized; detailed docs under `docs/` are currently Chinese-first. English documentation translations are welcome.

---

## Verification status (as-is)

- **494 backend automated tests** (confirmation transactions, isolation and authorization, external tasks, backup/restore, upgrade idempotency, object binding). The sealed build passed **8/8 acceptance items** in an isolated clean environment following the installation doc literally.
- Frontend and end-to-end flows verified in a real browser (60 Playwright fixtures in `tools/browser-step*.js`).
- **Limited real-model sample verification** (synthetic data and accounts, OpenAI chat completions protocol; internal dev commits `7d8f279` / `ab66a99`). One pricing answer contained a self-contradiction and cannot be claimed fully consistent. **Single / limited samples do not generalize to any model's behavior.** Default assembly uses a local deterministic model stand-in.
- **Not covered**: real business system integration, production deployment, high-concurrency scale, multi-tenancy, SSO / complex organization permissions. This version is a foundation for developing new domain projects, not production-ready out of the box.

---

## Boundaries and possible directions

- Not a generic Agent/Chat framework or a low-code platform; a unified contract does not mean arbitrary implementations plug in automatically.
- PostgreSQL only; no multi-tenancy / SSO / complex org permissions, RAG, visual orchestration, or dedicated Excel/CSV import.
- Contract `foundation/1.0-draft` is a draft and may evolve; UI polish is still in progress — mechanism correctness over visual polish was an intentional V1 trade-off.
- **Possible directions (not roadmap commitments)**: further decoupling the governance layer for embedding into existing systems; richer scenario examples and page design.

---

## License and provenance

Licensed under [Apache-2.0](LICENSE). All third-party dependencies are installed by users via lockfiles; see [docs/dependencies-licenses.md](docs/dependencies-licenses.md). The LGPL commercial distribution review of psycopg remains an **open item**; obtain formal legal advice separately.

**Deployment note**: `reset_password_token_secret` / `verification_token_secret` in `backend/foundation/identity.py` are placeholder synthetic values (`"local-synthetic-unused"`); **override via environment variables and enable the corresponding flows before real deployment**. `source_commit` in `VERSION.txt` points to a private development repository and is not publicly resolvable; it is kept for honest provenance.

This repository = the sealed frozen archive (`cf-product-689ecdf3f5e5.tar.gz`, Release asset SHA256 `b2610511d81079d9e1e833df7598e81ddeb060099db16ee8608f6a687d61deae`; original sealed SHA256 `41a113625c293bd8efea8fc07d051f626c363137c415339c57eac52c75d8d8ae`) + enumerated release engineering increments, see [RELEASE-PROVENANCE.md](RELEASE-PROVENANCE.md). Report security issues (especially any way to bypass the confirmation gate) privately per [SECURITY.md](SECURITY.md).

---

## Contributing and feedback

- Questions, domain-package onboarding and scenario discussions: [Discussions](https://github.com/baoyitd/coscene-workbench/discussions)
- Bug reports and mechanism proposals: [Issues](https://github.com/baoyitd/coscene-workbench/issues/new/choose)
- Read [CONTRIBUTING.md](CONTRIBUTING.md) before contributing; report security vulnerabilities privately per [SECURITY.md](SECURITY.md) rather than opening a public issue.
