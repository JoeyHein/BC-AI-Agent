import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { installHandoffsApi } from '../../api/customerClient'

const COPY = 'Installation jobs are run through Elevated Doors so the door supply and the install stay on separate tickets. Checking this asks our team to review an Elevated Doors hand-off. Nothing is sent until staff review the request.'

function InstallHandoffToggle({ sourceType, sourceId, sourceNumber, compact = false }) {
  const [open, setOpen] = useState(false)
  const [siteAddress, setSiteAddress] = useState('')
  const [notes, setNotes] = useState('')
  const [done, setDone] = useState(false)

  const mutation = useMutation({
    mutationFn: () => installHandoffsApi.create({
      source_type: sourceType,
      source_id: String(sourceId),
      site_address: siteAddress || undefined,
      notes: notes || undefined,
    }),
    onSuccess: () => setDone(true),
  })

  if (!sourceId) return null

  if (done) {
    return (
      <div className={`bg-green-50 border border-green-200 rounded-lg ${compact ? 'p-3' : 'p-4'}`}>
        <p className="text-sm font-medium text-green-800">Install hand-off requested</p>
        <p className="text-xs text-green-700 mt-1">
          Our team will review the Elevated Doors request for {sourceNumber || 'this job'}.
        </p>
      </div>
    )
  }

  return (
    <div className={`border border-gray-200 rounded-lg bg-white ${compact ? 'p-3' : 'p-4'}`}>
      <label className="flex items-start cursor-pointer">
        <input
          type="checkbox"
          checked={open}
          onChange={(e) => setOpen(e.target.checked)}
          className="mt-1 h-4 w-4 text-odc-600 focus:ring-odc-500 border-gray-300 rounded"
        />
        <span className="ml-2">
          <span className="text-sm font-medium text-gray-800">Add installation (via Elevated Doors)</span>
          <span className="block text-xs text-gray-500 mt-1">{COPY}</span>
        </span>
      </label>
      {open && (
        <div className="mt-3 space-y-2">
          <input
            type="text"
            value={siteAddress}
            onChange={(e) => setSiteAddress(e.target.value)}
            placeholder="Site address (optional)"
            className="w-full border border-gray-300 rounded-md px-3 py-2 text-sm"
          />
          <textarea
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            placeholder="Access notes (optional)"
            rows={2}
            className="w-full border border-gray-300 rounded-md px-3 py-2 text-sm"
          />
          <button
            type="button"
            onClick={() => mutation.mutate()}
            disabled={mutation.isPending}
            className="inline-flex items-center px-3 py-2 text-sm font-medium rounded-md text-white bg-odc-600 hover:bg-odc-700 disabled:opacity-50"
          >
            {mutation.isPending ? 'Saving…' : 'Request install hand-off'}
          </button>
          {mutation.isError && (
            <p className="text-xs text-red-600">
              {mutation.error?.response?.data?.detail || 'Could not save the install request.'}
            </p>
          )}
        </div>
      )}
    </div>
  )
}

export default InstallHandoffToggle
