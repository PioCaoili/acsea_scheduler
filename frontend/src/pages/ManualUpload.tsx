import { useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, BookCheck, CheckCircle, Eye, FileSpreadsheet, Loader2, Trash2, UploadCloud, X } from 'lucide-react'
import { uploadAPI } from '../api/endpoints'
import { formatPhilippineDateTime } from '../utils/philippineTime'
import { formatTimeRange12 } from '../utils/timeFormat'
import { useUIStore } from '../store'

const MANUAL_UPLOADS_CACHE_KEY = 'manual-checker-recent-uploads'

type UploadRecord = {
	upload_id: number
	filename: string
	uploaded_by?: string | null
	upload_timestamp?: string
	academic_year?: number | null
	semester?: number | null
	evaluation_mode?: 'partial' | 'full' | string
	completeness_score?: number | null
	similarity_score?: number | null
	total_raw_rows?: number | null
	total_entries?: number | null
	total_violations?: number | null
	total_penalty_points?: number | null
	hard_violation_count?: number | null
	hard_affected_entry_count?: number | null
	soft_violation_count?: number | null
	validation_status?: string | null
	error_summary?: string | null
	skipped_constraints?: SkippedConstraint[]
}

type RawRow = {
	raw_row_id: number
	upload_id: number
	program?: string | null
	year_level?: string | null
	subject_code?: string | null
	section?: string | null
	subject_title?: string | null
	room?: string | null
	teacher?: string | null
	day?: string | null
	time_from?: string | null
	time_to?: string | null
	lec_units?: string | null
	lab_units?: string | null
	pay_units?: string | null
	no_of_enlisted?: string | null
	row_index: number
	is_valid: boolean
	validation_status?: string | null
	status_message?: string | null
	generated_schedule_id?: number | null
}

type CompletenessPayload = UploadRecord & {
	raw_rows?: RawRow[]
}

type ViolationMetricPayload = {
	schedule_count: number
	total_penalty_points: number
	max_penalty_points: number
	points: number
	csr: number
	hard_violation_count: number
	hard_affected_entry_count?: number
	soft_violation_count: number
	completeness_score: number
	similarity_score?: number | null
	has_hard_violations: boolean
}

type ViolationSummaryItem = {
	rule_code?: string | null
	rule_name?: string | null
	constraint_type?: string | null
	count?: number | null
}

type ViolationItem = {
	violation_id: number
	schedule_id: number
	offering_id?: number | null
	rule_code?: string | null
	rule_name?: string | null
	constraint_type?: string | null
	violation_details?: string | null
	violation_details_human?: string | null
	penalty_points?: number | null
	course_code?: string | null
	course_name?: string | null
	section_id?: string | null
	course_offering?: string | null
	room_id?: number | null
	room_code?: string | null
	room_name?: string | null
	day_of_week?: string | null
	start_time?: string | null
	end_time?: string | null
	violation_start_time?: string | null
	violation_end_time?: string | null
}

type ViolationsPayload = {
	upload_id: number
	total_violations: number
	total_penalty_points: number
	metrics?: ViolationMetricPayload
	summary?: ViolationSummaryItem[]
	violations?: ViolationItem[]
	hard_violation_count?: number
	hard_affected_entry_count?: number
	soft_violation_count?: number
	skipped_constraints?: SkippedConstraint[]
}

type UploadGapSummary = {
	summary: string
	details: string[]
}

type ViolationAccent = {
	container: string
	badge: string
	summaryCard: string
	title: string
}

type SkippedConstraint = {
	rule_code: string
	label: string
	applies_when: string
	reason: string
}

type ViolationSeverityFilter = 'all' | 'hard' | 'soft'
type ViolationSortOption = 'penalty-desc' | 'rule-asc' | 'course-asc' | 'day-time-asc'

type UploadProgressState = {
	startedAt: number
	totalFiles: number
	currentFileIndex: number
	currentFileName: string | null
	successfulCount: number
	failedCount: number
}

type UploadFailure = {
	fileName: string
	message: string
}

const formatGapField = (value: string) => value.replace(/_/g, ' ').trim()

const parseSummaryCount = (text: string, label: string) => {
	const match = text.match(new RegExp(`${label}:\\s*(\\d+)`, 'i'))
	return match ? Number(match[1] || 0) : 0
}

const formatPercent = (value?: number | null) => (typeof value === 'number' && Number.isFinite(value) ? `${value.toFixed(2)}%` : '-')

const formatElapsedTime = (elapsedSeconds: number) => {
	const safeSeconds = Math.max(0, Math.floor(elapsedSeconds || 0))
	const hours = Math.floor(safeSeconds / 3600)
	const minutes = Math.floor((safeSeconds % 3600) / 60)
	const seconds = safeSeconds % 60

	if (hours > 0) {
		return `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
	}

	return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
}

const hardAffectedCount = (source?: { hard_affected_entry_count?: number | null; hard_violation_count?: number | null } | null) => Number(source?.hard_affected_entry_count ?? source?.hard_violation_count ?? 0)

const totalViolationCount = (payload?: ViolationsPayload | null) => Number(payload?.total_violations ?? (Number(payload?.metrics?.hard_violation_count ?? 0) + Number(payload?.metrics?.soft_violation_count ?? 0)))

const isUploadComplete = (upload?: UploadRecord | null) => {
	if (!upload) return false
	return Number(upload.completeness_score ?? 0) >= 100 && String(upload.evaluation_mode || '').toLowerCase() === 'full'
}

const summarizeUploadGaps = (upload: UploadRecord): UploadGapSummary => {
	const summaryText = String(upload.error_summary || '')
	const lines = summaryText
		.split('\n')
		.map((line) => line.trim())
		.filter(Boolean)

	const counts = new Map<string, number>()
	const details: string[] = []
	const missingDataRows = parseSummaryCount(summaryText, 'Missing data rows')
	const dataDifferenceRows = parseSummaryCount(summaryText, 'Data difference rows')
	const manualIntervalRows = parseSummaryCount(summaryText, 'Manual interval-check rows')

	for (const line of lines) {
		const marker = 'Missing fields:'
		const markerIndex = line.indexOf(marker)
		if (markerIndex < 0) continue

		const fields = line
			.slice(markerIndex + marker.length)
			.split(',')
			.map((field) => formatGapField(field))
			.filter(Boolean)

		if (!fields.length) continue

		details.push(line)
		for (const field of fields) {
			counts.set(field, (counts.get(field) || 0) + 1)
		}
	}

	for (const line of lines) {
		if (/no offering found|manual interval-based checker|timeslot not found/i.test(line)) {
			details.push(line)
		}
	}

	const summaryParts: string[] = []
	if (missingDataRows > 0) summaryParts.push(`missing data in ${missingDataRows} row${missingDataRows === 1 ? '' : 's'}`)
	if (dataDifferenceRows > 0) summaryParts.push(`data differences in ${dataDifferenceRows} row${dataDifferenceRows === 1 ? '' : 's'}`)
	if (manualIntervalRows > 0) summaryParts.push(`manual interval checks in ${manualIntervalRows} row${manualIntervalRows === 1 ? '' : 's'}`)

	if (summaryParts.length > 0) {
		return {
			summary: summaryParts.join(', '),
			details: details.slice(0, 3),
		}
	}

	if (counts.size > 0) {
		const summary = Array.from(counts.entries())
			.sort((left, right) => right[1] - left[1] || left[0].localeCompare(right[0]))
			.slice(0, 3)
			.map(([field, count]) => `${field} missing in ${count} row${count === 1 ? '' : 's'}`)
			.join(', ')

		return {
			summary,
			details: details.slice(0, 3),
		}
	}

	const fallback = lines.find((line) => !line.startsWith('Data difference') && !line.startsWith('Acceptable threshold') && !line.startsWith('Threshold result') && line !== 'Details:')
	return {
		summary: fallback || 'Some uploaded rows could not be matched or validated against the current system data.',
		details: [],
	}
}

const isHardViolation = (constraintType: unknown, ruleCode?: unknown) => {
	const normalizedType = String(constraintType || '').toLowerCase()
	if (normalizedType === 'hard') return true
	if (normalizedType === 'soft') return false
	return String(ruleCode || '').toUpperCase().startsWith('HC')
}

const offeringLabel = (violation: ViolationItem) => {
	if (violation.course_offering) return String(violation.course_offering)
	const code = String(violation.course_code || '').trim()
	const section = String(violation.section_id || '').trim()
	if (code && section) return `${code} ${section}`
	return code || '-'
}

const roomLabel = (violation: ViolationItem) => {
	const code = String(violation.room_code || '').trim()
	const name = String(violation.room_name || '').trim()
	if (code && name) return `${code} - ${name}`
	return code || name || '-'
}

const detailsText = (violation: ViolationItem) => String(violation.violation_details_human || violation.violation_details || '').trim()

const timeRangeLabel = (violation: ViolationItem) => {
	const label = formatTimeRange12(violation.violation_start_time ?? violation.start_time, violation.violation_end_time ?? violation.end_time)
	return label || '-'
}

const daySortRank = (value?: string | null) => {
	const normalized = String(value || '').trim().toLowerCase()
	const ranks: Record<string, number> = {
		m: 1,
		mon: 1,
		monday: 1,
		t: 2,
		tue: 2,
		tuesday: 2,
		w: 3,
		wed: 3,
		wednesday: 3,
		th: 4,
		thu: 4,
		thursday: 4,
		f: 5,
		fri: 5,
		friday: 5,
		s: 6,
		sat: 6,
		saturday: 6,
		su: 7,
		sun: 7,
		sunday: 7,
	}
	return ranks[normalized] ?? 99
}

const violationSearchText = (violation: ViolationItem) => (
	[
		String(violation.rule_code || ''),
		String(violation.rule_name || ''),
		String(violation.constraint_type || ''),
		offeringLabel(violation),
		roomLabel(violation),
		String(violation.day_of_week || ''),
		timeRangeLabel(violation),
		detailsText(violation),
		String(violation.course_name || ''),
	]
		.join(' ')
		.toLowerCase()
)
const skippedConstraintCodesLabel = (items?: SkippedConstraint[] | null) => {
	const codes = (items || []).map((item) => String(item.rule_code || '').trim()).filter(Boolean)
	return codes.length ? codes.join(', ') : 'None'
}
const renderSkippedConstraints = (items?: SkippedConstraint[] | null) => {
	const skipped = (items || []).filter(Boolean)
	if (!skipped.length) return null

	return (
		<div className="rounded-xl border border-slate-200 bg-slate-50 p-4">
			<div className="text-sm font-semibold text-slate-900">Skipped constraints in manual checker</div>
			<div className="mt-3 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
				{skipped.map((item) => (
					<div key={`${item.rule_code}-${item.applies_when}`} className="rounded-lg border border-slate-200 bg-white p-3">
						<div className="flex items-center gap-2">
							<div className="rounded-full bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-700">{item.rule_code}</div>
							<div className="text-sm font-medium text-slate-900">{item.label}</div>
						</div>
						<p className="mt-2 text-xs font-medium uppercase tracking-[0.14em] text-slate-500">{item.applies_when}</p>
						<p className="mt-2 text-sm leading-6 text-slate-600">{item.reason}</p>
					</div>
				))}
			</div>
		</div>
	)
}

export default function ManualUpload() {
	const [files, setFiles] = useState<File[]>([])
	const [uploadErrors, setUploadErrors] = useState<UploadFailure[]>([])
	const [isDragOver, setIsDragOver] = useState(false)
	const [isUploading, setIsUploading] = useState(false)
	const [uploadProgress, setUploadProgress] = useState<UploadProgressState | null>(null)
	const [uploadElapsedSeconds, setUploadElapsedSeconds] = useState(0)
	const [uploadsLoading, setUploadsLoading] = useState(false)
	const [uploads, setUploads] = useState<UploadRecord[]>(() => {
		try {
			const cached = window.sessionStorage.getItem(MANUAL_UPLOADS_CACHE_KEY)
			if (!cached) return []
			const parsed = JSON.parse(cached)
			return Array.isArray(parsed) ? (parsed as UploadRecord[]) : []
		} catch {
			return []
		}
	})
	const [selectedUploadIds, setSelectedUploadIds] = useState<number[]>([])
	const [deletingUploadIds, setDeletingUploadIds] = useState<number[]>([])
	const [isDeletingBatch, setIsDeletingBatch] = useState(false)
	const [showCompletenessModal, setShowCompletenessModal] = useState(false)
	const [completenessLoading, setCompletenessLoading] = useState(false)
	const [completenessError, setCompletenessError] = useState<string | null>(null)
	const [activeCompletenessUploadId, setActiveCompletenessUploadId] = useState<number | null>(null)
	const [completenessData, setCompletenessData] = useState<CompletenessPayload | null>(null)
	const [showViolationsModal, setShowViolationsModal] = useState(false)
	const [violationsLoading, setViolationsLoading] = useState(false)
	const [violationsError, setViolationsError] = useState<string | null>(null)
	const [activeViolationsUploadId, setActiveViolationsUploadId] = useState<number | null>(null)
	const [violationsData, setViolationsData] = useState<ViolationsPayload | null>(null)
	const [violationSearchQuery, setViolationSearchQuery] = useState('')
	const [violationSeverityFilter, setViolationSeverityFilter] = useState<ViolationSeverityFilter>('all')
	const [violationRuleFilter, setViolationRuleFilter] = useState('all')
	const [violationSort, setViolationSort] = useState<ViolationSortOption>('penalty-desc')
	const fileInputRef = useRef<HTMLInputElement | null>(null)
	const completenessRequestIdRef = useRef(0)
	const violationsRequestIdRef = useRef(0)

	const { addNotification, sidebarOpen } = useUIStore()

	useEffect(() => {
		void loadUploads({ showLoading: uploads.length === 0 })
	}, [])

	useEffect(() => {
		try {
			window.sessionStorage.setItem(MANUAL_UPLOADS_CACHE_KEY, JSON.stringify(uploads))
		} catch {
			// Ignore storage failures and keep the in-memory list.
		}
	}, [uploads])

	useEffect(() => {
		const refreshUploads = () => {
			void loadUploads()
		}

		const handleVisibilityChange = () => {
			if (document.visibilityState === 'visible') {
				refreshUploads()
			}
		}

		window.addEventListener('focus', refreshUploads)
		document.addEventListener('visibilitychange', handleVisibilityChange)

		return () => {
			window.removeEventListener('focus', refreshUploads)
			document.removeEventListener('visibilitychange', handleVisibilityChange)
		}
	}, [])

	useEffect(() => {
		setViolationSearchQuery('')
		setViolationSeverityFilter('all')
		setViolationRuleFilter('all')
		setViolationSort('penalty-desc')
	}, [violationsData?.upload_id])

	useEffect(() => {
		if (!isUploading || !uploadProgress?.startedAt) {
			setUploadElapsedSeconds(0)
			return
		}

		const updateElapsed = () => {
			setUploadElapsedSeconds(Math.max(0, Math.floor((Date.now() - uploadProgress.startedAt) / 1000)))
		}

		updateElapsed()
		const intervalId = window.setInterval(updateElapsed, 1000)

		return () => {
			window.clearInterval(intervalId)
		}
	}, [isUploading, uploadProgress?.startedAt])

	const loadUploads = async (options?: { showLoading?: boolean }) => {
		if (options?.showLoading) {
			setUploadsLoading(true)
		}
		try {
			const response = await uploadAPI.listUploads(0, 50)
			const nextUploads = (response?.items || response || []) as UploadRecord[]
			if (Array.isArray(nextUploads)) {
				setUploads(nextUploads)
			}
		} catch (err) {
			console.error('Failed to load uploads', err)
			if (options?.showLoading) {
				addNotification?.('error', 'Failed to load recent uploads')
			}
		} finally {
			if (options?.showLoading) {
				setUploadsLoading(false)
			}
		}
	}

	const appendFiles = (incoming: File[]) => {
		if (!incoming.length) return
		setUploadErrors([])
		setFiles((prev) => {
			const fileMap = new Map<string, File>()
			for (const file of prev) fileMap.set(`${file.name}|${file.size}|${file.lastModified}`, file)
			for (const file of incoming) fileMap.set(`${file.name}|${file.size}|${file.lastModified}`, file)
			return Array.from(fileMap.values())
		})
	}

	const getUploadErrorMessage = (err: any) => err?.response?.data?.detail || err?.message || 'Upload failed'

	const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
		appendFiles(Array.from(e.target.files || []))
		e.currentTarget.value = ''
	}

	const openFilePicker = () => {
		fileInputRef.current?.click()
	}

	const removeFile = (index: number) => {
		setFiles((prev) => prev.filter((_, idx) => idx !== index))
	}

	const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
		e.preventDefault()
		setIsDragOver(false)
		appendFiles(Array.from(e.dataTransfer.files || []))
	}

	const handleDragOver = (e: React.DragEvent<HTMLDivElement>) => {
		e.preventDefault()
		setIsDragOver(true)
	}

	const handleDragLeave = (e: React.DragEvent<HTMLDivElement>) => {
		e.preventDefault()
		setIsDragOver(false)
	}

	const handleUpload = async () => {
		if (!files.length) {
			addNotification?.('error', 'Please select one or more files to upload')
			return
		}

		const totalFiles = files.length
		setUploadErrors([])
		setIsUploading(true)
		setUploadProgress({
			startedAt: Date.now(),
			totalFiles,
			currentFileIndex: 1,
			currentFileName: files[0]?.name || null,
			successfulCount: 0,
			failedCount: 0,
		})
		try {
			let success = 0
			let failed = 0
			const failedUploads: UploadFailure[] = []
			for (const [index, file] of files.entries()) {
				setUploadProgress((prev) => prev ? {
					...prev,
					currentFileIndex: index + 1,
					currentFileName: file.name,
					successfulCount: success,
					failedCount: failed,
				} : prev)
				try {
						await uploadAPI.upload(file)
					success += 1
				} catch (err: any) {
					failed += 1
					failedUploads.push({
						fileName: file.name,
						message: getUploadErrorMessage(err),
					})
				}
				setUploadProgress((prev) => prev ? {
					...prev,
					currentFileIndex: Math.min(index + 1, totalFiles),
					currentFileName: file.name,
					successfulCount: success,
					failedCount: failed,
				} : prev)
			}
			setUploadErrors(failedUploads)
			if (success > 0) addNotification?.('success', `Uploaded ${success} file(s) successfully`)
			if (failedUploads.length === 1) {
				addNotification?.('error', `${failedUploads[0].fileName}: ${failedUploads[0].message}`)
			} else if (failed > 0) {
				addNotification?.('error', `Failed to upload ${failed} file(s). Review the exact errors below.`)
			}
			setFiles([])
			await loadUploads()
		} catch (err: any) {
			console.error('Upload failed', err)
			addNotification?.('error', getUploadErrorMessage(err))
		} finally {
			setIsUploading(false)
			setUploadProgress(null)
			setUploadElapsedSeconds(0)
		}
	}

	const openCompleteness = async (uploadId: number) => {
		const requestId = ++completenessRequestIdRef.current
		setActiveCompletenessUploadId(uploadId)
		setCompletenessError(null)
		setCompletenessData(null)
		setShowCompletenessModal(true)
		try {
			setCompletenessLoading(true)
			const data = await uploadAPI.getUploadCompleteness(uploadId)
			if (requestId !== completenessRequestIdRef.current) return
			setCompletenessData(data)
		} catch (err: any) {
			if (requestId !== completenessRequestIdRef.current) return
			const message = err?.response?.data?.detail || 'Failed to load validation report'
			setCompletenessError(message)
			addNotification?.('error', message)
		} finally {
			if (requestId === completenessRequestIdRef.current) {
				setCompletenessLoading(false)
			}
		}
	}

	const openViolations = async (uploadId: number) => {
		const requestId = ++violationsRequestIdRef.current
		setActiveViolationsUploadId(uploadId)
		setViolationsError(null)
		setViolationsData(null)
		setShowViolationsModal(true)
		try {
			setViolationsLoading(true)
			const data = await uploadAPI.getUploadViolations(uploadId)
			if (requestId !== violationsRequestIdRef.current) return
			setViolationsData(data)
		} catch (err: any) {
			if (requestId !== violationsRequestIdRef.current) return
			const message = err?.response?.data?.detail || 'Failed to load violations'
			setViolationsError(message)
			addNotification?.('error', message)
		} finally {
			if (requestId === violationsRequestIdRef.current) {
				setViolationsLoading(false)
			}
		}
	}

	const closeCompletenessModal = () => {
		completenessRequestIdRef.current += 1
		setShowCompletenessModal(false)
		setCompletenessLoading(false)
		setCompletenessError(null)
		setActiveCompletenessUploadId(null)
	}

	const closeViolationsModal = () => {
		violationsRequestIdRef.current += 1
		setShowViolationsModal(false)
		setViolationsLoading(false)
		setViolationsError(null)
		setActiveViolationsUploadId(null)
	}

	const toggleSelectedUpload = (uploadId: number) => {
		setSelectedUploadIds((prev) => prev.includes(uploadId) ? prev.filter((id) => id !== uploadId) : [...prev, uploadId])
	}

	const recentUploads = useMemo(() => uploads.slice(0, 6), [uploads])
	const uploadProgressSummary = useMemo(() => {
		if (!uploadProgress) return null
		const completedCount = uploadProgress.successfulCount + uploadProgress.failedCount
		const pendingCount = Math.max(0, uploadProgress.totalFiles - completedCount)
		return {
			completedCount,
			pendingCount,
			elapsedLabel: formatElapsedTime(uploadElapsedSeconds),
		}
	}, [uploadElapsedSeconds, uploadProgress])

	const toggleSelectAllRecent = () => {
		const recentIds = recentUploads.map((upload) => upload.upload_id)
		setSelectedUploadIds((prev) => recentIds.every((id) => prev.includes(id)) ? prev.filter((id) => !recentIds.includes(id)) : Array.from(new Set([...prev, ...recentIds])))
	}

	const deleteOneUpload = async (upload: UploadRecord) => {
		const confirmed = window.confirm(`Delete upload #${upload.upload_id} (${upload.filename})? This will remove its checked rows, schedules, and violations.`)
		if (!confirmed) return

		setDeletingUploadIds((prev) => [...prev, upload.upload_id])
		try {
			await uploadAPI.deleteUpload(upload.upload_id)
			setSelectedUploadIds((prev) => prev.filter((id) => id !== upload.upload_id))
			await loadUploads()
			addNotification?.('success', `Deleted upload #${upload.upload_id}`)
		} catch (err: any) {
			addNotification?.('error', err?.response?.data?.detail || 'Failed to delete upload')
		} finally {
			setDeletingUploadIds((prev) => prev.filter((id) => id !== upload.upload_id))
		}
	}

	const deleteSelectedUploads = async () => {
		if (!selectedUploadIds.length) {
			addNotification?.('error', 'Select at least one upload to delete')
			return
		}
		const confirmed = window.confirm(`Delete ${selectedUploadIds.length} selected upload(s)? This action cannot be undone.`)
		if (!confirmed) return

		setIsDeletingBatch(true)
		setDeletingUploadIds(selectedUploadIds)
		try {
			await uploadAPI.deleteUploads(selectedUploadIds)
			setSelectedUploadIds([])
			await loadUploads()
			addNotification?.('success', `Deleted ${selectedUploadIds.length} upload(s)`)
		} catch (err: any) {
			addNotification?.('error', err?.response?.data?.detail || 'Failed to delete selected uploads')
		} finally {
			setDeletingUploadIds([])
			setIsDeletingBatch(false)
		}
	}

	const allRecentSelected = recentUploads.length > 0 && recentUploads.every((upload) => selectedUploadIds.includes(upload.upload_id))
	const completenessStats = useMemo(() => {
		const rows = completenessData?.raw_rows || []
		const totalRows = rows.length
		const processableRows = rows.filter((row) => row.validation_status === 'pass' || row.validation_status === 'reconstructed').length
		const missingDataRows = rows.filter((row) => String(row.status_message || '').includes('Missing fields:')).length
		const dataDifferenceRows = rows.filter((row) => !row.is_valid && !String(row.status_message || '').includes('Missing fields:')).length
		const manualIntervalRows = rows.filter((row) => String(row.status_message || '').toLowerCase().includes('manual interval-based checker')).length
		return { totalRows, processableRows, missingDataRows, dataDifferenceRows, manualIntervalRows }
	}, [completenessData])

	const completenessGapSummary = useMemo(() => {
		if (!completenessData) return null
		return summarizeUploadGaps(completenessData)
	}, [completenessData])

	const violationRuleOptions = useMemo(() => {
		const summary = Array.isArray(violationsData?.summary) ? violationsData.summary : []
		const violations = Array.isArray(violationsData?.violations) ? violationsData.violations : []
		const options = new Map<string, { code: string; label: string }>()

		for (const item of summary) {
			const code = String(item.rule_code || '').trim().toUpperCase()
			if (!code) continue
			const label = String(item.rule_name || code).trim() || code
			options.set(code, { code, label })
		}

		for (const item of violations) {
			const code = String(item.rule_code || '').trim().toUpperCase()
			if (!code || options.has(code)) continue
			const label = String(item.rule_name || code).trim() || code
			options.set(code, { code, label })
		}

		return Array.from(options.values()).sort((left, right) => left.code.localeCompare(right.code))
	}, [violationsData])

	const violationView = useMemo(() => {
		const allViolations = Array.isArray(violationsData?.violations) ? violationsData.violations : []
		const allSummary = Array.isArray(violationsData?.summary) ? violationsData.summary : []
		const summaryMeta = new Map<string, { rule_name?: string | null; constraint_type?: string | null }>()

		for (const item of allSummary) {
			const code = String(item.rule_code || '').trim().toUpperCase()
			if (!code) continue
			summaryMeta.set(code, {
				rule_name: item.rule_name,
				constraint_type: item.constraint_type,
			})
		}

		const normalizedQuery = violationSearchQuery.trim().toLowerCase()
		const filtered = allViolations.filter((violation) => {
			const ruleCode = String(violation.rule_code || '').trim().toUpperCase()
			const severity = isHardViolation(violation.constraint_type, violation.rule_code) ? 'hard' : 'soft'

			if (violationSeverityFilter !== 'all' && severity !== violationSeverityFilter) {
				return false
			}

			if (violationRuleFilter !== 'all' && ruleCode !== violationRuleFilter) {
				return false
			}

			if (normalizedQuery && !violationSearchText(violation).includes(normalizedQuery)) {
				return false
			}

			return true
		})

		const sorted = [...filtered].sort((left, right) => {
			const leftCode = String(left.rule_code || '').trim().toUpperCase()
			const rightCode = String(right.rule_code || '').trim().toUpperCase()
			const leftPenalty = Number(left.penalty_points ?? 0)
			const rightPenalty = Number(right.penalty_points ?? 0)
			const leftCourse = offeringLabel(left)
			const rightCourse = offeringLabel(right)
			const leftDay = daySortRank(left.day_of_week)
			const rightDay = daySortRank(right.day_of_week)
			const leftStart = String(left.violation_start_time || left.start_time || '')
			const rightStart = String(right.violation_start_time || right.start_time || '')

			if (violationSort === 'rule-asc') {
				return leftCode.localeCompare(rightCode) || leftCourse.localeCompare(rightCourse) || leftDay - rightDay || leftStart.localeCompare(rightStart)
			}

			if (violationSort === 'course-asc') {
				return leftCourse.localeCompare(rightCourse) || leftCode.localeCompare(rightCode) || leftDay - rightDay || leftStart.localeCompare(rightStart)
			}

			if (violationSort === 'day-time-asc') {
				return leftDay - rightDay || leftStart.localeCompare(rightStart) || leftCode.localeCompare(rightCode) || leftCourse.localeCompare(rightCourse)
			}

			return rightPenalty - leftPenalty || leftCode.localeCompare(rightCode) || leftCourse.localeCompare(rightCourse) || leftDay - rightDay || leftStart.localeCompare(rightStart)
		})

		const hardViolations = sorted.filter((violation) => isHardViolation(violation.constraint_type, violation.rule_code))
		const softViolations = sorted.filter((violation) => !isHardViolation(violation.constraint_type, violation.rule_code))

		const buildSummary = (items: ViolationItem[]): ViolationSummaryItem[] => {
			const counts = new Map<string, ViolationSummaryItem>()
			for (const item of items) {
				const code = String(item.rule_code || '').trim().toUpperCase()
				if (!code) continue

				const existing = counts.get(code)
				if (existing) {
					existing.count = Number(existing.count ?? 0) + 1
					continue
				}

				const meta = summaryMeta.get(code)
				counts.set(code, {
					rule_code: code,
					rule_name: item.rule_name || meta?.rule_name || code,
					constraint_type: item.constraint_type || meta?.constraint_type || (code.startsWith('HC') ? 'hard' : 'soft'),
					count: 1,
				})
			}

			return Array.from(counts.values()).sort((left, right) => (
				Number(right.count ?? 0) - Number(left.count ?? 0)
				|| String(left.rule_code || '').localeCompare(String(right.rule_code || ''))
			))
		}

		return {
			totalCount: allViolations.length,
			filteredCount: sorted.length,
			hardViolations,
			softViolations,
			hardSummary: buildSummary(hardViolations),
			softSummary: buildSummary(softViolations),
		}
	}, [violationsData, violationRuleFilter, violationSearchQuery, violationSeverityFilter, violationSort])

	const renderViolationSection = (
		title: string,
		description: string,
		summary: ViolationSummaryItem[],
		violations: ViolationItem[],
		accentClasses: ViolationAccent,
	) => (
		<section className={`rounded-2xl border p-4 ${accentClasses.container}`}>
			<div className="flex flex-col gap-2 border-b border-current/10 pb-4 md:flex-row md:items-end md:justify-between">
				<div>
					<h4 className={`text-base font-semibold ${accentClasses.title}`}>{title}</h4>
					<p className="mt-1 text-sm text-slate-600">{description}</p>
				</div>
				<div className={`rounded-full px-3 py-1 text-xs font-semibold ${accentClasses.badge}`}>
					{violations.length} violation(s)
				</div>
			</div>

			{summary.length > 0 ? (
				<div className="mt-4 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
					{summary.map((item, index) => (
						<div key={`${String(item.rule_code || item.rule_name || 'rule')}-${index}`} className={`rounded-xl border p-3 ${accentClasses.summaryCard}`}>
							<div className="flex items-start justify-between gap-3">
								<div>
									<div className="font-mono text-sm font-semibold text-slate-900">{item.rule_code || '-'}</div>
									<div className="mt-1 text-sm text-slate-700">{item.rule_name || 'Unnamed rule'}</div>
								</div>
								<div className="text-right">
									<div className="text-lg font-semibold text-slate-900">{Number(item.count ?? 0).toLocaleString()}</div>
									<div className="text-xs text-slate-500">cases</div>
								</div>
							</div>
						</div>
					))}
				</div>
			) : null}

			{violations.length > 0 ? (
				<div className="mt-4 space-y-3">
					{violations.map((violation, index) => (
						<div key={`${String(violation.rule_code || 'rule')}-${index}`} className="rounded-xl border border-slate-200 bg-white p-4">
							<div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_23rem] lg:items-start">
								<div className="min-w-0 space-y-2">
									<div className="flex flex-wrap items-center gap-2 min-w-0">
										<div className={`rounded-full px-2.5 py-1 text-xs font-semibold ${accentClasses.badge}`}>{String(violation.rule_code || '-')}</div>
										<div className="min-w-0 text-sm font-medium text-slate-900 break-words">{offeringLabel(violation)}</div>
									</div>
									<p className="text-sm leading-6 text-slate-700 break-words">{detailsText(violation) || 'No details were returned for this violation.'}</p>
								</div>
								<div className="grid gap-2 text-sm sm:grid-cols-3 lg:grid-cols-3">
									<div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
										<div className="text-xs font-medium uppercase tracking-[0.14em] text-slate-500">Room</div>
										<div className="mt-1 text-slate-900 break-words">{roomLabel(violation)}</div>
									</div>
									<div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
										<div className="text-xs font-medium uppercase tracking-[0.14em] text-slate-500">Day</div>
										<div className="mt-1 text-slate-900 break-words">{String(violation.day_of_week || '-')}</div>
									</div>
									<div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
										<div className="text-xs font-medium uppercase tracking-[0.14em] text-slate-500">Time</div>
										<div className="mt-1 font-mono text-slate-900">{timeRangeLabel(violation)}</div>
									</div>
								</div>
							</div>
						</div>
					))}
				</div>
			) : (
				<div className="mt-4 rounded-xl border border-dashed border-slate-300 bg-white px-4 py-6 text-sm text-slate-500">
					No violations in this section.
				</div>
			)}
		</section>
	)

	return (
		<>
			<div className="space-y-6">
			<div className="card">
				<h2 className="text-2xl font-bold flex items-center gap-2">
					<span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-blue-100 bg-blue-50 text-blue-700">
						<BookCheck size={20} />
					</span>
					<span>Manual Checker</span>
				</h2>
				<p className="mt-2 w-full text-sm leading-6 text-slate-600">
					Upload manually created schedules to evaluate them. The system will validate each row against the current offerings, rooms, timeslots, and other system data, then report any violations and scoring metrics.
				</p>
			</div>

			<div className="card space-y-5">
				<div className="text-xl font-semibold text-gray-700 flex items-center gap-2">
					<UploadCloud size={20} className="text-gray-700" aria-hidden="true" />
					<span>Upload Schedule</span>
				</div>

				{isUploading && uploadProgress && uploadProgressSummary ? (
					<div className="rounded-xl border border-blue-200 bg-blue-50 px-4 py-4 shadow-sm">
						<div className="flex flex-col gap-4 md:flex-row md:items-start md:justify-between">
							<div className="flex items-start gap-3">
								<div className="mt-0.5 inline-flex h-10 w-10 items-center justify-center rounded-full bg-white text-blue-600 shadow-sm">
									<Loader2 size={20} className="animate-spin" />
								</div>
								<div>
									<div className="text-xs font-semibold uppercase tracking-[0.16em] text-blue-700">Evaluation In Progress</div>
									<div className="mt-1 text-base font-semibold text-slate-900">Manual checker is validating your upload.</div>
									<div className="mt-1 text-sm leading-6 text-slate-600">Larger files can take close to a minute. Keep this page open while the evaluation finishes.</div>
								</div>
							</div>
							<div className="grid gap-3 sm:grid-cols-3 md:min-w-[24rem]">
								<div className="rounded-lg border border-blue-100 bg-white px-3 py-3">
									<div className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">Elapsed</div>
									<div className="mt-1 text-xl font-bold text-slate-900">{uploadProgressSummary.elapsedLabel}</div>
								</div>
								<div className="rounded-lg border border-blue-100 bg-white px-3 py-3">
									<div className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">Progress</div>
									<div className="mt-1 text-xl font-bold text-slate-900">{uploadProgressSummary.completedCount}/{uploadProgress.totalFiles}</div>
								</div>
								<div className="rounded-lg border border-blue-100 bg-white px-3 py-3">
									<div className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">Current File</div>
									<div className="mt-1 truncate text-sm font-semibold text-slate-900" title={uploadProgress.currentFileName || undefined}>{uploadProgress.currentFileName || '-'}</div>
									<div className="mt-1 text-xs text-slate-500">File {Math.min(uploadProgress.currentFileIndex, uploadProgress.totalFiles)} of {uploadProgress.totalFiles}</div>
								</div>
							</div>
						</div>
						<div className="mt-4 grid gap-3 sm:grid-cols-3">
							<div className="rounded-lg border border-blue-100 bg-white px-3 py-3">
								<div className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">Succeeded</div>
								<div className="mt-1 text-lg font-bold text-emerald-600">{uploadProgress.successfulCount}</div>
							</div>
							<div className="rounded-lg border border-blue-100 bg-white px-3 py-3">
								<div className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">Failed</div>
								<div className="mt-1 text-lg font-bold text-rose-600">{uploadProgress.failedCount}</div>
							</div>
							<div className="rounded-lg border border-blue-100 bg-white px-3 py-3">
								<div className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">Remaining</div>
								<div className="mt-1 text-lg font-bold text-blue-600">{uploadProgressSummary.pendingCount}</div>
							</div>
						</div>
					</div>
				) : null}

				<div>
					<div className="mb-4 rounded-xl border border-slate-200 bg-slate-50 px-4 py-3">
						<div className="text-sm font-semibold text-slate-700">Upload Format Sample (Headers)</div>
						<p className="mt-1 text-xs leading-5 text-slate-600">
							Uploaded Excel/CSV should include the following column headers.
						</p>
						<div className="mt-3 rounded-lg border border-slate-200 bg-white px-3 py-2">
							<div className="font-mono text-xs leading-5 text-slate-700 break-words">
								PROGRAM | YEAR_LEVEL | SUBJ_CODE | SECTION | SUBJECT_TITLE | UNITS | PAY_UNITS | LEC | LAB | DAY | TIMEFROM | TIMETO | ROOM | TEACHER | NO_OF_ENLISTED
							</div>
						</div>
					</div>
					<div
						onDrop={handleDrop}
						onDragOver={handleDragOver}
						onDragLeave={handleDragLeave}
						onClick={openFilePicker}
						onKeyDown={(e) => {
							if (e.key === 'Enter' || e.key === ' ') {
								e.preventDefault()
								openFilePicker()
							}
						}}
						role="button"
						tabIndex={0}
						className={`flex min-h-[12rem] cursor-pointer flex-col items-center justify-center rounded-xl border border-dashed px-6 py-10 text-center transition-colors ${isDragOver ? 'border-blue-500 bg-blue-50' : 'border-slate-300 bg-slate-50 hover:bg-slate-100'}`}
					>
						<div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-gray-100 text-gray-500">
							<UploadCloud size={24} />
						</div>
						<div className="mt-4 text-sm font-semibold text-gray-800">Drop Schedule file/s here</div>
						<div className="mt-1 text-xs text-gray-500">or click to browse</div>
						<div className="mt-4 text-xs text-gray-400">Supports Excel (.xlsx, .xls) and CSV</div>

						<input
							ref={fileInputRef}
							id="manual-checker-upload"
							type="file"
							multiple
							accept=".csv,.xlsx,.xls"
							onChange={handleFileChange}
							className="hidden"
						/>
					</div>

					{files.length > 0 ? (
						<div className="mt-4 flex flex-wrap gap-2" onClick={(e) => e.stopPropagation()}>
							{files.map((file, index) => (
								<div key={`${file.name}-${file.size}-${file.lastModified}`} className="inline-flex max-w-full items-center gap-2 rounded-full border border-gray-200 bg-gray-50 px-3 py-1.5 text-sm text-gray-700">
									<span className="truncate">{file.name}</span>
									<button
										type="button"
										className="inline-flex h-7 w-7 items-center justify-center rounded-full text-slate-500 transition hover:bg-slate-200 hover:text-slate-700"
										onClick={(e) => {
											e.stopPropagation()
											removeFile(index)
										}}
										aria-label={`Remove ${file.name}`}
										title="Remove"
									>
										<X size={14} />
									</button>
								</div>
							))}
						</div>
					) : null}

					{uploadErrors.length > 0 ? (
						<div className="mt-4 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3">
							<div className="text-sm font-semibold text-rose-800">Upload errors</div>
							<div className="mt-1 text-xs leading-5 text-rose-700">These files were rejected before evaluation. Review the exact header issue and upload again.</div>
							<div className="mt-3 space-y-2">
								{uploadErrors.map((error, index) => (
									<div key={`${error.fileName}-${index}`} className="rounded-lg border border-rose-100 bg-white px-3 py-2">
										<div className="text-xs font-semibold uppercase tracking-[0.12em] text-rose-700">{error.fileName}</div>
										<div className="mt-1 break-words text-sm leading-5 text-rose-800">{error.message}</div>
									</div>
								))}
							</div>
						</div>
					) : null}

					<button
						onClick={handleUpload}
						disabled={isUploading}
						className="mt-5 inline-flex w-full items-center justify-center gap-2 rounded-lg bg-blue-600 px-4 py-3 text-sm font-semibold text-white transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-60"
					>
						<CheckCircle size={18} />
						{isUploading ? 'Evaluating...' : 'Evaluate Schedule'}
					</button>
				</div>
			</div>

			<div className="card">
				<div className="flex flex-col gap-3 md:flex-row md:items-end md:justify-between">
					<div>
						<span className="text-xl font-semibold text-gray-700 flex items-center gap-2">
							<FileSpreadsheet size={20} className="text-gray-700" aria-hidden="true" />
							<span>Recent uploads</span>
						</span>
						<p className="mt-2 max-w-2xl text-sm leading-6 text-slate-600">The validation report is always available. Violation review unlocks once the upload has no missing file data.</p>
					</div>
					<div className="flex flex-wrap items-center gap-4">
						<label className="inline-flex items-center gap-2 text-sm font-semibold text-slate-700">
							<input
								type="checkbox"
								checked={allRecentSelected}
								onChange={toggleSelectAllRecent}
								className="h-4 w-4 rounded border-slate-300 text-blue-600 focus:ring-blue-500"
								aria-label="Select all recent uploads"
							/>
							<span>{allRecentSelected ? 'Selected all' : 'Select all'}</span>
						</label>
						<button
							type="button"
							onClick={deleteSelectedUploads}
							disabled={!selectedUploadIds.length || isDeletingBatch}
							className="inline-flex items-center gap-2 rounded-md border border-red-300 bg-transparent px-3 py-2 text-sm font-semibold text-red-500 transition hover:border-red-400 hover:text-red-600 disabled:cursor-not-allowed disabled:opacity-50"
						>
							<Trash2 size={16} />
							{isDeletingBatch ? 'Deleting...' : 'Delete all'}
						</button>
					</div>
				</div>

				{recentUploads.length === 0 ? (
					uploadsLoading ? (
						<div className="mt-6 rounded-lg border border-dashed border-slate-300 bg-slate-50 px-6 py-10 text-center text-sm text-slate-500">
							Loading recent uploads...
						</div>
					) : (
					<div className="mt-6 rounded-lg border border-dashed border-slate-300 bg-slate-50 px-6 py-10 text-center text-sm text-slate-500">
						No uploads yet. Upload a file to get started with the manual checker.
					</div>
					)
				) : (
					<div className="mt-6 space-y-3">
						{recentUploads.map((upload) => {
							const complete = isUploadComplete(upload)
							const gapSummary = summarizeUploadGaps(upload)
							const isSelected = selectedUploadIds.includes(upload.upload_id)
							const isDeleting = deletingUploadIds.includes(upload.upload_id)
							return (
								<div key={upload.upload_id} className="rounded-lg border border-slate-200 bg-white p-4 shadow-sm">
									<div className="space-y-3">
											<div className="flex flex-wrap items-center gap-2">
												<input
													type="checkbox"
													checked={isSelected}
													onChange={() => toggleSelectedUpload(upload.upload_id)}
													className="h-4 w-4 rounded border-slate-300 text-blue-600 focus:ring-blue-500"
													aria-label={`Select upload #${upload.upload_id}`}
												/>
												<div className="inline-flex items-center rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-semibold text-slate-600">#{upload.upload_id}</div>
												<div
													className={
														'inline-flex items-center rounded-md border px-2.5 py-1 text-xs font-semibold ' +
														(complete
															? 'border-blue-200 bg-blue-50 text-blue-700'
															: 'border-amber-200 bg-amber-50 text-amber-800')
													}
												>
													{complete ? 'Complete upload' : 'Incomplete upload'}
												</div>
											</div>
											<div>
												<h3 className="truncate text-base font-semibold text-slate-900">{upload.filename}</h3>
												<div className="mt-2 grid gap-2 text-sm text-slate-600 sm:grid-cols-2 xl:grid-cols-5">
													<div>Mode: <span className="font-medium uppercase text-slate-900">{upload.evaluation_mode || 'partial'}</span></div>
													<div>Completeness: <span className="font-medium text-slate-900">{Number(upload.completeness_score ?? 0).toFixed(2)}%</span></div>
													<div>Similarity: <span className="font-medium text-slate-900">{formatPercent(upload.similarity_score)}</span></div>
													<div>Status: <span className="font-medium text-slate-900">{upload.validation_status || '-'}</span></div>
													<div>Uploaded: <span className="font-medium text-slate-900">{upload.upload_timestamp ? formatPhilippineDateTime(upload.upload_timestamp) : '-'}</span></div>
												</div>
											</div>

											<div className={`rounded-lg border px-4 py-3 text-sm ${complete ? 'border-blue-200 bg-blue-50 text-blue-900' : 'border-amber-200 bg-amber-50 text-amber-900'}`}>
												<div className="text-xs font-semibold uppercase tracking-[0.16em]">{complete ? 'Checked result' : 'Validation summary'}</div>
												<div className="mt-1 font-medium">{complete ? (gapSummary.summary !== 'No data gaps recorded in the upload summary.' ? `Constraint checks completed with ${gapSummary.summary}.` : 'All required fields are present. Review violations and open the validation report for data-difference context.') : gapSummary.summary}</div>
												{gapSummary.details.length > 0 ? (
													<div className="mt-2 space-y-1 text-xs leading-5 text-amber-900/80">
														{gapSummary.details.map((detail) => (
															<div key={detail}>{detail}</div>
														))}
													</div>
												) : null}
												<div className="mt-2 text-xs leading-5 text-slate-700">Skipped constraints shown by the manual checker: <span className="font-semibold text-slate-900">{skippedConstraintCodesLabel(upload.skipped_constraints)}</span></div>
											</div>

											{complete ? (
												<div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
													<div className="bg-gray-100 rounded-lg p-4 border border-gray-200">
														<p className="text-gray-600 text-sm font-medium mb-2">Entries</p>
														<p className="text-2xl font-bold text-blue-600">{Number(upload.total_entries ?? 0).toLocaleString()}</p>
													</div>
													<div className="bg-gray-100 rounded-lg p-4 border border-gray-200">
														<p className="text-gray-600 text-sm font-medium mb-2">Rows with Hard Violations</p>
														<p className="text-2xl font-bold text-red-600">{hardAffectedCount(upload).toLocaleString()}</p>
													</div>
													<div className="bg-gray-100 rounded-lg p-4 border border-gray-200">
														<p className="text-gray-600 text-sm font-medium mb-2">Soft Violations</p>
														<p className="text-2xl font-bold text-yellow-600">{Number(upload.soft_violation_count ?? 0).toLocaleString()}</p>
													</div>
													<div className="bg-gray-100 rounded-lg p-4 border border-gray-200">
														<p className="text-gray-600 text-sm font-medium mb-2">Penalty Points</p>
														<p className="text-2xl font-bold text-amber-600">{Number(upload.total_penalty_points ?? 0).toLocaleString()}</p>
													</div>
												</div>
											) : null}

										<div className="flex flex-wrap items-center justify-end gap-2 border-t border-slate-200 pt-3">
											<button type="button" onClick={() => void openCompleteness(upload.upload_id)} className="btn btn-sm btn-warning flex items-center gap-2 disabled:cursor-not-allowed disabled:opacity-50">
												<AlertTriangle size={16} />
												View validation report
											</button>
											{complete ? (
												<>
													<button type="button" onClick={() => void openViolations(upload.upload_id)} className="btn btn-sm btn-apply-to-all flex items-center gap-2 disabled:cursor-not-allowed disabled:opacity-50">
														<Eye size={16} />
														View violations
													</button>
												</>
											) : null}
											<button
												type="button"
												onClick={() => void deleteOneUpload(upload)}
												disabled={isDeleting || isDeletingBatch}
												className="inline-flex h-9 w-9 items-center justify-center rounded-md border border-transparent text-red-500 transition hover:border-red-200 hover:bg-red-50 hover:text-red-600 disabled:cursor-not-allowed disabled:opacity-50"
												aria-label={`Delete upload #${upload.upload_id}`}
												title={isDeleting ? 'Deleting...' : 'Delete'}
											>
												<Trash2 size={18} />
											</button>
										</div>
									</div>
								</div>
							)
						})}
					</div>
				)}
			</div>
		</div>

			{showCompletenessModal && (
				<div className="fixed inset-0 z-50 flex">
					{sidebarOpen ? <div className="w-72 shrink-0" /> : null}
					<div className="flex-1 bg-black/45 backdrop-blur-[2px] overflow-y-auto">
						<div className="min-h-full flex items-center justify-center px-4 py-8">
							<div className="flex max-h-[85vh] w-full max-w-7xl flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl">
							<div className="flex items-center justify-between border-b border-slate-200 px-5 py-4">
							<div>
									<h3 className="text-lg font-semibold text-slate-900">Validation Report for Upload #{completenessData?.upload_id ?? activeCompletenessUploadId ?? '-'}</h3>
								<p className="mt-1 text-sm text-slate-500">{completenessData?.filename}</p>
							</div>
						</div>

						<div className="border-b border-slate-200 bg-slate-50 p-4">
							<div className="grid gap-3 text-sm md:grid-cols-6">
								<div className="bg-gray-100 rounded-lg p-4 border border-gray-200"><p className="text-gray-600 text-sm font-medium mb-2">Mode</p><p className="text-xl font-bold text-blue-600 uppercase">{completenessData?.evaluation_mode || 'partial'}</p></div>
								<div className="bg-gray-100 rounded-lg p-4 border border-gray-200"><p className="text-gray-600 text-sm font-medium mb-2">Processable Rows</p><p className="text-xl font-bold text-amber-600">{completenessStats.processableRows} / {completenessStats.totalRows}</p></div>
								<div className="bg-gray-100 rounded-lg p-4 border border-gray-200"><p className="text-gray-600 text-sm font-medium mb-2">Missing Data Rows</p><p className="text-xl font-bold text-red-600">{completenessStats.missingDataRows}</p></div>
								<div className="bg-gray-100 rounded-lg p-4 border border-gray-200"><p className="text-gray-600 text-sm font-medium mb-2">Data Difference Rows</p><p className="text-xl font-bold text-orange-600">{completenessStats.dataDifferenceRows}</p></div>
								<div className="bg-gray-100 rounded-lg p-4 border border-gray-200"><p className="text-gray-600 text-sm font-medium mb-2">Manual Interval Rows</p><p className="text-xl font-bold text-yellow-600">{completenessStats.manualIntervalRows}</p></div>
								<div className="bg-gray-100 rounded-lg p-4 border border-gray-200"><p className="text-gray-600 text-sm font-medium mb-2">Completeness</p><p className="text-xl font-bold text-green-600">{Number(completenessData?.completeness_score ?? 0).toFixed(2)}%</p></div>
								<div className="bg-gray-100 rounded-lg p-4 border border-gray-200"><p className="text-gray-600 text-sm font-medium mb-2">Similarity</p><p className="text-xl font-bold text-cyan-700">{formatPercent(completenessData?.similarity_score)}</p></div>
							</div>
						</div>

						<div className="flex-1 overflow-y-auto p-5">
							{completenessLoading ? (
								<div className="py-8 text-center text-gray-500">Loading report...</div>
							) : completenessError ? (
								<div className="mx-auto max-w-3xl rounded-xl border border-red-200 bg-red-50 px-4 py-5 text-center text-sm text-red-700">
									<div className="font-semibold text-red-800">Validation report could not be loaded.</div>
									<div className="mt-2">{completenessError}</div>
								</div>
							) : !(completenessData?.raw_rows || []).length ? (
								<div className="space-y-3 py-8 text-center">
									<div className="text-gray-500">No row-level validation records were found for this upload.</div>
									{completenessGapSummary ? (
										<div className="mx-auto max-w-3xl rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-left text-sm text-amber-900">
											<div className="font-medium">{completenessGapSummary.summary}</div>
											{completenessGapSummary.details.length > 0 ? (
												<div className="mt-2 space-y-1 text-xs text-amber-900/80">
													{completenessGapSummary.details.map((detail) => (
														<div key={detail}>{detail}</div>
													))}
												</div>
											) : null}
										</div>
									) : null}
								</div>
							) : (
								<div className="space-y-4">
									{renderSkippedConstraints(completenessData?.skipped_constraints)}
									<div className="overflow-x-auto rounded-lg border border-slate-200">
									<table className="w-full text-sm">
										<thead className="bg-gray-100">
											<tr>
												<th className="px-3 py-2 text-left">Row</th>
												<th className="px-3 py-2 text-left">Course</th>
												<th className="px-3 py-2 text-left">Section</th>
												<th className="px-3 py-2 text-left">Day</th>
												<th className="px-3 py-2 text-left">From</th>
												<th className="px-3 py-2 text-left">To</th>
												<th className="px-3 py-2 text-left">Room</th>
												<th className="px-3 py-2 text-left">Teacher</th>
												<th className="px-3 py-2 text-left">Status</th>
											</tr>
										</thead>
										<tbody>
											{(completenessData?.raw_rows || []).map((row) => (
												<tr key={row.raw_row_id} className={`border-t ${row.validation_status === 'not_checkable' ? 'bg-red-50' : row.validation_status === 'reconstructed' ? 'bg-amber-50' : row.is_valid ? 'bg-white' : 'bg-red-50'}`}>
													<td className="px-3 py-2">{row.row_index}</td>
													<td className="px-3 py-2">{row.subject_code || '-'}</td>
													<td className="px-3 py-2">{row.section || '-'}</td>
													<td className="px-3 py-2">{row.day || '-'}</td>
													<td className="px-3 py-2">{row.time_from || '-'}</td>
													<td className="px-3 py-2">{row.time_to || '-'}</td>
													<td className="px-3 py-2">{row.room || '-'}</td>
													<td className="px-3 py-2">{row.teacher || '-'}</td>
													<td className="px-3 py-2">
														<div className="font-medium text-slate-900">{row.validation_status || '-'}</div>
														<div className="max-w-xs text-xs text-slate-500">{row.status_message || '-'}</div>
													</td>
												</tr>
											))}
										</tbody>
									</table>
								</div>
								</div>
							)}
						</div>

						<div className="flex justify-end border-t border-slate-200 p-4">
							<button
								onClick={closeCompletenessModal}
								className="px-5 py-2.5 text-sm font-medium text-gray-600 hover:text-gray-800 hover:bg-gray-200 rounded-lg transition-colors"
							>
								Close
							</button>
						</div>
							</div>
						</div>
					</div>
				</div>
			)}

			{showViolationsModal && (
				<div className="fixed inset-0 z-50 flex">
					{sidebarOpen ? <div className="w-72 shrink-0" /> : null}
					<div className="flex-1 bg-black/45 backdrop-blur-[2px] overflow-y-auto">
						<div className="min-h-full flex items-center justify-center px-4 py-8">
							<div className="flex max-h-[85vh] w-full max-w-6xl flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl">
						<div className="flex items-center justify-between border-b border-slate-200 px-5 py-4">
							<div>
								<h3 className="text-lg font-semibold text-slate-900">Violations for Upload #{violationsData?.upload_id ?? activeViolationsUploadId ?? '-'}</h3>
								<p className="mt-1 text-sm text-slate-500">Complete uploads expose hard and soft constraints together with their scoring metrics.</p>
							</div>
						</div>

						<div className="flex-1 overflow-y-auto p-5">
							{violationsLoading ? (
								<div className="py-8 text-center text-gray-500">Loading details...</div>
							) : violationsError ? (
								<div className="mx-auto max-w-3xl rounded-xl border border-red-200 bg-red-50 px-4 py-5 text-center text-sm text-red-700">
									<div className="font-semibold text-red-800">Violation details could not be loaded.</div>
									<div className="mt-2">{violationsError}</div>
								</div>
							) : (
								<>
									{violationsData?.metrics ? (
										<div className="mb-6 grid gap-3 text-sm md:grid-cols-2 xl:grid-cols-4">
											<div className="rounded-lg p-4 border bg-gray-100 border-gray-200">
												<p className="text-gray-600 text-sm font-medium mb-2">Penalty Points</p>
												<p className="text-2xl font-bold text-amber-600">{Number(violationsData.metrics.total_penalty_points ?? 0).toLocaleString()}</p>
												<p className="text-gray-600 text-sm mt-1">of {Number(violationsData.metrics.max_penalty_points ?? 0).toLocaleString()} max points</p>
											</div>
											<div className="rounded-lg p-4 border bg-gray-100 border-gray-200">
												<p className="text-gray-600 text-sm font-medium mb-2">Total Violations</p>
												<p
													className={
														`text-2xl font-bold ` +
														(totalViolationCount(violationsData) === 0
															? 'text-green-600'
															: 'text-yellow-600')
													}
												>
													{totalViolationCount(violationsData).toLocaleString()}
												</p>
												<p className="text-red-600 text-sm mt-1">Hard-affected rows: {hardAffectedCount(violationsData.metrics).toLocaleString()}</p>
												<p className="text-slate-600 text-sm">Raw hard violations: {Number(violationsData.metrics.hard_violation_count ?? 0).toLocaleString()}</p>
												<p className="text-yellow-700 text-sm">Soft: {Number(violationsData.metrics.soft_violation_count ?? 0).toLocaleString()}</p>
											</div>
											<div className="rounded-lg p-4 border bg-gray-100 border-gray-200">
												<p className="text-gray-600 text-sm font-medium mb-2">Remaining Points</p>
												<p className="text-2xl font-bold text-gray-800">{Number(violationsData.metrics.points ?? 0).toLocaleString()}</p>
												<p className="text-gray-600 text-sm mt-1">Completeness: {Number(violationsData.metrics.completeness_score ?? 0).toFixed(2)}%</p>
												<p className="text-gray-600 text-sm">Similarity: {formatPercent(violationsData.metrics.similarity_score)}</p>
											</div>
											<div className="rounded-lg p-4 border bg-gray-100 border-gray-200">
												<p className="text-gray-600 text-sm font-medium mb-2">Constraint Satisfaction Rate</p>
												<p
													className={
														`text-2xl font-bold ` +
														(hardAffectedCount(violationsData.metrics) > 0
															? 'text-red-600'
															: Number(violationsData.metrics.csr ?? 0) >= 95
																? 'text-green-600'
																: Number(violationsData.metrics.csr ?? 0) >= 80
																	? 'text-yellow-600'
																	: 'text-red-600')
													}
												>
													{Number(violationsData.metrics.csr ?? 0).toFixed(2)}%
												</p>
											</div>
										</div>
									) : null}

									{Array.isArray(violationsData?.violations) && violationsData.violations.length > 0 ? (
										<div className="rounded-xl border border-slate-200 bg-white p-4">
											<div className="grid gap-3 md:grid-cols-2 xl:grid-cols-[minmax(0,1.4fr)_12rem_14rem_14rem_auto]">
												<label className="block">
													<span className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">Search</span>
													<input
														type="text"
														value={violationSearchQuery}
														onChange={(event) => setViolationSearchQuery(event.target.value)}
														placeholder="Search rule, course, room, day, or details"
														className="mt-2 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 outline-none transition focus:border-blue-500 focus:ring-2 focus:ring-blue-100"
													/>
												</label>
												<label className="block">
													<span className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">Severity</span>
													<select
														value={violationSeverityFilter}
														onChange={(event) => setViolationSeverityFilter(event.target.value as ViolationSeverityFilter)}
														className="mt-2 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 outline-none transition focus:border-blue-500 focus:ring-2 focus:ring-blue-100"
													>
														<option value="all">All</option>
														<option value="hard">Hard only</option>
														<option value="soft">Soft only</option>
													</select>
												</label>
												<label className="block">
													<span className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">Rule</span>
													<select
														value={violationRuleFilter}
														onChange={(event) => setViolationRuleFilter(event.target.value)}
														className="mt-2 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 outline-none transition focus:border-blue-500 focus:ring-2 focus:ring-blue-100"
													>
														<option value="all">All rules</option>
														{violationRuleOptions.map((option) => (
															<option key={option.code} value={option.code}>
																{option.code} - {option.label}
															</option>
														))}
													</select>
												</label>
												<label className="block">
													<span className="text-xs font-semibold uppercase tracking-[0.14em] text-slate-500">Sort</span>
													<select
														value={violationSort}
														onChange={(event) => setViolationSort(event.target.value as ViolationSortOption)}
														className="mt-2 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 outline-none transition focus:border-blue-500 focus:ring-2 focus:ring-blue-100"
													>
														<option value="penalty-desc">Penalty high to low</option>
														<option value="rule-asc">Rule code A-Z</option>
														<option value="course-asc">Course offering A-Z</option>
														<option value="day-time-asc">Day and time</option>
													</select>
												</label>
												<div className="flex items-end">
													<button
														type="button"
														onClick={() => {
															setViolationSearchQuery('')
															setViolationSeverityFilter('all')
															setViolationRuleFilter('all')
															setViolationSort('penalty-desc')
														}}
														className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold text-slate-600 transition hover:bg-slate-100 hover:text-slate-800"
													>
														Reset
													</button>
												</div>
											</div>
											<p className="mt-3 text-sm text-slate-500">
												Showing {violationView.filteredCount.toLocaleString()} of {violationView.totalCount.toLocaleString()} violation(s).
											</p>
										</div>
									) : null}

									{renderSkippedConstraints(violationsData?.skipped_constraints)}

									{(() => {
										if (!violationView.totalCount) {
											return <div className="rounded-xl border border-dashed border-slate-300 bg-slate-50 px-4 py-8 text-center text-sm text-slate-500">No violations found for this upload.</div>
										}

										if (!violationView.filteredCount) {
											return <div className="rounded-xl border border-dashed border-slate-300 bg-slate-50 px-4 py-8 text-center text-sm text-slate-500">No violations match the current filters.</div>
										}

										return (
											<div className="space-y-5">
												{violationSeverityFilter !== 'soft' && violationView.hardViolations.length > 0 ? renderViolationSection(
													'Hard Constraints',
													'Blocking conflicts that directly violate hard scheduling rules.',
													violationView.hardSummary,
													violationView.hardViolations,
													{
														container: 'border-red-200 bg-red-50/60',
														badge: 'bg-red-100 text-red-700',
														summaryCard: 'border-red-200 bg-white',
														title: 'text-red-700',
													}
												) : null}
												{violationSeverityFilter !== 'hard' && violationView.softViolations.length > 0 ? renderViolationSection(
													'Soft Constraints',
													'Preference-level issues that reduce the overall schedule score.',
													violationView.softSummary,
													violationView.softViolations,
													{
														container: 'border-amber-200 bg-amber-50/60',
														badge: 'bg-amber-100 text-amber-800',
														summaryCard: 'border-amber-200 bg-white',
														title: 'text-amber-800',
													}
												) : null}
											</div>
										)
									})()}
								</>
							)}
						</div>

						<div className="flex justify-end border-t border-slate-200 p-4">
							<button
								onClick={closeViolationsModal}
								className="px-5 py-2.5 text-sm font-medium text-gray-600 hover:text-gray-800 hover:bg-gray-200 rounded-lg transition-colors"
							>
								Close
							</button>
						</div>
							</div>
						</div>
					</div>
				</div>
			)}
		</>
	)
}
