// One coding link's panel (module ui_launch_nav row K3; user report 4: "type B is an entire pipeline, and I cannot see
// what the coder is doing"): the content of the run page's panel slot for `?link=<id>`, the region "Link <n> <tool>".
// A header (status, spend, the coder's model, the toolkit it authors into) and five tabs: "Brief" (what the holder's
// `author_chain` call filed for this link, read by `GET /api/runs/{id}/links/{link}/brief` from the holder's call row on
// the ledger, so a compacted session does not hide it), "Coder" (the coder's lines from
// `GET /api/runs/{id}/links/{link}/activity`: its text as markdown, each tool use collapsed under the tool's name with
// the result inside), "CI" (each submission's gate verdict and failing checks), "Review" (each co-lead verdict and
// its issues, and a button opening the co-lead's own session; a submission that will never be judged names why, the
// fold's `unjudged`, in CI and Review alike) and "Commit" (the sha). It takes no steer: the coder
// is driven by the pipeline, never by a message from the human.
import { ChevronRight, GitBranch, Navigation } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { errorText } from '@/api/client'
import { useLinkActivity, useLinkBrief } from '@/api/queries'
import { Cost } from '@/common/Cost'
import { withHarness } from '@/common/harness'
import { Segments } from '@/common/Segments'
import { StatusPill } from '@/common/StatusDot'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { cn } from '@/lib/utils'
import type { LinkEntry, LinkSubmission, LinkUpdate } from '@/types/api'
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

const BRIEF_FIELDS: [string, string][] = [
  ['science_context', 'Science context'], ['expected_behavior', 'Expected behaviour'], ['observed_issue', 'Observed issue'],
]

function Facts({ link }: { link: LinkUpdate }) {
  const rows: [string, string | null][] = [['Holder', link.holder], ['Tool', link.tool], ['Toolkit', link.toolkit], ['Coder', link.coder ? withHarness(link.coder, link.runtime) : null], ['Co-lead', link.colead]]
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

/** The link's brief: the item at `link.brief_index` of the `links` of the holder's `author_chain` call `link.call`,
 *  as the server reads it from that call's row on the ledger. */
function Brief({ runId, link }: { runId: string; link: LinkUpdate }) {
  const filed = useLinkBrief(runId, link.id)
  const brief = filed.data?.brief ?? null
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
          {filed.isPending
            ? 'Loading the brief…'
            : filed.isError
              ? `The brief could not be read: ${errorText(filed.error)}`
              : `No author_chain call of ${link.holder} names this link.`}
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
        <p className="text-[13px] text-muted-foreground">No coder output yet.</p>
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

/** What a submission without a verdict reads: why it will never be judged when the ledger says so, else `waiting`. */
const unverdicted = (s: LinkSubmission, waiting: string) => (s.unjudged ? `never judged: ${s.unjudged}` : waiting)

function CI({ link }: { link: LinkUpdate }) {
  if (link.submissions.length === 0) return <p className={note}>No submissions yet.</p>
  return (
    <ul className="h-full space-y-2 overflow-y-auto px-4 py-3">
      {link.submissions.map((s) => (
        <li key={s.n} className="rounded-lg border bg-card px-3 py-2 text-[12.5px]">
          <p>Submission {s.n} · <Verdict value={s.gate} pending={unverdicted(s, 'running')} /></p>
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
      {link.submissions.length === 0 && <p className="text-[13px] text-muted-foreground">No submissions yet.</p>}
      <ul className="space-y-2">
        {link.submissions.map((s) => (
          <li key={s.n} className="rounded-lg border bg-card px-3 py-2 text-[12.5px]">
            <p>Submission {s.n} · <Verdict value={s.review} pending={s.gate === 'rejected' ? 'not reviewed (the CI rejected it)' : unverdicted(s, 'not judged yet')} /></p>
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
          {[link.coder ? withHarness(link.coder, link.runtime) : null, link.toolkit].filter(Boolean).join(' · ')}
        </p>
      </div>
      <Tabs value={tab} onValueChange={(value) => setTab(value as Tab)} className="min-h-0 flex-1 gap-0">
        <TabsList variant="line" className="h-9 w-full shrink-0 justify-start rounded-none border-b px-2">
          {TABS.map(([value, title]) => <TabsTrigger key={value} value={value} className="flex-none px-2.5 text-[12.5px]">{title}</TabsTrigger>)}
        </TabsList>
        <TabsContent value="brief" className="min-h-0"><Brief runId={runId} link={link} /></TabsContent>
        <TabsContent value="coder" className="min-h-0"><Coder runId={runId} link={link} /></TabsContent>
        <TabsContent value="ci" className="min-h-0"><CI link={link} /></TabsContent>
        <TabsContent value="review" className="min-h-0"><Review link={link} onOpenUnit={onOpenUnit} /></TabsContent>
        <TabsContent value="commit" className="min-h-0"><Commit link={link} /></TabsContent>
      </Tabs>
    </div>
  )
}
