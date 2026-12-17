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
const { filterStaffDirectory } = await vite.ssrLoadModule('/src/staffDirectory.ts')
const { academicRecordLink, academicRecordSelection } = await vite.ssrLoadModule('/src/academicNavigation.ts')
const { Overview } = await vite.ssrLoadModule('/src/Overview.tsx')

function tabs(role, view) {
  const sidebar = renderToStaticMarkup(createElement(StaffNavigation, { role, view, onNavigate() {} }))
  return [...sidebar.matchAll(/href="#\/([^"]+)"/g)].map(([, view]) => view)
}

test('advisers see only their four modules and restricted deep links fall back to their masterlist', () => {
  assert.deepEqual(tabs('adviser', 'monitoring'), ['records', 'grades', 'forms', 'monitoring'])
  assert.equal(accessibleStaffView('monitoring', 'adviser'), 'monitoring')
  for (const view of ['setup', 'advisers', 'promotion', 'releases', 'audit', 'calendar', 'tasks']) {
    assert.equal(accessibleStaffView(view, 'adviser'), 'records')
    assert.equal(accessibleStaffView(view, 'registrar'), view)
  }
  assert.deepEqual(tabs('registrar', 'setup'), [
    'overview', 'releases', 'audit', 'setup', 'advisers', 'records', 'promotion', 'grades', 'forms', 'calendar', 'tasks',
  ])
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

test('adviser dashboard shows the selected academic year and opens records for that year', () => {
  const year = { id: 2, name: '2025–2026', active: false, start_year: 2025 }
  const dashboard = renderToStaticMarkup(createElement(Overview, {
    user: { id: 'one', name: 'Maria Santos', role: 'adviser' },
    year,
    years: [{ id: 3, name: '2026–2027', active: true, start_year: 2026 }, year],
    yearsLoading: false,
    onSelectYear() {},
  }))
  assert.match(dashboard, /Academic year/)
  assert.match(dashboard, /Classes assigned to you in 2025–2026/)
  for (const view of ['records', 'forms', 'monitoring']) {
    assert.ok(dashboard.includes(`href="#/${view}?year_id=2"`))
  }
  assert.doesNotMatch(dashboard, /Manage this school year|href="#\/setup"/)
})

test('adviser class links round trip the year and section and reject invalid IDs', () => {
  const link = academicRecordLink('records', 4, 17)
  assert.equal(link, '#/records?year_id=4&section_id=17')
  assert.deepEqual(academicRecordSelection(link.split('?')[1]), { yearId: 4, sectionId: 17 })
  assert.deepEqual(academicRecordSelection('year_id=4&section_id=0'), { yearId: 4, sectionId: undefined })
  assert.deepEqual(academicRecordSelection('year_id=4e2&section_id=17'), { yearId: undefined, sectionId: undefined })
  assert.deepEqual(academicRecordSelection('section_id=17'), { yearId: undefined, sectionId: undefined })
})

test('adviser help links stay within the adviser workspace', async () => {
  const signal = new AbortController().signal
  const forms = await answerSmartQuestion('How do I generate an SF10?', 'adviser', signal)
  assert.match(forms.text, /locked records from sections assigned to you/)
  assert.equal(forms.links[0].to, '#/forms')
  const monitoring = await answerSmartQuestion('How do I monitor student records?', 'adviser', signal)
  assert.equal(monitoring.links[0].to, '#/monitoring')
  const tasks = await answerSmartQuestion('Show my upcoming tasks', 'adviser', signal)
  assert.equal(tasks.links, undefined)
})
