---
name: syncevent-contract-validation
description: Use when implementing or reviewing a write that produces SyncEvent records for synchronization or audit, including batch updates, soft deletes and cascades.
---

# Validate the SyncEvent contract

Trace the write path to the event builder, serializer and persistence or publication boundary. Use the applicable producer/consumer contract and a known working operation to identify the table, event action, payload types and transaction semantics. A soft delete can be represented as an update. Audit and synchronization can have different payloads for the same write.

Build a matrix for the affected paths. The following example assumes the contract requires one sync event per changed item in the same database transaction as the change.

| Operation and input | Table / action | Expected count | Serialized content | Transaction expectation |
| --- | --- | --- | --- | --- |
| Batch with two changed items and two unchanged | items / update | 2 | One payload for each changed ID, with the new value | Both changes and both event rows commit together |
| Repeat the batch with the same values | items / update | 0 | No payload | No new event row |
| Fail the batch after its first write | items / update | 0 committed | No durable event | Item changes and event rows roll back together |

Derive counts for the actual operation, including parent and child writes when it cascades. Identify unchanged, rejected and repeated inputs where they affect the contract. Compare emitted IDs and their multiplicities so a duplicate cannot stand in for a missing item. Assert order only when a consumer relies on it.

Capture the serialized message at the producer boundary. Parse it and compare field names, types, nulls and values. When a field contains JSON encoded as text, check the outer field's type, then parse its contents once and compare the inner structure. Compare audit and sync events separately.

Report evidence by boundary. Captured producer calls can prove count and serialized content. To claim atomic persistence, exercise commit and rollback against the actual persistence path in a test transaction. To claim downstream handling, exercise the consumer with the producer's serialized output. Record any boundary still unverified and the check needed there.
