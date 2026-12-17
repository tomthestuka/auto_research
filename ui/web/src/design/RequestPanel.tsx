// What the run is asked and how the human is reached (the mockup's request panel, hand-built; main's ruling Q-b):
// the request is typed from the generated `ResearchRequest` through `toRequest`, so a contract change breaks tsc.
import { useId, type ReactNode } from 'react'
import { useChannels } from '@/api/queries'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import type { TopologyCaps } from '@/types/api'
import { useDesign } from './store'

/** How each channel the server may list is said here; a name not listed is shown as it is. */
const CHANNEL_WORDS: Record<string, { label: string; hint: string }> = {
  ui: { label: 'This page', hint: 'Questions and reports arrive here; you answer here.' },
  telegram: { label: 'Telegram and this page', hint: 'Both see every message; the first answer counts.' },
  cli: { label: 'Terminal and this page', hint: 'The launching terminal also prompts you.' },
  none: { label: 'Unattended', hint: 'Nobody answers: questions time out and the reviewer decides; commands still work here.' },
}
const channelLabel = (name: string) => CHANNEL_WORDS[name]?.label ?? name

const CAPS: [keyof TopologyCaps, string][] = [
  ['max_agents', 'Agents'],
  ['max_depth', 'Depth'],
  ['max_briefs', 'Briefs per child'],
]

function Field({ label, hint, htmlFor, children }: { label: string; hint?: string; htmlFor?: string; children: ReactNode }) {
  return (
    <div className="space-y-1.5">
      <Label htmlFor={htmlFor} className="text-[13px]">{label}</Label>
      {children}
      {hint && <p className="text-[11.5px] leading-snug text-muted-foreground">{hint}</p>}
    </div>
  )
}

export function RequestPanel() {
  const id = useId()
  const request = useDesign((s) => s.request)
  const setRequest = useDesign((s) => s.setRequest)
  const channel = useDesign((s) => s.channel)
  const setChannel = useDesign((s) => s.setChannel)
  const caps = useDesign((s) => s.topology?.caps)
  const editTopology = useDesign((s) => s.editTopology)
  const channels = useChannels()
  const listed = channels.data ?? []
  // the chosen channel is offered even before (or without) the server's list
  const options = listed.some((c) => c.name === channel) ? listed : [{ name: channel, available: true, why: null }, ...listed]

  return (
    <div className="space-y-5">
      <Field label="Question" htmlFor={`${id}-q`}>
        <Textarea
          id={`${id}-q`}
          value={request.question}
          onChange={(e) => setRequest({ question: e.target.value })}
          placeholder="Ask a research question."
          className="min-h-28 resize-none text-[14px] leading-relaxed"
        />
      </Field>
      <Field label="Context" hint="What the team should know: data you trust, earlier results, why you ask." htmlFor={`${id}-ctx`}>
        <Textarea id={`${id}-ctx`} value={request.context} onChange={(e) => setRequest({ context: e.target.value })} placeholder="Optional" className="min-h-16 resize-none" />
      </Field>
      <Field label="Constraints" hint="One per line: observations to use or avoid, a budget, a deadline." htmlFor={`${id}-cons`}>
        <Textarea id={`${id}-cons`} value={request.constraints} onChange={(e) => setRequest({ constraints: e.target.value })} placeholder="Optional" className="min-h-16 resize-none" />
      </Field>
      <Field label="Human channel" hint={CHANNEL_WORDS[channel]?.hint} htmlFor={`${id}-ch`}>
        <Select value={channel} onValueChange={setChannel}>
          <SelectTrigger id={`${id}-ch`} className="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {options.map((c) => (
              <SelectItem key={c.name} value={c.name} disabled={!c.available}>
                <span className="flex flex-col items-start">
                  <span>{channelLabel(c.name)}</span>
                  {!c.available && c.why && <span className="text-[11px] text-muted-foreground">{c.why}</span>}
                </span>
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {channels.isError && <p className="text-[11.5px] text-destructive">Could not load the channels. Answers go through this page.</p>}
      </Field>
      <div className="space-y-1.5">
        <p className="text-[13px] font-medium">Caps</p>
        <div className="grid grid-cols-3 gap-2">
          {CAPS.map(([key, label]) => (
            <div key={key} className="space-y-1">
              <Input
                id={`${id}-${key}`}
                type="number"
                min={key === 'max_depth' ? 0 : 1}
                step={1}
                value={caps?.[key] ?? ''}
                placeholder="the run's"
                onChange={(e) => {
                  const value = e.target.value === '' ? null : Number(e.target.value)
                  editTopology((t) => ({ ...t, caps: { ...t.caps, [key]: value } }))
                }}
                className="h-8 tabular-nums"
              />
              <Label htmlFor={`${id}-${key}`} className="text-[11px] font-normal text-muted-foreground">{label}</Label>
            </div>
          ))}
        </div>
        <p className="text-[11.5px] leading-snug text-muted-foreground">Leave empty for the run's limit. A team can only lower it.</p>
      </div>
    </div>
  )
}
