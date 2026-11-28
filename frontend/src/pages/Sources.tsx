import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useState } from 'react'
import { api } from '../api/client'
import tableStyles from '../components/Table.module.css'
import Toast, { type ToastMessage } from '../components/Toast'
import { formatDateTime } from '../format'
import styles from './Sources.module.css'

export default function Sources() {
  const queryClient = useQueryClient()
  const [toast, setToast] = useState<ToastMessage | null>(null)
  const clearToast = useCallback(() => setToast(null), [])

  const roots = useQuery({
    queryKey: ['roots'],
    queryFn: async () => {
      const { data } = await api.GET('/api/roots')
      if (!data) throw new Error('Could not load roots')
      return data
    },
  })

  const scan = useMutation({
    mutationFn: async (name: string) => {
      const { data, error, response } = await api.POST('/api/roots/{name}/scan', { params: { path: { name } } })
      if (!data) {
        const detail = (error as { detail?: string } | undefined)?.detail
        throw new Error(detail ?? `Scan request failed (${response.status})`)
      }
      return data
    },
    onSuccess: (job, name) => {
      setToast({ text: `Scan queued for ${name} (job #${job.id}).` })
      void queryClient.invalidateQueries({ queryKey: ['jobs'] })
    },
    onError: (err) => setToast({ text: err.message, error: true }),
  })

  return (
    <>
      <h1>Sources</h1>
      {roots.isError && <div className={tableStyles.empty}>Could not load sources.</div>}
      {roots.data && roots.data.length === 0 && (
        <div className={tableStyles.empty}>
          No roots are configured. Add a <code>[[roots]]</code> entry to <code>haversack.toml</code> and restart.
        </div>
      )}
      {roots.data && roots.data.length > 0 && (
        <table className={tableStyles.table}>
          <thead>
            <tr>
              <th>Root</th>
              <th>Kind</th>
              <th className={tableStyles.num}>Priority</th>
              <th className={tableStyles.num}>Files</th>
              <th className={tableStyles.num}>Hashed</th>
              <th className={tableStyles.num}>Missing</th>
              <th>Last scan</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {roots.data.map((r) => (
              <tr key={r.name}>
                <td>
                  <strong>{r.name}</strong>
                  {!r.enabled && <span className={styles.disabled}> (disabled)</span>}
                </td>
                <td>{r.kind}</td>
                <td className={tableStyles.num}>{r.priority}</td>
                <td className={tableStyles.num}>{r.location_count.toLocaleString()}</td>
                <td className={tableStyles.num}>{r.hashed_count.toLocaleString()}</td>
                <td className={tableStyles.num}>{r.missing_count.toLocaleString()}</td>
                <td>
                  {formatDateTime(r.last_scan_at)}
                  {r.last_scan_status && <span className="muted"> · {r.last_scan_status}</span>}
                </td>
                <td>
                  <button
                    type="button"
                    disabled={!r.enabled || (scan.isPending && scan.variables === r.name)}
                    onClick={() => scan.mutate(r.name)}
                  >
                    Scan now
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <Toast toast={toast} onDone={clearToast} />
    </>
  )
}
