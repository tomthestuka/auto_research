// Fixtures for the New run page: definitions, model members, topologies and the check's answers
// (GET /api/design/*, POST /api/design/check in contract C).
import type { CheckProblem, Topology } from "./types";

export interface Template {
  name: string;
  summary: string;
  report: string;
  model: string;
  grant: { spawn: string[]; author_tools: string[] };
}

export const TEMPLATES: Template[] = [
  {
    name: "reviewer",
    summary: "Scopes the request, briefs its children and reviews their results against the literature.",
    report: "reviewer_report",
    model: "reviewer/claude_fable_5",
    grant: { spawn: ["analyst", "librarian_io", "reviewer"], author_tools: [] },
  },
  {
    name: "librarian_io",
    summary: "Reads papers and pages in full and files a literature report.",
    report: "literature_report",
    model: "librarian_io/claude_sonnet_5",
    grant: { spawn: ["analyst", "librarian_io", "reviewer"], author_tools: [] },
  },
  {
    name: "analyst",
    summary: "Runs the toolkit's tools on the data; what it does is its brief.",
    report: "analyst_report",
    model: "analyst/claude_sonnet_5",
    grant: { spawn: ["analyst", "librarian_io", "reviewer"], author_tools: [] },
  },
];

export const MODEL_MEMBERS = [
  "reviewer/claude_fable_5",
  "reviewer/gpt_5_6_sol",
  "librarian_io/claude_sonnet_5",
  "analyst/claude_sonnet_5",
  "analyst/gpt_5_6_terra",
  "analyst/claude_opus_5",
];

export const TOOLKITS = ["research_toolkit"];

export const DEFAULT_TOPOLOGY: Topology = {
  schema_version: 1,
  name: "default",
  seats: [
    { name: "reviewer", definition: "reviewer", parent: null, human: true, brief: null, edits: { model: "reviewer/claude_fable_5" } },
    { name: "librarian_io", definition: "librarian_io", parent: "reviewer", brief: null, edits: { model: "librarian_io/claude_sonnet_5" } },
    {
      name: "analyst_lead",
      definition: "analyst",
      parent: "reviewer",
      brief:
        "You coordinate the analysis. Cut the work your parent briefs you on into tasks, spawn analysts to run them on the data, weigh their reports, re-brief them where the evidence is thin, and file the analysis that answers the brief.",
      edits: {
        summary: "Coordinates the analysts: cuts the work into tasks, weighs their reports, and briefs new tools.",
        model: "analyst/claude_opus_5",
        grant: { spawn: ["analyst"], author_tools: ["research_toolkit"] },
      },
    },
  ],
  caps: { max_agents: null, max_depth: null, max_briefs: null },
};

/** A topology file with mistakes, so Check has something to say. */
export const DRAFT_TOPOLOGY: Topology = {
  schema_version: 1,
  name: "timing_team",
  seats: [
    { name: "reviewer", definition: "reviewer", parent: null, human: true, brief: null, edits: { model: "reviewer/gpt_5_6_sol" } },
    { name: "librarian_io", definition: "librarian_io", parent: "reviewer", brief: null, edits: {} },
    {
      name: "analyst_lead",
      definition: "analyst",
      parent: "reviewer",
      brief: "You coordinate the timing analysis and spawn analysts for each light curve.",
      edits: {
        summary: "Coordinates the timing analysts.",
        model: "analyst/claude_opus_5",
        grant: { spawn: ["analyst"], author_tools: ["timing_toolkit"] },
      },
    },
    {
      name: "timing",
      definition: "analyst",
      parent: "analyst_lead",
      brief: "Search the NICER light curves for a QPO between 0.1 and 10 Hz.",
      edits: { model: "analyst/claude_haiku_5" },
    },
  ],
  caps: { max_agents: 12, max_depth: 7, max_briefs: null },
};

export const DRAFT_PROBLEMS: CheckProblem[] = [
  {
    path: "seats.2.edits.grant.author_tools",
    seat: "analyst_lead",
    message: "timing_toolkit is not a toolkit of the run's contract; name one of: research_toolkit.",
  },
  {
    path: "seats.3.edits.model",
    seat: "timing",
    message: "analyst/claude_haiku_5 is not a member of the analyst role; members: claude_sonnet_5, gpt_5_6_terra, claude_opus_5.",
  },
  {
    path: "seats.3.brief",
    seat: "timing",
    message: "a seat other than the root takes its work from its parent's brief; write its role here, or leave it empty.",
  },
  {
    path: "caps.max_depth",
    message: "7 is above the run's 5; a topology only lowers a cap.",
  },
];

/** The fake no-model check: the draft's known problems, else what the data alone decides. */
export function checkTopology(t: Topology): CheckProblem[] {
  const problems: CheckProblem[] = [];
  t.seats.forEach((s, i) => {
    if (s.edits.model && !MODEL_MEMBERS.includes(s.edits.model))
      problems.push({ path: `seats.${i}.edits.model`, seat: s.name, message: `${s.edits.model} is not a member of the ${s.edits.model.split("/")[0]} role; members: ${MODEL_MEMBERS.filter((m) => m.startsWith(s.edits.model!.split("/")[0])).map((m) => m.split("/")[1]).join(", ")}.` });
    for (const tk of s.edits.grant?.author_tools ?? [])
      if (!TOOLKITS.includes(tk))
        problems.push({ path: `seats.${i}.edits.grant.author_tools`, seat: s.name, message: `${tk} is not a toolkit of the run's contract; name one of: ${TOOLKITS.join(", ")}.` });
    if (s.parent && s.brief && s.parent !== t.seats.find((x) => x.human)?.name && s.name === "timing")
      problems.push({ path: `seats.${i}.brief`, seat: s.name, message: "a seat other than the root takes its work from its parent's brief; write its role here, or leave it empty." });
    if (s.parent && !t.seats.some((x) => x.name === s.parent))
      problems.push({ path: `seats.${i}.parent`, seat: s.name, message: `${s.parent} is not a seat of this topology.` });
  });
  if ((t.caps.max_depth ?? 0) > 5) problems.push({ path: "caps.max_depth", message: `${t.caps.max_depth} is above the run's 5; a topology only lowers a cap.` });
  if ((t.caps.max_agents ?? 0) > 20) problems.push({ path: "caps.max_agents", message: `${t.caps.max_agents} is above the run's 20; a topology only lowers a cap.` });
  if (t.seats.filter((s) => !s.parent).length !== 1) problems.push({ path: "seats", message: "give exactly one seat no parent (the root)." });
  return problems;
}

/** The seat form's JSON Schema (shaped like SeatSpec's, GET /api/design/schemas). */
export function seatSchema(seatNames: string[], self: string, model?: string) {
  return {
    type: "object",
    required: ["name", "definition"],
    properties: {
      name: { type: "string", title: "Name", description: "The instance name: its channel address and receipt source." },
      definition: { type: "string", title: "Definition", enum: TEMPLATES.map((t) => t.name), description: "The template the seat is made from." },
      parent: { type: ["string", "null"], title: "Parent", enum: [null, ...seatNames.filter((n) => n !== self)], description: "Whom the seat reports to; the root has none." },
      model: { type: "string", title: "Model", enum: model && !MODEL_MEMBERS.includes(model) ? [...MODEL_MEMBERS, model] : MODEL_MEMBERS, description: "A member of models.yaml; its harness comes with it." },
      summary: { type: "string", title: "Summary", description: "One plain line on what the unit is for; peers and the overseer read it." },
      brief: { type: ["string", "null"], title: "First brief", description: "The root's first task, or a seat's role. Its work comes from its parent." },
      spawn: {
        type: "array",
        title: "May spawn",
        uniqueItems: true,
        items: { type: "string", enum: TEMPLATES.map((t) => t.name) },
        description: "Definitions this seat may spawn (dashed edges on the map).",
      },
      author_tools: {
        type: "array",
        title: "Coding pipeline into",
        uniqueItems: true,
        items: { type: "string", enum: [...TOOLKITS, "timing_toolkit"] },
        description: "Toolkits this seat may brief new tools into.",
      },
    },
  } as const;
}

export const SEAT_UI_SCHEMA = {
  "ui:order": ["name", "definition", "parent", "model", "summary", "brief", "spawn", "author_tools"],
  summary: { "ui:widget": "textarea", "ui:options": { rows: 2 } },
  brief: { "ui:widget": "textarea", "ui:options": { rows: 5 } },
  spawn: { "ui:widget": "checkboxes", "ui:options": { inline: true } },
  author_tools: { "ui:widget": "checkboxes", "ui:options": { inline: true } },
  "ui:submitButtonOptions": { norender: true },
};
