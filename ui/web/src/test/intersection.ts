// jsdom has no layout, so no IntersectionObserver. The stub records what each live observer watches and reports
// nothing on its own; a test says what is in view (`setInView`, inside `act`), and every watched target's observer
// hears it, as a browser's would after a scroll (module ui_dock: the dock's jump chip).
type Watch = { observer: IntersectionObserverStub; target: Element }
const watching = new Set<Watch>()

export class IntersectionObserverStub {
  readonly root = null
  readonly rootMargin = '0px'
  readonly thresholds = [0]
  constructor(private readonly callback: IntersectionObserverCallback) {}
  observe(target: Element) {
    watching.add({ observer: this, target })
  }
  unobserve(target: Element) {
    for (const w of watching) if (w.observer === this && w.target === target) watching.delete(w)
  }
  disconnect() {
    for (const w of watching) if (w.observer === this) watching.delete(w)
  }
  takeRecords(): IntersectionObserverEntry[] {
    return []
  }
  hear(target: Element, visible: boolean) {
    const entry = { target, isIntersecting: visible, intersectionRatio: visible ? 1 : 0 } as unknown as IntersectionObserverEntry
    this.callback([entry], this as unknown as IntersectionObserver)
  }
}

/** The elements some live observer watches now. */
export function observed(): Element[] {
  return [...watching].map((w) => w.target)
}

/** Every watched element scrolled into (`true`) or out of view; call it inside `act`. */
export function setInView(visible: boolean): void {
  for (const w of [...watching]) w.observer.hear(w.target, visible)
}

export function resetIntersections(): void {
  watching.clear()
}
