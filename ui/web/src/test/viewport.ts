// matchMedia for a viewport `width` pixels wide whose change listeners `resize` calls (moved here from
// map/CanvasReview.test.tsx for module ui_launch_nav, one scaffold). The setup restores jsdom's default after each test.
import { act } from '@testing-library/react'

const jsdomDefault = window.matchMedia

export function viewport(width: number) {
  const listeners = new Set<() => void>()
  let current = width
  window.matchMedia = ((query: string) => {
    const min = /min-width:\s*(\d+)px/.exec(query)
    return {
      get matches() { return min ? current >= +min[1] : true },
      media: query, onchange: null,
      addEventListener: (_: string, cb: () => void) => listeners.add(cb),
      removeEventListener: (_: string, cb: () => void) => listeners.delete(cb),
      addListener: (cb: () => void) => listeners.add(cb), removeListener: (cb: () => void) => listeners.delete(cb),
      dispatchEvent: () => false,
    }
  }) as unknown as typeof window.matchMedia
  return { resize(to: number) { current = to; act(() => listeners.forEach((cb) => cb())) } }
}

export function resetViewport(): void {
  window.matchMedia = jsdomDefault
}
