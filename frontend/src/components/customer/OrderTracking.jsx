import { useState } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ordersApi } from '../../api/customerClient'
import { useCustomerAuth } from '../../contexts/CustomerAuthContext'
import { formatDate } from '../../utils/datetime'

function OrderTracking() {
  const { id } = useParams()
  const navigate = useNavigate()
  const { isBCLinked } = useCustomerAuth()
  const [openGroups, setOpenGroups] = useState(false)

  const { data, isLoading, error } = useQuery({
    queryKey: ['orderTracking', id],
    queryFn: async () => {
      const response = await ordersApi.getTracking(id)
      return response.data
    },
    enabled: isBCLinked,
    refetchInterval: 5 * 60 * 1000,
    refetchOnWindowFocus: true,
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
    return (
      <div className="bg-red-50 p-4 rounded-md">
        <p className="text-red-700">Failed to load tracking information. Please try again.</p>
        <button
          onClick={() => navigate('/orders')}
          className="mt-4 text-odc-600 hover:text-odc-500"
        >
          Back to orders
        </button>
      </div>
    )
  }

  const { order_number, current_status, timeline, shipments, eta, stage_label, detail, groups } = data
  const steps = timeline || []

  const completedSteps = steps.filter(t => t.status === 'completed').length
  const currentStepIndex = steps.findIndex(t => t.status === 'current')
  const progressPercent = steps.length === 0
    ? 0
    : currentStepIndex >= 0
      ? ((currentStepIndex + 0.5) / steps.length) * 100
      : (completedSteps / steps.length) * 100

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <button
            onClick={() => navigate(`/orders/${id}`)}
            className="text-sm text-gray-500 hover:text-gray-700 flex items-center"
          >
            <ArrowLeftIcon className="h-4 w-4 mr-1" />
            Back to order details
          </button>
          <h1 className="mt-2 text-2xl font-bold text-gray-900">
            Track Order {order_number || `${id.substring(0, 8)}...`}
          </h1>
          {detail?.summary && (
            <p className="mt-1 text-sm text-gray-600">{detail.summary}</p>
          )}
        </div>
        <StatusBadge status={stage_label || current_status} />
      </div>

      {eta && (
        <div className="bg-white shadow rounded-lg p-4 sm:p-6">
          <p className="text-sm font-medium text-gray-500">Estimated next update</p>
          <p className="mt-1 text-lg font-semibold text-gray-900">
            {formatDate(eta, 'en-US', { year: 'numeric', month: 'long', day: 'numeric' })}
          </p>
        </div>
      )}

      <div className="bg-white shadow rounded-lg p-4 sm:p-6">
        <h2 className="text-lg font-medium text-gray-900 mb-6">Order Progress</h2>

        <div className="relative">
          <div className="overflow-hidden h-3 text-xs flex rounded-full bg-gray-200">
            <div
              style={{ width: `${progressPercent}%` }}
              className="shadow-none flex flex-col text-center whitespace-nowrap text-white justify-center bg-gradient-to-r from-odc-500 to-odc-600 rounded-full transition-all duration-1000 ease-out"
            />
          </div>

          <ol className="mt-4 hidden gap-2 md:flex md:justify-between">
            {steps.map((step, index) => (
              <li
                key={step.event_type}
                className={`flex min-w-0 flex-1 flex-col ${index === 0 ? 'items-start' : index === steps.length - 1 ? 'items-end' : 'items-center'}`}
              >
                <div className="relative">
                  <div className={`w-10 h-10 rounded-full flex items-center justify-center text-sm font-medium ${
                    step.status === 'completed'
                      ? 'bg-green-500 text-white'
                      : step.status === 'current'
                      ? 'bg-odc-500 text-white'
                      : 'bg-gray-200 text-gray-500'
                  }`}>
                    {step.status === 'completed' ? (
                      <CheckIcon className="h-5 w-5" />
                    ) : (
                      index + 1
                    )}
                  </div>
                  {step.status === 'current' && (
                    <span className="absolute inset-0 rounded-full animate-ping bg-odc-400 opacity-30" />
                  )}
                </div>
                <p className={`mt-2 text-xs font-medium text-center ${
                  step.status === 'completed' || step.status === 'current'
                    ? 'text-gray-900'
                    : 'text-gray-400'
                }`}>
                  {step.description}
                </p>
                {step.timestamp && (
                  <p className="text-xs text-gray-500">
                    {formatDate(step.timestamp)}
                  </p>
                )}
              </li>
            ))}
          </ol>
        </div>
      </div>

      <div className="bg-white shadow rounded-lg p-4 sm:p-6">
        <h2 className="text-lg font-medium text-gray-900 mb-4">Timeline</h2>
        <div className="flow-root">
          <ul className="-mb-8">
            {steps.map((event, eventIdx) => (
              <li key={event.event_type}>
                <div className="relative pb-8">
                  {eventIdx !== steps.length - 1 && (
                    <span
                      className={`absolute top-4 left-4 -ml-px h-full w-0.5 ${
                        event.status === 'completed' ? 'bg-green-500' : 'bg-gray-200'
                      }`}
                      aria-hidden="true"
                    />
                  )}
                  <div className="relative flex space-x-3">
                    <div>
                      <span className={`h-8 w-8 rounded-full flex items-center justify-center ring-8 ring-white ${
                        event.status === 'completed'
                          ? 'bg-green-500'
                          : event.status === 'current'
                          ? 'bg-odc-500'
                          : 'bg-gray-200'
                      }`}>
                        {event.status === 'completed' ? (
                          <CheckIcon className="h-5 w-5 text-white" />
                        ) : event.status === 'current' ? (
                          <ClockIcon className="h-5 w-5 text-white" />
                        ) : (
                          <div className="h-2 w-2 rounded-full bg-gray-400" />
                        )}
                      </span>
                    </div>
                    <div className="min-w-0 flex-1 pt-1.5 flex flex-col gap-1 sm:flex-row sm:justify-between sm:space-x-4">
                      <div>
                        <p className={`text-sm ${
                          event.status === 'pending' ? 'text-gray-400' : 'text-gray-900'
                        }`}>
                          {event.description}
                        </p>
                        {event.detail && event.status !== 'pending' && (
                          <p className="mt-1 text-xs text-gray-500">{event.detail}</p>
                        )}
                        {event.status === 'current' && (
                          <p className="mt-1 text-xs text-odc-600">
                            In progress
                          </p>
                        )}
                      </div>
                      {event.timestamp && (
                        <div className="text-sm whitespace-nowrap text-gray-500">
                          <time dateTime={event.timestamp}>
                            {formatDate(event.timestamp, 'en-US', {
                              month: 'short',
                              day: 'numeric'
                            })}
                          </time>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </div>
      </div>

      {groups && groups.length > 1 && (
        <div className="bg-white shadow rounded-lg p-4 sm:p-6">
          <button
            type="button"
            onClick={() => setOpenGroups((value) => !value)}
            className="flex w-full items-center justify-between text-left"
          >
            <h2 className="text-lg font-medium text-gray-900">Item groups</h2>
            <span className="text-sm text-odc-600">{openGroups ? 'Hide' : 'Show'}</span>
          </button>
          {openGroups && (
            <ul className="mt-4 divide-y divide-gray-100">
              {groups.map((group) => (
                <li key={group.label} className="py-3">
                  <p className="text-sm font-medium text-gray-900">{group.label}</p>
                  <p className="text-sm text-gray-600">{group.stage_label}</p>
                  {group.stage_at && (
                    <p className="text-xs text-gray-500">{formatDate(group.stage_at)}</p>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {shipments && shipments.length > 0 && (
        <div className="bg-white shadow rounded-lg p-4 sm:p-6">
          <h2 className="text-lg font-medium text-gray-900 mb-4">Shipments</h2>
          <div className="space-y-4">
            {shipments.map((shipment) => (
              <div key={shipment.id} className="border border-gray-200 rounded-lg p-4">
                <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
                  <div>
                    <p className="font-medium text-gray-900">
                      {shipment.number ? `Shipment ${shipment.number}` : 'Shipment'}
                    </p>
                    {shipment.shipment_date && (
                      <p className="text-sm text-gray-500">
                        Shipped: {formatDate(shipment.shipment_date)}
                      </p>
                    )}
                  </div>
                  {shipment.ship_to_name && (
                    <p className="text-sm text-gray-500">
                      Ship to: {shipment.ship_to_name}
                    </p>
                  )}
                </div>
              </div>
            ))}
          </div>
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

function ArrowLeftIcon({ className }) {
  return (
    <svg className={className} fill="none" viewBox="0 0 24 24" stroke="currentColor">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M10 19l-7-7m0 0l7-7m-7 7h18" />
    </svg>
  )
}

function CheckIcon({ className }) {
  return (
    <svg className={className} fill="currentColor" viewBox="0 0 20 20">
      <path fillRule="evenodd" d="M16.707 5.293a1 1 0 010 1.414l-8 8a1 1 0 01-1.414 0l-4-4a1 1 0 011.414-1.414L8 12.586l7.293-7.293a1 1 0 011.414 0z" clipRule="evenodd" />
    </svg>
  )
}

function ClockIcon({ className }) {
  return (
    <svg className={className} fill="none" viewBox="0 0 24 24" stroke="currentColor">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
    </svg>
  )
}

export default OrderTracking
