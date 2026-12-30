# Contributing to CoScene Workbench

Thanks for your interest in 同景台 / CoScene Workbench. This project is a foundation for human–AI collaborative workbenches organized around business scenarios, with a hard human-confirmation gate on formal data writes.

## Principles

1. **The confirmation gate is non-negotiable.** Never expose `confirm_action`, `reject_action`, or `direct_formal_write` to model/scene capabilities, and never move the commit boundary out of the foundation's controlled transaction.
2. **Honest statuses.** Never report `accepted` or `approved` as `succeeded`; never auto-resend an external call whose outcome is uncertain.
3. **Zero domain branches in the core.** Add domain logic in `backend/domains/<pkg>/`, not in `backend/foundation/`.
4. **Tests as evidence.** Any behavior change on confirmation, isolation, external calls, or migrations should come with a test.
5. **Honest verification claims.** Distinguish local stand-in tests from limited real-model samples; never generalize a single sample.

## Getting started

- Requirements: Python `>=3.13,<3.15` (uv), Node `^20.19 || >=22.12` (npm), PostgreSQL 16.
- Follow [docs/install-maintenance.md](docs/install-maintenance.md) §3 for locked installation and two-instance setup.
- Run tests per [docs/runbook.md](docs/runbook.md).

## Good first contributions

Issues marked `good first issue` are scoped for new contributors. Good starting points:

- Add a new synthetic domain package following [docs/domain-onboarding.md](docs/domain-onboarding.md).
- Improve documentation, examples, or browser fixtures. Help translating key `docs/` pages into English is especially welcome (`docs/` is currently Chinese-first while both READMEs are bilingual).
- Report (or fix, with tests) edge cases in idempotency, stale candidates, or restart recovery.

To claim one, comment on the issue and describe the verification you plan to run.

## Pull requests

- Fork the repo, create a focused branch, add tests for behavior changes, and describe the verification you actually ran.
- Do not include real credentials, real model endpoints, internal paths, or company identifiers.
- If your change touches the confirmation gate or external-call state machine, explain explicitly why it does not weaken the hard gate.

## License

By contributing, you agree that your contributions will be licensed under [Apache-2.0](LICENSE).
