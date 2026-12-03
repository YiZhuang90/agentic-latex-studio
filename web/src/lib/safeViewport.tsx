import { useLayoutEffect, useRef, type ComponentProps, type RefObject } from "react";

/** Space every floating surface keeps from each viewport edge. */
export const SAFE_MARGIN_PX = 24;

/** How far a box must move to sit at least `margin` px inside the viewport on every side. */
export function safeViewportShift(left: number, top: number, width: number, height: number,
                                  viewportWidth: number, viewportHeight: number, margin = SAFE_MARGIN_PX) {
  // A box wider than the safe area starts at the margin; its max-width caps it to the same area.
  const shift = (start: number, size: number, limit: number) => Math.max(margin, Math.min(start, limit - size - margin)) - start;
  return { dx: shift(left, width, viewportWidth), dy: shift(top, height, viewportHeight) };
}

function fit(node: HTMLElement) {
  const style = node.style;
  style.marginLeft = style.marginRight = style.marginTop = style.marginBottom = "";
  const rect = node.getBoundingClientRect();
  // offsetWidth and offsetHeight ignore the pop-in scale, which keeps the box centered.
  const width = node.offsetWidth;
  const height = node.offsetHeight;
  const { dx, dy } = safeViewportShift((rect.left + rect.right - width) / 2, (rect.top + rect.bottom - height) / 2,
    width, height, window.innerWidth, window.innerHeight);
  if (!dx && !dy) return;
  // Opposite margins move an absolute or fixed box whether `left`, `right`, or both anchor it,
  // without changing its width. Tailwind owns `translate` and the pop-in animation owns `transform`.
  const computed = getComputedStyle(node);
  const px = (value: string) => parseFloat(value) || 0;
  if (dx) {
    style.marginLeft = `${px(computed.marginLeft) + dx}px`;
    style.marginRight = `${px(computed.marginRight) - dx}px`;
  }
  if (dy) {
    style.marginTop = `${px(computed.marginTop) + dy}px`;
    style.marginBottom = `${px(computed.marginBottom) - dy}px`;
  }
}

/**
 * Keep an absolutely or fixed positioned floating element SAFE_MARGIN_PX inside the viewport.
 * It refits after layout, when it resizes, and when the window resizes or scrolls. Change
 * `position` whenever the element is placed somewhere new.
 */
export function useViewportSafe(ref: RefObject<HTMLElement | null>, position: unknown) {
  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    fit(node);
    let frame = 0;
    const refit = () => {
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; fit(node); });
    };
    const observer = new ResizeObserver(refit);
    observer.observe(node);
    window.addEventListener("resize", refit);
    window.addEventListener("scroll", refit, true);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      window.removeEventListener("resize", refit);
      window.removeEventListener("scroll", refit, true);
    };
  }, [ref, position]);
}

/** A div that keeps the viewport safe margin; `position` refits it when its anchor moves. */
export function ViewportSafe({ position, ...props }: ComponentProps<"div"> & { position?: unknown }) {
  const ref = useRef<HTMLDivElement>(null);
  useViewportSafe(ref, position);
  return <div ref={ref} {...props} />;
}
