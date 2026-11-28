import { NavLink, Route, Routes } from 'react-router'
import styles from './App.module.css'
import Duplicates from './pages/Duplicates'
import Jobs from './pages/Jobs'
import Sources from './pages/Sources'

const LINKS: [string, string][] = [
  ['/', 'Duplicates'],
  ['/sources', 'Sources'],
  ['/jobs', 'Jobs'],
]

export default function App() {
  return (
    <>
      <header className={styles.header}>
        <div className={styles.brand}>
          <span className={styles.name}>Haversack</span>
          <span className={styles.tagline}>Whatever you're looking for is always on top.</span>
        </div>
        <nav className={styles.nav}>
          {LINKS.map(([to, label]) => (
            <NavLink key={to} to={to} end className={({ isActive }) => (isActive ? styles.active : undefined)}>
              {label}
            </NavLink>
          ))}
        </nav>
      </header>
      <main className={styles.main}>
        <Routes>
          <Route path="/" element={<Duplicates />} />
          <Route path="/sources" element={<Sources />} />
          <Route path="/jobs" element={<Jobs />} />
        </Routes>
      </main>
    </>
  )
}
