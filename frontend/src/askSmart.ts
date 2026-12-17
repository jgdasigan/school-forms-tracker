import { api, type User } from './api'

export type SmartAnswer = {
  title?: string
  text?: string
  items?: string[]
  links?: { label: string; to: string }[]
}

const links = {
  setup: { label: 'Open School Data Management', to: '#/setup' },
  records: { label: 'Open Student Masterlist', to: '#/records' },
  grades: { label: 'Open Grade Management', to: '#/grades' },
  forms: { label: 'Open DepEd Forms', to: '#/forms' },
  monitoring: { label: 'Open Student Record Monitoring', to: '#/monitoring' },
  promotion: { label: 'Open Promotion & Sectioning', to: '#/promotion' },
  releases: { label: 'Open SF10 Requests & Releases', to: '#/releases' },
  tasks: { label: 'Open Task Board', to: '#/tasks' },
  calendar: { label: 'Open My Calendar', to: '#/calendar' },
}

export const learnerPrompt = 'Find learner'
export const smartPrompts = (role: User['role']) => [
  'Summarize class sections',
  'How do I generate an SF9?',
  learnerPrompt,
  role === 'registrar' ? 'Show pending SF10 requests' : 'How do I monitor student records?',
]

type Learner = { full_name: string; school_year: string; grade_level: number; section_name: string; locked: boolean }
type Year = { id: number; name: string; active: boolean }
type Section = { grade_level: number; name: string }

const dateFormat = new Intl.DateTimeFormat('en-PH', { dateStyle: 'medium', timeZone: 'UTC' })

async function findLearner(query: string, signal: AbortSignal): Promise<SmartAnswer> {
  if (!query) return { text: 'Type “Find learner” followed by a name or 12-digit LRN.', links: [links.records] }
  if (/^[\d\s-]+$/.test(query) && !/^[0-9]{12}$/.test(query)) return { text: 'Enter the complete 12-digit LRN with no spaces or dashes.' }
  if (query.length > 160) return { text: 'Try a shorter learner name or enter the 12-digit LRN.' }
  const { learners, has_more: hasMore } = await api<{ learners: Learner[]; has_more: boolean }>('/students/lookup', {
    method: 'POST', body: JSON.stringify({ query }), signal,
  })
  if (!learners.length) return { text: 'No matching learners in the records you can access.', links: [links.records] }
  return {
    title: learners.length === 1 ? 'Latest available enrollment' : 'Matching learners',
    text: hasMore ? 'Showing the first five matches. Try a full name or LRN to narrow the results.' : undefined,
    items: learners.map(learner => `${learner.full_name} · ${learner.school_year} · Grade ${learner.grade_level} – ${learner.section_name} · ${learner.locked ? 'Final grades locked' : 'Final grades not locked'}`),
    links: [links.records],
  }
}

async function summarizeSections(admin: boolean, signal: AbortSignal): Promise<SmartAnswer> {
  const years = await api<Year[]>('/years', { signal })
  const year = years.find(item => item.active)
  if (!year) return {
    text: admin ? 'No academic year is active. Set one up or activate an existing year first.' : 'No academic year is active yet.',
    links: admin ? [links.setup] : undefined,
  }
  const sections = await api<Section[]>(`/sections?year_id=${year.id}`, { signal })
  const items = [7, 8, 9, 10].flatMap(grade => {
    const count = sections.filter(section => section.grade_level === grade).length
    return count ? [`Grade ${grade}: ${count} ${count === 1 ? 'section' : 'sections'}`] : []
  })
  return {
    title: `Academic Year ${year.name}`,
    text: sections.length
      ? `${sections.length} ${sections.length === 1 ? 'section' : 'sections'} ${admin ? 'in the active year.' : 'assigned to you.'}`
      : admin ? 'No sections have been set up for this year.' : 'No sections are assigned to you for this year.',
    items,
    links: [admin && !sections.length ? links.setup : links.records],
  }
}

export async function answerSmartQuestion(question: string, role: User['role'], signal: AbortSignal): Promise<SmartAnswer> {
  const text = question.trim()
  const admin = role === 'registrar'
  const lookup = /^(?:find|look up|search for)\s+(?:a\s+)?(?:learner|student|lrn)(?:[\s:]+(.*))?$/i.exec(text)
  if (lookup || /^[0-9]{12}$/.test(text)) return findLearner(lookup ? (lookup[1] ?? '').trim() : text, signal)

  if (/\bsf10\b/i.test(text)) {
    if (!admin) return { text: 'In DepEd Form Generation, choose SF10 to download or print locked records from sections assigned to you. A registrar can generate the full history and manage release requests.', links: [links.forms] }
    if (/\b(?:show|list|check|pending|queue)\b/i.test(text) && /\b(?:requests?|pending|queue)\b/i.test(text)) {
      const pending = /\bpending\b/i.test(text)
      const requests = await api<{ ticket: string; status: string }[]>(`/requests?limit=5${pending ? '&status=Pending' : ''}`, { signal })
      return {
        title: pending ? 'Latest pending SF10 requests' : 'Latest SF10 requests',
        text: requests.length ? undefined : pending ? 'There are no pending requests.' : 'There are no SF10 requests yet.',
        items: requests.map(request => `${request.ticket} · ${request.status}`),
        links: [links.releases],
      }
    }
    return {
      title: 'Generate an SF10 permanent record',
      text: 'SMART includes the front-and-back SF10-JHS template. Once the learner has locked grades, download the form from DepEd Forms or generate it from an SF10 request ticket.',
      links: [links.forms, links.releases],
    }
  }
  if (/\bsf9\b/i.test(text)) return {
    title: 'Generate an SF9 report card',
    text: 'Open DepEd Forms and select the school year and section. Choose SF9 for one learner or download the whole section. The PDF uses the student and grade data saved in SMART.',
    links: [links.forms, links.grades],
  }
  if (/\b(?:sections?|classes|academic year|school year)\b/i.test(text) && !/\b(?:create|set up|activate|assign)\b/i.test(text)) {
    return summarizeSections(admin, signal)
  }
  if (admin && /\b(?:tasks?|deadlines?)\b/i.test(text)) {
    const { tasks } = await api<{ tasks: { title: string; due_date: string | null }[] }>('/planner/overview', { signal })
    return {
      title: 'Your next open tasks',
      text: tasks.length ? undefined : 'You have no open tasks.',
      items: tasks.map(task => `${task.title} · ${task.due_date ? `Due ${dateFormat.format(new Date(task.due_date))}` : 'No deadline'}`),
      links: [links.tasks],
    }
  }
  if (admin && /\bcalendar\b/i.test(text)) return { text: 'Use My Calendar to view recurring classes and events. To see a task deadline there, turn on its calendar option in Task Board.', links: [links.calendar] }
  if (!admin && /\b(?:monitor(?:ing)?|student records)\b/i.test(text)) return {
    text: 'Open Student Record Monitoring and select an assigned section and learner to review term submissions, grades, and attendance.',
    links: [links.monitoring],
  }
  if (/\b(?:promotion|lock|final grades)\b/i.test(text)) return admin
    ? { text: 'Open Promotion & Sectioning, review the learner’s final grades, and choose Lock final grades. Type “confirm” to lock the record before assigning the next section.', links: [links.promotion] }
    : { text: 'An Administrator reviews and locks final grades in Promotion & Sectioning. You can check your grade submissions in Grade Management.', links: [links.grades] }
  if (/\b(?:masterlists?|rosters?)\b/i.test(text)) return {
    text: 'Choose Upload masterlist in Student Masterlist, select the year and section, then upload an Excel file. SMART uses the learner’s 12-digit LRN to match existing profiles.',
    links: [links.records],
  }
  if (/\b(?:grades?|sf2|attendance|terms?)\b/i.test(text)) return {
    text: 'Choose the school year, section, and term in Grade Management. Download the pre-filled template or use Upload grades and attendance to submit your workbook.',
    links: [links.grades],
  }
  if (admin && /\b(?:set up|setup|year|sections?|assign)\b/i.test(text)) return {
    text: 'Use School Data Management to set up or activate an academic year, create sections, and assign advisers.',
    links: [links.setup],
  }
  return {
    text: `I can look up learners, summarize class sections, and help with grades, school forms, or ${admin ? 'your planner' : 'student record monitoring'}. Try one of these:`,
    items: smartPrompts(role),
  }
}
