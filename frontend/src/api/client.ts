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

export const BUSY_MESSAGE = 'Haversack is busy right now. Try again in a moment.'

/** The response data, or an Error carrying the server's detail message (a 5xx reads as "busy"). */
export async function unwrap<T>(p: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T> {
  const { data, error, response } = await p
  if (data !== undefined) return data
  if (response.status >= 500) throw new Error(BUSY_MESSAGE)
  const detail = (error as { detail?: unknown } | undefined)?.detail
  if (typeof detail === 'string') throw new Error(detail)
  if (Array.isArray(detail)) throw new Error(detail.map((d: { msg?: string }) => d.msg ?? String(d)).join('; '))
  throw new Error(`Request failed (${response.status})`)
}

/** An inbox action body; the list fields default to empty on the server. */
export type InboxAction = Omit<InboxActionIn, 'ids' | 'variant_ids' | 'file_ids'> &
  Partial<Pick<InboxActionIn, 'ids' | 'variant_ids' | 'file_ids'>>

export function postInboxAction(body: InboxAction) {
  return unwrap(api.POST('/api/inbox/actions', { body: body as InboxActionIn }))
}
