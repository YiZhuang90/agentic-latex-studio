import {
  ArrowUpRight,
  Bold,
  Check,
  Italic,
  Plus,
  RemoveFormatting,
  Strikethrough,
  Trash2,
  Underline,
  X,
} from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent } from "react";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Textarea } from "../components/ui/textarea";
import type { Anchor, CiteOption, LabelCategory, LabelOption, ParagraphEditAnchor, PdfLineMetric, RefItem, Size } from "./contracts";
import { CitationEditor, renderMathPreviewHtml, VisualMathEditor } from "./mathEdit";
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
  { name: "", label: "默认颜色", hex: "" },
  { name: "red", label: "红色", hex: "#ef4444" },
  { name: "blue", label: "蓝色", hex: "#3b82f6" },
  { name: "teal", label: "青绿", hex: "#10b981" },
  { name: "orange", label: "橙色", hex: "#f97316" },
  { name: "purple", label: "紫色", hex: "#a855f7" },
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
  | { kind: "text"; text: string }
  | { kind: "math"; raw: string; open: string; close: string; inner: string }
  | { kind: "cite"; raw: string; cmd: string; opts: string; keys: string[] }
  | { kind: "ref"; raw: string; cmd: string; key: string }
  | { kind: "style"; style: "bold" | "italic" | "underline" | "strike" | "color" | "note"; cmd: string; color?: string; children: ProseNode[] };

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

function parseProseNodes(src: string): { nodes: ProseNode[]; supported: boolean; hasChips: boolean } {
  const nodes: ProseNode[] = [];
  let supported = true;
  let hasChips = false;
  let buf = "";
  let i = 0;

  const flush = () => {
    if (buf) {
      nodes.push({ kind: "text", text: buf });
      buf = "";
    }
  };

  while (i < src.length) {
    const ch = src[i];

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
          const sub = parseProseNodes(innerContent);
          if (!sub.supported) supported = false;
          if (sub.hasChips) hasChips = true;
          nodes.push({ kind: "style", style: "color", cmd: "color", color: m[1].trim(), children: sub.nodes });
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
      if (cmdName === "textbf" || cmdName === "emph" || cmdName === "textit" || cmdName === "underline" || cmdName === "sout") {
        const arg = readBalancedBraces(src, afterCmd);
        if (arg) {
          flush();
          const sub = parseProseNodes(arg.content);
          if (!sub.supported) supported = false;
          if (sub.hasChips) hasChips = true;
          const style = cmdName === "textbf" ? "bold"
            : cmdName === "underline" ? "underline"
            : cmdName === "sout" ? "strike"
            : "italic";
          nodes.push({ kind: "style", style, cmd: cmdName, children: sub.nodes });
          i = arg.end;
          continue;
        }
      }

      if (cmdName === "note") {
        const bodyArg = readBalancedBraces(src, afterCmd);
        if (bodyArg) {
          flush();
          const sub = parseProseNodes(bodyArg.content);
          if (!sub.supported) supported = false;
          if (sub.hasChips) hasChips = true;
          nodes.push({ kind: "style", style: "note", cmd: "note", children: sub.nodes });
          i = bodyArg.end;
          continue;
        }
      }

      if (cmdName === "textcolor") {
        const colorArg = readBalancedBraces(src, afterCmd);
        const bodyArg = colorArg ? readBalancedBraces(src, colorArg.end) : null;
        if (colorArg && bodyArg) {
          flush();
          const sub = parseProseNodes(bodyArg.content);
          if (!sub.supported) supported = false;
          if (sub.hasChips) hasChips = true;
          nodes.push({ kind: "style", style: "color", cmd: "textcolor", color: colorArg.content.trim(), children: sub.nodes });
          i = bodyArg.end;
          continue;
        }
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

const EMPTY_MACROS: Record<string, string> = Object.freeze({});
const EMPTY_CITES: CiteOption[] = [];
const EMPTY_LABELS: LabelOption[] = [];
let chipIdSeq = 0;

function createChipElement(
  doc: Document,
  node: Extract<ProseNode, { kind: "math" | "cite" | "ref" }>,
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

  if (node.kind === "math") {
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
    } else if (node.kind === "math" || node.kind === "cite" || node.kind === "ref") {
      container.appendChild(createChipElement(doc, node, macros, citeMap, labelMap, inlinePaper));
    } else if (node.kind === "style") {
      let el: HTMLElement;
      if (node.style === "bold") {
        el = doc.createElement("strong");
        el.dataset.texCmd = "textbf";
      } else if (node.style === "italic") {
        el = doc.createElement("em");
        el.dataset.texCmd = node.cmd || "emph";
      } else if (node.style === "underline") {
        el = doc.createElement("u");
        el.dataset.texCmd = "underline";
      } else if (node.style === "strike") {
        el = doc.createElement("s");
        el.dataset.texCmd = "sout";
      } else if (node.style === "note") {
        el = doc.createElement("span");
        el.dataset.texNote = "1";
        el.style.color = "#dc2626";
        el.className = "before:content-['['] after:content-[']']";
      } else {
        el = doc.createElement("span");
        el.dataset.texColor = node.color ?? "";
        const css = colorCss(node.color ?? "");
        if (css) el.style.color = css;
      }
      appendProseNodesToDom(el, node.children, macros, citeMap, labelMap, inlinePaper);
      container.appendChild(el);
    }
  }
}

function serializeChildNodes(parent: Node): string {
  if (parent instanceof HTMLElement && Array.from(parent.children).some(c => c instanceof HTMLElement && c.dataset.pdfLine !== undefined)) {
    const clone = parent.cloneNode(true) as HTMLElement;
    unwrapPdfLineContainers(clone);
    return serializeChildNodes(clone);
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
      parts.push(text);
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
      parts.push("\n");
      continue;
    }

    const inner = serializeChildNodes(el);
    if (el.dataset.pdfLine !== undefined) {
      parts.push(inner);
      if (el.dataset.joinSpace === "1" && idx < children.length - 1) parts.push(" ");
      continue;
    }
    if (tag === "DIV" || tag === "P") {
      if (parts.length > 0 && !parts[parts.length - 1].endsWith("\n")) parts.push("\n");
      parts.push(inner);
      continue;
    }
    if (!inner) continue;

    if (el.dataset.texNote === "1") {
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
      parts.push(`\\textcolor{${el.dataset.texColor}}{${inner}}`);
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

function wrapTexRange(text: string, start: number, end: number, open: string, close: string): { next: string; newStart: number; newEnd: number } {
  const selected = text.slice(start, end);
  if (selected.startsWith(open) && selected.endsWith(close) && selected.length >= open.length + close.length) {
    const inner = selected.slice(open.length, selected.length - close.length);
    return {
      next: text.slice(0, start) + inner + text.slice(end),
      newStart: start,
      newEnd: start + inner.length,
    };
  }
  if (text.slice(Math.max(0, start - open.length), start) === open && text.slice(end, end + close.length) === close) {
    return {
      next: text.slice(0, start - open.length) + selected + text.slice(end + close.length),
      newStart: start - open.length,
      newEnd: end - open.length,
    };
  }
  return {
    next: text.slice(0, start) + open + selected + close + text.slice(end),
    newStart: start + open.length,
    newEnd: end + open.length,
  };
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

/* -------------------------------------------------------------------------- */
/*  MixedProseEditor Component                                                */
/* -------------------------------------------------------------------------- */

interface ActiveChipState {
  kind: "math" | "cite" | "ref";
  chipId: string;
  tex: string;
}

export function MixedProseEditor({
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
  const originSnippet = anchor.phrase_tex ?? anchor.tex_snippet ?? "";
  const styleCtx = anchor.style_context;
  const macros = anchor.math_macros ?? EMPTY_MACROS;
  const availableCites = anchor.available_cites ?? EMPTY_CITES;
  const availableLabels = anchor.available_labels ?? EMPTY_LABELS;
  const citeMap = useMemo(() => new Map(availableCites.map(c => [c.key, c])), [availableCites]);
  const labelMap = useMemo(() => new Map(availableLabels.map(l => [l.key, l])), [availableLabels]);

  const initialStyle: PhraseStyle = useMemo(() => ({
    bold: !!styleCtx?.bold,
    italic: !!styleCtx?.italic,
    underline: !!styleCtx?.underline,
    strike: !!styleCtx?.strike,
    color: styleCtx?.color ?? "",
  }), [styleCtx]);

  const hasOuterStyle = !!(
    styleCtx && (styleCtx.bold || styleCtx.italic || styleCtx.underline || styleCtx.strike || styleCtx.color)
  );

  const initialParsed = useMemo(() => parseProseNodes(originSnippet), [originSnippet]);

  const [mode, setMode] = useState<"visual" | "tex">(initialParsed.supported ? "visual" : "tex");
  const [texDraft, setTexDraft] = useState(originSnippet);
  const [phraseStyle, setPhraseStyle] = useState<PhraseStyle>(initialStyle);
  const [activeChip, setActiveChip] = useState<ActiveChipState | null>(null);
  const [refChipSearch, setRefChipSearch] = useState("");
  const [refChipCat, setRefChipCat] = useState<"all" | LabelCategory>("all");
  const [insertRefOpen, setInsertRefOpen] = useState(false);
  const [insertRefTab, setInsertRefTab] = useState<"cite" | "ref">(() => (availableCites.length > 0 ? "cite" : "ref"));
  const [insertCiteCmd, setInsertCiteCmd] = useState<"citep" | "citet">("citep");
  const [insertCiteKeys, setInsertCiteKeys] = useState<string[]>([]);
  const [insertRefSearch, setInsertRefSearch] = useState("");
  const [insertRefCat, setInsertRefCat] = useState<"all" | LabelCategory>("all");
  const [insertAutoPrefix, setInsertAutoPrefix] = useState(true);
  const [domVersion, setDomVersion] = useState(0);

  const editorRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const domSeedRef = useRef<string>(originSnippet);
  const savedRangeRef = useRef<Range | null>(null);
  const savedTexSelRef = useRef<{ start: number; end: number } | null>(null);

  function captureCaret() {
    if (mode === "visual") {
      const root = editorRef.current;
      const sel = window.getSelection();
      if (root && sel && sel.rangeCount > 0 && root.contains(sel.anchorNode)) {
        savedRangeRef.current = sel.getRangeAt(0).cloneRange();
      }
    } else {
      const ta = textareaRef.current;
      if (ta) {
        savedTexSelRef.current = {
          start: ta.selectionStart ?? texDraft.length,
          end: ta.selectionEnd ?? texDraft.length,
        };
      }
    }
  }

  function findChipEl(chipId: string | undefined): HTMLSpanElement | null {
    if (!chipId || !editorRef.current) return null;
    return editorRef.current.querySelector<HTMLSpanElement>(`[data-chip-id="${chipId}"]`);
  }

  useLayoutEffect(() => {
    if (mode !== "visual") return;
    const el = editorRef.current;
    if (!el) return;
    const parsed = parseProseNodes(domSeedRef.current);
    el.innerHTML = "";
    appendProseNodesToDom(el, parsed.nodes, macros, citeMap, labelMap);
    el.focus();
    placeCaretAtEnd(el);
    captureCaret();
    // Intentionally depend ONLY on [mode, domVersion] so state updates never wipe live DOM chips.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, domVersion]);

  function syncFromDom(): string {
    const el = editorRef.current;
    if (!el) return texDraft;
    const serialized = serializeChildNodes(el);
    domSeedRef.current = serialized;
    setTexDraft(serialized);
    return serialized;
  }

  function highlightChipElement(next: ActiveChipState | null) {
    const prevEl = findChipEl(activeChip?.chipId);
    if (prevEl) prevEl.classList.remove("ring-2", "ring-primary");
    const nextEl = findChipEl(next?.chipId);
    if (nextEl) nextEl.classList.add("ring-2", "ring-primary");
    setActiveChip(next);
    if (next) setInsertRefOpen(false);
    setRefChipSearch("");
    setRefChipCat("all");
  }

  function styleChangedFromInitial(next: PhraseStyle): boolean {
    return next.bold !== initialStyle.bold
      || next.italic !== initialStyle.italic
      || next.underline !== initialStyle.underline
      || next.strike !== initialStyle.strike
      || next.color !== initialStyle.color;
  }

  function handleSave() {
    if (disabled) return;
    const innerTex = mode === "visual" ? syncFromDom() : texDraft;
    const changedStyle = styleChangedFromInitial(phraseStyle);

    if (!changedStyle) {
      onSave({ replacement: innerTex });
      return;
    }

    const italicCmd = styleCtx?.italic_cmd ?? "emph";
    const colorSyntax = styleCtx?.color_syntax ?? "textcolor";
    let wrapped = applyPhraseStyles(innerTex, phraseStyle, italicCmd, colorSyntax);

    if (hasOuterStyle && styleCtx?.outer_span && styleCtx.outer_tex) {
      if (styleCtx.is_note && styleCtx.outer_tex.startsWith("\\note{") && styleCtx.outer_tex.endsWith("}")) {
        wrapped = `\\note{${wrapped}}`;
      }
      onSave({
        replacement: wrapped,
        overrideSpan: styleCtx.outer_span,
        overrideOriginal: styleCtx.outer_tex,
      });
      return;
    }

    onSave({ replacement: wrapped });
  }

  function switchToTex() {
    highlightChipElement(null);
    const synced = mode === "visual" ? syncFromDom() : texDraft;
    setTexDraft(synced);
    setMode("tex");
    requestAnimationFrame(() => {
      const ta = textareaRef.current;
      if (!ta) return;
      ta.focus();
      const len = ta.value.length;
      ta.setSelectionRange(len, len);
    });
  }

  function switchToVisual() {
    const reparsed = parseProseNodes(texDraft);
    if (!reparsed.supported) return;
    domSeedRef.current = texDraft;
    highlightChipElement(null);
    setMode("visual");
    setDomVersion(v => v + 1);
  }

  function applyFormat(action: "bold" | "italic" | "underline" | "strike" | "clear" | { color: string }) {
    if (disabled) return;

    // TeX mode: operate on textarea sub-selection if non-empty, else toggle whole-phrase style
    if (mode === "tex") {
      const ta = textareaRef.current;
      const start = ta?.selectionStart ?? 0;
      const end = ta?.selectionEnd ?? 0;
      if (ta && start < end) {
        if (action === "clear") {
          const cleaned = stripInlineTexStyles(texDraft.slice(start, end));
          const next = texDraft.slice(0, start) + cleaned + texDraft.slice(end);
          setTexDraft(next);
          requestAnimationFrame(() => { ta.focus(); ta.setSelectionRange(start, start + cleaned.length); });
          return;
        }
        const [open, close] = typeof action === "object"
          ? (action.color ? [`\\textcolor{${action.color}}{`, "}"] : ["", ""])
          : action === "bold" ? ["\\textbf{", "}"]
          : action === "italic" ? ["\\emph{", "}"]
          : action === "underline" ? ["\\underline{", "}"]
          : ["\\sout{", "}"];
        if (!open) {
          const cleaned = texDraft.slice(start, end).replace(/\\textcolor\{[^{}]+\}\{([^{}]*)\}/g, "$1");
          const next = texDraft.slice(0, start) + cleaned + texDraft.slice(end);
          setTexDraft(next);
          return;
        }
        const res = wrapTexRange(texDraft, start, end, open, close);
        setTexDraft(res.next);
        requestAnimationFrame(() => { ta.focus(); ta.setSelectionRange(res.newStart, res.newEnd); });
        return;
      }
      // No sub-selection -> toggle whole-phrase style
      if (action === "clear") {
        setPhraseStyle({ bold: false, italic: false, underline: false, strike: false, color: "" });
        setTexDraft(prev => stripInlineTexStyles(prev));
      } else if (typeof action === "object") {
        setPhraseStyle(prev => ({ ...prev, color: prev.color === action.color ? "" : action.color }));
      } else {
        setPhraseStyle(prev => ({ ...prev, [action]: !prev[action] }));
      }
      return;
    }

    // Visual mode: check for non-collapsed selection inside editorRef
    const root = editorRef.current;
    const sel = window.getSelection();
    const hasSubSelection = !!(
      root
      && sel
      && !sel.isCollapsed
      && sel.rangeCount > 0
      && root.contains(sel.anchorNode)
      && root.contains(sel.focusNode)
    );

    if (hasSubSelection && root && sel) {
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
        syncFromDom();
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
          const nextRange = root.ownerDocument.createRange();
          nextRange.selectNodeContents(span);
          sel.removeAllRanges();
          sel.addRange(nextRange);
        }
        syncFromDom();
        return;
      }

      const tagInfo = action === "bold" ? { tag: "strong", match: ["STRONG", "B"], cmd: "textbf" }
        : action === "italic" ? { tag: "em", match: ["EM", "I"], cmd: "emph" }
        : action === "underline" ? { tag: "u", match: ["U"], cmd: "underline" }
        : { tag: "s", match: ["S", "STRIKE", "DEL"], cmd: "sout" };

      const existing = findStyleAncestor(root, range.commonAncestorContainer, el => tagInfo.match.includes(el.tagName));
      if (existing) {
        unwrapElement(existing);
      } else {
        const wrapper = root.ownerDocument.createElement(tagInfo.tag);
        wrapper.dataset.texCmd = tagInfo.cmd;
        wrapper.appendChild(range.extractContents());
        range.insertNode(wrapper);
        const nextRange = root.ownerDocument.createRange();
        nextRange.selectNodeContents(wrapper);
        sel.removeAllRanges();
        sel.addRange(nextRange);
      }
      syncFromDom();
      return;
    }

    // No sub-selection -> toggle whole-phrase style!
    if (action === "clear") {
      setPhraseStyle({ bold: false, italic: false, underline: false, strike: false, color: "" });
      const cleaned = stripInlineTexStyles(syncFromDom());
      domSeedRef.current = cleaned;
      setTexDraft(cleaned);
      setDomVersion(v => v + 1);
    } else if (typeof action === "object") {
      setPhraseStyle(prev => ({ ...prev, color: prev.color === action.color ? "" : action.color }));
    } else {
      setPhraseStyle(prev => ({ ...prev, [action]: !prev[action] }));
    }
  }

  function insertMathChip() {
    if (disabled) return;
    setInsertRefOpen(false);
    if (mode === "tex") {
      const ta = textareaRef.current;
      const pos = ta?.selectionStart ?? savedTexSelRef.current?.start ?? texDraft.length;
      const end = ta?.selectionEnd ?? savedTexSelRef.current?.end ?? pos;
      const next = texDraft.slice(0, pos) + "$x$" + texDraft.slice(end);
      setTexDraft(next);
      requestAnimationFrame(() => {
        if (!ta) return;
        ta.focus();
        ta.setSelectionRange(pos + 1, pos + 2);
      });
      return;
    }
    const root = editorRef.current;
    if (!root) return;
    const chip = createChipElement(
      root.ownerDocument,
      { kind: "math", raw: "$x$", open: "$", close: "$", inner: "x" },
      macros,
      citeMap,
      labelMap
    );
    const sel = window.getSelection();
    const targetRange = (sel && sel.rangeCount > 0 && root.contains(sel.anchorNode))
      ? sel.getRangeAt(0)
      : (savedRangeRef.current && root.contains(savedRangeRef.current.startContainer))
        ? savedRangeRef.current.cloneRange()
        : null;
    if (targetRange) {
      targetRange.deleteContents();
      targetRange.insertNode(chip);
      targetRange.setStartAfter(chip);
      targetRange.collapse(true);
      savedRangeRef.current = targetRange.cloneRange();
      sel?.removeAllRanges();
      sel?.addRange(targetRange);
    } else {
      root.appendChild(chip);
    }
    syncFromDom();
    highlightChipElement({ kind: "math", chipId: chip.dataset.chipId ?? "", tex: "$x$" });
  }

  function toggleInsertRefPanel() {
    if (disabled) return;
    captureCaret();
    if (!insertRefOpen) {
      highlightChipElement(null);
      setInsertRefSearch("");
      setInsertRefCat("all");
      setInsertCiteKeys([]);
      if (insertRefTab === "cite" && availableCites.length === 0 && availableLabels.length > 0) {
        setInsertRefTab("ref");
      }
      setInsertRefOpen(true);
    } else {
      setInsertRefOpen(false);
    }
  }

  function resolveVisualInsertRange(root: HTMLElement): Range {
    const saved = savedRangeRef.current;
    if (saved && root.contains(saved.startContainer) && root.contains(saved.endContainer)) {
      return saved.cloneRange();
    }
    const sel = window.getSelection();
    if (sel && sel.rangeCount > 0 && root.contains(sel.anchorNode)) {
      return sel.getRangeAt(0).cloneRange();
    }
    const fallback = root.ownerDocument.createRange();
    fallback.selectNodeContents(root);
    fallback.collapse(false);
    return fallback;
  }

  function getVisualTextBeforeRange(root: HTMLElement, range: Range): { text: string; textNode: Text | null; offset: number } {
    if (range.startContainer.nodeType === Node.TEXT_NODE) {
      const tn = range.startContainer as Text;
      return { text: (tn.textContent ?? "").slice(0, range.startOffset), textNode: tn, offset: range.startOffset };
    }
    if (range.startContainer.nodeType === Node.ELEMENT_NODE && range.startOffset > 0) {
      const prev = range.startContainer.childNodes[range.startOffset - 1];
      if (prev && prev.nodeType === Node.TEXT_NODE) {
        const tn = prev as Text;
        const val = tn.textContent ?? "";
        return { text: val, textNode: tn, offset: val.length };
      }
    }
    if (root.lastChild && root.lastChild.nodeType === Node.TEXT_NODE && range.startContainer === root && range.startOffset === root.childNodes.length) {
      const tn = root.lastChild as Text;
      const val = tn.textContent ?? "";
      return { text: val, textNode: tn, offset: val.length };
    }
    return { text: "", textNode: null, offset: 0 };
  }

  function insertCrossRefAtCaret(opt: LabelOption) {
    if (disabled) return;
    const existingPrefixRe = /(?:^|[\s(])(?:figures?|figs?\.|tables?|tabs?\.|eqs?\.|equations?|sections?|secs?\.|\\S|§)([\u00A0 ]?)$/i;

    if (mode === "tex") {
      const pos = savedTexSelRef.current?.start ?? textareaRef.current?.selectionStart ?? texDraft.length;
      const end = savedTexSelRef.current?.end ?? textareaRef.current?.selectionEnd ?? pos;
      let before = texDraft.slice(0, pos);
      const after = texDraft.slice(end);
      const hasExistingPrefix = existingPrefixRe.test(before);
      let insertStr = "";
      if (hasExistingPrefix) {
        if (before.endsWith(" ")) before = before.slice(0, -1) + "~";
        insertStr = `\\ref{${opt.key}}`;
      } else {
        const leadSpace = /[A-Za-z0-9)]$/.test(before) ? " " : "";
        if (insertAutoPrefix) {
          if (opt.category === "fig") insertStr = `${leadSpace}figure~\\ref{${opt.key}}`;
          else if (opt.category === "tab") insertStr = `${leadSpace}table~\\ref{${opt.key}}`;
          else if (opt.category === "eq") insertStr = `${leadSpace}\\eqref{${opt.key}}`;
          else if (opt.category === "sec") insertStr = `${leadSpace}\\S\\ref{${opt.key}}`;
          else insertStr = `${leadSpace}\\ref{${opt.key}}`;
        } else {
          insertStr = `${leadSpace}\\ref{${opt.key}}`;
        }
      }
      const next = before + insertStr + after;
      const newCaret = before.length + insertStr.length;
      setTexDraft(next);
      setInsertRefOpen(false);
      savedTexSelRef.current = { start: newCaret, end: newCaret };
      requestAnimationFrame(() => {
        const ta = textareaRef.current;
        if (!ta) return;
        ta.focus();
        ta.setSelectionRange(newCaret, newCaret);
      });
      return;
    }

    const root = editorRef.current;
    if (!root) return;
    const range = resolveVisualInsertRange(root);
    range.deleteContents();
    const { text: textBefore, textNode, offset } = getVisualTextBeforeRange(root, range);
    const hasExistingPrefix = existingPrefixRe.test(textBefore);

    let prefixText = "";
    let cmd = "ref";
    if (hasExistingPrefix) {
      if (textBefore.endsWith(" ") && textNode && offset > 0) {
        const full = textNode.textContent ?? "";
        textNode.textContent = full.slice(0, offset - 1) + "\u00A0" + full.slice(offset);
        range.setStart(textNode, offset);
        range.collapse(true);
      }
      cmd = "ref";
    } else {
      const leadSpace = /[A-Za-z0-9)]$/.test(textBefore) ? " " : "";
      if (insertAutoPrefix) {
        if (opt.category === "fig") prefixText = `${leadSpace}figure\u00A0`;
        else if (opt.category === "tab") prefixText = `${leadSpace}table\u00A0`;
        else if (opt.category === "eq") { prefixText = leadSpace; cmd = "eqref"; }
        else if (opt.category === "sec") prefixText = `${leadSpace}§`;
        else prefixText = leadSpace;
      } else {
        prefixText = leadSpace;
      }
    }

    const rawTex = `\\${cmd}{${opt.key}}`;
    const chip = createChipElement(
      root.ownerDocument,
      { kind: "ref", raw: rawTex, cmd, key: opt.key },
      macros,
      citeMap,
      labelMap
    );

    const frag = root.ownerDocument.createDocumentFragment();
    if (prefixText) frag.appendChild(root.ownerDocument.createTextNode(prefixText));
    frag.appendChild(chip);
    range.insertNode(frag);

    const afterRange = root.ownerDocument.createRange();
    afterRange.setStartAfter(chip);
    afterRange.collapse(true);
    savedRangeRef.current = afterRange.cloneRange();
    syncFromDom();
    setInsertRefOpen(false);
    requestAnimationFrame(() => {
      root.focus();
      const sel = window.getSelection();
      sel?.removeAllRanges();
      sel?.addRange(afterRange);
    });
  }

  function insertCitationsAtCaret(keysToInsert: string[]) {
    if (disabled || keysToInsert.length === 0) return;
    const rawTex = `\\${insertCiteCmd}{${keysToInsert.join(", ")}}`;

    if (mode === "tex") {
      const pos = savedTexSelRef.current?.start ?? textareaRef.current?.selectionStart ?? texDraft.length;
      const end = savedTexSelRef.current?.end ?? textareaRef.current?.selectionEnd ?? pos;
      const before = texDraft.slice(0, pos);
      const after = texDraft.slice(end);
      const leadSpace = /[A-Za-z0-9)]$/.test(before) ? " " : "";
      const next = before + leadSpace + rawTex + after;
      const newCaret = before.length + leadSpace.length + rawTex.length;
      setTexDraft(next);
      setInsertCiteKeys([]);
      setInsertRefOpen(false);
      savedTexSelRef.current = { start: newCaret, end: newCaret };
      requestAnimationFrame(() => {
        const ta = textareaRef.current;
        if (!ta) return;
        ta.focus();
        ta.setSelectionRange(newCaret, newCaret);
      });
      return;
    }

    const root = editorRef.current;
    if (!root) return;
    const range = resolveVisualInsertRange(root);
    range.deleteContents();
    const { text: textBefore } = getVisualTextBeforeRange(root, range);
    const leadSpace = /[A-Za-z0-9)]$/.test(textBefore) ? " " : "";
    const chip = createChipElement(
      root.ownerDocument,
      { kind: "cite", raw: rawTex, cmd: insertCiteCmd, opts: "", keys: keysToInsert },
      macros,
      citeMap,
      labelMap
    );

    const frag = root.ownerDocument.createDocumentFragment();
    if (leadSpace) frag.appendChild(root.ownerDocument.createTextNode(leadSpace));
    frag.appendChild(chip);
    range.insertNode(frag);

    const afterRange = root.ownerDocument.createRange();
    afterRange.setStartAfter(chip);
    afterRange.collapse(true);
    savedRangeRef.current = afterRange.cloneRange();
    syncFromDom();
    setInsertCiteKeys([]);
    setInsertRefOpen(false);
    requestAnimationFrame(() => {
      root.focus();
      const sel = window.getSelection();
      sel?.removeAllRanges();
      sel?.addRange(afterRange);
    });
  }

  function updateActiveMathChip(nextTex: string) {
    if (!activeChip || activeChip.kind !== "math") return;
    const el = findChipEl(activeChip.chipId);
    if (!el) return;
    const open = el.dataset.delimOpen || "$";
    const close = el.dataset.delimClose || "$";
    const inner = nextTex.startsWith(open) && nextTex.endsWith(close)
      ? nextTex.slice(open.length, nextTex.length - close.length)
      : nextTex.replace(/^\$+/, "").replace(/\$+$/, "");
    el.dataset.tex = nextTex;
    el.dataset.mathInner = inner;
    el.title = `${nextTex}（点击可视化编辑公式）`;
    el.innerHTML = renderMathPreviewHtml(inner, macros);
    syncFromDom();
    highlightChipElement(null);
  }

  function updateActiveCiteChip(nextTex: string) {
    if (!activeChip || activeChip.kind !== "cite") return;
    const el = findChipEl(activeChip.chipId);
    if (!el) return;
    const m = nextTex.trim().match(/^\\([A-Za-z*]+)((?:\[[^\]]*\])*)\{([^{}]+)\}$/);
    const cmd = m?.[1] || "citep";
    const keys = m?.[3] ? m[3].split(",").map(s => s.trim()).filter(Boolean) : [];
    el.dataset.tex = nextTex;
    el.dataset.citeCmd = cmd;
    el.dataset.citeKeys = keys.join(",");
    el.title = `${nextTex}（点击编辑文献引用）`;
    el.textContent = keys.length ? formatCiteChipLabel(keys, cmd, citeMap) : nextTex;
    syncFromDom();
    highlightChipElement(null);
  }

  function updateActiveRefChip(nextKey: string) {
    if (!activeChip || activeChip.kind !== "ref") return;
    const el = findChipEl(activeChip.chipId);
    if (!el) return;
    const cmd = el.dataset.refCmd || "ref";
    const nextTex = `\\${cmd}{${nextKey}}`;
    const info = labelMap.get(nextKey);
    el.dataset.tex = nextTex;
    el.dataset.refKey = nextKey;
    el.title = `${nextTex}${info?.title ? ` — ${info.title}` : ""}（点击切换或跳转目标）`;
    el.textContent = formatRefChipLabel(cmd, nextKey, labelMap);

    // Smart prefix adaptation on immediately preceding text node (e.g. Table -> Figure)
    const prevNode = el.previousSibling;
    if (prevNode && prevNode.nodeType === Node.TEXT_NODE && info) {
      const txt = prevNode.textContent ?? "";
      if (info.category === "fig" && /(?:^|\b)(Table|table)([\u00A0 ])$/.test(txt)) {
        prevNode.textContent = txt.replace(/(Table|table)([\u00A0 ])$/, (_, word: string, sp: string) =>
          `${word[0] === "T" ? "Figure" : "figure"}${sp}`
        );
      } else if (info.category === "tab" && /(?:^|\b)(Figure|figure|Fig\.|fig\.)([\u00A0 ])$/.test(txt)) {
        prevNode.textContent = txt.replace(/(Figure|figure|Fig\.|fig\.)([\u00A0 ])$/, (_, word: string, sp: string) =>
          `${word[0] === "F" ? "Table" : "table"}${sp}`
        );
      }
    }

    syncFromDom();
    highlightChipElement(null);
  }

  function removeActiveChip() {
    if (!activeChip) return;
    findChipEl(activeChip.chipId)?.remove();
    highlightChipElement(null);
    syncFromDom();
  }

  const canSwitchVisual = mode === "tex" && parseProseNodes(texDraft).supported;
  const isShortSingleLine = !originSnippet.includes("\n") && originSnippet.length <= 48 && !initialParsed.hasChips;
  const lineCount = texDraft.split("\n").length;
  const texRows = texDraft.length > 160
    ? Math.min(14, Math.max(5, Math.ceil(texDraft.length / 64) + lineCount - 1))
    : Math.min(8, Math.max(2, Math.ceil(texDraft.length / 48) + lineCount - 1));

  const styleBtnCls = (active: boolean) => cn(
    "inline-flex size-6 items-center justify-center rounded text-xs transition-colors disabled:opacity-45",
    active
      ? "bg-accent text-foreground ring-1 ring-input"
      : "text-muted-foreground hover:bg-accent/70 hover:text-foreground"
  );

  const filteredRefLabels = useMemo(() => {
    const q = refChipSearch.trim().toLowerCase();
    return availableLabels.filter(item => {
      if (refChipCat !== "all" && item.category !== refChipCat) return false;
      if (!q) return true;
      return item.key.toLowerCase().includes(q)
        || (item.number?.toLowerCase().includes(q) ?? false)
        || (item.title?.toLowerCase().includes(q) ?? false);
    });
  }, [availableLabels, refChipSearch, refChipCat]);

  const filteredInsertCites = useMemo(() => {
    const q = insertRefSearch.trim().toLowerCase();
    if (!q) return availableCites;
    return availableCites.filter(item =>
      item.label.toLowerCase().includes(q)
      || item.key.toLowerCase().includes(q)
      || (item.title?.toLowerCase().includes(q) ?? false)
    );
  }, [availableCites, insertRefSearch]);

  const filteredInsertLabels = useMemo(() => {
    const q = insertRefSearch.trim().toLowerCase();
    return availableLabels.filter(item => {
      if (insertRefCat !== "all" && item.category !== insertRefCat) return false;
      if (!q) return true;
      return item.key.toLowerCase().includes(q)
        || (item.number?.toLowerCase().includes(q) ?? false)
        || (item.title?.toLowerCase().includes(q) ?? false);
    });
  }, [availableLabels, insertRefSearch, insertRefCat]);

  return (
    <div className="space-y-2">
      {/* Compact Formatting & Mode Toolbar */}
      <div className="flex flex-wrap items-center gap-1 border-b border-border/70 pb-1.5">
        <div className="inline-flex items-center gap-0.5">
          <button
            type="button"
            title="加粗（\\textbf）"
            aria-label="加粗"
            aria-pressed={phraseStyle.bold}
            disabled={disabled}
            onMouseDown={e => e.preventDefault()}
            onClick={() => applyFormat("bold")}
            className={styleBtnCls(phraseStyle.bold)}
          >
            <Bold className="size-3.5" />
          </button>
          <button
            type="button"
            title="斜体（\\emph）"
            aria-label="斜体"
            aria-pressed={phraseStyle.italic}
            disabled={disabled}
            onMouseDown={e => e.preventDefault()}
            onClick={() => applyFormat("italic")}
            className={styleBtnCls(phraseStyle.italic)}
          >
            <Italic className="size-3.5" />
          </button>
          <button
            type="button"
            title="下划线（\\underline）"
            aria-label="下划线"
            aria-pressed={phraseStyle.underline}
            disabled={disabled}
            onMouseDown={e => e.preventDefault()}
            onClick={() => applyFormat("underline")}
            className={styleBtnCls(phraseStyle.underline)}
          >
            <Underline className="size-3.5" />
          </button>
          <button
            type="button"
            title="中划线（\\sout）"
            aria-label="中划线"
            aria-pressed={phraseStyle.strike}
            disabled={disabled}
            onMouseDown={e => e.preventDefault()}
            onClick={() => applyFormat("strike")}
            className={styleBtnCls(phraseStyle.strike)}
          >
            <Strikethrough className="size-3.5" />
          </button>
        </div>

        <span aria-hidden className="mx-0.5 h-3.5 w-px bg-border/80" />

        {/* Color Swatches */}
        <div className="inline-flex items-center gap-1" role="group" aria-label="文字颜色">
          {TEXT_COLORS.map(item => {
            const selected = phraseStyle.color.toLowerCase() === item.name;
            return (
              <button
                key={item.name || "default"}
                type="button"
                title={item.label}
                aria-label={item.label}
                aria-pressed={selected}
                disabled={disabled}
                onMouseDown={e => e.preventDefault()}
                onClick={() => applyFormat({ color: item.name })}
                className={cn(
                  "inline-flex size-4 items-center justify-center rounded-full border transition-transform hover:scale-110 disabled:opacity-45",
                  item.hex ? "border-black/20 dark:border-white/25" : "border-border bg-card",
                  selected && "ring-2 ring-primary ring-offset-1 ring-offset-popover"
                )}
                style={item.hex ? { backgroundColor: item.hex } : undefined}
              >
                {!item.hex && <span className="block h-px w-2.5 -rotate-45 bg-muted-foreground" />}
              </button>
            );
          })}
        </div>

        <button
          type="button"
          title="清除样式"
          aria-label="清除样式"
          disabled={disabled}
          onMouseDown={e => e.preventDefault()}
          onClick={() => applyFormat("clear")}
          className={styleBtnCls(false)}
        >
          <RemoveFormatting className="size-3.5" />
        </button>

        <div className="ml-auto flex items-center gap-1">
          <Button
            type="button"
            size="sm"
            variant="ghost"
            title="在光标处插入行内公式"
            className="h-6 gap-0.5 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
            disabled={disabled}
            onMouseDown={e => e.preventDefault()}
            onClick={insertMathChip}
          >
            <Plus className="size-3" />公式
          </Button>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            title="在光标处插入文献引用或文内交叉引用"
            aria-expanded={insertRefOpen}
            className={cn(
              "h-6 gap-0.5 px-1.5 text-[11px] transition-colors",
              insertRefOpen
                ? "bg-accent font-medium text-foreground ring-1 ring-input"
                : "text-muted-foreground hover:text-foreground"
            )}
            disabled={disabled}
            onMouseDown={e => e.preventDefault()}
            onClick={toggleInsertRefPanel}
          >
            <Plus className="size-3" />引用
          </Button>
          {mode === "visual" ? (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-6 px-1.5 font-mono text-[11px] text-muted-foreground hover:text-foreground"
              disabled={disabled}
              onClick={switchToTex}
            >
              TeX
            </Button>
          ) : (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-6 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
              disabled={disabled || !canSwitchVisual}
              title={canSwitchVisual ? "切换回混排可视化模式" : "当前含复杂宏，请在 TeX 模式编辑"}
              onClick={switchToVisual}
            >
              可视化
            </Button>
          )}
        </div>
      </div>

      {/* Main Editing Surface */}
      {mode === "visual" ? (
        <div
          id={activeChip ? undefined : "direct-edit-input"}
          ref={editorRef}
          role="textbox"
          aria-multiline="true"
          aria-label="直接修改内容"
          contentEditable={!disabled}
          suppressContentEditableWarning
          style={colorCss(phraseStyle.color) ? { color: colorCss(phraseStyle.color) } : undefined}
          className={cn(
            "min-h-9 max-h-[min(24rem,62vh)] w-full overflow-y-auto rounded-md border border-border bg-card px-2.5 py-2 text-[13px] leading-relaxed text-foreground focus-visible:outline-2 focus-visible:outline-ring",
            phraseStyle.bold && "font-bold",
            phraseStyle.italic && "italic",
            phraseStyle.underline && "underline",
            phraseStyle.strike && "line-through",
            disabled && "opacity-55"
          )}
          onInput={() => { syncFromDom(); captureCaret(); }}
          onKeyUp={captureCaret}
          onMouseUp={captureCaret}
          onFocus={captureCaret}
          onPaste={event => {
            event.preventDefault();
            const plain = event.clipboardData.getData("text/plain");
            if (plain) document.execCommand("insertText", false, plain);
            syncFromDom();
            captureCaret();
          }}
          onClick={event => {
            const chip = (event.target as HTMLElement).closest<HTMLSpanElement>("[data-atom-kind]");
            if (chip && editorRef.current?.contains(chip)) {
              event.preventDefault();
              const kind = chip.dataset.atomKind as ActiveChipState["kind"];
              highlightChipElement({ kind, chipId: chip.dataset.chipId ?? "", tex: chip.dataset.tex ?? "" });
            } else {
              if (activeChip) highlightChipElement(null);
              captureCaret();
            }
          }}
          onKeyDown={event => {
            if (event.nativeEvent.isComposing) return;
            if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
              event.preventDefault();
              handleSave();
            } else if (event.key === "Enter" && !event.shiftKey && isShortSingleLine && !activeChip && !insertRefOpen) {
              event.preventDefault();
              handleSave();
            }
          }}
        />
      ) : (
        <Textarea
          id="direct-edit-input"
          ref={textareaRef}
          aria-label="直接修改 TeX 内容"
          rows={texRows}
          value={texDraft}
          disabled={disabled}
          onChange={event => { setTexDraft(event.target.value); captureCaret(); }}
          onSelect={captureCaret}
          onKeyUp={captureCaret}
          onMouseUp={captureCaret}
          style={colorCss(phraseStyle.color) ? { color: colorCss(phraseStyle.color) } : undefined}
          className={cn(
            "[field-sizing:content] min-h-16 max-h-[min(24rem,62vh)] font-mono text-xs leading-relaxed",
            phraseStyle.bold && "font-bold",
            phraseStyle.italic && "italic",
            phraseStyle.underline && "underline",
            phraseStyle.strike && "line-through"
          )}
          onKeyDown={event => {
            if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && !event.nativeEvent.isComposing) {
              event.preventDefault();
              handleSave();
            }
          }}
        />
      )}

      {/* Embedded Inline Chip Sub-Editor (Smooth Accordion) */}
      <div className="ui-accordion" data-open={mode === "visual" && activeChip ? "true" : "false"}>
        <div>
      {mode === "visual" && activeChip && (() => {
        const activeChipEl = findChipEl(activeChip.chipId);
        return (
        <div className="space-y-1.5 rounded-lg border border-border bg-muted/45 p-2">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] font-medium text-primary">
              {activeChip.kind === "math" ? "编辑行内公式" : activeChip.kind === "cite" ? "编辑行内引文" : "编辑交叉引用"}
            </span>
            <div className="flex items-center gap-1">
              {activeChip.kind === "ref" && (() => {
                const key = activeChipEl?.dataset.refKey ?? "";
                const targetPage = labelMap.get(key)?.target_page;
                return targetPage ? (
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-5 gap-0.5 px-1.5 text-[11px] text-primary"
                    onClick={() => onJumpPage(targetPage)}
                  >
                    <ArrowUpRight className="size-3" />跳转第 {targetPage} 页
                  </Button>
                ) : null;
              })()}
              <Button
                type="button"
                size="icon"
                variant="ghost"
                aria-label="删除此行内项"
                className="size-5 text-muted-foreground hover:text-destructive"
                onClick={removeActiveChip}
              >
                <Trash2 className="size-3" />
              </Button>
              <Button
                type="button"
                size="icon"
                variant="ghost"
                aria-label="关闭行内编辑器"
                className="size-5 text-muted-foreground hover:text-foreground"
                onClick={() => highlightChipElement(null)}
              >
                <X className="size-3" />
              </Button>
            </div>
          </div>

          {activeChip.kind === "math" && (
            <VisualMathEditor
              key={`${activeChip.chipId}:${activeChip.tex}`}
              anchor={{
                ...anchor,
                phrase_tex: activeChip.tex,
                math_delim: [activeChipEl?.dataset.delimOpen || "$", activeChipEl?.dataset.delimClose || "$"],
                math_inner: activeChipEl?.dataset.mathInner ?? activeChip.tex.replace(/^\$|\$$/g, ""),
              }}
              disabled={disabled}
              onSave={updateActiveMathChip}
            />
          )}

          {activeChip.kind === "cite" && (
            <CitationEditor
              key={`${activeChip.chipId}:${activeChip.tex}`}
              anchor={{
                ...anchor,
                phrase_tex: activeChip.tex,
                cite_cmd: activeChipEl?.dataset.citeCmd,
                cite_keys: (activeChipEl?.dataset.citeKeys ?? "").split(",").filter(Boolean),
              }}
              disabled={disabled}
              onSave={updateActiveCiteChip}
            />
          )}

          {activeChip.kind === "ref" && (
            <div className="space-y-1.5">
              <div className="flex items-center gap-1.5">
                <div className="inline-flex shrink-0 items-center gap-0.5 rounded-md border border-border/80 bg-muted/50 p-0.5">
                  {CAT_FILTER_TABS.map(tab => (
                    <button
                      key={tab.key}
                      type="button"
                      onClick={() => setRefChipCat(tab.key)}
                      className={cn(
                        "rounded px-1.5 py-0.5 text-[11px] transition-colors",
                        refChipCat === tab.key
                          ? "bg-primary/18 font-medium text-primary ring-1 ring-primary/40"
                          : "text-muted-foreground hover:text-foreground"
                      )}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>
                <Input
                  value={refChipSearch}
                  onChange={e => setRefChipSearch(e.target.value)}
                  placeholder="筛选标签名、编号或标题…"
                  className="h-7 min-w-0 flex-1 text-xs"
                />
              </div>
              <div className="max-h-32 divide-y divide-border/60 overflow-y-auto rounded border border-border bg-card">
                {filteredRefLabels.length > 0 ? filteredRefLabels.map(item => {
                  const isSelected = activeChipEl?.dataset.refKey === item.key;
                  return (
                    <button
                      key={item.key}
                      type="button"
                      onClick={() => updateActiveRefChip(item.key)}
                      className={cn(
                        "flex w-full items-center justify-between gap-2 px-2 py-1 text-left text-xs hover:bg-muted/70",
                        isSelected && "bg-primary/10"
                      )}
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <Badge variant="outline" className="shrink-0 px-1 py-0 text-[10px]">
                            {CATEGORY_LABELS[item.category]}{item.number ? ` ${item.number}` : ""}
                          </Badge>
                          <span className="truncate font-mono text-[11px] font-medium text-foreground">{item.key}</span>
                        </div>
                        {item.title && <p className="truncate text-[11px] text-muted-foreground">{item.title}</p>}
                      </div>
                      {isSelected && <Check className="size-3.5 shrink-0 text-primary" />}
                    </button>
                  );
                }) : (
                  <p className="px-2 py-2 text-center text-[11px] text-muted-foreground">未找到匹配的标签</p>
                )}
              </div>
            </div>
          )}
        </div>
        );
      })()}
        </div>
      </div>

      {/* Unified Insert Reference Sub-Panel (+ 引用, Smooth Accordion) */}
      <div className="ui-accordion" data-open={insertRefOpen ? "true" : "false"}>
        <div>
      {insertRefOpen && (
        <div className="space-y-2 rounded-lg border border-border bg-muted/45 p-2">
          <div className="flex items-center justify-between gap-2">
            <div className="inline-flex items-center gap-0.5 rounded-md border border-border/80 bg-muted/60 p-0.5 text-[11px]">
              <button
                type="button"
                onClick={() => { setInsertRefTab("cite"); setInsertRefSearch(""); }}
                className={cn(
                  "rounded px-2 py-0.5 font-medium transition-colors",
                  insertRefTab === "cite"
                    ? "bg-primary/18 text-primary ring-1 ring-primary/45"
                    : "text-muted-foreground hover:text-foreground"
                )}
              >
                文献引用 (.bib)
              </button>
              <button
                type="button"
                onClick={() => { setInsertRefTab("ref"); setInsertRefSearch(""); }}
                className={cn(
                  "rounded px-2 py-0.5 font-medium transition-colors",
                  insertRefTab === "ref"
                    ? "bg-primary/18 text-primary ring-1 ring-primary/45"
                    : "text-muted-foreground hover:text-foreground"
                )}
              >
                文内交叉引用 (图/表/式/节)
              </button>
            </div>
            <Button
              type="button"
              size="icon"
              variant="ghost"
              aria-label="关闭插入引用面板"
              className="size-5 shrink-0 text-muted-foreground hover:text-foreground"
              onClick={() => setInsertRefOpen(false)}
            >
              <X className="size-3" />
            </Button>
          </div>

          {insertRefTab === "cite" ? (
            <div className="space-y-1.5">
              <div className="grid grid-cols-2 gap-1 rounded-md border border-border bg-muted/40 p-0.5 text-[11px]">
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => setInsertCiteCmd("citep")}
                  className={cn(
                    "rounded px-1.5 py-0.5 font-medium transition-colors",
                    insertCiteCmd === "citep"
                      ? "bg-primary/18 text-primary ring-1 ring-primary/45"
                      : "text-muted-foreground hover:text-foreground"
                  )}
                >
                  括号引用 \citep
                </button>
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => setInsertCiteCmd("citet")}
                  className={cn(
                    "rounded px-1.5 py-0.5 font-medium transition-colors",
                    insertCiteCmd === "citet"
                      ? "bg-primary/18 text-primary ring-1 ring-primary/45"
                      : "text-muted-foreground hover:text-foreground"
                  )}
                >
                  正文引用 \citet
                </button>
              </div>

              {insertCiteKeys.length > 0 && (
                <div className="flex flex-wrap items-center gap-1 rounded border border-border/80 bg-card/70 p-1">
                  {insertCiteKeys.map(key => {
                    const label = citeMap.get(key)?.label ?? key;
                    return (
                      <Badge key={key} variant="accent" className="max-w-full gap-1 pr-1 text-[10px]">
                        <span className="truncate">{label}</span>
                        <button
                          type="button"
                          aria-label={`移除 ${label}`}
                          onClick={() => setInsertCiteKeys(prev => prev.filter(k => k !== key))}
                          className="inline-flex size-3 items-center justify-center rounded-full hover:bg-primary/15"
                        >
                          <X className="size-2.5" />
                        </button>
                      </Badge>
                    );
                  })}
                  <Button
                    type="button"
                    size="sm"
                    className="ml-auto h-5 px-2 text-[11px]"
                    disabled={disabled}
                    onClick={() => insertCitationsAtCaret(insertCiteKeys)}
                  >
                    插入所选 ({insertCiteKeys.length})
                  </Button>
                </div>
              )}

              {availableCites.length > 0 ? (
                <>
                  <Input
                    value={insertRefSearch}
                    onChange={e => setInsertRefSearch(e.target.value)}
                    placeholder="筛选作者、年份或标题…"
                    className="h-7 text-xs"
                  />
                  <div className="max-h-36 divide-y divide-border/60 overflow-y-auto rounded border border-border bg-card">
                    {filteredInsertCites.length > 0 ? filteredInsertCites.map(item => {
                      const selected = insertCiteKeys.includes(item.key);
                      return (
                        <div
                          key={item.key}
                          className={cn(
                            "flex items-center justify-between gap-2 px-2 py-1 transition-colors hover:bg-muted/70",
                            selected && "bg-primary/10"
                          )}
                        >
                          <button
                            type="button"
                            disabled={disabled}
                            onClick={() => setInsertCiteKeys(prev =>
                              prev.includes(item.key) ? prev.filter(k => k !== item.key) : [...prev, item.key]
                            )}
                            className="min-w-0 flex-1 text-left"
                          >
                            <div className="flex items-center gap-1.5">
                              {selected && <Check className="size-3 shrink-0 text-primary" />}
                              <span className="truncate text-xs font-medium text-foreground">{item.label}</span>
                              <span className="shrink-0 font-mono text-[10px] text-muted-foreground">{item.key}</span>
                            </div>
                            {item.title && (
                              <p className="truncate text-[11px] text-muted-foreground" title={item.title}>
                                {item.title}
                              </p>
                            )}
                          </button>
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            className="h-5 shrink-0 px-1.5 text-[10px]"
                            disabled={disabled}
                            onClick={() => insertCitationsAtCaret([item.key])}
                          >
                            插入
                          </Button>
                        </div>
                      );
                    }) : (
                      <p className="px-2 py-2.5 text-center text-[11px] text-muted-foreground">未找到匹配的参考文献</p>
                    )}
                  </div>
                </>
              ) : (
                <p className="py-2 text-center text-[11px] text-muted-foreground">未在当前项目的 .bib 中读取到参考文献。</p>
              )}
            </div>
          ) : (
            <div className="space-y-1.5">
              <div className="flex flex-wrap items-center justify-between gap-1.5">
                <div className="inline-flex items-center gap-0.5 rounded-md border border-border/80 bg-muted/50 p-0.5">
                  {CAT_FILTER_TABS.map(tab => (
                    <button
                      key={tab.key}
                      type="button"
                      onClick={() => setInsertRefCat(tab.key)}
                      className={cn(
                        "rounded px-1.5 py-0.5 text-[11px] transition-colors",
                        insertRefCat === tab.key
                          ? "bg-primary/18 font-medium text-primary ring-1 ring-primary/40"
                          : "text-muted-foreground hover:text-foreground"
                      )}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>
                <button
                  type="button"
                  onClick={() => setInsertAutoPrefix(p => !p)}
                  className={cn(
                    "rounded border px-1.5 py-0.5 text-[10px] font-medium transition-colors",
                    insertAutoPrefix
                      ? "border-primary/45 bg-primary/15 text-primary"
                      : "border-border bg-card text-muted-foreground hover:text-foreground"
                  )}
                >
                  {insertAutoPrefix ? "自动带前缀 figure~/table~" : "仅编号 \\ref"}
                </button>
              </div>
              {availableLabels.length > 0 ? (
                <>
                  <Input
                    value={insertRefSearch}
                    onChange={e => setInsertRefSearch(e.target.value)}
                    placeholder="筛选标签名、编号或标题…"
                    className="h-7 text-xs"
                  />
                  <div className="max-h-36 divide-y divide-border/60 overflow-y-auto rounded border border-border bg-card">
                    {filteredInsertLabels.length > 0 ? filteredInsertLabels.map(item => (
                      <button
                        key={item.key}
                        type="button"
                        disabled={disabled}
                        onClick={() => insertCrossRefAtCaret(item)}
                        className="flex w-full items-center justify-between gap-2 px-2 py-1.5 text-left text-xs transition-colors hover:bg-muted/70"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1.5">
                            <Badge variant="outline" className="shrink-0 px-1 py-0 text-[10px]">
                              {CATEGORY_LABELS[item.category]}{item.number ? ` ${item.number}` : ""}
                            </Badge>
                            <span className="truncate font-mono text-[11px] font-medium text-foreground">{item.key}</span>
                          </div>
                          {item.title && <p className="truncate text-[11px] text-muted-foreground">{item.title}</p>}
                        </div>
                        <span className="shrink-0 text-[10px] text-primary">插入</span>
                      </button>
                    )) : (
                      <p className="px-2 py-2.5 text-center text-[11px] text-muted-foreground">未找到匹配的标签</p>
                    )}
                  </div>
                </>
              ) : (
                <p className="py-2 text-center text-[11px] text-muted-foreground">未在当前文档检测到交叉引用标签。</p>
              )}
            </div>
          )}
        </div>
      )}
        </div>
      </div>

      {/* Footer Action Bar */}
      <div className="flex items-center justify-between gap-2 pt-0.5">
        <div className="flex min-w-0 items-center gap-1.5 text-[11px] text-muted-foreground">
          {styleCtx?.is_note && <Badge variant="outline" className="shrink-0 px-1.5 py-0 text-[10px]">红字批注</Badge>}
          <span className="truncate">
            {isShortSingleLine ? "Enter 确认 · 选中部分文字可局部设样式" : "Ctrl+Enter 确认 · 点击行内芯片可直接编辑"}
          </span>
        </div>
        <Button
          variant="brand"
          size="sm"
          className="h-7 shrink-0 px-2.5 text-xs"
          disabled={disabled}
          onClick={handleSave}
        >
          确认
        </Button>
      </div>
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
  style: "bold" | "italic" | "underline" | "strike" | "color" | "note";
  cmd: string;
  color?: string;
}

interface LineAtom {
  kind: "word" | "chip" | "chip_part";
  text?: string;
  chipNode?: Extract<ProseNode, { kind: "math" | "cite" | "ref" }>;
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
    el.dataset.texColor = frame.color ?? "";
    const css = colorCss(frame.color ?? "");
    if (css) el.style.color = css;
  }
  el.dataset.splitGroup = frame.id;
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

export function InPlaceParagraphEditor({
  anchor,
  pageSize,
  pageWidthPx,
  disabled,
  syncStatus,
  renderedAfterSyncSeq,
  onCommit,
  onClose,
  onDissolveToStageA,
  onContextMenu,
  onJumpPage,
}: {
  anchor: ParagraphEditAnchor;
  pageSize: Size;
  pageWidthPx: number;
  disabled?: boolean;
  syncStatus: "idle" | "saving" | "synced" | "error";
  renderedAfterSyncSeq?: number;
  onCommit: (nextTex: string) => void;
  onClose: () => void;
  onDissolveToStageA?: (caretBp: { x_bp: number; y_bp: number }) => void;
  onContextMenu?: (event: ReactMouseEvent<HTMLElement>, caretBp?: { x_bp: number; y_bp: number }) => void;
  onJumpPage: (page: number) => void;
}) {
  const macros = anchor.math_macros ?? EMPTY_MACROS;
  const availableCites = anchor.available_cites ?? EMPTY_CITES;
  const availableLabels = anchor.available_labels ?? EMPTY_LABELS;
  const citeMap = useMemo(() => new Map(availableCites.map(c => [c.key, c])), [availableCites]);
  const labelMap = useMemo(() => new Map(availableLabels.map(l => [l.key, l])), [availableLabels]);

  const pdfLines = anchor.pdf_lines ?? [];
  const hasStageALines = pdfLines.length > 0;
  const prefixLen = anchor.prefix_text?.length ?? 0;
  const minCharForLine = (li: number) => (li === 0 && prefixLen > 0 ? Math.min(prefixLen, pdfLines[0]?.text.length ?? 0) : 0);
  const initLineIdx = Math.max(0, Math.min(pdfLines.length - 1, anchor.clicked_line_index ?? 0));
  const initCharIdx = hasStageALines
    ? Math.max(minCharForLine(initLineIdx), Math.min(pdfLines[initLineIdx].text.length, anchor.clicked_char_in_line ?? 0))
    : 0;

  const wrapRef = useRef<HTMLDivElement>(null);
  const editorRef = useRef<HTMLDivElement>(null);
  const stageAInputRef = useRef<HTMLInputElement>(null);
  const lastCommittedRef = useRef<string>(anchor.tex_snippet);
  const debounceTimer = useRef<number | undefined>(undefined);
  const isLineLockedRef = useRef(false);
  const goalXRef = useRef<number | null>(null);
  const stageBInitOffsetRef = useRef<number>(anchor.caret_text_offset ?? 0);
  const pendingFirstActionRef = useRef<
    { type: "insert"; text: string } | { type: "backspace" } | { type: "delete" } | null
  >(null);
  const lastInputAtRef = useRef<number>(0);

  const [editingActive, setEditingActive] = useState(!hasStageALines);
  const [stageACaret, setStageACaret] = useState<{ lineIdx: number; charIdx: number }>({
    lineIdx: initLineIdx,
    charIdx: initCharIdx,
  });
  const [imeComposingText, setImeComposingText] = useState("");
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

  const scale = pageWidthPx / Math.max(1, pageSize[0]);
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
    const xs = line.char_xs_bp;
    if (xs && xs.length > 0) return xs[Math.max(0, Math.min(xs.length - 1, ci))];
    const len = Math.max(1, line.text.length);
    return line.x0_bp + (Math.max(0, Math.min(len, ci)) / len) * line.width_bp;
  }

  function nearestCharOnLine(li: number, targetX: number): number {
    const line = pdfLines[li];
    if (!line) return 0;
    const minC = minCharForLine(li);
    const maxC = line.text.length;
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
      pos += pdfLines[i].text.length + 1;
    }
    return pos + ci;
  }

  function enterStageB(action: { type: "insert"; text: string } | { type: "backspace" } | { type: "delete" } | null) {
    const delta = flatPdfPos(stageACaret.lineIdx, stageACaret.charIdx) - flatPdfPos(initLineIdx, initCharIdx);
    stageBInitOffsetRef.current = Math.max(0, (anchor.caret_text_offset ?? 0) + delta);
    pendingFirstActionRef.current = action;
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
    const nextTex = serializeChildNodes(el);
    if (nextTex !== lastCommittedRef.current) {
      lastCommittedRef.current = nextTex;
      onCommit(nextTex);
    }
  }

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

    if (pdfLines.length >= 1) {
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
      lastCommittedRef.current = serializeChildNodes(el);
    } else {
      if (anchor.prefix_text) el.appendChild(makePrefixSpan());
      appendProseNodesToDom(el, parsed.nodes, macros, citeMap, labelMap, true);
      isLineLockedRef.current = false;
      setIsLineLocked(false);
      lastCommittedRef.current = serializeChildNodes(el);
      let chosenSpacing = "0em";
      const targetH = targetFitLinesPx + lineHeightPx * 0.4;
      for (const ls of ["0em", "-0.008em", "-0.015em", "-0.022em", "-0.03em", "-0.036em", "-0.04em"]) {
        el.style.letterSpacing = ls;
        chosenSpacing = ls;
        if (el.scrollHeight <= targetH) break;
      }
      setLetterSpacing(chosenSpacing);
    }
    el.focus({ preventScroll: true });
    placeCaretAtTextOffset(el, stageBInitOffsetRef.current);

    // Apply queued first keystroke/backspace/delete/paste seamlessly with ZERO dropped chars
    const firstAct = pendingFirstActionRef.current;
    if (firstAct) {
      pendingFirstActionRef.current = null;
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

  function applySelectionFormat(action: "bold" | "italic" | "underline" | "strike" | "clear" | { color: string }) {
    const root = editorRef.current;
    if (!root) return;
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
      : action === "italic" ? { tag: "em", match: ["EM", "I"], cmd: "emph" }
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
    if (!chip || !editorRef.current?.contains(chip)) {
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
    const line = pdfLines[stageACaret.lineIdx] ?? pdfLines[0];
    const caretX = getLineCharX(stageACaret.lineIdx, stageACaret.charIdx);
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
        {/* Pure-PDF native blinking caret (ZERO HTML overlay!) */}
        <div
          aria-hidden
          style={{
            left: `${(caretX / pageSize[0]) * 100}%`,
            top: `${(caretTopBp / pageSize[1]) * 100}%`,
            height: `${(caretHeightBp / pageSize[1]) * 100}%`,
          }}
          className="pdf-caret pointer-events-none absolute w-[2px] -translate-x-[1px] rounded-full bg-brand shadow-[0_0_4px_rgba(5,150,105,0.3)]"
        />
        {imeComposingText && (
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
          value=""
          readOnly={false}
          onChange={e => {
            const val = e.target.value;
            if (val && !imeComposingText) enterStageB({ type: "insert", text: val });
          }}
          onCompositionStart={() => setImeComposingText(" ")}
          onCompositionUpdate={e => setImeComposingText(e.data || " ")}
          onCompositionEnd={e => {
            const committed = e.data;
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
            if (e.nativeEvent.isComposing) return;
            if (e.key === "Escape") {
              e.preventDefault();
              e.stopPropagation();
              onClose();
              return;
            }
            if (e.key === "ArrowLeft") {
              e.preventDefault();
              goalXRef.current = null;
              setStageACaret(prev => {
                const minC = minCharForLine(prev.lineIdx);
                if (prev.charIdx > minC) return { lineIdx: prev.lineIdx, charIdx: prev.charIdx - 1 };
                if (prev.lineIdx > 0) return { lineIdx: prev.lineIdx - 1, charIdx: pdfLines[prev.lineIdx - 1].text.length };
                return prev;
              });
              return;
            }
            if (e.key === "ArrowRight") {
              e.preventDefault();
              goalXRef.current = null;
              setStageACaret(prev => {
                const maxC = pdfLines[prev.lineIdx]?.text.length ?? 0;
                if (prev.charIdx < maxC) return { lineIdx: prev.lineIdx, charIdx: prev.charIdx + 1 };
                if (prev.lineIdx < pdfLines.length - 1) return { lineIdx: prev.lineIdx + 1, charIdx: 0 };
                return prev;
              });
              return;
            }
            if (e.key === "ArrowUp" || e.key === "ArrowDown") {
              e.preventDefault();
              const dir = e.key === "ArrowUp" ? -1 : 1;
              setStageACaret(prev => {
                const nextLine = prev.lineIdx + dir;
                if (nextLine < 0 || nextLine >= pdfLines.length) return prev;
                const gx = goalXRef.current ?? getLineCharX(prev.lineIdx, prev.charIdx);
                goalXRef.current = gx;
                return { lineIdx: nextLine, charIdx: nearestCharOnLine(nextLine, gx) };
              });
              return;
            }
            if (e.key === "Home") {
              e.preventDefault();
              goalXRef.current = null;
              setStageACaret(prev => ({ lineIdx: prev.lineIdx, charIdx: minCharForLine(prev.lineIdx) }));
              return;
            }
            if (e.key === "End") {
              e.preventDefault();
              goalXRef.current = null;
              setStageACaret(prev => ({ lineIdx: prev.lineIdx, charIdx: pdfLines[prev.lineIdx]?.text.length ?? 0 }));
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
            if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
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
      {/* Top-right quiet sync status pill */}
      {syncStatus !== "idle" && (
        <div
          className={cn(
            "pointer-events-none absolute -top-5 right-0 flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-medium shadow-xs",
            syncStatus === "error"
              ? "border-destructive/50 bg-popover text-destructive"
              : "border-brand/40 bg-popover/95 text-brand"
          )}
        >
          {syncStatus === "saving" ? <><span className="size-1.5 animate-pulse rounded-full bg-brand" /><span>排版中…</span></>
            : syncStatus === "synced" ? <><Check className="size-3" strokeWidth={2.25} /></>
            : <span>同步失败</span>}
        </div>
      )}

      {/* Floating Word/Notion Mini Format Bar (ONLY when text is selected) */}
      {miniBar && (
        <div
          style={{ left: miniBar.left, top: miniBar.top }}
          onMouseDown={e => e.preventDefault()}
          className="ui-pop-in absolute z-30 flex -translate-x-1/2 items-center gap-0.5 rounded-lg border border-border bg-popover/98 px-1.5 py-1 text-xs text-foreground shadow-lg"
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
        aria-label="段落原位编辑"
        onInput={() => {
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
          if ((e.ctrlKey || e.metaKey) && (e.key === "s" || e.key === "S" || e.key === "Enter")) {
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
          onPointerDown={e => e.stopPropagation()}
          className="ui-pop-in absolute top-full left-0 z-30 mt-1.5 w-[min(25rem,calc(100vw-2rem))] rounded-lg border border-border bg-popover p-3 text-xs text-foreground shadow-lg"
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
