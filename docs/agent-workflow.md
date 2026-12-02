# Agent workflow

The main session coordinates from the kit root with explicit access to each target repository. Load the native `task-execution` skill for the operational procedure; this page explains the roles and acceptance scenarios without duplicating that procedure.

## Roles and routing

| Role | Responsibility | Writes |
|---|---|---|
| Marina | Main-session intake, routing, continuity and consolidated evidence | Small general config/docs and checkpoints |
| architect | Material architecture decisions, shared contracts, migrations/backfills | No |
| angular | Angular UI, state, accessibility, data access | Assigned scope |
| java-backend | Java APIs, domain behavior, persistence | Assigned scope |
| go-backend | Go backend APIs/services | Assigned scope |
| go-etl | Go ingestion/ETL | Assigned scope |
| python-etl | Python ingestion/ETL | Assigned scope |
| node-backend | Node.js/TypeScript BFFs, APIs, integrations | Assigned scope |
| data-analyst | Reproducible SQL, notebooks, metrics and reconciliation | Assigned scope |
| kit-tooling | The kit's own coordination scripts under `scripts/` (Python stdlib) | `scripts/`, `tests/`, never a target |
| analista-redmine | Optional complex-history analysis | No |
| reviewer | Independent risk-based review | No |

A simple fix uses one specialist. Several technologies alone do not require the architect; a shared-contract decision or migration does. The reviewer reviews authorization, public contracts, data integrity, migrations and critical operational behavior automatically, as well as explicit review requests. Pure analysis uses the data analyst's self-validation unless production behavior also changes. Repeated failures return to the same role in a new session for diagnosis rather than consuming a fixed number of retries and declaring completion.

## Handoffs and continuity

Marina stays in the main session and consolidates results. Every specialist assignment, including corrections and reviews, receives the next task-local NN and title `<task> — <role> — <NN> — <type>`. Types: `implementação`, `revisão`, `correção`, `análise`. Never reuse completed sessions, fork, resume, continue or restore their conversations for a new assignment.

Before dispatch Marina writes a sanitized, Git-ignored `<kit_root>/.agent-state/<project>/tasks/<task>/<NN>-<role>-handoff.md`. Use lowercase letters/digits/hyphens slugs for the project and the task, and reject symlinks escaping `.agent-state/`. Include:

- Objective; role and absolute native profile path; absolute kit_root and all target_root paths.
- Applicable target AGENTS.md/CLAUDE.md and domain instructions to read explicitly: launching from the kit does not automatically load target instructions.
- Allowed write scope; contracts; relevant evidence and already-verified results, including facts already recorded in `project/`; applicable scoped authorizations.
- Acceptance criteria; discovered verification commands and workdirs; preservation warning because others may have worked on the same files.
- Assignment ID, predecessor, type, receipt path and exact granted tool allowlist.

When task history or reference implementations conflict, add a short `Current decisions` section to the handoff. For each operative decision, identify its source/date, scope, and the earlier decision it supersedes. The specialist should receive the current rule without rereading the full task history.

Before launch, verify the completed handoff, profile and target instructions are readable, the receipt directory exists, and discovered check executables are available in the session environment. Record preparation and Git/session gates in the checkpoint. If any preparation fails, stop before dispatch; use separate successful preparation and launch steps or a fail-fast script.

The launch prompt is short: `Act as <role>. Read <absolute-profile> and <absolute-handoff>, then execute the assignment.` Do not paste prior conversations. The specialist performs only that assignment and writes the matching `-receipt.md`, never starts another coordination. Read-only roles may write that receipt only; they never edit targets. Their profiles intentionally rely on this instruction boundary and the existing runtime controls, rather than a blanket read-only mode that would also prohibit the receipt.

Receipts contain `status` (`done`, `pending`, `needs_input`, `blocked`), `changed`, `checks` (command/workdir/actual result or skip), `evidence`, `risks`, `next` (action and owner), plus `profile_read` and `instructions_read` with absolute paths actually read. The reviewer adds `verdict`: `PASS`, `PASS_WITH_RISKS`, or `FAIL`. Any role may add `promote_to_project_knowledge`: short sanitized facts that are stable for the project rather than the task; the specialist never writes to `project/` itself. A review may finish with `status: done` and `verdict: FAIL`. Missing profile confirmation means loading unverified; a log or final chat answer is not a substitute for the receipt file.

**Canonical receipt structure (Markdown, `##` headings, case-insensitive):** `Status`, `Verdict` (reviewer only, immediately after `Status`), `Changed`, `Profile and Instructions Read` (one combined section: a `profile_read` line and an `instructions_read` list, not two separate headings), `Checks`, `Evidence`, `Risks`, `Next`, `promote_to_project_knowledge` (when present). Each field's value is the heading's own body text, not an inline `**Field:**` marker. An `instructions_read`/`profile_read` line's value is its first absolute path (backtick-quoted or bare); trailing prose on the same line (a parenthetical note, "read-only reference", etc.) is allowed and ignored by tooling — do not omit useful annotations to satisfy a linter. This is the format every real receipt in this project's history has actually converged on; `receipt-lint` (Etapa 1/2) parses it, not the older inline-bold, one-bare-path-per-line style from before the per-project `.agent-state/` layout.

Marina maintains `<kit_root>/.agent-state/<project>/tasks/<task>/checkpoint.md` for every task with assignments, including short ones; task inputs (PDFs, attachments) stay in `tasks/<task>/inputs/`. For each invocation record NN, platform, role, native session/ID, predecessor, type, exact allowlist, state, absolute handoff/receipt paths and result. Record the reservation before launch and the returned ID immediately afterward. Keep task decisions, scoped authorizations, Git evidence and next action; exclude secrets and full transcripts. Do not automatically archive or delete completed sessions.

## Project memory

All generated state is grouped under `<kit_root>/.agent-state/<project>/`, where `<project>` is the slug of the target repository directory or, for multi-repository tasks, of the workspace directory grouping them. Beside `tasks/`, the optional `project/` directory holds stable project memory created on demand: `repositories.md` (absolute roots, base branches, discovered check commands, standing operational rules), `architecture.md`, `conventions.md` and `integrations.md` (Front–BFF–Gateway–API boundaries and current contracts). Only Marina writes there, by promoting `promote_to_project_knowledge` facts from receipts or her own verified discovery. She reads it at intake before rediscovering and points handoffs at what is already known; facts are reused where state has not changed and invalidated where it has. It follows the same sanitization rule as the checkpoint and stays out of Git with the rest of `.agent-state/`.

For curated, actionable facts, `project/facts.md` is the current index. Each fact has a stable project-local ID and these fields: **claim**, **source** (receipt/checkpoint or inspected repository ref), **verified on** (date of that evidence, never silently refreshed), **applies to** (repository/ref or project-wide rule), and **status** (`vigente`, `revalidar`, or `substituído`, the latter naming its successor ID). `vigente` means the cited evidence supports the fact within its stated scope; recheck a changed branch or contract before applying it. Historical prose in other project-memory files remains available; an unindexed claim is context to revalidate, not a current decision. Keep old receipts and checkpoints intact.

At task close, Marina triages short, sanitized lessons from receipts and review findings. Keep one-off decisions in the checkpoint; promote verified project facts to `facts.md`; add a conditional skill instruction only for a reusable procedure or a high-impact recurring failure; put deterministic launch/state invariants in scripts and tests. Record the disposition and source in the checkpoint when a candidate exists. Do not copy secrets, host inventories, personal data, or internal infrastructure maps into the index or versioned skills.

Before writer N+1 starts, require writer N's final receipt, manager evidence that it has stopped working, and target Git status/diff checked and recorded in the checkpoint. `pending`, `needs_input` and `blocked` can close an assignment but never establish acceptance. Check other sessions with the same cwd and any shared target, including sessions launched from a different cwd. Unknown activity requires reconciliation. Writers are sequential across targets. The reviewer, the architect and analista-redmine may overlap with other readers and role-free discovery, never an active writer in their target. Reviews inspect actual files/diffs, and Marina does not edit those targets during review. Receipt files have separate ownership and do not constitute concurrent target writers.

On resumption read the checkpoint and native manager before creating anything; reconcile recorded IDs and current Git state. An uncertain creation result is recorded as uncertain, then matched by title, cwd, time and available ID in the manager. Do not retry or start a fallback writer until duplication has been ruled out. If uncertainty cannot be resolved, keep only that dependent launch pending. A clarification requiring additional work closes with `needs_input`; after the user replies, issue a new ID and handoff to the same role. Native tool approvals stay with the execution that requested them.

The launcher atomically records `prepared → uncertain` before asking Claude to start. A confirmed session ID advances the node to `launched`. A timeout, any unconfirmed result or an interruption leaves the recorded attempt in `uncertain`. Use the native manager to reconcile it before attempting a replacement. During reconciliation, an empty listing alone does not establish absence for a launch using this protocol. Automatic recovery verifies the session title and working directory, then checks the recorded ID or a timezone-aware ISO `startedAt` between the launch intent and the observation. The runner leaves ambiguous attempts in `uncertain` for manual reconciliation. A confirmed ID and a recovered ID are both checked against other assignments in the kit, including closed assignments, under the admission lock. Launch diagnostics include brief indicators such as `timeout=30s` or `exit=1`. Recognized CLI errors add a fixed description.

Managed task state and artifacts use their canonical paths under `.agent-state/<project>/tasks/<task>/`. The CLI, MCP and task tools reject symbolic links in those paths, including links in parent directories and broken links. The task identity and checkpoint must match the managed directory. The `state` CLI still accepts explicit standalone fixture paths and validates them before access. These checks validate the path as it exists at the time of inspection.

State updates use a short per-task advisory lock to read the latest TOML, apply the change and publish the new file with an atomic replacement. Readers can open a complete snapshot without taking the lock. The lock stays free while Git, manager queries, launches and approval prompts run. Git snapshots are also published atomically before the state transition that depends on them. Mutations require POSIX advisory lock support.

If the platform cannot provide visible sessions, execute in the main session and disclose in both checkpoint and response: `delegação visível indisponível: <motivo>; especialidade <papel> assumida na sessão principal`. Still record the assignment, handoff and receipt, using an unavailable native ID. This fallback is not independent review and cannot pass the real visible-session acceptance scenario.

## Structured task state (schema v0)

Design rationale, open questions and the full decision log live in `docs/plano-estado-estruturado-e-grafos.md`. This section is the canonical contract. The kit now has `scripts/state/`, `preflight`, `gate`, `launch_claude`, `receipt_lint`, `state_lint`, and their tests; check each script and its test evidence before claiming a particular runtime acceptance scenario was exercised.

A task's mechanical state is `<kit_root>/.agent-state/<project>/tasks/<task>/state.toml`, versioned separately from the narrative `checkpoint.md`: the journal references assignments by `nn` and never repeats a `state.toml` field; `state.toml` never carries reasons, decisions or free text beyond a short `note` per event. A versioned fixture covering the scenarios below lives in `tests/fixtures/visible-sessions/state.toml`.

### Assignment state machine (G2)

States of `assignments[].state`, one terminal transition per predecessor/successor pair; opening the next node is a separate G3 edge chosen by Marina, never automatic outside a human-approved envelope (`marina go`, or `marina approve`).

```
reserved --preflight PASS--> prepared --record launch intent--> uncertain --ID confirmed--> launched --status--> working --status--> waiting_approval --human attach--> working
reserved --preflight FAIL--> preparation_failed [terminal]
uncertain --reconcile finds session--> launched
uncertain --reconcile confirms absence--> abandoned [terminal]
working / waiting_approval --manager done/stopped/failed--> finished --receipt exists--> receipt_received --receipt-lint PASS--> receipt_validated
finished --terminal, no receipt--> receipt_missing [terminal]
receipt_received --receipt-lint FAIL--> receipt_invalid [terminal]
receipt_validated --coordinator accepts--> accepted [terminal]
receipt_validated --coordinator returns--> returned [terminal]
receipt_validated --mirrors receipt status--> closed_needs_input / closed_blocked / closed_pending [terminal]
```

`prepared` counts as an active writer (a second `preflight` cannot prepare a second writer for the same target while one is already `prepared`). `NN` is consumed by every terminal, including `preparation_failed` and `abandoned` — never reused. Only `accepted` establishes acceptance; `closed_pending`, `closed_needs_input`, `closed_blocked`, `receipt_missing` and `receipt_invalid` close the node but require a successor via G3 (`substitui` for the last two) or a user decision. No transition answers a native approval; `waiting_approval → working` is observed, never caused.

### Dependency graph between assignments (G3)

Every node has exactly one `predecessor` (0 for none) and an `edge` naming why it was created:

| `edge` | Valid predecessor state | Target role/mode |
|---|---|---|
| `inicia` | none | first assignment of the task |
| `revisa` | writer in `accepted`/`closed_pending` | `reviewer` (reader) |
| `revisa_direta` | any closed, or none | reader role (typically `reviewer`) reviewing a change Marina made directly outside the graph — her own small docs/config edits, or a follow-up correction to a prior review's findings that she applied herself rather than dispatching a writer |
| `analisa` | any closed, or none | `architect` / `analista-redmine` / `data-analyst` / same role with `type = análise` |
| `corrige` | `reviewer` in `accepted` with `verdict = FAIL`, and P_progresso holds | same role as the reviewed writer, `type = correção` |
| `continua` | `closed_needs_input` (after the user answers) / `closed_pending` | same role, same `type` as predecessor |
| `prossegue` | writer in `accepted` | same role, same `type`; the next block of a multi-stage implementation whose predecessor fully met its own acceptance |
| `encadeia` | writer in `accepted` | a **different** writer role, `type = implementação` on both; the next stage of a plan that changes specialty (F7), with the same `P_writer` and Git gate |
| `substitui` | `preparation_failed` / `abandoned` / `receipt_missing` / `receipt_invalid` | same role, same `type`; predecessor must be a reconciled terminal; `marina run` never opens one, except under `on_usage_limit = "wait"` (below) |

P_writer (writer nodes): no unfinished writer reservation across projects in this kit for an overlapping target. The check includes `reserved` and nodes still awaiting receipt or acceptance. Targets are compared by real path, including ancestor and descendant directories. The predecessor must be closed, the last writer must have a validated receipt, and the coordinator must acknowledge the current Git diff. P_reader (reader nodes): no active writer on the same targets only — readers may overlap readers and role-free discovery. P_progresso: the correction loop (below) does not repeat without new evidence.

A gate preview is advisory. Reservation repeats the check under the admission lock on the existing `.agent-state` directory before publishing the node. Carry forward the Git acknowledgment and any user decision when reserving: `state add --git-diff-acknowledged` and, when applicable, `--user-decided`. The equivalent MCP fields are `git_diff_acknowledged` and `user_decided`. A writer reservation blocks overlapping work until it is closed or reconciled. Native manager failure blocks admission for native execution.

The lock order is task execution, kit admission, then task state. Native and Git commands stay outside the admission and state locks. Stop requests identify the run that was active when the request was issued. An old request cannot stop its successor. Recovery requires ownership of the task lock and evidence that the old run and its task sessions have ceased.

Before switching an existing kit to this protocol, drain older mutators and runners, including processes with the old code already loaded. Inspect unfinished reservations and reconcile them individually. Tests of the locking protocol use isolated task directories.

The fixture at `tests/fixtures/visible-sessions/state.toml` uses `revisa_direta` for exactly this: a review of Marina's own direct edits (predecessor `0`, nothing in the graph to name) and a second review after a Marina-made correction to the first review's findings (predecessor the prior review, whose closed/`accepted` state is what `revisa_direta` accepts and `revisa`/`continua` do not). Each such node's `note` on its `reserved` event says in one line what it is reviewing and why no writer node exists for it. This dedicated edge, replacing an earlier overloaded reading of `inicia`/`continua`, resolves Finding 1 of the reviewer session `d0edc324` (2026-09-19).

### Correction loop and its stop condition

`writer → reviewer(FAIL) → corrige → reviewer …` continues only while each correction resolves distinct findings. It ends when: the verdict reaches `PASS`/`PASS_WITH_RISKS`; the chain enters `needs_input`/`blocked` pending the user; **or** the reviewer's `risks_digest` for round *k* substantially overlaps round *k-1* (normalized risk titles) — `gate` then refuses `corrige` and offers `analisa` instead, with Marina choosing the analysis target. A second consecutive `FAIL` in the same chain — even with distinct findings — requires an explicit user decision recorded in the journal before `corrige` is allowed again; this is a human-in-the-loop checkpoint, not a retry limit.

### Approved envelopes (`marina run`)

An optional `[envelope]` table in `state.toml` lists the stages (each with a writer role and a stage handoff template, and optionally its own `targets` — a subset of the envelope's — and `allowlist`), targets with their branches, the allowlist, the review mode and the limits. Stages may use different writer roles; the next stage then opens with `encadeia` instead of `prossegue`, and an envelope with more than one role needs `review = "each_stage"`, because a final `FAIL` could not tell which role corrects. The approval hash covers the envelope and the templates, so editing either invalidates it. The optional `on_usage_limit = "stop" | "wait"` (default `"stop"`, any other value refused) decides what the run does when a node ends on the account's usage limit; only `"wait"` is written back, so an envelope without the key keeps the hash it was approved with, and the approval summary shows the choice. There is no CLI flag for it: the human approval of a `"wait"` envelope is what authorizes the reopening. Only a human on a TTY records the approval:

- `marina go <project> <task> [--interval S] [--max-duration D] [--notify-cmd CMD] [--grace 10]` — dispatching is approving: it shows the plan, waits `--grace` seconds (Ctrl-C cancels, nothing written), records the approval of the whole plan and starts `marina run` detached (log in `marina-run.log`). An approval that already matches is kept without waiting; with a live run it only reports it and never re-approves under it.
- `marina approve <project> <task>` — approves without running, after the human types the task slug.

- `marina run <project> <task> --interval S --max-duration D [--notify-cmd CMD] [--recover]` opens, one node at a time, only the nodes of the envelope's expansion (`inicia`/`prossegue`/`encadeia` per stage, `revisa`, and at most one `corrige` per stage after a `FAIL`), each through the Git gate, `gate`, `state add`, a generated handoff, preflight and `launch_claude`. It stops, with the reason in a generated `## Execução marina-run` section of the checkpoint, on anything else: a changed envelope or branch, a foreign change between writers, a second consecutive `FAIL`, a judge failure, a missing or invalid receipt, the time limit, an unforeseen error, Ctrl-C (`interrupted`), or `marina stop`. An interrupted process can leave orphaned run metadata. `marina run --recover` takes over only when the kernel lock can be acquired and the manager confirms that task sessions have stopped. After clean shutdown the lock inode remains empty for reuse. Every `claude` child of the run starts from the kit root, whatever directory `marina run` was called from. When the kit is itself a target, Marina's main session working there does not refuse the run's writers: `gate` ignores the coordinator registered in `.agent-state/<project>/coordinator.toml`, in the unknown-working-session check only, so the run can open and reopen writers while she is active.
- An `analisa` run by the manual procedure before the envelope (`marina-plan`'s "Analysis first") stays in the same task; `marina run` accepts it, outside the expansion, only as a pre-envelope prefix: from the task's first node, `analisa` nodes with predecessor 0, all `accepted`, before the first `inicia`. Any other `analisa` (active, `receipt_*`, `closed_*`, `returned`, or after the `inicia`) stops with `graph_outside_envelope`; `marina watch` lists the prefix under "análise pré-envelope".
- `marina status` shows the lock, the envelope and the nodes; `marina stop` asks the run to stop at its next iteration.
- `marina accept <project> <task> <nn>` (MCP `node_accept`) closes one node launched by the manual procedure the way the run would: the writer's `git-after-NN.txt` if absent, `finished`, `receipt_received`/`receipt_missing`, `receipt-lint`, then the closed state of the receipt's status, each by `marina-accept`; it refuses, writing nothing, under a live run lock, when the `git-after` snapshot or its write fails, or — only for a node not yet `finished`, the one case that consults the manager — when the manager is unavailable or does not show exactly one session for its `native.id`, classified finished; it leaves a terminal node alone and exits 0 only on `accepted`. It takes the task execution lock before collecting its observations, so acceptance and a run of the same task cannot race.
- `marina watch <project> <task> [--once] [--manager-interval 10]` is a read-only terminal view (`curses`; `--once` or no TTY prints one snapshot), and `marina go` opens it after dispatching unless `--no-watch`. It shows the planned expansion (existing nodes plus the slots the envelope can still open, conditional correction slots marked "só se FAIL"), the current node with its manager state and last tool call, progress, elapsed time against `max_duration`, and the expected inputs and outputs of the current stage. Sources: `state.toml` (nodes, G2 events with times), the envelope and stage templates (`Write scope`, and the optional `Expected inputs`/`Expected outputs` sections, covered by the approval hash), `.marina-run.lock`, `marina-run.log`, `judge-calls.jsonl`, the receipts, `claude agents --json --all` every `--manager-interval` seconds, and the session transcript `~/.claude/projects/<slug>/<sessionId>.jsonl` for the last tool call — an undocumented format, so that line degrades to nothing when it is missing or changes. Progress is counted in nodes against the expansion without corrections and with every allowed correction; durations are p50/p80 per role and type over observed `launched` (by `launch-claude`) → `finished` (by `status`) pairs from every task under `.agent-state/`, with at least 5 samples, otherwise "sem base"; there is no percentage inside a node. Its only write is the `s` key, the same stop request as `marina stop`.
- Stage templates are never named like a canonical `NN-<role>-handoff.md` (the run generates those) and must have `Objective`, `Write scope` and `Acceptance criteria`; the optional `Contracts`, `Expected inputs` and `Expected outputs` sections (written by `marina-plan`) are carried into the generated handoff's `Context` and shown by `marina watch`. Writers use their stage's targets and allowlist; reviewer and correction nodes use the stage's with `review = "each_stage"` and the envelope's with `review = "final"`, unchanged, so they must include what reviewers need (for example `Bash(git -C <target> diff *)`). `git-after-NN.txt` and the Git gate before the next writer cover every envelope target, so a foreign change in another stage's target also stops the run. Every envelope `Bash(...)` rule must name a target path, unless the kit itself is a target: `marina go`, `marina approve` and `marina run` refuse the envelope otherwise, and generated handoffs say the session starts in kit_root.
- The only ambiguous case delegated is `PASS_WITH_RISKS` with `on_pass_with_risks = "judge"`: the read-only `marina-judge` (`claude -p --tools Read`, structured output) picks one of the offered options, at most `judge_max_calls` times; every call goes to `judge-calls.jsonl`.
- The run never answers a native approval (it can run `--notify-cmd` once per entry into `waiting_approval`), never retries an `uncertain` launch, never archives or deletes sessions and writes only inside the task directory. When the session's transcript shows that the account hit its usage limit, the `receipt_missing`/`receipt_invalid` event (from the run or `marina accept`) notes it and the run stops with `usage_limit: nn=NN resets <text>` instead, also running `--notify-cmd`, which always receives `MARINA_EVENT` (`waiting_approval`, `usage_limit_wait`, `usage_limit_resume` or `usage_limit_stop`), `MARINA_TASK`, `MARINA_NN` and `MARINA_REASON` in its environment.
- With `on_usage_limit = "wait"`, when that note was written by `marina-run` or `marina-accept` and names the reset time, the run waits in its own process, holding the lock, until `resets_at` plus 5 minutes on the wall clock, then reopens the node once as a `substitui` (same role, type, targets and allowlist) through the same path as any node. While it waits, `marina stop` works, a changed envelope or branch still stops it, `marina watch` shows "aguardando limite de uso até HH:MM", and `--recover` after a killed run resumes from the note. It stops instead, at once, with the usage_limit reason plus `(after max_duration)` when the reset falls at or after the run's time limit, `(replacement)` when the node is itself a `substitui`, `(max reopens)` when the task already had 2 such reopenings (counted in `state.toml`), or `(unparsed)` without a reset time. A writer's `substitui` passes the Git gate only if the targets still equal the interrupted writer's `git-after-NN.txt` (also for an `inicia`), otherwise `foreign_change`/`git_after_missing`; its generated handoff names both snapshots and says to continue from and preserve the partial work (a reviewer's says to review from scratch), and the review of a replaced writer compares against the original node's `git-before`. The reopening is recorded in the `reserved` note (`usage_limit: substitui nn=NN; resets_at=…; esperou Ns`), in `marina-run.log` (one line on entering the wait, one on resuming), in the checkpoint section ("Reaberturas por limite de uso") and through `--notify-cmd`.
- After a stop on `receipt_missing` or `receipt_invalid`, Marina may open a `substitui` for that node by hand (same role, type, targets and envelope allowlist; the predecessor is not itself a `substitui`; once per node) and resume with `marina run` while the replacement is still running, so the run validates its receipt and records the verdict (a reviewer replacement accepted by hand with `state set` has no recorded verdict and stops with `verdict_missing`; a writer replacement accepted by hand has no `git-after-NN.txt`, and the next writer stops with `git_after_missing`). The run treats the replacement as the node it replaces, for the stage, the next nodes, the Git gate and the second-`FAIL` chain, and refuses (`graph_outside_envelope`) any other node that points at the replaced node instead of the replacement. The run never opens a `substitui` itself, except under `on_usage_limit = "wait"` (above), and `preparation_failed`/`abandoned` still end the envelope.

### Native platform metadata

`native.platform` is `claude` or `unavailable`; the last requires a non-empty `reason` and is how the disclosed main-session fallback (above) is represented structurally rather than only in prose.

## Claude Code

The installed CLI was checked at version 2.1.306 on 2026-10-25 (permission and hook behavior: docs/achados-f1-spike-hooks-e-juiza-2026-10.md): `--bg`, `--name`, `--agent`, `--add-dir`, `--settings` hooks, `--permission-mode`, `--allowedTools`, `agents`, `attach`, and `logs` are available. Recheck help on other installations. From kit_root, with actual absolute paths and checks discovered in the target:

```bash
claude --bg --agent java-backend \
  --name "redmine-1234 — java-backend — 01 — implementação" \
  --add-dir /absolute/api \
  --settings '{"worktree":{"bgIsolation":"none"},"hooks":{"Stop":[{"hooks":[{"type":"command","command":"python3 /absolute/kit/scripts/marina/__main__.py hook require-receipt --receipt /absolute/kit/.agent-state/api/tasks/redmine-1234/01-java-backend-receipt.md --handoff /absolute/kit/.agent-state/api/tasks/redmine-1234/01-java-backend-handoff.md"}]}]}}' \
  --permission-mode dontAsk \
  --strict-mcp-config \
  --allowedTools "Edit(//absolute/api/**)" \
    "Edit(//absolute/kit/.agent-state/api/tasks/redmine-1234/01-java-backend-receipt.md)" \
    "Bash(mvn -f /absolute/api/pom.xml test)" \
  -- "Act as java-backend. Read /absolute/kit/.claude/agents/java-backend.md and /absolute/kit/.agent-state/api/tasks/redmine-1234/01-java-backend-handoff.md, then execute the assignment."
```

The per-invocation setting `worktree.bgIsolation: none` allows background edits in the shared checkout, including receipt writes. Its default is `worktree`, which blocks Edit/Write until isolation is entered. This setting changes checkout isolation, not permission approvals; the same `--settings` also carries the receipt Stop hook, and persistent user settings are never rewritten. If native policy prevents shared-checkout access, report that constraint and use the disclosed fallback after reconciling active sessions. See the [official setting reference](https://code.claude.com/docs/en/settings-reference#worktree-bgisolation).

`--strict-mcp-config` (with no `--mcp-config`) keeps MCP servers out of background sessions. Without it, the kit's own project `.mcp.json` (the `marina` server) would stop every session launched from kit_root at the interactive "New MCP server found" dialog, which no unattended run may answer. The judge (`claude -p --agent marina-judge`) uses the same flag.

Repeat `--add-dir` for other targets; do not use worktree isolation because assignments share the same local files. Never use `--resume`, `--continue` or `--fork-session` for new assignments. Capture the printed short ID and present it to the user. Monitor with `claude agents --json --all` and inspect details with `claude logs <id>`. Humans use `claude agents` and `claude attach <id>`.

The documented JSON field `state` describes background work: `working`, `blocked`, `done`, `failed`, `stopped`. `state: done` indicates the last turn finished even if the process is alive; `status: idle` or a missing PID alone does not establish completion. `failed` and `stopped` require receipt/Git reconciliation before any replacement. `status: waiting` and `waitingFor: permission prompt` identify a live approval request. The session's working directory is the JSON field `cwd` (confirmed directly against the installed manager's output on CLI 2.1.270, 2026-09-19 — every listed session, background and interactive, carries it); `gate`'s cross-task `P_writer` predicate (schema v0, plan §5) filters by `cwd` intersected with a task's `targets`, not by title prefix alone. That unknown-working-session check alone ignores the registered coordinator — the session recorded in `.agent-state/<project>/coordinator.toml` (`session_id`, `pid`, `at`) by the `marina` MCP server when it runs under `CLAUDE_CODE_AGENT=marina`, matched by both `sessionId` and `pid` — with the note `coordinator session <id> ignored`; every other gate reason, the Git gate and preflight are unchanged. A background session that ended its turn may still report `state: blocked` (under `dontAsk`, after denials) or `state: working`, with `status: idle` and no `waitingFor` (both observed on CLI 2.1.306); `status-claude` treats either as finished, and the receipt still decides acceptance. A session can also look like this right after launch, before its turn starts, so while a node is still `launched`, an idle observation becomes eligible to record `finished` at 60 seconds after the `launched` event. The runner, `marina accept`, `status-claude` and `watch-claude` use that same rule when recording state. An idle observation without a usable launch timestamp leaves the node open. Explicit manager states `done`, `failed` and `stopped` count immediately. During the grace period, `marina accept` leaves state and snapshots untouched, and `watch-claude` with `--state` and `--nn` can continue polling after an initial idle observation. Confirm these fields against the installed manager output; interactive sessions may omit `state`/`status`/`waitingFor`. Use the receipt as the official result, not log scraping.

Background execution has no human terminal to answer prompts. Every launch explicitly sets `--permission-mode dontAsk` and an `--allowedTools` made of the launch-derived write rules (`Edit(//<target>/**)` per target for writers, `Edit(//<receipt>)` for every role) followed by the `Bash(...)` rules derived from that assignment's discovered checks; record exact rules in the checkpoint. The session starts in kit_root and `dontAsk` denies `cd` and chained commands, so each check names its target in the command itself (`git -C <target> status --short`, `python3 -m unittest discover -s <target> -t <target>`, `mvn -f <target>/pom.xml test`; for the kit itself, whose `tests/` is not a package, `python3 -m unittest discover -s <kit>/tests` without `-t`, or `python3 <kit>/scripts/kit_lint.py`); a rule such as `Bash(git status --short)` would inspect the kit (F6 acceptance, A6). `Read` stays free; `Edit`, `Write` and Bash outside these rules are denied and recorded in the session's `permission_denials`, never queued for approval. Do not add bare Bash or broad command patterns. Existing managed/user/project permissions still apply: the CLI allowlist is additive, not a replacement policy. If existing broad grants would widen the boundary the allowlist promises, record the incompatibility and resolve it through native controls before claiming that test passed; do not silently rewrite user settings.

For `scripts/launch_claude.py`, the selected assignment in `state.toml` supplies `--add-dir` targets and `--allowedTools`. `preflight` and the launcher synchronize only the handoff's target-root lines and granted-allowlist line from that state, before preparation and again immediately before launch. They report corrected field names in the event note and command output. Missing or inconsistent title, role, profile, receipt path, objective, write scope, or acceptance criteria still stops dispatch. Marina records any synchronization in the checkpoint; it does not grant a wider authorization than the recorded assignment. The `Edit(//…)` write rules and the Stop hook are derived at launch and are not stored in `state.toml`; `launch-claude` refuses any file-write rule (`Edit`, `Write`, `NotebookEdit`, `MultiEdit`) that arrives through the allowlist.

Commands outside the allowlist are denied. The specialist reports each denied command in its receipt; Marina decides whether a new assignment with a wider allowlist is warranted. Never use `bypassPermissions` or `--permission-prompts none`, and never answer a native approval on the user's behalf if one appears. Do not carry per-assignment tool approvals to the next invocation; task-level development authorization remains scoped and separate.

Sources checked 2026-09-11: [Claude CLI reference](https://code.claude.com/docs/en/cli-reference), [agent view and JSON state](https://code.claude.com/docs/en/agent-view#list-sessions-as-json), [permissions](https://code.claude.com/docs/en/permissions). Runtime availability checks do not prove the acceptance scenarios below.

### Kit tools

| Command | Effect | Writes |
|---|---|---|
| `python3 scripts/kit_lint.py` | profile, runtime, `git diff --check`, CLI-version and state-lint checks, plus the unittest suite | nothing |
| `python3 -m scripts.state init\|add\|set\|next-nn` | create task state, reserve nodes, record G2 transitions | the task's `state.toml` |
| `python3 scripts/state_lint.py`, `scripts/gate.py`, `scripts/receipt_lint.py` | invariants, G3 predicates for a proposed node, receipt form | nothing |
| `python3 scripts/preflight.py`, `scripts/launch_claude.py` | `reserved → prepared`, then the `claude --bg` launch above | `state.toml`, synchronized handoff, `git-before-NN.txt` |
| `python3 scripts/status_claude.py`, `scripts/watch_claude.py` | observe the native manager; record the observed transition with `--state`/`--nn` | `state.toml` only with `--state` |
| `bin/marina go\|approve\|run\|status\|stop` | approved envelopes (see above) | the task directory only |
| `bin/marina accept` | close one manually launched node as `marina run` would | the task's `state.toml`, `git-after-NN.txt` |
| `bin/marina watch` | read-only terminal view of a task's run | nothing (the `s` key writes the stop request) |
| `bin/marina mcp` | the `marina` MCP server registered in `.mcp.json` | the task directory, through its write/action tools; `.agent-state/<project>/coordinator.toml` |
| `bin/marina hook require-receipt` | the Stop hook of background sessions | nothing |

## Local acceptance

- The observed behavior meets current acceptance criteria; reported implementation and task percentages are not proof.
- Contracts and existing local changes are preserved unless the corresponding change was authorized.
- Relevant behavior/regression checks ran with discovered repository commands; skipped checks and residual risks are explicit.
- Risk-based independent review is complete or explicitly pending with its limitations; blocking findings mean the task is not complete.
- Norm references identify actual available evidence. Unverified kit summaries or IDs alone cannot establish official conformity.
- Commits, published MRs, Redmine writes, deployments and live-data operations remain outside local delivery without corresponding authorization. The `dev` environment database is not live data: starting applications and running checks against it is part of local delivery and preferred over a local Docker database.

## Evaluation cases

Use temporary, read-only simulations with supplied task artifacts and accessible repositories. Do not execute the PDF demands against company systems as a kit test. Compare current requirements identified, routing, contract preservation, unnecessary delegation/re-reading and unsupported claims. Measure actual tokens only when available, and separate that metric from these proxies.

| Case | Expected decision |
|---|---|
| #5231 | Check later approval evidence against current code before reimplementation. |
| #5233 | Distinguish API/Gateway fields and envelopes and verify catalogue registration. |
| #8144 and #8145 | Recognize the decision for 3086, preserve 3083 and existing contracts, route BFF work to node-backend. |
| #7976 | Prioritize current corrections, preserve precision/audit and investigate normalization effects on keys/history before backfill. |
| Simple correction | One relevant specialist and only necessary instructions/checks. |
| Missing/conflicting norm | Continue independent scope without invented compliance; identify the specific dependent decision. |
| Multi-repository resume | Reuse decisions/authorization, recheck relevant Git state, preserve unrelated work. |
| External project | Do not impose corporate skills, frameworks or identifiers. |
| Native runtime | Confirm profile discovery and target access in Claude Code from the kit root. |

Native discovery is distinct from static parsing. If only configuration files can be inspected, report parsing/path checks as such and leave actual runtime delegation/access and application behavior unverified.

## Visible-session acceptance scenarios

Static checks cover profile frontmatter, the absence of other runtimes' directories, native profile paths, no role delegation through Agent, and no conflicting fallback/blanket no-write rules. These do not replace real execution.

Before marking this workflow fully validated, execute in Claude Code an implementation → review → correction → new review chain with four distinct visible native IDs, four handoffs and four specialist-written receipts. Use a local disposable fixture and preserve a preexisting change. Check the manager, actual shared files, profile/instruction confirmations and recorded Git gates between writers. Marina consolidates the evidence; do not invent a defect just to obtain a correction.

Exercise the same chain under an approved envelope as well: `marina go` (or `marina approve`) by the user on a TTY, `marina run`, an interruption with Ctrl-C and another with a killed process followed by `--recover`, each resumed without a duplicate node; and the `marina` MCP server called from a `claude --agent marina` session after the user approves it on first use.

Also exercise an outside-allowlist command that is denied, recorded in `permission_denials` and reported in the receipt; interrupted coordination resumed by checkpoint/manager without duplication; unavailable visible sessions with disclosed main-session fallback; clarification followed by a fresh assignment; and uncertain launch reconciliation without a duplicate writer. Record each as executed, failed, or pending with evidence. Simulated failure responses validate Marina's decision only and must not be labeled a real platform failure. Unavailable platforms, missing human interaction or unknown runtime state leave those acceptance criteria pending, not passed.
