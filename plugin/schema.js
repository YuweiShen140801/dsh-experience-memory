/**
 * PEM — schema definitions.
 *
 * Two schema vocabularies coexist by design, matching the DSH platform:
 * - zod (`z`) validates the durable `ExperienceItem` records and tool inputs.
 * - The value-schema DSL (`experienceItemValueSchema`) describes the item shape
 *   for tool `output.schema` projections.
 */

import { z } from 'zod'
import {
  EXPERIENCE_KINDS,
  EXPERIENCE_ORIGINS,
  EXPERIENCE_STATES,
  REVIEW_ACTIONS,
  TRUST_LEVELS,
} from './lifecycle.js'

export { EXPERIENCE_KINDS, EXPERIENCE_ORIGINS, TRUST_LEVELS }

// Keep the persisted schema permissive enough to reopen legacy records.
const inputText = z.string().trim().min(1)
export const itemIdInput = z.string().min(1).refine(id => id === id.trim(), {
  message: 'itemId must not start or end with whitespace',
})
const nonEmptyString = z.string().min(1)
const stringList = z.array(z.string())
const contentList = z.array(nonEmptyString).min(1)

/** One review-history entry, appended on every post-hoc state transition. */
export const reviewHistoryEntrySchema = z.object({
  action: z.enum(REVIEW_ACTIONS),
  fromState: z.enum(EXPERIENCE_STATES),
  toState: z.enum(EXPERIENCE_STATES),
  reason: nonEmptyString,
  reviewedAt: nonEmptyString,
  reviewedBy: nonEmptyString,
})

/** Runtime usage and conflict counters driving decay and circuit-breaking. */
export const experienceStatsSchema = z.object({
  hits: z.number().int().min(0).default(0),
  lastHitAt: nonEmptyString.optional(),
  lastValidatedAt: nonEmptyString.optional(),
  conflicts: z.number().int().min(0).default(0),
})

/** Validates the arguments of `experience_record`. */
export const recordInputSchema = z.object({
  kind: z.enum(EXPERIENCE_KINDS),
  title: inputText,
  when: inputText,
  preconditions: z.array(inputText).default([]),
  unless: z.array(inputText).default([]),
  content: z.array(inputText).min(1),
  expectedEffect: inputText,
  checks: z.array(inputText).default([]),
})

/** Validates the arguments of `experience_search`. */
export const searchInputSchema = z.object({
  query: z.string().min(1).refine(value => value.trim().length > 0, {
    message: 'query must contain at least one non-whitespace character',
  }),
  kind: z.enum(EXPERIENCE_KINDS).optional(),
  limit: z.number().int().min(1).max(10).default(3),
})

/** Validates the arguments of `experience_list`. */
export const listInputSchema = z.object({
  state: z.enum(EXPERIENCE_STATES).optional(),
  kind: z.enum(EXPERIENCE_KINDS).optional(),
  limit: z.number().int().min(1).max(100).default(20),
  offset: z.number().int().min(0).default(0),
})

/** Validates the arguments of `experience_review`. */
export const reviewInputSchema = z.object({
  itemId: itemIdInput,
  action: z.enum(REVIEW_ACTIONS),
  reason: inputText,
})

/** Validates the arguments of `experience_delete`. */
export const deleteInputSchema = z.object({
  itemId: itemIdInput,
})

/**
 * The durable shape of one stored experience record. Optional v0.7 fields
 * (`trustLevel`, `origin`, `policy`, `supersedes`, `stats`) keep legacy
 * records cleanly readable.
 */
export const experienceItemSchema = z.object({
  itemId: nonEmptyString,
  version: z.number().int().positive(),
  kind: z.enum(EXPERIENCE_KINDS),
  title: nonEmptyString,
  when: nonEmptyString,
  retrieval: z.object({
    zh: z.array(nonEmptyString.max(64)).min(1).max(4),
    en: z.array(nonEmptyString.max(64)).min(1).max(4),
  }).optional(),
  preconditions: stringList,
  unless: stringList,
  content: contentList,
  expectedEffect: nonEmptyString,
  checks: stringList,
  state: z.enum(EXPERIENCE_STATES),
  trustLevel: z.enum(TRUST_LEVELS).optional(),
  origin: z.enum(EXPERIENCE_ORIGINS).optional(),
  policy: nonEmptyString.optional(),
  supersedes: z.array(nonEmptyString).optional(),
  stats: experienceStatsSchema.optional(),
  createdAt: nonEmptyString,
  updatedAt: nonEmptyString,
  createdBy: z.enum(['manual', 'automatic']),
  sourceSession: nonEmptyString.optional(),
  sourceTurn: z.number().int().positive().optional(),
  triggerReason: nonEmptyString.optional(),
  evidenceIds: z.array(nonEmptyString).min(1).optional(),
  previousTurn: z.number().int().positive().optional(),
  evidenceCalls: z.array(nonEmptyString).min(1).optional(),
  workspaceId: nonEmptyString,
  reviewHistory: z.array(reviewHistoryEntrySchema).default([]),
})

/** DSL shape of one review-history entry. */
export const reviewHistoryEntryValueSchema = {
  type: 'object',
  properties: {
    action: { type: 'string', enum: REVIEW_ACTIONS },
    fromState: { type: 'string', enum: EXPERIENCE_STATES },
    toState: { type: 'string', enum: EXPERIENCE_STATES },
    reason: { type: 'string' },
    reviewedAt: { type: 'string' },
    reviewedBy: { type: 'string' },
  },
  additionalProperties: false,
}

/** DSL shape of runtime stats. */
export const experienceStatsValueSchema = {
  type: 'object',
  properties: {
    hits: { type: 'integer' },
    lastHitAt: { type: 'string' },
    lastValidatedAt: { type: 'string' },
    conflicts: { type: 'integer' },
  },
  additionalProperties: false,
}

/**
 * The item shape expressed in the tool value-schema DSL, for `output.schema`.
 */
export const experienceItemValueSchema = {
  type: 'object',
  properties: {
    itemId: { type: 'string' },
    version: { type: 'integer' },
    kind: { type: 'string', enum: EXPERIENCE_KINDS },
    title: { type: 'string' },
    when: { type: 'string' },
    retrieval: {
      type: 'object',
      properties: {
        zh: { type: 'array', items: { type: 'string' } },
        en: { type: 'array', items: { type: 'string' } },
      },
      additionalProperties: false,
    },
    preconditions: { type: 'array', items: { type: 'string' } },
    unless: { type: 'array', items: { type: 'string' } },
    content: { type: 'array', items: { type: 'string' } },
    expectedEffect: { type: 'string' },
    checks: { type: 'array', items: { type: 'string' } },
    state: { type: 'string', enum: EXPERIENCE_STATES },
    trustLevel: { type: 'string', enum: TRUST_LEVELS },
    origin: { type: 'string', enum: EXPERIENCE_ORIGINS },
    policy: { type: 'string' },
    supersedes: { type: 'array', items: { type: 'string' } },
    stats: experienceStatsValueSchema,
    createdAt: { type: 'string' },
    updatedAt: { type: 'string' },
    createdBy: { type: 'string', enum: ['manual', 'automatic'] },
    sourceSession: { type: 'string' },
    sourceTurn: { type: 'integer' },
    triggerReason: { type: 'string' },
    evidenceIds: { type: 'array', items: { type: 'string' } },
    previousTurn: { type: 'integer' },
    evidenceCalls: { type: 'array', items: { type: 'string' } },
    workspaceId: { type: 'string' },
    reviewHistory: { type: 'array', items: reviewHistoryEntryValueSchema },
  },
  additionalProperties: false,
}
