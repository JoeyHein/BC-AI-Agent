import { useEffect, useState } from 'react'
import { getDimensionValidation, formatLimitFt } from '../../../utils/doorDimensions'

export default function DimensionsStep({ door, onChange, series }) {
  const specs = series?.specs || {}
  const [unitMode, setUnitMode] = useState('imperial')
  const [mmWidth, setMmWidth] = useState(() => Math.round(door.doorWidth * 25.4))
  const [mmHeight, setMmHeight] = useState(() => Math.round(door.doorHeight * 25.4))
  const { errors: dimErrors, widthInvalid, heightInvalid } = getDimensionValidation(
    series, door.doorWidth, door.doorHeight
  )

  useEffect(() => {
    if (unitMode === 'imperial') {
      setMmWidth(Math.round(door.doorWidth * 25.4))
      setMmHeight(Math.round(door.doorHeight * 25.4))
    }
  }, [door.doorWidth, door.doorHeight, unitMode])

  const handleMmWidthChange = (mm) => {
    setMmWidth(mm)
    const inches = Math.round(mm / 25.4)
    if (inches > 0) onChange({ doorWidth: inches })
  }

  const handleMmHeightChange = (mm) => {
    setMmHeight(mm)
    const inches = Math.round(mm / 25.4)
    if (inches > 0) onChange({ doorHeight: inches })
  }

  const invalidInputClass = 'border-red-400 focus:ring-red-500 focus:border-red-500'
  const validInputClass = 'border-gray-300 focus:ring-odc-500 focus:border-odc-500'

  // Common door sizes — hide combinations this series does not stock (Craft).
  const commonSizes = [
    { width: 96, height: 84, label: unitMode === 'mm' ? "2438 x 2134" : "8' x 7'" },
    { width: 108, height: 84, label: unitMode === 'mm' ? "2743 x 2134" : "9' x 7'" },
    { width: 144, height: 84, label: unitMode === 'mm' ? "3658 x 2134" : "12' x 7'" },
    { width: 192, height: 84, label: unitMode === 'mm' ? "4877 x 2134" : "16' x 7'" },
    { width: 96, height: 96, label: unitMode === 'mm' ? "2438 x 2438" : "8' x 8'" },
    { width: 108, height: 96, label: unitMode === 'mm' ? "2743 x 2438" : "9' x 8'" },
    { width: 144, height: 96, label: unitMode === 'mm' ? "3658 x 2438" : "12' x 8'" },
    { width: 192, height: 96, label: unitMode === 'mm' ? "4877 x 2438" : "16' x 8'" },
  ].filter((size) => {
    if (specs.availableWidths?.length && !specs.availableWidths.includes(size.width)) return false
    if (specs.availableHeights?.length && !specs.availableHeights.includes(size.height)) return false
    return true
  })

  return (
    <div className="space-y-6">
      {/* Unit Toggle */}
      <div className="flex items-center justify-between">
        <label className="block text-sm font-medium text-gray-700">Unit of Measure</label>
        <div className="inline-flex rounded-md shadow-sm">
          <button
            type="button"
            onClick={() => setUnitMode('imperial')}
            className={`px-3 py-1.5 text-sm font-medium rounded-l-md border ${
              unitMode === 'imperial'
                ? 'bg-odc-600 text-white border-odc-600'
                : 'bg-white text-gray-700 border-gray-300 hover:bg-gray-50'
            }`}
          >
            Feet / Inches
          </button>
          <button
            type="button"
            onClick={() => setUnitMode('mm')}
            className={`px-3 py-1.5 text-sm font-medium rounded-r-md border-t border-r border-b ${
              unitMode === 'mm'
                ? 'bg-odc-600 text-white border-odc-600'
                : 'bg-white text-gray-700 border-gray-300 hover:bg-gray-50'
            }`}
          >
            Millimetres
          </button>
        </div>
      </div>

      {/* Quick Select */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Common Sizes {unitMode === 'mm' && <span className="text-gray-400 font-normal">(mm)</span>}
        </label>
        <div className="grid grid-cols-4 gap-2">
          {commonSizes.map((size) => (
            <button
              key={`${size.width}x${size.height}`}
              onClick={() => onChange({ doorWidth: size.width, doorHeight: size.height })}
              className={`px-3 py-2 text-sm rounded-md border ${
                door.doorWidth === size.width && door.doorHeight === size.height
                  ? 'border-odc-500 bg-blue-50 text-odc-700'
                  : 'border-gray-300 hover:border-gray-400'
              }`}
            >
              {size.label}
            </button>
          ))}
        </div>
      </div>

      {/* Custom Dimensions */}
      {unitMode === 'imperial' ? (
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">Width</label>
          <div className="flex gap-2">
            <div className="flex-1">
              <input
                type="number"
                value={Math.floor(door.doorWidth / 12)}
                onChange={(e) => {
                  const feet = parseInt(e.target.value) || 0
                  const inches = door.doorWidth % 12
                  onChange({ doorWidth: feet * 12 + inches })
                }}
                min={Math.floor((specs.minWidth || 60) / 12)}
                max={Math.ceil((specs.maxWidth || 288) / 12)}
                className={`w-full border rounded-md shadow-sm px-3 py-2 ${widthInvalid ? invalidInputClass : validInputClass}`}
              />
              <p className="mt-1 text-xs text-gray-500">feet</p>
            </div>
            <div className="w-20">
              <input
                type="number"
                value={door.doorWidth % 12}
                onChange={(e) => {
                  const feet = Math.floor(door.doorWidth / 12)
                  const inches = Math.max(0, Math.min(11, parseInt(e.target.value) || 0))
                  onChange({ doorWidth: feet * 12 + inches })
                }}
                min={0}
                max={11}
                className={`w-full border rounded-md shadow-sm px-3 py-2 ${widthInvalid ? invalidInputClass : validInputClass}`}
              />
              <p className="mt-1 text-xs text-gray-500">inches</p>
            </div>
          </div>
          <p className="mt-1 text-xs text-gray-400">{door.doorWidth}" total ({Math.round(door.doorWidth * 25.4)} mm)</p>
        </div>
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">Height</label>
          <div className="flex gap-2">
            <div className="flex-1">
              <input
                type="number"
                value={Math.floor(door.doorHeight / 12)}
                onChange={(e) => {
                  const feet = parseInt(e.target.value) || 0
                  const inches = door.doorHeight % 12
                  onChange({ doorHeight: feet * 12 + inches })
                }}
                min={Math.floor((specs.minHeight || 72) / 12)}
                max={Math.ceil((specs.maxHeight || 384) / 12)}
                className={`w-full border rounded-md shadow-sm px-3 py-2 ${heightInvalid ? invalidInputClass : validInputClass}`}
              />
              <p className="mt-1 text-xs text-gray-500">feet</p>
            </div>
            <div className="w-20">
              <input
                type="number"
                value={door.doorHeight % 12}
                onChange={(e) => {
                  const feet = Math.floor(door.doorHeight / 12)
                  const inches = Math.max(0, Math.min(11, parseInt(e.target.value) || 0))
                  onChange({ doorHeight: feet * 12 + inches })
                }}
                min={0}
                max={11}
                className={`w-full border rounded-md shadow-sm px-3 py-2 ${heightInvalid ? invalidInputClass : validInputClass}`}
              />
              <p className="mt-1 text-xs text-gray-500">inches</p>
            </div>
          </div>
          <p className="mt-1 text-xs text-gray-400">{door.doorHeight}" total ({Math.round(door.doorHeight * 25.4)} mm)</p>
        </div>
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">
            Quantity
          </label>
          <input
            type="number"
            value={door.doorCount}
            onChange={(e) => {
              const raw = e.target.value
              onChange({ doorCount: raw === '' ? '' : (parseInt(raw, 10) || 1) })
            }}
            onBlur={(e) => {
              const n = parseInt(e.target.value, 10)
              onChange({ doorCount: !n || n < 1 ? 1 : Math.min(100, n) })
            }}
            min={1}
            max={100}
            className="w-full border border-gray-300 rounded-md shadow-sm px-3 py-2 focus:ring-odc-500 focus:border-odc-500"
          />
        </div>
      </div>
      ) : (
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">Width (mm)</label>
          <input
            type="number"
            value={mmWidth}
            onChange={(e) => handleMmWidthChange(parseInt(e.target.value) || 0)}
            min={Math.round((specs.minWidth || 60) * 25.4)}
            max={Math.round((specs.maxWidth || 288) * 25.4)}
            step={1}
            className={`w-full border rounded-md shadow-sm px-3 py-2 ${widthInvalid ? invalidInputClass : validInputClass}`}
          />
          <p className="mt-1 text-xs text-gray-400">= {Math.floor(door.doorWidth / 12)}' {door.doorWidth % 12}" ({door.doorWidth}" total)</p>
        </div>
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">Height (mm)</label>
          <input
            type="number"
            value={mmHeight}
            onChange={(e) => handleMmHeightChange(parseInt(e.target.value) || 0)}
            min={Math.round((specs.minHeight || 72) * 25.4)}
            max={Math.round((specs.maxHeight || 384) * 25.4)}
            step={1}
            className={`w-full border rounded-md shadow-sm px-3 py-2 ${heightInvalid ? invalidInputClass : validInputClass}`}
          />
          <p className="mt-1 text-xs text-gray-400">= {Math.floor(door.doorHeight / 12)}' {door.doorHeight % 12}" ({door.doorHeight}" total)</p>
        </div>
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">
            Quantity
          </label>
          <input
            type="number"
            value={door.doorCount}
            onChange={(e) => {
              const raw = e.target.value
              onChange({ doorCount: raw === '' ? '' : (parseInt(raw, 10) || 1) })
            }}
            onBlur={(e) => {
              const n = parseInt(e.target.value, 10)
              onChange({ doorCount: !n || n < 1 ? 1 : Math.min(100, n) })
            }}
            min={1}
            max={100}
            className="w-full border border-gray-300 rounded-md shadow-sm px-3 py-2 focus:ring-odc-500 focus:border-odc-500"
          />
        </div>
      </div>
      )}

      {/* Constraints Info */}
      {(specs.availableWidths || specs.availableHeights) && (
        <div className="bg-blue-50 border border-blue-200 rounded-lg p-3">
          <p className="text-sm text-odc-700">
            <strong>{series?.name}:</strong>
            {specs.availableWidths && ` Available widths ${specs.availableWidths.map((w) => `${Math.floor(w / 12)}'`).join(', ')}`}
            {specs.availableWidths && specs.availableHeights && ';'}
            {specs.availableHeights && ` available heights ${specs.availableHeights.map((h) => `${Math.floor(h / 12)}'`).join(', ')}`}
            {specs.sectionHeights && `. Section heights: ${specs.sectionHeights.join('", ')}"`}
          </p>
        </div>
      )}
      {specs.maxWidth && !specs.availableWidths && (
        <div className="bg-blue-50 border border-blue-200 rounded-lg p-3">
          <p className="text-sm text-odc-700">
            <strong>{series?.name}:</strong> Max width {specs.maxWidth}" ({formatLimitFt(specs.maxWidth)}){unitMode === 'mm' && ` / ${Math.round(specs.maxWidth * 25.4)} mm`}
            {specs.sectionHeights && `, Section heights: ${specs.sectionHeights.join('", ')}`}
          </p>
        </div>
      )}
      {dimErrors.length > 0 && (
        <div className="bg-red-50 border border-red-300 rounded-lg p-3">
          {dimErrors.map((msg) => (
            <p key={msg} className="text-sm text-red-700 font-medium">{msg}</p>
          ))}
        </div>
      )}
      {specs.snapWarningWidth && door.doorWidth > specs.snapWarningWidth && door.doorWidth <= specs.maxWidth && (
        <div className="bg-amber-50 border border-amber-300 rounded-lg p-3">
          <p className="text-sm text-amber-800 font-medium">
            No {series?.name || 'AL976'} panel is stocked between {Math.floor(specs.snapWarningWidth / 12)}'0" and 30'2" wide —
            this door will be built on the 30'2" panel, oversized for the requested opening. Confirm this is intended
            before quoting.
          </p>
        </div>
      )}
    </div>
  )
}
