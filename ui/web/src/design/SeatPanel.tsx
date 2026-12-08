// The open seat (row D; module ui_attention row D), shown in the floating inspector over the team map: the problems
// the last check placed on it, its form (`SeatForm`: hand-built, with "More fields" for the other edits), and Add
// child and Remove seat, which keep the tree.
import { AlertCircle, Plus, Trash2 } from 'lucide-react'
import { useTemplates } from '@/api/queries'
import { Button } from '@/components/ui/button'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import type { Problem } from '@/types/api'
import { SeatForm } from './SeatForm'
import { useDesign, useDesignStore } from './store'
import { addChild, problemSeat, spawnOf, removeSeat } from './team'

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
  const select = useDesign((s) => s.select)
  const store = useDesignStore()
  const templates = useTemplates()
  if (!seat) return null

  const problems = check.state === 'done' ? check.problems.filter((p) => problemSeat(p) === index) : []
  const children = spawnOf(seat, templates.data).filter((d) => templates.data?.[d] !== undefined)
  const isRoot = seat.parent == null

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
        <SeatProblems problems={problems} />
        {/* a new seat or a new topology starts the form over; a rename keeps it (the seat is held by index) */}
        <SeatForm key={`${generation}:${index}`} index={index} />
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
