export type ChairMode = 'all' | 'ece-cpe' | 'ce-arch' | 'bio' | 'math'

export const CHAIR_MODE_STORAGE_KEY = 'ui.chairMode'

export const CHAIR_MODE_LABELS: Record<ChairMode, string> = {
  all: 'All Programs',
  'ece-cpe': 'ECE/CPE',
  'ce-arch': 'CE/Archi',
  bio: 'NatSci',
  math: 'Math',
}

export const CHAIR_MODE_OPTIONS = [
  { value: 'all', label: 'All Programs' },
  { value: 'ece-cpe', label: 'ECE/CPE' },
  { value: 'ce-arch', label: 'CE/Archi' },
  { value: 'bio', label: 'NatSci' },
  { value: 'math', label: 'Math' },
] as const

const CHAIR_MODE_DEPARTMENT_IDS: Record<Exclude<ChairMode, 'all'>, string[]> = {
  'ece-cpe': ['ECE', 'CPE'],
  'ce-arch': ['CE', 'ARCH'],
  bio: ['BIO'],
  math: ['MATH'],
}

// Newer data model: programs (departments) belong to a department group.
// Chair views scope by department group, not by individual program IDs.
// This allows newly created programs inside a group to appear automatically.
const CHAIR_MODE_DEPARTMENT_GROUP_IDS: Record<Exclude<ChairMode, 'all'>, string> = {
  'ece-cpe': 'ECE_CPE',
  'ce-arch': 'CIVIL_ARCH',
  bio: 'NATSCI',
  math: 'MATH',
}

const normalizeToken = (value: unknown): string => String(value ?? '').trim().toUpperCase()

export function isChairMode(value: string | null | undefined): value is ChairMode {
  return value === 'all' || value === 'ece-cpe' || value === 'ce-arch' || value === 'bio' || value === 'math'
}

export function getStoredChairMode(): ChairMode {
  if (typeof window === 'undefined') return 'all'
  try {
    const stored = window.localStorage.getItem(CHAIR_MODE_STORAGE_KEY)
    return isChairMode(stored) ? stored : 'all'
  } catch {
    return 'all'
  }
}

export function persistChairMode(mode: ChairMode): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(CHAIR_MODE_STORAGE_KEY, mode)
  } catch {
  }
}

export function hasChosenRole(): boolean {
  if (typeof window === 'undefined') return false
  try {
    return window.localStorage.getItem(CHAIR_MODE_STORAGE_KEY) !== null
  } catch {
    return false
  }
}

export function getChairModeDepartmentIds(mode: ChairMode): string[] {
  if (mode === 'all') return []

  // NOTE: Historically this returned hard-coded department IDs (e.g., ECE/CPE).
  // Keep that legacy behavior for call sites that haven't migrated.
  return CHAIR_MODE_DEPARTMENT_IDS[mode]
}

export function getChairModeDepartmentIdsFromDepartments(
  mode: ChairMode,
  departments: Array<{ id?: string | number | null; department_group_id?: string | null; department_code?: string | null }>,
): string[] {
  if (mode === 'all') return []
  const groupId = normalizeToken(CHAIR_MODE_DEPARTMENT_GROUP_IDS[mode])
  const legacyIds = new Set(CHAIR_MODE_DEPARTMENT_IDS[mode].map((x) => normalizeToken(x)))

  return (departments || [])
    .filter((d) => {
      const deptGroupId = normalizeToken(d?.department_group_id)
      if (deptGroupId && deptGroupId === groupId) return true

      // Legacy fallback: some environments may not have groups populated.
      // In that case, treat chair scope as the classic fixed ID list.
      const deptId = normalizeToken(d?.id)
      const deptCode = normalizeToken(d?.department_code)
      return (deptId && legacyIds.has(deptId)) || (deptCode && legacyIds.has(deptCode))
    })
    .map((d) => String(d.id ?? ''))
    .filter(Boolean)
}

export function getChairGroupLabelForDepartmentId(departmentId: string | null | undefined): string | null {
  const normalized = normalizeToken(departmentId)
  if (!normalized) return null

  const modes = Object.keys(CHAIR_MODE_DEPARTMENT_IDS) as Array<Exclude<ChairMode, 'all'>>
  for (const mode of modes) {
    const legacyIds = CHAIR_MODE_DEPARTMENT_IDS[mode].map((x) => normalizeToken(x))
    if (legacyIds.includes(normalized)) return CHAIR_MODE_LABELS[mode]
    if (normalizeToken(CHAIR_MODE_DEPARTMENT_GROUP_IDS[mode]) === normalized) return CHAIR_MODE_LABELS[mode]
  }

  return null
}

export function isDepartmentAllowedForChairMode(mode: ChairMode, departmentId: string | null | undefined): boolean {
  if (mode === 'all') return true
  const normalized = normalizeToken(departmentId)
  if (!normalized) return false
  return CHAIR_MODE_DEPARTMENT_IDS[mode].map((x) => normalizeToken(x)).includes(normalized)
}

export function filterDepartmentsForChairMode<T extends { id?: string | number | null }>(
  departments: T[],
  mode: ChairMode,
): T[] {
  if (mode === 'all') return departments

  // Prefer group-based scoping when available.
  const anyWithGroup = (departments || []).some((d: any) => Boolean(d?.department_group_id))
  if (anyWithGroup) {
    const groupId = normalizeToken(CHAIR_MODE_DEPARTMENT_GROUP_IDS[mode])
    return departments.filter((department: any) => normalizeToken(department?.department_group_id) === groupId)
  }

  // Legacy fallback.
  return departments.filter((department) => isDepartmentAllowedForChairMode(mode, String((department as any).id || '')))
}

export function getDefaultDepartmentForChairMode(mode: ChairMode): string | null {
  // Legacy behavior: returns a fixed department ID if the chair scope maps to exactly one.
  // Prefer using `getDefaultDepartmentIdForChairMode(mode, departments)` in UI pages.
  if (mode === 'all') return null
  const ids = CHAIR_MODE_DEPARTMENT_IDS[mode]
  return ids.length === 1 ? ids[0] : null
}

export function getDefaultDepartmentIdForChairMode(
  mode: ChairMode,
  departments: Array<{ id?: string | number | null; department_group_id?: string | null; department_code?: string | null }>,
): string | null {
  if (mode === 'all') return null
  const ids = getChairModeDepartmentIdsFromDepartments(mode, departments)
  return ids.length === 1 ? ids[0] : null
}