import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

export function Card({ className, ...props }: ComponentProps<"section">) {
  return <section className={cn("rounded-lg border border-border bg-card shadow-none", className)} {...props} />;
}
export function CardHeader({ className, ...props }: ComponentProps<"header">) {
  return <header className={cn("px-4 pt-4 text-sm font-semibold leading-5", className)} {...props} />;
}
export function CardContent({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("p-4", className)} {...props} />;
}
