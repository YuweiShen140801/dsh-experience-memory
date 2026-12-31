![The PEM plugin block connected to a tool tile that returns a ping signal](preview.svg)

## PEM — Procedural Experience Memory (v0.9.1)

Version 0.9.1 targets DSH 0.4.0-rc.1, explicitly injects `tools` and `storageDomain`, and operates on the workspace-scoped `pem` storage domain (version 1, table `items`). Missing workspace identity fails closed and disables autonomous operation.

### Dual-Layer Extraction & Context-Budgeted Uncapped Recall

- **DSH failure-trailer detection**: `observe()` checks untruncated outputs for DSH failure trailers (`[exit code: <non-zero>]`, `[killed by signal: ...]`, `[timed out...]`, `[status: failed|error]`) and preserves failure tails so shell errors properly drive `pitfall` learning and `on_error` recall.
- **Micro + macro dual-layer extraction (both uncapped)**: preserves mid-turn tactical segments while maintaining a cross-turn privacy-safe macro skeleton (skill/spec outlines, relative directory/artifact topology, and compressed phases) to extract workspace-level `workflow` items without fixed item-count limits (supporting `more: true` bounded pagination and character-budgeted `existing` workflows) at major milestones (every 24 safe tools) and turn end (8,192 max tokens, 90s deadline).
- **Context-budgeted uncapped recall**: BM25 coarse retrieval (up to 20 candidates) + multi-select semantic reranking (`{"selected":["id1","id2",...]}`) removes fixed item-count caps, packing all applicable experiences (`workflow` first) within strict character budgets (defaults: 6,000 chars pre-task, 3,000 chars per error step, 12,000 chars per turn) with same-error-class and already-injected deduplication.

### Startup Health & Redacted Diagnostics

- `experience_ping` reports `status` (`ok` / `degraded`), `storageReady`, `autonomyInstalled`, `diagnosticsEnabled`, and a sanitized `issue` string so storage startup failures (such as a 0-byte `pem.json`) never fail silently.
- Structured, redacted JSONL diagnostics append to `<DSH_HOME>/logs/pem-diagnostics.jsonl` (default `~/.dsh/logs/pem-diagnostics.jsonl`, configurable via `diagnosticsLogPath` or `PEM_DIAGNOSTICS_LOG`). Entries capture startup health, extraction triggers/skips, segment evidence/truncation/isolation counts, LLM latency/tokens, per-decision validation/save outcomes, recall/rerank outcomes, and classified errors without logging secrets, PII, or raw business text.
- To reset the store cleanly, delete `pem.json` rather than truncating it to 0 bytes.

### Cross-language reuse and limits

Automatic extraction keeps the task language and original technical identifiers in the body. The same call requests 1–4 short search phrases per language in `retrieval.zh` and `retrieval.en` (up to 64 characters each). Privacy checks cover these phrases. BM25 uses the index and splits compound identifiers. Reranking and hints use the original body. Queries without overlapping terms can still miss relevant records. Existing and manual records remain searchable without backfilling.

No fixed item or extraction quota applies per turn or session. The plugin processes windows of 12 tool results, with earlier splits on same-tool recovery or an operation change after at least four results. It drains remaining evidence at turn end. Each segment has a default 60-second deadline and each page allows 4,096 output tokens. Pagination requires both an explicit request for more and a new valid decision. Timeouts and truncation can lose items. Extra calls increase latency and cost.

Each validated decision is written after a fresh workspace check, before the next extraction page or main request. Adds, merges and replacements take effect immediately. Later failures, interruptions or privacy blocks leave completed writes intact. Deduplication uses conditions and steps, with one update per target per turn. Same-turn writes are excluded from automatic error recall. Incomplete or invalid decisions are not saved.

A sensitive user query or an explicit opt-out suppresses automatic extraction and recall for the turn. If tool arguments or text results match credential, email, mobile or identity number patterns, PEM excludes the entire call from extraction and error recall. A match in assistant text also splits the evidence. Later screened tools remain eligible, but subsequent assistant prose is excluded from learning and next-turn context. Pattern checks can miss data or flag benign content. This only affects PEM, leaving main requests and gateway policy unchanged.

Reranking defaults to 20 seconds and 1,024 max output tokens per call. Similar errors from the same tool are deduplicated, with at most two error recall attempts per turn. Index generation uses additional tokens and more matches can trigger more reranking calls.

### Review-Free Tiered Governance

Pre-use manual approval is removed. Eligibility is determined automatically from objective provenance and protected by conflict circuit-breaking and inactivity decay:

- `active` (eligible for both automatic recall and `experience_search`): untruncated successful tool methods (`tool_method`), untruncated tool failure warnings (`tool_pitfall`), same-session user corrections/preferences (`user_feedback`), manual entries (`manual`), and legacy reviewed records (`reviewed` / `probation`).
- `observe` (stored silently, never auto-injected): text-only hypotheses (`hypothesis`), echoed hints, or records backed only by truncated tool output. Expires after 14 days without independent corroboration.
- `disabled`: superseded by newer evidence, reached 2 conflict signals, inactive for 60 days, or manually suspended/retired.

### Extraction: Layered Admission + Merge/Supersede

1. **Local structural gate (zero phrasing regexes)**: checks privacy/secrets, workspace stability, and turn interruptions before routing into `tools`, `followup`, or `text`. Economy mode (`conserve: true`) skips isolated single read-only lookups, prioritizes error+recovery pairs and final substantive outputs (up to 1,200 characters each for arguments and output), and enforces 12-turn hash deduplication.
2. **Semantic decision with existing context**: supplies up to 3 BM25-similar existing workspace items (plus recently recalled items) so each page can contain multiple decisions of type `skip`, `add`, `merge`, or `supersede` while stripping task-specific numbers, paths, and one-off answers.
3. **Deterministic trust ceiling**: `trustLevel` and `origin` are computed strictly from objective cited evidence.

### Retrieval & Utilization: BM25 + Auto Rerank + Dual-Timing Injection

1. **Two-stage retrieval (zero domain stopword lists)**: workspace-scoped BM25 + field weights (`when 0.35`, `title 0.25`, `content 0.20`, `retrieval 0.15`, `preconditions 0.10`, `expectedEffect 0.10`; `unless` is never positively scored) selects Top-4 candidates. With default `rerank: 'auto'`, a fast semantic check verifies applicability and `unless` exceptions (failing open to skip on timeout/error); `rerank: 'off'` uses a domain-agnostic lexical gate.
2. **Dual-timing context-budgeted injection (no fixed item-count cap)**:
   - **Pre-task (step 1 `pre-step`)**: injects all applicable `workflow`/method/preference/reviewed hints within the pre-task character budget (default 6,000 chars), prioritizing `workflow` items first.
   - **On tool error (mid-turn `pre-step`)**: injects all applicable non-duplicate `tool_pitfall` / `tool_method` hints within the error and turn character budgets (defaults: 3,000 chars/step, 12,000 chars/turn), deduplicating same-class errors without a 1-item turn lock.
   - Delivered as compact plain text explicitly framed as non-authoritative reference.
3. **Feedback loop**: tracks `stats.hits` / `lastHitAt`; repeated same-class tool failure after an `on_error` hint increments `stats.conflicts` and disables the item at threshold 2.

### Configuration & Tools

`cordis.patch.yml` defaults: `autoExtract: true`, `autoRecall: true`, `errorRecall: true`, `rerank: auto`, `conserve: true`. All seven tools (`experience_ping`, `experience_record`, `experience_get`, `experience_search`, `experience_list`, `experience_review`, `experience_delete`) remain available, with `experience_review` and `experience_delete` providing optional post-hoc governance gated by DSH approval.
