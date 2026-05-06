import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { departmentGroupAPI } from '../api/endpoints'
import { DepartmentGroup } from '../api/types'
import { useUIStore } from '../store'
import { ChairMode } from '../utils/chairMode'
import { User2, Cpu, PencilRuler, Microscope, Calculator, ChevronRight } from 'lucide-react'

type ChairRoleMode = Exclude<ChairMode, 'all'>

type RoleCardConfig = {
  mode: ChairMode
  title: string
  icon: typeof User2
  accent: string
  iconBg: string
  description: string
}

type ChairRoleCardConfig = Omit<RoleCardConfig, 'mode'> & {
  mode: ChairRoleMode
}

const ADMIN_ROLE: RoleCardConfig = {
  mode: 'all',
  title: 'Administrator',
  icon: User2,
  accent: 'text-white',
  iconBg: 'bg-indigo-600',
  description: 'Full access to all departments and settings',
}

const CHAIR_ROLE_CONFIG: Record<ChairRoleMode, Omit<RoleCardConfig, 'mode'>> = {
  'ece-cpe': {
    title: 'ECE/CPE Department',
    icon: Cpu,
    accent: 'text-white',
    iconBg: 'bg-emerald-600',
    description: 'Electronics & Computer Engineering programs',
  },
  'ce-arch': {
    title: 'Civil/Architecture Department',
    icon: PencilRuler,
    accent: 'text-white',
    iconBg: 'bg-orange-600',
    description: 'Civil Engineering & Architecture programs',
  },
  bio: {
    title: 'Natural Sciences Department',
    icon: Microscope,
    accent: 'text-white',
    iconBg: 'bg-teal-600',
    description: 'Natural Sciences program',
  },
  math: {
    title: 'Mathematics Department',
    icon: Calculator,
    accent: 'text-white',
    iconBg: 'bg-blue-600',
    description: 'Mathematics program',
  },
}

function mapDepartmentGroupToChairMode(group: DepartmentGroup): ChairRoleMode | null {
  const code = String(group.group_code || group.id || '').trim().toUpperCase()
  if (code === 'ECE_CPE') return 'ece-cpe'
  if (code === 'CIVIL_ARCH' || code === 'CE_ARCH') return 'ce-arch'
  if (code === 'NATSCI' || code === 'BIO') return 'bio'
  if (code === 'MATH') return 'math'
  return null
}

export default function RolePicker() {
  const navigate = useNavigate()
  const setChairMode = useUIStore((s) => s.setChairMode)
  const [groups, setGroups] = useState<DepartmentGroup[]>([])

  useEffect(() => {
    const loadGroups = async () => {
      try {
        const response = await departmentGroupAPI.list(0, 100)
        setGroups(Array.isArray(response) ? response : response.items || [])
      } catch {
        setGroups([])
      }
    }

    void loadGroups()
  }, [])

  const roles = useMemo(() => {
    const mapped: ChairRoleCardConfig[] = groups.flatMap((group) => {
        const mode = mapDepartmentGroupToChairMode(group)
        if (!mode) return []

        const config = CHAIR_ROLE_CONFIG[mode]
        return [{
          mode,
          title: group.group_name || config.title,
          icon: config.icon,
          accent: config.accent,
          iconBg: config.iconBg,
          description: group.description || config.description,
        }]
      })

    if (mapped.length === 0) {
      return [
        ADMIN_ROLE,
        ...Object.entries(CHAIR_ROLE_CONFIG).map(([mode, config]) => ({
          mode: mode as ChairRoleMode,
          title: config.title,
          icon: config.icon,
          accent: config.accent,
          iconBg: config.iconBg,
          description: config.description,
        })),
      ]
    }

    return [ADMIN_ROLE, ...mapped]
  }, [groups])

  const pick = (mode: ChairMode) => {
    setChairMode(mode)
    navigate('/dashboard')
  }

  return (
    <div className="min-h-screen flex flex-col bg-gradient-to-b from-slate-700 via-slate-800 to-slate-900 text-white">
      <header className="w-full">
        <div className="w-full bg-slate-700/80">
          <div className="mx-auto max-w-6xl px-6 py-3" />
        </div>
        <div className="h-0.5 w-full bg-orange-500" />
      </header>

      <main className="flex flex-1 items-center justify-center p-6">
        <div className="w-full max-w-3xl">
          {/* Title block (above card) */}
          <div className="text-center">
            <div className="flex justify-center">
              <div className="h-14 w-14">
                <img src="/adnu-logo.svg" alt="ADNU" className="h-full w-full object-contain" />
              </div>
            </div>
            <h1 className="mt-5 text-3xl font-bold tracking-tight text-white">CSEA Scheduling System</h1>
            <p className="mt-2 text-sm text-slate-200">Select your department to continue</p>
          </div>

          {/* Role card */}
          <div className="mx-auto mt-10 w-full max-w-xl rounded-2xl border border-white/10 bg-slate-600/25 p-6 shadow-2xl shadow-black/30">
            <div className="space-y-4">
              {roles.map(({ mode, title, icon: Icon, accent, iconBg, description }) => (
                <button
                  key={mode}
                  type="button"
                  onClick={() => pick(mode)}
                  className="w-full flex items-center gap-4 rounded-xl px-5 py-4 text-left transition-colors duration-150 bg-slate-500/30 hover:bg-slate-500/40 active:bg-slate-500/50 border border-white/10 group cursor-pointer"
                >
                  <span className={`shrink-0 flex h-11 w-11 items-center justify-center rounded-lg ${iconBg}`}>
                    <Icon size={20} className={accent} />
                  </span>
                  <div className="flex-1 min-w-0">
                    <p className="text-sm font-semibold text-white">
                      {title}
                    </p>
                    <p className="text-xs text-slate-200 truncate">{description}</p>
                  </div>
                  <ChevronRight size={16} className="shrink-0 text-slate-200/60 group-hover:text-slate-100 transition-colors" />
                </button>
              ))}
            </div>
          </div>

          <p className="mt-10 text-center text-xs text-slate-200/80">College of Science, Engineering &amp; Architecture</p>
        </div>
      </main>
    </div>
  )
}
