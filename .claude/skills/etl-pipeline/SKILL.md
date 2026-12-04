---
name: etl-pipeline
description: Design or modify multi-stage ETLs with contracts, idempotency, checkpoints, replay, validation, and observability; not connector-only changes.
---

# Reliable ETL pipeline

Use for changes to multi-stage contracts, orchestration, recovery or replay. Connector-only fixes use the matching API, file or scraping skill.

- Inspect affected runtime, scheduler, source/destination schema, keys, transformations and recovery paths; reuse established patterns and evidence.
- Use the [pipeline checklist](templates/pipeline-checklist.md) for the affected stages, including its field matrix when sources disagree about the mapping. Keep checkpoints, metrics and redesign work proportional to the change.
- Preserve precision, audit, null/default and timezone semantics unless explicitly changed. For normalization of keys, investigate collisions, upsert behavior and existing historical rows before deciding whether migration/backfill is needed.
- Involve the architect for material architecture, shared contracts, migrations/backfills. Live replay/backfill requires corresponding authorization; local implementation/testing can continue independently.
- For new or affected recovery logic, establish idempotency, durable checkpoint ordering, partial-failure restart and bounds on memory/concurrency/retries. Add observability or run/recovery documentation where changed behavior needs it.
- Test the altered transformations and failure boundaries with representative offline fixtures. Use the reviewer for data-integrity or critical operational changes and report unresolved historical-data risks.
- If a consumer object survives multiple messages, trace every derived field through success, early return and rejection paths, and test consecutive messages so stale state cannot leak. Before changing a destination key or nullable value, verify the actual schema and uniqueness contract; when the repository lacks that schema, mark the conclusion as unverified and identify the authorized environment check.
