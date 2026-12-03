import * as Radix from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import type { ComponentProps } from "react";
import { Button } from "./button";
import { cn } from "../../lib/utils";

export const Dialog = Radix.Root;
export const DialogTrigger = Radix.Trigger;
export const DialogClose = Radix.Close;
export function DialogTitle({ className, ...props }: ComponentProps<typeof Radix.Title>) {
  return <Radix.Title className={cn("pr-8 font-display text-base font-semibold tracking-tight", className)} {...props} />;
}
export function DialogDescription({ className, ...props }: ComponentProps<typeof Radix.Description>) {
  return <Radix.Description className={cn("text-xs leading-5 text-muted-foreground", className)} {...props} />;
}
export function DialogContent({ children, className, closeLabel = "关闭", ...props }: ComponentProps<typeof Radix.Content> & { closeLabel?: string }) {
  return (
    <Radix.Portal>
      <Radix.Overlay className="fixed inset-0 z-50 bg-black/45 backdrop-blur-[1px]" />
      <Radix.Content
        data-studio-modal=""
        className={cn(
          "ui-pop-in fixed top-1/2 left-1/2 z-50 grid max-h-[calc(100vh-48px)] w-[min(28rem,calc(100%-48px))] max-w-[calc(100vw-48px)] -translate-1/2 gap-4 overflow-y-auto rounded-xl border border-border bg-popover p-4 text-foreground shadow-lg",
          className
        )}
        {...props}
      >
        {children}
        <Radix.Close asChild>
          <Button variant="ghost" size="icon" className="absolute top-2.5 right-2.5 size-7 text-muted-foreground hover:text-foreground" aria-label={closeLabel}>
            <X className="size-4" strokeWidth={1.75} />
          </Button>
        </Radix.Close>
      </Radix.Content>
    </Radix.Portal>
  );
}
