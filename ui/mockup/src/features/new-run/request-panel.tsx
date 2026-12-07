import { useStore } from "@/data/store";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import type { Channel } from "@/data/types";

const CHANNELS: { value: Channel; label: string; hint: string }[] = [
  { value: "ui", label: "This page", hint: "Questions and reports arrive here; you answer here." },
  { value: "telegram", label: "Telegram and this page", hint: "Both see every message; the first answer wins, a page answer is echoed to Telegram." },
  { value: "cli", label: "Terminal and this page", hint: "The launching terminal also prompts you." },
  { value: "unattended", label: "Unattended", hint: "Nobody answers: questions time out and the reviewer decides; commands still work here." },
];

function Field({ label, hint, children, htmlFor }: { label: string; hint?: string; children: React.ReactNode; htmlFor?: string }) {
  return (
    <div className="space-y-1.5">
      <Label htmlFor={htmlFor} className="text-[13px]">
        {label}
      </Label>
      {children}
      {hint && <p className="text-[11.5px] leading-snug text-muted-foreground">{hint}</p>}
    </div>
  );
}

/** What the run is asked and how the human is reached (the request half of the launch). */
export function RequestPanel() {
  const { request, setRequest, topology, setTopology, check } = useStore();
  const capProblem = (k: string) => check?.problems.find((p) => p.path === `caps.${k}`);
  const channel = CHANNELS.find((c) => c.value === request.channel)!;
  return (
    <div className="space-y-5">
      <Field label="Question" htmlFor="q">
        <Textarea
          id="q"
          value={request.question}
          onChange={(e) => setRequest({ question: e.target.value })}
          placeholder="Ask a research question, e.g. Is the IXPE polarization angle of Cyg X-1 energy dependent between 2 and 8 keV?"
          className="min-h-28 resize-none text-[14px] leading-relaxed"
        />
      </Field>
      <Field label="Context" hint="What the team should know: data you trust, earlier results, why you ask." htmlFor="ctx">
        <Textarea id="ctx" value={request.context} onChange={(e) => setRequest({ context: e.target.value })} placeholder="Optional" className="min-h-16 resize-none" />
      </Field>
      <Field label="Constraints" hint="Limits on the work: observations to use or avoid, a budget, a deadline." htmlFor="cons">
        <Textarea id="cons" value={request.constraints} onChange={(e) => setRequest({ constraints: e.target.value })} placeholder="Optional" className="min-h-16 resize-none" />
      </Field>
      <Field label="Human channel" hint={channel.hint}>
        <Select value={request.channel} onValueChange={(v) => setRequest({ channel: v as Channel })}>
          <SelectTrigger className="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {CHANNELS.map((c) => (
              <SelectItem key={c.value} value={c.value}>
                {c.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </Field>
      <div className="space-y-1.5">
        <Label className="text-[13px]">Caps</Label>
        <div className="grid grid-cols-3 gap-2">
          {(
            [
              ["max_agents", "Agents", 20],
              ["max_depth", "Depth", 5],
              ["max_briefs", "Briefs per child", 3],
            ] as const
          ).map(([k, label, run]) => (
            <div key={k} className="space-y-1">
              <Input
                type="number"
                min={0}
                value={topology.caps[k] ?? ""}
                placeholder={String(run)}
                aria-invalid={!!capProblem(k)}
                onChange={(e) => setTopology({ ...topology, caps: { ...topology.caps, [k]: e.target.value === "" ? null : Number(e.target.value) } })}
                className={cn("h-8 tabular-nums")}
              />
              <p className={cn("text-[11px] text-muted-foreground", capProblem(k) && "text-destructive")}>{label}</p>
            </div>
          ))}
        </div>
        <p className="text-[11.5px] leading-snug text-muted-foreground">Empty: the run's own (20 agents, depth 5, 3 briefs). A topology only lowers a cap.</p>
      </div>
    </div>
  );
}
