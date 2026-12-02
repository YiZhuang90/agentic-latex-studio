import * as Radix from "@radix-ui/react-tooltip";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

export const TooltipProvider = Radix.Provider;
export const Tooltip = Radix.Root;
export const TooltipTrigger = Radix.Trigger;
export function TooltipContent({ className, ...props }: ComponentProps<typeof Radix.Content>) {
  return <Radix.Portal><Radix.Content sideOffset={5} className={cn("pointer-events-none select-none z-50 rounded-lg border border-border bg-popover px-2 py-1 text-xs text-foreground shadow-lg", className)} {...props} /></Radix.Portal>;
}
