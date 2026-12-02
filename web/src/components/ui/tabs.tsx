import * as Radix from "@radix-ui/react-tabs";
import { useCallback, useLayoutEffect, useRef, useState, type ComponentProps } from "react";
import { cn } from "../../lib/utils";

export const Tabs = Radix.Root;

export function TabsList({ className, children, ...props }: ComponentProps<typeof Radix.List>) {
  const listRef = useRef<HTMLDivElement>(null);
  const [pill, setPill] = useState<{ left: number; width: number; ready: boolean }>({ left: 0, width: 0, ready: false });

  const measure = useCallback(() => {
    const list = listRef.current;
    if (!list) return;
    const active = list.querySelector<HTMLElement>('[data-state="active"]');
    if (!active) {
      setPill(prev => (prev.ready ? { ...prev, ready: false } : prev));
      return;
    }
    const left = active.offsetLeft;
    const width = active.offsetWidth;
    setPill(prev => (prev.left === left && prev.width === width && prev.ready ? prev : { left, width, ready: true }));
  }, []);

  useLayoutEffect(() => {
    const list = listRef.current;
    if (!list) return;
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(list);
    for (const child of Array.from(list.children)) {
      if (child instanceof HTMLElement && !child.hasAttribute("data-tabs-pill")) ro.observe(child);
    }
    const mo = new MutationObserver(measure);
    mo.observe(list, { attributes: true, subtree: true, attributeFilter: ["data-state"] });
    return () => {
      ro.disconnect();
      mo.disconnect();
    };
  }, [measure]);

  return (
    <Radix.List
      ref={listRef}
      className={cn("relative inline-flex h-8 items-center gap-0.5 rounded-md border border-border bg-muted p-0.5", className)}
      {...props}
    >
      {pill.ready && (
        <span
          aria-hidden
          data-tabs-pill=""
          style={{ width: pill.width, transform: `translate3d(${pill.left}px, 0, 0)` }}
          className="pointer-events-none absolute top-0.5 bottom-0.5 left-0 rounded bg-card shadow-xs ring-1 ring-border transition-[transform,width] duration-[220ms] ease-[cubic-bezier(0.22,1,0.36,1)]"
        />
      )}
      {children}
    </Radix.List>
  );
}

export function TabsTrigger({ className, ...props }: ComponentProps<typeof Radix.Trigger>) {
  return (
    <Radix.Trigger
      className={cn(
        "relative z-10 inline-flex h-7 items-center justify-center gap-1 rounded px-2 text-xs font-medium text-muted-foreground transition-colors duration-150 hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-45 data-[state=active]:text-foreground",
        className
      )}
      {...props}
    />
  );
}

export function TabsContent({ className, ...props }: ComponentProps<typeof Radix.Content>) {
  return <Radix.Content className={cn("focus-visible:outline-2 focus-visible:outline-ring", className)} {...props} />;
}
