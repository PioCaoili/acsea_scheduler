import { useEffect, useMemo, useState } from 'react'
import type { FormField } from './FormModal'
import TimeSuggestionInput from './TimeSuggestionInput'
import { useUIStore } from '../store'

export interface BulkEditRow {
  id: string | number
  [key: string]: any
}

interface BulkEditModalProps {
  title: string
  isOpen: boolean
  fields: FormField[]
  rows: BulkEditRow[]
  onClose: () => void
  onSubmit: (rows: BulkEditRow[]) => void
  isLoading?: boolean
  error?: string
  rowLabel?: (row: BulkEditRow) => string

  /**
   * Optional hook to dynamically adjust a field (typically its options) based on
   * the current values.
   */
  resolveField?: (field: FormField, ctx: { mode: 'bulk' | 'row'; values: Record<string, any>; row?: BulkEditRow }) => FormField

  /** Tailwind max-width class for the modal content. Defaults to 'max-w-3xl'. */
  maxWidthClassName?: string
}

export default function BulkEditModal({
  title,
  isOpen,
  fields,
  rows,
  onClose,
  onSubmit,
  isLoading = false,
  error,
  rowLabel,
  maxWidthClassName,
  resolveField,
}: BulkEditModalProps) {
  const sidebarOpen = useUIStore((s) => s.sidebarOpen)
  
  const [showApplyToast, setShowApplyToast] = useState(false)

  const rowsKey = useMemo(() => {
    // Stable key based on ids only; avoids re-initializing form state when the
    // parent recreates the rows array on each render.
    return rows
      .map((r) => String(r.id))
      .sort()
      .join('|')
  }, [rows])

  const initialValuesById = useMemo(() => {
    const init: Record<string | number, Record<string, any>> = {}
    for (const r of rows) {
      const base: Record<string, any> = {}
      for (const f of fields) {
        const current = r[f.name]
        base[f.name] =
          current ??
          f.defaultValue ??
          (f.type === 'checkbox' ? false : f.type === 'multiselect' ? [] : '')
      }
      init[r.id] = base
    }
    return init
  }, [rowsKey, fields])

  const [valuesById, setValuesById] = useState<Record<string | number, Record<string, any>>>(initialValuesById)

  const [bulkEnabled, setBulkEnabled] = useState<Record<string, boolean>>({})
  const [bulkValues, setBulkValues] = useState<Record<string, any>>({})

  const normalizeSharingMode = (v: any) => (String(v || 'single') === 'shared' ? 'shared' : 'single')
  const fieldsForMode = (mode: string) =>
    fields.filter((f) => {
      if (f.name === 'department_ids') return mode === 'shared'
      if (f.name === 'department_id') return mode !== 'shared'
      return true
    })

  useEffect(() => {
    if (!isOpen) return
    setValuesById(initialValuesById)
  }, [initialValuesById, isOpen])

  useEffect(() => {
    if (!isOpen) return
    const enabledInit: Record<string, boolean> = {}
    const valuesInit: Record<string, any> = {}
    for (const f of fields) {
      enabledInit[f.name] = false
      valuesInit[f.name] = f.defaultValue ?? (f.type === 'checkbox' ? false : f.type === 'multiselect' ? [] : '')
    }
    setBulkEnabled(enabledInit)
    setBulkValues(valuesInit)
  }, [isOpen, fields])

  useEffect(() => {
    if (!isOpen) return
    if (!resolveField) return
    if (rows.length === 0 || fields.length === 0) return

    // Keep select values valid when dynamic option sets change.
    // Also auto-select when only one option is available.
    setValuesById((prev) => {
      let changed = false
      const next: Record<string | number, Record<string, any>> = { ...prev }

      for (const r of rows) {
        const currentRow = next[r.id] || {}
        let updatedRow: Record<string, any> | null = null

        for (const f of fieldsForMode(normalizeSharingMode(currentRow?.sharing_mode ?? (r as any)?.sharing_mode))) {
          if (f.type !== 'select') continue

          const resolved = resolveField(f, { mode: 'row', values: currentRow, row: r })
          const opts = resolved.options || []
          const allowed = new Set(opts.map((o: any) => String(o.value)))
          const v = currentRow[f.name]
          const vStr = v === '' || v == null ? '' : String(v)

          if (vStr && !allowed.has(vStr)) {
            if (!updatedRow) updatedRow = { ...currentRow }
            updatedRow[f.name] = ''
            changed = true
          }

          if ((!vStr || !allowed.has(vStr)) && opts.length === 1) {
            const only = String(opts[0].value)
            if (only) {
              if (!updatedRow) updatedRow = { ...currentRow }
              updatedRow[f.name] = only
              changed = true
            }
          }
        }

        if (updatedRow) next[r.id] = updatedRow
      }

      return changed ? next : prev
    })
  }, [fields, isOpen, resolveField, rows])

  if (!isOpen) return null

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    const updated = rows.map((r) => ({ id: r.id, ...valuesById[r.id] }))
    onSubmit(updated)
  }

  const setValue = (id: string | number, name: string, value: any) => {
    setValuesById((prev) => ({
      ...prev,
      [id]: { ...(prev[id] || {}), [name]: value },
    }))
  }

  const anyBulkEnabled = fieldsForMode(normalizeSharingMode(bulkValues.sharing_mode))
    .filter((f) => !f.disabled)
    .some((f) => Boolean(bulkEnabled[f.name]))

  const applyBulkToAll = () => {
    if (rows.length === 0) return

    const overrides: Record<string, any> = {}

    for (const f of fieldsForMode(normalizeSharingMode(bulkValues.sharing_mode))) {
      if (f.disabled) continue
      if (!bulkEnabled[f.name]) continue
      overrides[f.name] = bulkValues[f.name]
    }

    setValuesById((prev) => {
      const next: Record<string | number, Record<string, any>> = { ...prev }

      for (const r of rows) {
        next[r.id] = { ...(next[r.id] || {}), ...overrides }
      }

      return next
    })

    // Show success toast
    setShowApplyToast(true)
    setTimeout(() => setShowApplyToast(false), 2500)
  }

  const bulkMode = normalizeSharingMode(bulkValues.sharing_mode)
  const resolvedMaxWidthClassName = maxWidthClassName || 'max-w-3xl'

  return (
    <div className="fixed inset-0 z-50 flex">
      {sidebarOpen ? <div className="hidden md:block w-72" /> : null}
      <div className="flex-1 bg-black/45 backdrop-blur-[2px] flex items-center justify-center p-4">
        <div className={`bg-white rounded-lg shadow-lg w-full ${resolvedMaxWidthClassName} max-h-[90vh] overflow-y-auto`}>
        {/* Header */}        
        {showApplyToast && (
            <div className="absolute top-6 right-6 bg-green-600 text-white text-sm px-4 py-2 rounded-lg shadow-lg">
              Applied to all sections!
            </div>
          )}
        
        <div className="flex items-center justify-between p-6 border-b border-gray-200 sticky top-0 bg-white">
          <h2 className="text-xl font-bold text-gray-900">{title}</h2>
        </div>

        <form onSubmit={handleSubmit} className="p-5 space-y-4">
          {error && (
            <div className="p-3 bg-red-50 border border-red-200 text-red-700 rounded-lg text-sm">{error}</div>
          )}

          {rows.length > 0 && fields.length > 0 && (
            <div className="rounded-lg border border-gray-200 bg-gray-50 p-4">
              <div className="flex items-center justify-between gap-3 mb-3">
                <div className="text-sm font-semibold text-gray-700">Apply same values to all selected</div>
                <button
                  type="button"
                  // className="btn btn-sm btn-apply-to-all"
                  className="btn btn-sm btn-apply-to-all active:scale-95 transition-transform"
                  disabled={isLoading || !anyBulkEnabled}
                  onClick={applyBulkToAll}
                  title="Apply enabled fields to all selected rows"
                >
                  Apply to all
                </button>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {fieldsForMode(bulkMode).map((field) => {
                  const enabled = Boolean(bulkEnabled[field.name])
                  const fieldDisabled = Boolean(field.disabled)
                  const resolvedField = resolveField
                    ? resolveField(field, { mode: 'bulk', values: bulkValues })
                    : field
                  return (
                    <div
                      key={field.name}
                      className={
                        field.colSpan === 2
                          ? 'flex gap-3 items-start md:col-span-2'
                          : 'flex gap-3 items-start'
                      }
                    >
                      <label className="flex items-center gap-2 pt-6 select-none">
                        <input
                          type="checkbox"
                          checked={enabled}
                          onChange={(e) =>
                            setBulkEnabled((prev) => ({ ...prev, [field.name]: e.target.checked }))
                          }
                          disabled={fieldDisabled || isLoading}
                          className="w-4 h-4 border border-gray-300 rounded focus:ring-2 focus:ring-blue-500"
                          aria-label={`Enable bulk set for ${field.label}`}
                        />
                        <span className={fieldDisabled ? 'text-sm text-gray-600 opacity-60' : 'text-sm text-gray-600'}>
                          Set
                        </span>
                      </label>

                      <div className={enabled ? 'flex-1' : 'flex-1 opacity-60'}>
                        <FieldControl
                          field={resolvedField}
                          value={bulkValues[field.name]}
                          onChange={(v) => setBulkValues((prev) => ({ ...prev, [field.name]: v }))}
                          disabled={fieldDisabled || !enabled || isLoading}
                          idPrefix="bulk"
                        />
                      </div>
                    </div>
                  )
                })}
              </div>
            </div>
          )}

          {rows.length === 0 ? (
            <div className="text-sm text-gray-600">No rows selected.</div>
          ) : (
            <div className="space-y-6">
              {rows.map((row) => (
                <div key={String(row.id)} className="border border-gray-200 rounded-lg">
                  <div className="px-4 py-3 bg-gray-50 border-b border-gray-200 text-sm font-semibold text-gray-700">
                    {rowLabel ? rowLabel(row) : `#${String(row.id)}`}
                  </div>

                  <div className="p-4 grid grid-cols-1 md:grid-cols-2 gap-3">
                    {fieldsForMode(
                      normalizeSharingMode((valuesById[row.id] ?? {})?.sharing_mode ?? (row as any)?.sharing_mode)
                    ).map((field) => (
                      <div
                        key={field.name}
                        className={
                          field.colSpan === 2
                            ? 'md:col-span-2'
                            : undefined
                        }
                      >
                        <FieldControl
                          field={resolveField ? resolveField(field, { mode: 'row', values: (valuesById[row.id] ?? {}), row }) : field}
                          value={(valuesById[row.id] ?? {})[field.name]}
                          onChange={(v) => setValue(row.id, field.name, v)}
                          disabled={Boolean(field.disabled) || isLoading}
                          idPrefix={`row-${String(row.id)}`}
                        />
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}

          <div className="flex items-center justify-end gap-3 mt-6 pt-4 border-t border-gray-200">
            <button type="button" onClick={onClose} className="px-5 py-2.5 text-sm font-medium text-gray-600 hover:text-gray-800 hover:bg-gray-200 rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed" disabled={isLoading}>
              Cancel
            </button>
            <button type="submit" className="px-5 py-2.5 text-sm font-medium text-white bg-[color:var(--color-primary)] hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed rounded-lg shadow-sm transition-all" disabled={isLoading || rows.length === 0}>
              {isLoading ? 'Saving...' : 'Save All'}
            </button>
          </div>
        </form>
        </div>
      </div>
    </div>
  )
}

function FieldControl({
  field,
  value,
  onChange,
  disabled = false,
  idPrefix,
}: {
  field: FormField
  value: any
  onChange: (v: any) => void
  disabled?: boolean
  idPrefix?: string
}) {
  const baseClasses =
    'w-full px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-blue-500'

  const [multiSearch, setMultiSearch] = useState('')

  const normalizedMultiValue = (v: any): string[] => {
    if (Array.isArray(v)) return v.map(String)
    if (v == null || v === '') return []
    return [String(v)]
  }

  const allMultiOptions = field.options || []
  const selectedMulti = new Set(normalizedMultiValue(value))
  const filteredMultiOptions = useMemo(() => {
    const query = String(multiSearch || '').trim().toLowerCase()
    if (!query) return allMultiOptions

    const byQuery = allMultiOptions.filter((o: any) => {
      const label = String(o?.label || '').toLowerCase()
      const group = String(o?.group || '').toLowerCase()
      return label.includes(query) || group.includes(query)
    })

    const selectedOpts = allMultiOptions.filter((o: any) => selectedMulti.has(String(o.value)))
    const merged: any[] = []
    const seen = new Set<string>()
    for (const o of selectedOpts.concat(byQuery)) {
      const k = String(o.value)
      if (seen.has(k)) continue
      seen.add(k)
      merged.push(o)
    }
    return merged
  }, [allMultiOptions, multiSearch, value])

  const renderMultiSelectOptions = () => {
    const opts = filteredMultiOptions
    const hasGroups = opts.some((o: any) => Boolean(o?.group && String(o.group).trim()))
    const selected = selectedMulti

    const toggle = (v: string) => {
      const next = new Set(normalizedMultiValue(value))
      if (next.has(v)) next.delete(v)
      else next.add(v)
      onChange(Array.from(next))
    }

    if (!hasGroups) {
      return (
        <div className="max-h-40 overflow-y-auto p-2 space-y-1">
          {opts.length === 0 ? (
            <div className="text-sm text-gray-500 px-2 py-1">No options</div>
          ) : (
            opts.map((opt: any) => {
              const v = String(opt.value)
              const checked = selected.has(v)
              const id = `ms-${field.name}-${v}`
              return (
                <label
                  key={v}
                  htmlFor={id}
                  className={
                    disabled
                      ? 'flex items-center gap-2 px-2 py-1 rounded opacity-60 cursor-not-allowed'
                      : 'flex items-center gap-2 px-2 py-1 rounded cursor-pointer hover:bg-gray-50'
                  }
                >
                  <input
                    id={id}
                    type="checkbox"
                    checked={checked}
                    disabled={disabled}
                    onChange={() => toggle(v)}
                    className="w-4 h-4 border border-gray-300 rounded focus:ring-2 focus:ring-blue-500"
                  />
                  <span className="text-sm text-gray-700">{opt.label}</span>
                </label>
              )
            })
          )}
        </div>
      )
    }

    const groups = new Map<string, any[]>()
    for (const opt of opts as any[]) {
      const g = String(opt.group || 'Other').trim() || 'Other'
      if (!groups.has(g)) groups.set(g, [])
      groups.get(g)!.push(opt)
    }

    const preferred = String((field as any).preferredGroup || '').trim()
    const groupLabels = Array.from(groups.keys()).sort((a, b) => {
      if (preferred) {
        const ap = a === preferred
        const bp = b === preferred
        if (ap !== bp) return ap ? -1 : 1
      }
      return a.localeCompare(b)
    })

    return (
      <div className="max-h-48 overflow-y-auto p-2 space-y-2">
        {groupLabels.map((g) => {
          const items = groups.get(g) || []
          return (
            <div key={g} className="space-y-1">
              <div className="px-2 pt-1 text-xs font-semibold text-gray-500">{g}</div>
              {items.map((opt: any) => {
                const v = String(opt.value)
                const checked = selected.has(v)
                const id = `ms-${field.name}-${g}-${v}`
                return (
                  <label
                    key={v}
                    htmlFor={id}
                    className={
                      disabled
                        ? 'flex items-center gap-2 px-2 py-1 rounded opacity-60 cursor-not-allowed'
                        : 'flex items-center gap-2 px-2 py-1 rounded cursor-pointer hover:bg-gray-50'
                    }
                  >
                    <input
                      id={id}
                      type="checkbox"
                      checked={checked}
                      disabled={disabled}
                      onChange={() => toggle(v)}
                      className="w-4 h-4 border border-gray-300 rounded focus:ring-2 focus:ring-blue-500"
                    />
                    <span className="text-sm text-gray-700">{opt.label}</span>
                  </label>
                )
              })}
            </div>
          )
        })}
      </div>
    )
  }

  if (field.type === 'textarea') {
    return (
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-1">
          {field.label}
          {field.required && <span className="text-red-500">*</span>}
        </label>
        <div title={field.title}>
          <textarea
            name={field.name}
            value={value ?? ''}
            onChange={(e) => onChange(e.target.value)}
            placeholder={field.placeholder}
            title={field.title}
            required={field.required}
            disabled={disabled}
            className={`${baseClasses} min-h-24 resize-none`}
          />
        </div>
      </div>
    )
  }

  if (field.type === 'time') {
    return (
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-1">
          {field.label}
          {field.required && <span className="text-red-500">*</span>}
        </label>
        <div title={field.title}>
          <TimeSuggestionInput
            value={String(value ?? '')}
            onChange={onChange}
            placeholder={field.placeholder}
            disabled={disabled}
          />
        </div>
      </div>
    )
  }

  if (field.type === 'multiselect') {
    return (
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-1">
          {field.label}
          {field.required && <span className="text-red-500">*</span>}
        </label>

        <div title={field.title} className="w-full border border-gray-300 rounded-lg focus-within:ring-2 focus-within:ring-blue-500">
          {(field as any).searchable ? (
            <div className="p-2 border-b border-gray-200 bg-white">
              <input
                type="text"
                value={multiSearch}
                onChange={(e) => setMultiSearch(e.target.value)}
                placeholder={(field as any).searchPlaceholder || 'Search...'}
                disabled={disabled}
                className="w-full px-2.5 py-2 border border-gray-200 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
              />
            </div>
          ) : null}
          {renderMultiSelectOptions()}
        </div>
      </div>
    )
  }

  if (field.type === 'select') {
    const opts = field.options || []
    const hasGroups = opts.some((o: any) => Boolean(o?.group && String(o.group).trim()))

    if (!hasGroups) {
      return (
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">
            {field.label}
            {field.required && <span className="text-red-500">*</span>}
          </label>
          <div title={field.title}>
            <select
              name={field.name}
              value={value ?? ''}
              onChange={(e) => onChange(e.target.value)}
              title={field.title}
              required={field.required}
              disabled={disabled}
              className={baseClasses}
            >
              <option value="">Select {field.label}</option>
              {opts.map((opt: any) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        </div>
      )
    }

    const groups = new Map<string, typeof opts>()
    for (const opt of opts as any[]) {
      const g = String((opt as any).group || 'Other').trim() || 'Other'
      if (!groups.has(g)) groups.set(g, [])
      groups.get(g)!.push(opt)
    }

    const groupOrderKey = (g: string): number => {
      const gg = String(g || '').trim()

      // Desired paired-day ordering (MW, TTh, FSa).
      const pairOrder: Record<string, number> = {
        'Mon/Wed': 0,
        'Tue/Thu': 1,
        'Fri/Sat': 2,
      }
      if (gg in pairOrder) return 10 + pairOrder[gg]

      // Desired weekday ordering (Mon..Sat).
      const dayOrder: Record<string, number> = {
        Monday: 0,
        Tuesday: 1,
        Wednesday: 2,
        Thursday: 3,
        Friday: 4,
        Saturday: 5,
        Sunday: 6,
      }
      if (gg in dayOrder) return 100 + dayOrder[gg]

      // Duration groups like "1.5h each".
      const m = gg.match(/^\s*(\d+(?:\.\d+)?)h\s+each\s*$/i)
      if (m) return 200 + Math.round(Number(m[1]) * 10)

      if (gg.toLowerCase() === 'other') return 10_000
      return 1000
    }

    const groupLabels = Array.from(groups.keys()).sort((a, b) => {
      const ka = groupOrderKey(a)
      const kb = groupOrderKey(b)
      if (ka !== kb) return ka - kb
      return a.localeCompare(b)
    })

    return (
      <div>
        <label className="block text-sm font-medium text-gray-700 mb-1">
          {field.label}
          {field.required && <span className="text-red-500">*</span>}
        </label>
        <div title={field.title}>
          <select
            name={field.name}
            value={value ?? ''}
            onChange={(e) => onChange(e.target.value)}
            title={field.title}
            required={field.required}
            disabled={disabled}
            className={baseClasses}
          >
            <option value="">Select {field.label}</option>
            {groupLabels.map((g) => (
              <optgroup key={g} label={g}>
                {(groups.get(g) || []).map((opt: any) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </optgroup>
            ))}
          </select>
        </div>
      </div>
    )
  }

  if (field.type === 'checkbox') {
    const inputId = `${idPrefix || 'chk'}-${field.name}`
    const inline = Boolean(field.inlineLabel)
    return (
      <div title={field.title}>
        {inline ? (
          <label
            htmlFor={inputId}
            className={
              disabled
                ? 'flex items-center gap-2 opacity-60 cursor-not-allowed select-none'
                : 'flex items-center gap-2 cursor-pointer select-none'
            }
          >
            <input
              id={inputId}
              type="checkbox"
              checked={Boolean(value)}
              onChange={(e) => onChange(e.target.checked)}
              disabled={disabled}
              className="w-4 h-4 border border-gray-300 rounded focus:ring-2 focus:ring-blue-500"
              title={field.title}
            />
            <span className="text-sm font-medium text-gray-700">{field.label}</span>
            {field.required && <span className="text-red-500">*</span>}
          </label>
        ) : (
          <>
            <label htmlFor={inputId} className="block text-sm font-medium text-gray-700 mb-1">
              {field.label}
              {field.required && <span className="text-red-500">*</span>}
            </label>
            <input
              id={inputId}
              type="checkbox"
              checked={Boolean(value)}
              onChange={(e) => onChange(e.target.checked)}
              disabled={disabled}
              className="w-4 h-4 border border-gray-300 rounded focus:ring-2 focus:ring-blue-500"
              title={field.title}
            />
          </>
        )}
      </div>
    )
  }

  return (
    <div>
      <label className="block text-sm font-medium text-gray-700 mb-1">
        {field.label}
        {field.required && <span className="text-red-500">*</span>}
      </label>
      <div title={field.title}>
        <input
          type={field.type}
          name={field.name}
          value={value ?? ''}
          onChange={(e) => onChange(e.target.value)}
          placeholder={field.placeholder}
          title={field.title}
          required={field.required}
          disabled={disabled}
          min={field.type === 'number' ? field.min : undefined}
          max={field.type === 'number' ? field.max : undefined}
          step={field.type === 'number' ? field.step : undefined}
          className={baseClasses}
        />
      </div>
    </div>
  )
}
