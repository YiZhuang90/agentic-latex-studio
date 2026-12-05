import "./mathKeyboard";
import { MathfieldElement } from "mathlive";
import "mathlive/fonts.css";
import { Check, X } from "lucide-react";
import { useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/ui/tabs";
import type { Anchor, CiteOption } from "./contracts";
import { createTranslator, type Lang } from "./i18n";
import { cn } from "./utils";

MathfieldElement.fontsDirectory = null;
MathfieldElement.soundsDirectory = null;

const SINGLE_DISPLAY = new Set(["equation", "equation*", "displaymath", "\\[", "$$"]);
const ALIGN_DISPLAY = /^(?:align|alignat|flalign|eqnarray)\*?$/;
const SUGGESTIONS = "#mathlive-suggestion-popover";
const PLACEHOLDER = /\\placeholder(?![A-Za-z@])/;
const COMMENT = /(?:\\[^\n]|%)/g;
const EDITOR_COMMAND = /\\(?:displaylines|differentialD|imaginaryI|exponentialE|unicode)(?![A-Za-z@])/;
const ROW_METADATA = /\\(?:label|tag|notag|nonumber)(?![A-Za-z@])/;

const structures = [
  ["a/b", "\\frac{#@}{#?}", "分数"],
  ["xⁿ", "^{#?}", "上标"],
  ["xₙ", "_{#?}", "下标"],
  ["√", "\\sqrt{#@}", "根号"],
  ["( )", "\\left(#@\\right)", "自动括号"],
  ["∂/∂", "\\frac{\\partial #@}{\\partial #?}", "偏导数"],
  ["∑", "\\sum_{#?}^{#?}", "求和"],
  ["∫", "\\int_{#?}^{#?}", "积分"],
] as const;

const accents = [
  ["x⃗", "\\vec{#@}", "向量"],
  ["x̂", "\\hat{#@}", "帽号"],
  ["x̄", "\\bar{#@}", "上划线"],
  ["ẋ", "\\dot{#@}", "点号"],
] as const;

const matrices = [
  ["2 × 2", "\\begin{pmatrix}#?&#?\\\\#?&#?\\end{pmatrix}", "二阶矩阵"],
  ["3 × 3", "\\begin{pmatrix}#?&#?&#?\\\\#?&#?&#?\\\\#?&#?&#?\\end{pmatrix}", "三阶矩阵"],
  ["cases", "\\begin{cases}#?&#?\\\\#?&#?\\end{cases}", "分段函数"],
  ["align", "\\begin{aligned}#?&#?\\\\#?&#?\\end{aligned}", "对齐公式"],
] as const;

const operators = [
  ["+", "+"], ["−", "-"], ["×", "\\times"], ["·", "\\cdot"], ["±", "\\pm"], ["/", "/"],
  ["=", "="], ["≠", "\\ne"], ["≈", "\\approx"], ["∼", "\\sim"], ["≡", "\\equiv"], ["≤", "\\le"],
  ["≥", "\\ge"], ["≲", "\\lesssim"], ["≳", "\\gtrsim"], ["≪", "\\ll"], ["≫", "\\gg"],
  ["∝", "\\propto"], ["→", "\\to"],
] as const;

const greek: Record<string, string> = {
  alpha: "α", beta: "β", gamma: "γ", delta: "δ", epsilon: "ϵ", varepsilon: "ε", zeta: "ζ", eta: "η",
  theta: "θ", vartheta: "ϑ", iota: "ι", kappa: "κ", lambda: "λ", mu: "μ", nu: "ν", xi: "ξ",
  pi: "π", rho: "ρ", varrho: "ϱ", sigma: "σ", tau: "τ", upsilon: "υ", phi: "ϕ", varphi: "φ",
  chi: "χ", psi: "ψ", omega: "ω", Gamma: "Γ", Delta: "Δ", Theta: "Θ", Lambda: "Λ", Xi: "Ξ",
  Pi: "Π", Sigma: "Σ", Phi: "Φ", Psi: "Ψ", Omega: "Ω",
  partial: "∂", nabla: "∇", infty: "∞", hbar: "ℏ", ell: "ℓ", prime: "′", cdots: "⋯", perp: "⊥",
};

const chipClass = "inline-flex h-7 min-w-7 items-center justify-center rounded border border-border bg-card px-1.5 text-sm text-foreground hover:border-brand/60 hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-45";

function hasComment(tex: string) {
  return [...tex.matchAll(COMMENT)].some(match => match[0] === "%");
}

function mathTokens(tex: string): string[] {
  // Normalize one-token script arguments and math spacing. Space inside a
  // text/style group is significant, so preserve the contents verbatim.
  const tokens = tex.match(/\\[A-Za-z@]+\*?|\\[\s\S]|\s+|./gu) ?? [];
  const result: string[] = [];
  let textDepth = 0;
  let textCommand = false;
  for (let i = 0; i < tokens.length; i++) {
    const token = tokens[i];
    if (textDepth) {
      result.push(token);
      if (token === "{") textDepth++;
      if (token === "}") textDepth--;
      continue;
    }
    if (/^\s+$/.test(token)) continue;
    if (textCommand && token === "{") textDepth = 1;
    textCommand = /^(?:\\text[a-z]*|\\mbox|\\hbox)$/.test(token);
    result.push(token);
    if ((token === "^" || token === "_") && tokens[i + 1] === "{" &&
        /^[A-Za-z0-9]$/.test(tokens[i + 2] ?? "") && tokens[i + 3] === "}") {
      result.push(tokens[i + 2]);
      i += 3;
    }
  }
  return result;
}

function readFormula(anchor: Anchor) {
  const original = anchor.phrase_tex ?? anchor.tex_snippet ?? "";
  const trimmed = original.trim();
  const envMatch = /^\\begin\s*\{([a-z]+\*?)\}/.exec(trimmed);
  const delimiters = anchor.math_delim ?? (envMatch
    ? [envMatch[0], "\\end{" + envMatch[1] + "}"]
    : [["$$", "$$"], ["\\[", "\\]"], ["\\(", "\\)"], ["$", "$"]]
        .find(([open, close]) => trimmed.startsWith(open) && trimmed.endsWith(close)) ?? ["", ""]);
  const [open, close] = delimiters;
  const env = anchor.math_env ?? envMatch?.[1] ?? (SINGLE_DISPLAY.has(open) ? open : "");
  const hasWrapper = trimmed.startsWith(open) && trimmed.endsWith(close);
  const rawBody = hasWrapper ? trimmed.slice(open.length, trimmed.length - close.length) : anchor.math_inner ?? trimmed;
  const spans = anchor.math_meta_spans;
  const chars = Array.from(rawBody);
  for (const [start, end] of Object.values(spans ?? {}).sort((a, b) => b[0] - a[0])) {
    chars.splice(start, end - start);
  }
  const body = chars.join("");
  return { original, trimmed, open, close, env, body, rawBody, spans, tag: anchor.math_tag ?? "", label: anchor.math_label ?? "",
    numbered: anchor.math_numbered ?? (!!env && !["\\[", "$$", "displaymath"].includes(env) && !env.endsWith("*")) };
}

function wrappers(env: string): [string, string] {
  if (env === "\\[") return ["\\[", "\\]"];
  if (env === "$$") return ["$$", "$$"];
  return ["\\begin{" + env + "}", "\\end{" + env + "}"];
}

function unwrap(tex: string, env: string): string | null {
  if (!env || SINGLE_DISPLAY.has(env)) return tex;
  const [open, close] = wrappers(env);
  return tex.startsWith(open) && tex.endsWith(close) ? tex.slice(open.length, -close.length) : null;
}

function commandNames(tex: string) {
  return [...tex.matchAll(/\\(?:[A-Za-z@]+|[^\n])/g)].map(match => match[0]);
}

function suggestionOpen() {
  return document.querySelector(SUGGESTIONS)?.classList.contains("is-visible") ?? false;
}

export function keepFormulaPopover(event: { detail: { originalEvent: Event }; preventDefault(): void }) {
  const target = event.detail.originalEvent.target;
  if ((target instanceof Element && target.closest(SUGGESTIONS)) ||
      (event.detail.originalEvent.type === "focusin" && !document.hasFocus())) event.preventDefault();
}

export function handleFormulaEscape(event: KeyboardEvent) {
  const target = event.target instanceof Element ? event.target : document.activeElement;
  const editor = target?.closest("[data-formula-editor]");
  if (event.isComposing || event.keyCode === 229 ||
      editor?.dispatchEvent(new Event("formula-escape", { cancelable: true })) === false) {
    event.preventDefault();
  }
}

function macroFace(body: string) {
  // Keep chip labels as React text. Simple manuscript shorthands retain their
  // actual subscript, while complex definitions use their macro name.
  let flat = body.trim();
  const wrapper = /\\(?:mbox|textit|mathit|mathrm|text|operatorname)\{([^{}]+)\}/g;
  while (wrapper.test(flat)) flat = flat.replace(wrapper, "$1");
  flat = flat.replace(/\\([A-Za-z]+)(?![A-Za-z@])/g, (command, name: string) => greek[name] ?? command);
  return /^([\p{L}\p{N}]+)(?:_(?:\{([\p{L}\p{N}]+)\}|([\p{L}\p{N}])))?$/u.exec(flat);
}

export function VisualMathEditor({
  anchor, disabled, onSave, lang, footer, insertDisplay,
}: {
  anchor: Anchor;
  disabled: boolean;
  onSave: (replacement: string, display?: { latex: string; math_env: string; label?: string }) => void;
  lang: Lang;
  footer?: ReactNode;
  insertDisplay?: boolean;
}) {
  const t = createTranslator(lang);
  const [source] = useState(() => readFormula(anchor));
  const [env, setEnv] = useState(source.env);
  const activeEnv = insertDisplay === undefined ? env : insertDisplay ? env || "equation" : "";
  const display = !!activeEnv;
  const single = SINGLE_DISPLAY.has(activeEnv);
  const [label, setLabel] = useState(source.label);
  const [labelMoved, setLabelMoved] = useState(false);
  const [tex, setTex] = useState(source.body);
  const [mode, setMode] = useState<"visual" | "tex">("visual");
  const [issue, setIssue] = useState("");
  const [hasRowMetadata, setHasRowMetadata] = useState(ROW_METADATA.test(source.body));
  const [visualSafe, setVisualSafe] = useState(true);
  const [empty, setEmpty] = useState(!source.body.trim());
  const [picker, setPicker] = useState<"accents" | "matrices">();
  const root = useRef<HTMLDivElement>(null);
  const visualHost = useRef<HTMLDivElement>(null);
  const raw = useRef<HTMLTextAreaElement>(null);
  const field = useRef<MathfieldElement | null>(null);
  const loaded = useRef({ tex: source.body, value: "", env: activeEnv });
  const confirm = useRef<() => void>(() => {});
  const escape = useRef<() => boolean>(() => false);
  const composing = useRef(false);
  const macros = useMemo(() => Object.entries(anchor.math_macros ?? {}).map(([command, spec]) => ({
    command, ...(typeof spec === "string" ? { body: spec, args: 0, optional_default: undefined, delimited: false } : spec),
  })), [anchor.math_macros]);
  const unsupportedMacros = new Set(macros.filter(spec => spec.optional_default !== undefined || spec.delimited)
    .map(spec => spec.command));

  function updateIssue(body: string, visual: boolean) {
    const hint = PLACEHOLDER.test(body) ? t("请填完整公式中的占位框")
      : visual && (field.current?.errors.length || EDITOR_COMMAND.test(body) || unwrap(body, loaded.current.env) === null)
        ? t("请修正公式，或切换至 TeX 检查源码")
      : "";
    setIssue(hint);
    setHasRowMetadata(ROW_METADATA.test(body));
    setEmpty(!body.trim());
    return hint;
  }

  function load(body: string, environment: string) {
    const mf = field.current;
    if (!mf) return false;
    const multi = !!environment && !SINGLE_DISPLAY.has(environment);
    const [open, close] = multi ? wrappers(environment) : ["", ""];
    const full = open + body + close;
    if (hasComment(full) || EDITOR_COMMAND.test(full) || commandNames(full).some(command => unsupportedMacros.has(command))) {
      setVisualSafe(false);
      updateIssue(body, false);
      return false;
    }
    mf.defaultMode = environment ? "math" : "inline-math";
    let safe = false;
    try {
      mf.setValue(full, { mode: "math", silenceNotifications: true });
      const baseline = mf.getValue("latex-without-placeholders");
      mf.resetUndo();
      loaded.current = { tex: body, value: baseline, env: environment };
      safe = !mf.errors.length && JSON.stringify(mathTokens(full)) === JSON.stringify(mathTokens(baseline));
    } catch {
      // MathLive rejects exceptionally large or deeply recursive expansions.
      // The source is still editable as TeX.
    }
    setVisualSafe(safe);
    updateIssue(safe ? mf.getValue("latex") : body, safe);
    return safe;
  }

  function readVisual(withPlaceholders = false) {
    const mf = field.current;
    if (!mf) return loaded.current.tex;
    const latex = mf.getValue(withPlaceholders ? "latex" : "latex-without-placeholders");
    const baseline = loaded.current;
    if (!withPlaceholders && latex === baseline.value) return baseline.tex;
    const body = unwrap(latex, baseline.env);
    if (body === null) return null;
    if (withPlaceholders) return body;
    if (!body) return body;
    const leading = /^\s*/.exec(baseline.tex)?.[0] ?? "";
    const trailing = baseline.tex.trim() ? /\s*$/.exec(baseline.tex)?.[0] ?? "" : "";
    return leading + body.trim() + trailing;
  }

  function focusSurface(next: "visual" | "tex") {
    requestAnimationFrame(() => next === "visual" ? field.current?.focus() : raw.current?.focus());
  }

  function switchToTex() {
    const body = readVisual(PLACEHOLDER.test(field.current?.getValue("latex") ?? ""));
    if (body === null) return;
    setTex(body);
    updateIssue(body, false);
    setMode("tex");
    focusSurface("tex");
  }

  function switchToVisual() {
    const safe = load(tex, activeEnv);
    if (safe) {
      setMode("visual");
      focusSurface("visual");
    }
  }

  function applyRaw(next: string) {
    setTex(next);
    setVisualSafe(true);
    updateIssue(next, false);
  }

  function save() {
    if (disabled) return;
    const mf = field.current;
    if (mode === "visual" && mf?.mode === "latex") mf.executeCommand(["complete", "accept-suggestion"]);
    const body = mode === "visual" ? readVisual() : tex;
    const actual = mode === "visual" ? mf?.getValue("latex") ?? "" : tex;
    if (updateIssue(actual, mode === "visual") || !body?.trim()) return;
    if (single && /[\\{}%\s]/.test(label.trim())) return;

    const finalLabel = single ? label.trim() : "";
    const labelTex = finalLabel ? "\\label{" + finalLabel + "}" : "";
    if (insertDisplay) {
      onSave(body, { latex: body, math_env: activeEnv, ...(finalLabel ? { label: finalLabel } : {}) });
      return;
    }
    if (inlineAligned) {
      if (!ROW_METADATA.test(body)) onSave("$\\begin{aligned}" + body + "\n\\end{aligned}$");
      return;
    }
    if (body === source.body && activeEnv === source.env && finalLabel === source.label && !labelMoved) {
      onSave(source.original);
      return;
    }

    const [open, close] = activeEnv === source.env ? [source.open, source.close] : wrappers(activeEnv);
    const commentsAtEnd = (value: string) => hasComment(value.split(/\r?\n/).at(-1) ?? "");
    let inner = body;
    if (!labelMoved && body === source.body) {
      const chars = Array.from(source.rawBody);
      const span = source.spans?.label;
      if (span && finalLabel !== source.label) chars.splice(span[0], span[1] - span[0], labelTex);
      inner = chars.join("");
      if (!span && labelTex) inner += (commentsAtEnd(inner) ? "\n" : "") + labelTex;
    } else if (!labelMoved) {
      inner += (commentsAtEnd(inner) ? "\n" : "") + source.tag + labelTex;
    }
    if (commentsAtEnd(inner) && close) inner += "\n";
    const start = source.original.indexOf(source.trimmed);
    const end = start + source.trimmed.length;
    onSave(source.original.slice(0, start) + open + inner + close + source.original.slice(end));
  }

  useLayoutEffect(() => {
    confirm.current = save;
    escape.current = () => {
      if (composing.current) return true;
      const mf = field.current;
      if (mode === "visual" && mf && (mf.mode === "latex" || suggestionOpen())) {
        mf.executeCommand(["complete", "reject"]);
        return true;
      }
      if (picker) {
        setPicker(undefined);
        return true;
      }
      return false;
    };
  });

  useLayoutEffect(() => {
    const host = visualHost.current;
    const editor = root.current;
    if (!host || !editor) return;
    const mf = new MathfieldElement();
    mf.setAttribute("aria-label", t("公式内容"));
    mf.mathVirtualKeyboardPolicy = "manual";
    mf.environmentPopoverPolicy = "off";
    host.append(mf);
    mf.menuItems = [];
    mf.macros = Object.fromEntries(macros.filter(spec => !unsupportedMacros.has(spec.command))
      .map(({ command, body, args }) => [command.slice(1), { def: body, args }]));
    const shortcuts = { ...mf.inlineShortcuts };
    for (const key of ["dx", "Re", "xx", "oo"]) delete shortcuts[key];
    mf.inlineShortcuts = shortcuts;
    field.current = mf;

    const onInput = () => updateIssue(mf.getValue("latex"), true);
    const onEscape = (event: Event) => { if (escape.current()) event.preventDefault(); };
    const onCompositionStart = () => { composing.current = true; };
    const onCompositionEnd = () => { composing.current = false; };
    const onKey = (event: KeyboardEvent) => {
      if (event.isComposing || composing.current || event.keyCode === 229) return;
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey || !suggestionOpen())) {
        event.preventDefault();
        event.stopImmediatePropagation();
        confirm.current();
      }
    };
    mf.addEventListener("input", onInput);
    mf.addEventListener("keydown", onKey, true);
    editor.addEventListener("formula-escape", onEscape);
    editor.addEventListener("compositionstart", onCompositionStart);
    editor.addEventListener("compositionend", onCompositionEnd);

    const safe = load(source.body, activeEnv);
    setMode(safe ? "visual" : "tex");
    focusSurface(safe ? "visual" : "tex");
    return () => {
      editor.removeEventListener("formula-escape", onEscape);
      editor.removeEventListener("compositionstart", onCompositionStart);
      editor.removeEventListener("compositionend", onCompositionEnd);
      field.current = null;
      mf.remove();
    };
  }, [source]);

  useLayoutEffect(() => {
    if (field.current) {
      field.current.readOnly = disabled;
      field.current.setAttribute("aria-label", t("公式内容"));
    }
  }, [disabled, lang]);

  useLayoutEffect(() => {
    const previous = loaded.current.env;
    if (previous === activeEnv || (previous && activeEnv && !SINGLE_DISPLAY.has(previous))) return;
    if (mode === "visual" && (!previous || SINGLE_DISPLAY.has(previous)) &&
        (!activeEnv || SINGLE_DISPLAY.has(activeEnv)) && field.current) {
      // The math body survives a display-style switch without resetting undo.
      field.current.defaultMode = activeEnv ? "math" : "inline-math";
      loaded.current.env = activeEnv;
    }
  }, [activeEnv, mode]);

  function insert(snippet: string, forceTex = false) {
    if (disabled) return;
    const mf = field.current;
    if (mode === "visual" && mf && !forceTex) {
      if (mf.mode === "latex") mf.executeCommand(["complete", "accept-suggestion"]);
      mf.focus();
      mf.insert(snippet, { format: "latex", selectionMode: "placeholder" });
      updateIssue(mf.getValue("latex"), true);
      return;
    }
    const replacement = snippet.replace(/#[@?]/g, "");
    const input = raw.current;
    const base = mode === "tex" ? tex : readVisual(true) ?? tex;
    const start = mode === "tex" ? input?.selectionStart ?? base.length : base.length;
    const end = mode === "tex" ? input?.selectionEnd ?? start : start;
    applyRaw(base.slice(0, start) + replacement + base.slice(end));
    setMode("tex");
    requestAnimationFrame(() => {
      raw.current?.focus();
      raw.current?.setSelectionRange(start + replacement.length, start + replacement.length);
    });
  }

  function numberEquation() {
    const next = ["\\[", "$$", "displaymath"].includes(activeEnv) ? "equation"
      : numbered ? activeEnv + "*" : activeEnv.replace(/\*$/, "");
    if (!single && mode === "visual") {
      const body = readVisual(PLACEHOLDER.test(field.current?.getValue("latex") ?? ""));
      if (body === null) return;
      setTex(body);
      const safe = load(body, next);
      setMode(safe ? "visual" : "tex");
    }
    setEnv(next);
  }

  function addRow() {
    const body = mode === "visual" ? readVisual(PLACEHOLDER.test(field.current?.getValue("latex") ?? "")) : tex;
    if (body === null || !body.trim()) return;
    if (!single && mode === "visual" && field.current?.executeCommand("addRowAfter")) {
      updateIssue(field.current.getValue("latex"), true);
      focusSurface("visual");
      return;
    }
    const next = single ? (numbered ? "align" : "align*") : activeEnv;
    const metadata = single
      ? (source.tag + (label.trim() ? "\\label{" + label.trim() + "}" : "")) : "";
    const tail = hasComment(body.split(/\r?\n/).at(-1) ?? "") ? "\n" : "";
    const aligned = single && !body.includes("&") ? "&" + body : body;
    const expanded = aligned + tail + metadata + "\\\\\n&";
    if (single) setLabelMoved(true);
    setEnv(next);
    applyRaw(expanded);
    if (mode === "visual" && load(expanded, next)) {
      focusSurface("visual");
    } else {
      setMode("tex");
      focusSurface("tex");
    }
  }

  function chip([face, snippet, title]: readonly [string, string, string]) {
    return <button key={snippet} type="button" className={chipClass} title={t(title)}
      aria-label={t(title)} onMouseDown={event => event.preventDefault()} disabled={disabled}
      onClick={() => insert(snippet)}>{face}</button>;
  }

  const numbered = activeEnv === source.env ? source.numbered
    : display && !["\\[", "$$", "displaymath"].includes(activeEnv) && !activeEnv.endsWith("*");
  const invalidLabel = single && /[\\{}%\s]/.test(label.trim());
  const inlineAligned = insertDisplay === false && ALIGN_DISPLAY.test(env);
  const inlineLabelIssue = inlineAligned && hasRowMetadata ? t("带行标签或编号的对齐公式需独立插入") : "";
  const macroLabels = new Set<string>();
  const tabs = [["macros", "稿件宏"], ["greek", "希腊与物理"], ["structures", "修饰与结构"]] as const;
  const drawerClass = "flex flex-wrap gap-1 rounded-md bg-muted/45 p-1.5";
  return (
    <div ref={root} data-formula-editor="" className="flex min-h-0 flex-1 flex-col">
      <div className="sticky top-0 z-10 shrink-0 space-y-1 bg-popover pb-1.5">
        <div className="flex items-start gap-1.5">
          <div ref={visualHost} className="min-w-0 flex-1" hidden={mode !== "visual"} />
          {mode === "tex" && <textarea ref={raw} aria-label={t("公式 LaTeX 内容")} rows={2}
            spellCheck={false} value={tex} disabled={disabled}
            className="formula-tex min-w-0 flex-1 resize-y rounded-md border border-input bg-muted/35 p-2 font-mono text-xs text-foreground focus-visible:outline-2 focus-visible:outline-ring"
            onChange={event => applyRaw(event.target.value)}
            onKeyDown={event => {
              if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && !event.nativeEvent.isComposing) {
                event.preventDefault();
                event.stopPropagation();
                save();
              }
            }} />}
          <Button type="button" size="sm" variant="ghost" className="h-8 shrink-0 px-1.5 text-xs"
            disabled={disabled || (mode === "tex" && !visualSafe)}
            title={mode === "tex" && !visualSafe ? t("此公式需在 TeX 模式编辑") : undefined}
            onClick={mode === "visual" ? switchToTex : switchToVisual}>
            {mode === "visual" ? "TeX" : t("可视化")}
          </Button>
          <Button type="button" size="sm" variant="brand" className="h-8 shrink-0 px-2.5 text-xs"
            disabled={disabled || empty || !!issue || invalidLabel || !!inlineLabelIssue} onClick={save}>{t("确认")}</Button>
        </div>
        {(issue || invalidLabel || inlineLabelIssue) && <p role="status" className="px-1 text-xs text-destructive">
          {invalidLabel ? t("标签不能包含空格或 TeX 特殊字符") : issue || inlineLabelIssue}
        </p>}
      </div>

      <div className="min-h-0 space-y-2 overflow-auto overscroll-contain border-t border-border/70 pt-2">
        <div className="flex flex-wrap gap-1" aria-label={t("常用公式结构")}>
          {structures.map(chip)}
          {([["accents", "修饰"], ["matrices", "矩阵与对齐"]] as const).map(([key, title]) =>
            <button type="button" key={key} className={cn(chipClass, "gap-1 text-xs")} disabled={disabled}
              aria-expanded={picker === key} onMouseDown={event => event.preventDefault()}
              onClick={() => setPicker(current => current === key ? undefined : key)}>{t(title)} ▾</button>
          )}
        </div>
        {picker && <div className="flex flex-wrap gap-1 rounded-md bg-muted/45 p-1.5">
          {(picker === "accents" ? accents : matrices).map(chip)}
        </div>}
        <div className="flex flex-wrap gap-1" aria-label={t("运算符")}>
          {operators.map(([face, snippet]) => chip([face, snippet, face]))}
        </div>
        <Tabs defaultValue="" className="space-y-1.5">
          <TabsList aria-label={t("公式符号")}>
            {tabs.map(([key, title]) => <TabsTrigger key={key} value={key}>{t(title)}</TabsTrigger>)}
          </TabsList>
          <TabsContent value="macros" className={drawerClass}>
            {!macros.length ? <span className="px-1 text-xs text-muted-foreground">{t("这份稿件未定义宏")}</span> : macros.map(spec => {
              const face = spec.args === 0 ? macroFace(spec.body) : null;
              const sub = face?.[2] ?? face?.[3];
              const visible = face ? face[1] + (sub ? "_" + sub : "") : spec.command;
              if (macroLabels.has(visible)) return null;
              macroLabels.add(visible);
              const forceTex = unsupportedMacros.has(spec.command);
              const required = Math.max(0, spec.args - (spec.optional_default === undefined ? 0 : 1));
              const snippet = spec.command + "{#?}".repeat(required);
              return <button type="button" key={spec.command} className={chipClass} title={spec.command}
                aria-label={spec.command} onMouseDown={event => event.preventDefault()} disabled={disabled || spec.delimited}
                onClick={() => insert(snippet, forceTex)}>
                {face ? <i className="formula-macro-face">{face[1]}{sub && <sub>{sub}</sub>}</i>
                  : <span className="font-mono text-xs">{spec.command}</span>}
              </button>;
            })}
          </TabsContent>
          <TabsContent value="greek" className={drawerClass}>
            {Object.entries(greek).map(([name, face]) => chip([face, "\\" + name, "\\" + name]))}
            {chip(["°", "^{\\circ}", "°"])}
          </TabsContent>
          <TabsContent value="structures" className={drawerClass}>
            {[...accents, ...matrices, ["⏟", "\\underbrace{#@}_{#?}", "下括号标注"] as const].map(chip)}
          </TabsContent>
        </Tabs>
        {(display || footer) && <div className="space-y-1.5 border-t border-border/70 pt-1.5">
          {display && <div className="flex flex-wrap items-center gap-1.5">
            <Button type="button" size="sm" variant="outline" className="h-7 px-2 text-xs"
              aria-pressed={numbered} disabled={disabled} onClick={numberEquation}>
              {numbered ? t("已编号") : t("未编号")}
            </Button>
            {single && <Input aria-label={t("公式标签")} placeholder="\label{eq:...}"
              className="h-7 min-w-24 flex-1 font-mono text-xs" disabled={disabled}
              value={label} onChange={event => setLabel(event.target.value)} />}
            {(single || ALIGN_DISPLAY.test(activeEnv)) && <Button type="button" size="sm" variant="outline"
              className="h-7 px-2 text-xs" disabled={disabled || empty || invalidLabel} onClick={addRow}>+ {t("换行对齐")}</Button>}
          </div>}
          {footer && <div className="flex justify-end">{footer}</div>}
        </div>}
      </div>
    </div>
  );
}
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
