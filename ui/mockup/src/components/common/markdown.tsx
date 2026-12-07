import { memo } from "react";
import { Streamdown } from "streamdown";
import { boxesToTags } from "@/lib/boxes";
import { cn } from "@/lib/utils";
import { ValueBox } from "./value-box";
import type { BoxKind } from "@/data/types";

type VBoxProps = { kind?: string; handle?: string; locator?: string; quoted?: string; children?: React.ReactNode };

function VBox({ kind, handle, locator, quoted, children }: VBoxProps) {
  return <ValueBox kind={(kind ?? "evidence") as BoxKind} handle={handle ?? ""} locator={locator || undefined} quoted={quoted === "1"} value={String(children ?? "")} />;
}

const components = { vbox: VBox } as Record<string, React.ComponentType<VBoxProps>>;

/** Agent text: markdown through streamdown, every ⟦box⟧ drawn as a ValueBox. */
export const Markdown = memo(function Markdown({ text, className }: { text: string; className?: string }) {
  return (
    <Streamdown
      mode="static"
      className={cn("md text-[13.5px] leading-[1.6] [&_p+p]:mt-2", className)}
      allowedTags={{ vbox: ["kind", "handle", "locator", "quoted"] }}
      components={components}
    >
      {boxesToTags(text)}
    </Streamdown>
  );
});
