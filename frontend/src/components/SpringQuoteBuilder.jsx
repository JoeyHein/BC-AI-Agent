import { useEffect, useRef, useState } from 'react'
import apiClient, { springBuilderApi } from '../api/client'

const WIRES = [
  0.1875, 0.192, 0.207, 0.218, 0.225, 0.234, 0.243, 0.250, 0.262, 0.273,
  0.283, 0.295, 0.3065, 0.3125, 0.319, 0.331, 0.3437, 0.362, 0.375, 0.393,
  0.4063, 0.4218, 0.4375, 0.453, 0.4688, 0.500,
]

const COILS = [
  { value: 2, label: '2"' },
  { value: 2.625, label: '2-5/8"' },
  { value: 3.75, label: '3-3/4"' },
  { value: 6, label: '6"' },
]

const LIFTS = [
  { value: 'standard', label: 'Standard' },
  { value: 'high_lift', label: 'High lift' },
  { value: 'vertical', label: 'Vertical' },
  { value: 'low_headroom', label: 'Low headroom' },
]

function wireLabel(value) {
  const text = Number(value).toFixed(4).replace(/0+$/, '').replace(/\.$/, '')
  const trimmed = text.replace(/^0/, '')
  return trimmed.startsWith('.') ? trimmed : `.${trimmed}`
}

function money(value) {
  if (value == null || value === '') return '—'
  return `$${Number(value).toFixed(2)}`
}

function extendedPrice(line) {
  if (line.extended_price != null) return Number(line.extended_price)
  if (line.unit_price == null) return null
  return Math.round(Number(line.unit_price) * Number(line.quantity) * 100) / 100
}

function springSubtotal(spring) {
  if (spring.subtotal != null) return Number(spring.subtotal)
  const amounts = (spring.lines || []).filter((line) => line.role !== 'header').map(extendedPrice)
  if (!amounts.length || amounts.some((amount) => amount == null)) return null
  return Math.round(amounts.reduce((sum, amount) => sum + amount, 0) * 100) / 100
}

function grandTotal(plan) {
  if (plan.grand_total != null) return Number(plan.grand_total)
  const amounts = (plan.springs || []).map(springSubtotal)
  if (!amounts.length || amounts.some((amount) => amount == null)) return null
  return Math.round(amounts.reduce((sum, amount) => sum + amount, 0) * 100) / 100
}

function errorText(err) {
  const detail = err?.response?.data?.detail
  if (typeof detail === 'string') return detail
  if (detail && typeof detail === 'object' && detail.message) return detail.message
  return 'The spring quote could not be built.'
}

function blankSpring() {
  return { wire: 0.362, id: 6, length: '', hand: 'RH', qty: 1 }
}

function CustomerSelector({ selected, onChange }) {
  const [search, setSearch] = useState('')
  const [results, setResults] = useState([])
  const [loading, setLoading] = useState(false)
  const [open, setOpen] = useState(false)
  const containerRef = useRef(null)

  useEffect(() => {
    if (!search.trim()) {
      setResults([])
      return undefined
    }
    const timer = setTimeout(async () => {
      setLoading(true)
      try {
        const res = await apiClient.get('/api/admin/customers/bc-customers', { params: { q: search } })
        setResults(res.data || [])
      } catch {
        setResults([])
      } finally {
        setLoading(false)
      }
    }, 300)
    return () => clearTimeout(timer)
  }, [search])

  useEffect(() => {
    function handleClick(event) {
      if (containerRef.current && !containerRef.current.contains(event.target)) setOpen(false)
    }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [])

  if (selected) {
    return (
      <div className="flex items-center gap-3 bg-odc-50 border border-odc-200 rounded-lg px-4 py-2 min-w-[260px]">
        <div className="flex-1 min-w-0">
          <p className="text-xs font-medium text-odc-600 uppercase tracking-wide">Quoting for</p>
          <p className="text-sm font-semibold text-gray-900 truncate">{selected.company_name}</p>
          {selected.bc_price_group && (
            <p className="text-xs text-gray-600">{selected.bc_price_group}</p>
          )}
        </div>
        <button
          type="button"
          onClick={() => onChange(null)}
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
        <input
          type="text"
          placeholder="Select customer..."
          value={search}
          onChange={(event) => { setSearch(event.target.value); setOpen(true) }}
          onFocus={() => setOpen(true)}
          className="flex-1 text-sm outline-none bg-transparent placeholder-gray-400"
        />
      </div>
      <p className="mt-1 text-xs text-red-400">Customer selection required to create a quote</p>
      {open && search && (
        <div className="absolute right-0 z-20 mt-1 w-full bg-white border border-gray-200 rounded-lg shadow-lg max-h-60 overflow-y-auto">
          {loading ? (
            <div className="px-4 py-3 text-sm text-gray-500">Searching...</div>
          ) : results.length > 0 ? (
            results.map((customer) => (
              <button
                key={customer.bc_customer_id}
                type="button"
                onMouseDown={(event) => {
                  event.preventDefault()
                  onChange(customer)
                  setSearch('')
                  setOpen(false)
                }}
                className="w-full text-left px-4 py-2.5 hover:bg-odc-50 border-b border-gray-100 last:border-b-0"
              >
                <p className="text-sm font-medium text-gray-900">{customer.company_name}</p>
                <p className="text-xs text-gray-500">
                  {customer.bc_price_group || customer.customer_number || customer.bc_customer_id}
                </p>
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

function Field({ label, children }) {
  return (
    <label className="block">
      <span className="block text-xs font-semibold text-gray-500 mb-1 uppercase tracking-wide">{label}</span>
      {children}
    </label>
  )
}

const inputClass = 'w-full border border-gray-300 rounded-md px-2 py-1.5 text-sm bg-white focus:ring-2 focus:ring-odc-500 focus:border-odc-500'

export default function SpringQuoteBuilder() {
  const [mode, setMode] = useState('spring_spec')
  const [customer, setCustomer] = useState(null)
  const [shaft, setShaft] = useState('1')
  const [finish, setFinish] = useState('oil_tempered')
  const [springs, setSprings] = useState([blankSpring()])
  const [door, setDoor] = useState({
    weight: '',
    widthFt: '',
    widthIn: '0',
    heightFt: '',
    heightIn: '0',
    lift: 'standard',
    highLift: '',
    cycles: '10000',
    drum: '',
    shaftMode: 'auto',
  })
  const [quoteNumber, setQuoteNumber] = useState('')
  const [plan, setPlan] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  function updateSpring(index, patch) {
    setSprings((rows) => rows.map((row, i) => (i === index ? { ...row, ...patch } : row)))
  }

  function payload(commit, addToExisting) {
    const body = {
      customer: customer?.bc_customer_id || undefined,
      finish,
      commit,
    }
    if (addToExisting && quoteNumber.trim()) body.quote_number = quoteNumber.trim()
    if (mode === 'door') {
      const width = (Number(door.widthFt) || 0) * 12 + (Number(door.widthIn) || 0)
      const height = (Number(door.heightFt) || 0) * 12 + (Number(door.heightIn) || 0)
      body.mode = 'door'
      body.door = {
        weight: Number(door.weight),
        width,
        height,
        lift: door.lift,
        cycles: Number(door.cycles) || 10000,
        drum: door.drum.trim() || undefined,
        high_lift_inches: door.lift === 'high_lift' ? Number(door.highLift) || 0 : 0,
      }
      if (door.shaftMode !== 'auto') body.shaft = door.shaftMode
      return body
    }
    body.shaft = shaft
    body.springs = springs.map((row) => ({
      wire: Number(row.wire),
      id: Number(row.id),
      length: Number(row.length),
      hand: row.hand,
      qty: Number(row.qty) || 1,
    }))
    return body
  }

  async function submit(commit, addToExisting) {
    setError('')
    setBusy(true)
    try {
      const res = await springBuilderApi.quote(payload(commit, addToExisting))
      setPlan(res.data)
      if (commit && res.data?.quote?.bc_quote_number) {
        setQuoteNumber(res.data.quote.bc_quote_number)
      }
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }

  const canCreate = Boolean(customer) && plan?.committable && !busy

  return (
    <div className="space-y-6">
      <div className="bg-white shadow rounded-lg p-6">
        <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold text-gray-900">Spring Builder</h1>
            <p className="mt-1 text-sm text-gray-500">
              Quote replacement torsion springs as wire, cones, and filler tube. Each part is its own line.
            </p>
          </div>
          <CustomerSelector selected={customer} onChange={setCustomer} />
        </div>

        <div className="mt-4 pt-4 border-t flex gap-2">
          {[
            { id: 'spring_spec', label: 'Spring spec' },
            { id: 'door', label: 'Size from door' },
          ].map((tab) => (
            <button
              key={tab.id}
              type="button"
              onClick={() => { setMode(tab.id); setPlan(null); setError('') }}
              className={`px-4 py-2 text-sm font-medium rounded-md border ${
                mode === tab.id
                  ? 'bg-odc-600 text-white border-odc-600'
                  : 'bg-white text-gray-700 border-gray-300 hover:bg-gray-50'
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>
      </div>

      {mode === 'spring_spec' ? (
        <div className="bg-white shadow rounded-lg p-6 space-y-4">
          <div className="flex flex-wrap gap-6">
            <Field label="Shaft size">
              <div className="flex rounded-md shadow-sm">
                {[
                  { value: '1', label: '1"' },
                  { value: '1.25', label: '1-1/4"' },
                ].map((option) => (
                  <button
                    key={option.value}
                    type="button"
                    onClick={() => setShaft(option.value)}
                    className={`px-4 py-1.5 text-sm border first:rounded-l-md last:rounded-r-md ${
                      shaft === option.value
                        ? 'bg-odc-600 text-white border-odc-600'
                        : 'bg-white text-gray-700 border-gray-300'
                    }`}
                  >
                    {option.label}
                  </button>
                ))}
              </div>
            </Field>
            <Field label="Wire finish">
              <select className={inputClass} value={finish} onChange={(event) => setFinish(event.target.value)}>
                <option value="oil_tempered">Oil tempered (SP11)</option>
                <option value="galvanized">Galvanized (SP10)</option>
              </select>
            </Field>
          </div>

          <div className="overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead>
                <tr className="text-left text-xs font-semibold text-gray-500 uppercase tracking-wide">
                  <th className="py-2 pr-3">Wire</th>
                  <th className="py-2 pr-3">Inside diameter</th>
                  <th className="py-2 pr-3">Length (in)</th>
                  <th className="py-2 pr-3">Wind</th>
                  <th className="py-2 pr-3">Qty</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {springs.map((row, index) => (
                  <tr key={index} className="border-t border-gray-100">
                    <td className="py-2 pr-3">
                      <select className={inputClass} value={row.wire} onChange={(event) => updateSpring(index, { wire: Number(event.target.value) })}>
                        {WIRES.map((wire) => (
                          <option key={wire} value={wire}>{wireLabel(wire)}</option>
                        ))}
                      </select>
                    </td>
                    <td className="py-2 pr-3">
                      <select className={inputClass} value={row.id} onChange={(event) => updateSpring(index, { id: Number(event.target.value) })}>
                        {COILS.map((coil) => (
                          <option key={coil.value} value={coil.value}>{coil.label}</option>
                        ))}
                      </select>
                    </td>
                    <td className="py-2 pr-3">
                      <input
                        className={inputClass}
                        type="number"
                        min="1"
                        placeholder="44"
                        value={row.length}
                        onChange={(event) => updateSpring(index, { length: event.target.value })}
                      />
                    </td>
                    <td className="py-2 pr-3">
                      <select className={inputClass} value={row.hand} onChange={(event) => updateSpring(index, { hand: event.target.value })}>
                        <option value="RH">RH</option>
                        <option value="LH">LH</option>
                      </select>
                    </td>
                    <td className="py-2 pr-3 w-20">
                      <input
                        className={inputClass}
                        type="number"
                        min="1"
                        value={row.qty}
                        onChange={(event) => updateSpring(index, { qty: event.target.value })}
                      />
                    </td>
                    <td className="py-2">
                      <button
                        type="button"
                        className="text-xs text-gray-500 hover:text-red-600"
                        onClick={() => setSprings((rows) => rows.filter((_, i) => i !== index))}
                        disabled={springs.length === 1}
                      >
                        Remove
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <button
            type="button"
            className="text-sm text-odc-700 hover:text-odc-900 font-medium"
            onClick={() => setSprings((rows) => [...rows, blankSpring()])}
          >
            Add spring
          </button>
          <p className="text-xs text-gray-500">1-3/4&quot; inside diameter is not offered. Open Distribution does not carry it.</p>
        </div>
      ) : (
        <div className="bg-white shadow rounded-lg p-6">
          <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
            <Field label="Door weight (lb)">
              <input className={inputClass} type="number" min="1" value={door.weight} onChange={(event) => setDoor({ ...door, weight: event.target.value })} />
            </Field>
            <Field label="Width">
              <div className="flex gap-2">
                <input className={inputClass} type="number" min="0" placeholder="ft" value={door.widthFt} onChange={(event) => setDoor({ ...door, widthFt: event.target.value })} />
                <input className={inputClass} type="number" min="0" max="11" placeholder="in" value={door.widthIn} onChange={(event) => setDoor({ ...door, widthIn: event.target.value })} />
              </div>
            </Field>
            <Field label="Height">
              <div className="flex gap-2">
                <input className={inputClass} type="number" min="0" placeholder="ft" value={door.heightFt} onChange={(event) => setDoor({ ...door, heightFt: event.target.value })} />
                <input className={inputClass} type="number" min="0" max="11" placeholder="in" value={door.heightIn} onChange={(event) => setDoor({ ...door, heightIn: event.target.value })} />
              </div>
            </Field>
            <Field label="Lift">
              <select className={inputClass} value={door.lift} onChange={(event) => setDoor({ ...door, lift: event.target.value })}>
                {LIFTS.map((lift) => <option key={lift.value} value={lift.value}>{lift.label}</option>)}
              </select>
            </Field>
            {door.lift === 'high_lift' && (
              <Field label="High lift (in)">
                <input className={inputClass} type="number" min="0" value={door.highLift} onChange={(event) => setDoor({ ...door, highLift: event.target.value })} />
              </Field>
            )}
            <Field label="Cycle life">
              <input className={inputClass} type="number" min="10000" step="5000" value={door.cycles} onChange={(event) => setDoor({ ...door, cycles: event.target.value })} />
            </Field>
            <Field label="Drum (optional)">
              <input className={inputClass} placeholder="D400-144" value={door.drum} onChange={(event) => setDoor({ ...door, drum: event.target.value })} />
            </Field>
            <Field label="Shaft">
              <select className={inputClass} value={door.shaftMode} onChange={(event) => setDoor({ ...door, shaftMode: event.target.value })}>
                <option value="auto">From door weight</option>
                <option value="1">1&quot;</option>
                <option value="1.25">1-1/4&quot;</option>
              </select>
            </Field>
            <Field label="Wire finish">
              <select className={inputClass} value={finish} onChange={(event) => setFinish(event.target.value)}>
                <option value="oil_tempered">Oil tempered (SP11)</option>
                <option value="galvanized">Galvanized (SP10)</option>
              </select>
            </Field>
          </div>
          <p className="mt-3 text-xs text-gray-500">
            Cycle life defaults to 10,000. A door over 2,000 lb uses a 1-1/4&quot; shaft unless you pick one.
            1-3/4&quot; ID springs are never quoted.
          </p>
        </div>
      )}

      <div className="bg-white shadow rounded-lg p-6">
        <div className="flex flex-col lg:flex-row lg:items-end gap-3">
          <button
            type="button"
            disabled={busy}
            onClick={() => submit(false, false)}
            className="inline-flex items-center px-4 py-2 text-sm font-medium rounded-md shadow-sm text-white bg-odc-600 hover:bg-odc-700 disabled:opacity-50"
          >
            {busy ? 'Working...' : 'Preview parts'}
          </button>
          <button
            type="button"
            disabled={!canCreate}
            onClick={() => submit(true, false)}
            className="inline-flex items-center px-4 py-2 text-sm font-medium rounded-md shadow-sm text-white bg-gray-800 hover:bg-gray-900 disabled:opacity-50"
          >
            Create quote
          </button>
          <div className="flex items-end gap-2 flex-1">
            <Field label="Add to quote">
              <input
                className={inputClass}
                placeholder="SQ-003132"
                value={quoteNumber}
                onChange={(event) => setQuoteNumber(event.target.value)}
              />
            </Field>
            <button
              type="button"
              disabled={!canCreate || !quoteNumber.trim()}
              onClick={() => submit(true, true)}
              className="inline-flex items-center px-4 py-2 text-sm font-medium rounded-md border border-gray-300 bg-white hover:bg-gray-50 disabled:opacity-50"
            >
              Add to quote
            </button>
          </div>
        </div>
        {error && <p className="mt-3 text-sm text-red-600">{error}</p>}
        {plan && !plan.committable && (
          <p className="mt-3 text-sm text-amber-700">A part could not be mapped. Nothing will be sent to Business Central until that is resolved.</p>
        )}
      </div>

      {plan && (
        <div className="space-y-4">
          <div className="bg-white shadow rounded-lg p-6">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h2 className="text-lg font-semibold text-gray-900">
                {plan.shaft} shaft
                {plan.customer?.price_group ? ` · ${plan.customer.price_group}` : ''}
              </h2>
              {plan.quote?.bc_quote_number && (
                <p className="text-sm font-medium text-green-700">
                  {plan.quote.created ? 'Created' : 'Updated'} {plan.quote.bc_quote_number}
                  {' '}({plan.quote.lines_added} lines)
                </p>
              )}
            </div>
            {plan.sizing && (
              <p className="mt-1 text-sm text-gray-600">
                {plan.sizing.weight_lb} lb · {plan.sizing.width_inches}&quot; × {plan.sizing.height_inches}&quot;
                {' '}· {plan.sizing.cycles.toLocaleString()} cycles
                {plan.sizing.drum ? ` · drum ${plan.sizing.drum}` : ''}
                {plan.sizing.turns != null ? ` · ${Number(plan.sizing.turns).toFixed(1)} turns` : ''}
              </p>
            )}
          </div>

          {plan.springs.map((spring) => (
            <div key={spring.index} className="bg-white shadow rounded-lg overflow-hidden">
              <div className="px-4 py-3 bg-gray-50 border-b border-gray-200">
                <h3 className="text-sm font-bold text-gray-800">{spring.label}</h3>
              </div>
              {spring.errors?.length > 0 && (
                <ul className="px-4 py-2 bg-red-50 text-sm text-red-700 list-disc list-inside">
                  {spring.errors.map((item) => <li key={item.message}>{item.message}</li>)}
                </ul>
              )}
              {spring.notes?.length > 0 && (
                <ul className="px-4 py-2 bg-amber-50 text-sm text-amber-800 list-disc list-inside">
                  {spring.notes.map((note) => <li key={note}>{note}</li>)}
                </ul>
              )}
              <table className="min-w-full text-sm">
                <thead>
                  <tr className="text-left text-xs font-semibold text-gray-500 uppercase">
                    <th className="px-4 py-2">Item</th>
                    <th className="px-4 py-2">Description</th>
                    <th className="px-4 py-2 text-right">Qty</th>
                    <th className="px-4 py-2 text-right">Unit price</th>
                    <th className="px-4 py-2 text-right">Extended</th>
                    <th className="px-4 py-2 text-right">On hand</th>
                  </tr>
                </thead>
                <tbody>
                  {spring.lines.filter((line) => line.role !== 'header').map((line) => (
                    <tr key={`${line.role}-${line.part_number}`} className="border-t border-gray-100">
                      <td className="px-4 py-2 font-mono text-xs">{line.part_number}</td>
                      <td className="px-4 py-2 text-gray-700">{line.description}</td>
                      <td className="px-4 py-2 text-right">{line.quantity} {line.uom || ''}</td>
                      <td className="px-4 py-2 text-right">{money(line.unit_price)}</td>
                      <td className="px-4 py-2 text-right">{money(extendedPrice(line))}</td>
                      <td className="px-4 py-2 text-right">
                        {line.on_hand == null ? '—' : line.on_hand}
                        {line.short && (
                          <span className="ml-2 px-2 py-0.5 rounded-full bg-red-100 text-red-700 text-xs font-semibold">Short</span>
                        )}
                      </td>
                    </tr>
                  ))}
                  <tr className="border-t-2 border-gray-300 bg-gray-50">
                    <td className="px-4 py-3 font-semibold text-gray-900" colSpan={4}>Subtotal</td>
                    <td className="px-4 py-3 text-right font-semibold text-gray-900">{money(springSubtotal(spring))}</td>
                    <td />
                  </tr>
                </tbody>
              </table>
            </div>
          ))}

          <div className="bg-white shadow rounded-lg px-6 py-4 flex items-center justify-between">
            <h2 className="text-lg font-semibold text-gray-900">Grand total</h2>
            <p className="text-lg font-semibold text-gray-900">{money(grandTotal(plan))}</p>
          </div>

          {plan.warnings?.filter((item) => item.code === 'stock_short' || item.code === 'stock_unavailable').map((item) => (
            <p key={item.message} className="text-sm text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-4 py-2">
              {item.message}
            </p>
          ))}
        </div>
      )}
    </div>
  )
}
