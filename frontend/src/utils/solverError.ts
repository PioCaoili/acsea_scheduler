import type { SolverRun } from '../api/types'

export type SolverErrorDisplay = {
  title: string
  message: string
  causes: string[]
}

function fallbackSimplifiedMessage(rawMessage: string | null | undefined): string {
  if (!rawMessage) return 'An unknown error prevented the solver from succeeding.'

  const lower = rawMessage.toLowerCase()

  if (lower.includes('timeout') || lower.includes('exceeded') || lower.includes('time limit')) {
    return "The solver didn't have enough time to find a solution. Try running again with more time or reducing constraints."
  }
  if (lower.includes('blocked timeslot') || lower.includes('forbidden') || lower.includes('professor unavailable')) {
    return 'Too many professor timeslots are blocked or unavailable. Try freeing more professor availability for the affected subjects.'
  }
  if (lower.includes('required time') || lower.includes('required hours') || lower.includes('too much time') || lower.includes('lecture_hours') || lower.includes('lab_hours')) {
    return 'Some courses require more class time than the available timeslots can fit. Check the required lecture or laboratory hours.'
  }
  if (lower.includes('infeasible') || lower.includes('unsatisfiable') || lower.includes('contradiction') || lower.includes('not solved')) {
    return 'The schedule requirements are conflicting. Check professor overlaps, room overlaps, unavailable timeslots, capacity limits, lab-room requirements, locked room or timeslot settings, and course timeslot requirements.'
  }
  if (lower.includes('missing rooms') || lower.includes('no compatible rooms') || lower.includes('lacking rooms') || lower.includes('room incompatible')) {
    return 'There are missing or incompatible rooms for certain courses.'
  }
  if (lower.includes('no feasible') && lower.includes('room') && lower.includes('timeslot')) {
    return 'The solver could not find a room and timeslot combination that works for one or more subjects. Check room compatibility, locked schedules, and available timeslots.'
  }
  if (lower.includes('professor mastery') || lower.includes('eligible professors') || lower.includes('no eligible professors')) {
    return 'There is a lack of eligible or available professors for some subjects, or they have blocked too many timeslots.'
  }
  if (lower.includes('no schedulable') || lower.includes('no eligible')) {
    return 'There are no components or subjects that could be scheduled based on the current rules.'
  }

  return "An unexpected error occurred during scheduling. Please click 'Technical' for more information."
}

export function getSolverErrorDisplay(run: Pick<SolverRun, 'error_title' | 'simplified_error_message' | 'suggested_causes' | 'error_message'>): SolverErrorDisplay {
  const title = String(run.error_title || '').trim() || 'Why this solver was not successful'
  const message = String(run.simplified_error_message || '').trim() || fallbackSimplifiedMessage(run.error_message)
  const causes = Array.isArray(run.suggested_causes)
    ? run.suggested_causes.map((cause) => String(cause || '').trim()).filter(Boolean)
    : []

  return {
    title,
    message,
    causes,
  }
}
