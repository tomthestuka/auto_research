import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { BOX_LETTER, BOX_MEANING } from "@/lib/boxes";
import type { BoxKind } from "@/data/types";

const BORDER: Record<BoxKind, string> = {
  evidence: "1px solid",
  choice: "1px dashed",
  fixed: "1px dotted",
  paper: "3px double",
};

/** One cited value in its box, drawn as report.html draws it: colour, border style and letter. */
export function ValueBox({ kind, value, handle, locator, quoted }: { kind: BoxKind; value: string; handle: string; locator?: string; quoted?: boolean }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          data-box={kind}
          className="mx-px inline-flex cursor-pointer items-baseline gap-[3px] rounded-[4px] px-[3px] align-baseline font-mono text-[0.86em] leading-[1.35] tabular-nums transition-[filter] hover:brightness-95 focus-visible:outline-2 dark:hover:brightness-125"
          style={{ color: `var(--box-${kind})`, background: `var(--box-${kind}-bg)`, border: `${BORDER[kind]} var(--box-${kind})` }}
        >
          <span className="text-[0.68em] font-semibold opacity-80">{BOX_LETTER[kind]}</span>
          <span>{quoted ? `“${value}”` : value}</span>
        </button>
      </TooltipTrigger>
      <TooltipContent side="top" className="max-w-80 text-left">
        <div className="mb-1 flex items-center gap-1.5 font-medium capitalize">
          <span className="inline-block size-2 rounded-[2px]" style={{ background: `var(--box-${kind})` }} />
          {kind}
        </div>
        <p className="opacity-85">{BOX_MEANING[kind]}.</p>
        <p className="mt-1.5 font-mono text-[11px] opacity-90">
          {handle}
          {locator ? ` · ${locator}` : ""}
        </p>
        <p className="mt-1 text-[11px] opacity-70">Click to open the receipt and its chain.</p>
      </TooltipContent>
    </Tooltip>
  );
}
