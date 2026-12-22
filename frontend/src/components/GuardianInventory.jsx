import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { guardianInventoryApi } from '../api/client'
import { useAuth } from '../contexts/AuthContext'

const TABS = [
  { id: 'on-hand', label: 'On-hand' },
  { id: 'ledger', label: 'Ledger' },
  { id: 'transfers', label: 'Transfers to OD' },
  { id: 'counts', label: 'Counts & reconciliation' },
  { id: 'catalog', label: 'Catalog' },
  { id: 'reports', label: 'Reports' },
]

const MOVEMENT_LABELS = {
  opening_count: 'Opening count',
  container_receive: 'Receive container',
  '3pl_ship_out': '3PL ship out',
  od_purchase_from_3pl: 'Transfer to OD / BC',
  return_to_stock: 'Return to stock',
  physical_count_adjustment: 'Physical count adjustment',
  damage_writeoff: 'Damage write-off',
}

const EMPTY_MOVE = {
  sku: '',
  movement_type: 'container_receive',
  quantity: 1,
  event_date: new Date().toISOString().slice(0, 10),
  guardian_so: '',
  od_po: '',
  container_ref: '',
  tracking_or_bol: '',
  customer_name: '',
  serial_numbers: '',
  notes: '',
}

function errorText(err) {
  return err.response?.data?.detail || err.message || 'Request failed'
}

function Kpi({ label, value, hint }) {
  return (
    <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
      <p className="text-xs font-medium uppercase tracking-wide text-gray-500">{label}</p>
      <p className="mt-1 text-2xl font-semibold text-gray-900">{value}</p>
      {hint && <p className="mt-1 text-xs text-gray-500">{hint}</p>}
    </div>
  )
}

function OwnershipBanner({ note }) {
  return (
    <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-950">
      <p className="font-semibold">Ownership</p>
      <p className="mt-1">
        {note || 'Guardian Owned (3PL) is consignment stock Guardian still owns in Redcliff. OD Owned (BC) is stock Open Distribution already purchased into Business Central. These quantities are never combined.'}
      </p>
    </div>
  )
}

export default function GuardianInventory() {
  const { can } = useAuth()
  const canEdit = can('inventory.edit') || can('receiving.edit')
  const canManageTv = can('users.manage')
  const [tab, setTab] = useState('on-hand')
  const [dashboard, setDashboard] = useState(null)
  const [ledger, setLedger] = useState([])
  const [transfers, setTransfers] = useState([])
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('all')
  const [moveOpen, setMoveOpen] = useState(false)
  const [move, setMove] = useState(EMPTY_MOVE)
  const [saving, setSaving] = useState(false)
  const [ledgerFilters, setLedgerFilters] = useState({ sku: '', movement_type: '', start: '', end: '', reference: '' })
  const [countSession, setCountSession] = useState(null)
  const [countDraft, setCountDraft] = useState({})
  const [reconText, setReconText] = useState('')
  const [recon, setRecon] = useState(null)
  const [skuForm, setSkuForm] = useState({ sku: '', bc_item_number: '', description: '', category: 'Operator', unit_of_measure: 'EA', track_serials: false, reorder_threshold: 0 })
  const [reportRange, setReportRange] = useState(() => {
    const end = new Date()
    const start = new Date()
    start.setDate(end.getDate() - 6)
    return { start: start.toISOString().slice(0, 10), end: end.toISOString().slice(0, 10) }
  })
  const [report, setReport] = useState(null)
  const [tokens, setTokens] = useState([])
  const [freshToken, setFreshToken] = useState(null)

  async function loadDashboard() {
    const response = await guardianInventoryApi.dashboard()
    setDashboard(response.data)
  }

  async function loadLedger() {
    const params = Object.fromEntries(Object.entries(ledgerFilters).filter(([, value]) => value))
    const response = await guardianInventoryApi.ledger(params)
    setLedger(response.data.items || [])
  }

  async function loadTransfers() {
    const response = await guardianInventoryApi.transfers()
    setTransfers(response.data.items || [])
  }

  async function refresh() {
    setError('')
    try {
      await loadDashboard()
      if (tab === 'ledger') await loadLedger()
      if (tab === 'transfers') await loadTransfers()
      if (canManageTv) {
        const tokenResponse = await guardianInventoryApi.tokens().catch(() => ({ data: { tokens: [] } }))
        setTokens(tokenResponse.data.tokens || [])
      }
    } catch (err) {
      setError(errorText(err))
    }
  }

  useEffect(() => {
    refresh()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab])

  const items = dashboard?.items || []
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase()
    return items.filter((row) => {
      if (category !== 'all' && row.category !== category) return false
      if (!needle) return true
      return `${row.sku} ${row.description} ${row.bc_item_number || ''}`.toLowerCase().includes(needle)
    })
  }, [items, query, category])

  async function submitMove(event) {
    event.preventDefault()
    setSaving(true)
    setError('')
    try {
      await guardianInventoryApi.postMovement({
        ...move,
        quantity: Number(move.quantity),
      })
      setMoveOpen(false)
      setMove(EMPTY_MOVE)
      setNotice(move.movement_type === 'od_purchase_from_3pl'
        ? 'Transfer posted. Guardian-owned 3PL on-hand went down. OD-owned BC stock is unchanged here until Business Central receives the PO.'
        : 'Movement posted to the Guardian-owned 3PL ledger.')
      await refresh()
    } catch (err) {
      setError(errorText(err))
    } finally {
      setSaving(false)
    }
  }

  async function syncFromBc() {
    setSaving(true)
    setError('')
    try {
      const response = await guardianInventoryApi.syncFromBc()
      setNotice(`Synced Guardian items from Business Central: ${response.data.created} added, ${response.data.updated} updated.`)
      await refresh()
    } catch (err) {
      setError(errorText(err))
    } finally {
      setSaving(false)
    }
  }

  async function saveSku(event) {
    event.preventDefault()
    setSaving(true)
    try {
      await guardianInventoryApi.createSku(skuForm)
      setSkuForm({ sku: '', bc_item_number: '', description: '', category: 'Operator', unit_of_measure: 'EA', track_serials: false, reorder_threshold: 0 })
      setNotice('Catalog item saved.')
      await refresh()
    } catch (err) {
      setError(errorText(err))
    } finally {
      setSaving(false)
    }
  }

  async function archiveSku(sku) {
    if (!window.confirm(`Archive ${sku}? Ledger history stays.`)) return
    try {
      await guardianInventoryApi.archiveSku(sku)
      await refresh()
    } catch (err) {
      setError(errorText(err))
    }
  }

  async function startCount() {
    try {
      const response = await guardianInventoryApi.startCount({ notes: 'Warehouse physical count' })
      setCountSession(response.data)
      const draft = {}
      items.forEach((row) => { draft[row.sku] = row.guardian_owned_3pl })
      setCountDraft(draft)
    } catch (err) {
      setError(errorText(err))
    }
  }

  async function saveAndPreviewCount() {
    try {
      const lines = Object.entries(countDraft).map(([sku, counted_qty]) => ({ sku, counted_qty: Number(counted_qty) }))
      const response = await guardianInventoryApi.saveCountLines(countSession.id, { lines })
      setCountSession(response.data)
    } catch (err) {
      setError(errorText(err))
    }
  }

  async function postCount() {
    try {
      const response = await guardianInventoryApi.postCount(countSession.id)
      setCountSession(response.data.session)
      setNotice('Physical count posted. Variances were written as Guardian-owned adjustments.')
      await refresh()
    } catch (err) {
      setError(errorText(err))
    }
  }

  async function runReconcile() {
    try {
      const response = await guardianInventoryApi.reconcile({ csv: reconText })
      setRecon(response.data)
    } catch (err) {
      setError(errorText(err))
    }
  }

  async function loadReport() {
    try {
      const response = await guardianInventoryApi.report(reportRange)
      setReport(response.data)
    } catch (err) {
      setError(errorText(err))
    }
  }

  async function downloadReport() {
    try {
      const response = await guardianInventoryApi.reportCsv(reportRange)
      const url = URL.createObjectURL(response.data)
      const link = document.createElement('a')
      link.href = url
      link.download = `guardian-3pl-${reportRange.start}-to-${reportRange.end}.csv`
      link.click()
      URL.revokeObjectURL(url)
    } catch (err) {
      setError(errorText(err))
    }
  }

  async function createTvLink() {
    try {
      const response = await guardianInventoryApi.createKiosk({ name: 'Guardian TV' })
      setFreshToken(response.data)
      await refresh()
    } catch (err) {
      setError(errorText(err))
    }
  }

  const kpis = dashboard?.kpis || {}

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold text-gray-900">Guardian 3PL Inventory</h1>
          <p className="mt-1 max-w-3xl text-sm text-gray-500">
            Redcliff warehouse ledger for Guardian garage door operators, rails, and accessories. Site: GUAB – Alberta.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button type="button" onClick={refresh} className="rounded-md border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50">Refresh</button>
          {canEdit && (
            <button type="button" onClick={syncFromBc} disabled={saving} className="rounded-md border border-odc-700 bg-white px-3 py-2 text-sm font-medium text-odc-800 hover:bg-odc-50">
              Sync Guardian Items from BC
            </button>
          )}
          <Link to="/guardian-inventory/tv" className="rounded-md bg-odc-800 px-3 py-2 text-sm font-medium text-white hover:bg-odc-900">Open TV view</Link>
        </div>
      </div>

      <OwnershipBanner note={dashboard?.ownership_note} />
      {dashboard?.bc_error && <p className="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-900">{dashboard.bc_error}. Guardian-owned quantities are still shown.</p>}
      {error && <p className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">{error}</p>}
      {notice && <p className="rounded-md bg-sky-50 px-3 py-2 text-sm text-sky-900">{notice}</p>}

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Kpi label="Active SKUs" value={kpis.active_skus ?? '—'} />
        <Kpi label="Guardian Owned (3PL)" value={kpis.guardian_owned_units ?? '—'} hint="Units Guardian still owns in our facility" />
        <Kpi label="Transfers to OD" value={kpis.transfers_to_od ?? '—'} hint="Movements from Guardian stock into OD / BC" />
        <Kpi label="Open counts" value={kpis.open_variances ?? '—'} hint={`${kpis.below_threshold || 0} SKUs at or below threshold`} />
      </div>

      <div className="flex flex-wrap gap-2 border-b border-gray-200 pb-2">
        {TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => setTab(item.id)}
            className={`rounded-md px-3 py-1.5 text-sm font-medium ${tab === item.id ? 'bg-odc-800 text-white' : 'bg-white text-gray-700 hover:bg-gray-50'}`}
          >
            {item.label}
          </button>
        ))}
      </div>

      {tab === 'on-hand' && (
        <section className="space-y-3">
          <div className="flex flex-wrap items-end gap-3">
            <label className="text-sm text-gray-600">Search
              <input value={query} onChange={(event) => setQuery(event.target.value)} className="mt-1 block min-h-10 rounded-md border border-gray-300 px-3 text-sm" placeholder="SKU or description" />
            </label>
            <label className="text-sm text-gray-600">Category
              <select value={category} onChange={(event) => setCategory(event.target.value)} className="mt-1 block min-h-10 rounded-md border border-gray-300 bg-white px-3 text-sm">
                <option value="all">All</option>
                <option>Operator</option>
                <option>Rail</option>
                <option>Accessory</option>
                <option>Parts</option>
              </select>
            </label>
            {canEdit && (
              <div className="flex flex-wrap gap-2">
                {[
                  ['container_receive', 'Receive container'],
                  ['3pl_ship_out', '3PL ship out'],
                  ['od_purchase_from_3pl', 'Transfer to OD'],
                  ['physical_count_adjustment', 'Adjustment'],
                ].map(([type, label]) => (
                  <button
                    key={type}
                    type="button"
                    onClick={() => { setMove({ ...EMPTY_MOVE, movement_type: type, quantity: type === 'physical_count_adjustment' ? 0 : 1 }); setMoveOpen(true) }}
                    className="rounded-md bg-white px-3 py-2 text-sm font-medium text-gray-800 ring-1 ring-gray-300 hover:bg-gray-50"
                  >
                    {label}
                  </button>
                ))}
              </div>
            )}
          </div>
          <div className="overflow-x-auto rounded-lg border border-gray-200 bg-white shadow-sm">
            <table className="min-w-full text-sm">
              <thead className="bg-gray-50 text-left text-xs uppercase tracking-wide text-gray-500">
                <tr>
                  <th className="px-3 py-2">SKU</th>
                  <th className="px-3 py-2">Description</th>
                  <th className="px-3 py-2">Category</th>
                  <th className="px-3 py-2">Guardian Owned (3PL)</th>
                  <th className="px-3 py-2">OD Owned (BC)</th>
                  <th className="px-3 py-2">Last movement</th>
                  <th className="px-3 py-2">Last count</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((row) => (
                  <tr key={row.sku} className="border-t border-gray-100">
                    <td className="px-3 py-2 font-medium text-gray-900">{row.sku}{row.track_serials ? ' · serials' : ''}</td>
                    <td className="px-3 py-2 text-gray-700">{row.description}</td>
                    <td className="px-3 py-2 text-gray-600">{row.category}</td>
                    <td className={`px-3 py-2 font-semibold ${row.below_threshold ? 'text-amber-700' : 'text-emerald-800'}`}>{row.guardian_owned_3pl}</td>
                    <td className="px-3 py-2 text-slate-700">{row.od_owned_bc == null ? '—' : row.od_owned_bc}</td>
                    <td className="px-3 py-2 text-gray-500">{row.last_movement_type ? MOVEMENT_LABELS[row.last_movement_type] : '—'}</td>
                    <td className="px-3 py-2 text-gray-500">{row.last_physical_count_date || '—'}</td>
                  </tr>
                ))}
                {filtered.length === 0 && (
                  <tr><td colSpan="7" className="px-3 py-8 text-center text-gray-500">No Guardian SKUs yet. Sync from Business Central or add a catalog item.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {tab === 'ledger' && (
        <section className="space-y-3">
          <div className="flex flex-wrap gap-3">
            {['sku', 'movement_type', 'start', 'end', 'reference'].map((key) => (
              <label key={key} className="text-sm text-gray-600">{key.replace('_', ' ')}
                {key === 'movement_type' ? (
                  <select value={ledgerFilters[key]} onChange={(event) => setLedgerFilters({ ...ledgerFilters, [key]: event.target.value })} className="mt-1 block min-h-10 rounded-md border border-gray-300 bg-white px-3 text-sm">
                    <option value="">All</option>
                    {Object.entries(MOVEMENT_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                  </select>
                ) : (
                  <input type={key === 'start' || key === 'end' ? 'date' : 'text'} value={ledgerFilters[key]} onChange={(event) => setLedgerFilters({ ...ledgerFilters, [key]: event.target.value })} className="mt-1 block min-h-10 rounded-md border border-gray-300 px-3 text-sm" />
                )}
              </label>
            ))}
            <button type="button" onClick={loadLedger} className="self-end rounded-md bg-odc-800 px-3 py-2 text-sm font-medium text-white">Filter</button>
          </div>
          <LedgerTable rows={ledger} />
        </section>
      )}

      {tab === 'transfers' && (
        <section className="space-y-3">
          <p className="text-sm text-gray-600">Each row left Guardian-owned 3PL stock and moved into Open Distribution / Business Central ownership. The OD PO is the audit key.</p>
          <LedgerTable rows={transfers} />
        </section>
      )}

      {tab === 'counts' && (
        <section className="grid gap-4 lg:grid-cols-2">
          <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
            <h2 className="text-lg font-semibold text-gray-900">Physical count</h2>
            <p className="mt-1 text-sm text-gray-500">Count Guardian-owned units only. Do not include product already transferred to OD / BC stock.</p>
            {canEdit && !countSession && <button type="button" onClick={startCount} className="mt-3 rounded-md bg-odc-800 px-3 py-2 text-sm font-medium text-white">Start count</button>}
            {countSession && (
              <div className="mt-3 space-y-3">
                <p className="text-sm text-gray-600">Session {countSession.id} · {countSession.status}</p>
                <div className="max-h-96 overflow-auto">
                  <table className="min-w-full text-sm">
                    <thead><tr className="text-left text-xs uppercase text-gray-500"><th className="py-1">SKU</th><th>Guardian 3PL</th><th>Counted</th><th>Variance</th></tr></thead>
                    <tbody>
                      {(countSession.lines?.length ? countSession.lines : items).map((row) => {
                        const sku = row.sku
                        const ledgerQty = row.guardian_owned_3pl
                        const counted = countDraft[sku] ?? row.counted_qty ?? ledgerQty
                        return (
                          <tr key={sku} className="border-t border-gray-100">
                            <td className="py-1 font-medium">{sku}</td>
                            <td>{ledgerQty}</td>
                            <td>
                              <input type="number" value={counted} onChange={(event) => setCountDraft({ ...countDraft, [sku]: event.target.value })} className="w-20 rounded border border-gray-300 px-2 py-1" disabled={countSession.status !== 'open'} />
                            </td>
                            <td>{Number(counted) - Number(ledgerQty || 0)}</td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
                {canEdit && countSession.status === 'open' && (
                  <div className="flex gap-2">
                    <button type="button" onClick={saveAndPreviewCount} className="rounded-md border border-gray-300 px-3 py-2 text-sm">Preview variances</button>
                    <button type="button" onClick={postCount} className="rounded-md bg-odc-800 px-3 py-2 text-sm font-medium text-white">Post adjustments</button>
                  </div>
                )}
              </div>
            )}
          </div>
          <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
            <h2 className="text-lg font-semibold text-gray-900">Guardian GUAB reconciliation</h2>
            <p className="mt-1 text-sm text-gray-500">Paste Guardian’s GUAB – Alberta on-hand CSV. Columns: sku, on_hand.</p>
            <textarea value={reconText} onChange={(event) => setReconText(event.target.value)} rows="8" className="mt-3 w-full rounded-md border border-gray-300 p-2 text-sm" placeholder={'sku,on_hand\n928V,4'} />
            <button type="button" onClick={runReconcile} className="mt-2 rounded-md bg-odc-800 px-3 py-2 text-sm font-medium text-white">Compare</button>
            {recon && (
              <div className="mt-3 text-sm">
                <p>{recon.matched} matched · {recon.mismatched} mismatched</p>
                <ul className="mt-2 max-h-64 space-y-1 overflow-auto">
                  {(recon.mismatches || []).map((row) => (
                    <li key={`${row.sku}-${row.status}`} className="rounded bg-amber-50 px-2 py-1">{row.sku}: portal {row.guardian_owned_3pl} vs Guardian {row.guardian_guab_on_hand ?? 'missing'} ({row.status})</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </section>
      )}

      {tab === 'catalog' && (
        <section className="space-y-4">
          {canEdit && (
            <form onSubmit={saveSku} className="grid gap-3 rounded-lg border border-gray-200 bg-white p-4 shadow-sm md:grid-cols-3">
              <input required value={skuForm.sku} onChange={(event) => setSkuForm({ ...skuForm, sku: event.target.value })} placeholder="Guardian SKU" className="rounded-md border border-gray-300 px-3 py-2 text-sm" />
              <input value={skuForm.bc_item_number} onChange={(event) => setSkuForm({ ...skuForm, bc_item_number: event.target.value })} placeholder="BC item number" className="rounded-md border border-gray-300 px-3 py-2 text-sm" />
              <input value={skuForm.description} onChange={(event) => setSkuForm({ ...skuForm, description: event.target.value })} placeholder="Description" className="rounded-md border border-gray-300 px-3 py-2 text-sm" />
              <select value={skuForm.category} onChange={(event) => setSkuForm({ ...skuForm, category: event.target.value })} className="rounded-md border border-gray-300 px-3 py-2 text-sm">
                <option>Operator</option><option>Rail</option><option>Accessory</option><option>Parts</option>
              </select>
              <label className="flex items-center gap-2 text-sm text-gray-700"><input type="checkbox" checked={skuForm.track_serials} onChange={(event) => setSkuForm({ ...skuForm, track_serials: event.target.checked })} /> Track serials</label>
              <button type="submit" className="rounded-md bg-odc-800 px-3 py-2 text-sm font-medium text-white">Add / update SKU</button>
            </form>
          )}
          <div className="overflow-x-auto rounded-lg border border-gray-200 bg-white shadow-sm">
            <table className="min-w-full text-sm">
              <thead className="bg-gray-50 text-left text-xs uppercase text-gray-500">
                <tr><th className="px-3 py-2">SKU</th><th className="px-3 py-2">BC item</th><th className="px-3 py-2">Source</th><th className="px-3 py-2">Description</th><th className="px-3 py-2"></th></tr>
              </thead>
              <tbody>
                {items.map((row) => (
                  <tr key={row.sku} className="border-t border-gray-100">
                    <td className="px-3 py-2 font-medium">{row.sku}</td>
                    <td className="px-3 py-2">{row.bc_item_number || '—'}</td>
                    <td className="px-3 py-2">{row.source}{row.staff_edited ? ' · edited' : ''}</td>
                    <td className="px-3 py-2">{row.description}</td>
                    <td className="px-3 py-2 text-right">{canEdit && <button type="button" onClick={() => archiveSku(row.sku)} className="text-sm text-red-700">Archive</button>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {tab === 'reports' && (
        <section className="space-y-3 rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
          <div className="flex flex-wrap items-end gap-3">
            <label className="text-sm text-gray-600">Start<input type="date" value={reportRange.start} onChange={(event) => setReportRange({ ...reportRange, start: event.target.value })} className="mt-1 block rounded-md border border-gray-300 px-3 py-2 text-sm" /></label>
            <label className="text-sm text-gray-600">End<input type="date" value={reportRange.end} onChange={(event) => setReportRange({ ...reportRange, end: event.target.value })} className="mt-1 block rounded-md border border-gray-300 px-3 py-2 text-sm" /></label>
            <button type="button" onClick={loadReport} className="rounded-md bg-odc-800 px-3 py-2 text-sm font-medium text-white">Build report</button>
            <button type="button" onClick={downloadReport} className="rounded-md border border-gray-300 px-3 py-2 text-sm">Download CSV</button>
          </div>
          {report && (
            <>
              <textarea readOnly value={report.summary_text} rows="9" className="w-full rounded-md border border-gray-300 p-2 text-sm" />
              <button type="button" onClick={() => navigator.clipboard.writeText(report.summary_text)} className="rounded-md border border-gray-300 px-3 py-2 text-sm">Copy summary</button>
            </>
          )}
        </section>
      )}

      {canManageTv && (
        <section className="rounded-lg border border-gray-200 bg-white p-4 text-sm shadow-sm">
          <div className="flex items-center justify-between gap-3">
            <h2 className="font-semibold text-gray-900">TV links</h2>
            <button type="button" onClick={createTvLink} className="rounded-md border border-gray-300 px-3 py-1.5">Create TV link</button>
          </div>
          {freshToken && <p className="mt-2 break-all text-emerald-800">Give the TV this path once: {freshToken.path}</p>}
          <ul className="mt-2 space-y-1 text-gray-600">
            {tokens.map((token) => <li key={token.id}>{token.name} · {token.prefix} · {token.status}</li>)}
          </ul>
        </section>
      )}

      {moveOpen && (
        <div className="fixed inset-0 z-40 flex items-center justify-center bg-gray-900/40 p-4">
          <form onSubmit={submitMove} className="w-full max-w-lg space-y-3 rounded-lg bg-white p-5 shadow-xl">
            <h2 className="text-lg font-semibold text-gray-900">{MOVEMENT_LABELS[move.movement_type]}</h2>
            {move.movement_type === 'od_purchase_from_3pl' && (
              <p className="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-950">This deducts Guardian-owned 3PL stock and records the transfer to Open Distribution. It does not write Business Central.</p>
            )}
            <select value={move.sku} onChange={(event) => setMove({ ...move, sku: event.target.value })} required className="w-full rounded-md border border-gray-300 px-3 py-2 text-sm">
              <option value="">Select SKU</option>
              {items.map((row) => <option key={row.sku} value={row.sku}>{row.sku} — {row.description}</option>)}
            </select>
            <div className="grid grid-cols-2 gap-3">
              <input type="number" required value={move.quantity} onChange={(event) => setMove({ ...move, quantity: event.target.value })} className="rounded-md border border-gray-300 px-3 py-2 text-sm" />
              <input type="date" value={move.event_date} onChange={(event) => setMove({ ...move, event_date: event.target.value })} className="rounded-md border border-gray-300 px-3 py-2 text-sm" />
            </div>
            <input value={move.guardian_so} onChange={(event) => setMove({ ...move, guardian_so: event.target.value })} placeholder="Guardian SO" className="w-full rounded-md border border-gray-300 px-3 py-2 text-sm" />
            <input value={move.od_po} onChange={(event) => setMove({ ...move, od_po: event.target.value })} placeholder={move.movement_type === 'od_purchase_from_3pl' ? 'OD PO (required)' : 'OD PO'} required={move.movement_type === 'od_purchase_from_3pl'} className="w-full rounded-md border border-gray-300 px-3 py-2 text-sm" />
            <input value={move.container_ref} onChange={(event) => setMove({ ...move, container_ref: event.target.value })} placeholder="Container" className="w-full rounded-md border border-gray-300 px-3 py-2 text-sm" />
            <input value={move.customer_name} onChange={(event) => setMove({ ...move, customer_name: event.target.value })} placeholder="Customer" className="w-full rounded-md border border-gray-300 px-3 py-2 text-sm" />
            <input value={move.serial_numbers} onChange={(event) => setMove({ ...move, serial_numbers: event.target.value })} placeholder="Serial numbers, comma separated" className="w-full rounded-md border border-gray-300 px-3 py-2 text-sm" />
            <textarea value={move.notes} onChange={(event) => setMove({ ...move, notes: event.target.value })} placeholder="Notes" className="w-full rounded-md border border-gray-300 px-3 py-2 text-sm" />
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setMoveOpen(false)} className="rounded-md border border-gray-300 px-3 py-2 text-sm">Cancel</button>
              <button type="submit" disabled={saving} className="rounded-md bg-odc-800 px-3 py-2 text-sm font-medium text-white">Post movement</button>
            </div>
          </form>
        </div>
      )}
    </div>
  )
}

function LedgerTable({ rows }) {
  return (
    <div className="overflow-x-auto rounded-lg border border-gray-200 bg-white shadow-sm">
      <table className="min-w-full text-sm">
        <thead className="bg-gray-50 text-left text-xs uppercase tracking-wide text-gray-500">
          <tr>
            <th className="px-3 py-2">Date</th>
            <th className="px-3 py-2">SKU</th>
            <th className="px-3 py-2">Type</th>
            <th className="px-3 py-2">Qty</th>
            <th className="px-3 py-2">Ownership</th>
            <th className="px-3 py-2">Guardian SO</th>
            <th className="px-3 py-2">OD PO</th>
            <th className="px-3 py-2">Container</th>
            <th className="px-3 py-2">Customer</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.id} className="border-t border-gray-100">
              <td className="px-3 py-2">{row.event_date}</td>
              <td className="px-3 py-2 font-medium">{row.sku}</td>
              <td className="px-3 py-2">{MOVEMENT_LABELS[row.movement_type] || row.movement_type}</td>
              <td className="px-3 py-2">{row.quantity_delta}</td>
              <td className="px-3 py-2">{row.ownership_label}</td>
              <td className="px-3 py-2">{row.guardian_so || '—'}</td>
              <td className="px-3 py-2">{row.od_po || '—'}</td>
              <td className="px-3 py-2">{row.container_ref || '—'}</td>
              <td className="px-3 py-2">{row.customer_name || '—'}</td>
            </tr>
          ))}
          {rows.length === 0 && <tr><td colSpan="9" className="px-3 py-8 text-center text-gray-500">No movements yet.</td></tr>}
        </tbody>
      </table>
    </div>
  )
}
