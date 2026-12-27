import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import { ordersApi } from '../../api/customerClient'
import { useCustomerAuth } from '../../contexts/CustomerAuthContext'
import { formatDate } from '../../utils/datetime'

function MyOrders() {
  const [filter, setFilter] = useState('all')
  const { isBCLinked } = useCustomerAuth()
  const navigate = useNavigate()
  const reorderMutation = useMutation({
    mutationFn: (orderId) => ordersApi.reorder(orderId),
    onSuccess: (response) => {
      const newId = response.data?.id
      if (newId) navigate(`/saved-quotes/${newId}`)
    },
    onError: (err) => {
      alert(err.response?.data?.detail || 'Could not start a reorder.')
    },
  })

  const { data: orders, isLoading, error } = useQuery({
    queryKey: ['orders'],
    queryFn: async () => {
      const response = await ordersApi.getAll()
      return response.data
    },
    enabled: isBCLinked,
    refetchOnWindowFocus: true,
    refetchInterval: 5 * 60 * 1000,
  })

  const isComplete = (order) =>
    order.stage === 'shipped_to_customer' || ['completed', 'cancelled'].includes(order.status)

  const filteredOrders = orders?.filter(order => {
    if (filter === 'active') return !isComplete(order)
    if (filter === 'completed') return isComplete(order)
    return true
  }) || []

  if (!isBCLinked) {
    return (
      <div className="bg-yellow-50 p-6 rounded-lg text-center">
        <h2 className="text-lg font-medium text-yellow-800">Account Not Linked</h2>
        <p className="mt-2 text-yellow-700">
          Your account is not yet linked to our business system.
          Please contact support to link your account and view your orders.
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

  if (error) {
    return (
      <div className="bg-red-50 p-4 rounded-md">
        <p className="text-red-700">Failed to load orders. Please try again.</p>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div>
        <h1 className="text-2xl font-bold text-gray-900">My Orders</h1>
        <p className="mt-1 text-sm text-gray-500">
          Track your orders and view their status
        </p>
      </div>

      {/* Filter tabs */}
      <div className="border-b border-gray-200">
        <nav className="-mb-px flex space-x-8">
          {[
            { key: 'all', label: 'All Orders', count: orders?.length || 0 },
            { key: 'active', label: 'Active', count: orders?.filter(o => !(o.stage === 'shipped_to_customer' || ['completed', 'cancelled'].includes(o.status))).length || 0 },
            { key: 'completed', label: 'Completed', count: orders?.filter(o => o.stage === 'shipped_to_customer' || o.status === 'completed').length || 0 },
          ].map((tab) => (
            <button
              key={tab.key}
              onClick={() => setFilter(tab.key)}
              className={`whitespace-nowrap py-4 px-1 border-b-2 font-medium text-sm ${
                filter === tab.key
                  ? 'border-odc-500 text-odc-600'
                  : 'border-transparent text-gray-500 hover:text-gray-700 hover:border-gray-300'
              }`}
            >
              {tab.label}
              <span className={`ml-2 py-0.5 px-2.5 rounded-full text-xs ${
                filter === tab.key ? 'bg-blue-100 text-odc-600' : 'bg-gray-100 text-gray-900'
              }`}>
                {tab.count}
              </span>
            </button>
          ))}
        </nav>
      </div>

      {/* Orders list */}
      {filteredOrders.length === 0 ? (
        <div className="text-center py-12 bg-white rounded-lg shadow">
          <TruckIcon className="mx-auto h-12 w-12 text-gray-400" />
          <h3 className="mt-2 text-sm font-medium text-gray-900">No orders</h3>
          <p className="mt-1 text-sm text-gray-500">
            {filter === 'all'
              ? "You don't have any orders yet."
              : `No ${filter} orders found.`}
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          {filteredOrders.map((order) => (
            <div key={order.id} className="bg-white shadow rounded-lg overflow-hidden">
              <div className="p-6">
                <div className="flex items-center justify-between">
                  <div>
                    <h3 className="text-lg font-medium text-gray-900">
                      {order.number ? `Order ${order.number}` : `Order ${order.id.substring(0, 8)}...`}
                    </h3>
                    {order.order_date && (
                      <p className="mt-1 text-sm text-gray-500">
                        Placed on {formatDate(order.order_date, 'en-US', {
                          year: 'numeric',
                          month: 'long',
                          day: 'numeric'
                        })}
                      </p>
                    )}
                  </div>
                  <StatusBadge status={order.stage_label || order.status} />
                </div>

                <div className="mt-4 flex flex-col gap-2 sm:flex-row sm:items-center sm:space-x-6">
                  {order.total_amount != null && (
                    <p className="text-sm text-gray-700">
                      Total: <span className="font-medium">
                        ${order.total_amount.toLocaleString('en-US', { minimumFractionDigits: 2 })} {order.currency || 'CAD'}
                      </span>
                    </p>
                  )}
                  {order.eta && (
                    <p className="text-sm text-gray-700">
                      Estimated: <span className="font-medium">
                        {formatDate(order.eta, 'en-US', {
                          year: 'numeric',
                          month: 'long',
                          day: 'numeric'
                        })}
                      </span>
                    </p>
                  )}
                  {!order.eta && order.requested_delivery_date && order.requested_delivery_date !== '0001-01-01' && (
                    <p className="text-sm text-gray-700">
                      Est. Delivery: <span className="font-medium">
                        {formatDate(order.requested_delivery_date, 'en-US', {
                          year: 'numeric',
                          month: 'long',
                          day: 'numeric'
                        })}
                      </span>
                    </p>
                  )}
                </div>

                <div className="mt-6 flex items-center space-x-4">
                  <Link
                    to={`${order.id}`}
                    className="text-sm font-medium text-odc-600 hover:text-odc-500"
                  >
                    View Details
                  </Link>
                  <Link
                    to={`${order.id}/tracking`}
                    className="text-sm font-medium text-odc-600 hover:text-odc-500"
                  >
                    Track Order
                  </Link>
                  <button
                    onClick={() => reorderMutation.mutate(order.id)}
                    disabled={reorderMutation.isPending}
                    className="text-sm font-medium text-odc-600 hover:text-odc-500 disabled:opacity-50"
                  >
                    Reorder / Duplicate
                  </button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function StatusBadge({ status }) {
  return (
    <span className="inline-flex items-center px-3 py-1 rounded-full text-sm font-medium bg-odc-50 text-odc-800">
      {status || 'Pending'}
    </span>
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

export default MyOrders
