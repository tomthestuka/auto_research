// Fixtures for the run list, each run's instance tree and its conversation with the human
// (GET /api/runs and the SSE `run`, `unit`, `conversation` updates of contract C).
import type { ConversationEntry, RunSummary, Unit } from "./types";

/** The mockup's clock, so durations read the same in every screenshot. */
export const NOW = new Date("2026-12-07T15:12:00Z").getTime();

const Q_LIVE = "Is the IXPE polarization angle of Cyg X-1 energy dependent between 2 and 8 keV?";
const Q_DONE = "Compare the NICER and IXPE spectral indices of GX 339-4 in its 2024 outburst.";

export const RUNS: RunSummary[] = [
  { run_id: "e5512b07", question: "Measure the 2–8 keV polarization degree of 4U 1630-47 in the 2023 IXPE observations.", started: "2026-12-07T15:11:20Z", state: "starting", attended: true, channel: "ui", cost: 0, reports: [] },
  { run_id: "a3f9c2e1", question: Q_LIVE, started: "2026-12-07T13:58:04Z", state: "running", attended: true, channel: "telegram", cost: 20.66, reports: [1] },
  { run_id: "7be10144", question: Q_DONE, started: "2026-12-06T09:20:00Z", ended: "2026-12-06T12:41:00Z", state: "finished", attended: true, channel: "ui", cost: 27.31, reports: [1, 2], ended_reason: "You marked the report done." },
  { run_id: "91aa07d3", question: "Is there a QPO near 1 Hz in the NICER light curves of MAXI J1820+070?", started: "2026-12-05T16:02:00Z", ended: "2026-12-05T16:49:00Z", state: "stopped", attended: true, channel: "telegram", cost: 8.12, reports: [], ended_reason: "Stopped by you (/stop) at 16:49." },
  { run_id: "2f6e3b10", question: "Does the IXPE polarization of Cen X-3 change with pulse phase?", started: "2026-12-04T10:15:00Z", ended: "2026-12-04T11:42:00Z", state: "died", attended: false, channel: "unattended", cost: 11.02, reports: [], ended_reason: "The run's process ended without an end line at 11:42 (host restart)." },
  { run_id: "c0d4e8a9", question: "Fit the reflection component of GRS 1915+105 in the 2024 NuSTAR data.", started: "2026-12-02T14:00:00Z", ended: "2026-12-02T14:37:00Z", state: "failed", attended: true, channel: "ui", cost: 4.4, reports: [], ended_reason: "Run incident: the data store did not answer (catalog connection refused after 60 s of retries)." },
];

const t = (hm: string, day = "2026-12-07") => `${day}T${hm}:00Z`;

const LIVE_UNITS: Unit[] = [
  { instance: "reviewer", parent: null, definition: "reviewer", model: "claude-fable-5", runtime: "auto_research", status: "waiting", cost: 4.12, status_line: "waiting for your answer", since: t("15:09"), human: true },
  { instance: "librarian_io", parent: "reviewer", definition: "librarian_io", model: "claude-sonnet-5", runtime: "auto_research", status: "filed", cost: 1.18, status_line: "filed · 6 papers read", since: t("14:21") },
  { instance: "analyst_lead", parent: "reviewer", definition: "analyst", model: "claude-opus-5", runtime: "auto_research", status: "working", cost: 7.46, status_line: "weighing 2 reports", since: t("15:05") },
  { instance: "pol_energy", parent: "analyst_lead", definition: "analyst", model: "claude-sonnet-5", runtime: "claude-agent-sdk", status: "working", cost: 2.31, status_line: "running xspec_utils.run_fit", since: t("15:10") },
  { instance: "spectral_fit", parent: "analyst_lead", definition: "analyst", model: "gpt-5.6-terra", runtime: "openai-codex", status: "waiting", cost: 1.02, status_line: "waiting for analyst_lead", since: t("14:58") },
  { instance: "bkg_region", parent: "analyst_lead", definition: "analyst", model: "claude-sonnet-5", runtime: "auto_research", status: "filed", cost: 0.88, status_line: "filed · succeeded", since: t("14:49") },
  { instance: "archival_cmp", parent: "analyst_lead", definition: "analyst", model: "claude-sonnet-5", runtime: "auto_research", status: "failed", cost: 1.4, status_line: "out of turns before filing", since: t("14:44") },
  { instance: "nicer_xcheck", parent: "analyst_lead", definition: "analyst", model: "gpt-5.6-terra", runtime: "openai-codex", status: "stopped", cost: 0.37, stopped_by: "analyst_lead", status_line: "stopped by analyst_lead", since: t("14:31") },
  {
    instance: "analyst_lead_l1", parent: "analyst_lead", definition: "link", kind: "link", model: "deepseek-flash", runtime: "openai-codex", status: "working", cost: 0.94, status_line: "co-lead review", since: t("15:07"),
    link: { tool: "ixpe_utils.pa_energy_scan", coder: "deepseek-flash · openai-codex", colead: "gpt-5.6-sol", stage: "co-lead review · submission 2 of 3", submissions: 2 },
  },
  { instance: "overseer", parent: null, definition: "overseer", kind: "overseer", model: "claude-opus-5", runtime: "auto_research", status: "filed", cost: 0.98, status_line: "6 reviews · 1 rejected", since: t("14:40") },
];

const seats = (status: Unit["status"], stopped_by?: string, line?: string): Unit[] => [
  { instance: "reviewer", parent: null, definition: "reviewer", model: "claude-fable-5", runtime: "auto_research", status, cost: 0, status_line: line ?? "not started", since: t("15:11"), human: true, stopped_by },
  { instance: "librarian_io", parent: "reviewer", definition: "librarian_io", model: "claude-sonnet-5", runtime: "auto_research", status, cost: 0, status_line: line ?? "not started", since: t("15:11"), stopped_by },
  { instance: "analyst_lead", parent: "reviewer", definition: "analyst", model: "claude-opus-5", runtime: "auto_research", status, cost: 0, status_line: line ?? "not started", since: t("15:11"), stopped_by },
  { instance: "overseer", parent: null, definition: "overseer", kind: "overseer", model: "claude-opus-5", runtime: "auto_research", status: "not_started", cost: 0, status_line: "no spawn yet", since: t("15:11") },
];

function withCosts(units: Unit[], costs: Record<string, number>, patch: Partial<Record<string, Partial<Unit>>> = {}): Unit[] {
  return units.map((u) => ({ ...u, cost: costs[u.instance] ?? u.cost, ...(patch[u.instance] ?? {}) }));
}

const D6 = "2026-12-06";
const DONE_UNITS: Unit[] = [
  ...withCosts(seats("filed", undefined, "filed · succeeded"), { reviewer: 6.2, librarian_io: 2.05, analyst_lead: 9.9, overseer: 0.61 }, {
    reviewer: { status_line: "filed report v2", since: t("12:40", D6) },
    overseer: { status: "filed", status_line: "4 reviews · 0 rejected" },
  }),
  { instance: "nicer_index", parent: "analyst_lead", definition: "analyst", model: "claude-sonnet-5", runtime: "auto_research", status: "filed", cost: 3.1, status_line: "filed · succeeded", since: t("11:02", D6) },
  { instance: "ixpe_index", parent: "analyst_lead", definition: "analyst", model: "gpt-5.6-terra", runtime: "openai-codex", status: "filed", cost: 2.95, status_line: "filed · succeeded", since: t("11:15", D6) },
  { instance: "cross_cal", parent: "analyst_lead", definition: "analyst", model: "claude-sonnet-5", runtime: "claude-agent-sdk", status: "filed", cost: 1.6, status_line: "filed · succeeded", since: t("11:40", D6) },
  { instance: "analyst_lead_l1", parent: "analyst_lead", definition: "link", kind: "link", model: "deepseek-flash", runtime: "openai-codex", status: "filed", cost: 0.9, status_line: "committed 4be19a2", since: t("10:44", D6), link: { tool: "nicer_utils.joint_index", coder: "deepseek-flash · openai-codex", colead: "gpt-5.6-sol", stage: "committed 4be19a2", submissions: 1 } },
];

const D5 = "2026-12-05";
const STOPPED_UNITS: Unit[] = [
  ...withCosts(seats("stopped", "you (/stop)", "stopped by you"), { reviewer: 2.4, librarian_io: 0.95, analyst_lead: 3.1, overseer: 0.3 }, { overseer: { status: "filed", status_line: "2 reviews" } }),
  { instance: "lc_search", parent: "analyst_lead", definition: "analyst", model: "claude-sonnet-5", runtime: "auto_research", status: "stopped", stopped_by: "you (/stop)", cost: 1.37, status_line: "stopped by you", since: t("16:49", D5) },
];

const D4 = "2026-12-04";
const DIED_UNITS: Unit[] = [
  ...withCosts(seats("working", undefined, "working when the process ended"), { reviewer: 2.1, librarian_io: 1.4, analyst_lead: 4.9, overseer: 0.4 }, {
    reviewer: { status: "waiting", status_line: "waiting for analyst_lead" },
    librarian_io: { status: "filed", status_line: "filed · 4 papers read" },
    overseer: { status: "filed", status_line: "3 reviews" },
  }),
  { instance: "phase_bins", parent: "analyst_lead", definition: "analyst", model: "claude-sonnet-5", runtime: "auto_research", status: "working", cost: 2.22, status_line: "running ixpe_utils.phase_resolve", since: t("11:40", D4) },
];

const D2 = "2026-12-02";
const FAILED_UNITS: Unit[] = [
  ...withCosts(seats("failed", undefined, "ended: the run failed"), { reviewer: 1.6, librarian_io: 0.9, analyst_lead: 1.7, overseer: 0.2 }, {
    librarian_io: { status: "filed", status_line: "filed · 3 papers read" },
    overseer: { status: "filed", status_line: "1 review" },
  }),
];

export const UNITS: Record<string, Unit[]> = {
  a3f9c2e1: LIVE_UNITS,
  e5512b07: seats("not_started"),
  "7be10144": DONE_UNITS,
  "91aa07d3": STOPPED_UNITS,
  "2f6e3b10": DIED_UNITS,
  c0d4e8a9: FAILED_UNITS,
};

const LIVE_CONVERSATION: ConversationEntry[] = [
  { kind: "notice", seq: 3, ts: t("13:58"), text: "Run started · attended over Telegram and this page · team **default** (3 seats)" },
  {
    kind: "report", seq: 2210, ts: t("14:46"), from: "reviewer", version: 1, status: "succeeded",
    title: "Energy dependence of the Cyg X-1 polarization angle (preliminary)",
    abstract:
      "In the 2023 IXPE observation the polarization angle is ⟦evidence -20.4 pol_energy:r7#/pa_deg/0⟧° in 2–4 keV and ⟦evidence -22.9 pol_energy:r7#/pa_deg/1⟧° in 4–8 keV, binned from ⟦choice 2.0 pol_energy:r7#/$args/emin⟧ keV with ⟦fixed 2 pol_energy:r7#/$args/n_bins⟧ bins. The published value is ⟦paper \"−20.7 ± 0.3°\" lib:p4 Table 2⟧. The change is within the errors; the background region has not been checked yet.",
  },
  { kind: "reply", seq: 2260, ts: t("14:52"), via: "telegram", author: "you", text: "Good start. Check whether the background region changes the high-band angle before you go further.", answers: "report v1" },
  { kind: "notice", seq: 2263, ts: t("14:52"), text: "reviewer started turn route@2" },
  { kind: "status", seq: 2701, ts: t("15:02"), question: "/status", text: "reviewer waits on analyst_lead. analyst_lead weighs bkg_region's report; a coding link (ixpe_utils.pa_energy_scan) is in co-lead review. pol_energy is fitting the 4–8 keV band. Spend so far $18.90." },
  { kind: "notice", seq: 2790, ts: t("15:05"), text: "bkg_region filed its report to analyst_lead", tone: "info" },
  {
    kind: "question", seq: 2901, ts: t("15:09"), from: "reviewer", query_id: "q3", open: true,
    text: "The 2022 observation (ObsID 01002901) was processed with an earlier calibration. Should I **include** it, or limit the analysis to the 2023 and 2024 observations?",
  },
];

const DONE_CONVERSATION: ConversationEntry[] = [
  { kind: "notice", seq: 2, ts: t("09:20", D6), text: "Run started · attended on this page · team **default** (3 seats)" },
  { kind: "report", seq: 1812, ts: t("10:58", D6), from: "reviewer", version: 1, status: "succeeded", title: "GX 339-4 spectral indices, NICER and IXPE (draft)", abstract: "The NICER index is ⟦evidence 1.62 nicer_index:r4#/gamma⟧ and the IXPE index ⟦evidence 1.71 ixpe_index:r6#/gamma⟧, fitted over ⟦choice 2.0 ixpe_index:r6#/$args/emin⟧–⟦choice 8.0 ixpe_index:r6#/$args/emax⟧ keV." },
  { kind: "answer", seq: 1830, ts: t("11:04", D6), text: "Fit both instruments jointly with a cross-normalisation constant, then report again.", answers: "report v1" },
  { kind: "report", seq: 3120, ts: t("12:36", D6), from: "reviewer", version: 2, status: "succeeded", title: "GX 339-4 spectral indices, NICER and IXPE", abstract: "A joint fit gives an index of ⟦evidence 1.66 cross_cal:r3#/gamma⟧ with a cross-normalisation of ⟦evidence 0.94 cross_cal:r3#/const⟧; the published value is ⟦paper \"1.68 ± 0.02\" lib:p2 Table 3⟧." },
  { kind: "answer", seq: 3135, ts: t("12:40", D6), text: "done", answers: "report v2" },
  { kind: "notice", seq: 3140, ts: t("12:41", D6), text: "Run finished · 2 reports · $27.31" },
];

const STOPPED_CONVERSATION: ConversationEntry[] = [
  { kind: "notice", seq: 2, ts: t("16:02", D5), text: "Run started · attended over Telegram" },
  { kind: "reply", seq: 840, ts: t("16:47", D5), via: "telegram", author: "you", text: "/stop" },
  { kind: "notice", seq: 845, ts: t("16:49", D5), text: "Run stopped · 5 units stopped leaf to root · nothing filed was lost · resumable", tone: "warn" },
];

const DIED_CONVERSATION: ConversationEntry[] = [
  { kind: "notice", seq: 2, ts: t("10:15", D4), text: "Run started · unattended" },
  { kind: "notice", seq: 1400, ts: t("11:42", D4), text: "The run's process ended without an end line (host restart). Resume continues mid-turn from the ledger.", tone: "error" },
];

const FAILED_CONVERSATION: ConversationEntry[] = [
  { kind: "notice", seq: 2, ts: t("14:00", D2), text: "Run started · attended on this page" },
  { kind: "notice", seq: 610, ts: t("14:37", D2), text: "Run incident: the data store did not answer (catalog connection refused after 60 s of retries). The run stopped; resume once the store is back.", tone: "error" },
];

const STARTING_CONVERSATION: ConversationEntry[] = [
  { kind: "notice", seq: 1, ts: t("15:11"), text: "Launched · preflight checks run before any model call" },
];

export const CONVERSATIONS: Record<string, ConversationEntry[]> = {
  a3f9c2e1: LIVE_CONVERSATION,
  e5512b07: STARTING_CONVERSATION,
  "7be10144": DONE_CONVERSATION,
  "91aa07d3": STOPPED_CONVERSATION,
  "2f6e3b10": DIED_CONVERSATION,
  c0d4e8a9: FAILED_CONVERSATION,
};
