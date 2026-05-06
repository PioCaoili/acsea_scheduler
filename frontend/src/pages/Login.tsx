import { FormEvent, useState } from 'react'
import { Navigate, useNavigate } from 'react-router-dom'
import { Calculator, ChevronLeft, ChevronRight, Cpu, Microscope, Shield, type LucideIcon } from 'lucide-react'
import { authAPI } from '../api/endpoints'
import { useUIStore } from '../store'

type LoginRoleOption = {
  key: 'admin' | 'ece-cpe' | 'ce-arch' | 'bio' | 'math'
  title: string
  subtitle: string
  suggestedUsers: string[]
  icon: LucideIcon
  iconBg: string
}

const ROLE_OPTIONS: LoginRoleOption[] = [
  {
    key: 'admin',
    title: 'Administrator',
    subtitle: 'System-wide access and account management',
    suggestedUsers: ['admin1', 'admin2'],
    icon: Shield,
    iconBg: 'bg-indigo-600',
  },
  {
    key: 'ece-cpe',
    title: 'ECE/CPE Chair',
    subtitle: 'Chair scope for ECE and CPE programs',
    suggestedUsers: ['chair_ece_cpe'],
    icon: Cpu,
    iconBg: 'bg-emerald-600',
  },
  {
    key: 'ce-arch',
    title: 'CE/Arch Chair',
    subtitle: 'Chair scope for CE and Architecture programs',
    suggestedUsers: ['chair_ce_arch'],
    icon: ChevronRight,
    iconBg: 'bg-orange-600',
  },
  {
    key: 'bio',
    title: 'NatSci Chair',
    subtitle: 'Chair scope for Biology / NatSci programs',
    suggestedUsers: ['chair_bio'],
    icon: Microscope,
    iconBg: 'bg-teal-600',
  },
  {
    key: 'math',
    title: 'Math Chair',
    subtitle: 'Chair scope for Mathematics program',
    suggestedUsers: ['chair_math'],
    icon: Calculator,
    iconBg: 'bg-blue-600',
  },
]

const roleMatchesUser = (selectedRole: LoginRoleOption['key'] | null, user: any): boolean => {
  if (!selectedRole) return false
  const role = String(user?.role || '').trim().toLowerCase()
  const group = String(user?.department_group || '').trim().toLowerCase()
  if (selectedRole === 'admin') return role === 'admin'
  return role === 'chair' && group === selectedRole
}

export default function Login() {
  const navigate = useNavigate()
  const authUser = useUIStore((s) => s.authUser)
  const setAuth = useUIStore((s) => s.setAuth)
  const addNotification = useUIStore((s) => s.addNotification)

  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [isLoading, setIsLoading] = useState(false)
  const [selectedRole, setSelectedRole] = useState<LoginRoleOption['key'] | null>(null)
  const selectedRoleOption = ROLE_OPTIONS.find((option) => option.key === selectedRole) ?? null

  if (authUser) return <Navigate to="/dashboard" replace />

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault()
    try {
      setIsLoading(true)
      const resp = await authAPI.login(username.trim(), password)
      if (!roleMatchesUser(selectedRole, resp.user)) {
        addNotification('error', 'Selected role does not match this account')
        return
      }
      setAuth({ user: resp.user, token: resp.access_token })
      addNotification('success', `Welcome, ${resp.user.display_name}`)
      navigate('/dashboard', { replace: true })
    } catch (err: any) {
      const message = err?.response?.data?.detail || 'Login failed'
      addNotification('error', message)
    } finally {
      setIsLoading(false)
    }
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
          <div className="text-center">
            <div className="flex justify-center">
              <div className="h-14 w-14">
                <img src="/adnu-logo.svg" alt="ADNU" className="h-full w-full object-contain" />
              </div>
            </div>
            <h1 className="mt-5 text-3xl font-bold tracking-tight text-white">CSEA Scheduling System</h1>
            <p className="mt-2 text-sm text-slate-200">
              {selectedRoleOption ? 'Enter your account credentials to continue' : 'Select your department to continue'}
            </p>
          </div>

          <div className="mx-auto mt-10 w-full max-w-xl rounded-2xl border border-white/10 bg-slate-600/25 p-6 shadow-2xl shadow-black/30 backdrop-blur-sm">
            {!selectedRoleOption ? (
              <div className="space-y-4">
                {ROLE_OPTIONS.map((option) => {
                  const Icon = option.icon
                  return (
                    <button
                      key={option.key}
                      type="button"
                      onClick={() => {
                        setSelectedRole(option.key)
                        if (!username && option.suggestedUsers.length === 1) {
                          setUsername(option.suggestedUsers[0])
                        }
                      }}
                      className="group flex w-full cursor-pointer items-center gap-4 rounded-xl border border-white/10 bg-slate-500/30 px-5 py-4 text-left transition-colors duration-150 hover:bg-slate-500/40 active:bg-slate-500/50"
                    >
                      <span className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-lg ${option.iconBg}`}>
                        <Icon size={20} className="text-white" />
                      </span>
                      <div className="min-w-0 flex-1">
                        <p className="text-sm font-semibold text-white">{option.title}</p>
                        <p className="text-xs text-slate-200">{option.subtitle}</p>
                      </div>
                      <ChevronRight size={16} className="shrink-0 text-slate-200/60 transition-colors group-hover:text-slate-100" />
                    </button>
                  )
                })}

                <div className="rounded-xl border border-white/10 bg-slate-900/45 px-4 py-3 text-xs text-slate-300">
                  No public sign-up is enabled. Accounts are created by an administrator or seeded during first startup.
                </div>
              </div>
            ) : (
              <div className="space-y-5">
                <div className="rounded-xl border border-white/10 bg-slate-500/30 px-5 py-4">
                  <div className="flex items-center gap-4">
                    <span className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-lg ${selectedRoleOption.iconBg}`}>
                      <selectedRoleOption.icon size={20} className="text-white" />
                    </span>
                    <div className="min-w-0 flex-1">
                      <p className="text-sm font-semibold text-white">{selectedRoleOption.title}</p>
                      <p className="text-xs text-slate-200">{selectedRoleOption.subtitle}</p>
                    </div>
                  </div>
                  <p className="mt-3 text-xs text-slate-300">
                    Suggested account{selectedRoleOption.suggestedUsers.length > 1 ? 's' : ''}: {selectedRoleOption.suggestedUsers.join(', ')}
                  </p>
                  <p className="mt-2 text-xs text-slate-300">
                    This deployment does not support self-sign-up. Use an existing account for this role.
                  </p>
                </div>

                <form onSubmit={onSubmit} className="space-y-4">
                  <div>
                    <label className="mb-1 block text-sm text-slate-100">Username</label>
                    <input
                      value={username}
                      onChange={(e) => setUsername(e.target.value)}
                      className="w-full rounded-xl border border-white/10 bg-slate-900/80 px-4 py-3 text-white outline-none transition focus:border-orange-400"
                      required
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-sm text-slate-100">Password</label>
                    <input
                      type="password"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      className="w-full rounded-xl border border-white/10 bg-slate-900/80 px-4 py-3 text-white outline-none transition focus:border-orange-400"
                      required
                    />
                  </div>
                  <div className="flex items-center gap-3">
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedRole(null)
                        setPassword('')
                      }}
                      className="flex w-full items-center justify-center gap-2 rounded-xl border border-white/10 bg-slate-900/70 py-3 font-semibold text-slate-100 transition hover:bg-slate-900"
                    >
                      <ChevronLeft size={16} />
                      Back
                    </button>
                    <button
                      type="submit"
                      disabled={isLoading}
                      className="w-full rounded-xl bg-orange-500 py-3 font-semibold text-slate-950 transition hover:bg-orange-400 disabled:opacity-60"
                    >
                      {isLoading ? 'Signing in...' : 'Sign in'}
                    </button>
                  </div>
                </form>
              </div>
            )}
          </div>

          <p className="mt-10 text-center text-xs text-slate-200/80">College of Science, Engineering &amp; Architecture</p>
        </div>
      </main>
    </div>
  )
}
