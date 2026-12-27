import { useEffect, useRef, useState } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { savedQuotesApi, customerDoorConfigApi, orderingProfileApi } from '../../api/customerClient'
import { useCustomerAuth } from '../../contexts/CustomerAuthContext'
import DesignerStage from './DesignerStage'
import { priceSignature, quoteReadyForPreview, doorForPreviewPrice } from './designerPreview'
import { AUTO_ADVANCE_MS, shouldScheduleAutoAdvance, stepIsComplete } from './designerAdvance'
import DoorDrawings from '../DoorDrawings'
import { lookupSeries, collectDoorsDimensionErrors } from '../../utils/doorDimensions'
import { quoteTagName } from '../../utils/quoteTitle'

import DoorTypeStep from './quote-builder/DoorTypeStep'
import DoorSeriesStep from './quote-builder/DoorSeriesStep'
import DimensionsStep from './quote-builder/DimensionsStep'
import DesignStep from './quote-builder/DesignStep'
import WindowsStep from './quote-builder/WindowsStep'
import HardwareStep from './quote-builder/HardwareStep'
import ReviewStep from './quote-builder/ReviewStep'

const STEPS = [
  { id: 'type', title: 'Door Type', description: 'Select door category' },
  { id: 'series', title: 'Series', description: 'Choose door series' },
  { id: 'dimensions', title: 'Dimensions', description: 'Set size and quantity' },
  { id: 'design', title: 'Design', description: 'Color and panel style' },
  { id: 'windows', title: 'Windows', description: 'Window configuration' },
  { id: 'hardware', title: 'Hardware', description: 'Track and hardware' },
  { id: 'drawings', title: 'Drawings', description: 'View and export' },
  { id: 'review', title: 'Review', description: 'Review and save' },
]

function QuoteBuilder() {
  const { id } = useParams()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const isEditing = !!id

  const [quoteName, setQuoteName] = useState('')
  const [quoteDescription, setQuoteDescription] = useState('')
  const [poNumber, setPoNumber] = useState('')
  const [deliveryType, setDeliveryType] = useState('')  // '' = not chosen, 'delivery' or 'pickup'
  const [currentStep, setCurrentStep] = useState(0)
  const [doors, setDoors] = useState([createEmptyDoor()])
  const [currentDoorIndex, setCurrentDoorIndex] = useState(0)
  const [errors, setErrors] = useState({})
  const [saving, setSaving] = useState(false)
  const [pricingData, setPricingData] = useState(null)
  const [pricingLoading, setPricingLoading] = useState(false)
  const [pricedSignature, setPricedSignature] = useState(null)
  const [runningPrice, setRunningPrice] = useState(null)
  const [runningStatus, setRunningStatus] = useState('idle')
  const previewRequest = useRef(0)
  const advanceTimer = useRef(null)
  const defaultsApplied = useRef(false)
  const [savedQuoteId, setSavedQuoteId] = useState(id ? parseInt(id) : null)
  const { user, isBCLinked, isHomeBuilder } = useCustomerAuth()

  // Fetch existing quote if editing
  const { data: existingQuote, isLoading: loadingQuote } = useQuery({
    queryKey: ['savedQuote', id],
    queryFn: async () => {
      const response = await savedQuotesApi.get(id)
      return response.data
    },
    enabled: isEditing
  })

  // Fetch full configuration options from API
  const { data: config, isLoading: configLoading } = useQuery({
    queryKey: ['doorConfig'],
    queryFn: async () => {
      const response = await customerDoorConfigApi.getFullConfig()
      return response.data.data
    },
  })

  const { data: orderingProfile } = useQuery({
    queryKey: ['orderingProfile'],
    queryFn: async () => {
      const response = await orderingProfileApi.get()
      return response.data
    },
  })

  useEffect(() => {
    if (isEditing || defaultsApplied.current || !orderingProfile?.apply) return
    const doorDefaults = orderingProfile.door || {}
    if (!Object.keys(doorDefaults).length && !orderingProfile.delivery_type) return
    defaultsApplied.current = true
    setDoors((prev) => prev.map((door, index) => (
      index === 0
        ? { ...door, ...doorDefaults }
        : door
    )))
    if (orderingProfile.delivery_type && !deliveryType) {
      setDeliveryType(orderingProfile.delivery_type)
    }
  }, [orderingProfile, isEditing])

  // Load existing quote data
  useEffect(() => {
    if (existingQuote) {
      setQuoteName(quoteTagName(existingQuote))
      setQuoteDescription(existingQuote.description || '')
      setDeliveryType(existingQuote.config_data?.deliveryType || '')
      setPoNumber(existingQuote.config_data?.poNumber || '')
      if (existingQuote.config_data?.doors) {
        // Backfill door_uid on legacy doors that pre-date identity-based diffing.
        // Once saved, these uids stick — so subsequent edits get the cheap path.
        const genUid = () => (typeof crypto !== 'undefined' && crypto.randomUUID
          ? crypto.randomUUID()
          : `door-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`)
        setDoors(existingQuote.config_data.doors.map(d => {
          const merged = { ...createEmptyDoor(), ...(d || {}) }
          if (!merged.door_uid) merged.door_uid = genUid()
          if (!merged.hardware) merged.hardware = createEmptyDoor().hardware
          return merged
        }))
      } else if (existingQuote.config_data) {
        // Legacy single door format
        setDoors([{
          ...createEmptyDoor(),
          doorType: existingQuote.config_data.door_type || '',
          doorWidth: existingQuote.config_data.width || 96,
          doorHeight: existingQuote.config_data.height || 84,
          panelColor: existingQuote.config_data.color || '',
          windowInsert: existingQuote.config_data.window_type === 'none' ? 'NONE' : existingQuote.config_data.window_type || 'NONE',
        }])
      }
    }
  }, [existingQuote])

  function createEmptyDoor() {
    return {
      // Stable identity for identity-based diffing on edit. Generated once
      // when the door is first created; preserved across edits so the backend
      // can recognize moves vs. real content changes without spurious BC
      // line regeneration.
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
      windowSection: 1,  // Legacy fallback
      windowQty: 0,  // For commercial doors
      windowFrameColor: 'MATCH',  // 'MATCH' = match door color, or a color ID
      glazingType: 'NONE',  // Legacy
      // Hardware
      trackRadius: '15',
      trackThickness: '2',
      liftType: 'standard',
      lhrMount: 'front',
      hardware: {
        panels: true,
        tracks: true,
        springs: true,
        struts: true,
        hardwareKits: true,
        weatherStripping: true,
        bottomRetainer: true,
        shafts: true,
      },
      operator: 'NONE',
      operatorAccessories: [],
      chainHoist: 'none',  // 'none' | 'shaft' (SP12-00084-00) | 'wall' (FH12-00190-00)
      astragalSize: '3', // 3" bottom rubber is the standard. 4 and 6.5 only when requested.
      // Spring and shaft options
      targetCycles: 10000,
      shaftType: 'auto', // 'auto', 'single', 'split'
      operatorSide: 'right', // 'left' or 'right' — drives operator mount
                              // location on shop drawings (industry default = right)
      trackMount: 'bracket', // 'bracket' or 'angle'
      mountSurface: 'wood', // 'wood', 'steel', or 'concrete' — install method; steel/concrete add a builder install premium + comment (door price unaffected)
      // High lift inches (only used for high_lift)
      highLiftInches: null,  // extra inches above door opening
      // Additional optional extras (mirror the title-block extras list)
      manDoor: false,             // pass-through man door in panel
      manDoorSpec: '',            // free-text spec (size, hinge side, etc.)
      interiorLock: false,        // interior side slide lock
      pusherSpring: false,        // pusher (extension) spring auxiliary
      bumperSpring: false,        // bumper spring at end of horiz. track
      trackGuards: false,         // protective track guards
      exhaustPort: false,         // ventilation exhaust port cutout
    }
  }

  const currentDoor = doors[currentDoorIndex]

  function updateCurrentDoor(updates) {
    setDoors(prev => {
      const newDoors = [...prev]
      newDoors[currentDoorIndex] = { ...newDoors[currentDoorIndex], ...updates }
      return newDoors
    })
  }

  // Update a door by index, used for fields edited from places that loop
  // over all doors (e.g. the installation-town input in the review step).
  // Without this, those handlers would otherwise route through
  // updateCurrentDoor and accidentally write to the active door's
  // currentDoorIndex instead of the door being rendered.
  function updateDoorAt(index, updates) {
    setDoors(prev => {
      const newDoors = [...prev]
      if (newDoors[index]) {
        newDoors[index] = { ...newDoors[index], ...updates }
      }
      return newDoors
    })
  }

  function addDoor() {
    clearAutoAdvance()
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

  function clearAutoAdvance() {
    if (advanceTimer.current) {
      clearTimeout(advanceTimer.current)
      advanceTimer.current = null
    }
  }

  function scheduleAutoAdvance(stepIndex, { userActed = false, arrivedForward = false, door, name, series } = {}) {
    clearAutoAdvance()
    const stepId = STEPS[stepIndex]?.id
    if (!stepId || stepIndex >= STEPS.length - 1) return
    const complete = stepIsComplete(stepId, door, name, series)
    if (!shouldScheduleAutoAdvance({ stepId, complete, userActed, arrivedForward })) return
    advanceTimer.current = setTimeout(() => {
      setCurrentStep((current) => (current === stepIndex ? current + 1 : current))
    }, AUTO_ADVANCE_MS)
  }

  function commitDoorEdit(updates) {
    updateCurrentDoor(updates)
    const door = { ...currentDoor, ...updates }
    scheduleAutoAdvance(currentStep, {
      userActed: true,
      door,
      name: quoteName,
      series: lookupSeries(config, door),
    })
  }

  function nextStep() {
    clearAutoAdvance()
    if (currentStep >= STEPS.length - 1 || !canProceed()) return
    const landing = currentStep + 1
    setCurrentStep(landing)
    scheduleAutoAdvance(landing, {
      arrivedForward: true,
      door: currentDoor,
      name: quoteName,
      series: lookupSeries(config, currentDoor),
    })
  }

  function prevStep() {
    clearAutoAdvance()
    if (currentStep > 0) {
      setCurrentStep(currentStep - 1)
    }
  }

  function canProceed() {
    return stepIsComplete(
      STEPS[currentStep].id,
      currentDoor,
      quoteName,
      lookupSeries(config, currentDoor),
    )
  }

  const saveMutation = useMutation({
    mutationFn: async (data) => {
      if (isEditing) {
        return savedQuotesApi.update(id, data)
      }
      return savedQuotesApi.create(data)
    },
    onSuccess: () => {
      queryClient.invalidateQueries(['savedQuotes'])
      navigate('/saved-quotes')
    }
  })

  async function handleSave() {
    if (!quoteName.trim()) {
      setErrors({ name: 'Quote name is required' })
      return
    }

    setErrors({})
    setSaving(true)

    try {
      await saveMutation.mutateAsync({
        name: quoteName.trim(),
        description: quoteDescription.trim(),
        config_data: {
          doors: doors.map(({ _touched, explicitFields, ...door }) => door),
          poNumber: poNumber || undefined,
          deliveryType: deliveryType || undefined,
        }
      })
    } catch (error) {
      console.error('Save error:', error)
      setErrors({ submit: error.response?.data?.detail || 'Failed to save quote' })
    } finally {
      setSaving(false)
    }
  }

  async function handleGetPricing() {
    if (!quoteName.trim()) {
      setErrors({ name: 'Quote name is required' })
      return
    }
    if (!deliveryType) {
      setErrors({ delivery: 'Please select Delivery or Pickup before requesting pricing' })
      return
    }

    const dimErrors = collectDoorsDimensionErrors(doors, config)
    if (dimErrors.length) {
      setErrors({ pricing: dimErrors.join(' ') })
      return
    }

    setErrors({})
    setPricingLoading(true)
    setPricingData(null)

    try {
      // Save the quote first if not yet saved
      let quoteId = savedQuoteId
      // config_data is written whole here — poNumber MUST be included or the
      // customer's PO is wiped before /get-pricing reads it.
      const configData = {
        doors: doors.map(({ _touched, explicitFields, ...door }) => door),
        deliveryType,
        poNumber: poNumber || undefined,
      }
      if (!quoteId) {
        const saveResponse = await savedQuotesApi.create({
          name: quoteName.trim(),
          description: quoteDescription.trim(),
          config_data: configData,
        })
        quoteId = saveResponse.data.id
        setSavedQuoteId(quoteId)
      } else {
        // Update existing
        await savedQuotesApi.update(quoteId, {
          name: quoteName.trim(),
          description: quoteDescription.trim(),
          config_data: configData,
        })
      }

      // Request pricing
      const response = await savedQuotesApi.getPricing(quoteId)
      setPricingData(response.data)
      setPricedSignature(priceSignature(doors, deliveryType))
      queryClient.invalidateQueries(['savedQuotes'])
    } catch (error) {
      console.error('Pricing error:', error)
      setErrors({ pricing: error.response?.data?.detail || 'Failed to get pricing' })
    } finally {
      setPricingLoading(false)
    }
  }

  async function handleConfirmSubmit() {
    if (!savedQuoteId || !pricingData) return

    setSaving(true)
    setErrors({})

    try {
      await savedQuotesApi.confirm(savedQuoteId)
      queryClient.invalidateQueries(['savedQuotes'])
      navigate('/saved-quotes')
    } catch (error) {
      console.error('Confirm error:', error)
      setErrors({ submit: error.response?.data?.detail || 'Failed to submit quote' })
    } finally {
      setSaving(false)
    }
  }

  useEffect(() => () => clearAutoAdvance(), [])

  const signature = priceSignature(doors, deliveryType)
  const previewReady = quoteReadyForPreview(doors)

  useEffect(() => {
    if (!config || !previewReady) {
      setRunningPrice(null)
      setRunningStatus('idle')
      return undefined
    }
    if (collectDoorsDimensionErrors(doors, config).length) {
      return undefined
    }
    const requestId = previewRequest.current + 1
    previewRequest.current = requestId
    setRunningStatus('loading')
    const timer = setTimeout(async () => {
      try {
        const response = await savedQuotesApi.pricePreview({
          doors: doors.map(({ _touched, explicitFields, ...door }) => doorForPreviewPrice(door)),
          deliveryType: deliveryType || 'delivery',
        })
        if (previewRequest.current !== requestId) return
        setRunningPrice({ ...response.data, signature })
        setRunningStatus('ready')
      } catch (error) {
        if (previewRequest.current !== requestId) return
        setRunningStatus('error')
      }
    }, 450)
    return () => clearTimeout(timer)
  }, [config, deliveryType, doors, previewReady, signature])

  if (configLoading || loadingQuote) {
    return (
      <div className="flex justify-center items-center h-64">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-odc-600"></div>
        <span className="ml-3 text-gray-500">Loading configuration...</span>
      </div>
    )
  }

  if (isEditing && existingQuote?.order_placed) {
    return (
      <div className="bg-yellow-50 p-6 rounded-lg">
        <h2 className="text-lg font-medium text-yellow-800">Order Already Placed</h2>
        <p className="mt-2 text-yellow-700">
          This quote has been converted to an order and can no longer be edited.
          {existingQuote.bc_quote_number && ` BC Quote: ${existingQuote.bc_quote_number}`}
        </p>
        <button
          onClick={() => navigate('/saved-quotes')}
          className="mt-4 text-odc-600 hover:text-odc-500"
        >
          Back to quotes
        </button>
      </div>
    )
  }

  return (
    <div
      data-testid="designer-layout"
      className="flex flex-col lg:grid lg:grid-cols-[minmax(0,1fr)_24rem] lg:items-start lg:gap-6"
    >
    <div className="order-2 min-w-0 space-y-6 lg:order-1">
      {/* Header */}
      <div className="bg-white shadow rounded-lg p-6">
        <div className="flex justify-between items-start">
          <div>
            <h1 className="text-2xl font-bold text-gray-900">
              {isEditing ? 'Edit Quote' : 'New Door Quote'}
            </h1>
            <p className="mt-1 text-sm text-gray-500">
              The drawing stays beside your choices and updates as you pick them.
            </p>
          </div>
          <button
            onClick={() => navigate('/saved-quotes')}
            className="text-gray-500 hover:text-gray-700"
          >
            Cancel
          </button>
        </div>
      </div>

      {/* Door Tabs */}
      {doors.length > 0 && (
        <div className="bg-white shadow rounded-lg p-4">
          <div className="flex items-center space-x-2 overflow-x-auto">
            {doors.map((door, index) => (
              <button
                key={index}
                onClick={() => {
                  clearAutoAdvance()
                  setCurrentDoorIndex(index)
                  setCurrentStep(0)
                }}
                className={`flex items-center px-4 py-2 rounded-lg text-sm font-medium whitespace-nowrap ${
                  currentDoorIndex === index
                    ? 'bg-blue-100 text-odc-700'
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

      {/* Progress */}
      <div className="bg-white shadow rounded-lg p-4">
        <nav aria-label="Progress">
          <p className="mb-2 text-sm font-medium text-gray-900">
            {STEPS[currentStep].title}
            <span className="ml-2 font-normal text-gray-500">{currentStep + 1} of {STEPS.length}</span>
          </p>
          <ol className="flex flex-wrap gap-1.5">
            {STEPS.map((step, index) => (
              <li key={step.id}>
                <button
                  type="button"
                  onClick={() => {
                    clearAutoAdvance()
                    setCurrentStep(index)
                  }}
                  className={`rounded-full px-2.5 py-1 text-xs font-medium ${
                    index === currentStep
                      ? 'bg-odc-600 text-white'
                      : index < currentStep
                      ? 'bg-blue-50 text-odc-700'
                      : 'bg-gray-100 text-gray-600'
                  }`}
                >
                  {index + 1}. {step.title}
                </button>
              </li>
            ))}
          </ol>
        </nav>
      </div>

      {/* Error Display */}
      {errors.submit && (
        <div className="bg-red-50 p-4 rounded-md">
          <p className="text-red-700">{errors.submit}</p>
        </div>
      )}

      {/* Step Content */}
      <div className="bg-white shadow rounded-lg p-6">
        <h2 className="text-lg font-medium text-gray-900 mb-4">
          {STEPS[currentStep].title}
        </h2>

        {/* Step 1: Door Type */}
        {STEPS[currentStep].id === 'type' && config && (
          <div className="space-y-6">
            <div className="bg-blue-50 rounded-lg p-4 border border-blue-200">
              <label className="block text-sm font-medium text-gray-700 mb-1">
                Job Name / Tag <span className="text-red-500">*</span>
              </label>
              <input
                type="text"
                value={quoteName}
                onChange={(e) => {
                  const name = e.target.value
                  setQuoteName(name)
                  scheduleAutoAdvance(currentStep, {
                    userActed: true,
                    door: currentDoor,
                    name,
                    series: lookupSeries(config, currentDoor),
                  })
                }}
                className="block w-full rounded-md border-gray-300 shadow-sm focus:border-odc-500 focus:ring-odc-500 sm:text-sm"
                placeholder="e.g., Smith Residence — Front Garage"
                autoFocus
              />
              <p className="mt-1 text-xs text-gray-500">
                Appears on shop drawings, saved quotes, and the BC quote. You can edit it on the Review step before saving.
              </p>
            </div>
            <DoorTypeStep
              doorTypes={config.doorTypes}
              selected={currentDoor.doorType}
              onSelect={(type) => {
                const updates = {
                  doorType: type,
                  doorSeries: '',
                  panelColor: '',
                  panelDesign: '',
                  hasWindows: false,
                  windowInsert: null,
                  windowPositions: [],
                  windowQty: 0,
                  glassPaneType: null,
                  glassColor: null,
                  trackMount: orderingProfile?.door?.trackMount || 'bracket',
                  mountSurface: 'wood',
                  trackRadius: orderingProfile?.door?.trackRadius || (type === 'commercial' || type === 'aluminium' ? '15' : '12'),
                  trackThickness: orderingProfile?.door?.trackThickness || (type === 'commercial' || type === 'aluminium' ? '3' : '2'),
                  astragalSize: orderingProfile?.door?.astragalSize || '3',
                  liftType: orderingProfile?.door?.liftType || 'standard',
                }
                updateCurrentDoor(updates)
                const door = { ...currentDoor, ...updates }
                scheduleAutoAdvance(currentStep, {
                  userActed: true,
                  door,
                  name: quoteName,
                  series: lookupSeries(config, door),
                })
              }}
            />
          </div>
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
                glassPaneType: null,
                glassColor: null,
                // Commercial steel and every aluminum series standard to 3" track.
                // 2" stays selectable on the hardware step. Other series are unchanged.
                ...(isCommercialSeries || isAluminumSeries ? { trackThickness: '3' } : {}),
                ...(isAluminumSeries && currentDoor.trackRadius === '12' ? { trackRadius: '15' } : {}),
                ...(isAluminumSeries ? {
                  glassPaneType: isGlassSeries ? 'INSULATED' : null,
                  glassColor: 'CLEAR',
                } : {}),
                // Craft series includes windows as standard
                ...(series === 'CRAFT' ? { hasWindows: true, windowInsert: '34X16_THERMOPANE', windowPositions: [] } : {})
              })
              const door = {
                ...currentDoor,
                doorSeries: series,
                panelColor: isAluminumSeries ? 'CLEAR_ANODIZED' : '',
                panelDesign: isCommercialSeries ? (series === 'TX760' ? 'MICROGROOVE' : 'UDC') : isAluminumSeries ? 'FLUSH' : '',
              }
              scheduleAutoAdvance(currentStep, {
                userActed: true,
                door,
                name: quoteName,
                series: lookupSeries(config, door),
              })
            }}
          />
        )}

        {/* Step 3: Dimensions */}
        {STEPS[currentStep].id === 'dimensions' && (
          <DimensionsStep
            door={currentDoor}
            onChange={commitDoorEdit}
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
              if (currentDoor.doorSeries === 'CRAFT' && updates.panelDesign && updates.panelDesign !== 'FLUSH') {
                const widthFeet = currentDoor.doorWidth / 12
                let windowCount
                if (widthFeet <= 9) windowCount = 2
                else if (widthFeet <= 12) windowCount = 3
                else windowCount = 4
                const topPanelWindows = Array.from({ length: windowCount }, (_, col) => ({ section: 1, col }))
                commitDoorEdit({
                  ...updates,
                  hasWindows: true,
                  windowInsert: '34X16_THERMOPANE',
                  windowPositions: topPanelWindows,
                  glassPaneType: 'INSULATED',
                  glassColor: 'CLEAR',
                })
              } else if (currentDoor.doorSeries === 'CRAFT' && updates.panelDesign === 'FLUSH') {
                commitDoorEdit({
                  ...updates,
                  hasWindows: false,
                  windowInsert: null,
                  windowPositions: [],
                })
              } else {
                commitDoorEdit(updates)
              }
            }}
          />
        )}

        {/* Step 5: Windows (skip for aluminum — all panels are full-view) */}
        {STEPS[currentStep].id === 'windows' && config && (
          currentDoor.doorType === 'aluminium' ? (
            <div className="p-4 bg-odc-50 rounded-md">
              <p className="text-sm text-odc-700">
                All panels on this aluminum door are full-view {
                  ['PANORAMA', 'SOLALITE'].includes(currentDoor.doorSeries) ? 'polycarbonate' : 'glass'
                } sections. Window options were configured in the Design step.
              </p>
            </div>
          ) : (
            <WindowsStep
              door={currentDoor}
              windowInserts={config.windowInserts}
              windowInsertsShort={config.windowInsertsShort}
              commercialWindowTypes={config.commercialWindowTypes}
              glazingOptions={config.glazingOptions}
              config={config}
              onChange={updateCurrentDoor}
            />
          )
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
              savedQuoteId={savedQuoteId}
              customerName={user?.name || user?.email}
              jobNumber={quoteName?.trim() || null}
              apiContext="customer"
            />
          </div>
        )}

        {/* Step 8: Review */}
        {STEPS[currentStep].id === 'review' && (
          <ReviewStep
            doors={doors}
            config={config}
            quoteName={quoteName}
            quoteDescription={quoteDescription}
            poNumber={poNumber}
            deliveryType={deliveryType}
            onNameChange={setQuoteName}
            onDescriptionChange={setQuoteDescription}
            onPoNumberChange={setPoNumber}
            onDeliveryTypeChange={setDeliveryType}
            onSave={handleSave}
            isSaving={saving}
            errors={errors}
            isBCLinked={isBCLinked}
            isHomeBuilder={isHomeBuilder}
            pricingData={pricingData}
            pricingLoading={pricingLoading}
            onGetPricing={handleGetPricing}
            onConfirmSubmit={handleConfirmSubmit}
            onUpdateDoor={updateDoorAt}
            user={user}
            savedQuoteId={savedQuoteId}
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
          Previous
        </button>
        <div className="flex space-x-3">
          {doors.length === 1 && currentStep === STEPS.length - 1 && (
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
              Next
            </button>
          ) : null}
        </div>
      </div>
    </div>
    <DesignerStage
      door={currentDoor}
      doorIndex={currentDoorIndex}
      doorCount={doors.length}
      running={runningPrice?.signature === signature ? runningPrice : null}
      runningStatus={
        runningPrice?.signature === signature
          ? runningStatus
          : (runningStatus === 'loading' ? 'loading' : 'idle')
      }
      official={pricingData && pricedSignature === signature ? pricingData : null}
      deliveryType={deliveryType || 'delivery'}
    />
    </div>
  )
}


export default QuoteBuilder
