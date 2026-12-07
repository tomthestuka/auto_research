// Signed-out flag (row F): any 401 sets it; the app then shows the sign-in page.
import { create } from 'zustand'

export const useAuth = create<{ signedOut: boolean; setSignedOut(v: boolean): void }>((set) => ({
  signedOut: false,
  setSignedOut: (signedOut) => set({ signedOut }),
}))
