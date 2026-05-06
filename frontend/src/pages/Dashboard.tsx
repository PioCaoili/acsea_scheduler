import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  departmentAPI,
  professorAPI,
  roomAPI,
  courseAPI,
  offeringAPI,
  schedulerAPI,
} from '../api/endpoints'
import { Department, Professor } from '../api/types'
import { useUIStore } from '../store'
import { CHAIR_MODE_LABELS, getChairModeDepartmentIdsFromDepartments } from '../utils/chairMode'
import {
  LayoutDashboard,
  Landmark,
  Users,
  Building2,
  BookOpen,
  Calendar,
  Play,
  ArrowRight,
  History
} from 'lucide-react'

type DashboardStats = {
  departments: number
  professors: number
  rooms: number
  courses: number
  runs: number
}

const EMPTY_STATS: DashboardStats = {
  departments: 0,
  professors: 0,
  rooms: 0,
  courses: 0,
  runs: 0,
}

function normalizeList<T>(res: T[] | { items?: T[]; total?: number } | null | undefined): T[] {
  if (Array.isArray(res)) return res
  if (Array.isArray(res?.items)) return res.items
  return []
}

function normalizeDepartmentId(value: unknown): string {
  return String(value ?? '').trim().toUpperCase()
}

export default function Dashboard() {
  const chairMode = useUIStore((state) => state.chairMode)
  const authUser = useUIStore((state) => state.authUser)
  const [stats, setStats] = useState<DashboardStats>(EMPTY_STATS)
  const [isLoading, setIsLoading] = useState(true)
  const isChairView = authUser?.role === 'chair' && chairMode !== 'all'
  const scopeLabel = isChairView ? CHAIR_MODE_LABELS[chairMode] : 'All Programs'

  useEffect(() => {
    void loadStats()
  }, [chairMode, authUser?.role, authUser?.department_group])

  const loadStats = async () => {
    try {
      setIsLoading(true)

      const [departmentsRes, professorsRes, runsRes] = await Promise.all([
        departmentAPI.list(0, 1000),
        professorAPI.list(0, 5000),
        schedulerAPI.listRuns(0, 500),
      ])

      const departments = normalizeList<Department>(departmentsRes)
      const professors = normalizeList<Professor>(professorsRes)
      const runs = normalizeList(runsRes)

      if (!isChairView) {
        const [roomsRes, coursesRes] = await Promise.all([
          roomAPI.list(0, 1000),
          courseAPI.list(0, 5000),
        ])

        setStats({
          departments: departments.length,
          professors: professors.length,
          rooms: normalizeList(roomsRes).length,
          courses: normalizeList(coursesRes).length,
          runs: runs.length,
        })
        return
      }

      const allowedDepartmentIds = new Set(
        getChairModeDepartmentIdsFromDepartments(chairMode, departments).map((id) => normalizeDepartmentId(id))
      )
      const visibleDepartments = departments.filter((department) =>
        allowedDepartmentIds.has(normalizeDepartmentId(department.id))
      )

      const scopedProfessors = professors.filter((professor) => {
        const departmentIds = Array.isArray(professor.department_ids) && professor.department_ids.length > 0
          ? professor.department_ids.map((id) => normalizeDepartmentId(id))
          : [normalizeDepartmentId(professor.department_id)]
        return departmentIds.some((id) => allowedDepartmentIds.has(id))
      })

      if (visibleDepartments.length === 0) {
        setStats({
          departments: 0,
          professors: scopedProfessors.length,
          rooms: 0,
          courses: 0,
          runs: runs.length,
        })
        return
      }

      const [roomRelations, courseRelations, scopedOfferings] = await Promise.all([
        Promise.all(
          visibleDepartments.map(async (department) => {
            try {
              return await departmentAPI.getRooms(String(department.id))
            } catch {
              return []
            }
          })
        ),
        Promise.all(
          visibleDepartments.map(async (department) => {
            try {
              return await departmentAPI.getCourses(String(department.id))
            } catch {
              return []
            }
          })
        ),
        offeringAPI.list(0, 20000, { department_ids: visibleDepartments.map((department) => String(department.id)) }),
      ])

      const scopedRoomIds = new Set<number>()
      for (const relationList of roomRelations) {
        for (const room of normalizeList<any>(relationList)) {
          const roomId = Number(room?.room_id ?? room?.id)
          if (Number.isFinite(roomId)) scopedRoomIds.add(roomId)
        }
      }

      const scopedCourseIds = new Set<number>()
      for (const relationList of courseRelations) {
        for (const course of normalizeList<any>(relationList)) {
          const courseId = Number(course?.course_id ?? course?.id)
          if (Number.isFinite(courseId)) scopedCourseIds.add(courseId)
        }
      }
      for (const offering of normalizeList<any>(scopedOfferings)) {
        const courseId = Number(offering?.course_id)
        if (Number.isFinite(courseId)) scopedCourseIds.add(courseId)
      }

      setStats({
        departments: visibleDepartments.length,
        professors: scopedProfessors.length,
        rooms: scopedRoomIds.size,
        courses: scopedCourseIds.size,
        runs: runs.length,
      })
    } catch (error) {
      console.error('Failed to load stats', error)
      setStats(EMPTY_STATS)
    } finally {
      setIsLoading(false)
    }
  }

  const StatCard = ({
    title,
    value,
    icon: Icon,
    colorClass,
    link,
  }: {
    title: string
    value: number | string
    icon: any
    colorClass: string
    link: string
  }) => (
    <Link
      to={link}
      className={`relative overflow-hidden rounded-xl p-6 shadow-sm hover:shadow-md transition-all duration-300 bg-white border border-gray-100 group`}
    >
      <div className="relative z-10">
        <div className="flex items-center gap-3 mb-3">
          <Icon size={36} className={colorClass} />
          <p className="text-gray-500 text-sm font-medium">{title}</p>
        </div>
        <h3 className="text-3xl font-bold text-gray-800">
          {isLoading ? '-' : value}
        </h3>
      </div>
    </Link>
  )

  return (
    <div className="space-y-8">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-gray-900 flex items-center gap-2">
            <span className="inline-flex h-10 w-10 items-center justify-center rounded-xl border border-blue-100 bg-blue-50 text-blue-700">
              <LayoutDashboard size={20} />
            </span>
            <span>Dashboard</span>
          </h1>
          <p className="mt-2 text-sm text-gray-600">
            {isChairView ? `Showing ${scopeLabel} data only.` : 'Showing institution-wide data.'}
          </p>
        </div>
        <div className="flex gap-3">
          <Link to="/dashboard/scheduler" className="btn btn-secondary flex items-center gap-2">
            <History size={18} />
            View History
          </Link>
          <Link to="/dashboard/scheduler" className="btn btn-primary flex items-center gap-2 shadow-lg shadow-blue-500/20">
            <Play size={18} />
            Generate Schedule
          </Link>
        </div>
      </div>

      {/* Stats Grid */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-6">
        <StatCard
          title="Programs"
          value={stats.departments}
          icon={Landmark}
          colorClass="text-blue-600"
          link="/dashboard/departments"
        />
        <StatCard
          title="Professors"
          value={stats.professors}
          icon={Users}
          colorClass="text-purple-600"
          link="/dashboard/professors"
        />
        <StatCard
          title="Rooms"
          value={stats.rooms}
          icon={Building2}
          colorClass="text-orange-600"
          link="/dashboard/rooms"
        />
        <StatCard
          title="Courses"
          value={stats.courses}
          icon={BookOpen}
          colorClass="text-green-600"
          link="/dashboard/courses"
        />
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-8">
        {/* Getting Started Guide */}
        <div className="lg:col-span-2 card border-0 shadow-sm">
          <h2 className="text-xl font-bold mb-6 flex items-center gap-2">
            <Calendar size={18} className="text-blue-700" />
            Scheduling Workflow
          </h2>
          <div className="relative">
            <div className="absolute left-4 top-0 bottom-0 w-0.5 bg-gray-100"></div>
            <div className="space-y-8 relative">
              {[
                {
                  step: 1,
                  title: 'Master Data Setup',
                  desc: isChairView
                    ? `Review ${scopeLabel} programs, professors, rooms, and courses.`
                    : 'Review Programs, Professors, Rooms, and Courses.',
                  link: '/dashboard/departments',
                },
                {
                  step: 2,
                  title: 'Course Offerings',
                  desc: 'Add course offerings per year level for the semester.',
                  link: '/dashboard/offerings',
                },
                {
                  step: 3,
                  title: 'Constraints',
                  desc: 'Configure timeslot preferences, room custodians, and violation rules.',
                  link: '/dashboard/violation-rules',
                },
                {
                  step: 4,
                  title: 'Generate Schedule',
                  desc: 'Run the automated solver (LP or ASP) to generate schedules.',
                  link: '/dashboard/scheduler',
                },
                {
                  step: 5,
                  title: 'Review & Publish',
                  desc: 'Preview and export the generated schedules.',
                  link: '/dashboard/schedules',
                },
              ].map((item) => (
                <Link
                  key={item.step}
                  to={item.link}
                  className="group flex items-start gap-4 rounded-xl -mx-2 px-2 py-3 hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-blue-500 focus:ring-offset-2"
                >
                  <div className="relative z-10 flex-shrink-0 w-8 h-8 rounded-full bg-white border-2 border-blue-100 text-blue-600 font-bold flex items-center justify-center group-hover:border-blue-500 group-hover:bg-blue-50 transition-colors">
                    {item.step}
                  </div>
                  <div className="flex-1 pt-1">
                    <h3 className="font-semibold text-gray-900 mb-1">{item.title}</h3>
                    <p className="text-gray-500 text-sm">{item.desc}</p>
                  </div>
                  <div className="pt-1 flex items-center text-gray-300 group-hover:text-blue-600 transition-colors">
                    <ArrowRight size={18} />
                  </div>
                </Link>
              ))}
            </div>
          </div>
        </div>

        {/* System Status / Recent Activity */}
        <div className="space-y-6">
          <div className="card bg-gradient-to-br from-gray-900 to-gray-800 text-white border-0">
            <h3 className="font-bold text-lg mb-4">System Status</h3>
            <div className="space-y-4">
              <div className="flex justify-between items-center border-b border-gray-700 pb-3">
              <span className="text-gray-400">Schedules</span>
                <span className="font-mono font-bold text-xl">{stats.runs}</span>
              </div>
              <div className="flex justify-between items-center border-b border-gray-700 pb-3">
                <span className="text-gray-400">Backend</span>
                <span className="flex items-center gap-2 text-green-400 text-sm font-medium">
                  <span className="w-2 h-2 rounded-full bg-green-400 animate-pulse"></span>
                  Online
                </span>
              </div>
              <div className="pt-2">
                <Link
                  to="/dashboard/scheduler"
                  className="w-full btn bg-white/10 hover:bg-white/20 text-white border-0 flex justify-center"
                >
                  View History
                </Link>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
