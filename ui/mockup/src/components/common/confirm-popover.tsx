import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverAnchor, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

interface Props {
  title: string;
  body: React.ReactNode;
  confirm: string;
  destructive?: boolean;
  onConfirm: () => void;
  children?: React.ReactNode; // the trigger; absent: anchored and opened from outside
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  side?: "top" | "bottom" | "left" | "right";
  align?: "start" | "center" | "end";
}

/** A small confirmation next to the button that asked for it (stop, resume). */
export function ConfirmPopover({ title, body, confirm, destructive, onConfirm, children, open, onOpenChange, side = "bottom", align = "end" }: Props) {
  const [own, setOwn] = useState(false);
  const isOpen = open ?? own;
  const setOpen = onOpenChange ?? setOwn;
  return (
    <Popover open={isOpen} onOpenChange={setOpen}>
      {children ? <PopoverTrigger asChild>{children}</PopoverTrigger> : <PopoverAnchor />}
      <PopoverContent side={side} align={align} className="w-80 p-4">
        <p className="text-sm font-semibold">{title}</p>
        <div className="mt-1.5 text-[13px] leading-relaxed text-muted-foreground">{body}</div>
        <div className="mt-4 flex justify-end gap-2">
          <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
            Cancel
          </Button>
          <Button
            size="sm"
            variant={destructive ? "destructive" : "default"}
            onClick={() => {
              setOpen(false);
              onConfirm();
            }}
          >
            {confirm}
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  );
}
