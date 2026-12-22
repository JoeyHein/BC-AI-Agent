import { useEffect, useState } from 'react'
import { guardianInventoryApi } from '../api/client'

const REFRESH_MS = 30000

function kioskToken() {
  return new URLSearchParams(window.location.search).get('kiosk') || ''
}

export default function GuardianInventoryTv() {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [clock, setClock] = useState(() => new Date())

  async function load() {
    try {
      const kiosk = kioskToken()
      const headers = {}
      if (kiosk) headers['X-Guardian-Inventory-Token'] = kiosk
      const response = await guardianInventoryApi.tvSummary(headers)
      setData(response.data)
      setError('')
    } catch (err) {
      const status = err.response?.status
      if (status === 401) setError('This TV link is not valid. Ask an admin for a new Guardian inventory link.')
      else if (status === 403) setError('This TV link was revoked.')
      else setError(err.response?.data?.detail || 'Guardian inventory could not be loaded.')
    }
  }

  useEffect(() => {
    load()
    const refresh = window.setInterval(load, REFRESH_MS)
    const tick = window.setInterval(() => setClock(new Date()), 1000)
    return () => {
      window.clearInterval(refresh)
      window.clearInterval(tick)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const kpis = data?.kpis || {}
  const items = data?.items || []
  const recent = data?.recent_movements || []

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-slate-100 px-6 py-4 text-slate-900">
      <header className="mb-4 flex items-end justify-between">
        <div>
          <p className="text-sm font-semibold uppercase tracking-wide text-odc-800">Open Distribution · Redcliff</p>
          <h1 className="text-4xl font-semibold">Guardian 3PL · GUAB – Alberta</h1>
          <p className="mt-1 text-lg text-slate-600">Guardian Owned (3PL) is consignment stock. OD Owned (BC) is Open Distribution stock and is shown separately.</p>
        </div>
        <p className="text-2xl font-medium tabular-nums">{clock.toLocaleTimeString('en-CA', { hour: 'numeric', minute: '2-digit' })}</p>
      </header>
      {error && <p className="mb-3 rounded-md bg-red-50 px-4 py-3 text-lg text-red-800">{error}</p>}
      <div className="mb-4 grid grid-cols-4 gap-4">
        <TvKpi label="Active SKUs" value={kpis.active_skus ?? '—'} />
        <TvKpi label="Guardian Owned (3PL)" value={kpis.guardian_owned_units ?? '—'} />
        <TvKpi label="Transfers to OD" value={kpis.transfers_to_od ?? '—'} />
        <TvKpi label="Below threshold" value={kpis.below_threshold ?? '—'} />
      </div>
      <div className="grid min-h-0 flex-1 grid-cols-3 gap-4">
        <section className="col-span-2 overflow-hidden rounded-xl bg-white p-4 shadow-sm">
          <h2 className="mb-3 text-2xl font-semibold">On hand</h2>
          <table className="w-full text-left text-xl">
            <thead className="text-sm uppercase tracking-wide text-slate-500">
              <tr>
                <th className="pb-2">SKU</th>
                <th className="pb-2">Description</th>
                <th className="pb-2">Guardian Owned (3PL)</th>
                <th className="pb-2">OD Owned (BC)</th>
              </tr>
            </thead>
            <tbody>
              {items.map((row) => (
                <tr key={row.sku} className="border-t border-slate-100">
                  <td className="py-2 font-semibold">{row.sku}</td>
                  <td className="py-2 text-slate-700">{row.description}</td>
                  <td className="py-2 font-semibold text-emerald-800">{row.guardian_owned_3pl}</td>
                  <td className="py-2 text-slate-700">{row.od_owned_bc == null ? '—' : row.od_owned_bc}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
        <section className="overflow-hidden rounded-xl bg-white p-4 shadow-sm">
          <h2 className="mb-3 text-2xl font-semibold">Recent movements</h2>
          <ul className="space-y-3 text-lg">
            {recent.map((row) => (
              <li key={row.id} className="border-b border-slate-100 pb-2">
                <p className="font-semibold">{row.sku} · {row.quantity_delta}</p>
                <p className="text-slate-600">{row.ownership_label}</p>
                <p className="text-sm text-slate-500">{row.event_date} {row.od_po || row.guardian_so || row.container_ref || ''}</p>
              </li>
            ))}
            {recent.length === 0 && <li className="text-slate-500">No movements yet.</li>}
          </ul>
        </section>
      </div>
    </div>
  )
}

function TvKpi({ label, value }) {
  return (
    <div className="rounded-xl bg-white p-4 shadow-sm">
      <p className="text-sm font-medium uppercase tracking-wide text-slate-500">{label}</p>
      <p className="mt-1 text-4xl font-semibold">{value}</p>
    </div>
  )
}
