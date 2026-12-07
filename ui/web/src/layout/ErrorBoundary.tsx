// A page that throws while drawing shows the error, never a blank screen (F6). It resets on navigation.
import { Component, type ReactNode } from 'react'
import { useLocation } from 'react-router'
import { errorText } from '@/api/client'

class Boundary extends Component<{ children?: ReactNode }, { error: unknown }> {
  state = { error: undefined as unknown }
  static getDerivedStateFromError(error: unknown) {
    return { error }
  }
  render() {
    if (this.state.error === undefined) return this.props.children
    return (
      <div role="alert" className="m-6 rounded-md border border-destructive p-4 text-sm">
        <p className="font-medium text-destructive">This page failed to draw.</p>
        <p className="mt-1 text-muted-foreground">{errorText(this.state.error)}</p>
      </div>
    )
  }
}

export function ErrorBoundary({ children }: { children?: ReactNode }) {
  const location = useLocation()
  return <Boundary key={location.pathname}>{children}</Boundary>
}
