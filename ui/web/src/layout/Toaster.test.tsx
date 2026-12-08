// Row E3b D1: the app's notices at top-centre (the mockup's bottom-left covered the overseer card and the legend).
import { act, waitFor } from '@testing-library/react'
import { renderAt } from '@/test/render'
import { xtest } from '@/test/xfail'

describe('row E3b — notices', () => {
  xtest('D1 a toast shown in the app renders at top-centre (row E3b)', async () => {
    renderAt('/new')
    const { toast } = await import('sonner')
    act(() => { toast('hello there') })
    await waitFor(() => {
      const toaster = document.querySelector('[data-sonner-toaster]')
      expect(toaster).toHaveAttribute('data-y-position', 'top')
      expect(toaster).toHaveAttribute('data-x-position', 'center')
    })
  })
})
