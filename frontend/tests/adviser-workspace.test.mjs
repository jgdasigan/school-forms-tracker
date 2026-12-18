import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const vite = await createServer({
  configFile: false,
  envFile: false,
  appType: 'custom',
  server: { middlewareMode: true, ws: false, watch: null },
  optimizeDeps: { noDiscovery: true },
  esbuild: { jsx: 'automatic' },
})
after(() => vite.close())

const { StaffNavigation, accessibleStaffView } = await vite.ssrLoadModule('/src/StaffNavigation.tsx')
const { answerSmartQuestion } = await vite.ssrLoadModule('/src/askSmart.ts')
const { filterStaffDirectory, groupStaffSections } = await vite.ssrLoadModule('/src/staffDirectoryData.ts')
const { academicRecordLink, academicRecordSelection } = await vite.ssrLoadModule('/src/academicNavigation.ts')
const { Overview } = await vite.ssrLoadModule('/src/Overview.tsx')
const { DepEdFormTemplates } = await vite.ssrLoadModule('/src/Records.tsx')
const { ReleaseAudit, Requests } = await vite.ssrLoadModule('/src/Requests.tsx')

function tabs(role, view) {
  const sidebar = renderToStaticMarkup(createElement(StaffNavigation, { role, view, onNavigate() {} }))
  return [...sidebar.matchAll(/href="#\/([^"]+)"/g)].map(([, view]) => view)
}

test('advisers see their planner and grouped student records without admin-only links', () => {
  const views = ['overview', 'calendar', 'tasks', 'records', 'grades', 'promotion', 'form-templates', 'forms']
  assert.deepEqual(tabs('adviser', 'promotion'), views)
  const sidebar = renderToStaticMarkup(createElement(StaffNavigation, { role: 'adviser', view: 'promotion', onNavigate() {} }))
  assert.match(sidebar, /href="#\/tasks"[^]*aria-labelledby="nav-student-records"[^]*href="#\/records"[^]*Student Masterlist[^]*href="#\/promotion" aria-current="page"/)
  assert.match(sidebar, /Forms Management<\/p><a href="#\/form-templates"[^]*DepEd Forms Templates[^]*<a href="#\/forms"[^]*DepEd Form Generation/)
  assert.doesNotMatch(sidebar, /Class &amp; Student Management|Student Record Monitoring/)
  for (const view of views) assert.equal(accessibleStaffView(view, 'adviser'), view)
  assert.equal(accessibleStaffView('monitoring', 'adviser'), 'promotion')
  for (const view of ['setup', 'advisers', 'releases', 'audit']) {
    assert.equal(accessibleStaffView(view, 'adviser'), 'records')
    assert.equal(accessibleStaffView(view, 'registrar'), view)
  }
})

test('registrars see planner links below Dashboard and SF10 tools under Academic Records', () => {
  assert.deepEqual(tabs('registrar', 'setup'), [
    'overview', 'calendar', 'tasks', 'setup', 'advisers', 'records', 'promotion', 'grades', 'forms', 'releases', 'audit',
  ])
  const sidebar = renderToStaticMarkup(createElement(StaffNavigation, { role: 'registrar', view: 'audit', onNavigate() {} }))
  assert.doesNotMatch(sidebar, /My Workspace|Forms Management/)
  assert.match(sidebar, /Academic Records[^]*href="#\/releases"[^]*href="#\/audit" aria-current="page"/)
  assert.equal(accessibleStaffView('form-templates', 'registrar'), 'setup')
})

test('advisers can select each blank DepEd template from setup-style cards', () => {
  const page = renderToStaticMarkup(createElement(DepEdFormTemplates))
  assert.equal([...page.matchAll(/class="panel rr-setup-tile" aria-haspopup="dialog"/g)].length, 3)
  assert.match(page, /SF1 · School Register[^]*SF9 · Learner’s Progress Report Card[^]*SF10 · Learner’s Permanent Academic Record/)
})

test('the SF10 workspace separates the active queue and released requests from the searchable audit page', () => {
  const queue = renderToStaticMarkup(createElement(Requests))
  assert.match(queue, /Release queue[^]*Released requests/)
  assert.match(queue, /queue-column-headings[^]*Queue #[^]*Learner[^]*Request type[^]*Submitted[^]*Last updated[^]*Status/)
  assert.doesNotMatch(renderToStaticMarkup(createElement(Requests, { dashboard: true })), /queue-column-headings/)
  assert.doesNotMatch(queue, /Search release records/)
  const audit = renderToStaticMarkup(createElement(ReleaseAudit))
  assert.match(audit, /Reports &amp; Audit[^]*Search release records/)
  assert.match(audit, /Release date range|Loading date filter/)
})

test('the SF10 queue and audit use the centered, announced loading state', () => {
  const queue = renderToStaticMarkup(createElement(Requests))
  assert.match(queue, /queue-column-headings[^]*<div class="loading-status" role="status">Loading requests…<\/div>/)
  assert.match(queue, /<div class="loading-status" role="status">Loading release log…<\/div>/)
  const audit = renderToStaticMarkup(createElement(ReleaseAudit))
  assert.match(audit, /<div class="loading-status loading-status--compact" role="status">Loading date filter…<\/div>/)
})

test('staff search combines name, email, and section with the selected grade', () => {
  const people = [
    { id: 'one', name: 'Maria Santos', email: 'maria@school.test', sections: [
      { id: 1, year_id: 1, grade_level: 7, name: 'Sampaguita' },
      { id: 2, year_id: 2, grade_level: 8, name: 'Jasmine' },
      { id: 3, year_id: 2, grade_level: 9, name: 'Orchid' },
    ] },
    { id: 'two', name: 'Test Admin', email: 'admin@school.test', role: 'registrar', sections: [] },
  ]
  assert.deepEqual(filterStaffDirectory(people, '  MARIA school Sampaguita ', '7').map(person => person.sections), [[people[0].sections[0]]])
  assert.deepEqual(filterStaffDirectory(people, 'Sampaguita', '8'), [])
  assert.deepEqual(filterStaffDirectory(people, 'admin@school', 'unassigned'), [people[1]])
  assert.deepEqual(filterStaffDirectory(people, '', 'all'), people)
  assert.deepEqual(filterStaffDirectory(people, 'MARIA', 'all', 2).map(person => person.sections), [people[0].sections.slice(1)])
  assert.deepEqual(filterStaffDirectory(people, 'admin', 'all', 2), [people[1]])
  assert.deepEqual(filterStaffDirectory(people, 'Orchid', '9', 2).map(person => person.sections), [[people[0].sections[2]]])
  assert.deepEqual(filterStaffDirectory(people, 'Sampaguita', 'all', 2), [])
  assert.deepEqual(filterStaffDirectory(people, '', '8', 1), [])
  assert.deepEqual(filterStaffDirectory(people, '', 'unassigned', 2), [])
})

test('staff assignment choices group sections by grade within the selected academic year', () => {
  const person = { name: 'Test Adviser', email: 'adviser@school.test', role: 'adviser', sections: [
    { id: 1, year_id: 1, grade_level: 8, name: 'Jade' },
    { id: 2, year_id: 2, grade_level: 7, name: 'Jade' },
    { id: 3, year_id: 2, grade_level: 7, name: 'Ruby' },
    { id: 4, year_id: 2, grade_level: 8, name: 'Pearl' },
    { id: 5, year_id: 2, grade_level: 8, name: 'Jade' },
  ] }
  assert.deepEqual(groupStaffSections(person.sections), [
    { gradeLevel: 7, sectionNames: ['Jade', 'Ruby'] },
    { gradeLevel: 8, sectionNames: ['Jade', 'Pearl'] },
  ])
  const [currentYear] = filterStaffDirectory([person], '', 'all', 2)
  assert.deepEqual(groupStaffSections(currentYear.sections)[1], { gradeLevel: 8, sectionNames: ['Pearl', 'Jade'] })
  const [singleGrade] = filterStaffDirectory([person], '', '7', 2)
  assert.deepEqual(groupStaffSections(singleGrade.sections), [{ gradeLevel: 7, sectionNames: ['Jade', 'Ruby'] }])
  assert.deepEqual(groupStaffSections([]), [])
})

test('adviser dashboard shows the selected academic year and opens records for that year', () => {
  const year = { id: 2, name: '2025–2026', active: false, start_year: 2025 }
  const dashboard = renderToStaticMarkup(createElement(Overview, {
    user: { id: 'one', name: 'Maria Santos', role: 'adviser' },
    year,
    years: [{ id: 3, name: '2026–2027', active: true, start_year: 2026 }, year],
    yearsLoading: false,
    onSelectYear() {},
  }))
  assert.match(dashboard, /<fieldset class="welcome-year-picker"><legend aria-hidden="true">[^<]+<\/legend>/)
  assert.match(dashboard, /aria-label="Academic year"/)
  assert.match(dashboard, /<option value="2" selected="">2025–2026<\/option>/)
  assert.match(dashboard, /My class sections/)
  for (const view of ['records', 'forms', 'grades']) {
    assert.ok(dashboard.includes(`href="#/${view}?year_id=2"`))
  }
  assert.match(dashboard, />Grade Management<\/strong>/)
  assert.doesNotMatch(dashboard, /Manage this school year|href="#\/(?:setup"|promotion\b)/)
})

test('administrator dashboard links to Promotion & Sectioning instead of My week', () => {
  const dashboard = renderToStaticMarkup(createElement(Overview, {
    user: { id: 'one', name: 'Maria Santos', role: 'registrar' },
    years: [],
    yearsLoading: false,
    onSelectYear() {},
  }))
  const shortcuts = dashboard.match(/<nav[^>]+aria-label="Dashboard shortcuts">([^]*?)<\/nav>/)?.[1] ?? ''
  assert.match(shortcuts, /href="#\/promotion"[^]*>Promotion &amp; Sectioning<\/strong>/)
  assert.doesNotMatch(shortcuts, /My week|href="#\/calendar"/)
})

test('adviser class links round trip the year and section and reject invalid IDs', () => {
  const link = academicRecordLink('records', 4, 17)
  assert.equal(link, '#/records?year_id=4&section_id=17')
  assert.deepEqual(academicRecordSelection(link.split('?')[1]), { yearId: 4, sectionId: 17 })
  assert.deepEqual(academicRecordSelection('year_id=4&section_id=0'), { yearId: 4, sectionId: undefined })
  assert.deepEqual(academicRecordSelection('year_id=4e2&section_id=17'), { yearId: undefined, sectionId: undefined })
  assert.deepEqual(academicRecordSelection('section_id=17'), { yearId: undefined, sectionId: undefined })
})

test('adviser help links include promotion review and the personal planner', async (t) => {
  const signal = new AbortController().signal
  const forms = await answerSmartQuestion('How do I generate an SF10?', 'adviser', signal)
  assert.match(forms.text, /locked records from sections assigned to you/)
  assert.equal(forms.links[0].to, '#/forms')
  const monitoring = await answerSmartQuestion('How do I monitor student records?', 'adviser', signal)
  assert.equal(monitoring.links[0].to, '#/grades')
  const promotion = await answerSmartQuestion('How do I review promotion decisions?', 'adviser', signal)
  assert.match(promotion.text, /administrator locks grades/)
  assert.equal(promotion.links[0].to, '#/promotion')
  const calendar = await answerSmartQuestion('How do I use my calendar?', 'adviser', signal)
  assert.equal(calendar.links[0].to, '#/calendar')
  t.mock.method(globalThis, 'fetch', async url => {
    assert.equal(url, '/api/planner/overview')
    return Response.json({ tasks: [{ title: 'Review workbooks', due_date: null }] })
  })
  const tasks = await answerSmartQuestion('Show my upcoming tasks', 'adviser', signal)
  assert.equal(tasks.links[0].to, '#/tasks')
  assert.deepEqual(tasks.items, ['Review workbooks · No deadline'])
})
