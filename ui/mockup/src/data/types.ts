// Shapes of the data the real UI receives (contract C, tmp_plan_master_6b.md §5). The mockup's fixtures
// follow them so the screens carry over to ui/web unchanged.

export type RunState = "starting" | "running" | "finished" | "stopped" | "failed" | "died";
export type UnitStatus = "not_started" | "working" | "waiting" | "filed" | "failed" | "stopped";
export type BoxKind = "evidence" | "choice" | "fixed" | "paper";
export type Channel = "ui" | "telegram" | "cli" | "unattended";

/** GET /api/runs: one row of the sidebar. */
export interface RunSummary {
  run_id: string;
  question: string;
  started: string; // ISO time
  ended?: string;
  state: RunState;
  attended: boolean;
  channel: Channel;
  cost: number; // USD
  ended_reason?: string;
  reports: number[]; // report versions published
}

/** SSE `unit`: one box of the instance tree. */
export interface Unit {
  instance: string;
  parent: string | null;
  definition: string; // reviewer | librarian_io | analyst | colead | overseer | link
  model: string; // a models.yaml member
  runtime: "auto_research" | "claude-agent-sdk" | "openai-codex";
  status: UnitStatus;
  cost: number;
  stopped_by?: string;
  status_line: string; // what it is doing, in a few words
  since: string; // ISO time of the status
  human?: boolean; // the root holds the human edge
  kind?: "unit" | "link" | "overseer";
  link?: { tool: string; coder: string; colead: string; stage: string; submissions: number };
}

/** SSE `conversation`: one entry of the root's conversation with the human. */
export type ConversationEntry =
  | { kind: "notice"; seq: number; ts: string; text: string; tone?: "info" | "warn" | "error" }
  | { kind: "question"; seq: number; ts: string; from: string; text: string; query_id: string; open: boolean }
  | { kind: "report"; seq: number; ts: string; from: string; version: number; status: "succeeded" | "failed"; title: string; abstract: string }
  | { kind: "reply"; seq: number; ts: string; via: "telegram" | "cli"; author: string; text: string; answers?: string }
  | { kind: "answer"; seq: number; ts: string; text: string; answers?: string }
  | { kind: "status"; seq: number; ts: string; question: string; text: string };

/** GET /api/runs/{id}/units/{instance}/session: an agent's turns. */
export interface Session {
  instance: string;
  turns: Turn[];
}

export interface Turn {
  key: string; // brief/1, route@2, job/3, review/1 …
  started: string;
  ended?: string;
  cost: number;
  tokens: number; // context size at the end of the turn
  items: SessionItem[];
}

export type SessionItem =
  | { kind: "brief"; ts: string; from: string; text: string; version: number }
  | { kind: "model_text"; ts: string; text: string }
  | {
      kind: "tool_call";
      ts: string;
      tool: string;
      args: Record<string, unknown>;
      result?: string;
      receipt?: string;
      duration_s?: number;
      running?: boolean;
      error?: boolean;
      evidence: boolean; // a toolkit tool's return (evidence) or navigation
    }
  | { kind: "message"; ts: string; direction: "in" | "out"; peer: string; text: string }
  | { kind: "steer"; ts: string; text: string }
  | { kind: "report"; ts: string; report_class: string; status: "succeeded" | "failed"; summary: string; to: string }
  | { kind: "spawn"; ts: string; child: string; definition: string; model: string; verdict: "approved" | "rejected" | "pending"; reason?: string }
  | { kind: "compaction"; ts: string; before: number; after: number; cost: number; trigger: string }
  | { kind: "end"; ts: string; reason: string; tone: "ok" | "error" | "stopped" };

/** GET /api/design/*: what the New run page edits. */
export interface SeatSpec {
  name: string;
  definition: string;
  parent: string | null;
  human?: boolean;
  brief?: string | null;
  edits: {
    summary?: string;
    model?: string;
    grant?: { spawn?: string[]; author_tools?: string[] };
  };
}

export interface Topology {
  schema_version: 1;
  name: string;
  seats: SeatSpec[];
  caps: { max_agents: number | null; max_depth: number | null; max_briefs: number | null };
}

export interface CheckProblem {
  path: string; // seats.2.edits.model
  seat?: string;
  message: string;
}

export interface RunRequest {
  question: string;
  context: string;
  constraints: string;
  channel: Channel;
}
