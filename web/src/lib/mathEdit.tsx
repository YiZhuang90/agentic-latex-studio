import { Check, ChevronDown, X } from "lucide-react";
import { useMemo, useRef, useState, type KeyboardEvent, type MutableRefObject, type ReactNode } from "react";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import type { Anchor, CiteOption } from "./contracts";
import { cn } from "./utils";

/* -------------------------------------------------------------------------- */
/*  LaTeX Math Symbol & Operator Tables                                       */
/* -------------------------------------------------------------------------- */

const GREEK_LOWER: Record<string, string> = {
  "\\alpha": "α", "\\beta": "β", "\\gamma": "γ", "\\delta": "δ",
  "\\epsilon": "ϵ", "\\varepsilon": "ε", "\\zeta": "ζ", "\\eta": "η",
  "\\theta": "θ", "\\vartheta": "ϑ", "\\iota": "ι", "\\kappa": "κ",
  "\\lambda": "λ", "\\mu": "μ", "\\nu": "ν", "\\xi": "ξ",
  "\\pi": "π", "\\varpi": "ϖ", "\\rho": "ρ", "\\varrho": "ϱ",
  "\\sigma": "σ", "\\varsigma": "ς", "\\tau": "τ", "\\upsilon": "υ",
  "\\phi": "ϕ", "\\varphi": "φ", "\\chi": "χ", "\\psi": "ψ", "\\omega": "ω",
  "\\ell": "ℓ", "\\hbar": "ℏ",
};

const GREEK_UPPER: Record<string, string> = {
  "\\Gamma": "Γ", "\\Delta": "Δ", "\\Theta": "Θ", "\\Lambda": "Λ",
  "\\Xi": "Ξ", "\\Pi": "Π", "\\Sigma": "Σ", "\\Upsilon": "Υ",
  "\\Phi": "Φ", "\\Psi": "Ψ", "\\Omega": "Ω",
};

const OPERATORS: Record<string, { glyph: string; spaced: boolean }> = {
  "\\times": { glyph: "×", spaced: true },
  "\\cdot": { glyph: "⋅", spaced: true },
  "\\pm": { glyph: "±", spaced: true },
  "\\mp": { glyph: "∓", spaced: true },
  "\\div": { glyph: "÷", spaced: true },
  "\\ast": { glyph: "∗", spaced: true },
  "\\star": { glyph: "⋆", spaced: true },
  "\\circ": { glyph: "∘", spaced: false },
  "\\bullet": { glyph: "•", spaced: true },
  "\\approx": { glyph: "≈", spaced: true },
  "\\sim": { glyph: "∼", spaced: true },
  "\\simeq": { glyph: "≃", spaced: true },
  "\\cong": { glyph: "≅", spaced: true },
  "\\equiv": { glyph: "≡", spaced: true },
  "\\propto": { glyph: "∝", spaced: true },
  "\\gtrsim": { glyph: "≳", spaced: true },
  "\\lesssim": { glyph: "≲", spaced: true },
  "\\gg": { glyph: "≫", spaced: true },
  "\\ll": { glyph: "≪", spaced: true },
  "\\le": { glyph: "≤", spaced: true },
  "\\leq": { glyph: "≤", spaced: true },
  "\\ge": { glyph: "≥", spaced: true },
  "\\geq": { glyph: "≥", spaced: true },
  "\\ne": { glyph: "≠", spaced: true },
  "\\neq": { glyph: "≠", spaced: true },
  "\\to": { glyph: "→", spaced: true },
  "\\rightarrow": { glyph: "→", spaced: true },
  "\\leftarrow": { glyph: "←", spaced: true },
  "\\leftrightarrow": { glyph: "↔", spaced: true },
  "\\Rightarrow": { glyph: "⇒", spaced: true },
  "\\Leftarrow": { glyph: "⇐", spaced: true },
  "\\Leftrightarrow": { glyph: "⇔", spaced: true },
  "\\mapsto": { glyph: "↦", spaced: true },
  "\\in": { glyph: "∈", spaced: true },
  "\\notin": { glyph: "∉", spaced: true },
  "\\subset": { glyph: "⊂", spaced: true },
  "\\subseteq": { glyph: "⊆", spaced: true },
  "\\cup": { glyph: "∪", spaced: true },
  "\\cap": { glyph: "∩", spaced: true },
  "\\sum": { glyph: "∑", spaced: true },
  "\\int": { glyph: "∫", spaced: true },
  "\\oint": { glyph: "∮", spaced: true },
  "\\prod": { glyph: "∏", spaced: true },
  "\\infty": { glyph: "∞", spaced: false },
  "\\partial": { glyph: "∂", spaced: false },
  "\\nabla": { glyph: "∇", spaced: false },
  "\\forall": { glyph: "∀", spaced: false },
  "\\exists": { glyph: "∃", spaced: false },
  "\\dots": { glyph: "…", spaced: false },
  "\\ldots": { glyph: "…", spaced: false },
  "\\cdots": { glyph: "⋯", spaced: false },
  "\\prime": { glyph: "′", spaced: false },
  "\\degree": { glyph: "°", spaced: false },
  "\\perp": { glyph: "⊥", spaced: true },
  "\\parallel": { glyph: "∥", spaced: true },
};

const GLYPH_TO_LATEX: Record<string, string> = {
  "×": "\\times",
  "⋅": "\\cdot",
  "±": "\\pm",
  "∓": "\\mp",
  "÷": "\\div",
  "∗": "\\ast",
  "⋆": "\\star",
  "∘": "\\circ",
  "•": "\\bullet",
  "≈": "\\approx",
  "∼": "\\sim",
  "≃": "\\simeq",
  "≅": "\\cong",
  "≡": "\\equiv",
  "∝": "\\propto",
  "≳": "\\gtrsim",
  "≲": "\\lesssim",
  "≫": "\\gg",
  "≪": "\\ll",
  "≤": "\\le",
  "≥": "\\ge",
  "≠": "\\neq",
  "→": "\\to",
  "←": "\\leftarrow",
  "↔": "\\leftrightarrow",
  "⇒": "\\Rightarrow",
  "⇐": "\\Leftarrow",
  "⇔": "\\Leftrightarrow",
  "↦": "\\mapsto",
  "∈": "\\in",
  "∉": "\\notin",
  "⊂": "\\subset",
  "⊆": "\\subseteq",
  "∪": "\\cup",
  "∩": "\\cap",
  "∑": "\\sum",
  "∫": "\\int",
  "∮": "\\oint",
  "∏": "\\prod",
  "∞": "\\infty",
  "∂": "\\partial",
  "∇": "\\nabla",
  "∀": "\\forall",
  "∃": "\\exists",
  "…": "\\ldots",
  "⋯": "\\cdots",
  "′": "\\prime",
  "°": "\\degree",
  "⊥": "\\perp",
  "∥": "\\parallel",
  "−": "-",
  "α": "\\alpha", "β": "\\beta", "γ": "\\gamma", "δ": "\\delta",
  "ϵ": "\\epsilon", "ε": "\\varepsilon", "ζ": "\\zeta", "η": "\\eta",
  "θ": "\\theta", "ϑ": "\\vartheta", "ι": "\\iota", "κ": "\\kappa",
  "λ": "\\lambda", "μ": "\\mu", "ν": "\\nu", "ξ": "\\xi",
  "π": "\\pi", "ϖ": "\\varpi", "ρ": "\\rho", "ϱ": "\\varrho",
  "σ": "\\sigma", "ς": "\\varsigma", "τ": "\\tau", "υ": "\\upsilon",
  "ϕ": "\\phi", "φ": "\\varphi", "χ": "\\chi", "ψ": "\\psi", "ω": "\\omega",
  "ℓ": "\\ell", "ℏ": "\\hbar",
  "Γ": "\\Gamma", "Δ": "\\Delta", "Θ": "\\Theta", "Λ": "\\Lambda",
  "Ξ": "\\Xi", "Π": "\\Pi", "Σ": "\\Sigma", "Υ": "\\Upsilon",
  "Φ": "\\Phi", "Ψ": "\\Psi", "Ω": "\\Omega",
};

const ASCII_SHORTHAND_TO_LATEX: Record<string, string> = {
  "<=": "\\le",
  ">=": "\\ge",
  "!=": "\\neq",
  "~=": "\\approx",
  "->": "\\to",
  "<-": "\\leftarrow",
  "=>": "\\Rightarrow",
  "+-": "\\pm",
  "*": "\\times",
  "<<": "\\ll",
  ">>": "\\gg",
};

const KNOWN_FUNCS = new Set([
  "\\sin", "\\cos", "\\tan", "\\cot", "\\sec", "\\csc",
  "\\arcsin", "\\arccos", "\\arctan", "\\sinh", "\\cosh", "\\tanh",
  "\\exp", "\\log", "\\ln", "\\lim", "\\max", "\\min", "\\sup", "\\inf",
  "\\det", "\\dim", "\\ker", "\\arg", "\\deg", "\\Pr",
]);

const STYLE_CMDS = new Set([
  "\\mathrm", "\\textit", "\\textbf", "\\textrm", "\\textsf", "\\texttt",
  "\\text", "\\mbox", "\\mathit", "\\mathbf", "\\mathcal", "\\mathbb", "\\boldsymbol", "\\bm",
]);

const SPACE_CMDS = new Set([
  "\\,", "\\;", "\\:", "\\!", "\\ ", "\\quad", "\\qquad", "\\enspace", "\\thinspace",
]);

const SIZE_PREFIX_CMDS = new Set([
  "\\big", "\\Big", "\\bigg", "\\Bigg",
  "\\bigl", "\\Bigl", "\\biggl", "\\Biggl",
  "\\bigr", "\\Bigr", "\\biggr", "\\Biggr",
  "\\displaystyle", "\\textstyle", "\\scriptstyle", "\\scriptscriptstyle", "\\limits",
]);

const DELIM_DISPLAY: Record<string, string> = {
  "(": "(", ")": ")", "[": "[", "]": "]", "|": "|",
  "\\{": "{", "\\}": "}", "\\|": "‖", "\\langle": "⟨", "\\rangle": "⟩",
  ".": "",
};

const ASCII_BINARY_OPS = new Set(["+", "-", "=", "<", ">"]);

/* -------------------------------------------------------------------------- */
/*  Palette Definitions (Common Operators / Structures + Common Symbols)      */
/* -------------------------------------------------------------------------- */

type StructureKind = "frac" | "sup" | "sub" | "sqrt" | "paren";

const STRUCTURE_BUTTONS: readonly {
  kind: StructureKind;
  label: string;
  texSnippet: string;
  cursorBack: number;
  title: string;
}[] = [
  { kind: "frac", label: "a/b", texSnippet: "\\frac{}{}", cursorBack: 3, title: "分式 \\frac{}{}" },
  { kind: "sup", label: "xⁿ", texSnippet: "^{}", cursorBack: 1, title: "上标 ^{}" },
  { kind: "sub", label: "xₙ", texSnippet: "_{}", cursorBack: 1, title: "下标 _{}" },
  { kind: "sqrt", label: "√", texSnippet: "\\sqrt{}", cursorBack: 1, title: "根号 \\sqrt{}" },
  { kind: "paren", label: "( )", texSnippet: "()", cursorBack: 1, title: "括号 ()" },
];

const OPERATOR_BUTTONS: readonly { label: string; latex: string; title: string }[] = [
  { label: "∑", latex: "\\sum", title: "求和 \\sum" },
  { label: "∫", latex: "\\int", title: "积分 \\int" },
  { label: "+", latex: "+", title: "加号 +" },
  { label: "−", latex: "-", title: "减号 -" },
  { label: "×", latex: "\\times", title: "乘号 \\times" },
  { label: "⋅", latex: "\\cdot", title: "点乘 \\cdot" },
  { label: "±", latex: "\\pm", title: "正负 \\pm" },
  { label: "/", latex: "/", title: "斜杠除 /" },
  { label: "=", latex: "=", title: "等于 =" },
  { label: "≠", latex: "\\neq", title: "不等于 \\neq" },
  { label: "≈", latex: "\\approx", title: "约等于 \\approx" },
  { label: "∼", latex: "\\sim", title: "量级相似 \\sim" },
  { label: "≤", latex: "\\le", title: "小于等于 \\le" },
  { label: "≥", latex: "\\ge", title: "大于等于 \\ge" },
  { label: "≲", latex: "\\lesssim", title: "约小于 \\lesssim" },
  { label: "≳", latex: "\\gtrsim", title: "约大于 \\gtrsim" },
  { label: "≪", latex: "\\ll", title: "远小于 \\ll" },
  { label: "≫", latex: "\\gg", title: "远大于 \\gg" },
  { label: "∝", latex: "\\propto", title: "正比于 \\propto" },
  { label: "→", latex: "\\to", title: "趋于 / 箭头 \\to" },
];

const COMMON_SYMBOL_BUTTONS: readonly { label: string; latex: string }[] = [
  { label: "α", latex: "\\alpha" }, { label: "β", latex: "\\beta" },
  { label: "γ", latex: "\\gamma" }, { label: "δ", latex: "\\delta" },
  { label: "ε", latex: "\\varepsilon" }, { label: "ζ", latex: "\\zeta" },
  { label: "η", latex: "\\eta" }, { label: "θ", latex: "\\theta" },
  { label: "κ", latex: "\\kappa" }, { label: "λ", latex: "\\lambda" },
  { label: "μ", latex: "\\mu" }, { label: "ν", latex: "\\nu" },
  { label: "ξ", latex: "\\xi" }, { label: "π", latex: "\\pi" },
  { label: "ρ", latex: "\\rho" }, { label: "σ", latex: "\\sigma" },
  { label: "τ", latex: "\\tau" }, { label: "φ", latex: "\\varphi" },
  { label: "χ", latex: "\\chi" }, { label: "ψ", latex: "\\psi" },
  { label: "ω", latex: "\\omega" },
  { label: "Γ", latex: "\\Gamma" }, { label: "Δ", latex: "\\Delta" },
  { label: "Θ", latex: "\\Theta" }, { label: "Λ", latex: "\\Lambda" },
  { label: "Π", latex: "\\Pi" }, { label: "Σ", latex: "\\Sigma" },
  { label: "Φ", latex: "\\Phi" }, { label: "Ω", latex: "\\Omega" },
  { label: "∂", latex: "\\partial" }, { label: "∇", latex: "\\nabla" },
  { label: "∞", latex: "\\infty" }, { label: "ℓ", latex: "\\ell" },
  { label: "°", latex: "\\degree" }, { label: "′", latex: "\\prime" },
  { label: "⋯", latex: "\\cdots" },
];

/* -------------------------------------------------------------------------- */
/*  Math AST Types                                                            */
/* -------------------------------------------------------------------------- */

export type MathNode =
  | { kind: "leaf"; id: string; value: string; numeric: boolean; upright?: boolean }
  | { kind: "op"; id: string; raw: string; glyph: string; spaced: boolean }
  | { kind: "symbol"; id: string; raw: string; glyph: string; italic: boolean }
  | { kind: "macro"; id: string; raw: string; display: string; expansion: MathNode[] }
  | { kind: "space"; raw: string }
  | { kind: "script"; base: MathNode; sub?: MathNode[]; sup?: MathNode[] }
  | { kind: "frac"; cmd: string; num: MathNode[]; den: MathNode[] }
  | { kind: "sqrt"; index?: MathNode[]; body: MathNode[] }
  | { kind: "style"; cmd: string; body: MathNode[] }
  | { kind: "paren"; open: string; close: string; sized: boolean; body: MathNode[] }
  | { kind: "raw"; raw: string };

interface SlotInfo {
  id: string;
  kind: "leaf" | "op" | "symbol" | "macro";
  display: string;
  raw: string;
}

interface ParseResult {
  nodes: MathNode[];
  supported: boolean;
  slotCount: number;
}

function nodesPlainText(nodes: MathNode[]): string {
  return nodes.map(node => {
    switch (node.kind) {
      case "leaf": return node.value;
      case "op": return node.glyph;
      case "symbol": return node.glyph;
      case "macro": return node.display;
      case "space": return "";
      case "script": {
        let s = nodesPlainText([node.base]);
        if (node.sub) s += `_${nodesPlainText(node.sub)}`;
        if (node.sup) s += `^${nodesPlainText(node.sup)}`;
        return s;
      }
      case "frac": return `${nodesPlainText(node.num)}/${nodesPlainText(node.den)}`;
      case "sqrt": return `√${nodesPlainText(node.body)}`;
      case "style": return nodesPlainText(node.body);
      case "paren": return `${DELIM_DISPLAY[node.open] ?? node.open}${nodesPlainText(node.body)}${DELIM_DISPLAY[node.close] ?? node.close}`;
      case "raw": return node.raw;
    }
  }).join("");
}

/* -------------------------------------------------------------------------- */
/*  LaTeX Math Tokenizer & Recursive-Descent Parser                           */
/* -------------------------------------------------------------------------- */

class MathParser {
  private src: string;
  private pos = 0;
  private slotSeq = 0;
  private macros: Record<string, string>;
  private depth: number;
  public supported = true;

  constructor(src: string, macros: Record<string, string>, depth = 0) {
    this.src = src;
    this.macros = macros;
    this.depth = depth;
  }

  get slotCount(): number {
    return this.slotSeq;
  }

  private eof(): boolean {
    return this.pos >= this.src.length;
  }

  private peek(): string {
    return this.src[this.pos] ?? "";
  }

  private skipWs() {
    while (this.pos < this.src.length && /\s/.test(this.src[this.pos])) this.pos++;
  }

  private nextSlotId(): string {
    return `slot_${this.slotSeq++}`;
  }

  private readCommand(): string {
    const start = this.pos;
    this.pos++; // skip '\'
    if (this.eof()) return "\\";
    const ch = this.src[this.pos];
    if (/[A-Za-z]/.test(ch)) {
      while (this.pos < this.src.length && /[A-Za-z]/.test(this.src[this.pos])) this.pos++;
    } else {
      this.pos++;
    }
    return this.src.slice(start, this.pos);
  }

  private readBracedRaw(): string | null {
    this.skipWs();
    if (this.peek() !== "{") return null;
    this.pos++; // skip '{'
    const start = this.pos;
    let depth = 1;
    while (this.pos < this.src.length && depth > 0) {
      const ch = this.src[this.pos];
      if (ch === "\\") {
        this.pos += 2;
        continue;
      }
      if (ch === "{") depth++;
      else if (ch === "}") depth--;
      this.pos++;
    }
    if (depth !== 0) {
      this.supported = false;
      return this.src.slice(start);
    }
    return this.src.slice(start, this.pos - 1);
  }

  private readBracketRaw(): string | null {
    this.skipWs();
    if (this.peek() !== "[") return null;
    this.pos++;
    const start = this.pos;
    let depth = 1;
    while (this.pos < this.src.length && depth > 0) {
      const ch = this.src[this.pos];
      if (ch === "\\") {
        this.pos += 2;
        continue;
      }
      if (ch === "[") depth++;
      else if (ch === "]") depth--;
      this.pos++;
    }
    if (depth !== 0) {
      this.supported = false;
      return this.src.slice(start);
    }
    return this.src.slice(start, this.pos - 1);
  }

  private readDelimToken(): string {
    this.skipWs();
    if (this.eof()) return "";
    if (this.peek() === "\\") return this.readCommand();
    return this.src[this.pos++];
  }

  private parseSubgroup(raw: string, upright = false): MathNode[] {
    if (raw.trim() === "") {
      return [{ kind: "leaf", id: this.nextSlotId(), value: "", numeric: false, upright }];
    }
    const sub = new MathParser(raw, this.macros, this.depth + 1);
    sub.slotSeq = this.slotSeq;
    const nodes = sub.parseSequence(undefined, upright);
    this.slotSeq = sub.slotSeq;
    if (!sub.supported) this.supported = false;
    return nodes;
  }

  private parseArgNodes(upright = false): MathNode[] {
    this.skipWs();
    if (this.peek() === "{") {
      const inner = this.readBracedRaw();
      return inner === null ? [] : this.parseSubgroup(inner, upright);
    }
    const atom = this.parseAtom(true, upright);
    return atom ? [atom] : [];
  }

  private canBeUnarySign(prev?: MathNode): boolean {
    if (!prev) return true;
    if (prev.kind === "op") return true;
    if (prev.kind === "space") return true;
    return false;
  }

  private parseAtom(allowUnary: boolean, upright: boolean): MathNode | null {
    this.skipWs();
    if (this.eof()) return null;
    const ch = this.peek();

    // Braced group as standalone atom
    if (ch === "{") {
      const inner = this.readBracedRaw();
      if (inner === null) return null;
      const nodes = this.parseSubgroup(inner, upright);
      if (nodes.length === 1) return nodes[0];
      return { kind: "paren", open: "", close: "", sized: false, body: nodes };
    }

    // Unary signed number (e.g. -3, +1.5)
    if (allowUnary && (ch === "-" || ch === "+")) {
      const m = this.src.slice(this.pos).match(/^([+-]\s*\d+(?:\.\d+)?)/);
      if (m) {
        const value = m[1].replace(/\s+/g, "");
        this.pos += m[1].length;
        return { kind: "leaf", id: this.nextSlotId(), value, numeric: true, upright: true };
      }
    }

    // Unsigned number (e.g. 2.5, 10, 0.028)
    if (/\d/.test(ch) || (ch === "." && /\d/.test(this.src[this.pos + 1] ?? ""))) {
      const m = this.src.slice(this.pos).match(/^(?:\d+(?:\.\d+)?|\.\d+)/);
      if (m) {
        this.pos += m[0].length;
        return { kind: "leaf", id: this.nextSlotId(), value: m[0], numeric: true, upright: true };
      }
    }

    // Latin letters (upright text words or variable identifier)
    if (/[A-Za-z]/.test(ch)) {
      const m = this.src.slice(this.pos).match(upright ? /^[A-Za-z0-9\s\-.,:/]+/ : /^[A-Za-z]+/);
      if (m) {
        const value = m[0];
        this.pos += value.length;
        return { kind: "leaf", id: this.nextSlotId(), value, numeric: false, upright };
      }
    }

    // Parenthesized groups (...) or [...]
    if (ch === "(" || ch === "[") {
      const open = ch;
      const close = ch === "(" ? ")" : "]";
      this.pos++;
      const body = this.parseSequence(close, upright);
      if (this.peek() === close) {
        this.pos++;
      } else {
        this.supported = false;
      }
      if (body.length === 0) {
        body.push({ kind: "leaf", id: this.nextSlotId(), value: "", numeric: false, upright });
      }
      return { kind: "paren", open, close, sized: false, body };
    }

    // Backslash commands
    if (ch === "\\") {
      const cmd = this.readCommand();

      if (cmd === "\\begin" || cmd === "\\end" || cmd === "\\\\") {
        this.supported = false;
        return { kind: "raw", raw: cmd };
      }

      if (cmd === "\\left") {
        const open = this.readDelimToken();
        const body = this.parseSequence("\\right", upright);
        let close = "";
        if (this.src.slice(this.pos).startsWith("\\right")) {
          this.pos += 6;
          close = this.readDelimToken();
        } else {
          this.supported = false;
        }
        if (body.length === 0) {
          body.push({ kind: "leaf", id: this.nextSlotId(), value: "", numeric: false, upright });
        }
        return { kind: "paren", open, close, sized: true, body };
      }

      if (cmd === "\\frac" || cmd === "\\dfrac" || cmd === "\\tfrac") {
        const num = this.parseArgNodes(false);
        const den = this.parseArgNodes(false);
        return { kind: "frac", cmd, num, den };
      }

      if (cmd === "\\sqrt") {
        const indexRaw = this.readBracketRaw();
        const index = indexRaw !== null ? this.parseSubgroup(indexRaw, false) : undefined;
        const body = this.parseArgNodes(false);
        return { kind: "sqrt", index, body };
      }

      if (STYLE_CMDS.has(cmd)) {
        const isText = cmd === "\\mathrm" || cmd === "\\textrm" || cmd === "\\text" || cmd === "\\mbox" || cmd === "\\textsf" || cmd === "\\texttt";
        const body = this.parseArgNodes(isText);
        return { kind: "style", cmd, body };
      }

      if (SPACE_CMDS.has(cmd) || SIZE_PREFIX_CMDS.has(cmd)) {
        return { kind: "space", raw: cmd };
      }

      if (cmd === "\\{" || cmd === "\\}" || cmd === "\\%") {
        return { kind: "symbol", id: this.nextSlotId(), raw: cmd, glyph: cmd[1], italic: false };
      }

      if (GREEK_LOWER[cmd]) {
        return { kind: "symbol", id: this.nextSlotId(), raw: cmd, glyph: GREEK_LOWER[cmd], italic: true };
      }

      if (GREEK_UPPER[cmd]) {
        return { kind: "symbol", id: this.nextSlotId(), raw: cmd, glyph: GREEK_UPPER[cmd], italic: false };
      }

      if (OPERATORS[cmd]) {
        const info = OPERATORS[cmd];
        return { kind: "op", id: this.nextSlotId(), raw: cmd, glyph: info.glyph, spaced: info.spaced };
      }

      if (KNOWN_FUNCS.has(cmd)) {
        return { kind: "symbol", id: this.nextSlotId(), raw: cmd, glyph: cmd.slice(1), italic: false };
      }

      // User / jfm.cls zero-arg preamble macro (e.g. \Rey -> \textit{Re}, \taud -> \tau_d)
      if (this.macros[cmd] && this.depth < 3) {
        const expanded = new MathParser(this.macros[cmd], this.macros, this.depth + 1);
        const expNodes = expanded.parseSequence(undefined, false);
        const display = nodesPlainText(expNodes) || cmd.slice(1);
        return { kind: "macro", id: this.nextSlotId(), raw: cmd, display, expansion: expNodes };
      }

      this.supported = false;
      return { kind: "raw", raw: cmd };
    }

    // ASCII operators / punctuation
    this.pos++;
    if (ch === "&") {
      this.supported = false;
      return { kind: "raw", raw: ch };
    }
    if (allowUnary && (ch === "-" || ch === "+")) {
      return { kind: "op", id: this.nextSlotId(), raw: ch, glyph: ch === "-" ? "−" : ch, spaced: false };
    }
    if (ASCII_BINARY_OPS.has(ch)) {
      return { kind: "op", id: this.nextSlotId(), raw: ch, glyph: ch === "-" ? "−" : ch, spaced: true };
    }
    if (ch === "/" || ch === "," || ch === ":" || ch === ";" || ch === "!" || ch === "|" || ch === "'" || ch === "%") {
      return {
        kind: "op",
        id: this.nextSlotId(),
        raw: ch,
        glyph: ch === "'" ? "′" : ch,
        spaced: ch === "," || ch === ";" || ch === ":",
      };
    }

    this.supported = false;
    return { kind: "raw", raw: ch };
  }

  parseSequence(stopToken?: string, upright = false): MathNode[] {
    const nodes: MathNode[] = [];
    while (!this.eof()) {
      this.skipWs();
      if (this.eof()) break;
      if (stopToken) {
        if (stopToken === "\\right" && this.src.slice(this.pos).startsWith("\\right") && !/[A-Za-z]/.test(this.src[this.pos + 6] ?? "")) {
          break;
        }
        if (stopToken.length === 1 && this.peek() === stopToken) break;
      }
      if (this.peek() === "}") {
        this.supported = false;
        this.pos++;
        break;
      }

      const prev = nodes[nodes.length - 1];
      const atom = this.parseAtom(this.canBeUnarySign(prev), upright);
      if (!atom) break;

      // Trailing subscripts / superscripts (_ and ^)
      let sub: MathNode[] | undefined;
      let sup: MathNode[] | undefined;
      while (!this.eof()) {
        this.skipWs();
        const next = this.peek();
        if (next === "_" && !sub) {
          this.pos++;
          sub = this.parseArgNodes(false);
        } else if (next === "^" && !sup) {
          this.pos++;
          sup = this.parseArgNodes(false);
        } else {
          break;
        }
      }

      if (sub || sup) {
        nodes.push({ kind: "script", base: atom, sub, sup });
      } else {
        nodes.push(atom);
      }
    }
    return nodes;
  }
}

export function parseMathAst(inner: string, macros: Record<string, string> = {}): ParseResult {
  const parser = new MathParser(inner.trim(), macros);
  const nodes = parser.parseSequence();
  return { nodes, supported: parser.supported, slotCount: parser.slotCount };
}

/* -------------------------------------------------------------------------- */
/*  Safe HTML Math Preview (for inline chips inside MixedProseEditor)         */
/* -------------------------------------------------------------------------- */

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderNodesToHtml(nodes: MathNode[], compact = false): string {
  return nodes.map(node => {
    switch (node.kind) {
      case "leaf": {
        const cls = !node.numeric && !node.upright ? "italic" : "not-italic";
        return `<span class="${cls}">${escapeHtml(node.value.replace(/^-/, "−"))}</span>`;
      }
      case "op":
        return `<span class="not-italic ${node.spaced ? (compact ? "mx-[0.14em]" : "mx-0.5") : ""}">${escapeHtml(node.glyph)}</span>`;
      case "symbol":
        return `<span class="${node.italic ? "italic" : "not-italic"}">${escapeHtml(node.glyph)}</span>`;
      case "macro":
        return renderNodesToHtml(node.expansion, compact);
      case "space":
        return compact ? "&#8201;" : `<span class="inline-block w-0.5"></span>`;
      case "script": {
        const base = renderNodesToHtml([node.base], compact);
        if (node.sub && node.sup) {
          return compact
            ? `<span class="inline-flex items-baseline whitespace-nowrap" style="line-height:0">${base}<span class="inline-flex flex-col text-[0.72em] ml-[1px]" style="line-height:0.95;vertical-align:baseline;position:relative;top:-0.08em"><span>${renderNodesToHtml(node.sup, compact)}</span><span>${renderNodesToHtml(node.sub, compact)}</span></span></span>`
            : `<span class="inline-flex items-baseline whitespace-nowrap">${base}<span class="inline-flex flex-col leading-none text-[0.72em] ml-[1px]"><sup>${renderNodesToHtml(node.sup, compact)}</sup><sub>${renderNodesToHtml(node.sub, compact)}</sub></span></span>`;
        }
        if (node.sup) {
          return compact
            ? `${base}<sup style="line-height:0;font-size:0.72em;vertical-align:baseline;position:relative;top:-0.38em">${renderNodesToHtml(node.sup, compact)}</sup>`
            : `<span class="inline-flex items-baseline whitespace-nowrap">${base}<sup class="relative -top-1 text-[0.75em] leading-none ml-[0.5px]">${renderNodesToHtml(node.sup, compact)}</sup></span>`;
        }
        if (node.sub) {
          return compact
            ? `${base}<sub style="line-height:0;font-size:0.72em;vertical-align:baseline;position:relative;top:0.22em">${renderNodesToHtml(node.sub, compact)}</sub>`
            : `<span class="inline-flex items-baseline whitespace-nowrap">${base}<sub class="relative -bottom-0.5 text-[0.75em] leading-none ml-[0.5px]">${renderNodesToHtml(node.sub, compact)}</sub></span>`;
        }
        return base;
      }
      case "frac":
        return `<span class="inline-flex flex-col items-center align-middle leading-none mx-0.5 text-[0.82em]"><span class="px-0.5">${renderNodesToHtml(node.num, compact)}</span><span class="h-px w-full bg-current opacity-80 my-[1px]"></span><span class="px-0.5">${renderNodesToHtml(node.den, compact)}</span></span>`;
      case "sqrt": {
        const idx = node.index ? `<sup class="text-[0.65em] mr-[1px]">${renderNodesToHtml(node.index, compact)}</sup>` : "";
        return compact
          ? `${idx}<span class="not-italic">√</span><span style="border-top:0.8px solid currentColor;padding:0 0.04em">${renderNodesToHtml(node.body, compact)}</span>`
          : `<span class="inline-flex items-baseline whitespace-nowrap">${idx}<span>√</span><span class="border-t border-current px-0.5">${renderNodesToHtml(node.body, compact)}</span></span>`;
      }
      case "style":
        return `<span class="${styleClassFor(node.cmd)}">${renderNodesToHtml(node.body, compact)}</span>`;
      case "paren": {
        const left = DELIM_DISPLAY[node.open] ?? node.open;
        const right = DELIM_DISPLAY[node.close] ?? node.close;
        return `${escapeHtml(left)}${renderNodesToHtml(node.body, compact)}${escapeHtml(right)}`;
      }
      case "raw":
        return `<span class="font-mono text-[0.85em]">${escapeHtml(node.raw)}</span>`;
    }
  }).join("");
}

export function renderMathPreviewHtml(inner: string, macros: Record<string, string> = {}, compact = false): string {
  const parsed = parseMathAst(inner, macros);
  if (!parsed.nodes.length) return escapeHtml(inner);
  return renderNodesToHtml(parsed.nodes, compact);
}

/* -------------------------------------------------------------------------- */
/*  Normalization & Serialization                                             */
/* -------------------------------------------------------------------------- */

function normalizeTypedMathToLatex(rawInput: string): string {
  const trimmed = rawInput.trim();
  if (!trimmed) return "";
  if (ASCII_SHORTHAND_TO_LATEX[trimmed]) return ASCII_SHORTHAND_TO_LATEX[trimmed];
  if (GLYPH_TO_LATEX[trimmed]) return GLYPH_TO_LATEX[trimmed];
  if (trimmed.startsWith("\\")) return trimmed;

  let out = "";
  for (let i = 0; i < rawInput.length; i++) {
    const ch = rawInput[i];
    const two = rawInput.slice(i, i + 2);
    if (ASCII_SHORTHAND_TO_LATEX[two]) {
      out += ASCII_SHORTHAND_TO_LATEX[two];
      if (/[A-Za-z]/.test(rawInput[i + 2] ?? "")) out += " ";
      i++;
      continue;
    }
    if (GLYPH_TO_LATEX[ch]) {
      const cmd = GLYPH_TO_LATEX[ch];
      out += cmd;
      if (cmd.startsWith("\\") && /[A-Za-z]/.test(rawInput[i + 1] ?? "")) out += " ";
      continue;
    }
    out += ch;
  }
  return out;
}

function normalizeSlotDisplay(typed: string): string {
  const t = typed.trim();
  if (ASCII_SHORTHAND_TO_LATEX[t]) {
    const cmd = ASCII_SHORTHAND_TO_LATEX[t];
    return OPERATORS[cmd]?.glyph ?? GREEK_LOWER[cmd] ?? GREEK_UPPER[cmd] ?? typed;
  }
  if (t.startsWith("\\")) {
    return OPERATORS[t]?.glyph ?? GREEK_LOWER[t] ?? GREEK_UPPER[t] ?? typed;
  }
  return typed;
}

function joinTexParts(parts: string[]): string {
  let out = "";
  for (const part of parts) {
    if (!part) continue;
    if (out && /\\[A-Za-z]+$/.test(out) && /^[A-Za-z]/.test(part)) {
      out += " " + part;
    } else if (out && /[A-Za-z0-9}\])]$/.test(out) && /^\\(?:approx|sim|simeq|gtrsim|lesssim|le|leq|ge|geq|ne|neq|to|rightarrow|leftarrow|in|equiv|propto|ll|gg|sum|int)$/.test(part)) {
      out += " " + part;
    } else if (out && /\\(?:approx|sim|simeq|gtrsim|lesssim|le|leq|ge|geq|ne|neq|to|rightarrow|leftarrow|in|equiv|propto|ll|gg|sum|int)$/.test(out) && !/^\s/.test(part)) {
      out += " " + part;
    } else {
      out += part;
    }
  }
  return out;
}

function serializeScriptArg(nodes: MathNode[], values: Record<string, string>, overrides?: Record<string, string>): string {
  const text = serializeMathAst(nodes, values, overrides);
  if (text.length === 1 && /^[A-Za-z0-9]$/.test(text)) return text;
  return `{${text}}`;
}

export function serializeMathAst(
  nodes: MathNode[],
  values: Record<string, string>,
  overrides?: Record<string, string>
): string {
  const parts = nodes.map(node => {
    switch (node.kind) {
      case "leaf": {
        if (overrides && node.id in overrides) return overrides[node.id];
        const val = values[node.id] ?? node.value;
        if (val === node.value) return node.value;
        return normalizeTypedMathToLatex(val);
      }
      case "op": {
        if (overrides && node.id in overrides) return overrides[node.id];
        const val = values[node.id] ?? node.glyph;
        const tex = val === node.glyph ? node.raw : normalizeTypedMathToLatex(val);
        if (!tex) return "";
        if (node.spaced && (tex === "=" || tex === "<" || tex === ">" || tex === "+" || tex === "-")) {
          return ` ${tex} `;
        }
        return tex;
      }
      case "symbol": {
        if (overrides && node.id in overrides) return overrides[node.id];
        const val = values[node.id] ?? node.glyph;
        return val === node.glyph ? node.raw : normalizeTypedMathToLatex(val);
      }
      case "macro": {
        if (overrides && node.id in overrides) return overrides[node.id];
        const val = values[node.id] ?? node.display;
        return val === node.display ? node.raw : normalizeTypedMathToLatex(val);
      }
      case "space":
      case "raw":
        return node.raw;
      case "script": {
        let s = serializeMathAst([node.base], values, overrides);
        if (node.sub) s += `_${serializeScriptArg(node.sub, values, overrides)}`;
        if (node.sup) s += `^${serializeScriptArg(node.sup, values, overrides)}`;
        return s;
      }
      case "frac":
        return `${node.cmd}{${serializeMathAst(node.num, values, overrides)}}{${serializeMathAst(node.den, values, overrides)}}`;
      case "sqrt": {
        const idx = node.index ? `[${serializeMathAst(node.index, values, overrides)}]` : "";
        return `\\sqrt${idx}{${serializeMathAst(node.body, values, overrides)}}`;
      }
      case "style":
        return `${node.cmd}{${serializeMathAst(node.body, values, overrides)}}`;
      case "paren": {
        const inner = serializeMathAst(node.body, values, overrides);
        if (!node.open && !node.close) return `{${inner}}`;
        if (node.sized) return `\\left${node.open}${inner}\\right${node.close}`;
        return `${node.open}${inner}${node.close}`;
      }
    }
  });
  return joinTexParts(parts).replace(/\s{2,}/g, " ").trim();
}

function collectSlots(nodes: MathNode[], out: SlotInfo[] = []): SlotInfo[] {
  for (const node of nodes) {
    switch (node.kind) {
      case "leaf":
        out.push({ id: node.id, kind: "leaf", display: node.value, raw: node.value });
        break;
      case "op":
        out.push({ id: node.id, kind: "op", display: node.glyph, raw: node.raw });
        break;
      case "symbol":
        out.push({ id: node.id, kind: "symbol", display: node.glyph, raw: node.raw });
        break;
      case "macro":
        out.push({ id: node.id, kind: "macro", display: node.display, raw: node.raw });
        break;
      case "script":
        collectSlots([node.base], out);
        if (node.sub) collectSlots(node.sub, out);
        if (node.sup) collectSlots(node.sup, out);
        break;
      case "frac":
        collectSlots(node.num, out);
        collectSlots(node.den, out);
        break;
      case "sqrt":
        if (node.index) collectSlots(node.index, out);
        collectSlots(node.body, out);
        break;
      case "style":
      case "paren":
        collectSlots(node.body, out);
        break;
    }
  }
  return out;
}

function slotDefaultsFromList(slots: SlotInfo[]): Record<string, string> {
  const map: Record<string, string> = {};
  for (const s of slots) map[s.id] = s.display;
  return map;
}

/* -------------------------------------------------------------------------- */
/*  Visual Math Renderer (Interactive Slots + Read-Only Preview)              */
/* -------------------------------------------------------------------------- */

function styleClassFor(cmd: string): string {
  switch (cmd) {
    case "\\mathrm":
    case "\\textrm":
    case "\\text":
    case "\\mbox":
      return "not-italic font-serif";
    case "\\textit":
    case "\\mathit":
      return "italic font-serif";
    case "\\textbf":
    case "\\mathbf":
    case "\\boldsymbol":
    case "\\bm":
      return "font-bold";
    case "\\textsf":
      return "not-italic font-sans";
    case "\\texttt":
      return "not-italic font-mono text-[0.9em]";
    default:
      return "";
  }
}

interface RenderCtx {
  interactive: boolean;
  values: Record<string, string>;
  slotOrder: string[];
  activeSlotId: string | null;
  slotRefs: MutableRefObject<(HTMLInputElement | null)[]>;
  disabled: boolean;
  onFocusSlot: (id: string) => void;
  onChangeSlot: (id: string, next: string) => void;
  onDeleteEmptySlot: (id: string, slotIndex: number) => void;
  onSubmit: () => void;
}

function renderSlotInput(
  key: string,
  id: string,
  val: string,
  italic: boolean,
  variant: "leaf" | "op" | "symbol" | "macro",
  title: string | undefined,
  extraMargin: string,
  small: boolean,
  ctx: RenderCtx
): ReactNode {
  const slotIndex = ctx.slotOrder.indexOf(id);
  const isEmpty = val === "";
  const isActive = ctx.activeSlotId === id;
  return (
    <span key={key} className={cn("relative inline-grid items-center align-baseline", extraMargin)}>
      <span
        aria-hidden
        className={cn(
          "col-start-1 row-start-1 invisible whitespace-pre px-0.5 font-serif",
          small ? "text-[11px] leading-tight" : "text-[15px] leading-snug",
          italic ? "italic" : "not-italic"
        )}
      >
        {val || "□"}
      </span>
      <input
        id={slotIndex === 0 ? "direct-edit-input" : undefined}
        ref={el => { if (slotIndex >= 0) ctx.slotRefs.current[slotIndex] = el; }}
        type="text"
        size={1}
        title={title}
        aria-label={`公式项 ${slotIndex + 1}`}
        placeholder={isEmpty ? "□" : undefined}
        value={val}
        disabled={ctx.disabled}
        onFocus={() => ctx.onFocusSlot(id)}
        onChange={event => ctx.onChangeSlot(id, event.target.value)}
        onKeyDown={(event: KeyboardEvent<HTMLInputElement>) => {
          if (event.key === "Enter" && !event.nativeEvent.isComposing) {
            event.preventDefault();
            ctx.onSubmit();
            return;
          }
          const el = event.currentTarget;
          if (event.key === "Backspace" && el.value === "" && ctx.slotOrder.length > 1) {
            event.preventDefault();
            ctx.onDeleteEmptySlot(id, slotIndex);
            return;
          }
          if (event.key === "ArrowLeft" && el.selectionStart === 0 && el.selectionEnd === 0 && slotIndex > 0) {
            const prev = ctx.slotRefs.current[slotIndex - 1];
            if (prev) {
              event.preventDefault();
              prev.focus();
              const end = prev.value.length;
              prev.setSelectionRange(end, end);
            }
          } else if (
            event.key === "ArrowRight"
            && el.selectionStart === el.value.length
            && el.selectionEnd === el.value.length
            && slotIndex >= 0
            && slotIndex < ctx.slotOrder.length - 1
          ) {
            const next = ctx.slotRefs.current[slotIndex + 1];
            if (next) {
              event.preventDefault();
              next.focus();
              next.setSelectionRange(0, 0);
            }
          }
        }}
        className={cn(
          "col-start-1 row-start-1 w-full min-w-0 rounded-xs border-0 border-b bg-transparent px-0.5 text-center font-serif text-foreground transition-colors focus:border-solid focus:border-primary focus:bg-primary/12 focus:outline-none disabled:opacity-50",
          variant === "leaf"
            ? isEmpty
              ? "border-dashed border-primary/70 bg-primary/8 placeholder:text-primary/50"
              : "border-dashed border-primary/45 hover:border-primary"
            : "border-transparent hover:border-amber-400/70",
          isActive && "border-solid border-primary bg-primary/12",
          small ? "h-4 text-[11px] leading-none" : "h-5 text-[15px] leading-none",
          italic ? "italic" : "not-italic"
        )}
      />
    </span>
  );
}

function renderNodes(nodes: MathNode[], ctx: RenderCtx, keyPrefix: string, small = false): ReactNode {
  return nodes.map((node, index) => {
    const key = `${keyPrefix}-${index}`;
    switch (node.kind) {
      case "leaf": {
        const val = ctx.values[node.id] ?? node.value;
        const italic = !node.numeric && !node.upright;
        if (!ctx.interactive) {
          return (
            <span key={key} className={cn("inline-block px-[0.5px]", italic ? "italic" : "not-italic")}>
              {val.replace(/^-/, "−")}
            </span>
          );
        }
        return renderSlotInput(key, node.id, val, italic, "leaf", undefined, "", small, ctx);
      }
      case "op": {
        const val = ctx.values[node.id] ?? node.glyph;
        if (!ctx.interactive) {
          return (
            <span
              key={key}
              className={cn(
                "inline-block select-none font-serif not-italic text-foreground/90",
                node.spaced ? "mx-1" : "mx-[1px]"
              )}
            >
              {node.glyph}
            </span>
          );
        }
        return renderSlotInput(
          key,
          node.id,
          val,
          false,
          "op",
          `算子 ${node.raw}（可直接改写或点击下方算子替换）`,
          node.spaced ? "mx-0.5" : "",
          small,
          ctx
        );
      }
      case "symbol": {
        const val = ctx.values[node.id] ?? node.glyph;
        if (!ctx.interactive) {
          return (
            <span key={key} className={cn("inline-block font-serif text-foreground", node.italic ? "italic" : "not-italic")}>
              {node.glyph}
            </span>
          );
        }
        return renderSlotInput(
          key,
          node.id,
          val,
          node.italic,
          "symbol",
          `符号 ${node.raw}（可直接改写或点击常见符号替换）`,
          "",
          small,
          ctx
        );
      }
      case "macro": {
        const val = ctx.values[node.id] ?? node.display;
        if (!ctx.interactive) {
          return (
            <span key={key} className="inline-flex items-baseline font-serif text-foreground">
              {renderNodes(node.expansion, { ...ctx, interactive: false }, `${key}-m`, small)}
            </span>
          );
        }
        return renderSlotInput(
          key,
          node.id,
          val,
          true,
          "macro",
          `宏 ${node.raw}（未修改将原样保留，点击符号栏可替换）`,
          "",
          small,
          ctx
        );
      }
      case "space":
        return <span key={key} className="inline-block w-1" />;
      case "script":
        return (
          <span key={key} className="inline-flex items-baseline whitespace-nowrap">
            {renderNodes([node.base], ctx, `${key}-b`, small)}
            {node.sub && node.sup ? (
              <span className="ml-[1px] inline-flex flex-col items-start justify-center leading-none">
                <sup className="-mb-0.5 text-[0.75em] leading-none">{renderNodes(node.sup, ctx, `${key}-sup`, true)}</sup>
                <sub className="mt-0.5 text-[0.75em] leading-none">{renderNodes(node.sub, ctx, `${key}-sub`, true)}</sub>
              </span>
            ) : node.sup ? (
              <sup className="relative -top-1.5 ml-[1px] inline-flex items-baseline text-[0.75em] leading-none">
                {renderNodes(node.sup, ctx, `${key}-sup`, true)}
              </sup>
            ) : node.sub ? (
              <sub className="relative -bottom-1 ml-[1px] inline-flex items-baseline text-[0.75em] leading-none">
                {renderNodes(node.sub, ctx, `${key}-sub`, true)}
              </sub>
            ) : null}
          </span>
        );
      case "frac":
        return (
          <span key={key} className="mx-1 inline-flex flex-col items-center align-middle leading-none">
            <span className="flex items-baseline justify-center px-1 pb-0.5">
              {renderNodes(node.num, ctx, `${key}-n`, true)}
            </span>
            <span className="h-px w-full min-w-5 bg-foreground/80" />
            <span className="flex items-baseline justify-center px-1 pt-0.5">
              {renderNodes(node.den, ctx, `${key}-d`, true)}
            </span>
          </span>
        );
      case "sqrt":
        return (
          <span key={key} className="mx-0.5 inline-flex items-stretch">
            {node.index && (
              <sup className="mr-0.5 self-start text-[0.65em] leading-none">
                {renderNodes(node.index, ctx, `${key}-idx`, true)}
              </sup>
            )}
            <span className="select-none font-serif text-base leading-none text-foreground">√</span>
            <span className="inline-flex items-baseline border-t border-foreground/80 px-1 pt-0.5">
              {renderNodes(node.body, ctx, `${key}-sq`, small)}
            </span>
          </span>
        );
      case "style":
        return (
          <span key={key} className={cn("inline-flex items-baseline", styleClassFor(node.cmd))}>
            {renderNodes(node.body, ctx, `${key}-st`, small)}
          </span>
        );
      case "paren": {
        const left = DELIM_DISPLAY[node.open] ?? node.open;
        const right = DELIM_DISPLAY[node.close] ?? node.close;
        return (
          <span key={key} className="inline-flex items-baseline">
            {left && <span className="select-none font-serif not-italic text-foreground/85">{left}</span>}
            {renderNodes(node.body, ctx, `${key}-p`, small)}
            {right && <span className="select-none font-serif not-italic text-foreground/85">{right}</span>}
          </span>
        );
      }
      case "raw":
        return (
          <span key={key} className="mx-0.5 rounded bg-muted px-1 font-mono text-xs text-muted-foreground">
            {node.raw}
          </span>
        );
    }
  });
}

/* -------------------------------------------------------------------------- */
/*  VisualMathEditor Component                                                */
/* -------------------------------------------------------------------------- */

function extractFallbackMath(anchor: Anchor): { delim: [string, string]; inner: string } {
  if (anchor.math_delim && anchor.math_inner !== undefined) {
    return { delim: anchor.math_delim, inner: anchor.math_inner };
  }
  const raw = (anchor.phrase_tex ?? anchor.tex_snippet ?? "").trim();
  if (raw.startsWith("$$") && raw.endsWith("$$") && raw.length >= 4) {
    return { delim: ["$$", "$$"], inner: raw.slice(2, -2) };
  }
  if (raw.startsWith("$") && raw.endsWith("$") && raw.length >= 2) {
    return { delim: ["$", "$"], inner: raw.slice(1, -1) };
  }
  if (raw.startsWith("\\(") && raw.endsWith("\\)") && raw.length >= 4) {
    return { delim: ["\\(", "\\)"], inner: raw.slice(2, -2) };
  }
  if (raw.startsWith("\\[") && raw.endsWith("\\]") && raw.length >= 4) {
    return { delim: ["\\[", "\\]"], inner: raw.slice(2, -2) };
  }
  return { delim: ["$", "$"], inner: raw };
}

export function VisualMathEditor({
  anchor,
  disabled,
  onSave,
}: {
  anchor: Anchor;
  disabled: boolean;
  onSave: (replacement: string) => void;
}) {
  const macros = anchor.math_macros ?? {};
  const { delim, inner: initialInner } = useMemo(() => extractFallbackMath(anchor), [anchor]);
  const initialParsed = useMemo(() => parseMathAst(initialInner, macros), [initialInner, macros]);
  const canUseVisualInitial = initialParsed.supported && initialParsed.slotCount > 0;

  const [mode, setMode] = useState<"visual" | "tex">(canUseVisualInitial ? "visual" : "tex");
  const [astNodes, setAstNodes] = useState<MathNode[]>(initialParsed.nodes);
  const [slotValues, setSlotValues] = useState<Record<string, string>>(() =>
    slotDefaultsFromList(collectSlots(initialParsed.nodes))
  );
  const [visualDirty, setVisualDirty] = useState(false);
  const [texInner, setTexInner] = useState(initialInner);
  const [activeSlotId, setActiveSlotId] = useState<string | null>(null);
  const [showSymbols, setShowSymbols] = useState(false);

  const slotRefs = useRef<(HTMLInputElement | null)[]>([]);
  const texInputRef = useRef<HTMLInputElement>(null);

  const slots = useMemo(() => collectSlots(astNodes), [astNodes]);
  const slotOrder = useMemo(() => slots.map(s => s.id), [slots]);
  const slotMap = useMemo(() => new Map(slots.map(s => [s.id, s])), [slots]);
  const livePreviewParsed = useMemo(() => parseMathAst(texInner, macros), [texInner, macros]);

  const macroButtons = useMemo(() => {
    return Object.entries(macros)
      .filter(([cmd]) => cmd.startsWith("\\") && cmd.length > 1)
      .map(([cmd, body]) => {
        const parsed = parseMathAst(body, macros);
        const label = nodesPlainText(parsed.nodes) || cmd.slice(1);
        return { cmd, label };
      });
  }, [macros]);

  const currentInner = mode === "visual"
    ? (visualDirty ? serializeMathAst(astNodes, slotValues) : initialInner)
    : texInner;

  function submit() {
    if (disabled) return;
    const trimmed = currentInner.trim();
    if (!trimmed) return;
    onSave(`${delim[0]}${trimmed}${delim[1]}`);
  }

  function applyVisualAstTex(nextTex: string, focusTarget: number | "first-empty" | "end" = "end") {
    const clean = nextTex.trim();
    setTexInner(clean);
    setVisualDirty(clean !== initialInner.trim());
    const reparsed = parseMathAst(clean, macros);
    const nextSlots = collectSlots(reparsed.nodes);
    if (reparsed.supported && nextSlots.length > 0) {
      setAstNodes(reparsed.nodes);
      setSlotValues(slotDefaultsFromList(nextSlots));
      const targetIdx = focusTarget === "first-empty"
        ? Math.max(0, nextSlots.findIndex(s => s.display === ""))
        : focusTarget === "end"
          ? nextSlots.length - 1
          : Math.min(Math.max(0, focusTarget), nextSlots.length - 1);
      setActiveSlotId(nextSlots[targetIdx]?.id ?? null);
      requestAnimationFrame(() => {
        const el = slotRefs.current[targetIdx];
        if (!el) return;
        el.focus();
        const end = el.value.length;
        try { el.setSelectionRange(end, end); } catch { /* ignore */ }
      });
    } else {
      setMode("tex");
      requestAnimationFrame(() => texInputRef.current?.focus());
    }
  }

  function switchToTex() {
    if (mode === "tex") return;
    const synced = visualDirty ? serializeMathAst(astNodes, slotValues) : initialInner;
    setTexInner(synced);
    setMode("tex");
    requestAnimationFrame(() => {
      const el = texInputRef.current;
      if (!el) return;
      el.focus();
      const len = el.value.length;
      el.setSelectionRange(len, len);
    });
  }

  function switchToVisual() {
    if (mode === "visual") return;
    const reparsed = parseMathAst(texInner, macros);
    const nextSlots = collectSlots(reparsed.nodes);
    if (!reparsed.supported || nextSlots.length === 0) return;
    setAstNodes(reparsed.nodes);
    setSlotValues(slotDefaultsFromList(nextSlots));
    setVisualDirty(texInner.trim() !== initialInner.trim());
    setMode("visual");
    setActiveSlotId(nextSlots[0]?.id ?? null);
    requestAnimationFrame(() => slotRefs.current[0]?.focus());
  }

  function insertIntoTexInput(snippet: string, cursorBack = 0) {
    const input = texInputRef.current;
    if (!input) {
      setTexInner(prev => prev + snippet);
      return;
    }
    const start = input.selectionStart ?? texInner.length;
    const end = input.selectionEnd ?? texInner.length;
    const before = texInner.slice(0, start);
    const after = texInner.slice(end);
    const needsLeadSpace = Boolean(before && /\\[A-Za-z]+$/.test(before) && /^[A-Za-z]/.test(snippet));
    const needsTrailSpace = Boolean(snippet.startsWith("\\") && /[A-Za-z]$/.test(snippet) && /^[A-Za-z]/.test(after));
    const inserted = `${needsLeadSpace ? " " : ""}${snippet}${needsTrailSpace ? " " : ""}`;
    const next = before + inserted + after;
    setTexInner(next);
    const caret = start + inserted.length - cursorBack - (needsTrailSpace ? 1 : 0);
    requestAnimationFrame(() => {
      input.focus();
      input.setSelectionRange(caret, caret);
    });
  }

  function currentSlotLatex(slot: SlotInfo): string {
    const val = slotValues[slot.id] ?? slot.display;
    if (val === slot.display) return slot.raw;
    return normalizeTypedMathToLatex(val);
  }

  function handleStructureClick(btn: (typeof STRUCTURE_BUTTONS)[number]) {
    if (disabled) return;
    if (mode === "tex") {
      insertIntoTexInput(btn.texSnippet, btn.cursorBack);
      return;
    }
    const active = activeSlotId ? slotMap.get(activeSlotId) : undefined;
    const activeIdx = active ? slotOrder.indexOf(active.id) : -1;
    if (active && (active.kind === "leaf" || active.kind === "symbol" || active.kind === "macro")) {
      const baseTex = currentSlotLatex(active);
      if (baseTex) {
        const wrapped = btn.kind === "sup" ? `${baseTex}^{}`
          : btn.kind === "sub" ? `${baseTex}_{}`
          : btn.kind === "frac" ? `\\frac{${baseTex}}{}`
          : btn.kind === "sqrt" ? `\\sqrt{${baseTex}}`
          : `(${baseTex})`;
        const nextTex = serializeMathAst(astNodes, slotValues, { [active.id]: wrapped });
        applyVisualAstTex(nextTex, btn.kind === "sqrt" || btn.kind === "paren" ? activeIdx : "first-empty");
        return;
      }
      const nextTex = serializeMathAst(astNodes, slotValues, { [active.id]: btn.texSnippet });
      applyVisualAstTex(nextTex, "first-empty");
      return;
    }
    if (active) {
      const baseTex = currentSlotLatex(active);
      const nextTex = serializeMathAst(astNodes, slotValues, { [active.id]: `${baseTex} ${btn.texSnippet}` });
      applyVisualAstTex(nextTex, "first-empty");
      return;
    }
    const base = visualDirty ? serializeMathAst(astNodes, slotValues) : initialInner;
    applyVisualAstTex(`${base} ${btn.texSnippet}`, "first-empty");
  }

  function handleOperatorClick(latex: string) {
    if (disabled) return;
    if (mode === "tex") {
      insertIntoTexInput(latex, 0);
      return;
    }
    const active = activeSlotId ? slotMap.get(activeSlotId) : undefined;
    const activeIdx = active ? slotOrder.indexOf(active.id) : -1;
    if (active?.kind === "op") {
      const nextTex = serializeMathAst(astNodes, slotValues, { [active.id]: latex });
      applyVisualAstTex(nextTex, activeIdx);
      return;
    }
    if (active) {
      const baseTex = currentSlotLatex(active);
      const sep = baseTex && /\\[A-Za-z]+$/.test(baseTex) && /^[A-Za-z]/.test(latex) ? " " : " ";
      const nextTex = serializeMathAst(astNodes, slotValues, { [active.id]: `${baseTex}${sep}${latex}` });
      applyVisualAstTex(nextTex, activeIdx + 1);
      return;
    }
    const base = visualDirty ? serializeMathAst(astNodes, slotValues) : initialInner;
    applyVisualAstTex(`${base} ${latex}`, "end");
  }

  function handleSymbolClick(latex: string) {
    if (disabled) return;
    if (mode === "tex") {
      insertIntoTexInput(latex, 0);
      return;
    }
    const active = activeSlotId ? slotMap.get(activeSlotId) : undefined;
    const activeIdx = active ? slotOrder.indexOf(active.id) : -1;
    if (active && (active.kind === "symbol" || active.kind === "macro" || (active.kind === "leaf" && (slotValues[active.id] ?? active.display) === ""))) {
      const nextTex = serializeMathAst(astNodes, slotValues, { [active.id]: latex });
      applyVisualAstTex(nextTex, activeIdx);
      return;
    }
    if (active) {
      const baseTex = currentSlotLatex(active);
      const nextTex = serializeMathAst(astNodes, slotValues, { [active.id]: `${baseTex} ${latex}` });
      applyVisualAstTex(nextTex, activeIdx + 1);
      return;
    }
    const base = visualDirty ? serializeMathAst(astNodes, slotValues) : initialInner;
    applyVisualAstTex(`${base} ${latex}`, "end");
  }

  function handleSlotChange(id: string, rawNext: string) {
    const slot = slotMap.get(id);
    const displayNext = slot && (slot.kind === "op" || slot.kind === "symbol")
      ? normalizeSlotDisplay(rawNext)
      : rawNext;
    setVisualDirty(true);
    setSlotValues(prev => ({ ...prev, [id]: displayNext }));
  }

  function handleDeleteEmptySlot(id: string, slotIndex: number) {
    const nextTex = serializeMathAst(astNodes, slotValues, { [id]: "" });
    applyVisualAstTex(nextTex, Math.max(0, slotIndex - 1));
  }

  const canSwitchVisual = mode === "tex" && livePreviewParsed.supported && livePreviewParsed.slotCount > 0;
  const openBadge = delim[0].trim();
  const closeBadge = delim[1].trim();

  const paletteBar = (
    <div className="space-y-1.5 border-t border-border/60 pt-1.5">
      {/* Row 1: Common Structures + Common Operators + [常见符号 ▾] */}
      <div className="flex flex-wrap items-center gap-1">
        {STRUCTURE_BUTTONS.map(btn => (
          <button
            key={btn.kind}
            type="button"
            title={btn.title}
            disabled={disabled}
            onMouseDown={e => e.preventDefault()}
            onClick={() => handleStructureClick(btn)}
            className="h-6 rounded border border-border/80 bg-muted/45 px-1.5 font-serif text-[11px] font-medium text-foreground transition-colors hover:border-primary/50 hover:bg-primary/12 disabled:opacity-45"
          >
            {btn.label}
          </button>
        ))}
        <span aria-hidden className="mx-0.5 h-3.5 w-px bg-border/80" />
        {OPERATOR_BUTTONS.map(btn => (
          <button
            key={btn.latex}
            type="button"
            title={btn.title}
            disabled={disabled}
            onMouseDown={e => e.preventDefault()}
            onClick={() => handleOperatorClick(btn.latex)}
            className="h-6 min-w-6 rounded border border-border/75 bg-card px-1 font-serif text-xs text-foreground transition-colors hover:border-primary/50 hover:bg-primary/12 disabled:opacity-45"
          >
            {btn.label}
          </button>
        ))}
        <button
          type="button"
          aria-expanded={showSymbols}
          disabled={disabled}
          onMouseDown={e => e.preventDefault()}
          onClick={() => setShowSymbols(s => !s)}
          className={cn(
            "ml-auto inline-flex h-6 items-center gap-0.5 rounded border px-1.5 text-[11px] font-medium transition-colors disabled:opacity-45",
            showSymbols
              ? "border-border bg-card text-foreground shadow-xs ring-1 ring-border"
              : "border-border/80 bg-muted/50 text-muted-foreground hover:text-foreground"
          )}
        >
          <span>常见符号</span>
          <ChevronDown className={cn("size-3 transition-transform duration-200", showSymbols && "rotate-180")} strokeWidth={2} />
        </button>
      </div>

      {/* Row 2: Smooth Pure-CSS Accordion Common Symbols & Manuscript Macros Palette */}
      <div className="ui-accordion" data-open={showSymbols ? "true" : "false"}>
        <div>
          <div className="space-y-1.5 rounded-md border border-border bg-muted/40 p-1.5">
            {macroButtons.length > 0 && (
              <div className="space-y-1">
                <span className="block text-[10px] font-medium text-muted-foreground">稿件自定义符号</span>
                <div className="flex flex-wrap gap-1">
                  {macroButtons.map(m => (
                    <button
                      key={m.cmd}
                      type="button"
                      title={m.cmd}
                      disabled={disabled || !showSymbols}
                      onMouseDown={e => e.preventDefault()}
                      onClick={() => handleSymbolClick(m.cmd)}
                      className="h-6 rounded border border-input bg-card px-1.5 font-serif text-xs italic text-foreground transition-colors hover:bg-accent disabled:opacity-45"
                    >
                      {m.label}
                    </button>
                  ))}
                </div>
              </div>
            )}
            <div className="space-y-1">
              {macroButtons.length > 0 && (
                <span className="block text-[10px] font-medium text-muted-foreground">常用希腊字母与物理符号</span>
              )}
              <div className="flex flex-wrap gap-1">
                {COMMON_SYMBOL_BUTTONS.map(sym => (
                  <button
                    key={sym.latex}
                    type="button"
                    title={sym.latex}
                    disabled={disabled || !showSymbols}
                    onMouseDown={e => e.preventDefault()}
                    onClick={() => handleSymbolClick(sym.latex)}
                    className="h-6 min-w-6 rounded border border-border bg-card px-1 font-serif text-xs text-foreground transition-colors hover:bg-accent disabled:opacity-45"
                  >
                    {sym.label}
                  </button>
                ))}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );

  return mode === "visual" ? (
    <div className="space-y-2">
      <div className="flex items-center gap-1.5">
        <div className="flex min-h-8 min-w-0 flex-1 flex-wrap items-center justify-center gap-y-1 rounded-md border border-border/75 bg-muted/35 px-2.5 py-1 font-serif text-[15px]">
          {renderNodes(astNodes, {
            interactive: true,
            values: slotValues,
            slotOrder,
            activeSlotId,
            slotRefs,
            disabled,
            onFocusSlot: setActiveSlotId,
            onChangeSlot: handleSlotChange,
            onDeleteEmptySlot: handleDeleteEmptySlot,
            onSubmit: submit,
          }, "v")}
        </div>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          title="切换至 TeX 源码编辑"
          className="h-7 shrink-0 px-1.5 font-mono text-[11px] text-muted-foreground hover:text-foreground"
          disabled={disabled}
          onClick={switchToTex}
        >
          TeX
        </Button>
        <Button
          variant="brand"
          size="sm"
          className="h-7 shrink-0 px-2.5 text-xs"
          disabled={disabled || !currentInner.trim()}
          onClick={submit}
        >
          确认
        </Button>
      </div>
      {paletteBar}
    </div>
  ) : (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-medium text-muted-foreground">
          公式 TeX 直改（实时渲染预览）
        </span>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          className="h-5 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
          disabled={disabled || !canSwitchVisual}
          title={canSwitchVisual ? "切换回可视化直改" : "当前含复杂宏或结构，请在 TeX 模式编辑"}
          onClick={switchToVisual}
        >
          可视化
        </Button>
      </div>
      <form
        className="space-y-2"
        onSubmit={event => {
          event.preventDefault();
          submit();
        }}
      >
        <div
          aria-label="公式实时渲染预览"
          className="flex min-h-10 flex-wrap items-center justify-center rounded-md border border-border/80 bg-muted/45 px-2.5 py-2 font-serif text-base text-foreground"
        >
          {texInner.trim()
            ? renderNodes(livePreviewParsed.nodes, {
              interactive: false,
              values: {},
              slotOrder: [],
              activeSlotId: null,
              slotRefs,
              disabled: true,
              onFocusSlot: () => {},
              onChangeSlot: () => {},
              onDeleteEmptySlot: () => {},
              onSubmit: () => {},
            }, "p")
            : <span className="font-sans text-xs text-muted-foreground">输入 LaTeX 公式内容…</span>}
        </div>
        <div className="flex items-center gap-1.5">
          {openBadge.length <= 2 && (
            <span className="shrink-0 select-none font-mono text-xs text-muted-foreground" aria-hidden>
              {openBadge}
            </span>
          )}
          <Input
            id="direct-edit-input"
            ref={texInputRef}
            aria-label="公式 LaTeX 内容"
            value={texInner}
            disabled={disabled}
            onChange={event => setTexInner(event.target.value)}
            className="h-7 min-w-0 flex-1 font-mono text-xs"
          />
          {closeBadge.length <= 2 && (
            <span className="shrink-0 select-none font-mono text-xs text-muted-foreground" aria-hidden>
              {closeBadge}
            </span>
          )}
          <Button
            variant="brand"
            size="sm"
            type="submit"
            className="h-7 shrink-0 px-2.5 text-xs"
            disabled={disabled || !texInner.trim()}
          >
            确认
          </Button>
        </div>
        {paletteBar}
      </form>
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/*  CitationEditor Component                                                  */
/* -------------------------------------------------------------------------- */

function parseCiteParts(anchor: Anchor): { cmd: string; opts: string; keys: string[] } {
  const raw = (anchor.phrase_tex ?? anchor.tex_snippet ?? "").trim();
  const m = raw.match(/^\\([A-Za-z*]+)((?:\[[^\]]*\])*)\{([^{}]+)\}$/);
  const cmd = anchor.cite_cmd || m?.[1] || "citep";
  const opts = m?.[2] ?? "";
  const keys = anchor.cite_keys?.length
    ? [...anchor.cite_keys]
    : (m?.[3] ? m[3].split(",").map(s => s.trim()).filter(Boolean) : []);
  return { cmd, opts, keys };
}

export function CitationEditor({
  anchor,
  disabled,
  onSave,
}: {
  anchor: Anchor;
  disabled: boolean;
  onSave: (replacement: string) => void;
}) {
  const parsed = useMemo(() => parseCiteParts(anchor), [anchor]);
  const available: CiteOption[] = anchor.available_cites ?? [];
  const citeMap = useMemo(() => new Map(available.map(item => [item.key, item])), [available]);
  const useBiblatexStyle = parsed.cmd === "parencite" || parsed.cmd === "textcite";
  const parenCmd = useBiblatexStyle ? "parencite" : "citep";
  const textCmd = useBiblatexStyle ? "textcite" : "citet";

  const [mode, setMode] = useState<"visual" | "tex">("visual");
  const [citeCmd, setCiteCmd] = useState(parsed.cmd);
  const [keys, setKeys] = useState<string[]>(parsed.keys);
  const [search, setSearch] = useState("");
  const [rawTex, setRawTex] = useState(anchor.phrase_tex ?? anchor.tex_snippet ?? "");
  const rawInputRef = useRef<HTMLInputElement>(null);

  const visualTex = keys.length ? `\\${citeCmd}${parsed.opts}{${keys.join(", ")}}` : "";

  const filteredCites = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return available;
    return available.filter(item =>
      item.label.toLowerCase().includes(q)
      || item.key.toLowerCase().includes(q)
      || (item.title?.toLowerCase().includes(q) ?? false)
    );
  }, [available, search]);

  function toggleKey(key: string) {
    setKeys(prev => prev.includes(key) ? prev.filter(item => item !== key) : [...prev, key]);
  }

  function switchToTex() {
    setRawTex(visualTex || (anchor.phrase_tex ?? ""));
    setMode("tex");
    requestAnimationFrame(() => rawInputRef.current?.focus());
  }

  function submitVisual() {
    if (disabled || !visualTex) return;
    onSave(visualTex);
  }

  function submitRaw() {
    if (disabled || !rawTex.trim()) return;
    onSave(rawTex);
  }

  const isTextual = citeCmd === "citet" || citeCmd === "textcite";
  const isParen = citeCmd === "citep" || citeCmd === "parencite";

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-medium text-muted-foreground">
          {mode === "visual" ? "文献引用直改" : "引用 TeX 直改"}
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

      {mode === "visual" ? (
        <div className="space-y-2">
          <div className="grid grid-cols-2 gap-1 rounded-md border border-border bg-muted p-0.5 text-[11px]">
            <button
              type="button"
              disabled={disabled}
              onClick={() => setCiteCmd(parenCmd)}
              className={cn(
                "rounded px-1.5 py-1 font-medium transition-colors",
                isParen
                  ? "bg-card text-foreground shadow-xs ring-1 ring-border"
                  : "text-muted-foreground hover:text-foreground"
              )}
            >
              括号引用 (Author, Year)
            </button>
            <button
              type="button"
              disabled={disabled}
              onClick={() => setCiteCmd(textCmd)}
              className={cn(
                "rounded px-1.5 py-1 font-medium transition-colors",
                isTextual
                  ? "bg-card text-foreground shadow-xs ring-1 ring-border"
                  : "text-muted-foreground hover:text-foreground"
              )}
            >
              正文引用 Author (Year)
            </button>
          </div>

          <div className="flex min-h-7 flex-wrap items-center gap-1 rounded-md border border-border/80 bg-muted/30 p-1.5">
            {keys.length > 0 ? keys.map(key => {
              const info = citeMap.get(key);
              const label = info?.label ?? key;
              return (
                <Badge key={key} variant="accent" className="max-w-full gap-1 pr-1">
                  <span className="truncate" title={info?.title ? `${key} — ${info.title}` : key}>{label}</span>
                  <button
                    type="button"
                    aria-label={`移除 ${label}`}
                    disabled={disabled}
                    onClick={() => toggleKey(key)}
                    className="inline-flex size-3.5 shrink-0 items-center justify-center rounded-full hover:bg-primary/15"
                  >
                    <X className="size-2.5" />
                  </button>
                </Badge>
              );
            }) : (
              <span className="px-1 text-[11px] text-muted-foreground">请从下方选择要引用的文献</span>
            )}
          </div>

          {available.length > 0 ? (
            <div className="space-y-1.5">
              <Input
                id="direct-edit-input"
                aria-label="筛选参考文献"
                value={search}
                disabled={disabled}
                onChange={event => setSearch(event.target.value)}
                placeholder="筛选作者、年份或标题…"
                className="h-7 text-xs"
              />
              <div className="max-h-36 divide-y divide-border/60 overflow-y-auto rounded-md border border-border bg-background/60">
                {filteredCites.length > 0 ? filteredCites.map(item => {
                  const selected = keys.includes(item.key);
                  return (
                    <button
                      key={item.key}
                      type="button"
                      disabled={disabled}
                      onClick={() => toggleKey(item.key)}
                      className={cn(
                        "flex w-full items-center justify-between gap-2 px-2 py-1.5 text-left transition-colors hover:bg-muted/70",
                        selected && "bg-primary/8"
                      )}
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <span className="truncate text-xs font-medium text-foreground">{item.label}</span>
                          <span className="shrink-0 font-mono text-[10px] text-muted-foreground">{item.key}</span>
                        </div>
                        {item.title && (
                          <p className="truncate text-[11px] text-muted-foreground" title={item.title}>
                            {item.title}
                          </p>
                        )}
                      </div>
                      {selected && <Check className="size-3.5 shrink-0 text-success" strokeWidth={2} />}
                    </button>
                  );
                }) : (
                  <p className="px-2 py-3 text-center text-[11px] text-muted-foreground">未找到匹配的参考文献</p>
                )}
              </div>
            </div>
          ) : (
            <p className="text-[11px] text-muted-foreground">未在 .bib 中读取到候选列表，可切换 TeX 直接编辑。</p>
          )}

          <div className="flex items-center justify-between gap-2 pt-0.5">
            <span className="min-w-0 truncate font-mono text-[11px] text-muted-foreground" title={visualTex}>
              {visualTex || "—"}
            </span>
            <Button
              variant="brand"
              size="sm"
              className="h-7 shrink-0 px-2.5 text-xs"
              disabled={disabled || !visualTex}
              onClick={submitVisual}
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
            submitRaw();
          }}
        >
          <Input
            id="direct-edit-input"
            ref={rawInputRef}
            aria-label="引用 LaTeX 代码"
            value={rawTex}
            disabled={disabled}
            onChange={event => setRawTex(event.target.value)}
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
