// The command palette (module ui_attention, row P): shadcn's Command (cmdk) in its CommandDialog, named
// "Commands". Open while `usePalette.open` is set: ⌘K / Ctrl+K toggles it from anywhere on a page that renders it
// (one per page: RunPage, NewRunPage), the top bar's "Commands" button and "/" in the empty thread composer open
// it; Escape closes it. The page hands its groups in; the palette adds "View" (the theme, the sidebar) and "Go"
// (New run). While its text starts with "/" on a page that runs commands (`onCommand`, the run page while the run
// runs), its first item, always shown and selected, is "Run <text>" (call C-1). A palette opened by "/" whose "/"
// is erased closes, handing the keys back to the box it came from.
import { defaultFilter } from 'cmdk'
import { Moon, PanelLeftClose, PanelLeftOpen, Plus, SquareTerminal, Sun } from 'lucide-react'
import { useEffect, useMemo, useRef, type ReactNode } from 'react'
import { useNavigate } from 'react-router'
import {
  CommandDialog, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList, CommandShortcut,
} from '@/components/ui/command'
import { usePalette } from '@/store/palette'
import { sidebarOpen, useSidebarChoice } from '@/store/sidebar'
import { useTheme } from '@/store/theme'

export interface PaletteItem {
  /** Unique in the palette (React's key and cmdk's value); searched too. */
  id: string
  /** The words shown and searched. */
  label: string
  /** Shown muted after the label, and searched. */
  detail?: string
  /** More words it is found by. */
  keywords?: string[]
  icon?: ReactNode
  disabled?: boolean
  onSelect(): void
}

export interface PaletteGroup {
  heading: string
  items: PaletteItem[]
}

export interface CommandPaletteProps {
  /** The page's groups, first; an empty group is not drawn. */
  groups: PaletteGroup[]
  /** Runs a typed "/" command (the run page's handler); absent, the palette offers no "Run <text>". */
  onCommand?(text: string): void
  /** The word the "/" item reads for `text` ("Run" a command, "Send" words to the team); "Run" when absent. */
  verb?(text: string): string
}

/** cmdk's value of the "Run <text>" item. */
const RUN = '\u0000run'

export function CommandPalette({ groups, onCommand, verb }: CommandPaletteProps) {
  const open = usePalette((s) => s.open)
  const text = usePalette((s) => s.text)
  const navigate = useNavigate()
  const sidebar = sidebarOpen(useSidebarChoice((s) => s.open), useSidebarChoice((s) => s.folded))
  // what held focus when the palette opened, and the text it opened with
  const before = useRef<HTMLElement | null>(null)
  const openedWith = useRef('')
  const input = useRef<HTMLInputElement>(null)

  // ⌘K / Ctrl+K toggles it, wherever focus is
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== 'k' || !(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey) return
      // a confirmation holds the page (a Radix alertdialog makes the rest inert): the palette waits for it
      if (document.querySelector('[role="alertdialog"]')) return
      event.preventDefault()
      const palette = usePalette.getState()
      palette.setOpen(!palette.open)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const all = useMemo<PaletteGroup[]>(() => [
    ...groups,
    {
      heading: 'View',
      items: [
        { id: 'theme-light', label: 'Light theme', icon: <Sun />, onSelect: () => useTheme.getState().setTheme('light') },
        { id: 'theme-dark', label: 'Dark theme', icon: <Moon />, onSelect: () => useTheme.getState().setTheme('dark') },
        sidebar
          ? { id: 'sidebar', label: 'Collapse sidebar', icon: <PanelLeftClose />, onSelect: () => useSidebarChoice.getState().setOpen(false) }
          : { id: 'sidebar', label: 'Expand sidebar', icon: <PanelLeftOpen />, onSelect: () => useSidebarChoice.getState().setOpen(true) },
      ],
    },
    { heading: 'Go', items: [{ id: 'new-run', label: 'New run', icon: <Plus />, onSelect: () => navigate('/new') }] },
  ], [groups, navigate, sidebar])

  const choose = (action: () => void) => {
    usePalette.getState().setOpen(false)
    action()
  }
  const typed = onCommand !== undefined && text.trimStart().startsWith('/') ? text.trim() : null

  return (
    <CommandDialog
      open={open}
      onOpenChange={(next) => usePalette.getState().setOpen(next)}
      title="Commands"
      description="Run a command, open an agent or change the view. Type / to run a command as in the thread's box."
      modal={false}
      showCloseButton={false}
      className="top-[18%] translate-y-0 sm:max-w-xl"
      contentProps={{
        onOpenAutoFocus: (event) => {
          // still the element focused before the dialog took focus
          before.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
          openedWith.current = usePalette.getState().text
          // the box takes focus with the caret after the text it opened with (Radix would select it, and the
          // next key typed would replace the "/")
          event.preventDefault()
          const box = input.current
          box?.focus()
          box?.setSelectionRange(box.value.length, box.value.length)
        },
        onCloseAutoFocus: (event) => {
          // focus goes back where it was, unless a chosen item put it somewhere (an inspector's box, a
          // confirmation); a non-modal Radix dialog would hand it to a trigger this one does not have
          event.preventDefault()
          const active = document.activeElement
          if ((active === null || active === document.body) && before.current?.isConnected) before.current.focus()
        },
      }}
      commandProps={{
        loop: true,
        vimBindings: false,
        // "Run <text>" always matches, best; the rest as cmdk filters
        filter: (value, search, keywords) => (value === RUN ? 2 : defaultFilter(value, search, keywords)),
      }}
    >
      <CommandInput
        ref={input}
        placeholder="Type a command or search…"
        value={text}
        onValueChange={(value) => {
          // a palette "/" opened, its "/" erased: back to the box it came from, which takes the next keys
          if (value === '' && openedWith.current === '/') {
            openedWith.current = ''
            usePalette.getState().setOpen(false)
            return
          }
          usePalette.getState().setText(value)
        }}
      />
      <CommandList className="max-h-[min(420px,60vh)]">
        <CommandEmpty>No command matches.</CommandEmpty>
        {typed !== null && (
          // in a group of its own: the filter scores it above any other match, so cmdk shows it, counts it and
          // orders its group first
          <CommandGroup heading="Command">
            <CommandItem value={RUN} onSelect={() => choose(() => onCommand?.(typed))}>
              <SquareTerminal />
              <span className="truncate">{verb?.(typed) ?? 'Run'} <span className="font-mono">{typed}</span></span>
              <CommandShortcut>↵</CommandShortcut>
            </CommandItem>
          </CommandGroup>
        )}
        {all.filter((g) => g.items.length > 0).map((g) => (
          <CommandGroup key={g.heading} heading={g.heading}>
            {g.items.map((item) => (
              <CommandItem
                key={item.id}
                // the id is cmdk's identity (two equal labels, as two seats of one name, stay two items); the
                // label and detail are what it is found by
                value={item.id}
                keywords={[item.label, ...(item.detail ? [item.detail] : []), ...(item.keywords ?? [])]}
                disabled={item.disabled}
                onSelect={() => choose(item.onSelect)}
              >
                {item.icon}
                <span className="truncate">{item.label}</span>
                {/* a space between: the option's name reads "a1 analyst · working" */}
                {item.detail && <>{' '}<span className="truncate text-xs text-muted-foreground">{item.detail}</span></>}
              </CommandItem>
            ))}
          </CommandGroup>
        ))}
      </CommandList>
    </CommandDialog>
  )
}
