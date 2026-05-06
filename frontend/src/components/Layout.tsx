import { useCallback, useEffect, useLayoutEffect, useRef, type UIEventHandler } from 'react'
import { Outlet, Link, useLocation } from 'react-router-dom'
import { resetAppSession, useUIStore } from '../store'
import { Menu, X, LayoutDashboard, Landmark, BookCheck, Eye, Building2, Users, BookOpen, Calendar, Clock, FileText, Shield, AlertTriangle } from 'lucide-react'
import { CHAIR_MODE_LABELS } from '../utils/chairMode'

export default function Layout() {
  const location = useLocation()
  const { sidebarOpen, chairMode, toggleSidebar, authUser } = useUIStore()

  const sidebarScrollStorageKey = 'ui.sidebarNav.scrollTop'
  const navRef = useRef<HTMLElement | null>(null)
  const pendingSaveRafId = useRef<number | null>(null)
  const lastSavedScrollTop = useRef<number | null>(null)
  const didInitMobileSidebar = useRef(false)

  useEffect(() => {
    if (didInitMobileSidebar.current) return
    didInitMobileSidebar.current = true
    if (typeof window !== 'undefined' && window.innerWidth < 768 && sidebarOpen) {
      toggleSidebar()
    }
  }, [sidebarOpen, toggleSidebar])

  const restoreNavScrollTop = useCallback(() => {
    const nav = navRef.current
    if (!nav) return

    const raw = sessionStorage.getItem(sidebarScrollStorageKey)
    if (!raw) return
    const parsed = Number.parseInt(raw, 10)
    if (!Number.isFinite(parsed) || parsed < 0) return

    nav.scrollTop = parsed
  }, [sidebarScrollStorageKey])

  useLayoutEffect(() => {
    restoreNavScrollTop()
  }, [restoreNavScrollTop])

  useEffect(() => {
    restoreNavScrollTop()
  }, [location.pathname, restoreNavScrollTop])

  useEffect(() => {
    return () => {
      if (pendingSaveRafId.current != null) {
        cancelAnimationFrame(pendingSaveRafId.current)
        pendingSaveRafId.current = null
      }
    }
  }, [])

  const handleNavScroll: UIEventHandler<HTMLElement> = (e) => {
    const nextScrollTop = e.currentTarget.scrollTop
    if (lastSavedScrollTop.current === nextScrollTop) return
    lastSavedScrollTop.current = nextScrollTop

    if (pendingSaveRafId.current != null) return
    pendingSaveRafId.current = requestAnimationFrame(() => {
      pendingSaveRafId.current = null
      try {
        sessionStorage.setItem(sidebarScrollStorageKey, String(lastSavedScrollTop.current ?? 0))
      } catch {
      }
    })
  }

  const NavItem = ({ to, icon: Icon, label }: { to: string; icon: any; label: string }) => {
    const isActive = location.pathname === to
    return (
      <li>
        <Link
          to={to}
          onClick={() => {
            if (typeof window !== 'undefined' && window.innerWidth < 768 && sidebarOpen) {
              toggleSidebar()
            }
          }}
          className={`flex items-center gap-3 px-4 py-2.5 rounded-lg transition-all duration-200 ${
            isActive
              ? 'bg-blue-600 text-white shadow-md shadow-blue-900/20'
              : 'text-gray-300 hover:bg-gray-800 hover:text-white'
          }`}
        >
          <Icon size={18} />
          <span className="font-medium">{label}</span>
        </Link>
      </li>
    )
  }

  const NavHeader = ({ label }: { label: string }) => (
    <li className="px-4 mt-6 mb-2">
      <span className="text-xs font-bold text-gray-500 uppercase tracking-wider">
        {label}
      </span>
    </li>
  )

  return (
    <div className="flex h-screen bg-gray-50">
      {sidebarOpen && (
        <button
          type="button"
          aria-label="Close navigation"
          onClick={toggleSidebar}
          className="fixed inset-0 z-10 bg-black/40 md:hidden"
        />
      )}

      {/* Sidebar */}
      <aside
        className={`${
          sidebarOpen ? 'translate-x-0 md:w-72' : '-translate-x-full md:w-0'
        } fixed inset-y-0 left-0 z-20 w-72 bg-gray-900 text-white transition-all duration-300 overflow-hidden flex flex-col shadow-xl md:relative md:translate-x-0`}
      >
        <div className="p-6 border-b border-gray-800 flex items-center gap-3">
          <div className="w-10 h-10 flex items-center justify-center">
            <img src="/adnu-logo.svg" alt="ADNU logo" className="w-full h-full object-contain drop-shadow-[0_0_6px_rgba(59,130,246,0.4)]" />
          </div>
          <div>
            <h1 className="text-lg font-bold leading-none">ADNU Scheduler</h1>
            <p className="text-xs text-gray-500 mt-1">
              {chairMode === 'all' ? 'Admin' : 'Department Chairperson'}
            </p>
          </div>
        </div>

        <div className="px-4 py-4 border-b border-gray-800 flex items-center justify-between">
          <div>
            <p className="text-xs font-bold text-gray-500 uppercase tracking-wider">View</p>
            <p className="text-sm text-white font-medium mt-1">{CHAIR_MODE_LABELS[chairMode]}</p>
            <p className="text-xs text-gray-400 mt-1">{authUser?.display_name || 'Unknown user'}</p>
          </div>
          <button
            type="button"
            onClick={resetAppSession}
            className="text-xs text-blue-400 hover:text-blue-300 transition-colors"
          >
            Logout
          </button>
        </div>

        <nav ref={navRef} onScroll={handleNavScroll} className="flex-1 overflow-y-auto py-4 px-3 custom-scrollbar-dark">
          <ul className="space-y-1">
            <NavItem to="/dashboard" icon={LayoutDashboard} label="Dashboard" />

            <NavHeader label="Master Data" />
            {chairMode === 'all' && <NavItem to="/dashboard/department-groups" icon={Building2} label="Departments" />}
            {chairMode === 'all' && <NavItem to="/dashboard/users" icon={Shield} label="User Accounts" />}
            <NavItem to="/dashboard/departments" icon={Landmark} label="Programs" />
            <NavItem to="/dashboard/professors" icon={Users} label="Professors" />
            <NavItem to="/dashboard/rooms" icon={Building2} label="Rooms" />
            <NavItem to="/dashboard/courses" icon={BookOpen} label="Courses" />
            <NavItem to="/dashboard/offerings" icon={FileText} label="Course Offerings" />
            <NavItem to="/dashboard/timeslots" icon={Clock} label="Timeslots" />

            <NavHeader label="Preferences" />
            <NavItem to="/dashboard/custodians" icon={Shield} label="Custodian Timeslots" />
            <NavItem to="/dashboard/professor-timeslots" icon={Users} label="Professor Timeslots" />
            <NavItem to="/dashboard/course-timeslots" icon={BookOpen} label="Course Timeslots" />
            <NavItem to="/dashboard/course-rooms" icon={Building2} label="Course Rooms" />
            <NavItem to="/dashboard/violation-rules" icon={AlertTriangle} label="Violation Rules" />

            <NavHeader label="Scheduling Tools" />
            <NavItem to="/dashboard/scheduler" icon={Calendar} label="Scheduler" />
            <NavItem to="/dashboard/schedules" icon={Eye} label="View Schedules" />
            {chairMode === 'all' && <NavItem to="/dashboard/manual-checker" icon={BookCheck} label="Manual Checker" />}
          </ul>
        </nav>
      </aside>

      {/* Main Content */}
      <div className="flex-1 flex flex-col min-w-0 overflow-hidden">
        {/* Header */}
        <header className="bg-white border-b border-gray-200 shadow-sm z-10">
          <div className="px-3 sm:px-6 py-3 flex items-center justify-between h-16">
            <div className="flex items-center gap-2 sm:gap-4 min-w-0">
              <button
                onClick={toggleSidebar}
                className="p-2 hover:bg-gray-100 rounded-lg transition-colors text-gray-600"
              >
                {sidebarOpen ? <X size={20} /> : <Menu size={20} />}
              </button>
              <h2 className="text-sm sm:text-xl font-semibold text-gray-800 truncate">
                College of Science, Engineering, and Architecture
              </h2>
            </div>

            <div className="flex items-center gap-2 sm:gap-4">
              <div className="hidden sm:flex w-auto h-8 rounded-full bg-gray-200 items-center justify-center text-gray-600 text-xs font-medium border border-gray-300 px-3">
                Chairperson View: {CHAIR_MODE_LABELS[chairMode]}
              </div>
            </div>
            </div>
            </header>

        {/* Page Content */}
        <main className="flex-1 overflow-auto bg-gray-50 p-3 sm:p-4 md:p-8">
          <div className="max-w-7xl mx-auto">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  )
}
