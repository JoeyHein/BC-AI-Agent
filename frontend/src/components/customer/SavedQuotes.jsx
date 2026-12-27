import { useState, useEffect } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { savedQuotesApi, bcQuotesApi, quoteHistoryApi } from '../../api/customerClient'
import { useCustomerAuth } from '../../contexts/CustomerAuthContext'
import QuotePricingDisplay from './QuotePricingDisplay'
import InstallHandoffToggle from './InstallHandoffToggle'
import { formatDate } from '../../utils/datetime'
import { quoteCardSubtitle, quoteCardTitle } from '../../utils/quoteTitle'

function poIsReady(value) {
  const text = (value || '').trim()
  return Boolean(text) && !text.toUpperCase().startsWith('PORTAL-')
}

function SavedQuotes() {
  const navigate = useNavigate()
  const [searchInput, setSearchInput] = useState('')
  const [search, setSearch] = useState('')
  const [pricingState, setPricingState] = useState({})
  const [downloadingPdf, setDownloadingPdf] = useState({})
  const [repriceState, setRepriceState] = useState(null)
  const [orderTarget, setOrderTarget] = useState(null)
  const [customerPo, setCustomerPo] = useState('')
  const { isBCLinked } = useCustomerAuth()
  const queryClient = useQueryClient()

  useEffect(() => {
    const t = setTimeout(() => setSearch(searchInput.trim()), 250)
    return () => clearTimeout(t)
  }, [searchInput])

  const { data: quotes, isLoading, error } = useQuery({
    queryKey: ['savedQuotes', search],
    queryFn: async () => {
      const response = await savedQuotesApi.getAll(search ? { search } : {})
      return response.data
    }
  })

  const {
    data: history,
    isLoading: historyLoading,
    error: historyError,
    refetch: refetchHistory,
  } = useQuery({
    queryKey: ['quoteHistory'],
    queryFn: async () => {
      const response = await quoteHistoryApi.getAll(6)
      return response.data
    },
    enabled: isBCLinked,
    retry: false,
  })

  const deleteMutation = useMutation({
    mutationFn: (id) => savedQuotesApi.delete(id),
    onSuccess: () => {
      queryClient.invalidateQueries(['savedQuotes'])
    }
  })

  const duplicateMutation = useMutation({
    mutationFn: (id) => savedQuotesApi.duplicate(id),
    onSuccess: (response) => {
      queryClient.invalidateQueries(['savedQuotes'])
      const newId = response.data?.id
      if (newId) navigate(`/saved-quotes/${newId}`)
    },
    onError: (err) => {
      alert(`Failed to duplicate: ${err.response?.data?.detail || err.message}`)
    }
  })

  const historyDuplicateMutation = useMutation({
    mutationFn: (quoteId) => quoteHistoryApi.duplicate(quoteId),
    onSuccess: (response) => {
      queryClient.invalidateQueries(['savedQuotes'])
      const newId = response.data?.id
      if (newId) navigate(`/saved-quotes/${newId}`)
    },
    onError: (err) => {
      alert(`Failed to duplicate: ${err.response?.data?.detail || err.message}`)
    }
  })

  const convertMutation = useMutation({
    mutationFn: ({ quoteId, po }) => quoteHistoryApi.convert(quoteId, po),
    onSuccess: (response) => {
      queryClient.invalidateQueries(['savedQuotes'])
      queryClient.invalidateQueries(['quoteHistory'])
      queryClient.invalidateQueries(['orders'])
      const data = response.data
      setOrderTarget(null)
      setCustomerPo('')
      alert(`Order placed successfully!\n\nOrder Number: ${data.bc_order_number}${data.total_amount ? `\nTotal: $${data.total_amount.toLocaleString('en-US', { minimumFractionDigits: 2 })} CAD` : ''}`)
    },
    onError: (err) => {
      alert(`Failed to place order: ${err.response?.data?.detail || err.message}`)
    }
  })

  const acceptMutation = useMutation({
    mutationFn: (quoteId) => quoteHistoryApi.accept(quoteId),
    onSuccess: (response) => {
      queryClient.invalidateQueries(['quoteHistory'])
      const data = response.data
      setRepriceState(null)
      alert(`Updated quote created: ${data.bc_quote_number}\nValid until ${data.valid_until || data.due_date}`)
    },
    onError: (err) => {
      alert(`Failed to create updated quote: ${err.response?.data?.detail || err.message}`)
    }
  })

  const handleDelete = async (id, name) => {
    if (window.confirm(`Are you sure you want to delete "${name || 'this quote'}"?`)) {
      deleteMutation.mutate(id)
    }
  }

  const handleGetPricing = async (id) => {
    if (!isBCLinked) {
      alert('Your account must be linked to get pricing. Please contact support.')
      return
    }

    const quote = quotes?.find(q => q.id === id)
    if (quote && !quote.config_data?.deliveryType) {
      alert('Please edit this quote and select a delivery method (Delivery or Pickup) before requesting pricing.')
      return
    }

    setPricingState(prev => ({
      ...prev,
      [id]: { loading: true, data: null, error: null }
    }))

    try {
      const response = await savedQuotesApi.getPricing(id)
      setPricingState(prev => ({
        ...prev,
        [id]: { loading: false, data: response.data, error: null }
      }))
      queryClient.invalidateQueries(['savedQuotes'])
      queryClient.invalidateQueries(['quoteHistory'])
    } catch (error) {
      setPricingState(prev => ({
        ...prev,
        [id]: { loading: false, data: null, error: error.response?.data?.detail || 'Failed to get pricing' }
      }))
    }
  }

  const handleReprice = async (quote) => {
    setRepriceState({ quote, loading: true, preview: null, error: null })
    try {
      const response = await quoteHistoryApi.reprice(quote.bc_quote_id || quote.id)
      setRepriceState({ quote, loading: false, preview: response.data, error: null })
    } catch (err) {
      setRepriceState({
        quote,
        loading: false,
        preview: null,
        error: err.response?.data?.detail || 'Business Central is busy — retry',
      })
    }
  }

  const handleDownloadPdf = async (quoteId, bcQuoteId, quoteNumber) => {
    setDownloadingPdf(prev => ({ ...prev, [quoteId]: true }))
    try {
      const response = await bcQuotesApi.getPdf(bcQuoteId)
      const url = window.URL.createObjectURL(new Blob([response.data]))
      const link = document.createElement('a')
      link.href = url
      link.setAttribute('download', `Quote_${quoteNumber || quoteId}.pdf`)
      document.body.appendChild(link)
      link.click()
      link.remove()
      window.URL.revokeObjectURL(url)
    } catch (err) {
      alert('Failed to download quote PDF')
    } finally {
      setDownloadingPdf(prev => ({ ...prev, [quoteId]: false }))
    }
  }

  const [downloadingFraming, setDownloadingFraming] = useState({})
  const handleDownloadFramingDrawing = async (quoteId, quoteNumber) => {
    setDownloadingFraming(prev => ({ ...prev, [quoteId]: true }))
    try {
      const response = await savedQuotesApi.framingDrawing(quoteId, { fmt: 'pdf' })
      const url = window.URL.createObjectURL(new Blob([response.data], { type: 'application/pdf' }))
      const link = document.createElement('a')
      link.href = url
      link.setAttribute('download', `FramingDrawing_${quoteNumber || quoteId}.pdf`)
      document.body.appendChild(link)
      link.click()
      link.remove()
      window.URL.revokeObjectURL(url)
    } catch (err) {
      alert(err?.response?.data?.detail || 'Failed to download framing drawing')
    } finally {
      setDownloadingFraming(prev => ({ ...prev, [quoteId]: false }))
    }
  }

  const draftQuotes = (quotes || []).filter(q => !q.bc_quote_id)
  const historyQuotes = history?.quotes || []
  const historyBusy = historyError?.response?.status === 503
    || (historyError && String(historyError.response?.data?.detail || historyError.message || '').includes('busy'))

  if (isLoading) {
    return (
      <div className="flex justify-center items-center h-64">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-odc-600"></div>
      </div>
    )
  }

  if (error) {
    return (
      <div className="bg-red-50 p-4 rounded-md">
        <p className="text-red-700">Failed to load saved quotes. Please try again.</p>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-gray-900">My quotes (6 months)</h1>
          <p className="mt-1 text-sm text-gray-500">
            Portal and staff quotes for your business from the last 6 months
          </p>
        </div>
        <Link
          to="new"
          className="inline-flex items-center px-4 py-2 border border-transparent text-sm font-medium rounded-md shadow-sm text-white bg-odc-600 hover:bg-odc-700 focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-odc-500"
        >
          <PlusIcon className="h-5 w-5 mr-2" />
          New Quote
        </Link>
      </div>

      <div className="relative max-w-md">
        <input
          type="text"
          value={searchInput}
          onChange={(e) => setSearchInput(e.target.value)}
          placeholder="Search by quote # or tag name…"
          className="w-full pl-10 pr-3 py-2 border border-gray-300 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-odc-500 focus:border-odc-500"
        />
        <SearchIcon className="absolute left-3 top-2.5 h-5 w-5 text-gray-400" />
        {searchInput && (
          <button
            onClick={() => setSearchInput('')}
            className="absolute right-2 top-2 text-gray-400 hover:text-gray-600 text-sm px-1"
            aria-label="Clear search"
          >
            ×
          </button>
        )}
      </div>

      {isBCLinked && historyBusy && (
        <div className="bg-amber-50 border border-amber-200 rounded-md p-4 flex items-center justify-between">
          <p className="text-amber-800 text-sm">Business Central is busy — retry</p>
          <button
            onClick={() => refetchHistory()}
            className="px-3 py-1 text-sm font-medium rounded-md border border-amber-300 text-amber-900 bg-white hover:bg-amber-50"
          >
            Retry
          </button>
        </div>
      )}

      {isBCLinked && historyError && !historyBusy && (
        <div className="bg-red-50 p-4 rounded-md">
          <p className="text-red-700">{historyError.response?.data?.detail || 'Failed to load quote history.'}</p>
        </div>
      )}

      {isBCLinked && !historyBusy && (
        <div className="bg-white shadow overflow-hidden sm:rounded-md">
          <div className="px-4 py-3 border-b border-gray-200">
            <h2 className="text-sm font-semibold text-gray-900">Business Central quotes</h2>
          </div>
          {historyLoading ? (
            <div className="flex justify-center items-center h-24">
              <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-odc-600"></div>
            </div>
          ) : historyQuotes.length === 0 ? (
            <div className="text-center py-10">
              <p className="text-sm text-gray-500">No quotes from the last 6 months.</p>
            </div>
          ) : (
            <ul className="divide-y divide-gray-200">
              {historyQuotes
                .filter((quote) => {
                  if (!search) return true
                  const blob = `${quote.number || ''} ${quote.external_doc_no || ''}`.toLowerCase()
                  return blob.includes(search.toLowerCase())
                })
                .map((quote) => (
                  <li key={quote.bc_quote_id} className="px-4 py-4 sm:px-6">
                    <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                      <div>
                        <p className="text-sm font-medium text-odc-600">{quote.number}</p>
                        <p className="mt-1 text-xs text-gray-500">
                          {quote.source === 'portal' ? 'Portal quote' : 'Staff quote'}
                          {quote.document_date ? ` · ${formatDate(quote.document_date)}` : ''}
                          {quote.due_date ? ` · Valid until ${formatDate(quote.due_date)}` : ''}
                        </p>
                        {quote.external_doc_no && (
                          <p className="mt-1 text-xs text-gray-500">PO / tag: {quote.external_doc_no}</p>
                        )}
                        <p className="mt-2 text-sm font-semibold text-gray-900">
                          ${Number(quote.total || 0).toLocaleString('en-US', { minimumFractionDigits: 2 })} CAD
                        </p>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <span className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium ${
                          quote.status === 'converted' ? 'bg-gray-200 text-gray-800' : 'bg-blue-100 text-blue-800'
                        }`}>
                          {quote.status === 'converted' ? `Ordered${quote.converted_so ? ` · ${quote.converted_so}` : ''}` : quote.status}
                        </span>
                        {quote.status !== 'converted' && (
                          <>
                            <button
                              onClick={() => handleReprice(quote)}
                              className="inline-flex items-center px-3 py-1 border border-blue-300 text-xs font-medium rounded-md text-odc-700 bg-white hover:bg-blue-50"
                            >
                              Reprice
                            </button>
                            <button
                              onClick={() => { setOrderTarget(quote); setCustomerPo(quote.external_doc_no && !String(quote.external_doc_no).toUpperCase().startsWith('PORTAL-') ? quote.external_doc_no : '') }}
                              className="inline-flex items-center px-3 py-1 border border-transparent text-xs font-medium rounded-md text-white bg-odc-600 hover:bg-odc-700"
                            >
                              Order
                            </button>
                          </>
                        )}
                        <button
                          onClick={() => historyDuplicateMutation.mutate(quote.bc_quote_id)}
                          disabled={historyDuplicateMutation.isPending}
                          className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50 disabled:opacity-50"
                        >
                          Reorder / Duplicate
                        </button>
                        <button
                          onClick={() => handleDownloadPdf(quote.bc_quote_id, quote.bc_quote_id, quote.number)}
                          disabled={downloadingPdf[quote.bc_quote_id]}
                          className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50 disabled:opacity-50"
                        >
                          {downloadingPdf[quote.bc_quote_id] ? 'Downloading...' : 'Download PDF'}
                        </button>
                      </div>
                    </div>
                    {quote.lines?.length > 0 && (
                      <ul className="mt-3 space-y-1">
                        {quote.lines.map((line, idx) => (
                          <li key={idx} className="flex justify-between text-xs text-gray-600">
                            <span>{line.description}</span>
                            <span>${Number(line.line_total || 0).toFixed(2)}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                    <div className="mt-3">
                      <InstallHandoffToggle
                        compact
                        sourceType="quote"
                        sourceId={quote.bc_quote_id}
                        sourceNumber={quote.number}
                      />
                    </div>
                  </li>
                ))}
            </ul>
          )}
        </div>
      )}

      {draftQuotes.length > 0 && (
        <div className="bg-white shadow overflow-hidden sm:rounded-md">
          <div className="px-4 py-3 border-b border-gray-200">
            <h2 className="text-sm font-semibold text-gray-900">Drafts</h2>
          </div>
          <ul className="divide-y divide-gray-200">
            {draftQuotes.map((quote) => {
              const title = quoteCardTitle(quote)
              const subtitle = quoteCardSubtitle(quote)
              return (
                <li key={quote.id}>
                  <div className="px-4 py-4 sm:px-6 hover:bg-gray-50">
                    <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                      <div className="min-w-0 flex-1">
                        <Link to={`${quote.id}`} className="block">
                          <p className="text-sm font-medium text-odc-600 break-words hover:text-blue-800">
                            {title}
                          </p>
                          {subtitle && (
                            <p className="mt-1 text-sm text-gray-500 break-words">{subtitle}</p>
                          )}
                        </Link>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium bg-yellow-100 text-yellow-800">
                          Draft
                        </span>
                        <Link
                          to={`${quote.id}`}
                          className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50"
                        >
                          Edit
                        </Link>
                        {isBCLinked && (
                          <button
                            onClick={() => handleGetPricing(quote.id)}
                            disabled={pricingState[quote.id]?.loading}
                            className="inline-flex items-center px-3 py-1 border border-transparent text-xs font-medium rounded-md text-white bg-green-600 hover:bg-green-700 disabled:opacity-50"
                          >
                            {pricingState[quote.id]?.loading ? 'Getting Pricing...' : 'Get Pricing'}
                          </button>
                        )}
                        <button
                          onClick={() => duplicateMutation.mutate(quote.id)}
                          className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50"
                        >
                          Save as New
                        </button>
                        <button
                          onClick={() => handleDelete(quote.id, title)}
                          className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50"
                        >
                          Delete
                        </button>
                      </div>
                    </div>
                    {pricingState[quote.id]?.data?.pricing && (
                      <div className="mt-2">
                        <QuotePricingDisplay
                          pricing={pricingState[quote.id].data.pricing}
                          linePricing={pricingState[quote.id].data.line_pricing}
                          linesFailed={pricingState[quote.id].data.lines_failed}
                          bcQuoteNumber={pricingState[quote.id].data.bc_quote_number}
                          doorResults={pricingState[quote.id].data.door_results}
                          freight={pricingState[quote.id].data.freight}
                          compact={true}
                        />
                      </div>
                    )}
                  </div>
                </li>
              )
            })}
          </ul>
        </div>
      )}

      {repriceState && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center p-4 z-[80]">
          <div className="bg-white rounded-lg shadow-xl max-w-2xl w-full max-h-[90vh] overflow-y-auto p-6">
            <h3 className="text-lg font-semibold text-gray-900">
              Reprice {repriceState.quote?.number}
            </h3>
            <p className="mt-1 text-sm text-gray-500">
              Preview only. Accepting creates a new quote and leaves this one unchanged.
            </p>
            {repriceState.loading && <p className="mt-4 text-sm text-gray-600">Checking current pricing…</p>}
            {repriceState.error && <p className="mt-4 text-sm text-red-700">{repriceState.error}</p>}
            {repriceState.preview && (
              <>
                <table className="mt-4 w-full text-sm">
                  <thead>
                    <tr className="text-left text-gray-500">
                      <th className="py-2">Item</th>
                      <th className="py-2 text-right">Current</th>
                      <th className="py-2 text-right">Updated</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(repriceState.preview.lines || []).map((line, idx) => (
                      <tr key={idx} className="border-t border-gray-100">
                        <td className="py-2 pr-2">{line.description}</td>
                        <td className="py-2 text-right">${Number(line.old_total || 0).toFixed(2)}</td>
                        <td className="py-2 text-right">${Number(line.new_total || 0).toFixed(2)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <div className="mt-4 space-y-1 text-sm">
                  <div className="flex justify-between text-gray-600">
                    <span>Current total</span>
                    <span>${Number(repriceState.preview.old_total || 0).toFixed(2)} CAD</span>
                  </div>
                  <div className="flex justify-between font-semibold">
                    <span>New total</span>
                    <span>${Number(repriceState.preview.new_total || 0).toFixed(2)} CAD</span>
                  </div>
                </div>
                {repriceState.preview.past_due && (
                  <p className="mt-2 text-xs text-gray-500">
                    This quote is past its original due date. The updated quote will be valid for 30 days.
                  </p>
                )}
              </>
            )}
            <div className="mt-6 flex justify-end gap-2">
              <button
                onClick={() => setRepriceState(null)}
                className="px-3 py-2 text-sm rounded-md border border-gray-300"
              >
                Cancel
              </button>
              <button
                onClick={() => acceptMutation.mutate(repriceState.quote.bc_quote_id)}
                disabled={!repriceState.preview || acceptMutation.isPending}
                className="px-3 py-2 text-sm rounded-md text-white bg-odc-600 hover:bg-odc-700 disabled:opacity-50"
              >
                {acceptMutation.isPending ? 'Creating…' : 'Accept & Create Updated Quote'}
              </button>
            </div>
          </div>
        </div>
      )}

      {orderTarget && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center p-4 z-[80]">
          <div className="bg-white rounded-lg shadow-xl max-w-md w-full p-6">
            <h3 className="text-lg font-semibold text-gray-900">Order {orderTarget.number}</h3>
            <p className="mt-1 text-sm text-gray-500">
              Enter a PO or job tag before converting this quote.
            </p>
            <input
              type="text"
              value={customerPo}
              onChange={(e) => setCustomerPo(e.target.value)}
              placeholder="PO 4471 or Smith garage"
              className="mt-4 w-full px-3 py-2 border border-gray-300 rounded-md text-sm"
            />
            <p className="mt-2 text-xs text-gray-500">Examples: PO 4471 or Smith garage</p>
            <div className="mt-6 flex justify-end gap-2">
              <button
                onClick={() => { setOrderTarget(null); setCustomerPo('') }}
                className="px-3 py-2 text-sm rounded-md border border-gray-300"
              >
                Cancel
              </button>
              <button
                onClick={() => convertMutation.mutate({ quoteId: orderTarget.bc_quote_id, po: customerPo.trim() })}
                disabled={!poIsReady(customerPo) || convertMutation.isPending}
                className="px-3 py-2 text-sm rounded-md text-white bg-odc-600 hover:bg-odc-700 disabled:opacity-50"
              >
                {convertMutation.isPending ? 'Placing…' : 'Place Order'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

function PlusIcon({ className }) {
  return (
    <svg className={className} fill="none" viewBox="0 0 24 24" stroke="currentColor">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 6v6m0 0v6m0-6h6m-6 0H6" />
    </svg>
  )
}

function SearchIcon({ className }) {
  return (
    <svg className={className} fill="none" viewBox="0 0 24 24" stroke="currentColor">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M21 21l-4.35-4.35M11 19a8 8 0 100-16 8 8 0 000 16z" />
    </svg>
  )
}

export default SavedQuotes
