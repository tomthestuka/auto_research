// Row F, added after the code (review finding 6): a refused body (422) reads as its problems, not its status.
import { ApiError, errorText } from './client'

test('a Problems body reads as its paths and messages', () => {
  const error = new ApiError(422, { problems: [{ path: '/text', message: 'empty' }, { path: '/to', message: 'unknown unit' }] }, 'x')
  expect(errorText(error)).toBe('/text: empty; /to: unknown unit')
})

test("FastAPI's validation list reads as its messages", () => {
  expect(errorText(new ApiError(422, { detail: [{ msg: 'field required', loc: ['body', 'text'] }] }, 'x'))).toBe('field required')
})
