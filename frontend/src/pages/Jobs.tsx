import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import tableStyles from '../components/Table.module.css'
import { formatDateTime } from '../format'

const POLL_MS = 3000

function describe(payload: unknown): string {
  if (!payload || typeof payload !== 'object') return ''
  return Object.entries(payload as Record<string, unknown>)
    .map(([k, v]) => `${k}=${String(v)}`)
    .join(', ')
}

function progressText(progress: unknown): string {
  if (!progress || typeof progress !== 'object') return ''
  return Object.entries(progress as Record<string, unknown>)
    .filter(([, v]) => typeof v === 'number' || typeof v === 'string')
    .map(([k, v]) => `${k.replaceAll('_', ' ')}: ${typeof v === 'number' ? v.toLocaleString() : v}`)
    .join(' · ')
}

export default function Jobs() {
  const jobs = useQuery({
    queryKey: ['jobs'],
    queryFn: async () => {
      const { data } = await api.GET('/api/jobs')
      if (!data) throw new Error('Could not load jobs')
      return data
    },
    refetchInterval: (query) =>
      query.state.data?.some((j) => j.status === 'running' || j.status === 'queued') ? POLL_MS : false,
  })

  return (
    <>
      <h1>Jobs</h1>
      {jobs.isError && <div className={tableStyles.empty}>Could not load jobs.</div>}
      {jobs.data && jobs.data.length === 0 && <div className={tableStyles.empty}>No jobs yet.</div>}
      {jobs.data && jobs.data.length > 0 && (
        <table className={tableStyles.table}>
          <thead>
            <tr>
              <th className={tableStyles.num}>#</th>
              <th>Kind</th>
              <th>Details</th>
              <th>Status</th>
              <th>Created</th>
              <th>Started</th>
              <th>Finished</th>
              <th>Progress</th>
            </tr>
          </thead>
          <tbody>
            {jobs.data.map((j) => (
              <tr key={j.id}>
                <td className={tableStyles.num}>{j.id}</td>
                <td>{j.kind}</td>
                <td>{describe(j.payload)}</td>
                <td>
                  <span className={`${tableStyles.badge} ${tableStyles[j.status] ?? ''}`} style={{ marginLeft: 0 }}>
                    {j.status}
                  </span>
                </td>
                <td>{formatDateTime(j.created_at)}</td>
                <td>{j.started_at ? formatDateTime(j.started_at) : '—'}</td>
                <td>{j.finished_at ? formatDateTime(j.finished_at) : '—'}</td>
                <td>
                  {progressText(j.progress)}
                  {j.error && <div style={{ color: 'var(--err-text)' }}>{j.error}</div>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  )
}
