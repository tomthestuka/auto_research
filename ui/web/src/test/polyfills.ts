// Loaded before setup.ts (MSW's sse() needs a global EventSource at import).
import { EventSource } from 'eventsource'
import { IntersectionObserverStub } from './intersection'

// jsdom has no EventSource; the app uses the global one (a browser's), so the polyfill stands in for it.
globalThis.EventSource = EventSource as unknown as typeof globalThis.EventSource

// React Flow measures nodes; jsdom has no layout (React Flow's documented jsdom setup).
class ResizeObserverStub {
  constructor(private cb: ResizeObserverCallback) {}
  observe(target: Element) {
    const box = [{ inlineSize: 160, blockSize: 60 }] // react-resizable-panels reads the boxes, React Flow the rect
    this.cb([{ target, contentRect: { width: 160, height: 60 }, borderBoxSize: box, contentBoxSize: box } as unknown as ResizeObserverEntry], this as never)
  }
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver
class DOMMatrixReadOnlyStub {
  m22: number
  constructor(transform?: string) {
    const scale = transform?.match(/scale\(([1-9.]+)\)/)?.[1]
    this.m22 = scale !== undefined ? +scale : 1
  }
}
globalThis.DOMMatrixReadOnly = DOMMatrixReadOnlyStub as unknown as typeof DOMMatrixReadOnly
Object.defineProperties(HTMLElement.prototype, {
  offsetHeight: { get() { return 60 } },
  offsetWidth: { get() { return 160 } },
})
;(SVGElement.prototype as unknown as { getBBox(): object }).getBBox = () => ({ x: 0, y: 0, width: 0, height: 0 })


// Radix (Select, menus) calls pointer capture and scrollIntoView, which jsdom lacks.
Element.prototype.hasPointerCapture ??= () => false
Element.prototype.releasePointerCapture ??= () => {}
Element.prototype.scrollIntoView ??= () => {}

// jsdom has no IntersectionObserver: the stub reports only what a test says is in view (./intersection.ts).
globalThis.IntersectionObserver = IntersectionObserverStub as unknown as typeof IntersectionObserver

// jsdom has no matchMedia (shadcn's sidebar and the theme read it): no query matches unless a test sets its own.
window.matchMedia ??= ((query: string) => ({
  matches: false, media: query, onchange: null, addEventListener() {}, removeEventListener() {},
  addListener() {}, removeListener() {}, dispatchEvent: () => false,
})) as unknown as typeof window.matchMedia

// user-event's pointer events carry no `view` (it defines the property itself, as a getter answering null), and
// d3-zoom (React Flow's pane) reads `event.view.document` on a mousedown (module ui_launch_nav row N2: a click on
// the empty pane); a browser's events always carry their window.
const define = Object.defineProperty
Object.defineProperty = ((target: object, key: PropertyKey, descriptor: PropertyDescriptor & ThisType<unknown>) =>
  key === 'view' && target instanceof UIEvent && descriptor.get
    ? define(target, key, { ...descriptor, get: () => descriptor.get?.call(target) ?? window })
    : define(target, key, descriptor)) as typeof Object.defineProperty

// jsdom has no layout: every rect is empty, so a pointer event (user-event gives no coordinates) lands on every
// resize handle's hit area, and react-resizable-panels starts a drag on it and cancels the press (module
// ui_launch_nav row P1). A handle is drawn out of every pointer's reach.
const rect = Element.prototype.getBoundingClientRect
Element.prototype.getBoundingClientRect = function (this: Element) {
  return this.hasAttribute('data-separator') ? new DOMRect(-1e6, -1e6, 1, 1) : rect.call(this)
}
