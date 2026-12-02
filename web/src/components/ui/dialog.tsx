import * as Radix from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type { ComponentProps } from "react";
import { Button } from "./button";
import { cn } from "../../lib/utils";

export const Dialog = Radix.Root;
export const DialogTrigger = Radix.Trigger;
export const DialogClose = Radix.Close;
export function DialogTitle({ className, ...props }: ComponentProps<typeof Radix.Title>) {
  return <Radix.Title className={cn("pr-8 text-base font-semibold", className)} {...props} />;
}
export function DialogDescription({ className, ...props }: ComponentProps<typeof Radix.Description>) {
  return <Radix.Description className={cn("text-sm text-muted-foreground", className)} {...props} />;
}
export function DialogContent({ children, className, ...props }: ComponentProps<typeof Radix.Content>) {
  return <Radix.Portal>
    <Radix.Overlay className="fixed inset-0 z-50 bg-black/40" />
    <Radix.Content className={cn("z-50 rounded-lg border border-border bg-popover p-4 text-foreground shadow-lg fixed top-1/2 left-1/2 grid w-[min(28rem,calc(100%-2rem))] -translate-1/2 gap-4", className)} {...props}>
      {children}
      <Radix.Close asChild><Button variant="ghost" size="icon" className="absolute top-2 right-2" aria-label="关闭"><X /></Button></Radix.Close>
    </Radix.Content>
  </Radix.Portal>;
}
