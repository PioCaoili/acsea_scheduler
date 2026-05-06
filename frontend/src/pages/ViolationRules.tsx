import { useEffect, useMemo, useState } from 'react'
import DataTable, { Column } from '../components/DataTable'
import FormModal, { FormField } from '../components/FormModal'
import BulkEditModal from '../components/BulkEditModal'
import { violationAPI } from '../api/endpoints'
import { ViolationRule } from '../api/types'
import { AlertTriangle, SlidersHorizontal } from 'lucide-react'

const CANONICAL_HC20_NAME = 'No Two Consecutive 3-Hour Classes'
const CANONICAL_HC20_DESCRIPTION = 'A section must not have two back-to-back 3-hour classes on the same day.'
const HC20_ALIAS_DISPLAY_CODE = 'HC19 / HC20'
const OMITTED_HC11_NAME = 'Omitted: Multiple Sections for Oversize'
const OMITTED_HC11_DESCRIPTION = 'Omitted from active enforcement. Oversize section splitting was removed from the final scheduling workflow; HC11 is retained only as a historical rule identifier.'
const DISPLAYABLE_RULE_PATTERN = /^(HC|SC|CR)\d+$/
const ROOM_RULE_HELP_TEXT: Record<string, string> = {
  CR1: 'Wrong room for the course. The assigned room is outside the course\'s allowed room list.',
  CR2: 'Allowed room, but not the preferred one. This is a softer room-preference warning.',
  HC5: 'Wrong room type for the class, such as placing a lab in a non-lab room.',
}

function normalizeRuleForDisplay(rule: ViolationRule): ViolationRule {
  const code = String(rule.rule_code || '').trim().toUpperCase()
  if (code === 'HC11') {
    return {
      ...rule,
      rule_code: 'HC11',
      rule_name: OMITTED_HC11_NAME,
      enabled: false,
      penalty_points: 0,
      description: OMITTED_HC11_DESCRIPTION,
    }
  }

  if (code !== 'HC19' && code !== 'HC20') {
    return { ...rule, rule_code: code || rule.rule_code }
  }

  const constraintType: 'hard' | 'soft' =
    String(rule.constraint_type || '').trim().toLowerCase() === 'soft' ? 'soft' : 'hard'

  return {
    ...rule,
    rule_code: HC20_ALIAS_DISPLAY_CODE,
    rule_name: CANONICAL_HC20_NAME,
    constraint_type: constraintType,
    description: CANONICAL_HC20_DESCRIPTION,
  }
}

function collapseLegacyRuleAliases(rules: ViolationRule[]): ViolationRule[] {
  const deduped = new Map<string, ViolationRule>()
  const familyRank: Record<string, number> = { HC: 0, SC: 1, CR: 2 }

  for (const rawRule of rules) {
    const rawCode = String(rawRule.rule_code || '').trim().toUpperCase()
    if (!DISPLAYABLE_RULE_PATTERN.test(rawCode)) {
      continue
    }

    const normalizedRule = normalizeRuleForDisplay(rawRule)
    const canonicalCode = rawCode === 'HC19' ? 'HC20' : rawCode
    const existing = deduped.get(canonicalCode)

    if (!existing || rawCode === canonicalCode) {
      deduped.set(canonicalCode, normalizedRule)
    }
  }

  return Array.from(deduped.values()).sort((left, right) => {
    const leftCode = String(left.rule_code || '').trim().toUpperCase()
    const rightCode = String(right.rule_code || '').trim().toUpperCase()
    const leftFamily = leftCode.match(/^(HC|SC|CR)/)?.[1] || 'ZZ'
    const rightFamily = rightCode.match(/^(HC|SC|CR)/)?.[1] || 'ZZ'
    const leftRank = familyRank[leftFamily] ?? 99
    const rightRank = familyRank[rightFamily] ?? 99
    if (leftRank !== rightRank) return leftRank - rightRank

    const leftNumber = Number(leftCode.match(/(\d+)/)?.[1] || Number.POSITIVE_INFINITY)
    const rightNumber = Number(rightCode.match(/(\d+)/)?.[1] || Number.POSITIVE_INFINITY)
    if (leftNumber !== rightNumber) return leftNumber - rightNumber

    return leftCode.localeCompare(rightCode)
  })
}

export default function ViolationRules() {
  const [rules, setRules] = useState<ViolationRule[]>([])
  const [isLoading, setIsLoading] = useState(false)
  const [error, setError] = useState('')
  const [pendingToggleIds, setPendingToggleIds] = useState<Set<number>>(new Set())

  const [sc4Ensured, setSc4Ensured] = useState(false)

  const [showModal, setShowModal] = useState(false)
  const [editingId, setEditingId] = useState<number | null>(null)
  const [formValues, setFormValues] = useState<Record<string, any>>({})
  const [formError, setFormError] = useState('')

  const [bulkShowModal, setBulkShowModal] = useState(false)
  const [bulkIds, setBulkIds] = useState<number[]>([])
  const [bulkError, setBulkError] = useState('')

  useEffect(() => {
    void loadRules()
  }, [])

  const sortedRules = useMemo(() => {
    const normCode = (code: unknown) => String(code || '').trim().toUpperCase()
    const parse = (code: string) => {
      const m = code.match(/^(HC|SC)(\d+)$/)
      if (!m) return null
      return { num: Number(m[2]) }
    }
    const typeRank = (t: unknown) => (String(t || '').trim().toLowerCase() === 'hard' ? 0 : 1)

    return [...rules].sort((a, b) => {
      const ta = typeRank(a.constraint_type)
      const tb = typeRank(b.constraint_type)
      if (ta !== tb) return ta - tb

      const ca = normCode(a.rule_code)
      const cb = normCode(b.rule_code)
      const pa = parse(ca)
      const pb = parse(cb)
      if (pa && pb) {
        if (pa.num !== pb.num) return pa.num - pb.num
      }
      const codeCmp = ca.localeCompare(cb)
      if (codeCmp !== 0) return codeCmp

      return String(a.rule_name || '').localeCompare(String(b.rule_name || ''))
    })
  }, [rules])

  const hardRules = useMemo(
    () => sortedRules.filter((r) => String(r.constraint_type || '').trim().toLowerCase() === 'hard'),
    [sortedRules]
  )
  const softRules = useMemo(
    () => sortedRules.filter((r) => String(r.constraint_type || '').trim().toLowerCase() !== 'hard'),
    [sortedRules]
  )
  const roomRuleHighlights = useMemo(() => {
    const wanted = ['CR1', 'CR2', 'HC5']
    return wanted
      .map((code) => {
        const rule = rules.find((item) => String(item.rule_code || '').trim().toUpperCase() === code)
        if (!rule) return null
        return {
          ...rule,
          helpText: ROOM_RULE_HELP_TEXT[code] || rule.description,
        }
      })
      .filter((item): item is ViolationRule & { helpText: string } => Boolean(item))
  }, [rules])

  const normalizeList = (data: any): any[] => {
    if (!data) return []
    if (Array.isArray(data)) return data
    if (Array.isArray(data.items)) return data.items
    return []
  }

  const loadRules = async () => {
    try {
      setIsLoading(true)
      setError('')
      const resp = await violationAPI.list(0, 500)
      const allRules = normalizeList(resp) as ViolationRule[]

      // Ensure the latest LP soft constraint exists as SC4 so it shows in this page.
      // This is safe/idempotent: we only try to create once per page load.
      if (!sc4Ensured) {
        const hasSc4 = allRules.some((r) => String(r.rule_code || '').trim().toUpperCase() === 'SC4')
        if (!hasSc4) {
          try {
            const created = await violationAPI.create({
              rule_code: 'SC4',
              rule_name: '1st and 2nd Year Night Class Avoidance',
              constraint_type: 'soft',
              enabled: true,
              penalty_points: 10,
              description: 'First-year and Second-year classes may be avoided from being scheduled at or after 6:00 PM.',
            } as any)
            allRules.push(created as any)
          } catch (e) {
            // If it already exists (race) or creation fails, continue with loaded rules.
          }
        }
        setSc4Ensured(true)
      }
      // The backend seeds both thesis-aligned rules (HC*/SC*), room-policy rules (CR*),
      // and legacy rules (HR*/SR*). Keep CR rules visible because the UI and reports use them.
      // HC19 and HC20 are displayed as one combined rule so users can see both codes
      // without duplicating the underlying configuration.
      setRules(collapseLegacyRuleAliases(allRules))
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to load violation rules'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleEdit = (r: ViolationRule) => {
    setEditingId(r.id)
    setFormValues({
      rule_code: r.rule_code,
      rule_name: r.rule_name,
      constraint_type: r.constraint_type,
      enabled: r.enabled ?? true,
      penalty_points: r.penalty_points,
      description: r.description || '',
    })
    setFormError('')
    setShowModal(true)
  }

  const handleToggleEnabled = async (r: ViolationRule) => {
    if (String(r.rule_code || '').trim().toUpperCase() === 'HC11') {
      return
    }

    const nextEnabled = !(r.enabled ?? true)
    // Optimistic UI update; revert on failure.
    setRules((prev) => prev.map((x) => (x.id === r.id ? { ...x, enabled: nextEnabled } : x)))
    setPendingToggleIds((prev) => {
      const next = new Set(prev)
      next.add(r.id)
      return next
    })

    try {
      setError('')
      const updated = await violationAPI.update(r.id, { enabled: nextEnabled })
      setRules((prev) => prev.map((x) => (x.id === r.id ? updated : x)))
    } catch (err: any) {
      setRules((prev) => prev.map((x) => (x.id === r.id ? r : x)))
      const message = err.response?.data?.detail || 'Failed to update rule'
      setError(message)
    } finally {
      setPendingToggleIds((prev) => {
        const next = new Set(prev)
        next.delete(r.id)
        return next
      })
    }
  }

  const handleDelete = async (id: number) => {
    try {
      setIsLoading(true)
      setError('')
      await violationAPI.delete(id)
      setRules(rules.filter((r) => r.id !== id))
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to delete rule'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleSubmit = async (values: Record<string, any>) => {
    try {
      setIsLoading(true)
      setFormError('')

      if (editingId) {
        // Keep primary/business key immutable during edits.
        const updatePayload: Partial<ViolationRule> = {
          rule_name: values.rule_name,
          constraint_type: values.constraint_type,
          enabled: Boolean(values.enabled),
          penalty_points: Number(values.penalty_points),
          description: values.description || '',
        }
        const updated = await violationAPI.update(editingId, updatePayload)
        setRules(rules.map((r) => (r.id === editingId ? updated : r)))
      } else {
        const createPayload: Partial<ViolationRule> = {
          rule_code: values.rule_code,
          rule_name: values.rule_name,
          constraint_type: values.constraint_type,
          enabled: Boolean(values.enabled),
          penalty_points: Number(values.penalty_points),
          description: values.description || '',
        }
        const created = await violationAPI.create(createPayload)
        setRules([...rules, created])
      }

      setShowModal(false)
    } catch (err: any) {
      const message = err.response?.data?.detail || 'Failed to save rule'
      setFormError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const openBulkEdit = async (ids: Array<number | string>) => {
    setBulkIds(ids.map((x) => Number(x)).filter((x) => Number.isFinite(x)))
    setBulkError('')
    setBulkShowModal(true)
  }

  const handleBulkDelete = async (ids: Array<number | string>) => {
    try {
      setIsLoading(true)
      setError('')
      const normalized = ids.map((x) => Number(x)).filter((x) => Number.isFinite(x))
      await Promise.all(normalized.map((id) => violationAPI.delete(id)))
      setRules((prev) => prev.filter((r) => !normalized.includes(r.id)))
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to delete all rules'
      setError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const handleBulkSubmit = async (updatedRows: Array<{ id: string | number } & Record<string, any>>) => {
    try {
      setIsLoading(true)
      setBulkError('')

      const updated = await Promise.all(
        updatedRows.map((r) =>
          violationAPI.update(Number(r.id), {
            rule_name: r.rule_name,
            constraint_type: r.constraint_type,
            enabled: Boolean(r.enabled),
            penalty_points: Number(r.penalty_points),
            description: r.description || '',
          })
        )
      )
      const updatedById = new Map(updated.map((u: any) => [u.id, u]))
      setRules((prev) => prev.map((r) => updatedById.get(r.id) ?? r))
      setBulkShowModal(false)
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Failed to edit all rules'
      setBulkError(message)
    } finally {
      setIsLoading(false)
    }
  }

  const columns: Column<ViolationRule>[] = [
    { header: 'Code', key: 'rule_code', width: '90px' },
    {
      header: 'Name',
      key: 'rule_name',
      render: (v) => (
        <span className="whitespace-normal break-words">{String(v || '-')}</span>
      ),
    },
    {
      header: 'Status',
      key: 'enabled',
      width: '96px',
      render: (_v, row) => {
        const code = String(row.rule_code || '').trim().toUpperCase()
        if (code === 'HC11') {
          return (
            <span
              className="inline-flex items-center rounded border border-slate-200 bg-slate-50 px-2 py-1 text-xs font-normal text-slate-600"
              title="HC11 was omitted from active enforcement and is retained only as a historical identifier."
            >
              Omitted
            </span>
          )
        }

        const enabled = Boolean(row.enabled)
        const pending = pendingToggleIds.has(row.id)
        return (
          <button
            type="button"
            onClick={() => void handleToggleEnabled(row)}
            disabled={isLoading || pending}
            className={
              'px-2 py-1 text-xs font-normal rounded border ' +
              (enabled
                ? 'border-gray-200 bg-white text-gray-600 hover:bg-gray-50 hover:text-gray-800 '
                : 'border-red-200 bg-red-50 text-red-700 hover:bg-red-100 hover:text-red-800 ') +
              'disabled:opacity-50 disabled:cursor-not-allowed'
            }
            aria-label={`${row.rule_code} is ${enabled ? 'Active' : 'Inactive'} (click to toggle)`}
            title={`Click to set ${enabled ? 'Inactive' : 'Active'}`}
          >
            {pending ? 'Saving...' : enabled ? 'Active' : 'Inactive'}
          </button>
        )
      },
    },
    {
      header: 'Type',
      key: 'constraint_type',
      width: '90px',
      render: (v) => (String(v) === 'hard' ? 'Hard' : 'Soft'),
    },
    { header: 'Penalty', key: 'penalty_points', width: '90px' },
    {
      header: 'Description',
      key: 'description',
      render: (v) => (
        <span className="whitespace-normal break-words">{String(v || '-')}</span>
      ),
    },
  ]

  const fields: FormField[] = [
    { name: 'rule_code', label: 'Rule Code (e.g., HC1, SC2, CR1)', type: 'text', required: true, disabled: true },
    { name: 'rule_name', label: 'Rule Name', type: 'text', required: true },
    {
      name: 'constraint_type',
      label: 'Constraint Type',
      type: 'select',
      required: true,
      options: [
        { value: 'hard', label: 'Hard' },
        { value: 'soft', label: 'Soft' },
      ],
    },
    { name: 'penalty_points', label: 'Penalty Points', type: 'number', required: true },
    { name: 'enabled', label: 'Active', type: 'checkbox', inlineLabel: true, colSpan: 2 },
    { name: 'description', label: 'Description', type: 'textarea', colSpan: 2 },
  ]

  return (
    <div className="space-y-6">
      {error && (
        <div className="p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg">{error}</div>
      )}

      <div className="card">
        <div className="flex items-start justify-between gap-3 mb-1">
          <h2 className="text-2xl font-bold flex items-center gap-2">
            <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-amber-100 bg-amber-50 text-amber-700">
              <AlertTriangle size={20} />
            </span>
            <span>Violation Rules</span>
          </h2>
        </div>
      </div>

      {roomRuleHighlights.length > 0 && (
        <div className="card">
          <div className="mb-4">
            <h3 className="text-lg font-semibold text-gray-900">Room Rules Quick Guide</h3>
            <p className="mt-1 text-sm text-gray-600">
              CR1 and CR2 are course-room policy rules. HC5 is the separate room-type rule.
            </p>
          </div>
          <div className="grid gap-3 md:grid-cols-3">
            {roomRuleHighlights.map((rule) => {
              const isHard = String(rule.constraint_type || '').trim().toLowerCase() === 'hard'
              return (
                <div key={rule.id} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
                  <div className="flex items-center justify-between gap-3">
                    <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-semibold text-slate-700">
                      {rule.rule_code}
                    </span>
                    <span className={
                      'rounded-full px-2.5 py-1 text-xs font-medium ' +
                      (isHard ? 'bg-red-50 text-red-700' : 'bg-amber-50 text-amber-700')
                    }>
                      {isHard ? 'Hard' : 'Soft'} · {rule.penalty_points} pts
                    </span>
                  </div>
                  <div className="mt-3 text-sm font-semibold text-slate-900">{rule.rule_name}</div>
                  <p className="mt-2 text-sm leading-6 text-slate-600">{rule.helpText}</p>
                </div>
              )
            })}
          </div>
        </div>
      )}

      <DataTable
        title={(
          <span className="text-xl font-semibold text-gray-700 flex items-center gap-2">
            <SlidersHorizontal size={20} className="text-gray-700" aria-hidden="true" />
            <span>Hard Constraints</span>
          </span>
        )}
        data={hardRules}
        columns={columns}
        onEdit={handleEdit}
        onDelete={handleDelete}
        rowActionsIconOnly
        fitToScreen
        fixedLayout
        actionsColumnWidth="88px"
        onBulkEdit={openBulkEdit}
        onBulkDelete={handleBulkDelete}
        isLoading={isLoading}
      />

      <DataTable
        title={(
          <span className="text-xl font-semibold text-gray-700 flex items-center gap-2">
            <SlidersHorizontal size={20} className="text-gray-700" aria-hidden="true" />
            <span>Soft Constraints</span>
          </span>
        )}
        data={softRules}
        columns={columns}
        onEdit={handleEdit}
        onDelete={handleDelete}
        rowActionsIconOnly
        fitToScreen
        fixedLayout
        actionsColumnWidth="88px"
        onBulkEdit={openBulkEdit}
        onBulkDelete={handleBulkDelete}
        isLoading={isLoading}
      />

      <FormModal
        title={editingId ? 'Edit Rule' : 'Add Rule'}
        isOpen={showModal}
        fields={fields}
        values={formValues}
        onClose={() => setShowModal(false)}
        onSubmit={handleSubmit}
        isLoading={isLoading}
        error={formError}
        onValueChange={(name, value) => setFormValues({ ...formValues, [name]: value })}
        fieldsLayout="grid"
        gridColumns={2}
        maxWidthClassName="max-w-3xl"
      />

      <BulkEditModal
        title={bulkIds.length > 0 ? `Edit All Rules (${bulkIds.length})` : 'Edit All Rules'}
        isOpen={bulkShowModal}
        fields={fields}
        rows={sortedRules.filter((r) => bulkIds.includes(r.id)) as any}
        onClose={() => setBulkShowModal(false)}
        onSubmit={handleBulkSubmit as any}
        isLoading={isLoading}
        error={bulkError}
        rowLabel={(r: any) => `${r.rule_code} - ${r.rule_name}`}
        maxWidthClassName="max-w-5xl"
      />
    </div>
  )
}
