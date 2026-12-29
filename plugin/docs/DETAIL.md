![The PEM plugin block connected to a tool tile that returns a ping signal](preview.svg)

## PEM — Procedural Experience Memory (v0.7.0)

Version 0.7.0 targets DSH 0.4.0-rc.1 and operates on the workspace-scoped `pem` storage domain (version 1, table `items`). Missing workspace identity fails closed and disables autonomous operation.

### Review-Free Tiered Governance

Pre-use manual approval is removed. Eligibility is determined automatically from objective provenance and protected by conflict circuit-breaking and inactivity decay:

- `active` (eligible for both automatic recall and `experience_search`): untruncated successful tool methods (`tool_method`), untruncated tool failure warnings (`tool_pitfall`), same-session user corrections/preferences (`user_feedback`), manual entries (`manual`), and legacy reviewed records (`reviewed` / `probation`).
- `observe` (stored silently, never auto-injected): text-only hypotheses (`hypothesis`), echoed hints, or records backed only by truncated tool output. Expires after 14 days without independent corroboration.
- `disabled`: superseded by newer evidence, reached 2 conflict signals, inactive for 60 days, or manually suspended/retired.

### Extraction: Layered Admission + Merge/Supersede

1. **Local structural gate (zero phrasing regexes)**: checks privacy/secrets, workspace stability, and turn interruptions before routing into `tools`, `followup`, or `text`. Economy mode (`conserve: true`) skips isolated single read-only lookups, prioritizes error+recovery pairs and final substantive outputs (clipped at 2,400 chars), and enforces 12-turn hash deduplication, 3-per-6-turn budget, and 3-turn text cooldown.
2. **Semantic decision with existing context**: supplies up to 3 BM25-similar existing workspace items (plus recently recalled items) so one model call decides `skip`, `add`, `merge`, or `supersede` while stripping task-specific numbers, paths, and one-off answers.
3. **Deterministic trust ceiling**: `trustLevel` and `origin` are computed strictly from objective cited evidence.

### Retrieval & Utilization: BM25 + Auto Rerank + Dual-Timing Injection

1. **Two-stage retrieval (zero domain stopword lists)**: workspace-scoped BM25 + field weights (`when 0.35`, `title 0.25`, `content 0.20`, `preconditions 0.10`, `expectedEffect 0.10`; `unless` is never positively scored) selects Top-4 candidates. With default `rerank: 'auto'`, a fast semantic check verifies applicability and `unless` exceptions (failing open to skip on timeout/error); `rerank: 'off'` uses a domain-agnostic lexical gate.
2. **Dual-timing compact injection**:
   - **Pre-task (step 1 `pre-step`)**: injects at most 1 method/preference/reviewed hint.
   - **On tool error (mid-turn `pre-step`)**: injects at most 1 non-duplicate `tool_pitfall` / `tool_method` hint immediately after a tool error.
   - Delivered as compact plain text explicitly framed as non-authoritative reference.
3. **Feedback loop**: tracks `stats.hits` / `lastHitAt`; repeated same-class tool failure after an `on_error` hint increments `stats.conflicts` and disables the item at threshold 2.

### Configuration & Tools

`cordis.patch.yml` defaults: `autoExtract: true`, `autoRecall: true`, `errorRecall: true`, `rerank: auto`, `conserve: true`. All seven tools (`experience_ping`, `experience_record`, `experience_get`, `experience_search`, `experience_list`, `experience_review`, `experience_delete`) remain available, with `experience_review` and `experience_delete` providing optional post-hoc governance gated by DSH approval.
