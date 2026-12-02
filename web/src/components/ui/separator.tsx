import * as Radix from "@radix-ui/react-separator";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

export function Separator({ className, orientation = "horizontal", ...props }: ComponentProps<typeof Radix.Root>) {
  return <Radix.Root decorative orientation={orientation} className={cn("shrink-0 bg-border", orientation === "horizontal" ? "h-px w-full" : "w-px self-stretch", className)} {...props} />;
}
