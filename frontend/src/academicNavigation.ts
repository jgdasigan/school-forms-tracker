type RecordDestination = 'records' | 'forms' | 'monitoring'

export function academicRecordLink(view: RecordDestination, yearId?: number, sectionId?: number) {
  const query = new URLSearchParams()
  if (yearId !== undefined) {
    query.set('year_id', String(yearId))
    if (sectionId !== undefined) query.set('section_id', String(sectionId))
  }
  return `#/${view}${query.size ? `?${query}` : ''}`
}

export function academicRecordSelection(query: string) {
  const params = new URLSearchParams(query)
  function recordId(name: string) {
    const raw = params.get(name)
    if (raw === null || !/^[1-9]\d*$/.test(raw)) return undefined
    const id = Number(raw)
    return Number.isSafeInteger(id) ? id : undefined
  }
  const yearId = recordId('year_id')
  return { yearId, sectionId: yearId === undefined ? undefined : recordId('section_id') }
}
