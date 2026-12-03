from pathlib import Path
import re


def edit(file, transform):
    path = Path(file)
    text = path.read_bytes().decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    path.write_bytes(transform(text.replace("\r\n", "\n")).replace("\n", newline).encode("utf-8"))


def cut(s, first, last):
    start = s.index(first)
    return s[:start] + s[s.index(last, start):]


def prose(s):
    for first, last in [
        ("const COLOR_HEX_MAP", "const CATEGORY_LABELS"),
        ("function escapeHtml", "type ProseNode"),
        ("type ChipNode", "function readBalancedBraces"),
        ("function createChipElement", "function stripInlineTexStyles"),
        ("/* -------------------------------------------------------------------------- */\n/*  InPlaceParagraphEditor", "const STAGE_A_NAV_KEYS"),
        ("  const [miniBar", "  const scale"),
        ("  function flatPdfPos", "  function nextCaret"),
        ("  function switchToStageB", "    const line = pdfLines[stageACaret.lineIdx] ?? pdfLines[0];"),
        ("        {imeComposingText", "        <input"),
    ]:
        s = cut(s, first, last)
    s = s[:s.index("\n  return (\n    <div\n      ref={wrapRef}")] 
    s = s.removesuffix("\n  }\n") + "\n}\n"
    start = s.index("export type ProseEditorCaret")
    end = s.index("  const pdfLines", start)
    s = s[:start] + '''export interface ProseEditorControls {
  move: (x: number, y: number) => boolean;
  caret: () => { x_bp: number; y_bp: number; pdfCaret: PdfCaret } | undefined;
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
''' + s[end:]
    s = s.replace("  const hasStageALines = pdfLines.length > 0;\n", "")
    s = cut(s, "  const initCharIdx", "  const [stageACaret")
    s = s.replace("  const [stageACaret", '''  const initCharIdx = Math.max(minCharForLine(initLineIdx), Math.min(lineLength(initLineIdx), anchor.clicked_char_in_line ?? 0));
  const stageAInputRef = useRef<HTMLInputElement>(null);
  const goalXRef = useRef<number | null>(null);
  const composingRef = useRef(false);
  const committedImeRef = useRef("");
  const [stageACaret''')
    s = cut(s, "  const [imeComposingText", "  // Optimistic echo")
    s = s.replace("  // Optimistic echo", '''  useLayoutEffect(() => { if (turboCaret) placeCaret(turboCaret); }, [turboCaret]);
  useLayoutEffect(() => { stageAInputRef.current?.focus({ preventScroll: true }); }, []);

  // Optimistic echo''')
    s = s.replace("placed: !editingActive", "placed: !deactivated")
    s = cut(s, "  const lineHeightPx", "  function getLineCharX")
    s = s.replace("    const handled = onStageAEdit?.", "    const handled = onStageAEdit").replace('    if (handled) return typeof handled === "number";\n    pendingInputRef.current = [];\n    switchToStageB(action);\n    return false;', '    return typeof handled === "number";')
    s = s.replace("onStageASettle?.()", "onStageASettle()").replace("onStageAMove?.(caret)", "onStageAMove(caret)")
    s = s.replace("if (echoPending || editingActive) return;", "if (echoPending) return;").replace("[echoPending, editingActive, deactivated]", "[echoPending, deactivated]")
    s = cut(s, "  function enterStageB", "    const line = pdfLines[stageACaret.lineIdx] ?? pdfLines[0];")
    s = s.replace("    const line = pdfLines[stageACaret.lineIdx] ?? pdfLines[0];", '''  function handleEdit(action: StageAEdit) {
    if (pendingInputRef.current.length) pendingInputRef.current.push({ action });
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
  if (!line || deactivated) return null;''')
    start = s.index("    const echo = layoutEcho", s.index("export function InstantProseEditor"))
    s = s[:start] + "\n".join(line[2:] if line.startswith("  ") else line for line in s[start:].split("\n"))
    s = s.replace("enterStageB", "handleEdit").replace("onContextMenu?.(e,", "onContextMenu(e,")
    s = re.sub(r"^.*setImeComposingText.*\n", "", s, flags=re.M)
    s = s.replace("  RemoveFormatting,\n  Strikethrough,", "  RemoveFormatting,")
    s = s.replace("Anchor, CiteOption, LabelCategory", "Anchor, LabelCategory")
    s = re.sub(r'^import .*from "\./mathEdit";\n', "", s, flags=re.M)
    s = s.replace('import { useViewportSafe } from "./safeViewport";\n', "")
    s = re.sub(r"^const EMPTY_(MACROS|CITES|LABELS).*?\n", "", s, flags=re.M)
    s = cut(s, "type ProseNode", "function readBalancedBraces").replace("function readBalancedBraces", '''type ProseNode =
  | { kind: "text"; start: number; end: number }
  | { kind: "opaque" }
  | { kind: "style"; contentStart: number; children: ProseNode[] };

function readBalancedBraces''')
    s = s.replace('src: string, turbo = false): { nodes: ProseNode[]; supported: boolean; hasChips: boolean }', 'src: string): { nodes: ProseNode[]; supported: boolean }')
    s = s.replace("  let hasChips = false;\n", "").replace("if (turbo && ch", "if (ch").replace(", turbo);", ");")
    s = re.sub(r"^.*(?:if \(sub\.hasChips\)|hasChips = true|const inner = src\.slice|const keys = citeMatch).*?\n", "", s, flags=re.M)
    s = s.replace('kind: "text", text: buf,', 'kind: "text",')
    s = re.sub(r'nodes\.push\(\{ kind: "(math|cite|ref|raw)".*?\}\);', 'nodes.push({ kind: "opaque" });', s)
    s = re.sub(r'          const style = cmdName === "textbf"[\s\S]*?            : "italic";\n', "", s)
    s = re.sub(r'kind: "style",[\s\S]*?(?=contentStart:)', 'kind: "style", ', s)
    s = s.replace("return { nodes, supported, hasChips };", "return { nodes, supported };")
    s = s.replace("parseProseNodes(tex, true)", "parseProseNodes(tex)").replace("unsupported for visual mode", "unsupported for source caret mapping")
    return s


def main(s):
    s = s.replace("InPlaceParagraphEditor", "InstantProseEditor")
    s = s.replace('import { SAFE_MARGIN_PX, useViewportSafe }', 'import { SAFE_MARGIN_PX, useViewportSafe, ViewportSafe }')
    s = 'import { createPortal } from "react-dom";\n' + s
    s = cut(s, "    initialEditingActive?:", "    turboCaret?:")
    s = cut(s, "  const [inPlaceSync", "  const inPlaceSeq").replace("  const inPlaceSeq", '''  const proseEditor = useRef<ProseEditorControls>(null);
  const [plainProse, setPlainProse] = useState<{
    id: number; document: string; page: number; x: number; y: number; anchor: ParagraphEditAnchor;
  }>();
  const unavailableTurboDoc = useRef<string>(undefined);
  const inPlaceSeq''')
    s = cut(s, "  const inPlacePendingRenderRef", "  const turboChain")
    s = re.sub(r"^.*(?:setInPlaceSync|inPlacePendingRenderRef\.current = null|await inPlaceChain.current|proseEditor.current\?\.flush\(\)).*\n", "", s, flags=re.M)
    s = s.replace("Promise.all([turboChain.current, inPlaceChain.current])", "turboChain.current").replace("turboChain.current.then(() => inPlaceChain.current)", "turboChain.current")
    s = s.replace("const turboEnabled = turboAvailable", "const turboEnabled = unavailableTurboDoc.current !== doc?.tex_path && turboAvailable")
    s = s.replace("if (turboDraft.current === draft) {\n              turboDraft.current", "if (turboDraft.current === draft) {\n              unavailableTurboDoc.current = draft.document;\n              turboDraft.current")
    s = s.replace("original_snippet: original, replacement, show_remarks: false,", "original_snippet: original, replacement, show_remarks: false, force_pdflatex: true,")
    start = s.index("    const prefetch", s.index("  function saveDirectEdit"))
    end = s.index("  function typeReplaceFromSelection", start)
    old = s[start:end]
    body = old[old.index("        const res = await tracedDirectEdit"):old.index("      } catch (err)")].strip("\n")
    body = re.sub(r"^        editFinished.*\n", "", body, flags=re.M)
    body = cut(body, "        if (mountedPreview", "        const returnedState")
    body = cut(body, "        if (mountedPreview", "        setBubbleOpen")
    body = "\n".join(line[2:] for line in body.split("\n"))
    s = s[:start] + '''    lookupSeq.current++;
    prefetchedParaRef.current = null;
    setGrounded(undefined);
    void run("直接修改失败", async () => {
''' + body + '''
    });
  }

''' + s[end:]
    start = s.index("    prefetchedParaRef.current = null;\n    const [rx", s.index("  function typeReplaceFromSelection"))
    s = s[:start] + '''    saveDirectEdit(current, turboProseText(char));
  }

''' + s[s.index("  function prepareSuperpower", start):]
    s = s.replace('      if ("pdfCaret" in caret) {\n', '').replace('      } else {\n        ({ offset, tex } = caret);\n      }\n', '')
    start = s.index("        const pdfCaret = caret.pdfCaret;")
    end = s.index("\n    }\n", start)
    s = s[:start] + "\n".join(line[2:] for line in s[start:end].split("\n")) + s[end:]
    s = s.replace('editor && caret && "pdfCaret" in caret ? caret.pdfCaret : undefined', "editor ? caret?.pdfCaret : undefined")
    s = s.replace("clicked_word: string }) {\n    if (!doc?.build_id", "clicked_word: string; clientX: number; clientY: number }) {\n    if (!doc?.build_id")
    s = s.replace("    if (turboEnabled) setInPlacePara(undefined);", "    setInPlacePara(undefined);\n    setPlainProse(undefined);")
    start = s.index("      if (!turboDraft.current) traceTurbo", s.index("  function handleClickProse"))
    end = s.index("    }).catch", start)
    s = s[:start] + '''      if (turboDraft.current) {
        setInPlacePara({ id: reqId, page: info.page, x_bp: info.x_bp, y_bp: info.y_bp, anchor });
      } else {
        traceTurbo("fallback", turboEnabled ? "paragraph has no safe Turbo source caret" : "Turbo unavailable in this view", undefined, performance.now(), info.page);
        setPlainProse({ id: reqId, document: doc.tex_path, page: info.page, x: info.clientX, y: info.clientY + 8, anchor });
      }
''' + s[end:]
    start = s.index("  function commitInPlacePara")
    end = s.index("  async function importFigureFromDisk", start)
    s = s[:start] + '''  function commitPlainProse(replacement: string) {
    if (!plainProse || operation.current || doc?.tex_path !== plainProse.document) return;
    const { id, document, page, anchor } = plainProse;
    const edit_span = Array.isArray(anchor.edit_span) ? anchor.edit_span : [anchor.edit_span.start, anchor.edit_span.end];
    replacement = replacement.replace(/\\r\\n?|\\n/g, anchor.line_ending ?? "\\n");
    if (replacement === anchor.tex_snippet) {
      setPlainProse(undefined);
      return;
    }
    void run("原位修改失败", async () => {
      const result = await tracedDirectEdit(page, "plain-text paragraph edit", {
        tex_path: document, target_file: anchor.file, source_sha256: anchor.source_sha256,
        edit_span, original_snippet: anchor.tex_snippet, replacement, show_remarks: showRemarks, force_pdflatex: true,
      });
      setPlainProse(current => current?.id === id ? undefined : current);
      if (latest.current?.active_doc?.tex_path !== document) return;
      const returnedState = extractStudioState(result);
      if (returnedState) publish(returnedState);
      else await refresh("poll");
      const error = latest.current?.diagnostics?.first_error?.message;
      if (error) setFeedback({ text: "重编报错：" + error, error: true });
    });
  }

''' + s[end:]
    s = re.sub(r'^    const stageB.*\n', '', s, flags=re.M).replace("    const prose = stageA || stageB;\n", "")
    s = s.replace("if (!prose && nativeEditor", "if (!stageA && nativeEditor").replace('"cite" : "formula", prose)', '"cite" : "formula", stageA)')
    s = cut(s, "    if (stageB)", "    const nativeSelection")
    s = cut(s, "                  const pendingPara", "                }}\n                onClickProse")
    s = cut(s, "                    disabled={working}\n                    syncStatus", "                    turboCaret")
    s = s.replace("                    turboCaret={pageInPlace", "                    deactivated={pageInPlace.deactivated}\n                    turboCaret={pageInPlace")
    s = s.replace('onStageAEdit={turboEnabled && turboDraft.current?.id === pageInPlace.id\n                      ? (action, caret) => editStageA(pageInPlace.id, action, caret) : undefined}', 'onStageAEdit={(action, caret) => editStageA(pageInPlace.id, action, caret)}')
    s = s.replace("                    onCommit={commitInPlacePara}\n", "")
    s = cut(s, "                    onDissolveToStageA", "                    onContextMenu={(e, caretBp)")
    s = s.replace("                    onJumpPage={p => { if (p >= 1 && p <= count) goTo(p); }}\n", "")
    s = s.replace("if (!draft || draft.id !== id || draft.failed) return false;", "if (!draft || draft.id !== id || draft.failed) return true;")
    s = s.replace("            if (value === \"annotate\") setInPlacePara(undefined);", '''            if (value === "annotate") {
              setInPlacePara(undefined);
              setPlainProse(undefined);
            }''')
    s = s.replace("          </main>", '''            {plainProse && plainProse.document === doc?.tex_path && interactionMode === "edit" &&
              createPortal(
                <ViewportSafe key={plainProse.id} position={plainProse} role="dialog" aria-label={t("编辑段落")}
                  style={{ left: plainProse.x, top: plainProse.y }}
                  className="fixed z-50 w-72 max-w-[calc(100vw-48px)] max-h-[calc(100vh-48px)] overflow-auto rounded-lg border bg-popover p-3 text-foreground shadow-lg"
                  onKeyDown={event => {
                    if (event.key === "Escape" && !event.nativeEvent.isComposing && !working) {
                      event.stopPropagation();
                      setPlainProse(undefined);
                    }
                  }}>
                  <form onSubmit={event => {
                    event.preventDefault();
                    commitPlainProse(String(new FormData(event.currentTarget).get("paragraph")));
                  }}>
                    <Textarea name="paragraph" aria-label={t("段落 LaTeX 源文")} defaultValue={plainProse.anchor.tex_snippet}
                      autoFocus rows={3} spellCheck={false} disabled={working} className="min-h-0 resize-none font-mono text-xs"
                      onKeyDown={event => {
                        if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
                          event.preventDefault();
                          event.currentTarget.form?.requestSubmit();
                        }
                      }} />
                    <div className="mt-2 flex justify-end gap-2">
                      <Button type="button" variant="ghost" size="sm" disabled={working} onClick={() => setPlainProse(undefined)}>{t("取消")}</Button>
                      <Button type="submit" size="sm" disabled={working}>{t("确认")}</Button>
                    </div>
                  </form>
                </ViewportSafe>, document.body)}
          </main>''', 1)
    return s


edit("web/src/lib/proseEdit.tsx", prose)
edit("web/src/main.tsx", main)
edit("web/src/components/PdfPageSurface.tsx", lambda s: s
     .replace("clicked_word: string }) => void", "clicked_word: string; clientX: number; clientY: number }) => void")
     .replace('clicked_word: clickedWord });', 'clicked_word: clickedWord, clientX: event.clientX, clientY: event.clientY });')
     .replace('clicked_word: "" });', 'clicked_word: "", clientX: event.clientX, clientY: event.clientY });'))
