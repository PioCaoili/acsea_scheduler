import { useEffect, useRef, useState } from 'react'
import { BrowserRouter as Router, Routes, Route, Navigate } from 'react-router-dom'
import { authAPI } from './api/endpoints'
import Layout from './components/Layout'
import Toast from './components/Toast'
import Dashboard from './pages/Dashboard'
import DepartmentGroups from './pages/DepartmentGroups'
import Departments from './pages/Departments'
import Professors from './pages/Professors'
import Rooms from './pages/Rooms'
import Courses from './pages/Courses'
import CourseOfferings from './pages/CourseOfferings'
import Timeslots from './pages/Timeslots'
import Scheduler from './pages/Scheduler'
import Schedules from './pages/Schedules'
import ManualUpload from './pages/ManualUpload'
import Custodians from './pages/Custodians'
import ViolationRules from './pages/ViolationRules'
import ProfessorTimeslots from './pages/ProfessorTimeslots'
import CourseTimeslots from './pages/CourseTimeslots'
import CourseRooms from './pages/CourseRooms'
import Login from './pages/Login'
import UserAccounts from './pages/UserAccounts'
import { resetAppSession, useUIStore } from './store'

function App() {
  const chairMode = useUIStore((s) => s.chairMode)
  const authUser = useUIStore((s) => s.authUser)
  const authToken = useUIStore((s) => s.authToken)
  const setAuth = useUIStore((s) => s.setAuth)
  const [isAuthChecking, setIsAuthChecking] = useState(() => Boolean(useUIStore.getState().authUser || useUIStore.getState().authToken))
  const validatedTokenRef = useRef<string | null>(null)

  useEffect(() => {
    if (!authUser && !authToken) {
      validatedTokenRef.current = null
      setIsAuthChecking(false)
      return
    }

    if (!authUser || !authToken) {
      resetAppSession()
      validatedTokenRef.current = null
      setIsAuthChecking(false)
      return
    }

    if (validatedTokenRef.current === authToken) {
      setIsAuthChecking(false)
      return
    }

    let isActive = true
    setIsAuthChecking(true)
    authAPI.me()
      .then((user) => {
        if (!isActive) return
        validatedTokenRef.current = authToken
        setAuth({ user, token: authToken })
      })
      .catch(() => {
        if (!isActive) return
        validatedTokenRef.current = null
        resetAppSession()
      })
      .finally(() => {
        if (isActive) setIsAuthChecking(false)
      })

    return () => {
      isActive = false
    }
  }, [authToken, authUser, setAuth])

  if (isAuthChecking) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-gray-50 text-sm font-medium text-gray-600">
        Loading session...
      </div>
    )
  }

  return (
    <Router>
      <Toast />
      <Routes>
        <Route path="/" element={authUser ? <Navigate to="/dashboard" replace /> : <Login />} />

        <Route path="/dashboard" element={authUser ? <Layout /> : <Navigate to="/" replace />}>
          <Route index element={<Dashboard />} />
          
          {/* Master Data Routes */}
          <Route path="department-groups" element={chairMode === 'all' ? <DepartmentGroups /> : <Navigate to="/dashboard" replace />} />
          <Route path="users" element={chairMode === 'all' ? <UserAccounts /> : <Navigate to="/dashboard" replace />} />
          <Route path="departments" element={<Departments />} />
          <Route path="professors" element={<Professors />} />
          <Route path="rooms" element={<Rooms />} />
          <Route path="courses" element={<Courses />} />
          <Route path="offerings" element={<CourseOfferings />} />
          <Route path="timeslots" element={<Timeslots />} />
          
          {/* Scheduling Routes */}
          <Route path="scheduler" element={<Scheduler />} />
          <Route path="schedules" element={<Schedules />} />
          <Route path="manual-checker" element={chairMode === 'all' ? <ManualUpload /> : <Navigate to="/dashboard" replace />} />
          <Route path="manual-reconstruct" element={<Navigate to={chairMode === 'all' ? "/dashboard/manual-checker" : "/dashboard"} replace />} />
          <Route path="manual-upload" element={<Navigate to={chairMode === 'all' ? "/dashboard/manual-checker" : "/dashboard"} replace />} />

          {/* Constraints & Scoring */}
          <Route path="custodians" element={<Custodians />} />
          <Route path="violation-rules" element={<ViolationRules />} />
          <Route path="professor-timeslots" element={<ProfessorTimeslots />} />
          <Route path="course-timeslots" element={<CourseTimeslots />} />
          <Route path="course-rooms" element={<CourseRooms />} />
          
          {/* Fallback – stay in app */}
          <Route path="*" element={<Navigate to="/dashboard" replace />} />
        </Route>

        <Route path="*" element={<Navigate to={authUser ? '/dashboard' : '/'} replace />} />
      </Routes>
    </Router>
  )
}

export default App
