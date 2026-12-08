// The open seat (row D): its form is RJSF over the server's seat schema as sent (never rewritten here: unions keep
// their branches); a uiSchema orders the fields, makes the brief a text area and shows each template value as a
// placeholder. No browser validation is shown: the server's check judges; the validator only tells RJSF which branch
// of a union a value matches. Add child and Remove seat keep the tree.
import Form from '@rjsf/shadcn'
import type { IChangeEvent } from '@rjsf/core'
import type { RJSFSchema, UiSchema } from '@rjsf/utils'
import { AlertCircle, FlaskConical, Plus, Trash2 } from 'lucide-react'
import { useMemo } from 'react'
import { useSeatSchema, useTemplates } from '@/api/queries'
import { DEFINITION_ICON } from '@/map/AgentMap'
import { errorText } from '@/api/client'
import { Button } from '@/components/ui/button'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import type { Problem, SeatSpec, Templates, UnitDefinition } from '@/types/api'
import { useDesign, useDesignStore } from './store'
import { addChild, problemSeat, removeSeat, spawnOf } from './team'
import { seatValidator } from './validator'

/** Template fields shown as the placeholder of their (empty) edit. */
const PLACEHOLDER_FIELDS = ['summary', 'model', 'prompt', 'report', 'source'] as const
/** Object fields: an edit replaces the template's whole object (the server applies `{**template, **edits}`), so the
 *  template's value is shown beside the (empty) edit, which would otherwise read as the seat's value. */
const OBJECT_FIELDS = ['grant', 'reach', 'caps'] as const

function seatUiSchema(seat: SeatSpec, templates: Templates | undefined): UiSchema {
  const template: Partial<UnitDefinition> = templates?.[seat.definition] ?? {}
  const edits: UiSchema = {
    'ui:order': ['model', 'summary', 'grant', '*'],
    'ui:description': `Edits over the ${seat.definition} template: a field left empty keeps the template's value; an object field (grant, reach, caps) you edit replaces the template's whole object, its unset parts taking their defaults.`,
  }
  for (const field of PLACEHOLDER_FIELDS) {
    const value = template[field]
    if (typeof value === 'string') edits[field] = { 'ui:placeholder': value }
  }
  for (const field of OBJECT_FIELDS) {
    if (field in template) {
      edits[field] = { 'ui:description': `The template's ${field}, kept while this edit is empty: ${JSON.stringify(template[field])}. An edit replaces it whole.` }
    }
  }
  return {
    'ui:order': ['name', 'definition', 'parent', 'human', 'brief', 'edits', '*'],
    'ui:submitButtonOptions': { norender: true },
    // a cleared text stays text ('') in the form: RJSF's default (undefined) would switch a union to its null branch
    // mid-typing; an emptied brief is sent as null (team.sendable),
    // and a cleared name would drop the key (the server judges ''); the brief's text branch (the first) is a text area
    name: { 'ui:emptyValue': '' },
    parent: { anyOf: [{ 'ui:emptyValue': '' }, {}] },
    brief: { anyOf: [{ 'ui:widget': 'textarea', 'ui:emptyValue': '' }, {}] },
    edits,
  }
}

function SeatProblems({ problems }: { problems: Problem[] }) {
  if (problems.length === 0) return null
  return (
    <div className="mb-4 space-y-1.5 rounded-lg border border-destructive/30 bg-destructive/5 p-3">
      {problems.map((p, i) => (
        <p key={`${p.path}-${i}`} className="flex gap-2 text-[12.5px] leading-snug text-destructive">
          <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
          <span><span className="font-mono text-[11px] opacity-80">{p.path}</span> {p.message}</span>
        </p>
      ))}
    </div>
  )
}

export function SeatPanel({ index }: { index: number }) {
  const seat = useDesign((s) => s.topology?.seats[index])
  const generation = useDesign((s) => s.generation)
  const check = useDesign((s) => s.check)
  const editTopology = useDesign((s) => s.editTopology)
  const editSeat = useDesign((s) => s.editSeat)
  const select = useDesign((s) => s.select)
  const store = useDesignStore()
  const schema = useSeatSchema()
  const templates = useTemplates()
  const uiSchema = useMemo(() => (seat ? seatUiSchema(seat, templates.data) : {}), [seat, templates.data])
  if (!seat) return null

  const problems = check.state === 'done' ? check.problems.filter((p) => problemSeat(p) === index) : []
  const children = spawnOf(seat, templates.data).filter((d) => templates.data?.[d] !== undefined)
  const isRoot = seat.parent == null
  const Icon = DEFINITION_ICON[seat.definition] ?? FlaskConical

  return (
    <div className="flex h-full min-h-0 flex-col">
      <p className="flex items-center gap-2 border-b px-4 py-2.5 text-[12px] text-muted-foreground">
        <Icon aria-hidden="true" className="size-3.5 shrink-0" />
        <span>{isRoot ? 'The root: it holds the human edge.' : `Starting child of ${seat.parent}.`}</span>
      </p>
      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
        <SeatProblems problems={problems} />
        {schema.isError ? (
          <p role="alert" className="text-[13px] text-destructive">The seat form could not be read: {errorText(schema.error)}</p>
        ) : !schema.data ? (
          <p className="text-[13px] text-muted-foreground">Loading the seat form…</p>
        ) : (
          <div className="seat-form">
          <Form
            // a new seat or a new topology starts the form over; a rename keeps it (the seat is held by index)
            key={`${generation}:${index}`}
            schema={schema.data as RJSFSchema}
            uiSchema={uiSchema}
            formData={seat}
            validator={seatValidator}
            noValidate
            liveValidate={false}
            showErrorList={false}
            // the form shows what the seat holds: no default is written into it
            experimental_defaultFormStateBehavior={{ emptyObjectFields: 'skipDefaults' }}
            onChange={(event: IChangeEvent<SeatSpec>) => {
              if (event.formData) editSeat(index, event.formData as SeatSpec)
            }}
          />
          </div>
        )}
      </div>
      <div className="flex items-center gap-1 border-t px-4 py-2.5">
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="outline" size="sm" disabled={children.length === 0} title={children.length === 0 ? 'Its grant spawns no definition' : undefined}>
              <Plus /> Add child
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className="w-72">
            <DropdownMenuLabel className="text-xs text-muted-foreground">A starting child its grant allows</DropdownMenuLabel>
            {children.map((definition) => {
              const summary = templates.data?.[definition]?.summary
              return (
                <DropdownMenuItem
                  key={definition}
                  onSelect={() => {
                    editTopology((t) => addChild(t, seat.name, definition))
                    // the new seat is the last one
                    select((store.getState().topology?.seats.length ?? 1) - 1)
                  }}
                  className="flex-col items-start gap-0.5"
                >
                  <span className="font-medium">{definition}</span>{' '}
                  {typeof summary === 'string' && <span className="text-[11.5px] leading-snug text-muted-foreground">{summary}</span>}
                </DropdownMenuItem>
              )
            })}
          </DropdownMenuContent>
        </DropdownMenu>
        {!isRoot && (
          <Button
            variant="ghost"
            size="sm"
            className="ml-auto text-muted-foreground hover:text-destructive"
            onClick={() => {
              editTopology((t) => removeSeat(t, index))
              select(null)
            }}
          >
            <Trash2 /> Remove seat
          </Button>
        )}
      </div>
    </div>
  )
}
