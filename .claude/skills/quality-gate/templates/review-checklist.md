# Pre-merge review checklist

Use only items relevant to the requested change. This is a reference aid, not a required completed artifact or authorization to expand scope.

- Scope matches request:
- Public contracts preserved or documented:
- Validation and authorization:
- Secret and sensitive-data handling:
- Error and retry behavior:
- Idempotency and replay:
- Memory/concurrency/query bounds:
- Schema/migration/backfill:
- Structured logs and metrics:
- Unit/integration/E2E tests:
- Formatter/linter/type checks:
- Build/package checks:
- Deployment and rollback:
- Remaining assumptions or manual checks:

### Review a stage on a checkout with prior changes

Use a pre-stage content snapshot or a patch against a known base that covers the relevant staged, unstaged and untracked content. Compare that state with the current files. A prior `git status` listing can establish that a file was dirty but cannot identify which lines changed during this stage.

If the baseline is incomplete, identify the affected files or hunks, record the writer's account as reported and leave their attribution open. Review the observable combined behavior and state what evidence would resolve ownership. In the receipt, distinguish checks run on the isolated stage from checks run on the accumulated checkout. State who ran each and on which revision or snapshot.

