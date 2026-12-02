import * as Radix from "@radix-ui/react-switch";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

export function Switch({ className, ...props }: ComponentProps<typeof Radix.Root>) {
  return <Radix.Root className={cn("inline-flex h-5 w-9 shrink-0 items-center rounded-full border border-border bg-muted p-0.5 focus-visible:outline-2 focus-visible:outline-ring data-[state=checked]:bg-primary disabled:opacity-50", className)} {...props}>
    <Radix.Thumb className="size-3.5 rounded-full border border-border bg-card transition-transform data-[state=checked]:translate-x-4" />
  </Radix.Root>;
}
