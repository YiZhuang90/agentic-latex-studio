import * as Radix from "@radix-ui/react-switch";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

export function Switch({ className, ...props }: ComponentProps<typeof Radix.Root>) {
  return <Radix.Root className={cn("inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border border-border bg-muted p-0.5 transition-colors focus-visible:outline-2 focus-visible:outline-ring data-[state=checked]:border-brand data-[state=checked]:bg-brand disabled:pointer-events-none disabled:opacity-50", className)} {...props}>
    <Radix.Thumb className="size-3.5 rounded-full bg-popover shadow-xs ring-1 ring-black/10 transition-transform data-[state=checked]:translate-x-4 dark:bg-foreground dark:data-[state=checked]:bg-brand-foreground" />
  </Radix.Root>;
}
