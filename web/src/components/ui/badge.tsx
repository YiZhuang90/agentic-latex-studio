import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

const variants = cva("inline-flex items-center rounded border border-transparent px-1.5 py-0.5 text-xs font-medium", {
  variants: {
    variant: {
      default: "bg-muted text-muted-foreground",
      accent: "border-border bg-accent text-foreground",
      brand: "border-brand/40 bg-brand-soft text-brand font-medium",
      outline: "border-border bg-transparent text-muted-foreground",
      success: "border-success/30 bg-success-soft text-success",
      warning: "border-warning/30 bg-warning-soft text-warning",
      error: "border-destructive/30 bg-destructive-soft text-destructive",
    },
  },
  defaultVariants: { variant: "default" },
});
export function Badge({ className, variant, ...props }: ComponentProps<"span"> & VariantProps<typeof variants>) {
  return <span className={cn(variants({ variant }), className)} {...props} />;
}
