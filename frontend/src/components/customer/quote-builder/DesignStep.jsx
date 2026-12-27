import { useEffect } from 'react'
import { swatchStyle } from 'door-renderer'
import {
  hasGlassPockets,
  pocketConstraints,
  sectionCountForHeight,
  getCurrentPocketCount,
  buildPocketsForCount,
} from '../../../utils/glassPockets'

export default function DesignStep({ door, colors, panelDesigns, config, onChange }) {
  const isAluminium = door.doorType === 'aluminium'
  const seriesData = config?.doorSeries?.aluminium?.find(s => s.id === door.doorSeries)

  // Get colors for current series
  const colorMap = {
    'KANATA': 'KANATA',
    'CRAFT': 'CRAFT',
    'TX380': 'COMMERCIAL',
    'TX450': 'COMMERCIAL',
    'TX500': 'COMMERCIAL',
    'TX450-20': 'COMMERCIAL',
    'TX500-20': 'COMMERCIAL',
    'TX760': 'COMMERCIAL',
    'AL976': 'AL976',
    'SWD': 'AL976',
    'KANATA_EXECUTIVE': 'EXECUTIVE_STAINS',
  }
  const colorKey = colorMap[door.doorSeries] || 'KANATA'
  const availableColors = colors?.[colorKey] || colors?.['KANATA'] || []

  // Get panel designs for current series
  const designMap = {
    'KANATA': 'KANATA',
    'CRAFT': 'CRAFT',
    'KANATA_EXECUTIVE': 'EXECUTIVE',
    'TX380': 'COMMERCIAL',
    'TX450': 'COMMERCIAL',
    'TX500': 'COMMERCIAL',
    'TX450-20': 'COMMERCIAL_20',
    'TX500-20': 'COMMERCIAL_20',
    'TX760': 'COMMERCIAL_TX760',
  }
  const designKey = designMap[door.doorSeries] || 'KANATA'
  const availableDesigns = panelDesigns?.[designKey] || []

  // Auto-select panel design if there's only one option and none selected
  useEffect(() => {
    if (!isAluminium && availableDesigns.length === 1 && !door.panelDesign) {
      const design = availableDesigns[0]
      onChange({ panelDesign: design.code || design.id })
    }
  }, [availableDesigns, door.panelDesign, onChange, isAluminium])

  // Aluminum doors: show finishes + glazing options instead of colors/designs
  if (isAluminium) {
    const finishes = seriesData?.finishes || [{ id: 'CLEAR_ANODIZED', name: 'Clear Anodized' }]
    const customFinishNote = seriesData?.customFinishNote
    const glazingType = seriesData?.glazingType || 'glass'
    const isGlass = glazingType === 'glass'
    const glazingOptions = seriesData?.glazingOptions || (isGlass
      ? [{ id: 'CLEAR', name: 'Clear' }, { id: 'ETCHED', name: 'Etched' }, { id: 'SUPER_GREY', name: 'Super Grey' }]
      : [{ id: 'CLEAR', name: 'Clear' }, { id: 'LIGHT_BRONZE', name: 'Light Bronze' }]
    )
    const paneTypes = seriesData?.paneTypes || []
    const glassTypes = seriesData?.glassTypes || []
    const seriesName = seriesData?.name || door.doorSeries

    return (
      <div className="space-y-6">
        <div className="p-3 bg-odc-50 rounded-md">
          <p className="text-sm text-odc-700">
            <strong>{seriesName} Full View Door</strong> — all panels are full aluminum/{isGlass ? 'glass' : 'polycarbonate'} sections.
          </p>
        </div>

        {/* Finish */}
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-2">Finish</label>
          <div className="flex flex-wrap gap-3">
            {finishes.map(f => (
              <button
                key={f.id}
                onClick={() => onChange({ panelColor: f.id })}
                className={`px-4 py-2 text-sm rounded-md border ${
                  (door.panelColor || finishes[0]?.id) === f.id
                    ? 'border-odc-500 bg-odc-100 text-odc-700'
                    : 'border-gray-300 hover:border-gray-400'
                }`}
              >
                {f.name}
              </button>
            ))}
          </div>
          {customFinishNote && (
            <p className="mt-1 text-xs text-gray-500 italic">{customFinishNote}</p>
          )}
        </div>

        {/* Pane (insulated vs single) */}
        {isGlass && paneTypes.length > 0 && (
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">Pane</label>
            <div className="flex space-x-3">
              {paneTypes.map(pt => (
                <button
                  key={pt.id}
                  onClick={() => onChange({ glassPaneType: pt.id })}
                  className={`px-4 py-2 text-sm rounded-md border ${
                    (door.glassPaneType || 'INSULATED') === pt.id
                      ? 'border-odc-500 bg-odc-100 text-odc-700'
                      : 'border-gray-300 hover:border-gray-400'
                  }`}
                >
                  {pt.name}
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Glass type (annealed vs tempered) */}
        {isGlass && glassTypes.length > 0 && (
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">Glass Type</label>
            <div className="flex space-x-3">
              {glassTypes.map(gt => (
                <button
                  key={gt.id}
                  onClick={() => onChange({ glassType: gt.id })}
                  className={`px-4 py-2 text-sm rounded-md border ${
                    (door.glassType || 'ANNEALED') === gt.id
                      ? 'border-odc-500 bg-odc-100 text-odc-700'
                      : 'border-gray-300 hover:border-gray-400'
                  }`}
                >
                  {gt.name}
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Glazing Color */}
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-2">
            {isGlass ? 'Glass Color' : 'Polycarbonate Color'}
          </label>
          <div className="flex space-x-3">
            {glazingOptions.map(gc => (
              <button
                key={gc.id}
                onClick={() => onChange({ glassColor: gc.id })}
                className={`px-4 py-2 text-sm rounded-md border ${
                  (door.glassColor || 'CLEAR') === gc.id
                    ? 'border-odc-500 bg-odc-100 text-odc-700'
                    : 'border-gray-300 hover:border-gray-400'
                }`}
              >
                {gc.name}
              </button>
            ))}
          </div>
        </div>

        {/* Glass Pockets (center stiles) — AL976 and SWD */}
        {hasGlassPockets(door.doorSeries) && (() => {
          const { default: defaultPockets, min: minCount, max: maxCount } = pocketConstraints(door.doorSeries, door.doorWidth)
          const sectionCount = sectionCountForHeight(door.doorHeight)
          const currentCount = getCurrentPocketCount(door.glassPocketsPerSection, defaultPockets)
          const setAll = (count) => {
            const clamped = Math.max(minCount, Math.min(maxCount, count))
            onChange({ glassPocketsPerSection: buildPocketsForCount(clamped, sectionCount, defaultPockets) })
          }
          const isCustom = currentCount !== defaultPockets
          return (
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">
                Glass Pockets (applies to all sections)
              </label>
              <p className="text-xs text-gray-500 mb-3">
                {currentCount} pocket{currentCount === 1 ? '' : 's'} per section
                {' = '}
                {currentCount - 1} center stile{currentCount - 1 === 1 ? '' : 's'}.
                {' '}Default: {defaultPockets}. Range: {minCount}–{maxCount}.
              </p>
              <div className={`flex items-center gap-3 p-2 rounded-md ${isCustom ? 'bg-odc-50 border border-odc-200' : 'bg-gray-50'}`}>
                <span className="text-sm text-gray-700 w-24">Pockets</span>
                <button
                  type="button"
                  onClick={() => setAll(currentCount - 1)}
                  disabled={currentCount <= minCount}
                  className="w-8 h-8 flex items-center justify-center rounded border border-gray-300 text-gray-600 hover:bg-gray-100 disabled:opacity-30 disabled:cursor-not-allowed"
                >
                  -
                </button>
                <span className="text-sm font-semibold w-8 text-center">{currentCount}</span>
                <button
                  type="button"
                  onClick={() => setAll(currentCount + 1)}
                  disabled={currentCount >= maxCount}
                  className="w-8 h-8 flex items-center justify-center rounded border border-gray-300 text-gray-600 hover:bg-gray-100 disabled:opacity-30 disabled:cursor-not-allowed"
                >
                  +
                </button>
                {isCustom && (
                  <button
                    type="button"
                    onClick={() => onChange({ glassPocketsPerSection: null })}
                    className="text-xs text-gray-400 hover:text-gray-600"
                  >
                    reset
                  </button>
                )}
              </div>
            </div>
          )
        })()}
      </div>
    )
  }

  return (
    <div className="space-y-6">
      {/* Colors */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Panel Color
        </label>
        <div className="grid grid-cols-3 md:grid-cols-6 gap-3">
          {availableColors.map((color) => (
            <button
              key={color.id}
              onClick={() => onChange({ panelColor: color.id })}
              className={`p-3 rounded-lg border-2 text-center transition-all ${
                door.panelColor === color.id
                  ? 'border-odc-500 ring-2 ring-blue-200'
                  : 'border-gray-200 hover:border-gray-300'
              }`}
            >
              <div
                className="w-10 h-10 rounded-full mx-auto border border-gray-300"
                style={swatchStyle(color.id, color.hex)}
              />
              <span className="mt-1 block text-xs text-gray-700">{color.name}</span>
              {color.ral && <span className="block text-xs text-gray-400">{color.ral}</span>}
              {color.note && <span className="block text-xs text-orange-500">{color.note}</span>}
            </button>
          ))}
        </div>
      </div>

      {/* Panel Designs */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Panel Design
        </label>
        <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
          {availableDesigns.map((design) => (
            <button
              key={design.id}
              onClick={() => onChange({ panelDesign: design.code || design.id })}
              className={`p-4 rounded-lg border-2 text-left transition-all ${
                door.panelDesign === (design.code || design.id)
                  ? 'border-odc-500 bg-blue-50'
                  : 'border-gray-200 hover:border-gray-300'
              }`}
            >
              <h4 className="font-medium text-gray-900">{design.name}</h4>
              <p className="mt-1 text-xs text-gray-500">{design.type}</p>
              {design.code && <p className="mt-1 text-xs text-gray-400">Code: {design.code}</p>}
            </button>
          ))}
        </div>
      </div>
    </div>
  )
}

