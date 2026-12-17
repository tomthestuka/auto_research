// The split of a page's work area (module ui_launch_nav row P1; main's ruling, option 1): the map, then the panel of
// the selected agent or seat while one is open, then the page's dock (the run's conversation, the new run's request).
// From `xl` the panel is a pane beside the map, drawn as a card, between the map and the dock; a handle between them
// (a `separator` named "Resize agent panel", movable by the arrow keys) sizes it, within bounds that keep the map
// usable, and the width is kept in this browser (react-resizable-panels' `useDefaultLayout`, localStorage). Below `xl`
// the panel takes the dock's place and the dock is not drawn, kept mounted so what was typed in it stays (report 6: a
// panel laid over the dock let its time show through). The map is always the group's first pane, one element, so
// opening a panel never remounts the map: its fit runs again at the pane's new width (`AgentMap`).
import { useMemo, type ReactNode } from 'react'
import { useDefaultLayout } from 'react-resizable-panels'
import { useWide } from '@/common/FloatingPanel'
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from '@/components/ui/resizable'

/** The panel's width when nothing was kept, in percent of the map and panel together. */
const PANEL_DEFAULT = 42
/** The bounds that keep the map usable beside the panel, in percent of the same. */
const PANEL_MIN = 28
const PANEL_MAX = 62
/** The pane of the map, never narrower than this share. */
const MAP_MIN = 30

export interface PanelSplitProps {
  /** Names the saved layout: one per page. */
  id: string
  /** The map. */
  map: ReactNode
  /** The open panel (a `FloatingPanel`), or null while none is open. */
  panel: ReactNode | null
  /** The page's dock: a fixed-width `aside`. */
  dock: ReactNode
}

export function PanelSplit({ id, map, panel, dock }: PanelSplitProps) {
  const wide = useWide()
  const open = panel !== null
  const beside = open && wide
  const panelIds = useMemo(() => (beside ? ['map', 'panel'] : ['map']), [beside])
  const { defaultLayout, onLayoutChanged } = useDefaultLayout({
    id: `auto_research.split.${id}`, panelIds, onlySaveAfterUserInteractions: true,
  })
  const kept = beside ? defaultLayout?.panel : undefined
  return (
    <div className="flex min-h-0 flex-1">
      <ResizablePanelGroup id={id} orientation="horizontal" className="min-w-0 flex-1" defaultLayout={defaultLayout} onLayoutChanged={onLayoutChanged}>
        <ResizablePanel id="map" minSize={`${MAP_MIN}%`} className="flex h-full overflow-hidden!">{map}</ResizablePanel>
        {beside && <ResizableHandle aria-label="Resize agent panel" />}
        {beside && (
          <ResizablePanel
            id="panel"
            defaultSize={`${kept ?? PANEL_DEFAULT}%`}
            minSize={`${PANEL_MIN}%`}
            maxSize={`${PANEL_MAX}%`}
            className="flex h-full overflow-hidden! bg-canvas p-3 pl-2"
          >
            {panel}
          </ResizablePanel>
        )}
      </ResizablePanelGroup>
      {open && !wide && <aside className="flex w-[360px] shrink-0 border-l bg-canvas p-3">{panel}</aside>}
      {/* not drawn while the panel stands in its place below xl; kept mounted */}
      <div hidden={open && !wide} className="contents">{dock}</div>
    </div>
  )
}
