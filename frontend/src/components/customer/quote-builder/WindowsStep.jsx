import { useState } from 'react'
import DoorPreview from '../../DoorPreview'
import WindowInsertPreview from './WindowInsertPreview'

export default function WindowsStep({ door, windowInserts, windowInsertsShort, commercialWindowTypes, glazingOptions, config, onChange }) {
  const [hoveredStamp, setHoveredStamp] = useState(null)
  const hasWindows = door.hasWindows || false
  const isCommercial = door.doorType === 'commercial'

  // Calculate panel count based on height (matching DoorPreview.jsx sectionConfig)
  const getPanelCount = (heightInches, series) => {
    if (series === 'CRAFT') return 3  // Craft series: always 3 panels
    if (heightInches <= 96) return 4   // 7' and 8' doors = 4 panels
    if (heightInches <= 120) return 5  // 9' and 10' doors = 5 panels
    if (heightInches <= 144) return 6  // 11' and 12' doors = 6 panels
    if (heightInches <= 168) return 7  // 13' and 14' doors = 7 panels
    return 8
  }
  const panelCount = getPanelCount(door.doorHeight, door.doorSeries)

  // Calculate stamp columns based on door width and panel design (same logic as DoorPreview)
  const isCraft = door.doorSeries === 'CRAFT'
  const getStampColumns = (widthInches, panelDesign) => {
    const widthFeet = widthInches / 12
    let longCols
    if (widthFeet <= 9) longCols = 2
    else if (widthFeet <= 12) longCols = 3
    else if (widthFeet <= 16) longCols = 4
    else if (widthFeet <= 19) longCols = 5
    else longCols = 6
    // Craft series: all stamps use same count (no doubling for short stamps)
    if (isCraft) return longCols
    if (['SH', 'BC'].includes(panelDesign)) return longCols * 2
    return longCols
  }
  const stampColumns = getStampColumns(door.doorWidth, door.panelDesign)

  // Long windows on SH/BC span 2 stamp columns each — grid shows half as many cells
  const isLongOnStandard = (door.windowSize || 'long') === 'long' && ['SH', 'BC'].includes(door.panelDesign)
  const gridColumns = isLongOnStandard ? Math.floor(stampColumns / 2) : stampColumns

  // Get window positions, defaulting to empty array
  const windowPositions = door.windowPositions || []

  // Check if a position has a window (positions stored as even col indices in long mode)
  const hasWindowAt = (section, col) => {
    return windowPositions.some(pos => pos.section === section && pos.col === col)
  }

  // Toggle window at a stamp position
  const toggleWindow = (section, col) => {
    // Craft series: windows only in top panel (section 1)
    if (door.doorSeries === 'CRAFT' && section !== 1) return

    // Long windows on SH/BC: normalize to even column (anchor of the 2-stamp pair)
    const normalizedCol = isLongOnStandard ? Math.floor(col / 2) * 2 : col

    const existing = windowPositions.find(pos => pos.section === section && pos.col === normalizedCol)
    let newPositions
    if (existing) {
      newPositions = windowPositions.filter(pos => !(pos.section === section && pos.col === normalizedCol))
    } else {
      newPositions = [...windowPositions, { section, col: normalizedCol }]
    }
    onChange({ windowPositions: newPositions })
  }

  // Quick actions for common patterns
  const setTopRowWindows = () => {
    const positions = []
    const step = isLongOnStandard ? 2 : 1
    for (let col = 0; col < stampColumns; col += step) {
      positions.push({ section: 1, col })
    }
    onChange({ windowPositions: positions })
  }

  const setLeftColumnWindows = () => {
    const positions = []
    for (let section = 1; section <= panelCount; section++) {
      positions.push({ section, col: 0 })
    }
    onChange({ windowPositions: positions })
  }

  const setRightColumnWindows = () => {
    const positions = []
    const lastCol = isLongOnStandard ? stampColumns - 2 : stampColumns - 1
    for (let section = 1; section <= panelCount; section++) {
      positions.push({ section, col: lastCol })
    }
    onChange({ windowPositions: positions })
  }

  const clearAllWindows = () => {
    onChange({ windowPositions: [] })
  }

  // Glass color options with visual representation
  const glassColorOptions = [
    { id: 'CLEAR', name: 'Clear', color: '#87CEEB', description: 'Standard clear glass' },
    { id: 'ETCHED', name: 'Etched', color: '#D3D3D3', description: 'Frosted privacy glass' },
    { id: 'SUPER_GREY', name: 'Super Grey', color: '#2D2D2D', description: 'Dark tinted glass' },
  ]

  // Glass pane type options
  const glassPaneOptions = [
    { id: 'INSULATED', name: 'Insulated', description: 'Double-pane for energy efficiency' },
    { id: 'SINGLE', name: 'Single Pane', description: 'Standard single glass' },
  ]

  // Commercial window types — filter full-view options by door series
  // TX380: no full view, TX450/TX450-20: V130G only, TX500/TX500-20: V230G only
  const commercialWindows = commercialWindowTypes ? Object.fromEntries(
    Object.entries(commercialWindowTypes).map(([style, inserts]) => [
      style,
      inserts.filter(insert => !insert.series || insert.series.includes(door.doorSeries))
    ]).filter(([, inserts]) => inserts.length > 0)
  ) : null

  // Commercial-specific helpers — matches COMMERCIAL WINDOW SPACING CALCULATOR spreadsheet
  // Panel width = full door width, Spaces = Qty + 1, Spacing = (PanelWidth - TotalWindowWidth) / Spaces
  const isFullView = door.windowInsert === 'V130G' || door.windowInsert === 'V230G'
  const isV130G = isFullView  // Keep variable name for backwards compat in template

  const calculateRecommendedWindows = () => {
    if (!isCommercial || !door.windowInsert || door.windowInsert === 'NONE' || isV130G) return 0
    const windowSize = config?.commercialWindowSizes?.[door.windowInsert]
    if (!windowSize) return 0
    const windowWidth = windowSize.width
    const panelWidth = door.doorWidth  // Full door width per spreadsheet
    const optimalSpacing = 10
    const recommended = Math.floor((panelWidth - optimalSpacing) / (windowWidth + optimalSpacing))
    return Math.max(1, recommended)
  }

  const calculateSpacing = () => {
    if (!isCommercial || !door.windowInsert || door.windowInsert === 'NONE' || !door.windowQty || isV130G) return null
    const windowSize = config?.commercialWindowSizes?.[door.windowInsert]
    if (!windowSize) return null
    const windowWidth = windowSize.width
    const panelWidth = door.doorWidth  // Full door width per spreadsheet
    const totalWindowWidth = windowWidth * door.windowQty
    const spaces = door.windowQty + 1
    if (totalWindowWidth >= panelWidth) return null
    return ((panelWidth - totalWindowWidth) / spaces).toFixed(1)
  }

  const recommendedQty = calculateRecommendedWindows()
  const spacing = calculateSpacing()

  const handleCommercialWindowChange = (windowType) => {
    if (windowType === 'V130G' || windowType === 'V230G') {
      // Full view section replaces entire section — no quantity needed
      onChange({ windowInsert: windowType, windowQty: 1, windowSection: 1 })
      return
    }
    const windowSize = config?.commercialWindowSizes?.[windowType]
    if (windowSize) {
      const windowWidth = windowSize.width
      const panelWidth = door.doorWidth  // Full door width per spreadsheet
      const optimalSpacing = 10
      const qty = Math.max(1, Math.floor((panelWidth - optimalSpacing) / (windowWidth + optimalSpacing)))
      onChange({ windowInsert: windowType, windowQty: qty })
    } else {
      onChange({ windowInsert: windowType })
    }
  }

  return (
    <div className="space-y-6">
      {/* Window Toggle */}
      <div className="flex items-center space-x-3">
        <input
          type="checkbox"
          id="hasWindows"
          checked={hasWindows}
          onChange={(e) => onChange({
            hasWindows: e.target.checked,
            windowPositions: [],
            glassPaneType: e.target.checked ? 'INSULATED' : null,
            glassColor: e.target.checked ? 'CLEAR' : null,
            windowInsert: 'NONE',
            hasInserts: false,
            ...(isCommercial && e.target.checked ? { windowFrameColor: 'BLACK' } : {}),
          })}
          className="h-4 w-4 text-odc-600 focus:ring-odc-500 border-gray-300 rounded"
        />
        <label htmlFor="hasWindows" className="text-sm font-medium text-gray-700">
          Include windows in this door
        </label>
      </div>

      {hasWindows && !isCommercial && isCraft && (
        <>
          {/* Craft series: windows auto-placed in top section, only glass color is configurable */}
          <div className="p-3 bg-blue-50 rounded-md">
            <p className="text-sm text-odc-700">
              Windows are automatically placed in the top section for Craft series doors.
            </p>
          </div>

          {/* Glass Color */}
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              Glass Color
            </label>
            <div className="grid grid-cols-3 gap-3">
              {glassColorOptions.map((option) => (
                <button
                  key={option.id}
                  onClick={() => onChange({ glassColor: option.id })}
                  className={`p-3 rounded-lg border-2 flex flex-col items-center transition-all ${
                    door.glassColor === option.id
                      ? 'border-odc-500 bg-blue-50'
                      : 'border-gray-200 hover:border-gray-400'
                  }`}
                >
                  <div
                    className="w-16 h-10 rounded border border-gray-300 mb-2"
                    style={{ backgroundColor: option.color }}
                  />
                  <span className="font-medium text-gray-900 text-sm">{option.name}</span>
                  <span className="text-xs text-gray-500 text-center">{option.description}</span>
                </button>
              ))}
            </div>
          </div>
        </>
      )}

      {hasWindows && !isCommercial && !isCraft && (
        <>
          {/* Step 1: Window Placement - Interactive Door Preview */}
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              1. Select Window Positions
            </label>
            <p className="text-xs text-gray-500 mb-3">Click stamps to add/remove windows</p>
            <div className="flex flex-col lg:flex-row gap-6">
              {/* Interactive Door Preview */}
              <div className="flex-shrink-0">
                <DoorPreview
                  width={door.doorWidth}
                  height={door.doorHeight}
                  color={door.panelColor || 'WHITE'}
                  panelDesign={door.panelDesign || 'SHXL'}
                  windowInsert={door.windowInsert}
                  windowPositions={windowPositions}
                  windowSize={door.windowSize || 'long'}
                  hasInserts={door.hasInserts || false}
                  glassColor={door.glassColor || 'CLEAR'}
                  windowFrameColor={door.windowFrameColor || 'MATCH'}
                  doorType={door.doorType || 'residential'}
                  doorSeries={door.doorSeries || ''}
                  glassPocketsPerSection={door.glassPocketsPerSection || null}
                  windowQty={door.windowQty || 0}
                  windowSection={door.windowSection || 1}
                  showDimensions={false}
                  scale={0.7}
                  interactive={!isCommercial}
                  onStampClick={isCommercial ? undefined : toggleWindow}
                  highlightStamp={isCommercial ? null : hoveredStamp}
                  onStampHover={(section, col) => setHoveredStamp(section !== null ? { section, col } : null)}
                />
                <p className="mt-2 text-xs text-center text-gray-500">
                  Click any stamp to toggle window
                </p>
              </div>

              {/* Quick Actions & Info */}
              <div className="flex-1 space-y-4">
                {/* Quick Actions */}
                <div>
                  <p className="text-sm font-medium text-gray-700 mb-2">Quick Patterns:</p>
                  <div className="flex flex-wrap gap-2">
                    <button
                      onClick={setTopRowWindows}
                      className="px-3 py-2 text-xs rounded-md border border-gray-300 hover:border-blue-400 hover:bg-blue-50"
                    >
                      Top Row
                    </button>
                    <button
                      onClick={setLeftColumnWindows}
                      className="px-3 py-2 text-xs rounded-md border border-gray-300 hover:border-blue-400 hover:bg-blue-50"
                    >
                      Left Column
                    </button>
                    <button
                      onClick={setRightColumnWindows}
                      className="px-3 py-2 text-xs rounded-md border border-gray-300 hover:border-blue-400 hover:bg-blue-50"
                    >
                      Right Column
                    </button>
                    <button
                      onClick={clearAllWindows}
                      className="px-3 py-2 text-xs rounded-md border border-red-200 text-red-600 hover:border-red-400 hover:bg-red-50"
                    >
                      Clear All
                    </button>
                  </div>
                </div>

                {/* Grid Info */}
                <div className="p-3 bg-gray-50 rounded-md">
                  <p className="text-sm text-gray-600">
                    <strong>Door Grid:</strong> {panelCount} sections × {gridColumns} window positions
                    {isLongOnStandard && <span className="text-xs text-gray-500 ml-1">(each spans 2 stamps)</span>}
                  </p>
                  <p className="text-sm text-gray-600 mt-1">
                    <strong>Windows Selected:</strong> {windowPositions.length}
                  </p>
                </div>

                {/* Selected Windows List */}
                {windowPositions.length > 0 && (
                  <div className="p-3 bg-blue-50 rounded-md">
                    <p className="text-sm font-medium text-odc-700 mb-2">Window Positions:</p>
                    <div className="flex flex-wrap gap-1">
                      {windowPositions.map((pos, idx) => (
                        <span
                          key={idx}
                          className="inline-flex items-center px-2 py-1 text-xs rounded bg-white border border-blue-200 text-odc-700"
                        >
                          S{pos.section}-C{pos.col + 1}
                          <button
                            onClick={() => toggleWindow(pos.section, pos.col)}
                            className="ml-1 text-blue-400 hover:text-red-500"
                          >
                            x
                          </button>
                        </span>
                      ))}
                    </div>
                  </div>
                )}

                {/* Stamp Grid Selector (alternative to clicking preview) */}
                <div>
                  <p className="text-sm font-medium text-gray-700 mb-2">Or click grid cells:</p>
                  <div className="inline-block border border-gray-300 rounded-lg p-2 bg-white">
                    {[...Array(panelCount)].map((_, section) => (
                      <div key={section} className="flex gap-1 mb-1 last:mb-0">
                        {[...Array(gridColumns)].map((_, gridCol) => {
                          const actualCol = isLongOnStandard ? gridCol * 2 : gridCol
                          const isActive = hasWindowAt(section + 1, actualCol)
                          const isHover = hoveredStamp?.section === section + 1 && hoveredStamp?.col === actualCol
                          return (
                            <button
                              key={gridCol}
                              onClick={() => toggleWindow(section + 1, actualCol)}
                              onMouseEnter={() => setHoveredStamp({ section: section + 1, col: actualCol })}
                              onMouseLeave={() => setHoveredStamp(null)}
                              className={`${isLongOnStandard ? 'w-14' : 'w-8'} h-8 rounded text-xs font-medium transition-all ${
                                isActive
                                  ? 'bg-sky-400 text-white border-2 border-sky-500'
                                  : isHover
                                    ? 'bg-blue-100 border-2 border-blue-300'
                                    : 'bg-gray-100 border border-gray-300 hover:bg-gray-200'
                              }`}
                              title={isLongOnStandard
                                ? `Section ${section + 1}, Stamps ${actualCol + 1}–${actualCol + 2}`
                                : `Section ${section + 1}, Column ${actualCol + 1}`}
                            >
                              {isActive ? '☐' : ''}
                            </button>
                          )
                        })}
                        <span className="text-xs text-gray-400 ml-1 self-center">S{section + 1}</span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* Step 2: Window Size (SHORT vs LONG) */}
          {(() => {
            const isLongOnlyDesign = ['SHXL', 'BCXL'].includes(door.panelDesign)
            if (isLongOnlyDesign) {
              if (door.windowSize === 'short') onChange({ windowSize: 'long', hasInserts: false, windowPositions: [] })
              return null
            }
            return (
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-2">
                  2. Window Size
                </label>
                <div className="grid grid-cols-2 gap-3">
                  <button
                    onClick={() => onChange({ windowSize: 'long', hasInserts: false, windowInsert: 'NONE', windowPositions: [] })}
                    className={`p-3 rounded-lg border-2 text-left transition-all ${
                      (door.windowSize || 'long') === 'long'
                        ? 'border-odc-500 bg-odc-50'
                        : 'border-gray-200 hover:border-gray-400'
                    }`}
                  >
                    <span className="block font-medium text-gray-900 text-sm">Long Window</span>
                    <span className="block text-xs text-gray-500 mt-1">Full stamp width — optional decorative inserts available</span>
                  </button>
                  <button
                    onClick={() => onChange({ windowSize: 'short', hasInserts: false, windowInsert: 'NONE', windowPositions: [] })}
                    className={`p-3 rounded-lg border-2 text-left transition-all ${
                      door.windowSize === 'short'
                        ? 'border-odc-500 bg-odc-50'
                        : 'border-gray-200 hover:border-gray-400'
                    }`}
                  >
                    <span className="block font-medium text-gray-900 text-sm">Short Window</span>
                    <span className="block text-xs text-gray-500 mt-1">Half stamp width — fits one short stamp</span>
                  </button>
                </div>
              </div>
            )
          })()}

          {/* Step 3: Glass Pane Type */}
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              3. Glass Pane Type
            </label>
            <div className="grid grid-cols-2 gap-3">
              {glassPaneOptions.map((option) => (
                <button
                  key={option.id}
                  onClick={() => onChange({ glassPaneType: option.id })}
                  className={`p-4 rounded-lg border-2 text-left transition-all ${
                    door.glassPaneType === option.id
                      ? 'border-odc-500 bg-blue-50'
                      : 'border-gray-200 hover:border-gray-400'
                  }`}
                >
                  <span className="block font-medium text-gray-900">{option.name}</span>
                  <span className="block text-xs text-gray-500 mt-1">{option.description}</span>
                </button>
              ))}
            </div>
          </div>

          {/* Step 4: Glass Color */}
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              4. Glass Color
            </label>
            <div className="grid grid-cols-3 gap-3">
              {glassColorOptions.map((option) => (
                <button
                  key={option.id}
                  onClick={() => onChange({ glassColor: option.id })}
                  className={`p-3 rounded-lg border-2 flex flex-col items-center transition-all ${
                    door.glassColor === option.id
                      ? 'border-odc-500 bg-blue-50'
                      : 'border-gray-200 hover:border-gray-400'
                  }`}
                >
                  {/* Glass color preview */}
                  <div
                    className="w-16 h-10 rounded border border-gray-300 mb-2"
                    style={{ backgroundColor: option.color }}
                  />
                  <span className="font-medium text-gray-900 text-sm">{option.name}</span>
                  <span className="text-xs text-gray-500 text-center">{option.description}</span>
                </button>
              ))}
            </div>
          </div>

          {/* Step 5: Window Frame Color */}
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              5. Window Frame Color
            </label>
            <select
              value={door.windowFrameColor || 'MATCH'}
              onChange={(e) => onChange({ windowFrameColor: e.target.value })}
              className="w-full max-w-xs rounded-md border border-gray-300 px-3 py-2 text-sm focus:border-odc-500 focus:ring-1 focus:ring-odc-500"
            >
              <option value="MATCH">Match Door Color (Standard)</option>
              {config?.colors && Object.values(config.colors).flat()
                .filter((c, i, arr) => arr.findIndex(x => x.id === c.id) === i)
                .filter(c => c.id !== door.panelColor && c.id !== 'CUSTOM')
                .map(c => (
                  <option key={c.id} value={c.id}>{c.name}</option>
                ))
              }
            </select>
          </div>

          {/* Step 6: Optional Window Inserts — short windows use the short insert list */}
          {(() => {
            const isShort = door.windowSize === 'short'
            const activeInserts = isShort ? (windowInsertsShort || {}) : (windowInserts || {})
            const defaultInsert = isShort ? 'STOCKTON_SHORT' : 'STOCKTON_STANDARD'
            const hasAnyInserts = Object.keys(activeInserts).length > 0

            if (!hasAnyInserts) return null

            return (
          <div className="border-t pt-6">
            <div className="flex items-center space-x-3 mb-4">
              <input
                type="checkbox"
                id="hasInserts"
                checked={door.hasInserts || false}
                onChange={(e) => onChange({
                  hasInserts: e.target.checked,
                  windowInsert: e.target.checked ? defaultInsert : 'NONE'
                })}
                className="h-4 w-4 text-odc-600 focus:ring-odc-500 border-gray-300 rounded"
              />
              <label htmlFor="hasInserts" className="text-sm font-medium text-gray-700">
                Add decorative window inserts (optional upgrade)
              </label>
            </div>

            {door.hasInserts && (
              <div className="pl-7">
                <label className="block text-sm font-medium text-gray-700 mb-2">
                  6. Select Insert Style
                </label>
                <div className="space-y-4">
                  {Object.entries(activeInserts).map(([style, inserts]) => (
                    <div key={style}>
                      <h4 className="text-sm font-medium text-gray-600 mb-2">{style}</h4>
                      <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-5 gap-3">
                        {inserts.map((insert) => (
                          <button
                            key={insert.id}
                            onClick={() => onChange({ windowInsert: insert.id })}
                            className={`p-2 rounded-lg border-2 flex flex-col items-center transition-all ${
                              door.windowInsert === insert.id
                                ? 'border-odc-500 bg-blue-50'
                                : 'border-gray-200 hover:border-gray-400'
                            }`}
                          >
                            <WindowInsertPreview insertId={insert.id} size={60} />
                            <span className="mt-2 text-xs text-center text-gray-700 leading-tight">
                              {insert.name}
                            </span>
                          </button>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
            )
          })()}
        </>
      )}

      {/* Commercial window flow */}
      {hasWindows && isCommercial && (
        <>
          {/* Door Preview */}
          <div className="flex-shrink-0">
            <DoorPreview
              width={door.doorWidth}
              height={door.doorHeight}
              color={door.panelColor || 'WHITE'}
              panelDesign={door.panelDesign || 'FLUSH'}
              windowInsert={door.windowInsert}
              windowPositions={[]}
              hasInserts={false}
              glassColor={door.glassColor || 'CLEAR'}
              windowFrameColor={door.windowFrameColor || 'BLACK'}
              doorType={door.doorType || 'commercial'}
              doorSeries={door.doorSeries || ''}
              glassPocketsPerSection={door.glassPocketsPerSection || null}
              windowQty={door.windowQty || 0}
              windowSection={door.windowSection || 1}
              showDimensions={true}
              scale={0.6}
            />
          </div>

          {/* Window Type */}
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              Window Type
            </label>
            <div className="space-y-4">
              {commercialWindows && Object.entries(commercialWindows).map(([style, inserts]) => (
                <div key={style}>
                  <h4 className="text-sm font-medium text-gray-600 mb-2">{style}</h4>
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
                    {inserts.map((insert) => (
                      <button
                        key={insert.id}
                        onClick={() => handleCommercialWindowChange(insert.id)}
                        className={`px-3 py-2 text-sm rounded-md border text-left ${
                          door.windowInsert === insert.id
                            ? 'border-odc-500 bg-blue-50 text-odc-700'
                            : 'border-gray-300 hover:border-gray-400'
                        }`}
                      >
                        <span className="font-medium">{insert.name}</span>
                        {insert.sectionType && (
                          <span className="block text-xs text-gray-400">{insert.sectionType}</span>
                        )}
                      </button>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* V130G/V230G: full view section info */}
          {isFullView && (
            <div className="bg-blue-50 rounded-lg p-4">
              <p className="text-sm text-odc-700">
                <strong>{door.windowInsert} Full View</strong> — replaces an insulated section with a full aluminum/glass panel (AL976 material).
              </p>
              <div className="mt-3">
                <label className="block text-sm font-medium text-gray-700 mb-1">Glass Type</label>
                <div className="flex space-x-3">
                  {['thermal', 'single'].map(gt => (
                    <button
                      key={gt}
                      onClick={() => onChange({ glassPaneType: gt === 'thermal' ? 'INSULATED' : 'SINGLE' })}
                      className={`px-4 py-2 text-sm rounded-md border ${
                        (gt === 'thermal' && door.glassPaneType === 'INSULATED') || (gt === 'single' && door.glassPaneType === 'SINGLE')
                          ? 'border-odc-500 bg-blue-100 text-odc-700'
                          : 'border-gray-300 hover:border-gray-400'
                      }`}
                    >
                      {gt === 'thermal' ? 'Thermal Glass' : 'Single Glass'}
                    </button>
                  ))}
                </div>
              </div>
              <div className="mt-3">
                <label className="block text-sm font-medium text-gray-700 mb-1">
                  Number of V130G sections
                </label>
                <div className="flex items-center space-x-4">
                  <button
                    onClick={() => onChange({ windowQty: Math.max(1, (door.windowQty || 1) - 1) })}
                    className="w-10 h-10 rounded-md border border-gray-300 bg-white hover:bg-gray-50 text-xl font-bold"
                  >-</button>
                  <span className="text-lg font-medium w-10 text-center">{door.windowQty || 1}</span>
                  <button
                    onClick={() => onChange({ windowQty: Math.min(panelCount, (door.windowQty || 1) + 1) })}
                    className="w-10 h-10 rounded-md border border-gray-300 bg-white hover:bg-gray-50 text-xl font-bold"
                  >+</button>
                </div>
              </div>
              {/* (V130G "Glass Pockets per Section" control removed — conflicted with the
                  AL976/SWD pocket control which uses an object format. Pocket count for
                  AL976/SWD is set in the Design step.) */}
            </div>
          )}

          {/* Commercial Window Quantity (non-V130G) */}
          {!isV130G && (
            <div className="bg-blue-50 rounded-lg p-4">
              <label className="block text-sm font-medium text-gray-700 mb-2">
                Window Quantity
              </label>
              <div className="flex items-center space-x-4">
                <button
                  onClick={() => onChange({ windowQty: Math.max(0, (door.windowQty || 0) - 1) })}
                  className="w-10 h-10 rounded-md border border-gray-300 bg-white hover:bg-gray-50 text-xl font-bold"
                >
                  -
                </button>
                <input
                  type="number"
                  value={door.windowQty || 0}
                  onChange={(e) => onChange({ windowQty: Math.max(0, parseInt(e.target.value) || 0) })}
                  className="w-20 text-center border border-gray-300 rounded-md shadow-sm px-3 py-2"
                  min={0}
                />
                <button
                  onClick={() => onChange({ windowQty: (door.windowQty || 0) + 1 })}
                  className="w-10 h-10 rounded-md border border-gray-300 bg-white hover:bg-gray-50 text-xl font-bold"
                >
                  +
                </button>
                <button
                  onClick={() => onChange({ windowQty: recommendedQty })}
                  className="px-3 py-2 text-sm bg-odc-600 text-white rounded-md hover:bg-odc-700"
                >
                  Use Recommended ({recommendedQty})
                </button>
              </div>
              {spacing && (
                <p className="mt-2 text-sm text-odc-700">
                  Spacing between windows: <strong>{spacing}"</strong>
                </p>
              )}
              {door.windowQty > 0 && !spacing && (
                <p className="mt-2 text-sm text-red-600">
                  Too many windows for this door width. Please reduce quantity.
                </p>
              )}
            </div>
          )}

          {/* Window Panel Selection (multi-panel toggle, per-panel type) — parity with the admin configurator */}
          {door.windowInsert && door.windowInsert !== 'NONE' && (() => {
            const windowPanels = door.windowPanels || {}
            const FULL_VIEW = ['V130G', 'V230G', 'PANORAMA']
            const isFullViewType = (t) => FULL_VIEW.includes(t)
            const effectiveType = (panelNum) => windowPanels[panelNum]?.type || door.windowInsert
            const maxQtyForType = (t) => {
              if (isFullViewType(t)) return 1
              const ws = config?.commercialWindowSizes?.[t]
              const ww = ws?.width || 24
              return Math.max(1, Math.floor((door.doorWidth - 10) / (ww + 10)))
            }

            // Type dropdown options — same series filter as the door-level picker.
            const availableTypes = []
            if (config?.commercialWindowTypes) {
              for (const [, types] of Object.entries(config.commercialWindowTypes)) {
                for (const t of types) {
                  if (!t.series || t.series.includes(door.doorSeries)) {
                    availableTypes.push({ id: t.id, name: t.name })
                  }
                }
              }
            }

            const recomputeLegacy = (updated) => {
              const enabledPanels = Object.keys(updated).map(Number).sort((a, b) => a - b)
              const totalQty = enabledPanels.reduce((sum, p) => sum + (updated[p]?.qty || 0), 0)
              return {
                windowPanels: enabledPanels.length > 0 ? updated : undefined,
                windowSection: enabledPanels[0] || 1,
                windowQty: totalQty,
              }
            }

            const togglePanel = (panelNum) => {
              const updated = { ...windowPanels }
              if (updated[panelNum]) {
                delete updated[panelNum]
              } else {
                const t = door.windowInsert
                updated[panelNum] = { type: t, qty: maxQtyForType(t) }
              }
              onChange(recomputeLegacy(updated))
            }

            const updatePanelQty = (panelNum, qty) => {
              const existing = windowPanels[panelNum] || {}
              const updated = { ...windowPanels, [panelNum]: { ...existing, qty } }
              onChange(recomputeLegacy(updated))
            }

            const changePanelType = (panelNum, newType) => {
              const updated = { ...windowPanels, [panelNum]: { type: newType, qty: maxQtyForType(newType) } }
              onChange(recomputeLegacy(updated))
            }

            return (
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-2">
                  Window Panels (1 = Top)
                </label>
                <div className="flex flex-wrap gap-3">
                  {[...Array(panelCount)].map((_, i) => {
                    const panelNum = i + 1
                    const isEnabled = !!windowPanels[panelNum]
                    const panelType = effectiveType(panelNum)
                    const isFullView = isFullViewType(panelType)
                    const panelQty = windowPanels[panelNum]?.qty || 0
                    const maxQty = maxQtyForType(panelType)
                    return (
                      <div key={panelNum} className="flex flex-col items-center gap-1">
                        <button
                          onClick={() => togglePanel(panelNum)}
                          className={`w-14 h-14 rounded-md border-2 text-sm font-medium transition-colors ${
                            isEnabled
                              ? 'border-odc-500 bg-odc-50 text-odc-700'
                              : 'border-gray-300 hover:border-gray-400 text-gray-500'
                          }`}
                        >
                          {panelNum}
                        </button>
                        {isEnabled && availableTypes.length > 1 && (
                          <select
                            value={panelType}
                            onChange={(e) => changePanelType(panelNum, e.target.value)}
                            className="text-xs px-1 py-0.5 border border-gray-300 rounded bg-white max-w-[7rem]"
                            title="Window type for this panel"
                          >
                            {availableTypes.map((t) => (
                              <option key={t.id} value={t.id}>{t.name}</option>
                            ))}
                          </select>
                        )}
                        {isEnabled && !isFullView && (
                          <div className="flex items-center gap-1">
                            <button
                              onClick={() => updatePanelQty(panelNum, Math.max(1, panelQty - 1))}
                              className="w-6 h-6 rounded border border-gray-300 bg-white text-xs font-bold hover:bg-gray-50"
                            >-</button>
                            <span className="text-xs font-medium w-5 text-center">{panelQty}</span>
                            <button
                              onClick={() => updatePanelQty(panelNum, Math.min(maxQty, panelQty + 1))}
                              disabled={panelQty >= maxQty}
                              className={`w-6 h-6 rounded border text-xs font-bold ${
                                panelQty >= maxQty
                                  ? 'border-gray-200 bg-gray-100 text-gray-400 cursor-not-allowed'
                                  : 'border-gray-300 bg-white hover:bg-gray-50'
                              }`}
                            >+</button>
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>
                <p className="mt-1 text-xs text-gray-500">
                  Click panels to toggle windows on/off. Use the per-panel dropdown to mix window types (e.g. 1 row Panorama + 1 row thermopane).
                </p>
              </div>
            )
          })()}

          {/* Commercial Frame Color */}
          {config?.commercialWindowFrameColors && (
            <div>
              <label className="block text-sm font-medium text-gray-700 mb-2">
                Frame Color
              </label>
              <p className="text-xs text-gray-500 mb-2">Standard is black. Inside frame is always white.</p>
              <div className="grid grid-cols-2 gap-3">
                {config.commercialWindowFrameColors.map((color) => (
                  <button
                    key={color.id}
                    onClick={() => onChange({ windowFrameColor: color.id })}
                    className={`p-3 rounded-lg border-2 flex items-center space-x-3 ${
                      (door.windowFrameColor || 'BLACK') === color.id
                        ? 'border-odc-500 bg-blue-50'
                        : 'border-gray-200 hover:border-gray-300'
                    }`}
                  >
                    <div
                      className="w-8 h-8 rounded-full border border-gray-300"
                      style={{ backgroundColor: color.hex }}
                    />
                    <div className="text-left">
                      <span className="text-sm font-medium text-gray-900">{color.name}{color.default && ' (Standard)'}</span>
                      <span className="block text-xs text-gray-500">{color.description}</span>
                    </div>
                  </button>
                ))}
              </div>
            </div>
          )}

          {/* Glazing Type */}
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              Glass Type
            </label>
            <div className="grid grid-cols-2 md:grid-cols-3 gap-2">
              {(glazingOptions?.[door.doorType] || glazingOptions?.standard || []).map((option) => (
                <button
                  key={option.id}
                  onClick={() => onChange({ glazingType: option.id })}
                  className={`px-3 py-2 text-sm rounded-md border ${
                    door.glazingType === option.id
                      ? 'border-odc-500 bg-blue-50 text-odc-700'
                      : 'border-gray-300 hover:border-gray-400'
                  }`}
                >
                  {option.name}
                </button>
              ))}
            </div>
          </div>
        </>
      )}
    </div>
  )
}
