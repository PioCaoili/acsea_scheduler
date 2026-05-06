import { useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import {
	RefreshCw,
	ChevronDown,
	ChevronRight,
	Landmark,
	GraduationCap,
	Download,
	Eye,
	Maximize2,
	Minimize2,
	Search,
	X,
} from 'lucide-react'
import DataTable, { Column } from '../components/DataTable'
import { useUIStore } from '../store'
import { formatDayPairing } from '../utils/scheduleDays'
import { chooseSaveTarget, saveBlobToTarget } from '../utils/saveAs'
import { getChairModeDepartmentIdsFromDepartments } from '../utils/chairMode'
import { formatMinutes12, formatTime12, formatTimeRange12 } from '../utils/timeFormat'
import {
	courseAPI,
	custodianAPI,
	departmentAPI,
	offeringAPI,
	professorAPI,
	roomAPI,
	scheduleAPI,
	schedulerAPI,
} from '../api/endpoints'

type ScheduleRow = {
	id: number
	schedule_id: number
	offering_id: number
	days_list?: string[]
	run_label?: string
	department_id: string | null
	department: string
	year_level: number | null
	academic_year: number | null
	semester: number | null
	academic_year_pair: string
	course_code: string
	course_name: string
	expected_students: number | null
	units: number | null
	pay_units: number | null
	section: string
	professor: string
	professor_code_label: string
	room: string
	custodian: string
	day_of_week: string
	start_time: string
	end_time: string
	meeting_type: string
	schedule_source: string
	solver_type: string | null
	solver_run_id: number | null
	created_at?: string
}

type RawSchedule = {
	schedule_id: number
	offering_id: number
	room_id: number
	// Snapshot fields (historical display)
	professor_id_snapshot?: number | null
	professor_name_snapshot?: string | null
	course_code_snapshot?: string | null
	course_name_snapshot?: string | null
	section_id_snapshot?: string | null
	day_of_week: string
	start_time: string
	end_time: string
	meeting_type: string
	schedule_source: string
	solver_run_id?: number | null
	created_at?: string
}

type SchedulesCachePayload = {
	timestamp: number
	lookups?: {
		departmentsById: Record<string, any>
		professorsById: Record<number, any>
		roomsById: Record<number, any>
		custodiansById: Record<number, any>
		coursesById: Record<number, any>
		offeringsById: Record<number, any>
		solverRunsById: Record<number, any>
	}
	rawSchedules?: RawSchedule[]
}

type SchedulesViewState = {
	timestamp: number
	selectedRunId?: string
	selectedProgramId?: string
	viewMode?: 'table' | 'calendar'
	exportScope?: string
	yearSectionFilters?: Record<string, string>
}

const ALL_SECTIONS_VALUE = '__all_sections__'
const ALL_INSTRUCTORS_VALUE = '__all_instructors__'
const LOOKUPS_CACHE_TTL_MS = 5 * 60 * 1000
const SCHEDULES_CACHE_TTL_MS = 5 * 60 * 1000
const VIEW_STATE_TTL_MS = 30 * 60 * 1000
const LOOKUP_PAGE_SIZE = 1000
const RUNS_PAGE_SIZE = 500
const SCHEDULES_PAGE_SIZE = 2000
const MAX_PAGES = 50

const getSchedulesCacheKey = (userId: number | null | undefined, role: string | null | undefined, departmentGroup: string | null | undefined) => {
	const userPart = Number.isFinite(Number(userId)) ? String(userId) : 'anon'
	const rolePart = String(role || 'guest').trim().toLowerCase() || 'guest'
	const groupPart = String(departmentGroup || 'all').trim().toLowerCase() || 'all'
	return `ui.schedules.cache.v1:${userPart}:${rolePart}:${groupPart}`
}

const readSchedulesCache = (cacheKey: string): SchedulesCachePayload | null => {
	if (typeof window === 'undefined') return null
	try {
		const raw = window.localStorage.getItem(cacheKey)
		if (!raw) return null
		const parsed = JSON.parse(raw) as SchedulesCachePayload
		if (!parsed || typeof parsed.timestamp !== 'number') return null
		return parsed
	} catch {
		return null
	}
}

const writeSchedulesCache = (cacheKey: string, payload: SchedulesCachePayload) => {
	if (typeof window === 'undefined') return
	try {
		window.localStorage.setItem(cacheKey, JSON.stringify(payload))
	} catch {
	}
}

const readSchedulesViewState = (cacheKey: string): SchedulesViewState | null => {
	if (typeof window === 'undefined') return null
	try {
		const raw = window.sessionStorage.getItem(cacheKey)
		if (!raw) return null
		const parsed = JSON.parse(raw) as SchedulesViewState
		if (!parsed || typeof parsed.timestamp !== 'number') return null
		if (Date.now() - parsed.timestamp > VIEW_STATE_TTL_MS) return null
		return parsed
	} catch {
		return null
	}
}

const writeSchedulesViewState = (cacheKey: string, payload: Omit<SchedulesViewState, 'timestamp'>) => {
	if (typeof window === 'undefined') return
	try {
		window.sessionStorage.setItem(cacheKey, JSON.stringify({ ...payload, timestamp: Date.now() }))
	} catch {
	}
}

const normalizeSectionLabel = (value: unknown) => String(value || '').trim().toUpperCase()

const formatOrdinalYearLabel = (yearLevel: number | null) => {
	if (!Number.isFinite(yearLevel) || yearLevel == null || yearLevel <= 0) return 'N/A Year'
	const mod100 = yearLevel % 100
	if (mod100 >= 11 && mod100 <= 13) return `${yearLevel}th Year`
	const mod10 = yearLevel % 10
	if (mod10 === 1) return `${yearLevel}st Year`
	if (mod10 === 2) return `${yearLevel}nd Year`
	if (mod10 === 3) return `${yearLevel}rd Year`
	return `${yearLevel}th Year`
}

const inferYearLevel = (course: any, section: unknown, courseCode: unknown): number | null => {
	const direct = Number(course?.year_level)
	if (Number.isFinite(direct) && direct > 0) return direct

	const sectionToken = String(section || '').trim().toUpperCase()
	const sectionMatch = sectionToken.match(/^(\d)/)
	if (sectionMatch) {
		const parsed = Number(sectionMatch[1])
		if (Number.isFinite(parsed) && parsed > 0) return parsed
	}

	const codeToken = String(courseCode || '').trim().toUpperCase()
	const codeMatch = codeToken.match(/(\d{3,4})/)
	if (codeMatch) {
		const n = Number(codeMatch[1])
		if (Number.isFinite(n) && n >= 100) {
			const lvl = Math.floor(n / 100)
			if (lvl >= 1 && lvl <= 5) return lvl
		}
	}

	return null
}

const compareScheduleRows = (left: ScheduleRow, right: ScheduleRow) => {
	const sectionCompare = normalizeSectionLabel(left.section).localeCompare(normalizeSectionLabel(right.section))
	if (sectionCompare !== 0) return sectionCompare

	const courseCompare = String(left.course_code || '').localeCompare(String(right.course_code || ''))
	if (courseCompare !== 0) return courseCompare

	const dayCompare = String(left.day_of_week || '').localeCompare(String(right.day_of_week || ''))
	if (dayCompare !== 0) return dayCompare

	const startCompare = String(left.start_time || '').localeCompare(String(right.start_time || ''))
	if (startCompare !== 0) return startCompare

	return Number(left.offering_id || 0) - Number(right.offering_id || 0)
}

export default function Schedules() {
	const [searchParams] = useSearchParams()
	const authUser = useUIStore((s) => s.authUser)
	const uiChairMode = useUIStore((s) => s.chairMode)
	const { addNotification } = useUIStore()
	const [rawSchedules, setRawSchedules] = useState<RawSchedule[]>([])
	const [isLoading, setIsLoading] = useState(false)
	const [error, setError] = useState('')
	const [lookupsLoaded, setLookupsLoaded] = useState(false)
	const [lookupsError, setLookupsError] = useState<string>('')
	// Selected run to display. Defaulted once solver runs are loaded.
	const [selectedRunId, setSelectedRunId] = useState<string>('')
	const [selectedProgramId, setSelectedProgramId] = useState<string>('')
	const [viewMode, setViewMode] = useState<'table' | 'calendar'>('table')
	const [exportScope, setExportScope] = useState<string>('run:latest')
	const [exportProfessorId, setExportProfessorId] = useState<string>('')
	const [exportProfessorQuery, setExportProfessorQuery] = useState<string>('')
	const [exportProfessorOpen, setExportProfessorOpen] = useState(false)
	const [yearSectionFilters, setYearSectionFilters] = useState<Record<string, string>>({})
	const [expandedSchedule, setExpandedSchedule] = useState<ScheduleRow | null>(null)
	const [calendarRefreshKey, setCalendarRefreshKey] = useState(0)
	const exportProfessorRef = useRef<HTMLDivElement | null>(null)
	const exportProfessorInputRef = useRef<HTMLInputElement | null>(null)
	
	const handleRunChange = (nextRunId: string) => {
		setSelectedRunId(nextRunId)
		setSelectedProgramId('')
		setYearSectionFilters({})
		setExpandedSchedule(null)
		const runId = Number(nextRunId)
		if (Number.isFinite(runId) && runId > 0) {
			setExportScope(`run:${runId}`)
		}
	}

	const [departmentsById, setDepartmentsById] = useState<Record<string, any>>({})
	const [professorsById, setProfessorsById] = useState<Record<number, any>>({})
	const [roomsById, setRoomsById] = useState<Record<number, any>>({})
	const [custodiansById, setCustodiansById] = useState<Record<number, any>>({})
	const [coursesById, setCoursesById] = useState<Record<number, any>>({})
	const [offeringsById, setOfferingsById] = useState<Record<number, any>>({})
	const [solverRunsById, setSolverRunsById] = useState<Record<number, any>>({})
	const isAdminView = authUser?.role === 'admin'
	const chairMode = isAdminView ? 'all' : uiChairMode
	const schedulesCacheKey = useMemo(
		() => getSchedulesCacheKey(authUser?.user_id, authUser?.role, authUser?.department_group),
		[authUser?.department_group, authUser?.role, authUser?.user_id],
	)
	const schedulesViewStateKey = useMemo(() => `${schedulesCacheKey}:view`, [schedulesCacheKey])

	useEffect(() => {
		const cached = readSchedulesCache(schedulesCacheKey)
		const now = Date.now()
		const requestedRunId = Number(searchParams.get('runId'))
		const hasRequestedRunId = Number.isFinite(requestedRunId) && requestedRunId > 0
		const hasRequestedRunMeta = !hasRequestedRunId || Boolean(cached?.lookups?.solverRunsById?.[requestedRunId])
		const hasRequestedRunSchedules = !hasRequestedRunId || Boolean(cached?.rawSchedules?.some((schedule) => Number(schedule.solver_run_id) === requestedRunId))
		const hasFreshLookups = Boolean(cached?.lookups && now - cached.timestamp <= LOOKUPS_CACHE_TTL_MS && hasRequestedRunMeta)
		const hasFreshSchedules = Boolean(cached?.rawSchedules && now - cached.timestamp <= SCHEDULES_CACHE_TTL_MS && hasRequestedRunSchedules)

		if (cached?.lookups && now - cached.timestamp <= LOOKUPS_CACHE_TTL_MS) {
			setDepartmentsById(cached.lookups.departmentsById || {})
			setProfessorsById(cached.lookups.professorsById || {})
			setRoomsById(cached.lookups.roomsById || {})
			setCustodiansById(cached.lookups.custodiansById || {})
			setCoursesById(cached.lookups.coursesById || {})
			setOfferingsById(cached.lookups.offeringsById || {})
			setSolverRunsById(cached.lookups.solverRunsById || {})
			setLookupsLoaded(true)
		}

		if (cached?.rawSchedules && now - cached.timestamp <= SCHEDULES_CACHE_TTL_MS) {
			setRawSchedules(cached.rawSchedules)
		}

		if (hasFreshLookups && hasFreshSchedules) return

		void loadAll({
			skipLookups: hasFreshLookups,
			skipSchedules: hasFreshSchedules,
			background: Boolean(cached?.lookups || cached?.rawSchedules),
		})
	}, [schedulesCacheKey, searchParams])

	const normalizeList = (data: any): any[] => {
		if (!data) return []
		if (Array.isArray(data)) return data
		if (Array.isArray(data.items)) return data.items
		if (Array.isArray(data.value)) return data.value
		return []
	}

	const fetchAllPages = async (
		fetchPage: (skip: number, limit: number) => Promise<any>,
		pageSize: number,
	): Promise<any[]> => {
		const items: any[] = []
		let skip = 0

		for (let page = 0; page < MAX_PAGES; page++) {
			const resp = await fetchPage(skip, pageSize)
			const batch = normalizeList(resp)
			if (!batch.length) break
			items.push(...batch)
			if (batch.length < pageSize) break
			skip += batch.length
		}

		return items
	}

	const loadLookups = async () => {
		try {
			setLookupsError('')
			setLookupsLoaded(false)
			const [deps, profs, rooms, custodians, courses, offs, runs] = await Promise.all([
				departmentAPI.list(0, 500),
				fetchAllPages((skip, limit) => professorAPI.list(skip, limit), LOOKUP_PAGE_SIZE),
				fetchAllPages((skip, limit) => roomAPI.list(skip, limit), LOOKUP_PAGE_SIZE),
				fetchAllPages((skip, limit) => custodianAPI.list(skip, limit), LOOKUP_PAGE_SIZE),
				fetchAllPages((skip, limit) => courseAPI.list(skip, limit), LOOKUP_PAGE_SIZE),
				fetchAllPages((skip, limit) => offeringAPI.list(skip, limit), LOOKUP_PAGE_SIZE),
				fetchAllPages((skip, limit) => schedulerAPI.listRuns(skip, limit), RUNS_PAGE_SIZE),
			])

			const depList = normalizeList(deps)
			const profList = normalizeList(profs)
			const roomList = normalizeList(rooms)
			const custodianList = normalizeList(custodians)
			const courseList = normalizeList(courses)
			const offList = normalizeList(offs)
			const runsList = normalizeList(runs)

			setDepartmentsById(Object.fromEntries(depList.map((d: any) => [String(d.id), d])))
			setProfessorsById(Object.fromEntries(profList.map((p: any) => [p.id, p])))
			setRoomsById(Object.fromEntries(roomList.map((r: any) => [r.id, r])))
			setCustodiansById(Object.fromEntries(custodianList.map((c: any) => [c.id, c])))
			setCoursesById(Object.fromEntries(courseList.map((c: any) => [c.id, c])))
			// Offerings are not mapped in endpoints.ts, so support both offering_id and id
			setOfferingsById(Object.fromEntries(offList.map((o: any) => [o.offering_id ?? o.id, o])))
			// Solver runs - map by id
			setSolverRunsById(Object.fromEntries(runsList.map((r: any) => [r.id, r])))

			writeSchedulesCache(schedulesCacheKey, {
				timestamp: Date.now(),
				lookups: {
					departmentsById: Object.fromEntries(depList.map((d: any) => [String(d.id), d])),
					professorsById: Object.fromEntries(profList.map((p: any) => [p.id, p])),
					roomsById: Object.fromEntries(roomList.map((r: any) => [r.id, r])),
					custodiansById: Object.fromEntries(custodianList.map((c: any) => [c.id, c])),
					coursesById: Object.fromEntries(courseList.map((c: any) => [c.id, c])),
					offeringsById: Object.fromEntries(offList.map((o: any) => [o.offering_id ?? o.id, o])),
					solverRunsById: Object.fromEntries(runsList.map((r: any) => [r.id, r])),
				},
				rawSchedules,
			})

			setLookupsLoaded(true)
		} catch (e: any) {
			setLookupsError(e?.response?.data?.detail || 'Failed to load schedule reference data')
			setLookupsLoaded(false)
		}
	}

	const loadSchedules = async () => {
		try {
			setError('')
			const raw = await fetchAllPages((skip, limit) => scheduleAPI.listAll(skip, limit), SCHEDULES_PAGE_SIZE) as RawSchedule[]
			setRawSchedules(raw || [])
			const cached = readSchedulesCache(schedulesCacheKey)
			writeSchedulesCache(schedulesCacheKey, {
				timestamp: Date.now(),
				lookups: cached?.lookups,
				rawSchedules: raw || [],
			})
		} catch (err: any) {
			const message = err?.response?.data?.detail || 'Failed to load schedules'
			setError(message)
		}
	}

	const loadAll = async (options?: { skipLookups?: boolean; skipSchedules?: boolean; background?: boolean }) => {
		if (!options?.background) setIsLoading(true)
		try {
			if (!options?.skipLookups) await loadLookups()
			if (!options?.skipSchedules) await loadSchedules()
		} finally {
			if (!options?.background) setIsLoading(false)
		}
	}

	const runIdsWithSchedules = useMemo(() => {
		const ids = new Set<number>()
		for (const s of rawSchedules || []) {
			const id = Number((s as any)?.solver_run_id)
			if (Number.isFinite(id) && id > 0) ids.add(id)
		}
		return ids
	}, [rawSchedules])

	const runIdFromUrl = useMemo(() => {
		const raw = searchParams.get('runId')
		if (!raw) return null
		const n = Number(raw)
		if (!Number.isFinite(n) || n <= 0) return null
		return n
	}, [searchParams])

	useEffect(() => {
		const saved = readSchedulesViewState(schedulesViewStateKey)
		if (!saved) return
		if (!runIdFromUrl && saved.selectedRunId) setSelectedRunId(saved.selectedRunId)
		if (saved.selectedProgramId) setSelectedProgramId(saved.selectedProgramId)
		if (saved.viewMode === 'table' || saved.viewMode === 'calendar') setViewMode(saved.viewMode)
		if (saved.exportScope) setExportScope(saved.exportScope)
		if (saved.yearSectionFilters) setYearSectionFilters(saved.yearSectionFilters)
	}, [runIdFromUrl, schedulesViewStateKey])

	useEffect(() => {
		writeSchedulesViewState(schedulesViewStateKey, {
			selectedRunId,
			selectedProgramId,
			viewMode,
			exportScope,
			yearSectionFilters,
		})
	}, [exportScope, schedulesViewStateKey, selectedProgramId, selectedRunId, viewMode, yearSectionFilters])

	const urlRequestedRun = useMemo(() => {
		if (!runIdFromUrl) return null
		const direct = solverRunsById[runIdFromUrl]
		if (direct) return direct
		if (runIdsWithSchedules.has(runIdFromUrl)) {
			return {
				id: runIdFromUrl,
				academic_year: null,
				semester: null,
				solver_type: null,
				status: 'completed',
			}
		}
		return null
	}, [runIdFromUrl, runIdsWithSchedules, solverRunsById])

	const runOptions = useMemo(() => {
		const runs = Object.values(solverRunsById || {}) as any[]
		// Allow viewing runs that have schedules saved, even if their status isn't "completed".
		// This prevents the Schedules page from looking "broken" when a run is marked failed
		// but still persisted schedules (e.g., crash-after-persist or timeout paths).
		const eligible = (runs || []).filter((r: any) => {
			const id = Number(r?.id)
			if (!Number.isFinite(id) || id <= 0) return false
			return String(r?.status) === 'completed' || runIdsWithSchedules.has(id)
		})
		const merged = urlRequestedRun ? [urlRequestedRun, ...eligible] : eligible
		const deduped = Array.from(
			new Map(
				merged
					.filter((run: any) => Number.isFinite(Number(run?.id)) && Number(run?.id) > 0)
					.map((run: any) => [Number(run.id), run]),
			).values(),
		)
		deduped.sort((a, b) => (b?.id ?? 0) - (a?.id ?? 0))
		return deduped
	}, [solverRunsById, runIdsWithSchedules, urlRequestedRun])

	const latestRunnableRun = useMemo(() => {
		return (runOptions || [])[0] || null
	}, [runOptions])

	const allowedDepartmentIds = useMemo(() => {
		if (isAdminView) return null
		const deptList = Object.values(departmentsById || {}) as any[]
		const ids = getChairModeDepartmentIdsFromDepartments(chairMode, deptList)
		return ids.length > 0 ? new Set(ids.map((id) => String(id).toUpperCase())) : null
	}, [chairMode, departmentsById, isAdminView])

	useEffect(() => {
		// If the user navigates here from Solver preview, prefer that runId.
		// Only apply it once and only if the run is visible or has schedules we can show.
		if (selectedRunId) return
		if (!urlRequestedRun) return
		const nextRunId = Number(urlRequestedRun?.id ?? runIdFromUrl)
		if (!Number.isFinite(nextRunId) || nextRunId <= 0) return
		setSelectedRunId(String(nextRunId))
		setExportScope(`run:${nextRunId}`)
	}, [runIdFromUrl, selectedRunId, urlRequestedRun])

	const exportFilteredRawSchedules = useMemo(() => {
		if (exportScope === 'all') return rawSchedules
		if (exportScope === 'generated') {
			return (rawSchedules || []).filter((s) => s.schedule_source === 'automated' || !!s.solver_run_id)
		}
		if (exportScope === 'run:latest') {
			const latest = latestRunnableRun || runOptions[0]
			if (!latest?.id) return rawSchedules
			return (rawSchedules || []).filter((s) => s.solver_run_id === latest.id)
		}
		if (exportScope.startsWith('run:')) {
			const runId = Number(exportScope.slice('run:'.length))
			if (!Number.isFinite(runId)) return rawSchedules
			return (rawSchedules || []).filter((s) => s.solver_run_id === runId)
		}
		return rawSchedules
	}, [exportScope, rawSchedules, runOptions, latestRunnableRun])

	// Keep the memoized list “used” (TypeScript noUnusedLocals) even when export actions
	// are conditionally wired below in the file.
	void exportFilteredRawSchedules

	const exportableProfessors = useMemo(() => {
		// Show all instructors (not just those present in the current schedule scope).
		// Dedupe by employee_id (same instructor can exist as multiple Professor rows across departments).
		const inChairScope = (pAny: any) => {
			if (!allowedDepartmentIds) return true
			const deptIds = Array.isArray(pAny?.department_ids) && pAny.department_ids.length > 0
				? pAny.department_ids
				: (pAny?.department_id ? [pAny.department_id] : [])
			if (!deptIds || deptIds.length === 0) return false
			return deptIds.some((id: any) => allowedDepartmentIds.has(String(id).toUpperCase()))
		}

		const byKey = new Map<string, { id: string; label: string }>()
		for (const pAny of Object.values(professorsById || {}) as any[]) {
			if (!pAny) continue
			if (!inChairScope(pAny)) continue
			// professorAPI maps backend professor_id -> id
			const id = Number(pAny.id)
			if (!Number.isFinite(id)) continue
			const employeeId = pAny?.employee_id ? String(pAny.employee_id) : ''
			const key = employeeId ? `emp:${employeeId}` : `id:${id}`
			const baseLabel = pAny?.professor_name || `PROF#${id}`
			const label = employeeId ? `${baseLabel} (${employeeId})` : baseLabel
			const existing = byKey.get(key)
			if (!existing || id < Number(existing.id)) {
				byKey.set(key, { id: String(id), label })
			}
		}

		const professors = Array.from(byKey.values()).sort((a, b) => a.label.localeCompare(b.label))
		return [{ id: ALL_INSTRUCTORS_VALUE, label: 'All Instructors' }, ...professors]
	}, [allowedDepartmentIds, professorsById])

	const filteredExportableProfessors = useMemo(() => {
		const q = exportProfessorQuery.trim().toLowerCase()
		if (!q) return exportableProfessors
		return exportableProfessors.filter((p) => String(p.label || '').toLowerCase().includes(q))
	}, [exportProfessorQuery, exportableProfessors])

	const exportProfessorSelectedLabel = useMemo(() => {
		if (!exportProfessorId) return ''
		return exportableProfessors.find((p) => String(p.id) === String(exportProfessorId))?.label || ''
	}, [exportProfessorId, exportableProfessors])

	useEffect(() => {
		if (!exportProfessorOpen) return
		const onMouseDown = (e: MouseEvent) => {
			const target = e.target as Node | null
			if (!target) return
			if (exportProfessorRef.current && exportProfessorRef.current.contains(target)) return
			setExportProfessorOpen(false)
			setExportProfessorQuery('')
		}
		document.addEventListener('mousedown', onMouseDown)
		return () => document.removeEventListener('mousedown', onMouseDown)
	}, [exportProfessorOpen])

	useEffect(() => {
		if (!exportProfessorOpen) return
		// Focus search when opened.
		setTimeout(() => exportProfessorInputRef.current?.focus(), 0)
	}, [exportProfessorOpen])

	useEffect(() => {
		// If chair-mode filters change (or lookups refresh), ensure the selected instructor is still selectable.
		if (!exportProfessorId) return
		const exists = exportableProfessors.some((p) => String(p.id) === String(exportProfessorId))
		if (!exists) {
			setExportProfessorId('')
		}
	}, [exportProfessorId, exportableProfessors])

	useEffect(() => {
		// Default to the latest run that is viewable in this page.
		if (selectedRunId) return
		if (urlRequestedRun) return
		if (!latestRunnableRun?.id) return
		setSelectedRunId(String(latestRunnableRun.id))
		setExportScope(`run:${latestRunnableRun.id}`)
	}, [latestRunnableRun?.id, selectedRunId, urlRequestedRun])

	const selectedRunMeta = useMemo(() => {
		const runId = Number(selectedRunId)
		if (!Number.isFinite(runId) || runId <= 0) return null
		return solverRunsById[runId] || (runIdFromUrl === runId ? urlRequestedRun : null) || null
	}, [runIdFromUrl, selectedRunId, solverRunsById, urlRequestedRun])

	const filteredRawSchedules = useMemo(() => {
		const runId = Number(selectedRunId)
		if (!Number.isFinite(runId) || runId <= 0) return []
		return (rawSchedules || []).filter((s) => s.solver_run_id === runId)
	}, [rawSchedules, selectedRunId])

	const professorDisplayLabel = 'Professor'
	const getProfessorDisplay = (row: Pick<ScheduleRow, 'professor'>) => row.professor

	const schedules: ScheduleRow[] = useMemo(() => {
		const expanded = (filteredRawSchedules || []).map((s: any) => {
			const offering = offeringsById[s.offering_id]
			const course = offering ? coursesById[offering.course_id] : null
			const professorId = Number(s.professor_id_snapshot ?? offering?.professor_id)
			const professor = Number.isFinite(professorId) && professorId > 0
				? professorsById[professorId]
				: (offering ? professorsById[offering.professor_id] : null)
			const department = offering?.department_id ? departmentsById[String(offering.department_id)] : null
			const room = roomsById[s.room_id]
			const custodian = room?.custodian_id ? custodiansById[room.custodian_id] : null
			const solverRun = s.solver_run_id ? solverRunsById[s.solver_run_id] : null

			const deptLabel = department
				? `${department.department_code} - ${department.department_name}`
				: 'Unknown Program'

			const yearLevel = inferYearLevel(course, s.section_id_snapshot || offering?.section_id, s.course_code_snapshot || course?.course_code)
			// Prefer snapshot fields so historical runs don't change when offerings/courses are edited.
			const courseCode = s.course_code_snapshot || course?.course_code || `COURSE#${offering?.course_id ?? '?'}`
			const courseName = s.course_name_snapshot || course?.course_name || ''
			const units = (course as any)?.units ?? null
			const payUnits = (course as any)?.pay_units ?? units
			const section = normalizeSectionLabel(s.section_id_snapshot || offering?.section_id || '')
			const profName = s.professor_name_snapshot || professor?.professor_name || `PROF#${offering?.professor_id ?? s.professor_id_snapshot ?? '?'}`
			const professorCodeLabel = String(professor?.employee_id || '').trim() || (Number.isFinite(professorId) && professorId > 0 ? `PROF#${professorId}` : 'PROF#?')
			const roomCode = room?.room_code ?? `ROOM#${s.room_id}`
			const custodianName = custodian
				? `${custodian.first_name ?? ''} ${custodian.last_name ?? ''}`.trim() || `CUST#${room?.custodian_id}`
				: 'Unassigned'
			const solverType = solverRun?.solver_type ?? null
			const ay = offering?.academic_year ?? null
			const academicYearPair = ay != null ? `${ay}-${ay + 1}` : '-'
			const expectedStudents = (offering as any)?.expected_student_count ?? null

			return {
				id: s.schedule_id,
				schedule_id: s.schedule_id,
				offering_id: Number(s.offering_id),
				department_id: offering?.department_id ?? null,
				department: deptLabel,
				year_level: yearLevel,
				academic_year: ay,
				semester: offering?.semester ?? null,
				academic_year_pair: academicYearPair,
				course_code: courseCode,
				course_name: courseName,
				expected_students: expectedStudents != null ? Number(expectedStudents) : null,
				units,
				pay_units: payUnits != null ? Number(payUnits) : null,
				section,
				professor: profName,
				professor_code_label: professorCodeLabel,
				room: roomCode,
				custodian: custodianName,
				day_of_week: s.day_of_week,
				start_time: s.start_time,
				end_time: s.end_time,
				meeting_type: s.meeting_type,
				schedule_source: s.schedule_source,
				solver_type: solverType,
				solver_run_id: s.solver_run_id ?? null,
				run_label: s.solver_run_id ? String(s.solver_run_id) : 'Manual',
				created_at: s.created_at,
			}
		})

		// Collapse duplicate rows that differ only by day_of_week (e.g., Monday+Wednesday at same time)
		type Bucket = {
			base: ScheduleRow
			days: string[]
		}
		const buckets = new Map<string, Bucket>()
		for (const row of expanded) {
			// Use offering_id as the primary key to avoid collapsing different offerings
			const key = [
				row.offering_id,
				row.room,
				row.start_time,
				row.end_time,
				row.meeting_type,
				row.solver_run_id ?? 'NA',
			].join('||')

			if (!buckets.has(key)) {
				buckets.set(key, { base: row, days: [row.day_of_week] })
				continue
			}
			buckets.get(key)!.days.push(row.day_of_week)
		}

		return Array.from(buckets.values()).map((b) => ({
			...b.base,
			days_list: b.days,
			day_of_week: formatDayPairing(b.days),
		})).sort(compareScheduleRows)
	}, [filteredRawSchedules, offeringsById, coursesById, professorsById, departmentsById, roomsById, custodiansById, solverRunsById])

	const emptyStateMessage = useMemo(() => {
		if (runOptions.length === 0) {
			return 'No schedules are available yet. Generate one first on the Scheduler page.'
		}
		const runNumber = Number(selectedRunMeta?.id ?? selectedRunId)
		const status = String(selectedRunMeta?.status || '').trim().toLowerCase()
		if (Number.isFinite(runNumber) && (status === 'pending' || status === 'running')) {
			return `Schedule #${runNumber} is still ${status}. The full schedule view will be available once the run finishes.`
		}
		if (Number.isFinite(runNumber) && status === 'failed') {
			return `Schedule #${runNumber} does not have saved schedules to show. Check the Scheduler page for the run details.`
		}
		return 'No schedules found for the selected schedule.'
	}, [runOptions.length, selectedRunId, selectedRunMeta])

	const availablePrograms = useMemo(() => {
		const byId = new Map<string, string>()
		for (const row of schedules || []) {
			const id = row.department_id
			if (!id) continue
			if (allowedDepartmentIds && !allowedDepartmentIds.has(String(id).toUpperCase())) continue
			byId.set(String(id), row.department)
		}
		return Array.from(byId.entries())
			.map(([id, label]) => ({ id, label }))
			.sort((a, b) => a.label.localeCompare(b.label))
	}, [schedules, allowedDepartmentIds])

	const visibleSchedules = useMemo(() => {
		let filtered = schedules || []
		if (allowedDepartmentIds) {
			filtered = filtered.filter((s) => s.department_id && allowedDepartmentIds.has(String(s.department_id).toUpperCase()))
		}
		if (selectedProgramId) {
			filtered = filtered.filter((s) => String(s.department_id || '') === String(selectedProgramId))
		}
		return filtered
	}, [schedules, selectedProgramId, allowedDepartmentIds])

	const selectedProgramLabel = useMemo(() => {
		if (!selectedProgramId) return ''
		return (
			availablePrograms.find((p) => p.id === selectedProgramId)?.label
			|| visibleSchedules?.[0]?.department
			|| ''
		)
	}, [availablePrograms, selectedProgramId, visibleSchedules])

	// const CalendarView = ({ items }: { items: ScheduleRow[] }) => {
	const CalendarView = ({
		items,
		isLoading,
	}: {
		items: ScheduleRow[]
		isLoading: boolean
	}) => {
	const days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
		const [isMobileCalendar, setIsMobileCalendar] = useState<boolean>(() => {
			if (typeof window === 'undefined') return false
			return window.matchMedia('(max-width: 767px)').matches
		})

		useEffect(() => {
			if (typeof window === 'undefined') return
			const mediaQuery = window.matchMedia('(max-width: 767px)')
			const update = () => setIsMobileCalendar(mediaQuery.matches)
			update()
			mediaQuery.addEventListener('change', update)
			return () => mediaQuery.removeEventListener('change', update)
		}, [])

		// 30-minute calendar grid with overlap rendering.
		const GRID_MINUTES = 30
		const ROW_HEIGHT_PX = isMobileCalendar ? 40 : 28
		const MIN_EVENT_HEIGHT_PX = isMobileCalendar ? 28 : 18
		const PX_PER_MINUTE = ROW_HEIGHT_PX / GRID_MINUTES

		const parseTimeToMinutes = (value: unknown): number | null => {
			const raw = String(value ?? '').trim()
			if (!raw) return null
			// Accept: "HH:MM", "H:MM", optional seconds, optional AM/PM suffix.
			// Examples: 07:30, 07:30:00, 7:30 PM, 7:30:00AM
			const upper = raw.toUpperCase()
			const ampmMatch = upper.match(/\b(AM|PM)\b/)
			const match = upper.match(/(\d{1,2})\s*:\s*(\d{2})/)
			if (!match) return null
			let hours = Number(match[1])
			const minutes = Number(match[2])
			if (!Number.isFinite(hours) || !Number.isFinite(minutes)) return null
			if (minutes < 0 || minutes >= 60) return null
			if (hours < 0 || hours > 23) return null

			if (ampmMatch) {
				const ampm = ampmMatch[1]
				// In 12-hour time, 12 AM = 00, 12 PM = 12.
				if (hours === 12) hours = 0
				if (ampm === 'PM') hours += 12
			}
			return hours * 60 + minutes
		}

		const compactMeetingType = (value: string) => {
			const type = String(value || '').toLowerCase()
			if (type === 'lecture') return 'Lec'
			if (type === 'lab') return 'Lab'
			return value
		}

		const formatHHMM = (mins: number) => {
			const h = Math.floor(Math.max(0, mins) / 60)
			const m = Math.floor(Math.max(0, mins) % 60)
			return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`
		}

		const floorToGrid = (mins: number) => Math.floor(mins / GRID_MINUTES) * GRID_MINUTES
		const ceilToGrid = (mins: number) => Math.ceil(mins / GRID_MINUTES) * GRID_MINUTES

		type DayEvent = {
			id: string
			day: string
			startMin: number
			endMin: number
			item: ScheduleRow
			col: number
			cols: number
		}

		const allDayEvents = useMemo(() => {
			const list: DayEvent[] = []
			for (const it of items || []) {
				const startMin = parseTimeToMinutes(it.start_time)
				const endMin = parseTimeToMinutes(it.end_time)
				if (startMin == null || endMin == null) continue
				if (!Number.isFinite(startMin) || !Number.isFinite(endMin) || endMin <= startMin) continue
				const st = formatHHMM(startMin)
				const et = formatHHMM(endMin)
				const itDays = it.days_list && it.days_list.length > 0 ? it.days_list : [it.day_of_week]
				for (const d of itDays || []) {
					const day = String(d)
					if (!day) continue
					list.push({
						id: `${it.offering_id}||${day}||${st}||${et}||${it.room}||${it.meeting_type}`,
						day,
						startMin,
						endMin,
						item: it,
						col: 0,
						cols: 1,
					})
				}
			}
			return list
		}, [items])

		const timeBounds = useMemo(() => {
			let minStart = Infinity
			let maxEnd = -Infinity
			for (const ev of allDayEvents) {
				minStart = Math.min(minStart, ev.startMin)
				maxEnd = Math.max(maxEnd, ev.endMin)
			}

			// Fallback range if nothing is scheduled.
			if (!Number.isFinite(minStart) || !Number.isFinite(maxEnd)) {
				minStart = 7 * 60
				maxEnd = 21 * 60
			}

			// Round to the 30-min grid.
			const start = floorToGrid(minStart)
			const end = ceilToGrid(maxEnd)
			// Keep a minimum visible window.
			return {
				startMin: start,
				endMin: Math.max(end, start + 6 * 60),
			}
		}, [allDayEvents])

		const timeSlots = useMemo(() => {
			const list: number[] = []
			// Render one row per grid interval. (The end bound is a boundary, not a row.)
			for (let t = timeBounds.startMin; t < timeBounds.endMin; t += GRID_MINUTES) {
				list.push(t)
			}
			return list
		}, [timeBounds])

		const overlaps = (a: DayEvent, b: DayEvent) => a.startMin < b.endMin && b.startMin < a.endMin

		const layoutByDay = useMemo(() => {
			const dayMap = new Map<string, DayEvent[]>()
			for (const d of days) dayMap.set(d, [])
			for (const ev of allDayEvents) {
				const canonicalDay = days.find((d) => d.toLowerCase() === ev.day.toLowerCase())
				if (!canonicalDay) continue
				dayMap.get(canonicalDay)!.push({ ...ev })
			}

			const assignLayout = (events: DayEvent[]) => {
				if (events.length === 0) return []
				// Build overlap-connected components.
				const n = events.length
				const adj: number[][] = Array.from({ length: n }, () => [])
				for (let i = 0; i < n; i++) {
					for (let j = i + 1; j < n; j++) {
						if (overlaps(events[i], events[j])) {
							adj[i].push(j)
							adj[j].push(i)
						}
					}
				}

				const seen = new Array(n).fill(false)
				for (let i = 0; i < n; i++) {
					if (seen[i]) continue
					// Collect component
					const stack = [i]
					seen[i] = true
					const idxs: number[] = []
					while (stack.length) {
						const cur = stack.pop()!
						idxs.push(cur)
						for (const nb of adj[cur]) {
							if (seen[nb]) continue
							seen[nb] = true
							stack.push(nb)
						}
					}

					const component = idxs.map((k) => events[k])
					component.sort((a, b) => a.startMin - b.startMin || b.endMin - a.endMin)
					const colEnd: number[] = []
					let colsUsed = 0
					for (const ev of component) {
						let col = 0
						for (; col < colEnd.length; col++) {
							if (colEnd[col] <= ev.startMin) break
						}
						if (col === colEnd.length) colEnd.push(ev.endMin)
						else colEnd[col] = ev.endMin
						ev.col = col
						colsUsed = Math.max(colsUsed, col + 1)
					}
					for (const ev of component) ev.cols = colsUsed
				}

				return events
			}

			const out: Record<string, DayEvent[]> = {}
			for (const d of days) {
				const evs = dayMap.get(d) || []
				evs.sort((a, b) => a.startMin - b.startMin || b.endMin - a.endMin)
				out[d] = assignLayout(evs)
			}
			return out
		}, [allDayEvents, days])

		const totalHeight = Math.max(0, timeSlots.length * ROW_HEIGHT_PX)
		const timeColumnWidthPx = isMobileCalendar ? 64 : 84
		const dayColumnMinWidthPx = isMobileCalendar ? 168 : 150
		const calendarGridTemplateColumns = `${timeColumnWidthPx}px repeat(${days.length}, minmax(${dayColumnMinWidthPx}px, 1fr))`
		const calendarMinWidthPx = timeColumnWidthPx + dayColumnMinWidthPx * days.length

		return (
			<div className="p-3 relative">
					{isLoading && (
						<div className="absolute inset-0 z-20 flex items-center justify-center bg-white/70 backdrop-blur-sm rounded-lg">
							<div className="flex flex-col items-center gap-2 text-gray-600">
								<RefreshCw size={28} className="animate-spin text-gray-500" />
								<span className="text-sm font-medium">Refreshing schedules...</span>
							</div>
						</div>
					)}

				<div className="overflow-auto max-h-[78vh] md:max-h-[70vh]">
					<div className="border border-gray-200 rounded-lg bg-white" style={{ minWidth: calendarMinWidthPx }}>
						<div className="grid bg-gray-50 border-b border-gray-200 sticky top-0 z-10" style={{ gridTemplateColumns: calendarGridTemplateColumns }}>
							<div className="p-3 md:p-2 text-base md:text-sm font-semibold text-gray-800 sticky left-0 z-20 bg-gray-50 border-r border-gray-200">Time</div>
							{days.map((d) => (
								<div key={d} className="p-3 md:p-2 text-base md:text-sm font-semibold text-gray-800 border-l border-gray-200">
									{d}
								</div>
							))}
						</div>

						<div className="grid" style={{ gridTemplateColumns: calendarGridTemplateColumns }}>
							{/* Time column */}
							<div className="bg-gray-50 sticky left-0 z-10 border-r border-gray-200">
								{timeSlots.map((t, idx) => {
									const isHour = t % 60 === 0
									return (
										<div
											key={`t-${t}`}
											className={`px-2 text-sm md:text-xs font-mono border-b ${isHour ? 'border-gray-300 text-gray-800 font-semibold' : 'border-gray-200 text-gray-600'} ${idx % 2 === 1 ? 'bg-gray-50/30' : ''}`}
											style={{ height: ROW_HEIGHT_PX }}
										>
											{formatMinutes12(t)}
										</div>
									)
								})}
							</div>

							{/* Day columns */}
							{days.map((day) => {
								const dayEvents = layoutByDay[day] || []
								return (
									<div key={day} className="relative border-l border-gray-200 overflow-hidden" style={{ height: totalHeight }}>
										{/* Background grid lines */}
										<div className="absolute inset-0 pointer-events-none">
											{timeSlots.map((t, idx) => {
												const isHour = t % 60 === 0
												return (
													<div
														key={`g-${day}-${t}`}
														className={`border-b ${isHour ? 'border-gray-300' : 'border-gray-200'} ${idx % 2 === 1 ? 'bg-gray-50/30' : ''}`}
														style={{ height: ROW_HEIGHT_PX }}
													/>
												)
											})}
										</div>

										{dayEvents.length === 0 ? (
											<div className="absolute inset-0 flex items-center justify-center text-xs text-gray-300">—</div>
										) : (
											dayEvents.map((ev) => {
												const top = (ev.startMin - timeBounds.startMin) * PX_PER_MINUTE
												const height = Math.max(MIN_EVENT_HEIGHT_PX, (ev.endMin - ev.startMin) * PX_PER_MINUTE - 2)
												const cols = Math.max(1, ev.cols || 1)
												const col = Math.max(0, ev.col || 0)
												const widthPct = 100 / cols
												const leftPct = col * widthPct
												const gapPx = 4
												// Keep a consistent pixel gap between overlap columns without pushing later
												// columns outside the day boundary (which can hide/overpaint events).
												const widthGapPx = (gapPx * (cols - 1)) / cols
												const leftGapPx = (gapPx * col) / cols
												const compactMode = height < (isMobileCalendar ? 86 : 72) || widthPct < (isMobileCalendar ? 62 : 55)
												const ultraCompactMode = height < (isMobileCalendar ? 56 : 44) || widthPct < (isMobileCalendar ? 40 : 34)
												const showRoomAndTypeLine = !ultraCompactMode
												const showProfessorOwnLine = !compactMode && height >= 78
												const isLab = String(ev.item.meeting_type || '').toLowerCase() === 'lab'
												const accentClass = isLab ? 'border-l-gray-500' : 'border-l-gray-800'
												const timeLabel = formatTimeRange12(ev.item.start_time, ev.item.end_time, '-')
												const professorDisplay = getProfessorDisplay(ev.item)
												const roomAndType = `${ev.item.room} • ${compactMeetingType(ev.item.meeting_type)}`
												const compactLine = professorDisplay ? `${roomAndType} • ${professorDisplay}` : roomAndType
												const cardTitle = [
													ev.item.course_code,
													ev.item.section ? `Section ${ev.item.section}` : '',
													timeLabel,
													roomAndType,
													`${professorDisplayLabel}: ${professorDisplay}`,
												].filter(Boolean).join('\n')
												return (
													<div
														key={ev.id}
														className={`absolute rounded-md border border-gray-200 bg-white overflow-hidden border-l-4 ${accentClass} hover:border-gray-300`}
														title={cardTitle}
														onClick={() => setExpandedSchedule(ev.item)}
														onKeyDown={(event) => {
															if (event.key === 'Enter' || event.key === ' ') {
																event.preventDefault()
																setExpandedSchedule(ev.item)
															}
														}}
														role="button"
														tabIndex={0}
														style={{
															top,
															height,
															left: `calc(${leftPct}% + ${leftGapPx}px)`,
															width: `calc(${widthPct}% - ${widthGapPx}px)`,
													}}
													>
																<div className={`h-full ${compactMode ? 'px-2 py-1.5 md:px-1.5 md:py-1' : 'px-2.5 py-1.5 md:px-2 md:py-1'} flex flex-col justify-start`}>
																	<div className={`${ultraCompactMode ? 'text-xs md:text-[10px]' : 'text-sm md:text-xs'} font-semibold text-gray-800 whitespace-normal break-words leading-tight`} title={ev.item.course_code}>
																{ev.item.course_code}
															</div>
															{ev.item.section ? (
																<div className="mt-0.5 min-w-0">
																			<span className={`inline-flex max-w-full rounded bg-gray-100 px-1.5 py-0.5 ${ultraCompactMode ? 'text-[10px] md:text-[9px]' : 'text-xs md:text-[10px]'} font-semibold uppercase tracking-wide text-gray-700`} title={`Section ${ev.item.section}`}>
																		<span className="whitespace-normal break-words">Section {ev.item.section}</span>
																	</span>
																</div>
															) : null}
																	<div className={`mt-0.5 ${ultraCompactMode ? 'text-[10px] md:text-[9px]' : 'text-xs md:text-[11px]'} text-gray-500 leading-tight whitespace-normal break-words`} title={timeLabel}>
																{timeLabel}
															</div>
														{showRoomAndTypeLine ? (
																	<div className={`${ultraCompactMode ? 'text-[10px] md:text-[9px]' : 'text-xs md:text-[11px]'} text-gray-700 whitespace-normal break-words leading-tight`} title={roomAndType}>
																<span className="font-medium">{ev.item.room}</span>
																<span className="text-gray-400"> • </span>
																<span className="capitalize">{ev.item.meeting_type}</span>
															</div>
														) : (
																	<div className={`${ultraCompactMode ? 'text-[10px] md:text-[9px]' : 'text-xs md:text-[11px]'} text-gray-700 whitespace-normal break-words leading-tight`} title={compactLine}>
																{compactLine}
															</div>
														)}
														{showProfessorOwnLine ? (
																	<div className="text-xs md:text-[11px] text-gray-600 whitespace-normal break-words leading-tight" title={professorDisplay}>
																{professorDisplay}
															</div>
														) : null}
													</div>
												</div>
											)
											})
										)}
									</div>
								)
							})}
						</div>
					</div>
				</div>
			</div>
		)
	}

	const columns: Column<ScheduleRow>[] = [
		{ header: 'Schedule', key: 'run_label', width: '110px', render: (_, row) => row.run_label || '-' },
		{ header: 'Course', key: 'course_code', width: '120px' },
		{ header: 'Course Name', key: 'course_name' },
		{ header: 'Pay Units', key: 'pay_units', width: '90px', render: (v) => (v != null ? String(v) : '-') },
		{ header: 'Section', key: 'section', width: '80px', render: (v) => (v ? String(v) : '-') },
		{ header: 'Expected', key: 'expected_students', width: '90px', render: (v) => (v != null ? String(v) : '-') },
		{ header: professorDisplayLabel, key: 'professor', width: '160px', render: (_, row) => getProfessorDisplay(row) },
		{ header: 'Room', key: 'room', width: '80px' },
		{ header: 'Custodian', key: 'custodian', width: '160px' },
		{ header: 'Day(s)', key: 'day_of_week', width: '100px' },
		{ header: 'Time', key: 'start_time', width: '160px', render: (_, row) => formatTimeRange12(row.start_time, row.end_time) },
		{ header: 'Type', key: 'meeting_type', width: '90px', render: (v) => v === 'lecture' ? 'Lec' : v === 'lab' ? 'Lab' : String(v) },
	]

	const [expandedGroups, setExpandedGroups] = useState<Record<string, boolean>>({})

	type YearGroup = {
		key: string
		year_level: number | null
		offering_count: number
		items: ScheduleRow[]
	}
	type DepartmentGroup = {
		key: string
		department: string
		offering_count: number
		years: YearGroup[]
	}

	const grouped = useMemo(() => {
		// Department → Year Level (selected run only)
		const deptMap = new Map<string, Map<string, ScheduleRow[]>>()

		for (const s of visibleSchedules) {
			const dept = s.department || 'Unknown Department'
			const year = s.year_level ?? null
			const yearKey = year == null ? 'NA' : String(year)

			if (!deptMap.has(dept)) deptMap.set(dept, new Map())
			const yearMap = deptMap.get(dept)!
			if (!yearMap.has(yearKey)) yearMap.set(yearKey, [])
			yearMap.get(yearKey)!.push({
				...s,
				section: normalizeSectionLabel(s.section),
			})
		}

		const departments: DepartmentGroup[] = []
		for (const [dept, yearMap] of deptMap.entries()) {
			const years: YearGroup[] = []
			for (const [yearKey, items] of yearMap.entries()) {
				items.sort(compareScheduleRows)
				const uniqueOfferings = new Set<number>()
				for (const it of items) {
					const oid = Number((it as any)?.offering_id)
					if (Number.isFinite(oid) && oid > 0) uniqueOfferings.add(oid)
				}
				years.push({
					key: `year::${dept}||${yearKey}`,
					year_level: yearKey === 'NA' ? null : Number(yearKey),
					offering_count: uniqueOfferings.size,
					items,
				})
			}
			years.sort((a, b) => (a.year_level ?? 999) - (b.year_level ?? 999))

			const deptOfferings = new Set<number>()
			for (const yr of years) {
				for (const it of yr.items) {
					const oid = Number((it as any)?.offering_id)
					if (Number.isFinite(oid) && oid > 0) deptOfferings.add(oid)
				}
			}

			departments.push({ key: `dept::${dept}`, department: dept, offering_count: deptOfferings.size, years })
		}
		departments.sort((a, b) => a.department.localeCompare(b.department))
		return departments
	}, [visibleSchedules])

	useEffect(() => {
		setYearSectionFilters((previous) => {
			const next: Record<string, string> = {}
			for (const dept of grouped) {
				for (const year of dept.years) {
					const current = previous[year.key]
					if (!current || current === ALL_SECTIONS_VALUE) continue
					const sections = new Set(year.items.map((item) => normalizeSectionLabel(item.section)).filter(Boolean))
					if (sections.has(current)) next[year.key] = current
				}
			}
			return Object.keys(next).length === Object.keys(previous).filter((key) => next[key]).length ? { ...previous, ...next } : next
		})
	}, [grouped])

	const setAllGroupsExpanded = (expanded: boolean) => {
		const next: Record<string, boolean> = {}
		for (const dept of grouped) {
			next[dept.key] = expanded
			for (const yr of dept.years) {
				next[yr.key] = expanded
			}
		}
		setExpandedGroups(next)
	}

	useEffect(() => {
		// Default view: expand all programs, and expand Year 1 within each program.
		// Users can still expand/collapse via headers or Expand/Collapse All.
		if (Object.keys(expandedGroups).length > 0) return
		if (!grouped || grouped.length === 0) return

		const nextExpanded: Record<string, boolean> = {}
		for (const dept of grouped) {
			nextExpanded[dept.key] = true
			const year1 = (dept.years || []).find((yr) => Number(yr.year_level) === 1)
			if (year1) nextExpanded[year1.key] = true
		}

		setExpandedGroups(nextExpanded)
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [grouped])

	const toggleGroup = (key: string, defaultExpanded = false) => {
		setExpandedGroups((prev) => {
			const current = prev[key] ?? defaultExpanded
			return { ...prev, [key]: !current }
		})
	}

	const downloadSelectedProgramCsv = async () => {
		try {
			setError('')
			const runIdNum = Number(selectedRunId)
			if (!Number.isFinite(runIdNum) || runIdNum <= 0) {
				setError('Select a schedule run first.')
				return
			}
			if (!selectedProgramId) {
				setError('Select a program to export.')
				return
			}

			const rows = visibleSchedules || []
			if (rows.length === 0) {
				setError('No schedules available for the selected program.')
				return
			}

			const escapeCsv = (value: unknown) => {
				const raw = value == null ? '' : String(value)
				const escaped = raw.replace(/\r\n/g, '\n').replace(/\r/g, '\n').replace(/"/g, '""')
				return /[\n",]/.test(escaped) ? `"${escaped}"` : escaped
			}

			const resolveProgramName = (row: ScheduleRow) => {
				const dep = row.department_id ? departmentsById[String(row.department_id)] : null
				const explicitName = String((dep as any)?.department_name || '').trim()
				if (explicitName) return explicitName

				const label = String(row.department || '').trim()
				if (!label) return ''

				// Fallback for labels like "CPE - Computer Engineering".
				const splitLabel = label.match(/^[A-Z0-9_\-/&().]+\s*-\s*(.+)$/)
				if (splitLabel?.[1]) return splitLabel[1].trim()

				return label
			}

			const header = [
				'Program',
				'Year Level',
				'Semester',
				'Course Code',
				'Course Name',
				'Section',
				'Professor',
				'Room',
				'Custodian',
				'Day(s)',
				'Start',
				'End',
				'Type',
			]

			const lines = [header.map(escapeCsv).join(',')]
			for (const r of rows) {
				const programName = resolveProgramName(r)
				lines.push(
					[
						programName,
						r.year_level ?? '',
						r.semester ?? '',
						r.course_code,
						r.course_name,
						r.section,
						r.professor,
						r.room,
						r.custodian,
						r.day_of_week,
						formatTime12(r.start_time),
						formatTime12(r.end_time),
						r.meeting_type,
					]
						.map(escapeCsv)
						.join(',')
				)
			}

			const filePart = (value: string) =>
				String(value || '')
					.trim()
					.replace(/\s+/g, '_')
					.replace(/[^a-zA-Z0-9_-]+/g, '')
					.slice(0, 48)
					|| 'program'

			const programLabel = resolveProgramName(rows[0])
				|| availablePrograms.find((p) => p.id === selectedProgramId)?.label
				|| rows[0]?.department
				|| 'program'

			const target = await chooseSaveTarget({
				suggestedName: `schedules_${filePart(programLabel)}_run-${runIdNum}.csv`,
				types: [{ description: 'CSV', accept: { 'text/csv': ['.csv'] } }],
			})
			if (!target) return

			setIsLoading(true)
			const csv = `${lines.join('\n')}\n`
			const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' })
			await saveBlobToTarget(blob, target)
			addNotification('success', 'Program schedule downloaded')
		} catch (err: any) {
			const message = err?.message || 'Failed to download program schedule'
			setError(message)
		} finally {
			setIsLoading(false)
		}
	}

	const downloadExcel = async () => {
		try {
			setError('')
			addNotification('info', 'Note: Excel exports use 24-hour (military) time format.')
			if (selectedProgramId) {
				addNotification(
					'info',
					'Note: The Excel export includes all schedules, not just the program you’ve filtered.'
				)
			}

			const params: any = {}
			let label = 'all'

			if (exportScope === 'all') {
				// no filters – export everything
			} else if (exportScope === 'generated') {
				params.schedule_source = 'automated'
				label = 'generated'
			} else if (exportScope === 'run:latest') {
				const latest = latestRunnableRun || runOptions[0]
				if (!latest?.id) {
					setError('No schedules available to export.')
					setIsLoading(false)
					return
				}
				params.solver_run_id = latest.id
				label = `run-${latest.id}`
			} else if (exportScope.startsWith('run:')) {
				const runId = Number(exportScope.slice('run:'.length))
				if (!Number.isFinite(runId)) {
					setError('Invalid run selected for export.')
					setIsLoading(false)
					return
				}
				params.solver_run_id = runId
				label = `run-${runId}`
			}

			const target = await chooseSaveTarget({
				suggestedName: `schedules_${label}.xlsx`,
				types: [{ description: 'Excel', accept: { 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': ['.xlsx'] } }],
			})
			if (!target) return

			setIsLoading(true)

			const { blob } = await scheduleAPI.exportExcel(params)
			await saveBlobToTarget(blob, target)
		} catch (err: any) {
			const message = err?.response?.data?.detail || 'Failed to download Excel'
			setError(message)
		} finally {
			setIsLoading(false)
		}
	}

	const downloadInstructorExcel = async () => {
		try {
			setError('')
			addNotification('info', 'Note: Excel exports use 24-hour (military) time format.')
			const exportAllInstructors = exportProfessorId === ALL_INSTRUCTORS_VALUE
			const profIdNum = Number(exportProfessorId)
			if (!exportAllInstructors && (!Number.isFinite(profIdNum) || profIdNum <= 0)) {
				setError('Select an instructor to export.')
				return
			}

			const params: any = {}
			let label = 'all'

			if (exportScope === 'all') {
				// no filters
			} else if (exportScope === 'generated') {
				params.schedule_source = 'automated'
				label = 'generated'
			} else if (exportScope === 'run:latest') {
				const latest = latestRunnableRun || runOptions[0]
				if (!latest?.id) {
					setError('No schedules available to export.')
					setIsLoading(false)
					return
				}
				params.solver_run_id = latest.id
				label = `run-${latest.id}`
			} else if (exportScope.startsWith('run:')) {
				const runId = Number(exportScope.slice('run:'.length))
				if (!Number.isFinite(runId)) {
					setError('Invalid run selected for export.')
					setIsLoading(false)
					return
				}
				params.solver_run_id = runId
				label = `run-${runId}`
			}

			const suggestedName = exportAllInstructors
				? `instructor_schedule_all_${label}.xlsx`
				: `instructor_schedule_prof-${profIdNum}_${label}.xlsx`

			const target = await chooseSaveTarget({
				suggestedName,
				types: [{ description: 'Excel', accept: { 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': ['.xlsx'] } }],
			})
			if (!target) return

			setIsLoading(true)

			const { blob } = exportAllInstructors
				? await scheduleAPI.exportExcel(params)
				: await scheduleAPI.exportInstructorExcel(profIdNum, params)
			await saveBlobToTarget(blob, target)
			addNotification('success', exportAllInstructors ? 'All instructor schedules downloaded' : 'Instructor schedule downloaded')
		} catch (err: any) {
			const message = err?.response?.data?.detail || 'Failed to download instructor schedule'
			setError(message)
		} finally {
			setIsLoading(false)
		}
	}

	return (
		<div className="space-y-6">
			{/* Header Card with Filter and Refresh */}
			<div className="card">
				<div className="flex flex-col gap-4">
					{/* Title row */}
					<div className="flex items-center gap-2">
						<span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-teal-100 bg-teal-50 text-teal-700">
							<Eye size={20} />
						</span>
						<h2 className="text-2xl font-bold">View Schedules</h2>
					</div>

					{/* Controls – wrap nicely */}
						<div className="flex flex-wrap items-center gap-3">
							{/* View toggle */}
							<div className="inline-flex rounded-lg border border-gray-300 overflow-hidden">
								<button
								type="button"
								onClick={() => setViewMode('table')}
								className={`px-3 py-2 text-sm ${viewMode === 'table' ? 'bg-gray-100 font-semibold' : 'bg-white'}`}
							>
								Table
							</button>
							<button
								type="button"
								onClick={() => setViewMode('calendar')}
								className={`px-3 py-2 text-sm border-l border-gray-300 ${viewMode === 'calendar' ? 'bg-gray-100 font-semibold' : 'bg-white'}`}
							>
									Calendar
								</button>
							</div>

						{/* Run picker */}
						<div className="flex items-center gap-2">
							<label className="text-sm text-gray-700 whitespace-nowrap">Schedule:</label>
							<select
								value={selectedRunId}
								onChange={(e) => handleRunChange(e.target.value)}
								className="px-3 py-2 border border-gray-300 rounded-lg text-sm min-w-[180px]"
							>
								{runOptions.map((r: any) => (
									<option key={r.id} value={String(r.id)}>
										{r.id}
									</option>
								))}
							</select>
						</div>

						{/* Program filter */}
						<div className="flex items-center gap-2">
							<label className="text-sm text-gray-700 whitespace-nowrap">Program:</label>
							<select
								value={selectedProgramId}
								onChange={(e) => setSelectedProgramId(e.target.value)}
								className="px-3 py-2 border border-gray-300 rounded-lg text-sm min-w-[220px]"
								disabled={(availablePrograms || []).length === 0}
							>
								<option value="">All Programs</option>
								{availablePrograms.map((p) => (
									<option key={`prog-${p.id}`} value={p.id}>
										{p.label}
									</option>
								))}
							</select>
						</div>

						{/* Refresh button */}
						<button
							type="button"
							// onClick={() => void loadAll()}
							onClick={() => {
								setCalendarRefreshKey(prev => prev + 1) // 🔧 ADDED
								void loadAll()}}
							disabled={isLoading}
							className="inline-flex h-9 w-9 items-center justify-center rounded-md border border-transparent text-[color:var(--color-refresh)] transition hover:border-emerald-200 hover:bg-emerald-50 hover:text-emerald-700 disabled:cursor-not-allowed disabled:opacity-50"
							aria-label="Refresh"
							title={isLoading ? 'Refreshing...' : 'Refresh'}
						>
							<RefreshCw size={18} className={isLoading ? 'animate-spin' : ''} />
						</button>

						{/* Expand/collapse helpers (applies to the sections below) */}
						<div className="flex items-center gap-2 ml-auto">
							<button
								type="button"
								onClick={() => setAllGroupsExpanded(true)}
								disabled={isLoading || grouped.length === 0}
								className="btn btn-sm bg-gray-100 text-gray-700 hover:bg-gray-200 disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
								title="Expand all groups"
							>
								<Maximize2 size={14} className="text-gray-600" aria-hidden="true" />
								Expand All
							</button>
							<button
								type="button"
								onClick={() => setAllGroupsExpanded(false)}
								disabled={isLoading || grouped.length === 0}
								className="btn btn-sm bg-gray-100 text-gray-700 hover:bg-gray-200 disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2"
								title="Collapse all groups"
							>
								<Minimize2 size={14} className="text-gray-600" aria-hidden="true" />
								Collapse All
							</button>
						</div>
					</div>
				</div>
			</div>

			{/* Export / Download Card */}
			<div className="card">
				<div className="flex flex-col gap-4">
					<div className="flex items-center gap-2">
						<span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-blue-100 bg-blue-50 text-blue-700">
							<Download size={20} />
						</span>
						<h3 className="text-xl font-bold">Export / Download</h3>
					</div>

					<div className="grid gap-3 lg:grid-cols-3">
						{/* Export scope */}
						<section className="rounded-xl border border-blue-100 bg-blue-50/40 p-3">
							<div className="mb-2 text-sm font-semibold text-blue-900">Export Scope</div>
							<div className="flex flex-col gap-2">
								<label className="text-xs font-medium text-blue-800">Choose schedule source</label>
								<select
									value={exportScope}
									onChange={(e) => setExportScope(e.target.value)}
									className="w-full px-3 py-2 border border-blue-200 rounded-lg text-sm bg-white"
								>
									<option value="run:latest">Latest Schedule</option>
									{runOptions.map((r: any) => (
										<option key={`exp-${r.id}`} value={`run:${r.id}`}>
											Schedule #{r.id}
										</option>
									))}
									<option value="generated">Generated (All)</option>
									<option value="all">All Schedules</option>
								</select>
								<button
									type="button"
									onClick={() => void downloadExcel()}
									disabled={isLoading}
									className="inline-flex items-center justify-center gap-2 rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50"
									title="Download Excel"
								>
									<Download size={16} />
									<span>Download Excel</span>
								</button>
								<p className="text-xs text-blue-800/80">Exports based on selected scope.</p>
							</div>
						</section>

						{/* Instructor export */}
						<section className="rounded-xl border border-sky-100 bg-sky-50/40 p-3">
							<div className="mb-2 text-sm font-semibold text-sky-900">Instructor Export</div>
							<div className="flex flex-col gap-2">
								<label className="text-xs font-medium text-sky-800">Select instructor</label>
								<div ref={exportProfessorRef} className="relative">
									<button
										type="button"
										onClick={() => setExportProfessorOpen((v) => !v)}
										onKeyDown={(e) => {
											if (e.key === 'Escape') {
												setExportProfessorOpen(false)
												setExportProfessorQuery('')
											}
										}}
										className="w-full px-3 py-2 border border-sky-200 rounded-lg text-sm flex items-center justify-between gap-2 bg-white"
										aria-haspopup="listbox"
										aria-expanded={exportProfessorOpen}
										role="combobox"
										aria-label="Select instructor"
										title={exportProfessorSelectedLabel || 'Select instructor…'}
									>
										<span className={`truncate ${exportProfessorSelectedLabel ? 'text-gray-900' : 'text-gray-500'}`}>
											{exportProfessorSelectedLabel || 'Select instructor…'}
										</span>
										<ChevronDown size={16} className="text-gray-400" aria-hidden="true" />
									</button>

									{exportProfessorOpen && (
										<div className="absolute z-50 mt-1 w-full rounded-lg border border-gray-200 bg-white shadow-lg overflow-hidden">
											<div className="p-2 border-b border-gray-100 bg-gray-50">
												<div className="relative">
													<Search size={16} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-400" aria-hidden="true" />
													<input
														ref={exportProfessorInputRef}
														type="text"
														value={exportProfessorQuery}
														onChange={(e) => setExportProfessorQuery(e.target.value)}
														placeholder="Search instructors..."
														className="w-full pl-8 pr-3 py-2 border border-gray-200 rounded-md text-sm focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
														onKeyDown={(e) => {
															if (e.key === 'Escape') {
																setExportProfessorOpen(false)
																setExportProfessorQuery('')
															}
														}}
													/>
												</div>
											</div>

											<div className="max-h-64 overflow-y-auto">
												{filteredExportableProfessors.length === 0 ? (
													<div className="px-3 py-3 text-sm text-gray-500">No instructors found.</div>
												) : (
													filteredExportableProfessors.map((p) => {
														const selected = String(p.id) === String(exportProfessorId)
														return (
															<button
																type="button"
																key={`prof-exp-${p.id}`}
																onClick={() => {
																	setExportProfessorId(String(p.id))
																	setExportProfessorOpen(false)
																	setExportProfessorQuery('')
																}}
																className={`w-full text-left px-3 py-2 text-sm hover:bg-blue-50 ${selected ? 'bg-blue-50 text-blue-700' : 'text-gray-800'}`}
																role="option"
																aria-selected={selected}
																title={p.label}
															>
																<span className="block truncate">{p.label}</span>
															</button>
														)
													})
												)}
											</div>
										</div>
									)}
								</div>
								<button
									type="button"
									onClick={() => void downloadInstructorExcel()}
									disabled={isLoading || !exportProfessorId}
									className="inline-flex items-center justify-center gap-2 rounded-lg border border-sky-200 bg-white px-3 py-2 text-sm font-medium text-sky-700 transition hover:bg-sky-50 disabled:cursor-not-allowed disabled:opacity-50"
									title="Download Instructor Excel"
								>
									<Download size={16} />
									<span>Download Instructor</span>
								</button>
								<p className="text-xs text-sky-800/80">
									{!exportProfessorId
										? 'Select an instructor to enable download.'
										: exportProfessorId === ALL_INSTRUCTORS_VALUE
											? 'Downloads one workbook containing all instructors for the selected scope.'
											: 'Uses selected instructor and export scope.'}
								</p>
							</div>
						</section>

						{/* Program export */}
						<section className="rounded-xl border border-indigo-100 bg-indigo-50/40 p-3">
							<div className="mb-2 text-sm font-semibold text-indigo-900">Program Export</div>
							<div className="flex flex-col gap-2">
								<div className="text-xs font-medium text-indigo-800">Selected program</div>
								<div className="rounded-lg border border-indigo-200 bg-white px-3 py-2 text-sm text-gray-700 truncate" title={selectedProgramLabel || 'Select a program above'}>
									{selectedProgramLabel || 'Select a program above'}
								</div>
								<button
									type="button"
									onClick={() => void downloadSelectedProgramCsv()}
									disabled={isLoading || !selectedProgramId}
									className="inline-flex items-center justify-center gap-2 rounded-lg border border-indigo-200 bg-white px-3 py-2 text-sm font-medium text-indigo-700 transition hover:bg-indigo-50 disabled:cursor-not-allowed disabled:opacity-50"
									title={selectedProgramLabel ? `Download Program CSV (${selectedProgramLabel})` : 'Download Program CSV'}
								>
									<Download size={16} />
									<span>Download Program CSV</span>
								</button>
								<p className="text-xs text-indigo-800/80">
									{selectedProgramId ? 'Exports only the selected program schedule rows.' : 'Pick a program above to enable CSV export.'}
								</p>
							</div>
						</section>
					</div>
				</div>
			</div>

			{error && (
				<div className="p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg">
					{error}
				</div>
			)}
			{lookupsError && (
				<div className="p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg">
					{lookupsError}
				</div>
			)}

			{grouped.length === 0 ? (
				<div className="card text-center py-12">
					<div className="text-6xl mb-4">📭</div>
					<h3 className="text-xl font-semibold text-gray-700 mb-2">No Schedules Found</h3>
					<p className="text-gray-500">{emptyStateMessage}</p>
				</div>
			) : (
				grouped.map((dept) => {
					const deptExpanded = expandedGroups[dept.key] ?? false
					const totalItems = dept.years.reduce((sum, yr) => sum + yr.items.length, 0)
					return (
						<div key={dept.key} className="card border-l-4 border-l-blue-500">
							{/* Department Header */}
							<button
								type="button"
								onClick={() => toggleGroup(dept.key, false)}
								className="w-full text-left"
							>
								<div className="flex items-center justify-between gap-3">
									<div className="flex items-center gap-3">
										{deptExpanded ? <ChevronDown size={20} className="text-gray-500" /> : <ChevronRight size={20} className="text-gray-500" />}
										<Landmark size={24} className="text-blue-600" />
										<div>
											<div className="text-lg font-bold text-gray-800">{dept.department}</div>
											<div className="text-sm text-gray-500">
												{dept.years.length} year level(s) • {dept.offering_count} offering(s) • {totalItems} schedule(s)
											</div>
										</div>
									</div>
								</div>
							</button>

							{deptExpanded && (
								<div className="mt-4 ml-6 space-y-4">
									{dept.years.map((yr) => {
										const yrExpanded = expandedGroups[yr.key] ?? false
										const yrItems = yr.items.length
										const yearSectionOptions = Array.from(
											new Set(yr.items.map((item) => normalizeSectionLabel(item.section)).filter(Boolean))
										).sort((left, right) => left.localeCompare(right))
										const yearSelectedSection = yearSectionFilters[yr.key] ?? ALL_SECTIONS_VALUE
										const yearVisibleItems = yearSelectedSection === ALL_SECTIONS_VALUE
											? yr.items
											: yr.items.filter((item) => normalizeSectionLabel(item.section) === yearSelectedSection)
										return (
											<div key={yr.key} className="border-l-2 border-l-purple-300 pl-4">
												{/* Year Level Header */}
												<button
													type="button"
													onClick={() => toggleGroup(yr.key, false)}
													className="w-full text-left mb-3"
												>
													<div className="flex items-center gap-2">
														{yrExpanded ? <ChevronDown size={16} className="text-gray-400" /> : <ChevronRight size={16} className="text-gray-400" />}
														<GraduationCap size={18} className="text-purple-600" />
														<span className="font-semibold text-gray-700">
															{formatOrdinalYearLabel(yr.year_level)}
														</span>
														<span className="text-sm text-gray-500">({yr.offering_count} offerings • {yrItems} schedules)</span>
													</div>
												</button>

												{yrExpanded && (
													<div className="space-y-3">
														<div className="flex flex-wrap items-center gap-3 rounded-lg border border-gray-200 bg-white px-3 py-2">
															<label className="text-sm text-gray-700 whitespace-nowrap">Section:</label>
															<select
																value={yearSelectedSection}
																onChange={(e) => setYearSectionFilters((prev) => ({ ...prev, [yr.key]: e.target.value }))}
																className="px-3 py-2 border border-gray-300 rounded-lg text-sm min-w-[140px]"
																disabled={yearSectionOptions.length === 0}
															>
																<option value={ALL_SECTIONS_VALUE}>All Sections</option>
																{yearSectionOptions.map((section) => (
																	<option key={`${yr.key}::${section}`} value={section}>
																		{section}
																	</option>
																))}
															</select>
															<span className="text-sm text-gray-500">{yearVisibleItems.length} visible schedule(s)</span>
														</div>
														<div className="rounded-lg border border-gray-200 bg-gray-50">
															{yearVisibleItems.length === 0 ? (
																<div className="px-4 py-8 text-center text-sm text-gray-500">
																	No schedules found for section {yearSelectedSection} in this year level.
																</div>
															) : viewMode === 'table' ? (
																<DataTable
																	title={undefined}
																	data={yearVisibleItems}
																	columns={columns}
																	isLoading={isLoading || !lookupsLoaded}
																/>
															) : (
																<CalendarView
																	key={`calendar-${calendarRefreshKey}`}
																	items={yearVisibleItems}
																	isLoading={isLoading || !lookupsLoaded}
																/>
															)}
														</div>
													</div>
												)}
											</div>
										)
									})}
								</div>
							)}
						</div>
					)
				})
			)}

			{expandedSchedule ? (
				<div className="fixed inset-0 z-50 flex items-center justify-center bg-black/35 px-4 py-6" onClick={() => setExpandedSchedule(null)}>
					<div className="w-full max-w-lg rounded-2xl bg-white shadow-2xl" onClick={(event) => event.stopPropagation()}>
						<div className="flex items-start justify-between gap-4 border-b border-gray-200 px-5 py-4">
							<div>
								<div className="text-lg font-bold text-gray-900">{expandedSchedule.course_code}</div>
								<div className="mt-1 text-sm text-gray-600">{expandedSchedule.course_name || 'Schedule details'}</div>
							</div>
							<button
								type="button"
								onClick={() => setExpandedSchedule(null)}
								className="inline-flex h-9 w-9 items-center justify-center rounded-lg border border-gray-200 text-gray-500 hover:bg-gray-50 hover:text-gray-700"
								aria-label="Close details"
							>
								<X size={18} />
							</button>
						</div>
						<div className="grid grid-cols-1 gap-3 px-5 py-4 text-sm text-gray-700 sm:grid-cols-2">
							<div><span className="font-semibold text-gray-900">Section:</span> {expandedSchedule.section || '-'}</div>
							<div><span className="font-semibold text-gray-900">Day(s):</span> {expandedSchedule.day_of_week || '-'}</div>
							<div><span className="font-semibold text-gray-900">Time:</span> {formatTimeRange12(expandedSchedule.start_time, expandedSchedule.end_time)}</div>
							<div><span className="font-semibold text-gray-900">Type:</span> {expandedSchedule.meeting_type}</div>
							<div><span className="font-semibold text-gray-900">Room:</span> {expandedSchedule.room}</div>
							<div><span className="font-semibold text-gray-900">{professorDisplayLabel}:</span> {getProfessorDisplay(expandedSchedule)}</div>
							<div><span className="font-semibold text-gray-900">Department:</span> {expandedSchedule.department}</div>
							<div><span className="font-semibold text-gray-900">Semester:</span> {expandedSchedule.semester ?? '-'}</div>
							<div><span className="font-semibold text-gray-900">Pay Units:</span> {expandedSchedule.pay_units ?? '-'}</div>
							<div><span className="font-semibold text-gray-900">Expected Students:</span> {expandedSchedule.expected_students ?? '-'}</div>
							<div><span className="font-semibold text-gray-900">Schedule Source:</span> {expandedSchedule.schedule_source}</div>
						</div>
					</div>
				</div>
			) : null}
		</div>
	)
}
