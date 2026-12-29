# Security Policy

## Scope

CoScene Workbench's core security promise is that **formal business data writes proposed by AI require a human confirmation gate that cannot be bypassed by model output, browser input, or scene code**, and that uncertain external side effects are never silently retried or misreported as completed.

## Reporting a vulnerability

**Please report privately — do not open a public issue.** Use GitHub's private vulnerability reporting (Security → Advisories → Report a vulnerability) on this repository, or contact the repository maintainers privately.

Include:
- A minimal reproduction (which endpoint / capability / state transition is affected);
- Whether the issue can bypass the confirmation gate, cross user/instance boundaries, or cause duplicate/unverified external writes;
- Affected version / commit and any relevant configuration.

We will acknowledge receipt and discuss disclosure timing with you before publishing a fix or advisory.

## Especially critical findings

The following are treated as high-priority security issues:
- Any path that lets model/scene/browser input call `confirm_action`, `reject_action`, or `direct_formal_write`, or commit a `ControlledSession`;
- Any path that writes formal business data before human confirmation;
- Any cross-user or cross-instance leakage of sessions, candidates, history, or external task receipts;
- Any path that causes an external `formal_change` to be submitted more than once or reported as `succeeded` without verified receipt.

## Deployment note

`backend/foundation/identity.py` contains placeholder synthetic values for `reset_password_token_secret` and `verification_token_secret` (password reset / email verification flows are not enabled in the default local configuration). **Before any real deployment, override both via environment variables and enable the corresponding flows.** Also review the LGPL obligations noted in [docs/dependencies-licenses.md](docs/dependencies-licenses.md) for your distribution form.

This project is a foundation for developing new domain projects, not a production-ready or hardened multi-tenant deployment.
