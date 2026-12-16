// One coding link's panel (module ui_launch_nav row K3; user report 4: "type B is an entire pipeline, and I cannot see
// what the coder is doing"): the content of the run page's panel slot for `?link=<id>`, the region "Link <n> <tool>".
// A header (status, spend, the coder's model, the toolkit it authors into) and five tabs: "Brief" (what the holder's
// `author_chain` call filed for this link, read from the holder's own session), "Coder" (the coder's lines from
// `GET /api/runs/{id}/links/{link}/activity`: its text as markdown, each tool use collapsed under the tool's name with
// the result inside), "CI" (each submission's gate verdict and failing checks), "Review" (each co-lead verdict and
// its issues, and a button opening the co-lead's own session) and "Commit" (the sha). It takes no steer: the coder
// is driven by the pipeline, never by a message from the human.
import { ChevronRight, GitBranch, Navigation } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { errorText } from '@/api/client'
import { useLinkActivity, useSession } from '@/api/queries'
import { Cost } from '@/common/Cost'
import { Segments } from '@/common/Segments'
import { StatusPill } from '@/common/StatusDot'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { cn } from '@/lib/utils'
import type { LinkEntry, LinkUpdate, UnitSession } from '@/types/api'
import { linkLabel, LINK_COLOUR } from './RunMap'

/** The region's name: "Link <n> <tool>". */
export const linkPanelLabel = (link: LinkUpdate) => `Link ${link.number ?? '…'} ${link.tool ?? '…'}`

const pre = 'overflow-x-auto rounded-md bg-muted/60 p-2 font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap break-all'
const chevron = 'size-3.5 shrink-0 text-muted-foreground transition-transform group-data-[state=open]/row:rotate-90'
const note = 'px-4 py-3 text-[13px] text-muted-foreground'

function Label({ children }: { children: ReactNode }) {
  return <p className="mb-1 text-[10.5px] font-medium tracking-wide text-muted-foreground uppercase">{children}</p>
}

// ---------- Brief ----------

/** The link's brief: the item of the holder's `author_chain` call (its `links` list) that names this link's tool, the
 *  latest such call when a tool was briefed twice. Null when the session holds none (not read yet, or no call). */
export function briefOf(session: UnitSession | undefined, link: LinkUpdate): Record<string, unknown> | null {
  if (!link.tool) return null
  let found: Record<string, unknown> | null = null
  for (const turn of session?.turns ?? []) {
    for (const entry of turn.entries ?? []) {
      if (entry.kind !== 'tool_call' || entry.name?.split('.').at(-1) !== 'author_chain') continue
      const items = entry.arguments?.links
      if (!Array.isArray(items)) continue
      for (const item of items) {
        if (item && typeof item === 'object' && (item as { proposed_tool_name?: unknown }).proposed_tool_name === link.tool) {
          found = item as Record<string, unknown>
        }
      }
    }
  }
  return found
}

const BRIEF_FIELDS: [string, string][] = [
  ['science_context', 'Science context'], ['expected_behavior', 'Expected behaviour'], ['observed_issue', 'Observed issue'],
]

function Facts({ link }: { link: LinkUpdate }) {
  const rows: [string, string | null][] = [['Holder', link.holder], ['Tool', link.tool], ['Toolkit', link.toolkit], ['Coder', link.coder], ['Co-lead', link.colead]]
  return (
    <dl>
      {rows.filter(([, value]) => value).map(([name, value]) => (
        <div key={name} className="grid grid-cols-[6.5rem_1fr] gap-2 py-1">
          <dt className="text-[11.5px] text-muted-foreground">{name}</dt>
          <dd className="min-w-0 font-mono text-[12px] font-medium break-all">{value}</dd>
        </div>
      ))}
    </dl>
  )
}

function Brief({ link, holder }: { link: LinkUpdate; holder: ReturnType<typeof useSession> }) {
  const brief = briefOf(holder.data, link)
  return (
    <div className="h-full space-y-3 overflow-y-auto px-4 py-3">
      {brief ? (
        BRIEF_FIELDS.filter(([key]) => typeof brief[key] === 'string' && brief[key]).map(([key, title]) => (
          <div key={key}>
            <Label>{title}</Label>
            <Segments segments={[{ text: brief[key] as string }]} className="[overflow-wrap:anywhere]" />
          </div>
        ))
      ) : (
        <p className="text-[13px] text-muted-foreground">
          {holder.isPending
            ? `Loading ${link.holder}'s session…`
            : holder.isError
              ? `${link.holder}'s session could not be read: ${errorText(holder.error)}`
              : `${link.holder}'s author_chain call for this link is not in its session; the link line holds only this.`}
        </p>
      )}
      {!brief && <Facts link={link} />}
    </div>
  )
}

// ---------- Coder ----------

function ToolUse({ entry }: { entry: LinkEntry }) {
  const failed = entry.is_error === true
  return (
    <Collapsible className={cn('group/row rounded-lg border bg-card', failed && 'border-destructive/50')}>
      <CollapsibleTrigger className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring/50">
        <ChevronRight aria-hidden="true" className={chevron} />
        <Navigation aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="truncate font-mono text-[12px]">{entry.tool ?? '(unnamed tool)'}</span>
        {failed && <span className="ml-auto shrink-0 text-[10.5px] font-medium text-destructive">failed</span>}
        {entry.result == null && <span className="ml-auto shrink-0 text-[10.5px] text-muted-foreground">no result yet</span>}
      </CollapsibleTrigger>
      <CollapsibleContent className="space-y-2 border-t px-3 py-2.5">
        {entry.input != null && (
          <div>
            <Label>Input</Label>
            <pre className={pre}>{entry.input}</pre>
          </div>
        )}
        <div>
          <Label>{failed ? 'Error' : 'Result'}</Label>
          {entry.result != null
            ? <pre className={cn(pre, 'max-h-64 overflow-auto', failed && 'text-destructive')}>{entry.result}</pre>
            : <p className="text-[12px] text-muted-foreground">No result recorded for this call.</p>}
        </div>
      </CollapsibleContent>
    </Collapsible>
  )
}

function Coder({ runId, link }: { runId: string; link: LinkUpdate }) {
  const activity = useLinkActivity(runId, link.id)
  const entries = activity.data?.entries ?? []
  return (
    <div className="h-full space-y-3 overflow-y-auto px-4 py-3">
      {activity.isPending && <p className="text-[13px] text-muted-foreground">Loading the coder's lines…</p>}
      {activity.isError && <p role="alert" className="text-[13px] text-destructive">{errorText(activity.error)}</p>}
      {activity.isSuccess && entries.length === 0 && (
        <p className="text-[13px] text-muted-foreground">The coder has written nothing yet. Its lines appear here as it works.</p>
      )}
      {entries.map((entry) => entry.kind === 'tool'
        ? <ToolUse key={entry.seq} entry={entry} />
        : <Segments key={entry.seq} segments={[{ text: entry.text ?? '' }]} className="[overflow-wrap:anywhere]" />)}
    </div>
  )
}

// ---------- CI, Review, Commit ----------

const VERDICT = { passed: 'text-status-filed-fg', approved: 'text-status-filed-fg', rejected: 'text-destructive' } as const

function Verdict({ value, pending }: { value: 'passed' | 'rejected' | 'approved' | null; pending: string }) {
  return value
    ? <span className={cn('font-medium', VERDICT[value])}>{value}</span>
    : <span className="text-muted-foreground">{pending}</span>
}

function CI({ link }: { link: LinkUpdate }) {
  if (link.submissions.length === 0) return <p className={note}>No submission yet: the CI pipeline runs when the coder submits.</p>
  return (
    <ul className="h-full space-y-2 overflow-y-auto px-4 py-3">
      {link.submissions.map((s) => (
        <li key={s.n} className="rounded-lg border bg-card px-3 py-2 text-[12.5px]">
          <p>Submission {s.n} · <Verdict value={s.gate} pending="running" /></p>
          {s.failing.length > 0 && (
            <p className="mt-1 text-muted-foreground">Failing: <span className="font-mono text-foreground">{s.failing.join(', ')}</span></p>
          )}
        </li>
      ))}
    </ul>
  )
}

function Review({ link, onOpenUnit }: { link: LinkUpdate; onOpenUnit(instance: string): void }) {
  return (
    <div className="h-full space-y-2 overflow-y-auto px-4 py-3">
      {link.colead && (
        <Button variant="outline" size="sm" className="h-7 px-2.5 text-[12px]" onClick={() => onOpenUnit(link.colead as string)}>
          <GitBranch aria-hidden="true" /> Open {link.colead}
        </Button>
      )}
      {link.submissions.length === 0 && <p className="text-[13px] text-muted-foreground">No submission yet: the co-lead reviews each one the CI passes.</p>}
      <ul className="space-y-2">
        {link.submissions.map((s) => (
          <li key={s.n} className="rounded-lg border bg-card px-3 py-2 text-[12.5px]">
            <p>Submission {s.n} · <Verdict value={s.review} pending={s.gate === 'rejected' ? 'not reviewed (the CI rejected it)' : 'not judged yet'} /></p>
            {s.issues.length > 0 && (
              <ul className="mt-1 list-disc space-y-0.5 pl-4 text-muted-foreground">
                {s.issues.map((issue, i) => <li key={i} className="[overflow-wrap:anywhere]">{issue}</li>)}
              </ul>
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}

function Commit({ link }: { link: LinkUpdate }) {
  return (
    <div className="px-4 py-3 text-[13px]">
      {link.commit
        ? <p>Committed <span className="font-mono">{link.commit}</span></p>
        : <p className="text-muted-foreground">No commit: the co-lead has not approved a submission{link.status === 'closed' || link.status === 'failed' || link.status === 'stopped' ? ` (the link is ${link.status})` : ' yet'}.</p>}
    </div>
  )
}

// ---------- the panel ----------

type Tab = 'brief' | 'coder' | 'ci' | 'review' | 'commit'
const TABS: [Tab, string][] = [['brief', 'Brief'], ['coder', 'Coder'], ['ci', 'CI'], ['review', 'Review'], ['commit', 'Commit']]

export function LinkPanel({ runId, link, running, onOpenUnit }: {
  runId: string
  link: LinkUpdate
  running: boolean
  /** Opens a unit's own session (the co-lead's). */
  onOpenUnit(instance: string): void
}) {
  const holder = useSession(runId, link.holder)
  const [tab, setTab] = useState<Tab>('brief')
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="shrink-0 border-b px-4 pt-3 pb-2.5">
        <div className="flex items-center gap-2">
          <h2 className="min-w-0 truncate text-[15px] font-semibold">{linkLabel(link)}</h2>
          <StatusPill value={LINK_COLOUR[link.status]} live={running}>
            <span className="inline-block first-letter:uppercase">{link.status}</span>
          </StatusPill>
          {link.cost_usd != null && <Cost usd={link.cost_usd} className="ml-auto shrink-0 font-mono text-[13px] font-medium" />}
        </div>
        <p className="mt-1 truncate font-mono text-[11.5px] text-muted-foreground" title="Coder and toolkit">
          {[link.coder, link.toolkit].filter(Boolean).join(' · ')}
        </p>
      </div>
      <Tabs value={tab} onValueChange={(value) => setTab(value as Tab)} className="min-h-0 flex-1 gap-0">
        <TabsList variant="line" className="h-9 w-full shrink-0 justify-start rounded-none border-b px-2">
          {TABS.map(([value, title]) => <TabsTrigger key={value} value={value} className="flex-none px-2.5 text-[12.5px]">{title}</TabsTrigger>)}
        </TabsList>
        <TabsContent value="brief" className="min-h-0"><Brief link={link} holder={holder} /></TabsContent>
        <TabsContent value="coder" className="min-h-0"><Coder runId={runId} link={link} /></TabsContent>
        <TabsContent value="ci" className="min-h-0"><CI link={link} /></TabsContent>
        <TabsContent value="review" className="min-h-0"><Review link={link} onOpenUnit={onOpenUnit} /></TabsContent>
        <TabsContent value="commit" className="min-h-0"><Commit link={link} /></TabsContent>
      </Tabs>
    </div>
  )
}
