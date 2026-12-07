import Form from "@rjsf/shadcn";
import validator from "@rjsf/validator-ajv8";
import { AlertCircle, Trash2 } from "lucide-react";
import { useStore } from "@/data/store";
import { SEAT_UI_SCHEMA, TEMPLATES, seatSchema } from "@/data/design";
import { Button } from "@/components/ui/button";
import { DEF_ICON } from "./topology-map";
import type { SeatSpec } from "@/data/types";
import type { RJSFSchema } from "@rjsf/utils";

interface SeatForm {
  name: string;
  definition: string;
  parent: string | null;
  model?: string;
  summary?: string;
  brief?: string | null;
  spawn?: string[];
  author_tools?: string[];
}

const toForm = (s: SeatSpec): SeatForm => {
  const tpl = TEMPLATES.find((t) => t.name === s.definition);
  return {
    name: s.name,
    definition: s.definition,
    parent: s.parent,
    model: s.edits.model ?? tpl?.model,
    summary: s.edits.summary ?? tpl?.summary,
    brief: s.brief ?? "",
    spawn: s.edits.grant?.spawn ?? tpl?.grant.spawn ?? [],
    author_tools: s.edits.grant?.author_tools ?? [],
  };
};

const fromForm = (f: SeatForm, old: SeatSpec): SeatSpec => ({
  ...old,
  name: f.name,
  definition: f.definition,
  parent: f.parent ?? null,
  brief: f.brief || null,
  edits: { ...old.edits, model: f.model, summary: f.summary, grant: { spawn: f.spawn ?? [], author_tools: f.author_tools ?? [] } },
});

/** The selected seat's form (RJSF over the seat's JSON Schema), beside the map. */
export function SeatPanel() {
  const { topology, seat, openSeat, setTopology, check } = useStore();
  const idx = topology.seats.findIndex((s) => s.name === seat);
  if (idx < 0) return null;
  const spec = topology.seats[idx];
  const Icon = DEF_ICON[spec.definition];
  const problems = (check?.problems ?? []).filter((p) => p.seat === spec.name);
  const schema = seatSchema(topology.seats.map((s) => s.name), spec.name, spec.edits.model) as unknown as RJSFSchema;

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-center gap-2 border-b px-4 py-2.5 text-[12px] text-muted-foreground">
        {Icon && <Icon className="size-3.5" />}
        <span>{spec.human ? "The root: it holds the human edge" : `Starting child of ${spec.parent}`}</span>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
        {problems.length > 0 && (
          <div className="mb-4 space-y-1.5 rounded-lg border border-destructive/30 bg-destructive/5 p-3">
            {problems.map((p) => (
              <p key={p.path} className="flex gap-2 text-[12.5px] leading-snug text-destructive">
                <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
                <span>
                  <span className="font-mono text-[11px] opacity-80">{p.path.split(".").slice(2).join(".")}</span> {p.message}
                </span>
              </p>
            ))}
          </div>
        )}
        <div className="seat-form">
          <Form
            schema={schema}
            uiSchema={SEAT_UI_SCHEMA}
            formData={toForm(spec)}
            validator={validator}
            liveValidate={false}
            onChange={(e) => {
              const next = [...topology.seats];
              next[idx] = fromForm(e.formData as SeatForm, spec);
              setTopology({ ...topology, seats: next });
              if (e.formData.name !== spec.name) openSeat(e.formData.name);
            }}
          />
        </div>
      </div>
      {!spec.human && (
        <div className="border-t px-4 py-2.5">
          <Button
            variant="ghost"
            size="sm"
            className="text-muted-foreground hover:text-destructive"
            onClick={() => {
              setTopology({ ...topology, seats: topology.seats.filter((s) => s.name !== spec.name).map((s) => (s.parent === spec.name ? { ...s, parent: spec.parent } : s)) });
              openSeat(null);
            }}
          >
            <Trash2 /> Remove seat
          </Button>
        </div>
      )}
    </div>
  );
}
