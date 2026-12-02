import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

const variants = cva("rounded-lg border px-3 py-2 text-xs leading-5", {
  variants: {
    variant: {
      default: "border-border bg-card text-foreground",
      success: "border-success/35 bg-success-soft text-success",
      warning: "border-warning/35 bg-warning-soft text-warning",
      error: "border-destructive/35 bg-destructive-soft text-destructive",
    },
  },
  defaultVariants: { variant: "default" },
});
export function Alert({ variant, className, ...props }: ComponentProps<"div"> & VariantProps<typeof variants>) {
  return <div role={variant === "error" ? "alert" : "status"} className={cn(variants({ variant }), className)} {...props} />;
}
