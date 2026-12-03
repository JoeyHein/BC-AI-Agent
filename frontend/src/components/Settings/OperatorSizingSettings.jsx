import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { settingsApi } from '../../api/client'

function blankRow() {
  return {
    id: '',
    brand: 'LiftMaster',
    family: '',
    model: '',
    bc_part_numbers: [],
    hp: null,
    hp_label: null,
    operator_type: 'trolley',
    duty: null,
    lift_types: null,
    max_weight_lb: null,
    area_by_class: null,
    max_height_ft: null,
    max_width_ft: null,
    cycles_per_hour: null,
    cycles_per_day: null,
    voltage: null,
    assumed: {},
    todo: [],
    source_url: '',
    notes: '',
  }
}

export default function OperatorSizingSettings() {
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: ['operator-sizing-admin'],
    queryFn: async () => (await settingsApi.getOperatorSizing()).data,
  })
  const document = query.data?.data
  const [settings, setSettings] = useState(null)
  const [operators, setOperators] = useState([])
  const [editing, setEditing] = useState(null)
  const [message, setMessage] = useState('')

  useEffect(() => {
    if (!document) return
    setSettings({ ...document.settings })
    setOperators(document.operators || [])
  }, [document])

  const save = useMutation({
    mutationFn: (body) => settingsApi.saveOperatorSizing(body),
    onSuccess: () => {
      setMessage('Saved.')
      queryClient.invalidateQueries({ queryKey: ['operator-sizing-admin'] })
    },
    onError: (error) => {
      setMessage(error?.response?.data?.detail || 'Save failed.')
    },
  })

  const reset = useMutation({
    mutationFn: () => settingsApi.resetOperatorSizing(),
    onSuccess: () => {
      setMessage('Restored the published seed.')
      setEditing(null)
      queryClient.invalidateQueries({ queryKey: ['operator-sizing-admin'] })
    },
  })

  if (!settings) {
    return <p className="text-sm text-gray-500">Loading operator charts…</p>
  }

  function commitEdit() {
    let area = null
    if (editing.area_text && editing.area_text.trim()) {
      try {
        area = JSON.parse(editing.area_text)
      } catch (err) {
        setMessage('Area by door class must be JSON.')
        return
      }
    }
    const row = {
      ...editing,
      bc_part_numbers: String(editing.bc_part_numbers_text || '')
        .split(/[\s,]+/)
        .map((part) => part.trim())
        .filter(Boolean),
      area_by_class: area,
      hp: editing.hp === '' || editing.hp == null ? null : Number(editing.hp),
      max_weight_lb: editing.max_weight_lb === '' || editing.max_weight_lb == null ? null : Number(editing.max_weight_lb),
      max_height_ft: editing.max_height_ft === '' || editing.max_height_ft == null ? null : Number(editing.max_height_ft),
      max_width_ft: editing.max_width_ft === '' || editing.max_width_ft == null ? null : Number(editing.max_width_ft),
      cycles_per_hour: editing.cycles_per_hour === '' || editing.cycles_per_hour == null ? null : Number(editing.cycles_per_hour),
      cycles_per_day: editing.cycles_per_day === '' || editing.cycles_per_day == null ? null : Number(editing.cycles_per_day),
      lift_types: editing.lift_types_text
        ? String(editing.lift_types_text).split(/[\s,]+/).filter(Boolean)
        : null,
      todo: editing.todo_text ? String(editing.todo_text).split(/[\s,]+/).filter(Boolean) : [],
    }
    delete row.bc_part_numbers_text
    delete row.area_text
    delete row.lift_types_text
    delete row.todo_text
    const next = operators.some((item) => item.id === row.id && editing._existing)
      ? operators.map((item) => (item.id === editing._originalId ? row : item))
      : [...operators.filter((item) => item.id !== row.id), row]
    setOperators(next)
    setEditing(null)
  }

  function startEdit(row) {
    setEditing({
      ...row,
      _existing: true,
      _originalId: row.id,
      bc_part_numbers_text: (row.bc_part_numbers || []).join(', '),
      area_text: row.area_by_class ? JSON.stringify(row.area_by_class, null, 2) : '',
      lift_types_text: (row.lift_types || []).join(', '),
      todo_text: (row.todo || []).join(', '),
    })
  }

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-lg font-medium text-gray-900">Operator sizing</h2>
        <p className="text-sm text-gray-500">
          Published LiftMaster and Nice/Micanan limits. A blank capacity stays unpublished and that operator is not offered. TODO marks a value that is not on the chart.
        </p>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <label className="text-sm text-gray-700">
          Default openings per day
          <input
            type="number"
            min="0"
            aria-label="Default openings per day"
            value={settings.default_cycles_per_day}
            onChange={(e) => setSettings({ ...settings, default_cycles_per_day: Number(e.target.value) })}
            className="mt-1 block w-full rounded-md border-gray-300"
          />
        </label>
        <label className="text-sm text-gray-700">
          Weight margin %
          <input
            type="number"
            min="0"
            aria-label="Weight margin percent"
            value={settings.weight_margin_pct}
            onChange={(e) => setSettings({ ...settings, weight_margin_pct: Number(e.target.value) })}
            className="mt-1 block w-full rounded-md border-gray-300"
          />
        </label>
        <label className="text-sm text-gray-700">
          Quote check
          <select
            aria-label="Operator sizing enforcement"
            value={settings.enforcement}
            onChange={(e) => setSettings({ ...settings, enforcement: e.target.value })}
            className="mt-1 block w-full rounded-md border-gray-300"
          >
            <option value="warn">Warn only</option>
            <option value="block">Block the quote</option>
          </select>
        </label>
      </div>

      <div className="flex gap-2">
        <button
          type="button"
          onClick={() => save.mutate({
            ...document,
            settings,
            operators,
          })}
          className="px-3 py-1.5 text-sm font-medium rounded-md bg-odc-600 text-white"
        >
          Save charts
        </button>
        <button
          type="button"
          onClick={() => {
            if (window.confirm('Restore the published seed and drop admin edits?')) reset.mutate()
          }}
          className="px-3 py-1.5 text-sm font-medium rounded-md border border-gray-300"
        >
          Reset to published seed
        </button>
        <button
          type="button"
          onClick={() => setEditing({ ...blankRow(), bc_part_numbers_text: '', area_text: '', lift_types_text: '', todo_text: '', _existing: false })}
          className="px-3 py-1.5 text-sm font-medium rounded-md border border-gray-300"
        >
          Add row
        </button>
      </div>
      {message && <p className="text-sm text-gray-700">{typeof message === 'string' ? message : JSON.stringify(message)}</p>}

      <div className="overflow-x-auto border border-gray-200 rounded-lg">
        <table className="min-w-full text-sm">
          <thead className="bg-gray-50 text-left text-xs uppercase text-gray-500">
            <tr>
              <th className="px-3 py-2">Brand</th>
              <th className="px-3 py-2">Model</th>
              <th className="px-3 py-2">Type</th>
              <th className="px-3 py-2">HP</th>
              <th className="px-3 py-2">Max lb</th>
              <th className="px-3 py-2">Cycles/day</th>
              <th className="px-3 py-2">TODO</th>
              <th className="px-3 py-2"></th>
            </tr>
          </thead>
          <tbody>
            {operators.map((row) => (
              <tr key={row.id} className="border-t border-gray-100">
                <td className="px-3 py-2">{row.brand}</td>
                <td className="px-3 py-2">{row.model}</td>
                <td className="px-3 py-2">{row.operator_type}</td>
                <td className="px-3 py-2">{row.hp_label || row.hp || '—'}</td>
                <td className="px-3 py-2">{row.max_weight_lb ?? '—'}</td>
                <td className="px-3 py-2">
                  {row.cycles_per_day ?? '—'}
                  {row.assumed?.cycles_per_day ? ' assumed' : ''}
                </td>
                <td className="px-3 py-2 text-amber-700">{(row.todo || []).join(', ')}</td>
                <td className="px-3 py-2 text-right">
                  <button type="button" className="text-odc-700" onClick={() => startEdit(row)}>Edit</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {editing && (
        <div className="border border-gray-200 rounded-lg p-4 space-y-3">
          <h3 className="font-medium text-gray-900">{editing._existing ? `Edit ${editing.model}` : 'New row'}</h3>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            {[
              ['id', 'Id'],
              ['brand', 'Brand'],
              ['model', 'Model'],
              ['family', 'Family'],
              ['operator_type', 'Type'],
              ['duty', 'Duty'],
              ['hp', 'HP number'],
              ['hp_label', 'HP label'],
              ['max_weight_lb', 'Max weight lb'],
              ['max_height_ft', 'Max height ft'],
              ['max_width_ft', 'Max width ft'],
              ['cycles_per_hour', 'Cycles per hour'],
              ['cycles_per_day', 'Cycles per day'],
              ['voltage', 'Voltage'],
              ['source_url', 'Source URL'],
            ].map(([key, label]) => (
              <label key={key} className="text-xs text-gray-600">
                {label}
                <input
                  aria-label={label}
                  value={editing[key] ?? ''}
                  onChange={(e) => setEditing({ ...editing, [key]: e.target.value })}
                  className="mt-1 block w-full rounded-md border-gray-300 text-sm"
                />
              </label>
            ))}
          </div>
          <label className="block text-xs text-gray-600">
            BC part numbers
            <input
              aria-label="BC part numbers"
              value={editing.bc_part_numbers_text || ''}
              onChange={(e) => setEditing({ ...editing, bc_part_numbers_text: e.target.value })}
              className="mt-1 block w-full rounded-md border-gray-300 text-sm"
            />
          </label>
          <label className="block text-xs text-gray-600">
            Lift types allowed (blank means the chart does not restrict lift)
            <input
              aria-label="Lift types"
              value={editing.lift_types_text || ''}
              onChange={(e) => setEditing({ ...editing, lift_types_text: e.target.value })}
              className="mt-1 block w-full rounded-md border-gray-300 text-sm"
            />
          </label>
          <label className="block text-xs text-gray-600">
            TODO fields
            <input
              aria-label="TODO fields"
              value={editing.todo_text || ''}
              onChange={(e) => setEditing({ ...editing, todo_text: e.target.value })}
              className="mt-1 block w-full rounded-md border-gray-300 text-sm"
            />
          </label>
          <label className="block text-xs text-gray-600">
            Area by door class (JSON, or blank if unpublished)
            <textarea
              aria-label="Area by door class"
              rows={6}
              value={editing.area_text || ''}
              onChange={(e) => setEditing({ ...editing, area_text: e.target.value })}
              className="mt-1 block w-full rounded-md border-gray-300 font-mono text-xs"
            />
          </label>
          <label className="block text-xs text-gray-600">
            Notes
            <textarea
              aria-label="Notes"
              rows={3}
              value={editing.notes || ''}
              onChange={(e) => setEditing({ ...editing, notes: e.target.value })}
              className="mt-1 block w-full rounded-md border-gray-300 text-sm"
            />
          </label>
          <div className="flex gap-2">
            <button type="button" onClick={commitEdit} className="px-3 py-1.5 text-sm rounded-md bg-odc-600 text-white">
              Update table
            </button>
            {editing._existing && (
              <button
                type="button"
                onClick={() => {
                  setOperators(operators.filter((item) => item.id !== editing._originalId))
                  setEditing(null)
                }}
                className="px-3 py-1.5 text-sm rounded-md border border-red-300 text-red-700"
              >
                Remove row
              </button>
            )}
            <button type="button" onClick={() => setEditing(null)} className="px-3 py-1.5 text-sm rounded-md border border-gray-300">
              Cancel
            </button>
          </div>
          <p className="text-xs text-gray-500">Update table changes this screen. Save charts writes it.</p>
        </div>
      )}
    </div>
  )
}
