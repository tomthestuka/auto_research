# ui/theme

`theme.css` holds every colour, radius and font of the UI (contract D). `ui/web` and `ui/mockup` import it
after Tailwind and define no colours of their own:

```css
@import "tailwindcss";
@import "tw-animate-css";
@import "../../theme/theme.css";   /* path from the app's src/ */
```

Dark mode is the class `dark` on `<html>`. Each variable below has a Tailwind colour `--color-<name>`, so
`bg-card`, `text-muted-foreground` and `border-status-failed` work as classes.

- **shadcn/ui names** (shadcn's meanings): `--background`, `--foreground`, `--card`, `--popover`, `--primary`,
  `--secondary`, `--muted`, `--accent`, `--destructive` (each with `-foreground`), `--border`, `--input`,
  `--ring`, `--chart-1`…`--chart-5`, `--sidebar*`, `--radius`.
- **`--canvas`, `--canvas-dot`**: the map's background and its dot grid.
- **Unit status** `--status-<value>`, values `not_started` (grey), `working` (blue, pulsing), `waiting`
  (amber), `filed` (green), `failed` (red), `stopped` (dark grey): the solid colour for a dot, border or
  edge. `--status-<value>-fg` is text on the tint, `--status-<value>-bg` the tint behind a box.
- **Value boxes** `--box-<kind>`, kinds `evidence` (E, solid border), `choice` (C, dashed), `fixed`
  (F, dotted), `paper` (P, double): the box's text and border; `--box-<kind>-bg` its fill. Equal to
  `report.html`'s, so a value reads the same in the UI and the report.
- **`--animate-status-pulse`** (`animate-status-pulse`): the working dot's pulse.
- **Fonts** `--font-sans` (Inter Variable) and `--font-mono` (JetBrains Mono Variable), falling back to
  system fonts; an app loads them with `@fontsource-variable/inter` and `@fontsource-variable/jetbrains-mono`.
