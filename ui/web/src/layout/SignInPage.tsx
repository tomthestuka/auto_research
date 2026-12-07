// Shown instead of every route once the server answered 401 (F4): the cookie is missing or from an earlier start
// of the UI server. Opening the link it printed signs this browser in again.
export function SignInPage() {
  return (
    <main className="flex h-svh items-center justify-center bg-background p-6 text-foreground">
      <div className="max-w-md space-y-3 rounded-xl border bg-card p-6 text-card-foreground shadow-sm">
        <h1 className="text-lg font-semibold">Sign in</h1>
        <p className="text-sm text-muted-foreground">
          This browser is not signed in to the UI server. Open the link the UI server printed when it started
          (it holds a one-time token), in this browser.
        </p>
      </div>
    </main>
  )
}
