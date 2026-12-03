import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'

function sizingApplies(door) {
  const type = door.windowInsert === 'PANORAMA' ? 'commercial' : door.doorType
  return type === 'commercial' || type === 'aluminium'
}

function sizingBody(door) {
  const openings = door.openingsPerDay
  return {
    doorSeries: door.doorSeries || null,
    doorType: door.windowInsert === 'PANORAMA' ? 'commercial' : (door.doorType || null),
    doorWidth: Number(door.doorWidth) || 0,
    doorHeight: Number(door.doorHeight) || 0,
    liftType: door.liftType || 'standard',
    highLiftInches: door.liftType === 'high_lift' ? (door.highLiftInches || null) : null,
    doorWeight: door.doorWeight === '' || door.doorWeight == null ? null : Number(door.doorWeight),
    openingsPerDay: openings === '' || openings == null ? null : Number(openings),
    operatorVoltage: door.operatorVoltage || null,
  }
}

/**
 * Commercial LiftMaster and Nice/Micanan lists come from the sizing chart.
 * Residential keeps the older chain/belt height limit. Other commercial
 * brands stay listed until a chart exists for them.
 */
export default function OperatorSelect({ door, operatorOptions, onChange, sizeOperators, allowOverride = false }) {
  const operatorDoorType = door.windowInsert === 'PANORAMA' ? 'commercial' : door.doorType
  const opData = operatorOptions?.[operatorDoorType] || operatorOptions?.residential || {}
  const applies = sizingApplies(door)
  const isOverTenFeetTall = (door.doorHeight || 0) > 120
  const [expandedBrands, setExpandedBrands] = useState({})

  const sizingQuery = useQuery({
    queryKey: ['operator-sizing', sizingBody(door)],
    queryFn: async () => (await sizeOperators(sizingBody(door))).data,
    enabled: applies && !!sizeOperators && (door.doorWidth || 0) > 0 && (door.doorHeight || 0) > 0,
  })
  const sizing = sizingQuery.data?.data
  const parts = sizing?.parts || null

  const operatorBrands = Object.fromEntries(
    Object.entries(opData.operators || {}).map(([brand, items]) => {
      const visible = items.map((op) => {
        const info = parts ? parts[op.id] : null
        if (applies && parts && info && !info.eligible) {
          return null
        }
        const legacyDisabled = !applies && isOverTenFeetTall && /chain|belt/i.test(op.name)
        return {
          ...op,
          disabled: legacyDisabled,
          recommended: !!(info && info.recommended),
          sizingReason: info?.reason || '',
        }
      }).filter(Boolean)
      return [brand, visible]
    }).filter(([, items]) => items.length > 0)
  )

  const selectedInfo = parts ? parts[door.operator] : null
  const selectedRejected = !!(selectedInfo && !selectedInfo.eligible)
  const chartNotes = []
  if (sizing?.brands) {
    for (const [brand, block] of Object.entries(sizing.brands)) {
      if (brand === 'Nice') continue
      if (block.recommended) {
        const stocked = (block.recommended.part_numbers || []).length > 0
        chartNotes.push({
          brand,
          text: block.recommended.reason,
          stocked,
        })
      }
    }
  }

  return (
    <div>
      <label className="block text-sm font-medium text-gray-700 mb-2">
        Door Operator
      </label>
      {applies && (
        <div className="mb-3">
          <label className="block text-sm font-medium text-gray-700 mb-1" htmlFor="openings-per-day">
            Openings per day
          </label>
          <input
            id="openings-per-day"
            type="number"
            min="0"
            value={door.openingsPerDay ?? ''}
            onChange={(e) => onChange({ openingsPerDay: e.target.value })}
            placeholder="40 if left blank"
            aria-label="Openings per day"
            className="w-full md:w-64 px-3 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-odc-500 focus:border-odc-500"
          />
          <p className="mt-1 text-xs text-gray-500">
            Optional. Blank uses 40 openings a day. Light-duty operators rated under that are not offered.
          </p>
        </div>
      )}
      {applies && sizingQuery.isError && (
        <p className="text-xs text-amber-600 mb-2">
          Operator sizing did not load. The full catalog is shown until it does.
        </p>
      )}
      {!applies && isOverTenFeetTall && (
        <p className="text-xs text-amber-600 mb-2">Chain/belt rail operators are not available for doors over 10' tall.</p>
      )}
      {chartNotes.map((note) => (
        <p key={note.brand} className="text-xs text-odc-700 mb-2">
          {note.brand} chart: {note.text}
          {!note.stocked && ' No matching part is in the catalog yet.'}
        </p>
      ))}
      {selectedRejected && (
        <div className="mb-3 rounded-lg border border-amber-300 bg-amber-50 p-3">
          <p className="text-sm text-amber-900">
            The selected operator is outside the chart. {selectedInfo.reason}
          </p>
          {allowOverride && (
            <label className="mt-2 flex items-start gap-2 text-sm text-amber-900">
              <input
                type="checkbox"
                checked={!!door.operatorSizingOverride}
                onChange={(e) => onChange({ operatorSizingOverride: e.target.checked })}
                className="mt-0.5 h-4 w-4 text-odc-600 border-gray-300 rounded"
              />
              Staff override: keep this operator on the quote. Saving still warns unless enforcement is set to block, which this checkbox allows through.
            </label>
          )}
        </div>
      )}
      <button
        type="button"
        onClick={() => onChange({ operator: 'NONE', operatorSizingOverride: false })}
        className={`mb-3 w-full p-3 rounded-lg border-2 text-left transition-all ${
          door.operator === 'NONE' || !door.operator
            ? 'border-odc-500 bg-odc-50'
            : 'border-gray-200 hover:border-gray-300'
        }`}
      >
        <h4 className="font-medium text-gray-900">No Operator</h4>
        <p className="text-xs text-gray-500">Manual operation only</p>
      </button>
      {Object.entries(operatorBrands).map(([brand, items]) => {
        const isExpanded = expandedBrands[brand]
        const selectedInBrand = items.find((op) => op.id === door.operator)
        return (
          <div key={brand} className="mb-2">
            <button
              type="button"
              onClick={() => setExpandedBrands((prev) => ({ ...prev, [brand]: !prev[brand] }))}
              className={`w-full p-3 rounded-lg border-2 text-left transition-all flex items-center justify-between ${
                selectedInBrand ? 'border-odc-500 bg-odc-50' : 'border-gray-200 hover:border-gray-300'
              }`}
            >
              <div>
                <h4 className="font-medium text-gray-900 text-sm">{brand}</h4>
                {selectedInBrand && (
                  <p className="text-xs text-odc-600 mt-0.5">{selectedInBrand.name}</p>
                )}
                {!selectedInBrand && (
                  <p className="text-xs text-gray-400">{items.length} operators</p>
                )}
              </div>
              <svg className={`w-5 h-5 text-gray-400 transition-transform ${isExpanded ? 'rotate-180' : ''}`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
              </svg>
            </button>
            {isExpanded && (
              <div className="mt-2 ml-2 grid grid-cols-1 md:grid-cols-2 gap-2">
                {items.map((op) => (
                  <button
                    type="button"
                    key={op.id}
                    onClick={() => !op.disabled && onChange({ operator: op.id, chainHoist: 'none', operatorSizingOverride: false })}
                    disabled={op.disabled}
                    className={`p-3 rounded-lg border-2 text-left transition-all ${
                      op.disabled
                        ? 'border-gray-100 bg-gray-50 opacity-50 cursor-not-allowed'
                        : door.operator === op.id
                          ? 'border-odc-500 bg-odc-50'
                          : 'border-gray-200 hover:border-gray-300'
                    }`}
                  >
                    <h4 className="font-medium text-gray-900 text-sm">
                      {op.name}
                      {op.recommended && (
                        <span className="ml-2 inline-flex items-center rounded bg-odc-600 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-white">
                          Recommended
                        </span>
                      )}
                    </h4>
                    {op.recommended && op.sizingReason && (
                      <p className="mt-0.5 text-xs text-odc-700">{op.sizingReason}</p>
                    )}
                    {op.disabled && <p className="mt-0.5 text-xs text-red-500">Not available for doors over 10' tall</p>}
                    {op.notes && !op.disabled && !op.recommended && <p className="mt-0.5 text-xs text-gray-400">{op.notes}</p>}
                    <p className="mt-0.5 text-xs text-gray-300">{op.partNumber}</p>
                  </button>
                ))}
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}
