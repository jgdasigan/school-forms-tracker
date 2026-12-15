import { ApiError } from './api'

export function sf10ReviewTarget(error: unknown, selectedEnrollmentId?: number) {
  if (!(error instanceof ApiError) || error.status !== 404) return undefined
  const detail = error.detail
  if (typeof detail !== 'object' || detail === null || !('code' in detail) || detail.code !== 'sf10_no_locked_history') {
    return undefined
  }
  const suggested = 'enrollment_id' in detail && typeof detail.enrollment_id === 'number' && detail.enrollment_id > 0
    ? detail.enrollment_id : undefined
  return { enrollmentId: selectedEnrollmentId ?? suggested }
}
