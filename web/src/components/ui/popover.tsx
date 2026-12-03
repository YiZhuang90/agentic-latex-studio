import * as Radix from "@radix-ui/react-popover";
import type { ComponentProps } from "react";
import { SAFE_MARGIN_PX } from "../../lib/safeViewport";
import { cn } from "../../lib/utils";

export const Popover = Radix.Root;
export const PopoverAnchor = Radix.Anchor;
export const PopoverTrigger = Radix.Trigger;
export const PopoverClose = Radix.Close;
export function PopoverContent({
  className,
  collisionPadding = SAFE_MARGIN_PX,
  onPointerDown,
  onPointerMove,
  onPointerUp,
  onDoubleClick,
  onClick,
  ...props
}: ComponentProps<typeof Radix.Content>) {
  return (
    <Radix.Portal>
      <Radix.Content
        data-pdf-control=""
        sideOffset={8}
        collisionPadding={collisionPadding}
        className={cn("ui-pop-in z-50 max-w-[calc(100vw-48px)] rounded-lg border border-border bg-popover p-4 text-foreground shadow-md", className)}
        onPointerDown={event => { event.stopPropagation(); onPointerDown?.(event); }}
        onPointerMove={event => { event.stopPropagation(); onPointerMove?.(event); }}
        onPointerUp={event => { event.stopPropagation(); onPointerUp?.(event); }}
        onDoubleClick={event => { event.stopPropagation(); onDoubleClick?.(event); }}
        onClick={event => { event.stopPropagation(); onClick?.(event); }}
        {...props}
      />
    </Radix.Portal>
  );
}
