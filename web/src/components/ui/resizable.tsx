import { GripHorizontal, GripVertical } from "lucide-react";
import { useRef, useState, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { cn } from "../../lib/utils";

interface ResizableHandleProps {
  /** "vertical" splits left/right (width adjustable); "horizontal" splits top/bottom (height adjustable). */
  orientation: "vertical" | "horizontal";
  /** Side the drawer is docked on; a left drawer grows when the handle moves right. Defaults to right/bottom. */
  edge?: "left" | "right";
  value: number;
  min: number;
  max: number;
  defaultValue: number;
  onChange: (next: number) => void;
  label?: string;
}

export function ResizableHandle({
  orientation,
  edge = "right",
  value,
  min,
  max,
  defaultValue,
  onChange,
  label = "调整面板尺寸",
}: ResizableHandleProps) {
  const [dragging, setDragging] = useState(false);
  const startPos = useRef(0);
  const startVal = useRef(value);
  const isVertical = orientation === "vertical";

  const clamp = (n: number) => Math.round(Math.min(Math.max(n, min), Math.max(min, max)));

  function onPointerDown(event: ReactPointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    startPos.current = isVertical ? event.clientX : event.clientY;
    startVal.current = value;
    setDragging(true);
    document.body.style.userSelect = "none";
    document.body.style.cursor = isVertical ? "col-resize" : "row-resize";
  }

  function onPointerMove(event: ReactPointerEvent<HTMLDivElement>) {
    if (!dragging) return;
    const current = isVertical ? event.clientX : event.clientY;
    // Drawer sits on the right (vertical) or bottom (horizontal), so moving left/up grows the drawer.
    const delta = edge === "left" ? current - startPos.current : startPos.current - current;
    onChange(clamp(startVal.current + delta));
  }

  function stopDrag(event: ReactPointerEvent<HTMLDivElement>) {
    if (!dragging) return;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    setDragging(false);
    document.body.style.userSelect = "";
    document.body.style.cursor = "";
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const step = event.shiftKey ? 48 : 16;
    if (isVertical && event.key === (edge === "left" ? "ArrowRight" : "ArrowLeft")) {
      event.preventDefault();
      onChange(clamp(value + step));
    } else if (isVertical && event.key === (edge === "left" ? "ArrowLeft" : "ArrowRight")) {
      event.preventDefault();
      onChange(clamp(value - step));
    } else if (!isVertical && event.key === "ArrowUp") {
      event.preventDefault();
      onChange(clamp(value + step));
    } else if (!isVertical && event.key === "ArrowDown") {
      event.preventDefault();
      onChange(clamp(value - step));
    } else if (event.key === "Home") {
      event.preventDefault();
      onChange(clamp(defaultValue));
    }
  }

  return (
    <div
      role="separator"
      tabIndex={0}
      aria-label={label}
      aria-orientation={orientation}
      aria-valuemin={min}
      aria-valuemax={Math.max(min, max)}
      aria-valuenow={value}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={stopDrag}
      onPointerCancel={stopDrag}
      onDoubleClick={() => onChange(clamp(defaultValue))}
      onKeyDown={onKeyDown}
      className={cn(
        "group relative z-20 flex shrink-0 items-center justify-center bg-border transition-colors focus-visible:bg-primary focus-visible:outline-none",
        isVertical ? "w-px cursor-col-resize hover:bg-primary/70" : "h-px cursor-row-resize hover:bg-primary/70",
        dragging && "bg-primary"
      )}
    >
      {/* Expanded hit area for effortless grabbing */}
      <div className={cn("absolute", isVertical ? "inset-y-0 -inset-x-1.5" : "-inset-y-1.5 inset-x-0")} />
      <div
        aria-hidden
        className={cn(
          "pointer-events-none z-10 flex items-center justify-center rounded-xs border border-border bg-card text-muted-foreground opacity-0 shadow-xs transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100",
          isVertical ? "h-5 w-3" : "h-3 w-5",
          dragging && "border-primary text-primary opacity-100"
        )}
      >
        {isVertical ? <GripVertical className="size-2.5" /> : <GripHorizontal className="size-2.5" />}
      </div>
    </div>
  );
}
