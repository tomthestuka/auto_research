// The one place an agent's or coder's harness (the agent runtime its model runs in) joins the string it belongs to
// ("analyst/m · claude-agent-sdk"). A run that recorded no harness shows the text alone, never a filler.
export function withHarness(text: string | null | undefined, harness: string | null | undefined): string {
  return [text, harness].filter(Boolean).join(' · ')
}
