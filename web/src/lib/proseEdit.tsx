import {
  ArrowUpRight,
  Bold,
  Check,
  Italic,
  RemoveFormatting,
  Strikethrough,
  Underline,
  X,
} from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent, type RefObject } from "react";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Tooltip, TooltipContent, TooltipTrigger } from "../components/ui/tooltip";
import type { Anchor, CiteOption, LabelCategory, LabelOption, ParagraphEditAnchor, PdfLineMetric, RefItem, Size } from "./contracts";
import type { Lang } from "./i18n";
import { headingLevels, type HeadingLevel } from "./shortcuts";
import { CitationEditor, renderMathPreviewHtml, VisualMathEditor } from "./mathEdit";
import { useViewportSafe } from "./safeViewport";
import { cn } from "./utils";

export interface DirectEditSavePayload {
  replacement: string;
  overrideSpan?: [number, number];
  overrideOriginal?: string;
}

/* -------------------------------------------------------------------------- */
/*  Shared Formatting Constants & Helpers                                     */
/* -------------------------------------------------------------------------- */

const TEXT_COLORS = [
  { name: "", label: "默认颜色", labelEn: "Default color", hex: "" },
  { name: "red", label: "红色", labelEn: "Red", hex: "#ef4444" },
  { name: "blue", label: "蓝色", labelEn: "Blue", hex: "#3b82f6" },
  { name: "teal", label: "绿色", labelEn: "Green", hex: "#10b981" },
  { name: "orange", label: "橙色", labelEn: "Orange", hex: "#f97316" },
  { name: "purple", label: "紫色", labelEn: "Purple", hex: "#a855f7" },
] as const;

const COLOR_HEX_MAP: Record<string, string> = {
  red: "#ef4444",
  blue: "#3b82f6",
  teal: "#10b981",
  orange: "#f97316",
  purple: "#a855f7",
  green: "#16a34a",
  gray: "#71717a",
  magenta: "#d946ef",
  cyan: "#06b6d4",
};

function colorCss(name: string): string | undefined {
  const key = name.trim().toLowerCase();
  if (!key) return undefined;
  return COLOR_HEX_MAP[key] ?? (/^[a-z]+$|^#[0-9a-f]{3,6}$/i.test(key) ? key : undefined);
}

const CATEGORY_LABELS: Record<LabelCategory, string> = {
  fig: "图",
  tab: "表",
  eq: "式",
  sec: "节",
  other: "标",
};

const REF_PREFIX_PRESETS: readonly { label: string; prefix: string; cmd: string }[] = [
  { label: "figure~", prefix: "figure~", cmd: "ref" },
  { label: "Figure~", prefix: "Figure~", cmd: "ref" },
  { label: "Fig.~", prefix: "Fig.~", cmd: "ref" },
  { label: "table~", prefix: "table~", cmd: "ref" },
  { label: "Table~", prefix: "Table~", cmd: "ref" },
  { label: "\\eqref", prefix: "", cmd: "eqref" },
  { label: "\\S\\ref", prefix: "\\S", cmd: "ref" },
  { label: "纯编号", prefix: "", cmd: "ref" },
];

interface PhraseStyle {
  bold: boolean;
  italic: boolean;
  underline: boolean;
  strike: boolean;
  color: string;
}

export type ProseFormat = "bold" | "italic" | "underline";
type FormatAction = ProseFormat | "strike" | "clear" | { color: string };

const headingCommands = { body: "", h1: "section", h2: "subsection", h3: "subsubsection" } as const;

export function headingEdit(anchor: Anchor, level: HeadingLevel): DirectEditSavePayload | undefined {
  const command = headingCommands[level];
  const current = anchor.heading;
  if (current) {
    if (command === current.command) return;
    return { replacement: command ? `\\${command}${current.tex.slice(current.command.length + 1)}` : current.body,
      overrideSpan: current.span, overrideOriginal: current.tex };
  }
  const phrase = anchor.phrase_tex ?? anchor.tex_snippet;
  if (command && phrase.trim()) return { replacement: phrase.replace(/\S[\s\S]*\S|\S/, text => `\\${command}{${text}}`) };
}

function applyPhraseStyles(
  inner: string,
  style: PhraseStyle,
  italicCmd: "emph" | "textit" = "emph",
  colorSyntax: "textcolor" | "color_group" = "textcolor"
): string {
  let out = inner;
  if (style.strike) out = `\\sout{${out}}`;
  if (style.underline) out = `\\underline{${out}}`;
  if (style.italic) out = `\\${italicCmd}{${out}}`;
  if (style.bold) out = `\\textbf{${out}}`;
  if (style.color) {
    out = colorSyntax === "color_group"
      ? `{\\color{${style.color}}${out}}`
      : `\\textcolor{${style.color}}{${out}}`;
  }
  return out;
}

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatCiteChipLabel(keys: string[], cmd: string, citeMap: Map<string, CiteOption>): string {
  const isTextual = cmd === "citet" || cmd === "textcite";
  const names = keys.map(k => {
    const raw = (citeMap.get(k)?.label ?? k).trim();
    if (isTextual) return raw;
    return raw.replace(/^\((.*)\)$/, "$1").replace(/\s*\((\d{4}[a-z]?)\)/g, " $1").trim();
  });
  const joined = names.join("; ");
  if (isTextual) return joined;
  return `(${joined})`;
}

function formatCiteChipHtml(keys: string[], cmd: string, citeMap: Map<string, CiteOption>): string {
  return escapeHtml(formatCiteChipLabel(keys, cmd, citeMap)).replace(/\bet al\./g, "<em>et al.</em>");
}

function formatRefChipLabel(cmd: string, key: string, labelMap: Map<string, LabelOption>, bareNumber = false): string {
  const info = labelMap.get(key);
  if (info?.number) {
    if (cmd === "eqref") return `(${info.number})`;
    if (bareNumber && cmd !== "autoref" && cmd !== "cref" && cmd !== "Cref") return info.number;
    const cat = CATEGORY_LABELS[info.category];
    return cat !== "标" ? `${cat} ${info.number}` : info.number;
  }
  return key;
}

/* -------------------------------------------------------------------------- */
/*  LaTeX Mixed-Prose Parser -> Rich DOM + DOM -> LaTeX Serializer            */
/* -------------------------------------------------------------------------- */

type ProseNode =
  | { kind: "text"; text: string; start: number; end: number }
  | { kind: "math"; raw: string; open: string; close: string; inner: string }
  | { kind: "cite"; raw: string; cmd: string; opts: string; keys: string[] }
  | { kind: "ref"; raw: string; cmd: string; key: string }
  | { kind: "raw"; raw: string; text: string }
  | { kind: "style"; style: StyleFrame["style"]; cmd: string; color?: string; contentStart: number; children: ProseNode[] };

type ChipNode = Extract<ProseNode, { kind: "math" | "cite" | "ref" | "raw" }>;

function readBalancedBraces(src: string, start: number): { content: string; end: number } | null {
  if (src[start] !== "{") return null;
  let i = start + 1;
  let depth = 1;
  while (i < src.length && depth > 0) {
    const ch = src[i];
    if (ch === "\\") {
      i += 2;
      continue;
    }
    if (ch === "{") depth++;
    else if (ch === "}") depth--;
    i++;
  }
  if (depth !== 0) return null;
  return { content: src.slice(start + 1, i - 1), end: i };
}

function parseProseNodes(src: string, turbo = false): { nodes: ProseNode[]; supported: boolean; hasChips: boolean } {
  const nodes: ProseNode[] = [];
  let supported = true;
  let hasChips = false;
  let buf = "";
  let bufferStart = 0;
  let i = 0;

  const flush = () => {
    if (buf) {
      nodes.push({ kind: "text", text: buf, start: bufferStart, end: i });
      buf = "";
    }
  };

  while (i < src.length) {
    const ch = src[i];
    if (!buf) bufferStart = i;
    if (turbo && ch === "\\") {
      const literal = src.slice(i).match(TURBO_LITERAL);
      if (literal) {
        buf += literal[0];
        i += literal[0].length;
        continue;
      }
    }

    // Non-breaking space ~ -> \u00A0
    if (ch === "~") {
      buf += "\u00A0";
      i++;
      continue;
    }

    // Inline math $...$ (not $$)
    if (ch === "$" && src[i + 1] !== "$") {
      let j = i + 1;
      let found = -1;
      while (j < src.length) {
        if (src[j] === "\\") { j += 2; continue; }
        if (src[j] === "$") { found = j; break; }
        j++;
      }
      if (found > i + 1) {
        flush();
        const inner = src.slice(i + 1, found);
        nodes.push({ kind: "math", raw: src.slice(i, found + 1), open: "$", close: "$", inner });
        hasChips = true;
        i = found + 1;
        continue;
      }
      supported = false;
      buf += ch;
      i++;
      continue;
    }

    // Braced color group {\color{red}...}
    if (ch === "{") {
      const m = src.slice(i).match(/^\{\\color\{([^{}]+)\}\s*/);
      if (m) {
        const balanced = readBalancedBraces(src, i);
        if (balanced) {
          flush();
          const innerStart = m[0].length;
          const innerContent = src.slice(i + innerStart, balanced.end - 1);
          const sub = parseProseNodes(innerContent, turbo);
          if (!sub.supported) supported = false;
          if (sub.hasChips) hasChips = true;
          nodes.push({ kind: "style", style: "color", cmd: "color", color: m[1].trim(), contentStart: i + innerStart, children: sub.nodes });
          i = balanced.end;
          continue;
        }
      }
      supported = false;
      buf += ch;
      i++;
      continue;
    }

    // Backslash commands
    if (ch === "\\") {
      if (src[i + 1] === "\\") {
        flush();
        const raw = src.slice(i).match(/^\\\\\*?(?:\[[^\]]*\])?/)![0];
        nodes.push({ kind: "raw", raw, text: "" });
        i += raw.length;
        continue;
      }
      // Thin space \, -> \u2009
      if (src[i + 1] === ",") {
        buf += "\u2009";
        i += 2;
        continue;
      }
      // Inline math \(...\)
      if (src[i + 1] === "(") {
        const endIdx = src.indexOf("\\)", i + 2);
        if (endIdx > i + 2) {
          flush();
          const inner = src.slice(i + 2, endIdx);
          nodes.push({ kind: "math", raw: src.slice(i, endIdx + 2), open: "\\(", close: "\\)", inner });
          hasChips = true;
          i = endIdx + 2;
          continue;
        }
      }

      const cmdMatch = src.slice(i).match(/^\\([A-Za-z]+)/);
      if (!cmdMatch) {
        supported = false;
        buf += src.slice(i, i + 2);
        i += 2;
        continue;
      }
      const cmdName = cmdMatch[1];
      const afterCmd = i + cmdMatch[0].length;

      // Section symbol \S -> § (round-trips cleanly back to \S)
      if (cmdName === "S") {
        buf += "§";
        i = afterCmd;
        continue;
      }

      // Citation commands \cite*{...}
      if (/^cite|^parencite$|^textcite$|^autocite$/.test(cmdName)) {
        const citeMatch = src.slice(i).match(/^\\([A-Za-z*]+)((?:\[[^\]]*\])*)\{([^{}]+)\}/);
        if (citeMatch) {
          flush();
          const keys = citeMatch[3].split(",").map(s => s.trim()).filter(Boolean);
          nodes.push({ kind: "cite", raw: citeMatch[0], cmd: citeMatch[1], opts: citeMatch[2] ?? "", keys });
          hasChips = true;
          i += citeMatch[0].length;
          continue;
        }
      }

      // Cross-ref commands \ref{...}, \eqref{...}, \pageref{...}, \autoref{...}, \cref{...}, \Cref{...}
      if (/^(?:eq|page|auto|c|C)?ref$/.test(cmdName)) {
        const refMatch = src.slice(i).match(/^\\((?:eq|page|auto|c|C)?ref)\{([^{}]+)\}/);
        if (refMatch) {
          flush();
          nodes.push({ kind: "ref", raw: refMatch[0], cmd: refMatch[1], key: refMatch[2].trim() });
          hasChips = true;
          i += refMatch[0].length;
          continue;
        }
      }

      // Inline formatting commands
      if (/^(textbf|emph|textit|underline|sout|hl|note)$/.test(cmdName)) {
        const arg = readBalancedBraces(src, afterCmd);
        if (arg) {
          flush();
          const sub = parseProseNodes(arg.content, turbo);
          if (!sub.supported) supported = false;
          if (sub.hasChips) hasChips = true;
          const style = cmdName === "textbf" ? "bold"
            : cmdName === "underline" ? "underline"
            : cmdName === "sout" ? "strike"
            : cmdName === "hl" ? "highlight"
            : cmdName === "note" ? "note"
            : "italic";
          nodes.push({ kind: "style", style, cmd: cmdName, contentStart: afterCmd + 1, children: sub.nodes });
          i = arg.end;
          continue;
        }
      }

      if (cmdName === "textcolor" || cmdName === "color") {
        const colorArg = readBalancedBraces(src, afterCmd);
        const bodyArg = colorArg && (cmdName === "color"
          ? { content: src.slice(colorArg.end), end: src.length } : readBalancedBraces(src, colorArg.end));
        if (colorArg && bodyArg) {
          flush();
          const sub = parseProseNodes(bodyArg.content, turbo);
          if (!sub.supported) supported = false;
          if (sub.hasChips) hasChips = true;
          nodes.push({ kind: "style", style: "color", cmd: cmdName === "color" ? "color-declaration" : cmdName,
            color: colorArg.content.trim(), contentStart: colorArg.end + Number(cmdName === "textcolor"), children: sub.nodes });
          i = bodyArg.end;
          continue;
        }
      }

      if (/^(aff|author|affil|affiliation|corresp|email|address|orcid|thanks|and|fnref|label)$/.test(cmdName)) {
        flush();
        const arg = readBalancedBraces(src, afterCmd);
        const end = arg?.end ?? afterCmd;
        nodes.push({ kind: "raw", raw: src.slice(i, end), text: arg?.content.replace(/\\[A-Za-z]+|[{}]/g, "") ?? "" });
        i = end;
        continue;
      }

      // Unknown LaTeX command -> mark unsupported for visual mode
      supported = false;
      buf += cmdMatch[0];
      i = afterCmd;
      continue;
    }

    if (ch === "}") {
      supported = false;
      buf += ch;
      i++;
      continue;
    }

    buf += ch;
    i++;
  }

  flush();
  return { nodes, supported, hasChips };
}

const TURBO_ESCAPES: Record<string, string> = {
  "\\": "\\textbackslash{}", "~": "\\textasciitilde{}", "^": "\\textasciicircum{}",
  "$": "\\$", "&": "\\&", "%": "\\%", "#": "\\#", "_": "\\_", "{": "\\{", "}": "\\}",
};
const TURBO_LITERAL = /^\\(?:text(?:backslash|asciitilde|asciicircum)\{\}|[$&%#_{}])/;
const TURBO_UNESCAPES = new Map(Object.entries(TURBO_ESCAPES).map(([glyph, tex]) => [tex, glyph]));

export function turboProseText(text: string, lineEnding = "\n") {
  return text.replace(/\r\n?|\n/g, lineEnding).replace(/[\\~^$&%#_{}]/g, ch => TURBO_ESCAPES[ch]);
}

export type PdfCaret = { lineIdx: number; charIdx: number };
export type StageAEdit = { type: "insert"; text: string } | { type: "backspace" } | { type: "delete" };
export type TurboCursor = { offset: number; start: number; end: number };

function texGlyphs(text: string) {
  return [...text.matchAll(/\\(?:text(?:backslash|asciitilde|asciicircum)\{\}|[$&%#_{}]|,|S(?![A-Za-z]))|---|--|``|''|\r\n|[\s\S]/gu)];
}

function plainTurboRuns(tex: string, includeStyles = false) {
  const parsed = parseProseNodes(tex, true);
  const collect = (nodes: ProseNode[], base: number): { start: number; end: number; glyphs: ReturnType<typeof texGlyphs> }[] =>
    nodes.flatMap(node => {
      if (node.kind === "style" && includeStyles) return collect(node.children, base + node.contentStart);
      if (node.kind !== "text") return [];
      const start = base + node.start;
      const end = base + node.end;
      const glyphs = texGlyphs(tex.slice(start, end));
      return glyphs.some(g => /^[%$&#_^{}\\]$/.test(g[0])) ? [] : [{ start, end, glyphs }];
    });
  return parsed.supported ? collect(parsed.nodes, 0) : [];
}

export function turboProseDelta(tex: string, cursor: TurboCursor, action: StageAEdit, lineEnding?: string) {
  const { offset, start, end } = cursor;
  let left = offset;
  let right = offset;
  const insert = action.type === "insert" ? turboProseText(action.text, lineEnding) : "";
  if (action.type !== "insert") {
    if (action.type === "backspace" && offset === start) return start === 0 ? { tex, cursor } : undefined;
    if (action.type === "delete" && offset === end) return end === tex.length ? { tex, cursor } : undefined;
    const glyphs = texGlyphs(tex.slice(start, end));
    const glyph = glyphs.find(g => start + g.index + (action.type === "backspace" ? g[0].length : 0) === offset);
    if (!glyph) return undefined;
    left = start + glyph.index;
    right = left + glyph[0].length;
  }
  return {
    tex: tex.slice(0, left) + insert + tex.slice(right),
    cursor: { start, end: end + insert.length - (right - left), offset: left + insert.length },
  };
}

export function turboCursorAt(tex: string, offset: number): TurboCursor | undefined {
  const run = plainTurboRuns(tex, true).find(node => node.start <= offset && offset <= node.end);
  return run ? { offset, start: run.start, end: run.end } : undefined;
}

export function reconcileTurboCaret(matches: ReturnType<typeof matchTurboProse>, cursor: TurboCursor, tex: string) {
  // Prefer the trailing edge at a wrapped or collapsed boundary. Never snap to a preceding glyph.
  return matches.find(match => match.cursor.offset === cursor.offset) ?? matches.find(match =>
    match.cursor.start === cursor.start && match.cursor.end === cursor.end && match.cursor.offset > cursor.offset) ??
    matches.find(match => match.cursor.offset < cursor.offset && /^\s+$/.test(tex.slice(match.cursor.offset, cursor.offset)));
}

function glyphProjection<T>(glyphs: { text: string; start: T; end: T }[]) {
  const starts: T[] = [];
  const ends: T[] = [];
  let text = "";
  for (const glyph of glyphs) {
    const token = /\s/u.test(glyph.text) ? " " : glyph.text.replace(/[ﬀ-ﬆ]/g, ch => ch.normalize("NFKC"));
    if (token === " " && text.endsWith(" ")) {
      ends[text.length] = glyph.end;
    } else {
      starts[text.length] = glyph.start;
      text += token;
      ends[text.length] = glyph.end;
    }
  }
  return { text, starts, ends };
}

export function matchTurboProse(tex: string, lines: PdfLineMetric[], prefix = "", exactParagraph = false, includeStyles = false) {
  const sourceRuns = plainTurboRuns(tex, includeStyles).map(node => ({
    ...glyphProjection(node.glyphs.map(g => ({
      text: TURBO_UNESCAPES.get(g[0]) ?? ({ "---": "—", "--": "–", "``": "“", "''": "”", "~": " ", "\\,": " ", "\\S": "§" } as Record<string, string>)[g[0]] ?? g[0],
      start: node.start + g.index, end: node.start + g.index + g[0].length,
    }))),
    start: node.start, end: node.end,
  }));
  for (const dehyphenate of [false, true]) {
    const pdf = glyphProjection(lines.flatMap((line, lineIdx) => {
      const chars = Array.from(line.text);
      const start = lineIdx === 0 && prefix && line.text.startsWith(prefix) ? Array.from(prefix).length : 0;
      const softHyphen = dehyphenate && lineIdx < lines.length - 1 && chars.at(-1) === "-";
      const glyphs = chars.slice(start, softHyphen ? -1 : undefined).map((text, i) => ({
        text, start: { lineIdx, charIdx: i + start }, end: { lineIdx, charIdx: i + start + 1 },
      }));
      if (!softHyphen && lineIdx < lines.length - 1) glyphs.push({
        text: " ", start: { lineIdx, charIdx: chars.length }, end: { lineIdx: lineIdx + 1, charIdx: 0 },
      });
      return glyphs;
    }));
    let after = 0;
    const matches: { caret: PdfCaret; cursor: TurboCursor }[] = [];
    let complete = true;
    for (const run of sourceRuns) {
      const needle = run.text.trim();
      if (!needle) continue;
      const index = pdf.text.indexOf(needle, after);
      if (index < 0 || pdf.text.indexOf(needle, index + 1) >= 0 ||
          (exactParagraph && ((run.start === 0 && pdf.text.slice(0, index).trim()) ||
            (run.end === tex.length && pdf.text.slice(index + needle.length).trim())))) {
        complete = false;
        break;
      }
      const leading = run.text.startsWith(" ") ? 1 : 0;
      for (let i = 0; i <= needle.length; i++) {
        for (const edge of ["ends", "starts"] as const) {
          if ((i === 0 && edge === "ends") || (i === needle.length && edge === "starts")) continue;
          const caret = pdf[edge][index + i];
          const offset = run[edge][leading + i];
          if (caret && offset !== undefined) matches.push({ caret, cursor: { offset, start: run.start, end: run.end } });
        }
      }
      after = index + needle.length;
    }
    if (complete) return matches;
  }
  return [];
}

const EMPTY_MACROS: Record<string, string> = Object.freeze({});
const EMPTY_CITES: CiteOption[] = [];
const EMPTY_LABELS: LabelOption[] = [];
let chipIdSeq = 0;

function createChipElement(
  doc: Document,
  node: ChipNode,
  macros: Record<string, string>,
  citeMap: Map<string, CiteOption>,
  labelMap: Map<string, LabelOption>,
  inlinePaper = false
): HTMLSpanElement {
  const span = doc.createElement("span");
  span.contentEditable = "false";
  span.dataset.chipId = `chip_${++chipIdSeq}`;
  span.dataset.atomKind = node.kind;
  span.dataset.tex = node.raw;

  const paperChipCls = "inline cursor-pointer rounded-[1px] bg-brand/[0.04] px-0 py-0 underline decoration-brand/35 decoration-1 underline-offset-2 transition-colors hover:bg-brand/14 hover:decoration-brand/75";

  if (node.kind === "raw") {
    span.textContent = node.text;
  } else if (node.kind === "math") {
    span.dataset.delimOpen = node.open;
    span.dataset.delimClose = node.close;
    span.dataset.mathInner = node.inner;
    span.title = `${node.raw}（点击可视化编辑公式）`;
    span.className = inlinePaper
      ? paperChipCls
      : "mx-0.5 inline-flex cursor-pointer items-baseline rounded border border-brand/35 bg-brand-soft px-1.5 py-0.5 align-baseline font-serif text-[13.5px] leading-none text-brand transition-colors hover:border-brand/60 hover:bg-brand/20";
    span.innerHTML = renderMathPreviewHtml(node.inner, macros, inlinePaper);
  } else if (node.kind === "cite") {
    span.dataset.citeCmd = node.cmd;
    span.dataset.citeKeys = node.keys.join(",");
    span.title = `${node.raw}（点击编辑文献引用）`;
    span.className = inlinePaper
      ? paperChipCls
      : "mx-0.5 inline-flex cursor-pointer items-baseline rounded border border-brand/35 bg-brand-soft px-1.5 py-0.5 align-baseline font-sans text-[11px] leading-tight font-medium text-brand transition-colors hover:border-brand/60 hover:bg-brand/20";
    span.innerHTML = formatCiteChipHtml(node.keys, node.cmd, citeMap);
  } else {
    span.dataset.refCmd = node.cmd;
    span.dataset.refKey = node.key;
    const info = labelMap.get(node.key);
    span.title = `${node.raw}${info?.title ? ` — ${info.title}` : ""}（点击切换或跳转目标）`;
    span.className = inlinePaper
      ? paperChipCls
      : "mx-0.5 inline-flex cursor-pointer items-baseline rounded border border-brand/35 bg-brand-soft px-1.5 py-0.5 align-baseline font-sans text-[11px] leading-tight font-medium text-brand transition-colors hover:border-brand/60 hover:bg-brand/20";
    span.textContent = formatRefChipLabel(node.cmd, node.key, labelMap, inlinePaper);
  }
  return span;
}

function appendProseNodesToDom(
  container: HTMLElement,
  nodes: ProseNode[],
  macros: Record<string, string>,
  citeMap: Map<string, CiteOption>,
  labelMap: Map<string, LabelOption>,
  inlinePaper = false
) {
  const doc = container.ownerDocument;
  for (const node of nodes) {
    if (node.kind === "text") {
      if (inlinePaper) {
        const flowed = node.text.replace(/\r?\n/g, " ").replace(/ {2,}/g, " ");
        if (flowed) container.appendChild(doc.createTextNode(flowed));
      } else {
        const lines = node.text.split("\n");
        lines.forEach((line, idx) => {
          if (idx > 0) container.appendChild(doc.createElement("br"));
          if (line) container.appendChild(doc.createTextNode(line));
        });
      }
    } else if (node.kind === "style") {
      const el = createStyleEl(doc, { ...node, id: "" }, true, true);
      appendProseNodesToDom(el, node.children, macros, citeMap, labelMap, inlinePaper);
      container.appendChild(el);
    } else {
      container.appendChild(createChipElement(doc, node, macros, citeMap, labelMap, inlinePaper));
    }
  }
}

function serializeChildNodes(parent: Node, cell = false): string {
  if (parent instanceof HTMLElement && Array.from(parent.children).some(c => c instanceof HTMLElement && c.dataset.pdfLine !== undefined)) {
    const clone = parent.cloneNode(true) as HTMLElement;
    unwrapPdfLineContainers(clone);
    return serializeChildNodes(clone, cell);
  }
  const parts: string[] = [];
  const children = Array.from(parent.childNodes);
  for (let idx = 0; idx < children.length; idx++) {
    const child = children[idx];
    if (child.nodeType === Node.TEXT_NODE) {
      const text = (child.textContent ?? "")
        .replace(/\u2009/g, "\\,")
        .replace(/\u00A0/g, "~")
        .replace(/§/g, "\\S")
        .replace(/\u200B/g, "");
      parts.push(cell ? text.replace(/\\&|&/g, "\\&") : text);
      continue;
    }
    if (child.nodeType !== Node.ELEMENT_NODE) continue;
    const el = child as HTMLElement;

    if (el.dataset.prefix || el.dataset.chipContinuation === "1") continue;

    if (el.dataset.atomKind) {
      parts.push(el.dataset.tex ?? "");
      continue;
    }

    const tag = el.tagName.toUpperCase();
    if (tag === "BR") {
      if (idx === children.length - 1 && parts.length === 0) continue;
      parts.push(cell ? " " : "\n");
      continue;
    }

    const inner = serializeChildNodes(el, cell);
    if (el.dataset.pdfLine !== undefined) {
      parts.push(inner);
      if (el.dataset.joinSpace === "1" && idx < children.length - 1) parts.push(" ");
      continue;
    }
    if (tag === "DIV" || tag === "P") {
      if (parts.length > 0 && !parts[parts.length - 1].endsWith("\n")) parts.push(cell ? " " : "\n");
      parts.push(inner);
      continue;
    }
    if (!inner) continue;

    if (el.dataset.texCmd === "hl") {
      parts.push(`\\hl{${inner}}`);
    } else if (el.dataset.texNote === "1") {
      parts.push(`\\note{${inner}}`);
    } else if (tag === "STRONG" || tag === "B") {
      parts.push(`\\textbf{${inner}}`);
    } else if (tag === "EM" || tag === "I") {
      parts.push(`\\${el.dataset.texCmd || "emph"}{${inner}}`);
    } else if (tag === "U") {
      parts.push(`\\underline{${inner}}`);
    } else if (tag === "S" || tag === "STRIKE" || tag === "DEL") {
      parts.push(`\\sout{${inner}}`);
    } else if (el.dataset.texColor) {
      const color = `\\color{${el.dataset.texColor}}`;
      parts.push(el.dataset.texCmd === "color" ? `{${color} ${inner}}`
        : el.dataset.texCmd === "color-declaration" ? `${color} ${inner}` : `\\text${color.slice(1)}{${inner}}`);
    } else {
      let wrapped = inner;
      const fw = el.style.fontWeight;
      if (fw === "bold" || Number(fw) >= 600) wrapped = `\\textbf{${wrapped}}`;
      if (el.style.fontStyle === "italic") wrapped = `\\emph{${wrapped}}`;
      const td = el.style.textDecoration || el.style.textDecorationLine || "";
      if (td.includes("underline")) wrapped = `\\underline{${wrapped}}`;
      if (td.includes("line-through")) wrapped = `\\sout{${wrapped}}`;
      parts.push(wrapped);
    }
  }
  return parts.join("");
}

function unwrapElement(el: HTMLElement) {
  const parent = el.parentNode;
  if (!parent) return;
  while (el.firstChild) parent.insertBefore(el.firstChild, el);
  parent.removeChild(el);
}

function findStyleAncestor(root: HTMLElement, node: Node | null, predicate: (el: HTMLElement) => boolean): HTMLElement | null {
  let cur: Node | null = node;
  while (cur && cur !== root) {
    if (cur.nodeType === Node.ELEMENT_NODE && predicate(cur as HTMLElement)) {
      return cur as HTMLElement;
    }
    cur = cur.parentNode;
  }
  return null;
}

function placeCaretAtEnd(el: HTMLElement) {
  const sel = window.getSelection();
  if (!sel) return;
  const range = el.ownerDocument.createRange();
  range.selectNodeContents(el);
  range.collapse(false);
  sel.removeAllRanges();
  sel.addRange(range);
}

function stripInlineTexStyles(tex: string): string {
  let out = tex;
  let prev = "";
  while (out !== prev) {
    prev = out;
    out = out
      .replace(/\\(?:textbf|emph|textit|underline|sout)\{([^{}]*)\}/g, "$1")
      .replace(/\\textcolor\{[^{}]+\}\{([^{}]*)\}/g, "$1")
      .replace(/\{\\color\{[^{}]+\}\s*([^{}]*)\}/g, "$1");
  }
  return out;
}

export function phraseDeletion(anchor: Anchor): DirectEditSavePayload {
  const style = anchor.style_context;
  return style?.outer_span && style.outer_tex && (style.bold || style.italic || style.underline || style.strike || style.color)
    ? { replacement: "", overrideSpan: style.outer_span, overrideOriginal: style.outer_tex }
    : { replacement: "" };
}

export function phraseFormatEdit(anchor: Anchor, action: FormatAction, keyboard = false): DirectEditSavePayload | undefined {
  const origin = anchor.phrase_tex ?? anchor.tex_snippet ?? "";
  const context = anchor.style_context;
  const style: PhraseStyle = {
    bold: !!context?.bold, italic: !!context?.italic, underline: !!context?.underline,
    strike: !!context?.strike, color: context?.color ?? "",
  };
  const outer = context?.outer_span && context.outer_tex &&
    (style.bold || style.italic || style.underline || style.strike || style.color);
  let replacement: string;
  if (action === "clear") {
    replacement = stripInlineTexStyles(origin);
  } else if (typeof action === "object" && !action.color && !style.color) {
    replacement = origin.replace(/\\textcolor\{[^{}]+\}\{([^{}]*)\}/g, "$1")
      .replace(/\{\\color\{[^{}]+\}\s*([^{}]*)\}/g, "$1");
    return replacement === origin ? undefined : { replacement };
  } else {
    if (typeof action === "object") style.color = style.color.toLowerCase() === action.color ? "" : action.color;
    else style[action] = !style[action];
    replacement = applyPhraseStyles(origin, style, context?.italic_cmd === "textit" || (keyboard && action === "italic") ? "textit" : "emph", context?.color_syntax);
  }
  if (outer && context?.outer_span && context.outer_tex) {
    if (context.is_note) replacement = `\\note{${replacement}}`;
    return { replacement, overrideSpan: context.outer_span, overrideOriginal: context.outer_tex };
  }
  return replacement === origin ? undefined : { replacement };
}

/* -------------------------------------------------------------------------- */
/*  ProseFormatPill Component (1-Row Word/Notion Floating Format Pill)        */
/* -------------------------------------------------------------------------- */

export function ProseFormatPill({
  anchor,
  disabled,
  lang = "zh",
  onSave,
  onTypeReplace,
  onDismiss,
}: {
  anchor: Anchor;
  disabled: boolean;
  lang?: Lang;
  onSave: (payload: DirectEditSavePayload) => void;
  onTypeReplace?: (char: string) => void;
  onDismiss: () => void;
}) {
  const styleCtx = anchor.style_context;
  const initialStyle: PhraseStyle = useMemo(() => ({
    bold: !!styleCtx?.bold,
    italic: !!styleCtx?.italic,
    underline: !!styleCtx?.underline,
    strike: !!styleCtx?.strike,
    color: styleCtx?.color ?? "",
  }), [styleCtx]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
      const activeEl = document.activeElement as HTMLElement | null;
      if (
        activeEl
        && (activeEl.matches("input, textarea, select") || activeEl.isContentEditable || activeEl.closest("[data-studio-modal]"))
      ) {
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        onDismiss();
        return;
      }
      if ((e.key === "Backspace" || e.key === "Delete") && !disabled) {
        e.preventDefault();
        e.stopPropagation();
        onSave(phraseDeletion(anchor));
        return;
      }
      if (Array.from(e.key).length === 1 && !disabled && onTypeReplace) {
        e.preventDefault();
        e.stopPropagation();
        onTypeReplace(e.key);
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [anchor, disabled, onDismiss, onSave, onTypeReplace]);

  function applyAndSave(action: FormatAction) {
    if (disabled) return;
    const edit = phraseFormatEdit(anchor, action);
    if (edit) onSave(edit);
    else onDismiss();
  }

  const styleBtnCls = (active: boolean) => cn(
    "inline-flex size-6 cursor-pointer items-center justify-center rounded text-xs transition-colors focus-visible:outline-2 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-45",
    active
      ? "bg-brand-soft text-brand ring-1 ring-brand/35"
      : "text-muted-foreground hover:bg-accent hover:text-foreground"
  );

  const fmtButtons = [
    ["bold", lang === "en" ? "Bold" : "加粗", initialStyle.bold, Bold],
    ["italic", lang === "en" ? "Italic" : "斜体", initialStyle.italic, Italic],
    ["underline", lang === "en" ? "Underline" : "下划线", initialStyle.underline, Underline],
    ["strike", lang === "en" ? "Strikethrough" : "删除线", initialStyle.strike, Strikethrough],
  ] as const;

  const clearLabel = lang === "en" ? "Clear formatting" : "清除样式";

  return (
    <div
      role="toolbar"
      aria-label={lang === "en" ? "Text formatting" : "文本样式"}
      className="flex flex-wrap items-center gap-1"
    >
      <div role="group" aria-label={lang === "en" ? "Heading level" : "标题级别"} className="inline-flex gap-0.5">
        {headingLevels.map(level => (
          <button key={level} type="button" disabled={disabled}
            aria-pressed={headingCommands[level] === (anchor.heading?.command ?? "")}
            className={cn(styleBtnCls(headingCommands[level] === (anchor.heading?.command ?? "")), "w-auto px-1")}
            onMouseDown={event => event.preventDefault()}
            onClick={() => { const edit = headingEdit(anchor, level); if (edit) onSave(edit); }}>
            {level === "body" ? (lang === "en" ? "Body" : "正文") : level.toUpperCase()}
          </button>
        ))}
      </div>
      <span aria-hidden className="mx-0.5 h-3.5 w-px bg-border/80" />
      <div className="inline-flex items-center gap-0.5">
        {fmtButtons.map(([act, label, active, Icon]) => (
          <Tooltip key={act}>
            <TooltipTrigger asChild>
              <button
                type="button"
                aria-label={label}
                aria-pressed={active}
                disabled={disabled}
                onMouseDown={e => e.preventDefault()}
                onClick={() => applyAndSave(act)}
                className={styleBtnCls(active)}
              >
                <Icon className="size-3.5" />
              </button>
            </TooltipTrigger>
            <TooltipContent side="top">{label}</TooltipContent>
          </Tooltip>
        ))}
      </div>

      <span aria-hidden className="mx-0.5 h-3.5 w-px bg-border/80" />

      <div className="inline-flex items-center gap-1" role="group" aria-label={lang === "en" ? "Text color" : "文字颜色"}>
        {TEXT_COLORS.map(item => {
          const selected = initialStyle.color.toLowerCase() === item.name;
          const colorLabel = lang === "en" ? item.labelEn : item.label;
          return (
            <Tooltip key={item.name || "default"}>
              <TooltipTrigger asChild>
                <button
                  type="button"
                  aria-label={colorLabel}
                  aria-pressed={selected}
                  disabled={disabled}
                  onMouseDown={e => e.preventDefault()}
                  onClick={() => applyAndSave({ color: item.name })}
                  className={cn(
                    "inline-flex size-4 cursor-pointer items-center justify-center rounded-full border transition-transform hover:scale-110 focus-visible:outline-2 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-45",
                    item.hex ? "border-black/20 dark:border-white/25" : "border-border bg-card",
                    selected && "ring-2 ring-brand ring-offset-1 ring-offset-popover"
                  )}
                  style={item.hex ? { backgroundColor: item.hex } : undefined}
                >
                  {!item.hex && <span className="block h-px w-2.5 -rotate-45 bg-muted-foreground" />}
                </button>
              </TooltipTrigger>
              <TooltipContent side="top">{colorLabel}</TooltipContent>
            </Tooltip>
          );
        })}
      </div>

      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            aria-label={clearLabel}
            disabled={disabled}
            onMouseDown={e => e.preventDefault()}
            onClick={() => applyAndSave("clear")}
            className={styleBtnCls(false)}
          >
            <RemoveFormatting className="size-3.5" />
          </button>
        </TooltipTrigger>
        <TooltipContent side="top">{clearLabel}</TooltipContent>
      </Tooltip>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/*  CrossRefEditor Component                                                  */
/* -------------------------------------------------------------------------- */

interface EditableRefItem {
  index: number;
  span_in_phrase: [number, number];
  prefix: string;
  cmd: string;
  key: string;
  category: LabelCategory;
  number?: string;
  target_page?: number;
  title?: string;
}

function fallbackParseRefs(phrase: string, labelMap: Map<string, LabelOption>): EditableRefItem[] {
  const regex = /((?:[Ff]igures?~|[Ff]igs?\.~|[Tt]ables?~|[Ee]qs?\.~|\\S)?)\\((?:eq|page|auto|c|C)?ref)\{([^{}]+)\}/g;
  const items: EditableRefItem[] = [];
  let match: RegExpExecArray | null;
  let idx = 0;
  while ((match = regex.exec(phrase)) !== null) {
    const key = match[3].trim();
    const info = labelMap.get(key);
    items.push({
      index: idx++,
      span_in_phrase: [match.index, match.index + match[0].length],
      prefix: match[1] ?? "",
      cmd: match[2],
      key,
      category: info?.category ?? "other",
      number: info?.number,
      target_page: info?.target_page,
      title: info?.title,
    });
  }
  return items;
}

function serializeCrossRefPhrase(origin: string, items: EditableRefItem[]): string {
  if (!items.length) return origin;
  const sorted = [...items].sort((a, b) => a.span_in_phrase[0] - b.span_in_phrase[0]);
  let out = "";
  let cursor = 0;
  for (const item of sorted) {
    const [s, e] = item.span_in_phrase;
    if (s >= cursor && e <= origin.length) {
      out += origin.slice(cursor, s);
      out += `${item.prefix}\\${item.cmd}{${item.key}}`;
      cursor = e;
    }
  }
  out += origin.slice(cursor);
  return out;
}

const CAT_FILTER_TABS: readonly { key: "all" | LabelCategory; label: string }[] = [
  { key: "all", label: "全部" },
  { key: "fig", label: "图" },
  { key: "tab", label: "表" },
  { key: "eq", label: "式" },
  { key: "sec", label: "节" },
];

export function CrossRefEditor({
  anchor,
  disabled,
  onSave,
  onJumpPage,
}: {
  anchor: Anchor;
  disabled: boolean;
  onSave: (payload: DirectEditSavePayload) => void;
  onJumpPage: (page: number) => void;
}) {
  const originPhrase = anchor.phrase_tex ?? anchor.tex_snippet ?? "";
  const availableLabels = anchor.available_labels ?? [];
  const labelMap = useMemo(() => new Map(availableLabels.map(l => [l.key, l])), [availableLabels]);

  const initialItems: EditableRefItem[] = useMemo(() => {
    if (anchor.ref_items?.length) {
      return anchor.ref_items.map((item: RefItem) => ({
        index: item.index,
        span_in_phrase: item.span_in_phrase,
        prefix: item.prefix,
        cmd: item.cmd,
        key: item.key,
        category: item.category,
        number: item.number,
        target_page: item.target_page,
        title: item.title,
      }));
    }
    return fallbackParseRefs(originPhrase, labelMap);
  }, [anchor.ref_items, originPhrase, labelMap]);

  const [mode, setMode] = useState<"visual" | "tex">(initialItems.length > 0 ? "visual" : "tex");
  const [items, setItems] = useState<EditableRefItem[]>(initialItems);
  const [activeIdx, setActiveIdx] = useState(0);
  const [catFilter, setCatFilter] = useState<"all" | LabelCategory>("all");
  const [search, setSearch] = useState("");
  const [rawTex, setRawTex] = useState(originPhrase);
  const rawInputRef = useRef<HTMLInputElement>(null);

  const activeItem = items[activeIdx] ?? items[0];
  const liveTex = useMemo(() => serializeCrossRefPhrase(originPhrase, items), [originPhrase, items]);

  const filteredLabels = useMemo(() => {
    const q = search.trim().toLowerCase();
    return availableLabels.filter(item => {
      if (catFilter !== "all" && item.category !== catFilter) return false;
      if (!q) return true;
      return item.key.toLowerCase().includes(q)
        || (item.number?.toLowerCase().includes(q) ?? false)
        || (item.title?.toLowerCase().includes(q) ?? false);
    });
  }, [availableLabels, catFilter, search]);

  function updateActiveItem(updater: (prev: EditableRefItem) => EditableRefItem) {
    setItems(prev => prev.map((it, i) => (i === activeIdx ? updater(it) : it)));
  }

  function pickLabel(opt: LabelOption) {
    updateActiveItem(prev => {
      let nextPrefix = prev.prefix;
      let nextCmd = prev.cmd;
      // Smart prefix adaptation when switching across fig / tab / eq categories
      if (opt.category === "tab" && /^figure~$/i.test(nextPrefix)) {
        nextPrefix = nextPrefix[0] === "F" ? "Table~" : "table~";
      } else if (opt.category === "fig" && /^table~$/i.test(nextPrefix)) {
        nextPrefix = nextPrefix[0] === "T" ? "Figure~" : "figure~";
      } else if (opt.category === "eq" && /^(?:figure|table)~$/i.test(nextPrefix)) {
        nextPrefix = "";
        nextCmd = "eqref";
      }
      return {
        ...prev,
        key: opt.key,
        prefix: nextPrefix,
        cmd: nextCmd,
        category: opt.category,
        number: opt.number,
        target_page: opt.target_page,
        title: opt.title,
      };
    });
  }

  function switchToTex() {
    setRawTex(liveTex);
    setMode("tex");
    requestAnimationFrame(() => rawInputRef.current?.focus());
  }

  return (
    <div className="space-y-2.5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-medium text-muted-foreground">
          {mode === "visual" ? "内部交叉引用直改" : "交叉引用 TeX 直改"}
        </span>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          className="h-5 px-1.5 font-mono text-[11px] text-muted-foreground hover:text-foreground"
          disabled={disabled}
          onClick={() => (mode === "visual" ? switchToTex() : setMode("visual"))}
        >
          {mode === "visual" ? "TeX" : "可视化"}
        </Button>
      </div>

      {mode === "visual" && activeItem ? (
        <div className="space-y-2">
          {/* RefItem cards/tabs */}
          <div className="space-y-1">
            {items.map((item, idx) => {
              const info = labelMap.get(item.key);
              const num = info?.number ?? item.number;
              const cat = info?.category ?? item.category;
              const title = info?.title ?? item.title;
              const page = info?.target_page ?? item.target_page;
              const isSelected = idx === activeIdx;
              return (
                <div
                  key={`${item.index}-${idx}`}
                  onClick={() => setActiveIdx(idx)}
                  className={cn(
                    "flex cursor-pointer items-center justify-between gap-2 rounded-md border px-2 py-1.5 transition-colors",
                    isSelected
                      ? "border-primary/55 bg-primary/10"
                      : "border-border bg-muted/30 hover:bg-muted/60"
                  )}
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant={isSelected ? "accent" : "outline"} className="shrink-0 px-1.5 py-0 text-[10px]">
                        {CATEGORY_LABELS[cat]}{num ? ` ${num}` : ""}
                      </Badge>
                      <span className="truncate font-mono text-xs font-medium text-foreground">{item.key}</span>
                    </div>
                    {title && (
                      <p className="mt-0.5 truncate text-[11px] text-muted-foreground" title={title}>
                        {title}
                      </p>
                    )}
                  </div>
                  {page && (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      className="h-6 shrink-0 gap-0.5 px-2 text-[11px]"
                      onClick={event => {
                        event.stopPropagation();
                        onJumpPage(page);
                      }}
                    >
                      <ArrowUpRight className="size-3" />跳转查看
                    </Button>
                  )}
                </div>
              );
            })}
          </div>

          {/* Prefix / Command quick pills */}
          <div className="flex flex-wrap items-center gap-1">
            {REF_PREFIX_PRESETS.map(preset => {
              const active = activeItem.prefix === preset.prefix && activeItem.cmd === preset.cmd;
              return (
                <button
                  key={preset.label}
                  type="button"
                  disabled={disabled}
                  onClick={() => updateActiveItem(prev => ({ ...prev, prefix: preset.prefix, cmd: preset.cmd }))}
                  className={cn(
                    "rounded border px-1.5 py-0.5 font-mono text-[11px] transition-colors disabled:opacity-45",
                    active
                      ? "border-primary/50 bg-primary/18 font-medium text-primary"
                      : "border-border bg-card text-muted-foreground hover:bg-muted hover:text-foreground"
                  )}
                >
                  {preset.label}
                </button>
              );
            })}
          </div>

          {/* Filterable Target Label Picker */}
          {availableLabels.length > 0 ? (
            <div className="space-y-1.5">
              <div className="flex items-center gap-1.5">
                <div className="inline-flex shrink-0 items-center gap-0.5 rounded-md border border-border/80 bg-muted/50 p-0.5">
                  {CAT_FILTER_TABS.map(tab => (
                    <button
                      key={tab.key}
                      type="button"
                      onClick={() => setCatFilter(tab.key)}
                      className={cn(
                        "rounded px-1.5 py-0.5 text-[11px] transition-colors",
                        catFilter === tab.key
                          ? "bg-primary/18 font-medium text-primary ring-1 ring-primary/40"
                          : "text-muted-foreground hover:text-foreground"
                      )}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>
                <Input
                  id="direct-edit-input"
                  aria-label="筛选交叉引用标签"
                  value={search}
                  disabled={disabled}
                  onChange={e => setSearch(e.target.value)}
                  placeholder="搜索标签或标题…"
                  className="h-7 min-w-0 flex-1 text-xs"
                />
              </div>
              <div className="max-h-40 divide-y divide-border/60 overflow-y-auto rounded-md border border-border bg-background/60">
                {filteredLabels.length > 0 ? filteredLabels.map(opt => {
                  const selected = activeItem.key === opt.key;
                  return (
                    <button
                      key={opt.key}
                      type="button"
                      disabled={disabled}
                      onClick={() => pickLabel(opt)}
                      className={cn(
                        "flex w-full items-center justify-between gap-2 px-2 py-1.5 text-left transition-colors hover:bg-muted/70",
                        selected && "bg-primary/10"
                      )}
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <Badge variant="outline" className="shrink-0 px-1.5 py-0 text-[10px]">
                            {CATEGORY_LABELS[opt.category]}{opt.number ? ` ${opt.number}` : ""}
                          </Badge>
                          <span className="truncate font-mono text-xs font-medium text-foreground">{opt.key}</span>
                          {opt.target_page && (
                            <span className="ml-auto shrink-0 text-[10px] tabular-nums text-muted-foreground">
                              p.{opt.target_page}
                            </span>
                          )}
                        </div>
                        {opt.title && (
                          <p className="mt-0.5 truncate text-[11px] text-muted-foreground" title={opt.title}>
                            {opt.title}
                          </p>
                        )}
                      </div>
                      {selected && <Check className="size-3.5 shrink-0 text-primary" />}
                    </button>
                  );
                }) : (
                  <p className="px-2 py-3 text-center text-[11px] text-muted-foreground">未找到匹配的标签</p>
                )}
              </div>
            </div>
          ) : (
            <p className="text-[11px] text-muted-foreground">未检测到项目标签，可切换 TeX 直接编辑。</p>
          )}

          {/* Bottom live preview + confirm */}
          <div className="flex items-center justify-between gap-2 pt-0.5">
            <span className="min-w-0 truncate font-mono text-[11px] text-muted-foreground" title={liveTex}>
              {liveTex}
            </span>
            <Button
              variant="brand"
              size="sm"
              className="h-7 shrink-0 px-2.5 text-xs"
              disabled={disabled || !liveTex.trim()}
              onClick={() => onSave({ replacement: liveTex })}
            >
              确认
            </Button>
          </div>
        </div>
      ) : (
        <form
          className="flex items-center gap-1.5"
          onSubmit={event => {
            event.preventDefault();
            if (!disabled && rawTex.trim()) onSave({ replacement: rawTex });
          }}
        >
          <Input
            id="direct-edit-input"
            ref={rawInputRef}
            aria-label="交叉引用 LaTeX 代码"
            value={rawTex}
            disabled={disabled}
            onChange={e => setRawTex(e.target.value)}
            className="h-7 min-w-0 flex-1 font-mono text-xs"
          />
          <Button variant="brand" size="sm" type="submit" className="h-7 shrink-0 px-2.5 text-xs" disabled={disabled || !rawTex.trim()}>
            确认
          </Button>
        </form>
      )}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/*  InPlaceParagraphEditor Component (Word-Like Paper-Surface Cursor Editor)  */
/* -------------------------------------------------------------------------- */

function placeCaretAtTextOffset(root: HTMLElement, targetOffset: number) {
  const doc = root.ownerDocument;
  const sel = doc.defaultView?.getSelection();
  if (!sel) return;
  let acc = 0;
  let placed = false;

  const walk = (parent: Node) => {
    const kids = Array.from(parent.childNodes);
    for (let idx = 0; idx < kids.length; idx++) {
      const child = kids[idx];
      if (placed) return;
      if (child.nodeType === Node.TEXT_NODE) {
        const len = child.textContent?.length ?? 0;
        if (acc + len >= targetOffset) {
          const range = doc.createRange();
          range.setStart(child, Math.max(0, Math.min(len, targetOffset - acc)));
          range.collapse(true);
          sel.removeAllRanges();
          sel.addRange(range);
          placed = true;
          return;
        }
        acc += len;
      } else if (child.nodeType === Node.ELEMENT_NODE) {
        const el = child as HTMLElement;
        if (el.dataset.prefix) continue;
        if (el.dataset.atomKind) {
          const len = Math.max(1, el.textContent?.length ?? 1);
          if (acc + len >= targetOffset) {
            const range = doc.createRange();
            if (targetOffset - acc <= len / 2) range.setStartBefore(el);
            else range.setStartAfter(el);
            range.collapse(true);
            sel.removeAllRanges();
            sel.addRange(range);
            placed = true;
            return;
          }
          acc += len;
        } else if (el.tagName === "BR") {
          acc += 1;
        } else {
          walk(el);
          if (!placed && el.dataset.pdfLine !== undefined && el.dataset.joinSpace === "1" && idx < kids.length - 1) {
            acc += 1;
          }
        }
      }
    }
  };
  walk(root);
  if (!placed) placeCaretAtEnd(root);
}

function getCaretTextOffset(root: HTMLElement, targetNode: Node | null, targetOffset: number): number {
  if (!targetNode || !root.contains(targetNode)) return 0;
  let acc = 0;
  let found = false;

  const walk = (parent: Node) => {
    const kids = Array.from(parent.childNodes);
    if (parent === targetNode) {
      for (let i = 0; i < Math.min(targetOffset, kids.length); i++) {
        const k = kids[i];
        if (k.nodeType === Node.TEXT_NODE) acc += k.textContent?.length ?? 0;
        else if (k.nodeType === Node.ELEMENT_NODE) {
          const ke = k as HTMLElement;
          if (!ke.dataset.prefix) {
            acc += ke.textContent?.length ?? 0;
            if (ke.dataset.pdfLine !== undefined && ke.dataset.joinSpace === "1" && i < kids.length - 1) acc += 1;
          }
        }
      }
      found = true;
      return;
    }
    for (let idx = 0; idx < kids.length; idx++) {
      const child = kids[idx];
      if (found) return;
      if (child === targetNode && child.nodeType === Node.TEXT_NODE) {
        acc += Math.min(targetOffset, child.textContent?.length ?? 0);
        found = true;
        return;
      }
      if (child.nodeType === Node.TEXT_NODE) {
        acc += child.textContent?.length ?? 0;
      } else if (child.nodeType === Node.ELEMENT_NODE) {
        const el = child as HTMLElement;
        if (el.dataset.prefix) continue;
        if (el.dataset.atomKind) {
          if (el === targetNode || el.contains(targetNode)) {
            acc += Math.min(targetOffset, Math.max(1, el.textContent?.length ?? 1));
            found = true;
            return;
          }
          acc += Math.max(1, el.textContent?.length ?? 1);
        } else if (el.tagName === "BR") {
          acc += 1;
        } else {
          walk(el);
          if (!found && el.dataset.pdfLine !== undefined && el.dataset.joinSpace === "1" && idx < kids.length - 1) {
            acc += 1;
          }
        }
      }
    }
  };
  walk(root);
  return acc;
}

function resolveOffsetPosition(root: HTMLElement, targetOffset: number): { node: Node; offset: number } | null {
  let acc = 0;
  let result: { node: Node; offset: number } | null = null;
  const walk = (parent: Node) => {
    for (const child of Array.from(parent.childNodes)) {
      if (result) return;
      if (child.nodeType === Node.TEXT_NODE) {
        const len = child.textContent?.length ?? 0;
        if (acc + len >= targetOffset) {
          result = { node: child, offset: Math.max(0, Math.min(len, targetOffset - acc)) };
          return;
        }
        acc += len;
      } else if (child.nodeType === Node.ELEMENT_NODE) {
        const el = child as HTMLElement;
        if (el.dataset.prefix) continue;
        if (el.dataset.atomKind) {
          const len = Math.max(1, el.textContent?.length ?? 1);
          if (acc + len >= targetOffset) {
            const p = el.parentNode;
            if (p) {
              const i = Array.from(p.childNodes).indexOf(el);
              result = { node: p, offset: targetOffset - acc <= len / 2 ? i : i + 1 };
            }
            return;
          }
          acc += len;
        } else {
          walk(el);
        }
      }
    }
  };
  walk(root);
  return result;
}

interface StyleFrame {
  id: string;
  style: "bold" | "italic" | "underline" | "strike" | "color" | "note" | "highlight";
  cmd: string;
  color?: string;
}

interface LineAtom {
  kind: "word" | "chip" | "chip_part";
  text?: string;
  chipNode?: ChipNode;
  splitChipId?: string;
  partText?: string;
  partHtml?: string;
  styles: StyleFrame[];
  norm: string;
  visLen: number;
  trailingSpace: boolean;
}

let splitGroupSeq = 0;
let splitChipSeq = 0;

function normWord(s: string): string {
  return s.toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff]+/g, "");
}

function splitMathInnerTokens(inner: string, macros: Record<string, string>): { text: string; html: string }[] | null {
  // Split multi-token inline math at spaced binary operators or comma boundaries (never inside {...})
  const rawParts: string[] = [];
  let buf = "";
  let depth = 0;
  for (let i = 0; i < inner.length; i++) {
    const ch = inner[i];
    if (ch === "\\") {
      const m = inner.slice(i).match(/^\\[A-Za-z]+|^\\./);
      const tok = m ? m[0] : ch;
      if (depth === 0 && /^\\(?:approx|sim|simeq|equiv|propto|gtrsim|lesssim|le|leq|ge|geq|ne|neq|to|rightarrow|times|cdot|pm)$/.test(tok)) {
        if (buf.trim()) { rawParts.push(buf.trim()); buf = ""; }
        rawParts.push(tok);
      } else {
        buf += tok;
      }
      i += tok.length - 1;
      continue;
    }
    if (ch === "{") depth++;
    else if (ch === "}") depth = Math.max(0, depth - 1);
    if (depth === 0 && (ch === "=" || ch === "<" || ch === ">" || ch === ",")) {
      if (ch === ",") {
        buf += ch;
        if (buf.trim()) { rawParts.push(buf.trim()); buf = ""; }
      } else {
        if (buf.trim()) { rawParts.push(buf.trim()); buf = ""; }
        rawParts.push(ch);
      }
      continue;
    }
    buf += ch;
  }
  if (buf.trim()) rawParts.push(buf.trim());
  if (rawParts.length < 3) return null;
  return rawParts.map(p => {
    const html = renderMathPreviewHtml(p, macros, true);
    return { text: html.replace(/<[^>]+>/g, ""), html };
  });
}

function flattenProseToLineAtoms(
  nodes: ProseNode[],
  macros: Record<string, string>,
  citeMap: Map<string, CiteOption>,
  labelMap: Map<string, LabelOption>,
  styles: StyleFrame[] = [],
  out: LineAtom[] = []
): LineAtom[] {
  for (const node of nodes) {
    if (node.kind === "text") {
      const flowed = node.text.replace(/\r?\n/g, " ").replace(/ {2,}/g, " ");
      const parts = flowed.match(/\S+\s*|\s+/g) ?? [];
      for (const part of parts) {
        if (/^\s+$/.test(part)) {
          if (out.length > 0) out[out.length - 1].trailingSpace = true;
          continue;
        }
        const trailingSpace = /\s$/.test(part);
        const core = part.replace(/\s+$/, "");
        out.push({
          kind: "word",
          text: core,
          styles: [...styles],
          norm: normWord(core),
          visLen: Math.max(1, core.length),
          trailingSpace,
        });
      }
    } else if (node.kind === "raw") {
      out.push({ kind: "chip", chipNode: node, styles: [...styles], norm: normWord(node.text), visLen: node.text.length, trailingSpace: false });
    } else if (node.kind === "cite") {
      const label = formatCiteChipLabel(node.keys, node.cmd, citeMap);
      const words = label.match(/\S+\s*/g) ?? [label];
      if (words.length >= 2) {
        const splitChipId = `sc_${++splitChipSeq}`;
        for (let wi = 0; wi < words.length; wi++) {
          const w = words[wi];
          const trailingSpace = /\s$/.test(w);
          const core = w.replace(/\s+$/, "");
          out.push({
            kind: "chip_part",
            chipNode: node,
            splitChipId,
            partText: core,
            partHtml: escapeHtml(core).replace(/\b(?:et|al\.)$/g, m => `<em>${m}</em>`),
            styles: [...styles],
            norm: normWord(core),
            visLen: Math.max(1, core.length),
            trailingSpace,
          });
        }
      } else {
        out.push({
          kind: "chip",
          chipNode: node,
          styles: [...styles],
          norm: normWord(label),
          visLen: Math.max(1, label.length),
          trailingSpace: false,
        });
      }
    } else if (node.kind === "math") {
      const mathParts = splitMathInnerTokens(node.inner, macros);
      if (mathParts && mathParts.length >= 3) {
        const splitChipId = `sc_${++splitChipSeq}`;
        for (let mi = 0; mi < mathParts.length; mi++) {
          const mp = mathParts[mi];
          out.push({
            kind: "chip_part",
            chipNode: node,
            splitChipId,
            partText: mp.text,
            partHtml: mp.html,
            styles: [...styles],
            norm: normWord(mp.text),
            visLen: Math.max(1, mp.text.length),
            trailingSpace: mi < mathParts.length - 1,
          });
        }
      } else {
        const label = renderMathPreviewHtml(node.inner, macros, true).replace(/<[^>]+>/g, "");
        out.push({
          kind: "chip",
          chipNode: node,
          styles: [...styles],
          norm: normWord(label),
          visLen: Math.max(1, label.length),
          trailingSpace: false,
        });
      }
    } else if (node.kind === "ref") {
      const label = formatRefChipLabel(node.cmd, node.key, labelMap, true);
      out.push({
        kind: "chip",
        chipNode: node,
        styles: [...styles],
        norm: normWord(label),
        visLen: Math.max(1, label.length),
        trailingSpace: false,
      });
    } else if (node.kind === "style") {
      const frame: StyleFrame = {
        id: `sg_${++splitGroupSeq}`,
        style: node.style,
        cmd: node.cmd,
        color: node.color,
      };
      flattenProseToLineAtoms(node.children, macros, citeMap, labelMap, [...styles, frame], out);
    }
  }
  return out;
}

function splitAtomsAcrossPdfLines(atoms: LineAtom[], pdfLines: PdfLineMetric[]): { atoms: LineAtom[]; joinSpace: boolean }[] {
  const nLines = pdfLines.length;
  if (nLines <= 1 || atoms.length <= 1) {
    return [{ atoms, joinSpace: false }];
  }
  const cumAtomLen: number[] = [0];
  for (let i = 0; i < atoms.length; i++) {
    cumAtomLen.push(cumAtomLen[i] + atoms[i].visLen + (atoms[i].trailingSpace ? 1 : 0));
  }
  const totalAtomLen = Math.max(1, cumAtomLen[atoms.length]);
  const lineLens = pdfLines.map(l => Math.max(1, l.text.trim().length));
  const totalPdfLen = lineLens.reduce((a, b) => a + b, 0);

  const lineBounds = pdfLines.map(l => {
    const words = l.text.trim().split(/\s+/).filter(Boolean);
    const first = normWord(words[0] ?? "");
    const rawLast = words[words.length - 1] ?? "";
    const hyphenated = rawLast.endsWith("-") && rawLast.length > 2;
    const last = normWord(hyphenated ? rawLast.slice(0, -1) : rawLast);
    return { first, last, hyphenated };
  });

  const result: { atoms: LineAtom[]; joinSpace: boolean }[] = [];
  let cursor = 0;
  let pdfAcc = 0;

  for (let i = 0; i < nLines - 1; i++) {
    pdfAcc += lineLens[i];
    const targetAtomPos = (pdfAcc / totalPdfLen) * totalAtomLen;
    const minSplit = cursor + 1;
    const maxSplit = Math.max(minSplit, atoms.length - (nLines - 1 - i));
    let est = minSplit;
    while (est < maxSplit && cumAtomLen[est] < targetAtomPos) est++;

    const winStart = Math.max(minSplit, est - 10);
    const winEnd = Math.min(maxSplit, est + 10);
    const endHint = lineBounds[i].last;
    const nextHint = lineBounds[i + 1].first;

    let bestK = est;
    let bestScore = -Infinity;
    for (let k = winStart; k <= winEnd; k++) {
      let score = -Math.abs(cumAtomLen[k] - targetAtomPos) * 0.3;
      const prevAtom = atoms[k - 1];
      const nextAtom = atoms[k];
      if (endHint && prevAtom?.norm) {
        if (prevAtom.norm === endHint) score += 8;
        else if (prevAtom.norm.endsWith(endHint) || (lineBounds[i].hyphenated && prevAtom.norm.startsWith(endHint))) score += 5;
      }
      if (nextHint && nextAtom?.norm) {
        if (nextAtom.norm === nextHint) score += 8;
        else if (nextAtom.norm.startsWith(nextHint) || nextHint.startsWith(nextAtom.norm)) score += 5;
      }
      if (score > bestScore) {
        bestScore = score;
        bestK = k;
      }
    }

    const slice = atoms.slice(cursor, bestK);
    const lastAtom = slice[slice.length - 1];
    result.push({ atoms: slice, joinSpace: Boolean(lastAtom?.trailingSpace) });
    cursor = bestK;
  }
  result.push({ atoms: atoms.slice(cursor), joinSpace: false });
  return result;
}

function createStyleEl(doc: Document, frame: StyleFrame, isFirstOfGroup: boolean, isLastOfGroup: boolean): HTMLElement {
  let el: HTMLElement;
  if (frame.style === "bold") {
    el = doc.createElement("strong");
    el.dataset.texCmd = "textbf";
  } else if (frame.style === "italic") {
    el = doc.createElement("em");
    el.dataset.texCmd = frame.cmd || "emph";
  } else if (frame.style === "underline") {
    el = doc.createElement("u");
    el.dataset.texCmd = "underline";
  } else if (frame.style === "strike") {
    el = doc.createElement("s");
    el.dataset.texCmd = "sout";
  } else if (frame.style === "note") {
    el = doc.createElement("span");
    el.dataset.texNote = "1";
    el.style.color = "#dc2626";
    el.className = cn(isFirstOfGroup && "before:content-['[']", isLastOfGroup && "after:content-[']']");
  } else {
    el = doc.createElement("span");
    el.dataset.texCmd = frame.cmd;
    if (frame.style === "highlight") el.style.backgroundColor = "#ff0";
    else {
      el.dataset.texColor = frame.color ?? "";
      const css = colorCss(frame.color ?? "");
      if (css) el.style.color = css;
    }
  }
  if (frame.id) el.dataset.splitGroup = frame.id;
  return el;
}

function appendLineAtomsToEl(
  lineEl: HTMLElement,
  atoms: LineAtom[],
  groupSpanRange: Map<string, { firstAtom: LineAtom; lastAtom: LineAtom }>,
  seenSplitChips: Set<string>,
  macros: Record<string, string>,
  citeMap: Map<string, CiteOption>,
  labelMap: Map<string, LabelOption>
) {
  const doc = lineEl.ownerDocument;
  let openStack: { frame: StyleFrame; el: HTMLElement }[] = [];

  for (let i = 0; i < atoms.length; i++) {
    const atom = atoms[i];
    const isLastInLine = i === atoms.length - 1;
    let common = 0;
    while (common < openStack.length && common < atom.styles.length && openStack[common].frame.id === atom.styles[common].id) {
      common++;
    }
    openStack = openStack.slice(0, common);
    while (openStack.length < atom.styles.length) {
      const frame = atom.styles[openStack.length];
      const range = groupSpanRange.get(frame.id);
      const parent = openStack.length ? openStack[openStack.length - 1].el : lineEl;
      const isFirst = !range || range.firstAtom === atom;
      let isLast = !range;
      if (range) {
        for (let j = i; j < atoms.length; j++) {
          if (atoms[j] === range.lastAtom) { isLast = true; break; }
          if (!atoms[j].styles.some(s => s.id === frame.id)) break;
        }
      }
      const el = createStyleEl(doc, frame, isFirst, isLast);
      parent.appendChild(el);
      openStack.push({ frame, el });
    }
    const target = openStack.length ? openStack[openStack.length - 1].el : lineEl;
    if (atom.kind === "word") {
      target.appendChild(doc.createTextNode((atom.text ?? "") + (!isLastInLine && atom.trailingSpace ? " " : "")));
    } else if (atom.kind === "chip_part" && atom.chipNode && atom.splitChipId) {
      // Group consecutive parts of the same splitChipId on this line into ONE chip span
      const sid = atom.splitChipId;
      let endIdx = i;
      while (endIdx + 1 < atoms.length && atoms[endIdx + 1].kind === "chip_part" && atoms[endIdx + 1].splitChipId === sid) {
        endIdx++;
      }
      const isContinuation = seenSplitChips.has(sid);
      seenSplitChips.add(sid);
      const chipEl = createChipElement(doc, atom.chipNode, macros, citeMap, labelMap, true);
      chipEl.dataset.splitChipId = sid;
      if (isContinuation) chipEl.dataset.chipContinuation = "1";
      const sliceParts = atoms.slice(i, endIdx + 1);
      if (atom.chipNode.kind === "cite") {
        const joined = sliceParts.map((p, idx) => (p.partText ?? "") + (idx < sliceParts.length - 1 && p.trailingSpace ? " " : "")).join("");
        chipEl.innerHTML = escapeHtml(joined).replace(/\bet al\./g, "<em>et al.</em>");
      } else {
        chipEl.innerHTML = sliceParts.map(p => p.partHtml ?? escapeHtml(p.partText ?? "")).join("");
      }
      target.appendChild(chipEl);
      const lastPart = atoms[endIdx];
      if (endIdx < atoms.length - 1 && lastPart.trailingSpace) {
        target.appendChild(doc.createTextNode(" "));
      }
      i = endIdx;
    } else if (atom.chipNode) {
      target.appendChild(createChipElement(doc, atom.chipNode, macros, citeMap, labelMap, true));
      if (!isLastInLine && atom.trailingSpace) {
        target.appendChild(doc.createTextNode(" "));
      }
    }
  }
}

function measureInlineContentWidth(el: HTMLElement): number {
  const doc = el.ownerDocument;
  if (!el.firstChild) return 0;
  const range = doc.createRange();
  range.selectNodeContents(el);
  return range.getBoundingClientRect().width;
}

function unwrapPdfLineContainers(root: HTMLElement) {
  const doc = root.ownerDocument;
  const lineDivs = Array.from(root.children).filter(
    (c): c is HTMLDivElement => c instanceof HTMLElement && c.dataset.pdfLine !== undefined
  );
  if (!lineDivs.length) return;
  const frag = doc.createDocumentFragment();
  for (let i = 0; i < lineDivs.length; i++) {
    const div = lineDivs[i];
    while (div.firstChild) frag.appendChild(div.firstChild);
    if (div.dataset.joinSpace === "1" && i < lineDivs.length - 1) {
      frag.appendChild(doc.createTextNode(" "));
    }
  }
  root.innerHTML = "";
  root.appendChild(frag);

  // Recursively merge adjacent split style elements & split cross-line chips
  const mergeSplitSiblings = (container: HTMLElement) => {
    let node: ChildNode | null = container.firstChild;
    while (node) {
      if (node instanceof HTMLElement && node.dataset.splitChipId) {
        const scId = node.dataset.splitChipId;
        let next = node.nextSibling;
        let midSpace: Text | null = null;
        if (next && next.nodeType === Node.TEXT_NODE && next.textContent === " ") {
          midSpace = next as Text;
          next = next.nextSibling;
        }
        if (next instanceof HTMLElement && next.dataset.splitChipId === scId) {
          if (midSpace && node.dataset.atomKind === "cite") node.appendChild(midSpace);
          else if (midSpace) midSpace.remove();
          while (next.firstChild) node.appendChild(next.firstChild);
          next.remove();
          continue;
        }
        delete node.dataset.splitChipId;
        delete node.dataset.chipContinuation;
      } else if (node instanceof HTMLElement && node.dataset.splitGroup) {
        const groupId = node.dataset.splitGroup;
        let next = node.nextSibling;
        let midSpace: Text | null = null;
        if (next && next.nodeType === Node.TEXT_NODE && next.textContent === " ") {
          midSpace = next as Text;
          next = next.nextSibling;
        }
        if (next instanceof HTMLElement && next.dataset.splitGroup === groupId) {
          if (midSpace) node.appendChild(midSpace);
          while (next.firstChild) node.appendChild(next.firstChild);
          if (node.dataset.texNote === "1") {
            node.className = "before:content-['['] after:content-[']']";
          }
          next.remove();
          continue;
        }
        delete node.dataset.splitGroup;
        mergeSplitSiblings(node);
      } else if (node instanceof HTMLElement) {
        mergeSplitSiblings(node);
      }
      node = node.nextSibling;
    }
  };
  mergeSplitSiblings(root);
  root.normalize();
}

const STAGE_A_NAV_KEYS = new Set(["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"]);
const ECHO_SERIF = '"Times New Roman", Times, Georgia, serif';
const ECHO_SANS = 'Arial, Helvetica, "Liberation Sans", sans-serif';
const CARET_GLIDE = "transform 60ms cubic-bezier(0.22, 1, 0.36, 1)";
let echoMeasure: CanvasRenderingContext2D | null | undefined;

function measureEcho(text: string, font: string) {
  if (echoMeasure === undefined) echoMeasure = document.createElement("canvas").getContext("2d");
  if (!echoMeasure) return NaN;
  echoMeasure.font = font;
  return echoMeasure.measureText(text).width;
}

type EchoTypeface = { font: string; scale: number; size: number };

/** Pick the serif or sans fallback whose widths best match the line's real glyphs, and calibrate to them. */
function echoTypeface(anchor: ParagraphEditAnchor, line: PdfLineMetric | undefined): EchoTypeface {
  const size = anchor.font_size_bp;
  const prefix = `${anchor.font_style === "italic" ? "italic " : ""}${anchor.font_weight === "bold" ? 700 : 400} ${size}px `;
  const chars = Array.from(line?.text ?? "");
  const xs = line?.char_xs_bp;
  let ink = "";
  let width = 0;
  if (xs && xs.length > chars.length) {
    chars.forEach((char, i) => {
      if (/\S/u.test(char) && xs[i + 1] > xs[i]) {
        ink += char;
        width += xs[i + 1] - xs[i];
      }
    });
  }
  let best: EchoTypeface = { font: prefix + ECHO_SERIF, scale: 1, size };
  let bestError = Infinity;
  for (const family of ink ? [ECHO_SERIF, ECHO_SANS] : []) {
    const measured = measureEcho(ink, prefix + family);
    if (!(measured > 0)) continue;
    const error = Math.abs(Math.log(width / measured));
    if (error < bestError) {
      bestError = error;
      best = { font: prefix + family, scale: Math.min(1.25, Math.max(0.8, width / measured)), size };
    }
  }
  return best;
}

type EchoOp = { n: number; action: StageAEdit; at: number };

/**
 * Lay out Stage A edits that the page does not show yet, starting at the caret's last real glyph
 * position. Typed glyphs advance by their calibrated width; deletions cover the glyphs they remove.
 */
function layoutEcho(ops: EchoOp[], painted: number, line: PdfLineMetric | undefined,
                    caret: PdfCaret, startX: number, minChar: number, typeface: EchoTypeface, now: number) {
  const xs = line?.char_xs_bp;
  const chars = Array.from(line?.text ?? "");
  const endX = line?.x1_bp ?? startX;
  const edge = (i: number) => xs?.[i] ?? endX;
  const typed: { x: number; width: number; text: string; pending: boolean }[] = [];
  let x = startX;
  let left = caret.charIdx;
  let right = caret.charIdx;
  for (const { n, action, at } of ops) {
    if (action.type === "insert") {
      for (const char of Array.from(action.text.replace(/[\r\n]+/g, " "))) {
        const measured = measureEcho(char, typeface.font);
        const width = (measured >= 0 ? measured : typeface.size * 0.5) * typeface.scale;
        typed.push({ x, width, text: char, pending: n > painted && now - at >= 80 });
        x += width;
      }
    } else if (action.type === "backspace") {
      const last = typed.pop();
      if (last) x = last.x;
      else if (left > minChar) x = edge(--left);
    } else right = Math.min(chars.length, right + 1);
  }
  const runs: typeof typed = [];
  for (const glyphRun of typed) {
    const run = runs.at(-1);
    if (run && run.pending === glyphRun.pending) {
      run.text += glyphRun.text;
      run.width += glyphRun.width;
    } else {
      runs.push({ ...glyphRun });
    }
  }
  const suffix = chars.slice(right).join("");
  const suffixWidth = endX - edge(right);
  return { caretX: x, charIdx: left + typed.length, runs, suffix, suffixWidth,
    from: Math.min(startX, edge(left)), to: Math.max(endX, x + suffixWidth),
    visible: (ops.at(-1)?.n ?? 0) > painted };
}

export type ProseEditorCaret = { x_bp: number; y_bp: number } & (
  { pdfCaret: PdfCaret } | { tex?: string; offset?: number }
);

export interface ProseEditorControls {
  flush: () => void;
  move: (x: number, y: number) => boolean;
  format: (action: ProseFormat) => void;
  caret: () => ProseEditorCaret | undefined;
}

export function InPlaceParagraphEditor({
  anchor,
  pageSize,
  pageWidthPx,
  disabled,
  syncStatus,
  renderedAfterSyncSeq,
  initialEditingActive,
  initialUnwrapped,
  initialCaretTexIndex,
  initialDirtyFromTex,
  autoCloseOnRender,
  onCommit,
  onClose,
  onDissolveToStageA,
  onContextMenu,
  onJumpPage,
  turboCaret,
  turboPainted,
  turboGeometry,
  deactivated,
  onStageAEdit,
  onStageASettle,
  onStageAMove,
  controls,
}: {
  anchor: ParagraphEditAnchor;
  pageSize: Size;
  pageWidthPx: number;
  disabled?: boolean;
  syncStatus: "idle" | "saving" | "synced" | "error";
  renderedAfterSyncSeq?: number;
  initialEditingActive?: boolean;
  initialUnwrapped?: boolean;
  initialCaretTexIndex?: number;
  initialDirtyFromTex?: string;
  autoCloseOnRender?: boolean;
  onCommit: (nextTex: string) => void;
  onClose: () => void;
  onDissolveToStageA?: (caretBp: { x_bp: number; y_bp: number }) => void;
  onContextMenu?: (event: ReactMouseEvent<HTMLElement>, caretBp?: { x_bp: number; y_bp: number }) => void;
  onJumpPage: (page: number) => void;
  turboCaret?: PdfCaret;
  /** Ordinal of the latest Stage A edit shown in a painted Turbo frame. */
  turboPainted?: number;
  /** Ordinal of the latest Stage A edit included in anchor.pdf_lines and turboCaret. */
  turboGeometry?: number;
  deactivated?: boolean;
  /** Returns an edit ordinal to echo, true when handled without an echo, or false for Stage B. */
  onStageAEdit?: (action: StageAEdit, caret: PdfCaret) => number | boolean;
  /** Ask for fresh line geometry now, so a caret move after typing lands on real glyphs. */
  onStageASettle?: () => void;
  onStageAMove?: (caret: PdfCaret) => void;
  controls: RefObject<ProseEditorControls | null>;
}) {
  const macros = anchor.math_macros ?? EMPTY_MACROS;
  const availableCites = anchor.available_cites ?? EMPTY_CITES;
  const availableLabels = anchor.available_labels ?? EMPTY_LABELS;
  const citeMap = useMemo(() => new Map(availableCites.map(c => [c.key, c])), [availableCites]);
  const labelMap = useMemo(() => new Map(availableLabels.map(l => [l.key, l])), [availableLabels]);

  const pdfLines = anchor.pdf_lines ?? [];
  const hasStageALines = pdfLines.length > 0;
  const prefixLen = Array.from(anchor.prefix_text ?? "").length;
  const lineLength = (li: number) => Array.from(pdfLines[li]?.text ?? "").length;
  const minCharForLine = (li: number) => (li === 0 && prefixLen > 0 ? Math.min(prefixLen, lineLength(0)) : 0);
  const initLineIdx = Math.max(0, Math.min(pdfLines.length - 1, anchor.clicked_line_index ?? 0));
  const initCharIdx = hasStageALines
    ? Math.max(minCharForLine(initLineIdx), Math.min(lineLength(initLineIdx), anchor.clicked_char_in_line ?? 0))
    : 0;

  const wrapRef = useRef<HTMLDivElement>(null);
  const editorRef = useRef<HTMLDivElement>(null);
  const stageAInputRef = useRef<HTMLInputElement>(null);
  const lastCommittedRef = useRef<string>(initialDirtyFromTex ?? anchor.tex_snippet);
  const userEditedRef = useRef<boolean>(initialDirtyFromTex !== undefined);
  const debounceTimer = useRef<number | undefined>(undefined);
  const isLineLockedRef = useRef(false);
  const goalXRef = useRef<number | null>(null);
  const stageBInitOffsetRef = useRef<number>(anchor.caret_text_offset ?? 0);
  const pendingFirstActionsRef = useRef<StageAEdit[]>([]);
  const composingRef = useRef(false);
  const committedImeRef = useRef("");
  const lastInputAtRef = useRef<number>(initialDirtyFromTex !== undefined ? Date.now() : 0);

  const [editingActive, setEditingActive] = useState(Boolean(initialEditingActive) || !hasStageALines);
  const [stageACaret, setStageACaret] = useState<PdfCaret>({
    lineIdx: initLineIdx,
    charIdx: initCharIdx,
  });
  // Handlers read the caret through this ref so replayed keys see each other's moves.
  const caretRef = useRef(stageACaret);
  const placeCaret = (caret: PdfCaret) => {
    caretRef.current = caret;
    setStageACaret(caret);
  };
  const moveCaret = (caret: PdfCaret) => {
    placeCaret(caret);
    onStageAMove?.(caret);
  };
  const [imeComposingText, setImeComposingText] = useState("");
  useLayoutEffect(() => {
    if (editingActive) return;
    lastCommittedRef.current = anchor.tex_snippet;
    if (turboCaret) placeCaret(turboCaret);
  }, [anchor.tex_snippet, editingActive, turboCaret]);

  // Optimistic echo: Stage A edits that Turbo accepted but whose frame (painted) or line
  // geometry (geometry) has not reached the page yet. Ordinals come from onStageAEdit.
  const [echoOps, setEchoOps] = useState<EchoOp[]>([]);
  const [echoNow, setEchoNow] = useState(0);
  const pendingInputRef = useRef<({ key: string } | { point: [number, number] } | { action: StageAEdit })[]>([]);
  const painted = turboPainted ?? 0;
  const geometry = turboGeometry ?? 0;
  const liveEchoOps = useMemo(() => echoOps.filter(op => op.n > geometry), [echoOps, geometry]);
  const echoPending = liveEchoOps.length > 0;
  useEffect(() => {
    if (echoOps.length !== liveEchoOps.length) setEchoOps(liveEchoOps);
  }, [echoOps, liveEchoOps]);
  useEffect(() => {
    const next = liveEchoOps.find(op => op.n > painted && op.at + 80 > echoNow);
    if (!next) return;
    const timer = window.setTimeout(() => setEchoNow(performance.now()), Math.max(1, next.at + 80 - performance.now()));
    return () => window.clearTimeout(timer);
  }, [liveEchoOps, painted, echoNow]);
  const echoLine = pdfLines[stageACaret.lineIdx];
  const echoFace = useMemo(() => echoTypeface(anchor, echoLine),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [echoLine, anchor.font_size_bp, anchor.font_style, anchor.font_weight]);
  const [miniBar, setMiniBar] = useState<{ left: number; top: number } | null>(null);
  const [overflowing, setOverflowing] = useState(false);
  const [letterSpacing, setLetterSpacing] = useState("0em");
  const [isLineLocked, setIsLineLocked] = useState(false);
  const [activeChip, setActiveChip] = useState<{
    chipId: string;
    kind: "math" | "cite" | "ref";
    tex: string;
    open?: string;
    close?: string;
    inner?: string;
    citeCmd?: string;
    citeKeys?: string[];
    refCmd?: string;
    refKey?: string;
  } | null>(null);
  const miniBarRef = useRef<HTMLDivElement>(null);
  const chipCardRef = useRef<HTMLDivElement>(null);
  useViewportSafe(miniBarRef, miniBar);
  useViewportSafe(chipCardRef, activeChip?.chipId);

  const scale = pageWidthPx / Math.max(1, pageSize[0]);
  // The caret glides between positions but snaps on first placement and when the zoom changes.
  const glideRef = useRef({ scale, placed: false });
  const caretGlides = glideRef.current.placed && glideRef.current.scale === scale;
  useEffect(() => { glideRef.current = { scale, placed: !editingActive }; });
  const [x0, y0, x1, y1] = anchor.paragraph_box_bp;
  const lineHeightPx = Math.max(10, anchor.line_height_bp * scale);
  const alignedTopBp = anchor.first_baseline_y_bp !== undefined
    ? anchor.first_baseline_y_bp - (0.5 * anchor.line_height_bp + 0.3375 * anchor.font_size_bp)
    : y0 - Math.max(0, (anchor.line_height_bp - anchor.font_size_bp) * 0.45);
  const alignedHeightBp = Math.max(y1 - alignedTopBp, anchor.line_count ? anchor.line_count * anchor.line_height_bp : y1 - y0);
  const origHeightPx = Math.max(12, (y1 - y0) * scale);
  const targetFitLinesPx = anchor.line_count && anchor.line_count > 0
    ? anchor.line_count * lineHeightPx
    : origHeightPx;

  function getLineCharX(li: number, ci: number): number {
    const line = pdfLines[li];
    if (!line) return x0;
    if (ci >= lineLength(li)) return Math.max(line.x1_bp, line.char_xs_bp?.[ci] ?? line.x1_bp);
    const xs = line.char_xs_bp;
    if (xs && xs.length > 0) return xs[Math.max(0, Math.min(xs.length - 1, ci))];
    const len = Math.max(1, lineLength(li));
    return line.x0_bp + (Math.max(0, Math.min(len, ci)) / len) * line.width_bp;
  }

  function nearestCharOnLine(li: number, targetX: number): number {
    const line = pdfLines[li];
    if (!line) return 0;
    const minC = minCharForLine(li);
    const maxC = lineLength(li);
    const xs = line.char_xs_bp;
    if (xs && xs.length >= maxC + 1) {
      let best = minC;
      let bestDist = Infinity;
      for (let i = minC; i <= maxC; i++) {
        const d = Math.abs(xs[i] - targetX);
        if (d < bestDist) { bestDist = d; best = i; }
      }
      return best;
    }
    const ratio = line.width_bp > 0 ? (targetX - line.x0_bp) / line.width_bp : 0;
    return Math.max(minC, Math.min(maxC, Math.round(ratio * maxC)));
  }

  function flatPdfPos(li: number, ci: number): number {
    let pos = 0;
    for (let i = 0; i < li && i < pdfLines.length; i++) {
      pos += lineLength(i) + 1;
    }
    return pos + ci;
  }

  function nextCaret(prev: PdfCaret, key: string): PdfCaret {
    if (key === "ArrowUp" || key === "ArrowDown") {
      const nextLine = prev.lineIdx + (key === "ArrowUp" ? -1 : 1);
      if (nextLine < 0 || nextLine >= pdfLines.length) return prev;
      const gx = goalXRef.current ?? getLineCharX(prev.lineIdx, prev.charIdx);
      goalXRef.current = gx;
      return { lineIdx: nextLine, charIdx: nearestCharOnLine(nextLine, gx) };
    }
    goalXRef.current = null;
    if (key === "Home") return { lineIdx: prev.lineIdx, charIdx: minCharForLine(prev.lineIdx) };
    if (key === "End") return { lineIdx: prev.lineIdx, charIdx: lineLength(prev.lineIdx) };
    if (key === "ArrowLeft") {
      if (prev.charIdx > minCharForLine(prev.lineIdx)) return { lineIdx: prev.lineIdx, charIdx: prev.charIdx - 1 };
      return prev.lineIdx > 0 ? { lineIdx: prev.lineIdx - 1, charIdx: lineLength(prev.lineIdx - 1) } : prev;
    }
    if (prev.charIdx < lineLength(prev.lineIdx)) return { lineIdx: prev.lineIdx, charIdx: prev.charIdx + 1 };
    return prev.lineIdx < pdfLines.length - 1 ? { lineIdx: prev.lineIdx + 1, charIdx: 0 } : prev;
  }

  /** Move the caret, or queue the move until typed text has real glyph positions. */
  function navigateStageA(key: string) {
    if (echoPending || pendingInputRef.current.length) {
      pendingInputRef.current.push({ key });
      onStageASettle?.();
      return;
    }
    moveCaret(nextCaret(caretRef.current, key));
  }

  function placePoint(x: number, y: number) {
    let lineIdx = 0;
    pdfLines.forEach((line, i) => {
      if (Math.abs(line.baseline_y_bp - y) < Math.abs(pdfLines[lineIdx].baseline_y_bp - y)) lineIdx = i;
    });
    moveCaret({ lineIdx, charIdx: nearestCharOnLine(lineIdx, x) });
  }

  /** Returns true when Turbo echoes the edit, so a later queued caret move must wait again. */
  function editStageA(action: StageAEdit) {
    const handled = onStageAEdit?.(action, caretRef.current);
    if (typeof handled === "number") {
      const at = performance.now();
      setEchoOps(ops => [...ops, { n: handled, action, at }]);
    }
    if (handled) return typeof handled === "number";
    pendingInputRef.current = [];
    switchToStageB(action);
    return false;
  }

  // Replay keys that arrived while the echo was still a guess, in their original order.
  useEffect(() => {
    if (echoPending || editingActive) return;
    const queue = pendingInputRef.current;
    let echoed = false;
    while (queue.length) {
      const input = queue[0];
      if (!("action" in input)) {
        if (echoed) {
          onStageASettle?.();
          break;
        }
        queue.shift();
        if ("key" in input) moveCaret(nextCaret(caretRef.current, input.key));
        else placePoint(...input.point);
      } else {
        queue.shift();
        echoed = editStageA(input.action) || echoed;
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
    if (deactivated && !echoed && !queue.length) onClose();
  }, [echoPending, editingActive, deactivated]);

  function enterStageB(action: StageAEdit | null) {
    if (action && pendingInputRef.current.length) {
      pendingInputRef.current.push({ action });
      return;
    }
    if (action) editStageA(action);
    else switchToStageB(null);
  }

  function switchToStageB(action: StageAEdit | null) {
    const stageACaret = caretRef.current;
    const delta = flatPdfPos(stageACaret.lineIdx, stageACaret.charIdx) - flatPdfPos(initLineIdx, initCharIdx);
    stageBInitOffsetRef.current = Math.max(0, (anchor.caret_text_offset ?? 0) + delta);
    pendingFirstActionsRef.current = action ? [action] : [];
    lastInputAtRef.current = Date.now();
    setImeComposingText("");
    setEditingActive(true);
  }

  function checkOverflow() {
    const el = editorRef.current;
    if (!el) return;
    setOverflowing(el.scrollHeight > Math.ceil(Math.max(alignedHeightBp * scale, targetFitLinesPx)) + 3);
  }

  function findChipEl(chipId: string | undefined): HTMLSpanElement | null {
    if (!chipId || !editorRef.current) return null;
    return editorRef.current.querySelector<HTMLSpanElement>(`[data-chip-id="${chipId}"]`);
  }

  function flushCommit() {
    window.clearTimeout(debounceTimer.current);
    const el = editorRef.current;
    if (!el) return;
    const nextTex = serializeChildNodes(el, anchor.block_kind === "cell");
    if (nextTex !== lastCommittedRef.current) {
      lastCommittedRef.current = nextTex;
      onCommit(nextTex);
    }
  }

  function getCaret(): ProseEditorCaret | undefined {
    lastInputAtRef.current = Date.now();
    if (!editingActive) {
      const line = pdfLines[stageACaret.lineIdx];
      if (line) return {
        pdfCaret: stageACaret,
        x_bp: getLineCharX(stageACaret.lineIdx, stageACaret.charIdx),
        y_bp: (line.y0_bp + line.y1_bp) / 2,
      };
    }
    const root = editorRef.current;
    const selection = window.getSelection();
    if (!root || !selection?.focusNode || !root.contains(selection.focusNode)) return;
    const range = document.createRange();
    range.setStart(selection.focusNode, selection.focusOffset);
    range.collapse(true);
    const bounds = range.getBoundingClientRect();
    const surface = root.closest("[data-page]")?.getBoundingClientRect();
    if (!surface) return;
    const point = bounds.height ? {
      x_bp: (bounds.left - surface.left) / scale,
      y_bp: (bounds.top + bounds.height / 2 - surface.top) / scale,
    } : { x_bp: x0, y_bp: (y0 + y1) / 2 };

    // Map the DOM boundary through the same TeX serializer used for saving.
    const path: number[] = [];
    for (let node = selection.focusNode; node !== root;) {
      const parent = node.parentNode!;
      path.unshift(Array.prototype.indexOf.call(parent.childNodes, node));
      node = parent;
    }
    const clone = root.cloneNode(true) as HTMLElement;
    const boundary = path.reduce<Node>((node, index) => node.childNodes[index], clone);
    const marker = "\u0001";
    const mapped = document.createRange();
    mapped.setStart(boundary, selection.focusOffset);
    mapped.collapse(true);
    mapped.insertNode(document.createTextNode(marker));
    const marked = serializeChildNodes(clone, anchor.block_kind === "cell");
    const offset = marked.indexOf(marker);
    const tex = serializeChildNodes(root, anchor.block_kind === "cell");
    return offset >= 0 && marked.slice(0, offset) + marked.slice(offset + 1) === tex
      ? { ...point, tex, offset }
      : point;
  }

  useLayoutEffect(() => {
    controls.current = { flush: flushCommit, format: action => applySelectionFormat(action, true), caret: getCaret,
      move: (x, y) => {
        if (editingActive || deactivated || x < x0 - 5 || x > x1 + 36 || y < y0 || y > y1) return false;
        if (echoPending || pendingInputRef.current.length) {
          pendingInputRef.current.push({ point: [x, y] });
          onStageASettle?.();
        } else placePoint(x, y);
        stageAInputRef.current?.focus({ preventScroll: true });
        return true;
      } };
    return () => { controls.current = null; };
  });

  function scheduleCommit() {
    window.clearTimeout(debounceTimer.current);
    debounceTimer.current = window.setTimeout(() => {
      flushCommit();
    }, 900);
  }

  function unwrapIfLineLocked(preserveSelection = false) {
    const el = editorRef.current;
    if (!el || !isLineLockedRef.current) return;
    const sel = window.getSelection();
    let startOff = 0;
    let endOff = 0;
    const hadSel = Boolean(sel && sel.rangeCount > 0 && el.contains(sel.anchorNode));
    if (hadSel && sel) {
      const r = sel.getRangeAt(0);
      startOff = getCaretTextOffset(el, r.startContainer, r.startOffset);
      endOff = r.collapsed ? startOff : getCaretTextOffset(el, r.endContainer, r.endOffset);
    }
    unwrapPdfLineContainers(el);
    isLineLockedRef.current = false;
    setIsLineLocked(false);
    // Calibrate flowing letter-spacing cleanly right on unwrap
    const targetH = targetFitLinesPx + lineHeightPx * 0.4;
    let chosen = "0em";
    for (const ls of ["0em", "-0.008em", "-0.015em", "-0.022em", "-0.03em", "-0.036em", "-0.04em"]) {
      el.style.letterSpacing = ls;
      chosen = ls;
      if (el.scrollHeight <= targetH) break;
    }
    setLetterSpacing(chosen);
    if (hadSel && sel) {
      if (preserveSelection && endOff > startOff) {
        const sp = resolveOffsetPosition(el, startOff);
        const ep = resolveOffsetPosition(el, endOff);
        if (sp && ep) {
          const nr = el.ownerDocument.createRange();
          nr.setStart(sp.node, sp.offset);
          nr.setEnd(ep.node, ep.offset);
          sel.removeAllRanges();
          sel.addRange(nr);
        }
      } else {
        placeCaretAtTextOffset(el, startOff);
      }
    }
  }

  useLayoutEffect(() => {
    if (!editingActive) {
      stageAInputRef.current?.focus({ preventScroll: true });
      return;
    }
    const el = editorRef.current;
    if (!el) return;
    const parsed = parseProseNodes(anchor.tex_snippet);
    el.innerHTML = "";
    const makePrefixSpan = () => {
      const pfx = el.ownerDocument.createElement("span");
      pfx.contentEditable = "false";
      pfx.dataset.prefix = "1";
      pfx.className = "inline select-none opacity-80";
      pfx.style.fontWeight = (anchor.prefix_weight ?? anchor.font_weight) === "bold" ? "700" : "400";
      pfx.style.fontStyle = (anchor.prefix_style ?? "normal") === "italic" ? "italic" : "normal";
      pfx.textContent = anchor.prefix_text ?? "";
      return pfx;
    };

    if (pdfLines.length >= 1 && !initialUnwrapped) {
      const atoms = flattenProseToLineAtoms(parsed.nodes, macros, citeMap, labelMap);
      const groupSpanRange = new Map<string, { firstAtom: LineAtom; lastAtom: LineAtom }>();
      for (const atom of atoms) {
        for (const sf of atom.styles) {
          const existing = groupSpanRange.get(sf.id);
          if (!existing) groupSpanRange.set(sf.id, { firstAtom: atom, lastAtom: atom });
          else existing.lastAtom = atom;
        }
      }
      const lineBuckets = splitAtomsAcrossPdfLines(atoms, pdfLines);
      const seenSplitChips = new Set<string>();
      const fontSizePx = anchor.font_size_bp * scale;
      for (let i = 0; i < pdfLines.length; i++) {
        const metric = pdfLines[i];
        const bucket = lineBuckets[i] ?? { atoms: [], joinSpace: false };
        const lineDiv = el.ownerDocument.createElement("div");
        lineDiv.dataset.pdfLine = String(i);
        if (bucket.joinSpace) lineDiv.dataset.joinSpace = "1";
        const lineLeftPx = (metric.x0_bp - x0) * scale;
        const lineTopBp = metric.baseline_y_bp - (0.5 * anchor.line_height_bp + 0.3375 * anchor.font_size_bp);
        const lineTopPx = (lineTopBp - alignedTopBp) * scale;
        const lineWidthPx = Math.max(8, metric.width_bp * scale);
        lineDiv.style.position = "absolute";
        lineDiv.style.left = `${lineLeftPx}px`;
        lineDiv.style.top = `${lineTopPx}px`;
        lineDiv.style.width = `${lineWidthPx}px`;
        lineDiv.style.height = `${lineHeightPx}px`;
        lineDiv.style.lineHeight = `${lineHeightPx}px`;
        lineDiv.style.whiteSpace = "nowrap";
        lineDiv.style.textIndent = "0px";
        lineDiv.style.textAlign = "left";
        if (i === 0 && anchor.prefix_text) lineDiv.appendChild(makePrefixSpan());
        appendLineAtomsToEl(lineDiv, bucket.atoms, groupSpanRange, seenSplitChips, macros, citeMap, labelMap);
        el.appendChild(lineDiv);

        // 1-shot per-line width calibration (word-spacing + letter-spacing)
        const natW = measureInlineContentWidth(lineDiv);
        const diff = lineWidthPx - natW;
        if (natW > 12 && Math.abs(diff) > 0.5 && lineWidthPx > 20) {
          const txt = lineDiv.textContent ?? "";
          const spaces = (txt.match(/ /g) ?? []).length;
          if (diff > 0 && spaces >= 2) {
            const ws = Math.min(fontSizePx * 0.55, diff / spaces);
            lineDiv.style.wordSpacing = `${ws.toFixed(3)}px`;
          } else if (diff < 0) {
            let remaining = diff;
            if (spaces >= 1) {
              const ws = Math.max(-fontSizePx * 0.12, remaining / spaces);
              lineDiv.style.wordSpacing = `${ws.toFixed(3)}px`;
              remaining = lineWidthPx - measureInlineContentWidth(lineDiv);
            }
            if (remaining < -0.5 && txt.length > 3) {
              const lsPx = Math.max(-fontSizePx * 0.045, remaining / txt.length);
              lineDiv.style.letterSpacing = `${lsPx.toFixed(3)}px`;
            }
          }
        }
      }
      isLineLockedRef.current = true;
      setIsLineLocked(true);
      if (initialDirtyFromTex === undefined) lastCommittedRef.current = serializeChildNodes(el, anchor.block_kind === "cell");
    } else {
      if (anchor.prefix_text) el.appendChild(makePrefixSpan());
      appendProseNodesToDom(el, parsed.nodes, macros, citeMap, labelMap, true);
      isLineLockedRef.current = false;
      setIsLineLocked(false);
      if (initialDirtyFromTex === undefined) lastCommittedRef.current = serializeChildNodes(el, anchor.block_kind === "cell");
      let chosenSpacing = "0em";
      const targetH = targetFitLinesPx + lineHeightPx * 0.4;
      for (const ls of ["0em", "-0.008em", "-0.015em", "-0.022em", "-0.03em", "-0.036em", "-0.04em"]) {
        el.style.letterSpacing = ls;
        chosenSpacing = ls;
        if (el.scrollHeight <= targetH) break;
      }
      setLetterSpacing(chosenSpacing);
    }
    let resolvedOffset = stageBInitOffsetRef.current;
    if (initialCaretTexIndex !== undefined) {
      const tmp = el.ownerDocument.createElement("div");
      const prefixParsed = parseProseNodes(anchor.tex_snippet.slice(0, Math.max(0, initialCaretTexIndex)));
      appendProseNodesToDom(tmp, prefixParsed.nodes, macros, citeMap, labelMap, true);
      resolvedOffset = (anchor.prefix_text?.length ?? 0) + (tmp.textContent?.length ?? 0);
    }
    if (!autoCloseOnRender) {
      el.focus({ preventScroll: true });
      placeCaretAtTextOffset(el, resolvedOffset);
    }
    if (initialDirtyFromTex !== undefined) {
      scheduleCommit();
    }

    // Apply queued first keystroke/backspace/delete/paste seamlessly with ZERO dropped chars
    const firstActions = pendingFirstActionsRef.current;
    pendingFirstActionsRef.current = [];
    for (const firstAct of firstActions) {
      if (isLineLockedRef.current) unwrapIfLineLocked(false);
      const sel = window.getSelection();
      if (firstAct.type === "insert" && firstAct.text) {
        if (sel && sel.rangeCount > 0 && el.contains(sel.anchorNode)) {
          const range = sel.getRangeAt(0);
          range.deleteContents();
          const tn = el.ownerDocument.createTextNode(firstAct.text);
          range.insertNode(tn);
          range.setStart(tn, tn.length);
          range.collapse(true);
          sel.removeAllRanges();
          sel.addRange(range);
        } else {
          el.appendChild(el.ownerDocument.createTextNode(firstAct.text));
          placeCaretAtEnd(el);
        }
        scheduleCommit();
      } else if (firstAct.type === "backspace") {
        const curOff = sel && sel.rangeCount > 0 ? getCaretTextOffset(el, sel.anchorNode, sel.anchorOffset) : 0;
        if (curOff > 0) {
          const sp = resolveOffsetPosition(el, curOff - 1);
          const ep = resolveOffsetPosition(el, curOff);
          if (sp && ep) {
            const delRange = el.ownerDocument.createRange();
            delRange.setStart(sp.node, sp.offset);
            delRange.setEnd(ep.node, ep.offset);
            delRange.deleteContents();
            el.normalize();
            placeCaretAtTextOffset(el, curOff - 1);
            scheduleCommit();
          }
        }
      } else if (firstAct.type === "delete") {
        const curOff = sel && sel.rangeCount > 0 ? getCaretTextOffset(el, sel.anchorNode, sel.anchorOffset) : 0;
        const sp = resolveOffsetPosition(el, curOff);
        const ep = resolveOffsetPosition(el, curOff + 1);
        if (sp && ep && (sp.node !== ep.node || sp.offset !== ep.offset)) {
          const delRange = el.ownerDocument.createRange();
          delRange.setStart(sp.node, sp.offset);
          delRange.setEnd(ep.node, ep.offset);
          delRange.deleteContents();
          el.normalize();
          placeCaretAtTextOffset(el, curOff);
          scheduleCommit();
        }
      }
    }
    checkOverflow();
    // Run on Stage A -> Stage B transition
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editingActive]);

  useEffect(() => {
    if (!editingActive || !renderedAfterSyncSeq || syncStatus !== "synced" || activeChip || miniBar) return;
    if (autoCloseOnRender && !userEditedRef.current) {
      onClose();
      return;
    }
    if (Date.now() - lastInputAtRef.current < 850) return;
    const caretX = getLineCharX(stageACaret.lineIdx, stageACaret.charIdx);
    const caretLine = pdfLines[stageACaret.lineIdx];
    const caretY = caretLine ? caretLine.baseline_y_bp - anchor.font_size_bp * 0.35 : (y0 + y1) / 2;
    onDissolveToStageA?.({ x_bp: caretX, y_bp: caretY });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [renderedAfterSyncSeq, syncStatus]);

  useEffect(() => {
    const onDown = (e: globalThis.PointerEvent) => {
      if (e.button === 2) return;
      const target = e.target as Element | null;
      if (!target) return;
      if (target.closest("[data-inplace-editor]") || target.closest("[data-pdf-ctxmenu]") || target.closest("[data-radix-popper-content-wrapper]")) {
        return;
      }
      const page = stageAInputRef.current?.closest("[data-page]");
      if (page?.contains(target)) return;
      flushCommit();
      onClose();
    };
    window.addEventListener("pointerdown", onDown, true);
    return () => {
      window.removeEventListener("pointerdown", onDown, true);
      window.clearTimeout(debounceTimer.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function updateMiniBar() {
    const root = editorRef.current;
    const wrap = wrapRef.current;
    const sel = window.getSelection();
    if (!root || !wrap || !sel || sel.isCollapsed || sel.rangeCount === 0 || !root.contains(sel.anchorNode) || !root.contains(sel.focusNode)) {
      setMiniBar(null);
      return;
    }
    if (!sel.toString().trim()) {
      setMiniBar(null);
      return;
    }
    const r = sel.getRangeAt(0).getBoundingClientRect();
    const w = wrap.getBoundingClientRect();
    if (r.width <= 0 && r.height <= 0) {
      setMiniBar(null);
      return;
    }
    setMiniBar({
      left: Math.max(96, Math.min(w.width - 96, r.left - w.left + r.width / 2)),
      top: r.top - w.top - 38,
    });
  }

  function applySelectionFormat(action: FormatAction, keyboard = false) {
    const root = editorRef.current;
    const selection = window.getSelection();
    if (disabled || !root || !selection || selection.isCollapsed ||
        !root.contains(selection.anchorNode) || !root.contains(selection.focusNode)) return;
    userEditedRef.current = true;
    lastInputAtRef.current = Date.now();
    if (isLineLockedRef.current) unwrapIfLineLocked(true);
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || sel.rangeCount === 0 || !root.contains(sel.anchorNode) || !root.contains(sel.focusNode)) return;
    const range = sel.getRangeAt(0);
    if (action === "clear") {
      const ancestor = findStyleAncestor(root, range.commonAncestorContainer, el =>
        ["STRONG", "B", "EM", "I", "U", "S", "STRIKE", "DEL"].includes(el.tagName) || !!el.dataset.texColor
      );
      if (ancestor) unwrapElement(ancestor);
      else {
        const frag = range.extractContents();
        const walker = document.createTreeWalker(frag, NodeFilter.SHOW_ELEMENT);
        const toUnwrap: HTMLElement[] = [];
        while (walker.nextNode()) {
          const el = walker.currentNode as HTMLElement;
          if (["STRONG", "B", "EM", "I", "U", "S", "STRIKE", "DEL"].includes(el.tagName) || el.dataset.texColor) {
            toUnwrap.push(el);
          }
        }
        toUnwrap.forEach(unwrapElement);
        range.insertNode(frag);
      }
      scheduleCommit();
      requestAnimationFrame(updateMiniBar);
      return;
    }
    if (typeof action === "object") {
      const existingColor = findStyleAncestor(root, range.commonAncestorContainer, el => !!el.dataset.texColor);
      if (!action.color) {
        if (existingColor) unwrapElement(existingColor);
      } else if (existingColor && existingColor.textContent === range.toString()) {
        existingColor.dataset.texColor = action.color;
        existingColor.style.color = colorCss(action.color) ?? "";
      } else {
        const span = root.ownerDocument.createElement("span");
        span.dataset.texColor = action.color;
        span.style.color = colorCss(action.color) ?? "";
        span.appendChild(range.extractContents());
        range.insertNode(span);
        const nr = root.ownerDocument.createRange();
        nr.selectNodeContents(span);
        sel.removeAllRanges();
        sel.addRange(nr);
      }
      scheduleCommit();
      requestAnimationFrame(updateMiniBar);
      return;
    }
    const tagInfo = action === "bold" ? { tag: "strong", match: ["STRONG", "B"], cmd: "textbf" }
      : action === "italic" ? { tag: "em", match: ["EM", "I"], cmd: keyboard ? "textit" : "emph" }
      : action === "underline" ? { tag: "u", match: ["U"], cmd: "underline" }
      : { tag: "s", match: ["S", "STRIKE", "DEL"], cmd: "sout" };
    const existing = findStyleAncestor(root, range.commonAncestorContainer, el => tagInfo.match.includes(el.tagName));
    if (existing) unwrapElement(existing);
    else {
      const wrapper = root.ownerDocument.createElement(tagInfo.tag);
      wrapper.dataset.texCmd = tagInfo.cmd;
      wrapper.appendChild(range.extractContents());
      range.insertNode(wrapper);
      const nr = root.ownerDocument.createRange();
      nr.selectNodeContents(wrapper);
      sel.removeAllRanges();
      sel.addRange(nr);
    }
    scheduleCommit();
    requestAnimationFrame(updateMiniBar);
  }

  function handleChipClick(event: ReactMouseEvent<HTMLDivElement>) {
    const target = event.target as HTMLElement | null;
    const chip = target?.closest<HTMLSpanElement>("[data-atom-kind]");
    if (!chip || chip.dataset.atomKind === "raw" || !editorRef.current?.contains(chip)) {
      if (activeChip) setActiveChip(null);
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    setMiniBar(null);
    const kind = chip.dataset.atomKind as "math" | "cite" | "ref";
    const primaryChip = chip.dataset.splitChipId
      ? editorRef.current.querySelector<HTMLSpanElement>(`[data-split-chip-id="${chip.dataset.splitChipId}"]:not([data-chip-continuation="1"])`) ?? chip
      : chip;
    const chipId = primaryChip.dataset.chipId ?? "";
    setActiveChip({
      chipId,
      kind,
      tex: primaryChip.dataset.tex ?? "",
      open: primaryChip.dataset.delimOpen,
      close: primaryChip.dataset.delimClose,
      inner: primaryChip.dataset.mathInner,
      citeCmd: primaryChip.dataset.citeCmd,
      citeKeys: (primaryChip.dataset.citeKeys ?? "").split(",").filter(Boolean),
      refCmd: primaryChip.dataset.refCmd,
      refKey: primaryChip.dataset.refKey,
    });
  }

  function updateChipTex(replacement: string) {
    if (!activeChip) return;
    userEditedRef.current = true;
    if (isLineLockedRef.current) unwrapIfLineLocked(false);
    const el = findChipEl(activeChip.chipId);
    if (!el) return;
    const parsed = parseProseNodes(replacement);
    const first = parsed.nodes.find((n): n is Extract<ProseNode, { kind: "math" | "cite" | "ref" }> =>
      n.kind === "math" || n.kind === "cite" || n.kind === "ref"
    );
    if (first) {
      const fresh = createChipElement(el.ownerDocument, first, macros, citeMap, labelMap, true);
      el.replaceWith(fresh);
    } else {
      el.dataset.tex = replacement;
      el.textContent = replacement;
    }
    setActiveChip(null);
    checkOverflow();
    scheduleCommit();
  }

  const chipAnchor: Anchor | undefined = activeChip ? {
    file: anchor.file,
    file_uri: "",
    line_start: anchor.line,
    line_end: anchor.line,
    tex_snippet: activeChip.tex,
    phrase_tex: activeChip.tex,
    selected_text: activeChip.tex,
    source_sha256: anchor.source_sha256 ?? "",
    confidence: 1,
    build_id: "",
    is_math: activeChip.kind === "math",
    math_delim: activeChip.kind === "math" ? [activeChip.open || "$", activeChip.close || "$"] : undefined,
    math_inner: activeChip.kind === "math" ? activeChip.inner : undefined,
    math_macros: macros,
    is_citation: activeChip.kind === "cite",
    cite_cmd: activeChip.citeCmd,
    cite_keys: activeChip.citeKeys,
    available_cites: availableCites,
    is_cross_ref: activeChip.kind === "ref",
    available_labels: availableLabels,
  } : undefined;

  if (!editingActive && hasStageALines) {
    if (deactivated) return null;
    const line = pdfLines[stageACaret.lineIdx] ?? pdfLines[0];
    const echo = layoutEcho(liveEchoOps, painted, echoLine, stageACaret,
      getLineCharX(stageACaret.lineIdx, stageACaret.charIdx), minCharForLine(stageACaret.lineIdx), echoFace, echoNow);
    const caretX = echo.caretX;
    const echoTop = Math.min(line.y0_bp, line.baseline_y_bp - anchor.font_size_bp * 0.92);
    const echoHeight = Math.max(line.y1_bp, line.baseline_y_bp + anchor.font_size_bp * 0.3) - echoTop;
    const ascentBp = anchor.font_ascent_bp && anchor.font_ascent_bp > 0
      ? anchor.font_ascent_bp
      : anchor.font_size_bp * 0.85;
    const topOffsetBp = Math.max(ascentBp, anchor.font_size_bp * 0.84) + anchor.font_size_bp * 0.06;
    const caretTopBp = line.baseline_y_bp - topOffsetBp;
    const caretHeightBp = anchor.font_size_bp * 1.08;
    const caretCenterY = line.baseline_y_bp - anchor.font_size_bp * 0.35;
    return (
      <div
        data-inplace-editor=""
        className="pointer-events-none absolute inset-0 z-20"
      >
        {echo.visible && (
          <svg
            aria-hidden
            data-turbo-echo={echo.runs.map(run => run.text).join("")}
            viewBox={`0 0 ${pageSize[0]} ${pageSize[1]}`}
            preserveAspectRatio="none"
            className="pointer-events-none absolute inset-0 size-full"
          >
            <rect x={echo.from} y={echoTop} width={echo.to - echo.from} height={echoHeight} fill="white" />
            {echo.runs.map((run, i) => (
              <text key={i} x={run.x} y={line.baseline_y_bp} textLength={run.width} lengthAdjust="spacingAndGlyphs"
                fill="#111" style={{ font: echoFace.font, whiteSpace: "pre",
                  textDecoration: run.pending ? "underline dotted rgba(16,185,129,0.65)" : undefined }}>{run.text}</text>
            ))}
            {echo.suffixWidth > 0 && <text data-turbo-suffix="" x={caretX} y={line.baseline_y_bp} textLength={echo.suffixWidth}
              lengthAdjust="spacingAndGlyphs" fill="#111" style={{ font: echoFace.font, whiteSpace: "pre" }}>{echo.suffix}</text>}
          </svg>
        )}
        {/* Pure-PDF native blinking caret, moved by transform so it glides between glyphs. */}
        <div
          aria-hidden
          data-stage-a-caret-visual=""
          data-stage-a-char={echo.charIdx}
          style={{
            height: `${caretHeightBp * scale}px`,
            transform: `translate3d(${caretX * scale - 1}px, ${caretTopBp * scale}px, 0)`,
            transition: caretGlides ? CARET_GLIDE : "none",
          }}
          className="pdf-caret pointer-events-none absolute top-0 left-0 w-[2px] rounded-full bg-brand shadow-[0_0_4px_rgba(5,150,105,0.3)]"
        >{echoPending && <span key={liveEchoOps.at(-1)?.n} className="pdf-caret-ripple" />}</div>
        {imeComposingText && !onStageAEdit && (
          <div
            style={{
              left: `${(caretX / pageSize[0]) * 100}%`,
              top: `${(caretTopBp / pageSize[1]) * 100}%`,
              fontSize: `${anchor.font_size_bp * scale}px`,
              lineHeight: `${lineHeightPx}px`,
              fontFamily: '"Times New Roman", Times, Georgia, serif',
            }}
            className="pointer-events-none absolute rounded-[2px] bg-white/95 px-0.5 text-[#111] underline decoration-brand/70"
          >
            {imeComposingText}
          </div>
        )}
        <input
          ref={stageAInputRef}
          type="text"
          aria-label="原位光标输入"
          data-pdf-control=""
          data-inplace-editor=""
          data-stage-a-caret=""
          value=""
          readOnly={false}
          onChange={e => {
            const val = e.target.value;
            const input = e.nativeEvent as InputEvent;
            if (val && val === committedImeRef.current) {
              committedImeRef.current = "";
              return;
            }
            if (val && !composingRef.current && !input.isComposing && input.inputType !== "insertCompositionText") {
              enterStageB({ type: "insert", text: val });
            }
          }}
          onCompositionStart={() => {
            committedImeRef.current = "";
            composingRef.current = true;
            setImeComposingText(" ");
          }}
          onCompositionUpdate={e => setImeComposingText(e.data || " ")}
          onCompositionEnd={e => {
            const committed = e.data;
            composingRef.current = false;
            committedImeRef.current = committed;
            e.currentTarget.value = "";
            setImeComposingText("");
            if (committed) enterStageB({ type: "insert", text: committed });
          }}
          onPaste={e => {
            e.preventDefault();
            const text = e.clipboardData?.getData("text/plain") ?? "";
            if (text) enterStageB({ type: "insert", text });
          }}
          onContextMenu={e => {
            e.preventDefault();
            e.stopPropagation();
            onContextMenu?.(e, { x_bp: caretX, y_bp: caretCenterY });
          }}
          onKeyDown={e => {
            if (composingRef.current || e.nativeEvent.isComposing) return;
            committedImeRef.current = "";
            if (e.key === "Escape") {
              e.preventDefault();
              e.stopPropagation();
              onClose();
              return;
            }
            if (STAGE_A_NAV_KEYS.has(e.key)) {
              e.preventDefault();
              navigateStageA(e.key);
              return;
            }
            if (e.key === "Backspace") {
              e.preventDefault();
              enterStageB({ type: "backspace" });
              return;
            }
            if (e.key === "Delete") {
              e.preventDefault();
              enterStageB({ type: "delete" });
              return;
            }
            if (Array.from(e.key).length === 1 && !e.ctrlKey && !e.metaKey && (!e.altKey || e.getModifierState("AltGraph"))) {
              e.preventDefault();
              enterStageB({ type: "insert", text: e.key });
            }
          }}
          style={{
            left: `${(caretX / pageSize[0]) * 100}%`,
            top: `${(caretTopBp / pageSize[1]) * 100}%`,
            height: `${(caretHeightBp / pageSize[1]) * 100}%`,
          }}
          className="pointer-events-none absolute w-[2px] border-0 bg-transparent p-0 opacity-0 outline-none"
        />
      </div>
    );
  }

  return (
    <div
      ref={wrapRef}
      data-pdf-control=""
      data-inplace-editor=""
      onPointerDown={e => e.stopPropagation()}
      onContextMenu={e => onContextMenu?.(e)}
      style={{
        left: `${(x0 / pageSize[0]) * 100}%`,
        top: `${(alignedTopBp / pageSize[1]) * 100}%`,
        width: `${((x1 - x0) / pageSize[0]) * 100}%`,
        minHeight: `${(alignedHeightBp / pageSize[1]) * 100}%`,
      }}
      className="absolute z-20"
    >
      {/* Floating Word/Notion Mini Format Bar (ONLY when text is selected) */}
      {miniBar && (
        <div
          ref={miniBarRef}
          style={{ left: miniBar.left, top: miniBar.top }}
          onMouseDown={e => e.preventDefault()}
          className="ui-pop-in absolute z-30 flex max-w-[calc(100vw-48px)] -translate-x-1/2 items-center gap-0.5 rounded-lg border border-border bg-popover/98 px-1.5 py-1 text-xs text-foreground shadow-lg"
        >
          {([
            ["bold", "粗体", Bold],
            ["italic", "斜体", Italic],
            ["underline", "下划线", Underline],
            ["strike", "删除线", Strikethrough],
          ] as const).map(([act, title, Icon]) => (
            <button
              key={act}
              type="button"
              title={title}
              aria-label={title}
              onMouseDown={e => e.preventDefault()}
              onClick={() => applySelectionFormat(act)}
              className="inline-flex size-6 cursor-pointer items-center justify-center rounded hover:bg-accent"
            >
              <Icon className="size-3.5" />
            </button>
          ))}
          <span className="mx-0.5 h-4 w-px bg-border" />
          {TEXT_COLORS.map(c => (
            <button
              key={c.name || "default"}
              type="button"
              title={c.label}
              aria-label={c.label}
              onMouseDown={e => e.preventDefault()}
              onClick={() => applySelectionFormat({ color: c.name })}
              className="inline-flex size-5 cursor-pointer items-center justify-center rounded-full hover:bg-accent"
            >
              <span
                className={cn("size-3 rounded-full border", !c.hex && "border-border bg-foreground")}
                style={c.hex ? { backgroundColor: c.hex, borderColor: c.hex } : undefined}
              />
            </button>
          ))}
          <span className="mx-0.5 h-4 w-px bg-border" />
          <button
            type="button"
            title="清除样式"
            aria-label="清除样式"
            onMouseDown={e => e.preventDefault()}
            onClick={() => applySelectionFormat("clear")}
            className="inline-flex size-6 cursor-pointer items-center justify-center rounded text-muted-foreground hover:bg-accent hover:text-foreground"
          >
            <RemoveFormatting className="size-3.5" />
          </button>
        </div>
      )}

      {/* Paper-matched invisible contentEditable paragraph surface */}
      <div
        ref={editorRef}
        contentEditable={!disabled}
        suppressContentEditableWarning
        spellCheck={false}
        data-stage-b-prose=""
        aria-label="段落原位编辑"
        onInput={() => {
          userEditedRef.current = true;
          lastInputAtRef.current = Date.now();
          if (isLineLockedRef.current) unwrapIfLineLocked(false);
          checkOverflow();
          scheduleCommit();
        }}
        onClick={handleChipClick}
        onMouseUp={() => requestAnimationFrame(updateMiniBar)}
        onKeyUp={() => requestAnimationFrame(updateMiniBar)}
        onKeyDown={e => {
          if (e.key === "Backspace" && anchor.prefix_text) {
            const sel = window.getSelection();
            const root = editorRef.current;
            if (sel && sel.isCollapsed && root) {
              const pfx = root.querySelector('[data-prefix="1"]');
              if (pfx && ((sel.anchorNode === pfx.nextSibling && sel.anchorOffset === 0) || (sel.anchorNode === root && sel.anchorOffset <= 1))) {
                e.preventDefault();
                return;
              }
            }
          }
          if (e.key === "Escape") {
            e.preventDefault();
            e.stopPropagation();
            if (activeChip) { setActiveChip(null); return; }
            flushCommit();
            onClose();
            return;
          }
          if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
            e.preventDefault();
            e.stopPropagation();
            flushCommit();
          }
        }}
        style={{
          fontFamily: '"Times New Roman", Times, Georgia, serif',
          fontSize: `${anchor.font_size_bp * scale}px`,
          lineHeight: `${lineHeightPx}px`,
          minHeight: `${alignedHeightBp * scale}px`,
          letterSpacing: isLineLocked ? undefined : letterSpacing,
          fontWeight: anchor.font_weight === "bold" ? 700 : 400,
          fontStyle: anchor.font_style === "italic" ? "italic" : "normal",
          textIndent: !isLineLocked && anchor.first_line_indent_bp > 0.5 ? `${anchor.first_line_indent_bp * scale}px` : undefined,
          textAlign: isLineLocked ? "left" : (anchor.text_align ?? "justify"),
          textAlignLast: isLineLocked ? "left" : ((anchor.text_align ?? "justify") === "center" ? "center" : "left"),
          caretColor: "var(--brand)",
        }}
        className={cn(
          "relative m-0 size-full bg-white p-0 text-[#111] whitespace-pre-wrap break-words outline-none select-text [&_sup]:leading-none [&_sub]:leading-none",
          !isLineLocked && overflowing && "shadow-[0_4px_14px_rgba(0,0,0,0.08)]"
        )}
      />

      {/* Inline Chip Editor Card (when clicking a math / cite / ref chip) */}
      {activeChip && chipAnchor && (
        <div
          ref={chipCardRef}
          data-chip-editor=""
          onPointerDown={e => e.stopPropagation()}
          className="ui-pop-in absolute top-full left-0 z-30 mt-1.5 w-[min(25rem,calc(100vw-48px))] max-h-[calc(100vh-48px)] overflow-y-auto rounded-lg border border-border bg-popover p-3 text-xs text-foreground shadow-lg"
        >
          <div className="mb-2 flex items-center justify-between gap-2">
            <span className="font-medium">
              {activeChip.kind === "math" ? "编辑行内公式" : activeChip.kind === "cite" ? "编辑文献引文" : "编辑交叉引用"}
            </span>
            <Button type="button" size="icon" variant="ghost" className="size-6" aria-label="关闭芯片编辑" onClick={() => setActiveChip(null)}>
              <X className="size-3.5" />
            </Button>
          </div>
          {activeChip.kind === "math" && (
            <VisualMathEditor anchor={chipAnchor} disabled={!!disabled} onSave={updateChipTex} />
          )}
          {activeChip.kind === "cite" && (
            <CitationEditor anchor={chipAnchor} disabled={!!disabled} onSave={updateChipTex} />
          )}
          {activeChip.kind === "ref" && (
            <CrossRefEditor
              anchor={chipAnchor}
              disabled={!!disabled}
              onSave={({ replacement }) => updateChipTex(replacement)}
              onJumpPage={onJumpPage}
            />
          )}
        </div>
      )}
    </div>
  );
}
