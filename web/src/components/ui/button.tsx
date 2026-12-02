import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

const variants = cva("inline-flex shrink-0 items-center justify-center gap-1.5 rounded-md font-medium whitespace-nowrap focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-45 [&_svg]:size-4", {
  variants: {
    variant: { default: "bg-primary text-primary-foreground hover:opacity-90", outline: "border border-border bg-card hover:bg-muted", ghost: "hover:bg-muted", danger: "text-destructive hover:bg-muted" },
    size: { default: "h-9 px-3", sm: "h-8 px-2.5 text-xs", icon: "size-8" },
  },
  defaultVariants: { variant: "default", size: "default" },
});

export function Button({ asChild, variant, size, className, ...props }: ComponentProps<"button"> & VariantProps<typeof variants> & { asChild?: boolean }) {
  const Component = asChild ? Slot : "button";
  return <Component type="button" className={cn(variants({ variant, size }), className)} {...props} />;
}
