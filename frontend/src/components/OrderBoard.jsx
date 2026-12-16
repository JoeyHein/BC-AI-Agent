import { useEffect, useMemo, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { orderBoardApi } from '../api/client'
import { useAuth } from '../contexts/AuthContext'

const REFRESH_MS = 180000
const SHOP_TZ = 'America/Regina'

const ELEVATED_OFFLINE = {
  connected: false,
  reason: 'Not connected. Set ELEVATED_DOORS_BASE_URL to https://elevated-doors.com and ELEVATED_DOORS_COOKIE to a Better Auth session for a Medicine Hat branch manager or dispatcher. These routes have no service key.',
  panels: [
    {
      id: 'today',
      title: 'Today',
      endpoint: 'GET https://elevated-doors.com/api/v1/dispatch/board?date=YYYY-MM-DD',
      auth: 'Better Auth session on a branch. Role manager or dispatcher. Corporate sessions are rejected.',
      items: [],
      summary: null,
      error: null,
    },
    {
      id: 'upcoming',
      title: 'Upcoming',
      endpoint: 'GET https://elevated-doors.com/api/v1/dashboard/owner?period=7d',
      auth: 'Better Auth session. Role corporate_admin, manager, or dispatcher. Count is data.tiles.bookingsFuture.',
      items: [],
      summary: null,
      error: null,
    },
    {
      id: 'quotes',
      title: 'Open quotes',
      endpoint: 'GET https://elevated-doors.com/api/v1/quotes',
      auth: 'Better Auth session. Open means status draft, priced, or committed.',
      items: [],
      summary: null,
      error: null,
    },
    {
      id: 'invoices',
      title: 'Unpaid invoices',
      endpoint: 'GET https://elevated-doors.com/api/v1/invoices?status=finalized and status=sent',
      auth: 'Better Auth session. Not a technician. Owner dashboard data.tiles.openArCents is the same total.',
      items: [],
      summary: null,
      error: null,
    },
  ],
}

const ROW_CLASS = {
  red: 'bg-red-100 border-l-red-600',
  unsent: 'bg-orange-100 border-l-orange-500',
  blue: 'bg-blue-100 border-l-blue-600',
  purple: 'bg-purple-100 border-l-purple-600',
  green: 'bg-green-100 border-l-green-600',
}

const DOT = {
  red: 'bg-red-600',
  unsent: 'bg-orange-500',
  blue: 'bg-blue-600',
  purple: 'bg-purple-600',
  green: 'bg-green-600',
}

function sampleMode() {
  return import.meta.env.DEV && new URLSearchParams(window.location.search).get('sample') === '1'
}

function formatDate(value) {
  if (!value) return '—'
  const [year, month, day] = value.split('-').map(Number)
  if (!year || !month || !day) return value
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: SHOP_TZ,
    month: 'short',
    day: 'numeric',
  }).format(new Date(Date.UTC(year, month - 1, day, 18)))
}

function formatWhen(value) {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: SHOP_TZ,
    hour: 'numeric',
    minute: '2-digit',
  }).format(date)
}

function formatMoney(value) {
  if (value == null) return '—'
  return new Intl.NumberFormat('en-CA', {
    style: 'currency',
    currency: 'CAD',
    maximumFractionDigits: 0,
  }).format(value)
}

function sentLabel(row) {
  if (!row.purchase_order) return '—'
  if (!row.po_sent) return 'Not sent'
  if (row.po_sent_on) return formatDate(row.po_sent_on)
  return 'Sent'
}

function needLabel(row) {
  const parts = []
  if (row.requested_date) parts.push(`Req ${formatDate(row.requested_date)}`)
  if (row.promised_date) parts.push(`Prom ${formatDate(row.promised_date)}`)
  return parts.join(' · ') || '—'
}

function Legend({ legend, counts, large }) {
  return (
    <ul className={`flex flex-wrap gap-2 ${large ? 'text-base' : 'text-sm'}`}>
      {(legend || []).map((item) => (
        <li key={item.colour} className="inline-flex items-center gap-2 rounded-full bg-white/90 px-3 py-1 text-gray-800 shadow-sm" title={item.detail}>
          <span className={`inline-block h-3 w-3 rounded-full ${DOT[item.colour] || 'bg-gray-400'}`} />
          <span className="font-medium">{item.label}</span>
          <span className="text-gray-500">{counts?.[item.colour] ?? 0}</span>
        </li>
      ))}
    </ul>
  )
}

function CountLine({ board }) {
  if (!board) return null
  const match = board.counts_match
    ? 'Every sales order is on the board.'
    : `Missing ${((board.sales_orders_missing || []).slice(0, 5).join(', ')) || 'some sales orders'}.`
  return (
    <p className="text-sm text-gray-600">
      <span className="font-semibold text-gray-900">{board.sales_order_count} sales orders</span>
      {' · '}
      {board.row_count} rows
      {' · '}
      {match}
      {board.cache?.stale ? ' · Showing the last Business Central read.' : ''}
    </p>
  )
}

export default function OrderBoard() {
  const location = useLocation()
  const tv = location.pathname === '/order-board/tv'
  const { can } = useAuth()
  const sample = sampleMode()
  const canManage = can('users.manage')
  const editable = !tv && (sample || can('sales_orders.edit'))
  const [clock, setClock] = useState(() => new Date())
  const [board, setBoard] = useState(null)
  const [elevated, setElevated] = useState(ELEVATED_OFFLINE)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [colour, setColour] = useState('all')
  const [customer, setCustomer] = useState('')
  const [salesOrder, setSalesOrder] = useState('')
  const [tokens, setTokens] = useState([])
  const [tokenName, setTokenName] = useState('Office TV')
  const [freshToken, setFreshToken] = useState(null)
  const [saving, setSaving] = useState('')
  const [showNotes, setShowNotes] = useState(false)
  const [openNotes, setOpenNotes] = useState({})

  async function load() {
    if (sample) {
      const mod = await import('./orderBoardSample.js')
      setBoard(mod.buildSampleBoard())
      setElevated(mod.sampleElevated)
      setError('')
      setLoading(false)
      return
    }
    try {
      const params = new URLSearchParams(window.location.search)
      const kiosk = params.get('kiosk') || ''
      const headers = {}
      if (kiosk) headers['X-Order-Board-Token'] = kiosk
      const [response, side] = await Promise.all([
        orderBoardApi.board(headers),
        orderBoardApi.elevated(headers).catch(() => ({ data: ELEVATED_OFFLINE })),
      ])
      setBoard(response.data)
      setElevated(side.data || ELEVATED_OFFLINE)
      setError('')
    } catch (err) {
      const status = err.response?.status
      if (status === 401) setError('This TV link is not valid. Ask an admin for a new order-board link.')
      else if (status === 403) setError('This TV link was revoked.')
      else setError(err.response?.data?.detail || 'The order board could not be loaded.')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load()
    const timer = window.setInterval(load, REFRESH_MS)
    return () => window.clearInterval(timer)
    // The kiosk token is in the URL for the life of the page.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const filtered = useMemo(() => {
    const rows = board?.rows || []
    const cust = customer.trim().toLowerCase()
    const so = salesOrder.trim().toLowerCase()
    return rows.filter((row) => {
      if (colour !== 'all' && row.colour !== colour) return false
      if (cust && !String(row.customer_name || '').toLowerCase().includes(cust)) return false
      if (so && !String(row.sales_order || '').toLowerCase().includes(so)) return false
      return true
    })
  }, [board, colour, customer, salesOrder])

  useEffect(() => {
    const timer = window.setInterval(() => setClock(new Date()), 30000)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    if (sample || tv || !canManage) return undefined
    orderBoardApi.tokens().then((response) => setTokens(response.data.tokens || [])).catch(() => setTokens([]))
    return undefined
  }, [sample, tv, canManage])

  async function saveRow(row, stock, note, extra = {}) {
    setSaving(row.sales_order)
    try {
      if (sample) {
        if (extra.ignore_po) {
          setBoard((current) => ({
            ...current,
            rows: (current.rows || []).filter((item) => !(item.sales_order === row.sales_order && item.purchase_order === extra.ignore_po)),
          }))
          return
        }
        if (extra.vendor_ack != null || extra.vendor_ack_on != null || extra.expected_on != null) {
          setBoard((current) => ({
            ...current,
            rows: (current.rows || []).map((item) => (item.id === row.id ? {
              ...item,
              vendor_ack: extra.vendor_ack != null ? extra.vendor_ack : item.vendor_ack,
              vendor_ack_on: extra.vendor_ack_on != null ? extra.vendor_ack_on : item.vendor_ack_on,
              expected_on: extra.expected_on != null ? extra.expected_on : item.expected_on,
              note,
              stock,
            } : item)),
          }))
          return
        }
        if (extra.link_po) {
          setBoard((current) => ({
            ...current,
            rows: [...(current.rows || []), {
              ...row,
              id: `${row.sales_order}|${extra.link_po}`,
              purchase_order: extra.link_po,
              vendor_name: extra.link_vendor || '',
              colour: 'red',
              status_label: 'Not sent',
              badges: ['Not sent'],
              po_sent: false,
              po_status: 'Manual',
              link_origin: 'manual',
            }],
          }))
          return
        }
        const mod = await import('./orderBoardSample.js')
        setBoard((current) => mod.applyStock(current, row.sales_order, stock, note))
        return
      }
      const response = await orderBoardApi.save(row.sales_order, { stock, note, ...extra })
      setBoard(response.data.board)
    } catch (err) {
      setError(err.response?.data?.detail || 'The stock mark could not be saved.')
    } finally {
      setSaving('')
    }
  }

  async function createLink() {
    const response = await orderBoardApi.createKiosk({ name: tokenName.trim() || 'Office TV' })
    setFreshToken(response.data)
    setTokens((current) => [{ ...response.data, token: undefined }, ...current])
    setTokenName('Office TV')
  }

  async function revoke(id) {
    await orderBoardApi.revokeKiosk(id)
    setTokens((current) => current.map((token) => (token.id === id ? { ...token, status: 'revoked' } : token)))
    setFreshToken(null)
  }

  if (loading) {
    return <div className={tv ? 'flex h-screen items-center justify-center text-2xl text-gray-500' : 'p-8 text-gray-500'}>Loading the order board…</div>
  }

  if (error && !board) {
    return (
      <div className={tv ? 'flex h-screen items-center justify-center p-8' : 'p-6'}>
        <p className="max-w-xl text-center text-lg text-red-800">{error}</p>
      </div>
    )
  }

  if (tv) {
    return (
      <div className="grid h-screen overflow-hidden bg-white text-gray-950" style={{ gridTemplateColumns: '65% 35%' }}>
        <section className="flex min-h-0 min-w-0 flex-col border-r border-gray-300">
          <SyncBanner sync={board.sync} forceStale={sample && new URLSearchParams(location.search).get('stale') === '1'} />
          <header className="flex items-center justify-between gap-3 bg-odc-900 px-3 py-1.5 text-white">
            <div className="min-w-0">
              <p className="text-[10px] font-semibold uppercase tracking-widest text-white/70">Open Distribution</p>
              <h1 className="text-xl font-semibold leading-none">Orders</h1>
            </div>
            <Legend legend={board.legend} counts={board.colour_counts} />
            <div className="text-right">
              <p className="text-lg font-semibold leading-none">{formatWhen(clock.toISOString())}</p>
              <p className="text-[11px] text-white/80">{board.sales_order_count} sales orders · {board.row_count} rows</p>
            </div>
          </header>
          <OrderTable
            rows={board.rows || []}
            dense
            showNotes={showNotes}
            openNotes={openNotes}
            onToggleNotes={() => setShowNotes((value) => !value)}
            onToggleRow={(id) => setOpenNotes((current) => ({ ...current, [id]: !current[id] }))}
          />
        </section>
        <ElevatedSide data={elevated} clock={formatWhen(clock.toISOString())} />
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold text-gray-900">Order board</h1>
          <CountLine board={board} />
          <p className="mt-1 max-w-3xl text-sm text-gray-500">{board.sent_note}</p>
        </div>
        <div className="flex gap-2">
          <button type="button" onClick={load} className="rounded-md border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50">
            Refresh
          </button>
          <Link
            to={sample ? '/order-board/tv?sample=1' : '/order-board/tv'}
            className="rounded-md bg-odc-800 px-3 py-2 text-sm font-medium text-white hover:bg-odc-900"
          >
            Open TV view
          </Link>
        </div>
      </div>
      {error && <p className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">{error}</p>}
      <WarningPanel warnings={board.warnings} />
      <Scorecard cards={board.scorecard} />
      <ShipSchedule items={board.ship_schedule} />
      <SlipDraft draft={board.packing_slip_draft} />
      <ShipNotices notices={board.ship_notices} />
      <DriftReport drift={board.drift} />
      <Legend legend={board.legend} counts={board.colour_counts} />
      <div className="flex flex-wrap gap-3">
        <label className="text-sm text-gray-600">
          Colour
          <select aria-label="Filter by colour" value={colour} onChange={(event) => setColour(event.target.value)} className="mt-1 block min-h-10 rounded-md border border-gray-300 bg-white px-3 text-sm">
            <option value="all">All colours</option>
            {(board.legend || []).map((item) => (
              <option key={item.colour} value={item.colour}>{item.label}</option>
            ))}
          </select>
        </label>
        <label className="text-sm text-gray-600">
          Customer
          <input aria-label="Filter by customer" value={customer} onChange={(event) => setCustomer(event.target.value)} placeholder="Customer name" className="mt-1 block min-h-10 rounded-md border border-gray-300 px-3 text-sm" />
        </label>
        <label className="text-sm text-gray-600">
          Sales order
          <input aria-label="Filter by sales order" value={salesOrder} onChange={(event) => setSalesOrder(event.target.value)} placeholder="SO-001410" className="mt-1 block min-h-10 w-40 rounded-md border border-gray-300 px-3 text-sm" />
        </label>
        <p className="self-end pb-2 text-sm text-gray-500">Showing {filtered.length} of {board.row_count}</p>
        <button type="button" onClick={() => setShowNotes((value) => !value)} className="self-end rounded-md border border-gray-300 bg-white px-3 py-2 text-sm">
          {showNotes ? 'Hide notes' : 'Show notes'}
        </button>
      </div>
      <div className="overflow-x-auto rounded-lg border border-gray-200 bg-white shadow-sm">
        <OrderTable
          rows={filtered}
          editable={editable}
          saving={saving}
          onSave={saveRow}
          showNotes={showNotes}
          openNotes={openNotes}
          onToggleRow={(id) => setOpenNotes((current) => ({ ...current, [id]: !current[id] }))}
        />
      </div>
      <p className="max-w-4xl text-xs text-gray-500">{board.linking_note} Amount is the sales order total and is counted once when an order has more than one purchase order. Updated {formatWhen(board.generated_at)}.</p>
      {canManage && !sample && (
        <section className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
          <h2 className="text-lg font-semibold text-gray-900">TV link</h2>
          <p className="mt-1 max-w-3xl text-sm text-gray-600">
            The office TV should open this link, not a staff login. The link can only read the board. It cannot mark stock, change a document, or open the rest of the portal. It stays valid until you revoke it.
          </p>
          <div className="mt-3 flex flex-wrap items-end gap-2">
            <label className="text-sm text-gray-600">
              Name
              <input aria-label="TV link name" value={tokenName} onChange={(event) => setTokenName(event.target.value)} className="mt-1 block min-h-10 rounded-md border border-gray-300 px-3 text-sm" />
            </label>
            <button type="button" onClick={createLink} className="rounded-md bg-odc-800 px-3 py-2 text-sm font-medium text-white">
              Create TV link
            </button>
          </div>
          {freshToken && (
            <p className="mt-3 break-all rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-950">
              Copy this once. It is not shown again. {window.location.origin}{freshToken.path}
            </p>
          )}
          <ul className="mt-3 divide-y divide-gray-100 text-sm">
            {tokens.map((token) => (
              <li key={token.id} className="flex items-center justify-between gap-3 py-2">
                <span>{token.name} · {token.prefix}… · {token.status}</span>
                {token.status === 'active' && (
                  <button type="button" onClick={() => revoke(token.id)} className="text-red-700 hover:underline">Revoke</button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  )
}

function SyncBanner({ sync, forceStale }) {
  if (!sync && !forceStale) return null
  const stale = forceStale || sync?.stale
  const mail = sync?.mail
  return (
    <>
      {stale && (
        <div className="bg-red-600 px-3 py-2 text-center text-lg font-bold text-white">
          Stale data. {sync?.last_success_at ? `Last good sync ${formatWhen(sync.last_success_at)}.` : 'No successful sync yet.'}
          {sync?.last_error ? ` ${sync.last_error}` : ''}
        </div>
      )}
      {mail?.status === 'skipped' && (
        <div className="bg-amber-300 px-3 py-1 text-center text-sm font-semibold text-gray-950">
          Outlook not scanned. {mail.detail}
        </div>
      )}
    </>
  )
}

function splitForTv(board) {
  const fromServer = board?.tv
  if (fromServer?.problems && fromServer?.moving) {
    return {
      problems: fromServer.problems,
      moving: fromServer.moving,
      finished: fromServer.finished_sales_orders || [],
    }
  }
  const problems = []
  const moving = []
  const green = []
  for (const row of board?.rows || []) {
    if (row.colour === 'green') green.push(row)
    else if (row.colour === 'red' || row.colour === 'unsent') problems.push(row)
    else moving.push(row)
  }
  const active = new Set([...problems, ...moving].map((row) => row.sales_order))
  const finished = []
  for (const row of green) {
    if (!active.has(row.sales_order) && !finished.includes(row.sales_order)) finished.push(row.sales_order)
  }
  return { problems, moving, finished }
}

const COLS = 'minmax(7rem,1.2fr) minmax(6.2rem,0.8fr) minmax(5rem,0.7fr) minmax(8rem,1.1fr) minmax(4.2rem,0.6fr) minmax(24rem,2.4fr) minmax(4.2rem,0.55fr) minmax(4.2rem,0.55fr) minmax(4.6rem,0.6fr) 1.6rem'

const PILL = {
  red: 'bg-red-600 text-white',
  blue: 'bg-blue-700 text-white',
  purple: 'bg-purple-700 text-white',
  green: 'bg-green-700 text-white',
}

// Fits "SO-888714 / SO-888715 · Dec 4" and "Acknowledged by Cardinal · 201042".
const ACK_LINE_MAX = 36

function shortenAckLine(ack, when) {
  const full = when ? `${ack} · ${when}` : (ack || '—')
  if (full.length <= ACK_LINE_MAX) return full
  if (!when) return `${ack.slice(0, ACK_LINE_MAX - 1)}…`
  const suffix = ` · ${when}`
  const room = Math.max(6, ACK_LINE_MAX - suffix.length - 1)
  return `${ack.slice(0, room)}…${suffix}`
}

function AckCell({ row, className }) {
  if (row.ack_overdue) {
    const sent = row.ack_reminder_on ? formatDate(row.ack_reminder_on) : 'not yet'
    const title = `No ack after ${row.ack_overdue_days} days, reminder sent ${sent}`
    const detail = row.ack_reminder_on ? 'PO reminder' : 'overdue'
    return (
      <div className={`${className} whitespace-nowrap font-semibold text-red-700`} title={title}>
        Pending · {detail}
      </div>
    )
  }
  const ack = (row.vendor_ack || '').trim()
  const when = ack ? formatDate(row.vendor_ack_on) : ''
  const dated = Boolean(ack && when && when !== '—')
  const full = [ack, dated ? when : '', row.vendor_ack_source].filter(Boolean).join(' · ')
  const shown = shortenAckLine(ack, dated ? when : '')
  return (
    <div className={`${className} whitespace-nowrap`} title={full || undefined}>
      {shown}
    </div>
  )
}

function Communications({ row }) {
  const [items, setItems] = useState(row.communications || null)
  const [error, setError] = useState('')
  useEffect(() => {
    if (!row.purchase_order) {
      setItems([])
      return undefined
    }
    if (sampleMode()) {
      setItems(row.communications || [])
      return undefined
    }
    const kiosk = new URLSearchParams(window.location.search).get('kiosk') || ''
    const headers = kiosk ? { 'X-Order-Board-Token': kiosk } : {}
    let cancelled = false
    orderBoardApi.communications(row.purchase_order, headers)
      .then((response) => {
        if (!cancelled) setItems(response.data.communications || [])
      })
      .catch((err) => {
        if (!cancelled) setError(err.response?.data?.detail || 'Communications could not be loaded.')
      })
    return () => { cancelled = true }
  }, [row.purchase_order, row.communications])
  if (!row.purchase_order) return null
  return (
    <div className="px-2 pb-1 text-[11px] text-gray-800">
      <p className="font-semibold text-gray-600">Communications</p>
      {error && <p className="text-red-700">{error}</p>}
      {items == null && !error && <p>Loading…</p>}
      {items && items.length === 0 && <p>No vendor mail logged for {row.purchase_order}.</p>}
      {items && items.map((item) => (
        <p key={`${item.message_id}-${item.so_number}`} className="truncate" title={item.snippet || ''}>
          <span className="font-semibold">{item.direction === 'outbound' ? 'Out' : 'In'}</span>
          {' '}
          {item.occurred_at ? formatDate(String(item.occurred_at).slice(0, 10)) : '—'}
          {' '}
          {item.web_link ? <a className="underline" href={item.web_link}>{item.subject || item.kind}</a> : (item.subject || item.kind)}
          {item.attachment_names?.length > 0 && (
            <span>
              {' '}
              {item.attachments?.length
                ? item.attachments.map((file) => file.reference
                  ? <a key={file.reference} className="underline" href={item.web_link || undefined} title={file.reference}>{file.name || 'file'}</a>
                  : (file.name || 'file'))
                : item.attachment_names.join(', ')}
            </span>
          )}
        </p>
      ))}
    </div>
  )
}

function noteText(row) {
  const parts = []
  if (row.note) parts.push(row.note)
  if (row.work_description && row.work_description !== row.vendor_ack) parts.push(row.work_description)
  return parts.join(' · ')
}

function DriftReport({ drift }) {
  if (!drift) return null
  return (
    <section className="rounded-lg border border-gray-200 bg-white px-4 py-3">
      <h2 className="text-sm font-semibold text-gray-900">Excel drift</h2>
      {!drift.snapshot ? (
        <p className="mt-1 text-sm text-gray-600">No Excel snapshot yet. The Excel import is unchanged.</p>
      ) : drift.mismatch_count === 0 ? (
        <p className="mt-1 text-sm text-gray-600">The snapshot matches the board.</p>
      ) : (
        <ul className="mt-2 space-y-1 text-sm text-gray-800">
          {drift.mismatches.slice(0, 8).map((row) => (
            <li key={`${row.kind}|${row.sales_order}|${row.purchase_order}`}>
              {row.sales_order} {row.purchase_order} · {row.kind === 'colour' ? `Excel ${row.excel_colour}, board ${row.board_colour}` : row.kind.replaceAll('_', ' ')}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

function ShipNotices({ notices }) {
  const items = notices || []
  if (!items.length) return null
  return (
    <section className="rounded-lg border border-gray-200 bg-white px-4 py-3">
      <h2 className="text-sm font-semibold text-gray-900">Customer ship notices</h2>
      <p className="mt-1 text-xs text-gray-500">Drafts for approval. Nothing is emailed from this board.</p>
      <ul className="mt-2 space-y-1 text-sm text-gray-800">
        {items.slice(0, 8).map((item) => (
          <li key={item.sales_order}>{item.subject}</li>
        ))}
      </ul>
    </section>
  )
}

function SlipDraft({ draft }) {
  if (!draft || !draft.line_count) return null
  return (
    <section className="rounded-lg border border-gray-200 bg-white px-4 py-3">
      <h2 className="text-sm font-semibold text-gray-900">Friday packing slips</h2>
      <p className="mt-1 text-xs text-gray-500">Draft only. Nothing is emailed from this board.</p>
      <pre className="mt-2 whitespace-pre-wrap text-sm text-gray-800">{draft.body}</pre>
    </section>
  )
}

function ShipSchedule({ items }) {
  const rows = items || []
  if (!rows.length) return null
  return (
    <section className="rounded-lg border border-gray-200 bg-white px-4 py-3">
      <h2 className="text-sm font-semibold text-gray-900">Ship schedule</h2>
      <p className="mt-1 text-xs text-gray-500">Upwardor is the ack date plus 3 weeks. A date the vendor named replaces that.</p>
      <ul className="mt-2 space-y-1 text-sm text-gray-800">
        {rows.slice(0, 8).map((row) => (
          <li key={`${row.sales_order}|${row.purchase_order}`}>
            {row.sales_order} · {row.promised_ship_on} · {row.vendor_name} · {row.promised_ship_source === 'vendor' ? 'vendor date' : 'ack + 3 weeks'}
          </li>
        ))}
      </ul>
    </section>
  )
}

function Scorecard({ cards }) {
  const items = cards || []
  if (!items.length) return null
  return (
    <section className="rounded-lg border border-gray-200 bg-white px-4 py-3">
      <h2 className="text-sm font-semibold text-gray-900">Vendor scorecard</h2>
      <p className="mt-1 text-xs text-gray-500">Ack target is 3 days from the sent email. Upwardor ship target is 3 weeks from the ack.</p>
      <div className="mt-2 overflow-x-auto">
        <table className="min-w-full text-left text-sm">
          <thead className="text-xs uppercase text-gray-500">
            <tr>
              <th className="py-1 pr-4">Vendor</th>
              <th className="py-1 pr-4">Ack median</th>
              <th className="py-1 pr-4">Late acks</th>
              <th className="py-1 pr-4">Ship median</th>
              <th className="py-1">Late ships</th>
            </tr>
          </thead>
          <tbody>
            {items.map((card) => (
              <tr key={card.vendor} className="border-t border-gray-100">
                <td className="py-1 pr-4">{card.vendor}</td>
                <td className="py-1 pr-4">{card.ack_days_median == null ? '—' : `${card.ack_days_median}d / ${card.ack_target_days}d`}</td>
                <td className="py-1 pr-4">{card.late_acks}</td>
                <td className="py-1 pr-4">{card.ship_days_median == null ? '—' : `${card.ship_days_median}d${card.ship_target_days ? ` / ${card.ship_target_days}d` : ''}`}</td>
                <td className="py-1">{card.late_ships}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function WarningPanel({ warnings }) {
  const items = warnings || []
  return (
    <section className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3">
      <h2 className="text-sm font-semibold text-amber-950">Data looks wrong</h2>
      {items.length === 0 ? (
        <p className="mt-1 text-sm text-amber-900">No rows are flagged.</p>
      ) : (
        <ul className="mt-2 space-y-1 text-sm text-amber-950">
          {items.slice(0, 12).map((item) => (
            <li key={`${item.code}|${item.sales_order}|${item.purchase_order}`}>{item.message}</li>
          ))}
          {items.length > 12 && <li>{items.length - 12} more</li>}
        </ul>
      )}
    </section>
  )
}

function OrderTable({ rows, dense, editable, saving, onSave, showNotes, openNotes, onToggleNotes, onToggleRow }) {
  const type = dense ? 'text-[clamp(11px,0.95vh,15px)] leading-tight' : 'text-sm'
  const head = dense ? 'px-1 py-0.5 text-left text-[10px] font-bold uppercase tracking-wide text-gray-600' : 'px-2 py-2 text-left text-xs font-semibold uppercase tracking-wide text-gray-500'
  const cell = dense ? 'px-1 py-0 truncate' : 'px-2 py-2 truncate'
  return (
    <div className={dense ? 'flex min-h-0 flex-1 flex-col' : ''}>
      {dense && (
        <div className="flex justify-end border-b border-gray-200 bg-gray-50 px-2 py-0.5">
          <button type="button" onClick={onToggleNotes} className="text-[11px] font-semibold text-odc-800">
            {showNotes ? 'Hide notes' : 'Show notes'}
          </button>
        </div>
      )}
      <div className={dense ? 'grid shrink-0 border-b border-gray-300 bg-gray-50' : 'grid min-w-[920px] border-b border-gray-200 bg-gray-50'} style={{ gridTemplateColumns: COLS }}>
        {['Customer', 'SO', 'Cust PO', 'Our PO', 'PO date', 'Ack', 'Ack date', 'Expected', 'Status', ''].map((label) => (
          <div key={label || 'notes'} className={head}>{label}</div>
        ))}
      </div>
      <div className={dense ? 'flex min-h-0 flex-1 flex-col overflow-hidden' : ''}>
        {rows.length === 0 && <p className="px-3 py-6 text-gray-500">No orders match.</p>}
        {rows.map((row) => {
          const open = showNotes || openNotes?.[row.id]
          return (
            <div key={row.id} className={`${dense ? 'flex min-h-0 flex-1 flex-col justify-center overflow-hidden border-b border-black/10' : 'border-b border-black/10'} ${ROW_CLASS[row.colour] || ''}`}>
              <div className={`grid items-center ${type}`} style={{ gridTemplateColumns: COLS }}>
                <div className={cell} title={row.customer_name}>{row.customer_name || '—'}</div>
                <div className={`${cell} font-semibold`}>{row.sales_order}</div>
                <div className={cell} title={row.customer_po}>{row.customer_po || '—'}</div>
                <div className={cell} title={`${row.purchase_order || ''} ${row.vendor_name || ''}`}>
                  {row.purchase_order || '—'}{row.vendor_name ? ` ${row.vendor_name}` : ''}
                </div>
                <div className={cell}>{formatDate(row.po_date)}</div>
                <AckCell row={row} className={cell.replace(' truncate', '')} />
                <div className={cell}>{formatDate(row.vendor_ack_on)}</div>
                <div className={cell}>{formatDate(row.expected_on)}</div>
                <div className={cell}>
                  <span className={`inline-block rounded-full px-1.5 py-0 font-semibold ${PILL[row.colour] || 'bg-gray-500 text-white'}`} title={row.shipped_on ? `Shipped ${formatDate(row.shipped_on)}` : undefined}>{row.status_label || '—'}</span>
                </div>
                <button type="button" aria-label={`Notes for ${row.sales_order}`} onClick={() => onToggleRow(row.id)} className="px-0.5 text-center font-bold text-gray-700">
                  {open ? '▾' : '▸'}
                </button>
              </div>
              {open && (
                <div>
                  <NoteLine row={row} editable={editable} saving={saving === row.sales_order} onSave={onSave} />
                  <Communications row={row} />
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

function NoteLine({ row, editable, saving, onSave }) {
  const [note, setNote] = useState(row.note || '')
  const [ack, setAck] = useState(row.vendor_ack || '')
  const [ackOn, setAckOn] = useState(row.vendor_ack_on || '')
  const [expected, setExpected] = useState(row.expected_on || '')
  const [stock, setStock] = useState(row.stock || 'none')
  useEffect(() => {
    setNote(row.note || '')
    setAck(row.vendor_ack || '')
    setAckOn(row.vendor_ack_on || '')
    setExpected(row.expected_on || '')
    setStock(row.stock || 'none')
  }, [row.note, row.vendor_ack, row.vendor_ack_on, row.expected_on, row.stock, row.id])
  if (!editable) {
    return <p className="truncate px-2 pb-0.5 text-[11px] text-gray-800">{noteText(row) || 'No note'}</p>
  }
  return (
    <div className="flex flex-wrap items-center gap-1 px-2 pb-1 text-xs">
      <select aria-label={`Stock for ${row.sales_order}`} value={stock} disabled={saving} onChange={(event) => { setStock(event.target.value); onSave(row, event.target.value, note) }} className="rounded border border-gray-300 bg-white px-1 py-0.5">
        <option value="none">Not from stock</option>
        <option value="partial">Part from stock</option>
        <option value="full">All from stock</option>
      </select>
      <input aria-label={`Note for ${row.sales_order}`} value={note} disabled={saving} onChange={(event) => setNote(event.target.value)} onBlur={() => { if (note !== (row.note || '')) onSave(row, stock, note) }} placeholder="Staff note" className="min-w-[10rem] flex-1 rounded border border-gray-300 px-1 py-0.5" />
      <input aria-label={`Ack for ${row.sales_order}`} value={ack} disabled={saving} onChange={(event) => setAck(event.target.value)} onBlur={() => { if (ack !== (row.vendor_ack || '')) onSave(row, stock, note, { po_number: row.purchase_order || '', vendor_ack: ack }) }} placeholder="S-ORD117322" className="w-28 rounded border border-gray-300 px-1 py-0.5" />
      <input aria-label={`Ack date for ${row.sales_order}`} type="date" value={ackOn || ''} disabled={saving} onChange={(event) => { setAckOn(event.target.value); onSave(row, stock, note, { po_number: row.purchase_order || '', vendor_ack_on: event.target.value }) }} className="rounded border border-gray-300 px-1 py-0.5" />
      <input aria-label={`Expected date for ${row.sales_order}`} type="date" value={expected || ''} disabled={saving} onChange={(event) => { setExpected(event.target.value); onSave(row, stock, note, { po_number: row.purchase_order || '', expected_on: event.target.value }) }} className="rounded border border-gray-300 px-1 py-0.5" />
      {row.work_description && <span className="text-gray-600">Work description: {row.work_description}</span>}
    </div>
  )
}

function tvMark(row) {
  if (row.colour === 'red') return 'No PO'
  if (row.colour === 'unsent') return 'Not sent'
  if (row.colour === 'purple') return 'Shipped'
  return row.purchase_order || 'Sent'
}

function rowType(count) {
  if (count <= 8) return 'text-2xl'
  if (count <= 14) return 'text-xl'
  if (count <= 22) return 'text-lg'
  return 'text-base'
}

function FitColumn({ title, rows, empty, tone }) {
  const type = rowType(rows.length || 1)
  return (
    <div className="flex min-h-0 min-w-0 flex-col border-r border-gray-200 last:border-r-0">
      <h2 className={`px-3 py-1 text-sm font-bold uppercase tracking-wide ${tone}`}>{title}</h2>
      <ul className="flex min-h-0 flex-1 flex-col">
        {rows.length === 0 && <li className="px-3 py-2 text-lg text-gray-500">{empty}</li>}
        {rows.map((row) => (
          <li key={row.id} className={`flex min-h-0 flex-1 items-center gap-2 overflow-hidden border-t border-black/5 px-2 ${ROW_CLASS[row.colour] || ''} ${type}`}>
            <span className={`h-full w-1.5 shrink-0 ${DOT[row.colour] || 'bg-gray-400'}`} />
            <span className="w-[8.5rem] shrink-0 font-bold">{row.sales_order}</span>
            <span className="min-w-0 flex-1 truncate font-medium">{row.customer_name || '—'}</span>
            <span className="w-[8.5rem] shrink-0 truncate text-right">{tvMark(row)}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function money(cents) {
  if (cents == null) return '—'
  return new Intl.NumberFormat('en-CA', { style: 'currency', currency: 'CAD', maximumFractionDigits: 0 }).format(cents / 100)
}

function ElevatedSide({ data, clock }) {
  const door = data?.newDoor
  const byId = Object.fromEntries((data?.panels || []).map((panel) => [panel.id, panel]))
  const serviceLine = [
    byId.upcoming?.summary,
    byId.invoices?.summary,
  ].filter(Boolean).join(' · ')
  return (
    <section className="flex min-h-0 min-w-0 flex-col overflow-hidden bg-slate-950 text-white">
      <header className="flex items-baseline justify-between gap-2 px-3 py-2">
        <div>
          <p className="text-[10px] font-semibold uppercase tracking-widest text-white/60">Elevated Doors</p>
          <h1 className="text-xl font-semibold leading-none">New doors</h1>
        </div>
        <p className="text-sm font-semibold">{clock}</p>
      </header>
      <p className="px-3 pb-1 text-[11px] leading-snug text-amber-200">
        {data?.connected ? 'Live from elevated-doors.com' : (data?.reason || 'Not connected. No jobs are shown.')}
      </p>
      <div className="min-h-0 flex-1 space-y-2 overflow-hidden px-2 pb-2 text-[12px] leading-tight">
        <article className="rounded border border-white/15 bg-white px-2 py-1.5 text-gray-950">
          <h2 className="text-[11px] font-semibold uppercase tracking-wide text-gray-500">Site visits</h2>
          {door ? (
            <ul>
              {door.visits.today.map((row) => (
                <li key={`t-${row.customer}`} className="truncate">{row.time || 'time not set'} {row.customer} · {row.town || '—'} · {row.status}</li>
              ))}
              {door.visits.upcoming.map((row) => (
                <li key={`u-${row.customer}`} className="truncate text-gray-700">{row.time || 'time not set'} {row.customer} · {row.town || '—'}</li>
              ))}
              {door.visits.todayCount + door.visits.upcomingCount === 0 && <li>None booked</li>}
            </ul>
          ) : <p>Not connected</p>}
        </article>
        <article className="rounded border border-white/15 bg-white px-2 py-1.5 text-gray-950">
          <h2 className="text-[11px] font-semibold uppercase tracking-wide text-gray-500">Pipeline</h2>
          {door ? (
            <div>
              <p>{door.pipeline.openCount} open · {money(door.pipeline.openValueCents)} · {door.pipeline.followUpCount} awaiting follow-up · won {door.pipeline.wonThisMonth.count} ({money(door.pipeline.wonThisMonth.valueCents)})</p>
              <p className="text-gray-600">Follow-up dates: not tracked yet</p>
            </div>
          ) : <p>Not connected</p>}
        </article>
        <article className="rounded border border-white/15 bg-white px-2 py-1.5 text-gray-950">
          <h2 className="text-[11px] font-semibold uppercase tracking-wide text-gray-500">Marketing</h2>
          {door ? (
            <div>
              <p>This month: {door.marketing.leadsBySource.month.map((row) => `${row.source} ${row.count}`).join(', ') || 'no door-sale sources'}</p>
              <p>Week: {door.marketing.leadsBySource.week.map((row) => `${row.source} ${row.count}`).join(', ') || 'none'}</p>
              <p>{door.marketing.funnel.leads} leads → {door.marketing.funnel.siteVisits} visits → {door.marketing.funnel.quotes} quotes → {door.marketing.funnel.won} won</p>
              <p>{door.marketing.adSpend.spendCents > 0 ? `Ad spend ${money(door.marketing.adSpend.spendCents)} · ${money(door.marketing.adSpend.costPerLeadCents)} per lead` : 'No new-door ad spend recorded'}</p>
              <p className="text-gray-600">Google Business, Meta, website form: not tracked yet</p>
            </div>
          ) : <p>Not connected. Google Business, Meta, and website form are not tracked yet.</p>}
        </article>
        {serviceLine && <p className="px-1 text-[11px] text-white/70">Service: {serviceLine}</p>}
      </div>
    </section>
  )
}

function BoardTable({ rows, tv, editable, saving, onSave }) {
  const cell = tv ? 'px-3 py-2 text-lg' : 'px-3 py-2 text-sm'
  const nowrap = `${cell} whitespace-nowrap`
  const head = tv ? 'px-3 py-2 text-left text-sm font-semibold uppercase tracking-wide text-gray-600' : 'px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-gray-500'
  return (
    <table className="min-w-full border-collapse">
      <thead className={tv ? 'bg-white' : 'bg-gray-50'}>
        <tr>
          {['SO', 'Date', 'Customer', 'Cust PO', 'Purchase order', 'Sent', 'Ack', 'Shipped', 'Received', 'Need by', 'Amount', 'Stock'].map((label) => (
            <th key={label} className={head}>{label}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.length === 0 && (
          <tr>
            <td colSpan={12} className="px-3 py-8 text-center text-gray-500">No orders match.</td>
          </tr>
        )}
        {rows.map((row) => (
          <tr key={row.id} className={`border-l-4 border-t border-gray-200 ${ROW_CLASS[row.colour] || ''}`}>
            <td className={`${nowrap} font-semibold`}>{row.sales_order}</td>
            <td className={nowrap}>{formatDate(row.order_date)}</td>
            <td className={cell}>
              <div>{row.customer_name || '—'}</div>
              {row.badges?.length > 0 && (
                <div className={tv ? 'text-sm text-gray-700' : 'text-xs text-gray-600'}>{row.badges.join(' · ')}</div>
              )}
            </td>
            <td className={nowrap}>{row.customer_po || '—'}</td>
            <td className={cell}>
              <div className="font-medium">{row.purchase_order || '—'}</div>
              {row.vendor_name && <div className={tv ? 'text-base text-gray-700' : 'text-xs text-gray-600'}>{row.vendor_name}</div>}
            </td>
            <td className={nowrap}>{sentLabel(row)}</td>
            <td className={cell}>{row.vendor_ack || '—'}</td>
            <td className={cell}>{row.packing_slip || row.shipped_status}</td>
            <td className={cell}>{row.received_status}</td>
            <td className={nowrap}>{needLabel(row)}</td>
            <td className={`${nowrap} text-right`}>{formatMoney(row.amount)}</td>
            <td className={cell}>
              {editable ? (
                <StockEditor row={row} busy={saving === row.sales_order} onSave={onSave} />
              ) : (
                <div>
                  <div>{row.stock === 'full' ? 'All from stock' : row.stock === 'partial' ? 'Part from stock' : '—'}</div>
                  {row.note && <div className={tv ? 'max-w-[14rem] truncate text-base text-gray-800' : 'max-w-[14rem] text-xs text-gray-600'} title={row.note}>{row.note}</div>}
                </div>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function StockEditor({ row, busy, onSave }) {
  const [stock, setStock] = useState(row.stock || 'none')
  const [note, setNote] = useState(row.note || '')
  useEffect(() => {
    setStock(row.stock || 'none')
    setNote(row.note || '')
  }, [row.stock, row.note, row.sales_order])
  return (
    <div className="flex min-w-[14rem] flex-col gap-1">
      <select
        aria-label={`Stock for ${row.sales_order}`}
        value={stock}
        disabled={busy}
        onChange={(event) => {
          const next = event.target.value
          setStock(next)
          onSave(row, next, note)
        }}
        className="min-h-9 rounded border border-gray-300 bg-white px-2 text-sm"
      >
        <option value="none">Not from stock</option>
        <option value="partial">Part from stock</option>
        <option value="full">All from stock</option>
      </select>
      <input
        aria-label={`Note for ${row.sales_order}`}
        value={note}
        disabled={busy}
        onChange={(event) => setNote(event.target.value)}
        onBlur={() => {
          if (note !== (row.note || '')) onSave(row, stock, note)
        }}
        placeholder="Note"
        className="min-h-9 rounded border border-gray-300 px-2 text-sm"
      />
      <LinkEditor row={row} busy={busy} onSave={onSave} stock={stock} note={note} />
    </div>
  )
}

function LinkEditor({ row, busy, onSave, stock, note }) {
  const [po, setPo] = useState('')
  const [vendor, setVendor] = useState('')
  return (
    <div className="flex flex-col gap-1">
      <div className="flex gap-1">
        <input
          aria-label={`Link purchase order for ${row.sales_order}`}
          value={po}
          disabled={busy}
          onChange={(event) => setPo(event.target.value)}
          placeholder="PO-001136"
          className="min-h-9 w-28 rounded border border-gray-300 px-2 text-sm"
        />
        <input
          aria-label={`Vendor for ${row.sales_order}`}
          value={vendor}
          disabled={busy}
          onChange={(event) => setVendor(event.target.value)}
          placeholder="Vendor"
          className="min-h-9 w-24 rounded border border-gray-300 px-2 text-sm"
        />
        <button
          type="button"
          disabled={busy || !po.trim()}
          onClick={() => {
            onSave(row, stock, note, { link_po: po.trim(), link_vendor: vendor.trim() })
            setPo('')
            setVendor('')
          }}
          className="rounded border border-gray-300 bg-white px-2 text-xs font-medium"
        >
          Link
        </button>
      </div>
      {row.purchase_order && (
        <button
          type="button"
          disabled={busy}
          onClick={() => onSave(row, stock, note, { ignore_po: row.purchase_order })}
          className="text-left text-xs text-red-700 hover:underline"
        >
          Ignore {row.purchase_order}
        </button>
      )}
    </div>
  )
}
