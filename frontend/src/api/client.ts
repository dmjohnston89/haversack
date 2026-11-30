import createClient from 'openapi-fetch'
import type { components, paths } from './schema'

// Same-origin in production (FastAPI serves the SPA); proxied to :8080 by the Vite dev server.
// Resolve fetch lazily so tests can stub the global.
export const api = createClient<paths>({
  baseUrl: globalThis.location?.origin ?? '',
  fetch: (request) => globalThis.fetch(request),
})

export type DupGroup = components['schemas']['DupGroupOut']
export type DupLocation = components['schemas']['DupLocationOut']
export type Root = components['schemas']['RootOut']
export type Job = components['schemas']['JobOut']
export type InboxRow = components['schemas']['InboxRow']
export type InboxPage = components['schemas']['InboxPage']
export type InboxDetail = components['schemas']['InboxDetail']
export type InboxVariant = components['schemas']['InboxVariantOut']
export type InboxFile = components['schemas']['InboxFileOut']
export type Suggestion = components['schemas']['SuggestionOut']
export type Segment = components['schemas']['SegmentOut']
export type VariantChip = components['schemas']['VariantChip']
export type InboxActionIn = components['schemas']['InboxActionIn']
export type AddFiles = components['schemas']['AddFilesOut']
export type CreatorRecord = components['schemas']['CreatorOut']
export type SeedProposal = components['schemas']['SeedProposalOut']

export const BUSY_MESSAGE = 'Haversack is busy right now. Try again in a moment.'
export const OWNER_ONLY_MESSAGE = 'Not allowed: the inbox is for the owner only.'
const OWNER_REQUIRED_DETAIL = 'Owner access required' // require_owner's 403; the guards' 403s say why

/** A failed API call: `status` is the HTTP status, the message is fit to show. */
export class ApiError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

/** The response data, or an ApiError carrying the server's detail message (a 5xx reads as "busy"). */
export async function unwrap<T>(p: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T> {
  const { data, error, response } = await p
  if (data !== undefined) return data
  const status = response.status
  if (status >= 500) throw new ApiError(BUSY_MESSAGE, status)
  if (status === 401) throw new ApiError('Login required. Open Haversack through its Cloudflare address.', status)
  const detail = (error as { detail?: unknown } | undefined)?.detail
  if (status === 403) {
    if (typeof detail === 'string' && detail && detail !== OWNER_REQUIRED_DETAIL)
      throw new ApiError(`Not allowed: ${detail}.`, status)
    throw new ApiError(OWNER_ONLY_MESSAGE, status)
  }
  if (typeof detail === 'string') throw new ApiError(detail, status)
  if (Array.isArray(detail)) throw new ApiError(detail.map((d: { msg?: string }) => d.msg ?? String(d)).join('; '), status)
  throw new ApiError(`Request failed (${status})`, status)
}

/** An inbox action body; the list fields default to empty on the server. */
export type InboxAction = Omit<InboxActionIn, 'ids' | 'variant_ids' | 'file_ids'> &
  Partial<Pick<InboxActionIn, 'ids' | 'variant_ids' | 'file_ids'>>

export function postInboxAction(body: InboxAction) {
  return unwrap(api.POST('/api/inbox/actions', { body: body as InboxActionIn }))
}
