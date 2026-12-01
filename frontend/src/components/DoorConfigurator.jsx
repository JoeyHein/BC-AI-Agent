import { useState, useEffect, useRef } from 'react'
import { useAuth } from '../contexts/AuthContext'
import { useQuery, useMutation } from '@tanstack/react-query'
import { doorConfigApi, settingsApi, adminQuotesApi, customersApi } from '../api/client'
import apiClient from '../api/client'
import DoorDrawings from './DoorDrawings'
import DoorPreview from './DoorPreview'
import { swatchStyle } from 'door-renderer'
import QuoteReviewPanel from './QuoteReviewPanel'
import { FreightEstimatePanel } from './FreightEstimate'
import {
  hasGlassPockets,
  pocketConstraints,
  sectionCountForHeight,
  getCurrentPocketCount,
  buildPocketsForCount,
} from '../utils/glassPockets'
import {
  lookupSeries,
  getDimensionValidation,
  collectDoorsDimensionErrors,
  formatLimitFt,
} from '../utils/doorDimensions'
import { isAluminumDoor } from '../utils/trackDefaults'

const STEPS = [
  { id: 'type', title: 'Door Type', description: 'Select door category' },
  { id: 'series', title: 'Series', description: 'Choose door series' },
  { id: 'dimensions', title: 'Dimensions', description: 'Set size and quantity' },
  { id: 'design', title: 'Design', description: 'Color and panel style' },
  { id: 'windows', title: 'Windows', description: 'Window configuration' },
  { id: 'hardware', title: 'Hardware', description: 'Track and hardware' },
  { id: 'drawings', title: 'Drawings', description: 'View door drawings' },
  { id: 'review', title: 'Review', description: 'Review and submit' },
]

function DoorConfigurator() {
  const [currentStep, setCurrentStep] = useState(0)
  const [doors, setDoors] = useState([createEmptyDoor()])
  const [currentDoorIndex, setCurrentDoorIndex] = useState(0)
  const [quoteResult, setQuoteResult] = useState(null)
  const [generateError, setGenerateError] = useState(null)
  const [selectedCustomer, setSelectedCustomer] = useState(null) // { bc_customer_id, company_name }
  const [poNumber, setPoNumber] = useState('')
  const [deliveryType, setDeliveryType] = useState('delivery')
  const deliveryTouchedRef = useRef(false)
  const [installTown, setInstallTown] = useState('')
  const [loadQuoteNumber, setLoadQuoteNumber] = useState('')
  const [loadQuoteLoading, setLoadQuoteLoading] = useState(false)
  const [loadQuoteError, setLoadQuoteError] = useState(null)
  const [loadedQuoteWarnings, setLoadedQuoteWarnings] = useState([]) // [{ doorLabel, warnings }]
  const [loadedAdjustments, setLoadedAdjustments] = useState(null)

  // Clear the held BC quote id when the customer changes so a fresh quote
  // is created for the new customer instead of editing the previous one's.
  // Skipped once right after handleLoadQuote sets both the customer AND the
  // quote id together — otherwise this effect fires after that render and
  // wipes the just-loaded bcQuoteId, so "Generate Quote" has nothing to
  // reuse and silently creates a brand-new quote instead of editing the
  // one that was loaded.
  const skipCustomerResetRef = useRef(false)
  useEffect(() => {
    if (skipCustomerResetRef.current) {
      skipCustomerResetRef.current = false
      return
    }
    setQuoteResult(null)
    setGenerateError(null)
    deliveryTouchedRef.current = false
  }, [selectedCustomer?.bc_customer_id])

  // When quoting is on, start from the customer's usual mount and
  // pickup/delivery. Off and shadow leave the form on the old defaults.
  useEffect(() => {
    const id = selectedCustomer?.bc_customer_id
    if (!id) return undefined
    let cancelled = false
    customersApi.getOrderingProfile(id).then((response) => {
      if (cancelled || response.data?.quoting_mode !== 'on') return
      const fields = response.data.fields || {}
      const delivery = fields.delivery_type?.value
      if (delivery && !deliveryTouchedRef.current) setDeliveryType(delivery)
      const mount = fields.track_mount?.value
      if (!mount) return
      setDoors((prev) => prev.map((door) => {
        if (door._touched?.trackMount) return door
        if ((door.trackMount || 'bracket') !== 'bracket') return door
        return { ...door, trackMount: mount }
      }))
    }).catch(() => {})
    return () => { cancelled = true }
  }, [selectedCustomer?.bc_customer_id])

  // Manual reset: drop the held BC quote id, clear all configured doors,
  // and jump back to step 0 so the next "Generate Quote" produces a brand
  // new BC quote.
  const handleStartNewQuote = () => {
    if (quoteResult && !window.confirm('Start a new quote? This clears the current configuration but does not delete the BC quote that was already generated.')) {
      return
    }
    setQuoteResult(null)
    setGenerateError(null)
    setLoadedAdjustments(null)
    setDoors([createEmptyDoor()])
    setCurrentDoorIndex(0)
    setPoNumber('')
    setCurrentStep(0)
  }

  // Pull an existing BC quote into the configurator. Regenerating afterward
  // clears and rewrites ALL lines on this quote (same as successive
  // "Generate Quote" presses), so anything flagged in the per-door warnings
  // (windows/glazing, optional extras) must be re-confirmed in the UI
  // before hitting Generate — it will NOT be preserved automatically.
  const handleLoadQuote = async () => {
    const trimmed = loadQuoteNumber.trim()
    if (!trimmed) return
    if (quoteResult && !window.confirm('Loading a quote replaces the current unsaved configuration. Continue?')) {
      return
    }
    setLoadQuoteLoading(true)
    setLoadQuoteError(null)
    setLoadedQuoteWarnings([])
    try {
      const response = await doorConfigApi.loadQuote(trimmed)
      const data = response.data.data

      const loadedDoors = data.doors.map((d) => {
        const { _parseWarnings, _rawLineCount, _touched, explicitFields, ...doorFields } = d
        return {
          ...createEmptyDoor(),
          ...doorFields,
          hardware: { ...createEmptyDoor().hardware, ...(doorFields.hardware || {}) },
        }
      })
      setDoors(loadedDoors)
      setCurrentDoorIndex(0)
      setCurrentStep(0)
      setPoNumber(data.poNumber || '')
      skipCustomerResetRef.current = true
      if (data.customerNumber) {
        setSelectedCustomer({ bc_customer_id: data.customerNumber, company_name: data.customerName })
      } else {
        setSelectedCustomer(null)
      }
      // Hold the BC quote id/number so the next "Generate Quote" press
      // reuses this quote instead of creating a new one.
      setQuoteResult({ data: { bc_quote_id: data.bcQuoteId, bc_quote_number: data.bcQuoteNumber } })
      setLoadedAdjustments({
        linePrices: data.linePrices || [],
        freightAmount: data.freightAmount,
        quoteNumber: data.bcQuoteNumber,
      })
      setGenerateError(null)

      const warnings = [
        ...((data.warnings || []).length ? [{ doorLabel: 'General', warnings: data.warnings }] : []),
        ...data.doors
          .map((d, i) => ({ doorLabel: `Door ${i + 1} (${d.doorSeries || '?'})`, warnings: d._parseWarnings || [] }))
          .filter((w) => w.warnings.length > 0),
      ]
      setLoadedQuoteWarnings(warnings)
    } catch (err) {
      setLoadQuoteError(err.response?.data?.detail || err.message || 'Failed to load quote')
    } finally {
      setLoadQuoteLoading(false)
    }
  }

  // Fetch full configuration on mount
  const { data: config, isLoading: configLoading } = useQuery({
    queryKey: ['doorConfig'],
    queryFn: async () => {
      const response = await doorConfigApi.getFullConfig()
      return response.data.data
    },
  })

  const generateQuoteMutation = useMutation({
    mutationFn: (request) => doorConfigApi.generateQuote(request),
    onSuccess: (response) => {
      setQuoteResult(response.data)
      setGenerateError(null)
      alert('Quote generated successfully!')
    },
    onError: (error) => {
      const detail = error.response?.data?.detail || error.message
      setGenerateError(detail)
      alert(`Error generating quote: ${detail}`)
    }
  })

  const validateMutation = useMutation({
    mutationFn: (doorConfig) => doorConfigApi.validateConfig(doorConfig),
  })

  function createEmptyDoor() {
    return {
      // Stable identity for identity-based edit-diff (see customer_portal._diff_doors).
      door_uid: typeof crypto !== 'undefined' && crypto.randomUUID
        ? crypto.randomUUID()
        : `door-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`,
      doorType: '',
      doorSeries: '',
      doorWidth: 96,
      doorHeight: 84,
      doorCount: 1,
      panelColor: '',
      panelDesign: '',
      // Window configuration
      hasWindows: false,
      windowPositions: [],  // Array of {section, col} for multi-stamp windows
      windowSize: 'long',   // 'short' (GK15-10xxx) or 'long' (GK15-11xxx)
      glassPaneType: null,  // 'INSULATED' or 'SINGLE'
      glassType: 'ANNEALED',  // 'ANNEALED' or 'TEMPERED' (safety)
      glassColor: null,  // 'CLEAR', 'ETCHED', 'SUPER_GREY'
      hasInserts: false,  // Whether decorative inserts are added (LONG windows only)
      windowInsert: 'NONE',  // Insert style if hasInserts is true
      windowFrameColor: 'MATCH',  // 'MATCH' = match door color, or a color ID
      windowSection: 1,  // Legacy fallback
      windowPanels: undefined,  // Per-panel window config: { "1": { qty: 3 }, "2": { qty: 2 } }
      glazingType: 'NONE',  // Legacy
      glassPocketsPerSection: null,  // Per-section pocket overrides for AL976/SWD: { 0: 4, 1: 3, ... }
      // Hardware
      trackRadius: '15',
      trackThickness: '2',
      liftType: 'standard',
      lhrMount: 'front',
      hardware: {
        tracks: true,
        springs: true,
        struts: true,
        hardwareKits: true,
        weatherStripping: true,
        bottomRetainer: true,
        shafts: true,
      },
      operator: 'NONE',
      operatorAccessories: [],  // Array of accessory part numbers
      chainHoist: 'none',  // 'none' | 'shaft' (SP12-00084-00) | 'wall' (FH12-00190-00)
      // Spring and shaft options
      targetCycles: 10000,
      doorWeight: '', // measured lb; required when the brand has no weight chart
      shaftType: 'auto', // 'auto', 'single', 'split'
      trackMount: 'bracket', // 'bracket' or 'angle'
      mountSurface: 'wood', // 'wood', 'steel', or 'concrete' — install method; steel/concrete add a builder install premium + comment (door price unaffected)
      endCapType: 'auto', // 'auto', 'SEC', or 'DEC'
      // Upgrades
      includeTopSeal: false, // optional upgrade for commercial doors below auto-threshold
      astragalSize: '3', // 3" bottom rubber is the standard. 4 and 6.5 only when requested.
      includePusherSprings: false, // optional upgrade: adds TR13-00031-00 + TR13-00032-00
      bumperSpring: false, // leaf bumper spring pair (TR13-00029/00030)
      // High lift inches (only used for high_lift)
      highLiftInches: null,  // extra inches above door opening
    }
  }

  const currentDoor = doors[currentDoorIndex]

  function updateCurrentDoor(updates) {
    setDoors(prev => {
      const newDoors = [...prev]
      const touched = { ...(newDoors[currentDoorIndex]._touched || {}) }
      Object.keys(updates).forEach((key) => { touched[key] = true })
      newDoors[currentDoorIndex] = { ...newDoors[currentDoorIndex], ...updates, _touched: touched }
      return newDoors
    })
  }

  function addDoor() {
    setDoors(prev => [...prev, createEmptyDoor()])
    setCurrentDoorIndex(doors.length)
    setCurrentStep(0)
  }

  function removeDoor(index) {
    if (doors.length === 1) return
    setDoors(prev => prev.filter((_, i) => i !== index))
    if (currentDoorIndex >= doors.length - 1) {
      setCurrentDoorIndex(Math.max(0, doors.length - 2))
    }
  }

  // A3: Scroll to top on step navigation
  useEffect(() => {
    window.scrollTo(0, 0)
  }, [currentStep])

  function nextStep() {
    if (currentStep < STEPS.length - 1) {
      setCurrentStep(currentStep + 1)
    }
  }

  function prevStep() {
    if (currentStep > 0) {
      setCurrentStep(currentStep - 1)
    }
  }

  function canProceed() {
    const door = currentDoor
    switch (STEPS[currentStep].id) {
      case 'type':
        return !!door.doorType
      case 'series':
        return !!door.doorSeries
      case 'dimensions': {
        const series = lookupSeries(config, door)
        const { errors: dimErrors } = getDimensionValidation(series, door.doorWidth, door.doorHeight)
        return door.doorWidth > 0 && door.doorHeight > 0 && door.doorCount > 0 && dimErrors.length === 0
      }
      case 'design':
        return !!door.panelColor && !!door.panelDesign
      case 'windows':
        return true // Windows are optional
      case 'hardware':
        return true // Hardware has defaults
      case 'review':
        return true
      default:
        return true
    }
  }

  async function handleGenerateQuote(force = false, extras = null) {
    const dimErrors = collectDoorsDimensionErrors(doors, config)
    if (dimErrors.length) {
      setGenerateError(dimErrors.join(' '))
      return
    }

    const request = {
      forceGenerate: force === true,
      doors: doors.map(door => ({
        doorType: door.doorType,
        doorSeries: door.doorSeries,
        doorWidth: door.doorWidth,
        doorHeight: door.doorHeight,
        doorCount: door.doorCount,
        panelColor: door.panelColor,
        panelDesign: door.panelDesign,
        // Window configuration
        hasWindows: door.hasWindows || false,
        windowPositions: door.windowPositions || [],
        windowSize: door.windowSize || 'long',
        windowCount: (door.windowPositions || []).length,
        glassPaneType: door.glassPaneType,
        glassType: door.glassType || 'ANNEALED',
        glassColor: door.glassColor,
        hasInserts: door.hasInserts || false,
        windowInsert: door.doorType === 'commercial'
          ? (door.windowInsert || null)
          : (() => {
              if (!door.hasWindows || !(door.windowPositions || []).length) return null
              if (door.hasInserts && door.windowInsert !== 'NONE') return door.windowInsert
              return (door.windowSize || 'long') === 'short' ? 'PLAIN_SHORT' : 'PLAIN_LONG'
            })(),
        windowSection: door.windowSection,
        windowQty: door.windowQty || 0,
        windowPanels: door.windowPanels || undefined,
        windowFrameColor: door.windowFrameColor || (door.doorType === 'commercial' ? 'BLACK' : 'MATCH'),
        glazingType: door.glazingType !== 'NONE' ? door.glazingType : null,
        // Hardware
        trackRadius: door.trackRadius,
        trackThickness: door.trackThickness,
        liftType: door.liftType,
        highLiftInches: door.liftType === 'high_lift' ? door.highLiftInches : null,
        lhrMount: door.liftType === 'low_headroom' ? (door.lhrMount || 'front') : undefined,
        hardware: door.hardware,
        operator: door.operator !== 'NONE' ? door.operator : null,
        operatorAccessories: (door.operatorAccessories || []).length > 0 ? door.operatorAccessories : undefined,
        chainHoist: door.chainHoist && door.chainHoist !== 'none' ? door.chainHoist : undefined,
        // Spring and shaft options
        targetCycles: door.targetCycles || 10000,
        doorWeight: door.doorWeight === '' || door.doorWeight == null ? null : Number(door.doorWeight),
        shaftType: door.shaftType || 'auto',
        trackMount: door.trackMount || 'bracket',
        explicitFields: Object.keys(door._touched || {}),
        mountSurface: door.mountSurface || 'wood',
        endCapType: door.endCapType || 'auto',
        includeTopSeal: door.includeTopSeal || false,
        astragalSize: door.astragalSize || '3',
        includePusherSprings: door.includePusherSprings || false,
        bumperSpring: door.bumperSpring || false,
      })),
      tagName: `Configurator Quote - ${doors.length} door(s)`,
      customerId: selectedCustomer?.bc_customer_id || null,
      poNumber: poNumber || undefined,
      deliveryType,
      deliveryExplicit: deliveryTouchedRef.current,
      installTown: selectedCustomer?.is_home_builder ? (installTown || undefined) : undefined,
      // Reuse the existing BC quote on subsequent generations (e.g. after
      // adding another door) so the BC quote number stays the same.
      bcQuoteId: quoteResult?.data?.bc_quote_id || undefined,
      linePriceOverrides: extras?.linePriceOverrides?.length ? extras.linePriceOverrides : undefined,
      freightAmount: extras?.freightAmount,
    }
    generateQuoteMutation.mutate(request)
  }

  if (configLoading) {
    return (
      <div className="flex justify-center items-center h-64">
        <div className="text-gray-500">Loading configuration...</div>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="bg-white shadow rounded-lg p-6">
        <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold text-gray-900">Door Configurator</h1>
            <p className="mt-1 text-sm text-gray-500">
              Build your custom door configuration step by step
            </p>
          </div>
          <CustomerSelector
            selectedCustomer={selectedCustomer}
            onCustomerChange={setSelectedCustomer}
          />
        </div>

        <div className="mt-4 pt-4 border-t flex flex-col sm:flex-row sm:items-center gap-2">
          <label className="text-sm text-gray-600 whitespace-nowrap">Load existing quote:</label>
          <div className="flex gap-2 flex-1">
            <input
              type="text"
              value={loadQuoteNumber}
              onChange={(e) => setLoadQuoteNumber(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && handleLoadQuote()}
              placeholder="e.g. 3058 or SQ-003058"
              className="border rounded-lg px-3 py-1.5 text-sm w-48"
              disabled={loadQuoteLoading}
            />
            <button
              onClick={handleLoadQuote}
              disabled={loadQuoteLoading || !loadQuoteNumber.trim()}
              className="px-3 py-1.5 text-sm font-medium rounded-lg bg-gray-100 text-gray-700 hover:bg-gray-200 disabled:opacity-50 whitespace-nowrap"
            >
              {loadQuoteLoading ? 'Loading...' : 'Load'}
            </button>
          </div>
          {loadQuoteError && (
            <span className="text-sm text-red-600">{loadQuoteError}</span>
          )}
        </div>

        {loadedQuoteWarnings.length > 0 && (
          <div className="mt-3 bg-amber-50 border border-amber-200 rounded-lg p-3 text-sm text-amber-800">
            <p className="font-medium mb-1">
              Loaded {quoteResult?.data?.bc_quote_number} — verify before regenerating (full clear + rewrite, nothing below is preserved automatically):
            </p>
            <ul className="list-disc list-inside space-y-0.5">
              {loadedQuoteWarnings.map((w, i) => (
                <li key={i}>
                  {w.doorLabel !== 'General' && <strong>{w.doorLabel}: </strong>}
                  {w.warnings.join(' ')}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>

      {/* Door Tabs */}
      {doors.length > 1 && (
        <div className="bg-white shadow rounded-lg p-4">
          <div className="flex items-center space-x-2 overflow-x-auto">
            {doors.map((door, index) => (
              <button
                key={index}
                onClick={() => {
                  setCurrentDoorIndex(index)
                  setCurrentStep(0)
                }}
                className={`flex items-center px-4 py-2 rounded-lg text-sm font-medium whitespace-nowrap ${
                  currentDoorIndex === index
                    ? 'bg-odc-100 text-odc-700'
                    : 'bg-gray-100 text-gray-600 hover:bg-gray-200'
                }`}
              >
                Door {index + 1}
                {door.doorSeries && ` - ${door.doorSeries}`}
                {doors.length > 1 && (
                  <span
                    onClick={(e) => {
                      e.stopPropagation()
                      removeDoor(index)
                    }}
                    className="ml-2 text-gray-400 hover:text-red-500 cursor-pointer"
                  >
                    ×
                  </span>
                )}
              </button>
            ))}
            <button
              onClick={addDoor}
              className="flex items-center px-4 py-2 rounded-lg text-sm font-medium bg-green-100 text-green-700 hover:bg-green-200"
            >
              + Add Door
            </button>
          </div>
        </div>
      )}

      {/* Progress Steps */}
      <div className="bg-white shadow rounded-lg p-4">
        <nav aria-label="Progress">
          <ol className="flex items-center">
            {STEPS.map((step, index) => (
              <li key={step.id} className={`relative ${index !== STEPS.length - 1 ? 'pr-8 sm:pr-20 flex-1' : ''}`}>
                <div className="flex items-center">
                  <button
                    onClick={() => setCurrentStep(index)}
                    className={`relative flex h-8 w-8 items-center justify-center rounded-full ${
                      index < currentStep
                        ? 'bg-odc-600 hover:bg-odc-800'
                        : index === currentStep
                        ? 'border-2 border-odc-600 bg-white'
                        : 'border-2 border-gray-300 bg-white'
                    }`}
                  >
                    {index < currentStep ? (
                      <svg className="h-5 w-5 text-white" viewBox="0 0 20 20" fill="currentColor">
                        <path fillRule="evenodd" d="M16.707 5.293a1 1 0 010 1.414l-8 8a1 1 0 01-1.414 0l-4-4a1 1 0 011.414-1.414L8 12.586l7.293-7.293a1 1 0 011.414 0z" clipRule="evenodd" />
                      </svg>
                    ) : (
                      <span className={index === currentStep ? 'text-odc-600' : 'text-gray-500'}>
                        {index + 1}
                      </span>
                    )}
                  </button>
                  {index !== STEPS.length - 1 && (
                    <div className={`absolute top-4 w-full h-0.5 ${index < currentStep ? 'bg-odc-600' : 'bg-gray-300'}`} style={{ left: '2rem' }} />
                  )}
                </div>
                <div className="mt-2 hidden sm:block">
                  <span className={`text-xs font-medium ${index <= currentStep ? 'text-odc-600' : 'text-gray-500'}`}>
                    {step.title}
                  </span>
                </div>
              </li>
            ))}
          </ol>
        </nav>
      </div>

      {/* Step Content */}
      <div className="bg-white shadow rounded-lg p-6">
        <h2 className="text-lg font-medium text-gray-900 mb-4">
          {STEPS[currentStep].title}
        </h2>

        {/* Step 1: Door Type */}
        {STEPS[currentStep].id === 'type' && config && (
          <DoorTypeStep
            doorTypes={config.doorTypes}
            selected={currentDoor.doorType}
            onSelect={(type) => updateCurrentDoor({
              doorType: type,
              doorSeries: '',
              panelColor: '',
              panelDesign: '',
              hasWindows: false,
              windowInsert: null,
              windowPositions: [],
              windowQty: 0,
              windowPanels: undefined,
              windowSection: 1,
              glassPaneType: null,
              glassColor: null,
              trackMount: 'bracket',
              mountSurface: 'wood',
              // Residential steel stays 2". Commercial and aluminum standard to 3".
              // 12" radius cannot take 3" track, so aluminum bumps off that radius.
              trackThickness: type === 'residential' ? '2' : '3',
              ...(type === 'aluminium' && currentDoor.trackRadius === '12' ? { trackRadius: '15' } : {}),
            })}
          />
        )}

        {/* Step 2: Door Series */}
        {STEPS[currentStep].id === 'series' && config && (
          <DoorSeriesStep
            series={config.doorSeries[currentDoor.doorType] || []}
            selected={currentDoor.doorSeries}
            onSelect={(series) => {
              const isCommercialSeries = ['TX380', 'TX450', 'TX500', 'TX450-20', 'TX500-20', 'TX760'].includes(series)
              const isAluminumSeries = ['AL976', 'SWD', 'PANORAMA', 'SOLALITE'].includes(series)
              const isGlassSeries = ['AL976', 'SWD'].includes(series)
              updateCurrentDoor({
                doorSeries: series,
                panelColor: isAluminumSeries ? 'CLEAR_ANODIZED' : '',
                panelDesign: isCommercialSeries ? (series === 'TX760' ? 'MICROGROOVE' : 'UDC') : isAluminumSeries ? 'FLUSH' : '',
                // Reset windows on series change (prevents stale state from previous config)
                hasWindows: false,
                windowInsert: null,
                windowPositions: [],
                windowQty: 0,
                windowPanels: undefined,
                windowSection: 1,
                glassPaneType: null,
                glassColor: null,
                // Commercial steel and every aluminum series standard to 3" track.
                // 2" stays selectable on the hardware step. Other series are unchanged.
                ...(isCommercialSeries || isAluminumSeries ? { trackThickness: '3' } : {}),
                ...(isAluminumSeries && currentDoor.trackRadius === '12' ? { trackRadius: '15' } : {}),
                ...(isAluminumSeries ? {
                  glazingType: isGlassSeries ? 'glass' : 'polycarbonate',
                  glassPaneType: isGlassSeries ? 'INSULATED' : null,
                  glassColor: 'CLEAR',
                } : {}),
                // Craft series includes windows as standard
                ...(series === 'CRAFT' ? { hasWindows: true, windowInsert: '34X16_THERMOPANE', windowPositions: [] } : {})
              })
            }}
          />
        )}

        {/* Step 3: Dimensions */}
        {STEPS[currentStep].id === 'dimensions' && (
          <DimensionsStep
            door={currentDoor}
            onChange={updateCurrentDoor}
            series={config?.doorSeries[currentDoor.doorType]?.find(s => s.id === currentDoor.doorSeries)}
          />
        )}

        {/* Step 4: Design */}
        {STEPS[currentStep].id === 'design' && config && (
          <DesignStep
            door={currentDoor}
            colors={config.colors}
            panelDesigns={config.panelDesigns}
            config={config}
            onChange={(updates) => {
              // Craft series: auto-fill windows in top panel when design is selected
              // Flush design has no windows
              if (currentDoor.doorSeries === 'CRAFT' && updates.panelDesign && updates.panelDesign !== 'FLUSH') {
                const widthFeet = currentDoor.doorWidth / 12
                let windowCount
                if (widthFeet <= 9) windowCount = 2
                else if (widthFeet <= 12) windowCount = 3
                else windowCount = 4
                const topPanelWindows = Array.from({ length: windowCount }, (_, col) => ({ section: 1, col }))
                updateCurrentDoor({
                  ...updates,
                  hasWindows: true,
                  windowInsert: '34X16_THERMOPANE',
                  windowPositions: topPanelWindows,
                  glassPaneType: 'INSULATED',
                  glassColor: 'CLEAR',
                })
              } else if (currentDoor.doorSeries === 'CRAFT' && updates.panelDesign === 'FLUSH') {
                updateCurrentDoor({
                  ...updates,
                  hasWindows: false,
                  windowInsert: null,
                  windowPositions: [],
                  windowPanels: undefined,
                  windowQty: 0,
                  windowSection: 1,
                })
              } else {
                updateCurrentDoor(updates)
              }
            }}
          />
        )}

        {/* Step 5: Windows */}
        {STEPS[currentStep].id === 'windows' && config && (
          <WindowsStep
            door={currentDoor}
            windowInserts={config.windowInserts}
            windowInsertsShort={config.windowInsertsShort}
            glazingOptions={config.glazingOptions}
            colors={config.colors}
            config={config}
            onChange={updateCurrentDoor}
          />
        )}

        {/* Step 6: Hardware */}
        {STEPS[currentStep].id === 'hardware' && config && (
          <HardwareStep
            door={currentDoor}
            trackOptions={config.trackOptions}
            hardwareOptions={config.hardwareOptions}
            operatorOptions={config.operatorOptions}
            onChange={updateCurrentDoor}
          />
        )}

        {/* Step 7: Drawings */}
        {STEPS[currentStep].id === 'drawings' && (
          <div className="space-y-4">
            <div className="text-sm text-gray-600 mb-4">
              View and export door drawings including visual preview, framing diagram, and side elevation.
              Use these drawings for installation planning and architectural documentation.
            </div>
            <DoorDrawings
              doorConfig={currentDoor}
              showExport={true}
              defaultTab="preview"
              apiContext="admin"
            />
          </div>
        )}

        {/* Step 8: Review */}
        {STEPS[currentStep].id === 'review' && (
          <ReviewStep
            doors={doors}
            config={config}
            onGenerateQuote={(extras) => handleGenerateQuote(false, extras)}
            onForceGenerate={(extras) => handleGenerateQuote(true, extras)}
            loadedAdjustments={loadedAdjustments}
            generateError={generateError}
            isGenerating={generateQuoteMutation.isPending}
            quoteResult={quoteResult}
            selectedCustomer={selectedCustomer}
            poNumber={poNumber}
            onPoNumberChange={setPoNumber}
            onAddDoor={addDoor}
            deliveryType={deliveryType}
            onDeliveryTypeChange={(value) => {
              deliveryTouchedRef.current = true
              setDeliveryType(value)
            }}
            installTown={installTown}
            onInstallTownChange={setInstallTown}
            onStartNewQuote={handleStartNewQuote}
          />
        )}
      </div>

      {/* Navigation */}
      <div className="flex justify-between">
        <button
          onClick={prevStep}
          disabled={currentStep === 0}
          className="inline-flex items-center px-4 py-2 border border-gray-300 shadow-sm text-sm font-medium rounded-md text-gray-700 bg-white hover:bg-gray-50 disabled:opacity-50 disabled:cursor-not-allowed"
        >
          ← Previous
        </button>
        <div className="flex space-x-3">
          {currentStep === STEPS.length - 1 && (
            <button
              onClick={addDoor}
              className="inline-flex items-center px-4 py-2 border border-green-300 shadow-sm text-sm font-medium rounded-md text-green-700 bg-white hover:bg-green-50"
            >
              + Add Another Door
            </button>
          )}
          {currentStep < STEPS.length - 1 ? (
            <button
              onClick={nextStep}
              disabled={!canProceed()}
              className="inline-flex items-center px-4 py-2 border border-transparent text-sm font-medium rounded-md shadow-sm text-white bg-odc-600 hover:bg-odc-700 disabled:opacity-50 disabled:cursor-not-allowed"
            >
              Next →
            </button>
          ) : null}
        </div>
      </div>
    </div>
  )
}

// Step Components

function DoorTypeStep({ doorTypes, selected, onSelect }) {
  return (
    <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
      {doorTypes.map((type) => (
        <button
          key={type.id}
          onClick={() => onSelect(type.id)}
          className={`p-4 rounded-lg border-2 text-left transition-all ${
            selected === type.id
              ? 'border-odc-500 bg-odc-50'
              : 'border-gray-200 hover:border-gray-300'
          }`}
        >
          <h3 className="font-medium text-gray-900">{type.name}</h3>
          <p className="mt-1 text-sm text-gray-500">{type.description}</p>
        </button>
      ))}
    </div>
  )
}

function DoorSeriesStep({ series, selected, onSelect }) {
  if (!series.length) {
    return <p className="text-gray-500">Please select a door type first.</p>
  }

  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
      {series.map((s) => (
        <button
          key={s.id}
          onClick={() => onSelect(s.id)}
          className={`p-4 rounded-lg border-2 text-left transition-all ${
            selected === s.id
              ? 'border-odc-500 bg-odc-50'
              : 'border-gray-200 hover:border-gray-300'
          }`}
        >
          <h3 className="font-medium text-gray-900">{s.name}</h3>
          <p className="mt-1 text-sm text-gray-500">{s.description}</p>
          {s.specs && (
            <div className="mt-2 text-xs text-gray-400">
              {s.specs.rValue && <span className="mr-3">R-{s.specs.rValue}</span>}
              {s.specs.thickness && <span>{s.specs.thickness}</span>}
            </div>
          )}
        </button>
      ))}
    </div>
  )
}

function DimensionsStep({ door, onChange, series }) {
  const specs = series?.specs || {}
  const [unitMode, setUnitMode] = useState('imperial') // 'imperial' or 'mm'
  const [mmWidth, setMmWidth] = useState(() => Math.round(door.doorWidth * 25.4))
  const [mmHeight, setMmHeight] = useState(() => Math.round(door.doorHeight * 25.4))

  // Sync mm fields when door dimensions change from outside (e.g. quick select)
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

  const { errors: dimErrors, widthInvalid, heightInvalid } = getDimensionValidation(
    series, door.doorWidth, door.doorHeight
  )
  const snapWarningWidth = specs.snapWarningWidth
  const widthInSnapGap = snapWarningWidth && door.doorWidth > snapWarningWidth && !widthInvalid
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
                  ? 'border-odc-500 bg-odc-50 text-odc-700'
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
          <p className="text-sm text-blue-700">
            <strong>{series?.name}:</strong>
            {specs.availableWidths && ` Available widths ${specs.availableWidths.map((w) => `${Math.floor(w / 12)}'`).join(', ')}`}
            {specs.availableWidths && specs.availableHeights && ';'}
            {specs.availableHeights && ` available heights ${specs.availableHeights.map((h) => `${Math.floor(h / 12)}'`).join(', ')}`}
            {specs.sectionHeights && `. Section heights: ${specs.sectionHeights.join('", ')}"`}
          </p>
        </div>
      )}
      {(specs.maxWidth || specs.maxHeight) && !specs.availableWidths && (
        <div className="bg-blue-50 border border-blue-200 rounded-lg p-3">
          <p className="text-sm text-blue-700">
            <strong>{series?.name}:</strong>
            {specs.maxWidth && ` Max width ${specs.maxWidth}" (${formatLimitFt(specs.maxWidth)})`}
            {specs.maxWidth && specs.maxHeight && ','}
            {specs.maxHeight && ` Max height ${specs.maxHeight}" (${formatLimitFt(specs.maxHeight)})`}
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
      {widthInSnapGap && (
        <div className="bg-amber-50 border border-amber-300 rounded-lg p-3">
          <p className="text-sm text-amber-800 font-medium">
            No {series?.name || 'AL976'} panel is stocked between {Math.floor(snapWarningWidth / 12)}'0" and 30'2" wide —
            this door will be built on the 30'2" panel, oversized for the requested opening. Confirm this is intended
            before quoting.
          </p>
        </div>
      )}
    </div>
  )
}

function DesignStep({ door, colors, panelDesigns, config, onChange }) {
  const isAluminumDoor = door.doorType === 'aluminium'

  // Aluminum doors: finish + glass pocket customization
  if (isAluminumDoor) {
    const seriesData = config?.doorSeries?.aluminium?.find(s => s.id === door.doorSeries)
    const finishes = seriesData?.finishes || [
      { id: 'CLEAR_ANODIZED', name: 'Clear Anodized' },
      { id: 'WHITE', name: 'White' },
      { id: 'BLACK_ANODIZED', name: 'Black Anodized' },
    ]

    // Glass pocket customization for AL976/SWD
    const isGlassDoor = hasGlassPockets(door.doorSeries)
    const { default: defaultPockets, min: minCount, max: maxCount } = pocketConstraints(door.doorSeries, door.doorWidth)
    const sectionCount = sectionCountForHeight(door.doorHeight)

    return (
      <div className="space-y-6">
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-2">
            Aluminum Finish
          </label>
          <div className="grid grid-cols-3 gap-3">
            {finishes.map(f => {
              const hexMap = { 'CLEAR_ANODIZED': '#C0C0C0', 'WHITE': '#FFFFFF', 'BLACK_ANODIZED': '#1a1a1a', 'MILL': '#D3D3D3' }
              return (
                <button
                  key={f.id}
                  onClick={() => onChange({ panelColor: f.id, panelDesign: 'FLUSH' })}
                  className={`p-3 rounded-lg border-2 text-center transition-all ${
                    door.panelColor === f.id
                      ? 'border-odc-500 ring-2 ring-odc-200'
                      : 'border-gray-200 hover:border-gray-300'
                  }`}
                >
                  <div
                    className="w-10 h-10 rounded-full mx-auto border border-gray-300"
                    style={{ backgroundColor: hexMap[f.id] || '#C0C0C0' }}
                  />
                  <span className="mt-1 block text-xs text-gray-700">{f.name}</span>
                </button>
              )
            })}
          </div>
        </div>

        {/* Glass Pocket Customization — AL976 and SWD only (single door-wide count) */}
        {isGlassDoor && (() => {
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
                Default: {defaultPockets} pockets. Range: {minCount}–{maxCount}.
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
  const availableColors = colors[colorKey] || colors['KANATA'] || []

  // Get panel designs for current series
  // Commercial doors: TX450/TX500 = UDC only, TX450-20/TX500-20 = Flush + UDC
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
  const availableDesigns = panelDesigns[designKey] || []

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
                  ? 'border-odc-500 ring-2 ring-odc-200'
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
                  ? 'border-odc-500 bg-odc-50'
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

// Window Insert Preview Component - renders SVG representations
function WindowInsertPreview({ insertId, size = 60 }) {
  const width = size
  const height = size * 0.6  // Window aspect ratio

  // Define grid patterns for different insert types
  const getGridPattern = () => {
    switch (insertId) {
      case 'STOCKTON_STANDARD':
        return { rows: 2, cols: 4, arched: false }
      case 'STOCKTON_TEN_SQUARE_XL':
        return { rows: 2, cols: 5, arched: false }
      case 'STOCKTON_ARCHED_XL':
        return { rows: 2, cols: 5, arched: true }
      case 'STOCKTON_EIGHT_SQUARE':
        return { rows: 2, cols: 4, arched: false }
      case 'STOCKTON_ARCHED':
        return { rows: 2, cols: 4, arched: true }
      case 'STOCKBRIDGE_STRAIGHT':
        return { type: 'prairie', arched: false }
      case 'STOCKBRIDGE_STRAIGHT_XL':
        return { type: 'prairie', arched: false, xl: true }
      case 'STOCKBRIDGE_ARCHED_XL':
        return { type: 'prairie', arched: true, xl: true }
      case 'STOCKBRIDGE_ARCHED':
        return { type: 'prairie', arched: true }
      default:
        return { rows: 2, cols: 4, arched: false }
    }
  }

  const pattern = getGridPattern()
  const frameColor = '#444'
  const glassColor = '#87CEEB'

  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`}>
      {/* Glass background */}
      <rect x={2} y={2} width={width - 4} height={height - 4} fill={glassColor} rx={2} />

      {/* Frame */}
      <rect x={2} y={2} width={width - 4} height={height - 4} fill="none" stroke={frameColor} strokeWidth={2} rx={2} />

      {pattern.type === 'prairie' ? (
        // Prairie style - border pattern with center clear
        <>
          <rect
            x={width * 0.15}
            y={height * 0.2}
            width={width * 0.7}
            height={height * 0.6}
            fill="none"
            stroke={frameColor}
            strokeWidth={1.5}
          />
          {/* Corner squares */}
          {[[2, 2], [width - width * 0.15, 2], [2, height - height * 0.2], [width - width * 0.15, height - height * 0.2]].map(([cx, cy], i) => (
            <rect key={i} x={cx} y={cy} width={width * 0.12} height={height * 0.18} fill="none" stroke={frameColor} strokeWidth={1} />
          ))}
          {pattern.arched && (
            <path
              d={`M 4 ${height * 0.25} Q ${width / 2} ${-height * 0.1} ${width - 4} ${height * 0.25}`}
              fill="none"
              stroke={frameColor}
              strokeWidth={1.5}
            />
          )}
        </>
      ) : (
        // Grid pattern
        <>
          {/* Vertical grid lines */}
          {[...Array(pattern.cols - 1)].map((_, i) => {
            const x = 2 + ((width - 4) / pattern.cols) * (i + 1)
            return <line key={`v${i}`} x1={x} y1={2} x2={x} y2={height - 2} stroke={frameColor} strokeWidth={1.5} />
          })}
          {/* Horizontal grid lines */}
          {[...Array(pattern.rows - 1)].map((_, i) => {
            const y = 2 + ((height - 4) / pattern.rows) * (i + 1)
            return <line key={`h${i}`} x1={2} y1={y} x2={width - 2} y2={y} stroke={frameColor} strokeWidth={1.5} />
          })}
          {/* Arched top */}
          {pattern.arched && (
            <path
              d={`M 4 ${height * 0.3} Q ${width / 2} ${-height * 0.15} ${width - 4} ${height * 0.3}`}
              fill="none"
              stroke={frameColor}
              strokeWidth={2}
            />
          )}
        </>
      )}

      {/* Reflection */}
      <rect x={4} y={4} width={width * 0.2} height={height * 0.3} fill="white" opacity={0.3} rx={1} />
    </svg>
  )
}

function WindowsStep({ door, windowInserts, windowInsertsShort, glazingOptions, colors, config, onChange }) {
  const [hoveredStamp, setHoveredStamp] = useState(null)
  const hasWindows = door.hasWindows || false
  const isCommercial = door.doorType === 'commercial'
  const isAluminium = door.doorType === 'aluminium'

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
    if (widthFeet < 12) longCols = 2        // up to 10'2"
    else if (widthFeet <= 14) longCols = 3  // 12'-14'
    else if (widthFeet <= 16) longCols = 4
    else if (widthFeet <= 19) longCols = 5
    else longCols = 6
    if (isCraft) return longCols
    const hasFixedStamp = ['SH', 'BC'].includes(panelDesign)
    // Panels without their own physical stamp shape (FLUSH, TRAFALGAR, SHXL,
    // BCXL) must follow the door's windowSize choice directly, same as
    // DoorPreview's overlay grid — otherwise switching to Short Window here
    // never changes the grid (matches the SH/BC branch's own short-stamp
    // column counts below).
    if (!hasFixedStamp && (door.windowSize || 'long') !== 'short') return longCols
    // Standard (short) stamps — exact counts matching DoorPreview
    if (panelDesign === 'BC') {
      if (widthFeet <= 10) return 4
      if (widthFeet <= 14) return 6
      if (widthFeet <= 16) return 8
      if (widthFeet <= 18) return 8
      return 10
    }
    // SH
    if (widthFeet <= 9) return 4
    if (widthFeet <= 10) return 5
    if (widthFeet <= 12) return 6
    if (widthFeet <= 14) return 7
    if (widthFeet <= 16) return 8
    if (widthFeet <= 18) return 9
    return 10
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
    // Long mode: last even col (second-to-last stamp col is the anchor of the final pair)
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

  return (
    <div className="space-y-6">
      {/* Window Toggle (not shown for aluminum — all panels are glass) */}
      {!isAluminium && (
        <div className="flex items-center space-x-3">
          <input
            type="checkbox"
            id="hasWindows"
            checked={hasWindows}
            onChange={(e) => onChange({
              hasWindows: e.target.checked,
              windowPositions: e.target.checked ? [] : [],
              glassPaneType: e.target.checked ? 'INSULATED' : null,
              glassColor: e.target.checked ? 'CLEAR' : null,
              windowInsert: 'NONE',
              hasInserts: false,
              // Clear per-panel window config too — otherwise a stale
              // windowPanels (e.g. Panorama) survives the toggle, silently
              // credits a steel section out of the panel count on the backend,
              // and adds no glass/section line (SQ-003018).
              windowPanels: undefined,
              windowQty: 0,
              windowSection: 1,
              ...(isCommercial && e.target.checked ? { windowFrameColor: 'BLACK' } : {}),
            })}
            className="h-4 w-4 text-odc-600 focus:ring-odc-500 border-gray-300 rounded"
          />
          <label htmlFor="hasWindows" className="text-sm font-medium text-gray-700">
            Include windows in this door
          </label>
        </div>
      )}

      {hasWindows && isCraft && (
        <>
          {/* Craft series: windows auto-placed in top section, only glass color is configurable */}
          <div className="p-3 bg-odc-50 rounded-md">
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
                      ? 'border-odc-500 bg-odc-50'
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

      {/* Aluminum door: all panels are full-view sections */}
      {isAluminium && (() => {
        const seriesData = config?.doorSeries?.aluminium?.find(s => s.id === door.doorSeries)
        const finishes = seriesData?.finishes || [
          { id: 'CLEAR_ANODIZED', name: 'Clear Anodized' },
          { id: 'WHITE', name: 'White' },
          { id: 'BLACK_ANODIZED', name: 'Black Anodized' },
        ]
        const seriesName = seriesData?.name || door.doorSeries
        const customFinishNote = seriesData?.customFinishNote
        const glazingTypes = seriesData?.glazingTypes || null
        const activeGlazingType = door.glazingType || seriesData?.glazingType || 'glass'
        const isGlass = activeGlazingType === 'glass'
        const glazingOptions = isGlass
          ? (seriesData?.glazingOptions || [{ id: 'CLEAR', name: 'Clear' }, { id: 'ETCHED', name: 'Etched' }, { id: 'SUPER_GREY', name: 'Super Grey' }])
          : (seriesData?.polycarbonateOptions || seriesData?.glazingOptions || [{ id: 'CLEAR', name: 'Clear' }, { id: 'LIGHT_BRONZE', name: 'Light Bronze' }])
        const paneTypes = seriesData?.paneTypes || []
        const glassTypes = seriesData?.glassTypes || []
        return (
          <div className="space-y-4">
            <div className="p-3 bg-odc-50 rounded-md">
              <p className="text-sm text-odc-700">
                <strong>{seriesName} Full View Door</strong> — all {panelCount} panels are full aluminum/{isGlass ? 'glass' : 'polycarbonate'} sections.
              </p>
            </div>

            {/* Glazing Type selector (Glass vs Polycarbonate) — only when series supports both */}
            {glazingTypes && glazingTypes.length > 1 && (
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-1">Glazing Material</label>
                <div className="flex space-x-3">
                  {glazingTypes.map(gt => (
                    <button
                      key={gt.id}
                      onClick={() => onChange({ glazingType: gt.id, glassColor: 'CLEAR', glassPaneType: gt.id === 'glass' ? 'INSULATED' : null })}
                      className={`px-4 py-2 text-sm rounded-md border ${
                        activeGlazingType === gt.id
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

            {/* Pane (insulated vs single) — only for glass glazing */}
            {isGlass && paneTypes.length > 0 && (
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-1">Pane</label>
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

            {/* Glass type (annealed vs tempered) — independent of pane */}
            {isGlass && glassTypes.length > 0 && (
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-1">Glass Type</label>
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

            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">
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

            <div>
              <label className="block text-sm font-medium text-gray-700 mb-1">Finish</label>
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
          </div>
        )
      })()}

      {hasWindows && !isCraft && !isCommercial && !isAluminium && (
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
                  windowQty={door.windowQty || 0}
                  windowSection={door.windowSection || 1}
                  windowPanels={door.windowPanels || null}
                  glassPocketsPerSection={door.glassPocketsPerSection || null}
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
                      className="px-3 py-2 text-xs rounded-md border border-gray-300 hover:border-odc-400 hover:bg-odc-50"
                    >
                      Top Row
                    </button>
                    <button
                      onClick={setLeftColumnWindows}
                      className="px-3 py-2 text-xs rounded-md border border-gray-300 hover:border-odc-400 hover:bg-odc-50"
                    >
                      Left Column
                    </button>
                    <button
                      onClick={setRightColumnWindows}
                      className="px-3 py-2 text-xs rounded-md border border-gray-300 hover:border-odc-400 hover:bg-odc-50"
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
                  <div className="p-3 bg-odc-50 rounded-md">
                    <p className="text-sm font-medium text-odc-700 mb-2">Window Positions:</p>
                    <div className="flex flex-wrap gap-1">
                      {windowPositions.map((pos, idx) => (
                        <span
                          key={idx}
                          className="inline-flex items-center px-2 py-1 text-xs rounded bg-white border border-odc-200 text-odc-700"
                        >
                          S{pos.section}-C{pos.col + 1}
                          <button
                            onClick={() => toggleWindow(pos.section, pos.col)}
                            className="ml-1 text-odc-400 hover:text-red-500"
                          >
                            ×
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
            // SHXL/BCXL use long stamps — only LONG glass kits fit; short windows don't work
            const isLongOnlyDesign = ['SHXL', 'BCXL'].includes(door.panelDesign)
            if (isLongOnlyDesign) {
              // Auto-correct if somehow set to short
              if (door.windowSize === 'short') onChange({ windowSize: 'long', hasInserts: false, windowPositions: [] })
              return null // No choice to show — LONG is the only option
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
                    <span className="block text-xs text-gray-500 mt-1">Half stamp width — fits {door.panelDesign === 'TRAFALGAR' ? 'single column' : 'one short stamp'}</span>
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
                      ? 'border-odc-500 bg-odc-50'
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
                      ? 'border-odc-500 bg-odc-50'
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
              {(() => {
                // Frame color options depend on door type:
                // Commercial: Black and White only
                // Aluminum: standard finishes (Clear Anodized, Black Anodized, White) unless custom powder coat
                // KANATA/CRAFT: all solid colors + woodgrain finishes
                if (door.doorType === 'commercial') {
                  return [
                    { id: 'BLACK', name: 'Black' },
                    { id: 'WHITE', name: 'White' },
                  ].filter(c => c.id !== door.panelColor)
                   .map(c => <option key={c.id} value={c.id}>{c.name}</option>)
                }
                if (door.doorType === 'aluminium') {
                  const alColors = [
                    { id: 'CLEAR_ANODIZED', name: 'Clear Anodized' },
                    { id: 'BLACK_ANODIZED', name: 'Black Anodized' },
                    { id: 'WHITE', name: 'White' },
                  ]
                  // If custom powder coat is selected as panel color, all colors available
                  if (door.panelColor === 'CUSTOM') {
                    return alColors
                      .concat([{ id: 'CUSTOM', name: 'Custom Powder Coat' }])
                      .map(c => <option key={c.id} value={c.id}>{c.name}</option>)
                  }
                  return alColors
                    .filter(c => c.id !== door.panelColor)
                    .map(c => <option key={c.id} value={c.id}>{c.name}</option>)
                }
                // KANATA / CRAFT: solid colors + woodgrain
                const colorKey = door.doorSeries === 'CRAFT' ? 'CRAFT' : 'KANATA'
                const doorColors = (colors && colors[colorKey]) || []
                return doorColors
                  .filter(c => c.id !== door.panelColor && c.id !== 'CUSTOM')
                  .map(c => (
                    <option key={c.id} value={c.id}>{c.name}{c.type === 'woodgrain' ? ' (Woodgrain)' : ''}</option>
                  ))
              })()}
            </select>
          </div>

          {/* Step 6: Optional Window Inserts */}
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
                      4. Select Insert Style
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
                                    ? 'border-odc-500 bg-odc-50'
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
              windowQty={door.windowQty || 0}
              windowSection={door.windowSection || 1}
              windowPanels={door.windowPanels || null}
              glassPocketsPerSection={door.glassPocketsPerSection || null}
              showDimensions={true}
              scale={0.6}
            />
          </div>

          {/* Window Size */}
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-2">
              Window Size
            </label>
            <div className="space-y-4">
              {config?.commercialWindowTypes && Object.entries(config.commercialWindowTypes).map(([category, types]) => {
                const filteredTypes = types.filter(t => !t.series || t.series.includes(door.doorSeries))
                if (filteredTypes.length === 0) return null
                return (
                <div key={category}>
                  <h4 className="text-sm font-medium text-gray-600 mb-2">{category}</h4>
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
                    {filteredTypes.map((wt) => (
                      <button
                        key={wt.id}
                        onClick={() => {
                          if (wt.id === 'V130G' || wt.id === 'V230G' || wt.id === 'PANORAMA') {
                            const isPano = wt.id === 'PANORAMA'
                            onChange({ windowInsert: wt.id, windowQty: 1, windowSection: 1, windowPanels: { 1: { qty: 1 } }, glassPaneType: isPano ? null : 'INSULATED', glassColor: 'CLEAR', glazingType: isPano ? 'polycarbonate' : 'glass' })
                          } else {
                            const windowSize = config?.commercialWindowSizes?.[wt.id]
                            if (windowSize) {
                              const panelWidth = door.doorWidth
                              const qty = Math.max(1, Math.floor((panelWidth - 10) / (windowSize.width + 10)))
                              onChange({ windowInsert: wt.id, windowQty: qty, windowSection: 1, windowPanels: { 1: { qty } } })
                            } else {
                              onChange({ windowInsert: wt.id, windowPanels: undefined })
                            }
                          }
                        }}
                        className={`px-3 py-2 text-sm rounded-md border text-left ${
                          door.windowInsert === wt.id
                            ? 'border-odc-500 bg-odc-50 text-odc-700'
                            : 'border-gray-300 hover:border-gray-400'
                        }`}
                      >
                        <span className="font-medium">{wt.name}</span>
                        {wt.sectionType && (
                          <span className="block text-xs text-gray-400">{wt.sectionType}</span>
                        )}
                      </button>
                    ))}
                  </div>
                </div>
                )
              })}
            </div>
          </div>

          {/* V130G/V230G/PANORAMA full view options */}
          {(door.windowInsert === 'V130G' || door.windowInsert === 'V230G' || door.windowInsert === 'PANORAMA') && (() => {
            const isPanorama = door.windowInsert === 'PANORAMA'
            const colorOptions = isPanorama
              ? [{ id: 'CLEAR', name: 'Clear' }, { id: 'LIGHT_BRONZE', name: 'Light Bronze' }, { id: 'DARK_BRONZE', name: 'Dark Bronze' }, { id: 'WHITE_OPAL', name: 'White Opal' }]
              : [{ id: 'CLEAR', name: 'Clear' }, { id: 'ETCHED', name: 'Etched' }, { id: 'SUPER_GREY', name: 'Super Grey' }]
            return (
            <div className="bg-odc-50 rounded-lg p-4">
              <p className="text-sm text-odc-700">
                <strong>{isPanorama ? 'Panorama' : door.windowInsert} Full View</strong> — replaces an insulated section with a full aluminum/{isPanorama ? 'polycarbonate' : 'glass'} panel.
              </p>
              {!isPanorama && (
              <div className="mt-3">
                <label className="block text-sm font-medium text-gray-700 mb-1">Glass Type</label>
                <div className="flex space-x-3">
                  {['thermal', 'single'].map(gt => (
                    <button
                      key={gt}
                      onClick={() => onChange({ glassPaneType: gt === 'thermal' ? 'INSULATED' : 'SINGLE' })}
                      className={`px-4 py-2 text-sm rounded-md border ${
                        (gt === 'thermal' && door.glassPaneType === 'INSULATED') || (gt === 'single' && door.glassPaneType === 'SINGLE')
                          ? 'border-odc-500 bg-odc-100 text-odc-700'
                          : 'border-gray-300 hover:border-gray-400'
                      }`}
                    >
                      {gt === 'thermal' ? 'Thermal Glass' : 'Single Glass'}
                    </button>
                  ))}
                </div>
              </div>
              )}
              <div className="mt-3">
                <label className="block text-sm font-medium text-gray-700 mb-1">{isPanorama ? 'Polycarbonate Color' : 'Glass Color'}</label>
                <div className="flex space-x-3">
                  {colorOptions.map(gc => (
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
              <div className="mt-3">
                <label className="block text-sm font-medium text-gray-700 mb-1">
                  Number of {isPanorama ? 'Panorama' : door.windowInsert} sections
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
            </div>
            )
          })()}

          {/* Window Quantity (non-V130G) */}
          {door.windowInsert && door.windowInsert !== 'NONE' && door.windowInsert !== 'V130G' && door.windowInsert !== 'V230G' && door.windowInsert !== 'PANORAMA' && (() => {
            const windowSize = config?.commercialWindowSizes?.[door.windowInsert]
            const windowWidth = windowSize?.width || 24
            const panelWidth = door.doorWidth
            const recommendedQty = Math.max(1, Math.floor((panelWidth - 10) / (windowWidth + 10)))
            const currentQty = door.windowQty || 0
            const totalWindowWidth = windowWidth * currentQty
            const spaces = currentQty + 1
            const spacing = totalWindowWidth < panelWidth && currentQty > 0
              ? ((panelWidth - totalWindowWidth) / spaces).toFixed(1)
              : null
            return (
              <div className="bg-odc-50 rounded-lg p-4">
                <label className="block text-sm font-medium text-gray-700 mb-2">
                  Window Quantity
                </label>
                <div className="flex items-center space-x-4">
                  <button
                    onClick={() => onChange({ windowQty: Math.max(0, currentQty - 1) })}
                    className="w-10 h-10 rounded-md border border-gray-300 bg-white hover:bg-gray-50 text-xl font-bold"
                  >-</button>
                  <input
                    type="number"
                    value={currentQty}
                    onChange={(e) => onChange({ windowQty: Math.max(0, Math.min(recommendedQty, parseInt(e.target.value) || 0)) })}
                    className="w-20 text-center border border-gray-300 rounded-md shadow-sm px-3 py-2"
                    min={0}
                    max={recommendedQty}
                  />
                  <button
                    onClick={() => onChange({ windowQty: Math.min(recommendedQty, currentQty + 1) })}
                    disabled={currentQty >= recommendedQty}
                    className={`w-10 h-10 rounded-md border text-xl font-bold ${
                      currentQty >= recommendedQty
                        ? 'border-gray-200 bg-gray-100 text-gray-400 cursor-not-allowed'
                        : 'border-gray-300 bg-white hover:bg-gray-50'
                    }`}
                  >+</button>
                </div>
                <p className="mt-2 text-sm text-gray-500">
                  Max {recommendedQty} windows per panel for this door width
                </p>
                {spacing && (
                  <p className="mt-1 text-sm text-odc-700">
                    Spacing between windows: <strong>{spacing}"</strong>
                  </p>
                )}
              </div>
            )
          })()}

          {/* Window Panel Selection (multi-panel toggle, per-panel type) */}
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

            // Available types for the per-panel dropdown — flatten the
            // commercial window list and apply the same series filter as the
            // door-level picker so customers don't see options that don't fit.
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
                        ? 'border-odc-500 bg-odc-50'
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
        </>
      )}
    </div>
  )
}

function HardwareStep({ door, trackOptions, hardwareOptions, operatorOptions, onChange }) {
  // Panorama (full-view polycarbonate) is commercial-only — force the
  // commercial operator catalog regardless of the door's normal type so
  // residential operators don't appear.
  const operatorDoorType = door.windowInsert === 'PANORAMA' ? 'commercial' : door.doorType
  const opData = operatorOptions[operatorDoorType] || operatorOptions.residential || {}
  const doorHeightInches = door.doorHeight || 0
  const isOverTenFeetTall = doorHeightInches > 120

  // Filter out chain/belt rail operators for doors over 10' tall (height, not width)
  const operatorBrands = Object.fromEntries(
    Object.entries(opData.operators || {}).map(([brand, items]) => [
      brand,
      items.map(op => ({
        ...op,
        disabled: isOverTenFeetTall && /chain|belt/i.test(op.name),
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
    { id: 'auto', name: 'Auto (Recommended)', description: 'Based on springs and door width' },
    { id: 'single', name: 'Single Shaft', description: 'No coupler - up to 14\'2" wide' },
    { id: 'split', name: 'Split Shaft', description: 'Multiple pieces with couplers' },
  ]

  // Warn if single shaft selected for wide door
  const shaftWarning = door.shaftType === 'single' && door.doorWidth > 170

  // Craft series: only 2" track and no 12" radius option
  const isCraftDoor = door.doorSeries === 'CRAFT'
  const filteredRadius = isCraftDoor
    ? trackOptions.radius?.filter(r => r.id !== '12')
    : trackOptions.radius
  const filteredThickness = isCraftDoor
    ? trackOptions.thickness?.filter(t => t.id !== '3')
    : trackOptions.thickness

  // Determine allowed track thickness based on selected radius
  const selectedRadius = filteredRadius?.find(r => r.id === door.trackRadius)
  const allowedThickness = selectedRadius?.allowedThickness?.filter(t => !isCraftDoor || t !== '3') || ['2']
  const isLowHeadroom = door.liftType === 'low_headroom'

  // Handle radius change - auto-correct track thickness if needed
  const handleRadiusChange = (radiusId) => {
    const radius = trackOptions.radius?.find(r => r.id === radiusId)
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
    const liftOption = trackOptions.liftType?.find(lt => lt.id === liftTypeId)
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
      {trackOptions.liftType && (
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
      )}

      {/* Front/Rear torsion mount - only shown for low_headroom */}
      {isLowHeadroom && trackOptions.lhrMount && (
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
            Rear mount clears more header, but quotes the same hardware kit — the
            shop reads the mount off the door comment on the quote.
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

      {/* Track Radius - only for standard lift */}
      {door.liftType === 'standard' && (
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
      )}

      {/* Track Thickness - show for ALL lift types */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Track Thickness
        </label>
        <div className="space-y-2">
          {filteredThickness?.map((option) => {
            const isDisabled = door.liftType === 'standard' && !allowedThickness.includes(option.id)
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
        {isAluminumDoor(door.doorSeries, door.doorType) && (
          <p className="mt-2 text-xs text-gray-500">
            3&quot; track is standard for aluminum doors. Choose 2&quot; when the opening needs it.
          </p>
        )}
      </div>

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

      {/* End Cap Type (SEC/DEC) */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          End Cap Type
        </label>
        {(() => {
          const widthFeet = Math.ceil(door.doorWidth / 12)
          const autoType = widthFeet > 16 ? 'DEC' : 'SEC'
          return (
            <div className="space-y-2">
              {[
                { id: 'auto', label: `Auto (${autoType})`, desc: `Based on door width: ${autoType === 'SEC' ? 'Single' : 'Double'} End Cap` },
                { id: 'SEC', label: 'SEC — Single End Cap', desc: 'Standard for doors ≤16\' wide' },
                { id: 'DEC', label: 'DEC — Double End Cap', desc: 'Standard for doors >16\' wide' },
              ].map((option) => (
                <label key={option.id} className="flex items-center">
                  <input
                    type="radio"
                    name="endCapType"
                    value={option.id}
                    checked={(door.endCapType || 'auto') === option.id}
                    onChange={(e) => onChange({ endCapType: e.target.value })}
                    className="h-4 w-4 text-odc-600 focus:ring-odc-500 border-gray-300"
                  />
                  <span className="ml-2 text-sm text-gray-700">
                    {option.label}
                    <span className="text-xs text-gray-500 ml-1">— {option.desc}</span>
                  </span>
                </label>
              ))}
            </div>
          )
        })()}
      </div>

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

      {/* Measured weight — brands with no chart (AMARR and others) */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Measured Door Weight (lb)
        </label>
        <input
          type="number"
          min="0"
          step="0.1"
          value={door.doorWeight ?? ''}
          onChange={(e) => onChange({ doorWeight: e.target.value })}
          placeholder="Leave blank for charted models"
          aria-label="Measured door weight in pounds"
          className="w-full md:w-64 px-3 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-odc-500 focus:border-odc-500"
        />
        <p className="mt-1 text-xs text-gray-500">
          Required for a brand with no weight chart. A weighed door is balanced from this number instead of TX450.
        </p>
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
      </div>

      {/* Hardware Options */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Hardware Components
        </label>

        {/* Preset buttons — quick toggles for common order scopes */}
        <div className="flex gap-2 mb-3">
          <button
            type="button"
            onClick={() => onChange({
              hardware: { panels: true, tracks: true, springs: true, struts: true, hardwareKits: true, weatherStripping: true, bottomRetainer: true, shafts: true }
            })}
            className={`px-3 py-1.5 text-xs font-medium rounded-full border transition-all ${
              door.hardware.panels !== false && door.hardware.tracks !== false && door.hardware.springs !== false
                && door.hardware.hardwareKits !== false && door.hardware.shafts !== false
                ? 'border-odc-500 bg-blue-50 text-odc-700'
                : 'border-gray-300 text-gray-600 hover:border-gray-400'
            }`}
          >
            Complete Door
          </button>
          <button
            type="button"
            onClick={() => onChange({
              hardware: { panels: true, tracks: false, springs: false, struts: false, hardwareKits: false, weatherStripping: false, bottomRetainer: true, shafts: false }
            })}
            className={`px-3 py-1.5 text-xs font-medium rounded-full border transition-all ${
              door.hardware.panels !== false && door.hardware.tracks === false && door.hardware.springs === false
                ? 'border-odc-500 bg-blue-50 text-odc-700'
                : 'border-gray-300 text-gray-600 hover:border-gray-400'
            }`}
          >
            Door Face Only
          </button>
          <button
            type="button"
            onClick={() => onChange({
              hardware: { panels: false, tracks: true, springs: true, struts: true, hardwareKits: true, weatherStripping: true, bottomRetainer: true, shafts: true }
            })}
            className={`px-3 py-1.5 text-xs font-medium rounded-full border transition-all ${
              door.hardware.panels === false && door.hardware.tracks !== false && door.hardware.springs !== false
                ? 'border-odc-500 bg-blue-50 text-odc-700'
                : 'border-gray-300 text-gray-600 hover:border-gray-400'
            }`}
          >
            Hardware Only
          </button>
        </div>

        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          {hardwareOptions.map((option) => (
            <label key={option.id} className="flex items-start p-3 border rounded-lg cursor-pointer hover:bg-gray-50">
              <input
                type="checkbox"
                checked={door.hardware[option.id] !== false}
                onChange={(e) => onChange({
                  hardware: { ...door.hardware, [option.id]: e.target.checked }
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

      {/* Upgrades */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Upgrades
        </label>

        {/* Top Seal — commercial only (auto-included on big commercial doors) */}
        {door.doorType === 'commercial' && (() => {
          const widthInches = door.doorWidth || 0
          const heightInches = door.doorHeight || 0
          // 216" is 18'0". Automatic only when the door is wider than 18'
          // and at least 10' tall. 18' and narrower stay optional.
          // Keep in step with backend/app/services/top_seal_policy.py.
          const autoIncluded = widthInches > 216 && heightInches >= 120
          return (
            <label className={`flex items-start p-3 border rounded-lg ${autoIncluded ? 'bg-green-50 border-green-200' : 'cursor-pointer hover:bg-gray-50'}`}>
              <input
                type="checkbox"
                checked={autoIncluded || door.includeTopSeal}
                disabled={autoIncluded}
                onChange={(e) => onChange({ includeTopSeal: e.target.checked })}
                className="h-4 w-4 mt-0.5 text-odc-600 focus:ring-odc-500 border-gray-300 rounded"
              />
              <div className="ml-2">
                <span className="text-sm font-medium text-gray-700">Top Seal (Header Weatherstrip)</span>
                {autoIncluded ? (
                  <p className="text-xs text-green-600">Automatically included for commercial doors wider than 18' and at least 10' tall</p>
                ) : (
                  <p className="text-xs text-gray-500">Optional upgrade — adds rubber weatherstrip along the top of the door opening. Not added automatically at 18' wide or narrower.</p>
                )}
              </div>
            </label>
          )
        })()}

        {/* Pusher Springs — available on all door types (typical for high-lift) */}
        <label className="mt-2 flex items-start p-3 border rounded-lg cursor-pointer hover:bg-gray-50">
          <input
            type="checkbox"
            checked={!!door.includePusherSprings}
            onChange={(e) => onChange({ includePusherSprings: e.target.checked })}
            className="h-4 w-4 mt-0.5 text-odc-600 focus:ring-odc-500 border-gray-300 rounded"
          />
          <div className="ml-2">
            <span className="text-sm font-medium text-gray-700">Pusher Springs (LH + RH)</span>
            <p className="text-xs text-gray-500">
              Typical for high-lift configurations — adds TR13-00031-00 and TR13-00032-00
            </p>
          </div>
        </label>

        {/* Bumper Springs — available on all door types (typical for high-lift) */}
        <label className="mt-2 flex items-start p-3 border rounded-lg cursor-pointer hover:bg-gray-50">
          <input
            type="checkbox"
            checked={!!door.bumperSpring}
            onChange={(e) => onChange({ bumperSpring: e.target.checked })}
            className="h-4 w-4 mt-0.5 text-odc-600 focus:ring-odc-500 border-gray-300 rounded"
          />
          <div className="ml-2">
            <span className="text-sm font-medium text-gray-700">Bumper Springs (LH + RH)</span>
            <p className="text-xs text-gray-500">
              Typical for high-lift configurations — adds TR13-00029-00 and TR13-00030-00
            </p>
          </div>
        </label>
      </div>

      {/* Operator */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Door Operator
        </label>
        {isOverTenFeetTall && (
          <p className="text-xs text-amber-600 mb-2">Chain/belt rail operators are not available for doors over 10' tall.</p>
        )}
        {/* No Operator option */}
        <button
          onClick={() => onChange({ operator: 'NONE' })}
          className={`mb-3 w-full p-3 rounded-lg border-2 text-left transition-all ${
            door.operator === 'NONE' || !door.operator
              ? 'border-odc-500 bg-odc-50'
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
                      key={op.id}
                      onClick={() => !op.disabled && onChange({ operator: op.id, chainHoist: 'none' })}
                      disabled={op.disabled}
                      className={`p-3 rounded-lg border-2 text-left transition-all ${
                        op.disabled
                          ? 'border-gray-100 bg-gray-50 opacity-50 cursor-not-allowed'
                          : door.operator === op.id
                            ? 'border-odc-500 bg-odc-50'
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
                    selected ? 'border-odc-500 bg-odc-50' : 'border-gray-200 hover:border-gray-300'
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
                    selectedCount > 0 ? 'border-odc-500 bg-odc-50' : 'border-gray-200 hover:border-gray-300'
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
                              ? 'border-odc-500 bg-odc-50'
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

function collectQuoteExtras(partsData, priceEdits, freightAmountInput, loadedAdjustments) {
  const overrides = []
  for (const door of partsData?.parts_by_door || []) {
    for (const part of door.parts?.parts_list || []) {
      if (!part.part_number || part.part_number === 'FREIGHT') continue
      const typed = priceEdits?.[`${door.door_index}:${part.part_number}`]
      if (typed == null || typed === '') continue
      const price = Number(typed)
      if (!Number.isFinite(price)) continue
      if (part.unit_price != null && Math.abs(price - Number(part.unit_price)) <= 0.009) continue
      overrides.push({
        partNumber: part.part_number,
        unitPrice: price,
        doorIndex: door.door_index,
      })
    }
  }
  let freightAmount
  if (freightAmountInput !== '' && freightAmountInput != null) {
    const amount = Number(freightAmountInput)
    if (Number.isFinite(amount)) freightAmount = amount
  }
  return { linePriceOverrides: overrides, freightAmount, loadedAdjustments }
}

function money(amount) {
  if (amount == null || Number.isNaN(Number(amount))) return '—'
  return `$${Number(amount).toLocaleString('en-CA', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

function QuotePriceEditor({
  partsData, loadingParts, priceEdits, onPriceEdit, freightAmountInput, onFreightAmount,
  deliveryType, isHomeBuilder, seeCost, loadedAdjustments,
}) {
  const missingLoaded = []
  const loaded = loadedAdjustments?.linePrices || []
  for (const row of loaded) {
    if (!row.part_number) continue
    const stillThere = (partsData?.parts_by_door || []).some((door) =>
      (door.parts?.parts_list || []).some((part) => part.part_number === row.part_number)
    )
    if (!stillThere) missingLoaded.push(row)
  }
  const showFreight = deliveryType === 'delivery' && !isHomeBuilder
  const preview = partsData?.freight_preview
  const belowCost = []
  for (const door of partsData?.parts_by_door || []) {
    for (const part of door.parts?.parts_list || []) {
      const key = `${door.door_index}:${part.part_number}`
      const typed = priceEdits?.[key]
      const price = typed !== '' && typed != null ? Number(typed) : part.unit_price
      const cost = part.unit_cost
      if (price != null && cost != null && Number(price) + 0.001 < Number(cost)) {
        belowCost.push({ ...part, door_index: door.door_index, shown_price: price })
      } else if (part.below_cost && (typed === '' || typed == null)) {
        belowCost.push({ ...part, door_index: door.door_index, shown_price: part.unit_price })
      }
    }
  }

  return (
    <div className="bg-white border border-gray-200 rounded-lg p-4 space-y-4">
      <div>
        <h3 className="text-sm font-medium text-gray-900">Line prices</h3>
        <p className="text-xs text-gray-500 mt-1">
          Change a unit price before Generate Quote. Blank keeps the automatic Business Central price.
          Overrides are sent again when this quote is regenerated.
        </p>
      </div>
      {loadingParts && <p className="text-sm text-gray-500">Loading parts and prices…</p>}
      {!loadingParts && (partsData?.parts_by_door || []).map((door) => (
        <div key={door.door_index}>
          <h4 className="text-xs font-medium text-odc-700 mb-1">
            Door {door.door_index}: {door.door_description}
          </h4>
          <div className="overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-gray-500">
                  <th className="py-1 pr-3">Part</th>
                  <th className="py-1 pr-3">Description</th>
                  <th className="py-1 pr-3 text-right">Qty</th>
                  <th className="py-1 pr-3 text-right">Unit price</th>
                </tr>
              </thead>
              <tbody>
                {(door.parts?.parts_list || []).map((part, index) => {
                  const heldForReview = part.category === 'spring_warning'
                    || part.notes === 'spring_missing_bc_item'
                    || part.notes === 'weight_required'
                  if (heldForReview) {
                    return (
                      <tr key={`review-${door.door_index}-${index}`} className="bg-amber-50">
                        <td className="py-1 pr-3 text-xs font-medium text-amber-800">Review</td>
                        <td className="py-1 pr-3 text-amber-900" colSpan={2}>{part.description}</td>
                        <td className="py-1 text-right text-xs text-amber-800">Unpriced</td>
                      </tr>
                    )
                  }
                  if (!part.part_number || part.category === 'comment') return null
                  const key = `${door.door_index}:${part.part_number}`
                  const typed = priceEdits?.[key] ?? ''
                  const price = typed !== '' ? Number(typed) : part.unit_price
                  const under = price != null && part.unit_cost != null && Number(price) + 0.001 < Number(part.unit_cost)
                  return (
                    <tr key={key} className={under ? 'bg-amber-50' : ''}>
                      <td className="py-1 pr-3 font-mono text-xs">{part.part_number}</td>
                      <td className="py-1 pr-3 text-gray-700">{part.description}</td>
                      <td className="py-1 pr-3 text-right">{part.quantity}</td>
                      <td className="py-1 text-right">
                        <input
                          aria-label={`Unit price for ${part.part_number}`}
                          type="number"
                          min="0"
                          step="0.01"
                          value={typed}
                          placeholder={part.unit_price != null ? Number(part.unit_price).toFixed(2) : 'Auto'}
                          onChange={(event) => onPriceEdit(key, event.target.value)}
                          className="w-24 border border-gray-300 rounded px-2 py-1 text-right text-sm"
                        />
                        {under && (
                          <div className="text-xs text-amber-700 mt-0.5">
                            Below BC unit cost{seeCost && part.unit_cost != null ? ` (${money(part.unit_cost)})` : ''}
                          </div>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      ))}
      {belowCost.length > 0 && (
        <div className="bg-amber-50 border border-amber-200 rounded p-3 text-sm text-amber-800">
          {belowCost.length} line{belowCost.length === 1 ? '' : 's'} priced below BC unit cost.
        </div>
      )}
      {missingLoaded.length > 0 && (
        <div className="bg-amber-50 border border-amber-200 rounded p-3 text-sm text-amber-800">
          <p className="font-medium">These prices from {loadedAdjustments?.quoteNumber || 'the loaded quote'} are not on this configuration and will not be applied:</p>
          <ul className="mt-1 list-disc list-inside">
            {missingLoaded.map((row) => (
              <li key={`${row.door_index}-${row.part_number}`}>{row.part_number} was {money(row.unit_price)}</li>
            ))}
          </ul>
        </div>
      )}
      {showFreight && (
        <div className="border-t border-gray-200 pt-3">
          <label className="block text-sm font-medium text-gray-900" htmlFor="freight-amount">
            Freight (estimate)
          </label>
          <p className="text-xs text-gray-500 mt-1">
            One freight line for the whole order, at the bottom of the quote.
            {preview?.customer_override === 'waive'
              ? ' Freight is waived for this customer. Leave blank to keep it at $0.'
              : preview?.amount != null
                ? ` Calculated amount ${money(preview.amount)}.`
                : ' Leave blank to calculate it when the quote is generated.'}
            {seeCost && preview?.rate != null ? ` Rate ${preview.rate}%.` : ''}
          </p>
          <div className="mt-2 flex items-center gap-2">
            <span className="text-sm text-gray-500">$</span>
            <input
              id="freight-amount"
              aria-label="Freight amount"
              type="number"
              min="0"
              step="0.01"
              value={freightAmountInput}
              placeholder={preview?.amount != null ? Number(preview.amount).toFixed(2) : 'Calculate'}
              onChange={(event) => onFreightAmount(event.target.value)}
              className="w-32 border border-gray-300 rounded px-2 py-1 text-sm"
            />
          </div>
          <p className="mt-2 text-xs text-gray-500 italic">
            Freight is an estimate. If the actual shipping cost comes in higher, the difference will be added to the invoice.
          </p>
        </div>
      )}
    </div>
  )
}

function ReviewStep({ doors, config, onGenerateQuote, onForceGenerate, generateError, isGenerating, quoteResult, selectedCustomer, poNumber, onPoNumberChange, onAddDoor, deliveryType, onDeliveryTypeChange, installTown, onInstallTownChange, onStartNewQuote, loadedAdjustments }) {
  const { can } = useAuth()
  const seeSellingPrices = can('pricing.view')
  const seeCost = can('pricing.edit')
  const canOpenQuotes = can('quotes.view')
  const [partsData, setPartsData] = useState(null)
  const [loadingParts, setLoadingParts] = useState(false)
  const [showParts, setShowParts] = useState(false)
  const [calculations, setCalculations] = useState([])
  const [loadingCalcs, setLoadingCalcs] = useState(false)
  const [showCalcs, setShowCalcs] = useState(true)
  const [showReviewPanel, setShowReviewPanel] = useState(false)
  const [freightConfig, setFreightConfig] = useState(null)
  const [downloadingPdf, setDownloadingPdf] = useState(false)
  const [priceEdits, setPriceEdits] = useState({})
  const [freightAmountInput, setFreightAmountInput] = useState('')
  const dimensionErrors = collectDoorsDimensionErrors(doors, config)

  const handleDownloadPdf = async () => {
    const sq = quoteResult?.data?.bc_quote_number
    if (!sq) return
    setDownloadingPdf(true)
    try {
      const response = await adminQuotesApi.downloadPdfByNumber(sq)
      const url = window.URL.createObjectURL(new Blob([response.data], { type: 'application/pdf' }))
      const link = document.createElement('a')
      link.href = url
      link.setAttribute('download', `Quote_${sq}.pdf`)
      document.body.appendChild(link)
      link.click()
      link.remove()
      window.URL.revokeObjectURL(url)
    } catch (err) {
      alert(err?.response?.data?.detail || 'Failed to download quote PDF')
    } finally {
      setDownloadingPdf(false)
    }
  }

  // Freight rate percentages are cost settings. Selling-price users still see the freight amount on the quote.
  useEffect(() => {
    if (!seeCost) return
    settingsApi.getFreightConfig()
      .then(res => setFreightConfig(res.data?.data?.config || null))
      .catch(() => {})
  }, [seeCost])

  // Fetch part numbers and calculations when component mounts or doors change
  useEffect(() => {
    async function fetchData() {
      if (!doors.length || !doors[0].doorSeries) return

      setLoadingParts(true)
      setLoadingCalcs(true)

      // Fetch parts
      try {
        const request = {
          doors: doors.map(door => ({
            doorType: door.doorType,
            doorSeries: door.doorSeries,
            doorWidth: door.doorWidth,
            doorHeight: door.doorHeight,
            doorCount: door.doorCount,
            panelColor: door.panelColor,
            panelDesign: door.panelDesign,
            // Window configuration
            hasWindows: door.hasWindows || false,
            windowPositions: door.windowPositions || [],
            windowSize: door.windowSize || 'long',
            glassPaneType: door.glassPaneType,
            glassColor: door.glassColor,
            hasInserts: door.hasInserts || false,
            windowInsert: door.doorType === 'commercial'
              ? (door.windowInsert || null)
              : (door.hasInserts && door.windowInsert !== 'NONE' ? door.windowInsert : null),
            windowSection: door.windowSection,
            // Gate per-panel window config on hasWindows so a stale windowPanels
            // can't credit a section out of the panel count with no glass line.
            windowQty: door.hasWindows ? (door.windowQty || 0) : 0,
            windowPanels: door.hasWindows ? (door.windowPanels || undefined) : undefined,
            windowFrameColor: door.windowFrameColor || (door.doorType === 'commercial' ? 'BLACK' : 'MATCH'),
            glazingType: door.glazingType !== 'NONE' ? door.glazingType : null,
            glassPocketsPerSection: door.glassPocketsPerSection || null,
            trackRadius: door.trackRadius,
            trackThickness: door.trackThickness,
            liftType: door.liftType,
            highLiftInches: door.liftType === 'high_lift' ? door.highLiftInches : null,
            lhrMount: door.liftType === 'low_headroom' ? (door.lhrMount || 'front') : undefined,
            endCapType: door.endCapType || 'auto',
            hardware: door.hardware,
            operator: door.operator !== 'NONE' ? door.operator : null,
            operatorAccessories: (door.operatorAccessories || []).length > 0 ? door.operatorAccessories : undefined,
        chainHoist: door.chainHoist && door.chainHoist !== 'none' ? door.chainHoist : undefined,
            includeTopSeal: door.includeTopSeal || false,
            astragalSize: door.astragalSize || '3',
            doorWeight: door.doorWeight === '' || door.doorWeight == null ? null : Number(door.doorWeight),
        includePusherSprings: door.includePusherSprings || false,
          })),
          customerId: selectedCustomer?.bc_customer_id || null,
          deliveryType,
        }
        const response = await doorConfigApi.getPartsForQuote(request)
        if (response.data.success) {
          setPartsData(response.data.data)
        }
      } catch (error) {
        console.error('Error fetching parts:', error)
      } finally {
        setLoadingParts(false)
      }

      // Fetch calculations for each door
      try {
        const calcPromises = doors
          .filter(door => door.doorSeries && door.doorWidth && door.doorHeight)
          .map(async (door) => {
            const calcRequest = {
              doorModel: door.doorSeries,
              widthFeet: Math.floor(door.doorWidth / 12),
              widthInches: door.doorWidth % 12,
              heightFeet: Math.floor(door.doorHeight / 12),
              heightInches: door.doorHeight % 12,
              liftType: door.liftType === 'low_headroom' ? 'low_headroom'
                : door.liftType === 'high_lift' ? 'high_lift'
                : door.liftType === 'vertical' ? 'vertical'
                : door.trackRadius === '12' ? 'standard_12' : 'standard_15',
              trackSize: parseInt(door.trackThickness),
              windowType: door.windowInsert !== 'NONE' ? '24x12' : null,
              windowQty: door.windowInsert !== 'NONE' ? 1 : 0,
              doubleEndCaps: false,
              heavyDutyHinges: false,
              targetCycles: door.targetCycles || 10000,
              doorWeight: door.doorWeight === '' || door.doorWeight == null ? null : Number(door.doorWeight),
              shaftType: door.shaftType || 'auto',
              highLiftInches: door.liftType === 'high_lift' ? door.highLiftInches : null,
              doorType: door.doorType || 'commercial',
              glazingType: door.glazingType || null,
              glassPaneType: door.glassPaneType || null,
              includeTopSeal: door.includeTopSeal || false,
            }
            const response = await doorConfigApi.calculateDoor(calcRequest)
            return {
              door: door,
              calculation: response.data.success ? response.data.data : null
            }
          })

        const results = await Promise.all(calcPromises)
        setCalculations(results)
      } catch (error) {
        console.error('Error fetching calculations:', error)
      } finally {
        setLoadingCalcs(false)
      }
    }
    fetchData()
  }, [doors, selectedCustomer?.bc_customer_id, deliveryType])

  useEffect(() => {
    const next = {}
    const loaded = loadedAdjustments?.linePrices || []
    for (const door of partsData?.parts_by_door || []) {
      for (const part of door.parts?.parts_list || []) {
        if (!part.part_number || part.part_number === 'FREIGHT') continue
        const match = loaded.find((row) =>
          row.part_number === part.part_number
          && (row.door_index == null || row.door_index === door.door_index)
        )
        if (!match || match.unit_price == null) continue
        const auto = part.unit_price
        if (auto == null || Math.abs(Number(match.unit_price) - Number(auto)) > 0.009) {
          next[`${door.door_index}:${part.part_number}`] = Number(match.unit_price).toFixed(2)
        }
      }
    }
    setPriceEdits(next)
    if (loadedAdjustments?.freightAmount != null) {
      setFreightAmountInput(Number(loadedAdjustments.freightAmount).toFixed(2))
    } else {
      setFreightAmountInput('')
    }
  }, [partsData, loadedAdjustments])

  function getSeriesName(doorType, seriesId) {
    const series = config?.doorSeries[doorType]?.find(s => s.id === seriesId)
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
      'TX760': 'COMMERCIAL',
      'AL976': 'AL976',
      'SWD': 'AL976',
    }
    const colorKey = colorMap[seriesId] || 'KANATA'
    const color = config?.colors[colorKey]?.find(c => c.id === colorId)
    return color?.name || colorId
  }

  return (
    <div className="space-y-6">
      <div className="flex justify-end">
        <button
          onClick={onAddDoor}
          className="inline-flex items-center px-4 py-2 border border-green-300 shadow-sm text-sm font-medium rounded-md text-green-700 bg-white hover:bg-green-50"
        >
          + Add Another Door
        </button>
      </div>
      <div className="bg-gray-50 rounded-lg p-4">
        <h3 className="font-medium text-gray-900 mb-4">Configuration Summary</h3>

        {doors.map((door, index) => (
          <div key={index} className="mb-6 last:mb-0">
            <h4 className="text-sm font-medium text-odc-600 mb-2">
              Door {index + 1} {door.doorCount > 1 && `(Qty: ${door.doorCount})`}
            </h4>
            <div className="grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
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
                  {Math.floor(door.doorWidth / 12)}'{door.doorWidth % 12}" × {Math.floor(door.doorHeight / 12)}'{door.doorHeight % 12}"
                </span>
              </div>
              <div>
                <span className="text-gray-500">Color:</span>
                <span className="ml-2 text-gray-900">{getColorName(door.doorSeries, door.panelColor)}</span>
              </div>
              <div>
                <span className="text-gray-500">Design:</span>
                <span className="ml-2 text-gray-900">{door.panelDesign}</span>
              </div>
              <div>
                <span className="text-gray-500">Windows:</span>
                <span className="ml-2 text-gray-900">
                  {door.hasWindows && door.windowPositions?.length > 0
                    ? `${door.windowPositions.length} window${door.windowPositions.length > 1 ? 's' : ''}`
                    : 'No'}
                </span>
              </div>
              {door.hasWindows && (
                <>
                  <div>
                    <span className="text-gray-500">Glass:</span>
                    <span className="ml-2 text-gray-900">
                      {door.glassPaneType === 'INSULATED' ? 'Insulated' : 'Single'}, {door.glassColor || 'Clear'}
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
          </div>
        ))}
      </div>

      {/* Door Calculations Section */}
      {calculations.length > 0 && (
        <div className="bg-white border border-gray-200 rounded-lg">
          <button
            onClick={() => setShowCalcs(!showCalcs)}
            className="w-full px-4 py-3 flex items-center justify-between text-left hover:bg-gray-50"
          >
            <div className="flex items-center">
              <svg className="h-5 w-5 text-gray-500 mr-2" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 7h6m0 10v-3m-3 3h.01M9 17h.01M9 14h.01M12 14h.01M15 11h.01M12 11h.01M9 11h.01M7 21h10a2 2 0 002-2V5a2 2 0 00-2-2H7a2 2 0 00-2 2v14a2 2 0 002 2z" />
              </svg>
              <span className="font-medium text-gray-900">Door Specifications</span>
              <span className="ml-2 text-sm text-gray-500">
                (Weight, Springs, Drums, Hardware)
              </span>
            </div>
            <svg
              className={`h-5 w-5 text-gray-500 transform transition-transform ${showCalcs ? 'rotate-180' : ''}`}
              fill="none"
              viewBox="0 0 24 24"
              stroke="currentColor"
            >
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
            </svg>
          </button>

          {showCalcs && (
            <div className="px-4 pb-4 border-t border-gray-200">
              {loadingCalcs ? (
                <div className="py-4 text-center text-gray-500">Calculating specifications...</div>
              ) : (
                <div className="mt-4 space-y-6">
                  {calculations.map((item, idx) => (
                    <div key={idx} className="bg-gray-50 rounded-lg p-4">
                      <h4 className="font-medium text-odc-600 mb-3">
                        {item.door.doorSeries} - {Math.floor(item.door.doorWidth / 12)}' x {Math.floor(item.door.doorHeight / 12)}'
                      </h4>

                      {item.calculation && (
                        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                          {/* Weight Summary */}
                          <div className="bg-white rounded-lg p-3 shadow-sm">
                            <h5 className="text-sm font-medium text-gray-700 mb-2">Weight Breakdown</h5>
                            <div className="space-y-1 text-sm">
                              <div className="flex justify-between">
                                <span className="text-gray-500">Steel:</span>
                                <span className="font-medium">{item.calculation.weight?.steel_lbs?.toFixed(1)} lbs</span>
                              </div>
                              <div className="flex justify-between">
                                <span className="text-gray-500">Hardware:</span>
                                <span className="font-medium">{item.calculation.weight?.hardware_lbs?.toFixed(1)} lbs</span>
                              </div>
                              {item.calculation.weight?.strut_lbs > 0 && (
                                <div className="flex justify-between">
                                  <span className="text-gray-500">
                                    Struts{item.calculation.hardware?.z_strut_lengths ? ' (Z)' : ''}:
                                  </span>
                                  <span className="font-medium">{item.calculation.weight?.strut_lbs?.toFixed(1)} lbs</span>
                                </div>
                              )}
                              {item.calculation.weight?.glazing_lbs > 0 && (
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Glazing:</span>
                                  <span className="font-medium">{item.calculation.weight?.glazing_lbs?.toFixed(1)} lbs</span>
                                </div>
                              )}
                              <div className="flex justify-between border-t pt-1 mt-1">
                                <span className="text-gray-700 font-medium">Total:</span>
                                <span className="font-bold text-odc-600">{item.calculation.weight?.total_lbs?.toFixed(1)} lbs</span>
                              </div>
                              {item.calculation.hardware?.z_strut_lengths && (
                                <div className="mt-2 pt-2 border-t border-dashed text-xs text-gray-500">
                                  Z Strut: {item.calculation.hardware.z_strut_lengths.map(l => `${l/12}'`).join(' + ')} per strut
                                </div>
                              )}
                            </div>
                          </div>

                          {/* Panel Configuration */}
                          <div className="bg-white rounded-lg p-3 shadow-sm">
                            <h5 className="text-sm font-medium text-gray-700 mb-2">Panel Configuration</h5>
                            <div className="space-y-1 text-sm">
                              <div className="flex justify-between">
                                <span className="text-gray-500">Total Sections:</span>
                                <span className="font-medium">{item.calculation.panels?.total_sections}</span>
                              </div>
                              <div className="flex justify-between">
                                <span className="text-gray-500">21" Sections:</span>
                                <span className="font-medium">{item.calculation.panels?.sections_21_inch}</span>
                              </div>
                              <div className="flex justify-between">
                                <span className="text-gray-500">24" Sections:</span>
                                <span className="font-medium">{item.calculation.panels?.sections_24_inch}</span>
                              </div>
                              <div className="flex justify-between">
                                <span className="text-gray-500">Gauge:</span>
                                <span className="font-medium">{item.calculation.panels?.gauge}ga</span>
                              </div>
                            </div>
                          </div>

                          {/* Springs */}
                          {item.calculation.springs && (
                            <div className="bg-white rounded-lg p-3 shadow-sm">
                              <h5 className="text-sm font-medium text-gray-700 mb-2">
                                Spring Specifications
                                {item.calculation.springs.is_duplex && (
                                  <span className="ml-2 inline-flex items-center px-2 py-0.5 rounded text-xs font-medium bg-purple-100 text-purple-800">
                                    DUPLEX
                                  </span>
                                )}
                              </h5>
                              <div className="space-y-1 text-sm">
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Total Springs:</span>
                                  <span className="font-medium">
                                    {item.calculation.springs.quantity}
                                    {item.calculation.springs.is_duplex && (
                                      <span className="text-gray-400 text-xs ml-1">
                                        ({item.calculation.springs.duplex_pairs} duplex pairs)
                                      </span>
                                    )}
                                  </span>
                                </div>
                                {item.calculation.springs.is_duplex ? (
                                  <>
                                    <div className="mt-2 pt-2 border-t border-gray-100">
                                      <span className="text-xs font-medium text-gray-600">Outer Spring (6" coil):</span>
                                    </div>
                                    <div className="flex justify-between pl-2">
                                      <span className="text-gray-500">Wire:</span>
                                      <span className="font-medium">{item.calculation.springs.wire_diameter}"</span>
                                    </div>
                                    <div className="flex justify-between pl-2">
                                      <span className="text-gray-500">Length:</span>
                                      <span className="font-medium">{item.calculation.springs.length}"</span>
                                    </div>
                                    <div className="mt-1 pt-1 border-t border-gray-100">
                                      <span className="text-xs font-medium text-gray-600">Inner Spring (3-3/4" coil):</span>
                                    </div>
                                    <div className="flex justify-between pl-2">
                                      <span className="text-gray-500">Wire:</span>
                                      <span className="font-medium">{item.calculation.springs.inner_wire_diameter}"</span>
                                    </div>
                                    <div className="flex justify-between pl-2">
                                      <span className="text-gray-500">Length:</span>
                                      <span className="font-medium">{item.calculation.springs.inner_length}"</span>
                                    </div>
                                  </>
                                ) : (
                                  <>
                                    <div className="flex justify-between">
                                      <span className="text-gray-500">Coil Diameter:</span>
                                      <span className="font-medium">{item.calculation.springs.coil_diameter}"</span>
                                    </div>
                                    <div className="flex justify-between">
                                      <span className="text-gray-500">Wire Diameter:</span>
                                      <span className="font-medium">{item.calculation.springs.wire_diameter}"</span>
                                    </div>
                                    <div className="flex justify-between">
                                      <span className="text-gray-500">Length:</span>
                                      <span className="font-medium">{item.calculation.springs.length}"</span>
                                    </div>
                                  </>
                                )}
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Est. cycles:</span>
                                  <span className="font-medium">
                                    {item.calculation.springs.estimated_cycles
                                      ? `~${Number(item.calculation.springs.estimated_cycles).toLocaleString()}`
                                      : '—'}
                                  </span>
                                </div>
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Rated:</span>
                                  <span className="font-medium">{item.calculation.springs.cycles?.toLocaleString()}</span>
                                </div>
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Turns:</span>
                                  <span className="font-medium">{item.calculation.springs.turns}</span>
                                </div>
                                {item.calculation.springs.ippt != null && (
                                  <div className="flex justify-between">
                                    <span className="text-gray-500">IPPT:</span>
                                    <span className="font-medium">{item.calculation.springs.ippt}</span>
                                  </div>
                                )}
                                {item.calculation.springs.wire_lb != null && (
                                  <div className="flex justify-between">
                                    <span className="text-gray-500">Wire:</span>
                                    <span className="font-medium">{item.calculation.springs.wire_lb} lb</span>
                                  </div>
                                )}
                              </div>
                              {item.calculation.springs.options?.length > 0 && (
                                <div className="mt-2 pt-2 border-t border-gray-100 space-y-1">
                                  <span className="text-xs font-medium text-gray-600">Top options</span>
                                  {item.calculation.springs.options.slice(0, 3).map((opt, idx) => (
                                    <div key={idx} className="text-xs text-gray-600 flex justify-between gap-2">
                                      <span>
                                        {idx + 1}. {opt.quantity}× .{Math.round((opt.wire_diameter || 0) * 1000)} × {opt.coil_diameter}"
                                      </span>
                                      <span className="font-mono text-right">
                                        IPPT {opt.ippt ?? '—'} · {opt.turns} turns · {opt.estimated_cycles ? `~${Number(opt.estimated_cycles).toLocaleString()} cycles` : (opt.cycles || 0).toLocaleString()} · {opt.wire_lb} lb
                                        {opt.portal_price != null ? ` · $${Number(opt.portal_price).toFixed(2)}` : ' · unpriced'}
                                      </span>
                                    </div>
                                  ))}
                                </div>
                              )}
                            </div>
                          )}

                          {/* Drum */}
                          {item.calculation.drum && (
                            <div className="bg-white rounded-lg p-3 shadow-sm">
                              <h5 className="text-sm font-medium text-gray-700 mb-2">Drum & Cable</h5>
                              <div className="space-y-1 text-sm">
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Drum Model:</span>
                                  <span className="font-medium font-mono">{item.calculation.drum.model}</span>
                                </div>
                                {item.calculation.drum.reason && (
                                  <p className="text-xs text-gray-500 pt-1">{item.calculation.drum.reason}</p>
                                )}
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Offset:</span>
                                  <span className="font-medium">{item.calculation.drum.offset}"</span>
                                </div>
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Cable Diameter:</span>
                                  <span className="font-medium">{item.calculation.drum.cable_diameter}"</span>
                                </div>
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Cable Length:</span>
                                  <span className="font-medium">{item.calculation.drum.cable_length}"</span>
                                </div>
                              </div>
                            </div>
                          )}

                          {/* Shaft */}
                          {item.calculation.shaft && (
                            <div className="bg-white rounded-lg p-3 shadow-sm">
                              <h5 className="text-sm font-medium text-gray-700 mb-2">Shaft Configuration</h5>
                              <div className="space-y-1 text-sm">
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Diameter:</span>
                                  <span className="font-medium">{item.calculation.shaft.diameter}"</span>
                                </div>
                                {item.calculation.shaft.operator_length && item.calculation.shaft.operator_length !== item.calculation.shaft.length_each ? (
                                  <>
                                    <div className="flex justify-between">
                                      <span className="text-gray-500">Standard shaft{item.calculation.shaft.pieces > 2 ? ` (×${item.calculation.shaft.pieces - 1})` : ''}:</span>
                                      <span className="font-medium">{item.calculation.shaft.length_each}"</span>
                                    </div>
                                    <div className="flex justify-between">
                                      <span className="text-gray-500">Operator shaft:</span>
                                      <span className="font-medium">{item.calculation.shaft.operator_length}"</span>
                                    </div>
                                  </>
                                ) : (
                                  <div className="flex justify-between">
                                    <span className="text-gray-500">Length (each):</span>
                                    <span className="font-medium">{item.calculation.shaft.length_each}"</span>
                                  </div>
                                )}
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Pieces:</span>
                                  <span className="font-medium">{item.calculation.shaft.pieces}</span>
                                </div>
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Couplers:</span>
                                  <span className="font-medium">{item.calculation.shaft.couplers}</span>
                                </div>
                              </div>
                            </div>
                          )}

                          {/* Track */}
                          {item.calculation.track && (
                            <div className="bg-white rounded-lg p-3 shadow-sm">
                              <h5 className="text-sm font-medium text-gray-700 mb-2">Track Configuration</h5>
                              <div className="space-y-1 text-sm">
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Size:</span>
                                  <span className="font-medium">{item.calculation.track.size_inches}"</span>
                                </div>
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Radius:</span>
                                  <span className="font-medium">{item.calculation.track.radius}"</span>
                                </div>
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Vertical Length:</span>
                                  <span className="font-medium">{item.calculation.track.vertical_length}"</span>
                                </div>
                                <div className="flex justify-between">
                                  <span className="text-gray-500">Horizontal Length:</span>
                                  <span className="font-medium">{item.calculation.track.horizontal_length}"</span>
                                </div>
                              </div>
                            </div>
                          )}
                        </div>
                      )}

                      {item.calculation?.warnings?.length > 0 && (
                        <div className="mt-3 bg-yellow-50 border border-yellow-200 rounded p-2">
                          <p className="text-xs text-yellow-700">
                            {item.calculation.warnings.join(', ')}
                          </p>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Part Numbers Section */}
      <div className="bg-white border border-gray-200 rounded-lg">
        <button
          onClick={() => setShowParts(!showParts)}
          className="w-full px-4 py-3 flex items-center justify-between text-left hover:bg-gray-50"
        >
          <div className="flex items-center">
            <svg className="h-5 w-5 text-gray-500 mr-2" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2" />
            </svg>
            <span className="font-medium text-gray-900">BC Part Numbers</span>
            {partsData && (
              <span className="ml-2 text-sm text-gray-500">
                ({partsData.total_unique_parts} parts)
              </span>
            )}
          </div>
          <svg
            className={`h-5 w-5 text-gray-500 transform transition-transform ${showParts ? 'rotate-180' : ''}`}
            fill="none"
            viewBox="0 0 24 24"
            stroke="currentColor"
          >
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
          </svg>
        </button>

        {showParts && (
          <div className="px-4 pb-4 border-t border-gray-200">
            {loadingParts ? (
              <div className="py-4 text-center text-gray-500">Loading part numbers...</div>
            ) : partsData ? (
              <div className="mt-4 space-y-4">
                {/* Consolidated Parts List */}
                <div>
                  <h4 className="text-sm font-medium text-gray-700 mb-2">Consolidated Parts List</h4>
                  <div className="bg-gray-50 rounded-lg overflow-hidden">
                    <table className="min-w-full divide-y divide-gray-200">
                      <thead className="bg-gray-100">
                        <tr>
                          <th className="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase">Part #</th>
                          <th className="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase">Description</th>
                          <th className="px-3 py-2 text-center text-xs font-medium text-gray-500 uppercase">Qty</th>
                          <th className="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase">Category</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-gray-200">
                        {partsData.consolidated_parts?.map((part, idx) => (
                          <tr key={idx} className="hover:bg-gray-100">
                            <td className="px-3 py-2 text-sm font-mono text-odc-600">{part.part_number}</td>
                            <td className="px-3 py-2 text-sm text-gray-900">{part.description}</td>
                            <td className="px-3 py-2 text-sm text-center text-gray-700">{part.quantity}</td>
                            <td className="px-3 py-2 text-sm text-gray-500 capitalize">{part.category}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>

                {/* Parts by Door (collapsible) */}
                {partsData.parts_by_door?.length > 1 && (
                  <details className="mt-4">
                    <summary className="text-sm font-medium text-gray-700 cursor-pointer hover:text-odc-600">
                      View parts by door
                    </summary>
                    <div className="mt-2 space-y-3">
                      {partsData.parts_by_door.map((doorParts, idx) => (
                        <div key={idx} className="bg-gray-50 rounded p-3">
                          <h5 className="text-sm font-medium text-odc-600 mb-2">
                            Door {doorParts.door_index}: {doorParts.door_description}
                          </h5>
                          <ul className="text-xs space-y-1">
                            {doorParts.parts?.parts_list?.map((part, pIdx) => (
                              <li key={pIdx} className="flex justify-between">
                                <span className="font-mono">{part.part_number}</span>
                                <span className="text-gray-500">x{part.quantity}</span>
                              </li>
                            ))}
                          </ul>
                        </div>
                      ))}
                    </div>
                  </details>
                )}

                <p className="text-xs text-gray-400 mt-2">
                  Part numbers are generated based on configuration rules. Verify with BC catalog before ordering.
                </p>
              </div>
            ) : (
              <div className="py-4 text-center text-gray-500">
                Complete the configuration to see part numbers
              </div>
            )}
          </div>
        )}
      </div>

      {/* PO / Reference Number */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-1">
          PO / Reference Number (optional)
        </label>
        <input
          type="text"
          value={poNumber || ''}
          onChange={(e) => onPoNumberChange(e.target.value)}
          placeholder="e.g., PO-12345"
          className="w-full md:w-64 border border-gray-300 rounded-md shadow-sm px-3 py-2 focus:ring-odc-500 focus:border-odc-500"
        />
      </div>

      {/* Delivery Type */}
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-2">
          Delivery Method
        </label>
        <div className="flex items-center space-x-6">
          <label className="flex items-center cursor-pointer">
            <input
              type="radio"
              name="deliveryType"
              value="delivery"
              checked={deliveryType === 'delivery'}
              onChange={() => onDeliveryTypeChange('delivery')}
              className="h-4 w-4 text-odc-600 focus:ring-odc-500 border-gray-300"
            />
            <span className="ml-2 text-sm text-gray-700">Delivery</span>
          </label>
          <label className="flex items-center cursor-pointer">
            <input
              type="radio"
              name="deliveryType"
              value="pickup"
              checked={deliveryType === 'pickup'}
              onChange={() => onDeliveryTypeChange('pickup')}
              className="h-4 w-4 text-odc-600 focus:ring-odc-500 border-gray-300"
            />
            <span className="ml-2 text-sm text-gray-700">Pickup</span>
          </label>
        </div>
        {deliveryType === 'delivery' && selectedCustomer?.freight_override === 'waive' && (
          <p className="mt-1 text-xs text-green-700">
            Freight is waived for {selectedCustomer.company_name}. Quotes for this customer have no freight charge.
          </p>
        )}
        {deliveryType === 'delivery' && selectedCustomer?.freight_override === 'percent' && (
          <p className="mt-1 text-xs text-gray-600">
            Freight for {selectedCustomer.company_name} is {selectedCustomer.freight_percent}%.
          </p>
        )}
        {deliveryType === 'delivery' && freightConfig && selectedCustomer?.freight_override !== 'waive' && selectedCustomer?.freight_override !== 'percent' && (
          <p className="mt-1 text-xs text-gray-500">
            Freight: {freightConfig.default_rate}% default
            {freightConfig.province_overrides && Object.keys(freightConfig.province_overrides).length > 0 && (
              <span> ({Object.entries(freightConfig.province_overrides).map(([prov, rate]) => `${prov}: ${rate}%`).join(', ')})</span>
            )}
          </p>
        )}
        {deliveryType === 'pickup' && (
          <p className="mt-1 text-xs text-gray-500">No freight charges for pickup orders</p>
        )}
      </div>

      {/* Install town — home-builder accounts get an installation line (no
          freight); the town sets the crew travel distance from Medicine Hat. */}
      {selectedCustomer?.is_home_builder && (
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">
            Install Town <span className="font-normal text-gray-400">(builder install — job site)</span>
          </label>
          <input
            type="text"
            value={installTown || ''}
            onChange={(e) => onInstallTownChange(e.target.value)}
            placeholder="e.g. Regina, SK"
            className="w-full max-w-md px-3 py-2 border border-gray-300 rounded-md text-sm focus:ring-odc-500 focus:border-odc-500"
          />
          <p className="mt-1 text-xs text-gray-500">
            {selectedCustomer.company_name} is a builder — an installation line is added and freight is skipped. Leave blank to price install without travel.
          </p>
        </div>
      )}

      <FreightEstimatePanel doors={doors} />

      {seeCost && (
        <QuotePriceEditor
          partsData={partsData}
          loadingParts={loadingParts}
          priceEdits={priceEdits}
          onPriceEdit={(key, value) => setPriceEdits((prev) => ({ ...prev, [key]: value }))}
          freightAmountInput={freightAmountInput}
          onFreightAmount={setFreightAmountInput}
          deliveryType={deliveryType}
          isHomeBuilder={!!selectedCustomer?.is_home_builder}
          seeCost={seeCost}
          loadedAdjustments={loadedAdjustments}
        />
      )}

      {/* Generate Quote Button */}
      {dimensionErrors.length > 0 && (
        <div className="bg-red-50 border border-red-200 rounded-lg p-3">
          {dimensionErrors.map((msg) => (
            <p key={msg} className="text-sm text-red-700">{msg}</p>
          ))}
        </div>
      )}
      <button
        onClick={() => onGenerateQuote(seeCost ? collectQuoteExtras(partsData, priceEdits, freightAmountInput, loadedAdjustments) : undefined)}
        disabled={isGenerating || !selectedCustomer || dimensionErrors.length > 0}
        className="w-full inline-flex justify-center items-center px-6 py-3 border border-transparent text-base font-medium rounded-md shadow-sm text-white bg-odc-600 hover:bg-odc-700 disabled:opacity-50 disabled:cursor-not-allowed"
      >
        {isGenerating ? (
          <>
            <svg className="animate-spin -ml-1 mr-3 h-5 w-5 text-white" fill="none" viewBox="0 0 24 24">
              <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"></circle>
              <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
            </svg>
            Generating Quote...
          </>
        ) : selectedCustomer ? (
          `Generate Quote for ${selectedCustomer.company_name}`
        ) : (
          'Select a customer to generate quote'
        )}
      </button>

      {/* Generation failed — offer "Generate anyway" (not for invalid Craft sizes) */}
      {generateError && !isGenerating && dimensionErrors.length === 0 && (
        <div className="bg-red-50 border border-red-200 rounded-lg p-4 space-y-3">
          <div className="flex items-start">
            <svg className="h-5 w-5 text-red-400 mr-2 mt-0.5 flex-shrink-0" fill="currentColor" viewBox="0 0 20 20">
              <path fillRule="evenodd" d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zM8.707 7.293a1 1 0 00-1.414 1.414L8.586 10l-1.293 1.293a1 1 0 101.414 1.414L10 11.414l1.293 1.293a1 1 0 001.414-1.414L11.414 10l1.293-1.293a1 1 0 00-1.414-1.414L10 8.586 8.707 7.293z" clipRule="evenodd" />
            </svg>
            <p className="text-sm text-red-800">{generateError}</p>
          </div>
          <button
            onClick={() => onForceGenerate(seeCost ? collectQuoteExtras(partsData, priceEdits, freightAmountInput, loadedAdjustments) : undefined)}
            className="w-full inline-flex justify-center items-center px-4 py-2 border border-red-300 text-sm font-medium rounded-md text-red-800 bg-white hover:bg-red-100"
          >
            Generate anyway — flag unresolved parts as comments in BC
          </button>
          <p className="text-xs text-red-600">
            A section/panel that can't be matched to a stocked BC part will be added as a
            <span className="font-medium"> MANUAL ENTRY REQUIRED</span> comment line for the office to
            finish by hand. Every other line is quoted and priced normally. This does not override
            unstocked colour/stamp combos.
          </p>
        </div>
      )}

      {/* Quote Result */}
      {quoteResult && quoteResult.success && (
        <div className="bg-green-50 border border-green-200 rounded-lg p-4">
          <div className="flex items-center">
            <svg className="h-5 w-5 text-green-400 mr-2" fill="currentColor" viewBox="0 0 20 20">
              <path fillRule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zm3.707-9.293a1 1 0 00-1.414-1.414L9 10.586 7.707 9.293a1 1 0 00-1.414 1.414l2 2a1 1 0 001.414 0l4-4z" clipRule="evenodd" />
            </svg>
            <span className="text-green-800 font-medium">Quote Generated Successfully!</span>
          </div>
          {quoteResult.data && (
            <div className="mt-3 space-y-2">
              <p className="text-sm text-green-700">
                <span className="font-medium">BC Quote #:</span> {quoteResult.data.bc_quote_number}
              </p>
              {quoteResult.data.creator_tag && (
                <p className="text-sm text-green-700">
                  <span className="font-medium">Creator:</span>{' '}
                  <span className="font-mono">{quoteResult.data.creator_tag}</span>
                  {quoteResult.data.created_by_email ? ` (${quoteResult.data.created_by_email})` : ''}
                </p>
              )}
              <p className="text-sm text-green-700">
                <span className="font-medium">Lines Added:</span> {quoteResult.data.lines_added} items
              </p>
              {seeSellingPrices && quoteResult.data.pricing && (
                <div className="mt-3 pt-3 border-t border-green-200">
                  <div className="grid grid-cols-2 gap-2 text-sm">
                    <span className="text-green-600">Subtotal:</span>
                    <span className="text-right font-medium">${quoteResult.data.pricing.subtotal?.toLocaleString('en-CA', { minimumFractionDigits: 2 })}</span>
                    {quoteResult.data.freight && !quoteResult.data.freight.skip && (
                      <>
                        <span className="text-green-600">{quoteResult.data.freight.description}:</span>
                        <span className="text-right font-medium">${quoteResult.data.freight.amount?.toLocaleString('en-CA', { minimumFractionDigits: 2 })}</span>
                        <span className="col-span-2 text-xs text-gray-400 italic">Freight is an estimate. If the actual shipping cost comes in higher, the difference will be added to the invoice.</span>
                      </>
                    )}
                    {quoteResult.data.freight?.skip && (
                      <>
                        <span className="text-green-600">Freight:</span>
                        <span className="text-right font-medium text-green-500">
                          {String(quoteResult.data.freight.description || '').toLowerCase().startsWith('pickup')
                            ? 'Pickup - $0.00'
                            : 'Waived - $0.00'}
                        </span>
                      </>
                    )}
                    <span className="text-green-600">Tax (GST):</span>
                    <span className="text-right font-medium">${quoteResult.data.pricing.tax?.toLocaleString('en-CA', { minimumFractionDigits: 2 })}</span>
                    {(quoteResult.data.below_cost_warnings || []).length > 0 && (
                      <div className="col-span-2 bg-amber-50 border border-amber-200 rounded p-2 text-xs text-amber-800">
                        {(quoteResult.data.below_cost_warnings || []).map((warning) => (
                          <p key={`${warning.part_number}-${warning.unit_price}`}>{warning.message}</p>
                        ))}
                      </div>
                    )}
                    {(quoteResult.data.dropped_price_overrides || []).length > 0 && (
                      <div className="col-span-2 bg-amber-50 border border-amber-200 rounded p-2 text-xs text-amber-800">
                        {(quoteResult.data.dropped_price_overrides || []).map((warning) => (
                          <p key={`${warning.part_number}-${warning.unit_price}`}>{warning.message}</p>
                        ))}
                      </div>
                    )}
                    {(quoteResult.data.price_override_warnings || []).length > 0 && (
                      <div className="col-span-2 bg-amber-50 border border-amber-200 rounded p-2 text-xs text-amber-800">
                        {(quoteResult.data.price_override_warnings || []).map((warning) => (
                          <p key={`${warning.part_number}-${warning.previous_unit_price}`}>{warning.message}</p>
                        ))}
                      </div>
                    )}
                    <span className="text-green-700 font-semibold">Total:</span>
                    <span className="text-right font-bold text-lg text-green-800">${quoteResult.data.pricing.total?.toLocaleString('en-CA', { minimumFractionDigits: 2 })}</span>
                  </div>
                </div>
              )}
              {quoteResult.data.lines_failed && quoteResult.data.lines_failed.length > 0 && (
                <div className="mt-2 text-xs text-yellow-700 bg-yellow-50 p-2 rounded">
                  <span className="font-medium">Note:</span> {quoteResult.data.lines_failed.length} items could not be added (not in BC inventory)
                </div>
              )}
              {quoteResult.data.manual_entry_required && quoteResult.data.manual_entry_required.length > 0 && (
                <div className="mt-2 bg-red-50 border border-red-300 rounded p-3">
                  <p className="text-sm font-bold text-red-800 mb-2">
                    ⛔ {quoteResult.data.manual_entry_required.length} line(s) need MANUAL ENTRY in BC
                  </p>
                  <div className="space-y-1">
                    {quoteResult.data.manual_entry_required.map((w, i) => (
                      <div key={i} className="text-xs text-red-700">
                        <span className="font-mono">{w.original}</span>
                        {w.description ? <span> — {w.description}</span> : null}
                      </div>
                    ))}
                  </div>
                  <p className="text-xs text-red-600 mt-2">
                    These were added as comment lines. Open the BC quote and add the correct
                    section/panel line by hand at each marked position.
                  </p>
                </div>
              )}
              {quoteResult.data.part_warnings
                && quoteResult.data.part_warnings.filter(w => !w.manual_entry_required).length > 0 && (
                <div className="mt-2 bg-amber-50 border border-amber-200 rounded p-3">
                  <p className="text-sm font-medium text-amber-800 mb-2">
                    ⚠ {quoteResult.data.part_warnings.filter(w => !w.manual_entry_required).length} part(s) substituted — review in BC
                  </p>
                  <div className="space-y-1">
                    {quoteResult.data.part_warnings.filter(w => !w.manual_entry_required).map((w, i) => (
                      <div key={i} className="text-xs text-amber-700">
                        <span className="font-mono">{w.original}</span>
                        {w.substituted ? (
                          <span> → <span className="font-mono font-medium">{w.substituted}</span></span>
                        ) : (
                          <span> — no match found, added as comment</span>
                        )}
                      </div>
                    ))}
                  </div>
                  <p className="text-xs text-amber-600 mt-2">Please verify these part numbers in the BC quote and update if needed.</p>
                </div>
              )}
              {/* Review Changes + Start New Quote */}
              {quoteResult.data.bc_quote_id && (
                <div className="mt-3 pt-3 border-t border-green-200 flex flex-wrap gap-2">
                  {canOpenQuotes && quoteResult.data.bc_quote_number && (
                    <button
                      type="button"
                      onClick={handleDownloadPdf}
                      disabled={downloadingPdf}
                      className="px-3 py-1.5 text-sm font-medium text-green-800 bg-white hover:bg-green-100 border border-green-300 rounded-md disabled:text-gray-400"
                    >
                      {downloadingPdf ? 'Downloading…' : 'Download PDF'}
                    </button>
                  )}
                  {canOpenQuotes && (
                  <button
                    onClick={() => setShowReviewPanel(!showReviewPanel)}
                    className="px-3 py-1.5 text-sm font-medium text-blue-700 bg-blue-50 hover:bg-blue-100 border border-blue-200 rounded-md"
                  >
                    {showReviewPanel ? 'Hide Review' : 'Review Changes'}
                  </button>
                  )}
                  {onStartNewQuote && (
                    <button
                      onClick={onStartNewQuote}
                      className="px-3 py-1.5 text-sm font-medium text-gray-700 bg-white hover:bg-gray-50 border border-gray-300 rounded-md"
                      title="Clear the configurator and start a fresh BC quote"
                    >
                      Start New Quote
                    </button>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}
      {canOpenQuotes && showReviewPanel && quoteResult?.data?.bc_quote_id && (
        <QuoteReviewPanel
          bcQuoteId={quoteResult.data.bc_quote_id}
          bcQuoteNumber={quoteResult.data.bc_quote_number}
          onClose={() => setShowReviewPanel(false)}
        />
      )}
    </div>
  )
}

// ── Customer Selector ──────────────────────────────────────────────────────

function CustomerSelector({ selectedCustomer, onCustomerChange }) {
  const [search, setSearch] = useState('')
  const [results, setResults] = useState([])
  const [loading, setLoading] = useState(false)
  const [open, setOpen] = useState(false)
  const containerRef = useRef(null)

  // Debounced search
  useEffect(() => {
    if (!search.trim()) { setResults([]); return }
    const t = setTimeout(async () => {
      setLoading(true)
      try {
        const res = await apiClient.get('/api/admin/customers/bc-customers', { params: { q: search } })
        setResults(res.data || [])
      } catch { setResults([]) }
      finally { setLoading(false) }
    }, 300)
    return () => clearTimeout(t)
  }, [search])

  // Close dropdown when clicking outside
  useEffect(() => {
    function handleClick(e) {
      if (containerRef.current && !containerRef.current.contains(e.target)) {
        setOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [])

  if (selectedCustomer) {
    return (
      <div className="flex items-center gap-3 bg-odc-50 border border-odc-200 rounded-lg px-4 py-2 min-w-[260px]">
        <div className="flex-1 min-w-0">
          <p className="text-xs font-medium text-odc-600 uppercase tracking-wide">Quoting for</p>
          <p className="text-sm font-semibold text-gray-900 truncate">{selectedCustomer.company_name}</p>
          {selectedCustomer.freight_override === 'waive' && (
            <p className="text-xs text-green-700">Freight waived</p>
          )}
          {selectedCustomer.freight_override === 'percent' && (
            <p className="text-xs text-gray-600">Freight {selectedCustomer.freight_percent}%</p>
          )}
        </div>
        <button
          type="button"
          onClick={() => onCustomerChange(null)}
          className="flex-shrink-0 text-xs text-odc-600 hover:text-odc-800 border border-odc-300 rounded px-2 py-0.5"
        >
          Change
        </button>
      </div>
    )
  }

  return (
    <div className="relative min-w-[260px]" ref={containerRef}>
      <div className="flex items-center gap-2 border border-gray-300 rounded-lg px-3 py-2 bg-white shadow-sm focus-within:ring-2 focus-within:ring-odc-500 focus-within:border-odc-500">
        <svg className="h-4 w-4 text-gray-400 flex-shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z" />
        </svg>
        <input
          type="text"
          placeholder="Select customer..."
          value={search}
          onChange={(e) => { setSearch(e.target.value); setOpen(true) }}
          onFocus={() => setOpen(true)}
          className="flex-1 text-sm outline-none bg-transparent placeholder-gray-400"
        />
        {search && (
          <button type="button" onClick={() => { setSearch(''); setResults([]) }} className="text-gray-400 hover:text-gray-600">
            <svg className="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        )}
      </div>
      <p className="mt-1 text-xs text-red-400">Customer selection required</p>

      {open && search && (
        <div className="absolute right-0 z-20 mt-1 w-full bg-white border border-gray-200 rounded-lg shadow-lg max-h-60 overflow-y-auto">
          {loading ? (
            <div className="px-4 py-3 text-sm text-gray-500">Searching...</div>
          ) : results.length > 0 ? (
            results.map((bc) => (
              <button
                key={bc.bc_customer_id}
                type="button"
                onMouseDown={(e) => {
                  e.preventDefault()
                  onCustomerChange({
                    bc_customer_id: bc.bc_customer_id,
                    company_name: bc.company_name,
                    is_home_builder: bc.is_home_builder,
                    freight_override: bc.freight_override,
                    freight_percent: bc.freight_percent,
                  })
                  setSearch('')
                  setOpen(false)
                }}
                className="w-full text-left px-4 py-2.5 hover:bg-odc-50 border-b border-gray-100 last:border-b-0"
              >
                <p className="text-sm font-medium text-gray-900">{bc.company_name}</p>
                <p className="text-xs text-gray-500">{bc.bc_customer_id}</p>
              </button>
            ))
          ) : (
            <div className="px-4 py-3 text-sm text-gray-500">No customers found</div>
          )}
        </div>
      )}
    </div>
  )
}

export default DoorConfigurator
