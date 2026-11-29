import { useState, useEffect } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { savedQuotesApi, bcQuotesApi } from '../../api/customerClient'
import { useCustomerAuth } from '../../contexts/CustomerAuthContext'
import QuotePricingDisplay from './QuotePricingDisplay'
import { formatDate } from '../../utils/datetime'
import { quoteCardSubtitle, quoteCardTitle } from '../../utils/quoteTitle'

function SavedQuotes() {
  const navigate = useNavigate()
  const [searchInput, setSearchInput] = useState('')
  const [search, setSearch] = useState('') // debounced
  const [pricingState, setPricingState] = useState({}) // { [quoteId]: { loading, data, error } }
  const [downloadingPdf, setDownloadingPdf] = useState({}) // { [quoteId]: boolean }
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

  const placeOrderMutation = useMutation({
    mutationFn: (id) => savedQuotesApi.placeOrder(id),
    onSuccess: (response) => {
      queryClient.invalidateQueries(['savedQuotes'])
      queryClient.invalidateQueries(['orders'])
      const data = response.data
      alert(`Order placed successfully!\n\nOrder Number: ${data.bc_order_number}${data.total_amount ? `\nTotal: $${data.total_amount.toLocaleString('en-US', { minimumFractionDigits: 2 })} CAD` : ''}${data.requested_delivery_date ? `\nEst. Delivery: ${data.requested_delivery_date}` : ''}`)
    },
    onError: (err) => {
      alert(`Failed to place order: ${err.response?.data?.detail || err.message}`)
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

    // Check if delivery type is set in config_data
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
    } catch (error) {
      setPricingState(prev => ({
        ...prev,
        [id]: { loading: false, data: null, error: error.response?.data?.detail || 'Failed to get pricing' }
      }))
    }
  }

  const handlePlaceOrder = (id, name) => {
    if (window.confirm(`Place an order for "${name || 'this quote'}"?\n\nThis will convert the quote into a sales order in Business Central. This action cannot be undone.`)) {
      placeOrderMutation.mutate(id)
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
  const [downloadingDetail, setDownloadingDetail] = useState({})
  const handleDownloadFramingDetail = async (quoteId, quoteNumber) => {
    setDownloadingDetail(prev => ({ ...prev, [quoteId]: true }))
    try {
      const response = await savedQuotesApi.framingDetail(quoteId, { fmt: 'pdf' })
      const url = window.URL.createObjectURL(new Blob([response.data], { type: 'application/pdf' }))
      const link = document.createElement('a')
      link.href = url
      link.setAttribute('download', `FramingDetail_${quoteNumber || quoteId}.pdf`)
      document.body.appendChild(link)
      link.click()
      link.remove()
      window.URL.revokeObjectURL(url)
    } catch (err) {
      alert('Failed to download framing detail')
    } finally {
      setDownloadingDetail(prev => ({ ...prev, [quoteId]: false }))
    }
  }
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

  // All quotes shown together. A quote has no value on its own — only
  // converted orders matter — so we no longer split into Drafts vs
  // Submitted. Quotes drop off when they become orders (handled
  // server-side via _has_sales_order_for_quote).
  const filteredQuotes = quotes || []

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
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-gray-900">My Quotes</h1>
          <p className="mt-1 text-sm text-gray-500">
            Configure doors, price them, and place an order when you're ready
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

      {/* Search */}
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

      {/* Quotes list */}
      {filteredQuotes.length === 0 ? (
        <div className="text-center py-12 bg-white rounded-lg shadow">
          <DocumentIcon className="mx-auto h-12 w-12 text-gray-400" />
          <h3 className="mt-2 text-sm font-medium text-gray-900">No quotes</h3>
          <p className="mt-1 text-sm text-gray-500">
            {search
              ? 'No quotes match that quote number or tag name.'
              : 'Get started by creating a new quote.'}
          </p>
          {!search && (
            <div className="mt-6">
              <Link
                to="new"
                className="inline-flex items-center px-4 py-2 border border-transparent shadow-sm text-sm font-medium rounded-md text-white bg-odc-600 hover:bg-odc-700"
              >
                <PlusIcon className="-ml-1 mr-2 h-5 w-5" />
                New Quote
              </Link>
            </div>
          )}
        </div>
      ) : (
        <div className="bg-white shadow overflow-hidden sm:rounded-md">
          <ul className="divide-y divide-gray-200">
            {filteredQuotes.map((quote) => {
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
                          <p className="mt-1 text-sm text-gray-500 break-words">
                            {subtitle}
                          </p>
                        )}
                      </Link>
                      <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs text-gray-500">
                        <span className="whitespace-nowrap">Created {formatDate(quote.created_at)}</span>
                        {quote.updated_at && (
                          <span className="whitespace-nowrap">Updated {formatDate(quote.updated_at)}</span>
                        )}
                        {quote.created_by_name && (
                          <span>
                            Built by <span className="font-medium text-gray-700">{quote.created_by_name}</span>
                          </span>
                        )}
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2 lg:max-w-xl lg:justify-end">
                      {quote.order_placed ? (
                        /* Ordered — quote is locked */
                        <div className="flex flex-wrap items-center gap-2 [&_a]:whitespace-nowrap [&_button]:whitespace-nowrap [&_span]:whitespace-nowrap">
                          <span className="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium bg-gray-200 text-gray-800">
                            Ordered
                            {quote.bc_quote_number && ` - ${quote.bc_quote_number}`}
                          </span>
                          {quote.bc_quote_id && (
                            <>
                              <button
                                onClick={() => handleDownloadPdf(quote.id, quote.bc_quote_id, quote.bc_quote_number)}
                                disabled={downloadingPdf[quote.id]}
                                className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50 disabled:opacity-50"
                              >
                                {downloadingPdf[quote.id] ? 'Downloading...' : 'Download PDF'}
                              </button>
                              <button
                                onClick={() => handleDownloadFramingDrawing(quote.id, quote.bc_quote_number)}
                                disabled={downloadingFraming[quote.id]}
                                className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50 disabled:opacity-50"
                                title="Production shop drawing for the installer"
                              >
                                {downloadingFraming[quote.id] ? 'Generating...' : 'Drawing PDF'}
                              </button>
                              <button
                                onClick={() => handleDownloadFramingDetail(quote.id, quote.bc_quote_number)}
                                disabled={downloadingDetail[quote.id]}
                                className="inline-flex items-center px-3 py-1 border border-odc-300 text-xs font-medium rounded-md text-odc-700 bg-white hover:bg-odc-50 disabled:opacity-50"
                                title="Pads, jamb and extension for this door"
                              >
                                {downloadingDetail[quote.id] ? 'Generating...' : 'Download framing detail'}
                              </button>
                            </>
                          )}
                        </div>
                      ) : quote.bc_quote_id ? (
                        /* Priced — only "Place Order" actually advances the
                           workflow. The old "Confirm & Submit" flag-flip
                           and the separate Submitted state were removed
                           because they did not change anything in BC. */
                        <div className="flex flex-wrap items-center gap-2 [&_a]:whitespace-nowrap [&_button]:whitespace-nowrap [&_span]:whitespace-nowrap">
                          <span className="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium bg-blue-100 text-blue-800">
                            Priced
                            {quote.bc_quote_number && ` - ${quote.bc_quote_number}`}
                          </span>
                          <Link
                            to={`${quote.id}`}
                            className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50"
                          >
                            Edit
                          </Link>
                          <button
                            onClick={() => handlePlaceOrder(quote.id, title)}
                            disabled={placeOrderMutation.isPending}
                            className="inline-flex items-center px-3 py-1 border border-transparent text-xs font-medium rounded-md text-white bg-odc-600 hover:bg-odc-700 disabled:opacity-50"
                          >
                            {placeOrderMutation.isPending ? 'Placing...' : 'Place Order'}
                          </button>
                          <button
                            onClick={() => handleGetPricing(quote.id)}
                            disabled={pricingState[quote.id]?.loading}
                            className="inline-flex items-center px-3 py-1 border border-blue-300 text-xs font-medium rounded-md text-odc-700 bg-white hover:bg-blue-50 disabled:opacity-50"
                          >
                            Refresh Pricing
                          </button>
                          <button
                            onClick={() => handleDownloadPdf(quote.id, quote.bc_quote_id, quote.bc_quote_number)}
                            disabled={downloadingPdf[quote.id]}
                            className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50 disabled:opacity-50"
                          >
                            {downloadingPdf[quote.id] ? 'Downloading...' : 'Download PDF'}
                          </button>
                          <button
                            onClick={() => handleDownloadFramingDetail(quote.id, quote.bc_quote_number)}
                            disabled={downloadingDetail[quote.id]}
                            className="inline-flex items-center px-3 py-1 border border-odc-300 text-xs font-medium rounded-md text-odc-700 bg-white hover:bg-odc-50 disabled:opacity-50"
                            title="Pads, jamb and extension for this door"
                          >
                            {downloadingDetail[quote.id] ? 'Generating...' : 'Download framing detail'}
                          </button>
                          <button
                            onClick={() => duplicateMutation.mutate(quote.id)}
                            disabled={duplicateMutation.isPending}
                            className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50 disabled:opacity-50"
                            title="Make a copy as a fresh draft"
                          >
                            {duplicateMutation.isPending ? 'Copying...' : 'Save as New'}
                          </button>
                          <button
                            onClick={() => handleDelete(quote.id, title)}
                            disabled={deleteMutation.isPending}
                            className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50 disabled:opacity-50"
                          >
                            Delete
                          </button>
                        </div>
                      ) : (
                        /* Draft - no pricing yet */
                        <div className="flex flex-wrap items-center gap-2 [&_a]:whitespace-nowrap [&_button]:whitespace-nowrap [&_span]:whitespace-nowrap">
                          <span className="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium bg-yellow-100 text-yellow-800">
                            Draft
                          </span>
                          <Link
                            to={`${quote.id}`}
                            className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50"
                          >
                            Edit
                          </Link>
                          <button
                            onClick={() => handleDownloadFramingDetail(quote.id, quote.bc_quote_number)}
                            disabled={downloadingDetail[quote.id]}
                            className="inline-flex items-center px-3 py-1 border border-odc-300 text-xs font-medium rounded-md text-odc-700 bg-white hover:bg-odc-50 disabled:opacity-50"
                            title="Pads, jamb and extension for this door"
                          >
                            {downloadingDetail[quote.id] ? 'Generating...' : 'Download framing detail'}
                          </button>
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
                            disabled={duplicateMutation.isPending}
                            className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50 disabled:opacity-50"
                            title="Make a copy as a fresh draft"
                          >
                            {duplicateMutation.isPending ? 'Copying...' : 'Save as New'}
                          </button>
                          <button
                            onClick={() => handleDelete(quote.id, title)}
                            disabled={deleteMutation.isPending}
                            className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50 disabled:opacity-50"
                          >
                            Delete
                          </button>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Config preview */}
                  {quote.config_data && (
                    <div className="mt-2 flex flex-wrap gap-2">
                      {/* Delivery type badge */}
                      {quote.config_data.deliveryType && (
                        <span className={`inline-flex items-center px-2 py-0.5 rounded text-xs font-medium ${
                          quote.config_data.deliveryType === 'pickup'
                            ? 'bg-green-100 text-green-800'
                            : 'bg-orange-100 text-orange-800'
                        }`}>
                          {quote.config_data.deliveryType === 'pickup' ? 'Pickup' : 'Delivery'}
                        </span>
                      )}
                      {!quote.config_data.deliveryType && !quote.is_submitted && (
                        <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-red-100 text-red-800">
                          No delivery method set
                        </span>
                      )}
                      {/* New multi-door format */}
                      {quote.config_data.doors ? (
                        <>
                          <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-blue-100 text-blue-800">
                            {quote.config_data.doors.length} door{quote.config_data.doors.length > 1 ? 's' : ''}
                          </span>
                          {quote.config_data.doors[0]?.doorSeries && (
                            <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-800">
                              {quote.config_data.doors[0].doorSeries}
                            </span>
                          )}
                          {quote.config_data.doors[0]?.doorWidth && quote.config_data.doors[0]?.doorHeight && (
                            <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-800">
                              {Math.floor(quote.config_data.doors[0].doorWidth / 12)}' x {Math.floor(quote.config_data.doors[0].doorHeight / 12)}'
                            </span>
                          )}
                          {quote.config_data.doors[0]?.panelColor && (
                            <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-800">
                              {quote.config_data.doors[0].panelColor}
                            </span>
                          )}
                        </>
                      ) : (
                        <>
                          {/* Legacy single door format */}
                          {quote.config_data.door_type && (
                            <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-800">
                              {quote.config_data.door_type}
                            </span>
                          )}
                          {quote.config_data.width && quote.config_data.height && (
                            <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-800">
                              {quote.config_data.width}" x {quote.config_data.height}"
                            </span>
                          )}
                          {quote.config_data.color && (
                            <span className="inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-gray-100 text-gray-800">
                              {quote.config_data.color}
                            </span>
                          )}
                        </>
                      )}
                    </div>
                  )}

                  {/* Pricing display (from get-pricing action) */}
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

                  {/* Pricing error */}
                  {pricingState[quote.id]?.error && (
                    <div className="mt-2 bg-red-50 border border-red-200 rounded p-2">
                      <p className="text-xs text-red-700">{pricingState[quote.id].error}</p>
                    </div>
                  )}
                </div>
              </li>
              )
            })}
          </ul>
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

function DocumentIcon({ className }) {
  return (
    <svg className={className} fill="none" viewBox="0 0 24 24" stroke="currentColor">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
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
