import * as Radix from "@radix-ui/react-tooltip";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

export const TooltipProvider = Radix.Provider;
export const Tooltip = Radix.Root;
export const TooltipTrigger = Radix.Trigger;
export function TooltipContent({ className, ...props }: ComponentProps<typeof Radix.Content>) {
  return <Radix.Portal><Radix.Content sideOffset={5} className={cn("z-50 rounded-lg border border-border bg-popover p-4 text-foreground shadow-lg px-2 py-1 text-xs", className)} {...props} /></Radix.Portal>;
}
