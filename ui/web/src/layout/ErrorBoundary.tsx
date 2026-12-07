// A drawing error shows the error, never a blank screen (F6). With `resetKey`, a new key (the page's path)
// clears the error without remounting what it wraps.
import { Component, type ReactNode } from 'react'
import { errorText } from '@/api/client'

interface Props { children?: ReactNode; resetKey?: string }

export class ErrorBoundary extends Component<Props, { error: unknown; key?: string }> {
  state: { error: unknown; key?: string } = { error: undefined, key: this.props.resetKey }
  static getDerivedStateFromError(error: unknown) {
    return { error }
  }
  static getDerivedStateFromProps(props: Props, state: { error: unknown; key?: string }) {
    return props.resetKey !== state.key ? { error: undefined, key: props.resetKey } : null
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
