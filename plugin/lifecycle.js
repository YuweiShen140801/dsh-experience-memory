/**
 * PEM — experience lifecycle and review-free autonomous governance.
 *
 * Pure functions with no DSH, storage, or zod imports. Supports:
 * - Automatic trust-level tiering (`active`, `observe`, `disabled`) based on
 *   objective provenance instead of pre-use manual approval.
 * - Backward compatibility with legacy `probation` / `candidate` / `suspended`
 *   / `retired` records and optional post-hoc `experience_review` governance.
 * - Conflict circuit-breaking and time-based inactivity decay.
 */

/** Allowed experience kinds. */
export const EXPERIENCE_KINDS = ['strategy', 'pitfall', 'workflow']

/** Legacy & governance lifecycle states. */
export const EXPERIENCE_STATES = ['candidate', 'probation', 'suspended', 'retired']

/** Autonomous trust tiers governing eligibility for search and recall. */
export const TRUST_LEVELS = ['active', 'observe', 'disabled']

/** Objective provenance categories for stored experiences. */
export const EXPERIENCE_ORIGINS = [
  'tool_method',
  'tool_pitfall',
  'user_feedback',
  'hypothesis',
  'manual',
  'reviewed',
]

/** Review actions accepted by `experience_review` for post-hoc governance. */
export const REVIEW_ACTIONS = ['accept', 'reject', 'suspend', 'restore', 'retire']

// The approval outcome identifies the service, not the person or machine answering it.
export const REVIEWED_BY = 'dsh_approval'

/** Retained for legacy compatibility; v0.7 search filters by `effectiveTrustLevel === 'active'`. */
export const SEARCH_DEFAULT_STATE = 'probation'

/** The single approval outcome that grants a manual review or delete action. */
export const APPROVAL_GRANT = 'allowed-once'

/** Governance thresholds. */
export const OBSERVE_TTL_DAYS = 14
export const ACTIVE_DECAY_DAYS = 60
export const CONFLICT_DISABLE_THRESHOLD = 2

const DAY_MS = 86_400_000

/** Legal post-hoc state transitions. Active candidates can be suspended/retired directly. */
export const STATE_TRANSITIONS = {
  accept: { from: ['candidate'], to: 'probation' },
  reject: { from: ['candidate'], to: 'retired' },
  suspend: { from: ['candidate', 'probation'], to: 'suspended' },
  restore: { from: ['suspended'], to: 'probation' },
  retire: { from: ['candidate', 'probation', 'suspended'], to: 'retired' },
}

/**
 * Resolve a state transition, rejecting unknown actions and illegal moves.
 * @param fromState - the item's current state.
 * @param action - the requested review action.
 * @returns `{ toState }` or `{ error }`.
 */
export function transitionState(fromState, action) {
  const rule = STATE_TRANSITIONS[action]
  if (!Object.hasOwn(STATE_TRANSITIONS, action)) return { error: `unknown review action '${action}'` }
  if (!rule.from.includes(fromState)) {
    return { error: `cannot ${action} an experience in state '${fromState}'` }
  }
  return { toState: rule.to }
}

/** The review history, treating old records without the field as empty. */
export function reviewHistoryOf(item) {
  return Array.isArray(item.reviewHistory) ? item.reviewHistory : []
}

/** Normalized usage/conflict stats, treating missing stats as zeroed defaults. */
export function statsOf(item) {
  const stats = item?.stats
  return {
    hits: Number.isInteger(stats?.hits) && stats.hits >= 0 ? stats.hits : 0,
    ...(typeof stats?.lastHitAt === 'string' && stats.lastHitAt ? { lastHitAt: stats.lastHitAt } : {}),
    ...(typeof stats?.lastValidatedAt === 'string' && stats.lastValidatedAt
      ? { lastValidatedAt: stats.lastValidatedAt }
      : {}),
    conflicts: Number.isInteger(stats?.conflicts) && stats.conflicts >= 0 ? stats.conflicts : 0,
  }
}

/** Infer the objective origin of both v0.7 and legacy items. */
export function originOf(item) {
  if (EXPERIENCE_ORIGINS.includes(item?.origin)) return item.origin
  if (item?.state === 'probation') return 'reviewed'
  if (item?.createdBy === 'automatic') {
    if (item.kind === 'pitfall' && item.evidenceCalls?.length) return 'tool_pitfall'
    if (item.evidenceCalls?.length) return 'tool_method'
    if (item.triggerReason === 'correction' || item.triggerReason === 'confirmation') return 'user_feedback'
    return 'hypothesis'
  }
  return 'manual'
}

function parseTs(value) {
  if (typeof value !== 'string' || !value) return NaN
  return Date.parse(value)
}

/**
 * Compute the effective trust level (`active` | `observe` | `disabled`) taking
 * lifecycle state, conflicts, inactivity decay, observe TTL, and legacy
 * records into account.
 */
export function effectiveTrustLevel(item, nowMs = Date.now()) {
  if (!item) return 'disabled'
  if (item.state === 'suspended' || item.state === 'retired') return 'disabled'
  if (item.trustLevel === 'disabled') return 'disabled'

  const stats = statsOf(item)
  if (stats.conflicts >= CONFLICT_DISABLE_THRESHOLD) return 'disabled'

  const baseLevel = (() => {
    if (item.trustLevel === 'active' || item.trustLevel === 'observe') return item.trustLevel
    if (item.state === 'probation') return 'active'
    // Legacy v0.5/v0.6 automatic candidates with successful tool proof remain active.
    if (
      item.createdBy === 'automatic'
      && item.sourceSession
      && item.sourceTurn
      && item.evidenceCalls?.length
      && (!item.triggerReason || ['recovery', 'verified_method'].includes(item.triggerReason))
    ) {
      return 'active'
    }
    return 'observe'
  })()

  if (baseLevel === 'observe') {
    const updated = Math.max(parseTs(item.updatedAt) || 0, parseTs(item.createdAt) || 0)
    if (updated > 0 && nowMs - updated > OBSERVE_TTL_DAYS * DAY_MS) return 'disabled'
    return 'observe'
  }

  // Active items decay after prolonged inactivity if timestamps are valid.
  const lastActivity = Math.max(
    parseTs(stats.lastHitAt) || 0,
    parseTs(stats.lastValidatedAt) || 0,
    parseTs(item.updatedAt) || 0,
    parseTs(item.createdAt) || 0,
  )
  if (lastActivity > 0 && nowMs - lastActivity > ACTIVE_DECAY_DAYS * DAY_MS) return 'disabled'
  return 'active'
}

/** Unified eligibility check shared by `experience_search` and automatic recall. */
export function isEligibleForUse(item, workspaceId, nowMs = Date.now()) {
  requireWorkspaceId(workspaceId)
  if (!item || item.workspaceId !== workspaceId) return false
  return effectiveTrustLevel(item, nowMs) === 'active'
}

/** Record one delivery hit without mutating content version or `updatedAt`. */
export function recordHit(item, nowIso = new Date().toISOString()) {
  const stats = statsOf(item)
  return {
    ...item,
    stats: {
      ...stats,
      hits: stats.hits + 1,
      lastHitAt: nowIso,
    },
  }
}

/**
 * Record one negative/conflict signal. Automatically disables the item once it
 * reaches {@link CONFLICT_DISABLE_THRESHOLD} or when `forceDisable` is set
 * (e.g., on `supersede`).
 */
export function recordConflict(item, nowIso = new Date().toISOString(), { forceDisable = false } = {}) {
  const stats = statsOf(item)
  const conflicts = stats.conflicts + 1
  const disable = forceDisable || conflicts >= CONFLICT_DISABLE_THRESHOLD
  return {
    ...item,
    ...(disable ? { trustLevel: 'disabled', updatedAt: nowIso } : {}),
    stats: {
      ...stats,
      conflicts,
    },
  }
}

/**
 * Apply one post-hoc review transition to an item: change `state`, sync
 * `trustLevel`, stamp `updatedAt`, and append one entry to `reviewHistory`.
 */
export function applyTransition(item, action, reason, reviewedBy, reviewedAt) {
  const transition = transitionState(item.state, action)
  if (transition.error !== undefined) return { error: transition.error }
  const entry = {
    action,
    fromState: item.state,
    toState: transition.toState,
    reason,
    reviewedAt,
    reviewedBy,
  }
  const activating = transition.toState === 'probation'
  const stats = statsOf(item)
  return {
    item: {
      ...item,
      state: transition.toState,
      trustLevel: activating ? 'active' : 'disabled',
      ...(action === 'accept' ? { origin: 'reviewed' } : {}),
      stats: activating ? { ...stats, conflicts: 0, lastValidatedAt: reviewedAt } : stats,
      updatedAt: reviewedAt,
      reviewHistory: [...reviewHistoryOf(item), entry],
    },
  }
}

/** Only `retired` experiences may be permanently deleted. */
export function canDelete(item) {
  return item.state === 'retired'
}

/** Treat workspace identifiers as opaque. Never trim one into another identity. */
export function requireWorkspaceId(id) {
  if (typeof id !== 'string' || !id || id !== id.trim()) {
    throw new Error('A valid workspaceId is required')
  }
  return id
}

/** Do not disclose whether a foreign record exists. */
export function assertSameWorkspace(item, workspaceId) {
  if (item?.workspaceId !== requireWorkspaceId(workspaceId)) {
    return { error: 'not_found' }
  }
  return {}
}

/**
 * Authorize a review/delete from a closed approval outcome. Only
 * `allowed-once` grants; anything else (including a missing answerer) fails
 * closed.
 */
export function authorize(outcome, operation) {
  if (outcome !== APPROVAL_GRANT) {
    return {
      error: `${operation} requires explicit user approval (approval outcome '${outcome}'; only '${APPROVAL_GRANT}' grants)`,
    }
  }
  return {}
}

/**
 * Filter and paginate a list of items, scoped to a workspace. Sorted by
 * `updatedAt` descending, then `itemId` ascending for stability.
 */
export function listExperiences(items, { state, kind, limit, offset, workspaceId } = {}) {
  requireWorkspaceId(workspaceId)
  const filtered = []
  for (const item of items) {
    if (item.workspaceId !== workspaceId) continue
    if (state !== undefined && item.state !== state) continue
    if (kind !== undefined && item.kind !== kind) continue
    filtered.push(item)
  }
  filtered.sort((a, b) => {
    if (a.updatedAt !== b.updatedAt) return a.updatedAt > b.updatedAt ? -1 : 1
    if (a.itemId < b.itemId) return -1
    if (a.itemId > b.itemId) return 1
    return 0
  })
  const total = filtered.length
  const start = offset ?? 0
  const end = limit === undefined ? filtered.length : start + limit
  return { total, results: filtered.slice(start, end) }
}
