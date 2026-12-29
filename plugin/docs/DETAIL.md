![The PEM plugin block connected to a tool tile that returns a ping signal](preview.svg)

## PEM — Procedural Experience Memory

Version 0.5.0 targets DSH 0.4.0-rc.1 and uses the workspace-scoped `pem` storage domain (version 1, table `items`). Missing workspace identity disables automatic operation.

### Automatic operation

On a user request PEM supplies at most one matching procedure, preferring reviewed probation records. An automatic candidate with tool evidence may be shown as unreviewed advice. The agent must weigh conditions and exceptions and verify the outcome. Manual candidates, suspended and retired records are excluded.

PEM pairs tool calls and results during the turn. At turn stopping it may send the task and filtered tool inputs and outputs to the current model for one additional extraction request. This can incur charges and latency. Filtering cannot guarantee removal of secrets. Only a completed turn with validated evidence can produce a candidate. No automatic promotion occurs.

In `cordis.patch.yml`, `autoExtract`, `autoRecall` and `allowUnreviewed` default to true. Set the respective option to false to disable extraction, automatic context or unreviewed suggestions. Reload configuration after editing.

### Tools

- `experience_ping` — returns the plugin name, status, and version.
- `experience_record` — writes a `strategy`, `pitfall`, or `workflow` experience
  as an unvalidated `candidate`, scoped to the current workspace.
- `experience_get` — reads one experience by `itemId`; a missing record or a
  record from another workspace returns `{"found": false}`.
- `experience_search` — ranks `probation` experiences in the current workspace
  by deterministic weighted keyword matching and returns summaries.
- `experience_list` — lists the workspace's experiences, filterable by state and
  kind, ordered by last update and paginated.
- `experience_review` — moves an experience through the lifecycle
  with one-time DSH approval.
- `experience_delete` — permanently deletes a `retired` experience with explicit
  user approval.

Every record carries a generated `itemId`, `version: 1`, `state: candidate`,
ISO-8601 timestamps and the workspace id resolved from the
calling agent's trusted runtime context (never from tool arguments).

Manual records have `createdBy: manual`. Automatic records have `createdBy: automatic` and retain the source session, turn and evidence call IDs.

`experience_search` uses weighted keyword overlap (when 0.35, title 0.25, content 0.20,
preconditions 0.10, expectedEffect 0.10), with Unicode normalization, lowercase
English, and CJK character bigrams. `unless` is returned but never scored.
Only probation entries are returned. Check `when` and `unless` before
use, and read full detail with `experience_get`.

Lifecycle states are `candidate`, `probation`, `suspended`, and `retired`.
Review transitions (accept/reject/suspend/restore/retire) and deletion require
one-time DSH approval. The outcome does not identify the answerer. New review
entries record `dsh_approval` without changing earlier history. If the item changes
during approval, read it again before retrying. Deletion only affects the PEM table.
