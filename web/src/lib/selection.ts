import type { Annotation, Anchor, OutlineEntry, Rect, Word } from "./contracts";

export function filename(path: string) {
  return path.split(/[\\/]/).at(-1) || path;
}

export function projectLabel(path: string) {
  const parts = path.split(/[\\/]/).filter(Boolean);
  return parts.length >= 2 ? `${parts.at(-2)} / ${parts.at(-1)}` : (parts.at(-1) || path);
}

export function rectBetween(x: number, y: number, endX: number, endY: number): Rect {
  return [Math.min(x, endX), Math.min(y, endY), Math.abs(endX - x), Math.abs(endY - y)];
}

export function searchPage(words: Word[], query: string): Rect[][] {
  if (!query) return [];
  let text = "";
  const offsets = words.map(word => {
    const start = text.length;
    text += word[4].toLowerCase();
    const end = text.length;
    text += " ";
    return { start, end, word };
  });
  const matches: Rect[][] = [];
  let cursor = 0;
  while ((cursor = text.indexOf(query, cursor)) >= 0) {
    const end = cursor + query.length;
    const rects: Rect[] = [];
    for (let i = firstOverlappingWord(offsets, cursor); i < offsets.length && offsets[i].start < end; i++) {
      const { start, end: wordEnd, word: [x, y, x1, y1] } = offsets[i];
      const scale = (x1 - x) / (wordEnd - start || 1);
      const left = Math.max(start, cursor);
      rects.push([x + (left - start) * scale, y, (Math.min(end, wordEnd) - left) * scale, y1 - y]);
    }
    matches.push(rects);
    cursor = end;
  }
  return matches;
}

function firstOverlappingWord(offsets: { end: number }[], cursor: number) {
  let lo = 0;
  let hi = offsets.length;
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2);
    if (offsets[mid].end <= cursor) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

export function anchorMarkdown(
  anchor: Partial<Anchor> & Pick<Annotation, "tex_file" | "line" | "page">,
  comment: string,
) {
  const first = anchor.line_start ?? anchor.line;
  const last = anchor.line_end ?? first;
  return [
    `- 源文件：${anchor.file ?? anchor.tex_file ?? "未知"}`,
    first ? `- 行号：${first === last ? first : `${first}–${last}`}` : (anchor.page ? `- PDF 页码：第 ${anchor.page} 页` : "- 行号：待定位"),
    anchor.source_sha256 && `- source_sha256：${anchor.source_sha256}`,
    anchor.selected_text && `- PDF 选文：${anchor.selected_text}`,
    anchor.tex_snippet && `- 目标句 LaTeX 源码：\n${anchor.tex_snippet.split("\n").map(line => "    " + line).join("\n")}`,
    (anchor.context_before || anchor.context_after) && `- 相邻上下文：${[anchor.context_before && `前句: ${anchor.context_before}`, anchor.context_after && `后句: ${anchor.context_after}`].filter(Boolean).join(" | ")}`,
    comment && `- 修改要求：${comment}`,
  ].filter(Boolean).join("\n");
}


export function formatOutline(outline: OutlineEntry[]) {
  const baseDepth = outline.reduce((base, [depth]) => Math.min(base, Math.max(1, depth)), Infinity);
  const unnumbered = /^(abstract|acknowledg(?:e)?ments?|declaration of interests?|funding|author contributions?|data availability|supplementary(?: material| data)?|references|bibliography|nomenclature|preface|contents)\b|^(摘要|致谢|参考文献|利益冲突声明)(?=$|\s|[:：])/i;
  const numbered = /^((?:\d+\.)*\d+\.?|[IVXLCDM]+\.|[A-Z]\.\d+(?:\.\d+)*|[A-Z]\.|Appendix\s+[A-Z0-9]+[:.]?)\s+(.+)$/i;
  let counters: number[] = [];
  let appendixIndex = 0;

  return outline.map(([depth, rawTitle, target]) => {
    const level = Math.min(Math.max(0, depth - baseDepth), 6);
    let title = rawTitle.trim();
    let number = "";
    const prefix = title.match(numbered);

    if (prefix) {
      number = prefix[1].replace(/\.$/, "");
      title = prefix[2];
      if (level === 0 && /^\d+$/.test(number)) counters = [Number(number)];
    } else if (level === 0 && /^appendix\b/i.test(title)) {
      appendixIndex += 1;
      counters = [appendixIndex];
      number = String.fromCharCode(64 + appendixIndex);
    } else if (!unnumbered.test(title)) {
      counters = counters.slice(0, level + 1);
      while (counters.length < level) counters.push(1);
      counters[level] = (counters[level] ?? 0) + 1;
      number = appendixIndex
        ? [String.fromCharCode(64 + appendixIndex), ...counters.slice(1)].join(".")
        : counters.join(".");
    }

    return { level, number, title, target };
  });
}

export interface PdfWordSlot {
  x0: number;
  x1: number;
  text: string;
  chars: string[];
}

export interface PdfLine {
  index: number;
  top: number;
  bottom: number;
  bandTop: number;
  bandBottom: number;
  x0: number;
  x1: number;
  words: PdfWordSlot[];
}

export interface TextHit {
  lineIdx: number;
  wordIdx: number;
  charOffset: number;
  snapX: number;
  pullX: number;
}

export interface SelectionRibbon {
  rect: Rect;
  activeEdge: "left" | "right" | null;
}

export function buildPageLines(words: Word[]): PdfLine[] {
  if (!words.length) return [];
  interface RawWord { x0: number; y0: number; x1: number; y1: number; text: string }
  interface RawLine { items: RawWord[]; midY: number; avgH: number; lastX0: number; lastX1: number }

  const rawLines: RawLine[] = [];
  for (const [x0, y0, x1, y1, raw] of words) {
    const text = raw.trim();
    if (!text || x1 <= x0 || y1 <= y0) continue;
    const h = y1 - y0;
    const midY = (y0 + y1) / 2;
    const prev = rawLines.at(-1);
    if (
      prev &&
      Math.abs(midY - prev.midY) <= Math.max(prev.avgH, h) * 0.58 &&
      x0 >= prev.lastX0 - 4 &&
      x0 - prev.lastX1 <= Math.max(36, prev.avgH * 3.2)
    ) {
      const n = prev.items.length;
      prev.items.push({ x0, y0, x1, y1, text });
      prev.midY = (prev.midY * n + midY) / (n + 1);
      prev.avgH = (prev.avgH * n + h) / (n + 1);
      prev.lastX0 = x0;
      prev.lastX1 = Math.max(prev.lastX1, x1);
    } else {
      rawLines.push({ items: [{ x0, y0, x1, y1, text }], midY, avgH: h, lastX0: x0, lastX1: x1 });
    }
  }

  const lines: PdfLine[] = [];
  for (const raw of rawLines) {
    const items = raw.items.sort((a, b) => a.x0 - b.x0);
    const heights = items.map(w => w.y1 - w.y0).sort((a, b) => a - b);
    const medH = heights[Math.floor(heights.length / 2)] || raw.avgH;
    const mids = items.map(w => (w.y0 + w.y1) / 2).sort((a, b) => a - b);
    const medMid = mids[Math.floor(mids.length / 2)] || raw.midY;
    const minY = Math.min(...items.map(w => w.y0));
    const maxY = Math.max(...items.map(w => w.y1));
    const top = Math.max(minY - 0.6, medMid - medH * 0.72);
    const bottom = Math.min(maxY + 0.6, medMid + medH * 0.72);

    const slots: PdfWordSlot[] = items.map(w => ({
      x0: w.x0,
      x1: w.x1,
      text: w.text,
      chars: Array.from(w.text),
    }));
    for (let i = 1; i < slots.length; i++) {
      if (slots[i].x0 < slots[i - 1].x1) {
        const seam = (slots[i - 1].x1 + slots[i].x0) / 2;
        if (seam > slots[i - 1].x0 && seam < slots[i].x1) {
          slots[i - 1].x1 = seam;
          slots[i].x0 = seam;
        }
      }
    }

    lines.push({
      index: lines.length,
      top,
      bottom: Math.max(top + 2, bottom),
      bandTop: top,
      bandBottom: Math.max(top + 2, bottom),
      x0: slots[0].x0,
      x1: slots[slots.length - 1].x1,
      words: slots,
    });
  }

  // Ensure zero vertical overlap and seamless multi-line band bridging within the same column
  for (let i = 0; i + 1 < lines.length; i++) {
    const curr = lines[i];
    const next = lines[i + 1];
    const horizOverlap = Math.min(curr.x1, next.x1) - Math.max(curr.x0, next.x0);
    if (horizOverlap > 12 && next.top >= curr.top - 2) {
      const gap = next.top - curr.bottom;
      const lineH = curr.bottom - curr.top;
      if (gap < 0) {
        const seam = (curr.bottom + next.top) / 2;
        curr.bottom = seam;
        next.top = seam;
        curr.bandBottom = seam;
        next.bandTop = seam;
      } else if (gap <= lineH * 0.55) {
        const seam = (curr.bottom + next.top) / 2;
        curr.bandBottom = seam;
        next.bandTop = seam;
      }
    }
  }
  return lines;
}

export function hitTestPageLines(lines: PdfLine[], px: number, py: number, maxVerticalDist = Infinity): TextHit | null {
  if (!lines.length) return null;
  let bestLine = lines[0];
  let bestScore = Infinity;
  let bestVy = Infinity;

  for (const line of lines) {
    const vy = py < line.top ? line.top - py : py > line.bottom ? py - line.bottom : 0;
    const hx = px < line.x0 ? line.x0 - px : px > line.x1 ? px - line.x1 : 0;
    const score = vy * 4.5 + hx * 0.12;
    if (score < bestScore) {
      bestScore = score;
      bestVy = vy;
      bestLine = line;
    }
  }
  if (bestVy > maxVerticalDist) return null;

  const { words } = bestLine;
  let wordIdx = 0;
  let charOffset = 0;
  let snapX = bestLine.x0;

  if (px <= words[0].x0) {
    wordIdx = 0;
    charOffset = 0;
    snapX = words[0].x0;
  } else if (px >= words[words.length - 1].x1) {
    wordIdx = words.length - 1;
    charOffset = words[wordIdx].chars.length;
    snapX = words[wordIdx].x1;
  } else {
    for (let i = 0; i < words.length; i++) {
      const w = words[i];
      if (px >= w.x0 && px <= w.x1) {
        const len = Math.max(1, w.chars.length);
        const ratio = (px - w.x0) / Math.max(0.01, w.x1 - w.x0);
        charOffset = Math.round(Math.min(1, Math.max(0, ratio)) * len);
        wordIdx = i;
        snapX = w.x0 + (charOffset / len) * (w.x1 - w.x0);
        break;
      }
      if (i + 1 < words.length && px > w.x1 && px < words[i + 1].x0) {
        const mid = (w.x1 + words[i + 1].x0) / 2;
        if (px < mid) {
          wordIdx = i;
          charOffset = w.chars.length;
          snapX = w.x1;
        } else {
          wordIdx = i + 1;
          charOffset = 0;
          snapX = words[i + 1].x0;
        }
        break;
      }
    }
  }

  let pullX: number;
  if (px < bestLine.x0) {
    pullX = bestLine.x0 + Math.tanh((px - bestLine.x0) / 10) * 4.5;
  } else if (px > bestLine.x1) {
    pullX = bestLine.x1 + Math.tanh((px - bestLine.x1) / 10) * 4.5;
  } else {
    // Magnetic detent: 62% smooth cursor follow + 38% character snap attraction while dragging
    pullX = snapX + (px - snapX) * 0.62;
  }

  return { lineIdx: bestLine.index, wordIdx, charOffset, snapX, pullX };
}

export function compareTextHits(a: TextHit, b: TextHit): number {
  if (a.lineIdx !== b.lineIdx) return a.lineIdx - b.lineIdx;
  if (a.wordIdx !== b.wordIdx) return a.wordIdx - b.wordIdx;
  return a.charOffset - b.charOffset;
}

export function extractTextBetweenHits(lines: PdfLine[], a: TextHit, b: TextHit): string {
  const [start, end] = compareTextHits(a, b) <= 0 ? [a, b] : [b, a];
  if (start.lineIdx === end.lineIdx && start.wordIdx === end.wordIdx && start.charOffset === end.charOffset) {
    return "";
  }
  const lineChunks: string[] = [];
  for (let li = start.lineIdx; li <= end.lineIdx; li++) {
    const line = lines[li];
    if (!line) continue;
    const wStart = li === start.lineIdx ? start.wordIdx : 0;
    const wEnd = li === end.lineIdx ? end.wordIdx : line.words.length - 1;
    const wordPieces: string[] = [];
    for (let wi = wStart; wi <= wEnd; wi++) {
      const w = line.words[wi];
      if (!w) continue;
      const c0 = li === start.lineIdx && wi === start.wordIdx ? start.charOffset : 0;
      const c1 = li === end.lineIdx && wi === end.wordIdx ? end.charOffset : w.chars.length;
      if (c1 > c0) wordPieces.push(w.chars.slice(c0, c1).join(""));
    }
    if (wordPieces.length) lineChunks.push(wordPieces.join(" "));
  }
  return lineChunks.join(" ").trim();
}

export function buildSelectionRibbons(
  lines: PdfLine[],
  anchor: TextHit,
  headLineIdx: number,
  activeX: number,
  dragging: boolean,
): SelectionRibbon[] {
  const anchorLine = lines[anchor.lineIdx];
  const headLine = lines[headLineIdx];
  if (!anchorLine || !headLine) return [];

  if (anchor.lineIdx === headLineIdx) {
    const left = Math.min(anchor.snapX, activeX);
    const right = Math.max(anchor.snapX, activeX);
    if (right - left < 0.3) return [];
    return [{
      rect: [left, headLine.top, right - left, headLine.bottom - headLine.top],
      activeEdge: !dragging ? null : activeX >= anchor.snapX ? "right" : "left",
    }];
  }

  const forward = headLineIdx > anchor.lineIdx;
  const firstIdx = forward ? anchor.lineIdx : headLineIdx;
  const lastIdx = forward ? headLineIdx : anchor.lineIdx;
  const ribbons: SelectionRibbon[] = [];

  for (let idx = firstIdx; idx <= lastIdx; idx++) {
    const line = lines[idx];
    const y0 = idx > firstIdx ? line.bandTop : line.top;
    const y1 = idx < lastIdx ? line.bandBottom : line.bottom;
    let x0 = line.x0;
    let x1 = line.x1;
    if (idx === anchor.lineIdx) {
      if (forward) x0 = Math.min(anchor.snapX, line.x1);
      else x1 = Math.max(anchor.snapX, line.x0);
    }
    if (idx === headLineIdx) {
      if (forward) x1 = Math.max(line.x0, activeX);
      else x0 = Math.min(line.x1, activeX);
    }
    if (x1 - x0 > 0.2) {
      ribbons.push({
        rect: [x0, y0, x1 - x0, y1 - y0],
        activeEdge: dragging && idx === headLineIdx ? (forward ? "right" : "left") : null,
      });
    }
  }
  return ribbons;
}

export function mergeAnnotationLineRects(rects: Rect[], marginNumbers: ReadonlySet<Word>): Rect[] {
  const margin = Array.from(marginNumbers);
  const valid = rects.filter(([x, y, w, h]) => [x, y, w, h].every(Number.isFinite) && w > 0 && h > 0 &&
    !margin.some(([mx, my, mr, mb]) => Math.abs(x - mx) <= 2 && Math.abs(y - my) <= 4 &&
      Math.abs(x + w - mr) <= 2 && Math.abs(y + h - mb) <= 4));
  const rows: { first: Rect; band: Rect }[] = [];
  for (const rect of valid.sort((a, b) => a[1] - b[1] || a[0] - b[0])) {
    const [x, y, w, h] = rect;
    const row = rows.find(({ first: [, top, , height] }) =>
      Math.abs(top - y) <= 4 || Math.min(top + height, y + h) - Math.max(top, y) >= 0.45 * Math.min(height, h));
    if (row) {
      const [left, top, width, height] = row.band;
      const start = Math.min(x, left);
      row.band = [start, top, Math.max(x + w, left + width) - start, Math.max(y + h, top + height) - top];
    } else rows.push({ first: rect, band: rect });
  }
  return rows.map(({ band }) => band);
}
