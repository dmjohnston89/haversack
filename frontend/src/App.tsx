import { useQuery } from '@tanstack/react-query'
import { NavLink, Route, Routes } from 'react-router'
import styles from './App.module.css'
import { api } from './api/client'
import Duplicates from './pages/Duplicates'
import Inbox from './pages/Inbox'
import Jobs from './pages/Jobs'
import Seed from './pages/Seed'
import Sources from './pages/Sources'

const LINKS: [string, string][] = [
  ['/', 'Duplicates'],
  ['/inbox', 'Inbox'],
  ['/sources', 'Sources'],
  ['/jobs', 'Jobs'],
]

type Viewer = { kind: 'owner' | 'viewer'; email: string | null } | { kind: 'login' }

function useViewer() {
  return useQuery({
    queryKey: ['me'],
    queryFn: async (): Promise<Viewer> => {
      const { data, response } = await api.GET('/api/me')
      if (response.status === 401) return { kind: 'login' }
      if (!data) throw new Error('Could not load your identity')
      return { kind: data.role === 'owner' ? 'owner' : 'viewer', email: data.email }
    },
  })
}

function Header({ children }: { children?: React.ReactNode }) {
  return (
    <header className={styles.header}>
      <div className={styles.brand}>
        <span className={styles.name}>Haversack</span>
        <span className={styles.tagline}>Whatever you're looking for is always on top.</span>
      </div>
      {children}
    </header>
  )
}

export default function App() {
  const me = useViewer()
  const viewer = me.data

  if (me.isError) {
    return (
      <>
        <Header />
        <main className={styles.main}>
          <p role="alert">Could not reach Haversack.</p>
        </main>
      </>
    )
  }
  if (!viewer) {
    return <Header />
  }
  if (viewer.kind === 'login') {
    return (
      <>
        <Header />
        <main className={styles.main}>
          <p>Login required. Open Haversack through its Cloudflare address.</p>
        </main>
      </>
    )
  }
  if (viewer.kind === 'viewer') {
    return (
      <>
        <Header />
        <main className={styles.main}>
          <p>Signed in as {viewer.email}. Browsing for viewers arrives in a later milestone.</p>
        </main>
      </>
    )
  }
  return (
    <>
      <Header>
        <div className={styles.right}>
          <span className={styles.badge}>{viewer.email ? `owner: ${viewer.email}` : 'owner'}</span>
          <nav className={styles.nav}>
            {LINKS.map(([to, label]) => (
              <NavLink key={to} to={to} end className={({ isActive }) => (isActive ? styles.active : undefined)}>
                {label}
              </NavLink>
            ))}
          </nav>
        </div>
      </Header>
      <main className={styles.main}>
        <Routes>
          <Route path="/" element={<Duplicates />} />
          <Route path="/inbox" element={<Inbox />} />
          <Route path="/seed" element={<Seed />} />
          <Route path="/sources" element={<Sources />} />
          <Route path="/jobs" element={<Jobs />} />
        </Routes>
      </main>
    </>
  )
}
