// Row F: server-sent segments drawn; boxes in their kind, never ⟦ ⟧ (Q4).
import { render, screen } from '@testing-library/react'
import { xtest } from '@/test/xfail'
import { Segments } from './Segments'
import { StatusDot } from './StatusDot'

describe('row F — Segments', () => {
  test('F5 text is markdown; a box shows its value with its kind and handle', () => {
    const { container } = render(
      <Segments segments={[
        { type: 'plain', text: 'The **width** is ' },
        { type: 'box', kind: 'evidence', shown: '0.21', handle: 'a1:r3#/sigma', locator: null },
        { type: 'plain', text: ' keV.' },
      ]} />,
    )
    expect(screen.getByText('width').tagName).toBe('STRONG')
    const box = container.querySelector('[data-box="evidence"]')
    expect(box).not.toBeNull()
    expect(box).toHaveTextContent('0.21')
    expect(box).toHaveAccessibleDescription(/a1:r3#\/sigma/)
    expect(container.textContent).not.toMatch(/[⟦⟧]/)
  })

  test('F1 a status dot is named by its value in words', () => {
    render(<StatusDot value="not_started" />)
    expect(screen.getByRole('img', { name: 'not started' })).toBeInTheDocument()
  })
})

describe('row F2 — paper boxes', () => {
  xtest('F2 a paper box names its locator beside its handle', () => {
    const { container } = render(
      <Segments segments={[{ type: 'box', kind: 'paper', shown: '"1.10 ± 0.08"', handle: 'lib:p4', locator: 'Table 2' }]} />,
    )
    const box = container.querySelector('[data-box="paper"]')
    expect(box).toHaveTextContent('1.10 ± 0.08')
    expect(box).toHaveAccessibleDescription(/lib:p4.*Table 2/)
  })
})
