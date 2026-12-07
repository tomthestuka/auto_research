import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Activity, ArrowUp, CircleCheck, CircleX, ExternalLink, Loader2, MessageCircleQuestion, OctagonX, Scale, Send } from "lucide-react";
import { useStore } from "@/data/store";
import { Markdown } from "@/components/common/markdown";
import { ConfirmPopover } from "@/components/common/confirm-popover";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { clock } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { ConversationEntry, RunSummary } from "@/data/types";

function Who({ name, ts, extra }: { name: string; ts: string; extra?: React.ReactNode }) {
  return (
    <p className="mb-1 flex items-center gap-1.5 text-[11.5px] text-muted-foreground">
      <span className="font-medium text-foreground/80">{name}</span>
      <span className="font-mono text-[10.5px] tabular-nums">{clock(ts)}</span>
      {extra}
    </p>
  );
}

function Entry({ e, onReport }: { e: ConversationEntry; onReport: (v: number) => void }) {
  switch (e.kind) {
    case "notice":
      if (e.tone === "error" || e.tone === "warn")
        return (
          <div
            className="flex items-start gap-2 rounded-xl border px-3.5 py-2.5 text-[12.5px] leading-snug"
            style={{ background: `var(--status-${e.tone === "error" ? "failed" : "stopped"}-bg)`, color: `var(--status-${e.tone === "error" ? "failed" : "stopped"}-fg)` }}
          >
            {e.tone === "error" ? <CircleX className="mt-0.5 size-4 shrink-0" /> : <OctagonX className="mt-0.5 size-4 shrink-0" />}
            <span className="flex-1">{e.text}</span>
            <span className="shrink-0 font-mono text-[10.5px] opacity-75">{clock(e.ts)}</span>
          </div>
        );
      return (
        <div className={cn("mx-auto flex max-w-[92%] items-start justify-center gap-1.5 text-center text-[11.5px] leading-snug text-muted-foreground")}>
          <Markdown text={e.text} className="text-[11.5px] leading-snug" />
          <span className="shrink-0 font-mono text-[10px] opacity-70">{clock(e.ts)}</span>
        </div>
      );
    case "question":
      return (
        <div className="flex gap-2.5">
          <span className="mt-0.5 grid size-7 shrink-0 place-items-center rounded-full bg-muted">
            <Scale className="size-3.5" />
          </span>
          <div className="min-w-0 flex-1">
            <Who
              name={e.from}
              ts={e.ts}
              extra={
                e.open ? (
                  <span className="inline-flex items-center gap-1 rounded-full bg-status-waiting-bg px-1.5 text-[10.5px] font-medium text-status-waiting-fg">
                    <MessageCircleQuestion className="size-3" /> waiting for you
                  </span>
                ) : (
                  <span className="text-[10.5px]">answered</span>
                )
              }
            />
            <div className={cn("rounded-2xl rounded-tl-md border bg-card px-3.5 py-2.5", e.open && "border-status-waiting/60 shadow-[0_0_0_3px_var(--status-waiting-bg)]")}>
              <Markdown text={e.text} />
            </div>
          </div>
        </div>
      );
    case "report": {
      const ok = e.status === "succeeded";
      return (
        <div className="flex gap-2.5">
          <span className="mt-0.5 grid size-7 shrink-0 place-items-center rounded-full bg-muted">
            <Scale className="size-3.5" />
          </span>
          <div className="min-w-0 flex-1">
            <Who name={e.from} ts={e.ts} />
            <div className="overflow-hidden rounded-2xl rounded-tl-md border bg-card">
              <div className="flex items-center gap-2 border-b bg-muted/40 px-3.5 py-2">
                {ok ? <CircleCheck className="size-4 text-status-filed" /> : <CircleX className="size-4 text-status-failed" />}
                <span className="text-[12px] font-medium">Report v{e.version}</span>
                <Button variant="ghost" size="xs" className="ml-auto text-muted-foreground" onClick={() => onReport(e.version)}>
                  Open <ExternalLink />
                </Button>
              </div>
              <div className="px-3.5 py-2.5">
                <p className="text-[14px] font-semibold leading-snug">{e.title}</p>
                <Markdown text={e.abstract} className="mt-1.5" />
              </div>
            </div>
          </div>
        </div>
      );
    }
    case "reply":
    case "answer":
      return (
        <div className="flex flex-col items-end">
          <p className="mb-1 flex items-center gap-1.5 text-[11.5px] text-muted-foreground">
            {e.kind === "reply" ? (
              <span className="inline-flex items-center gap-1 rounded-full bg-muted px-1.5 text-[10.5px] font-medium">
                <Send className="size-3" /> via Telegram
              </span>
            ) : (
              <span className="text-[10.5px]">via this page</span>
            )}
            {e.answers && <span className="text-[10.5px]">· to {e.answers}</span>}
            <span className="font-mono text-[10.5px] tabular-nums">{clock(e.ts)}</span>
          </p>
          <div className="max-w-[85%] rounded-2xl rounded-tr-md bg-secondary px-3.5 py-2 text-[13.5px] leading-relaxed">{e.text}</div>
        </div>
      );
    case "status":
      return (
        <div className="rounded-xl border border-dashed bg-muted/30 px-3.5 py-2.5">
          <p className="mb-1 flex items-center gap-1.5 text-[11.5px] font-medium text-muted-foreground">
            <Activity className="size-3.5" /> Status · {clock(e.ts)}
          </p>
          <p className="text-[12.5px] leading-relaxed">{e.text}</p>
        </div>
      );
  }
}

const COMMANDS = [
  { cmd: "/status", text: "Ask how the run stands (answered at once)" },
  { cmd: "/steer", text: "/steer <agent> <text>: direct one agent" },
  { cmd: "/stop", text: "Stop the run, leaf to root (asks first)" },
];

/** The human edge: the root's questions and reports, your answers and Telegram's, commands. */
export function ConversationPanel({ run }: { run: RunSummary }) {
  const { conversations, answer, status, stop, steer } = useStore();
  const entries = conversations[run.run_id] ?? [];
  const open = entries.find((e) => e.kind === "question" && e.open);
  const live = run.state === "running" || run.state === "starting";
  const waitingFirst = run.state === "starting" && entries.length <= 1;
  const [text, setText] = useState("");
  const [stopAsk, setStopAsk] = useState(false);
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => end.current?.scrollIntoView({ block: "end" }), [entries.length, run.run_id]);

  const send = () => {
    const t = text.trim();
    if (!t) return;
    if (t === "/status") status(run.run_id);
    else if (t === "/stop") return setStopAsk(true);
    else if (t.startsWith("/steer ")) {
      const [, who, ...rest] = t.split(" ");
      steer(run.run_id, who, rest.join(" "));
      toast.success(`Steer sent to ${who}`);
    } else if (open) answer(run.run_id, t);
    else return toast("No open question", { description: "The reviewer has not asked anything. Use /steer reviewer <text> to direct it." });
    setText("");
  };

  const placeholder = !live ? "The run is not running. Resume it to talk." : open ? "Answer the reviewer…" : "Type / for commands";
  const suggestions = text.startsWith("/") && !text.includes(" ") ? COMMANDS.filter((c) => c.cmd.startsWith(text)) : [];

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-4">
        {waitingFirst && (
          <div className="grid h-full place-items-center">
            <div className="max-w-72 text-center">
              <Loader2 className="mx-auto size-5 animate-spin text-muted-foreground" />
              <p className="mt-3 text-sm font-medium">Waiting for the first event</p>
              <p className="mt-1 text-[12.5px] leading-relaxed text-muted-foreground">Preflight checks run before any model call. The reviewer's questions and reports appear here, and you answer here.</p>
            </div>
          </div>
        )}
        {!waitingFirst && entries.map((e) => (
          <Entry key={e.seq} e={e} onReport={(v) => toast(`Opens report v${v}`, { description: `/api/runs/${run.run_id}/reports/${v}/report.html in a new tab` })} />
        ))}
        <div ref={end} />
      </div>

      {!live ? (
        <div className="flex items-center gap-2 border-t bg-muted/30 px-4 py-3 text-[12.5px] text-muted-foreground">
          {run.state === "finished" ? "This run has finished; its conversation is read-only. Start a new run to ask more." : "The run is not running. Resume it to answer, steer or ask its status."}
        </div>
      ) : (
      <div className="relative border-t bg-background p-3">
        {suggestions.length > 0 && (
          <div className="absolute right-3 bottom-full left-3 mb-1 overflow-hidden rounded-lg border bg-popover shadow-md">
            {suggestions.map((c) => (
              <button key={c.cmd} className="flex w-full items-center gap-3 px-3 py-2 text-left hover:bg-muted" onClick={() => setText(c.cmd === "/steer" ? "/steer " : c.cmd)}>
                <span className="w-14 font-mono text-[12px] font-medium">{c.cmd}</span>
                <span className="text-[12px] text-muted-foreground">{c.text}</span>
              </button>
            ))}
          </div>
        )}
        <div className={cn("rounded-xl border bg-card shadow-xs focus-within:ring-2 focus-within:ring-ring/40", open && live && "border-status-waiting/60")}>
          <Textarea
            value={text}
            disabled={!live}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send();
              }
            }}
            placeholder={placeholder}
            rows={2}
            className="min-h-14 resize-none border-0 bg-transparent px-3 py-2.5 text-[13.5px] shadow-none focus-visible:ring-0 dark:bg-transparent"
          />
          <div className="flex items-center gap-1 px-2 pb-2">
            <Button variant="ghost" size="xs" className="text-muted-foreground" disabled={!live} onClick={() => status(run.run_id)}>
              <Activity /> Status
            </Button>
            <ConfirmPopover
              open={stopAsk}
              onOpenChange={setStopAsk}
              side="top"
              align="start"
              destructive
              title="Stop this run?"
              confirm="Stop run"
              body="Every unit stops, leaf to root; a report already accepted is still delivered. Nothing new starts. You can resume it later from its ledger."
              onConfirm={() => {
                stop(run.run_id);
                setText("");
                toast("Run stopped", { description: "Units stopped leaf to root." });
              }}
            >
              <Button variant="ghost" size="xs" className="text-muted-foreground hover:text-destructive" disabled={!live}>
                <OctagonX /> Stop
              </Button>
            </ConfirmPopover>
            <span className="ml-auto pr-1 text-[11px] text-muted-foreground">{live && (open ? "Enter to answer" : "")}</span>
            <Button size="icon-sm" className="rounded-lg" disabled={!live || !text.trim()} onClick={send} aria-label="Send">
              <ArrowUp />
            </Button>
          </div>
        </div>
        {run.channel === "telegram" && <p className="mt-1.5 px-1 text-[11px] text-muted-foreground">Telegram is live too: the first answer wins; an answer here is echoed there.</p>}
      </div>
      )}
    </div>
  );
}
