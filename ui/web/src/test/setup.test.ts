// The setup's own contract: what one test leaves in the browser's storage, the next does not see.
// the key as react-resizable-panels' useDefaultLayout writes it: its own prefix, our id, the panel ids
const KEY = 'react-resizable-panels:auto_research.split.run:map:panel'

test('a test saves a panel layout', () => {
  window.localStorage.setItem(KEY, '{"map":58,"panel":42}')
  expect(window.localStorage.getItem(KEY)).not.toBeNull()
})

test('the next test finds no saved panel layout', () => {
  expect(window.localStorage.getItem(KEY)).toBeNull()
})
