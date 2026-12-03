// Stock shadcn/ui primitives cannot position a raster, fluid text ribbons, and
// interactive overlays in the same two-dimensional PDF coordinate system.
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent, type PointerEvent, type ReactNode, type RefObject } from "react";
import type { BBox, Rect, RenderedFigure, RenderedRemark, Selection, Size, Word } from "../lib/contracts";
import type { Lang } from "../lib/i18n";
import { rasterBucket, Scheduler, StaleView } from "../lib/scheduler";
import {
  buildPageLines,
  buildSelectionRibbons,
  compareTextHits,
  extractTextBetweenHits,
  hitTestPageLines,
  rectBetween,
  type PdfLine,
  type SelectionRibbon,
  type TextHit,
} from "../lib/selection";
import { ViewportSafe } from "../lib/safeViewport";

/** A typing frame: a horizontal strip of the page in 72-DPI page points. */
export type TurboStrip = { image: HTMLImageElement; band: [number, number]; pageHeightBp: number };
/** A Turbo page: its last full frame and the typing strips drawn over it since. */
export type TurboPageFrame = { image: HTMLImageElement; strips: TurboStrip[]; words?: Word[] };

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
  turboFrame?: TurboPageFrame;
  directEditMode?: boolean;
  interactive: boolean;
  inWindow: boolean;
  isCurrent: boolean;
  pageDistance: number;
  matches: Rect[];
  activeMatch?: Rect[];
  annotations: Rect[];
  remarks?: RenderedRemark[];
  activeRemarkId?: string;
  figures?: RenderedFigure[];
  selectedFigureId?: string;
  pendingResize?: { id: string; origBox: BBox; origRatio: number; targetRatio: number; replacing?: boolean };
  pulse?: { rects: Rect[]; key: number };
  onSelect: (page: number, selection: Selection) => void;
  onClickProse?: (info: { page: number; x_bp: number; y_bp: number; clicked_word: string; clientX: number; clientY: number }) => void;
  onPaperClick: (x: number, y: number) => void;
  onRemarkClick?: (remark: RenderedRemark) => void;
  onSelectFigure?: (figure: RenderedFigure | undefined) => void;
  onResizeFigure?: (figure: RenderedFigure, newRatio: number) => void;
  onDraggingFigureChange?: (dragging: boolean) => void;
  onRenderedBuild?: (page: number, buildId: string, pageFp: string) => void;
  onContextMenu?: (info: { page: number; x_bp: number; y_bp: number; clientX: number; clientY: number;
    clicked_word?: string; context_before?: string; context_after?: string }) => void;
  lang?: Lang;
  children?: ReactNode;
}

type RemarkShape =
  | { kind: "rect"; x: number; y: number; w: number; h: number }
  | { kind: "path"; d: string };

function buildRemarkContours(rects: BBox[]): RemarkShape[] {
  const valid = rects.filter(([x0, y0, x1, y1]) => x1 > x0 && y1 > y0);
  if (!valid.length) return [];
  const sorted = [...valid].sort((a, b) => a[1] - b[1] || a[0] - b[0]);
  const lines: BBox[] = [];
  for (const b of sorted) {
    const prev = lines[lines.length - 1];
    if (prev) {
      const ovY = Math.min(prev[3], b[3]) - Math.max(prev[1], b[1]);
      const minH = Math.min(prev[3] - prev[1], b[3] - b[1]);
      if (minH > 0 && ovY >= minH * 0.45) {
        prev[0] = Math.min(prev[0], b[0]);
        prev[1] = Math.min(prev[1], b[1]);
        prev[2] = Math.max(prev[2], b[2]);
        prev[3] = Math.max(prev[3], b[3]);
        continue;
      }
    }
    lines.push([b[0], b[1], b[2], b[3]]);
  }
  const clusters: BBox[][] = [];
  for (const line of lines) {
    const last = clusters[clusters.length - 1];
    if (last && line[1] - last[last.length - 1][3] <= 18) last.push(line);
    else clusters.push([line]);
  }
  const padX = 2.5;
  const padY = 1.5;
  return clusters.map(cluster => {
    if (cluster.length === 1) {
      const [x0, y0, x1, y1] = cluster[0];
      return { kind: "rect", x: x0 - padX, y: y0 - padY, w: x1 - x0 + padX * 2, h: y1 - y0 + padY * 2 };
    }
    const n = cluster.length;
    const xs0 = cluster.map(b => b[0] - padX);
    const xs1 = cluster.map(b => b[2] + padX);
    const topY = cluster[0][1] - padY;
    const botY = cluster[n - 1][3] + padY;
    const seams: number[] = [];
    for (let i = 0; i < n - 1; i++) seams.push((cluster[i][3] + cluster[i + 1][1]) / 2);
    const pts: string[] = [`M ${xs0[0]} ${topY}`, `L ${xs1[0]} ${topY}`];
    for (let i = 0; i < n - 1; i++) {
      pts.push(`L ${xs1[i]} ${seams[i]}`, `L ${xs1[i + 1]} ${seams[i]}`);
    }
    pts.push(`L ${xs1[n - 1]} ${botY}`, `L ${xs0[n - 1]} ${botY}`);
    for (let i = n - 1; i >= 1; i--) {
      pts.push(`L ${xs0[i]} ${seams[i - 1]}`, `L ${xs0[i - 1]} ${seams[i - 1]}`);
    }
    pts.push("Z");
    return { kind: "path", d: pts.join(" ") };
  });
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

function extractSurroundingContext(
  lines: PdfLine[],
  a: TextHit,
  b: TextHit,
  maxWords = 5,
): { contextBefore: string; contextAfter: string } {
  const [start, end] = compareTextHits(a, b) <= 0 ? [a, b] : [b, a];
  const before: string[] = [];
  const startLine = lines[start.lineIdx];
  if (startLine) {
    const startWord = startLine.words[start.wordIdx];
    if (startWord && start.charOffset > 0) {
      const part = startWord.chars.slice(0, start.charOffset).join("").trim();
      if (part) before.push(part);
    }
    let li = start.lineIdx;
    let wi = start.wordIdx - 1;
    const minLine = Math.max(0, start.lineIdx - 2);
    while (before.length < maxWords && li >= minLine) {
      const curLine = lines[li];
      if (!curLine) break;
      while (wi >= 0 && before.length < maxWords) {
        const w = curLine.words[wi]?.text.trim();
        if (w) before.push(w);
        wi--;
      }
      li--;
      wi = li >= minLine && lines[li] ? lines[li].words.length - 1 : -1;
    }
  }
  before.reverse();

  const after: string[] = [];
  const endLine = lines[end.lineIdx];
  if (endLine) {
    const endWord = endLine.words[end.wordIdx];
    if (endWord && end.charOffset < endWord.chars.length) {
      const part = endWord.chars.slice(end.charOffset).join("").trim();
      if (part) after.push(part);
    }
    let li = end.lineIdx;
    let wi = end.wordIdx + 1;
    const maxLine = Math.min(lines.length - 1, end.lineIdx + 2);
    while (after.length < maxWords && li <= maxLine) {
      const curLine = lines[li];
      if (!curLine) break;
      while (wi < curLine.words.length && after.length < maxWords) {
        const w = curLine.words[wi]?.text.trim();
        if (w) after.push(w);
        wi++;
      }
      li++;
      wi = 0;
    }
  }
  return { contextBefore: before.join(" "), contextAfter: after.join(" ") };
}

function paint(canvas: HTMLCanvasElement | null, image: HTMLImageElement | undefined) {
  if (!canvas || !image) return;
  if (canvas.width !== image.naturalWidth) canvas.width = image.naturalWidth;
  if (canvas.height !== image.naturalHeight) canvas.height = image.naturalHeight;
  const context = canvas.getContext("2d");
  context?.clearRect(0, 0, canvas.width, canvas.height);
  context?.drawImage(image, 0, 0);
}

function paintStrips(canvas: HTMLCanvasElement | null, strips: TurboStrip[]) {
  const context = strips.length ? canvas?.getContext("2d") : null;
  if (!canvas || !context) return;
  for (const { image, band: [y0, y1], pageHeightBp } of strips) {
    // Snap to whole rows so the strip edge does not blend into the page below it.
    const top = Math.round(y0 / pageHeightBp * canvas.height);
    const bottom = Math.round(y1 / pageHeightBp * canvas.height);
    if (bottom > top) context.drawImage(image, 0, top, canvas.width, bottom - top);
  }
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
  turboFrame: liveTurbo,
  directEditMode,
  interactive,
  inWindow,
  isCurrent,
  pageDistance,
  matches,
  activeMatch,
  annotations,
  remarks,
  activeRemarkId,
  figures,
  selectedFigureId,
  pendingResize,
  pulse,
  onSelect,
  onClickProse,
  onPaperClick,
  onRemarkClick,
  onSelectFigure,
  onResizeFigure,
  onDraggingFigureChange,
  onRenderedBuild,
  onContextMenu,
  lang = "zh",
  children,
}: Props) {
  const [hoveredRemarkId, setHoveredRemarkId] = useState<string | null>(null);
  const figClickStart = useRef<[number, number] | null>(null);
  const figCropRef = useRef<{ key: string; dataUrl: string } | null>(null);
  const [figDrag, setFigDrag] = useState<{
    fig: RenderedFigure;
    handle: "nw" | "ne" | "sw" | "se";
    ratio: number;
    snapped: boolean;
    cropUrl: string | null;
  } | null>(null);
  const figDragRef = useRef<{
    pointerId: number;
    fig: RenderedFigure;
    handle: "nw" | "ne" | "sw" | "se";
    cx: number;
    cy: number;
    origW: number;
    origH: number;
    tw: number;
    ratio: number;
  } | null>(null);
  const surface = useRef<HTMLElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const tileCanvas = useRef<HTMLCanvasElement>(null);
  const drag = useRef<{ id: number; start: [number, number] } | null>(null);
  const textDrag = useRef<ActiveTextDrag | null>(null);
  const [box, setBox] = useState<Rect | null>(null);
  const [liveRibbons, setLiveRibbons] = useState<SelectionRibbon[]>([]);
  const [overText, setOverText] = useState(false);
  const [altHeld, setAltHeld] = useState(false);
  const [visible, setVisible] = useState(false);
  const [bitmap, setBitmap] = useState<{ image: HTMLImageElement; key: string; fingerprint: string }>();
  const image = liveTurbo?.image ?? bitmap?.image;
  const lastRenderedBuild = useRef<string | undefined>(undefined);
  const [tile, setTile] = useState<{ image: HTMLImageElement; clip: Rect; build: string; zoom: number }>();
  const [failed, setFailed] = useState(false);
  const width = baseWidth * zoom;
  const dpr = window.devicePixelRatio || 1;
  const shouldRender = inWindow && baseWidth > 48;

  useEffect(() => {
    if (!shouldRender || directEditMode) return;
    const keys = (event: KeyboardEvent) => {
      setAltHeld(event.altKey);
      if (event.key === "Escape") {
        drag.current = null;
        figClickStart.current = null;
        setBox(null);
      }
    };
    const blur = () => setAltHeld(false);
    window.addEventListener("keydown", keys);
    window.addEventListener("keyup", keys);
    window.addEventListener("blur", blur);
    return () => {
      window.removeEventListener("keydown", keys);
      window.removeEventListener("keyup", keys);
      window.removeEventListener("blur", blur);
    };
  }, [directEditMode, shouldRender]);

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
    if (liveTurbo) return;
    const requested = Math.max(1, Math.min(6000, Math.round(baseWidth * dpr * zoom)));
    const key = `${fingerprint}:${rasterBucket(requested)}`;
    if (bitmap?.key === key) return;
    let live = true;
    const delayMs = isCurrent ? 0 : pageDistance === 1 ? 25 : 60;
    const fetchRaster = () => {
      scheduler.bitmap(build, epoch, page, fingerprint, requested).then(next => {
        if (live) {
          figCropRef.current = null;
          setBitmap({ image: next, key, fingerprint });
          setFailed(false);
        }
      }).catch(error => { if (live && !(error instanceof StaleView)) setFailed(true); });
    };
    if (delayMs === 0) {
      fetchRaster();
      return () => { live = false; };
    }
    const timer = window.setTimeout(fetchRaster, delayMs);
    return () => { live = false; window.clearTimeout(timer); };
  }, [build, epoch, page, fingerprint, shouldRender, isCurrent, pageDistance, baseWidth, dpr, zoom, scheduler, bitmap?.key, liveTurbo]);

  useEffect(() => {
    if (!shouldRender || !visible || liveTurbo || zoom < 2.2) { setTile(undefined); return; }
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
  }, [shouldRender, visible, liveTurbo, zoom, epoch, build, size, page, viewport, fingerprint, baseWidth, dpr, scheduler]);

  useEffect(() => {
    const onBlur = () => {
      figClickStart.current = null;
      if (drag.current) { drag.current = null; setBox(null); }
      if (textDrag.current) cancelTextDrag();
    };
    const onVisibility = () => { if (document.hidden) onBlur(); };
    window.addEventListener("blur", onBlur);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.removeEventListener("blur", onBlur);
      document.removeEventListener("visibilitychange", onVisibility);
      if (textDrag.current?.raf) cancelAnimationFrame(textDrag.current.raf);
    };
  }, []);

  const activeTile = shouldRender && !liveTurbo && tile?.build === build && tile.zoom === zoom ? tile : undefined;
  const turboStrips = liveTurbo?.strips;
  const settleWash = useRef<HTMLDivElement>(null);
  const painted = useRef<{ node: HTMLCanvasElement | null; image?: HTMLImageElement; strips: number }>({ node: null, strips: 0 });
  useLayoutEffect(() => {
    const node = canvas.current;
    const strips = turboStrips ?? [];
    const done = painted.current;
    if (node && image && done.node === node && done.image === image && done.strips <= strips.length) {
      // A typing strip only replaces its own rows; the rest of the page stays on the canvas.
      paintStrips(node, strips.slice(done.strips));
    } else {
      paint(node, image);
      if (image) paintStrips(node, strips);
    }
    painted.current = { node, image, strips: strips.length };
    figCropRef.current = null;
    const band = strips.at(-1);
    const wash = settleWash.current;
    if (liveTurbo && wash && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      wash.getAnimations().forEach(animation => animation.cancel());
      wash.style.clipPath = band ? `inset(${100 * band.band[0] / band.pageHeightBp}% 0 ${100 * (1 - band.band[1] / band.pageHeightBp)}% 0)` : "";
      wash.animate([{ opacity: 0.08 }, { opacity: 0 }], { duration: 90, easing: "ease-out" });
    }
  }, [shouldRender, image, turboStrips]);
  useLayoutEffect(() => {
    if (!shouldRender || liveTurbo || bitmap?.fingerprint !== fingerprint) return;
    const key = `${build}:${fingerprint}`;
    if (lastRenderedBuild.current === key) return;
    lastRenderedBuild.current = key;
    onRenderedBuild?.(page, build, fingerprint);
  }, [shouldRender, liveTurbo, bitmap, build, fingerprint, page, onRenderedBuild]);
  useLayoutEffect(() => { paint(tileCanvas.current, activeTile?.image); }, [activeTile]);

  const visibleWords = liveTurbo?.words ?? words;
  const [lines, marginNumbers] = useMemo<[PdfLine[], Set<Word>]>(() => {
    const margin = new Set<Word>();
    if (!shouldRender) return [[], margin];
    const prose = visibleWords.filter(word => /\p{L}{2}/u.test(word[4]));
    for (const word of visibleWords) {
      const [x0, y0, x1, y1, text] = word;
      const left = x1 < size[0] * 0.16;
      if ((!left && x0 < size[0] * 0.84) || !/^\d{1,4}$/.test(text.trim())) continue;
      if (prose.some(w => left ? w[0] >= x0 - 6 && w[0] <= x1 + 6 : w[2] >= x0 - 6 && w[2] <= x1 + 6)) continue;
      const row = prose.filter(w => Math.abs(w[1] + w[3] - y0 - y1) <= y1 - y0);
      if (row.length && (left ? row.every(w => w[0] >= x1 + 8) : row.every(w => w[2] <= x0 - 8))) margin.add(word);
    }
    return [buildPageLines(visibleWords.filter(w => !margin.has(w))), margin];
  }, [shouldRender, visibleWords, size[0]]);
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

  function hitTestFigure(px: number, py: number): RenderedFigure | undefined {
    if (!figures?.length) return undefined;
    let best: RenderedFigure | undefined;
    let bestArea = Infinity;
    for (const fig of figures) {
      const [x0, y0, x1, y1] = fig.box_bp;
      if (px >= x0 && px <= x1 && py >= y0 && py <= y1) {
        const area = (x1 - x0) * (y1 - y0);
        if (area < bestArea) { best = fig; bestArea = area; }
      }
    }
    return best;
  }

  function cropFigureFromCanvas(box: BBox): string | null {
    const src = canvas.current;
    if (!src || src.width <= 0 || src.height <= 0 || size[0] <= 0 || size[1] <= 0) return null;
    const [x0, y0, x1, y1] = box;
    const sx = Math.max(0, Math.floor((x0 / size[0]) * src.width));
    const sy = Math.max(0, Math.floor((y0 / size[1]) * src.height));
    const ex = Math.min(src.width, Math.ceil((x1 / size[0]) * src.width));
    const ey = Math.min(src.height, Math.ceil((y1 / size[1]) * src.height));
    const sw = ex - sx;
    const sh = ey - sy;
    if (sw < 2 || sh < 2) return null;
    try {
      const off = document.createElement("canvas");
      off.width = sw;
      off.height = sh;
      const ctx = off.getContext("2d");
      if (!ctx) return null;
      ctx.drawImage(src, sx, sy, sw, sh, 0, 0, sw, sh);
      return off.toDataURL("image/png");
    } catch {
      return null;
    }
  }

  function startFigDrag(event: PointerEvent<HTMLButtonElement>, fig: RenderedFigure, handle: "nw" | "ne" | "sw" | "se") {
    if (event.button !== 0 || !interactive) return;
    event.preventDefault();
    event.stopPropagation();
    const [x0, y0, x1, y1] = fig.box_bp;
    const origW = Math.max(4, x1 - x0);
    const origH = Math.max(4, y1 - y0);
    const tw = Math.max(80, fig.textwidth_bp || size[0] * 0.72);
    const initRatio = Math.min(1, Math.max(0.15, fig.current_ratio || origW / tw));
    const cropKey = `${fig.id}:${fig.box_bp.join(",")}`;
    const cropUrl = figCropRef.current?.key === cropKey ? figCropRef.current.dataUrl : cropFigureFromCanvas(fig.box_bp);
    if (cropUrl) figCropRef.current = { key: cropKey, dataUrl: cropUrl };
    figDragRef.current = {
      pointerId: event.pointerId,
      fig,
      handle,
      cx: (x0 + x1) / 2,
      cy: (y0 + y1) / 2,
      origW,
      origH,
      tw,
      ratio: initRatio,
    };
    event.currentTarget.setPointerCapture(event.pointerId);
    setFigDrag({ fig, handle, ratio: initRatio, snapped: false, cropUrl });
    onDraggingFigureChange?.(true);
  }

  function moveFigDrag(event: PointerEvent<HTMLButtonElement>) {
    const cur = figDragRef.current;
    if (!cur || cur.pointerId !== event.pointerId || !surface.current) return;
    event.stopPropagation();
    const [px, py] = coordinates(event.clientX, event.clientY, surface.current);
    const sx = cur.handle.includes("e") ? 1 : -1;
    const sy = cur.handle.includes("s") ? 1 : -1;
    const dx = (px - cur.cx) * sx;
    const dy = (py - cur.cy) * sy;
    const hw = cur.origW / 2;
    const hh = cur.origH / 2;
    const t = Math.max(0.05, (dx * hw + dy * hh) / (hw * hw + hh * hh));
    const baseRatio = cur.fig.current_ratio || cur.origW / cur.tw;
    let ratio = Math.min(1, Math.max(0.15, t * baseRatio));
    let snapped = false;
    for (const snap of [0.5, 0.65, 0.75, 0.85, 1.0]) {
      if (Math.abs(ratio - snap) <= 0.015) { ratio = snap; snapped = true; break; }
    }
    ratio = Math.round(ratio * 100) / 100;
    cur.ratio = ratio;
    setFigDrag(prev => (prev && prev.ratio === ratio && prev.snapped === snapped ? prev : { fig: cur.fig, handle: cur.handle, ratio, snapped, cropUrl: prev?.cropUrl ?? null }));
  }

  function endFigDrag(event: PointerEvent<HTMLButtonElement>) {
    const cur = figDragRef.current;
    if (!cur || cur.pointerId !== event.pointerId) return;
    event.stopPropagation();
    figDragRef.current = null;
    setFigDrag(null);
    onDraggingFigureChange?.(false);
    const baseRatio = cur.fig.current_ratio || cur.origW / cur.tw;
    if (Math.abs(cur.ratio - baseRatio) >= 0.01) {
      onResizeFigure?.(cur.fig, cur.ratio);
    }
  }

  function start(event: PointerEvent<HTMLElement>) {
    if (!event.currentTarget.contains(event.target as Node) || (event.target as HTMLElement).closest("[data-pdf-control]")) return;
    if (event.button !== 0 || !interactive) return;
    if (event.ctrlKey) return;

    const point = coordinates(event.clientX, event.clientY, event.currentTarget);
    figClickStart.current = [event.clientX, event.clientY];
    if (event.altKey || (!directEditMode && !onText(...point))) {
      event.preventDefault();
      window.getSelection()?.removeAllRanges();
      cancelTextDrag();
      drag.current = { id: event.pointerId, start: point };
      event.currentTarget.setPointerCapture(event.pointerId);
      setBox([...point, 0, 0]);
      return;
    }

    const hit = hitTestPageLines(lines, point[0], point[1], 16);
    if (!hit) return;
    if (directEditMode) {
      event.preventDefault();
      event.currentTarget.focus({ preventScroll: true });
    }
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
    if (directEditMode) event.currentTarget.setPointerCapture(event.pointerId);
  }

  function onText(x: number, y: number) {
    const hasGlyph = ([x0, y0, x1, y1]: Word) => x0 <= x && x <= x1 && y0 <= y && y <= y1;
    return visibleWords.some(word => !marginNumbers.has(word) && hasGlyph(word)) &&
      !words.some(word => word[5] && hasGlyph(word)) && !hitTestFigure(x, y);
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
      if (!event.buttons) { cancelTextDrag(); return; }
      if (!td.moved && Math.hypot(event.clientX - td.startClient[0], event.clientY - td.startClient[1]) >= (directEditMode ? 3 : 6)) {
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
      if (td.moved && directEditMode) {
        setLiveRibbons(buildSelectionRibbons(lines, td.anchor, td.visLineIdx, td.visX, true));
        scheduleViscousTick();
      }
      return;
    }
    if (interactive) {
      const nearWord = directEditMode ? hitTestPageLines(lines, point[0], point[1], 5) !== null : onText(...point);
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
      const [sx, sy] = figClickStart.current ?? [event.clientX, event.clientY];
      figClickStart.current = null;
      if (rect[2] * width / size[0] >= 12 && rect[3] * width / size[0] >= 12) {
        const selectedWords = visibleWords.filter(word => {
          if (marginNumbers.has(word)) return false;
          const [x, y, x1, y1] = word;
          const overlapX = Math.min(x1, rect[0] + rect[2]) - Math.max(x, rect[0]);
          const overlapY = Math.min(y1, rect[1] + rect[3]) - Math.max(y, rect[1]);
          const wordH = y1 - y;
          return overlapX > 0 && overlapY > 0 && (wordH <= 0 || overlapY >= wordH * 0.35);
        }).map(word => word[4]).join(" ");
        onSelect(page, { rect, rects: [rect], anchorRect: rect, text: selectedWords, box: true, jump: false });
      } else if (!directEditMode && Math.hypot(event.clientX - sx, event.clientY - sy) < 6) {
        onPaperClick(...point);
      }
      return;
    }

    const td = textDrag.current;
    if (td?.id === event.pointerId) {
      const finalHead = hitTestPageLines(lines, point[0], point[1]) ?? td.head;
      const moved = td.moved;
      const anchor = td.anchor;
      cancelTextDrag();
      if (moved) {
        figClickStart.current = null;
        const committed = buildSelectionRibbons(lines, anchor, finalHead.lineIdx, finalHead.snapX, false);
        const selectedText = extractTextBetweenHits(lines, anchor, finalHead);
        if (selectedText && committed.length && (directEditMode || window.getSelection()?.toString().trim())) {
          const rects = committed.map(r => r.rect);
          const anchorRect = committed[committed.length - 1].rect;
          const { contextBefore, contextAfter } = extractSurroundingContext(lines, anchor, finalHead);
          onSelect(page, {
            rect: unionRects(rects),
            rects,
            anchorRect,
            text: selectedText,
            contextBefore,
            contextAfter,
            box: false,
            jump: false,
          });
        }
        return;
      }
    }

    if (figClickStart.current && !event.ctrlKey) {
      const [sx, sy] = figClickStart.current;
      figClickStart.current = null;
      if (Math.hypot(event.clientX - sx, event.clientY - sy) < 6) {
        if (!directEditMode) {
          window.getSelection()?.removeAllRanges();
          onPaperClick(...point);
          return;
        }
        const hitFig = hitTestFigure(point[0], point[1]);
        if (hitFig) {
          onSelectFigure?.(hitFig);
          return;
        }
        if (selectedFigureId) onSelectFigure?.(undefined);
        if (directEditMode && onClickProse) {
          const hitWord = hitTestPageLines(lines, point[0], point[1], 10);
          if (hitWord) {
            const clickedWord = lines[hitWord.lineIdx]?.words[hitWord.wordIdx]?.text ?? "";
            onClickProse({ page, x_bp: point[0], y_bp: point[1], clicked_word: clickedWord, clientX: event.clientX, clientY: event.clientY });
            return;
          }
          if (lines.length === 0) {
            onClickProse({ page, x_bp: point[0], y_bp: point[1], clicked_word: "", clientX: event.clientX, clientY: event.clientY });
            return;
          }
        }
      }
    } else {
      figClickStart.current = null;
    }

    if (event.ctrlKey) {
      onSelect(page, { rect: [...point, 0, 0], text: "", box: false, jump: true });
    }
  }

  function doubleClick(event: MouseEvent<HTMLElement>) {
    if (!event.currentTarget.contains(event.target as Node) || (event.target as HTMLElement).closest("[data-pdf-control]")) return;
    if (!interactive || event.ctrlKey || event.altKey) return;
    const point = coordinates(event.clientX, event.clientY, event.currentTarget);
    const hit = hitTestPageLines(lines, point[0], point[1], 8);
    if (!hit) {
      onSelect(page, { rect: [...point, 0, 0], text: "", box: false, jump: false, semanticPoint: point });
      return;
    }
    const line = lines[hit.lineIdx];
    const word = line?.words[hit.wordIdx];
    if (!word || !word.text) return;
    const startHit: TextHit = { ...hit, charOffset: 0, snapX: word.x0, pullX: word.x0 };
    const endHit: TextHit = { ...hit, charOffset: word.chars.length, snapX: word.x1, pullX: word.x1 };
    const committed = buildSelectionRibbons(lines, startHit, endHit.lineIdx, endHit.snapX, false);
    if (committed.length) {
      const rects = committed.map(r => r.rect);
      const { contextBefore, contextAfter } = extractSurroundingContext(lines, startHit, endHit);
      onSelect(page, {
        rect: rects[0],
        rects,
        anchorRect: rects[0],
        text: word.text,
        semanticPoint: point,
        contextBefore,
        contextAfter,
        box: false,
        jump: false,
      });
    }
  }

  function contextMenu(event: MouseEvent<HTMLElement>) {
    if (!interactive || !onContextMenu) return;
    if (!event.currentTarget.contains(event.target as Node) || (event.target as HTMLElement).closest("[data-pdf-control]")) return;
    event.preventDefault();
    const [x_bp, y_bp] = coordinates(event.clientX, event.clientY, event.currentTarget);
    const hit = hitTestPageLines(lines, x_bp, y_bp, 8);
    const word = hit && lines[hit.lineIdx].words[hit.wordIdx];
    const context = hit && word ? extractSurroundingContext(lines, { ...hit, charOffset: 0 },
      { ...hit, charOffset: word.chars.length }) : undefined;
    onContextMenu({ page, x_bp, y_bp, clientX: event.clientX, clientY: event.clientY,
      clicked_word: word?.text, context_before: context?.contextBefore, context_after: context?.contextAfter });
  }

  return (
    <article
      ref={surface}
      data-page={page}
      tabIndex={0}
      aria-label={lang === "en" ? `Page ${page}` : `第 ${page} 页`}
      className={`relative shrink-0 touch-none select-none bg-card shadow-sm outline outline-border focus-visible:outline-2 focus-visible:outline-ring ${
        overText && !altHeld && !box ? "cursor-text" : directEditMode ? "cursor-default" : "cursor-crosshair"
      }`}
      style={{ width, height: width * size[1] / size[0] }}
      onPointerDown={start}
      onPointerMove={move}
      onPointerUp={finish}
      onDoubleClick={doubleClick}
      onContextMenu={contextMenu}
      onPointerLeave={() => { if (!textDrag.current && overText) setOverText(false); }}
      onLostPointerCapture={() => { drag.current = null; setBox(null); cancelTextDrag(); }}
    >
      {shouldRender && <canvas ref={canvas} className="pointer-events-none absolute inset-0 size-full" aria-hidden
        data-turbo-strips={liveTurbo ? liveTurbo.strips.length : undefined} />}
      {!directEditMode && interactive && lines.length > 0 && (
        <div aria-hidden className="pdf-text-layer pointer-events-none absolute inset-0 select-text">
          {[...marginNumbers].map(([x0, y0, x1, y1, text], i) => (
            <span key={i} className="pointer-events-none absolute select-none" style={position([x0, y0, x1 - x0, y1 - y0], size)}>{text}</span>
          ))}
          {lines.map(line => {
            const scale = width / size[0];
            const height = (line.bottom - line.top) * scale;
            const glyphWidth = height * 0.48;
            return <div key={line.index} className="pointer-events-auto absolute whitespace-pre" style={{
              left: line.x0 * scale, top: line.top * scale, lineHeight: `${height}px`, fontSize: height * 0.8,
            }}>{line.words.map((word, i) => {
              const next = line.words[i + 1];
              const advance = (word.x1 - word.x0) * scale / word.chars.length;
              return <span key={i} style={{ letterSpacing: advance - glyphWidth,
                wordSpacing: next ? (next.x0 - word.x1) * scale - advance : 0 }}>
                {word.text}{" "}
              </span>;
            })}</div>;
          })}
        </div>
      )}
      {liveTurbo && <div ref={settleWash} aria-hidden className="pointer-events-none absolute inset-0 bg-white opacity-0" />}
      {activeTile && <canvas ref={tileCanvas} className="pointer-events-none absolute" style={position(activeTile.clip, size)} aria-hidden />}
      {!image && <div className="pointer-events-none absolute inset-0 grid place-items-center text-muted-foreground">
        {failed ? (lang === "en" ? "Failed to load page" : "页面加载失败") : shouldRender ? (lang === "en" ? "Loading page…" : "正在加载页面…") : (lang === "en" ? `Page ${page}` : `第 ${page} 页`)}
      </div>}
      {matches.map((rect, i) => <div key={i} className="pointer-events-none absolute bg-brand/22" style={position(rect, size)} />)}
      {activeMatch?.map((rect, i) => <div key={i} aria-hidden className="pointer-events-none absolute rounded-[2px] bg-brand/35 ring-1 ring-brand" style={position(rect, size)} />)}
      {annotations.map((rect, i) => <div key={i} className="pointer-events-none absolute border-b-2 border-brand/65" style={position(rect, size)} />)}
      {!!remarks?.length && (
        <svg
          viewBox={`0 0 ${size[0]} ${size[1]}`}
          className="pointer-events-none absolute inset-0 size-full overflow-visible"
          aria-label={lang === "en" ? "Page remark highlights" : "页面备注高亮"}
        >
          {remarks.map(remark => {
            const shapes = buildRemarkContours(remark.rects_bp?.length ? remark.rects_bp : [remark.union_box_bp]);
            const active = hoveredRemarkId === remark.id || activeRemarkId === remark.id;
            const fill = active ? "rgba(139, 92, 246, 0.22)" : "rgba(139, 92, 246, 0.14)";
            return (
              <g
                key={remark.id}
                data-pdf-control=""
                role="button"
                tabIndex={0}
                aria-label={lang === "en" ? `Edit remark: ${remark.text}` : `编辑备注：${remark.text}`}
                className="pointer-events-auto cursor-pointer outline-none"
                onMouseEnter={() => setHoveredRemarkId(remark.id)}
                onMouseLeave={() => setHoveredRemarkId(prev => (prev === remark.id ? null : prev))}
                onPointerDown={e => e.stopPropagation()}
                onClick={e => { e.stopPropagation(); onRemarkClick?.(remark); }}
                onKeyDown={e => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    e.stopPropagation();
                    onRemarkClick?.(remark);
                  }
                }}
              >
                <title>{remark.text}</title>
                {shapes.map((shape, si) =>
                  shape.kind === "rect" ? (
                    <rect
                      key={si}
                      x={shape.x}
                      y={shape.y}
                      width={shape.w}
                      height={shape.h}
                      rx={3}
                      ry={3}
                      fill={fill}
                      stroke="#8b5cf6"
                      strokeWidth={1.25}
                      vectorEffect="non-scaling-stroke"
                    />
                  ) : (
                    <path
                      key={si}
                      d={shape.d}
                      fill={fill}
                      stroke="#8b5cf6"
                      strokeWidth={1.25}
                      strokeLinejoin="round"
                      vectorEffect="non-scaling-stroke"
                    />
                  )
                )}
              </g>
            );
          })}
        </svg>
      )}
      {pulse?.rects.map((rect, i) => <div key={`${pulse.key}:${i}`} className="pdf-pulse pointer-events-none absolute rounded-sm bg-brand/28 ring-2 ring-brand/70" style={position(rect, size)} />)}
      {(() => {
        const selectedFig = selectedFigureId ? figures?.find(f => f.id === selectedFigureId) : undefined;
        if (!selectedFig) return null;
        const activeDrag = figDrag?.fig.id === selectedFig.id ? figDrag : null;
        const activePending = !activeDrag && pendingResize?.id === selectedFig.id ? pendingResize : null;
        const baseBox = activePending ? activePending.origBox : selectedFig.box_bp;
        const [x0, y0, x1, y1] = baseBox;
        const origW = Math.max(4, x1 - x0);
        const origH = Math.max(4, y1 - y0);
        const previewRatio = activeDrag?.ratio ?? activePending?.targetRatio;
        let frame: Rect = [x0, y0, origW, origH];
        if (previewRatio !== undefined) {
          const tw = Math.max(80, selectedFig.textwidth_bp || size[0] * 0.72);
          const baseRatio = activePending ? activePending.origRatio : (selectedFig.current_ratio || origW / tw);
          const scale = previewRatio / Math.max(0.05, baseRatio);
          const liveW = origW * scale;
          const liveH = origH * scale;
          const cx = (x0 + x1) / 2;
          const cy = (y0 + y1) / 2;
          frame = [cx - liveW / 2, cy - liveH / 2, liveW, liveH];
        }
        let cropUrl: string | null = null;
        if (activeDrag) {
          cropUrl = activeDrag.cropUrl;
        } else if (activePending && !activePending.replacing) {
          const cropKey = `${selectedFig.id}:${baseBox.join(",")}`;
          if (figCropRef.current?.key === cropKey) {
            cropUrl = figCropRef.current.dataUrl;
          } else {
            cropUrl = cropFigureFromCanvas(baseBox);
            if (cropUrl) figCropRef.current = { key: cropKey, dataUrl: cropUrl };
          }
        }
        const showLivePixelResize = Boolean((activeDrag || (activePending && !activePending.replacing)) && cropUrl);
        const unit = selectedFig.width_unit && selectedFig.width_unit !== "scale" ? selectedFig.width_unit : "\\textwidth";
        const handles: readonly { id: "nw" | "ne" | "sw" | "se"; cls: string }[] = [
          { id: "nw", cls: "-top-1 -left-1 cursor-nwse-resize" },
          { id: "ne", cls: "-top-1 -right-1 cursor-nesw-resize" },
          { id: "sw", cls: "-bottom-1 -left-1 cursor-nesw-resize" },
          { id: "se", cls: "-bottom-1 -right-1 cursor-nwse-resize" },
        ];
        const maskRect: Rect = [Math.max(0, x0 - 1), Math.max(0, y0 - 1), Math.min(size[0], origW + 2), Math.min(size[1], origH + 2)];
        return (
          <>
            {showLivePixelResize && (
              <div
                aria-hidden
                data-pdf-control=""
                className="pointer-events-none absolute z-[9] bg-white"
                style={position(maskRect, size)}
              />
            )}
            <div
              data-pdf-control=""
              className={`pointer-events-none absolute z-10 ${
                showLivePixelResize
                  ? activePending
                    ? "border border-brand/60 bg-white shadow-[0_4px_14px_rgba(0,0,0,0.08)] transition-[left,top,width,height] duration-150"
                    : "border-[1.5px] border-brand bg-white shadow-[0_6px_20px_rgba(0,0,0,0.12)]"
                  : activePending
                    ? "border-[1.5px] border-dashed border-brand/80 bg-brand/8 transition-[left,top,width,height] duration-150"
                    : "border-[1.5px] border-brand bg-brand/6"
              }`}
              style={position(frame, size)}
            >
              {showLivePixelResize && cropUrl && (
                <img
                  src={cropUrl}
                  alt=""
                  draggable={false}
                  className="pointer-events-none block size-full object-fill select-none"
                />
              )}
              {!activePending && handles.map(h => (
                <button
                  key={h.id}
                  type="button"
                  data-pdf-control=""
                  aria-label={lang === "en" ? "Drag to resize figure width" : "拖拽调整图像宽度"}
                  onPointerDown={e => startFigDrag(e, selectedFig, h.id)}
                  onPointerMove={moveFigDrag}
                  onPointerUp={endFigDrag}
                  onLostPointerCapture={() => {
                    if (figDragRef.current) {
                      figDragRef.current = null;
                      setFigDrag(null);
                      onDraggingFigureChange?.(false);
                    }
                  }}
                  className={`pointer-events-auto absolute size-2 rounded-[2px] border-[1.5px] border-brand bg-card shadow-xs ${h.cls}`}
                />
              ))}
              {activeDrag && (
                <ViewportSafe position={activeDrag.ratio} className="pointer-events-none absolute -top-7 left-1/2 -translate-x-1/2 rounded-md border border-brand/50 bg-popover/96 px-2 py-0.5 font-mono text-[11px] font-medium whitespace-nowrap tabular-nums text-brand shadow-md">
                  {activeDrag.ratio >= 0.995 ? `1.00${unit}` : `${activeDrag.ratio.toFixed(2)}${unit}`} ({Math.round(activeDrag.ratio * 100)}%)
                </ViewportSafe>
              )}
              {activePending && (
                <ViewportSafe position={frame.join()} className={
                  showLivePixelResize
                    ? "pointer-events-none absolute top-1.5 right-1.5 flex items-center gap-1 rounded-full border border-brand/35 bg-popover/92 px-2 py-0.5 text-[10px] font-medium whitespace-nowrap text-brand shadow-xs"
                    : "pointer-events-none absolute -top-7 left-1/2 flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-brand/45 bg-popover/96 px-2.5 py-0.5 text-[11px] font-medium whitespace-nowrap tabular-nums text-brand shadow-md"
                }>
                  <span className="size-1.5 animate-pulse rounded-full bg-brand" />
                  <span>{activePending.replacing ? (lang === "en" ? "Replacing…" : "替换中…") : (lang === "en" ? "Syncing…" : "同步中…")}</span>
                </ViewportSafe>
              )}
            </div>
          </>
        );
      })()}
      {liveRibbons.map((ribbon, i) => (
        <div
          key={`live-${i}`}
          className={`pointer-events-none absolute rounded-[2px] bg-brand/24 ${
            ribbon.activeEdge === "right"
              ? "border-r-2 border-brand/85 shadow-[2px_0_6px_-1px_color-mix(in_srgb,var(--brand)_45%,transparent)]"
              : ribbon.activeEdge === "left"
                ? "border-l-2 border-brand/85 shadow-[-2px_0_6px_-1px_color-mix(in_srgb,var(--brand)_45%,transparent)]"
                : ""
          }`}
          style={position(ribbon.rect, size)}
        />
      ))}
      {box && <div className="pointer-events-none absolute border border-dashed border-brand/80 bg-brand/12" style={position(box, size)} />}
      {children}
    </article>
  );
}
