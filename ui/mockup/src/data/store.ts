// The mockup's state: what the real UI reads from the server (runs, units, conversations) plus what it
// keeps in the browser (route, theme, the New run draft). Every action stands in for one contract-C call.
import { create } from "zustand";
import { CONVERSATIONS, NOW, RUNS, UNITS } from "./runs";
import { DEFAULT_TOPOLOGY, checkTopology } from "./design";
import type { CheckProblem, ConversationEntry, RunRequest, RunSummary, SessionItem, Topology, Unit } from "./types";

export type Route = { page: "new" } | { page: "run"; runId: string; unit?: string };
export type Theme = "light" | "dark";

interface Check { problems: CheckProblem[]; at: number }

interface State {
  route: Route;
  theme: Theme;
  runs: RunSummary[];
  units: Record<string, Unit[]>;
  conversations: Record<string, ConversationEntry[]>;
  steers: Record<string, SessionItem[]>;
  request: RunRequest;
  topology: Topology;
  topologySource: string;
  check: Check | null;
  checking: boolean;
  seat: string | null;
  go: (r: Route) => void;
  setTheme: (t: Theme) => void;
  setRequest: (p: Partial<RunRequest>) => void;
  setTopology: (t: Topology, source?: string) => void;
  runCheck: () => Promise<CheckProblem[]>;
  openSeat: (name: string | null) => void;
  launch: () => string;
  answer: (runId: string, text: string) => void;
  status: (runId: string) => void;
  stop: (runId: string) => void;
  resume: (runId: string) => void;
  steer: (runId: string, unit: string, text: string) => void;
}

export function parseHash(hash: string): { route: Route; theme?: Theme } {
  const [path, query = ""] = hash.replace(/^#/, "").split("?");
  const parts = path.split("/").filter(Boolean);
  const theme = new URLSearchParams(query).get("theme") as Theme | null;
  const route: Route = parts[0] === "run" && parts[1] ? { page: "run", runId: parts[1], unit: parts[2] } : { page: "new" };
  return { route, theme: theme ?? undefined };
}

export function routeHash(r: Route): string {
  return r.page === "new" ? "#/new" : `#/run/${r.runId}${r.unit ? `/${r.unit}` : ""}`;
}

const initial = parseHash(window.location.hash);
const savedTheme = (localStorage.getItem("ar-theme") as Theme | null) ?? (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
let seq = 10_000;
const nowIso = () => new Date(NOW).toISOString();

export const useStore = create<State>((set, get) => ({
  route: initial.route,
  theme: initial.theme ?? savedTheme,
  runs: RUNS,
  units: UNITS,
  conversations: CONVERSATIONS,
  steers: {},
  request: { question: "", context: "", constraints: "", channel: "ui" },
  topology: DEFAULT_TOPOLOGY,
  topologySource: "Default team",
  check: null,
  checking: false,
  seat: null,

  go: (route) => set({ route }),
  setTheme: (theme) => {
    localStorage.setItem("ar-theme", theme);
    set({ theme });
  },
  setRequest: (p) => set({ request: { ...get().request, ...p } }),
  setTopology: (topology, source) => set({ topology, check: null, topologySource: source ?? get().topologySource }),
  runCheck: async () => {
    set({ checking: true });
    await new Promise((r) => setTimeout(r, 650));
    const problems = checkTopology(get().topology);
    set({ checking: false, check: { problems, at: Date.now() } });
    return problems;
  },
  openSeat: (seat) => set({ seat }),

  launch: () => {
    const run_id = Math.random().toString(16).slice(2, 10);
    const { request, topology } = get();
    const run: RunSummary = { run_id, question: request.question, started: nowIso(), state: "starting", attended: request.channel !== "unattended", channel: request.channel, cost: 0, reports: [] };
    const units: Unit[] = topology.seats.map((s) => ({
      instance: s.name, parent: s.parent, definition: s.definition, model: (s.edits.model ?? "").split("/")[1]?.replace(/_/g, "-").replace(/-(\d)-(\d)/, "-$1.$2") ?? "",
      runtime: "auto_research", status: "not_started", cost: 0, status_line: "not started", since: nowIso(), human: s.human,
    }));
    units.push({ instance: "overseer", parent: null, definition: "overseer", kind: "overseer", model: "claude-opus-5", runtime: "auto_research", status: "not_started", cost: 0, status_line: "no spawn yet", since: nowIso() });
    set((s) => ({
      runs: [run, ...s.runs],
      units: { ...s.units, [run_id]: units },
      conversations: { ...s.conversations, [run_id]: [{ kind: "notice", seq: 1, ts: nowIso(), text: "Launched · preflight checks run before any model call" }] },
      route: { page: "run", runId: run_id },
      request: { question: "", context: "", constraints: "", channel: "ui" },
      check: null,
    }));
    return run_id;
  },

  answer: (runId, text) =>
    set((s) => {
      const conv = s.conversations[runId] ?? [];
      const open = conv.find((e) => e.kind === "question" && e.open);
      const next = conv.map((e) => (e.kind === "question" && e.open ? { ...e, open: false } : e));
      const run = s.runs.find((r) => r.run_id === runId);
      next.push({ kind: "answer", seq: ++seq, ts: nowIso(), text, answers: open ? "the reviewer's question" : undefined });
      if (run?.channel === "telegram") next.push({ kind: "notice", seq: ++seq, ts: nowIso(), text: "Your answer was echoed to Telegram" });
      const units = (s.units[runId] ?? []).map((u) => (u.human && u.status === "waiting" ? { ...u, status: "working" as const, status_line: "reading your answer" } : u));
      return { conversations: { ...s.conversations, [runId]: next }, units: { ...s.units, [runId]: units } };
    }),

  status: (runId) =>
    set((s) => ({
      conversations: {
        ...s.conversations,
        [runId]: [...(s.conversations[runId] ?? []), { kind: "status", seq: ++seq, ts: nowIso(), question: "/status", text: statusText(s.units[runId] ?? [], s.runs.find((r) => r.run_id === runId)) }],
      },
    })),

  stop: (runId) => {
    set((s) => ({
      runs: s.runs.map((r) => (r.run_id === runId ? { ...r, state: "stopped" as const, ended: nowIso(), ended_reason: "Stopped by you (/stop)." } : r)),
      units: { ...s.units, [runId]: (s.units[runId] ?? []).map((u) => (u.status === "working" || u.status === "waiting" || u.status === "not_started" ? (u.kind === "overseer" ? u : { ...u, status: "stopped" as const, stopped_by: "you (/stop)", status_line: "stopped by you" }) : u)) },
      conversations: { ...s.conversations, [runId]: [...(s.conversations[runId] ?? []).map((e) => (e.kind === "question" ? { ...e, open: false } : e)), { kind: "notice", seq: ++seq, ts: nowIso(), text: "Run stopped · units stopped leaf to root · resumable from the ledger", tone: "warn" }] },
    }));
  },

  resume: (runId) =>
    set((s) => ({
      runs: s.runs.map((r) => (r.run_id === runId ? { ...r, state: "running" as const, ended: undefined, ended_reason: undefined } : r)),
      units: { ...s.units, [runId]: (s.units[runId] ?? []).map((u) => (u.status === "stopped" || (u.status === "failed" && !u.parent) ? { ...u, status: "working" as const, stopped_by: undefined, status_line: "resumed mid-turn" } : u)) },
      conversations: { ...s.conversations, [runId]: [...(s.conversations[runId] ?? []), { kind: "notice", seq: ++seq, ts: nowIso(), text: "Resumed from the ledger · units continue mid-turn" }] },
    })),

  steer: (runId, unit, text) =>
    set((s) => {
      const key = `${runId}/${unit}`;
      return { steers: { ...s.steers, [key]: [...(s.steers[key] ?? []), { kind: "steer", ts: nowIso(), text }] } };
    }),
}));

function statusText(units: Unit[], run?: RunSummary): string {
  const busy = units.filter((u) => u.status === "working").map((u) => `${u.instance} is ${u.status_line}`);
  const waiting = units.filter((u) => u.status === "waiting").map((u) => `${u.instance} is ${u.status_line}`);
  return [...busy, ...waiting].join(". ") + `. Spend so far $${(run?.cost ?? 0).toFixed(2)}.`;
}
