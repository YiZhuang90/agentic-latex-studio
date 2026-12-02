import * as Radix from "@radix-ui/react-tabs";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

export const Tabs = Radix.Root;
export function TabsList({ className, ...props }: ComponentProps<typeof Radix.List>) {
  return <Radix.List className={cn("inline-flex items-center gap-0.5 rounded-md border border-border/80 bg-muted/60 p-0.5", className)} {...props} />;
}
export function TabsTrigger({ className, ...props }: ComponentProps<typeof Radix.Trigger>) {
  return <Radix.Trigger className={cn("inline-flex items-center justify-center gap-1 rounded px-2 py-1 text-xs text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-45 data-[state=active]:bg-primary/18 data-[state=active]:font-medium data-[state=active]:text-primary data-[state=active]:ring-1 data-[state=active]:ring-primary/45 data-[state=active]:shadow-xs", className)} {...props} />;
}
export function TabsContent({ className, ...props }: ComponentProps<typeof Radix.Content>) {
  return <Radix.Content className={cn("focus-visible:outline-2 focus-visible:outline-ring", className)} {...props} />;
}
