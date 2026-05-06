import { useEffect, useState } from 'react'
import { SolverRun, SolverStatistics } from '../api/types'
import { schedulerAPI } from '../api/endpoints'
import { useUIStore } from '../store'
import { CheckCircle, AlertCircle, Clock, Zap } from 'lucide-react'
import { formatPhilippineDateTime } from '../utils/philippineTime'
import { getSolverErrorDisplay } from '../utils/solverError'

interface Props {
  run: SolverRun
}

export default function SolverProgress({ run }: Props) {
  const authUser = useUIStore((s) => s.authUser)
  const isAdminView = authUser?.role === 'admin'
  const isRunning = run.status === 'running'
  const isCompleted = run.status === 'completed'
  const isFailed = run.status === 'failed'
  const hasMessage = Boolean((run.error_message || '').trim())

  const formatNumber = (value: number | null | undefined) => Number(value ?? 0).toLocaleString()

  const [stats, setStats] = useState<SolverStatistics | null>(null)
  const [loadingStats, setLoadingStats] = useState(false)
  const [errorView, setErrorView] = useState<'simplified' | 'technical'>('simplified')
  const errorDisplay = getSolverErrorDisplay(run)

  useEffect(() => {
    setErrorView('simplified')
  }, [run.id])

  useEffect(() => {
    let mounted = true
    const loadStats = async () => {
      try {
        setLoadingStats(true)
        const resp = await schedulerAPI.getStatistics(run.id)
        if (!mounted) return
        setStats(resp)
      } catch (e) {
        console.error('Failed to load solver statistics', e)
      } finally {
        if (mounted) setLoadingStats(false)
      }
    }

    if (isCompleted) {
      loadStats()
    }

    return () => {
      mounted = false
    }
  }, [run, isCompleted])
  return (
    <div className="bg-gradient-to-r from-purple-50 to-blue-50 border border-purple-200 rounded-lg p-6 mb-6">
      <div className="flex items-start justify-between mb-6">
        <div>
          <h3 className="text-xl font-bold mb-2">Schedule #{run.id}</h3>
          <p className="text-gray-600">
            Semester {run.semester}
          </p>
        </div>

        <div className="text-right">
          <div className="flex items-center gap-2 mb-2">
            {isRunning && (
              <div className="animate-spin">
                <Zap size={24} className="text-blue-600" />
              </div>
            )}
            {isCompleted && <CheckCircle size={24} className="text-green-600" />}
            {isFailed && <AlertCircle size={24} className="text-red-600" />}
            {run.status === 'pending' && <Clock size={24} className="text-yellow-600" />}
          </div>
          <p className="font-semibold text-lg">
            {run.status === 'running' && 'In Progress...'}
            {run.status === 'completed' && 'Completed'}
            {run.status === 'failed' && 'Failed'}
            {run.status === 'pending' && 'Pending'}
          </p>
        </div>
      </div>

      {/* Progress Bar */}
      {isRunning && (
        <div className="mb-6">
          <div className="w-full bg-gray-300 rounded-full h-2">
            <div className="bg-gradient-to-r from-blue-500 to-purple-500 h-2 rounded-full w-1/3 animate-pulse" />
          </div>
          <p className="text-sm text-gray-600 mt-2">
            Solver is running... (Check back in a few moments)
          </p>
        </div>
      )}

      {/* Error Message */}
      {isFailed && run.error_message && (
        <div className="bg-red-50 border border-red-200 rounded-lg p-4 mb-6">
          <div className="mb-3 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <p className="text-red-700 font-semibold">
                {errorView === 'technical' && isAdminView ? 'Technical solver error' : errorDisplay.title}
              </p>
              <p className="text-sm text-red-700">
                {errorView === 'technical' ? 'Technical solver details for admin review.' : 'Simplified explanation for normal users.'}
              </p>
            </div>
            {isAdminView && (
              <div className="inline-flex w-fit rounded-lg border border-red-200 bg-white p-1">
                <button
                  type="button"
                  onClick={() => setErrorView('simplified')}
                  className={`rounded-md px-3 py-1.5 text-sm font-medium transition ${
                    errorView === 'simplified'
                      ? 'bg-red-600 text-white'
                      : 'text-red-700 hover:bg-red-50'
                  }`}
                >
                  Simplified
                </button>
                <button
                  type="button"
                  onClick={() => setErrorView('technical')}
                  className={`rounded-md px-3 py-1.5 text-sm font-medium transition ${
                    errorView === 'technical'
                      ? 'bg-red-600 text-white'
                      : 'text-red-700 hover:bg-red-50'
                  }`}
                >
                  Technical
                </button>
              </div>
            )}
          </div>
          <p className="text-red-600 whitespace-pre-wrap">
            {errorView === 'technical' && isAdminView
              ? run.error_message
              : errorDisplay.message}
          </p>
          {errorView === 'simplified' && errorDisplay.causes.length > 0 && (
            <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-red-700">
              {errorDisplay.causes.map((cause) => (
                <li key={cause}>{cause}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Warning Message (Completed runs may still carry warnings, e.g., relaxation mode) */}
      {isCompleted && hasMessage && (
        <div className="bg-yellow-50 border border-yellow-200 rounded-lg p-4 mb-6">
          <p className="text-yellow-800 font-semibold">Notice</p>
          <p className="text-yellow-800 whitespace-pre-wrap">{run.error_message}</p>
        </div>
      )}

      {/* Results */}
      {isCompleted && (
        <div className="grid grid-cols-1 items-start md:grid-cols-5 gap-4">
          <div className="bg-white rounded-lg p-4 border border-gray-200 flex flex-col">
            <p className="text-gray-600 text-sm font-medium mb-2">Total Time</p>
            <p className="text-2xl font-bold text-blue-600">
              {stats?.solver_time_seconds?.toFixed(2) ?? run.solver_time_seconds?.toFixed(2)}s
            </p>
          </div>

          <div className="bg-white rounded-lg p-4 border border-gray-200 flex flex-col">
            <p className="text-gray-600 text-sm font-medium mb-2">Total Violations</p>
            <p className={`text-2xl font-bold ${
              (stats?.total_violations || run.total_violations || 0) === 0 ? 'text-green-600' : 'text-yellow-600'
            }`}>
              {formatNumber(stats?.total_violations ?? run.total_violations ?? 0)}
            </p>

            <div className="mt-1 min-h-[2.75rem] text-sm">
              {stats ? (
                <>
                  <p className="text-red-600">Hard: {formatNumber(stats.hard_violations)}</p>
                  <p className="text-yellow-700">Soft: {formatNumber(stats.soft_violations)}</p>
                </>
              ) : null}
            </div>
          </div>

          <div className="bg-white rounded-lg p-4 border border-gray-200 flex flex-col">
            <p className="text-gray-600 text-sm font-medium mb-2">Penalty Points</p>
            <p className={`text-2xl font-bold ${
              (stats?.total_penalty_points || run.total_penalty_points || 0) === 0 ? 'text-green-600' : 'text-red-600'
            }`}>
              {formatNumber(stats?.total_penalty_points ?? run.total_penalty_points ?? 0)}
            </p>

            <div className="mt-1 min-h-[2.75rem] text-sm text-gray-600">
              {(stats?.max_penalty_points ?? 0) > 0 ? (
                <p>of {formatNumber(stats?.max_penalty_points)} max points</p>
              ) : null}
            </div>
          </div>

          <div className="bg-white rounded-lg p-4 border border-gray-200 flex flex-col">
            <p className="text-gray-600 text-sm font-medium mb-2">Maximum Points</p>
            <p className="text-2xl font-bold text-gray-800">
              {formatNumber(stats?.max_penalty_points ?? 0)}
            </p>
          </div>

          <div className="bg-white rounded-lg p-4 border border-gray-200 flex flex-col">
            <p className="text-gray-600 text-sm font-medium mb-2">Constraint Satisfaction</p>
            <p className={`text-2xl font-bold ${
              (stats?.hard_violations ?? 0) > 0
                ? 'text-red-600'
                : (stats?.compliance_percentage ?? 0) >= 95
                  ? 'text-green-600'
                  : (stats?.compliance_percentage ?? 0) >= 80
                    ? 'text-yellow-600'
                    : 'text-red-600'
            }`}>
              {loadingStats ? 'Loading...' : `${(stats?.compliance_percentage ?? 0).toFixed(1)}%`}
            </p>
          </div>
        </div>
      )}

      {/* Metadata */}
      <div className="grid grid-cols-2 gap-4 mt-6 pt-6 border-t border-purple-200">
        <div>
          <p className="text-gray-600 text-sm">Created</p>
          <p className="font-medium">
            {formatPhilippineDateTime(run.created_at)}
          </p>
        </div>
        <div>
          <p className="text-gray-600 text-sm">Last Updated</p>
          <p className="font-medium">
            {formatPhilippineDateTime(run.updated_at)}
          </p>
        </div>
      </div>
    </div>
  )
}
