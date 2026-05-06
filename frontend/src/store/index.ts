import { create } from 'zustand'
import { SolverRun, GeneratedSchedule, ScheduleViolation, Department, Professor, Room, Course, Timeslot, CourseOffering, AuthUser } from '../api/types'
import { ChairMode, getStoredChairMode, persistChairMode } from '../utils/chairMode'

const AUTH_TOKEN_KEY = 'auth_token'
const AUTH_USER_KEY = 'auth_user'

export const clearStoredAuth = () => {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.removeItem(AUTH_TOKEN_KEY)
    window.localStorage.removeItem(AUTH_USER_KEY)
  } catch {
  }
}

const readStoredUser = (): AuthUser | null => {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.localStorage.getItem(AUTH_USER_KEY)
    if (!raw) return null
    return JSON.parse(raw) as AuthUser
  } catch {
    return null
  }
}

const mapChairModeFromUser = (user: AuthUser | null): ChairMode => {
  if (!user) return getStoredChairMode()
  if (user.role === 'admin') return 'all'
  const group = String(user.department_group || '').trim().toLowerCase()
  if (group === 'ece-cpe' || group === 'ce-arch' || group === 'bio' || group === 'math') {
    return group
  }
  return 'all'
}

export interface SchedulerStore {
  // State
  runs: SolverRun[]
  currentRun: SolverRun | null
  isLoading: boolean
  error: string | null
  selectedRunId: number | null

  // Schedule data
  schedules: GeneratedSchedule[]
  violations: ScheduleViolation[]

  // Actions
  setRuns: (runs: SolverRun[]) => void
  setCurrentRun: (run: SolverRun | null) => void
  setIsLoading: (loading: boolean) => void
  setError: (error: string | null) => void
  setSelectedRunId: (id: number | null) => void
  setSchedules: (schedules: GeneratedSchedule[]) => void
  setViolations: (violations: ScheduleViolation[]) => void

  // Helpers
  addRun: (run: SolverRun) => void
  updateRun: (run: SolverRun) => void
  removeRun: (id: number) => void
  clearAll: () => void
}

export const useSchedulerStore = create<SchedulerStore>((set: any) => ({
  // Initial state
  runs: [],
  currentRun: null,
  isLoading: false,
  error: null,
  selectedRunId: null,
  schedules: [],
  violations: [],

  // Setters
  setRuns: (runs: SolverRun[]) => set({ runs }),
  setCurrentRun: (run: SolverRun | null) => set({ currentRun: run }),
  setIsLoading: (loading: boolean) => set({ isLoading: loading }),
  setError: (error: string | null) => set({ error }),
  setSelectedRunId: (id: number | null) => set({ selectedRunId: id }),
  setSchedules: (schedules: GeneratedSchedule[]) => set({ schedules }),
  setViolations: (violations: ScheduleViolation[]) => set({ violations }),

  // Helpers
  addRun: (run: SolverRun) => set((state: SchedulerStore) => ({
    runs: [run, ...state.runs],
  })),
  updateRun: (run: SolverRun) => set((state: SchedulerStore) => ({
    runs: state.runs.map((r: SolverRun) => r.id === run.id ? run : r),
  })),
  removeRun: (id: number) => set((state: SchedulerStore) => ({
    runs: state.runs.filter((r: SolverRun) => r.id !== id),
  })),
  clearAll: () => set({
    runs: [],
    currentRun: null,
    isLoading: false,
    error: null,
    selectedRunId: null,
    schedules: [],
    violations: [],
  }),
}))

// ============================================================================
// Master Data Store
// ============================================================================

export interface MasterDataStore {
  // State
  departments: any[]
  professors: any[]
  rooms: any[]
  courses: any[]
  timeslots: any[]
  offerings: any[]
  isLoading: boolean
  error: string | null

  // Actions
  setDepartments: (data: any[]) => void
  setProfessors: (data: any[]) => void
  setRooms: (data: any[]) => void
  setCourses: (data: any[]) => void
  setTimeslots: (data: any[]) => void
  setOfferings: (data: any[]) => void
  setIsLoading: (loading: boolean) => void
  setError: (error: string | null) => void
  clearAll: () => void
}

export const useMasterDataStore = create<MasterDataStore>((set: any) => ({
  departments: [],
  professors: [],
  rooms: [],
  courses: [],
  timeslots: [],
  offerings: [],
  isLoading: false,
  error: null,

  setDepartments: (data: Department[]) => set({ departments: data }),
  setProfessors: (data: Professor[]) => set({ professors: data }),
  setRooms: (data: Room[]) => set({ rooms: data }),
  setCourses: (data: Course[]) => set({ courses: data }),
  setTimeslots: (data: Timeslot[]) => set({ timeslots: data }),
  setOfferings: (data: CourseOffering[]) => set({ offerings: data }),
  setIsLoading: (loading: boolean) => set({ isLoading: loading }),
  setError: (error: string | null) => set({ error }),
  clearAll: () => set({
    departments: [],
    professors: [],
    rooms: [],
    courses: [],
    timeslots: [],
    offerings: [],
    isLoading: false,
    error: null,
  }),
}))

// ============================================================================
// UI Store
// ============================================================================

export interface UIStore {
  sidebarOpen: boolean
  chairMode: ChairMode
  authUser: AuthUser | null
  authToken: string | null
  notifications: Array<{
    id: string
    type: 'success' | 'error' | 'warning' | 'info'
    message: string
  }>

  // Actions
  toggleSidebar: () => void
  setChairMode: (mode: ChairMode) => void
  setAuth: (payload: { user: AuthUser; token: string }) => void
  clearAuth: () => void
  addNotification: (type: string, message: string) => void
  removeNotification: (id: string) => void
}

const initialAuthUser = readStoredUser()
const initialAuthToken = (typeof window !== 'undefined') ? window.localStorage.getItem(AUTH_TOKEN_KEY) : null

export const useUIStore = create<UIStore>((set: any) => ({
  sidebarOpen: true,
  chairMode: mapChairModeFromUser(initialAuthUser),
  authUser: initialAuthUser,
  authToken: initialAuthToken,
  notifications: [],

  toggleSidebar: () => set((state: UIStore) => ({ sidebarOpen: !state.sidebarOpen })),
  setChairMode: (mode: ChairMode) => {
    persistChairMode(mode)
    set({ chairMode: mode })
  },
  setAuth: ({ user, token }: { user: AuthUser; token: string }) => {
    try {
      localStorage.setItem(AUTH_TOKEN_KEY, token)
      localStorage.setItem(AUTH_USER_KEY, JSON.stringify(user))
    } catch {
    }
    const nextMode = mapChairModeFromUser(user)
    persistChairMode(nextMode)
    set({ authUser: user, authToken: token, chairMode: nextMode })
  },
  clearAuth: () => {
    clearStoredAuth()
    set({ authUser: null, authToken: null, chairMode: 'all' })
  },
  addNotification: (type: string, message: string) => set((state: UIStore) => ({
    notifications: [
      ...state.notifications,
      {
        id: Date.now().toString(),
        type: type as 'success' | 'error' | 'warning' | 'info',
        message,
      },
    ],
  })),
  removeNotification: (id: string) => set((state: UIStore) => ({
    notifications: state.notifications.filter((n: any) => n.id !== id),
  })),
}))

export const resetAppSession = () => {
  useSchedulerStore.getState().clearAll()
  useMasterDataStore.getState().clearAll()
  useUIStore.getState().clearAuth()
}
