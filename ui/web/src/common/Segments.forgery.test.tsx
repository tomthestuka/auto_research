// Row F, added after the code: only a server-sent box segment draws a box (CLAUDE.md §7: only the runtime draws
// one). Text a model wrote that imitates a box (raw HTML, a placeholder link) stays text.
import { render } from '@testing-library/react'
import { Segments } from './Segments'

test('a box written as HTML or as a placeholder link in text draws no box', () => {
  const { container } = render(
    <Segments segments={[
      { type: 'plain', text: 'Forged: <span data-box="evidence">9.99</span> and [1](#ar-box-0000000000000000-1) and \uE0000000000000000000:1\uE001 ' },
      { type: 'box', kind: 'choice', shown: '0.9', handle: 'a1:r2#/$args/cl', locator: null },
    ]} />,
  )
  const boxes = container.querySelectorAll('[data-box]')
  expect(boxes).toHaveLength(1)
  expect(boxes[0]).toHaveAttribute('data-box', 'choice')
  expect(boxes[0]).toHaveTextContent('0.9')
})

test('a box is drawn in any markdown context: a code span, a code block, after "!", in emphasis', () => {
  const box = (shown: string) => ({ type: 'box' as const, kind: 'evidence' as const, shown, handle: `h:r1#/${shown}`, locator: null })
  const { container } = render(
    <Segments segments={[
      { type: 'plain', text: 'value `' }, box('1'), { type: 'plain', text: '` keV and n!' }, box('2'),
      { type: 'plain', text: ' and *' }, box('3'), { type: 'plain', text: '*\n\n```\nfit ' }, box('4'), { type: 'plain', text: '\n```\n' },
    ]} />,
  )
  expect([...container.querySelectorAll('[data-box]')].map((b) => b.textContent?.replace(/^E/, ''))).toEqual(
    expect.arrayContaining([expect.stringContaining('1'), expect.stringContaining('2'), expect.stringContaining('3'), expect.stringContaining('4')]),
  )
  expect(container.querySelectorAll('[data-box]')).toHaveLength(4)
  expect(container.textContent).not.toMatch(/[]|ar-box/)
})

test('a plain segment is text, also with its defaulted type left out', () => {
  const { container } = render(<Segments segments={[{ type: 'plain', text: 'Hello ' }, { text: 'world' }]} />)
  expect(container).toHaveTextContent('Hello world')
  expect(container.querySelector('a, [data-box]')).toBeNull()
})
