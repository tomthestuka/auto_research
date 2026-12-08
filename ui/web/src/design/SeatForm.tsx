// The open seat's form (module ui_attention, row D): hand-built on shadcn inputs, one plain help line per control
// as its accessible description. It covers the seat's own fields (name, definition, parent, the root's human edge,
// brief) and the edits a person makes most (model, summary, the grant); "More fields" keeps the schema's form (RJSF
// over the server's seat schema) for the other edits only (main's ruling 4). An untouched control writes nothing
// into the seat; touching any grant control writes the whole grant, the effective one with the change. No browser
// validation: the server's check judges.
import Form from '@rjsf/shadcn'
import type { IChangeEvent } from '@rjsf/core'
import type { RJSFSchema, UiSchema } from '@rjsf/utils'
import { ChevronRight } from 'lucide-react'
import { useEffect, useId, useMemo, useState, type ReactNode } from 'react'
import { errorText } from '@/api/client'
import { useModels, useSeatSchema, useTemplates } from '@/api/queries'
import { Checkbox } from '@/components/ui/checkbox'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import { Textarea } from '@/components/ui/textarea'
import type { SeatSpec, Templates, UnitDefinition } from '@/types/api'
import { useDesign, useDesignStore } from './store'
import { seatValidator } from './validator'

/** The edits the hand-built form holds; "More fields" shows every other key of the seat schema's `edits`. */
export const COVERED_EDITS = ['model', 'summary', 'grant'] as const
/** The Model select's value for "no edit: the template's model" (a Radix item cannot hold ''). */
const TEMPLATE_MODEL = '__template__'

type Edits = Record<string, unknown>

const stringList = (value: unknown): string[] =>
  Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : []
/** "a, b,,c " → ["a", "b", "c"]. */
const parseList = (text: string): string[] => text.split(',').map((s) => s.trim()).filter(Boolean)
const sameList = (a: string[], b: string[]) => a.length === b.length && a.every((v, i) => v === b[i])

/** The grant a seat runs with: its edit when its edits name one (null: none, so an empty object), else its
 *  template's. */
export function effectiveGrant(seat: SeatSpec, templates: Templates | undefined): Edits {
  const edits = (seat.edits ?? {}) as Edits
  const grant = 'grant' in edits ? edits.grant : templates?.[seat.definition]?.grant
  return grant && typeof grant === 'object' && !Array.isArray(grant) ? { ...(grant as Edits) } : {}
}

/** The seat schema's `edits` without the keys the hand-built form covers, as a root schema of its own (the
 *  `$defs` kept, so its references resolve). */
export function otherEditsSchema(seatSchema: RJSFSchema): RJSFSchema {
  const edits = (seatSchema.properties?.edits ?? {}) as RJSFSchema
  const properties = { ...(edits.properties ?? {}) } as Record<string, unknown>
  for (const key of COVERED_EDITS) delete properties[key]
  const { title: _title, description: _description, ...rest } = edits
  return { ...rest, type: 'object', properties, $defs: seatSchema.$defs } as RJSFSchema
}

/** Template fields shown as the placeholder of their (empty) edit. */
const PLACEHOLDER_FIELDS = ['prompt', 'report', 'source'] as const
/** Object fields: an edit replaces the template's whole object, so the template's value is said beside it. */
const OBJECT_FIELDS = ['reach', 'caps'] as const

type Node = Record<string, unknown>

/** A union branch said in plain words (RJSF's own label is "<Field> option <n>"). */
function branchLabel(branch: Node, defs: Node): string {
  const ref = typeof branch.$ref === 'string' ? (defs[branch.$ref.replace('#/$defs/', '')] as Node | undefined) : undefined
  const node = ref ?? branch
  if ('const' in node) return String(node.const)
  if (Array.isArray(node.enum) && node.enum.length === 1) return String(node.enum[0])
  switch (node.type) {
    case 'null': return 'None'
    case 'string': return 'Text'
    case 'integer':
    case 'number': return 'Number'
    case 'boolean': return 'Yes or no'
    case 'array': return 'List'
    default: return 'Values'
  }
}

/** The uiSchema naming every union's branches under `node`, through objects and `$defs` references. */
function unionLabels(node: Node, defs: Node, depth = 0): UiSchema {
  if (depth > 6) return {}
  const ref = typeof node.$ref === 'string' ? (defs[node.$ref.replace('#/$defs/', '')] as Node | undefined) : undefined
  const target = ref ?? node
  const ui: UiSchema = {}
  for (const key of ['anyOf', 'oneOf'] as const) {
    const branches = target[key]
    if (Array.isArray(branches)) {
      ui[key] = branches.map((b: Node) => ({ ...unionLabels(b, defs, depth + 1), 'ui:title': branchLabel(b, defs) }))
    }
  }
  const properties = target.properties as Record<string, Node> | undefined
  for (const [name, child] of Object.entries(properties ?? {})) {
    const inner = unionLabels(child, defs, depth + 1)
    if (Object.keys(inner).length > 0) ui[name] = inner
  }
  return ui
}

function otherUiSchema(template: Partial<UnitDefinition>, rest: RJSFSchema | null): UiSchema {
  const ui: UiSchema = {
    ...(rest ? unionLabels(rest as Node, (rest.$defs ?? {}) as Node) : {}),
    'ui:submitButtonOptions': { norender: true },
  }
  for (const field of PLACEHOLDER_FIELDS) {
    const value = template[field]
    if (typeof value !== 'string') continue
    const own = (ui[field] ?? {}) as UiSchema
    // a union's text box reads its branch's uiSchema
    ui[field] = { ...own, 'ui:placeholder': value, ...(own.anyOf ? { anyOf: own.anyOf.map((b: UiSchema) => ({ ...b, 'ui:placeholder': value })) } : {}) }
  }
  for (const field of OBJECT_FIELDS) {
    if (field in template) {
      ui[field] = { ...ui[field], 'ui:description': `The template's ${field}, kept while this edit is empty: ${JSON.stringify(template[field])}. An edit replaces it whole.` }
    }
  }
  return ui
}

const pick = (edits: Edits, keys: readonly string[], keep: boolean): Edits =>
  Object.fromEntries(Object.entries(edits).filter(([k, v]) => keys.includes(k) === keep && v !== undefined))

/** A label, its control and one line of help; the control names the help as its description. */
function Field({ id, label, help, children }: { id: string; label: string; help: string; children: ReactNode }) {
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id} className="text-[13px]">{label}</Label>
      {children}
      <p id={`${id}-help`} className="text-[11.5px] leading-snug text-muted-foreground">{help}</p>
    </div>
  )
}

/** "More fields": RJSF over the other edits, closed until asked. */
function MoreFields({ index, seat, template }: { index: number; seat: SeatSpec; template: Partial<UnitDefinition> }) {
  const editSeat = useDesign((s) => s.editSeat)
  const store = useDesignStore()
  const schema = useSeatSchema()
  const generation = useDesign((s) => s.generation)
  const [open, setOpen] = useState(false)
  const rest = useMemo(() => (schema.data ? otherEditsSchema(schema.data as RJSFSchema) : null), [schema.data])
  const uiSchema = useMemo(() => otherUiSchema(template, rest), [template, rest])
  const edits = seat.edits as Edits | undefined
  const formData = useMemo(() => pick(edits ?? {}, COVERED_EDITS, false), [edits])
  return (
    <Collapsible open={open} onOpenChange={setOpen} className="border-t pt-3">
      <CollapsibleTrigger className="group flex items-center gap-1 rounded-sm text-[13px] font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring/50">
        <ChevronRight aria-hidden="true" className="size-3.5 transition-transform group-data-[state=open]:rotate-90" />
        More fields
      </CollapsibleTrigger>
      <CollapsibleContent className="pt-3">
        <p className="mb-3 text-[11.5px] leading-snug text-muted-foreground">
          Other edits over the {seat.definition} template: a field left empty keeps the template's value; an object
          you edit (reach, caps) replaces the template's whole object.
        </p>
        {schema.isError ? (
          <p role="alert" className="text-[13px] text-destructive">The other fields could not be read: {errorText(schema.error)}</p>
        ) : !rest ? (
          <p className="text-[13px] text-muted-foreground">Loading the other fields…</p>
        ) : (
          <div className="seat-form">
            <Form
              // a new topology starts the form over
              key={`${generation}:${index}`}
              schema={rest}
              uiSchema={uiSchema}
              formData={formData}
              validator={seatValidator}
              noValidate
              liveValidate={false}
              showErrorList={false}
              // the form shows what the seat holds: no default is written into it
              experimental_defaultFormStateBehavior={{ emptyObjectFields: 'skipDefaults' }}
              onChange={(event: IChangeEvent<Edits>) => {
                const current = store.getState().topology?.seats[index]
                if (!current || !event.formData) return
                const covered = pick((current.edits ?? {}) as Edits, COVERED_EDITS, true)
                editSeat(index, { ...current, edits: { ...covered, ...pick(event.formData, COVERED_EDITS, false) } })
              }}
            />
          </div>
        )}
      </CollapsibleContent>
    </Collapsible>
  )
}

export function SeatForm({ index }: { index: number }) {
  const id = useId()
  const seat = useDesign((s) => s.topology?.seats[index])
  const seats = useDesign((s) => s.topology?.seats)
  const editSeat = useDesign((s) => s.editSeat)
  const templates = useTemplates()
  const models = useModels()

  const grant = seat ? effectiveGrant(seat, templates.data) : {}
  const tools = stringList(grant.author_tools)
  // the author tools as typed: a trailing comma or space stays while the list it reads is the grant's
  const [toolsText, setToolsText] = useState(tools.join(', '))
  const toolsKey = tools.join('\u0000')
  useEffect(() => {
    setToolsText((text) => (sameList(parseList(text), tools) ? text : tools.join(', ')))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [toolsKey])

  if (!seat) return null
  const template: Partial<UnitDefinition> = templates.data?.[seat.definition] ?? {}
  const edits = (seat.edits ?? {}) as Edits
  const isRoot = seat.parent == null

  const update = (patch: Partial<SeatSpec>) => editSeat(index, { ...seat, ...patch })
  const setEdit = (key: string, value: unknown) => {
    const next = { ...edits }
    if (value === undefined) delete next[key]
    else next[key] = value
    update({ edits: next })
  }
  const setGrant = (patch: Edits) => setEdit('grant', { ...grant, ...patch })

  const definitions = Object.keys(templates.data ?? {})
  const definitionOptions = definitions.includes(seat.definition) ? definitions : [seat.definition, ...definitions]
  const parentOptions = [...new Set((seats ?? []).filter((_, i) => i !== index).map((s) => s.name).filter(Boolean))]
  if (seat.parent && !parentOptions.includes(seat.parent)) parentOptions.unshift(seat.parent)

  const templateModel = typeof template.model === 'string' ? template.model : undefined
  const role = templateModel?.split('/')[0]
  const modelOptions = role ? (models.data?.[role] ?? []).map((member) => `${role}/${member}`) : []
  const model = typeof edits.model === 'string' ? edits.model : undefined
  if (model && !modelOptions.includes(model)) modelOptions.unshift(model)

  const spawn = stringList(grant.spawn)
  const spawnOptions = [...definitions, ...spawn.filter((d) => !definitions.includes(d))]
  const cap = (key: 'max_agents' | 'max_depth') => {
    const value = grant[key]
    return typeof value === 'number' ? String(value) : ''
  }
  const setCap = (key: 'max_agents' | 'max_depth', text: string) => setGrant({ [key]: text === '' ? null : Number(text) })
  const help = (name: string) => ({ 'aria-describedby': `${id}-${name}-help` })

  return (
    <div className="space-y-5">
      <Field id={`${id}-name`} label="Name" help="Unique in the run: letters, digits and underscores, starting with a letter.">
        <Input id={`${id}-name`} value={seat.name} onChange={(e) => update({ name: e.target.value })} {...help('name')} />
      </Field>
      <Field id={`${id}-definition`} label="Definition" help="The template the seat starts from.">
        <Select value={seat.definition} onValueChange={(definition) => update({ definition })}>
          <SelectTrigger id={`${id}-definition`} className="w-full" {...help('definition')}><SelectValue /></SelectTrigger>
          <SelectContent>
            {definitionOptions.map((d) => <SelectItem key={d} value={d}>{d}</SelectItem>)}
          </SelectContent>
        </Select>
      </Field>
      {!isRoot && (
        <Field id={`${id}-parent`} label="Parent" help="The seat it reports to, which gives it its work.">
          <Select value={seat.parent || undefined} onValueChange={(parent) => update({ parent })}>
            <SelectTrigger id={`${id}-parent`} className="w-full" {...help('parent')}><SelectValue placeholder="Choose a seat" /></SelectTrigger>
            <SelectContent>
              {parentOptions.map((p) => <SelectItem key={p} value={p}>{p}</SelectItem>)}
            </SelectContent>
          </Select>
        </Field>
      )}
      {isRoot && (
        <div className="space-y-1.5">
          <div className="flex items-center justify-between gap-3">
            <Label htmlFor={`${id}-human`} className="text-[13px]">Human edge</Label>
            <Switch id={`${id}-human`} checked={seat.human ?? false} onCheckedChange={(human) => update({ human })} {...help('human')} />
          </div>
          <p id={`${id}-human-help`} className="text-[11.5px] leading-snug text-muted-foreground">
            Its reports come to you and your reply starts its next turn.
          </p>
        </div>
      )}
      <Field id={`${id}-model`} label="Model" help="The model it runs on: the template's unless you choose one.">
        <Select value={model ?? TEMPLATE_MODEL} onValueChange={(v) => setEdit('model', v === TEMPLATE_MODEL ? undefined : v)}>
          <SelectTrigger id={`${id}-model`} className="w-full" {...help('model')}><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value={TEMPLATE_MODEL}>Template's ({templateModel ?? 'none'})</SelectItem>
            {modelOptions.map((m) => <SelectItem key={m} value={m}>{m}</SelectItem>)}
          </SelectContent>
        </Select>
      </Field>
      <Field id={`${id}-summary`} label="Summary" help="One plain line on what it is for, shown to the units that may spawn it.">
        <Input
          id={`${id}-summary`}
          value={typeof edits.summary === 'string' ? edits.summary : ''}
          placeholder={typeof template.summary === 'string' ? template.summary : undefined}
          onChange={(e) => setEdit('summary', e.target.value === '' ? undefined : e.target.value)}
          {...help('summary')}
        />
      </Field>
      <Field id={`${id}-brief`} label="Brief" help="Its first task, as a parent would write it; empty for none.">
        <Textarea
          id={`${id}-brief`}
          value={seat.brief ?? ''}
          onChange={(e) => update({ brief: e.target.value })}
          className="min-h-24 resize-y text-[13px]"
          {...help('brief')}
        />
      </Field>
      <div role="group" aria-labelledby={`${id}-spawn`} {...help('spawn')} className="space-y-1.5">
        <p id={`${id}-spawn`} className="text-[13px] font-medium">May spawn</p>
        <div className="flex flex-wrap gap-x-4 gap-y-2">
          {spawnOptions.map((d) => (
            <div key={d} className="flex items-center gap-1.5">
              <Checkbox
                id={`${id}-spawn-${d}`}
                checked={spawn.includes(d)}
                onCheckedChange={(on) => setGrant({ spawn: on === true ? [...spawn, d] : spawn.filter((x) => x !== d) })}
              />
              <Label htmlFor={`${id}-spawn-${d}`} className="text-[13px] font-normal">{d}</Label>
            </div>
          ))}
        </div>
        <p id={`${id}-spawn-help`} className="text-[11.5px] leading-snug text-muted-foreground">
          The definitions it may start as children during the run.
        </p>
      </div>
      <Field id={`${id}-tools`} label="Author tools" help="Toolkits it may have new tools written into, comma-separated; empty for none.">
        <Input
          id={`${id}-tools`}
          value={toolsText}
          onChange={(e) => {
            setToolsText(e.target.value)
            setGrant({ author_tools: parseList(e.target.value) })
          }}
          {...help('tools')}
        />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field id={`${id}-agents`} label="Agents" help="Its spawns stop once the run holds this many agents; empty: the run's cap.">
          <Input id={`${id}-agents`} type="number" min={1} step={1} value={cap('max_agents')} placeholder="the run's"
            onChange={(e) => setCap('max_agents', e.target.value)} className="tabular-nums" {...help('agents')} />
        </Field>
        <Field id={`${id}-depth`} label="Depth" help="At most this many generations below the starting seats; empty: the run's cap.">
          <Input id={`${id}-depth`} type="number" min={1} step={1} value={cap('max_depth')} placeholder="the run's"
            onChange={(e) => setCap('max_depth', e.target.value)} className="tabular-nums" {...help('depth')} />
        </Field>
      </div>
      <MoreFields index={index} seat={seat} template={template} />
    </div>
  )
}
