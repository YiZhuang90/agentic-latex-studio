// Stock shadcn/ui primitives cannot position a raster, fluid text ribbons, and
// interactive overlays in the same two-dimensional PDF coordinate system.
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent, type PointerEvent, type ReactNode, type RefObject } from "react";
import type { Rect, Selection, Size, Word } from "../lib/contracts";
import { rasterBucket, Scheduler, StaleView } from "../lib/scheduler";
import {
  buildPageLines,
  buildSelectionRibbons,
  extractTextBetweenHits,
  hitTestPageLines,
  rectBetween,
  type SelectionRibbon,
  type TextHit,
} from "../lib/selection";

interface Props {
  build: string;
  page: number;
  fingerprint: string;
  size: Size;
  baseWidth: number;
  zoom: number;
  epoch: number;
  viewport: RefObject<HTMLDivElement | null>;
  scheduler: Scheduler;
  words: Word[];
  boxMode: boolean;
  interactive: boolean;
  inWindow: boolean;
  isCurrent: boolean;
  pageDistance: number;
  matches: Rect[];
  annotations: Rect[];
  pulse?: { rects: Rect[]; key: number };
  onSelect: (page: number, selection: Selection) => void;
  children?: ReactNode;
}

function position(rect: Rect, size: Size) {
  const [x, y, width, height] = rect;
  return {
    left: `${x / size[0] * 100}%`,
    top: `${y / size[1] * 100}%`,
    width: `${width / size[0] * 100}%`,
    height: `${height / size[1] * 100}%`,
  };
}

function unionRects(rects: Rect[]): Rect {
  let minX = rects[0][0];
  let minY = rects[0][1];
  let maxX = rects[0][0] + rects[0][2];
  let maxY = rects[0][1] + rects[0][3];
  for (let i = 1; i < rects.length; i++) {
    const [x, y, w, h] = rects[i];
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (x + w > maxX) maxX = x + w;
    if (y + h > maxY) maxY = y + h;
  }
  return [minX, minY, maxX - minX, maxY - minY];
}

function paint(canvas: HTMLCanvasElement | null, image: HTMLImageElement | undefined) {
  if (!canvas || !image) return;
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
  canvas.getContext("2d")?.drawImage(image, 0, 0);
}

interface ActiveTextDrag {
  id: number;
  startClient: [number, number];
  moved: boolean;
  anchor: TextHit;
  head: TextHit;
  visLineIdx: number;
  visX: number;
  lastTime: number;
  raf: number;
}

export function PdfPageSurface({
  build,
  page,
  fingerprint,
  size,
  baseWidth,
  zoom,
  epoch,
  viewport,
  scheduler,
  words,
  boxMode,
  interactive,
  inWindow,
  isCurrent,
  pageDistance,
  matches,
  annotations,
  pulse,
  onSelect,
  children,
}: Props) {
  const surface = useRef<HTMLElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const tileCanvas = useRef<HTMLCanvasElement>(null);
  const drag = useRef<{ id: number; start: [number, number] } | null>(null);
  const textDrag = useRef<ActiveTextDrag | null>(null);
  const [box, setBox] = useState<Rect | null>(null);
  const [liveRibbons, setLiveRibbons] = useState<SelectionRibbon[]>([]);
  const [overText, setOverText] = useState(false);
  const [visible, setVisible] = useState(false);
  const [bitmap, setBitmap] = useState<{ image: HTMLImageElement; key: string }>();
  const image = bitmap?.image;
  const [tile, setTile] = useState<{ image: HTMLImageElement; clip: Rect; build: string; zoom: number }>();
  const [failed, setFailed] = useState(false);
  const width = baseWidth * zoom;
  const dpr = window.devicePixelRatio || 1;
  const shouldRender = inWindow && baseWidth > 48;

  useEffect(() => {
    if (!shouldRender) {
      setVisible(false);
      return;
    }
    const node = surface.current;
    const frame = viewport.current;
    if (!node || !frame) return;
    const bounds = node.getBoundingClientRect();
    const root = frame.getBoundingClientRect();
    const horizontal = bounds.right > root.left && bounds.left < root.right;
    setVisible(horizontal && bounds.bottom > root.top && bounds.top < root.bottom);
    const visibleObserver = new IntersectionObserver(([entry]) => setVisible(entry.isIntersecting),
      { root: frame });
    visibleObserver.observe(node);
    return () => { visibleObserver.disconnect(); };
  }, [viewport, shouldRender]);

  useEffect(() => {
    if (!shouldRender) {
      setBitmap(undefined);
      setTile(undefined);
      setFailed(false);
      return;
    }
    const requested = Math.max(1, Math.min(6000, Math.round(baseWidth * dpr * zoom)));
    const key = `${fingerprint}:${rasterBucket(requested)}`;
    if (bitmap?.key === key) return;
    let live = true;
    const delayMs = isCurrent ? 0 : pageDistance === 1 ? 25 : 60;
    const fetchRaster = () => {
      scheduler.bitmap(build, epoch, page, fingerprint, requested).then(next => {
        if (live) { setBitmap({ image: next, key }); setFailed(false); }
      }).catch(error => { if (live && !(error instanceof StaleView)) setFailed(true); });
    };
    if (delayMs === 0) {
      fetchRaster();
      return () => { live = false; };
    }
    const timer = window.setTimeout(fetchRaster, delayMs);
    return () => { live = false; window.clearTimeout(timer); };
  }, [build, epoch, page, fingerprint, shouldRender, isCurrent, pageDistance, baseWidth, dpr, zoom, scheduler, bitmap?.key]);

  useEffect(() => {
    if (!shouldRender || !visible || zoom < 2.2) { setTile(undefined); return; }
    let live = true;
    const timer = window.setTimeout(() => {
      const bounds = surface.current?.getBoundingClientRect();
      const frame = viewport.current?.getBoundingClientRect();
      if (!bounds || !frame) return;
      const ratio = size[0] / bounds.width;
      const x0 = Math.max(0, Math.floor((frame.left - bounds.left) * ratio));
      const y0 = Math.max(0, Math.floor((frame.top - bounds.top) * ratio));
      const x1 = Math.min(size[0], Math.ceil((frame.right - bounds.left) * ratio));
      const y1 = Math.min(size[1], Math.ceil((frame.bottom - bounds.top) * ratio));
      if (x1 <= x0 || y1 <= y0) return;
      const clip: Rect = [x0, y0, x1 - x0, y1 - y0];
      const pixelLimit = Math.floor(Math.sqrt(36_000_000 * clip[2] / clip[3]));
      const requested = Math.max(1, Math.min(6000, pixelLimit, Math.round(clip[2] / ratio * dpr)));
      scheduler.bitmap(build, epoch, page, fingerprint, requested, clip).then(decoded => {
        if (live) setTile({ image: decoded, clip, build, zoom });
      }).catch(() => { /* The full raster stays visible if a tile is superseded or unavailable. */ });
    }, 70);
    return () => { live = false; window.clearTimeout(timer); };
  }, [shouldRender, visible, zoom, epoch, build, size, page, viewport, fingerprint, baseWidth, dpr, scheduler]);

  useEffect(() => () => {
    if (textDrag.current?.raf) cancelAnimationFrame(textDrag.current.raf);
  }, []);

  const activeTile = shouldRender && tile?.build === build && tile.zoom === zoom ? tile : undefined;
  useLayoutEffect(() => { paint(canvas.current, image); }, [shouldRender, image]);
  useLayoutEffect(() => { paint(tileCanvas.current, activeTile?.image); }, [activeTile]);

  const lines = useMemo(() => (shouldRender ? buildPageLines(words, size[0]) : []), [shouldRender, words, size[0]]);
  const linesRef = useRef(lines);
  useLayoutEffect(() => { linesRef.current = lines; }, [lines]);

  function coordinates(clientX: number, clientY: number, element: HTMLElement): [number, number] {
    const bounds = element.getBoundingClientRect();
    return [
      Math.min(size[0], Math.max(0, (clientX - bounds.left) / bounds.width * size[0])),
      Math.min(size[1], Math.max(0, (clientY - bounds.top) / bounds.height * size[1])),
    ];
  }

  function scheduleViscousTick() {
    const td = textDrag.current;
    if (!td || td.raf) return;
    td.lastTime = performance.now();
    const tick = (now: number) => {
      const active = textDrag.current;
      if (!active) return;
      const dt = Math.min(48, Math.max(4, now - active.lastTime));
      active.lastTime = now;
      // Exponential viscous follower (tau = 44ms): smooth liquid glide with zero overshoot
      const alpha = 1 - Math.exp(-dt / 44);
      active.visX += (active.head.pullX - active.visX) * alpha;
      if (active.moved) {
        setLiveRibbons(buildSelectionRibbons(linesRef.current, active.anchor, active.visLineIdx, active.visX, true));
      }
      if (Math.abs(active.head.pullX - active.visX) > 0.08) {
        active.raf = requestAnimationFrame(tick);
      } else {
        active.visX = active.head.pullX;
        active.raf = 0;
      }
    };
    td.raf = requestAnimationFrame(tick);
  }

  function cancelTextDrag() {
    if (textDrag.current?.raf) cancelAnimationFrame(textDrag.current.raf);
    textDrag.current = null;
    setLiveRibbons([]);
  }

  function start(event: PointerEvent<HTMLElement>) {
    if (!event.currentTarget.contains(event.target as Node) || (event.target as HTMLElement).closest("[data-pdf-control]")) return;
    if (event.button !== 0 || !interactive) return;
    if (event.ctrlKey) return;

    const point = coordinates(event.clientX, event.clientY, event.currentTarget);
    if (boxMode || event.altKey) {
      event.preventDefault();
      cancelTextDrag();
      drag.current = { id: event.pointerId, start: point };
      event.currentTarget.setPointerCapture(event.pointerId);
      setBox([...point, 0, 0]);
      return;
    }

    const hit = hitTestPageLines(lines, point[0], point[1], 16);
    if (!hit) return;
    event.preventDefault();
    cancelTextDrag();
    textDrag.current = {
      id: event.pointerId,
      startClient: [event.clientX, event.clientY],
      moved: false,
      anchor: hit,
      head: hit,
      visLineIdx: hit.lineIdx,
      visX: hit.snapX,
      lastTime: performance.now(),
      raf: 0,
    };
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  function move(event: PointerEvent<HTMLElement>) {
    if (!event.currentTarget.contains(event.target as Node) || (event.target as HTMLElement).closest("[data-pdf-control]")) return;
    const point = coordinates(event.clientX, event.clientY, event.currentTarget);
    if (drag.current?.id === event.pointerId) {
      setBox(rectBetween(...drag.current.start, ...point));
      return;
    }
    const td = textDrag.current;
    if (td?.id === event.pointerId) {
      if (!td.moved && Math.hypot(event.clientX - td.startClient[0], event.clientY - td.startClient[1]) >= 3) {
        td.moved = true;
      }
      const nextHead = hitTestPageLines(lines, point[0], point[1]);
      if (!nextHead) return;
      if (nextHead.lineIdx !== td.visLineIdx) {
        const line = lines[nextHead.lineIdx];
        const entryX = nextHead.lineIdx > td.anchor.lineIdx ? line.x0 : line.x1;
        td.visLineIdx = nextHead.lineIdx;
        td.visX = entryX + (nextHead.pullX - entryX) * 0.38;
      }
      td.head = nextHead;
      if (td.moved) {
        setLiveRibbons(buildSelectionRibbons(lines, td.anchor, td.visLineIdx, td.visX, true));
        scheduleViscousTick();
      }
      return;
    }
    if (!boxMode && interactive) {
      const nearWord = hitTestPageLines(lines, point[0], point[1], 5) !== null;
      if (nearWord !== overText) setOverText(nearWord);
    }
  }

  function finish(event: PointerEvent<HTMLElement>) {
    if (!event.currentTarget.contains(event.target as Node) || (event.target as HTMLElement).closest("[data-pdf-control]")) return;
    if (event.button !== 0 || !interactive) return;
    const point = coordinates(event.clientX, event.clientY, event.currentTarget);

    if (drag.current?.id === event.pointerId) {
      const rect = rectBetween(...drag.current.start, ...point);
      drag.current = null;
      setBox(null);
      if (rect[2] >= 2 && rect[3] >= 2) {
        const selectedWords = words.filter(([x, y, x1, y1]) => {
          const overlapX = Math.min(x1, rect[0] + rect[2]) - Math.max(x, rect[0]);
          const overlapY = Math.min(y1, rect[1] + rect[3]) - Math.max(y, rect[1]);
          const wordH = y1 - y;
          return overlapX > 0 && overlapY > 0 && (wordH <= 0 || overlapY >= wordH * 0.35);
        }).map(word => word[4]).join(" ");
        onSelect(page, { rect, rects: [rect], anchorRect: rect, text: selectedWords, box: true, jump: false });
      }
      return;
    }

    const td = textDrag.current;
    if (td?.id === event.pointerId) {
      const finalHead = hitTestPageLines(lines, point[0], point[1]) ?? td.head;
      const moved = td.moved;
      const anchor = td.anchor;
      cancelTextDrag();
      if (!moved) return;
      const committed = buildSelectionRibbons(lines, anchor, finalHead.lineIdx, finalHead.snapX, false);
      const selectedText = extractTextBetweenHits(lines, anchor, finalHead);
      if (selectedText && committed.length) {
        const rects = committed.map(r => r.rect);
        const anchorRect = committed[committed.length - 1].rect;
        onSelect(page, { rect: unionRects(rects), rects, anchorRect, text: selectedText, box: false, jump: false });
      }
      return;
    }

    if (event.ctrlKey) {
      onSelect(page, { rect: [...point, 0, 0], text: "", box: false, jump: true });
    }
  }

  function doubleClick(event: MouseEvent<HTMLElement>) {
    if (!event.currentTarget.contains(event.target as Node) || (event.target as HTMLElement).closest("[data-pdf-control]")) return;
    if (!interactive || boxMode || event.ctrlKey || event.altKey) return;
    const point = coordinates(event.clientX, event.clientY, event.currentTarget);
    const hit = hitTestPageLines(lines, point[0], point[1], 8);
    if (!hit) return;
    const line = lines[hit.lineIdx];
    const word = line?.words[hit.wordIdx];
    if (!word || !word.text) return;
    const startHit: TextHit = { ...hit, charOffset: 0, snapX: word.x0, pullX: word.x0 };
    const endHit: TextHit = { ...hit, charOffset: word.chars.length, snapX: word.x1, pullX: word.x1 };
    const committed = buildSelectionRibbons(lines, startHit, endHit.lineIdx, endHit.snapX, false);
    if (committed.length) {
      const rects = committed.map(r => r.rect);
      onSelect(page, { rect: rects[0], rects, anchorRect: rects[0], text: word.text, box: false, jump: false });
    }
  }

  return (
    <article
      ref={surface}
      data-page={page}
      tabIndex={0}
      aria-label={`第 ${page} 页`}
      className={`relative shrink-0 touch-none select-none bg-card shadow-sm outline outline-border focus-visible:outline-2 focus-visible:outline-ring ${
        boxMode ? "cursor-crosshair" : overText ? "cursor-text" : "cursor-default"
      }`}
      style={{ width, height: width * size[1] / size[0] }}
      onPointerDown={start}
      onPointerMove={move}
      onPointerUp={finish}
      onDoubleClick={doubleClick}
      onPointerLeave={() => { if (!textDrag.current && overText) setOverText(false); }}
      onLostPointerCapture={() => { drag.current = null; setBox(null); cancelTextDrag(); }}
    >
      {shouldRender && <canvas ref={canvas} className="pointer-events-none absolute inset-0 size-full" aria-hidden />}
      {activeTile && <canvas ref={tileCanvas} className="pointer-events-none absolute" style={position(activeTile.clip, size)} aria-hidden />}
      {!image && <div className="pointer-events-none absolute inset-0 grid place-items-center text-muted-foreground">
        {failed ? "页面加载失败" : shouldRender ? "正在加载页面…" : `第 ${page} 页`}
      </div>}
      {matches.map((rect, i) => <div key={i} className="pointer-events-none absolute bg-primary/25" style={position(rect, size)} />)}
      {annotations.map((rect, i) => <div key={i} className="pointer-events-none absolute border-b-2 border-primary/60" style={position(rect, size)} />)}
      {pulse?.rects.map((rect, i) => <div key={`${pulse.key}:${i}`} className="pdf-pulse pointer-events-none absolute rounded-sm border-2 border-ring bg-primary/25" style={position(rect, size)} />)}
      {liveRibbons.map((ribbon, i) => (
        <div
          key={`live-${i}`}
          className={`pointer-events-none absolute rounded-[2px] bg-primary/26 ${
            ribbon.activeEdge === "right"
              ? "border-r-2 border-primary/85 shadow-[2px_0_6px_-1px_color-mix(in_srgb,var(--primary)_45%,transparent)]"
              : ribbon.activeEdge === "left"
                ? "border-l-2 border-primary/85 shadow-[-2px_0_6px_-1px_color-mix(in_srgb,var(--primary)_45%,transparent)]"
                : ""
          }`}
          style={position(ribbon.rect, size)}
        />
      ))}
      {box && <div className="pointer-events-none absolute border border-ring bg-primary/20" style={position(box, size)} />}
      {children}
    </article>
  );
}
