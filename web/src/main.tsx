import "./lib/configureZod";
import { createPortal } from "react-dom";
import { App, applyDocumentTheme, applyHostStyleVariables } from "@modelcontextprotocol/ext-apps";
import { Activity, AlertCircle, Atom, BookOpen, Check, CheckCircle2, ChevronDown, ChevronLeft, ChevronRight, Code2, Copy, Download, Eye, FileText, FolderArchive, FolderOpen, FolderPlus, GitCompare, History, ImagePlus, Inbox, Layers, Link2, ListTree, Maximize, MessageSquare, Minus, Package, Plus, Quote, RefreshCw, Search, Settings, Sigma, Sparkles, StickyNote, X, Zap, ZapOff } from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { z } from "zod/v4";
import { PdfPageSurface, PdfSelectionHighlight, type TurboPageFrame } from "./components/PdfPageSurface";
import { SAFE_MARGIN_PX, useViewportSafe, ViewportSafe } from "./lib/safeViewport";
import { SettingsDialog } from "./components/SettingsDialog";
import { Alert } from "./components/ui/alert";
import { Badge } from "./components/ui/badge";
import { Button } from "./components/ui/button";
import { Card, CardContent, CardHeader } from "./components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "./components/ui/dialog";
import { Input } from "./components/ui/input";
import { Label } from "./components/ui/label";
import { Popover, PopoverAnchor, PopoverContent, PopoverTrigger } from "./components/ui/popover";
import { ResizableHandle } from "./components/ui/resizable";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "./components/ui/select";
import { Separator } from "./components/ui/separator";
import { Switch } from "./components/ui/switch";
import { Tabs, TabsList, TabsTrigger } from "./components/ui/tabs";
import { Textarea } from "./components/ui/textarea";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "./components/ui/tooltip";
import type { ImportPdfAnnotationsResponse } from "./lib/contracts";
import type { AgentFixItem, AgyProjectItem, Anchor, Annotation, BBox, CheckpointEntry, CheckpointListResponse, ExportMode, ExportResponse, FixDiagnosticsResponse, Focus, InsertAnchor, InsertKind, LocalReplacementItem, ParagraphEditAnchor, PdfLineMetric, ProjectListResponse, Projection, ProofreadCategory, ProofreadResponse, Rect, RenderedFigure, RenderedRemark, RestorePreview, Selection, SourceLocation, StateStamp, StudioState, SuperpowerMode, SuperpowerPacket, TurboEditFrameResponse, TurboHealth, WarningItem, Word } from "./lib/contracts";
import { createTranslator, loadLang, saveLang, SUPERPOWER_DESC_EN, type Lang } from "./lib/i18n";
import { CitationEditor, handleFormulaEscape, keepFormulaPopover, VisualMathEditor } from "./lib/mathEdit";
import { CrossRefEditor, headingDepth, headingEdit, InstantProseEditor, matchTurboProse, medianProseHeight, phraseDeletion, phraseFormatEdit, ProseFormatPill, reconcileTurboCaret, SendToAiButton, SourceEditor, TURBO_SETTLE_DPI, turboCursorAt, turboDisplayDpi, turboProseDelta, turboProseText, type PdfCaret, type ProseEditorControls, type StageAEdit, type TurboCursor } from "./lib/proseEdit";
import { Scheduler } from "./lib/scheduler";
import { anchorMarkdown, filename, formatOutline, projectLabel, searchPage } from "./lib/selection";
import { getShortcut, headingConflict, headingLevels, type HeadingLevel } from "./lib/shortcuts";
import { cn } from "./lib/utils";
import "./index.css";

const app = new App({ name: "Agentic LaTeX Studio", version: "1.0.0" }, {}, { autoResize: false });
const scheduler = new Scheduler(app);
const CSS_PX_PER_BP = 96 / 72;
const MIN_ZOOM = 0.35;
const MAX_ZOOM = 4;
const ZOOM_STEP = 0.15;

function physicalPageWidth(widthBp?: number) {
  return (widthBp || 595) * CSS_PX_PER_BP;
}

function pageAtY(frame: HTMLElement, y: number) {
  const pages = frame.querySelectorAll<HTMLElement>("[data-page]");
  if (!pages.length) return;
  let low = 0;
  let high = pages.length;
  while (low < high) {
    const middle = Math.floor((low + high) / 2);
    if (pages[middle].getBoundingClientRect().bottom < y) low = middle + 1;
    else high = middle;
  }
  return pages[Math.min(low, pages.length - 1)];
}

const tool = {
  state: "latex_studio_app_get_state",
  compile: "latex_studio_app_compile",
  sync: "latex_studio_app_synctex_lookup",
  annotations: "latex_studio_app_annotations",
  checkpoints: "latex_studio_app_checkpoints",
  superpower: "latex_studio_app_prepare_superpower",
  directEdit: "latex_studio_app_direct_edit",
  project: "latex_studio_app_project",
  proofread: "latex_studio_app_proofread",
  fixDiagnostics: "latex_studio_app_fix_diagnostics",
  export: "latex_studio_app_export",
  action: "latex_studio_app_action",
};
function autoFigLabel(path: string): string {
  const stem = filename(path).replace(/\.[^.]+$/, "").toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  return `fig:${stem || "figure"}`;
}
function extractStudioState(res: unknown): StudioState | undefined {
  if (!res || typeof res !== "object") return undefined;
  const obj = res as Record<string, unknown>;
  if ("active_doc" in obj || "state_seq" in obj) return obj as unknown as StudioState;
  if (obj.state && typeof obj.state === "object") return obj.state as StudioState;
  return undefined;
}
function isCompilingState(s?: { build_in_progress?: boolean; compiling?: boolean; busy?: boolean } | null): boolean {
  return Boolean(s?.build_in_progress || s?.compiling || s?.busy);
}
const exportModes = [
  ["pdf", "成品 PDF", "当前编译成品，可选隐藏批注与行号", FileText],
  ["diff_pdf", "Diff 对比 PDF", "红删蓝增审稿修订对比版", GitCompare],
  ["arxiv_zip", "arXiv / 期刊包", "精准打包正文、参考文献与插图", Package],
  ["source_zip", "Overleaf 源码包", "完整可编辑源码与插图压缩包", FolderArchive],
] as const;
function formatBytes(bytes: number): string {
  if (bytes >= 1048576) return `${(bytes / 1048576).toFixed(2)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${bytes} B`;
}
const proofreadCategoryLabels: Record<ProofreadCategory, string> = {
  typo: "拼写",
  duplication: "重复词",
  grammar: "语法",
  latex_punct: "格式",
};
const autoFixLabels: Record<string, string> = {
  hyperref_hypertexnames: "Hyperref 锚点冲突（hypertexnames=false）",
  xcolor_colormodel: "xcolor 颜色模型冲突（rgb）",
};
const projectTemplates = {
  article: "通用单栏期刊 (Article)",
  twocolumn: "双栏期刊 / 会议 (Two-Column)",
  report: "长篇报告 / 学位论文 (Report)",
};
type ProjectTemplate = keyof typeof projectTemplates;
type OpenedProjectInfo = {
  project_dir?: string;
  project_name?: string;
  main_tex?: string;
  main_tex_abs?: string;
  main_rel?: string;
};
type ProjectResult =
  | {
      status: "opened";
      workspace_dir?: string;
      tex_path?: string;
      project?: OpenedProjectInfo;
      compile_error?: string | null;
      state?: StudioState;
    }
  | { status: "choose_main"; workspace_dir: string; candidates: string[] };
const checkpointKinds = {
  agent: ["Agent 改稿", "accent"],
  manual: ["手动存档", "outline"],
  baseline: ["初始基线", "default"],
  pre_agent: ["改前基线", "default"],
  restore_backup: ["回退备份", "warning"],
  auto: ["自动草稿", "default"],
} as const satisfies Record<CheckpointEntry["kind"], readonly [string, string]>;
const emptyWords: Word[] = [];
const utf8 = new TextEncoder();
const backendReloadNoticeKey = "latex-studio-backend-reload-v2";
const toolbarTabActive = "bg-background text-brand shadow-xs ring-1 ring-brand/35";
const toolbarTabInactive = "text-muted-foreground hover:text-foreground";
const turboPageKey = (path: string, page: number) => `${path}:${page}`;

const TURBO_MAX_TYPING_DPI = 288;
const TURBO_SETTLE_MS = 250;
const TURBO_ZOOM_RENDER_MS = 120;
const TURBO_BAND_PAD_BP = 48;
const TURBO_MAX_STRIPS = 48;
type TurboRequestMode = "typing" | "settle" | "edit";
type TurboDraft = {
  id: number;
  document: string;
  page: number;
  anchor: ParagraphEditAnchor;
  span: [number, number];
  byteStart: number;
  sha: string;
  sent: string;
  desired: string;
  caret: PdfCaret;
  cursor?: TurboCursor;
  matches: ReturnType<typeof matchTurboProse>;
  visualTex: string;
  seq: number;
  queued: boolean;
  /** Ordinal of the latest Stage A edit in `desired`; the editor echoes edits above the painted ordinal. */
  edits: number;
  /** The page needs a full display-resolution frame with text_lines. */
  unsettled?: boolean;
  settleWhenIdle?: boolean;
  settling?: boolean;
  settleTimer?: number;
  settleRetried?: boolean;
  deactivated?: boolean;
  flushedEdits?: number;
  discrete?: boolean;
  paragraphBreak?: { scoped: boolean };
  failed?: boolean;
  preview?: { tex: string; frame: TurboEditFrameResponse };
};

function turboByteDelta(before: string, after: string, byteStart: number) {
  const old = Array.from(before);
  const next = Array.from(after);
  let start = 0;
  let end = 0;
  while (start < old.length && start < next.length && old[start] === next[start]) start++;
  while (end < old.length - start && end < next.length - start && old[old.length - 1 - end] === next[next.length - 1 - end]) end++;
  return {
    byte_offset: byteStart + utf8.encode(old.slice(0, start).join("")).length,
    delete_len: utf8.encode(old.slice(start, old.length - end).join("")).length,
    insert_text: next.slice(start, next.length - end).join(""),
  };
}

function turboWords(lines: PdfLineMetric[]): Word[] {
  return lines.flatMap(line => {
    const chars = Array.from(line.text);
    const xs = line.char_xs_bp;
    const words: Word[] = [];
    let i = 0;
    while (i < chars.length) {
      if (/\s/.test(chars[i])) { i++; continue; }
      const start = i;
      while (i < chars.length && !/\s/.test(chars[i])) i++;
      if (xs) words.push([xs[start], line.y0_bp, line.char_rights_bp?.[i - 1] ?? xs[i] ?? line.x1_bp,
        line.y1_bp, chars.slice(start, i).join("")]);
    }
    return words;
  });
}

function sameCaret(a: PdfCaret, b: PdfCaret) {
  return a.lineIdx === b.lineIdx && a.charIdx === b.charIdx;
}
const presets = ["精简润色", "检查公式符号", "修复排版溢出", "搜支撑/反驳文献"];
const checkups = [
  ["版面视觉", "checkup_visual"], ["图文一致", "checkup_figure"],
  ["符号一致", "checkup_symbol"], ["量纲一致", "checkup_dimension"],
] as const;
const superpowerInfos: Record<string, { title: string; desc: string }> = {
  checkup_all: { title: "一键全检", desc: "串联运行版面视觉、图文一致、符号一致与量纲一致四项核查，生成完整体检报告（只读不改稿）。" },
  checkup_visual: { title: "版面视觉", desc: "检测正文超宽溢出、尾页异常留白及公式/图表排版拥挤，并引导 Agent 对可疑区域截图复核。" },
  checkup_figure: { title: "图文一致", desc: "提取全部图片、图注与正文引用句并关联数据脚本，排查换图后正文数值、趋势描述或子图编号 (a)(b) 漂移。" },
  checkup_symbol: { title: "符号一致", desc: "解析自定义物理量宏与全文公式，排查宏与手写裸符号混用、正斜体下标不统一及符号未定义先使用。" },
  checkup_dimension: { title: "量纲一致", desc: "提取全文行间方程与标度律关系及上下文定义，逐式推导核查量纲齐次性与无量纲数组合。" },
  gatekeeper: { title: "投稿门禁", desc: "结合输入的目标期刊规范，核查篇幅与摘要字数、残留标红草稿（如 \\note{}）、图片有效 DPI、字体嵌入与文献字段完整性。" },
  citation_claim: { title: "论断正反方检索", desc: "调用真实学术文献库检索支撑该论断与提出反例/适用边界的论文，返回经工具验证的 DOI/arXiv 与 BibTeX。" },
  citation_placeholders: { title: "核验待填处引文", desc: "聚焦稿件标红待填标记周边及核心定量论断处的引文，核实转述准确性与待填数值来源（快速省额度）。" },
  citation_full: { title: "全文引文核验", desc: "逐条提取全文所有引用句与 ref.bib 条目做地毯式核对（覆盖最全，耗时相对较长）。" },
};
const manualOption = "__manual_path__";
const unresolved = (entry: Annotation) => entry.status !== "resolved" && !entry.resolved;
const annotationInstruction = (entry: Annotation) => entry.comment ?? entry.note ?? entry.instruction ?? "";
const annotationComment = (entry: Annotation, fallback = "") =>
  (entry.author ? "[PDF · " + entry.author + "] " : "") + (annotationInstruction(entry) || fallback);

const AGENT_ORB_MS = 1400;
const FIREFLY_COLORS = ["#EA4335", "#FBBC05", "#4285F4", "#34A853"] as const;

async function flyToAgentTray(origin: DOMRect, tray: HTMLButtonElement | null, color: string = FIREFLY_COLORS[0]) {
  if (!tray || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const target = tray.getBoundingClientRect();
  const x = origin.left + origin.width / 2;
  const y = origin.top + origin.height / 2;
  const dx = target.left + target.width / 2 - x;
  const dy = target.top + target.height / 2 - y;
  const lift = Math.min(180, Math.hypot(dx, dy) * 0.44);
  const spawn = (className: string) => {
    const el = document.createElement("span");
    el.dataset.agentOrb = "";
    el.className = className;
    el.setAttribute("aria-hidden", "true");
    el.style.left = `${x}px`;
    el.style.top = `${y}px`;
    el.style.setProperty("--orb", color);
    document.body.append(el);
    return el;
  };
  const orb = spawn("agent-queue-orb");
  const trails = [0.06, 0.12, 0.18, 0.24].map((lag, i) => {
    const el = spawn("agent-queue-orb agent-queue-orb-trail");
    return { el, lag, baseOpacity: 0.56 - i * 0.12 };
  });
  const arc = (lag: number, endScale: number, baseOpacity: number) => Array.from({ length: 29 }, (_, i) => {
    const t = Math.max(0, i / 28 - lag) / (1 - lag);
    const fadeOut = t < 0.65 ? 1 : Math.max(0, 1 - (t - 0.65) / 0.35);
    const twinkle = 0.84 + 0.16 * Math.sin(t * Math.PI * 5);
    return {
      transform: `translate3d(${dx * t}px, ${dy * t - 2 * lift * t * (1 - t)}px, 0) scale(${1 - (1 - endScale) * t})`,
      opacity: baseOpacity * twinkle * fadeOut * fadeOut,
    };
  });
  const options = { duration: AGENT_ORB_MS, easing: "cubic-bezier(.25,.05,.25,1)", fill: "forwards" as const };
  try {
    await Promise.all([
      orb.animate(arc(0, 0.45, 1), options).finished,
      ...trails.map(({ el, lag, baseOpacity }) => el.animate(arc(lag, 0.25, baseOpacity), options).finished),
    ]);
  } catch {
    return;
  } finally {
    orb.remove();
    trails.forEach(({ el }) => el.remove());
  }
  await new Promise(resolve => window.setTimeout(resolve, 200));
  if (tray.isConnected) {
    tray.animate([
      { scale: "1", filter: `drop-shadow(0 0 0 ${color})` },
      { scale: "1.14", filter: `drop-shadow(0 0 8px ${color})` },
      { scale: "1", filter: "drop-shadow(0 0 0 transparent)" },
    ], { duration: 360, easing: "ease-out" });
  }
}

function cleanPathInput(raw: string): string {
  let value = raw.trim();
  while (
    value.length >= 2 &&
    ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'")))
  ) {
    value = value.slice(1, -1).trim();
  }
  return value;
}

function isAbsolutePath(value: string): boolean {
  return /^([A-Za-z]:|\\\\|\/\/|\/|~(?:$|[\\/]))/.test(value);
}

function joinPath(base: string, rel: string): string {
  const sep = base.includes("\\") && !base.includes("/") ? "\\" : "/";
  const cleanBase = base.replace(/[\\/]+$/, "");
  const cleanRel = rel.replace(/^(?:\.[\\/])+/, "").replace(/[\\/]+/g, sep);
  if (!cleanRel || cleanRel === ".") return cleanBase || base;
  return `${cleanBase}${sep}${cleanRel}`;
}

function resolveWorkspacePath(raw: string, base?: string): string {
  const cleaned = cleanPathInput(raw);
  if (!cleaned) return "";
  if (!base || isAbsolutePath(cleaned)) return cleaned;
  return joinPath(base, cleaned);
}

function parentDirOf(path: string): string {
  const cleaned = cleanPathInput(path).replace(/[\\/]+$/, "");
  const idx = Math.max(cleaned.lastIndexOf("\\"), cleaned.lastIndexOf("/"));
  if (idx < 0) return "";
  if (idx === 2 && /^[A-Za-z]:/.test(cleaned)) return cleaned.slice(0, 3);
  return idx === 0 ? cleaned[0] : cleaned.slice(0, idx);
}

function resolveBrowseDir(raw: string, fallback?: string): string {
  const resolved = resolveWorkspacePath(raw, fallback);
  if (!resolved) return fallback ?? "";
  if (/\.tex$/i.test(resolved)) return parentDirOf(resolved) || fallback || "";
  return resolved;
}

function normalizeCmpPath(path: string): string {
  return cleanPathInput(path).replace(/[\\/]+$/, "").replace(/\\/g, "/").toLowerCase();
}

function samePath(a?: string | null, b?: string | null): boolean {
  return Boolean(a && b && normalizeCmpPath(a) === normalizeCmpPath(b));
}

function isSubPath(child?: string | null, parent?: string | null): boolean {
  if (!child || !parent) return false;
  const c = normalizeCmpPath(child);
  const p = normalizeCmpPath(parent);
  return c === p || c.startsWith(`${p}/`);
}

function normalizeHostPath(raw: unknown): string | undefined {
  if (typeof raw !== "string") return undefined;
  const cleaned = cleanPathInput(raw);
  if (!cleaned) return undefined;
  if (cleaned.startsWith("file://")) {
    try {
      const url = new URL(cleaned);
      if (url.protocol !== "file:") return undefined;
      let path = decodeURIComponent(url.pathname);
      if (/^\/[A-Za-z]:/.test(path)) path = path.slice(1).replace(/\//g, "\\");
      return path || undefined;
    } catch {
      return undefined;
    }
  }
  return cleaned;
}

function isExcludedHostWorkspace(path?: string): boolean {
  if (!path) return false;
  const normalized = normalizeCmpPath(path);
  if (!normalized) return false;
  return (
    /\/\.gemini\/(?:[^/]+\/)*plugins(?:\/|$)/.test(normalized)
    || /\/latex-studio(?:\/server)?$/.test(normalized)
  );
}

function extractHostWorkspace(context: unknown): string | undefined {
  if (!context || typeof context !== "object") return undefined;
  const keys = ["workspaceDir", "workspace_dir", "projectDir", "project_dir", "workspaceRoot", "workspace_root", "cwd", "rootUri", "workspaceUri", "uri", "path"];
  const readObj = (obj: unknown, allowGenericKeys = false): string | undefined => {
    if (!obj || typeof obj !== "object") return undefined;
    const rec = obj as Record<string, unknown>;
    const activeKeys = allowGenericKeys ? keys : keys.slice(0, -2);
    for (const key of activeKeys) {
      const resolved = normalizeHostPath(rec[key]);
      if (resolved && !isExcludedHostWorkspace(resolved)) return resolved;
    }
    return undefined;
  };
  const record = context as Record<string, unknown>;
  const direct = readObj(record)
    ?? readObj(record.workspace, true)
    ?? readObj(record.project, true)
    ?? readObj(record.toolInfo);
  if (direct) return direct;
  if (Array.isArray(record.roots) && record.roots.length === 1) {
    const root = record.roots[0];
    const resolved = typeof root === "string"
      ? normalizeHostPath(root)
      : readObj(root, true);
    if (resolved && !isExcludedHostWorkspace(resolved)) return resolved;
  }
  return undefined;
}

function syncTheme() {
  const context = app.getHostContext();
  const theme = context?.theme ?? "light";
  applyDocumentTheme(theme);
  document.documentElement.classList.toggle("dark", theme === "dark");
  if (context?.styles?.variables) applyHostStyleVariables(context.styles.variables);
}

async function copyText(text: string) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    let handled = false;
    const onCopy = (event: ClipboardEvent) => {
      if (!event.clipboardData) return;
      event.clipboardData.setData("text/plain", text);
      event.preventDefault();
      handled = true;
    };
    document.addEventListener("copy", onCopy, { once: true });
    try {
      document.execCommand("copy");
    } finally {
      document.removeEventListener("copy", onCopy);
    }
    if (handled) return;
    const field = document.createElement("textarea");
    const focused = document.activeElement as HTMLElement | null;
    field.value = text;
    field.style.cssText = "position:fixed;opacity:0;pointer-events:none;";
    (focused?.closest('[role="dialog"]') ?? document.body).append(field);
    field.select();
    const copied = document.execCommand("copy");
    field.remove();
    focused?.focus();
    if (!copied) throw new Error("当前窗口无法访问剪贴板");
  }
}

function Studio() {
  const [lang, setLang] = useState<Lang>(() => loadLang());
  const t = useMemo(() => createTranslator(lang), [lang]);
  const changeLang = (next: Lang) => {
    saveLang(next);
    setLang(next);
  };
  const [state, setState] = useState<StudioState>();
  const latest = useRef<StudioState | undefined>(undefined);
  const backendReloadNotified = useRef(false);
  const [showBackendReload, setShowBackendReload] = useState(false);
  const [ready, setReady] = useState(false);
  const [capabilities, setCapabilities] = useState({ message: false, context: false, links: false });
  const [feedback, setFeedback] = useState<{ text: string; error?: boolean; warning?: boolean; history?: boolean; showText?: boolean }>();
  const [autoSaved, setAutoSaved] = useState(false);
  const autoSaveTimer = useRef<number | undefined>(undefined);
  const [bubbleOpen, setBubbleOpen] = useState(false);
  const [working, setWorking] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const browseSeq = useRef(0);
  const [dialog, setDialog] = useState<"open_project" | "create_project" | "path" | "diff" | "export">();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const settingsReturnFocus = useRef<HTMLElement | null>(null);
  const [exportMode, setExportMode] = useState<ExportMode>("pdf");
  const [exportOutPath, setExportOutPath] = useState("");
  const [exportPdfStripNotes, setExportPdfStripNotes] = useState(false);
  const [exportIncludeAnnotations, setExportIncludeAnnotations] = useState(false);
  const [exportArxivClean, setExportArxivClean] = useState(true);
  const [exportStripLineno, setExportStripLineno] = useState(false);
  const [exportFlatten, setExportFlatten] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportPicking, setExportPicking] = useState(false);
  const [exportResult, setExportResult] = useState<ExportResponse>();
  const [exportError, setExportError] = useState("");
  const [dockOpen, setDockOpen] = useState(false);
  const [activeRemark, setActiveRemark] = useState<RenderedRemark>();
  const [remarkDraft, setRemarkDraft] = useState("");
  const [ctxMenu, setCtxMenu] = useState<{
    page: number;
    x_bp: number;
    y_bp: number;
    clientX: number;
    clientY: number;
    selectedText: string;
    selectedAnchor?: {
      page: number;
      selection: Selection;
      document: string;
    };
    status: "resolving" | "ready" | "error";
    clicked_word?: string;
    anchor?: InsertAnchor;
  }>();
  const ctxMenuSeq = useRef(0);
  const [insertPopup, setInsertPopup] = useState<{
    kind: "cite" | "ref" | "formula" | "figure" | "remark";
    page: number;
    x_bp: number;
    y_bp: number;
    anchor: InsertAnchor;
  }>();
  const [formulaDisplay, setFormulaDisplay] = useState(false);
  const [insertFigPath, setInsertFigPath] = useState("");
  const [insertFigWidth, setInsertFigWidth] = useState("0.8\\textwidth");
  const [insertFigCaption, setInsertFigCaption] = useState("");
  const [insertFigLabel, setInsertFigLabel] = useState("");
  const [insertRemarkText, setInsertRemarkText] = useState("");
  const [importingFig, setImportingFig] = useState(false);
  const [inPlacePara, setInPlacePara] = useState<{
    id: number;
    page: number;
    x_bp: number;
    y_bp: number;
    anchor: ParagraphEditAnchor;
    turboCaret?: PdfCaret;
    turboPainted?: number;
    turboGeometry?: number;
    deactivated?: boolean;
  }>();
  const proseEditor = useRef<ProseEditorControls>(null);
  const [plainProse, setPlainProse] = useState<{
    id: number; document: string; page: number; x: number; y: number;
    anchor: Pick<ParagraphEditAnchor, "file" | "edit_span" | "tex_snippet" | "source_sha256" | "line_ending">;
  }>();
  const inPlaceSeq = useRef(0);
  const inPlaceLiveRef = useRef<{ file: string; span: [number, number]; sha: string; tex: string } | null>(null);
  const turboChain = useRef<Promise<void>>(Promise.resolve());
  const turboSeq = useRef(0);
  const turboPageSeq = useRef(new Map<string, number>());
  const turboDraft = useRef<TurboDraft | null>(null);
  const turboSelection = useRef<{ id: number; text: string } | null>(null);
  const turboEditOrdinal = useRef(0);
  const historyPending = useRef(0);
  const [turboFrames, setTurboFrames] = useState<Record<string, TurboPageFrame>>({});
  const turboFramesRef = useRef(turboFrames);
  turboFramesRef.current = turboFrames;
  const findBarRef = useRef<HTMLFormElement>(null);
  const ctxMenuRef = useRef<HTMLDivElement>(null);
  const prefetchedParaRef = useRef<{
    reqId: number;
    promise: Promise<ParagraphEditAnchor | null>;
    value: ParagraphEditAnchor | null;
  } | null>(null);
  const [selectedFigureId, setSelectedFigureId] = useState<string>();
  const [draggingFigure, setDraggingFigure] = useState(false);
  const [pendingFigureResize, setPendingFigureResize] = useState<{
    id: string;
    file: string;
    line: number;
    page: number;
    origBox: BBox;
    origRatio: number;
    targetRatio: number;
    fromBuildId: string | null;
    fromPageFp: string;
    replacing?: boolean;
  }>();
  const [replaceFigOpen, setReplaceFigOpen] = useState(false);
  const [replaceFigures, setReplaceFigures] = useState<string[]>([]);
  const [loadingReplaceFigs, setLoadingReplaceFigs] = useState(false);
  const [pathInput, setPathInput] = useState("");
  const [projectPath, setProjectPath] = useState("");
  const [mainChoices, setMainChoices] = useState<{ directory: string; files: string[] }>();
  const [agyProjects, setAgyProjects] = useState<AgyProjectItem[]>([]);
  const [loadingProjects, setLoadingProjects] = useState(false);
  const [projectFilter, setProjectFilter] = useState("");
  const projectListSeq = useRef(0);
  const [parentDir, setParentDir] = useState("");
  const [useExistingDir, setUseExistingDir] = useState(false);
  const [projectName, setProjectName] = useState("");
  const [paperTitle, setPaperTitle] = useState("");
  const [template, setTemplate] = useState<ProjectTemplate>("article");
  const [projectJournal, setProjectJournal] = useState("");
  const [comparison, setComparison] = useState("");
  const [page, setPage] = useState(1);
  const [pageInput, setPageInput] = useState("1");
  // A null scale tracks the available pane width.
  const [zoom, setZoom] = useState<number | null>(null);
  const zoomAnchor = useRef<{
    scale: number | null;
    node: HTMLElement;
    x: number;
    y: number;
    relativeX: number;
    relativeY: number;
  }>(null);
  const [drawer, setDrawer] = useState(false);
  const [drawerWidth, setDrawerWidth] = useState(336);
  const [queueWidth, setQueueWidthState] = useState(() => {
    try { const saved = Number(window.localStorage.getItem("agentic-latex-studio-queue-width")); return saved >= 260 && saved <= 560 ? saved : 340; } catch { return 340; }
  });
  const setQueueWidth = (next: number) => {
    setQueueWidthState(next);
    try { window.localStorage.setItem("agentic-latex-studio-queue-width", String(next)); } catch { /* ignore */ }
  };
  const [drawerHeight, setDrawerHeight] = useState(260);
  const [isSideLayout, setIsSideLayout] = useState(() => window.matchMedia("(min-width: 850px)").matches);
  const [bodySize, setBodySize] = useState({ width: 960, height: 640 });
  const bodyFrame = useRef<HTMLDivElement>(null);
  const [tab, setTab] = useState("annotations");
  const [history, setHistory] = useState<{ path: string; data: CheckpointListResponse }>();
  const [checkpointLabel, setCheckpointLabel] = useState("");
  const [restorePreview, setRestorePreview] = useState<{ path: string; preview: RestorePreview }>();
  const [searchOpen, setSearchOpen] = useState(false);
  useViewportSafe(findBarRef, searchOpen);
  useViewportSafe(ctxMenuRef, ctxMenu);
  const [superpowersOpen, setSuperpowersOpen] = useState(false);
  const [agentQueueOpen, setAgentQueueOpen] = useState(false);
  const queueFocus = useRef<string | null>(null);
  const agentTray = useRef<HTMLButtonElement>(null);
  const agentQueuePanel = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    if (agentQueueOpen && !queueFocus.current) agentQueuePanel.current?.focus({ preventScroll: true });
  }, [agentQueueOpen]);
  const queueEdits = useRef(new Map<string, { path: string; comment: string }>());
  const queueSaveTimer = useRef(0);
  const queueSaveChain = useRef<Promise<void>>(Promise.resolve());
  const [claim, setClaim] = useState("");
  const [targetJournal, setTargetJournal] = useState("");
  const [ignoredLayoutAlerts, setIgnoredLayoutAlerts] = useState<Set<string>>(() => new Set());
  const [proofread, setProofread] = useState<{ path: string; data: ProofreadResponse }>();
  const [proofreadLoading, setProofreadLoading] = useState(false);
  const [proofreadRunning, setProofreadRunning] = useState(false);
  const [ignoredProofreadIds, setIgnoredProofreadIds] = useState<Set<string>>(() => new Set());
  const [readonlyNoticesOpen, setReadonlyNoticesOpen] = useState(false);
  const [checkpointSavedFlash, setCheckpointSavedFlash] = useState(false);
  const checkpointFlashTimer = useRef<number | undefined>(undefined);
  const proofreadSeq = useRef(0);
  const proofreadJobSeq = useRef(0);
  const [query, setQuery] = useState("");
  const [match, setMatch] = useState(0);
  const [fitWidth, setFitWidth] = useState(620);
  const turboView = useRef({ zoom, fitWidth });
  turboView.current = { zoom, fitWidth };
  const [epoch, setEpoch] = useState(0);
  const motion = useRef(0);
  const motionTimer = useRef<number | undefined>(undefined);
  const viewport = useRef<HTMLElement>(null);
  const searchField = useRef<HTMLInputElement>(null);
  const searchReturnFocus = useRef<HTMLElement | null>(null);
  const keyboardHandler = useRef<(event: KeyboardEvent) => void>(() => {});
  const wheelHandler = useRef<(event: WheelEvent) => void>(() => {});
  const [grounded, setGrounded] = useState<{
    id: number;
    status: "resolving" | "ready" | "error";
    anchor?: Anchor;
    error?: string;
    page: number;
    selection: Selection;
    document: string;
    annotating?: boolean;
  }>();
  const lookupSeq = useRef(0);
  const pendingLookup = useRef<Promise<Anchor | undefined> | undefined>(undefined);
  const [comment, setComment] = useState("");
  const [composing, setComposing] = useState(false);
  const [pulse, setPulse] = useState<{ build: string; page: number; rects: Rect[]; key: number }>();
  const [agentNote, setAgentNote] = useState("");
  const lastFocus = useRef(-1);
  const pulseKey = useRef(0);
  const operation = useRef(false);
  const selectedDoc = useRef<{ path?: string; mode: "normal" | "diff"; workspace?: string }>({ mode: "normal" });
  const activity = useRef({ dialog: false, grounded: false });
  const [loadingSelection, setLoadingSelection] = useState(false);
  const doc = state?.active_doc;
  const showRemarks = !!(state?.show_remarks ?? doc?.show_remarks);
  const [turboHealth, setTurboHealth] = useState<TurboHealth>();
  const turboHealthRef = useRef<{ path?: string; health: TurboHealth }>(undefined);
  const checkTurboHealth = useRef<(recheck?: boolean) => void>(() => {});
  const turboAvailable = turboHealth?.turbo_available ?? state?.turbo_available === true;
  const turboStatus = turboHealth?.turbo_status ?? (turboAvailable ? "ready" : "checking");
  const turboEnabled = turboAvailable && !showRemarks && doc?.doc_mode === "normal";
  const turboWarmPath = turboEnabled && doc?.build_id ? doc.tex_path : undefined;
  useEffect(() => {
    if (!ready) return;
    let live = true;
    let inFlight = false;
    let retrySession = false;
    let recheckQueued = false;
    let timer: number | undefined;
    const path = doc?.tex_path;
    const publishHealth = (health: TurboHealth) => {
      if (!live) return;
      turboHealthRef.current = { path, health };
      setTurboHealth(health);
    };
    const poll = async (recheck = false) => {
      if (document.hidden || !live) return;
      if (inFlight) {
        recheckQueued ||= recheck;
        return;
      }
      inFlight = true;
      window.clearTimeout(timer);
      retrySession ||= recheck;
      if (recheck) {
        setTurboHealth(previous => ({
          turbo_available: previous?.turbo_available ?? latest.current?.turbo_available === true,
          turbo_status: "checking", detail: "",
        }));
      }
      try {
        let health = await scheduler.call<TurboHealth>(tool.action, {
          action: "turbo_health", ...(path && { tex_path: path }), ...(recheck && { recheck }),
        }, "render");
        if (!live) return;
        if (retrySession && path && health.detail === "session_disconnected") {
          await scheduler.call(tool.action, { action: "turbo_prepare", tex_path: path }, "render");
          if (!live) return;
          health = await scheduler.call<TurboHealth>(tool.action, { action: "turbo_health", tex_path: path }, "render");
        }
        publishHealth(health);
        if (health.turbo_status !== "checking") retrySession = false;
        if (health.turbo_status === "checking") {
          timer = window.setTimeout(() => void poll(), 500);
        }
      } catch {
        retrySession = false;
        const available = latest.current?.turbo_available === true;
        publishHealth({ turbo_available: available, turbo_status: available ? "ready" : "offline",
          detail: available ? "" : "runtime_unavailable" });
      } finally {
        inFlight = false;
        if (recheckQueued) {
          recheckQueued = false;
          void poll(true);
        }
      }
    };
    const pollVisible = () => void poll();
    checkTurboHealth.current = recheck => void poll(recheck);
    pollVisible();
    const interval = window.setInterval(pollVisible, 15_000);
    window.addEventListener("focus", pollVisible);
    document.addEventListener("visibilitychange", pollVisible);
    return () => {
      live = false;
      window.clearTimeout(timer);
      window.clearInterval(interval);
      window.removeEventListener("focus", pollVisible);
      document.removeEventListener("visibilitychange", pollVisible);
    };
  }, [ready, doc?.tex_path]);
  useEffect(() => {
    if (!turboWarmPath) return;
    void scheduler.call(tool.action, { action: "turbo_prepare", tex_path: turboWarmPath }, "render").catch(() => {});
  }, [turboWarmPath]);
  useLayoutEffect(() => {
    if (turboDraft.current && (showRemarks || doc?.doc_mode !== "normal" || turboDraft.current.document !== doc?.tex_path)) {
      leaveTurboDraft();
      setInPlacePara(undefined);
    }
  }, [doc?.tex_path, doc?.doc_mode, showRemarks]);
  const count = doc?.page_count ?? 0;
  const fitScale = fitWidth / physicalPageWidth(doc?.page_sizes_bp?.[page - 1]?.[0]);
  const zoomPercent = Math.round((zoom ?? fitScale) * 100);
  const canPoll = () => !operation.current && !activity.current.dialog && !activity.current.grounded;
  const diagnostics = state?.diagnostics;
  const annotations = state?.annotations ?? [];
  const pending = annotations.filter(unresolved);
  const workspaceDir = state?.workspace_dir ?? selectedDoc.current.workspace;
  const files = workspaceDir ? (state?.available_tex_files ?? []) : [];
  const matchingProjects = useMemo(() => {
    if (!workspaceDir) return [];
    return (state?.projects ?? []).filter(project =>
      samePath(project.project_dir, workspaceDir) || isSubPath(project.project_dir, workspaceDir)
    );
  }, [state?.projects, workspaceDir]);
  const filteredAgyProjects = useMemo(() => {
    const q = projectFilter.trim().toLowerCase();
    if (!q) return agyProjects;
    return agyProjects.filter(item =>
      item.project_name.toLowerCase().includes(q)
      || item.project_dir.toLowerCase().includes(q)
      || (item.main_rel?.toLowerCase().includes(q) ?? false)
      || (item.target_journal?.toLowerCase().includes(q) ?? false)
    );
  }, [agyProjects, projectFilter]);
  const boundHubProjects = useMemo(
    () => agyProjects.filter(item => item.has_manifest),
    [agyProjects]
  );

  function mapProjectList(result: ProjectListResponse): AgyProjectItem[] {
    if (Array.isArray(result.agy_projects)) return result.agy_projects;
    if (Array.isArray(result.projects)) {
      return result.projects.map(project => ({
        project_dir: project.project_dir,
        project_name: project.project_name,
        source: "studio",
        has_manifest: true,
        main_tex: project.main_tex,
        main_rel: project.main_rel,
        target_journal: project.target_journal,
        tex_count: 1,
      }));
    }
    return [];
  }

  function report(error: unknown, prefix: string) {
    setBubbleOpen(false);
    setFeedback({ text: `${prefix}：${error instanceof Error ? error.message : String(error)}`, error: true });
  }

  function publish(next: StudioState) {
    const prev = latest.current;
    if (prev && next.state_seq < prev.state_seq) return;
    if ((next.backend_api_version ?? 1) >= 2) {
      setShowBackendReload(false);
    } else if (!backendReloadNotified.current) {
      backendReloadNotified.current = true;
      let alreadyShown = false;
      try {
        alreadyShown = sessionStorage.getItem(backendReloadNoticeKey) === "1";
        if (!alreadyShown) sessionStorage.setItem(backendReloadNoticeKey, "1");
      } catch {
        // Some embedded views disallow storage. The live view still shows the notice only once.
      }
      setShowBackendReload(!alreadyShown);
    }
    const prevBuildId = prev?.active_doc?.build_id;
    const nextBuildId = next.active_doc?.build_id;
    if (prev?.active_doc?.tex_path !== next.active_doc?.tex_path) setAgentQueueOpen(false);
    if (prev?.active_doc?.tex_path !== next.active_doc?.tex_path ||
        prev?.active_doc?.doc_mode !== next.active_doc?.doc_mode ||
        prev?.active_doc?.show_remarks !== next.active_doc?.show_remarks ||
        (nextBuildId && nextBuildId !== prevBuildId && !next.active_doc?.turbo_preserve_preview)) {
      clearTurboPreview();
    }
    if (prevBuildId !== nextBuildId) {
      scheduler.setView(nextBuildId ?? null, motion.current);
    }
    if (isCompilingState(prev) && !isCompilingState(next) && !operation.current) {
      if ((next.diagnostics?.error_count ?? 0) > 0) {
        setBubbleOpen(false);
        const msg = next.diagnostics?.first_error?.message;
        setFeedback({ text: msg ? `自动编译报错：${msg}` : "自动编译存在错误，可打开诊断查看。", error: true });
      } else if (next.active_doc && prevBuildId !== nextBuildId) {
        const prevFps = prev?.active_doc?.page_fps ?? [];
        const nextFps = next.active_doc.page_fps ?? [];
        const pagesChanged = prevFps.length !== nextFps.length || nextFps.some((fp, i) => fp !== prevFps[i]);
        if (pagesChanged) {
          setFeedback({ text: `已更新预览（${((next.active_doc.timing_ms ?? 0) / 1000).toFixed(1)}s）` });
        }
      }
    }
    const merged: StudioState = (
      next.text_layer == null
      && prev?.text_layer
      && prev.active_doc?.tex_path === next.active_doc?.tex_path
    )
      ? { ...next, text_layer: prev.text_layer }
      : next;
    latest.current = merged;
    setState(merged);
    if (next.text_layer == null && nextBuildId && prevBuildId !== nextBuildId) {
      void refresh("poll").catch(() => {});
    }
  }

  async function refresh(lane: "poll" | "interactive" = "interactive", workspace?: string) {
    const current = selectedDoc.current;
    const ws = workspace ?? current.workspace;
    const next = await scheduler.call<StudioState>(tool.state, {
      isolated: true,
      include_text_layer: true,
      ...(current.path && { tex_path: current.path, doc_mode: current.mode }),
      ...(ws && { workspace_dir: ws }),
    }, lane);
    if (selectedDoc.current === current) publish(next);
  }

  useEffect(() => {
    let live = true;
    let connected = false;
    let received = false;
    let workspace: string | undefined;
    let fallback: number | undefined;
    let polling = false;
    app.ontoolinput = ({ arguments: args }) => {
      const nextWs = typeof args?.workspace_dir === "string" ? cleanPathInput(args.workspace_dir) : "";
      workspace = nextWs || undefined;
      if (typeof args?.tex_path === "string" && cleanPathInput(args.tex_path)) {
        selectedDoc.current = { path: cleanPathInput(args.tex_path), mode: "normal", workspace };
      } else if (workspace) {
        selectedDoc.current = { mode: "normal", workspace };
      }
    };
    app.ontoolresult = ({ structuredContent, isError }) => {
      received = true;
      if (isError) setFeedback({ text: "Agent 发起的操作失败，请检查诊断或重试。", error: true });
      const compact = structuredContent as Partial<StudioState> | undefined;
      if (compact && "workspace_dir" in compact) {
        const nextWs = typeof compact.workspace_dir === "string" ? cleanPathInput(compact.workspace_dir) : "";
        workspace = nextWs || undefined;
        selectedDoc.current = {
          path: compact.active_doc?.tex_path,
          mode: compact.active_doc?.doc_mode ?? "normal",
          workspace,
        };
      }
      const focus = compact?.focus_target;
      if (focus && latest.current?.active_doc?.build_id === focus.build_id && focus.seq > (latest.current.focus_target?.seq ?? -1)) {
        publish({ ...latest.current, focus_target: focus });
      }
      if (connected) void refresh("interactive", workspace).catch(error => report(error, "读取文档失败"));
    };
    app.onhostcontextchanged = () => {
      syncTheme();
      if (!workspace && !selectedDoc.current.workspace) {
        const hostWs = extractHostWorkspace(app.getHostContext());
        if (hostWs) {
          workspace = hostWs;
          selectedDoc.current = { ...selectedDoc.current, workspace: hostWs };
          if (connected && !operation.current) {
            void refresh("interactive", hostWs).catch(error => report(error, "读取文档失败"));
          }
        }
      }
    };
    void (async () => {
      try {
        await app.connect();
        if (!live) return;
        connected = true;
        syncTheme();
        if (!workspace && !selectedDoc.current.workspace) {
          const hostWs = extractHostWorkspace(app.getHostContext());
          if (hostWs) {
            workspace = hostWs;
            selectedDoc.current = { ...selectedDoc.current, workspace: hostWs };
          }
        }
        const caps = app.getHostCapabilities();
        setCapabilities({ message: !!caps?.message, context: !!caps?.updateModelContext, links: !!caps?.openLinks });
        setReady(true);
        if (received) await refresh("interactive", workspace);
        else fallback = window.setTimeout(() => {
          if (!received) void refresh("interactive", workspace).catch(error => report(error, "读取文档失败"));
        }, 250);
      } catch (error) {
        if (live) report(error, connected ? "读取文档失败" : "连接宿主失败");
      }
    })();

    const timer = window.setInterval(async () => {
      if (!connected || polling || scheduler.controlBusy || !canPoll()) return;
      polling = true;
      try {
        const before = latest.current;
        if (!before || isCompilingState(before)) {
          await refresh("poll");
          return;
        }
        const current = selectedDoc.current;
        const stamp = await scheduler.call<StateStamp>(tool.state, {
          isolated: true,
          auto_compile: true,
          since_seq: before.state_seq,
          since_checkpoints_seq: before.checkpoints_seq,
          ...(current.workspace && { workspace_dir: current.workspace }),
          ...(current.path && { tex_path: current.path, doc_mode: current.mode }),
        }, "poll");
        if (!live || latest.current !== before || !canPoll()) return;
        if (stamp.changed) await refresh("poll");
        else if (stamp.stale_source !== before.stale_source || isCompilingState(stamp) !== isCompilingState(before)) {
          publish({ ...before, ...stamp });
        }
      } catch (error) {
        if (live) report(error, "同步文档失败");
      } finally {
        polling = false;
      }
    }, 1500);

    return () => { live = false; window.clearTimeout(fallback); window.clearInterval(timer); };
  }, []);

  useLayoutEffect(() => {
    activity.current = { dialog: !!dialog || !!restorePreview || settingsOpen, grounded: !!grounded };
  }, [dialog, restorePreview, settingsOpen, grounded]);

  const historyPath = doc?.tex_path;
  const historyData = history?.path === historyPath ? history?.data : undefined;
  useEffect(() => {
    if (!drawer || tab !== "history" || !historyPath || working) return;
    let active = true;
    void scheduler.call<CheckpointListResponse>(tool.checkpoints, { action: "list", tex_path: historyPath })
      .then(data => { if (active) setHistory({ path: historyPath, data }); })
      .catch(error => { if (active) report(error, "读取版本失败"); });
    return () => { active = false; };
  }, [drawer, tab, historyPath, state?.checkpoints_seq, state?.stale_source, working]);

  function runProofread(texPath: string) {
    const reqId = ++proofreadSeq.current;
    setProofreadLoading(true);
    void scheduler.call<ProofreadResponse>(tool.proofread, { action: "status", tex_path: texPath })
      .then(data => {
        if (proofreadSeq.current === reqId) setProofread({ path: texPath, data });
      })
      .catch(() => {
        /* Non-blocking: compile diagnostics remain fully usable if proofread is unavailable. */
      })
      .finally(() => {
        if (proofreadSeq.current === reqId) setProofreadLoading(false);
      });
  }

  function startBackgroundProofread(texPath: string, force = false) {
    if (proofreadRunning || building) return;
    const jobRunId = ++proofreadJobSeq.current;
    setProofreadRunning(true);
    void (async () => {
      try {
        const prep = await scheduler.call<ProofreadResponse>(tool.proofread, {
          action: "prepare",
          tex_path: texPath,
          force,
        });
        if (proofreadJobSeq.current !== jobRunId) return;
        if (prep.status === "already_cached" || !prep.bg_prompt) {
          setProofread({ path: texPath, data: prep });
          setFeedback({ text: "全文已轻检缓存，无需重复扫描" });
          return;
        }
        const msgRes = await app.sendMessage({
          role: "user",
          content: [{ type: "text", text: prep.bg_prompt }],
          _meta: { "com.google.antigravity/message": { target: "new", model: "flash_lite" } },
        } as Parameters<App["sendMessage"]>[0]);
        if (proofreadJobSeq.current !== jobRunId) return;
        if ("isError" in msgRes && msgRes.isError) {
          throw new Error("后台轻检子代理启动被宿主拒绝");
        }
        const rawMeta = (msgRes as unknown as Record<string, unknown>)?._meta as Record<string, unknown> | undefined;
        const agyMeta = rawMeta?.["com.google.antigravity/message"] as Record<string, unknown> | undefined;
        const convId = typeof agyMeta?.conversationId === "string" ? agyMeta.conversationId : "";
        if (!convId) {
          throw new Error("未获取到后台轻检会话 ID");
        }
        for (let attempt = 0; attempt < 35; attempt++) {
          await new Promise<void>(resolve => window.setTimeout(resolve, 1500));
          if (proofreadJobSeq.current !== jobRunId) return;
          const res = await scheduler.call<ProofreadResponse>(tool.proofread, {
            action: "collect",
            tex_path: texPath,
            conversation_id: convId,
            ...(prep.job_id ? { job_id: prep.job_id } : {}),
          }, "poll");
          if (proofreadJobSeq.current !== jobRunId) return;
          if (res.done) {
            setProofread({ path: texPath, data: res });
            const found = res.published_count ?? res.issues.length;
            setFeedback({
              text: found > 0
                ? `轻检完成：发现 ${found} 处可秒修项`
                : "轻检完成：未发现拼写语法硬伤",
            });
            return;
          }
        }
        setFeedback({ text: "后台轻检仍在运行中，稍后可点击刷新图标查看结果", warning: true });
      } catch (error) {
        if (proofreadJobSeq.current === jobRunId) {
          report(error, "后台轻检失败");
        }
      } finally {
        if (proofreadJobSeq.current === jobRunId) {
          setProofreadRunning(false);
        }
      }
    })();
  }

  useEffect(() => {
    return () => {
      proofreadJobSeq.current++;
      setProofreadRunning(false);
    };
  }, [doc?.tex_path]);

  useEffect(() => {
    if (!drawer || tab !== "diagnostics" || !doc?.tex_path || state?.build_in_progress) return;
    runProofread(doc.tex_path);
  }, [drawer, tab, doc?.tex_path, doc?.build_id, state?.state_seq, state?.build_in_progress]);

  function settleViewport() {
    const next = ++motion.current;
    scheduler.setView(latest.current?.active_doc?.build_id ?? null, next);
    window.clearTimeout(motionTimer.current);
    motionTimer.current = window.setTimeout(() => setEpoch(next), 80);
  }

  useLayoutEffect(() => {
    const element = viewport.current;
    if (!element) return;
    const update = () => {
      setFitWidth(Math.max(1, element.clientWidth - 32));
      settleViewport();
    };
    const observer = new ResizeObserver(update);
    observer.observe(element);
    const wheel = (event: WheelEvent) => wheelHandler.current(event);
    element.addEventListener("wheel", wheel, { passive: false });
    window.addEventListener("resize", update);
    update();
    return () => {
      observer.disconnect();
      element.removeEventListener("wheel", wheel);
      window.removeEventListener("resize", update);
      window.clearTimeout(motionTimer.current);
    };
  }, []);

  useLayoutEffect(() => {
    const media = window.matchMedia("(min-width: 850px)");
    const syncMedia = () => setIsSideLayout(media.matches);
    syncMedia();
    media.addEventListener("change", syncMedia);
    const frame = bodyFrame.current;
    const observer = frame ? new ResizeObserver(() => {
      setBodySize({ width: frame.clientWidth, height: frame.clientHeight });
    }) : undefined;
    if (frame && observer) {
      observer.observe(frame);
      setBodySize({ width: frame.clientWidth, height: frame.clientHeight });
    }
    return () => {
      media.removeEventListener("change", syncMedia);
      observer?.disconnect();
    };
  }, []);

  function goTo(target: number, rect?: Rect, behavior: ScrollBehavior = "smooth") {
    const frame = viewport.current;
    const node = frame?.querySelector<HTMLElement>(`[data-page="${target}"]`);
    if (!frame || !node) return;
    const bounds = node.getBoundingClientRect();
    const container = frame.getBoundingClientRect();
    const dimensions = latest.current?.active_doc?.page_sizes_bp?.[target - 1];
    const ratio = dimensions ? bounds.width / dimensions[0] : 1;
    const top = frame.scrollTop + bounds.top - container.top;
    const left = frame.scrollLeft + bounds.left - container.left;
    frame.scrollTo({
      top: rect ? top + (rect[1] + rect[3] / 2) * ratio - frame.clientHeight / 2 : top - 16,
      left: rect ? left + (rect[0] + rect[2] / 2) * ratio - frame.clientWidth / 2 : frame.scrollLeft,
      behavior,
    });
    setPage(target);
  }

  function highlight(build: string, target: number, rects: Rect[]) {
    setPulse({ build, page: target, rects, key: ++pulseKey.current });
    goTo(target, rects[0]);
  }

  useLayoutEffect(() => {
    goTo(1, undefined, "instant");
    setPage(1);
  }, [doc?.tex_path, doc?.doc_mode]);

  useLayoutEffect(() => {
    const focus: Focus | null | undefined = state?.focus_target;
    if (!focus || focus.seq <= lastFocus.current || !doc || focus.build_id !== doc.build_id || !doc.page_sizes_bp?.[focus.page - 1]) return;
    lastFocus.current = focus.seq;
    setAgentNote(focus.note);
    highlight(focus.build_id, focus.page, focus.rects_bp);
  }, [state?.focus_target, doc]);

  useLayoutEffect(() => {
    lookupSeq.current++;
    setGrounded(undefined);
    window.getSelection()?.removeAllRanges();
  }, [doc?.tex_path, doc?.doc_mode]);

  useEffect(() => setPageInput(String(page)), [page]);

  useEffect(() => {
    if (dialog === "open_project" && workspaceDir && !projectPath && !mainChoices) {
      setProjectPath(workspaceDir);
    }
  }, [dialog, workspaceDir]);

  useEffect(() => {
    if (!ready || doc?.build_id || workspaceDir || dialog) return;
    let live = true;
    const reqId = ++projectListSeq.current;
    void scheduler.call<ProjectListResponse>(tool.project, { action: "list" }).then(result => {
      if (!live || projectListSeq.current !== reqId) return;
      setAgyProjects(mapProjectList(result));
    }).catch(() => {
      /* Unbound Hub remains usable even if listing fails. */
    });
    return () => { live = false; };
  }, [ready, doc?.build_id, workspaceDir, dialog]);

  useEffect(() => {
    if (!feedback || feedback.error || feedback.warning || bubbleOpen) return;
    const timer = window.setTimeout(() => setFeedback(undefined), feedback.history ? 2200 : 4800);
    return () => window.clearTimeout(timer);
  }, [feedback, bubbleOpen]);

  function onScroll() {
    settleViewport();
    const frame = viewport.current;
    if (!frame) return;
    const midpoint = frame.getBoundingClientRect().top + Math.min(48, frame.clientHeight / 2);
    const node = pageAtY(frame, midpoint);
    if (node) setPage(Number(node.dataset.page));
  }

  function changeZoom(update: (scale: number) => number | null, point?: { x: number; y: number }) {
    const frame = viewport.current;
    if (!frame) return;
    const viewportBounds = frame.getBoundingClientRect();
    const x = point?.x ?? viewportBounds.left + frame.clientWidth / 2;
    const y = point?.y ?? viewportBounds.top + frame.clientHeight / 2;
    const node = pageAtY(frame, y);
    if (!node) return;
    const bounds = node.getBoundingClientRect();
    const current = zoomAnchor.current ? zoomAnchor.current.scale : zoom;
    const widthBp = doc?.page_sizes_bp?.[Number(node.dataset.page) - 1]?.[0];
    const value = update(current ?? (point ? bounds.width / physicalPageWidth(widthBp) : fitScale));
    const next = value === null ? null : Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, value));
    if (next === current) return;
    zoomAnchor.current = next === zoom ? null : { scale: next, node, x, y, relativeX: (x - bounds.left) / bounds.width,
      relativeY: (y - bounds.top) / bounds.height };
    settleViewport();
    setZoom(next);
  }

  // Restore the same point on the page once its new dimensions are in the DOM.
  useLayoutEffect(() => {
    const anchor = zoomAnchor.current;
    if (!anchor || anchor.scale !== zoom) return;
    zoomAnchor.current = null;
    if (!anchor.node.isConnected) return;
    const bounds = anchor.node.getBoundingClientRect();
    viewport.current?.scrollBy({
      left: bounds.left + anchor.relativeX * bounds.width - anchor.x,
      top: bounds.top + anchor.relativeY * bounds.height - anchor.y,
      behavior: "instant",
    });
  }, [zoom]);

  const matches = useMemo(() => {
    const normalized = query.trim().replace(/\s+/g, " ").toLowerCase();
    if (!normalized || !searchOpen || !doc?.build_id) return [];
    return Array.from({ length: count }, (_, index) => {
      const target = index + 1;
      const frame = turboEnabled ? turboFrames[turboPageKey(doc.tex_path, target)] : undefined;
      return searchPage(frame?.words ?? state?.text_layer?.[index] ?? emptyWords, normalized)
        .map(rects => ({ page: target, rects }));
    }).flat();
  }, [state?.text_layer, doc?.tex_path, doc?.build_id, count, turboEnabled, turboFrames, query, searchOpen]);

  const selectedMatch = matches.length ? Math.min(match, matches.length - 1) : 0;
  const activeMatch = matches[selectedMatch];

  const searchOverlays = useMemo(() => {
    const byPage = new Map<number, Rect[]>();
    for (const item of matches) {
      const rects = byPage.get(item.page) ?? [];
      rects.push(...item.rects);
      byPage.set(item.page, rects);
    }
    return byPage;
  }, [matches]);

  function stepMatch(offset: number) {
    if (matches.length) setMatch((selectedMatch + offset + matches.length) % matches.length);
  }

  const matchRect = activeMatch?.rects[0];
  useLayoutEffect(() => {
    if (activeMatch && matchRect) goTo(activeMatch.page, matchRect);
  }, [query, selectedMatch, activeMatch?.page, matchRect?.[0], matchRect?.[1], matchRect?.[2], matchRect?.[3]]);

  function openFind() {
    if (!searchOpen) {
      searchReturnFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      setMatch(0);
      setSearchOpen(true);
    }
    requestAnimationFrame(() => {
      searchField.current?.focus();
      searchField.current?.select();
    });
  }

  function closeFind() {
    setSearchOpen(false);
    const previous = searchReturnFocus.current;
    if (previous?.isConnected && previous !== document.body) previous.focus({ preventScroll: true });
    else viewport.current?.querySelector<HTMLElement>(`[data-page="${page}"]`)?.focus({ preventScroll: true });
  }

  async function run(prefix: string, work: () => Promise<void>) {
    if (operation.current) return;
    operation.current = true;
    setWorking(true);
    setFeedback(undefined);
    try { await turboChain.current; await work(); } catch (error) { report(error, prefix); }
    finally { operation.current = false; setWorking(false); }
  }

  function compile(args: Record<string, unknown>) {
    void run("编译失败", async () => {
      const workspace = selectedDoc.current.workspace;
      const result = await scheduler.call<{ status?: string; tex_path?: string; doc_mode?: "normal" | "diff" }>(
        tool.compile, { ...args, ...(workspace && { workspace_dir: workspace }) });
      const nextPath = result.tex_path ?? (typeof args.tex_path === "string" ? args.tex_path : selectedDoc.current.path);
      const nextMode = result.doc_mode ?? (args.doc_mode === "diff" || args.old_target ? "diff" : (args.doc_mode === "normal" ? "normal" : selectedDoc.current.mode));
      selectedDoc.current = { path: nextPath, mode: nextMode, workspace: dialog === "path" ? undefined : workspace };
      setDialog(undefined);
      await refresh();
      setBubbleOpen(false);
      if (result.status === "error" || (latest.current?.diagnostics?.error_count ?? 0) > 0) {
        const firstErr = latest.current?.diagnostics?.first_error?.message;
        setFeedback({ text: firstErr ? `编译报错：${firstErr}` : "编译失败，可打开诊断面板查看日志。", error: true });
      } else if (latest.current?.active_doc) {
        const seconds = ((latest.current.active_doc.timing_ms ?? 0) / 1000).toFixed(1);
        setFeedback({ text: t(`编译完成（${seconds}s）`, `Compiled (${seconds}s)`) });
      }
    });
  }

  function showOpenProject() {
    browseSeq.current++;
    setBrowsing(false);
    setProjectPath(workspaceDir ?? "");
    setMainChoices(undefined);
    setProjectFilter("");
    setFeedback(undefined);
    setDialog("open_project");
    const reqId = ++projectListSeq.current;
    setLoadingProjects(true);
    void scheduler.call<ProjectListResponse>(tool.project, { action: "list" }).then(result => {
      if (projectListSeq.current !== reqId) return;
      if (Array.isArray(result.agy_projects)) {
        setAgyProjects(result.agy_projects);
      } else if (Array.isArray(result.projects)) {
        setAgyProjects(result.projects.map(project => ({
          project_dir: project.project_dir,
          project_name: project.project_name,
          source: "studio",
          has_manifest: true,
          main_tex: project.main_tex,
          main_rel: project.main_rel,
          target_journal: project.target_journal,
          tex_count: 1,
        })));
      }
    }).catch(() => {
      /* Keep manual path input immediately usable even if background listing fails. */
    }).finally(() => {
      if (projectListSeq.current === reqId) setLoadingProjects(false);
    });
  }

  function showCreateProject(initializeHere = false, targetDir?: string) {
    browseSeq.current++;
    projectListSeq.current++;
    setBrowsing(false);
    setLoadingProjects(false);
    setUseExistingDir(initializeHere);
    setParentDir(initializeHere ? cleanPathInput(targetDir ?? workspaceDir ?? "") : "");
    setProjectName("");
    setPaperTitle("");
    setTemplate("article");
    setProjectJournal("");
    setFeedback(undefined);
    setDialog("create_project");
    if (!initializeHere) void run("读取项目设置失败", async () => {
      const result = await scheduler.call<{ default_parent: string }>(tool.project, { action: "list" });
      setParentDir(result.default_parent);
    });
  }

  function browseFolder(initialDir: string, select: (path: string) => void) {
    if (browsing || operation.current) return;
    const reqId = ++browseSeq.current;
    setBrowsing(true);
    setFeedback(undefined);
    void scheduler.call<{ path?: string; cancelled?: boolean; error?: string }>(tool.project, {
      action: "pick_folder", project_dir: initialDir,
    }).then(result => {
      if (browseSeq.current !== reqId) return;
      if (result.error) {
        report(new Error(result.error), "选择文件夹失败");
        return;
      }
      if (result.path) select(result.path);
    }).catch(error => {
      if (browseSeq.current === reqId) report(error, "选择文件夹失败");
    }).finally(() => {
      if (browseSeq.current === reqId) setBrowsing(false);
    });
  }

  function changeProject(args: Record<string, unknown>, errorMessage: string) {
    browseSeq.current++;
    projectListSeq.current++;
    setBrowsing(false);
    setLoadingProjects(false);
    void run(errorMessage, async () => {
      const result = await scheduler.call<ProjectResult>(tool.project, args);
      if (result.status === "choose_main") {
        setProjectPath(result.workspace_dir);
        setMainChoices({ directory: result.workspace_dir, files: result.candidates });
        setDialog("open_project");
        return;
      }
      const nextWorkspace = result.project?.project_dir ?? result.workspace_dir ?? result.state?.workspace_dir ?? undefined;
      const nextPath = result.project?.main_tex_abs ?? result.tex_path ?? result.state?.active_doc?.tex_path ?? result.project?.main_tex;
      selectedDoc.current = {
        path: nextPath,
        mode: result.state?.active_doc?.doc_mode ?? "normal",
        workspace: nextWorkspace,
      };
      setDialog(undefined);
      setMainChoices(undefined);
      if (
        result.state &&
        (!result.state.active_doc?.build_id ||
          (Array.isArray(result.state.active_doc.page_sizes_bp) && Array.isArray(result.state.outline)))
      ) {
        publish(result.state);
      }
      await refresh();
      if (result.compile_error) {
        setFeedback({ text: `项目已绑定，但初始编译未完成：${result.compile_error}`, warning: true });
      } else if ((latest.current?.diagnostics?.error_count ?? 0) > 0) {
        setFeedback({ text: latest.current?.diagnostics?.first_error?.message ?? "编译失败，请查看诊断。", error: true });
      } else if (nextWorkspace) {
        setFeedback({ text: `已打开并绑定项目「${filename(nextWorkspace)}」` });
      }
    });
  }

  function openProject(directory: string, main?: string) {
    const resolvedDir = resolveWorkspacePath(directory, workspaceDir);
    const cleanedMain = main ? cleanPathInput(main) : undefined;
    changeProject({
      action: "open_project",
      project_dir: resolvedDir,
      ...(cleanedMain && { main_tex: cleanedMain }),
      ...(workspaceDir && { workspace_dir: workspaceDir }),
    }, "打开项目失败");
  }

  function createCheckpoint(path: string) {
    void run("存档失败", async () => {
      const data = await scheduler.call<CheckpointListResponse>(tool.checkpoints, {
        action: "create", tex_path: path, label: checkpointLabel.trim(),
      });
      setHistory({ path, data });
      setCheckpointLabel("");
      setCheckpointSavedFlash(true);
      window.clearTimeout(checkpointFlashTimer.current);
      checkpointFlashTimer.current = window.setTimeout(() => setCheckpointSavedFlash(false), 1500);
      await refresh();
    });
  }

  function previewCheckpoint(path: string, id: string) {
    void run("读取回退预览失败", async () => {
      const preview = await scheduler.call<RestorePreview>(tool.checkpoints, {
        action: "preview_restore", tex_path: path, checkpoint_id: id,
      });
      setRestorePreview({ path, preview });
    });
  }

  function restoreCheckpoint() {
    if (!restorePreview) return;
    const { path, preview } = restorePreview;
    void run("回退失败", async () => {
      const data = await scheduler.call<CheckpointListResponse>(tool.checkpoints, {
        action: "restore", tex_path: path, checkpoint_id: preview.checkpoint.id,
      });
      selectedDoc.current = { ...selectedDoc.current, path, mode: "normal" };
      setRestorePreview(undefined);
      setHistory({ path, data });
      setBubbleOpen(false);
      setFeedback({ text: "已回退至所选版本" });
      await refresh();
    });
  }

  function compileCurrent(clean = false) {
    if (!doc || operation.current) return;
    clearTurboPreview();
    compile(doc.doc_mode === "diff" ? { tex_path: doc.tex_path, doc_mode: "diff", full_clean: clean, recompile: true }
      : { tex_path: doc.tex_path, full_clean: clean, recompile: true });
  }

  async function jumpSource(anchor: Anchor) {
    try {
      const result = await app.request({
        method: "com.google.antigravity/toggle-aux-pane",
        params: { tabType: "fileView", uri: anchor.file_uri },
      } as unknown as Parameters<App["request"]>[0], z.object({ isError: z.boolean().optional() }).passthrough(), { timeout: 4_000 });
      if ("isError" in result && result.isError) throw new Error("宿主未能打开源文件");
    } catch {
      if (capabilities.links) {
        try {
          const result = await app.openLink({ url: anchor.file_uri });
          if (!result.isError) return;
        } catch { /* Continue to the clipboard fallback. */ }
      }
      await copyText(`${anchor.file}:${anchor.line_start}`);
      setFeedback({ text: "无法打开源码，已复制文件路径和行号。" });
    }
  }

  function lookupAnchor(reqId: number, build: string, texPath: string, target: number, selection: Selection) {
    const [x, y, width, height] = selection.rect;
    const point = (latest.current?.backend_api_version ?? 1) >= 4 ? selection.semanticPoint : undefined;
    const task = turboChain.current.then(() => scheduler.call<Anchor>(tool.sync, {
      build_id: build, tex_path: texPath, direction: "inverse", page: target,
      x_bp: point?.[0] ?? x + width / 2, y_bp: point?.[1] ?? y + height / 2,
      ...(point && { semantic_field: true }),
      ...(width > 0 && height > 0 && { rect_bp: selection.rect }),
      ...(selection.text && { selected_text: selection.text.slice(0, 6000) }),
      ...(selection.contextBefore && { context_before: selection.contextBefore.slice(0, 300) }),
      ...(selection.contextAfter && { context_after: selection.contextAfter.slice(0, 300) }),
      crop_preview: selection.box,
    })).then(anchor => {
      if (lookupSeq.current !== reqId || latest.current?.active_doc?.tex_path !== texPath) return undefined;
      if (point && !anchor.semantic_kind && !selection.text) {
        setGrounded(prev => prev?.id === reqId ? undefined : prev);
        return undefined;
      }
      if (anchor.build_id && anchor.build_id !== build) void refresh("poll");
      if (point && !anchor.semantic_kind && headingDepth(anchor) > 0) {
        prefetchParagraph(reqId, anchor.build_id ?? build, texPath, target, selection);
      }
      setGrounded(prev => prev?.id === reqId ? { ...prev, status: "ready", anchor, error: undefined,
        selection: anchor.semantic_kind && anchor.rects_bp?.length ? { ...prev.selection, text: anchor.selected_text,
          rects: anchor.rects_bp, anchorRect: anchor.rects_bp[0] } : prev.selection } : prev);
      return anchor;
    }).catch(error => {
      if (lookupSeq.current === reqId) {
        const message = error instanceof Error ? error.message : String(error);
        setGrounded(prev => prev?.id === reqId ? { ...prev, status: "error", error: message } : prev);
      }
      return undefined;
    });
    pendingLookup.current = task;
    return task;
  }

  function prefetchParagraph(reqId: number, build: string, texPath: string, page: number, selection: Selection) {
    const [x, y, w, h] = selection.rects?.[0] ?? selection.rect;
    const entry = { reqId, promise: Promise.resolve<ParagraphEditAnchor | null>(null), value: null as ParagraphEditAnchor | null };
    entry.promise = resolveParagraph(texPath, build, { page, x_bp: x + w / 2, y_bp: y + h / 2,
      clicked_word: selection.text.trim().split(/\s+/)[0] }).then(anchor => {
      if (anchor?.direct_editable) entry.value = anchor;
      return entry.value;
    }).catch(() => null);
    prefetchedParaRef.current = entry;
  }

  function selectPdf(target: number, selection: Selection) {
    const build = doc?.build_id;
    if (!build || !doc || operation.current) return;
    if (selection.semanticPoint && !selection.text && (state?.backend_api_version ?? 1) < 4) return;
    ctxMenuSeq.current++;
    setCtxMenu(undefined);
    const [x, y, width, height] = selection.rect;
    if (selection.jump) {
      setLoadingSelection(true);
      void run("SyncTeX 定位失败", async () => {
        try {
          const anchor = await scheduler.call<Anchor>(tool.sync, {
            build_id: build, tex_path: doc.tex_path, direction: "inverse", page: target,
            x_bp: x + width / 2, y_bp: y + height / 2,
          });
          if (latest.current?.active_doc?.tex_path !== doc.tex_path) return;
          if (anchor.build_id && anchor.build_id !== build) void refresh("poll");
          await jumpSource(anchor);
        } finally {
          setLoadingSelection(false);
        }
      });
      return;
    }
    // Open the popover immediately (0 ms) and resolve SyncTeX asynchronously in background.
    const reqId = ++lookupSeq.current;
    setComment("");
    setComposing(false);
    pendingLookup.current = undefined;
    setGrounded({ id: reqId, status: "resolving", page: target, selection, document: doc.tex_path });
    window.getSelection()?.removeAllRanges();
    prefetchedParaRef.current = null;
    closePdfEditor();
    if (!selection.box && selection.text && !selection.semanticPoint) {
      prefetchParagraph(reqId, build, doc.tex_path, target, selection);
    }
    if (!selection.box) void lookupAnchor(reqId, build, doc.tex_path, target, selection);
  }

  function annotateSelection(current: NonNullable<typeof grounded>) {
    setGrounded(previous => previous?.id === current.id ? { ...previous, annotating: true } : previous);
    if (current.selection.box && doc?.build_id) {
      void lookupAnchor(current.id, doc.build_id, current.document, current.page, current.selection);
    }
  }

  async function resolveCurrentPayload(current: NonNullable<typeof grounded>, noteText: string) {
    let anchor = current.anchor;
    if (!anchor && current.status === "resolving" && pendingLookup.current) {
      anchor = await Promise.race([
        pendingLookup.current,
        new Promise<undefined>(resolve => window.setTimeout(() => resolve(undefined), 1800)),
      ]);
    }
    const base = anchor ? { ...anchor, selected_text: anchor.semantic_kind ? anchor.selected_text : current.selection.text } : {
      file: current.document,
      tex_file: current.document,
      page: current.page,
      selected_text: current.selection.text,
    };
    return { anchor, markdown: anchorMarkdown(base, noteText) };
  }

  function enqueueSelection(current: NonNullable<typeof grounded>, origin: DOMRect) {
    const build = doc?.build_id;
    const note = comment.trim();
    const { document: path, page, selection } = current;
    if (!build || !note) return;
    void run(t("保存批注失败"), async () => {
      await saveQueueInstructions();
      const { anchor } = await resolveCurrentPayload(current, note);
      const { crop_data_uri: _preview, ...source } = anchor ?? {};
      const file = anchor?.file ?? path;
      const groundedRects = anchor?.build_id === build && anchor.rects_bp?.length ? anchor.rects_bp : selection.rects;
      await persistAnnotation("add", path, {
        ...source, file, tex_file: file, line: anchor?.line_start, build_id: build, page,
        rects_bp: selection.box ? [selection.rect] : groundedRects?.length ? groundedRects : [selection.rect],
        ...(selection.box && { crop_box_bp: selection.rect }),
        selected_text: anchor?.semantic_kind ? anchor.selected_text : selection.text, comment: note, status: "open",
      }, undefined, origin);
    });
  }

  function forward(location: SourceLocation, searchText?: string) {
    const build = doc?.build_id;
    if (!build || !doc || (!location.line && !searchText)) return;
    void run("SyncTeX 定位失败", async () => {
      const projection = await scheduler.call<Projection>(tool.sync, {
        build_id: build, tex_path: doc.tex_path, direction: "forward",
        ...(location.file && { tex_file: location.file }),
        ...(location.line && { line: location.line }),
        ...(searchText && { search_text: searchText }),
      });
      if (latest.current?.active_doc?.tex_path !== doc.tex_path) return;
      if (projection.page) highlight(latest.current?.active_doc?.build_id ?? build, projection.page, projection.rects_bp);
      else setFeedback({ text: "当前 PDF 中未找到对应位置。" });
    });
  }

  async function persistAnnotation(action: "add" | "update" | "delete", path: string,
                                   annotation?: Record<string, unknown>, id?: string, origin?: DOMRect) {
    const result = await scheduler.call<{ annotations: Annotation[] }>(tool.annotations, {
      action, tex_path: path, ...(annotation && { annotation }), ...(id && { annotation_id: id }),
    });
    if (action === "add" && latest.current?.active_doc?.tex_path === path) {
      const priorOpen = (latest.current.annotations ?? []).filter(item => item.status !== "resolved").length;
      const orbColor = FIREFLY_COLORS[priorOpen % FIREFLY_COLORS.length];
      lookupSeq.current++;
      setGrounded(undefined);
      window.getSelection()?.removeAllRanges();
      if (origin) await flyToAgentTray(origin, agentTray.current, orbColor);
      setFeedback({ text: "已保存批注。" });
    }
    if (latest.current?.active_doc?.tex_path === path) publish({ ...latest.current, annotations: result.annotations });
  }

  function mutate(action: "update" | "delete", path: string, annotation?: Record<string, unknown>, id?: string) {
    void run(t("保存批注失败"), async () => {
      await saveQueueInstructions();
      await persistAnnotation(action, path, annotation, id);
    });
  }

  function saveQueueInstructions() {
    window.clearTimeout(queueSaveTimer.current);
    const task = queueSaveChain.current.then(async () => {
      for (const [id, edit] of [...queueEdits.current]) {
        await persistAnnotation("update", edit.path, { comment: edit.comment }, id);
        if (queueEdits.current.get(id) === edit) queueEdits.current.delete(id);
      }
    });
    queueSaveChain.current = task.catch(() => {});
    return task;
  }

  function editQueueInstruction(path: string, id: string, comment: string) {
    queueEdits.current.set(id, { path, comment });
    window.clearTimeout(queueSaveTimer.current);
    queueSaveTimer.current = window.setTimeout(() => {
      void saveQueueInstructions().catch(error => report(error, t("保存批注失败")));
    }, 250);
  }

  function sendQueue(path: string) {
    send(async () => {
      await saveQueueInstructions();
      const current = latest.current;
      const entries = current?.active_doc?.tex_path === path ? (current.annotations ?? []).filter(unresolved) : [];
      return entries.length ? "请处理以下 LaTeX 待办批注。\n\n" + entries.map((entry, i) =>
        `### 批注 ${i + 1}\n${anchorMarkdown(entry, annotationComment(entry))}`).join("\n\n") : "";
    });
  }

  function jumpToAnnotation(entry: Annotation) {
    if (entry.page && entry.build_id && entry.build_id === doc?.build_id) {
      highlight(entry.build_id, entry.page, entry.crop_box_bp ? [entry.crop_box_bp] : entry.rects_bp ?? []);
    } else forward({ file: entry.file ?? entry.tex_file ?? null, line: entry.line_start ?? entry.line ?? null }, entry.selected_text);
  }

  function openQueuedAnnotation(entry: Annotation) {
    lookupSeq.current++;
    setGrounded(undefined);
    closePdfEditor();
    queueFocus.current = entry.id;
    setAgentQueueOpen(true);
    requestAnimationFrame(() => {
      if (queueFocus.current !== entry.id) return;
      queueFocus.current = null;
      document.getElementById(`queue-note-${entry.id}`)?.focus();
    });
  }

  function importPdfAnnotations() {
    if (!doc?.build_id) return;
    const path = doc.tex_path;
    void run(t("导入 PDF 批注失败"), async () => {
      await turboChain.current;
      const result = await scheduler.call<ImportPdfAnnotationsResponse>(tool.action, {
        action: "import_pdf_annotations", tex_path: path, doc_mode: doc.doc_mode,
      });
      if (result.cancelled || latest.current?.active_doc?.tex_path !== path) return;
      publish({ ...latest.current, annotations: result.annotations });
      const imported = t("已导入 {count} 条外部 PDF 批注").replace("{count}", String(result.imported_count));
      const skipped = t("已跳过 {count} 条").replace("{count}", String(result.skipped_count));
      setFeedback({ text: imported + (result.skipped_count ? " · " + skipped : "") });
    });
  }

  function send(message: string | (() => Promise<string>), context = false) {
    void run(context ? "挂载上下文失败" : "发送失败", async () => {
      const text = typeof message === "string" ? message : await message();
      if (!text) return;
      const content = [{ type: "text" as const, text }];
      const result = context ? await app.updateModelContext({ content }) : await app.sendMessage({ role: "user", content });
      if ("isError" in result && result.isError) throw new Error("宿主拒绝了请求");
      setFeedback({ text: context ? "已挂载到下一条聊天消息。" : "已发给 Agent。" });
      setGrounded(undefined);
    });
  }

  function spliceParagraphEdit(
    paraAnchor: ParagraphEditAnchor,
    anchor: Anchor,
    targetSpan: [number, number],
    originSnippet: string,
    replacement: string,
  ): { nextTex: string; paraSpan: [number, number]; relStart: number; relEnd: number } | null {
    if (!paraAnchor.direct_editable || !samePath(paraAnchor.file, anchor.file)) return null;
    const paraSpan: [number, number] = Array.isArray(paraAnchor.edit_span)
      ? paraAnchor.edit_span
      : [paraAnchor.edit_span.start, paraAnchor.edit_span.end];
    const chars = Array.from(paraAnchor.tex_snippet);
    const start = targetSpan[0] - paraSpan[0];
    const end = targetSpan[1] - paraSpan[0];
    if (start < 0 || end > chars.length || end < start) return null;
    const relStart = chars.slice(0, start).join("").length;
    const relEnd = relStart + chars.slice(start, end).join("").length;
    if (paraAnchor.tex_snippet.slice(relStart, relEnd) !== originSnippet) return null;
    const nextTex = paraAnchor.tex_snippet.slice(0, relStart) + replacement + paraAnchor.tex_snippet.slice(relEnd);
    return { nextTex, paraSpan, relStart, relEnd };
  }

  function queueTurbo(task: () => Promise<void>) {
    turboChain.current = turboChain.current.then(task).catch(error => report(error, t("直接修改失败")));
  }

  function clearTurboPreview() {
    window.clearTimeout(turboDraft.current?.settleTimer);
    turboPageSeq.current.clear();
    setTurboFrames(prev => Object.keys(prev).length ? {} : prev);
    const draft = turboDraft.current;
    turboDraft.current = null;
    if (draft) setInPlacePara(prev => prev?.id === draft.id ? undefined : prev);
  }

  function markTurboEdit(document: string, page: number) {
    const seq = ++turboSeq.current;
    turboPageSeq.current.set(turboPageKey(document, page), seq);
    return seq;
  }

  function turboSettleDpi(document: string, page: number) {
    const active = latest.current?.active_doc;
    const size = active?.tex_path === document ? active.page_sizes_bp?.[page - 1] : undefined;
    if (!size) return TURBO_SETTLE_DPI;
    const { zoom, fitWidth } = turboView.current;
    const pageWidthPx = zoom === null ? fitWidth : physicalPageWidth(size[0]) * zoom;
    return turboDisplayDpi(pageWidthPx, size, window.devicePixelRatio || 1);
  }

  useEffect(() => {
    if (!doc || doc.doc_mode !== "normal" || doc.show_remarks) return;
    const path = doc.tex_path;
    const key = turboPageKey(path, page);
    const liveTurbo = turboFrames[key];
    if (!liveTurbo) return;
    const currentDpi = liveTurbo.dpi ?? TURBO_SETTLE_DPI;
    if (currentDpi >= turboSettleDpi(path, page)) return;
    const previousSeq = turboPageSeq.current.get(key);
    let live = true;
    const timer = window.setTimeout(() => {
      queueTurbo(async () => {
        if (!live || turboPageSeq.current.get(key) !== previousSeq) return;
        const draft = turboDraft.current;
        if (draft?.document === path && draft.page === page &&
            (draft.queued || draft.settling || (draft.unsettled && draft.settleTimer !== undefined))) return;
        const targetDpi = turboSettleDpi(path, page);
        if (targetDpi <= currentDpi) return;
        const seq = markTurboEdit(path, page);
        const valid = () => live && turboPageSeq.current.get(key) === seq;
        try {
          const frame = await scheduler.call<TurboEditFrameResponse>(tool.action, {
            action: "turbo_render_page", tex_path: path, page, dpi: targetDpi, include_text: false,
          }, "render", valid);
          if (valid() && frame.ok && (frame.dpi ?? TURBO_SETTLE_DPI) > currentDpi) {
            await presentTurbo(path, page, seq, frame);
          }
        } catch { /* Keep the current preview if the upgrade is unavailable. */ }
      });
    }, TURBO_ZOOM_RENDER_MS);
    return () => { live = false; window.clearTimeout(timer); };
  }, [zoom, fitWidth, page, doc?.tex_path, doc?.doc_mode, doc?.show_remarks, turboFrames]);

  function traceTurbo(mode: string, reason: string, server_ms: number | undefined, started: number, page: number) {
    console.debug("[turbo-trace]", { mode, reason, server_ms: server_ms ?? null,
      e2e_ms: Math.round(performance.now() - started), page });
  }

  async function requestTurbo(document: string, page: number, file: string, sha: string,
                              edit: Record<string, unknown>, settleDpi = turboSettleDpi(document, page), mode: TurboRequestMode = "edit",
                              band?: [number, number], clipRaster = true): Promise<TurboEditFrameResponse> {
    const started = performance.now();
    // Version 3 backends accept the fast typing options; older ones keep full frames with text.
    const version = latest.current?.backend_api_version ?? 1;
    const current = version >= 3;
    const fast = mode === "typing" && current;
    let frame: TurboEditFrameResponse;
    try {
      frame = await scheduler.call<TurboEditFrameResponse>(tool.action, {
        action: "turbo_edit_frame", tex_path: document, file, page, source_sha256: sha, typing: mode === "typing",
        include_text: !fast, ...(current ? { dpi: fast ? Math.min(TURBO_MAX_TYPING_DPI, settleDpi) : settleDpi } : {}),
        ...(fast && band && (clipRaster || version >= 5) ? { clip_band_bp: band } : {}),
        ...(fast && band && version >= 5 ? { include_band_text: true, clip_band_raster: clipRaster } : {}), ...edit,
      });
    } catch (error) {
      frame = { ok: false, error: error instanceof Error ? error.message : String(error) };
    }
    traceTurbo(frame.ok || mode === "settle" ? "turbo" : "fallback", frame.ok
      ? mode === "typing" ? (frame.band_bp ? "typing band" : "typing") : mode === "settle" ? "settle" : "format or replace"
      : (mode === "settle" ? "settle failed: " : "") + (frame.error ?? "engine unavailable"), frame.elapsed_ms, started, page);
    return frame;
  }

  /** Decode and show a Turbo frame. A band frame is drawn over the page's last Turbo frame. */
  async function presentTurbo(document: string, page: number, seq: number, frame: TurboEditFrameResponse,
                              onPaint?: () => void) {
    const key = turboPageKey(document, page);
    if (!frame.png_b64 || turboPageSeq.current.get(key) !== seq) return false;
    const image = new Image();
    image.src = `data:image/png;base64,${frame.png_b64}`;
    try {
      await image.decode();
      const active = latest.current?.active_doc;
      if (active?.tex_path !== document || active.doc_mode !== "normal" || !!active.show_remarks !== !!frame.show_remarks || turboPageSeq.current.get(key) !== seq) return false;
      const band = frame.band_bp && frame.page_height_bp ? frame.band_bp : undefined;
      const base = turboFramesRef.current[key];
      const dpi = frame.dpi ?? TURBO_SETTLE_DPI;
      // Only composite strips onto a base rendered at the same DPI.
      if (band && (!base || (base.dpi ?? TURBO_SETTLE_DPI) !== dpi)) return false;
      const textBand = frame.text_band_bp ?? band;
      let words = base?.words;
      if (frame.text_lines) {
        words = turboWords(frame.text_lines);
        if (textBand) {
          const [top, bottom] = textBand;
          const previous = base?.words ?? latest.current?.text_layer?.[page - 1] ?? emptyWords;
          words = [...previous.filter(word => word[3] <= top || word[1] >= bottom), ...words];
        }
      }
      setTurboFrames(prev => {
        if (turboPageSeq.current.get(key) !== seq) return prev;
        const previous = prev[key];
        if (!band) return { ...prev, [key]: { image, strips: [], words, dpi } };
        if (!previous) return prev;
        return { ...prev, [key]: { ...previous, words,
          strips: [...previous.strips, { image, band, pageHeightBp: frame.page_height_bp!,
            bandPx: frame.band_px ?? undefined, pagePx: frame.page_px ?? undefined }] } };
      });
      onPaint?.();
      return true;
    } catch (error) {
      report(error, t("读取预览失败", "Could not decode preview"));
      return false;
    }
  }

  /** After a structural edit on page `after`, later pages renumber: refresh the nearby ones with fresh Instant Engine frames. */
  async function refreshPagesAfter(document: string, after: number, file: string) {
    const total = latest.current?.active_doc?.page_count ?? 0;
    const last = Math.min(total, Math.max(after + 3, page + 1));
    for (let target = after + 1; target <= last; target++) {
      const seq = markTurboEdit(document, target);
      let frame: TurboEditFrameResponse;
      try {
        frame = await scheduler.call<TurboEditFrameResponse>(tool.action, {
          action: "turbo_render_page", tex_path: document, file, page: target, dpi: turboSettleDpi(document, target), include_text: true,
        });
      } catch {
        frame = { ok: false };
      }
      if (frame.ok) await presentTurbo(document, target, seq, frame);
      else {
        const key = turboPageKey(document, target);
        if (turboPageSeq.current.get(key) === seq) turboPageSeq.current.delete(key);
      }
    }
  }

  function applyHistory(action: "undo" | "redo", stageA: boolean) {    const active = latest.current?.active_doc;
    if (!active || operation.current) return;
    const target = page;
    const size = active.page_sizes_bp?.[target - 1];
    const scale = zoom === null ? fitWidth / physicalPageWidth(size?.[0]) : zoom;
    const dpi = active.doc_mode === "normal" ? turboSettleDpi(active.tex_path, target)
      : size ? Math.max(1, Math.min(1200, Math.round(96 * scale * window.devicePixelRatio))) : TURBO_SETTLE_DPI;
    historyPending.current++;
    queueTurbo(async () => {
      try {
        if (latest.current?.active_doc?.tex_path !== active.tex_path) return;
        const previous = turboDraft.current;
        const line = previous?.anchor.pdf_lines?.[previous.caret.lineIdx];
        const result = await scheduler.call<StudioState | TurboEditFrameResponse>(tool.action, {
          action, tex_path: active.tex_path, doc_mode: active.doc_mode, page: target, dpi,
        });
        if (latest.current?.active_doc?.tex_path !== active.tex_path) return;
        if ("reason" in result && result.reason === "empty_history") {
          setFeedback({ text: t(action === "undo" ? "没有可撤销的记录" : "没有可重做的记录"), history: true });
          return;
        }
        const next = extractStudioState(result);
        turboDraft.current = null;
        inPlaceLiveRef.current = null;
        inPlaceSeq.current++;
        setInPlacePara(undefined);
        setGrounded(undefined);
        if (next) publish(next);
        else if ("png_b64" in result && result.png_b64) {
          const renderedPage = result.page ?? target;
          await presentTurbo(active.tex_path, renderedPage, markTurboEdit(active.tex_path, renderedPage), result);
          if (result.invalidate_after_page != null) {
            void refreshPagesAfter(active.tex_path, result.invalidate_after_page, previous?.anchor.file ?? active.tex_path);
          }
          if (stageA && inPlacePara?.page === renderedPage) {
            const x = line?.char_xs_bp?.[previous?.caret.charIdx ?? 0] ?? inPlacePara.x_bp;
            const y = line ? (line.y0_bp + line.y1_bp) / 2 : inPlacePara.y_bp;
            const distance = (metric: PdfLineMetric) =>
              Math.abs((metric.y0_bp + metric.y1_bp) / 2 - y) + Math.max(metric.x0_bp - x, x - metric.x1_bp, 0);
            const nearest = result.text_lines?.reduce<PdfLineMetric | undefined>((best, metric) =>
              !best || distance(metric) < distance(best) ? metric : best, undefined);
            handleClickProse({ page: renderedPage, clicked_word: "",
              x_bp: nearest ? Math.max(nearest.x0_bp, Math.min(x, nearest.x1_bp)) : x,
              y_bp: nearest ? (nearest.y0_bp + nearest.y1_bp) / 2 : y });
          }
        }
        setBubbleOpen(false);
        setFeedback({ text: t(action === "undo" ? "已撤销" : "已重做"), history: true });
      } finally {
        historyPending.current--;
      }
    });
  }

  async function persistTurboFallback(document: string, page: number, file: string, span: [number, number], sha: string,
                                      original: string, replacement: string) {
    if (original === replacement) return;
    const result = await tracedDirectEdit(page, "Turbo frame failed", {
      tex_path: document, target_file: file, source_sha256: sha, edit_span: span,
      original_snippet: original, replacement, show_remarks: false, force_pdflatex: true,
    });
    const next = extractStudioState(result);
    if (next && latest.current?.active_doc?.tex_path === document) publish(next);
  }

  async function tracedDirectEdit(page: number, reason: string, args: Record<string, unknown>) {
    const started = performance.now();
    try {
      const result = await scheduler.call<TurboEditFrameResponse & Record<string, unknown>>(tool.directEdit, { page, ...args });
      traceTurbo(result.turbo ? "turbo" : "pdflatex", result.turbo ? "direct edit" : reason, result.elapsed_ms, started, page);
      if (result.turbo) await presentActionFrame(String(args.tex_path), page, result, false, true);
      return result;
    } catch (error) {
      traceTurbo("pdflatex", error instanceof Error ? error.message : String(error), undefined, started, page);
      throw error;
    }
  }

  function newTurboDraft(id: number, document: string, page: number, anchor: ParagraphEditAnchor) {
    if (!anchor.byte_span || !anchor.source_sha256 || !anchor.pdf_lines?.length || !/\.tex$/i.test(anchor.file)) return null;
    const caret = { lineIdx: anchor.clicked_line_index ?? 0, charIdx: anchor.clicked_char_in_line ?? 0 };
    const matches = matchTurboProse(anchor.tex_snippet, anchor.pdf_lines, anchor.prefix_text, true, true, true);
    const draft: TurboDraft = {
      id, document, page, anchor, caret, matches, visualTex: anchor.tex_snippet,
      span: Array.isArray(anchor.edit_span) ? anchor.edit_span : [anchor.edit_span.start, anchor.edit_span.end],
      byteStart: anchor.byte_span[0], sha: anchor.source_sha256, sent: anchor.tex_snippet, desired: anchor.tex_snippet,
      seq: 0, queued: false, edits: turboEditOrdinal.current,
    };
    moveStageA(draft, caret);
    return draft;
  }

  /**
   * Record that a frame for `tex` (Stage A edits up to `edits`) is on the page. With text_lines it also
   * moves the caret and paragraph geometry; older backends can omit text during typing.
   */
  function refreshTurboCaret(draft: TurboDraft, lines: PdfLineMetric[] | undefined, tex: string, edits: number, partial = false) {
    if (turboDraft.current !== draft || draft.edits !== edits || draft.desired !== tex) return;
    const [x0, y0, x1, y1] = draft.anchor.paragraph_box_bp;
    const margin = Math.max(40, draft.anchor.line_height_bp * 4);
    const nearby = (lines ?? []).filter(line => line.x0_bp >= x0 - margin && line.x0_bp < x1 &&
      line.x1_bp > x0 && line.y1_bp >= y0 - margin && line.y0_bp <= y1 + margin);
    const paragraphBreak = draft.paragraphBreak;
    const scoped = paragraphBreak?.scoped;
    const matches = lines && !scoped ? matchTurboProse(tex, nearby, draft.anchor.prefix_text, false, true, true) : [];
    let closest = draft.cursor && reconcileTurboCaret(matches, draft.cursor, tex);
    if (lines && draft.cursor && paragraphBreak && (scoped || /^\s*$/.test(tex.slice(draft.cursor.offset)))) {
      // TeX emits no glyphs for an empty paragraph. Place a caret on its first baseline until text is entered.
      const previousIndex = matches.at(-1)?.caret.lineIdx ?? -1;
      const previous = nearby[previousIndex] ?? draft.anchor.pdf_lines?.[draft.caret.lineIdx];
      if (previous) {
        const height = draft.anchor.line_height_bp;
        const x = x0 - draft.anchor.first_line_indent_bp;
        const line: PdfLineMetric = { ...previous, text: "", x0_bp: x, x1_bp: x, width_bp: 0,
          y0_bp: previous.y0_bp + height, y1_bp: previous.y1_bp + height,
          baseline_y_bp: previous.baseline_y_bp + height, char_xs_bp: [x], text_band_bp: undefined };
        nearby.splice(scoped ? 0 : previousIndex + 1, nearby.length, line);
        if (scoped) {
          const start = draft.span[1];
          draft.byteStart += utf8.encode(tex).length;
          draft.span = [start, start];
          draft.sent = draft.desired = tex = "";
          draft.cursor = { offset: 0, start: 0, end: 0 };
          draft.anchor = { ...draft.anchor, block_kind: "prose", prefix_text: "", paragraph_break_tail: undefined,
            font_weight: "normal", font_style: "normal", first_line_indent_bp: 0 };
        }
        closest = { caret: { lineIdx: nearby.length - 1, charIdx: 0 }, cursor: draft.cursor };
        matches.push(closest);
      }
    }
    if (lines) draft.paragraphBreak = undefined;
    if (closest && lines) {
      const first = Math.min(...matches.map(match => match.caret.lineIdx));
      const last = Math.max(...matches.map(match => match.caret.lineIdx));
      const paragraph = nearby.slice(first, last + 1);
      draft.matches = matches.map(match => ({ ...match, caret: { ...match.caret, lineIdx: match.caret.lineIdx - first } }));
      draft.visualTex = tex;
      draft.settleRetried = false;
      draft.caret = { ...closest.caret, lineIdx: closest.caret.lineIdx - first };
      const caretOffset = paragraph.slice(0, draft.caret.lineIdx).reduce((n, line) => n + Array.from(line.text).length + 1, 0);
      draft.anchor = { ...draft.anchor, pdf_lines: paragraph, clicked_line_index: draft.caret.lineIdx,
        clicked_char_in_line: draft.caret.charIdx, caret_text_offset: caretOffset + draft.caret.charIdx,
        first_baseline_y_bp: paragraph[0].baseline_y_bp, line_count: paragraph.length,
        median_line_h_bp: medianProseHeight(lines, draft.anchor.median_line_h_bp ?? draft.anchor.font_size_bp * 1.08),
        paragraph_box_bp: [Math.min(x0, ...paragraph.map(line => line.x0_bp)), paragraph[0].y0_bp,
          Math.max(x1, ...paragraph.map(line => line.x1_bp)), paragraph.at(-1)!.y1_bp] };
    }
    draft.anchor = { ...draft.anchor, tex_snippet: tex, edit_span: draft.span, source_sha256: draft.sha,
      byte_span: [draft.byteStart, draft.byteStart + utf8.encode(tex).length] };
    inPlaceLiveRef.current = { file: draft.anchor.file, span: draft.span, sha: draft.sha, tex };
    // The editor drops its optimistic echo for painted edits in this same render as the canvas paint.
    setInPlacePara(prev => prev?.id === draft.id ? { ...prev, anchor: draft.anchor, turboCaret: draft.caret,
      turboPainted: edits, ...(lines && (!partial || closest) ? { turboGeometry: edits } : {}) } : prev);
  }

  /** The edited paragraph plus padding for overlapping lines and reflow. */
  function turboTypingBand(draft: TurboDraft): [number, number] {
    const [, y0, , y1] = draft.anchor.paragraph_box_bp;
    return [Math.max(0, y0 - TURBO_BAND_PAD_BP), y1 + TURBO_BAND_PAD_BP];
  }

  function scheduleTurboSettle(draft: TurboDraft) {
    window.clearTimeout(draft.settleTimer);
    draft.settleTimer = window.setTimeout(() => settleTurboDraft(draft), TURBO_SETTLE_MS);
  }

  /** After typing pauses, render a full page at display resolution with fresh text_lines. */
  function settleTurboDraft(draft: TurboDraft) {
    window.clearTimeout(draft.settleTimer);
    draft.settleTimer = undefined;
    if (draft.failed) return;
    if (draft.queued || draft.settling) {
      draft.settleWhenIdle = true;
      return;
    }
    const flush = draft.deactivated && draft.seq > 0 && draft.flushedEdits !== draft.edits && (latest.current?.backend_api_version ?? 1) >= 4;
    if ((!draft.unsettled && !flush) || draft.sent !== draft.desired) return;
    const { document, page, sha, edits } = draft;
    const tex = draft.sent;
    // A draft the user has left must not cancel frames that a newer draft queued for the same page.
    if (turboDraft.current === draft) draft.seq = markTurboEdit(document, page);
    const seq = turboDraft.current === draft ? draft.seq : turboPageSeq.current.get(turboPageKey(document, page));
    if (seq === undefined) return;
    draft.settling = true;
    queueTurbo(async () => {
      try {
        if (draft.failed || draft.desired !== tex || draft.sha !== sha) return;
        const frame = await requestTurbo(document, page, draft.anchor.file, sha,
          { byte_offset: draft.byteStart, delete_len: 0, insert_text: "", ...(flush && { flush_source: true }) },
          turboSettleDpi(document, page), "settle");
        if (frame.ok && flush) draft.flushedEdits = edits;
        const shown = frame.ok && await presentTurbo(document, page, seq, frame,
          () => refreshTurboCaret(draft, frame.text_lines, tex, edits));
        if (shown && frame.text_lines) {
          draft.unsettled = false;
          draft.settleRetried = false;
        } else if (!draft.settleRetried && draft.edits === edits) {
          draft.settleRetried = true;
          scheduleTurboSettle(draft);
        } else if (draft.edits === edits && turboDraft.current === draft) {
          // The source edit already succeeded. Release the editor even if fresh geometry is unavailable.
          setInPlacePara(prev => prev?.id === draft.id ? { ...prev, turboPainted: edits, turboGeometry: edits } : prev);
        }
      } finally {
        draft.settling = false;
        if (draft.settleWhenIdle && !draft.queued) {
          draft.settleWhenIdle = false;
          settleTurboDraft(draft);
        }
      }
    });
  }

  function pumpTurboDraft(draft: TurboDraft) {
    if (draft.queued) return;
    draft.queued = true;
    queueTurbo(async () => {
      const file = draft.anchor.file;
      try {
        while (draft.sent !== draft.desired) {
          const tex = draft.desired;
          const edit = turboByteDelta(draft.sent, tex, draft.byteStart);
          const mode = draft.discrete ? "edit" : "typing";
          draft.discrete = false;
          const base = turboFramesRef.current[turboPageKey(draft.document, draft.page)];
          const settleDpi = turboSettleDpi(draft.document, draft.page);
          const typingDpi = Math.min(TURBO_MAX_TYPING_DPI, settleDpi);
          // A DPI change needs a new base before typing strips can be blitted at native resolution.
          const clipRaster = base?.dpi === typingDpi && base.strips.length < TURBO_MAX_STRIPS;
          const frame = await requestTurbo(draft.document, draft.page, file, draft.sha, edit, settleDpi, mode,
            mode === "typing" ? turboTypingBand(draft) : undefined, clipRaster);
          if (frame.ok) draft.unsettled = !frame.text_lines || !!frame.text_band_bp || !!frame.band_bp ||
            (frame.dpi ?? TURBO_SETTLE_DPI) < settleDpi;
          if (frame.ok || frame.edit_applied) {
            draft.sent = tex;
            draft.sha = frame.source_sha256 ?? draft.sha;
            draft.span = [draft.span[0], draft.span[0] + Array.from(tex).length];
          }
          if (!frame.ok) {
            draft.failed = true;
            const remaining = draft.desired;
            if (turboDraft.current === draft) {
              turboDraft.current = null;
              setInPlacePara(prev => prev?.id === draft.id ? undefined : prev);
            }
            const key = turboPageKey(draft.document, draft.page);
            if (turboPageSeq.current.get(key) === draft.seq) turboPageSeq.current.delete(key);
            await persistTurboFallback(draft.document, draft.page, file, draft.span, draft.sha, draft.sent, remaining);
            if (frame.error) throw new Error(frame.error);
            break;
          }
          if (turboDraft.current === draft) {
            inPlaceLiveRef.current = { file, span: draft.span, sha: draft.sha, tex };
          }
          draft.preview = { tex, frame };
        }
      } finally {
        draft.queued = false;
      }
      if (!draft.failed && draft.preview && draft.preview.tex === draft.desired) {
        const { tex, frame } = draft.preview;
        const { edits } = draft;
        const shown = await presentTurbo(draft.document, draft.page, draft.seq, frame,
          () => refreshTurboCaret(draft, frame.text_lines, tex, edits, !!frame.text_band_bp || !!frame.band_bp));
        if (!shown && draft.paragraphBreak && draft.edits === edits) {
          draft.unsettled = true;
          scheduleTurboSettle(draft);
        }
        if (frame.invalidate_after_page != null) void refreshPagesAfter(draft.document, frame.invalidate_after_page, file);
      } else if (draft.visualTex === draft.desired) {
        refreshTurboCaret(draft, draft.anchor.pdf_lines, draft.desired, draft.edits);
      } else if (turboPageSeq.current.get(turboPageKey(draft.document, draft.page)) === draft.seq) {
        turboPageSeq.current.delete(turboPageKey(draft.document, draft.page));
      }
      if (draft.settleWhenIdle) {
        draft.settleWhenIdle = false;
        settleTurboDraft(draft);
      }
    });
  }

  function moveStageA(draft: TurboDraft, caret: PdfCaret) {
    if (draft.visualTex !== draft.desired) return;
    const nearest = draft.matches.reduce<(typeof draft.matches)[number] | undefined>((best, match) => {
      const distance = (point: PdfCaret) => Math.abs(point.lineIdx - caret.lineIdx) * 1000 + Math.abs(point.charIdx - caret.charIdx);
      return !best || distance(match.caret) < distance(best.caret) ? match : best;
    }, undefined);
    draft.cursor = nearest?.caret.lineIdx === caret.lineIdx &&
      Math.abs(nearest.caret.charIdx - caret.charIdx) <= 1 ? nearest.cursor : undefined;
    draft.caret = caret;
  }

  function editStageA(id: number, action: StageAEdit, caret: PdfCaret) {
    if (historyPending.current) return true;
    const draft = turboDraft.current;
    if (!draft || draft.id !== id || draft.failed) return true;
    if (grounded) {
      lookupSeq.current++;
      setGrounded(undefined);
    }
    if (!sameCaret(caret, draft.caret)) moveStageA(draft, caret);
    const cursor = draft.cursor;
    const tail = action.type === "paragraph" ? draft.anchor.paragraph_break_tail : undefined;
    if (action.type === "paragraph" && (draft.anchor.block_kind ?? "prose") !== "prose" && tail === undefined) return true;
    const edit = cursor && turboProseDelta(draft.desired, cursor, action, draft.anchor.line_ending, tail);
    if (!edit) {
      if (!cursor) setFeedback({ text: t("此处无法安全定位到源码，请使用原文窗口。"), warning: true });
      return true;
    }
    draft.cursor = edit.cursor;
    draft.caret = caret;
    if (edit.tex === draft.desired) return true;
    if (action.type === "paragraph") {
      if (tail) {
        draft.sent += tail;
        draft.span = [draft.span[0], draft.span[1] + Array.from(tail).length];
      }
      draft.discrete = true;
      draft.paragraphBreak = { scoped: tail !== undefined };
    }
    draft.desired = edit.tex;
    draft.edits = ++turboEditOrdinal.current;
    draft.seq = markTurboEdit(draft.document, draft.page);
    pumpTurboDraft(draft);
    scheduleTurboSettle(draft);
    // The editor echoes this edit until a frame with this ordinal is painted.
    return draft.edits;
  }

  /** Drop the active draft; a page it left at typing quality settles right away. */
  function leaveTurboDraft() {
    const left = turboDraft.current;
    turboDraft.current = null;
    if (left) settleTurboDraft(left);
  }

  /** Stage A asks for fresh geometry now, e.g. before moving the caret after a typing burst. */
  function settleStageA(id: number) {
    const draft = turboDraft.current;
    if (draft?.id === id) settleTurboDraft(draft);
  }

  function saveDirectEdit(
    current: NonNullable<typeof grounded>,
    replacement: string,
    overrideSpan?: [number, number],
    overrideOriginal?: string,
    headingWarning?: string,
    structural = false,
  ) {
    const anchor = current.anchor;
    const targetSpan = overrideSpan ?? anchor?.phrase_span ?? anchor?.edit_span;
    const originSnippet = overrideOriginal ?? anchor?.phrase_tex ?? anchor?.tex_snippet;
    const directEditable = anchor?.direct_editable ?? anchor?.editable;
    if (!anchor || !directEditable || !targetSpan || originSnippet === undefined || replacement === originSnippet) {
      lookupSeq.current++;
      setGrounded(undefined);
      return;
    }
    if (turboEnabled && !anchor.is_math && !anchor.is_citation && !anchor.is_cross_ref && anchor.phrase_byte_span && /\.tex$/i.test(anchor.file)) {
      const bytes = overrideSpan ? (overrideSpan === anchor.style_context?.outer_span ? anchor.outer_byte_span : undefined) : anchor.phrase_byte_span;
      lookupSeq.current++;
      prefetchedParaRef.current = null;
      setGrounded(undefined);
      const seq = markTurboEdit(current.document, current.page);
      queueTurbo(async () => {
        const edit = bytes ? { byte_offset: bytes[0], delete_len: bytes[1] - bytes[0] } : { char_span: targetSpan };
        const frame = await requestTurbo(current.document, current.page, anchor.file, anchor.source_sha256, { ...edit, insert_text: replacement });
        if (frame.ok) {
          void presentTurbo(current.document, current.page, seq, frame);
          const after = frame.invalidate_after_page ?? (structural || frame.structural_change ? current.page : null);
          if (after != null) void refreshPagesAfter(current.document, after, anchor.file);
        } else {
          const key = turboPageKey(current.document, current.page);
          if (turboPageSeq.current.get(key) === seq) turboPageSeq.current.delete(key);
          if (!frame.edit_applied) await persistTurboFallback(current.document, current.page, anchor.file, targetSpan, anchor.source_sha256, originSnippet, replacement);
          else if (frame.error) throw new Error(frame.error);
        }
        if (headingWarning) setFeedback({ text: headingWarning, warning: true, showText: true });
      });
      return;
    }
    lookupSeq.current++;
    prefetchedParaRef.current = null;
    setGrounded(undefined);
    void run("直接修改失败", async () => {
      const res = await tracedDirectEdit(current.page,
        showRemarks ? "remarks mode" : !turboAvailable ? "engine unavailable" : "edit requires a full build", {
        tex_path: current.document,
        target_file: anchor.file,
        source_sha256: anchor.source_sha256,
        edit_span: targetSpan,
        original_snippet: originSnippet,
        replacement,
        show_remarks: showRemarks,
      });
      selectedDoc.current = { ...selectedDoc.current, path: current.document, mode: "normal" };
      const returnedState = extractStudioState(res);
      if (returnedState) publish(returnedState);
      else if (!res.turbo) await refresh();
      setBubbleOpen(false);
      const error = latest.current?.diagnostics?.first_error?.message;
      if (error) {
        setFeedback({ text: "重编报错：" + error, error: true });
      } else if (headingWarning) setFeedback({ text: headingWarning, warning: true, showText: true });
    });
  }

  function changeHeading(current: NonNullable<typeof grounded>, level: HeadingLevel) {
    const anchor = current.anchor;
    if (!anchor || operation.current || lookupSeq.current !== current.id) return;
    const conflict = headingConflict(level, anchor.preceding_heading_level);
    if (conflict) {
      setFeedback({ text: t(conflict), warning: true, showText: true });
      return;
    }
    const edit = headingEdit(anchor, level);
    if (!edit) return;
    const warning = anchor.has_child_headings && (level === "body" || headingLevels.indexOf(level) > headingDepth(anchor));
    saveDirectEdit(current, edit.replacement, edit.overrideSpan, edit.overrideOriginal,
      warning ? t("已调整标题层级，请注意下方子标题编号变化") : undefined, true);
  }

  function typeReplaceFromSelection(current: NonNullable<typeof grounded>, char: string) {
    const anchor = current.anchor;
    const targetSpan = anchor?.phrase_span ?? anchor?.edit_span;
    const originSnippet = anchor?.phrase_tex ?? anchor?.tex_snippet;
    const directEditable = anchor?.direct_editable ?? anchor?.editable;
    if (!anchor || !directEditable || !targetSpan || originSnippet === undefined) {
      lookupSeq.current++;
      setGrounded(undefined);
      return;
    }
    const prefetch = prefetchedParaRef.current?.reqId === current.id ? prefetchedParaRef.current : null;
    if (turboEnabled && anchor.phrase_byte_span && /\.tex$/i.test(anchor.file)) {
      if (turboSelection.current?.id === current.id) {
        turboSelection.current.text += char;
        return;
      }
      const pending = { id: current.id, text: char };
      turboSelection.current = pending;
      const replace = (pa: ParagraphEditAnchor | null) => {
        if (turboSelection.current !== pending || lookupSeq.current !== pending.id) return;
        turboSelection.current = null;
        const replacement = turboProseText(pending.text, pa?.line_ending);
        const spliced = pa && pa.source_sha256 === anchor.source_sha256
          ? spliceParagraphEdit(pa, anchor, targetSpan, originSnippet, replacement) : null;
        const id = ++inPlaceSeq.current;
        const draft = pa && spliced ? newTurboDraft(id, current.document, current.page, pa) : null;
        const cursor = spliced && turboCursorAt(spliced.nextTex, spliced.relStart + replacement.length);
        if (!draft || !pa || !spliced || !cursor) {
          saveDirectEdit(current, replacement);
          return;
        }
        const [x, y, w, h] = current.selection.rects?.[0] ?? current.selection.rect;
        lookupSeq.current++;
        prefetchedParaRef.current = null;
        setGrounded(undefined);
        setInPlacePara({ id, page: current.page, x_bp: x + w / 2, y_bp: y + h / 2, anchor: pa });
        turboDraft.current = draft;
        draft.cursor = cursor;
        draft.discrete = true;
        draft.desired = spliced.nextTex;
        draft.seq = markTurboEdit(current.document, current.page);
        pumpTurboDraft(draft);
      };
      if (prefetch?.value) replace(prefetch.value);
      else if (prefetch) void prefetch.promise.then(replace);
      else replace(null);
      return;
    }
    saveDirectEdit(current, turboProseText(char));
  }

  function prepareSuperpower(mode: SuperpowerMode, args: Record<string, unknown> = {},
                             fromSelection?: { anchor?: Anchor; page: number; selection: Selection }) {
    if (working || building || !doc) return;
    void run("科研增强请求失败", async () => {
      if (fromSelection) {
        const anchor = fromSelection.anchor ?? await pendingLookup.current;
        if (latest.current?.active_doc?.tex_path !== doc.tex_path) return;
        args = {
          claim_text: fromSelection.selection.text,
          tex_snippet: anchor?.tex_snippet?.slice(0, 1500),
          line_start: anchor?.line_start,
          page: fromSelection.page,
        };
      }
      const prepared = await scheduler.call<SuperpowerPacket>(tool.superpower, { tex_path: doc.tex_path, mode, ...args });
      if (capabilities.message) {
        const result = await app.sendMessage({ role: "user", content: [{ type: "text", text: prepared.user_prompt }] });
        if ("isError" in result && result.isError) throw new Error("宿主拒绝了请求");
        setFeedback({ text: "已发送至对话区" });
      } else {
        await copyText(prepared.user_prompt);
        setFeedback({ text: "已复制核查指令，可粘贴至项目对话区执行" });
      }
      setSuperpowersOpen(false);
      if (fromSelection) setGrounded(undefined);
    });
  }

  function openDrawer(value: string) {
    setDrawer(!drawer || tab !== value);
    setTab(value);
  }

  const unavailable = !ready || working;
  const building = isCompilingState(state);
  const superpowersDisabled = unavailable || building || !doc;
  function superpowerTip(key: string, trigger: ReactNode) {
    return (
      <Tooltip>
        <TooltipTrigger asChild>{trigger}</TooltipTrigger>
        <TooltipContent side="top" className="max-w-60 text-xs leading-relaxed">
          {lang === "en" ? (SUPERPOWER_DESC_EN[key] ?? superpowerInfos[key].desc) : superpowerInfos[key].desc}
        </TooltipContent>
      </Tooltip>
    );
  }

  const layoutAlerts = (state?.layout_alerts ?? []).filter(alert =>
    !ignoredLayoutAlerts.has(JSON.stringify([doc?.tex_path, alert.fingerprint])));
  const icon = (label: string, children: ReactNode, action: () => void, disabled = false, pressed?: boolean, compact = false) =>
    <Tooltip><TooltipTrigger asChild>
      <Button variant={pressed ? "outline" : "ghost"} size="icon" className={compact ? "size-7 rounded-full" : undefined} aria-label={label} aria-pressed={pressed} onClick={action} disabled={disabled}>{children}</Button>
    </TooltipTrigger><TooltipContent>{label}</TooltipContent></Tooltip>;
  const hasNotice = !!(feedback || agentNote || loadingSelection);
  const isErrorNotice = !!feedback?.error;
  const isWarningNotice = !isErrorNotice && !!feedback?.warning;
  const noticeSummary = feedback?.error
    ? t("报错提示")
    : feedback?.warning && !feedback.showText
      ? t("编译提示")
      : loadingSelection
        ? t("定位源码…")
        : feedback
          ? feedback.text.replace(/[。！!]+$/, "")
          : t("Agent 定位");
  const [noticePhase, setNoticePhase] = useState<"visible" | "fading" | "hidden">("visible");
  const [noticeHover, setNoticeHover] = useState(false);
  const [noticeEpoch, setNoticeEpoch] = useState(0);
  useEffect(() => {
    if (hasNotice) {
      setNoticePhase("visible");
      setNoticeEpoch(n => n + 1);
    } else {
      setNoticeHover(false);
    }
  }, [hasNotice, feedback, agentNote, loadingSelection, doc?.build_id]);
  useEffect(() => {
    if (!hasNotice || noticePhase === "hidden" || noticeHover || bubbleOpen || loadingSelection) return;
    if (noticePhase === "visible") {
      const timer = window.setTimeout(() => setNoticePhase("fading"), feedback?.history ? 1800 : 10_000);
      return () => window.clearTimeout(timer);
    }
    const hideTimer = window.setTimeout(() => setNoticePhase("hidden"), 300);
    return () => window.clearTimeout(hideTimer);
  }, [hasNotice, noticePhase, noticeHover, bubbleOpen, loadingSelection, noticeEpoch, feedback?.history]);
  const showNoticePill = hasNotice && noticePhase !== "hidden";
  const canInitEmptyOpenDir = Boolean(
    feedback?.error
    && /documentclass|未找到.*主文件/i.test(feedback.text)
    && cleanPathInput(projectPath)
  );
  const maxDrawerWidth = Math.max(220, Math.min(680, Math.floor(bodySize.width * 0.65)));
  const maxDrawerHeight = Math.max(150, Math.floor(bodySize.height * 0.72));
  const effectiveDrawerWidth = Math.min(Math.max(drawerWidth, 200), maxDrawerWidth);
  const maxQueueWidth = Math.max(260, Math.min(560, Math.floor(bodySize.width * 0.5)));
  const effectiveQueueWidth = Math.min(Math.max(queueWidth, 260), maxQueueWidth);
  const effectiveDrawerHeight = Math.min(Math.max(drawerHeight, 130), maxDrawerHeight);
  const overfullBoxes = diagnostics?.overfull_boxes.filter(item => item.excess_pt > 2) ?? [];
  const allWarnings: WarningItem[] = diagnostics?.warnings ?? [];
  const autoWarnings = useMemo(() => {
    const grouped = new Map<string, { id: string; item: WarningItem; count: number }>();
    for (const item of allWarnings) {
      if (item.fix_kind === "auto" && item.auto_fix_id) {
        const existing = grouped.get(item.auto_fix_id);
        if (existing) existing.count += 1;
        else grouped.set(item.auto_fix_id, { id: item.auto_fix_id, item, count: 1 });
      }
    }
    return [...grouped.values()];
  }, [allWarnings]);
  const agentWarnings = useMemo(
    () => allWarnings.filter(item => item.fix_kind === "agent"),
    [allWarnings]
  );
  const readonlyNotices = useMemo(
    () => allWarnings.filter(item => item.fix_kind !== "auto" && item.fix_kind !== "agent"),
    [allWarnings]
  );
  const proofreadData = proofread && proofread.path === doc?.tex_path ? proofread.data : undefined;
  const activeProofreadIssues = useMemo(
    () => (proofreadData?.issues ?? []).filter(issue =>
      !ignoredProofreadIds.has(JSON.stringify([doc?.tex_path, issue.id]))
    ),
    [proofreadData?.issues, ignoredProofreadIds, doc?.tex_path]
  );
  const actionableDiagCount = (diagnostics?.error_count ?? 0)
    + overfullBoxes.length
    + (diagnostics?.undefined_citations.length ?? 0)
    + (diagnostics?.undefined_refs.length ?? 0)
    + autoWarnings.length
    + agentWarnings.length
    + activeProofreadIssues.length;
  const totalDockBadge = pending.length + actionableDiagCount;

  function showExportDialog() {
    setExportOutPath("");
    setExportIncludeAnnotations(false);
    setExportResult(undefined);
    setExportError("");
    setDialog("export");
  }

  async function pickExportPath() {
    if (!doc || exportPicking) return;
    setExportPicking(true);
    setExportError("");
    try {
      const res = await scheduler.call<{ path?: string | null; output_path?: string | null; cancelled?: boolean }>(tool.export, {
        action: "pick_save_path",
        tex_path: doc.tex_path,
        mode: exportMode,
      });
      const chosen = res.path ?? res.output_path;
      if (chosen) setExportOutPath(chosen);
    } catch (error) {
      setExportError(error instanceof Error ? error.message : String(error));
    } finally {
      setExportPicking(false);
    }
  }

  async function runExport() {
    if (!doc || exporting) return;
    setExporting(true);
    setExportError("");
    setExportResult(undefined);
    try {
      await turboChain.current;
      const stripNotes = exportMode === "pdf" ? exportPdfStripNotes : exportMode === "arxiv_zip" ? exportArxivClean : false;
      const stripComments = exportMode === "arxiv_zip" ? exportArxivClean : false;
      const stripLineno = (exportMode === "pdf" || exportMode === "arxiv_zip") ? exportStripLineno : false;
      const flattenInputs = exportMode === "arxiv_zip" ? exportFlatten : false;
      const cleanedOut = cleanPathInput(exportOutPath);
      const res = await scheduler.call<ExportResponse>(tool.export, {
        action: "export",
        tex_path: doc.tex_path,
        mode: exportMode,
        ...(cleanedOut ? { output_path: cleanedOut } : {}),
        strip_notes: stripNotes,
        strip_lineno: stripLineno,
        strip_comments: stripComments,
        flatten_inputs: flattenInputs,
        ...((exportMode === "pdf" || exportMode === "diff_pdf") && { include_annotations: exportIncludeAnnotations }),
      });
      setExportResult(res);
    } catch (error) {
      setExportError(error instanceof Error ? error.message : String(error));
    } finally {
      setExporting(false);
    }
  }

  function revealExportFile(targetPath: string) {
    if (!doc || !targetPath) return;
    void scheduler.call(tool.export, { action: "reveal", tex_path: doc.tex_path, target_path: targetPath }).catch(error => {
      setExportError(error instanceof Error ? error.message : String(error));
    });
  }

  const remarksCount = state?.remarks_count ?? doc?.remarks_count ?? 0;
  const renderedRemarks = state?.rendered_remarks ?? doc?.rendered_remarks ?? [];
  const renderedFigures = state?.rendered_figures ?? doc?.rendered_figures ?? [];
  const selectedFigure = selectedFigureId ? renderedFigures.find(f => f.id === selectedFigureId) : undefined;

  useEffect(() => {
    if (!selectedFigureId) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setSelectedFigureId(undefined);
        setReplaceFigOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selectedFigureId]);

  useEffect(() => {
    if (!ready || !building) return;
    let active = true;
    const timer = window.setInterval(() => {
      if (!active || scheduler.controlBusy || operation.current) return;
      void refresh("poll").catch(() => {});
    }, 550);
    return () => { active = false; window.clearInterval(timer); };
  }, [ready, building]);

  function updateFigure(fig: RenderedFigure, patch: { new_width_ratio?: number; new_path?: string }) {
    if (!doc) return;
    setReplaceFigOpen(false);
    const fromBuildId = doc.build_id;
    const fromPageFp = doc.page_fps?.[fig.page - 1] ?? "";
    const targetRatio = patch.new_width_ratio ?? fig.current_ratio;
    const origW = Math.max(4, fig.box_bp[2] - fig.box_bp[0]);
    const tw = Math.max(80, fig.textwidth_bp || 380);
    setPendingFigureResize({
      id: fig.id,
      file: fig.file,
      line: fig.line,
      page: fig.page,
      origBox: fig.box_bp,
      origRatio: fig.current_ratio || origW / tw,
      targetRatio,
      fromBuildId,
      fromPageFp,
      replacing: Boolean(patch.new_path),
    });
    void run("更新图像失败", async () => {
      try {
        const res = await scheduler.call<unknown>(tool.action, {
          tex_path: doc.tex_path,
          action: "update_figure",
          file: fig.file,
          line: fig.line,
          page: fig.page,
          ...(state?.backend_api_version && state.backend_api_version >= 4 ? { doc_mode: doc.doc_mode } : {}),
          ...(patch.new_width_ratio !== undefined ? { new_width_ratio: patch.new_width_ratio } : {}),
          ...(patch.new_path !== undefined ? { new_path: patch.new_path } : {}),
          show_remarks: showRemarks,
        });
        const nextState = extractStudioState(res);
        if (nextState) {
          publish(nextState);
          const nextDoc = nextState.active_doc;
          const nextFigs = nextState.rendered_figures ?? nextDoc?.rendered_figures ?? [];
          const matched = nextFigs.find(f => f.id === fig.id) ?? nextFigs.find(f => f.file === fig.file && f.line === fig.line);
          if (matched && matched.id !== fig.id) {
            setSelectedFigureId(matched.id);
            setPendingFigureResize(prev => prev && prev.id === fig.id ? { ...prev, id: matched.id, page: matched.page } : prev);
          }
          const nextFp = nextDoc?.page_fps?.[(matched?.page ?? fig.page) - 1] ?? "";
          if (!nextDoc?.build_id || (nextDoc.build_id === fromBuildId && nextFp === fromPageFp)) {
            setPendingFigureResize(undefined);
          }
        } else {
          const frame = res as TurboEditFrameResponse;
          if (frame?.turbo) await presentActionFrame(doc.tex_path, fig.page, frame);
          setPendingFigureResize(undefined);
        }
        setFeedback({
          text: patch.new_path
            ? "已替换图像并更新预览。"
            : `已调整图像宽度为 ${Math.round(targetRatio * 100)}%。`,
        });
      } catch (err) {
        setPendingFigureResize(undefined);
        throw err;
      }
    });
  }

  function handleReplaceFigOpenChange(open: boolean) {
    setReplaceFigOpen(open);
    if (!open || !doc) return;
    setLoadingReplaceFigs(true);
    void scheduler.call<{ available_figures?: string[] }>(tool.action, { action: "list_figures", tex_path: doc.tex_path })
      .then(res => setReplaceFigures(res.available_figures ?? []))
      .catch(() => {})
      .finally(() => setLoadingReplaceFigs(false));
  }

  async function importAndReplaceFigure(fig: RenderedFigure) {
    if (!doc || importingFig) return;
    setImportingFig(true);
    try {
      const res = await scheduler.call<{ imported_path?: string; available_figures?: string[]; cancelled?: boolean; error?: string }>(tool.action, {
        action: "import_figure",
        tex_path: doc.tex_path,
      });
      if (res.error) throw new Error(res.error);
      if (res.available_figures?.length) setReplaceFigures(res.available_figures);
      if (!res.cancelled && res.imported_path) {
        updateFigure(fig, { new_path: res.imported_path });
      }
    } catch (error) {
      setFeedback({ text: `导入图像失败：${error instanceof Error ? error.message : String(error)}`, error: true });
    } finally {
      setImportingFig(false);
    }
  }

  useEffect(() => {
    if (!ctxMenu) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setCtxMenu(undefined); };
    const onDown = (e: globalThis.PointerEvent) => {
      if (!(e.target instanceof Element) || !e.target.closest("[data-pdf-ctxmenu]")) setCtxMenu(undefined);
    };
    window.addEventListener("keydown", onKey);
    window.addEventListener("pointerdown", onDown, true);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("pointerdown", onDown, true);
    };
  }, [ctxMenu]);

  function runActionState(errMsg: string, args: Record<string, unknown>, okMsg?: string) {
    if (!doc) return;
    void run(errMsg, async () => {
      const res = await scheduler.call<TurboEditFrameResponse>(tool.action, { tex_path: doc.tex_path, page, ...(state?.backend_api_version && state.backend_api_version >= 4 ? { doc_mode: doc.doc_mode } : {}), ...args });
      const nextState = extractStudioState(res);
      if (nextState) publish(nextState);
      else if (res?.turbo) await presentActionFrame(doc.tex_path, res.page ?? page, res);
      if (okMsg) setFeedback({ text: okMsg });
    });
  }

  async function presentActionFrame(path: string, target: number, frame: TurboEditFrameResponse, paging = false, preserveEditor = false) {
    const current = latest.current;
    const active = current?.active_doc;
    if (!active || active.tex_path !== path || active.doc_mode !== "normal" || (paging && !active.turbo_remarks)) return;
    if (paging && frame.state_seq !== undefined && frame.state_seq < current.state_seq) return;
    if (!paging && !preserveEditor) {
      clearTurboPreview();
      setInPlacePara(undefined);
    }
    const show = frame.show_remarks ?? false;
    publish({ ...current, state_seq: Math.max(current.state_seq, frame.state_seq ?? 0),
      undo_count: frame.undo_count, redo_count: frame.redo_count,
      can_undo: !!frame.undo_count, can_redo: !!frame.redo_count,
      show_remarks: show, rendered_remarks: frame.rendered_remarks, remarks_count: frame.remarks_count ?? current.remarks_count,
      rendered_figures: frame.rendered_figures ?? current.rendered_figures,
      active_doc: { ...active, build_id: frame.build_id ?? active.build_id, show_remarks: show, turbo_remarks: show },
    });
    await presentTurbo(path, target, markTurboEdit(path, target), frame);
  }

  useEffect(() => {
    if (!doc?.turbo_remarks || turboPageSeq.current.has(turboPageKey(doc.tex_path, page))) return;
    const path = doc.tex_path;
    void scheduler.call<TurboEditFrameResponse>(tool.action, { action: "turbo_remarks_page", tex_path: path, page })
      .then(frame => { if (frame.turbo) void presentActionFrame(path, page, frame, true); }).catch(() => {});
  }, [doc?.tex_path, doc?.turbo_remarks, page]);

  function toggleRemarks(next: boolean) {
    if (!doc || unavailable || building) return;
    setActiveRemark(undefined);
    setCtxMenu(undefined);
    setInsertPopup(undefined);
    runActionState(next ? "显示备注失败" : "隐藏备注失败", { action: "toggle_remarks", show_remarks: next });
  }

  function saveRemarkEdit() {
    if (!doc || !activeRemark || !remarkDraft.trim()) return;
    const { file, line } = activeRemark;
    const new_text = remarkDraft.trim();
    setActiveRemark(undefined);
    runActionState("保存备注失败", { action: "update_remark", file, line, new_text, show_remarks: true }, "已更新备注。");
  }

  function deleteActiveRemark() {
    if (!doc || !activeRemark) return;
    const { file, line } = activeRemark;
    setActiveRemark(undefined);
    runActionState("删除备注失败", { action: "delete_remark", file, line, show_remarks: true }, "已删除备注。");
  }

  function openContextMenu(info: { page: number; x_bp: number; y_bp: number; clientX: number; clientY: number;
    clicked_word?: string; context_before?: string; context_after?: string }) {
    if (!doc?.build_id || working) return;
    const selectedText = grounded?.selection.text?.trim() || window.getSelection()?.toString().trim() || "";
    const selectedAnchor = grounded && grounded.document === doc.tex_path
      ? { page: grounded.page, selection: grounded.selection, document: grounded.document }
      : undefined;
    const reqId = ++ctxMenuSeq.current;
    setActiveRemark(undefined);
    setInsertPopup(undefined);
    setSelectedFigureId(undefined);
    setReplaceFigOpen(false);
    setCtxMenu({ ...info, selectedText, selectedAnchor, status: "resolving" });
    void turboChain.current.then(() => {
      const active = latest.current?.active_doc;
      if (ctxMenuSeq.current !== reqId || active?.tex_path !== doc.tex_path) return;
      return scheduler.call<InsertAnchor>(tool.action, {
        action: "resolve_insert_anchor",
        tex_path: doc.tex_path,
        build_id: active.build_id ?? doc.build_id,
        page: info.page,
        x_bp: info.x_bp,
        y_bp: info.y_bp,
        ...(info.clicked_word && { selected_text: info.clicked_word, context_before: info.context_before ?? "",
          context_after: info.context_after ?? "" }),
      });
    }).then(anchor => {
      if (!anchor || ctxMenuSeq.current !== reqId) return;
      setCtxMenu(prev => (prev ? { ...prev, status: "ready", anchor } : prev));
    }).catch(() => {
      if (ctxMenuSeq.current !== reqId) return;
      setCtxMenu(prev => (prev ? { ...prev, status: "error" } : prev));
    });
  }

  function showInsert(kind: NonNullable<typeof insertPopup>["kind"], point: {
    page: number; x_bp: number; y_bp: number;
  }, anchor: InsertAnchor) {
    setCtxMenu(undefined);
    setGrounded(undefined);
    setActiveRemark(undefined);
    if (kind === "formula") {
      setFormulaDisplay(false);
    }
    if (kind === "remark") setInsertRemarkText("");
    if (kind === "figure") {
      const firstFig = anchor.available_figures?.[0] ?? "";
      setInsertFigPath(firstFig);
      setInsertFigWidth("0.8\\textwidth");
      setInsertFigCaption("");
      setInsertFigLabel(firstFig ? autoFigLabel(firstFig) : "fig:");
    }
    setInsertPopup({ kind, ...point, anchor });
  }

  function openInsertKind(kind: NonNullable<typeof insertPopup>["kind"]) {
    if (ctxMenu?.anchor) {
      const { page, x_bp, y_bp, anchor } = ctxMenu;
      showInsert(kind, { page, x_bp, y_bp }, anchor);
    }
  }

  async function insertAtProse(kind: "cite" | "formula", fromEditor: boolean) {
    if (!doc?.build_id || operation.current) return;
    if (ctxMenu?.anchor && !fromEditor) {
      openInsertKind(kind);
      return;
    }
    const caret = fromEditor ? proseEditor.current?.caret() : undefined;
    const editor = caret ? inPlacePara : undefined;
    const selected = grounded?.document === doc.tex_path && !grounded.selection.box && grounded.selection.text
      ? grounded : undefined;
    const [x, y, w, h] = selected?.selection.anchorRect ?? selected?.selection.rect ?? [0, 0, 0, 0];
    const point = caret && editor ? { page: editor.page, x_bp: caret.x_bp, y_bp: caret.y_bp }
      : selected ? { page: selected.page, x_bp: x + w / 2, y_bp: y + h / 2 } : undefined;
    if (!point) {
      setFeedback({ text: t("请先点击正文或选中文本。") });
      return;
    }

    const draft = editor && turboDraft.current?.id === editor.id ? turboDraft.current : null;
    let offset: number | undefined;
    let tex: string | undefined;
    if (editor && caret) {
      const pdfCaret = caret.pdfCaret;
      tex = draft?.desired ?? editor.anchor.tex_snippet;
      const cursor = draft && sameCaret(draft.caret, pdfCaret) ? draft.cursor : undefined;
      offset = cursor?.offset;
      if (offset === undefined && (!draft || draft.visualTex === tex)) {
        offset = matchTurboProse(tex, editor.anchor.pdf_lines ?? [], editor.anchor.prefix_text, true, true)
          .find(match => sameCaret(match.caret, pdfCaret))?.cursor.offset;
      }
    }
    const requestId = ++ctxMenuSeq.current;
    try {
      await turboChain.current;
      const active = latest.current?.active_doc;
      if (ctxMenuSeq.current !== requestId || active?.tex_path !== doc.tex_path || active.doc_mode !== doc.doc_mode ||
          (editor && inPlaceSeq.current !== editor.id) || (selected && !editor && lookupSeq.current !== selected.id)) return;
      const live = inPlaceLiveRef.current;
      const eol = editor?.anchor.line_ending ?? "\n";
      const normalize = (source: string) => source.replace(/\r\n?|\n/g, eol);
      const exact = editor && live?.sha && live.file === editor.anchor.file && tex !== undefined && offset !== undefined &&
        normalize(tex) === normalize(live.tex) ? {
          file: live.file,
          source_sha256: live.sha,
          inline_char_offset: live.span[0] + Array.from(normalize(tex.slice(0, offset))).length,
        } : {};
      const pdfPoint = editor ? caret?.pdfCaret : undefined;
      const line = pdfPoint && editor?.anchor.pdf_lines?.[pdfPoint.lineIdx];
      const caretHint = line && pdfPoint && !exact.file ? (() => {
        const chars = Array.from(line.text);
        const before = chars.slice(0, pdfPoint.charIdx).join("");
        const after = chars.slice(pdfPoint.charIdx).join("");
        const left = before.match(/\S+\s*$/)?.[0] ?? "";
        const right = left && !/\s$/.test(left) ? after.match(/^\S+/)?.[0] ?? "" : "";
        return { selected_text: (left + right).trim(), context_before: before.slice(0, before.length - left.length),
          context_after: after.slice(right.length) };
      })() : {};
      const anchor = await scheduler.call<InsertAnchor>(tool.action, {
        action: "resolve_insert_anchor", tex_path: doc.tex_path, build_id: active.build_id ?? doc.build_id,
        ...point, ...exact, ...caretHint, ...(selected && !editor ? { selected_text: selected.selection.text,
          ...(selected.selection.contextBefore && { context_before: selected.selection.contextBefore }),
          ...(selected.selection.contextAfter && { context_after: selected.selection.contextAfter }) } : {}),
      });
      if (ctxMenuSeq.current !== requestId || latest.current?.active_doc?.tex_path !== doc.tex_path ||
          activity.current.dialog || (editor && inPlaceSeq.current !== editor.id) ||
          (selected && !editor && lookupSeq.current !== selected.id)) return;
      showInsert(kind, point, anchor);
    } catch (error) {
      if (ctxMenuSeq.current === requestId) report(error, t("定位插入位置失败"));
    }
  }

  function closePdfEditor() {
    inPlaceSeq.current++;
    leaveTurboDraft();
    setInPlacePara(undefined);
    setPlainProse(undefined);
  }

  function resolveParagraph(document: string, build: string, point: {
    page: number; x_bp: number; y_bp: number; clicked_word?: string;
  }, sourceWindow = false) {
    const { page, x_bp, y_bp, clicked_word } = point;
    return turboChain.current.then(() => scheduler.call<ParagraphEditAnchor>(tool.action, {
      action: "resolve_paragraph_edit", tex_path: document, build_id: build, page, x_bp, y_bp, clicked_word,
      ...(sourceWindow && { source_window: true }),
    }));
  }

  function openSourceWindow() {
    if (!ctxMenu || !doc?.build_id || operation.current) return;
    const point = ctxMenu;
    setCtxMenu(undefined);
    setGrounded(undefined);
    closePdfEditor();
    const id = inPlaceSeq.current;
    void resolveParagraph(doc.tex_path, doc.build_id, point, true).then(anchor => {
      if (inPlaceSeq.current !== id || latest.current?.active_doc?.tex_path !== doc.tex_path) return;
      if (!anchor.direct_editable) {
        setFeedback({ text: anchor.direct_edit_reason || t("未定位到对应源码"), warning: true });
        return;
      }
      setPlainProse({ id, document: doc.tex_path, page: point.page, x: point.clientX, y: point.clientY + 8, anchor });
    }).catch(error => {
      if (inPlaceSeq.current === id) report(error, t("未定位到对应源码"));
    });
  }

  function handleClickProse(info: { page: number; x_bp: number; y_bp: number; clicked_word: string; clientX?: number; clientY?: number }) {
    if (!doc?.build_id || working) return;
    lookupSeq.current++;
    setGrounded(undefined);
    const draft = turboDraft.current;
    if (draft?.page === info.page && info.clicked_word && !/\$|\\\(/.test(draft.desired) &&
        proseEditor.current?.move(info.x_bp, info.y_bp)) return;
    ctxMenuSeq.current++;
    setCtxMenu(undefined);
    setInsertPopup(undefined);
    setActiveRemark(undefined);
    setSelectedFigureId(undefined);
    closePdfEditor();
    const reqId = inPlaceSeq.current;
    void resolveParagraph(doc.tex_path, doc.build_id, info).then(anchor => {
      if (inPlaceSeq.current !== reqId || latest.current?.active_doc?.tex_path !== doc.tex_path) return;
      if (!anchor.direct_editable) {
        setFeedback({ text: anchor.direct_edit_reason || "此处为模板固定区域，不支持原位直改。", warning: true });
        return;
      }
      const span: [number, number] = Array.isArray(anchor.edit_span)
        ? anchor.edit_span
        : [anchor.edit_span.start, anchor.edit_span.end];
      const semanticKind = anchor.semantic_kind ?? (anchor.block_kind === "math" ? "math" : undefined);
      if (semanticKind) {
        const [x, y, x1, y1] = anchor.paragraph_box_bp;
        const rects: Rect[] = anchor.rects_bp?.length ? anchor.rects_bp : [[x, y, x1 - x, y1 - y]];
        const text = anchor.selected_text ?? anchor.tex_snippet;
        setGrounded({ id: ++lookupSeq.current, page: info.page, document: doc.tex_path, status: "ready",
          selection: { text, rect: rects[0], rects, anchorRect: rects[0], box: false, jump: false, semanticPoint: [info.x_bp, info.y_bp] },
          anchor: { ...anchor, edit_span: span, phrase_byte_span: anchor.byte_span, phrase_tex: anchor.tex_snippet,
            is_math: semanticKind === "math", semantic_kind: semanticKind,
            line_start: anchor.line, line_end: anchor.line, file_uri: "", confidence: 1,
            source_sha256: anchor.source_sha256 ?? "", selected_text: text, build_id: doc.build_id! },
        });
        return;
      }
      inPlaceLiveRef.current = {
        file: anchor.file,
        span,
        sha: anchor.source_sha256 ?? "",
        tex: anchor.tex_snippet,
      };
      const health = turboHealthRef.current?.path === doc.tex_path ? turboHealthRef.current?.health : undefined;
      const mayUseTurbo = doc.doc_mode === "normal" && !showRemarks &&
        (health?.turbo_status !== "offline" || health.turbo_available);
      if (mayUseTurbo) turboDraft.current = newTurboDraft(reqId, doc.tex_path, info.page, anchor);
      if (turboDraft.current) {
        setInPlacePara({ id: reqId, page: info.page, x_bp: info.x_bp, y_bp: info.y_bp, anchor });
      } else if (!mayUseTurbo) {
        const x = info.clientX ?? window.innerWidth / 2 - 144;
        const y = info.clientY ?? window.innerHeight / 2;
        setPlainProse({ id: reqId, document: doc.tex_path, page: info.page, x, y: y + 8, anchor });
      } else {
        setFeedback({ text: t("此处无法安全定位到源码，请使用原文窗口。"), warning: true });
      }
    }).catch(error => {
      if (inPlaceSeq.current !== reqId) return;
      setFeedback({ text: `定位段落失败：${error instanceof Error ? error.message : String(error)}`, error: true });
    });
  }

  function commitPlainProse(replacement: string) {
    if (!plainProse || operation.current || doc?.tex_path !== plainProse.document) return;
    const { id, document, page, anchor } = plainProse;
    const edit_span = Array.isArray(anchor.edit_span) ? anchor.edit_span : [anchor.edit_span.start, anchor.edit_span.end];
    replacement = replacement.replace(/\r\n?|\n/g, anchor.line_ending ?? "\n");
    if (replacement === anchor.tex_snippet) {
      setPlainProse(undefined);
      return;
    }
    void run("原位修改失败", async () => {
      const result = await tracedDirectEdit(page, "source edit", {
        tex_path: document, target_file: anchor.file, source_sha256: anchor.source_sha256,
        edit_span, original_snippet: anchor.tex_snippet, replacement, show_remarks: showRemarks,
        ...(latest.current?.backend_api_version && latest.current.backend_api_version >= 4 && { doc_mode: doc.doc_mode }),
      });
      setPlainProse(current => current?.id === id ? undefined : current);
      if (latest.current?.active_doc?.tex_path !== document) return;
      const returnedState = extractStudioState(result);
      if (returnedState) publish(returnedState);
      else if (!result.turbo) await refresh("poll");
      const error = latest.current?.diagnostics?.first_error?.message;
      if (error) setFeedback({ text: "重编报错：" + error, error: true });
    });
  }

  async function importFigureFromDisk() {
    if (!doc || importingFig) return;
    setImportingFig(true);
    try {
      const res = await scheduler.call<{ imported_path?: string; available_figures?: string[]; cancelled?: boolean; error?: string }>(tool.action, {
        action: "import_figure",
        tex_path: doc.tex_path,
      });
      if (res.error) throw new Error(res.error);
      if (!res.cancelled && res.imported_path) {
        const prevAuto = insertFigPath ? autoFigLabel(insertFigPath) : "fig:";
        const nextFigs = res.available_figures?.length
          ? res.available_figures
          : [...new Set([...(insertPopup?.anchor.available_figures ?? []), res.imported_path])];
        setInsertPopup(prev => prev ? { ...prev, anchor: { ...prev.anchor, available_figures: nextFigs } } : prev);
        setInsertFigPath(res.imported_path);
        if (!insertFigLabel || insertFigLabel === "fig:" || insertFigLabel === prevAuto) {
          setInsertFigLabel(autoFigLabel(res.imported_path));
        }
      }
    } catch (error) {
      setFeedback({ text: `导入图像失败：${error instanceof Error ? error.message : String(error)}`, error: true });
    } finally {
      setImportingFig(false);
    }
  }

  function submitInsert(kind: InsertKind, payload: Record<string, unknown>, enableRemarks = false) {
    if (!doc || !insertPopup) return;
    const { anchor } = insertPopup;
    setInsertPopup(undefined);
    runActionState("插入失败", {
      action: "insert_at_anchor",
      file: anchor.file,
      line: anchor.line,
      page: insertPopup.page,
      x_bp: insertPopup.x_bp,
      y_bp: insertPopup.y_bp,
      ...(anchor.inline_char_offset !== undefined ? { inline_char_offset: anchor.inline_char_offset } : {}),
      ...(anchor.block_after_line !== undefined ? { block_after_line: anchor.block_after_line } : {}),
      ...(anchor.source_sha256 ? { source_sha256: anchor.source_sha256 } : {}),
      insert_kind: kind,
      payload,
      show_remarks: enableRemarks ? true : showRemarks,
    }, kind === "remark" ? "已添加备注并高亮显示。" : "已插入并刷新预览。");
  }

  function flushAutoSave() {
    const path = latest.current?.active_doc?.tex_path;
    queueTurbo(async () => {
      if (path) await scheduler.call(tool.action, { action: "flush_source", tex_path: path });
      setAutoSaved(true);
      window.clearTimeout(autoSaveTimer.current);
      autoSaveTimer.current = window.setTimeout(() => setAutoSaved(false), 1500);
    });
  }

  function handleShortcut(event: KeyboardEvent) {
    const target = event.target instanceof Element ? event.target : null;
    if (!event.defaultPrevented && !event.isComposing && !target?.closest("input, textarea, select, [contenteditable], [role=combobox]") &&
        (event.key === "Backspace" || event.key === "Delete") && grounded?.selection.semanticPoint &&
        (!grounded.anchor || grounded.anchor.semantic_kind) && !operation.current) {
      event.preventDefault();
      const current = grounded;
      if (!event.repeat) void (async () => {
        const anchor = current.anchor ?? await pendingLookup.current;
        if (anchor?.semantic_kind && current.id === lookupSeq.current && !operation.current) saveDirectEdit({ ...current, anchor }, "");
      })();
      return;
    }
    const action = getShortcut(event);
    if (action === "save") {
      event.preventDefault();
      if (!event.repeat) flushAutoSave();
      return;
    }
    if (!action || activity.current.dialog) return;
    if (action === "zoomIn" || action === "zoomOut" || action === "zoomReset") {
      event.preventDefault();
      if (count) changeZoom(scale => action === "zoomReset" ? 1 : scale + (action === "zoomIn" ? ZOOM_STEP : -ZOOM_STEP));
      return;
    }
    const stageA = !!target?.closest("[data-stage-a-caret]");
    const nativeEditor = target?.closest("input, textarea, select, [contenteditable]:not([contenteditable=false]), [role=combobox]");
    const emptyAnnotation = target instanceof HTMLTextAreaElement && target.id === "annotation" && !target.value &&
      (action === "copy" || action === "cut" || action === "bold" || action === "italic" || action === "underline" ||
       action === "citation" || action === "formula");
    if (!stageA && nativeEditor && !emptyAnnotation && !(action === "find" && target === searchField.current)) return;

    if (action === "settings") {
      event.preventDefault();
      if (!event.repeat) {
        settingsReturnFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
        setSettingsOpen(true);
      }
      return;
    }
    if (action === "citation" || action === "formula") {
      event.preventDefault();
      if (!event.repeat) {
        if (doc?.build_id) void insertAtProse(action === "citation" ? "cite" : "formula", stageA);
        else setFeedback({ text: t("请先点击正文或选中文本。") });
      }
      return;
    }
    if (action === "find") {
      if (!doc?.build_id) return;
      event.preventDefault();
      if (!event.repeat) {
        if (searchOpen) closeFind();
        else openFind();
      }
      return;
    }
    if (action === "export") {
      event.preventDefault();
      if (!event.repeat && doc && !unavailable) {
        showExportDialog();
      }
      return;
    }
    if (action === "undo" || action === "redo") {
      if (!doc) return;
      event.preventDefault();
      if (!event.repeat) {
        applyHistory(action, stageA);
      }
      return;
    }
    const heading = action === "body" || action === "h1" || action === "h2" || action === "h3";
    const nativeSelection = window.getSelection();
    if ((action === "copy" || action === "cut") && nativeSelection && !nativeSelection.isCollapsed) return;
    if (!grounded || grounded.document !== doc?.tex_path || grounded.selection.box || !(grounded.selection.text || grounded.selection.semanticPoint)) return;
    if (action !== "copy" && (doc.doc_mode !== "normal" || operation.current)) return;
    event.preventDefault();
    if (event.repeat) return;

    const current = grounded;
    void (async () => {
      const anchor = current.anchor ?? (current.selection.semanticPoint || action !== "copy" ? await pendingLookup.current : undefined);
      if (lookupSeq.current !== current.id) return;
      const text = anchor?.semantic_kind ? anchor.selected_text : current.selection.text;
      if (!text) return;
      if (action === "copy") {
        await copyText(text);
        setFeedback({ text: t("已复制选中文本。", "Copied selection.") });
        return;
      }
      if (!anchor || !(anchor.direct_editable ?? anchor.editable)) return;
      const field = anchor.is_math || anchor.is_citation || anchor.is_cross_ref;
      if (field && (action !== "cut" || !anchor.semantic_kind)) return;
      if (heading) { changeHeading({ ...current, anchor }, action); return; }
      const edit = action === "cut" ? phraseDeletion(anchor) : phraseFormatEdit(anchor, action, true);
      if (!edit) return;
      if (action === "cut") await copyText(text);
      if (lookupSeq.current === current.id && !operation.current) {
        saveDirectEdit({ ...current, anchor }, edit.replacement, edit.overrideSpan, edit.overrideOriginal);
      }
    })().catch(error => report(error, t("复制失败")));
  }

  useLayoutEffect(() => {
    keyboardHandler.current = handleShortcut;
    wheelHandler.current = event => {
      if (!event.ctrlKey && !event.metaKey) return;
      event.preventDefault();
      const mode = event.deltaMode;
      const pixels = mode === WheelEvent.DOM_DELTA_LINE ? 16
        : mode === WheelEvent.DOM_DELTA_PAGE ? viewport.current?.clientHeight ?? 1 : 1;
      const delta = event.deltaY * pixels;
      if (!delta) return;
      const factor = Math.exp(-Math.max(-120, Math.min(120, delta)) * 0.0025);
      changeZoom(scale => scale * factor, { x: event.clientX, y: event.clientY });
    };
  });
  useEffect(() => {
    const deactivate = () => {
      const formulaOpen = !!document.querySelector("[data-formula-editor]");
      if (!formulaOpen) lookupSeq.current++;
      setGrounded(current => formulaOpen && current?.anchor?.is_math && !current.annotating ? current : undefined);
      window.getSelection()?.removeAllRanges();
      const draft = turboDraft.current;
      if (draft) {
        draft.deactivated = true;
        settleTurboDraft(draft);
      }
      else inPlaceSeq.current++;
      if (draft) setInPlacePara(prev => prev?.id === draft.id ? { ...prev, deactivated: true } : prev);
      else if (document.querySelector("[data-stage-a-caret]")) setInPlacePara(undefined);
    };
    const visibility = () => { if (document.hidden) deactivate(); };
    window.addEventListener("blur", deactivate);
    document.addEventListener("visibilitychange", visibility);
    return () => {
      window.removeEventListener("blur", deactivate);
      document.removeEventListener("visibilitychange", visibility);
    };
  }, []);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => keyboardHandler.current(event);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  function makeSyntheticAnchor(a: InsertAnchor, kind: "cite" | "ref" | "inline_math"): Anchor {
    const base: Anchor = {
      file: a.file,
      file_uri: "",
      line_start: a.line,
      line_end: a.line,
      tex_snippet: "",
      selected_text: "",
      source_sha256: "",
      confidence: 1,
      build_id: doc?.build_id ?? "",
      available_cites: a.available_cites ?? [],
      available_labels: a.available_labels ?? [],
      math_macros: a.math_macros ?? {},
    };
    if (kind === "cite") return { ...base, is_citation: true, cite_cmd: "citep", cite_keys: [], phrase_tex: "" };
    if (kind === "inline_math") return { ...base, is_math: true, math_delim: ["$", "$"], math_inner: "" };
    const first = (a.available_labels ?? [])[0];
    if (!first) return { ...base, is_cross_ref: true, phrase_tex: "\\ref{}", ref_items: [] };
    const prefix = first.category === "fig" ? "figure~" : first.category === "tab" ? "table~" : "";
    const cmd = first.category === "eq" ? "eqref" : "ref";
    const phrase = `${prefix}\\${cmd}{${first.key}}`;
    return {
      ...base,
      is_cross_ref: true,
      phrase_tex: phrase,
      ref_items: [{
        index: 0,
        span_in_phrase: [0, phrase.length],
        prefix,
        cmd,
        key: first.key,
        category: first.category,
        number: first.number,
        target_page: first.target_page,
        title: first.title,
      }],
    };
  }

  useEffect(() => () => window.clearTimeout(checkpointFlashTimer.current), []);

  function toAgentItem(kind: string, message: string, location?: SourceLocation): AgentFixItem {
    return {
      kind,
      message,
      ...(location?.file ? { file: location.file } : {}),
      ...(location?.line && location.line >= 1 ? { line: location.line } : {}),
    };
  }

  const allAgentItems: AgentFixItem[] = useMemo(() => {
    const items: AgentFixItem[] = [];
    for (const err of diagnostics?.errors ?? []) {
      items.push(toAgentItem("error", err.message, err));
    }
    for (const box of overfullBoxes) {
      items.push(toAgentItem("overfull", `排版溢出 Overfull \\hbox · 超出 ${box.excess_pt} pt`, box));
    }
    for (const cite of diagnostics?.undefined_citations ?? []) {
      items.push(toAgentItem("undefined_citation", `未定义文献引用：${cite}`));
    }
    for (const ref of diagnostics?.undefined_refs ?? []) {
      items.push(toAgentItem("undefined_ref", `未定义交叉引用：${ref}`));
    }
    for (const alert of layoutAlerts) {
      items.push(toAgentItem("layout_alert", `第 ${alert.page} 页：${alert.message}`));
    }
    for (const warn of agentWarnings) {
      items.push(toAgentItem("warning", warn.message, warn));
    }
    return items;
  }, [diagnostics, overfullBoxes, layoutAlerts, agentWarnings]);

  const localFixCount = autoWarnings.length + activeProofreadIssues.length;
  const agentFixCount = allAgentItems.length;
  const totalFixableCount = localFixCount + (capabilities.message ? agentFixCount : 0);

  function applyDiagnosticFixes(opts: {
    autoFixIds?: string[];
    replacements?: LocalReplacementItem[];
    agentItems?: AgentFixItem[];
    appliedProofreadIds?: string[];
  }) {
    if (!doc) return;
    const autoFixIds = opts.autoFixIds ?? [];
    const replacements = opts.replacements ?? [];
    const agentItems = opts.agentItems ?? [];
    if (!autoFixIds.length && !replacements.length && !agentItems.length) return;
    const targetDocPath = doc.tex_path;
    void run("修复诊断失败", async () => {
      const res = await scheduler.call<FixDiagnosticsResponse>(tool.fixDiagnostics, {
        tex_path: targetDocPath,
        ...(autoFixIds.length ? { auto_fix_ids: autoFixIds } : {}),
        ...(replacements.length ? { replacements } : {}),
        ...(agentItems.length ? { agent_items: agentItems } : {}),
      });
      if (opts.appliedProofreadIds?.length) {
        const removed = new Set(opts.appliedProofreadIds);
        setProofread(prev => prev && prev.path === targetDocPath
          ? { ...prev, data: { ...prev.data, issues: prev.data.issues.filter(it => !removed.has(it.id)) } }
          : prev);
      }
      let sentToAgent = false;
      if (res.compile_fix_prompt && capabilities.message) {
        const msgRes = await app.sendMessage({
          role: "user",
          content: [{ type: "text", text: res.compile_fix_prompt }],
          _meta: { "com.google.antigravity/message": { target: "new", model: "flash" } },
        } as Parameters<App["sendMessage"]>[0]);
        if ("isError" in msgRes && msgRes.isError) throw new Error("宿主拒绝了后台 AI 修复请求");
        sentToAgent = true;
      }
      if (res.agent_prompt && capabilities.message) {
        const msgRes = await app.sendMessage({ role: "user", content: [{ type: "text", text: res.agent_prompt }] });
        if ("isError" in msgRes && msgRes.isError) throw new Error("宿主拒绝了发送修复请求");
        sentToAgent = true;
      }
      if (res.applied_count > 0) {
        await refresh();
      }
      if (res.applied_count > 0 && sentToAgent) {
        setFeedback({ text: `已本地秒修 ${res.applied_count} 项，并将 ${agentItems.length} 项交由 Agent 修复` });
      } else if (res.applied_count > 0) {
        setFeedback({ text: `已本地秒修 ${res.applied_count} 项并触发重编` });
      } else if (sentToAgent) {
        setFeedback({ text: `已将 ${agentItems.length} 项诊断发给 Agent 修复` });
      }
    });
  }

  function fixAllDiagnostics() {
    applyDiagnosticFixes({
      autoFixIds: autoWarnings.map(w => w.id),
      replacements: activeProofreadIssues.map(issue => ({
        target_file: issue.file,
        source_sha256: issue.source_sha256,
        edit_span: issue.span,
        original_snippet: issue.original,
        replacement: issue.replacement,
      })),
      agentItems: capabilities.message ? allAgentItems : [],
      appliedProofreadIds: activeProofreadIssues.map(issue => issue.id),
    });
  }

  function aiFixButton(item: AgentFixItem) {
    const compileError = item.kind === "error";
    return (
      <Button
        size="sm"
        variant="outline"
        className="h-6 shrink-0 px-2 text-[11px]"
        disabled={!capabilities.message || working || !doc}
        title={!capabilities.message ? t("当前宿主不支持直接发给 Agent", "Host does not support messaging Agent") : compileError
          ? t("由轻量后台模型 (flash) 自动修复并验证编译", "Auto-fix & recompile via lightweight background model (flash)")
          : t("交由 Agent 定位并修复", "Send to Agent to locate & fix")}
        onClick={() => applyDiagnosticFixes({ agentItems: [item] })}
      >
        {t(compileError ? "AI 修复" : "发给 AI")}
      </Button>
    );
  }

  function diagnosticRow(label: string, location?: SourceLocation, first = false, action?: ReactNode) {
    const content = <>
      <span className="break-words text-xs">{label}</span>
      {location?.file && <span className="block break-all text-[11px] text-muted-foreground" title={location.file}>
        {filename(location.file)}{location.line ? (lang === "en" ? ` · Line ${location.line}` : ` · 第 ${location.line} 行`) : ""}
      </span>}
    </>;
    if (first) return <Alert variant="error">
      <div className="mb-1 flex items-center justify-between gap-2">
        <span className="font-semibold">{t("首个错误")}</span>
        {action}
      </div>
      {location?.line ? <Button variant="danger" className="h-auto w-full justify-start whitespace-normal px-0 text-left" disabled={working || !doc?.build_id} onClick={() => forward(location)}><span>{content}</span></Button> : content}
    </Alert>;
    return (
      <div className="flex items-start justify-between gap-2 rounded-md border border-border/70 bg-muted/35 px-2.5 py-1.5">
        {location?.line ? (
          <button
            type="button"
            disabled={working || !doc?.build_id}
            onClick={() => forward(location)}
            className="min-w-0 flex-1 text-left transition-colors hover:text-primary disabled:opacity-50"
          >
            {content}
          </button>
        ) : (
          <div className="min-w-0 flex-1">{content}</div>
        )}
        {action}
      </div>
    );
  }


  return <TooltipProvider delayDuration={150} skipDelayDuration={500} disableHoverableContent>
    <div className="flex h-full min-h-0 flex-col">
      <header className="shrink-0 border-b border-border bg-card px-3 py-1.5">
        <div className="flex flex-wrap items-center gap-1.5">
          {/* Zone 1: Document & Build */}
          <div className="flex min-w-0 flex-1 items-center gap-1 sm:flex-none">
            <Select disabled={unavailable || building} value={doc?.tex_path ?? ""} onValueChange={value => {
              if (value === manualOption) { setPathInput(doc?.tex_path ?? ""); setFeedback(undefined); setDialog("path"); }
              else if (value === "__open_project__") showOpenProject();
              else if (value === "__create_project__") showCreateProject();
              else compile({ tex_path: value, doc_mode: "normal" });
            }}>
              <SelectTrigger aria-label={t("选择项目 .tex 文件")} className="w-40 min-w-0 flex-1 sm:w-48 sm:flex-none">
                <SelectValue placeholder={t("选择项目 .tex 文件")} />
              </SelectTrigger>
              <SelectContent>
                {[...new Set([...files, ...(doc ? [doc.tex_path] : [])])].map(file =>
                  <SelectItem key={file} value={file}><span title={file}>{projectLabel(file)}</span></SelectItem>)}
                <SelectItem value="__open_project__">{t("打开其他项目…")}</SelectItem>
                <SelectItem value="__create_project__">{t("新建论文项目…")}</SelectItem>
                <SelectItem value={manualOption}>{t("手动输入 .tex 路径…")}</SelectItem>
              </SelectContent>
            </Select>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button variant="ghost" size="icon" data-turbo-status={turboStatus}
                  className={cn("size-8 shrink-0", turboStatus === "ready" ? "text-brand"
                    : turboStatus === "checking" ? "animate-pulse text-amber-500" : "text-muted-foreground")}
                  aria-label={t("极速实时引擎")} disabled={!ready} onClick={() => checkTurboHealth.current(true)}>
                  {turboStatus === "offline" ? <ZapOff className="size-4" /> : <Zap className="size-4" />}
                </Button>
              </TooltipTrigger>
              <TooltipContent side="bottom">{turboStatus === "ready" ? t("极速实时引擎就绪 · 点击刷新状态")
                : turboStatus === "checking" ? t("正在检查极速实时引擎…")
                : [turboHealth?.detail === "session_disconnected" ? t("极速实时引擎连接已断开")
                    : turboHealth?.detail === "runtime_unavailable" ? t("极速实时引擎不可用")
                    : turboHealth?.detail || t("极速实时引擎不可用"), t("点击重试连接")].join(" · ")}</TooltipContent>
            </Tooltip>
          </div>

          <Tabs value={doc?.doc_mode ?? "normal"} onValueChange={value => {
            if (!doc) return;
            if (value === "diff") { setComparison(""); setFeedback(undefined); setDialog("diff"); }
            else compile({ tex_path: doc.tex_path, doc_mode: "normal" });
          }}>
            <TabsList aria-label={t("文档视图", "Document View")}>
              <Tooltip>
                <TooltipTrigger asChild>
                  <span className="inline-flex">
                    <TabsTrigger value="normal" aria-label={t("预览")}
                      className={cn("h-7 w-7 px-0", doc?.doc_mode !== "diff" ? toolbarTabActive : toolbarTabInactive)}
                      disabled={!doc || unavailable || building}>
                      <Eye className="h-4 w-4" strokeWidth={1.75} />
                    </TabsTrigger>
                  </span>
                </TooltipTrigger>
                <TooltipContent side="bottom">{t("预览")}</TooltipContent>
              </Tooltip>
              <Tooltip>
                <TooltipTrigger asChild>
                  <span className="inline-flex">
                    <TabsTrigger value="diff" aria-label={t("对比")}
                      className={cn("h-7 w-7 px-0", doc?.doc_mode === "diff" ? toolbarTabActive : toolbarTabInactive)}
                      disabled={!doc || unavailable || building} onClick={() => {
                        if (doc?.doc_mode === "diff") { setComparison(""); setFeedback(undefined); setDialog("diff"); }
                      }}>
                      <GitCompare className="h-4 w-4" strokeWidth={1.75} />
                    </TabsTrigger>
                  </span>
                </TooltipTrigger>
                <TooltipContent side="bottom">{t("对比")}</TooltipContent>
              </Tooltip>
            </TabsList>
          </Tabs>

          <Tooltip>
            <TooltipTrigger asChild>
              <button
                type="button"
                aria-label={t("正文备注")}
                aria-pressed={showRemarks}
                disabled={!doc || unavailable || building || doc.doc_mode === "diff"}
                onClick={() => toggleRemarks(!showRemarks)}
                className={cn(
                  "relative inline-flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-md border transition-colors focus-visible:outline-2 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-45",
                  showRemarks
                    ? "border-violet-500/40 bg-violet-500/15 text-violet-600 hover:bg-violet-500/20 dark:text-violet-300"
                    : "border-transparent bg-transparent text-muted-foreground hover:bg-accent/70 hover:text-foreground"
                )}
              >
                <StickyNote className="h-4 w-4" strokeWidth={1.75} />
                {remarksCount > 0 && (
                  <span className="absolute -top-1 -right-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-violet-600 px-1 text-[10px] font-semibold tabular-nums text-white shadow-xs">
                    {remarksCount > 99 ? "99+" : remarksCount}
                  </span>
                )}
              </button>
            </TooltipTrigger>
            <TooltipContent side="bottom">{t("正文备注")}</TooltipContent>
          </Tooltip>

          <Separator orientation="vertical" className="mx-0.5 hidden h-5 bg-border sm:block" />

          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                size="icon"
                variant="ghost"
                aria-label={t("文内搜索")}
                aria-pressed={searchOpen}
                className={cn(
                  "h-8 w-8 shrink-0 rounded-md text-muted-foreground hover:bg-accent/70 hover:text-foreground [&_svg]:size-4",
                  searchOpen && "bg-accent text-foreground"
                )}
                onClick={searchOpen ? closeFind : openFind}
              >
                <Search className="h-4 w-4" strokeWidth={1.75} />
              </Button>
            </TooltipTrigger>
            <TooltipContent side="bottom">{t("文内搜索")}</TooltipContent>
          </Tooltip>

          {/* Export and settings */}
          <div className="ml-auto flex shrink-0 items-center gap-1">
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="outline"
                  size="icon"
                  aria-label={t("导出论文")}
                  className="h-8 w-8 shrink-0 rounded-md text-muted-foreground hover:text-foreground [&_svg]:size-4"
                  disabled={!doc || unavailable}
                  onClick={showExportDialog}
                >
                  <Download className="h-4 w-4" strokeWidth={1.75} />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="bottom">{t("导出论文")}</TooltipContent>
            </Tooltip>
            <Tooltip>
              <TooltipTrigger asChild>
                <Button variant="ghost" size="icon" aria-label={t("设置")} aria-haspopup="dialog"
                  className="text-muted-foreground hover:text-foreground [&_svg]:size-4" onClick={event => {
                    settingsReturnFocus.current = event.currentTarget;
                    setSettingsOpen(true);
                  }}>
                  <Settings strokeWidth={1.75} />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="bottom">{t("设置 (Ctrl+,)")}</TooltipContent>
            </Tooltip>
          </div>
        </div>
      </header>

      {showBackendReload && (
        <Alert variant="warning" className="mx-3 mt-2 flex shrink-0 items-center gap-2">
          <AlertCircle aria-hidden className="size-4 shrink-0" />
          <p className="flex-1">{t("检测到后端服务需要重载。请在 Plugins Manager 中关闭并重新开启 latex-studio 插件，以启用极速实时引擎的撤销及其他新功能。")}</p>
          <Button type="button" size="icon" variant="ghost" className="size-7 shrink-0" aria-label={t("关闭")}
            onClick={() => setShowBackendReload(false)}><X className="size-4" /></Button>
        </Alert>
      )}

      <div ref={bodyFrame} className="flex min-h-0 flex-1 flex-col min-[850px]:flex-row">
          {agentQueueOpen && doc && (
            <aside ref={agentQueuePanel} id="agent-queue" role="complementary" tabIndex={-1} aria-label={t("待发送给 Agent")}
              style={isSideLayout ? { width: effectiveQueueWidth } : { height: 240 }}
className="agent-queue-panel flex shrink-0 flex-col overflow-hidden bg-card"
              onKeyDown={event => {
                if (event.key === "Escape" && !event.nativeEvent.isComposing) {
                  event.stopPropagation();
                  setAgentQueueOpen(false);
                  agentTray.current?.focus();
                }
              }}>
              <header className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border px-3 py-2">
                <h2 className="text-sm font-semibold">{t("待发送给 Agent")}</h2>
                <Badge variant="accent" className="tabular-nums">{pending.length}</Badge>
                <Button size="sm" variant="outline" className="ml-auto" disabled={working || !doc.build_id} onClick={importPdfAnnotations}>
                  <FolderOpen />{t("导入 PDF")}
                </Button>
                <Button size="icon" variant="ghost" className="size-7" aria-label={t("关闭")} onClick={() => {
                  setAgentQueueOpen(false);
                  agentTray.current?.focus();
                }}><X /></Button>
              </header>
              <div className="min-h-0 flex-1 space-y-2 overflow-auto p-3">
                {!pending.length && <p className="py-4 text-center text-xs text-muted-foreground">{t("在 PDF 中选择文字或框选区域，即可添加批注。")}</p>}
                {pending.map(entry => (
                  <Card key={entry.id} id={`queue-note-${entry.id}`} tabIndex={-1} className="focus:ring-2 focus:ring-brand">
                    <CardContent className="space-y-2 p-3">
                      <div className="flex items-center justify-between gap-2">
                        <Badge variant="accent" className="tabular-nums">
                          {t("第 {page} 页", "Page {page}").replace("{page}", String(entry.page ?? entry.pdf_page ?? "–"))}
                        </Badge>
                        <div className="flex gap-1">
                          <Button variant="ghost" size="sm" disabled={working || !doc.build_id || (!entry.page && !entry.line && !entry.line_start && !entry.selected_text)}
                            onClick={() => jumpToAnnotation(entry)}>{t("跳转")}</Button>
                          <Button variant="danger" size="sm" disabled={working}
                            onClick={() => mutate("update", doc.tex_path, { status: "resolved", resolved: true }, entry.id)}>{t("移除")}</Button>
                        </div>
                      </div>
                      <blockquote className="line-clamp-3 whitespace-pre-wrap break-words rounded border-l-2 border-brand/40 bg-muted px-2 py-1.5 text-xs text-muted-foreground">
                        {entry.selected_text || t("PDF 区域")}
                      </blockquote>
                      {entry.author && <p className="truncate text-xs text-muted-foreground">{entry.author}</p>}
                      <Textarea aria-label={t("修改要求", "Revision instruction")} rows={2} disabled={working}
                        className="min-h-14" defaultValue={queueEdits.current.get(entry.id)?.comment ?? annotationInstruction(entry)}
                        onChange={event => editQueueInstruction(doc.tex_path, entry.id, event.target.value)} />
                    </CardContent>
                  </Card>
                ))}
              </div>
              <footer className="flex shrink-0 items-center justify-between gap-2 border-t border-border p-3">
                <Button variant="ghost" size="sm" disabled={working || !pending.length} onClick={() => void run(t("保存批注失败"), async () => {
                  await saveQueueInstructions();
                  for (const entry of pending) await persistAnnotation("update", doc.tex_path, { status: "resolved", resolved: true }, entry.id);
                })}>{t("清空")}</Button>
                <Button variant="brand" size="sm" disabled={working || !capabilities.message || !pending.length}
                  onClick={() => sendQueue(doc.tex_path)}>{t("发送给 Agent（{count} 条）").replace("{count}", String(pending.length))}</Button>
              </footer>
            </aside>
          )}
          {agentQueueOpen && doc && (
            <ResizableHandle
              edge="left"
              orientation={isSideLayout ? "vertical" : "horizontal"}
              value={effectiveQueueWidth}
              min={260}
              max={maxQueueWidth}
              defaultValue={340}
              onChange={setQueueWidth}
              label={t("调整队列宽度（双击重置）", "Resize queue width (double-click to reset)")}
            />
          )}
        <div className="@container relative flex min-h-0 min-w-0 flex-1 flex-col">
          {showNoticePill && (
            <div className="pointer-events-none absolute inset-x-4 top-4 z-20 flex justify-center">
              <div
                className={cn(
                  "pointer-events-auto transition-all duration-300",
                  noticePhase === "fading" ? "-translate-y-1 opacity-0" : "translate-y-0 opacity-100"
                )}
                onMouseEnter={() => {
                  setNoticeHover(true);
                  if (noticePhase === "fading") setNoticePhase("visible");
                }}
                onMouseLeave={() => setNoticeHover(false)}
              >
                <Popover open={bubbleOpen} onOpenChange={setBubbleOpen}>
                  <PopoverTrigger asChild>
                    <button
                      type="button"
                      aria-label={isErrorNotice ? t("报错提示") : isWarningNotice && !feedback?.showText ? t("编译提示") : t("状态提示")}
                      className={cn(
                        "inline-flex max-w-64 cursor-pointer items-center gap-1.5 rounded-full border bg-popover/96 px-3 py-1 text-xs font-medium shadow-lg ring-1 ring-black/15 backdrop-blur-md transition-colors hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring dark:ring-white/10",
                        feedback?.showText && "max-w-full text-left",
                        noticePhase === "fading" && "pointer-events-none",
                        isErrorNotice
                          ? "border-destructive/75 text-destructive"
                          : isWarningNotice
                            ? "border-warning/75 text-warning"
                            : agentNote
                              ? "border-input text-foreground"
                              : "border-success/75 text-success"
                      )}
                    >
                      {(isErrorNotice || isWarningNotice) ? <AlertCircle className="size-3.5 shrink-0" /> : agentNote ? <Sparkles className="size-3.5 shrink-0" /> : <CheckCircle2 className="size-3.5 shrink-0" />}
                      <span role={feedback?.showText ? "status" : undefined} className={feedback?.showText ? undefined : "truncate"}>{noticeSummary}</span>
                    </button>
                  </PopoverTrigger>
                  <PopoverContent side="bottom" align="center" className="w-72 space-y-2.5 p-3 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <span className={cn("font-semibold", isErrorNotice ? "text-destructive" : isWarningNotice ? "text-warning" : agentNote ? "text-primary" : "text-foreground")}>
                        {isErrorNotice ? t("操作 / 定位报错") : isWarningNotice ? t("编译提示") : agentNote ? t("Agent 定位说明") : t("状态提示")}
                      </span>
                      <Button size="icon" variant="ghost" className="size-6" aria-label={t("清除通知")} onClick={() => {
                        setFeedback(undefined);
                        setAgentNote("");
                        setBubbleOpen(false);
                      }}><X className="size-3.5" /></Button>
                    </div>
                    {feedback && <p className={cn("leading-relaxed break-words", feedback.error ? "text-destructive" : feedback.warning ? "text-warning" : "text-muted-foreground")}>{feedback.text}</p>}
                    {agentNote && <p className="leading-relaxed break-words text-muted-foreground">{agentNote}</p>}
                    {loadingSelection && <p className="text-muted-foreground">{t("正在定位对应 LaTeX 源码…")}</p>}
                    {(isErrorNotice || isWarningNotice) && (diagnostics?.error_count ?? 0) > 0 && (
                      <div className="flex justify-end pt-0.5">
                        <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => {
                          setBubbleOpen(false);
                          openDrawer("diagnostics");
                        }}>{t("查看编译诊断")}</Button>
                      </div>
                    )}
                  </PopoverContent>
                </Popover>
              </div>
            </div>
          )}
          {searchOpen && <form ref={findBarRef} role="search" className="ui-pop-in absolute top-3 right-6 z-20 flex max-w-[calc(100%-48px)] items-center gap-0.5 rounded-full border border-border bg-popover p-1 shadow-md" onSubmit={event => {
            event.preventDefault();
            stepMatch(1);
          }} onKeyDown={event => {
            if (event.nativeEvent.isComposing) return;
            if (event.key === "Escape") {
              event.preventDefault();
              event.stopPropagation();
              closeFind();
            }
            if (event.target === searchField.current && event.key === "Enter") {
              event.preventDefault();
              stepMatch(event.shiftKey ? -1 : 1);
            }
          }}>
            <Input ref={searchField} className="h-7 w-44 min-w-0 rounded-full px-2.5 text-xs sm:w-52" aria-label={t("搜索 PDF 文本…")} placeholder={t("搜索 PDF 文本…")} value={query} onChange={event => { setQuery(event.target.value); setMatch(0); }} />
            <span className="shrink-0 px-1 text-xs tabular-nums text-muted-foreground" aria-live="polite">{matches.length ? `${selectedMatch + 1}/${matches.length}` : query.trim() ? t("无匹配") : ""}</span>
            {icon(t("上一处匹配"), <ChevronLeft />, () => stepMatch(-1), !matches.length, undefined, true)}
            {icon(t("下一处匹配"), <ChevronRight />, () => stepMatch(1), !matches.length, undefined, true)}
            {icon(t("关闭查找"), <X />, closeFind, false, undefined, true)}
          </form>}
          <main ref={viewport} onScroll={onScroll} aria-label="PDF 预览" className="min-h-0 min-w-0 flex-1 overflow-auto bg-background">
            {!doc?.build_id || !Array.isArray(doc.page_sizes_bp) ? <div className="grid min-h-full place-items-center px-5 py-6">
              <Card className="w-full max-w-lg">
                <CardHeader className="text-center">
                  <div className="mx-auto mb-3 grid size-10 place-items-center rounded-lg border border-border bg-muted">
                    <BookOpen aria-hidden className="size-5 text-foreground" strokeWidth={1.5} />
                  </div>
                  <span className="font-display text-lg font-semibold tracking-tight text-foreground">
                    {building ? t("正在编译项目 PDF…") : doc ? projectLabel(doc.tex_path) : "Agentic LaTeX Studio"}
                  </span>
                </CardHeader>
                <CardContent className="space-y-3 text-sm text-muted-foreground">
                  {!ready ? <p className="text-center">{feedback?.error ? t("无法连接宿主") : t("正在连接 Agentic LaTeX Studio…")}</p>
                    : building || doc?.build_id ? <p className="text-center">{t("正在生成 PDF 预览，请稍候。")}</p>
                    : doc ? <>
                      <p className="break-all text-center text-xs" title={doc.tex_path}>
                        {t("已绑定项目：", "Bound project: ")}{workspaceDir ? `${filename(workspaceDir)} · ` : ""}{filename(doc.tex_path)}
                      </p>
                      {diagnostics?.first_error?.message ? (
                        <Alert variant="error">{diagnostics.first_error.message}</Alert>
                      ) : (feedback?.error || feedback?.warning) ? (
                        <Alert variant={feedback.error ? "error" : "warning"}>{feedback.text}</Alert>
                      ) : (
                        <p className="text-center">{t("项目已绑定，尚未生成 PDF 预览，可立即编译查看。")}</p>
                      )}
                      <div className="flex flex-wrap justify-center gap-2">
                        <Button disabled={unavailable || building} onClick={() => compileCurrent(false)}>{t("立即编译")}</Button>
                        {(diagnostics?.error_count ?? 0) > 0 && (
                          <Button variant="outline" onClick={() => openDrawer("diagnostics")}>{t("查看诊断")}</Button>
                        )}
                        <Button variant="outline" disabled={unavailable} onClick={showOpenProject}>{t("打开项目")}</Button>
                      </div>
                    </> : workspaceDir && files.length > 0 ? <>
                      <p>{state?.has_project_file ? t("选择要打开的主文档") :
                        (lang === "en"
                          ? `Select the main .tex for "${filename(workspaceDir)}" (creates .latex-studio.json for future sessions):`
                          : `选择「${filename(workspaceDir)}」的主文档（将创建 .latex-studio.json 供后续会话自动挂载）：`)}</p>
                      <div className="max-h-56 space-y-1 overflow-auto rounded-md border border-border bg-background p-1.5">
                        {files.map(file => (
                          <Button key={file} variant="ghost" size="sm" disabled={unavailable || building}
                            className="h-auto w-full justify-between py-2 text-left font-normal"
                            onClick={() => openProject(workspaceDir, file)}>
                            <span className="truncate font-medium text-foreground" title={file}>{filename(file)}</span>
                            <span className="ml-2 shrink-0 text-xs text-muted-foreground">{t("打开")}</span>
                          </Button>
                        ))}
                      </div>
                      <div className="flex flex-wrap justify-center gap-2">
                        <Button variant="outline" disabled={unavailable} onClick={showOpenProject}>{t("打开其他项目…")}</Button>
                        <Button variant="outline" disabled={unavailable} onClick={() => showCreateProject()}>{t("新建项目…")}</Button>
                      </div>
                    </> : <>
                    {workspaceDir && !state?.has_project_file ? <div className="space-y-2 rounded-md border border-border bg-muted/50 p-3">
                      <p>{lang === "en" ? `Current workspace (${filename(workspaceDir)}) is not bound to an Agentic LaTeX Studio project` : `当前会话目录（${filename(workspaceDir)}）未关联 Agentic LaTeX Studio 项目`}</p>
                      <Button size="sm" variant="outline" disabled={unavailable} onClick={() => showCreateProject(true)}>{t("在此目录初始化新论文")}</Button>
                    </div> : !workspaceDir && (
                      <p className="text-center text-xs">{t("尚未绑定当前会话的项目目录，可一键选择 Antigravity 已有项目或指定路径。")}</p>
                    )}
                    <div className="grid grid-cols-1 gap-2 min-[380px]:grid-cols-2">
                      <Button disabled={unavailable} onClick={showOpenProject}><FolderOpen className="size-4" />{workspaceDir ? t("打开项目") : t("选择已有项目…")}</Button>
                      <Button variant="outline" disabled={unavailable} onClick={() => showCreateProject()}><FolderPlus className="size-4" />{t("新建项目")}</Button>
                    </div>
                    {!workspaceDir && boundHubProjects.length > 0 && (
                      <div className="space-y-1.5 border-t border-border pt-3">
                        <p className="text-xs font-medium text-foreground">{t("已绑定的项目（一键进入）")}</p>
                        <div role="list" aria-label={t("已绑定的项目（一键进入）")} className="max-h-52 divide-y divide-border/60 overflow-y-auto rounded-md border border-border bg-background/60">
                          {boundHubProjects.map(project => (
                            <div
                              key={project.project_dir}
                              role="listitem"
                              onClick={event => {
                                if (unavailable || (event.target as HTMLElement).closest("button")) return;
                                openProject(project.project_dir);
                              }}
                              className={cn(
                                "flex items-center justify-between gap-2.5 px-2.5 py-2 transition-colors hover:bg-muted/60",
                                !unavailable && "cursor-pointer"
                              )}
                            >
                              <button
                                type="button"
                                disabled={unavailable}
                                onClick={() => openProject(project.project_dir)}
                                className="min-w-0 flex-1 rounded-sm text-left focus-visible:outline-2 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-45"
                              >
                                <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                                  <span className="max-w-full truncate text-sm font-medium text-foreground" title={project.project_name}>
                                    {project.project_name}
                                  </span>
                                  <Badge variant="accent" className="max-w-36 shrink-0">
                                    <span className="truncate" title={project.main_rel || t("已绑定")}>{project.main_rel || t("已绑定")}</span>
                                  </Badge>
                                  {project.target_journal && (
                                    <Badge variant="default" className="max-w-24 shrink-0">
                                      <span className="truncate" title={project.target_journal}>{project.target_journal}</span>
                                    </Badge>
                                  )}
                                </div>
                                <p className="mt-0.5 truncate text-xs text-muted-foreground" title={project.project_dir}>
                                  {project.project_dir}
                                </p>
                              </button>
                              <Button
                                variant="brand"
                                size="sm"
                                className="h-7 shrink-0 px-2.5 text-xs"
                                disabled={unavailable}
                                onClick={() => openProject(project.project_dir)}
                              >
                                {t("进入")}
                              </Button>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                    {!!matchingProjects.length && <div className="space-y-2 border-t border-border pt-3">
                      <p className="text-xs font-medium">{t("当前工作区已关联项目")}</p>
                      <div className="max-h-56 divide-y divide-border overflow-auto">
                        {matchingProjects.map(project => (
                          <div key={project.project_dir} className="flex items-center justify-between gap-3 py-2">
                            <div className="min-w-0">
                              <div className="flex flex-wrap items-center gap-2">
                                <strong className="break-all text-foreground">{project.project_name}</strong>
                                <Badge variant="outline" className="max-w-full"><span className="truncate" title={project.main_rel}>{project.main_rel}</span></Badge>
                              </div>
                              <p className="truncate text-xs" title={project.project_dir}>{project.project_dir}</p>
                            </div>
                            <Button variant="outline" size="sm" disabled={unavailable}
                              onClick={() => openProject(project.project_dir, project.main_tex)}>{t("挂载")}</Button>
                          </div>
                        ))}
                      </div>
                    </div>}
                    {!workspaceDir && capabilities.message && <div className="text-center">
                      <Button size="sm" variant="ghost" disabled={unavailable}
                        onClick={() => send("请调用 open_latex_studio 并传入当前会话的 workspace_dir（不要跨项目传其他目录的 tex_path）：若该目录下已有 .latex-studio.json 则自动挂载，否则保持未关联状态。")}>
                        {t("检测当前对话所在工作区")}
                      </Button>
                    </div>}
                  </>}
                </CardContent>
              </Card>
            </div> : <div className="mx-auto flex w-max min-w-full flex-col items-center gap-4 p-4 pb-20">
            {(doc.page_sizes_bp ?? []).map((size, index) => {
              const target = index + 1;
              const width = zoom === null ? fitWidth : physicalPageWidth(size[0]) * zoom;
              const pageDistance = Math.abs(target - page);
              const currentAnchor = grounded?.page === target && grounded.document === doc.tex_path ? grounded : undefined;
              const pageRemarks = showRemarks ? renderedRemarks.filter(r => r.page === target) : [];
              const pageActiveRemark = activeRemark?.page === target ? activeRemark : undefined;
              const pageFigures = renderedFigures.filter(f => f.page === target);
              const pageSelectedFig = selectedFigure?.page === target ? selectedFigure : undefined;
              const pageInsert = insertPopup?.page === target ? insertPopup : undefined;
              const pageInPlace = inPlacePara?.page === target ? inPlacePara : undefined;
              const pageAnnotations = pending.flatMap((entry, index) =>
                entry.page === target && entry.build_id === doc.build_id
                  ? [{ entry, number: index + 1, instruction: queueEdits.current.get(entry.id)?.comment ?? annotationInstruction(entry) }]
                  : []);
              const frameKey = turboPageKey(doc.tex_path, target);
              const turboFrame = doc.doc_mode === "normal" ? turboFrames[frameKey] : undefined;
              return <PdfPageSurface key={`${doc.tex_path}:${target}`} build={doc.build_id!} page={target} fingerprint={doc.page_fps?.[index] ?? ""}
                size={size} width={width} fitWidth={fitWidth} epoch={epoch} viewport={viewport} scheduler={scheduler}
                turboFrame={turboFrame}
                words={state?.text_layer?.[index] ?? emptyWords} interactive={!working}
                inWindow={pageDistance <= 2} isCurrent={pageDistance === 0} pageDistance={pageDistance}
                matches={searchOverlays.get(target) ?? []}
                activeMatch={activeMatch?.page === target ? activeMatch.rects : undefined}
                annotations={pageAnnotations}
                onAnnotationClick={openQueuedAnnotation}
                onPaperClick={() => {
                  lookupSeq.current++;
                  setGrounded(undefined);
                  closePdfEditor();
                }}
                remarks={pageRemarks}
                activeRemarkId={pageActiveRemark?.id}
                figures={pageFigures}
                selectedFigureId={pageSelectedFig?.id}
                pendingResize={pendingFigureResize && pendingFigureResize.page === target
                  ? {
                    id: pendingFigureResize.id,
                    origBox: pendingFigureResize.origBox,
                    origRatio: pendingFigureResize.origRatio,
                    targetRatio: pendingFigureResize.targetRatio,
                    replacing: pendingFigureResize.replacing,
                  }
                  : undefined}
                onRenderedBuild={(renderedPage, renderedBuildId, renderedFp) => {
                  setPendingFigureResize(prev => {
                    if (!prev || prev.page !== renderedPage) return prev;
                    if (renderedBuildId !== prev.fromBuildId || renderedFp !== prev.fromPageFp) return undefined;
                    return prev;
                  });
                }}
                onClickProse={handleClickProse}
                onSelectFigure={fig => {
                  setCtxMenu(undefined);
                  setInsertPopup(undefined);
                  setActiveRemark(undefined);
                  if (fig) {
                    lookupSeq.current++;
                    setGrounded(undefined);
                    closePdfEditor();
                  }
                  setReplaceFigOpen(false);
                  setSelectedFigureId(fig?.id);
                }}
                onResizeFigure={(fig, nextRatio) => updateFigure(fig, { new_width_ratio: nextRatio })}
                onDraggingFigureChange={setDraggingFigure}
                onRemarkClick={remark => {
                  setCtxMenu(undefined);
                  setInsertPopup(undefined);
                  setGrounded(undefined);
                  setSelectedFigureId(undefined);
                  setActiveRemark(remark);
                  setRemarkDraft(remark.text);
                }}
                onContextMenu={openContextMenu}
                lang={lang}
                pulse={pulse?.page === target && pulse.build === doc.build_id ? pulse : undefined} onSelect={selectPdf}>
                {currentAnchor && (() => {
                  const { anchor, status, error, selection, annotating } = currentAnchor;
                  const targetSpan = anchor?.phrase_span ?? anchor?.edit_span;
                  const canEdit = !!((anchor?.direct_editable ?? anchor?.editable) && targetSpan);
                  const field = !!selection.semanticPoint && status === "ready" && canEdit;
                  const isMathEdit = field && !!anchor?.is_math;
                  const isCitationEdit = field && !!anchor?.is_citation;
                  const isCrossRefEdit = field && !!anchor?.is_cross_ref;
                  const fieldEditor = isMathEdit || isCitationEdit || isCrossRefEdit;
                  const isProseFormatPill = !annotating && !selection.box && !anchor?.semantic_kind && !fieldEditor && !!selection.text &&
                    (!selection.semanticPoint || status !== "resolving");
                  const compact = !annotating && !fieldEditor;
                  const annotate = <SendToAiButton lang={lang} disabled={working} onClick={() => annotateSelection(currentAnchor)} />;
                  const jumpToRefPage = (targetPage: number) => {
                    if (targetPage >= 1 && targetPage <= count) goTo(targetPage);
                  };
                  const highlightRects = selection.semanticPoint && status === "resolving" ? [] :
                    selection.rects?.length ? selection.rects : [selection.rect];
                  const [ax, ay, aw, ah] = selection.anchorRect ?? selection.rect;
                  return <>
                    {highlightRects.map((rect, ri) => <PdfSelectionHighlight key={ri} rect={rect} size={size}
                      kind={anchor?.semantic_kind} box={selection.box} />)}
                    <Popover open onOpenChange={open => { if (!open && !operation.current) { lookupSeq.current++; setGrounded(undefined); } }}>
                      <PopoverAnchor data-pdf-control className="pointer-events-none absolute"
                        style={{ left: `${ax / size[0] * 100}%`, top: `${ay / size[1] * 100}%`, width: `${aw / size[0] * 100}%`, height: `${ah / size[1] * 100}%` }} />
                      <PopoverContent
                        side={compact ? "top" : undefined}
                        align={compact ? "center" : "start"}
                        aria-label={isMathEdit ? t("公式编辑器", "Formula Editor") : isCitationEdit ? t("文献引用编辑器", "Citation Editor") :
                          isCrossRefEdit ? t("交叉引用编辑器", "Cross-Reference Editor") : isProseFormatPill ? t("文本样式", "Text formatting") : t("PDF 选区")}
                        onOpenAutoFocus={event => event.preventDefault()}
                        onCloseAutoFocus={compact ? event => event.preventDefault() : undefined}
                        onInteractOutside={isMathEdit ? keepFormulaPopover : undefined}
                        onEscapeKeyDown={isMathEdit ? handleFormulaEscape : undefined}
                        collisionPadding={24}
                        className={cn(
                          compact ? "w-auto rounded-lg p-1 shadow-lg"
                            : "max-h-[var(--radix-popover-content-available-height)] overflow-auto",
                          annotating ? "w-[min(21rem,calc(100vw-48px))] space-y-2.5"
                            : isMathEdit ? "flex w-[min(28rem,calc(100vw-48px))] flex-col overflow-hidden p-2"
                            : isCitationEdit ? "w-[min(23rem,calc(100vw-48px))] p-2.5"
                            : isCrossRefEdit ? "w-[min(25rem,calc(100vw-48px))] p-2.5" : undefined
                        )}>
                        {!annotating ? (
                          isMathEdit && anchor ? (
                            <VisualMathEditor
                              key={currentAnchor.id}
                              anchor={anchor}
                              lang={lang}
                              footer={annotate}
                              disabled={working}
                              onSave={next => saveDirectEdit(currentAnchor, next)}
                            />
                          ) : isCitationEdit && anchor ? (
                            <CitationEditor
                              key={currentAnchor.id}
                              anchor={anchor}
                              disabled={working}
                              onSave={next => saveDirectEdit(currentAnchor, next)}
                            />
                          ) : isCrossRefEdit && anchor ? (
                            <CrossRefEditor
                              key={currentAnchor.id}
                              anchor={anchor}
                              disabled={working}
                              onSave={({ replacement, overrideSpan, overrideOriginal }) =>
                                saveDirectEdit(currentAnchor, replacement, overrideSpan, overrideOriginal)}
                              onJumpPage={jumpToRefPage}
                            />
                          ) : isProseFormatPill ? (
                            <ProseFormatPill
                              key={currentAnchor.id}
                              anchor={canEdit ? anchor : undefined}
                              disabled={working}
                              lang={lang}
                              onSave={({ replacement, overrideSpan, overrideOriginal }) =>
                                saveDirectEdit(currentAnchor, replacement, overrideSpan, overrideOriginal)}
                              onHeading={level => changeHeading(currentAnchor, level)}
                              onAnnotate={() => annotateSelection(currentAnchor)}
                              onTypeReplace={char => {
                                void (async () => {
                                  const editAnchor = anchor ?? await pendingLookup.current;
                                  if (editAnchor && lookupSeq.current === currentAnchor.id && !operation.current) {
                                    typeReplaceFromSelection({ ...currentAnchor, anchor: editAnchor }, char);
                                  }
                                })();
                              }}
                              onDismiss={() => {
                                lookupSeq.current++;
                                prefetchedParaRef.current = null;
                                setGrounded(undefined);
                              }}
                            />
                          ) : selection.box || anchor?.semantic_kind ? annotate : (
                            <p className="px-1.5 py-1 text-xs text-muted-foreground" title={error}>
                              {status === "resolving" ? t("正在定位…") : t("未定位到对应源码")}
                            </p>
                          )
                        ) : <>

                        {anchor?.crop_data_uri && <img src={anchor.crop_data_uri} alt="PDF preview" className="max-h-24 max-w-full rounded border border-border object-contain" />}
                        {status === "resolving" && <p className="text-xs text-muted-foreground">{t("正在匹配对应 TeX 源码…")}</p>}
                        {status === "error" && <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                          <span title={error}>{t("未匹配到精确源码句（仍可直接按选文改稿）")}</span>
                          <Button size="sm" variant="ghost" className="h-6 px-2 text-xs" onClick={() => {
                            if (!doc?.build_id) return;
                            const reqId = ++lookupSeq.current;
                            setGrounded(prev => prev ? { ...prev, id: reqId, status: "resolving", error: undefined } : prev);
                            void lookupAnchor(reqId, doc.build_id, currentAnchor.document, target, selection);
                          }}>{t("重试")}</Button>
                        </div>}
                        {anchor?.tex_snippet ? <details className="text-xs" open={selection.box || undefined}>
                          <summary className="cursor-pointer rounded text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring">
                            {lang === "en"
                              ? `View TeX source (${filename(anchor.file)})${state?.stale_source ? " · modified" : ""}`
                              : `查看对应 TeX 源码（${filename(anchor.file)}）${state?.stale_source ? " · 源码已改动" : ""}`}
                          </summary>
                          <pre className="mt-1.5 max-h-32 overflow-auto rounded bg-muted p-2 text-foreground whitespace-pre-wrap">{anchor.tex_snippet}</pre>
                        </details> : (selection.text && <p className="line-clamp-2 rounded bg-muted px-2 py-1.5 text-xs text-muted-foreground">{selection.text}</p>)}
                        <div className="relative">
                          <Textarea
                            autoFocus
                            id="annotation"
                            aria-label={t("修改要求", "Revision instruction")}
                            value={comment}
                            onChange={event => setComment(event.target.value)}
                            onCompositionStart={() => setComposing(true)}
                            onCompositionEnd={() => setComposing(false)}
                            onKeyDown={event => {
                              if ((event.ctrlKey || event.metaKey) && event.key === "Enter" && capabilities.message && comment.trim() && !working) {
                                event.preventDefault();
                                void (async () => {
                                  const { markdown } = await resolveCurrentPayload(currentAnchor, comment.trim());
                                  send(`请根据以下批注修改 LaTeX 源码。\n\n${markdown}`);
                                })();
                              }
                            }}
                            placeholder={t("直接输入修改意见，或点击下方快捷词…")}
                            className={!comment && !composing ? "min-h-24 pb-11" : "min-h-22"}
                          />
                          {!comment && !composing && (
                            <div className="pointer-events-auto absolute right-2 bottom-1.5 left-2 flex flex-wrap items-center gap-1">
                              {presets.map(preset => (
                                <button
                                  key={preset}
                                  type="button"
                                  disabled={preset === presets[3] && (superpowersDisabled || (!selection.text && !anchor?.tex_snippet && status !== "resolving"))}
                                  onMouseDown={event => event.preventDefault()}
                                  onClick={() => {
                                    if (preset === presets[3]) {
                                      prepareSuperpower("citation_claim", {}, currentAnchor);
                                      return;
                                    }
                                    setComment(t(preset));
                                    document.getElementById("annotation")?.focus();
                                  }}
                                  className="cursor-pointer rounded bg-muted/75 px-1.5 py-0.5 text-[11px] text-muted-foreground/85 transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
                                >
                                  {t(preset)}
                                </button>
                              ))}
                            </div>
                          )}
                        </div>
                        <Separator />
                        <div className="flex flex-wrap items-center gap-1.5">
                          {capabilities.message && <Button variant="brand" size="sm" disabled={working || !comment.trim()} onClick={() => void (async () => {
                            const { markdown } = await resolveCurrentPayload(currentAnchor, comment.trim());
                            send(`请根据以下批注修改 LaTeX 源码。\n\n${markdown}`);
                          })()}>{t("直发 Agent")}</Button>}
                          <Button size="sm" variant={capabilities.message ? "outline" : "default"} disabled={working || !comment.trim()}
                            onClick={event => enqueueSelection(currentAnchor, event.currentTarget.getBoundingClientRect())}>{t("加入批注")}</Button>
                          {capabilities.context && <Button size="sm" variant="ghost" className="ml-auto text-xs text-muted-foreground hover:text-foreground" disabled={working} onClick={() => void (async () => {
                            const { markdown } = await resolveCurrentPayload(currentAnchor, comment.trim());
                            send(markdown, true);
                          })()}>{t("引用到聊天框")}</Button>}
                        </div>
                        </>}
                        {!annotating && fieldEditor && !isMathEdit && <div className="mt-1 flex justify-end">{annotate}</div>}
                      </PopoverContent>
                    </Popover>
                  </>;
                })()}
                {pageActiveRemark && (() => {
                  const [x0, y0, x1, y1] = pageActiveRemark.union_box_bp;
                  return (
                    <Popover open onOpenChange={open => { if (!open && !operation.current) setActiveRemark(undefined); }}>
                      <PopoverAnchor data-pdf-control="" className="pointer-events-none absolute"
                        style={{ left: `${x0 / size[0] * 100}%`, top: `${y0 / size[1] * 100}%`, width: `${Math.max(8, x1 - x0) / size[0] * 100}%`, height: `${Math.max(8, y1 - y0) / size[1] * 100}%` }} />
                      <PopoverContent align="start" aria-label={t("文内备注")} className="w-80 space-y-2.5 p-3 text-xs">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-medium text-violet-700 dark:text-violet-300">{t("文内备注")}</span>
                          <Button size="icon" variant="ghost" className="size-6" aria-label={t("关闭查找", "Close")} onClick={() => setActiveRemark(undefined)}><X className="size-3.5" /></Button>
                        </div>
                        <Textarea
                          value={remarkDraft}
                          onChange={e => setRemarkDraft(e.target.value)}
                          placeholder={t("输入备注内容…")}
                          className="min-h-20 text-xs"
                          disabled={working}
                        />
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Button variant="brand" size="sm" disabled={working || !remarkDraft.trim()} onClick={saveRemarkEdit}>{t("保存")}</Button>
                          <Button variant="danger" size="sm" disabled={working} onClick={deleteActiveRemark}>{t("删除")}</Button>
                          {capabilities.message && (
                            <Button
                              variant="outline"
                              size="sm"
                              className="ml-auto"
                              disabled={working}
                              onClick={() => {
                                const r = pageActiveRemark;
                                const content = remarkDraft.trim() || r.text;
                                setActiveRemark(undefined);
                                send(`请落实以下文内备注要求，修改对应段落并在完成后移除该备注注释：\n- 文件：\`${r.file}\` 第 ${r.line} 行\n- 备注内容：${content}`);
                              }}
                            >
                              {t("交由 Agent 落实")}
                            </Button>
                          )}
                        </div>
                      </PopoverContent>
                    </Popover>
                  );
                })()}
                {pageInsert && (
                  <Popover open onOpenChange={open => { if (!open && !operation.current) setInsertPopup(undefined); }}>
                    <PopoverAnchor data-pdf-control="" className="pointer-events-none absolute"
                      style={{ left: `${pageInsert.x_bp / size[0] * 100}%`, top: `${pageInsert.y_bp / size[1] * 100}%`, width: 2, height: 2 }} />
                    <PopoverContent align="start" aria-label={t("确认插入")} collisionPadding={24}
                      onOpenAutoFocus={pageInsert.kind === "formula" ? event => event.preventDefault() : undefined}
                      onInteractOutside={pageInsert.kind === "formula" ? keepFormulaPopover : undefined}
                      onEscapeKeyDown={pageInsert.kind === "formula" ? handleFormulaEscape : undefined}
                      className={cn("w-[min(25rem,calc(100vw-48px))] max-h-[var(--radix-popover-content-available-height)] p-3 text-xs",
                        pageInsert.kind === "formula" ? "flex flex-col gap-2 overflow-hidden" : "space-y-2.5 overflow-auto")}>
                      <div className="flex shrink-0 items-center justify-between gap-2">
                        <span className="truncate font-medium text-foreground">
                          {pageInsert.kind === "cite" ? t("插入引文")
                            : pageInsert.kind === "ref" ? t("插入交叉引用")
                              : pageInsert.kind === "formula" ? t("插入公式")
                                : pageInsert.kind === "figure" ? t("插入独立图像")
                                  : t("添加文内备注")}
                        </span>
                        {pageInsert.kind === "formula" && (
                          <div className="inline-flex h-7 items-center gap-0.5 rounded-md border border-border bg-muted p-0.5 text-[11px]">
                            <button
                              type="button"
                              onClick={() => setFormulaDisplay(false)}
                              className={cn(
                                "h-6 cursor-pointer rounded px-2 font-medium transition-colors",
                                !formulaDisplay ? "bg-card text-brand shadow-xs ring-1 ring-brand/30" : "text-muted-foreground hover:text-foreground"
                              )}
                            >
                              {t("行内")}
                            </button>
                            <button
                              type="button"
                              onClick={() => setFormulaDisplay(true)}
                              className={cn(
                                "h-6 cursor-pointer rounded px-2 font-medium transition-colors",
                                formulaDisplay ? "bg-card text-brand shadow-xs ring-1 ring-brand/30" : "text-muted-foreground hover:text-foreground"
                              )}
                            >
                              {t("独立")}
                            </button>
                          </div>
                        )}
                      </div>
                      {pageInsert.kind === "cite" && (
                        <CitationEditor
                          anchor={makeSyntheticAnchor(pageInsert.anchor, "cite")}
                          disabled={working}
                          onSave={tex => submitInsert("cite", { tex })}
                        />
                      )}
                      {pageInsert.kind === "ref" && (
                        <CrossRefEditor
                          anchor={makeSyntheticAnchor(pageInsert.anchor, "ref")}
                          disabled={working}
                          onSave={({ replacement }) => submitInsert("ref", { tex: replacement })}
                          onJumpPage={p => { if (p >= 1 && p <= count) goTo(p); }}
                        />
                      )}
                      {pageInsert.kind === "formula" && (
                        <VisualMathEditor
                          anchor={makeSyntheticAnchor(pageInsert.anchor, "inline_math")}
                          lang={lang}
                          insertDisplay={formulaDisplay}
                          disabled={working}
                          onSave={(latex, display) => display ? submitInsert("display_math", display) : submitInsert("inline_math", { latex })}
                        />
                      )}
                      {pageInsert.kind === "figure" && (
                        <form className="space-y-2.5" onSubmit={e => {
                          e.preventDefault();
                          if (insertFigPath) submitInsert("figure", {
                            path: insertFigPath,
                            width: insertFigWidth,
                            caption: insertFigCaption.trim(),
                            label: insertFigLabel.trim(),
                          });
                        }}>
                          <div className="flex items-center gap-1.5">
                            <select
                              aria-label={t("选择图像文件", "Choose figure file")}
                              value={insertFigPath}
                              disabled={working || importingFig}
                              onChange={e => {
                                const next = e.target.value;
                                const prevAuto = insertFigPath ? autoFigLabel(insertFigPath) : "fig:";
                                setInsertFigPath(next);
                                if (!insertFigLabel || insertFigLabel === "fig:" || insertFigLabel === prevAuto) {
                                  setInsertFigLabel(next ? autoFigLabel(next) : "fig:");
                                }
                              }}
                              className="h-8 min-w-0 flex-1 rounded-md border border-input bg-card px-2 text-xs text-foreground focus-visible:outline-2 focus-visible:outline-ring"
                            >
                              {!(pageInsert.anchor.available_figures?.length) && <option value="">{t("暂无项目图像，请从电脑导入")}</option>}
                              {(pageInsert.anchor.available_figures ?? []).map(fig => <option key={fig} value={fig}>{fig}</option>)}
                            </select>
                            <Button type="button" variant="outline" size="sm" className="h-8 shrink-0" disabled={working || importingFig} onClick={() => void importFigureFromDisk()}>
                              {importingFig ? t("导入中…") : t("从电脑导入…")}
                            </Button>
                          </div>
                          <div className="flex items-center gap-1.5">
                            <span className="shrink-0 text-[11px] text-muted-foreground">{t("宽度")}</span>
                            {(["0.5\\textwidth", "0.8\\textwidth", "\\textwidth"] as const).map(w => (
                              <button
                                key={w}
                                type="button"
                                onClick={() => setInsertFigWidth(w)}
                                className={cn(
                                  "cursor-pointer rounded border px-1.5 py-0.5 font-mono text-[11px] transition-colors",
                                  insertFigWidth === w
                                    ? "border-brand bg-brand-soft text-brand"
                                    : "border-border bg-muted/40 text-muted-foreground hover:text-foreground"
                                )}
                              >
                                {w}
                              </button>
                            ))}
                          </div>
                          <Input aria-label={t("图注（可选）")} className="h-8 text-xs" placeholder={t("图注（可选）")} value={insertFigCaption} onChange={e => setInsertFigCaption(e.target.value)} disabled={working} />
                          <Input aria-label={t("标签 (fig:...)")} className="h-8 font-mono text-xs" placeholder={t("标签 (fig:...)")} value={insertFigLabel} onChange={e => setInsertFigLabel(e.target.value)} disabled={working} />
                          <div className="flex justify-end">
                            <Button type="submit" variant="brand" size="sm" disabled={working || !insertFigPath}>{t("确认插入")}</Button>
                          </div>
                        </form>
                      )}
                      {pageInsert.kind === "remark" && (
                        <form className="space-y-2" onSubmit={e => {
                          e.preventDefault();
                          if (insertRemarkText.trim()) submitInsert("remark", { text: insertRemarkText.trim() }, true);
                        }}>
                          <Textarea
                            aria-label={t("备注")}
                            value={insertRemarkText}
                            onChange={e => setInsertRemarkText(e.target.value)}
                            placeholder={t("输入备注内容（将立即在正文中以紫色高亮显示）…")}
                            className="min-h-20 text-xs"
                            disabled={working}
                          />
                          <div className="flex justify-end">
                            <Button type="submit" variant="brand" size="sm" disabled={working || !insertRemarkText.trim()}>{t("添加备注")}</Button>
                          </div>
                        </form>
                      )}
                    </PopoverContent>
                  </Popover>
                )}
                {pageSelectedFig && !draggingFigure && pendingFigureResize?.id !== pageSelectedFig.id && (() => {
                  const [x0, , x1, y1] = pageSelectedFig.box_bp;
                  const cxPct = ((x0 + x1) / 2 / size[0]) * 100;
                  const topPct = Math.min(96, (y1 / size[1]) * 100);
                  return (
                    <div
                      data-pdf-control=""
                      onPointerDown={e => e.stopPropagation()}
                      style={{ left: `${cxPct}%`, top: `calc(${topPct}% + 6px)` }}
                      className="ui-pop-in absolute z-20 flex -translate-x-1/2 items-center gap-0.5 rounded-lg border border-border bg-popover/96 p-1 text-xs shadow-lg backdrop-blur-md"
                    >
                      {([0.5, 0.75, 1.0] as const).map(ratio => {
                        const isCur = Math.abs(pageSelectedFig.current_ratio - ratio) < 0.02;
                        return (
                          <button
                            key={ratio}
                            type="button"
                            disabled={working}
                            onClick={() => updateFigure(pageSelectedFig, { new_width_ratio: ratio })}
                            className={cn(
                              "h-6 cursor-pointer rounded px-2 text-xs tabular-nums transition-colors disabled:pointer-events-none disabled:opacity-45",
                              isCur ? "bg-brand-soft font-medium text-brand" : "text-muted-foreground hover:bg-accent hover:text-foreground"
                            )}
                          >
                            {Math.round(ratio * 100)}%
                          </button>
                        );
                      })}
                      <Separator orientation="vertical" className="mx-0.5 h-4" />
                      <Popover open={replaceFigOpen} onOpenChange={handleReplaceFigOpenChange}>
                        <PopoverTrigger asChild>
                          <button
                            type="button"
                            disabled={working}
                            className="h-6 cursor-pointer rounded px-2 text-xs font-medium whitespace-nowrap text-foreground transition-colors hover:bg-accent disabled:pointer-events-none disabled:opacity-45"
                          >
                            {t("替换图片")}
                          </button>
                        </PopoverTrigger>
                        <PopoverContent side="bottom" align="center" className="w-64 space-y-2 p-2.5 text-xs">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-medium text-foreground">{t("替换图像")}</span>
                            <Button type="button" size="sm" variant="outline" className="h-6 px-2 text-[11px]" disabled={working || importingFig}
                              onClick={() => void importAndReplaceFigure(pageSelectedFig)}>
                              {importingFig ? t("导入中…") : t("从电脑导入…")}
                            </Button>
                          </div>
                          {loadingReplaceFigs ? (
                            <p className="py-2 text-center text-[11px] text-muted-foreground">{t("正在读取项目图像…")}</p>
                          ) : replaceFigures.length === 0 ? (
                            <p className="py-2 text-center text-[11px] text-muted-foreground">{t("项目内暂无可选图像，请从电脑导入。")}</p>
                          ) : (
                            <div className="max-h-44 space-y-0.5 overflow-y-auto">
                              {replaceFigures.map(figPath => {
                                const isSame = figPath === pageSelectedFig.path;
                                return (
                                  <button
                                    key={figPath}
                                    type="button"
                                    disabled={working || isSame}
                                    onClick={() => updateFigure(pageSelectedFig, { new_path: figPath })}
                                    className={cn(
                                      "flex w-full cursor-pointer items-center justify-between gap-2 rounded px-2 py-1 text-left font-mono text-[11px] transition-colors",
                                      isSame ? "bg-brand-soft text-brand" : "text-foreground hover:bg-accent"
                                    )}
                                  >
                                    <span className="truncate" title={figPath}>{figPath}</span>
                                    {isSame && <Check className="size-3 shrink-0" />}
                                  </button>
                                );
                              })}
                            </div>
                          )}
                        </PopoverContent>
                      </Popover>
                    </div>
                  );
                })()}
                {pageInPlace && (
                  <InstantProseEditor
                    key={pageInPlace.id}
                    anchor={pageInPlace.anchor}
                    controls={proseEditor}
                    pageSize={size}
                    pageWidthPx={width}
                    deactivated={pageInPlace.deactivated}
                    turboCaret={pageInPlace.turboCaret}
                    turboPainted={pageInPlace.turboPainted}
                    turboGeometry={pageInPlace.turboGeometry}
                    onStageAEdit={(action, caret) => editStageA(pageInPlace.id, action, caret)}
                    onStageASettle={() => settleStageA(pageInPlace.id)}
                    onStageAMove={caret => {
                      const draft = turboDraft.current;
                      if (draft?.id === pageInPlace.id) moveStageA(draft, caret);
                    }}
                    onClose={() => {
                      if (turboDraft.current?.id === pageInPlace.id) leaveTurboDraft();
                      setInPlacePara(undefined);
                    }}
                    onContextMenu={(e, caretBp) => {
                      e.preventDefault();
                      e.stopPropagation();
                      openContextMenu({
                        page: target,
                        x_bp: caretBp?.x_bp ?? pageInPlace.x_bp,
                        y_bp: caretBp?.y_bp ?? pageInPlace.y_bp,
                        clientX: e.clientX,
                        clientY: e.clientY,
                      });
                    }}
                  />
                )}
              </PdfPageSurface>;
            })}
          </div>}
            {plainProse && plainProse.document === doc?.tex_path &&
              createPortal(
                <ViewportSafe key={plainProse.id} position={plainProse} role="dialog" aria-label={t("原文窗口")}
                  style={{ left: plainProse.x, top: plainProse.y }}
                  className="fixed z-50 w-[min(680px,calc(100vw-48px))] max-h-[calc(100vh-48px)] overflow-auto rounded-lg border bg-popover p-3 text-foreground shadow-lg"
                  onKeyDown={event => {
                    if (event.key === "Escape" && !event.nativeEvent.isComposing && !working) {
                      event.stopPropagation();
                      setPlainProse(undefined);
                    }
                  }}>
                  <SourceEditor tex={plainProse.anchor.tex_snippet} lang={lang} working={working}
                    onCancel={() => setPlainProse(undefined)} onConfirm={commitPlainProse} />
                </ViewportSafe>, document.body)}
          </main>
          {(count > 0 || !!doc) && (
            <div className="pointer-events-none absolute inset-x-4 bottom-4 z-20 grid grid-cols-[1fr_auto_1fr] items-center gap-2 min-[640px]:inset-x-6 min-[640px]:bottom-5">
              {doc ? (
                <div className="pointer-events-auto flex items-center gap-2 justify-self-start">
                  <Popover open={superpowersOpen} onOpenChange={open => {
                    if (open) setTargetJournal(doc.target_journal ?? "");
                    setSuperpowersOpen(open);
                  }}>
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <span className="inline-flex">
                          <PopoverTrigger asChild>
                            <button
                              type="button"
                              aria-label="Superpowers"
                              aria-pressed={superpowersOpen}
                              disabled={superpowersDisabled}
                              className={cn("inline-flex size-9 cursor-pointer items-center justify-center rounded-full bg-gradient-to-br from-emerald-400 via-teal-400 to-cyan-400 text-zinc-950 shadow-lg shadow-emerald-500/25 transition-all duration-150 hover:scale-105 hover:brightness-105 active:scale-95 focus-visible:outline-2 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-45",
                                superpowersOpen ? "ring-2 ring-brand" : "ring-1 ring-emerald-200/70")}
                            >
                              <Atom className="size-4.5" strokeWidth={2} />
                            </button>
                          </PopoverTrigger>
                        </span>
                      </TooltipTrigger>
                      <TooltipContent side="top">Superpowers</TooltipContent>
                    </Tooltip>
                    <PopoverContent side="top" align="start" className="w-[min(21rem,calc(100vw-48px))] space-y-3 p-3 text-xs">
                      <div className="flex items-center justify-between">
                        {superpowerTip("checkup_all", <h2 className="w-fit cursor-default font-medium">{t("深度体检")}</h2>)}
                        {superpowerTip("checkup_all", (
                          <Button variant="brand" size="sm" disabled={superpowersDisabled} onClick={() => prepareSuperpower("checkup_all")}>{t("一键全检")}</Button>
                        ))}
                      </div>
                      <div className="grid grid-cols-2 gap-1.5">
                        {checkups.map(([label, mode]) => (
                          <Tooltip key={mode}>
                            <TooltipTrigger asChild>
                              <Button
                                variant="outline"
                                size="sm"
                                className="w-full justify-center text-xs"
                                disabled={superpowersDisabled}
                                onClick={() => prepareSuperpower(mode)}
                              >
                                {t(label)}
                              </Button>
                            </TooltipTrigger>
                            <TooltipContent side="top" className="max-w-60 text-xs leading-relaxed">
                              {lang === "en" ? (SUPERPOWER_DESC_EN[mode] ?? superpowerInfos[mode].desc) : superpowerInfos[mode].desc}
                            </TooltipContent>
                          </Tooltip>
                        ))}
                      </div>
                      <Separator />
                      <div className="space-y-2">
                        {superpowerTip("gatekeeper", <h2 className="w-fit cursor-default font-medium">{t("投稿门禁")}</h2>)}
                        <div className="flex items-center gap-2">
                          <Label htmlFor="target-journal" className="shrink-0 text-xs">{t("目标期刊")}</Label>
                          <Input id="target-journal" className="h-8 min-w-0 flex-1 text-xs" placeholder={t("如 JFM Rapids、PRL、Nature（可留空）")}
                            value={targetJournal} maxLength={200} onChange={event => setTargetJournal(event.target.value)} disabled={superpowersDisabled} />
                        </div>
                        {superpowerTip("gatekeeper", (
                          <Button size="sm" variant="brand" className="w-full" disabled={superpowersDisabled}
                            onClick={() => prepareSuperpower("gatekeeper", { target_journal: targetJournal })}>{t("运行投稿前门禁核查")}</Button>
                        ))}
                      </div>
                      <Separator />
                      <div className="space-y-2">
                        {superpowerTip("citation_claim", <h2 className="w-fit cursor-default font-medium">{t("引文检索与核验")}</h2>)}
                        <form className="flex gap-1.5" onSubmit={event => {
                          event.preventDefault();
                          if (claim.trim()) prepareSuperpower("citation_claim", { claim_text: claim.trim() });
                        }}>
                          <Input className="h-8 min-w-0 text-xs" aria-label={t("引文检索与核验")} placeholder={t("输入科学论断，检索支撑与反驳论文…")}
                            value={claim} maxLength={6000} onChange={event => setClaim(event.target.value)} disabled={superpowersDisabled} />
                          <Button size="sm" type="submit" disabled={superpowersDisabled || !claim.trim()}>{t("检索")}</Button>
                        </form>
                        <div className="grid grid-cols-2 gap-1.5">
                          {superpowerTip("citation_placeholders", (
                            <Button
                              variant="outline"
                              size="sm"
                              className="w-full justify-center text-xs"
                              disabled={superpowersDisabled}
                              onClick={() => prepareSuperpower("citation_audit", { audit_scope: "placeholders" })}
                            >
                              {t("核验待填处引文")}
                            </Button>
                          ))}
                          {superpowerTip("citation_full", (
                            <Button
                              variant="outline"
                              size="sm"
                              className="w-full justify-center text-xs"
                              disabled={superpowersDisabled}
                              onClick={() => prepareSuperpower("citation_audit", { audit_scope: "full" })}
                            >
                              {t("全文引文核验")}
                            </Button>
                          ))}
                        </div>
                      </div>
                    </PopoverContent>
                  </Popover>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button ref={agentTray} type="button" data-agent-tray-btn="" aria-expanded={agentQueueOpen}
                        aria-controls="agent-queue" aria-label={t("待发送给 Agent（{count} 条）").replace("{count}", String(pending.length))}
                        onClick={() => setAgentQueueOpen(open => !open)}
                        data-held={pending.length > 0 ? "" : undefined}
                        className={cn("agent-jar relative inline-flex size-9 shrink-0 cursor-pointer items-center justify-center rounded-full border border-white/18 bg-zinc-950/80 text-white shadow-lg backdrop-blur-md hover:bg-zinc-900/80 focus-visible:outline-2 focus-visible:outline-ring",
                          agentQueueOpen && "border-brand/60 ring-1 ring-brand/30")}>
                        <span aria-hidden="true" className="agent-jar-glass pointer-events-none absolute inset-0 overflow-hidden rounded-full">
                          {Array.from({ length: Math.min(pending.length, 8) }, (_, i) => (
                            <span key={i} data-jar-firefly="" className="agent-jar-firefly"
                              style={{ left: `${[24, 70, 34, 68, 52, 26, 74, 46][i]}%`, top: `${[30, 28, 70, 68, 22, 56, 52, 76][i]}%`,
                                ["--ff" as string]: FIREFLY_COLORS[i % FIREFLY_COLORS.length],
                                ["--drift-dur" as string]: ["4.3s", "5.7s", "6.9s", "5.3s", "6.1s", "4.9s", "7.3s", "5.9s"][i],
                                ["--depth-dur" as string]: ["5.7s", "4.3s", "7.3s", "6.7s", "5.1s", "7.9s", "4.7s", "6.3s"][i],
                                animationDelay: `${-i * 1.3}s, ${-i * 1.9}s, 0s`,
                                ["--dx" as string]: `${[6, -6, 5, -5, -5, 6, -6, 4][i]}px`, ["--dy" as string]: `${[-5, 6, -5, 5, 6, -4, -5, -6][i]}px` }} />
                          ))}
                        </span>
                        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinejoin="round" aria-hidden="true" className="relative z-10 size-[17px]">
                          <path d="M12 2.5C12.55 8.1 15.9 11.45 21.5 12C15.9 12.55 12.55 15.9 12 21.5C11.45 15.9 8.1 12.55 2.5 12C8.1 11.45 11.45 8.1 12 2.5Z" />
                        </svg>                        {pending.length > 0 && <span data-agent-tray-badge="" aria-hidden="true"
                          className="absolute -top-0.5 -right-1.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-brand px-1 text-[10px] font-semibold tabular-nums text-brand-foreground shadow-xs">
                          {pending.length > 99 ? "99+" : pending.length}
                        </span>}
                      </button>
                    </TooltipTrigger>
                    <TooltipContent side="top">{t("待发送给 Agent（{count} 条）").replace("{count}", String(pending.length))}</TooltipContent>
                  </Tooltip>
                </div>
              ) : <div />}
              {count > 0 ? (
                <div role="toolbar" aria-label={t("PDF 导航与缩放", "PDF Navigation & Zoom")} className="pointer-events-auto flex max-w-full items-center gap-0.5 justify-self-center rounded-full border border-border/85 bg-card/90 px-1.5 py-1 shadow-lg backdrop-blur-md min-[480px]:px-2">
                  {icon(t("上一页"), <ChevronLeft />, () => goTo(Math.max(1, page - 1)), page <= 1, undefined, true)}
                  <form className="flex items-center gap-1 px-0.5 text-xs tabular-nums text-muted-foreground" onSubmit={event => {
                    event.preventDefault();
                    const next = Number(pageInput);
                    if (count && Number.isInteger(next)) {
                      const target = Math.min(count, Math.max(1, next));
                      setPageInput(String(target));
                      goTo(target);
                    } else setPageInput(String(page));
                  }}>
                    <Input className="h-6 w-9 rounded-md px-1 text-center text-xs min-[480px]:w-10" aria-label={t("页码", "Page")} inputMode="numeric" value={count ? pageInput : ""} disabled={!count} onChange={event => setPageInput(event.target.value)} onBlur={() => setPageInput(String(page))} />
                    <span className="whitespace-nowrap">/ {count}</span>
                  </form>
                  {icon(t("下一页"), <ChevronRight />, () => goTo(Math.min(count, page + 1)), page >= count, undefined, true)}
                  <div className="hidden items-center gap-0.5 @[480px]:flex">
                    <Separator orientation="vertical" className="mx-1 h-4" />
                    {icon(t("适应宽度"), <Maximize />, () => changeZoom(() => null), false, zoom === null, true)}
                    {icon(t("缩小"), <Minus />, () => changeZoom(scale => scale - ZOOM_STEP), zoom === MIN_ZOOM, undefined, true)}
                    <span className="min-w-10 text-center text-xs tabular-nums text-foreground">{zoomPercent}%</span>
                    {icon(t("放大"), <Plus />, () => changeZoom(scale => scale + ZOOM_STEP), zoom === MAX_ZOOM, undefined, true)}
                  </div>
                </div>
              ) : <div />}
              <div
                className="group pointer-events-auto relative justify-self-end"
                onMouseLeave={() => setDockOpen(false)}
              >
                <div
                  className={cn(
                    "absolute right-0 bottom-full flex flex-col items-center gap-1.5 pb-2 transition-all duration-150 ease-out",
                    dockOpen
                      ? "pointer-events-auto translate-y-0 opacity-100"
                      : "pointer-events-none translate-y-1.5 opacity-0 group-hover:pointer-events-auto group-hover:translate-y-0 group-hover:opacity-100 group-focus-within:pointer-events-auto group-focus-within:translate-y-0 group-focus-within:opacity-100"
                  )}
                >
                  {([
                    ["annotations", "批注", MessageSquare, pending.length, false],
                    ["diagnostics", "诊断", Activity, actionableDiagCount, (diagnostics?.error_count ?? 0) > 0],
                    ["outline", "大纲", ListTree, 0, false],
                    ["history", "版本", History, 0, false],
                  ] as const).map(([key, label, Icon, badgeCount, hasErr]) => {
                    const active = drawer && tab === key;
                    return (
                      <Tooltip key={key}>
                        <TooltipTrigger asChild>
                          <button
                            type="button"
                            aria-label={t(label)}
                            aria-pressed={active}
                            onClick={() => {
                              setTab(key);
                              setDrawer(true);
                              setDockOpen(false);
                            }}
                            className={cn(
                              "relative inline-flex h-9 w-9 cursor-pointer items-center justify-center rounded-full border bg-popover/95 shadow-md backdrop-blur-md transition-all duration-150 hover:scale-105 hover:bg-accent active:scale-95 focus-visible:outline-2 focus-visible:outline-ring",
                              active
                                ? "border-brand/50 text-brand ring-1 ring-brand/25"
                                : hasErr
                                  ? "border-destructive/50 text-destructive"
                                  : "border-border text-foreground"
                            )}
                          >
                            <Icon className="h-4 w-4 shrink-0" strokeWidth={1.75} />
                            {badgeCount > 0 && (
                              <span className={cn(
                                "absolute -top-1 -right-1 flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-[10px] font-semibold tabular-nums shadow-xs",
                                hasErr
                                  ? "bg-destructive text-white"
                                  : "bg-brand text-brand-foreground"
                              )}>
                                {badgeCount > 99 ? "99+" : badgeCount}
                              </span>
                            )}
                          </button>
                        </TooltipTrigger>
                        <TooltipContent side="left">{t(label)}</TooltipContent>
                      </Tooltip>
                    );
                  })}
                </div>
                <button
                  type="button"
                  aria-label={t("文档面板（批注、诊断、大纲、版本）", "Document Panels (Annotations, Diagnostics, Outline, Versions)")}
                  aria-expanded={dockOpen}
                  onClick={() => setDockOpen(v => !v)}
                  className={cn(
                    "relative inline-flex size-9 cursor-pointer items-center justify-center rounded-full border border-border bg-card/95 text-foreground shadow-lg backdrop-blur-md transition-all duration-150 hover:scale-105 hover:bg-accent active:scale-95 focus-visible:outline-2 focus-visible:outline-ring",
                    (dockOpen || drawer) && "border-brand/50 ring-1 ring-brand/25"
                  )}
                >
                  <Layers className="size-4" strokeWidth={1.75} />
                  {totalDockBadge > 0 && (
                    <span className={cn(
                      "absolute -top-1 -right-1 flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-[10px] font-semibold tabular-nums shadow-xs",
                      (diagnostics?.error_count ?? 0) > 0
                        ? "bg-destructive text-white"
                        : "bg-brand text-brand-foreground"
                    )}>
                      {totalDockBadge > 99 ? "99+" : totalDockBadge}
                    </span>
                  )}
                </button>
              </div>
            </div>
          )}
        </div>
        {drawer && <>
          <ResizableHandle
            orientation={isSideLayout ? "vertical" : "horizontal"}
            value={isSideLayout ? effectiveDrawerWidth : effectiveDrawerHeight}
            min={isSideLayout ? 200 : 130}
            max={isSideLayout ? maxDrawerWidth : maxDrawerHeight}
            defaultValue={isSideLayout ? 336 : 260}
            onChange={isSideLayout ? setDrawerWidth : setDrawerHeight}
            label={isSideLayout ? t("调整详情栏宽度（双击重置）", "Resize panel width (double-click to reset)") : t("调整详情栏高度（双击重置）", "Resize panel height (double-click to reset)")}
          />
          <aside
            aria-label={t("文档详情", "Document Details")}
            style={isSideLayout ? { width: effectiveDrawerWidth } : { height: effectiveDrawerHeight }}
            className="flex shrink-0 flex-col overflow-hidden bg-card"
          >
            <div className="flex h-9 shrink-0 items-center justify-between gap-1 border-b border-border bg-card px-2">
              <div className="flex min-w-0 items-center gap-0.5">
                {([
                  ["annotations", pending.length ? `${t("批注")} ${pending.length}` : t("批注"), false],
                  ["diagnostics", actionableDiagCount > 0 ? `${t("诊断")} ${actionableDiagCount}` : t("诊断"), (diagnostics?.error_count ?? 0) > 0],
                  ["outline", t("大纲"), false],
                  ["history", t("版本"), false],
                ] as const).map(([key, label, hasErr]) => {
                  const active = tab === key;
                  return (
                    <button
                      key={key}
                      type="button"
                      aria-pressed={active}
                      onClick={() => setTab(key)}
                      className={cn(
                        "inline-flex h-7 cursor-pointer items-center rounded-md px-2 text-xs font-medium tabular-nums transition-colors focus-visible:outline-2 focus-visible:outline-ring",
                        active
                          ? hasErr
                            ? "bg-destructive-soft text-destructive"
                            : "bg-muted text-foreground"
                          : hasErr
                            ? "text-destructive/90 hover:bg-muted/60 hover:text-destructive"
                            : "text-muted-foreground hover:bg-muted/60 hover:text-foreground"
                      )}
                    >
                      {label}
                    </button>
                  );
                })}
              </div>
              <Button size="icon" variant="ghost" className="size-7 shrink-0 text-muted-foreground hover:text-foreground" aria-label={t("关闭详情栏")} onClick={() => setDrawer(false)}>
                <X className="size-3.5" />
              </Button>
            </div>
            {tab === "annotations" && <div className="min-h-0 flex-1 space-y-2 overflow-auto p-3">
              <div className="flex flex-wrap items-center gap-2">
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button size="sm" variant="outline" disabled={working || !doc?.build_id} onClick={importPdfAnnotations}>
                      <FolderOpen className="size-3.5" />{t("导入 PDF")}
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>{t("导入 PDF 批注")}</TooltipContent>
                </Tooltip>
                {capabilities.message && !!pending.length && doc && <Button size="sm" disabled={working} onClick={() => sendQueue(doc.tex_path)}>{t("汇总全部待办批注发给 Agent")}</Button>}
              </div>
              {!annotations.length && <p className="py-4 text-center text-sm text-muted-foreground">{t("在 PDF 中选择文字或框选区域，即可添加批注。")}</p>}
              {annotations.map(entry => <Card key={entry.id}>
                <CardContent className="space-y-2 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-1">
                    <Badge variant={unresolved(entry) ? "accent" : "default"}>{unresolved(entry) ? t("待处理") : t("已解决")}</Badge>
                    <span className="min-w-0 break-all text-xs text-muted-foreground" title={entry.file ?? entry.tex_file}>{filename(entry.file ?? entry.tex_file ?? "")}{entry.line_start || entry.line ? (lang === "en" ? ` · Line ${entry.line_start ?? entry.line}` : ` · 第 ${entry.line_start ?? entry.line} 行`) : ""}</span>
                  </div>
                  <Button id={`note-${entry.id}`} variant="ghost" className="h-auto w-full justify-start whitespace-pre-wrap break-all px-0 text-left" disabled={working || !doc?.build_id || (!entry.page && !entry.line && !entry.line_start && !entry.selected_text)} onClick={() => jumpToAnnotation(entry)}>{annotationComment(entry, entry.selected_text || t("查看批注位置"))}</Button>
                  <div className="flex gap-1">
                    <Button variant="outline" size="sm" disabled={working || !doc} onClick={() => doc && mutate("update", doc.tex_path, { status: unresolved(entry) ? "resolved" : "open", resolved: unresolved(entry) }, entry.id)}>{unresolved(entry) ? t("标为已解决") : t("重新打开")}</Button>
                    <Button variant="danger" size="sm" disabled={working || !doc} onClick={() => doc && mutate("delete", doc.tex_path, undefined, entry.id)}>{t("删除")}</Button>
                  </div>
                </CardContent>
              </Card>)}
            </div>}
            {tab === "diagnostics" && <div className="flex min-h-0 flex-1 flex-col">
              <div className="min-h-0 flex-1 space-y-2.5 overflow-auto p-3">
                {doc?.workshop_conflict_warning && <Alert variant="warning"><strong>{t("检测到 LaTeX Workshop 编译冲突")}</strong><p className="mt-1 break-words">{doc.workshop_conflict_warning}</p></Alert>}

                {diagnostics?.first_error && diagnosticRow(
                  diagnostics.first_error.message,
                  diagnostics.first_error,
                  true,
                  aiFixButton(toAgentItem("error", diagnostics.first_error.message, diagnostics.first_error))
                )}
                {diagnostics?.errors.slice(diagnostics.first_error ? 1 : 0).map((item, i) => (
                  <div key={`err-${i}`}>
                    {diagnosticRow(item.message, item, false, aiFixButton(toAgentItem("error", item.message, item)))}
                  </div>
                ))}
                {overfullBoxes.map((item, i) => {
                  const msg = lang === "en" ? `Overfull \\hbox · ${item.excess_pt} pt too wide` : `排版溢出 Overfull \\hbox · 超出 ${item.excess_pt} pt`;
                  return <div key={`of-${i}`}>{diagnosticRow(msg, item, false, aiFixButton(toAgentItem("overfull", msg, item)))}</div>;
                })}
                {diagnostics?.undefined_citations.map(item => {
                  const msg = lang === "en" ? `Undefined citation: ${item}` : `未定义文献引用：${item}`;
                  return <div key={`uc-${item}`}>{diagnosticRow(msg, undefined, false, aiFixButton(toAgentItem("undefined_citation", msg)))}</div>;
                })}
                {diagnostics?.undefined_refs.map(item => {
                  const msg = lang === "en" ? `Undefined cross-ref: ${item}` : `未定义交叉引用：${item}`;
                  return <div key={`ur-${item}`}>{diagnosticRow(msg, undefined, false, aiFixButton(toAgentItem("undefined_ref", msg)))}</div>;
                })}

                {autoWarnings.length > 0 && (
                  <div className="space-y-1.5">
                    <p className="text-[11px] font-medium tabular-nums text-muted-foreground">
                      {lang === "en" ? `Quick-fixable warnings (${autoWarnings.length})` : `可一键本地修复的编译警告 (${autoWarnings.length})`}
                    </p>
                    {autoWarnings.map(({ id, item, count: occurrences }) => (
                      <div key={id} className="flex items-start justify-between gap-2 rounded-lg border border-success/35 bg-success-soft/60 px-2.5 py-2 text-xs">
                        <div className="min-w-0 flex-1 space-y-0.5">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-medium text-foreground">{autoFixLabels[id] ? t(autoFixLabels[id]) : item.message}</span>
                            {occurrences > 1 && <Badge variant="success" className="px-1.5 py-0 text-[10px] tabular-nums">×{occurrences}</Badge>}
                          </div>
                          <p className="break-words text-[11px] text-muted-foreground">{item.message}</p>
                        </div>
                        <Button
                          size="sm"
                          className="h-6 shrink-0 px-2 text-[11px]"
                          disabled={working || !doc}
                          onClick={() => applyDiagnosticFixes({ autoFixIds: [id] })}
                        >
                          {t("秒修")}
                        </Button>
                      </div>
                    ))}
                  </div>
                )}

                {agentWarnings.map((item, i) => (
                  <div key={`aw-${i}`}>
                    {diagnosticRow(item.message, item, false, aiFixButton(toAgentItem("warning", item.message, item)))}
                  </div>
                ))}

                {layoutAlerts.map((alert, index) => (
                  <div className="flex items-start gap-1.5 rounded-md border border-border px-2.5 py-1.5 text-xs" key={`${alert.fingerprint}-${index}`}>
                    <button className="min-w-0 flex-1 py-0.5 text-left hover:underline" type="button"
                      disabled={!doc?.build_id} onClick={() => doc?.build_id && highlight(doc.build_id, alert.page, [alert.crop_box_bp])}>
                      <span className="mr-1 text-muted-foreground">{alert.severity === "warning" ? t("提醒") : t("信息")}</span>{alert.message}
                    </button>
                    <div className="flex shrink-0 items-center gap-1">
                      {aiFixButton(toAgentItem("layout_alert", `第 ${alert.page} 页：${alert.message}`))}
                      <Button size="sm" variant="ghost" className="h-6 px-1.5 text-[11px] text-muted-foreground" onClick={() =>
                        setIgnoredLayoutAlerts(previous => new Set([...previous, JSON.stringify([doc?.tex_path, alert.fingerprint])]))}>{t("忽略")}</Button>
                    </div>
                  </div>
                ))}

                {/* Silent Background flash_lite Subagent Typo & Grammar Scanner */}
                {doc && (() => {
                  const uncachedCount = proofreadData?.uncached_count ?? 0;
                  const cachedChunks = proofreadData?.cached_chunks ?? 0;
                  const needsIncremental = uncachedCount > 0 || cachedChunks === 0;
                  return (
                    <div className="space-y-1.5 border-t border-border/70 pt-2.5">
                      <div className="flex items-center justify-between gap-1.5">
                        <div className="min-w-0">
                          <div className="flex items-center gap-1.5">
                            <span className="text-xs font-medium text-foreground">{t("拼写与语法轻检")}</span>
                            <Badge variant="outline" className="shrink-0 px-1.5 py-0 font-mono text-[10px] text-muted-foreground">
                              flash_lite
                            </Badge>
                          </div>
                          <p className="text-[11px] text-muted-foreground">
                            {proofreadRunning ? (
                              <span className="inline-flex items-center gap-1 text-primary">
                                <RefreshCw className="size-3 animate-spin" />{t("正在后台调用 flash_lite 轻检并解析…")}
                              </span>
                            ) : proofreadLoading && !proofreadData
                              ? t("正在读取缓存与本地规则…")
                              : uncachedCount > 0
                                ? (lang === "en" ? `${uncachedCount} new/unchecked paragraphs` : `${uncachedCount} 段新增/未检文本`)
                                : cachedChunks > 0
                                  ? (lang === "en" ? `All scanned & cached (${cachedChunks} sections)` : `全文已轻检缓存（${cachedChunks} 段）`)
                                  : t("尚未执行子代理轻检")}
                          </p>
                        </div>
                        <div className="flex shrink-0 items-center gap-1">
                          <Button
                            size="sm"
                            variant={needsIncremental ? "default" : "outline"}
                            className="h-6 px-2 text-[11px]"
                            disabled={!capabilities.message || proofreadRunning || building}
                            title={capabilities.message ? t("在后台静默调用 flash_lite 子代理轻检并自动解析（不占用当前对话）", "Run silent flash_lite background proofread") : t("当前宿主不支持启动后台轻检", "Host does not support background proofread")}
                            onClick={() => startBackgroundProofread(doc.tex_path, !needsIncremental)}
                          >
                            {proofreadRunning ? t("轻检中…") : needsIncremental ? t("轻检拼写语法") : t("全量重检")}
                          </Button>
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <Button
                                size="icon"
                                variant="ghost"
                                aria-label={t("刷新缓存与本地规则")}
                                className="size-6 text-muted-foreground hover:text-foreground"
                                disabled={proofreadLoading || proofreadRunning || building}
                                onClick={() => runProofread(doc.tex_path)}
                              >
                                <RefreshCw className={cn("size-3.5", proofreadLoading && "animate-spin text-primary")} />
                              </Button>
                            </TooltipTrigger>
                            <TooltipContent side="left">{t("刷新缓存与本地规则")}</TooltipContent>
                          </Tooltip>
                        </div>
                      </div>

                      {activeProofreadIssues.length > 0 ? (
                        <div className="space-y-1.5">
                          {activeProofreadIssues.map(issue => (
                            <div key={issue.id} className="space-y-1.5 rounded-md border border-border bg-background/60 p-2 text-xs">
                              <div className="flex items-center justify-between gap-1.5">
                                <div className="flex min-w-0 items-center gap-1.5">
                                  <Badge variant="accent" className="shrink-0 px-1.5 py-0 text-[10px]">
                                    {t(proofreadCategoryLabels[issue.category] ?? issue.category)}
                                  </Badge>
                                  <button
                                    type="button"
                                    disabled={working || !doc?.build_id}
                                    onClick={() => forward({ file: issue.file, line: issue.line })}
                                    className="min-w-0 truncate text-[11px] text-muted-foreground hover:text-primary hover:underline"
                                    title={`${issue.file}:${issue.line}`}
                                  >
                                    {filename(issue.file)}{lang === "en" ? ` · Line ${issue.line}` : ` · 第 ${issue.line} 行`}
                                  </button>
                                </div>
                                <div className="flex shrink-0 items-center gap-1">
                                  <Button
                                    size="sm"
                                    className="h-6 px-2 text-[11px]"
                                    disabled={working}
                                    onClick={() => applyDiagnosticFixes({
                                      replacements: [{
                                        target_file: issue.file,
                                        source_sha256: issue.source_sha256,
                                        edit_span: issue.span,
                                        original_snippet: issue.original,
                                        replacement: issue.replacement,
                                      }],
                                      appliedProofreadIds: [issue.id],
                                    })}
                                  >
                                    {t("秒修")}
                                  </Button>
                                  <Button
                                    size="sm"
                                    variant="ghost"
                                    className="h-6 px-1.5 text-[11px] text-muted-foreground"
                                    onClick={() => setIgnoredProofreadIds(prev => new Set([...prev, JSON.stringify([doc.tex_path, issue.id])]))}
                                  >
                                    {t("忽略")}
                                  </Button>
                                </div>
                              </div>
                              <p className="break-words text-[11px] text-muted-foreground">{issue.message}</p>
                              <div className="rounded bg-muted px-2 py-1 font-mono text-[11px] leading-relaxed break-words">
                                <del className="text-destructive line-through">{issue.original}</del>
                                <span className="mx-1.5 text-muted-foreground">→</span>
                                <ins className="font-medium text-success no-underline">{issue.replacement}</ins>
                              </div>
                            </div>
                          ))}
                        </div>
                      ) : proofreadData && uncachedCount === 0 && cachedChunks > 0 && (
                        <p className="py-1 text-[11px] text-muted-foreground">
                          {t("未发现明显拼写或语法硬伤。")}
                        </p>
                      )}
                    </div>
                  );
                })()}

                {!doc?.workshop_conflict_warning && actionableDiagCount === 0 && !layoutAlerts.length && !proofreadLoading && (
                  <p className="py-2 text-center text-xs text-muted-foreground">{t("正文无语法错误、排版溢出或缺失引用。")}</p>
                )}

                {readonlyNotices.length > 0 && (
                  <div className="rounded-lg border border-border bg-muted/45 text-xs">
                    <button
                      type="button"
                      aria-expanded={readonlyNoticesOpen}
                      onClick={() => setReadonlyNoticesOpen(open => !open)}
                      className="flex w-full items-center justify-between gap-2 px-2.5 py-2 text-left font-medium text-muted-foreground transition-colors hover:text-foreground"
                    >
                      <span className="tabular-nums">
                        {lang === "en" ? `Template notices · read-only (${readonlyNotices.length})` : `模板底层提示 · 无需修改 (${readonlyNotices.length})`}
                      </span>
                      <ChevronDown className={cn("size-3.5 shrink-0 transition-transform duration-200", readonlyNoticesOpen && "rotate-180")} strokeWidth={1.75} />
                    </button>
                    <div className="ui-accordion" data-open={readonlyNoticesOpen ? "true" : "false"}>
                      <div>
                        <div className="space-y-1.5 border-t border-border/70 px-2.5 py-2">
                          {readonlyNotices.map((item, i) => (
                            <div key={`ro-${i}`} className="text-xs text-muted-foreground">{diagnosticRow(item.message, item)}</div>
                          ))}
                        </div>
                      </div>
                    </div>
                  </div>
                )}
              </div>

              {totalFixableCount > 0 && (
                <div className="shrink-0 border-t border-border bg-card/95 p-2.5 backdrop-blur-xs">
                  <Button
                    variant="brand"
                    size="sm"
                    className="w-full font-medium tabular-nums"
                    disabled={working || !doc}
                    onClick={fixAllDiagnostics}
                  >
                    {lang === "en" ? `Fix All (${totalFixableCount})` : `一键全部修复 (${totalFixableCount})`}
                  </Button>
                  <p className="mt-1 text-center text-[11px] tabular-nums text-muted-foreground">
                    {localFixCount > 0 && capabilities.message && agentFixCount > 0
                      ? (lang === "en" ? `${localFixCount} instant local + ${agentFixCount} via Agent` : `含 ${localFixCount} 项本地秒修 + ${agentFixCount} 项交由 Agent 修复`)
                      : localFixCount > 0
                        ? (lang === "en" ? `${localFixCount} instant local fixes & recompile` : `共 ${localFixCount} 项本地直接秒修并重编`)
                        : (lang === "en" ? `${agentFixCount} items sent to Agent` : `共 ${agentFixCount} 项汇总交由 Agent 修复`)}
                  </p>
                </div>
              )}
            </div>}
            {tab === "history" && <div className="min-h-0 flex-1 space-y-2 overflow-auto p-3">
              <form className="flex items-center gap-2" onSubmit={event => {
                event.preventDefault();
                if (historyPath) createCheckpoint(historyPath);
              }}>
                <Input className="h-8 min-w-0 text-xs" placeholder={t("存档备注（可选）")} aria-label={t("存档备注（可选）")} value={checkpointLabel}
                  onChange={event => setCheckpointLabel(event.target.value)} disabled={!historyPath || working} />
                <Button
                  size="sm"
                  variant={checkpointSavedFlash ? "outline" : "default"}
                  className={cn(
                    "h-8 shrink-0 px-2.5",
                    checkpointSavedFlash && "border-success/50 bg-success-soft text-success hover:bg-success-soft"
                  )}
                  type="submit"
                  disabled={!historyPath || working}
                >
                  {checkpointSavedFlash ? <><Check className="size-3.5" strokeWidth={2} />{t("已存档")}</> : t("存档")}
                </Button>
              </form>
              {historyData?.entries.map(entry => {
                const matchesDisk = entry.tree_sha256 === historyData.current_tree_sha256;
                const current = matchesDisk || (entry.id === historyData.head_id && !state?.stale_source);
                const [kind, variant] = checkpointKinds[entry.kind];
                const { added_lines: added, deleted_lines: removed } = entry.stats;
                return <Card key={entry.id}>
                  <CardContent className="space-y-2 p-2.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant={variant}>{t(kind)}</Badge>
                      {current && <Badge variant="brand">{t("当前")}</Badge>}
                      <time className="ml-auto text-xs tabular-nums text-muted-foreground">{entry.created_at.slice(5)}</time>
                    </div>
                    <p className="break-words text-sm">{entry.label}</p>
                    {!!(added || removed) && <p className="text-xs tabular-nums text-muted-foreground">+{added} / -{removed}</p>}
                    <div className="flex flex-wrap gap-1">
                      {entry.kind === "agent" && historyData.entries.some(previous => previous.id === entry.prev_id) && <Button variant="outline" size="sm" className="h-7 px-2 text-xs" disabled={working}
                        onClick={() => compile({ tex_path: historyPath, doc_mode: "diff", old_target: "checkpoint:" + entry.prev_id + ".." + entry.id })}>{t("本次改动")}</Button>}
                      <Button variant="outline" size="sm" className="h-7 px-2 text-xs" disabled={working || matchesDisk}
                        onClick={() => compile({ tex_path: historyPath, doc_mode: "diff", old_target: "checkpoint:" + entry.id })}>{t("与当前对比")}</Button>
                      <Button variant="outline" size="sm" className="h-7 px-2 text-xs" disabled={working || matchesDisk || !historyPath}
                        onClick={() => historyPath && previewCheckpoint(historyPath, entry.id)}>{t("回退")}</Button>
                    </div>
                  </CardContent>
                </Card>;
              })}
              {(!historyPath || historyData?.entries.length === 0) && <p className="py-3 text-center text-xs text-muted-foreground">{t("暂无版本记录。")}</p>}
            </div>}
            {tab === "outline" && <div className="min-h-0 flex-1 space-y-1 overflow-auto p-3">
              {!(state?.outline?.length) && <p className="py-4 text-center text-muted-foreground">{t("当前 PDF 没有大纲。")}</p>}
              {formatOutline(state?.outline ?? []).map((item, i) =>
                <Button key={i} variant="ghost" className="h-auto w-full justify-start gap-2 whitespace-normal py-2 text-left"
                  style={{ paddingInlineStart: 8 + item.level * 12 }}
                  disabled={item.target < 1 || item.target > count} onClick={() => goTo(item.target)}>
                  {item.number && <span className="shrink-0 font-mono text-xs tabular-nums text-muted-foreground">{item.number}</span>}
                  <span className="min-w-0 break-words">{item.title}</span>
                </Button>)}
            </div>}
          </aside>
        </>}
      </div>

      {autoSaved && <div role="status"
        className="pointer-events-none fixed right-6 bottom-6 z-[60] rounded-md border bg-popover px-2.5 py-1.5 text-xs text-muted-foreground shadow-sm">
        {t("已自动保存")}
      </div>}
      <SettingsDialog open={settingsOpen} onOpenChange={setSettingsOpen} lang={lang} onLangChange={changeLang}
        turboAvailable={turboAvailable} pageCount={count} documentClass={doc?.document_class}
        documentClassOptions={doc?.document_class_options} copyText={copyText}
        canRecompile={!!doc && !unavailable && !building}
        onRecompile={() => { setSettingsOpen(false); compileCurrent(true); }}
        askTemplate={async spec => {
          const text = `Adapt the active LaTeX manuscript to this target template. Verify the venue's instructions, preserve content, citation keys and labels, and compile to check the result.\n${JSON.stringify({ manuscript: doc?.tex_path, documentClass: doc?.document_class, target: spec }, null, 2)}`;
          if (capabilities.message) {
            try {
              const result = await app.sendMessage({ role: "user", content: [{ type: "text", text }] });
              if (!result.isError) return "sent";
            } catch { /* The clipboard is available when the host bridge fails. */ }
          }
          await copyText(text);
          return "copied";
        }}
        onCloseAutoFocus={event => {
          event.preventDefault();
          const previous = settingsReturnFocus.current;
          if (previous?.isConnected && document.activeElement === document.body) {
            previous.focus({ preventScroll: true });
          }
        }} />

      <Dialog open={!!restorePreview} onOpenChange={open => { if (!open && !operation.current) setRestorePreview(undefined); }}>
        <DialogContent>
          <DialogTitle>{t("确认回退到此版本")}</DialogTitle>
          <DialogDescription>{t("请先保存外部编辑器中尚未保存的标签页，再确认回退。")}</DialogDescription>
          {restorePreview && <>
            <p className="break-words text-sm">{restorePreview.preview.checkpoint.label}</p>
            {restorePreview.preview.overwrite_files.length > 0 && <ul className="max-h-48 space-y-1 overflow-auto rounded-md border p-2 text-xs">
              {restorePreview.preview.overwrite_files.map(file => <li key={file} className="break-all">{file}</li>)}
            </ul>}
            <div className="flex flex-wrap justify-end gap-2">
              <Button size="sm" variant="outline" disabled={working} onClick={() => setRestorePreview(undefined)}>{t("取消")}</Button>
              <Button size="sm" disabled={working} onClick={restoreCheckpoint}>{t("确认回退到此版本")}</Button>
            </div>
          </>}
        </DialogContent>
      </Dialog>

      <Dialog open={!!dialog} onOpenChange={open => {
        if (!open && !operation.current && !exporting) {
          browseSeq.current++;
          projectListSeq.current++;
          setBrowsing(false);
          setLoadingProjects(false);
          setFeedback(undefined);
          setExportError("");
          setDialog(undefined);
        }
      }}>
        <DialogContent
          className={cn(
            dialog === "open_project" && "w-[min(32rem,calc(100%-48px))] max-h-[calc(100vh-48px)] overflow-y-auto gap-3",
            dialog === "export" && "w-[min(460px,calc(100%-48px))] max-h-[calc(100vh-48px)] overflow-y-auto gap-3"
          )}
          onOpenAutoFocus={event => {
            if (dialog === "open_project" || dialog === "create_project" || dialog === "export") return;
            event.preventDefault();
            document.getElementById(dialog === "diff" ? "comparison" : "tex-path")?.focus();
          }}
        >
          {dialog === "open_project" ? <>
            <div className="space-y-1">
              <DialogTitle>{t("打开项目")}</DialogTitle>
              <DialogDescription>
                {t("一键绑定 Antigravity 已有项目，或指定论文文件夹 / 主 .tex 路径。")}
              </DialogDescription>
            </div>
            {mainChoices && <div className="space-y-2 rounded-md border border-primary/35 bg-primary/5 p-2.5 text-sm">
              <div className="flex items-center justify-between gap-2">
                <p className="text-xs font-medium text-foreground">
                  {lang === "en"
                    ? `"${filename(mainChoices.directory)}" has multiple .tex files. Choose the main document:`
                    : `「${filename(mainChoices.directory)}」包含多个主文档，请选择默认挂载的 .tex：`}
                </p>
                <Button type="button" size="sm" variant="ghost" className="h-6 shrink-0 px-2 text-xs text-muted-foreground"
                  disabled={working} onClick={() => setMainChoices(undefined)}>{t("收起")}</Button>
              </div>
              <div className="max-h-40 overflow-y-auto rounded-md border border-border bg-card p-1">
                {mainChoices.files.map(file => <Button key={file} type="button" variant="ghost" size="sm" disabled={working}
                  className="w-full justify-between font-normal" title={file} onClick={() => openProject(mainChoices.directory, file)}>
                  <span className="truncate font-medium text-foreground">{projectLabel(file)}</span>
                  <span className="ml-2 shrink-0 text-xs text-primary">{t("选为主文档")}</span>
                </Button>)}
              </div>
            </div>}
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-medium text-foreground">{t("Antigravity 已有项目")}</span>
                {loadingProjects ? (
                  <span className="inline-flex items-center gap-1 text-[11px] text-muted-foreground">
                    <RefreshCw className="size-3 animate-spin" />{t("正在读取…")}
                  </span>
                ) : agyProjects.length > 0 && (
                  <span className="text-[11px] tabular-nums text-muted-foreground">
                    {projectFilter.trim()
                      ? `${filteredAgyProjects.length} / ${agyProjects.length}`
                      : (lang === "en" ? `${agyProjects.length} total` : `共 ${agyProjects.length} 个`)}
                  </span>
                )}
              </div>
              {agyProjects.length > 5 && (
                <Input
                  aria-label={t("筛选项目名称或路径…")}
                  value={projectFilter}
                  onChange={event => setProjectFilter(event.target.value)}
                  onKeyDown={event => {
                    if (event.key === "Enter" && filteredAgyProjects.length === 1 && !working) {
                      const only = filteredAgyProjects[0];
                      if (only.has_manifest || only.tex_count > 0) {
                        event.preventDefault();
                        openProject(only.project_dir);
                      }
                    }
                  }}
                  placeholder={t("筛选项目名称或路径…")}
                  className="h-8 text-xs"
                />
              )}
              {loadingProjects && agyProjects.length === 0 ? (
                <div className="rounded-md border border-border bg-muted/35 px-3 py-4 text-center text-xs text-muted-foreground">
                  {t("正在扫描本机 Antigravity 项目…")}
                </div>
              ) : agyProjects.length === 0 ? (
                <div className="rounded-md border border-dashed border-border px-3 py-2.5 text-center text-xs text-muted-foreground">
                  {t("暂未发现已记录的 Antigravity 项目，可在下方输入或浏览文件夹路径。")}
                </div>
              ) : filteredAgyProjects.length === 0 ? (
                <div className="rounded-md border border-border px-3 py-4 text-center text-xs text-muted-foreground">
                  {lang === "en" ? `No projects matching "${projectFilter.trim()}"` : `未找到匹配「${projectFilter.trim()}」的项目`}
                </div>
              ) : (
                <div role="list" aria-label={t("Antigravity 已有项目")} className="max-h-56 divide-y divide-border/60 overflow-y-auto rounded-md border border-border bg-background/50">
                  {filteredAgyProjects.map(item => {
                    const canOpen = item.has_manifest || item.tex_count > 0;
                    const isCurrent = Boolean(workspaceDir && samePath(item.project_dir, workspaceDir) && doc);
                    return (
                      <div
                        key={item.project_dir}
                        role="listitem"
                        onClick={event => {
                          if (working || (event.target as HTMLElement).closest("button")) return;
                          if (canOpen) {
                            openProject(item.project_dir);
                          } else {
                            setProjectPath(item.project_dir);
                            setMainChoices(undefined);
                            setFeedback(undefined);
                          }
                        }}
                        className={cn(
                          "flex items-center justify-between gap-2.5 px-2.5 py-2 transition-colors hover:bg-muted/60",
                          !working && "cursor-pointer",
                          isCurrent && "bg-primary/5"
                        )}
                      >
                        <button
                          type="button"
                          disabled={working}
                          onClick={() => {
                            if (canOpen) {
                              openProject(item.project_dir);
                            } else {
                              setProjectPath(item.project_dir);
                              setMainChoices(undefined);
                              setFeedback(undefined);
                            }
                          }}
                          className="min-w-0 flex-1 rounded-sm text-left focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-45"
                        >
                          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                            <span className="max-w-full truncate text-sm font-medium text-foreground" title={item.project_name}>
                              {item.project_name}
                            </span>
                            {item.has_manifest ? <>
                              <Badge variant="accent" className="max-w-36 shrink-0">
                                <span className="truncate" title={item.main_rel || t("已绑定")}>{item.main_rel || t("已绑定")}</span>
                              </Badge>
                              {item.target_journal && (
                                <Badge variant="default" className="max-w-24 shrink-0">
                                  <span className="truncate" title={item.target_journal}>{item.target_journal}</span>
                                </Badge>
                              )}
                            </> : item.tex_count > 0 ? (
                              <Badge variant="outline" className="shrink-0">{lang === "en" ? `${item.tex_count} .tex` : `${item.tex_count} 个 .tex`}</Badge>
                            ) : (
                              <Badge variant="outline" className="shrink-0 text-muted-foreground">{t("无 .tex")}</Badge>
                            )}
                          </div>
                          <p className="mt-0.5 truncate text-xs text-muted-foreground" title={item.project_dir}>
                            {item.project_dir}
                          </p>
                        </button>
                        {canOpen ? (
                          <Button
                            type="button"
                            size="sm"
                            variant={item.has_manifest ? "default" : "outline"}
                            className="h-7 shrink-0 px-2.5 text-xs"
                            disabled={working}
                            onClick={() => openProject(item.project_dir)}
                          >
                            {t("绑定并打开")}
                          </Button>
                        ) : (
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            className="h-7 shrink-0 px-2.5 text-xs"
                            disabled={working}
                            onClick={() => showCreateProject(true, item.project_dir)}
                          >
                            {t("新建论文")}
                          </Button>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
            <Separator />
            <form className="grid gap-2.5" onSubmit={event => {
              event.preventDefault();
              const cleaned = cleanPathInput(projectPath);
              if (cleaned) openProject(cleaned);
            }}>
              <Label htmlFor="project-folder" className="text-xs">{t("项目文件夹")}</Label>
              <div className="flex gap-2">
                <Input id="project-folder" value={projectPath} placeholder={t("输入项目文件夹或主 .tex 文件路径")} disabled={working}
                  onChange={event => {
                    browseSeq.current++;
                    setBrowsing(false);
                    setProjectPath(event.target.value);
                    setMainChoices(undefined);
                    setFeedback(undefined);
                  }} />
                <Button type="button" variant="outline" disabled={working || browsing} onClick={() => browseFolder(
                  resolveBrowseDir(projectPath, workspaceDir), path => {
                    setProjectPath(path);
                    setMainChoices(undefined);
                    setFeedback(undefined);
                  })}>{browsing ? t("选择中…") : t("浏览…")}</Button>
              </div>
              {feedback && <Alert variant={feedback.error ? "error" : feedback.warning ? "warning" : "default"}>{feedback.text}</Alert>}
              {canInitEmptyOpenDir && (
                <Button type="button" variant="outline" disabled={working} onClick={() => {
                  const targetDir = resolveBrowseDir(projectPath, workspaceDir) || cleanPathInput(projectPath);
                  showCreateProject(true, targetDir);
                }}>{t("在此目录初始化新论文")}</Button>
              )}
              {!mainChoices && <Button type="submit" variant={cleanPathInput(projectPath) ? "brand" : "outline"} disabled={working || !cleanPathInput(projectPath)}>{t("打开并绑定项目")}</Button>}
              {!workspaceDir && capabilities.message && (
                <Button type="button" size="sm" variant="ghost" className="justify-self-start px-2 text-xs text-muted-foreground" disabled={working}
                  onClick={() => send("请调用 open_latex_studio 并传入当前会话的 workspace_dir（不要跨项目传其他目录的 tex_path）：若该目录下已有 .latex-studio.json 则自动挂载，否则保持未关联状态。")}>
                  {t("检测当前对话所在工作区")}
                </Button>
              )}
            </form>
          </> : dialog === "create_project" ? <>
            <DialogTitle>{t("新建论文项目")}</DialogTitle>
            <DialogDescription>{t("选择存放目录和排版模板，创建后即可预览 PDF。")}</DialogDescription>
            <form className="grid gap-3" onSubmit={event => {
              event.preventDefault();
              const resolvedParent = resolveWorkspacePath(parentDir, workspaceDir);
              if (!resolvedParent || (!useExistingDir && !projectName.trim())) return;
              changeProject({
                action: "create_project", parent_dir: resolvedParent, project_name: projectName.trim(),
                paper_title: paperTitle.trim(), template, target_journal: projectJournal.trim(), use_existing_dir: useExistingDir,
                ...(workspaceDir && { workspace_dir: workspaceDir }),
              }, "创建项目失败");
            }}>
              {useExistingDir ? <div className="space-y-2 rounded-md border border-border bg-muted/50 p-3">
                <p className="text-sm">{t("存放目录")} <span className="break-all font-medium">{parentDir}</span></p>
                <Button type="button" variant="outline" size="sm" disabled={working}
                  onClick={() => setUseExistingDir(false)}>{t("改为创建子文件夹")}</Button>
              </div> : <>
                <Label htmlFor="project-name">{t("项目文件夹名称")}</Label>
                <Input id="project-name" value={projectName} onChange={event => { setProjectName(event.target.value); setFeedback(undefined); }}
                  placeholder="CurvedPipe-2027" disabled={working} />
                <Label htmlFor="project-parent">{t("存放目录")}</Label>
                <div className="flex gap-2">
                  <Input id="project-parent" value={parentDir} onChange={event => {
                    browseSeq.current++;
                    setBrowsing(false);
                    setParentDir(event.target.value);
                    setFeedback(undefined);
                  }} disabled={working} />
                  <Button type="button" variant="outline" disabled={working || browsing}
                    onClick={() => browseFolder(resolveBrowseDir(parentDir, workspaceDir), path => {
                      setParentDir(path);
                      setFeedback(undefined);
                    })}>{browsing ? t("选择中…") : t("浏览…")}</Button>
                </div>
              </>}
              <Label htmlFor="paper-title">{t("论文标题（可选）")}</Label>
              <Input id="paper-title" value={paperTitle} onChange={event => setPaperTitle(event.target.value)}
                placeholder="Manipulation of Pipe Flow Transition..." disabled={working} />
              <Label htmlFor="project-template">{t("排版模板")}</Label>
              <Select value={template} onValueChange={value => setTemplate(value as ProjectTemplate)} disabled={working}>
                <SelectTrigger id="project-template"><SelectValue /></SelectTrigger>
                <SelectContent>{Object.entries(projectTemplates).map(([key, label]) =>
                  <SelectItem key={key} value={key}>{t(label)}</SelectItem>)}
                </SelectContent>
              </Select>
              <Label htmlFor="project-journal">{t("目标期刊（可选）")}</Label>
              <Input id="project-journal" value={projectJournal} onChange={event => setProjectJournal(event.target.value)}
                placeholder={t("如 JFM、PRL、IEEE…")} disabled={working} />
              {feedback?.error && <Alert variant="error">{feedback.text}</Alert>}
              <Button variant="brand" type="submit" disabled={working || !cleanPathInput(parentDir) || (!useExistingDir && !projectName.trim())}>{t("创建项目并编译")}</Button>
            </form>
          </> : dialog === "export" ? <>
            <div className="space-y-1">
              <DialogTitle>{t("导出论文")}</DialogTitle>
              <DialogDescription>{t("只读导出成品 PDF 或投稿压缩包，不会改动原始源码。")}</DialogDescription>
            </div>
            <form className="grid gap-3" onSubmit={event => {
              event.preventDefault();
              void runExport();
            }}>
              <div role="radiogroup" aria-label={t("导出论文")} className="grid grid-cols-2 gap-2">
                {exportModes.map(([modeKey, title, desc, ModeIcon]) => {
                  const selected = exportMode === modeKey;
                  return (
                    <button
                      key={modeKey}
                      type="button"
                      role="radio"
                      aria-checked={selected}
                      disabled={exporting}
                      onClick={() => {
                        setExportMode(modeKey);
                        setExportResult(undefined);
                        setExportError("");
                      }}
                      className={cn(
                        "relative flex cursor-pointer flex-col items-start gap-1 rounded-lg border p-3 text-left transition-colors focus-visible:outline-2 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-45",
                        selected
                          ? "border-brand/70 bg-brand-soft/35"
                          : "border-border/80 bg-card hover:border-foreground/20 hover:bg-muted/30"
                      )}
                    >
                      {selected && <Check className="absolute top-2.5 right-2.5 size-3.5 text-brand" strokeWidth={2.25} />}
                      <div className="flex items-center gap-1.5">
                        <ModeIcon className={cn("size-3.5 shrink-0", selected ? "text-brand" : "text-muted-foreground")} strokeWidth={1.75} />
                        <span className="text-xs font-medium text-foreground">{t(title)}</span>
                      </div>
                      <span className="text-[11px] leading-snug text-muted-foreground">{t(desc)}</span>
                    </button>
                  );
                })}
              </div>

              {exportMode === "pdf" && (
                <div className="divide-y divide-border/60 rounded-lg border border-border/80 bg-muted/25 px-3">
                  <label className="flex cursor-pointer items-center justify-between gap-3 py-2">
                    <div className="min-w-0">
                      <span className="block text-xs font-medium text-foreground">{t("隐藏草稿批注")}</span>
                      <span className="block text-[11px] text-muted-foreground">{t("导出时不输出文内红字草稿批注")}</span>
                    </div>
                    <Switch checked={exportPdfStripNotes} disabled={exporting} onCheckedChange={setExportPdfStripNotes} />
                  </label>
                  <label className="flex cursor-pointer items-center justify-between gap-3 py-2">
                    <div className="min-w-0">
                      <span className="block text-xs font-medium text-foreground">{t("隐藏行号")}</span>
                      <span className="block text-[11px] text-muted-foreground">{t("移除投稿审稿用的页边行号")}</span>
                    </div>
                    <Switch checked={exportStripLineno} disabled={exporting} onCheckedChange={setExportStripLineno} />
                  </label>
                </div>
              )}

              {(exportMode === "pdf" || exportMode === "diff_pdf") && (
                <label className="flex cursor-pointer items-center justify-between gap-3 rounded-lg border border-border/80 px-3 py-2 text-xs font-medium">
                  {t("附带标准 PDF 批注")}
                  <Switch checked={exportIncludeAnnotations} disabled={exporting} onCheckedChange={setExportIncludeAnnotations} />
                </label>
              )}

              {exportMode === "arxiv_zip" && (
                <div className="divide-y divide-border/60 rounded-lg border border-border/80 bg-muted/25 px-3">
                  <label className="flex cursor-pointer items-center justify-between gap-3 py-2">
                    <div className="min-w-0">
                      <span className="block text-xs font-medium text-foreground">{t("清理内部备注与批注")}</span>
                      <span className="block text-[11px] text-muted-foreground">{t("自动剔除内部注释与红字批注，仅留洁净正文")}</span>
                    </div>
                    <Switch checked={exportArxivClean} disabled={exporting} onCheckedChange={setExportArxivClean} />
                  </label>
                  <label className="flex cursor-pointer items-center justify-between gap-3 py-2">
                    <div className="min-w-0">
                      <span className="block text-xs font-medium text-foreground">{t("隐藏行号")}</span>
                      <span className="block text-[11px] text-muted-foreground">{t("移除投稿审稿用的页边行号")}</span>
                    </div>
                    <Switch checked={exportStripLineno} disabled={exporting} onCheckedChange={setExportStripLineno} />
                  </label>
                  <label className="flex cursor-pointer items-center justify-between gap-3 py-2">
                    <div className="min-w-0">
                      <span className="block text-xs font-medium text-foreground">{t("合并分章为单文件")}</span>
                      <span className="block text-[11px] text-muted-foreground">{t("将引用的子文档内联到主文件中便于上传")}</span>
                    </div>
                    <Switch checked={exportFlatten} disabled={exporting} onCheckedChange={setExportFlatten} />
                  </label>
                </div>
              )}

              <div className="flex items-center justify-between gap-2 rounded-lg border border-border/80 bg-muted/25 px-3 py-2">
                <span className="shrink-0 text-xs text-muted-foreground">{t("保存位置")}</span>
                <span
                  className="min-w-0 flex-1 truncate text-right text-xs font-medium text-foreground"
                  title={exportOutPath || t("项目 exports/ 目录")}
                >
                  {exportOutPath ? exportOutPath : t("项目 exports/ 目录")}
                </span>
                {exportOutPath && (
                  <Button type="button" variant="ghost" size="icon" className="size-6 shrink-0 text-muted-foreground hover:text-foreground" aria-label={t("清除通知")} disabled={exporting} onClick={() => setExportOutPath("")}>
                    <X className="size-3" />
                  </Button>
                )}
                <Button type="button" variant="outline" size="sm" className="h-7 shrink-0 px-2.5 text-xs" disabled={exporting || exportPicking || !doc} onClick={() => void pickExportPath()}>
                  {exportPicking ? t("选择中…") : t("更改…")}
                </Button>
              </div>

              {exportError && <Alert variant="error">{exportError}</Alert>}

              <Button variant="brand" type="submit" className="w-full" disabled={exporting || !doc}>
                {exporting && <RefreshCw className="size-3.5 animate-spin" />}
                {exporting ? t("正在导出…") : t("立即导出")}
              </Button>

              {exportResult && (
                <div className="space-y-2 rounded-md border border-brand/35 bg-brand-soft/45 p-3 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-1.5">
                      <CheckCircle2 className="size-4 shrink-0 text-brand" />
                      <span className="truncate font-medium text-foreground" title={exportResult.output_path}>{filename(exportResult.output_path)}</span>
                    </div>
                    <span className="shrink-0 font-medium tabular-nums text-muted-foreground">{formatBytes(exportResult.size_bytes)}</span>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 text-[11px] tabular-nums text-muted-foreground">
                    <span>{lang === "en" ? `${exportResult.file_count} files` : `共 ${exportResult.file_count} 个文件`}</span>
                    {exportResult.figure_count > 0 && <span>{lang === "en" ? `· ${exportResult.figure_count} figures` : `· 含 ${exportResult.figure_count} 张图`}</span>}
                    {exportResult.has_bbl && <Badge variant="brand" className="px-1.5 py-0 text-[10px]">{t("已包含 .bbl")}</Badge>}
                  </div>
                  {exportResult.warnings.length > 0 && (
                    <Alert variant="warning">
                      <ul className="list-disc space-y-0.5 pl-4">
                        {exportResult.warnings.map((w, i) => <li key={i}>{w}</li>)}
                      </ul>
                    </Alert>
                  )}
                  {exportResult.included_files.length > 0 && (
                    <details className="text-[11px]">
                      <summary className="cursor-pointer text-muted-foreground hover:text-foreground">
                        {lang === "en" ? `View included files (${exportResult.included_files.length})` : `查看包含文件（${exportResult.included_files.length}）`}
                      </summary>
                      <ul className="mt-1.5 max-h-28 space-y-0.5 overflow-auto rounded bg-card/85 p-1.5 font-mono text-[11px] text-muted-foreground">
                        {exportResult.included_files.map(item => <li key={item} className="truncate" title={item}>{item}</li>)}
                      </ul>
                    </details>
                  )}
                  <div className="flex justify-end pt-0.5">
                    <Button type="button" variant="outline" size="sm" className="h-7 gap-1 text-xs" onClick={() => revealExportFile(exportResult.output_path)}>
                      <FolderOpen className="size-3.5" />
                      <span>{t("打开所在文件夹")}</span>
                    </Button>
                  </div>
                </div>
              )}
            </form>
          </> : dialog === "diff" ? <>
            <DialogTitle>{t("Diff 对比")}</DialogTitle>
            <DialogDescription>{t("以当前文件为新版本，指定要对比的旧版本。")}</DialogDescription>
            <form className="grid gap-3" onSubmit={event => {
              event.preventDefault();
              if (doc && comparison.trim()) compile({ tex_path: doc.tex_path, doc_mode: "diff", old_target: comparison.trim(), full_clean: false });
            }}>
              <Select disabled={working || !files.some(file => file !== doc?.tex_path)} onValueChange={value => { setComparison(value); setFeedback(undefined); }}>
                <SelectTrigger aria-label={t("从工作区选择对比文件")}><SelectValue placeholder={t("从工作区选择对比文件")} /></SelectTrigger>
                <SelectContent>{files.filter(file => file !== doc?.tex_path).map(file => <SelectItem key={file} value={file}>{filename(file)}</SelectItem>)}</SelectContent>
              </Select>
              <Label htmlFor="comparison">{t("文件路径或 Git 修订版本")}</Label>
              <Input id="comparison" placeholder="HEAD:main_v2.tex" value={comparison} onChange={event => { setComparison(event.target.value); setFeedback(undefined); }} disabled={working} />
              {feedback?.error && <Alert variant="error">{feedback.text}</Alert>}
              <Button type="submit" disabled={working || !comparison.trim()}>{working ? t("正在生成…") : t("生成对比")}</Button>
            </form>
          </> : <>
            <DialogTitle>{t("打开 LaTeX 文件")}</DialogTitle>
            <DialogDescription>{t("输入工作区相对路径或完整路径。")}</DialogDescription>
            <form className="grid gap-3" onSubmit={event => {
              event.preventDefault();
              const cleaned = cleanPathInput(pathInput);
              if (cleaned) compile({ tex_path: cleaned, doc_mode: "normal" });
            }}>
              <Label htmlFor="tex-path">{t(".tex 文件路径")}</Label>
              <Input id="tex-path" value={pathInput} onChange={event => { setPathInput(event.target.value); setFeedback(undefined); }} placeholder="main.tex" disabled={working} />
              {feedback?.error && <Alert variant="error">{feedback.text}</Alert>}
              <Button type="submit" disabled={working || !cleanPathInput(pathInput)}>{working ? t("正在打开…") : t("打开文件")}</Button>
            </form>
          </>}
        </DialogContent>
      </Dialog>

      {ctxMenu && (() => {
        const hasCopy = Boolean(ctxMenu.selectedText);
        const barW = hasCopy ? 270 : 220;
        const readyToInsert = ctxMenu.status === "ready" && !!ctxMenu.anchor && !working;
        return (
          <div
            ref={ctxMenuRef}
            data-pdf-ctxmenu=""
            role="menu"
            aria-label={t("插入工具栏", "Insert toolbar")}
            style={{
              left: Math.max(SAFE_MARGIN_PX, Math.min(ctxMenu.clientX, window.innerWidth - barW - SAFE_MARGIN_PX)),
              top: Math.max(SAFE_MARGIN_PX, Math.min(ctxMenu.clientY, window.innerHeight - 44 - SAFE_MARGIN_PX)),
            }}
            className="ui-pop-in fixed z-50 flex items-center gap-0.5 rounded-xl border border-border bg-popover/95 px-1.5 py-1 shadow-lg backdrop-blur-md"
            onContextMenu={e => e.preventDefault()}
          >
            {([
              ["cite", "引文", Quote, false],
              ["ref", "引用", Link2, false],
              ["formula", "公式", Sigma, false],
              ["figure", "图像", ImagePlus, false],
              ["remark", "备注", StickyNote, true],
              ["source", "原文窗口", Code2, false],
            ] as const).map(([kind, label, Icon, violet]) => (
              <Tooltip key={kind}>
                <TooltipTrigger asChild>
                  <button
                    type="button"
                    role="menuitem"
                    aria-label={t(label)}
                    disabled={kind === "source" ? working : !readyToInsert}
                    onClick={() => kind === "source" ? openSourceWindow() : openInsertKind(kind)}
                    className={cn(
                      "inline-flex h-8 w-8 cursor-pointer items-center justify-center rounded-lg text-muted-foreground transition-colors focus-visible:outline-2 focus-visible:outline-ring disabled:pointer-events-none disabled:opacity-40",
                      violet
                        ? "hover:bg-violet-500/15 hover:text-violet-600 dark:hover:text-violet-300"
                        : "hover:bg-accent hover:text-foreground"
                    )}
                  >
                    <Icon className="size-4" strokeWidth={1.75} />
                  </button>
                </TooltipTrigger>
                <TooltipContent side="top">{t(label)}</TooltipContent>
              </Tooltip>
            ))}
            {hasCopy && (
              <>
                <Separator orientation="vertical" className="mx-0.5 h-5" />
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button
                      type="button"
                      role="menuitem"
                      aria-label={t("复制")}
                      onClick={() => {
                        const text = ctxMenu.selectedText;
                        setCtxMenu(undefined);
                        void copyText(text).then(() => setFeedback({ text: t("已复制选中文本。", "Copied selection.") }));
                      }}
                      className="inline-flex h-8 w-8 cursor-pointer items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
                    >
                      <Copy className="size-4" strokeWidth={1.75} />
                    </button>
                  </TooltipTrigger>
                  <TooltipContent side="top">{t("复制")}</TooltipContent>
                </Tooltip>
              </>
            )}
          </div>
        );
      })()}
    </div>
  </TooltipProvider>;
}

createRoot(document.getElementById("root")!).render(<Studio />);
