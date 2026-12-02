import * as Radix from "@radix-ui/react-popover";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

export const Popover = Radix.Root;
export const PopoverAnchor = Radix.Anchor;
export const PopoverTrigger = Radix.Trigger;
export const PopoverClose = Radix.Close;
export function PopoverContent({ className, ...props }: ComponentProps<typeof Radix.Content>) {
  return <Radix.Portal><Radix.Content sideOffset={8} className={cn("z-50 rounded-lg border border-border bg-popover p-4 text-foreground shadow-lg", className)} {...props} /></Radix.Portal>;
}
