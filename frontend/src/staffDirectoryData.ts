import type { User } from './api'

export const invitationSentMessage = 'Email invitation sent successfully'

export type StaffDirectoryEntry = User & {
  status: 'active' | 'pending'
  can_resend: boolean
  sections: { id: number; year_id: number; grade_level: number; name: string }[]
}

export function groupStaffSections(sections: StaffDirectoryEntry['sections']) {
  const namesByGrade = new Map<number, Set<string>>()
  for (const { grade_level, name } of sections) {
    const names = namesByGrade.get(grade_level)
    if (names) names.add(name)
    else namesByGrade.set(grade_level, new Set([name]))
  }
  return [...namesByGrade].sort(([first], [second]) => first - second)
    .map(([gradeLevel, names]) => ({ gradeLevel, sectionNames: [...names] }))
}

export function filterStaffDirectory(people: StaffDirectoryEntry[], search: string, grade: string, yearId?: number) {
  const words = search.toLowerCase().trim().split(/\s+/).filter(Boolean)

  return people.flatMap(person => {
    if (grade === 'unassigned' && (yearId !== undefined || person.sections.length)) return []
    const filterByGrade = grade !== 'all' && grade !== 'unassigned'
    const sections = person.sections.filter(section =>
      (yearId === undefined || section.year_id === yearId) && (!filterByGrade || String(section.grade_level) === grade),
    )
    if (!sections.length && (filterByGrade || (yearId !== undefined && person.role !== 'registrar'))) return []
    const text = [person.name, person.email, ...sections.map(section => section.name)].join(' ').toLowerCase()
    return words.every(word => text.includes(word)) ? [{ ...person, sections }] : []
  })
}
