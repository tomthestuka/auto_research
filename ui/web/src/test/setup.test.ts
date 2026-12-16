// The setup's own contract: what one test leaves in the browser's storage, the next does not see.
const KEY = 'auto_research.split.run'

test('a test saves a panel layout', () => {
  window.localStorage.setItem(KEY, '{"map":58,"panel":42}')
  expect(window.localStorage.getItem(KEY)).not.toBeNull()
})

test('the next test finds no saved panel layout', () => {
  expect(window.localStorage.getItem(KEY)).toBeNull()
})
