import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { opsApi } from '../api/client'
import { useAuth } from '../contexts/AuthContext'

function detailOf(error, fallback) {
  return error?.response?.data?.detail || fallback
}

function draftFor(drafts, message) {
  return drafts[message.id] || {
    to_email: message.to_email || '',
    subject: message.subject,
    body_text: message.body_text,
  }
}

export default function WeeklyLateUpdates() {
  const { can } = useAuth()
  const canSend = can('production.edit')
  const queryClient = useQueryClient()
  const [drafts, setDrafts] = useState({})
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [cardNote, setCardNote] = useState(null)

  const queue = useQuery({
    queryKey: ['weekly-late-updates'],
    queryFn: async () => (await opsApi.weeklyLate()).data,
  })

  function refresh() {
    queryClient.invalidateQueries({ queryKey: ['weekly-late-updates'] })
    queryClient.invalidateQueries({ queryKey: ['ops-messages'] })
    queryClient.invalidateQueries({ queryKey: ['ops-tracker'] })
  }

  const generate = useMutation({
    mutationFn: () => opsApi.draftWeeklyLate(),
    onSuccess: (res) => {
      const data = res.data || {}
      setError('')
      setNotice(
        `Drafted ${data.created || 0} new and refreshed ${data.updated || 0}. `
        + `${data.missing_customer_email || 0} customer${data.missing_customer_email === 1 ? '' : 's'} still have no email. Nothing was sent.`
      )
      refresh()
    },
    onError: (err) => setError(detailOf(err, 'Could not draft this week\'s updates.')),
  })

  const save = useMutation({
    mutationFn: ({ id, body }) => opsApi.editMessage(id, body),
    onSuccess: (_res, variables) => {
      setError('')
      setNotice('Draft saved. It has not been sent.')
      setCardNote({ id: variables.id, text: 'Saved. This has not been sent.' })
      refresh()
    },
    onError: (err) => setError(detailOf(err, 'Could not save that draft.')),
  })

  const approve = useMutation({
    mutationFn: async (message) => {
      const draft = draftFor(drafts, message)
      await opsApi.editMessage(message.id, draft)
      return opsApi.approve(message.id)
    },
    onSuccess: () => {
      setError('')
      setNotice('Sent from joey@opendc.ca.')
      refresh()
    },
    onError: (err) => setError(detailOf(err, 'The email was not sent.')),
  })

  const skip = useMutation({
    mutationFn: (id) => opsApi.reject(id),
    onSuccess: () => {
      setError('')
      setNotice('Skipped. That email was not sent.')
      refresh()
    },
    onError: (err) => setError(detailOf(err, 'Could not skip that draft.')),
  })

  const data = queue.data
  const rows = data?.drafts || []
  const missing = data?.missing_contacts || []

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-gray-900">Late-order customer updates</h2>
          <p className="mt-1 max-w-3xl text-sm text-gray-600">
            One draft per customer for open sales orders past the requested date.
            They are written Monday at 7:30am Alberta time
            {data?.week_start ? ` (week of ${data.week_start})` : ''}.
            Nothing is sent until you approve it. Approved mail goes from joey@opendc.ca.
          </p>
        </div>
        {canSend && (
          <button
            type="button"
            onClick={() => generate.mutate()}
            disabled={generate.isPending}
            className="min-h-10 rounded-lg bg-odc-900 px-4 text-sm font-medium text-white disabled:opacity-60"
          >
            {generate.isPending ? 'Drafting…' : 'Draft this week\'s updates'}
          </button>
        )}
      </div>

      {(notice || error) && (
        <div className="sticky top-20 z-30 space-y-2">
          {notice && <p className="rounded-xl bg-amber-50 px-4 py-3 text-sm text-amber-950 shadow-sm ring-1 ring-amber-100">{notice}</p>}
          {error && <p className="rounded-xl bg-red-50 px-4 py-3 text-sm text-red-800 shadow-sm ring-1 ring-red-100">{error}</p>}
        </div>
      )}
      {queue.isLoading && <p className="text-sm text-gray-500">Loading drafts…</p>}
      {queue.isError && (
        <p className="rounded-xl bg-red-50 px-4 py-3 text-sm text-red-800">
          {detailOf(queue.error, 'The late-order drafts could not be loaded.')}
        </p>
      )}

      <section className="rounded-2xl bg-white p-4 ring-1 ring-gray-200">
        <h3 className="text-sm font-semibold text-gray-900">No contact email in Business Central</h3>
        <p className="mt-1 text-sm text-gray-600">
          Fix these on the sales order or the customer card. A draft with no address cannot be sent.
        </p>
        {missing.length === 0 && (
          <p className="mt-3 text-sm text-gray-500">None of this week&apos;s drafts are missing an email on the order.</p>
        )}
        {missing.length > 0 && (
          <ul className="mt-3 divide-y divide-gray-100">
            {missing.map((row) => (
              <li key={`${row.message_id}-${row.so_number}`} className="py-2 text-sm">
                <span className="font-medium text-gray-900">{row.customer_name || 'Customer'}</span>
                <span className="text-gray-700"> · {row.so_number}</span>
                {row.customer_reference && <span className="text-gray-500"> · {row.customer_reference}</span>}
                <p className="text-amber-900">{row.reason}</p>
                {row.draft_to_email && (
                  <p className="text-gray-600">Draft is addressed to {row.draft_to_email}. The sales order still has no email.</p>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {rows.length === 0 && !queue.isLoading && (
        <p className="rounded-2xl bg-white px-4 py-6 text-sm text-gray-500 ring-1 ring-gray-200">
          No late-order drafts are waiting. They are written Monday at 7:30am Alberta time. Nothing is sent until you approve one.
        </p>
      )}

      {rows.map((message) => {
        const draft = draftFor(drafts, message)
        const context = message.context || {}
        const orders = context.orders || []
        return (
          <article key={message.id} className="space-y-3 rounded-2xl bg-white p-4 ring-1 ring-gray-200">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-semibold text-gray-900">{context.customer_name || 'Customer'}</h3>
              <span className="rounded-full bg-blue-100 px-2 py-0.5 text-xs font-medium text-blue-800">
                {orders.length} late order{orders.length === 1 ? '' : 's'}
              </span>
              {context.missing_customer_email && (
                <span className="rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-900">No email in BC</span>
              )}
              {(context.email_conflict || []).length > 0 && (
                <span className="text-xs text-amber-900">
                  Orders use different emails: {context.email_conflict.join(', ')}
                </span>
              )}
            </div>
            <ul className="space-y-1 text-sm text-gray-700">
              {orders.map((order) => (
                <li key={order.so_number}>
                  <span className="font-medium text-gray-900">{order.so_number}</span>
                  {order.customer_reference && <span> · {order.customer_reference}</span>}
                  {order.what && <span> · {order.what}</span>}
                  <span> · asked {order.requested_date}</span>
                  <span> · {order.expected_date ? `expected ${order.expected_date}` : 'no date yet'}</span>
                  {order.missing_order_email && <span className="text-amber-900"> · no email on the sales order</span>}
                  {order.internal && <p className="text-xs text-gray-500">Internal: {order.internal}</p>}
                </li>
              ))}
            </ul>
            <label className="block text-xs text-gray-500">
              To
              <input
                aria-label={`Recipient for ${context.customer_name || message.subject}`}
                value={draft.to_email}
                onChange={(event) => setDrafts({ ...drafts, [message.id]: { ...draft, to_email: event.target.value } })}
                className="mt-1 block w-full rounded-lg border border-gray-300 px-3 py-2 text-sm"
              />
            </label>
            <label className="block text-xs text-gray-500">
              Subject
              <input
                aria-label={`Subject for ${message.id}`}
                value={draft.subject}
                onChange={(event) => setDrafts({ ...drafts, [message.id]: { ...draft, subject: event.target.value } })}
                className="mt-1 block w-full rounded-lg border border-gray-300 px-3 py-2 text-sm"
              />
            </label>
            <label className="block text-xs text-gray-500">
              Message
              <textarea
                aria-label={`Body for ${message.id}`}
                value={draft.body_text}
                onChange={(event) => setDrafts({ ...drafts, [message.id]: { ...draft, body_text: event.target.value } })}
                rows={12}
                className="mt-1 block w-full rounded-lg border border-gray-300 px-3 py-2 text-sm"
              />
            </label>
            <p className="text-xs text-gray-500">From joey@opendc.ca. Saving or skipping does not send.</p>
            {cardNote?.id === message.id && (
              <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-950">{cardNote.text}</p>
            )}
            {canSend && (
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={() => save.mutate({ id: message.id, body: draft })}
                  className="min-h-10 rounded-lg px-4 text-sm font-medium text-gray-700 ring-1 ring-gray-300"
                >
                  Save
                </button>
                <button
                  type="button"
                  disabled={approve.isPending}
                  onClick={() => {
                    const to = draft.to_email || 'no address'
                    if (window.confirm(`Send this email to ${to} from joey@opendc.ca?`)) approve.mutate(message)
                  }}
                  className="min-h-10 rounded-lg bg-odc-900 px-4 text-sm font-medium text-white disabled:opacity-60"
                >
                  Approve and send
                </button>
                <button
                  type="button"
                  onClick={() => {
                    if (window.confirm('Skip this update? It will not be sent.')) skip.mutate(message.id)
                  }}
                  className="min-h-10 rounded-lg px-4 text-sm font-medium text-gray-700 ring-1 ring-gray-300"
                >
                  Skip
                </button>
              </div>
            )}
          </article>
        )
      })}
    </div>
  )
}
