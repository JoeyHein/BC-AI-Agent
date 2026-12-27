import DoorPreview from '../../DoorPreview'
import QuotePricingDisplay from '../QuotePricingDisplay'
import InstallPriceEstimate from '../InstallPriceEstimate'
import InstallHandoffToggle from '../InstallHandoffToggle'
import { collectDoorsDimensionErrors } from '../../../utils/doorDimensions'

export default function ReviewStep({ doors, config, quoteName, quoteDescription, poNumber, deliveryType, onNameChange, onDescriptionChange, onPoNumberChange, onDeliveryTypeChange, onSave, isSaving, errors, isBCLinked, isHomeBuilder, pricingData, pricingLoading, onGetPricing, onConfirmSubmit, onUpdateDoor, user, savedQuoteId }) {
  const dimensionErrors = collectDoorsDimensionErrors(doors, config)

  function getSeriesName(doorType, seriesId) {
    const series = config?.doorSeries?.[doorType]?.find(s => s.id === seriesId)
    return series?.name || seriesId
  }

  function getOperatorName(doorType, operatorId) {
    if (!operatorId || operatorId === 'NONE') return 'None'
    const opData = config?.operatorOptions?.[doorType] || config?.operatorOptions?.residential || {}
    const allOps = Object.values(opData.operators || {}).flat()
    const op = allOps.find(o => o.id === operatorId)
    return op ? `${op.brand} ${op.name}` : operatorId
  }

  function getColorName(seriesId, colorId) {
    const colorMap = {
      'KANATA': 'KANATA',
      'CRAFT': 'CRAFT',
      'TX380': 'COMMERCIAL',
      'TX450': 'COMMERCIAL',
      'TX500': 'COMMERCIAL',
      'TX450-20': 'COMMERCIAL',
      'TX500-20': 'COMMERCIAL',
      'AL976': 'AL976',
      'SWD': 'AL976',
    }
    const colorKey = colorMap[seriesId] || 'KANATA'
    const color = config?.colors?.[colorKey]?.find(c => c.id === colorId)
    return color?.name || colorId
  }

  return (
    <div className="space-y-6">
      {/* Quote Details */}
      <div className="bg-blue-50 rounded-lg p-4">
        <h3 className="font-medium text-gray-900 mb-4">Quote Details</h3>
        <div className="space-y-4">
          <div>
            <label className="block text-sm font-medium text-gray-700">
              Quote Name *
            </label>
            <input
              type="text"
              value={quoteName}
              onChange={(e) => onNameChange(e.target.value)}
              className={`mt-1 block w-full rounded-md shadow-sm sm:text-sm ${
                errors.name ? 'border-red-300' : 'border-gray-300'
              } focus:border-odc-500 focus:ring-odc-500`}
              placeholder="e.g., Main Garage Door"
            />
            {errors.name && <p className="mt-1 text-sm text-red-600">{errors.name}</p>}
          </div>
          <div>
            <label className="block text-sm font-medium text-gray-700">
              Description (optional)
            </label>
            <textarea
              value={quoteDescription}
              onChange={(e) => onDescriptionChange(e.target.value)}
              rows={2}
              className="mt-1 block w-full rounded-md border-gray-300 shadow-sm focus:border-odc-500 focus:ring-odc-500 sm:text-sm"
              placeholder="Any additional notes..."
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-gray-700">
              PO / Reference Number (optional)
            </label>
            <input
              type="text"
              value={poNumber || ''}
              onChange={(e) => onPoNumberChange(e.target.value)}
              className="mt-1 block w-full md:w-64 rounded-md border-gray-300 shadow-sm focus:border-odc-500 focus:ring-odc-500 sm:text-sm"
              placeholder="e.g., PO-12345"
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              Delivery Method *
            </label>
            <div className="flex space-x-6">
              <label className={`flex items-center space-x-2 cursor-pointer px-4 py-2 rounded-md border-2 transition-all ${
                deliveryType === 'delivery' ? 'border-odc-500 bg-blue-50' : 'border-gray-200 hover:border-gray-300'
              }`}>
                <input
                  type="radio"
                  name="deliveryType"
                  value="delivery"
                  checked={deliveryType === 'delivery'}
                  onChange={(e) => onDeliveryTypeChange(e.target.value)}
                  className="text-odc-600 focus:ring-odc-500"
                />
                <div>
                  <span className="text-sm font-medium text-gray-900">Delivery</span>
                  <p className="text-xs text-gray-500">
                    {user?.freight_override === 'waive'
                      ? 'Freight is waived on your quotes'
                      : user?.freight_override === 'percent'
                        ? `Freight is ${user.freight_percent}% on your quotes`
                        : 'Freight charges apply'}
                  </p>
                </div>
              </label>
              <label className={`flex items-center space-x-2 cursor-pointer px-4 py-2 rounded-md border-2 transition-all ${
                deliveryType === 'pickup' ? 'border-odc-500 bg-blue-50' : 'border-gray-200 hover:border-gray-300'
              }`}>
                <input
                  type="radio"
                  name="deliveryType"
                  value="pickup"
                  checked={deliveryType === 'pickup'}
                  onChange={(e) => onDeliveryTypeChange(e.target.value)}
                  className="text-odc-600 focus:ring-odc-500"
                />
                <div>
                  <span className="text-sm font-medium text-gray-900">Pickup</span>
                  <p className="text-xs text-gray-500">No freight charges</p>
                </div>
              </label>
            </div>
            {deliveryType === 'delivery' && user?.freight_override === 'waive' && (
              <p className="mt-1 text-xs text-green-700">Freight is waived for your account. Delivery quotes are freight $0.</p>
            )}
            {deliveryType === 'delivery' && user?.freight_override !== 'waive' && (
              <p className="mt-1 text-xs text-gray-400 italic">Freight is an estimate. If the actual shipping cost comes in higher, the difference will be added to the invoice.</p>
            )}
            {errors.delivery && <p className="mt-1 text-sm text-red-600">{errors.delivery}</p>}
          </div>
        </div>
      </div>

      {/* Configuration Summary */}
      <div className="bg-gray-50 rounded-lg p-4">
        <h3 className="font-medium text-gray-900 mb-4">Configuration Summary</h3>

        {doors.map((door, index) => (
          <div key={index} className="mb-6 last:mb-0">
            <h4 className="text-sm font-medium text-odc-600 mb-2">
              Door {index + 1} {door.doorCount > 1 && `(Qty: ${door.doorCount})`}
            </h4>

            {/* Door Preview + Details */}
            <div className="flex flex-col md:flex-row gap-6">
              {/* SVG Preview */}
              <div className="flex-shrink-0">
                <DoorPreview
                  width={door.doorWidth}
                  height={door.doorHeight}
                  color={door.panelColor}
                  panelDesign={door.panelDesign}
                  windowInsert={door.windowInsert}
                  windowSection={door.windowSection}
                  windowPositions={door.windowPositions}
                  windowSize={door.windowSize || 'long'}
                  hasInserts={door.hasInserts || false}
                  glassColor={door.glassColor || 'CLEAR'}
                  windowQty={door.windowQty || 0}
                  windowFrameColor={door.windowFrameColor || 'MATCH'}
                  doorType={door.doorType}
                  doorSeries={door.doorSeries || ''}
                  glassPocketsPerSection={door.glassPocketsPerSection || null}
                  showDimensions={true}
                  scale={0.6}
                />
              </div>

              {/* Details Grid */}
              <div className="flex-grow">
                <div className="grid grid-cols-2 gap-4 text-sm">
                  <div>
                    <span className="text-gray-500">Type:</span>
                    <span className="ml-2 text-gray-900 capitalize">{door.doorType}</span>
                  </div>
                  <div>
                    <span className="text-gray-500">Series:</span>
                    <span className="ml-2 text-gray-900">{getSeriesName(door.doorType, door.doorSeries)}</span>
                  </div>
                  <div>
                    <span className="text-gray-500">Size:</span>
                    <span className="ml-2 text-gray-900">
                      {Math.floor(door.doorWidth / 12)}'{door.doorWidth % 12}" x {Math.floor(door.doorHeight / 12)}'{door.doorHeight % 12}"
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">Color:</span>
                    <span className="ml-2 text-gray-900">{getColorName(door.doorSeries, door.panelColor)}</span>
                  </div>
                  <div>
                    <span className="text-gray-500">Design:</span>
                    <span className="ml-2 text-gray-900">{door.panelDesign || 'Not selected'}</span>
                  </div>
                  <div>
                    <span className="text-gray-500">Windows:</span>
                    <span className="ml-2 text-gray-900">
                      {door.hasWindows && door.windowPositions?.length > 0
                        ? `${door.windowPositions.length} window${door.windowPositions.length > 1 ? 's' : ''}`
                        : door.doorType === 'commercial' && door.windowInsert !== 'NONE'
                          ? `${door.windowQty || 0} windows (${door.windowFrameColor || 'BLACK'} frame)`
                          : 'No'}
                    </span>
                  </div>
                  {door.hasWindows && (
                    <>
                      <div>
                        <span className="text-gray-500">Glass:</span>
                        <span className="ml-2 text-gray-900">
                          {door.glassPaneType === 'INSULATED' ? 'Insulated' : door.glassPaneType === 'SINGLE' ? 'Single' : '-'}, {door.glassColor || 'Clear'}
                        </span>
                      </div>
                      {door.hasInserts && (
                        <div>
                          <span className="text-gray-500">Inserts:</span>
                          <span className="ml-2 text-gray-900">{door.windowInsert}</span>
                        </div>
                      )}
                    </>
                  )}
                  <div>
                    <span className="text-gray-500">Bottom rubber:</span>
                    <span className="ml-2 text-gray-900">
                      {(door.astragalSize || '3') === '6.5' ? '6.5"' : `${door.astragalSize || '3'}"`}
                      {(door.astragalSize || '3') === '3' ? ' standard' : ''}
                    </span>
                  </div>
                  <div>
                    <span className="text-gray-500">Track:</span>
                    <span className="ml-2 text-gray-900">
                      {door.liftType === 'low_headroom'
                        ? `${door.trackThickness || '2'}" Double Track Low Headroom (${(door.lhrMount || 'front') === 'rear' ? 'Rear' : 'Front'} Mount)`
                        : `${door.trackRadius}" radius / ${door.trackThickness}" track`}
                      {door.liftType === 'high_lift' && ' (High Lift)'}
                      {door.liftType === 'vertical' && ' (Vertical Lift)'}
                    </span>
                  </div>
                  {door.liftType === 'high_lift' && door.highLiftInches > 0 && (
                    <div>
                      <span className="text-gray-500">High Lift:</span>
                      <span className="ml-2 text-gray-900">
                        +{door.highLiftInches}" (effective height: {door.doorHeight + door.highLiftInches}")
                      </span>
                    </div>
                  )}
                  {door.liftType === 'vertical' && (
                    <div>
                      <span className="text-gray-500">Lift:</span>
                      <span className="ml-2 text-gray-900">Full vertical</span>
                    </div>
                  )}
                  <div>
                    <span className="text-gray-500">Spring Cycles:</span>
                    <span className="ml-2 text-gray-900">{(door.targetCycles || 10000).toLocaleString()}</span>
                  </div>
                  <div>
                    <span className="text-gray-500">Shaft:</span>
                    <span className="ml-2 text-gray-900 capitalize">{door.shaftType || 'auto'}</span>
                  </div>
                  <div>
                    <span className="text-gray-500">Operator:</span>
                    <span className="ml-2 text-gray-900">{getOperatorName(door.doorType, door.operator)}</span>
                  </div>
                  {door.chainHoist && door.chainHoist !== 'none' && (door.doorType === 'commercial' || door.doorType === 'aluminium') && (
                    <div>
                      <span className="text-gray-500">Chain Hoist:</span>
                      <span className="ml-2 text-gray-900">{door.chainHoist === 'wall' ? 'Wall mount' : 'Shaft mount'}</span>
                    </div>
                  )}
                </div>

                {/* Hardware Summary */}
                <div className="mt-3">
                  <span className="text-sm text-gray-500">Hardware: </span>
                  <span className="text-sm text-gray-700">
                    {Object.entries(door.hardware || {})
                      .filter(([_, v]) => v)
                      .map(([k]) => k.replace(/([A-Z])/g, ' $1').trim())
                      .join(', ')}
                  </span>
                </div>
              </div>
            </div>
          </div>
        ))}
      </div>

      {savedQuoteId && (
        <InstallHandoffToggle sourceType="quote" sourceId={savedQuoteId} sourceNumber={quoteName} />
      )}

      {/* Installation Estimates (Home Builders only) */}
      {isHomeBuilder && doors.length > 0 && (
        <div className="space-y-4">
          {doors.map((door, index) => (
            <div key={`install-${index}`}>
              {doors.length > 1 && (
                <p className="text-xs font-medium text-gray-500 mb-1">
                  Door {index + 1} Installation
                </p>
              )}
              <InstallPriceEstimate
                town={door.installTown || ''}
                onTownChange={(town) => onUpdateDoor(index, { installTown: town })}
              />
            </div>
          ))}
        </div>
      )}

      {/* Error Messages */}
      {dimensionErrors.length > 0 && (
        <div className="bg-red-50 border border-red-200 rounded-md p-3">
          {dimensionErrors.map((msg) => (
            <p key={msg} className="text-sm text-red-700">{msg}</p>
          ))}
        </div>
      )}
      {errors.pricing && (
        <div className="bg-red-50 border border-red-200 rounded-md p-3">
          <p className="text-sm text-red-700">{errors.pricing}</p>
        </div>
      )}
      {errors.submit && (
        <div className="bg-red-50 border border-red-200 rounded-md p-3">
          <p className="text-sm text-red-700">{errors.submit}</p>
        </div>
      )}

      {/* Pricing Display */}
      {pricingData && pricingData.pricing && (
        <QuotePricingDisplay
          pricing={pricingData.pricing}
          linePricing={pricingData.line_pricing}
          linesFailed={pricingData.lines_failed}
          bcQuoteNumber={pricingData.bc_quote_number}
          doorResults={pricingData.door_results}
          priceWarnings={pricingData.price_override_warnings}
          freight={pricingData.freight}
        />
      )}

      {/* Action Buttons */}
      <div className="space-y-3">
        {/* Get Pricing Button (for BC-linked accounts) */}
        {isBCLinked && !pricingData && (
          <button
            onClick={onGetPricing}
            disabled={pricingLoading || !quoteName.trim() || dimensionErrors.length > 0}
            className="w-full inline-flex justify-center items-center px-6 py-3 border border-transparent text-base font-medium rounded-md shadow-sm text-white bg-green-600 hover:bg-green-700 disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {pricingLoading ? (
              <>
                <svg className="animate-spin -ml-1 mr-3 h-5 w-5 text-white" fill="none" viewBox="0 0 24 24">
                  <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"></circle>
                  <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
                </svg>
                Generating Pricing...
              </>
            ) : (
              'Get Quote Pricing'
            )}
          </button>
        )}

        {/* Confirm & Submit (after pricing is loaded) */}
        {pricingData && pricingData.pricing && (
          <button
            onClick={onConfirmSubmit}
            disabled={isSaving}
            className="w-full inline-flex justify-center items-center px-6 py-3 border border-transparent text-base font-medium rounded-md shadow-sm text-white bg-odc-600 hover:bg-odc-700 disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {isSaving ? (
              <>
                <svg className="animate-spin -ml-1 mr-3 h-5 w-5 text-white" fill="none" viewBox="0 0 24 24">
                  <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"></circle>
                  <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
                </svg>
                Submitting...
              </>
            ) : (
              'Confirm & Submit Quote'
            )}
          </button>
        )}

        {/* Save as Draft (always available) */}
        <button
          onClick={onSave}
          disabled={isSaving || !quoteName.trim()}
          className={`w-full inline-flex justify-center items-center px-6 py-3 border text-base font-medium rounded-md shadow-sm disabled:opacity-50 disabled:cursor-not-allowed ${
            pricingData
              ? 'border-gray-300 text-gray-700 bg-white hover:bg-gray-50'
              : 'border-transparent text-white bg-odc-600 hover:bg-odc-700'
          }`}
        >
          {isSaving && !pricingData ? (
            <>
              <svg className="animate-spin -ml-1 mr-3 h-5 w-5" fill="none" viewBox="0 0 24 24">
                <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"></circle>
                <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
              </svg>
              Saving...
            </>
          ) : (
            'Save as Draft'
          )}
        </button>
      </div>

      {/* Helper text */}
      <p className="text-xs text-gray-500 text-center">
        {isBCLinked
          ? 'Get pricing to see your customer-specific prices before submitting.'
          : 'Save your quote as a draft. Contact support to link your account for pricing.'}
      </p>
    </div>
  )
}
