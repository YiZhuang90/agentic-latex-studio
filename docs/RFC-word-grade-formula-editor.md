# RFC (v2): Word-Grade In-App Formula Editor Powered by MathLive (MIT)

- **Date**: 2026-12-05 (Revised v2 post Claude Code **Fable 5.2** review)
- **Project**: Agentic LaTeX Studio (`D:\Projects\latex-studio`)
- **Review Record**: [REVIEW-fable-formula-editor-rfc.md](./REVIEW-fable-formula-editor-rfc.md)
- **Goal**: Replace external equation editors (MathType, AxMath, LyX, Overleaf) with a true **Word-Equation-grade 2D WYSIWYG formula editor** directly inside Agentic LaTeX Studio, while maintaining 100% offline single-file HTML packaging, strict lossless LaTeX round-tripping (`\Rey`, `\De`, `align`, `\label`), and `~40 ms` live XeTeX preview.

---

## Revision Summary (Post-Fable 5.2 Review)

Fable 5.2 audited our RFC against the codebase and ran live Playwright benchmarks on `mathlive@0.111.4` across 170 LaTeX snippets. Every Must-Fix finding has been incorporated directly into v2 below:
1. **Corrected Codebase Symbols (F9-cite / F18)**: Formula editor lives in `web/src/lib/mathEdit.tsx` (`VisualMathEditor`), NOT `proseEdit.tsx`; popover hosts are **two** Radix `PopoverContent` instances (`web/src/main.tsx` direct-edit popover + insert-formula popover); `handleShortcut` already guards `contenteditable="true"` (`<math-field>`).
2. **Iframe Origin & CSP Hardening (F1, F2, F3)**:
   - Install a synchronous `window.mathVirtualKeyboard` stub **before** importing `mathlive` to prevent `SyntaxError: Invalid target origin 'null'` in sandboxed iframes (F2);
   - Strip MathLive's 3 harmless `console.error` documentation URLs (`npmjs.com/package/aws-sdk`, `esm.run/@cortex-js/compute-engine`) during Vite build so the strict external-URL guardrail stays intact (F1);
   - Declare/verify explicit CSP `font-src data:` metadata in `server/mcp_server.py` (or probe `[...document.fonts].map(f => f.status)` + `securitypolicyviolation` in live sidecar as Milestone 0 before enabling Phase 3.1) (F3).
3. **Strict Lossless LaTeX & Display-Equation Contract (F8, F9, F10, F11, F12)**:
   - Per-environment contract across all 12 `_MATH_ONLY_ENVS` (`equation`, `align`, `gather`, `multline`, etc.): extract/strip outer `\label`/`\tag` cleanly for single-equation environments; pass multi-line `align`/`gather` only through safe round-trip paths;
   - Keep `VisualMathEditor`'s **visual-safe gate**: auto-open in raw **TeX mode** whenever `mf.errors.length > 0`, pre-flight round-trip fails, or unsupported commands/multi-row comments are detected;
   - **Pre-Save Output Linter**: block Confirm while `\placeholder` exists; curate `inlineShortcuts` (`dx`, `Re`, `xx`, `oo` disabled); handle `dx`/`\mathrm` cleanly;
   - **Fix `extract_math_macros` (`server/synctex_engine.py`)**: return macro arity (`arg_count`), stop seeding undefined `\Rey`/`\Real`/`\Imag` into documents that never defined them; pass exact `args` metadata to MathLive (and note that preserving unexpanded macros comes from reading `mf.getValue("latex-without-placeholders")`, NOT `expand: false`);
   - **Explicit State Machine & Dirty Guard**: capture baseline `mf.getValue("latex-without-placeholders")` immediately after `setValue(src, { mode: "math" })` + `mf.resetUndo()`; edits in raw TeX save verbatim; toggling TeX -> Visual without edit returns original `.tex`.
4. **Explicit Keyboard, Suggestion-Popover & Sticky Layout Wiring (F15, F16, F17, F18)**:
   - Capture-phase `keydown` listener intercepts `Ctrl+Enter`/`Enter` to Confirm (not inserting `\displaylines`), blocks Radix `onEscapeKeyDown` during MathLive suggestion/IME composition;
   - Handle `#mathlive-suggestion-popover` (`onInteractOutside` ignores clicks inside `#mathlive-suggestion-popover`);
   - Sticky top `<math-field>` + Confirm row so tall matrices never scroll the Confirm button out of view; keep draft on transient `window blur`.
5. **Startup Cost & Font Subsetting Decision (§4, F7)**:
   - Keep all 20 KaTeX `.woff2` fonts (dropping families triggers MathLive selection-highlight bug F7 and only saves ~107 KB);
   - Accept ~140 ms cold parse as baseline (`~2.20 MiB` `< 3 MiB` cap, 22% of host `10 MiB` limit), with optional Milestone-1 lazy `<script>` injection only if cold-open telemetry warrants it.
6. **Playwright Test Migration & Sandboxed CSP Harness (F20)**:
   - Explicit `<math-field>` test patterns (delayed post-focus `pressSequentially`, `evaluate(el => el.getValue(...))`, migrating legacy `#direct-edit-input` / `"公式项 N"` tests cleanly) + sandboxed CSP iframe verification checking `document.fonts`.

---

## 1. Empirical Boundary Measurements (Verified 2026-12-05)

| Metric | Measured Value | Host / Policy Limit | Verdict |
| :--- | :--- | :--- | :--- |
| Antigravity MCP App `ui://` HTML limit (`mcp-app-development` skill L31, L273) | **`10 MiB` (`10,485,760` B)** | `10 MiB` (`1 MiB` applies only to trajectory `CallToolResult`) | **PASS** |
| Current `dist/app.html` | `1,022,779` B (`0.98 MiB`) | `10 MiB` | — |
| `mathlive@0.111.4` (`mathlive.min.mjs`) | `846,701` B (MIT) | `~140 ms` cold JS eval | **PASS** |
| `mathlive-fonts.css` | `3,012` B (MIT) | No `mathlive-static.css` needed | **PASS** |
| All 20 KaTeX `.woff2` fonts (keep all 12 families per F7) | `259,792` B raw -> `~346 KB` base64 (SIL OFL 1.1) | Inlined by Vite (`data:font/woff2`) | **PASS** |
| **Projected `dist/app.html` (100% offline)** | **`~2.15–2.25 MiB`** (`< 3 MiB` cap) | **`10 MiB`** (~22% of host cap) | **PASS** |
| Zero `fetch()` / external network calls | Verified with `fontsDirectory = null`, `soundsDirectory = null` | Strict offline CSP | **PASS** |

> **Milestone 0 Pre-Flight Check**: Before wiring UI changes, probe live Antigravity sidecar once with a minimal resource or debug check for `window.origin`, `[...document.fonts].map(f => f.status)`, and any `securitypolicyviolation` events under host CSP, adding explicit `_meta.ui.csp` if needed.

---

## 2. Current Formula Editor Deficiencies (Target Scope)

1. **Discrete Slot Model vs Unified 2D Math Cursor**: Disconnected dashed boxes prevent smooth arrow navigation, cross-term drag selection/copy, Word-style linear auto-convert (`a/b`+Space, `x^2`, `\alpha`+Space, auto-sizing parentheses), `Tab` jumping, structural `Backspace`, and local `Ctrl+Z`.
2. **Missing Core Academic Structures**: Interactive `pmatrix`/`bmatrix`, piecewise `cases`, multi-line `align` alignment, `\sum`/`\int`/`\lim` limits, partial derivatives, and physics accents (`\vec`, `\hat`, `\bar`, `\dot`, `\underbrace`).
3. **Custom Manuscript Macro Bugs (`server/synctex_engine.py`, `web/src/lib/mathEdit.tsx`)**:
   - `\tau_c`, `\Rec` display raw underscores instead of real subscripts;
   - `Re` duplicated in ribbon;
   - `extract_math_macros` currently skips macros with arguments and injects undefined `\Rey`, `\Real`, `\Imag` into every manuscript!
4. **Missing Display-Equation Controls**: Numbered/unnumbered toggle (`equation` <-> `equation*`, `align` <-> `align*`), inline `\label{eq:...}`, and `+ align row`.

---

## 3. Revised Architecture (Zero-Trap Design)

### 3.1 Core Engine & Boot Guardrails (`web/src/lib/mathEdit.tsx`, `web/vite.config.ts`)
1. **Virtual Keyboard Opaque-Origin Stub (F2)**:
   - Install a synchronous no-op `window.mathVirtualKeyboard` stub BEFORE importing `mathlive` so opaque `"null"` origins inside sandboxed iframes never throw `SyntaxError` on `window.top.postMessage`.
2. **Offline Fonts & Styles (F1, F3, F6, F7)**:
   - Import `"mathlive"` + `"mathlive/fonts.css"` with `MathfieldElement.fontsDirectory = null` and `MathfieldElement.soundsDirectory = null`.
   - Keep **all 20 KaTeX `.woff2` fonts** inlined via Vite (`--ML__static-fonts` fallback verified only if needed).
   - In `vite.config.ts`: update bundle size cap to `3 * 1024 * 1024` (`3 MiB`), strip MathLive's 3 harmless `console.error` documentation URLs (`aws-sdk`, `cortex-js`) in a Rollup/Vite transform hook, and keep the strict zero-external-URL assertion intact.
3. **Shadow DOM & Radix Popover Coexistence (F14, F15, F16, F17, F18)**:
   - Capture-phase `keydown` handler on `<math-field>`:
     - `Ctrl+Enter` (or plain `Enter` when no suggestion menu is open) triggers Confirm (`preventDefault()`, preventing `\displaylines`);
     - `Esc` closes autocomplete/LaTeX sub-mode first before allowing Radix popover dismissal.
   - Radix `PopoverContent` (`main.tsx` edit host AND insert host):
     - `onInteractOutside`: ignore clicks targeting `#mathlive-suggestion-popover` so clicking autocomplete suggestions never closes the editor;
     - Sticky top `<math-field>` + `TeX` toggle + `确认` row, scrollable categorized ribbon below within `max-h-[var(--radix-popover-content-available-height)]` and `24px` collision padding;
     - Preserve uncommitted formula draft across transient `window blur` (only discard on explicit Cancel/Esc/confirm).

### 3.2 Lossless LaTeX Round-Trip & Safety Gate (`server/synctex_engine.py`, `web/src/lib/mathEdit.tsx`)
1. **Server Macro Extraction Fix (F11)**:
   - Extend `extract_math_macros` to parse `\newcommand`/`\renewcommand` **arity (`arg_count`)**, `\DeclareMathOperator`, and `\def`;
   - Return structured macro descriptors `{ body, args }` per document;
   - **Remove** unconditionally seeded `\Rey`, `\Real`, `\Imag` unless actually defined in the manuscript's preamble!
   - Configure MathLive `mf.macros` with accurate `args` count so `\pd{u}{t}` / `\Rey` render accurately as atomic units and never compile-break into `\vecu`; preserve original macro names by reading `"latex-without-placeholders"` (which leaves custom macros unexpanded).
2. **Display Environment Contract Across All 12 `_MATH_ONLY_ENVS` (F8)**:
   - **Single-equation wrappers** (`equation`, `equation*`, `\[...\]`, `$$...$$`, single-line `displaymath`): strip outer `\label{...}` / `\tag{...}` cleanly into the dedicated inline `\label` control and pass clean inner math expression via `setValue(inner, { mode: "math" })`.
   - **Multi-line / aligned wrappers** (`align`, `align*`, `gather`, `gather*`, `multline`, `multline*`, `eqnarray`, `flalign`, `alignat`): pass full `\begin{env}...\end{env}` only if MathLive round-trips every `&`, `\\`, and `\label` cleanly without escaping `&` -> `\&`; otherwise cleanly auto-route to the Visual-Safe TeX fallback (or structured row-by-row editor).
3. **Visual-Safe Gate & Pre-Save Linter (F9, F10, F12)**:
   - **Visual-Safe Gate**: On open, run `setValue(src, { mode: "math" })` + check `mf.errors`. If `mf.errors.length > 0`, source contains inline `%` comments, or exotic unparsed macros appear, automatically open in **TeX raw mode** (user sees clean monospace TeX rather than red unknown glyphs!).
   - **Curated Shortcuts**: Disable error-prone auto-substitutions in `mf.inlineShortcuts` (`dx` -> `\differentialD x`, `Re` -> `\operatorname{Re}`, `xx`, `oo`) so physics variables `dx`, `Re` type naturally.
   - **Pre-Save Linter**: Block Confirm (with crisp inline hint) if `mf.getValue("latex")` still contains unfilled `\placeholder` boxes!
   - **Dirty State Machine**: Record `baseline = mf.getValue("latex-without-placeholders")` + call `mf.resetUndo()` after programmatic `setValue`. Only emit `.tex` writes when modified in the active surface; TeX -> Visual -> Confirm with no visual change preserves exact original `.tex`.

### 3.3 Word-Grade UI & Credits (`web/src/lib/mathEdit.tsx`, `web/src/components/SettingsDialog.tsx`)
- **Primary Quick Row**: Fraction (`a/b`), Sup/Sub, Radical (`√`), Auto-Sizing Parens (`()`), Partial Derivative (`∂/∂x`), Sum/Integral with limits (`∑`, `∫`), Accent quick picker (`vec`/`hat`/`bar`/`dot`), Matrix/Cases/Align picker, and Operators.
- **Tabbed Drawer**: **稿件宏 (Document Macros)** (deduplicated, visually rendered true subscripts via math font + macro tooltips), **希腊与物理**, **修饰与结构**.
- **Display Footer**: Numbering toggle (`equation` <-> `equation*` / `align` <-> `align*`), inline `\label{eq:...}`, `+ align row`.
- **Settings Credits**: Add `MathLive (MIT) & KaTeX Fonts (SIL OFL 1.1)` cleanly in `SettingsDialog -> About`.

---

## 4. Phased Execution & Verification Plan
- **Milestone 0 (5 min Live Probe)**: Probe real Antigravity sidecar `window.origin`, CSP font loading (`font-src data:`), and cold load timing.
- **Phase 3.1 (Core Word-Grade MathLive Integration)**: Implement §3.1–§3.3, migrate existing math Playwright tests to `<math-field>` helpers, add sandboxed CSP test + custom `\Rey`/`\Rec` lossless round-trip + Word `a/b` fraction + dirty-flag + pre-save `\placeholder` guard tests, verify `dist/app.html < 3 MiB` and `100%` Python/JS/Playwright pass.
- **Phase 3.2 (Agentic Polish)**: Debounced live PDF column-overflow preview while editing + 1-click "Natural Language / Screenshot -> 2D Formula" AI helper.
