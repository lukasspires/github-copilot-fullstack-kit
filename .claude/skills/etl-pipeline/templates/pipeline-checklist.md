# Pipeline contract checklist

Use only items relevant to the requested change. This is a reference aid, not a required completed artifact or authorization to expand scope.

- Source and ownership:
- Destination and consumers:
- Runtime/schedule:
- Expected volume and peak size:
- Source schema/version:
- Target schema/version:
- Primary/deduplication key:
- Incremental cursor/checkpoint:
- Timezone and timestamp precision:
- Null/default rules:
- Validation and quarantine behavior:
- Retryable failures:
- Permanent failures:
- Idempotency strategy:
- Replay/backfill strategy:
- Metrics and alerts:
- Data retention and privacy constraints:
- Rollback procedure:

### Reconcile a disputed field

Keep the source revision or section with each claim. Use one row per disputed field and operation. For example, an update to an optional display name might have the following evidence.

| Field / operation | Mapping sheet | Business rule | Ticket | Destination schema | Decision and missing evidence |
| --- | --- | --- | --- | --- | --- |
| `alias` / update | Required | May be omitted | Preserve stored value on omission | DDL unavailable | Preserve on omission. For explicit null, obtain the update rule and column constraint. |

Test an omitted key, explicit null and a supplied value against a row with an existing value. Capture key presence before a mapper can collapse omission into null. Record the resulting write or rejection. Column nullability establishes what storage permits. The operation's contract determines whether the caller can clear the field. Resolve only the disputed branch when more evidence is needed.

