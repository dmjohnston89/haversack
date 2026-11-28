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
