import * as Radix from "@radix-ui/react-select";
import { Check, ChevronDown, ChevronUp } from "lucide-react";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

export const Select = Radix.Root;
export const SelectValue = Radix.Value;
export function SelectTrigger({ className, children, ...props }: ComponentProps<typeof Radix.Trigger>) {
  return <Radix.Trigger className={cn("flex h-8 min-w-0 items-center justify-between gap-2 rounded-md border border-border bg-card px-2.5 text-xs focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50 [&>span]:truncate", className)} {...props}>
    {children}<Radix.Icon asChild><ChevronDown className="size-3 shrink-0" /></Radix.Icon>
  </Radix.Trigger>;
}
export function SelectContent({ className, children, ...props }: ComponentProps<typeof Radix.Content>) {
  return <Radix.Portal><Radix.Content position="popper" sideOffset={4} className={cn("z-50 rounded-lg border border-border bg-popover p-4 text-foreground shadow-lg min-w-[var(--radix-select-trigger-width)] max-w-[calc(100vw-2rem)] max-h-[var(--radix-select-content-available-height)] p-1", className)} {...props}>
    <Radix.ScrollUpButton className="grid place-items-center"><ChevronUp size={14} /></Radix.ScrollUpButton>
    <Radix.Viewport>{children}</Radix.Viewport>
    <Radix.ScrollDownButton className="grid place-items-center"><ChevronDown size={14} /></Radix.ScrollDownButton>
  </Radix.Content></Radix.Portal>;
}
export function SelectItem({ className, children, ...props }: ComponentProps<typeof Radix.Item>) {
  return <Radix.Item className={cn("relative cursor-default rounded py-1.5 pr-3 pl-7 text-xs outline-none data-highlighted:bg-muted data-disabled:opacity-50", className)} {...props}>
    <Radix.ItemIndicator className="absolute left-2"><Check size={14} /></Radix.ItemIndicator><Radix.ItemText>{children}</Radix.ItemText>
  </Radix.Item>;
}
