import { useEffect, useState } from 'react'
import { delayAlertsApi } from '../api/client'

const STATUS_TABS = [
  { key: 'pending', label: 'Pending' },
  { key: 'snoozed', label: 'Snoozed' },
  { key: 'dismissed', label: 'Dismissed' },
  { key: 'sent', label: 'Sent' },
  { key: 'all', label: 'All' },
]

function DelayAlerts() {
  const [status, setStatus] = useState('pending')
  const [alerts, setAlerts] = useState([])
  const [pendingCount, setPendingCount] = useState(0)
  const [mail, setMail] = useState(null)
  const [selectedId, setSelectedId] = useState(null)
  const [draft, setDraft] = useState({ subject: '', body: '', customer_email: '' })
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const selected = alerts.find((row) => row.id === selectedId) || null

  async function load(nextStatus = status) {
    setLoading(true)
    setError('')
    try {
      const response = await delayAlertsApi.list({ status: nextStatus })
      const rows = response.data.alerts || []
      setAlerts(rows)
      setPendingCount(response.data.pending_count || 0)
      setMail(response.data.mail || null)
      if (selectedId && !rows.some((row) => row.id === selectedId)) {
        setSelectedId(rows[0]?.id || null)
      } else if (!selectedId && rows[0]) {
        setSelectedId(rows[0].id)
      }
    } catch (err) {
      setError(err.response?.data?.detail || 'Could not load delay alerts.')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    load(status)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status])

  useEffect(() => {
    if (!selected) {
      setDraft({ subject: '', body: '', customer_email: '' })
      return
    }
    setDraft({
      subject: selected.subject || '',
      body: selected.body || '',
      customer_email: selected.customer_email || '',
    })
  }, [selectedId, selected?.updated_at])

  async function run(action, success) {
    if (!selected) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const result = await action()
      setNotice(success(result?.data))
      await load(status)
    } catch (err) {
      setError(err.response?.data?.detail || 'That action did not complete.')
    } finally {
      setBusy(false)
    }
  }

  async function saveDraft() {
    await run(
      () => delayAlertsApi.update(selected.id, draft),
      () => 'Draft saved. Nothing was sent.',
    )
  }

  async function approve() {
    if (!window.confirm(`Send this delay alert to ${draft.customer_email || 'the customer'}?`)) return
    await run(
      async () => {
        await delayAlertsApi.update(selected.id, draft)
        return delayAlertsApi.approve(selected.id)
      },
      (data) => {
        if (data?.sent) return `Sent to ${data.alert?.customer_email || draft.customer_email}.`
        return data?.reason || 'Mail is not configured. The draft was not sent.'
      },
    )
  }

  return (
    <div className="space-y-6">
      <div className="sm:flex sm:items-start sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold text-gray-900">Delay Alerts</h1>
          <p className="mt-2 max-w-3xl text-sm text-gray-700">
            Upwardor orders that have not shipped within 5 weeks land here as drafts.
            Nothing is emailed to a customer until you click Approve &amp; Send.
            Routine status changes do not create these alerts.
          </p>
        </div>
        <div className="mt-4 flex gap-2 sm:mt-0">
          <button
            type="button"
            onClick={() => load(status)}
            className="rounded-md border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50"
          >
            Refresh
          </button>
          <button
            type="button"
            onClick={async () => {
              setBusy(true)
              try {
                await delayAlertsApi.scan()
                await load(status)
                setNotice('Scan finished. No customer email was sent.')
              } catch (err) {
                setError(err.response?.data?.detail || 'Scan failed.')
              } finally {
                setBusy(false)
              }
            }}
            className="rounded-md bg-odc-800 px-3 py-2 text-sm font-medium text-white hover:bg-odc-900"
          >
            Scan for delays
          </button>
        </div>
      </div>

      <div className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-950">
        {pendingCount} pending draft{pendingCount === 1 ? '' : 's'}.
        {mail?.configured
          ? ' Mail is configured. Approve & Send is still required.'
          : ' Mail is not configured. Approve & Send will report that status and will not send.'}
      </div>

      {error && <p className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">{error}</p>}
      {notice && <p className="rounded-md bg-green-50 px-3 py-2 text-sm text-green-800">{notice}</p>}

      <div className="flex flex-wrap gap-2">
        {STATUS_TABS.map((tab) => (
          <button
            key={tab.key}
            type="button"
            onClick={() => setStatus(tab.key)}
            className={`rounded-full px-3 py-1 text-sm ${
              status === tab.key ? 'bg-odc-800 text-white' : 'bg-white text-gray-700 border border-gray-300'
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {loading ? (
        <p className="text-sm text-gray-500">Loading delay alerts…</p>
      ) : (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,0.9fr)]">
          <div className="overflow-hidden rounded-lg bg-white shadow">
            {alerts.length === 0 ? (
              <p className="px-4 py-10 text-center text-sm text-gray-500">No delay alerts in this view.</p>
            ) : (
              <table className="min-w-full divide-y divide-gray-200 text-sm">
                <thead className="bg-gray-50 text-left text-xs font-medium uppercase tracking-wide text-gray-500">
                  <tr>
                    <th className="px-3 py-2">Sales order</th>
                    <th className="px-3 py-2">Customer</th>
                    <th className="px-3 py-2">PO / Ack</th>
                    <th className="px-3 py-2">Past 35 days</th>
                    <th className="px-3 py-2">Board status</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-100">
                  {alerts.map((row) => (
                    <tr
                      key={row.id}
                      onClick={() => setSelectedId(row.id)}
                      className={`cursor-pointer ${selectedId === row.id ? 'bg-odc-50' : 'hover:bg-gray-50'}`}
                    >
                      <td className="whitespace-nowrap px-3 py-2 font-medium text-gray-900">{row.so_number}</td>
                      <td className="px-3 py-2">
                        <div>{row.customer_name || '—'}</div>
                        <div className="text-xs text-gray-500">{row.customer_email || 'No email'}</div>
                      </td>
                      <td className="whitespace-nowrap px-3 py-2">
                        <div>{row.po_number || '—'}</div>
                        <div className="text-xs text-gray-500">{row.upwardor_ack || 'No ack'}</div>
                      </td>
                      <td className="whitespace-nowrap px-3 py-2">{row.days_past_threshold} days</td>
                      <td className="px-3 py-2">{row.board_status || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="rounded-lg bg-white p-4 shadow">
            {!selected ? (
              <p className="text-sm text-gray-500">Select a draft to review the email.</p>
            ) : (
              <div className="space-y-3">
                <div>
                  <h2 className="text-lg font-semibold text-gray-900">{selected.so_number}</h2>
                  <p className="text-sm text-gray-600">
                    {selected.customer_name || 'Customer'} · waiting {selected.days_waiting} days
                    {selected.clock_start ? ` from ${selected.clock_start}` : ''}
                  </p>
                </div>
                <label className="block text-sm text-gray-700">
                  Customer email
                  <input
                    aria-label="Customer email"
                    value={draft.customer_email}
                    onChange={(event) => setDraft({ ...draft, customer_email: event.target.value })}
                    className="mt-1 w-full rounded-md border border-gray-300 px-3 py-2 text-sm"
                  />
                </label>
                <label className="block text-sm text-gray-700">
                  Subject
                  <input
                    aria-label="Draft subject"
                    value={draft.subject}
                    onChange={(event) => setDraft({ ...draft, subject: event.target.value })}
                    className="mt-1 w-full rounded-md border border-gray-300 px-3 py-2 text-sm"
                  />
                </label>
                <label className="block text-sm text-gray-700">
                  Draft email
                  <textarea
                    aria-label="Draft email"
                    rows={12}
                    value={draft.body}
                    onChange={(event) => setDraft({ ...draft, body: event.target.value })}
                    className="mt-1 w-full rounded-md border border-gray-300 px-3 py-2 text-sm"
                  />
                </label>
                <p className="text-xs text-gray-500">
                  Customer copy stays short. Do not add cost, margin, or a CC.
                </p>
                <div className="flex flex-wrap gap-2">
                  <button type="button" disabled={busy} onClick={saveDraft} className="rounded-md border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50">
                    Save draft
                  </button>
                  <button type="button" disabled={busy || selected.status !== 'pending'} onClick={approve} className="rounded-md bg-odc-800 px-3 py-2 text-sm font-medium text-white hover:bg-odc-900 disabled:opacity-50">
                    Approve &amp; Send
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => run(() => delayAlertsApi.snooze(selected.id, { days: 7 }), () => 'Snoozed for 7 days. Nothing was sent.')}
                    className="rounded-md border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50"
                  >
                    Snooze
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => run(() => delayAlertsApi.dismiss(selected.id), () => 'Dismissed. Nothing was sent.')}
                    className="rounded-md border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50"
                  >
                    Dismiss
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => run(() => delayAlertsApi.markSent(selected.id), () => 'Marked sent. No email was sent from the portal.')}
                    className="rounded-md border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50"
                  >
                    Mark Sent
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

export default DelayAlerts
