## Summary

## Mechanism impact
- [ ] Does not touch the confirmation gate or commit boundary
- [ ] Does not change external-call state machine or receipt verification
- [ ] Adds/updates tests for changed behavior

## Verification actually run
- [ ] `uv sync --frozen` + pytest (backend)
- [ ] `npm ci` + `tools/test-frontend.sh` (frontend build)
- [ ] Browser fixture (list which)

## Notes
(Include any known limitations or unverified paths honestly.)
