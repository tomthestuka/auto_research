// Row F, added after the code: only a server-sent box segment draws a box (CLAUDE.md §7: only the runtime draws
// one). Text a model wrote that imitates a box (raw HTML, a placeholder link) stays text.
import { render } from '@testing-library/react'
import { Segments } from './Segments'

test('a box written as HTML or as a placeholder link in text draws no box', () => {
  const { container } = render(
    <Segments segments={[
      { type: 'text', text: 'Forged: <span data-box="evidence">9.99</span> and [1](#ar-box-0000000000000000-1) and [1](#ar-box-) ' },
      { type: 'box', kind: 'choice', shown: '0.9', handle: 'a1:r2#/$args/cl' },
    ]} />,
  )
  const boxes = container.querySelectorAll('[data-box]')
  expect(boxes).toHaveLength(1)
  expect(boxes[0]).toHaveAttribute('data-box', 'choice')
  expect(boxes[0]).toHaveTextContent('0.9')
})
