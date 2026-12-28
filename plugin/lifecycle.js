/**
 * PEM — experience lifecycle: states, review transitions, review history, and
 * the delete / access / authorization rules.
 *
 * Pure functions with no DSH, storage, or zod imports, so the state machine is
 * independently unit-testable and can later be extended (e.g. to `validated`).
 */

/** Allowed experience kinds for the first version. */
export const EXPERIENCE_KINDS = ['strategy', 'pitfall', 'workflow']

/** Lifecycle states for the current version. `validated` is intentionally absent. */
export const EXPERIENCE_STATES = ['candidate', 'probation', 'suspended', 'retired']

/** Review actions accepted by `experience_review`. */
export const REVIEW_ACTIONS = ['accept', 'reject', 'suspend', 'restore', 'retire']

// The approval outcome identifies the service, not the person or machine answering it.
export const REVIEWED_BY = 'dsh_approval'

/** The only lifecycle state `experience_search` admits by default. */
export const SEARCH_DEFAULT_STATE = 'probation'

/** The single approval outcome that grants a review or delete. */
export const APPROVAL_GRANT = 'allowed-once'

/** Legal transitions. Every entry maps an action to its allowed source states. */
export const STATE_TRANSITIONS = {
  accept: { from: ['candidate'], to: 'probation' },
  reject: { from: ['candidate'], to: 'retired' },
  suspend: { from: ['probation'], to: 'suspended' },
  restore: { from: ['suspended'], to: 'probation' },
  retire: { from: ['probation', 'suspended'], to: 'retired' },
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

/**
 * Apply one review transition to an item: change `state`, stamp `updatedAt`,
 * and append one entry to `reviewHistory`. `version` is left unchanged.
 * @param item - the current record (may lack `reviewHistory`).
 * @param action - the review action.
 * @param reason - non-empty review reason.
 * @param reviewedBy - trusted reviewer identity.
 * @param reviewedAt - ISO-8601 timestamp.
 * @returns `{ item }` or `{ error }`.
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
  return {
    item: {
      ...item,
      state: transition.toState,
      updatedAt: reviewedAt,
      reviewHistory: [...reviewHistoryOf(item), entry],
    },
  }
}

/** Only `retired` experiences may be deleted. */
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
 * closed. The configured DSH answerer determines who grants approval.
 * @param outcome - `ctx.approval.request` outcome.
 * @param operation - `'review'` or `'delete'` (for the message).
 * @returns `{}` or `{ error }`.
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
 * @param items - iterable of experience records.
 * @param options - `{ state?, kind?, limit?, offset?, workspaceId }`.
 * @returns `{ total, results }`.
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
