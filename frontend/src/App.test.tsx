import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App'

function mockMe(status: number, body?: unknown) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: Request | string) => {
      const url = new URL(typeof input === 'string' ? input : input.url, 'http://localhost')
      const json = { 'Content-Type': 'application/json' }
      if (url.pathname === '/api/me') return new Response(JSON.stringify(body ?? { detail: 'no' }), { status, headers: json })
      return new Response(JSON.stringify([]), { status: 200, headers: json })
    }),
  )
}

function renderApp() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <App />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('App', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('shows the viewer message and no nav for a viewer', async () => {
    mockMe(200, { email: 'friend@example.com', role: 'viewer' })
    renderApp()
    expect(
      await screen.findByText('Signed in as friend@example.com. Browsing for viewers arrives in a later milestone.'),
    ).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Duplicates' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Sources' })).not.toBeInTheDocument()
  })

  it('asks for a login on 401', async () => {
    mockMe(401)
    renderApp()
    expect(await screen.findByText('Login required. Open Haversack through its Cloudflare address.')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Duplicates' })).not.toBeInTheDocument()
  })

  it('shows nav and an owner badge with the email for an owner', async () => {
    mockMe(200, { email: 'owner@example.com', role: 'owner' })
    renderApp()
    expect(await screen.findByRole('link', { name: 'Sources' })).toBeInTheDocument()
    expect(screen.getByText('owner: owner@example.com')).toBeInTheDocument()
  })

  it('shows nav and a bare owner badge on the LAN port (null email)', async () => {
    mockMe(200, { email: null, role: 'owner' })
    renderApp()
    expect(await screen.findByRole('link', { name: 'Sources' })).toBeInTheDocument()
    expect(screen.getByText('owner')).toBeInTheDocument()
  })
})
