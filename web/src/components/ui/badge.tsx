import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

const variants = cva("inline-flex items-center rounded-full border border-transparent px-2 py-0.5 text-xs font-medium", {
  variants: { variant: { default: "bg-muted text-muted-foreground", accent: "border-primary text-primary", outline: "border-border", warning: "bg-warning/10 text-warning", error: "bg-destructive/10 text-destructive" } },
  defaultVariants: { variant: "default" },
});
export function Badge({ className, variant, ...props }: ComponentProps<"span"> & VariantProps<typeof variants>) {
  return <span className={cn(variants({ variant }), className)} {...props} />;
}
