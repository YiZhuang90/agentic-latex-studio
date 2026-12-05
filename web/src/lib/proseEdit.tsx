import {
  ArrowUpRight,
  Bold,
  Check,
  ChevronDown,
  Italic,
  MessageSquarePlus,
  Underline,
  X,
} from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent, type RefObject } from "react";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Textarea } from "../components/ui/textarea";
import { Tooltip, TooltipContent, TooltipTrigger } from "../components/ui/tooltip";
import type { Anchor, LabelCategory, LabelOption, ParagraphEditAnchor, PdfLineMetric, RefItem, Size } from "./contracts";
import { createTranslator, type Lang } from "./i18n";
import { headingConflict, headingLevels, type HeadingLevel } from "./shortcuts";
import { cn } from "./utils";

export interface DirectEditSavePayload {
  replacement: string;
  overrideSpan?: [number, number];
  overrideOriginal?: string;
}

export function SourceEditor({ tex, lang, working, onCancel, onConfirm }: {
  tex: string; lang: Lang; working: boolean; onCancel: () => void; onConfirm: (tex: string) => void;
}) {
  const t = createTranslator(lang);
  return <form onSubmit={event => {
    event.preventDefault();
    onConfirm(String(new FormData(event.currentTarget).get("paragraph")));
  }}>
    <div className="mb-2 text-sm font-medium">{t("原文窗口")}</div>
    <Textarea name="paragraph" aria-label={t("段落 LaTeX 源文")} defaultValue={tex}
      autoFocus rows={12} spellCheck={false} disabled={working}
      className="min-h-[260px] max-h-[50vh] w-full resize-y px-3 py-2.5 font-mono text-[13px] leading-relaxed"
      onKeyDown={event => {
        if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
          event.preventDefault();
          event.currentTarget.form?.requestSubmit();
        }
      }} />
    <div className="mt-2 flex justify-end gap-2">
      <Button type="button" variant="ghost" size="sm" className="px-3" disabled={working} onClick={onCancel}>{t("取消")}</Button>
      <Button type="submit" variant="brand" size="sm" className="px-3" disabled={working}>{t("确认")}</Button>
    </div>
  </form>;
}

/* -------------------------------------------------------------------------- */
/*  Shared Formatting Constants & Helpers                                     */
/* -------------------------------------------------------------------------- */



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

export function headingDepth(anchor?: Anchor) {
  const command = anchor && headingTarget(anchor)?.command;
  return command ? Object.values(headingCommands).indexOf(command) : anchor?.heading_level ?? 0;
}

export function headingEdit(anchor: Anchor, level: HeadingLevel): DirectEditSavePayload | undefined {
  const command = headingCommands[level];
  const current = headingTarget(anchor);
  if (current) {
    if (command === current.command) return;
    return { replacement: command ? `\\${command}${current.tex.slice(current.command.length + 1)}` : current.body,
      overrideSpan: current.span, overrideOriginal: current.tex };
  }
  if (anchor.heading_level) return;
  const phrase = anchor.phrase_tex ?? anchor.tex_snippet;
  if (!command) return;
  // Keep trailing \label{...} outside the heading braces: `Facility\label{x}` -> `\subsection{Facility}\label{x}`.
  const labels = phrase.match(/(?:\s*\\label\s*\{[^{}]*\})+\s*$/)?.[0] ?? "";
  const prose = labels ? phrase.slice(0, phrase.length - labels.length) : phrase;
  if (!prose.trim()) return;
  return { replacement: prose.replace(/\S[\s\S]*\S|\S/, text => `\\${command}{${text}}`) + labels };
}

function headingTarget(anchor: Anchor): Anchor["heading"] {
  if (anchor.heading) return anchor.heading;
  const { tex_snippet: tex, edit_span: span } = anchor;
  if (!span || !tex || Array.from(tex).length !== span[1] - span[0]) return;
  const phrase = anchor.phrase_span ?? span;
  // Mask comments without shifting source offsets.
  const source = tex.replace(/\\[^\n]|%[^\r\n]*/g, token => token.startsWith("%") ? " ".repeat(token.length) : token);
  for (const match of source.matchAll(/(?<!\\)\\(section|subsection|subsubsection)(?![a-zA-Z@])\*?\s*/g)) {
    let opening = match.index + match[0].length;
    if (source[opening] === "[") {
      const shortTitle = readBalancedBraces(source, opening, "[", "]");
      if (!shortTitle) continue;
      opening = shortTitle.end + source.slice(shortTitle.end).match(/^\s*/)![0].length;
    }
    const body = readBalancedBraces(source, opening);
    if (!body) continue;
    const start = span[0] + Array.from(tex.slice(0, match.index)).length;
    const end = start + Array.from(tex.slice(match.index, body.end)).length;
    if (phrase[0] >= end || phrase[1] <= start) continue;
    if (phrase[0] < start && source.slice(0, match.index).trim()) continue;
    if (phrase[1] > end && !/^\s*(?:\\label\s*\{[^{}]*\}\s*)*$/.test(source.slice(body.end))) continue;
    return { command: match[1] as NonNullable<Anchor["heading"]>["command"], span: [start, end],
      tex: tex.slice(match.index, body.end), body: tex.slice(opening + 1, body.end - 1) };
  }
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

type ProseNode =
  | { kind: "text"; start: number; end: number }
  | { kind: "opaque" }
  | { kind: "style"; contentStart: number; children: ProseNode[] };

function readBalancedBraces(src: string, start: number, open = "{", close = "}"): { content: string; end: number } | null {
  if (src[start] !== open) return null;
  let i = start + 1;
  let depth = 1;
  while (i < src.length && depth > 0) {
    const ch = src[i];
    if (ch === "\\") {
      i += 2;
      continue;
    }
    if (open === "[" && ch === "{") {
      const group = readBalancedBraces(src, i);
      if (!group) return null;
      i = group.end;
      continue;
    }
    if (ch === open) depth++;
    else if (ch === close) depth--;
    i++;
  }
  if (depth !== 0) return null;
  return { content: src.slice(start + 1, i - 1), end: i };
}

function parseProseNodes(src: string, allowPartial: boolean): { nodes: ProseNode[]; supported: boolean } {
  const nodes: ProseNode[] = [];
  let supported = true;
  let buf = "";
  let bufferStart = 0;
  let i = 0;

  const flush = () => {
    if (buf) {
      nodes.push({ kind: "text", start: bufferStart, end: i });
      buf = "";
    }
  };

  while (i < src.length) {
    const ch = src[i];
    if (!buf) bufferStart = i;
    if (ch === "\\") {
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
        nodes.push({ kind: "opaque" });
        i = found + 1;
        continue;
      }
      supported = false;
      buf += ch;
      i++;
      continue;
    }

    if (allowPartial && ch === "%") {
      flush();
      const newline = src.indexOf("\n", i);
      i = newline === -1 ? src.length : newline + 1;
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
          const sub = parseProseNodes(innerContent, allowPartial);
          if (!sub.supported) supported = false;
          nodes.push({ kind: "style", contentStart: i + innerStart, children: sub.nodes });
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
        nodes.push({ kind: "opaque" });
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
          nodes.push({ kind: "opaque" });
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
          nodes.push({ kind: "opaque" });
          i += citeMatch[0].length;
          continue;
        }
      }

      // Cross-ref commands \ref{...}, \eqref{...}, \pageref{...}, \autoref{...}, \cref{...}, \Cref{...}
      if (/^(?:eq|page|auto|c|C)?ref$/.test(cmdName)) {
        const refMatch = src.slice(i).match(/^\\((?:eq|page|auto|c|C)?ref)\{([^{}]+)\}/);
        if (refMatch) {
          flush();
          nodes.push({ kind: "opaque" });
          i += refMatch[0].length;
          continue;
        }
      }

      // Inline formatting commands
      if (/^(textbf|emph|textit|underline|sout|hl|note)$/.test(cmdName)) {
        const arg = readBalancedBraces(src, afterCmd);
        if (arg) {
          flush();
          const sub = parseProseNodes(arg.content, allowPartial);
          if (!sub.supported) supported = false;
          nodes.push({ kind: "style", contentStart: afterCmd + 1, children: sub.nodes });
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
          const sub = parseProseNodes(bodyArg.content, allowPartial);
          if (!sub.supported) supported = false;
          nodes.push({ kind: "style", contentStart: colorArg.end + Number(cmdName === "textcolor"), children: sub.nodes });
          i = bodyArg.end;
          continue;
        }
      }

      if (/^(aff|author|affil|affiliation|corresp|email|address|orcid|thanks|and|fnref|label)$/.test(cmdName)) {
        flush();
        const arg = readBalancedBraces(src, afterCmd);
        const end = arg?.end ?? afterCmd;
        nodes.push({ kind: "opaque" });
        i = end;
        continue;
      }

      // Isolate opaque macros so neighboring prose can still align with the PDF.
      supported = false;
      if (allowPartial) {
        flush();
        let end = afterCmd;
        for (;;) {
          const argStart = end + (src.slice(end).match(/^[ \t]*/)?.[0].length ?? 0);
          const arg = readBalancedBraces(src, argStart);
          const optional = src.slice(argStart).match(/^\[[^\]\n]*\]/);
          if (!arg && !optional) break;
          end = arg?.end ?? argStart + optional![0].length;
        }
        i = end;
      } else {
        buf += cmdMatch[0];
        i = afterCmd;
      }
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
  return { nodes, supported };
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

export const TURBO_SETTLE_DPI = 144;
const TURBO_DPI_BUCKETS = [TURBO_SETTLE_DPI, 216, 288, 360, 432, 504, 576];

export function turboDisplayDpi(pageWidthPx: number, pageSizeBp: [number, number], dpr: number): number {
  const [widthBp, heightBp] = pageSizeBp;
  if (![pageWidthPx, widthBp, heightBp, dpr].every(value => Number.isFinite(value) && value > 0)) {
    return TURBO_SETTLE_DPI;
  }
  const raw = Math.round(pageWidthPx * dpr * 72 / Math.max(1, widthBp));
  const maxByPixels = Math.floor(72 * Math.sqrt(16_000_000 / Math.max(1, widthBp * heightBp)));
  const ceiling = Math.max(TURBO_SETTLE_DPI, Math.min(576, maxByPixels));
  return Math.min(ceiling, TURBO_DPI_BUCKETS.find(dpi => dpi >= raw) ?? ceiling);
}

export type PdfCaret = { lineIdx: number; charIdx: number };
export type StageAEdit = { type: "insert"; text: string } | { type: "backspace" } | { type: "delete" } | { type: "paragraph" };
export type TurboCursor = { offset: number; start: number; end: number };

function texGlyphs(text: string) {
  return [...text.matchAll(/\\(?:text(?:backslash|asciitilde|asciicircum)\{\}|[$&%#_{}]|,|S(?![A-Za-z]))|---|--|``|''|\r\n|[\s\S]/gu)];
}

function plainTurboRuns(tex: string, includeStyles = false, allowPartial = false) {
  const parsed = parseProseNodes(tex, allowPartial);
  const collect = (nodes: ProseNode[], base: number): { start: number; end: number; glyphs: ReturnType<typeof texGlyphs> }[] =>
    nodes.flatMap(node => {
      if (node.kind === "style" && includeStyles) return collect(node.children, base + node.contentStart);
      if (node.kind !== "text") return [];
      const start = base + node.start;
      const end = base + node.end;
      const text = tex.slice(start, end);
      const runs = [];
      let from = start;
      for (const separator of text.matchAll(/\r?\n(?:[ \t]*\r?\n)+|$/g)) {
        const to = start + separator.index;
        if (from < to) {
          const glyphs = texGlyphs(tex.slice(from, to));
          if (!glyphs.some(g => /^[%$&#_^{}\\]$/.test(g[0]))) runs.push({ start: from, end: to, glyphs });
        }
        from = to + separator[0].length;
      }
      return runs;
    });
  return parsed.supported || allowPartial ? collect(parsed.nodes, 0) : [];
}

export function turboProseDelta(tex: string, cursor: TurboCursor, action: StageAEdit, lineEnding = "\n", paragraphTail?: string) {
  const { offset, start, end } = cursor;
  if (action.type === "paragraph") {
    const scoped = paragraphTail !== undefined;
    if (scoped && !/^[^\s{}\\]?[\s}]*$/u.test(tex.slice(offset))) return undefined;
    // A blank line inside a TeX group (such as \textbf{...}) can end its argument.
    const braces = tex.slice(0, offset).match(/\\[\s\S]|%[^\r\n]*|[{}]/g) ?? [];
    if (!scoped && braces.reduce((depth, ch) => depth + Number(ch === "{") - Number(ch === "}"), 0) !== 0) return undefined;
    const left = scoped ? tex.length + paragraphTail.length : offset;
    const next = (tex + (paragraphTail ?? "")).slice(0, left) + lineEnding + lineEnding + (scoped ? "" : tex.slice(left));
    const at = left + 2 * lineEnding.length;
    return { tex: next, cursor: turboCursorAt(next, at) ?? { offset: at, start: at, end: at } };
  }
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
  const run = plainTurboRuns(tex, true, true).find(node => node.start <= offset && offset <= node.end);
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

export function matchTurboProse(tex: string, lines: PdfLineMetric[], prefix = "", exactParagraph = false, includeStyles = false, allowPartial = false) {
  const sourceRuns = plainTurboRuns(tex, includeStyles, allowPartial).map(node => ({
    ...glyphProjection(node.glyphs.map(g => ({
      text: TURBO_UNESCAPES.get(g[0]) ?? ({ "---": "—", "--": "–", "``": "“", "''": "”", "~": " ", "\\,": " ", "\\S": "§" } as Record<string, string>)[g[0]] ?? g[0],
      start: node.start + g.index, end: node.start + g.index + g[0].length,
    }))),
    start: node.start, end: node.end,
  }));
  let partial: { caret: PdfCaret; cursor: TurboCursor }[] = [];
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
      const append = (sourceIndex: number, index: number, length: number) => {
        for (let i = 0; i <= length; i++) {
          for (const edge of ["ends", "starts"] as const) {
            if ((i === 0 && edge === "ends") || (i === length && edge === "starts")) continue;
            const caret = pdf[edge][index + i];
            const offset = run[edge][sourceIndex + i];
            if (caret && offset !== undefined) matches.push({ caret, cursor: { offset, start: run.start, end: run.end } });
          }
        }
        after = index + length;
      };
      const needle = run.text.trim();
      if (!needle) continue;
      const index = pdf.text.indexOf(needle, after);
      if (index >= 0 && pdf.text.indexOf(needle, index + 1) < 0 &&
          (!exactParagraph || ((!pdf.text.slice(0, index).trim() || run.start !== 0) &&
            (!pdf.text.slice(index + needle.length).trim() || run.end !== tex.length)))) {
        append(run.text.indexOf(needle), index, needle.length);
        continue;
      }
      complete = false;
      if (!allowPartial) break;
      // A clipped or differently rendered line can still have an unambiguous word.
      for (const word of run.text.matchAll(/[\p{L}\p{N}]{3,}/gu)) {
        const token = word[0];
        const pattern = new RegExp("(?<![\\p{L}\\p{N}])" + token + "(?![\\p{L}\\p{N}])", "gu");
        const hits = [...pdf.text.matchAll(pattern)];
        if (hits.length !== 1 || hits[0].index < after) continue;
        if (sourceRuns.reduce((count, source) => count + [...source.text.matchAll(pattern)].length, 0) !== 1) continue;
        append(word.index, hits[0].index, token.length);
      }
    }
    if (complete && matches.length) return matches;
    if (allowPartial && matches.length > partial.length) partial = matches;
  }
  return partial;
}

let chipIdSeq = 0;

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
  onHeading,
  onTypeReplace,
  onAnnotate,
  onDismiss,
}: {
  anchor?: Anchor;
  disabled: boolean;
  lang?: Lang;
  onSave: (payload: DirectEditSavePayload) => void;
  onHeading: (level: HeadingLevel) => void;
  onTypeReplace?: (char: string) => void;
  onAnnotate: () => void;
  onDismiss: () => void;
}) {
  const styleCtx = anchor?.style_context;
  const formattingDisabled = disabled || !anchor;
  const t = createTranslator(lang);
  const depth = headingDepth(anchor);
  const [headingOpen, setHeadingOpen] = useState(false);
  const headingTrigger = useRef<HTMLButtonElement>(null);
  const headingMenu = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (headingOpen) {
      const menu = headingMenu.current;
      (menu?.querySelector<HTMLButtonElement>('[aria-checked="true"]:enabled') ??
        menu?.querySelector<HTMLButtonElement>("button:enabled"))?.focus({ preventScroll: true });
    }
  }, [headingOpen]);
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
        if (headingOpen) {
          setHeadingOpen(false);
          headingTrigger.current?.focus({ preventScroll: true });
        } else onDismiss();
        return;
      }
      if (headingOpen || (e.key === " " && activeEl?.matches("button"))) return;
      if ((e.key === "Backspace" || e.key === "Delete") && !formattingDisabled) {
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
  }, [anchor, disabled, formattingDisabled, headingOpen, onDismiss, onSave, onTypeReplace]);

  function applyAndSave(action: FormatAction) {
    if (formattingDisabled) return;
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
  ] as const;

  return (
    <><div
      role="toolbar"
      aria-label={lang === "en" ? "Text formatting" : "文本样式"}
      className="flex flex-wrap items-center gap-1"
    >
      <div className="inline-flex items-center gap-0.5">
        {fmtButtons.map(([act, label, active, Icon]) => (
          <Tooltip key={act}>
            <TooltipTrigger asChild>
              <button
                type="button"
                aria-label={label}
                aria-pressed={active}
                disabled={formattingDisabled}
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
      <button ref={headingTrigger} type="button" disabled={formattingDisabled} aria-haspopup="menu"
        aria-expanded={headingOpen} title={t("标题级别")}
        className={cn(styleBtnCls(false), "w-auto gap-1 px-1.5", depth > 0 && "bg-emerald-500/15 font-medium text-emerald-700 dark:text-emerald-300")}
        onClick={() => setHeadingOpen(open => !open)}
        onKeyDown={event => { if (event.key === "ArrowDown") { event.preventDefault(); setHeadingOpen(true); } }}>
        {depth ? `H${depth}` : t("正文")}<ChevronDown className="size-3" aria-hidden />
      </button>
      <span aria-hidden className="mx-0.5 h-3.5 w-px bg-border/80" />
      <SendToAiButton lang={lang} disabled={disabled} onClick={onAnnotate} />
    </div>
    {headingOpen && <div ref={headingMenu} role="menu" aria-label={t("标题级别")}
      className="mt-1 grid max-w-full gap-0.5 border-t border-border pt-1"
      onKeyDown={event => {
        if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
        const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>("button:enabled"));
        const index = items.indexOf(event.target as HTMLButtonElement);
        const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 :
          (index + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
        event.preventDefault();
        items[next]?.focus({ preventScroll: true });
      }}>
      {headingLevels.map((level, index) => {
        const conflict = headingConflict(level, anchor?.preceding_heading_level);
        const title = [t("正文"), t("H1 · 一级标题", "H1 · Heading 1"), t("H2 · 二级标题", "H2 · Heading 2"),
          t("H3 · 三级标题", "H3 · Heading 3")][index];
        return <button key={level} type="button" role="menuitemradio" aria-label={title} aria-checked={index === depth}
          disabled={formattingDisabled || !!conflict} title={conflict ? t(conflict) : undefined}
          onClick={() => { setHeadingOpen(false); headingTrigger.current?.focus({ preventScroll: true }); onHeading(level); }}
          className="grid grid-cols-[0.875rem_1fr_auto] items-center gap-x-2 rounded px-1.5 py-1 text-left text-xs enabled:hover:bg-accent focus-visible:bg-accent disabled:text-muted-foreground">
          {index === depth ? <Check className="size-3.5 text-brand" aria-hidden /> : <span />}
          <span>{title}</span><kbd className="text-[10px] text-muted-foreground">Ctrl+Alt+{index}</kbd>
          {conflict && <span className="col-start-2 col-span-2 text-[10px]">{t(conflict)}</span>}
        </button>;
      })}
    </div>}</>
  );
}

export function SendToAiButton({ lang, disabled, onClick }: {
  lang: Lang; disabled: boolean; onClick: () => void;
}) {
  return <Button type="button" size="sm" variant="ghost" disabled={disabled} onClick={onClick}
    className="h-7 gap-1 px-1.5 text-xs text-brand">
    <MessageSquarePlus className="size-3.5" />{createTranslator(lang)("发给 AI")}
  </Button>;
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

const STAGE_A_NAV_KEYS = new Set(["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"]);
const ECHO_CM = '"KaTeX_Main", "Computer Modern", serif';
const ECHO_TIMES = '"Times New Roman", Times, Georgia, serif';
const ECHO_SANS = 'Arial, Helvetica, "Liberation Sans", sans-serif';
const ECHO_PENDING_MS = 450;
const CARET_SOLID_MS = 550;
const CARET_GLIDE = "transform 60ms cubic-bezier(0.22, 1, 0.36, 1)";
let echoMeasure: CanvasRenderingContext2D | null | undefined;

if (typeof document !== "undefined") {
  for (const style of ["normal 400", "normal 700", "italic 400", "italic 700"]) {
    void document.fonts.load(`${style} 12px KaTeX_Main`).catch(() => {});
  }
}

function measureEcho(text: string, font: string) {
  if (echoMeasure === undefined) echoMeasure = document.createElement("canvas").getContext("2d");
  if (!echoMeasure) return NaN;
  echoMeasure.font = font;
  return echoMeasure.measureText(text).width;
}

type EchoTypeface = { font: string; scale: number; size: number };

/** Match the echo face and scale to the line's real ink advances. */
function echoTypeface(anchor: ParagraphEditAnchor, line: PdfLineMetric | undefined): EchoTypeface {
  const size = anchor.font_size_bp;
  const style = `${anchor.font_style === "italic" ? "italic " : ""}${anchor.font_weight === "bold" ? 700 : 400} ${size}px`;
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
  let font = `${style} ${ECHO_CM}`;
  let scale = 1;
  let bestError = Infinity;
  if (ink) {
    for (const family of [ECHO_CM, ECHO_TIMES, ECHO_SANS]) {
      const candidate = `${style} ${family}`;
      const measured = measureEcho(ink, candidate);
      if (!(measured > 0)) continue;
      const ratio = width / measured;
      const error = Math.abs(Math.log(ratio));
      if (error < bestError) {
        bestError = error;
        font = candidate;
        scale = Math.min(1.25, Math.max(0.8, ratio));
      }
    }
  }
  return { font, size, scale };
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
        typed.push({ x, width, text: char, pending: n > painted && now - at >= ECHO_PENDING_MS });
        x += width;
      }
    } else if (action.type === "backspace") {
      const last = typed.pop();
      if (last) x = last.x;
      else if (left > minChar) x = edge(--left);
    } else if (action.type === "delete") right = Math.min(chars.length, right + 1);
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

export interface ProseEditorControls {
  move: (x: number, y: number) => boolean;
  caret: () => { x_bp: number; y_bp: number; pdfCaret: PdfCaret } | undefined;
}

export function medianProseHeight(lines: PdfLineMetric[], fallback: number) {
  const heights = lines.flatMap(line => {
    const [top, bottom] = line.text_band_bp ?? [line.y0_bp, line.y1_bp];
    const height = bottom - top;
    return (line.text_band_bp || /\p{L}{2,}/u.test(line.text)) && height > 0 && height <= 1.5 * fallback ? [height] : [];
  }).sort((a, b) => a - b);
  const middle = Math.floor(heights.length / 2);
  return heights.length ? (heights[middle] + heights[Math.floor((heights.length - 1) / 2)]) / 2 : fallback;
}

export function pdfCaretX(line: PdfLineMetric, charIdx: number): number {
  const length = Array.from(line.text).length;
  const xs = line.char_xs_bp;
  if (charIdx >= length) return Math.max(line.x1_bp, xs?.[charIdx] ?? line.x1_bp,
    line.char_rights_bp?.[length - 1] ?? line.x1_bp);
  const index = Math.max(0, charIdx);
  const x = xs?.length ? xs[Math.min(xs.length - 1, index)] : line.x0_bp + index / length * line.width_bp;
  return Math.max(x, line.char_rights_bp?.[index - 1] ?? x);
}

export function InstantProseEditor({
  anchor, pageSize, pageWidthPx, onClose, onContextMenu, turboCaret, turboPainted,
  turboGeometry, deactivated, onStageAEdit, onStageASettle, onStageAMove, controls,
}: {
  anchor: ParagraphEditAnchor;
  pageSize: Size;
  pageWidthPx: number;
  onClose: () => void;
  onContextMenu: (event: ReactMouseEvent<HTMLElement>, caretBp: { x_bp: number; y_bp: number }) => void;
  turboCaret?: PdfCaret;
  /** Ordinal of the latest edit shown in a painted Turbo frame. */
  turboPainted?: number;
  /** Ordinal of the latest edit included in anchor.pdf_lines and turboCaret. */
  turboGeometry?: number;
  deactivated?: boolean;
  /** Returns an edit ordinal to echo, or true when handled without an echo. */
  onStageAEdit: (action: StageAEdit, caret: PdfCaret) => number | true;
  onStageASettle: () => void;
  onStageAMove: (caret: PdfCaret) => void;
  controls: RefObject<ProseEditorControls | null>;
}) {
  const pdfLines = anchor.pdf_lines ?? [];
  const caretHeightBp = useMemo(() => anchor.median_line_h_bp ??
    medianProseHeight(pdfLines, anchor.font_size_bp * 1.08), [pdfLines, anchor.median_line_h_bp, anchor.font_size_bp]);
  const prefixLen = Array.from(anchor.prefix_text ?? "").length;
  const lineLength = (li: number) => Array.from(pdfLines[li]?.text ?? "").length;
  const minCharForLine = (li: number) => (li === 0 && prefixLen > 0 ? Math.min(prefixLen, lineLength(0)) : 0);
  const initLineIdx = Math.max(0, Math.min(pdfLines.length - 1, anchor.clicked_line_index ?? 0));
  const initCharIdx = Math.max(minCharForLine(initLineIdx), Math.min(lineLength(initLineIdx), anchor.clicked_char_in_line ?? 0));
  const stageAInputRef = useRef<HTMLInputElement>(null);
  const [focused, setFocused] = useState(true);
  const goalXRef = useRef<number | null>(null);
  const composingRef = useRef(false);
  const committedImeRef = useRef("");
  const [placement, setPlacement] = useState({ caret: { lineIdx: initLineIdx, charIdx: initCharIdx }, turboCaret, glide: false });
  // Apply a confirmed caret in the same commit as the new canvas, before React runs any effects.
  if (placement.turboCaret !== turboCaret) setPlacement({ caret: turboCaret ?? placement.caret, turboCaret, glide: false });
  const stageACaret = placement.caret;
  const [caretActive, setCaretActive] = useState(true);
  const caretTimer = useRef<number | undefined>(undefined);
  const holdCaretSolid = useCallback(() => {
    window.clearTimeout(caretTimer.current);
    setCaretActive(true);
    caretTimer.current = window.setTimeout(() => setCaretActive(false), CARET_SOLID_MS);
  }, []);
  useLayoutEffect(() => {
    holdCaretSolid();
    return () => window.clearTimeout(caretTimer.current);
  }, [holdCaretSolid, turboCaret]);
  // Handlers read the caret through this ref so replayed keys see each other's moves.
  const caretRef = useRef(stageACaret);
  const placeCaret = (caret: PdfCaret) => {
    holdCaretSolid();
    caretRef.current = caret;
    setPlacement({ caret, turboCaret, glide: true });
  };
  const moveCaret = (caret: PdfCaret) => {
    placeCaret(caret);
    onStageAMove(caret);
  };
  useLayoutEffect(() => { caretRef.current = stageACaret; }, [stageACaret]);
  useLayoutEffect(() => { stageAInputRef.current?.focus({ preventScroll: true }); }, []);

  // Optimistic echo: Stage A edits that Turbo accepted but whose frame (painted) or line
  // geometry (geometry) has not reached the page yet. Ordinals come from onStageAEdit.
  const [echoOps, setEchoOps] = useState<EchoOp[]>([]);
  const [echoNow, setEchoNow] = useState(0);
  const pendingInputRef = useRef<({ key: string } | { point: [number, number] } | { action: StageAEdit })[]>([]);
  const painted = turboPainted ?? 0;
  const geometry = turboGeometry ?? 0;
  const liveEchoOps = useMemo(() => echoOps.filter(op => op.n > geometry), [echoOps, geometry]);
  const echoPending = liveEchoOps.length > 0;
  const paragraphPending = liveEchoOps.some(op => op.action.type === "paragraph");
  useEffect(() => {
    if (echoOps.length !== liveEchoOps.length) setEchoOps(liveEchoOps);
  }, [echoOps, liveEchoOps]);
  const echoDeadline = (liveEchoOps.at(-1)?.at ?? 0) + 1200;
  useEffect(() => {
    if (!focused || !echoPending || echoNow >= echoDeadline) return;
    const next = liveEchoOps.find(op => op.n > painted && op.at + ECHO_PENDING_MS > echoNow);
    const due = next ? next.at + ECHO_PENDING_MS : echoDeadline;
    const timer = window.setTimeout(() => setEchoNow(performance.now()), Math.max(1, due - performance.now()));
    return () => window.clearTimeout(timer);
  }, [focused, echoPending, echoDeadline, echoNow, liveEchoOps, painted]);
  const echoLine = pdfLines[stageACaret.lineIdx];
  const echoFontLoaded = document.fonts.check(`${anchor.font_style ?? "normal"} ${anchor.font_weight ?? "normal"} 12px KaTeX_Main`);
  const echoFace = useMemo(() => echoTypeface(anchor, echoLine),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [echoLine, anchor.font_size_bp, anchor.font_style, anchor.font_weight, echoFontLoaded]);
  const scale = pageWidthPx / Math.max(1, pageSize[0]);
  // Snap when a new raster and its glyph geometry arrive together.
  const glideRef = useRef({ scale, placed: false });
  const caretGlides = glideRef.current.placed && glideRef.current.scale === scale && (echoPending || placement.glide);
  useEffect(() => { glideRef.current = { scale, placed: !deactivated }; });
  const [x0, y0, x1, y1] = anchor.paragraph_box_bp;
  function getLineCharX(li: number, ci: number): number {
    const line = pdfLines[li];
    return line ? pdfCaretX(line, ci) : x0;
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
      onStageASettle();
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
    holdCaretSolid();
    const handled = onStageAEdit(action, caretRef.current);
    if (typeof handled === "number") {
      const at = performance.now();
      setEchoOps(ops => [...ops, { n: handled, action, at }]);
    }
    return typeof handled === "number";
  }

  // Replay keys that arrived while the echo was still a guess, in their original order.
  useEffect(() => {
    if (echoPending) return;
    const queue = pendingInputRef.current;
    let echoed = false;
    while (queue.length) {
      const input = queue[0];
      if (!("action" in input) || input.action.type === "paragraph") {
        if (echoed) {
          onStageASettle();
          break;
        }
      }
      if (!("action" in input)) {
        queue.shift();
        if ("key" in input) moveCaret(nextCaret(caretRef.current, input.key));
        else placePoint(...input.point);
      } else {
        queue.shift();
        echoed = editStageA(input.action) || echoed;
        if (echoed && input.action.type === "paragraph") break;
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
    if (deactivated && !echoed && !queue.length) onClose();
  }, [echoPending, deactivated]);

  function handleEdit(action: StageAEdit) {
    if (pendingInputRef.current.length || paragraphPending || (action.type === "paragraph" && echoPending)) {
      pendingInputRef.current.push({ action });
      if (!paragraphPending) onStageASettle();
    }
    else editStageA(action);
  }

  useLayoutEffect(() => {
    if (deactivated) {
      controls.current = null;
      return;
    }
    controls.current = {
      caret: () => {
        const pdfCaret = caretRef.current;
        const line = pdfLines[pdfCaret.lineIdx];
        return line && { pdfCaret, x_bp: getLineCharX(pdfCaret.lineIdx, pdfCaret.charIdx),
          y_bp: (line.y0_bp + line.y1_bp) / 2 };
      },
      move: (x, y) => {
        if (x < x0 - 5 || x > x1 + 36 || y < y0 || y > y1) return false;
        if (echoPending || pendingInputRef.current.length) {
          pendingInputRef.current.push({ point: [x, y] });
          onStageASettle();
        } else placePoint(x, y);
        stageAInputRef.current?.focus({ preventScroll: true });
        return true;
      },
    };
    return () => { controls.current = null; };
  });

  const line = pdfLines[stageACaret.lineIdx] ?? pdfLines[0];
  if (!line || deactivated) return null;
  const showEcho = focused && echoPending && echoNow < echoDeadline && !paragraphPending;
  const echo = layoutEcho(showEcho ? liveEchoOps : [], painted, echoLine, stageACaret,
    getLineCharX(stageACaret.lineIdx, stageACaret.charIdx), minCharForLine(stageACaret.lineIdx), echoFace, echoNow);
  const caretX = echo.caretX;
  const echoTop = Math.min(line.y0_bp, line.baseline_y_bp - anchor.font_size_bp * 0.92);
  const echoHeight = Math.max(line.y1_bp, line.baseline_y_bp + anchor.font_size_bp * 0.3) - echoTop;
  const band = line.text_band_bp;
  const caretCenterY = band ? (band[0] + band[1]) / 2 : line.baseline_y_bp - caretHeightBp * 0.28;
  const caretTopBp = caretCenterY - caretHeightBp / 2;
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
        data-caret-solid={caretActive || echoPending ? "true" : undefined}
        data-stage-a-char={echo.charIdx}
        style={{
          height: `${caretHeightBp * scale}px`,
          transform: `translate3d(${caretX * scale}px, ${caretTopBp * scale}px, 0)`,
          transition: caretGlides ? CARET_GLIDE : "none",
        }}
        className="pdf-caret pointer-events-none absolute top-0 left-0 w-[2px] rounded-full bg-brand shadow-[0_0_4px_rgba(5,150,105,0.3)]"
      >{showEcho && <span key={liveEchoOps.at(-1)?.n} className="pdf-caret-ripple" />}</div>
      <input
        ref={stageAInputRef}
        type="text"
        aria-label="原位光标输入"
        data-pdf-control=""
        data-inplace-editor=""
        data-stage-a-caret=""
        value=""
        readOnly={false}
        onFocus={() => {
          if (!focused) {
            setFocused(true);
            setEchoNow(performance.now());
          }
        }}
        onBlur={() => setFocused(false)}
        onChange={e => {
          const val = e.target.value;
          const input = e.nativeEvent as InputEvent;
          if (val && val === committedImeRef.current) {
            committedImeRef.current = "";
            return;
          }
          if (val && !composingRef.current && !input.isComposing && input.inputType !== "insertCompositionText") {
            handleEdit({ type: "insert", text: val });
          }
        }}
        onCompositionStart={() => {
          committedImeRef.current = "";
          composingRef.current = true;
        }}
        onCompositionEnd={e => {
          const committed = e.data;
          composingRef.current = false;
          committedImeRef.current = committed;
          e.currentTarget.value = "";
          if (committed) handleEdit({ type: "insert", text: committed });
        }}
        onPaste={e => {
          e.preventDefault();
          const text = e.clipboardData?.getData("text/plain") ?? "";
          if (text) handleEdit({ type: "insert", text });
        }}
        onContextMenu={e => {
          e.preventDefault();
          e.stopPropagation();
          onContextMenu(e, { x_bp: caretX, y_bp: caretCenterY });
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
          if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
            e.preventDefault();
            e.stopPropagation();
            handleEdit({ type: "paragraph" });
            return;
          }
          if (e.key === "Backspace") {
            e.preventDefault();
            handleEdit({ type: "backspace" });
            return;
          }
          if (e.key === "Delete") {
            e.preventDefault();
            handleEdit({ type: "delete" });
            return;
          }
          if (Array.from(e.key).length === 1 && !e.ctrlKey && !e.metaKey && (!e.altKey || e.getModifierState("AltGraph"))) {
            e.preventDefault();
            handleEdit({ type: "insert", text: e.key });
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
