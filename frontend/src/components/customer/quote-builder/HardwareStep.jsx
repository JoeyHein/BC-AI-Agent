import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { operatorFitApi } from '../../../api/customerClient'
import { isAluminumDoor } from '../../../utils/trackDefaults'

export default function HardwareStep({ door, trackOptions, hardwareOptions, operatorOptions, onChange }) {
  const doorHeightInches = door.doorHeight || 0
  const isOverTenFeetTall = doorHeightInches > 120
  const { data: fitted } = useQuery({
    queryKey: ['operatorFit', door.doorType, door.doorSeries, door.doorWidth, door.doorHeight, door.liftType, door.doorWeight],
    queryFn: async () => {
      const response = await operatorFitApi.fit({
        doorType: door.doorType || 'residential',
        doorSeries: door.doorSeries,
        doorWidth: door.doorWidth,
        doorHeight: door.doorHeight,
        doorWeight: door.doorWeight,
        liftType: door.liftType || 'standard',
      })
      return response.data
    },
    enabled: !!door.doorType,
  })
  const opData = fitted || operatorOptions?.[door.doorType] || operatorOptions?.residential || {}

  // Fitted list already drops operators that do not match this door.
  const operatorBrands = Object.fromEntries(
    Object.entries(opData.operators || {}).filter(([brand]) => /liftmaster|nice|micanan/i.test(brand)).map(([brand, items]) => [
      brand,
      items.map(op => ({
        ...op,
        disabled: isOverTenFeetTall && /chain|belt/i.test(op.name) && !/jackshaft|rjo/i.test(op.name),
      }))
    ])
  )

  // Filter out chain rail, belt rail, and sprocket accessories (part of operator package)
  const accessoryBrands = Object.fromEntries(
    Object.entries(opData.accessories || {}).map(([brand, items]) => [
      brand,
      items.filter(acc => !/chain rail|belt rail|sprocket/i.test(acc.name))
    ]).filter(([, items]) => items.length > 0)
  )
  const [expandedBrands, setExpandedBrands] = useState({})
  const [expandedAccBrands, setExpandedAccBrands] = useState({})

  const toggleBrand = (brand) => setExpandedBrands(prev => ({ ...prev, [brand]: !prev[brand] }))
  const toggleAccBrand = (brand) => setExpandedAccBrands(prev => ({ ...prev, [brand]: !prev[brand] }))

  const toggleAccessory = (partNumber) => {
    const current = door.operatorAccessories || []
    const updated = current.includes(partNumber)
      ? current.filter(p => p !== partNumber)
      : [...current, partNumber]
    onChange({ operatorAccessories: updated })
  }

  // Spring cycle options (must match MIP capacity data in spring calculator)
  const springCycleOptions = [
    { id: 10000, name: '10,000 cycles' },
    { id: 15000, name: '15,000 cycles' },
    { id: 25000, name: '25,000 cycles' },
    { id: 50000, name: '50,000 cycles' },
    { id: 100000, name: '100,000 cycles' },
  ]

  // Shaft type options - auto-detect based on width (14'2" = 170")
  const shaftTypeOptions = [
    { id: 'auto', name: 'Auto (Recommended)', description: door.doorWidth <= 170 ? 'Single shaft (\u226414\'2")' : 'Split shaft with coupler (>14\'2")' },
    { id: 'single', name: 'Single Shaft', description: 'No coupler - up to 14\'2" wide' },
    { id: 'split', name: 'Split Shaft', description: 'Two pieces with coupler' },
  ]

  // Warn if single shaft selected for wide door
  const shaftWarning = door.shaftType === 'single' && door.doorWidth > 170

  // Craft series: only 2" track and no 12" radius option
  const isCraftDoor = door.doorSeries === 'CRAFT'
  const filteredRadius = isCraftDoor
    ? trackOptions?.radius?.filter(r => r.id !== '12')
    : trackOptions?.radius
  const filteredThickness = isCraftDoor
    ? trackOptions?.thickness?.filter(t => t.id !== '3')
    : trackOptions?.thickness

  // Determine allowed track thickness based on selected radius
  const selectedRadius = filteredRadius?.find(r => r.id === door.trackRadius)
  const allowedThickness = selectedRadius?.allowedThickness?.filter(t => !isCraftDoor || t !== '3') || ['2']
  const isLowHeadroom = door.liftType === 'low_headroom'

  // Handle radius change - auto-correct track thickness if needed
  const handleRadiusChange = (radiusId) => {
    const radius = trackOptions?.radius?.find(r => r.id === radiusId)
    const allowed = radius?.allowedThickness || ['2', '3']
    const updates = { trackRadius: radiusId }
    // If current thickness is not allowed for new radius, switch to first allowed
    if (!allowed.includes(door.trackThickness)) {
      updates.trackThickness = allowed[0]
    }
    onChange(updates)
  }

  // Handle lift type change - enforce constraints
  const handleLiftTypeChange = (liftTypeId) => {
    const liftOption = trackOptions?.liftType?.find(lt => lt.id === liftTypeId)
    const updates = { liftType: liftTypeId }
    // Low headroom forces 2" track
    if (liftOption?.forcedTrackSize) {
      updates.trackThickness = String(liftOption.forcedTrackSize)
    }
    // Clear high lift inches when switching away from high_lift
    if (liftTypeId !== 'high_lift') {
      updates.highLiftInches = null
    }
    onChange(updates)
  }

  return (
    <div className="space-y-6">
      {/* Lift Type */}
      {trackOptions?.liftType && (
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-2">
            Lift Type
          </label>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
            {trackOptions.liftType.map((option) => (
              <button
                key={option.id}
                onClick={() => handleLiftTypeChange(option.id)}
                className={`p-3 rounded-lg border-2 text-center transition-all ${
                  door.liftType === option.id
                    ? 'border-odc-500 bg-blue-50'
                    : 'border-gray-200 hover:border-gray-300'
                }`}
              >
                <div className="text-sm font-medium">{option.name}</div>
                <div className="text-xs text-gray-500 mt-1">{option.description}</div>
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Front/Rear torsion mount - only shown for low_headroom */}
      {isLowHeadroom && trackOptions?.lhrMount && (
        <div className="bg-blue-50 border border-blue-200 rounded-lg p-4">
          <label className="block text-sm font-medium text-gray-700 mb-2">
            Low Headroom Mount
          </label>
          <div className="grid grid-cols-2 gap-2">
            {trackOptions.lhrMount.map((option) => (
              <button
                key={option.id}
                onClick={() => onChange({ lhrMount: option.id })}
                className={`p-3 rounded-lg border-2 text-center transition-all ${
                  (door.lhrMount || 'front') === option.id
                    ? 'border-odc-500 bg-white'
                    : 'border-gray-200 bg-white hover:border-gray-300'
                }`}
              >
                <div className="text-sm font-medium">{option.name}</div>
                <div className="text-xs text-gray-500 mt-1">{option.description}</div>
              </button>
            ))}
          </div>
          <div className="mt-2 text-sm text-blue-800">
            Rear mount clears more header. Both quote the same hardware kit — your
            mount choice is printed on the quote for the shop.
          </div>
        </div>
      )}

      {/* High Lift Inches - only shown for high_lift */}
      {door.liftType === 'high_lift' && (
        <div className="bg-amber-50 border border-amber-200 rounded-lg p-4">
          <label className="block text-sm font-medium text-gray-700 mb-2">
            High Lift (inches)
          </label>
          <div className="flex items-center gap-2">
            <input
              type="number"
              min={1}
              value={door.highLiftInches || ''}
              onChange={(e) => onChange({ highLiftInches: parseInt(e.target.value) || null })}
              className="w-24 rounded-md border-gray-300 shadow-sm focus:border-odc-500 focus:ring-odc-500 text-sm"
              placeholder="inches"
            />
            <span className="text-sm text-gray-500">inches above door opening</span>
          </div>
          {door.highLiftInches > 0 && (
            <div className="mt-2 text-sm text-amber-700">
              Total effective height: {door.doorHeight + door.highLiftInches}"
            </div>
          )}
        </div>
      )}

      {/* Track Configuration - only show radius/thickness for standard lift */}
      {door.liftType === 'standard' && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              Track Radius
            </label>
            <div className="space-y-2">
              {filteredRadius?.map((option) => (
                <label key={option.id} className="flex items-center">
                  <input
                    type="radio"
                    name="trackRadius"
                    value={option.id}
                    checked={door.trackRadius === option.id}
                    onChange={(e) => handleRadiusChange(e.target.value)}
                    className="h-4 w-4 text-odc-600 focus:ring-odc-500 border-gray-300"
                  />
                  <span className="ml-2 text-sm text-gray-700">
                    {option.name}
                    {option.note && <span className="text-xs text-amber-600 ml-1">({option.note})</span>}
                  </span>
                </label>
              ))}
            </div>
          </div>

          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              Track Thickness
            </label>
            <div className="space-y-2">
              {filteredThickness?.map((option) => {
                const isDisabled = !allowedThickness.includes(option.id)
                return (
                  <label key={option.id} className={`flex items-center ${isDisabled ? 'opacity-40 cursor-not-allowed' : ''}`}>
                    <input
                      type="radio"
                      name="trackThickness"
                      value={option.id}
                      checked={door.trackThickness === option.id}
                      onChange={(e) => onChange({ trackThickness: e.target.value })}
                      disabled={isDisabled}
                      className="h-4 w-4 text-odc-600 focus:ring-odc-500 border-gray-300"
                    />
                    <span className="ml-2 text-sm text-gray-700">
                      {option.name}
                      {isDisabled && <span className="text-xs text-red-500 ml-1">(not available with {door.trackRadius}" radius)</span>}
                    </span>
                  </label>
                )
              })}
            </div>
          </div>
          {isAluminumDoor(door.doorSeries, door.doorType) && (
            <p className="md:col-span-2 text-xs text-gray-500">
              3&quot; track is standard for aluminum doors. Choose 2&quot; when the opening needs it.
            </p>
          )}
        </div>
      )}

      {/* Track Mount — bracket vs continuous angle. Applies to every
          lift type since the horizontal track is the same standard-lift
          assembly; high-lift / low-headroom / vertical add extension or
          conversion kits on top of that base track. */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Track Mount
        </label>
        <div className="grid grid-cols-2 gap-3 max-w-md">
          {[
            { id: 'bracket', name: 'Bracket Mount', description: 'Standard bracket mounting' },
            { id: 'angle', name: 'Continuous Angle Mount', description: 'Continuous angle mounting' },
          ].map((option) => (
            <button
              key={option.id}
              onClick={() => onChange({ trackMount: option.id })}
              className={`p-3 rounded-lg border-2 text-center transition-all ${
                (door.trackMount || 'bracket') === option.id
                  ? 'border-odc-500 bg-odc-50'
                  : 'border-gray-200 hover:border-gray-300'
              }`}
            >
              <div className="text-sm font-medium">{option.name}</div>
              <div className="text-xs text-gray-500 mt-1">{option.description}</div>
            </button>
          ))}
        </div>
      </div>

      {/* Mounting Surface — wood vs steel jamb. No pricing impact; steel
          adds a comment to the quote so the shop knows how to install. */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Mounting Surface
        </label>
        <div className="grid grid-cols-3 gap-3 max-w-2xl">
          {[
            { id: 'wood', name: 'Wood Mount', description: 'Standard install to wood jamb' },
            { id: 'steel', name: 'Steel Mount / Reverse Angle', description: 'Adds note to quote — same price' },
            { id: 'concrete', name: 'Concrete Mount', description: 'Adds note to quote — same door price' },
          ].map((option) => (
            <button
              key={option.id}
              onClick={() => onChange({ mountSurface: option.id })}
              className={`p-3 rounded-lg border-2 text-center transition-all ${
                (door.mountSurface || 'wood') === option.id
                  ? 'border-odc-500 bg-odc-50'
                  : 'border-gray-200 hover:border-gray-300'
              }`}
            >
              <div className="text-sm font-medium">{option.name}</div>
              <div className="text-xs text-gray-500 mt-1">{option.description}</div>
            </button>
          ))}
        </div>
      </div>

      {/* Low headroom info */}
      {isLowHeadroom && (
        <div className="bg-blue-50 border border-blue-200 rounded-lg p-3">
          <p className="text-sm text-blue-800">
            <span className="font-medium">{door.trackThickness || '2'}" Double Track Low Headroom</span> - Uses {door.trackThickness || '2'}" track with double track configuration for minimal headroom clearance.
          </p>
        </div>
      )}

      {/* Spring Cycles */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Spring Cycle Life
        </label>
        <select
          value={door.targetCycles || 10000}
          onChange={(e) => onChange({ targetCycles: Number(e.target.value) })}
          className="w-full md:w-64 px-3 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-odc-500 focus:border-odc-500"
        >
          {springCycleOptions.map((option) => (
            <option key={option.id} value={option.id}>
              {option.name}
            </option>
          ))}
        </select>
      </div>

      {/* Shaft Type - all door types */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Shaft Configuration
        </label>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          {shaftTypeOptions.map((option) => (
            <button
              key={option.id}
              onClick={() => onChange({ shaftType: option.id })}
              className={`p-3 rounded-lg border-2 text-left transition-all ${
                door.shaftType === option.id
                  ? 'border-odc-500 bg-odc-50'
                  : 'border-gray-200 hover:border-gray-300'
              }`}
            >
              <span className="block text-sm font-medium text-gray-900">{option.name}</span>
              <span className="block text-xs text-gray-500">{option.description}</span>
            </button>
          ))}
        </div>
        {shaftWarning && (
          <div className="mt-2 p-2 bg-yellow-50 border border-yellow-200 rounded-md">
            <p className="text-xs text-yellow-700">
              Warning: Single shaft is only recommended for doors up to 14'2" wide. Your door is {Math.floor(door.doorWidth / 12)}'{door.doorWidth % 12}".
            </p>
          </div>
        )}

        {/* Operator side — drives where the operator mounts on the shaft
            on the shop drawing (right is the industry default). */}
        <div className="mt-4">
          <label className="block text-sm font-medium text-gray-700 mb-2">
            Operator Side <span className="text-xs font-normal text-gray-500">(viewed from inside looking out)</span>
          </label>
          <div className="grid grid-cols-2 gap-3 max-w-md">
            {[
              { id: 'left',  name: 'Left' },
              { id: 'right', name: 'Right' },
            ].map((opt) => (
              <button
                key={opt.id}
                onClick={() => onChange({ operatorSide: opt.id })}
                className={`p-3 rounded-lg border-2 text-center transition-all ${
                  (door.operatorSide || 'right') === opt.id
                    ? 'border-odc-500 bg-odc-50'
                    : 'border-gray-200 hover:border-gray-300'
                }`}
              >
                <span className="text-sm font-medium">{opt.name}</span>
              </button>
            ))}
          </div>
        </div>
      </div>

      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Bottom rubber (astragal)
        </label>
        <select
          value={door.astragalSize || '3'}
          onChange={(e) => onChange({ astragalSize: e.target.value })}
          className="w-full md:w-80 px-3 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-odc-500 focus:border-odc-500"
        >
          <option value="3">3&quot; standard</option>
          <option value="4">4&quot; (only when requested)</option>
          <option value="6.5">6.5&quot; commercial (only when requested)</option>
        </select>
        <p className="mt-1 text-xs text-gray-500">
          3&quot; is the standard on every door, including wide commercial doors.
          Aluminum doors use the 3&quot; aluminum astragal unless 4&quot; or 6.5&quot; is selected.
        </p>
      </div>

      {/* Hardware Options */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Hardware Components
        </label>

        {/* Preset buttons */}
        <div className="flex gap-2 mb-3">
          <button
            onClick={() => onChange({
              hardware: { panels: true, tracks: true, springs: true, struts: true, hardwareKits: true, weatherStripping: true, bottomRetainer: true, shafts: true }
            })}
            className={`px-3 py-1.5 text-xs font-medium rounded-full border transition-all ${
              (door.hardware || {}).panels !== false && (door.hardware || {}).tracks !== false && (door.hardware || {}).springs !== false
                && (door.hardware || {}).hardwareKits !== false && (door.hardware || {}).shafts !== false
                ? 'border-odc-500 bg-blue-50 text-odc-700'
                : 'border-gray-300 text-gray-600 hover:border-gray-400'
            }`}
          >
            Complete Door
          </button>
          <button
            onClick={() => onChange({
              hardware: { panels: true, tracks: false, springs: false, struts: false, hardwareKits: false, weatherStripping: false, bottomRetainer: true, shafts: false }
            })}
            className={`px-3 py-1.5 text-xs font-medium rounded-full border transition-all ${
              (door.hardware || {}).panels !== false && (door.hardware || {}).tracks === false && (door.hardware || {}).springs === false
                ? 'border-odc-500 bg-blue-50 text-odc-700'
                : 'border-gray-300 text-gray-600 hover:border-gray-400'
            }`}
          >
            Door Face Only
          </button>
          <button
            onClick={() => onChange({
              hardware: { panels: false, tracks: true, springs: true, struts: true, hardwareKits: true, weatherStripping: true, bottomRetainer: true, shafts: true }
            })}
            className={`px-3 py-1.5 text-xs font-medium rounded-full border transition-all ${
              (door.hardware || {}).panels === false && (door.hardware || {}).tracks !== false && (door.hardware || {}).springs !== false
                ? 'border-odc-500 bg-blue-50 text-odc-700'
                : 'border-gray-300 text-gray-600 hover:border-gray-400'
            }`}
          >
            Hardware Only
          </button>
        </div>

        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          {hardwareOptions?.map((option) => (
            <label key={option.id} className="flex items-start p-3 border rounded-lg cursor-pointer hover:bg-gray-50">
              <input
                type="checkbox"
                checked={(door.hardware || {})[option.id] !== false}
                onChange={(e) => onChange({
                  hardware: { ...(door.hardware || {}), [option.id]: e.target.checked }
                })}
                className="h-4 w-4 mt-0.5 text-odc-600 focus:ring-odc-500 border-gray-300 rounded"
              />
              <div className="ml-2">
                <span className="text-sm font-medium text-gray-700">{option.name}</span>
                <p className="text-xs text-gray-500">{option.description}</p>
              </div>
            </label>
          ))}
        </div>
      </div>

      {/* Additional Options — fields that flow into the shop-drawing
          optional-extras checklist and BC quote add-on lines. */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Additional Options
        </label>
        <div className="grid grid-cols-2 md:grid-cols-3 gap-2">
          {[
            { id: 'interiorLock', name: 'Interior Side Lock' },
            { id: 'pusherSpring', name: 'Pusher Spring' },
            { id: 'bumperSpring', name: 'Bumper Spring' },
            { id: 'trackGuards',  name: 'Track Guards' },
            { id: 'exhaustPort',  name: 'Exhaust Port' },
          ].map((opt) => (
            <label key={opt.id} className="flex items-center p-2 border rounded-md cursor-pointer hover:bg-gray-50">
              <input
                type="checkbox"
                checked={!!door[opt.id]}
                onChange={(e) => onChange({ [opt.id]: e.target.checked })}
                className="h-4 w-4 text-odc-600 focus:ring-odc-500 border-gray-300 rounded"
              />
              <span className="ml-2 text-sm text-gray-700">{opt.name}</span>
            </label>
          ))}
        </div>

        {/* Man Door — checkbox + spec field (free text for now;
            structured fields can be added later if needed) */}
        <div className="mt-3 border rounded-md p-3">
          <label className="flex items-center">
            <input
              type="checkbox"
              checked={!!door.manDoor}
              onChange={(e) => onChange({
                manDoor: e.target.checked,
                manDoorSpec: e.target.checked ? (door.manDoorSpec || '') : '',
              })}
              className="h-4 w-4 text-odc-600 focus:ring-odc-500 border-gray-300 rounded"
            />
            <span className="ml-2 text-sm font-medium text-gray-700">Man Door</span>
            <span className="ml-2 text-xs text-gray-500">(pass-through door cut into panel)</span>
          </label>
          {door.manDoor && (
            <div className="mt-2">
              <input
                type="text"
                value={door.manDoorSpec || ''}
                onChange={(e) => onChange({ manDoorSpec: e.target.value })}
                placeholder="Size + hinge side + handing (e.g., 36W x 80H, RH out-swing)"
                className="block w-full text-sm rounded-md border-gray-300 shadow-sm focus:border-odc-500 focus:ring-odc-500"
              />
            </div>
          )}
        </div>
      </div>

      {/* Operator */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Door Operator (Optional)
        </label>
        {fitted?.door_weight && (
          <p className="text-xs text-gray-500 mb-2">
            Showing LiftMaster and Nice / Micanan operators that fit this {door.doorWidth}" × {door.doorHeight}" door
            {fitted.door_weight ? ` (about ${Math.round(fitted.door_weight)} lb)` : ''}
            {door.liftType && door.liftType !== 'standard' ? ` with ${door.liftType.replace('_', ' ')}` : ''}.
          </p>
        )}
        {isOverTenFeetTall && (
          <p className="text-xs text-amber-600 mb-2">Chain/belt rail operators are not available for doors over 10' tall.</p>
        )}
        {/* No Operator option */}
        <button
          onClick={() => onChange({ operator: 'NONE' })}
          className={`mb-3 w-full p-3 rounded-lg border-2 text-left transition-all ${
            door.operator === 'NONE' || !door.operator
              ? 'border-odc-500 bg-blue-50'
              : 'border-gray-200 hover:border-gray-300'
          }`}
        >
          <h4 className="font-medium text-gray-900">No Operator</h4>
          <p className="text-xs text-gray-500">Manual operation only</p>
        </button>

        {/* Operators grouped by brand - collapsible */}
        {Object.entries(operatorBrands).map(([brand, items]) => {
          const isExpanded = expandedBrands[brand]
          const selectedInBrand = items.find(op => op.id === door.operator)
          return (
            <div key={brand} className="mb-2">
              <button
                onClick={() => toggleBrand(brand)}
                className={`w-full p-3 rounded-lg border-2 text-left transition-all flex items-center justify-between ${
                  selectedInBrand ? 'border-odc-500 bg-blue-50' : 'border-gray-200 hover:border-gray-300'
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
                      key={op.id}
                      onClick={() => !op.disabled && onChange({ operator: op.id, chainHoist: 'none' })}
                      disabled={op.disabled}
                      className={`p-3 rounded-lg border-2 text-left transition-all ${
                        op.disabled
                          ? 'border-gray-100 bg-gray-50 opacity-50 cursor-not-allowed'
                          : door.operator === op.id
                            ? 'border-odc-500 bg-blue-50'
                            : 'border-gray-200 hover:border-gray-300'
                      }`}
                    >
                      <h4 className="font-medium text-gray-900 text-sm">{op.name}</h4>
                      {op.disabled && <p className="mt-0.5 text-xs text-red-500">Not available for doors over 10' wide</p>}
                      {op.notes && !op.disabled && <p className="mt-0.5 text-xs text-gray-400">{op.notes}</p>}
                      <p className="mt-0.5 text-xs text-gray-300">{op.partNumber}</p>
                    </button>
                  ))}
                </div>
              )}
            </div>
          )
        })}
      </div>

      {/* Manual Chain Hoist — commercial and aluminum, motor-less doors only (1 per door) */}
      {(door.doorType === 'commercial' || door.doorType === 'aluminium') && (door.operator === 'NONE' || !door.operator) && (
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-2">
            Manual Chain Hoist
          </label>
          <p className="text-xs text-gray-500 mb-2">
            Hand-chain operation for doors without a motor. One per door.
          </p>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
            {[
              { id: 'none', name: 'None', desc: 'Push-up / manual', pn: '' },
              { id: 'shaft', name: 'Shaft Mount', desc: 'Standard / vertical lift', pn: 'SP12-00084-00' },
              { id: 'wall', name: 'Wall Mount', desc: 'High-lift / tight headroom', pn: 'FH12-00190-00' },
            ].map((opt) => {
              const selected = (door.chainHoist || 'none') === opt.id
              return (
                <button
                  key={opt.id}
                  onClick={() => onChange({ chainHoist: opt.id })}
                  className={`p-3 rounded-lg border-2 text-left transition-all ${
                    selected ? 'border-odc-500 bg-blue-50' : 'border-gray-200 hover:border-gray-300'
                  }`}
                >
                  <h4 className="font-medium text-gray-900 text-sm">{opt.name}</h4>
                  <p className="mt-0.5 text-xs text-gray-400">{opt.desc}</p>
                  {opt.pn && <p className="mt-0.5 text-xs text-gray-300">{opt.pn}</p>}
                </button>
              )
            })}
          </div>
        </div>
      )}

      {/* Operator Accessories */}
      {Object.keys(accessoryBrands).length > 0 && (
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-2">
            Operator Accessories
          </label>
          {Object.entries(accessoryBrands).map(([brand, items]) => {
            const isExpanded = expandedAccBrands[brand]
            const selectedCount = items.filter(a => (door.operatorAccessories || []).includes(a.id)).length
            return (
              <div key={brand} className="mb-2">
                <button
                  onClick={() => toggleAccBrand(brand)}
                  className={`w-full p-3 rounded-lg border-2 text-left transition-all flex items-center justify-between ${
                    selectedCount > 0 ? 'border-odc-500 bg-blue-50' : 'border-gray-200 hover:border-gray-300'
                  }`}
                >
                  <div>
                    <h4 className="font-medium text-gray-900 text-sm">{brand}</h4>
                    <p className="text-xs text-gray-400">
                      {selectedCount > 0 ? `${selectedCount} selected` : `${items.length} accessories`}
                    </p>
                  </div>
                  <svg className={`w-5 h-5 text-gray-400 transition-transform ${isExpanded ? 'rotate-180' : ''}`} fill="none" viewBox="0 0 24 24" stroke="currentColor">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
                  </svg>
                </button>
                {isExpanded && (
                  <div className="mt-2 ml-2 grid grid-cols-1 md:grid-cols-2 gap-2">
                    {items.map((acc) => {
                      const isSelected = (door.operatorAccessories || []).includes(acc.id)
                      return (
                        <button
                          key={acc.id}
                          onClick={() => toggleAccessory(acc.id)}
                          className={`p-3 rounded-lg border-2 text-left transition-all ${
                            isSelected
                              ? 'border-odc-500 bg-blue-50'
                              : 'border-gray-200 hover:border-gray-300'
                          }`}
                        >
                          <div className="flex items-center justify-between">
                            <h4 className="font-medium text-gray-900 text-sm">{acc.name}</h4>
                            {isSelected && (
                              <svg className="w-5 h-5 text-odc-500 flex-shrink-0" fill="currentColor" viewBox="0 0 20 20">
                                <path fillRule="evenodd" d="M16.707 5.293a1 1 0 010 1.414l-8 8a1 1 0 01-1.414 0l-4-4a1 1 0 011.414-1.414L8 12.586l7.293-7.293a1 1 0 011.414 0z" clipRule="evenodd" />
                              </svg>
                            )}
                          </div>
                          <p className="mt-0.5 text-xs text-gray-300">{acc.partNumber}</p>
                        </button>
                      )
                    })}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
