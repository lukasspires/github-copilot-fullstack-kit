---
name: primehub-gateway-action
description: Use when adding, changing or diagnosing a gateway action dispatched through PrimeHub, including ActionDictionary registration, environment catalogs and response decoding failures.
---

# PrimeHub gateway actions

Start with one working action used by the same consumer in the same environment. Trace the consumer (often a BFF), PrimeHub dispatch, the gateway handler and the downstream API. Record the action key, context fields, destination, request shape and success/error response at each affected boundary. Check the handler actually selected by `ActionDictionary` and any behavior it inherits or overrides.

## Register or change an action

- Discover the catalogs used by the target and the action's intended environments. Resolve the neighboring action in **each** catalog to establish its local routing convention. Environment URLs and the set of files can differ.
- Parse the original and candidate **raw JSON** with duplicate-key detection at every object depth. A map produced by an ordinary parser may already have discarded an entry. For a new key, confirm it was absent in the original scope and appears exactly once in the candidate, under the intended entity. For an update, locate the existing entry and identify the authorized field changes.
- Compare the parsed trees outside the intended change. For an addition, remove the new entry from the in-memory candidate and compare it with the original. For an update, compare the changed paths and values. Verify that the action key, registered handler, request example and response example match the code.

## Diagnose a failing action

Use a successful neighboring action as a control. Capture a sanitized request, HTTP status and **wire body** at the nearest available boundaries. Decode one layer at a time using the receiving component's declared types. For example, both `{"tag":{"value":"ok"}}` and `{"tag":"{\"value\":\"ok\"}"}` are valid JSON, but only the second binds to a string-valued field.

Find the first receiver whose contract the observed body violates. Pin that boundary with a test using the real serializer and receiver decoder, including an unchanged action as a control. Decide where to adapt the shape from the published contract and affected consumers. Report the failing hop, the verified fix or remaining hypothesis, and which hops the checks actually exercised. A passing BFF mock exercises only the BFF side of its stub.
