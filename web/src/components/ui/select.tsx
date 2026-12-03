import * as Radix from "@radix-ui/react-select";
import { Check, ChevronDown, ChevronUp } from "lucide-react";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";
import { SAFE_MARGIN_PX } from "../../lib/safeViewport";

export const Select = Radix.Root;
export const SelectValue = Radix.Value;
export function SelectTrigger({ className, children, ...props }: ComponentProps<typeof Radix.Trigger>) {
  return (
    <Radix.Trigger
      className={cn(
        "flex h-8 min-w-0 items-center justify-between gap-2 rounded-md border border-input bg-card px-2.5 text-xs font-medium text-foreground transition-colors hover:bg-accent/60 focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50 [&>span]:truncate",
        className
      )}
      {...props}
    >
      {children}
      <Radix.Icon asChild><ChevronDown className="size-3 shrink-0 text-muted-foreground" strokeWidth={2} /></Radix.Icon>
    </Radix.Trigger>
  );
}
export function SelectContent({ className, children, collisionPadding = SAFE_MARGIN_PX, ...props }: ComponentProps<typeof Radix.Content>) {
  return (
    <Radix.Portal>
      <Radix.Content
        position="popper"
        sideOffset={4}
        collisionPadding={collisionPadding}
        className={cn(
          "ui-pop-in z-50 max-h-[var(--radix-select-content-available-height)] min-w-[var(--radix-select-trigger-width)] max-w-[calc(100vw-48px)] rounded-lg border border-border bg-popover p-1 text-foreground shadow-md",
          className
        )}
        {...props}
      >
        <Radix.ScrollUpButton className="grid place-items-center text-muted-foreground"><ChevronUp className="size-3.5" strokeWidth={1.75} /></Radix.ScrollUpButton>
        <Radix.Viewport>{children}</Radix.Viewport>
        <Radix.ScrollDownButton className="grid place-items-center text-muted-foreground"><ChevronDown className="size-3.5" strokeWidth={1.75} /></Radix.ScrollDownButton>
      </Radix.Content>
    </Radix.Portal>
  );
}
export function SelectItem({ className, children, ...props }: ComponentProps<typeof Radix.Item>) {
  return (
    <Radix.Item
      className={cn(
        "relative cursor-default rounded py-1.5 pr-3 pl-7 text-xs outline-none data-highlighted:bg-accent data-disabled:opacity-50",
        className
      )}
      {...props}
    >
      <Radix.ItemIndicator className="absolute left-2"><Check className="size-3.5" strokeWidth={1.75} /></Radix.ItemIndicator>
      <Radix.ItemText>{children}</Radix.ItemText>
    </Radix.Item>
  );
}
