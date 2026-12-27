import { useState } from 'react'
import { Link, useParams, useNavigate } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import { ordersApi } from '../../api/customerClient'
import { useCustomerAuth } from '../../contexts/CustomerAuthContext'
import { formatDate } from '../../utils/datetime'
import InstallHandoffToggle from './InstallHandoffToggle'

function OrderDetail() {
  const { id } = useParams()
  const navigate = useNavigate()
  const { isBCLinked } = useCustomerAuth()
  const [tab, setTab] = useState('overview')
  const [docError, setDocError] = useState('')
  const [downloading, setDownloading] = useState('')

  const { data, isLoading, error } = useQuery({
    queryKey: ['order', id],
    queryFn: async () => {
      const response = await ordersApi.get(id)
      return response.data
    },
    enabled: isBCLinked,
    refetchOnWindowFocus: true,
    refetchInterval: 5 * 60 * 1000,
  })

  const {
    data: documents,
    isLoading: docsLoading,
    error: docsError,
    refetch: refetchDocs,
  } = useQuery({
    queryKey: ['orderDocuments', id],
    queryFn: async () => {
      const response = await ordersApi.listDocuments(id)
      return response.data
    },
    enabled: isBCLinked && tab === 'documents',
    retry: false,
  })

  const reorderMutation = useMutation({
    mutationFn: () => ordersApi.reorder(id),
    onSuccess: (response) => {
      const newId = response.data?.id
      if (newId) navigate(`/saved-quotes/${newId}`)
    },
    onError: (err) => {
      alert(err.response?.data?.detail || 'Could not start a reorder.')
    },
  })

  if (!isBCLinked) {
    return (
      <div className="bg-yellow-50 p-6 rounded-lg text-center">
        <h2 className="text-lg font-medium text-yellow-800">Account Not Linked</h2>
        <p className="mt-2 text-yellow-700">
          Your account is not yet linked to our business system.
        </p>
      </div>
    )
  }

  if (isLoading) {
    return (
      <div className="flex justify-center items-center h-64">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-odc-600"></div>
      </div>
    )
  }

  if (error || !data) {
    const busy = error?.response?.status === 503
      || String(error?.response?.data?.detail || '').includes('busy')
    return (
      <div className="bg-red-50 p-4 rounded-md">
        <p className="text-red-700">
          {busy ? 'Business Central is busy — retry' : 'Failed to load order details. Please try again.'}
        </p>
        <button
          onClick={() => navigate('/orders')}
          className="mt-4 text-odc-600 hover:text-odc-500"
        >
          Back to orders
        </button>
      </div>
    )
  }

  const { order, lines, shipments, invoices } = data
  const docsBusy = docsError?.response?.status === 503
    || documents?.retry_message
    || String(docsError?.response?.data?.detail || '').includes('busy')

  const downloadDoc = async (doc) => {
    setDocError('')
    setDownloading(doc.type)
    try {
      const response = await ordersApi.downloadDocument(id, doc.type)
      const url = window.URL.createObjectURL(new Blob([response.data], { type: 'application/pdf' }))
      const link = document.createElement('a')
      link.href = url
      link.setAttribute('download', doc.filename || `${doc.type}.pdf`)
      document.body.appendChild(link)
      link.click()
      link.remove()
      window.URL.revokeObjectURL(url)
    } catch (err) {
      const detail = err.response?.data?.detail
      setDocError(typeof detail === 'string' ? detail : 'Could not download that document. Retry in a moment.')
    } finally {
      setDownloading('')
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <button
            onClick={() => navigate('/orders')}
            className="text-sm text-gray-500 hover:text-gray-700 flex items-center"
          >
            <ArrowLeftIcon className="h-4 w-4 mr-1" />
            Back to orders
          </button>
          <h1 className="mt-2 text-2xl font-bold text-gray-900">
            Order {order.number || `${order.id.substring(0, 8)}...`}
          </h1>
        </div>
        <div className="flex gap-3">
          <button
            onClick={() => reorderMutation.mutate()}
            disabled={reorderMutation.isPending}
            className="inline-flex items-center px-4 py-2 border border-gray-300 text-sm font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50 disabled:opacity-50"
          >
            {reorderMutation.isPending ? 'Copying…' : 'Reorder / Duplicate'}
          </button>
          <Link
            to="tracking"
            className="inline-flex items-center px-4 py-2 border border-transparent text-sm font-medium rounded-md shadow-sm text-white bg-odc-600 hover:bg-odc-700"
          >
            <TruckIcon className="h-5 w-5 mr-2" />
            Track Order
          </Link>
        </div>
      </div>

      <div className="border-b border-gray-200">
        <nav className="-mb-px flex space-x-8">
          {[
            { key: 'overview', label: 'Overview' },
            { key: 'documents', label: 'Documents' },
          ].map((item) => (
            <button
              key={item.key}
              onClick={() => setTab(item.key)}
              className={`whitespace-nowrap py-3 px-1 border-b-2 font-medium text-sm ${
                tab === item.key
                  ? 'border-odc-500 text-odc-600'
                  : 'border-transparent text-gray-500 hover:text-gray-700'
              }`}
            >
              {item.label}
            </button>
          ))}
        </nav>
      </div>

      {tab === 'documents' && (
        <div className="bg-white shadow rounded-lg p-6 space-y-4">
          <h2 className="text-lg font-medium text-gray-900">Documents</h2>
          <p className="text-sm text-gray-500">
            Quote, acknowledgement, packing slip, and invoice for this order.
          </p>
          {docsBusy && (
            <div className="bg-amber-50 border border-amber-200 rounded-md p-4 flex items-center justify-between">
              <p className="text-amber-800 text-sm">Business Central is busy — retry</p>
              <button
                onClick={() => refetchDocs()}
                className="px-3 py-1 text-sm font-medium rounded-md border border-amber-300 text-amber-900 bg-white"
              >
                Retry
              </button>
            </div>
          )}
          {docsLoading && <p className="text-sm text-gray-500">Loading documents…</p>}
          {docsError && !docsBusy && (
            <p className="text-sm text-red-700">{docsError.response?.data?.detail || 'Could not load documents.'}</p>
          )}
          {docError && <p className="text-sm text-red-700">{docError}</p>}
          <ul className="divide-y divide-gray-200">
            {(documents?.documents || []).map((doc) => (
              <li key={doc.type} className="py-4 flex items-center justify-between gap-4">
                <div>
                  <p className="text-sm font-medium text-gray-900">{doc.label}</p>
                  {!doc.available && (
                    <p className="text-xs text-gray-500 mt-1">{doc.reason}</p>
                  )}
                  {doc.retry && (
                    <p className="text-xs text-amber-700 mt-1">{doc.retry_message}</p>
                  )}
                </div>
                <div className="flex gap-2">
                  {doc.retry && (
                    <button
                      onClick={() => refetchDocs()}
                      className="px-3 py-1 text-xs font-medium rounded-md border border-amber-300 text-amber-900 bg-white"
                    >
                      Retry
                    </button>
                  )}
                  <button
                    onClick={() => downloadDoc(doc)}
                    disabled={!doc.available || downloading === doc.type}
                    className="inline-flex items-center px-3 py-1 border border-gray-300 text-xs font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50 disabled:opacity-50"
                  >
                    {downloading === doc.type ? 'Downloading…' : 'View / Download'}
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {tab === 'overview' && (
        <>
          <div className="bg-white shadow rounded-lg p-6">
            <h2 className="text-lg font-medium text-gray-900 mb-4">Order Summary</h2>
            <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
              <div>
                <dt className="text-sm text-gray-500">Status</dt>
                <dd className="mt-1">
                  <StatusBadge status={order.stage_label || order.status} />
                </dd>
              </div>
              {order.order_date && (
                <div>
                  <dt className="text-sm text-gray-500">Order Date</dt>
                  <dd className="mt-1 text-sm font-medium text-gray-900">
                    {formatDate(order.order_date, 'en-US', {
                      year: 'numeric',
                      month: 'long',
                      day: 'numeric'
                    })}
                  </dd>
                </div>
              )}
              {order.total_amount != null && (
                <div>
                  <dt className="text-sm text-gray-500">Total Amount</dt>
                  <dd className="mt-1 text-sm font-medium text-gray-900">
                    ${order.total_amount.toLocaleString('en-US', { minimumFractionDigits: 2 })} {order.currency || 'CAD'}
                  </dd>
                </div>
              )}
              {order.requested_delivery_date && order.requested_delivery_date !== '0001-01-01' && (
                <div>
                  <dt className="text-sm text-gray-500">Requested Delivery</dt>
                  <dd className="mt-1 text-sm font-medium text-gray-900">
                    {formatDate(order.requested_delivery_date, 'en-US', {
                      year: 'numeric',
                      month: 'long',
                      day: 'numeric'
                    })}
                  </dd>
                </div>
              )}
            </dl>
          </div>

          {lines && lines.length > 0 && (
            <div className="bg-white shadow rounded-lg p-6">
              <h2 className="text-lg font-medium text-gray-900 mb-4">Order Lines</h2>
              <div className="overflow-x-auto">
                <table className="min-w-full divide-y divide-gray-200">
                  <thead className="bg-gray-50">
                    <tr>
                      <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Item</th>
                      <th className="px-6 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Description</th>
                      <th className="px-6 py-3 text-right text-xs font-medium text-gray-500 uppercase tracking-wider">Qty</th>
                      <th className="px-6 py-3 text-right text-xs font-medium text-gray-500 uppercase tracking-wider">Unit Price</th>
                      <th className="px-6 py-3 text-right text-xs font-medium text-gray-500 uppercase tracking-wider">Amount</th>
                    </tr>
                  </thead>
                  <tbody className="bg-white divide-y divide-gray-200">
                    {lines.map((line, idx) => (
                      <tr key={idx}>
                        <td className="px-6 py-4 whitespace-nowrap text-sm font-medium text-gray-900">{line.item_number || '-'}</td>
                        <td className="px-6 py-4 text-sm text-gray-900">{line.description || '-'}</td>
                        <td className="px-6 py-4 whitespace-nowrap text-sm text-gray-900 text-right">{line.quantity ?? '-'}</td>
                        <td className="px-6 py-4 whitespace-nowrap text-sm text-gray-900 text-right">
                          {line.unit_price != null ? `$${line.unit_price.toLocaleString('en-US', { minimumFractionDigits: 2 })}` : '-'}
                        </td>
                        <td className="px-6 py-4 whitespace-nowrap text-sm text-gray-900 text-right">
                          {line.line_amount != null ? `$${line.line_amount.toLocaleString('en-US', { minimumFractionDigits: 2 })}` : '-'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {shipments && shipments.length > 0 && (
            <div className="bg-white shadow rounded-lg p-6">
              <h2 className="text-lg font-medium text-gray-900 mb-4">Shipments</h2>
              <div className="space-y-4">
                {shipments.map((shipment) => (
                  <div key={shipment.id} className="border border-gray-200 rounded-lg p-4">
                    <p className="font-medium text-gray-900">
                      {shipment.number ? `Shipment ${shipment.number}` : 'Shipment'}
                    </p>
                    {shipment.shipment_date && (
                      <p className="text-sm text-gray-500">Shipped: {formatDate(shipment.shipment_date)}</p>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {invoices && invoices.length > 0 && (
            <div className="bg-white shadow rounded-lg p-6">
              <h2 className="text-lg font-medium text-gray-900 mb-4">Invoices</h2>
              <ul className="divide-y divide-gray-200">
                {invoices.map((invoice) => (
                  <li key={invoice.id} className="py-3 flex justify-between text-sm">
                    <span className="font-medium text-gray-900">{invoice.number || '-'}</span>
                    <span>{invoice.total_amount != null ? `$${invoice.total_amount.toLocaleString('en-US', { minimumFractionDigits: 2 })}` : '-'}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          <InstallHandoffToggle sourceType="order" sourceId={order.id} sourceNumber={order.number} />
        </>
      )}
    </div>
  )
}

function StatusBadge({ status }) {
  const colors = {
    draft: 'bg-gray-100 text-gray-800',
    open: 'bg-blue-100 text-blue-800',
    released: 'bg-green-100 text-green-800',
    pending_approval: 'bg-yellow-100 text-yellow-800',
    pending_prepayment: 'bg-yellow-100 text-yellow-800',
    completed: 'bg-green-100 text-green-800',
    cancelled: 'bg-red-100 text-red-800',
  }

  return (
    <span className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium ${colors[status] || 'bg-odc-50 text-odc-800'}`}>
      {status}
    </span>
  )
}

function ArrowLeftIcon({ className }) {
  return (
    <svg className={className} fill="none" viewBox="0 0 24 24" stroke="currentColor">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M10 19l-7-7m0 0l7-7m-7 7h18" />
    </svg>
  )
}

function TruckIcon({ className }) {
  return (
    <svg className={className} fill="none" viewBox="0 0 24 24" stroke="currentColor">
      <path d="M9 17a2 2 0 11-4 0 2 2 0 014 0zM19 17a2 2 0 11-4 0 2 2 0 014 0z" />
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M13 16V6a1 1 0 00-1-1H4a1 1 0 00-1 1v10a1 1 0 001 1h1m8-1a1 1 0 01-1 1H9m4-1V8a1 1 0 011-1h2.586a1 1 0 01.707.293l3.414 3.414a1 1 0 01.293.707V16a1 1 0 01-1 1h-1m-6-1a1 1 0 001 1h1M5 17a2 2 0 104 0m-4 0a2 2 0 114 0m6 0a2 2 0 104 0m-4 0a2 2 0 114 0" />
    </svg>
  )
}

export default OrderDetail
