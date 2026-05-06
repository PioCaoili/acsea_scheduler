import { useMemo, useState, type FormEvent } from 'react'
import { Eye, EyeOff } from 'lucide-react'
import TimeSuggestionInput from './TimeSuggestionInput'
import { useUIStore } from '../store'

export interface FormField {
  name: string
  label: string
  type: 'text' | 'email' | 'password' | 'number' | 'select' | 'multiselect' | 'checkbox' | 'textarea' | 'tiles' | 'time'
  placeholder?: string
  /** Optional browser tooltip shown on hover. */
  title?: string
  required?: boolean
  disabled?: boolean
  /** If true, the field renders without its own label (useful for grouped inputs). */
  hideLabel?: boolean
  options?: { value: string | number; label: string; group?: string; subtext?: string; icon?: string }[]

  /** Optional: show a small search box for multiselect fields. */
  searchable?: boolean
  /** Optional placeholder for multiselect search box. */
  searchPlaceholder?: string
  /** Optional: when options are grouped, show this group first. */
  preferredGroup?: string
  defaultValue?: any
  min?: number
  max?: number
  step?: number

  /**
   * When used with FormModal fieldsLayout='grid', controls the grid column span.
   * Defaults to 1.
   */
  colSpan?: 1 | 2 | 3

  /**
   * Optional hint for compact rendering (currently used for checkbox to render label inline).
   */
  inlineLabel?: boolean
}

interface FormModalProps {
  title: string
  isOpen: boolean
  fields: FormField[]
  values: Record<string, any>
  onClose: () => void
  onSubmit: (values: Record<string, any>) => void
  isLoading?: boolean
  error?: string
  onValueChange: (name: string, value: any) => void

  /**
   * Optional layout override for the fields area.
   * - 'stack' (default): single-column with vertical spacing
   * - 'grid': responsive multi-column grid (still collapses to 1 col on small screens)
   */
  fieldsLayout?: 'stack' | 'grid'

  /**
   * Number of columns to use when fieldsLayout='grid' at md+ breakpoints.
   */
  gridColumns?: 1 | 2 | 3

  /**
   * Tailwind max-width class for the modal content.
   * Defaults to 'max-w-md'.
   */
  maxWidthClassName?: string
}

export default function FormModal({
  title,
  isOpen,
  fields,
  values,
  onClose,
  onSubmit,
  isLoading = false,
  error,
  onValueChange,
  fieldsLayout = 'stack',
  gridColumns = 2,
  maxWidthClassName,
}: FormModalProps) {
  if (!isOpen) return null

  const sidebarOpen = useUIStore((s) => s.sidebarOpen)

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    onSubmit(values)
  }

  const resolvedMaxWidthClassName = maxWidthClassName || 'max-w-md'
  const gridColsClass =
    gridColumns === 3 ? 'md:grid-cols-3' : gridColumns === 2 ? 'md:grid-cols-2' : 'md:grid-cols-1'

  return (
    <div className="fixed inset-0 z-50 flex">
      {sidebarOpen ? <div className="hidden md:block w-72" /> : null}
      <div className="flex-1 bg-black/45 backdrop-blur-[2px] flex items-center justify-center p-3 sm:p-4">
        <div className={`bg-white rounded-lg shadow-lg w-full ${resolvedMaxWidthClassName} max-h-[90vh] overflow-y-auto`}>
        {/* Header */}
        <div className="flex items-center justify-between p-4 sm:p-6 border-b border-gray-200 sticky top-0 bg-white">
          <h2 className="text-xl font-bold text-gray-900">{title}</h2>
        </div>
        {/* Content */}
        <form onSubmit={handleSubmit} className="p-4 sm:p-6 space-y-4">
          {error && (
            <div className="p-3 bg-red-50 border border-red-200 text-red-700 rounded-lg text-sm">{error}</div>
          )}

          <div
            className={
              fieldsLayout === 'grid'
                ? `grid grid-cols-1 ${gridColsClass} gap-3`
                : 'space-y-4'
            }
          >
            {fields.map((field) => (
              <div
                key={field.name}
                className={
                  fieldsLayout === 'grid'
                    ? field.colSpan === 3
                      ? 'md:col-span-3'
                      : field.colSpan === 2
                        ? 'md:col-span-2'
                        : 'md:col-span-1'
                    : undefined
                }
              >
                <FormField
                  field={field}
                  value={
                    field.type === 'multiselect'
                      ? values[field.name] ?? field.defaultValue ?? []
                      : values[field.name] ?? field.defaultValue ?? ''
                  }
                  onChange={(value) => onValueChange(field.name, value)}
                />
              </div>
            ))}
          </div>

          {/* Buttons */}
          <div className="flex flex-col-reverse sm:flex-row items-stretch sm:items-center justify-end gap-3 mt-6 pt-4 border-t border-gray-200">
            <button
              type="button"
              onClick={onClose}
              className="w-full sm:w-auto px-5 py-2.5 text-sm font-medium text-gray-600 hover:text-gray-800 hover:bg-gray-200 rounded-lg transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              disabled={isLoading}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="w-full sm:w-auto px-5 py-2.5 text-sm font-medium text-white bg-[color:var(--color-primary)] hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed rounded-lg shadow-sm transition-all"
              disabled={isLoading}
            >
              {isLoading ? 'Saving...' : 'Save'}
            </button>
          </div>
        </form>
        </div>
      </div>
    </div>
  )
}

interface FormFieldProps {
  field: FormField
  value: any
  onChange: (value: any) => void
}

function FormField({ field, value, onChange }: FormFieldProps) {
  const baseClasses =
    'w-full px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-blue-500'

  const [multiSearch, setMultiSearch] = useState('')
  const [showPassword, setShowPassword] = useState(false)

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

    const byQuery = allMultiOptions.filter((o) => {
      const label = String(o.label || '').toLowerCase()
      const group = String(o.group || '').toLowerCase()
      return label.includes(query) || group.includes(query)
    })

    // Keep selected items visible even when filtered out.
    const selectedOpts = allMultiOptions.filter((o) => selectedMulti.has(String(o.value)))
    const merged: typeof allMultiOptions = []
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
    const hasGroups = opts.some((o) => Boolean(o.group && String(o.group).trim()))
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
            opts.map((opt) => {
              const v = String(opt.value)
              const checked = selected.has(v)
              const id = `ms-${field.name}-${v}`
              return (
                <label
                  key={v}
                  htmlFor={id}
                  className={
                    field.disabled
                      ? 'flex items-center gap-2 px-2 py-1 rounded opacity-60 cursor-not-allowed'
                      : 'flex items-center gap-2 px-2 py-1 rounded cursor-pointer hover:bg-gray-50'
                  }
                >
                  <input
                    id={id}
                    type="checkbox"
                    checked={checked}
                    disabled={field.disabled}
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

    const groups = new Map<string, typeof opts>()
    for (const opt of opts) {
      const g = String(opt.group || 'Other').trim() || 'Other'
      if (!groups.has(g)) groups.set(g, [])
      groups.get(g)!.push(opt)
    }

    const preferred = String(field.preferredGroup || '').trim()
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
              {items.map((opt) => {
                const v = String(opt.value)
                const checked = selected.has(v)
                const id = `ms-${field.name}-${g}-${v}`
                return (
                  <label
                    key={v}
                    htmlFor={id}
                    className={
                      field.disabled
                        ? 'flex items-center gap-2 px-2 py-1 rounded opacity-60 cursor-not-allowed'
                        : 'flex items-center gap-2 px-2 py-1 rounded cursor-pointer hover:bg-gray-50'
                    }
                  >
                    <input
                      id={id}
                      type="checkbox"
                      checked={checked}
                      disabled={field.disabled}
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

  const checkboxInline = field.type === 'checkbox' && field.inlineLabel

  return (
    <div>
      {!checkboxInline && !field.hideLabel && (
        <label className="block text-sm font-medium text-gray-700 mb-1">
          {field.label}
          {field.required && <span className="text-red-500">*</span>}
        </label>
      )}

      {field.type === 'time' ? (
        <div title={field.title}>
          <TimeSuggestionInput
            value={String(value ?? '')}
            onChange={onChange}
            placeholder={field.placeholder}
            disabled={field.disabled}
          />
        </div>
      ) : field.type === 'tiles' ? (
        <div
          title={field.title}
          className={field.disabled ? 'grid grid-cols-1 sm:grid-cols-2 gap-4 opacity-60' : 'grid grid-cols-1 sm:grid-cols-2 gap-4'}
        >
          {(field.options || []).map((opt) => {
            const selected = String(value) === String(opt.value)
            return (
              <button
                key={String(opt.value)}
                type="button"
                onClick={() => onChange(opt.value)}
                disabled={field.disabled}
                className={
                  selected
                    ? 'flex flex-col items-center justify-center text-center gap-2 p-6 border-2 border-blue-500 bg-blue-50 rounded-xl transition'
                    : 'flex flex-col items-center justify-center text-center gap-2 p-6 border border-gray-300 bg-white rounded-xl hover:bg-gray-50 transition'
                }
              >
                {opt.icon ? (
                  <div className="text-3xl leading-none font-mono text-gray-900 whitespace-pre select-none">
                    {opt.icon}
                  </div>
                ) : null}
                <div className="font-semibold text-gray-900">{opt.label}</div>
                {opt.subtext ? <div className="text-sm text-gray-600">{opt.subtext}</div> : null}
              </button>
            )
          })}
        </div>
      ) : field.type === 'textarea' ? (
        <div title={field.title}>
          <textarea
            name={field.name}
            value={value}
            onChange={(e) => onChange(e.target.value)}
            placeholder={field.placeholder}
            required={field.required}
            disabled={field.disabled}
            className={`${baseClasses} min-h-24 resize-none`}
            title={field.title}
          />
        </div>
      ) : field.type === 'select' ? (
        (() => {
          const opts = field.options || []
          const hasGroups = opts.some((o) => Boolean(o.group && String(o.group).trim()))

          if (!hasGroups) {
            return (
              <div title={field.title}>
                <select
                  name={field.name}
                  value={value}
                  onChange={(e) => onChange(e.target.value)}
                  required={field.required}
                  disabled={field.disabled}
                  className={baseClasses}
                  title={field.title}
                >
                  <option value="" disabled={field.required} hidden={field.required}>Select {field.label}</option>
                  {opts.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>
            )
          }

          const groups = new Map<string, typeof opts>()
          for (const opt of opts) {
            const g = String(opt.group || 'Other').trim() || 'Other'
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
            <div title={field.title}>
              <select
                name={field.name}
                value={value}
                onChange={(e) => onChange(e.target.value)}
                required={field.required}
                disabled={field.disabled}
                className={baseClasses}
                title={field.title}
              >
                <option value="" disabled={field.required} hidden={field.required}>Select {field.label}</option>
                {groupLabels.map((g) => (
                  <optgroup key={g} label={g}>
                    {(groups.get(g) || []).map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </select>
            </div>
          )
        })()
      ) : field.type === 'multiselect' ? (
        <div title={field.title} className="w-full border border-gray-300 rounded-lg focus-within:ring-2 focus-within:ring-blue-500">
          {field.searchable ? (
            <div className="p-2 border-b border-gray-200 bg-white">
              <input
                type="text"
                value={multiSearch}
                onChange={(e) => setMultiSearch(e.target.value)}
                placeholder={field.searchPlaceholder || 'Search...'}
                disabled={field.disabled}
                className="w-full px-2.5 py-2 border border-gray-200 rounded-md text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
              />
            </div>
          ) : null}
          {renderMultiSelectOptions()}
        </div>
      ) : field.type === 'checkbox' ? (
        <div title={field.title}>
          {checkboxInline ? (
            <label className={field.disabled ? 'flex items-center gap-2 opacity-60 cursor-not-allowed' : 'flex items-center gap-2 cursor-pointer'}>
              <input
                type="checkbox"
                name={field.name}
                checked={value}
                onChange={(e) => onChange(e.target.checked)}
                disabled={field.disabled}
                className="w-4 h-4 border border-gray-300 rounded focus:ring-2 focus:ring-blue-500"
              />
              <span className="text-sm font-medium text-gray-700">{field.label}</span>
              {field.required && <span className="text-red-500">*</span>}
            </label>
          ) : (
            <input
              type="checkbox"
              name={field.name}
              checked={value}
              onChange={(e) => onChange(e.target.checked)}
              disabled={field.disabled}
              className="w-4 h-4 border border-gray-300 rounded focus:ring-2 focus:ring-blue-500"
              title={field.title}
            />
          )}
        </div>
      ) : (
        <div title={field.title}>
          {field.type === 'password' ? (
            <div className="relative">
              <input
                type={showPassword ? 'text' : 'password'}
                name={field.name}
                value={value}
                onChange={(e) => onChange(e.target.value)}
                placeholder={field.placeholder}
                required={field.required}
                disabled={field.disabled}
                className={`${baseClasses} pr-11`}
                title={field.title}
              />
              <button
                type="button"
                onClick={() => setShowPassword((prev) => !prev)}
                disabled={field.disabled}
                className="absolute inset-y-0 right-0 flex items-center px-3 text-gray-500 hover:text-gray-700 disabled:opacity-50"
                aria-label={showPassword ? 'Hide password' : 'Show password'}
                title={showPassword ? 'Hide password' : 'Show password'}
              >
                {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
              </button>
            </div>
          ) : (
            <input
              type={field.type}
              name={field.name}
              value={value}
              onChange={(e) => {
                if (field.type !== 'number') {
                  onChange(e.target.value)
                  return
                }

                if (e.target.value === '') {
                  onChange('')
                  return
                }

                const parsed = Number(e.target.value)
                if (!Number.isFinite(parsed)) {
                  onChange(e.target.value)
                  return
                }

                const min = typeof field.min === 'number' ? field.min : undefined
                onChange(typeof min === 'number' ? Math.max(min, parsed) : parsed)
              }}
              placeholder={field.placeholder}
              required={field.required}
              disabled={field.disabled}
              min={field.type === 'number' ? field.min : undefined}
              max={field.type === 'number' ? field.max : undefined}
              step={field.type === 'number' ? field.step : undefined}
              className={baseClasses}
              title={field.title}
            />
          )}
        </div>
      )}
    </div>
  )
}
