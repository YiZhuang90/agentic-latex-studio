# Review: `docs/RFC-word-grade-formula-editor.md`

**Verdict: not ready to code — revise first.** MathLive is a workable engine and the 10 MiB budget is fine, but the RFC's "PASS" rows and "100% lossless" claims do not hold as written. I found nine must-fix items: one build break, one possible dead-on-arrival failure in the host iframe, and several ways to write broken LaTeX into the `.tex`.

How I checked: I read the five files, then ran `mathlive@0.111.4` from npm in headless Chromium (Playwright 1.60). The package was unpacked to a temp directory; nothing was installed or edited in the repo. Antigravity's real CSP and iframe origin are not in the repo, so those two points remain unverified.

One correction up front: the formula editor is in `web/src/lib/mathEdit.tsx` (`VisualMathEditor`, line 1228), not `proseEdit.tsx`. `isEditableTarget` (RFC L76) does not exist anywhere in `web/src`.

## 1. CSP, Shadow DOM, iframe, font inlining

- **F1 [Must] Build fails on the URL guard.** `mathlive.min.mjs` contains `https://www.npmjs.com/package/aws-sdk` (twice) and `https://esm.run/@cortex-js/compute-engine` (once), all in `console.error` strings. The escape list at `web/vite.config.ts:29` covers only w3.org, json-schema.org and react.dev, so the check at `:34-37` will throw. RFC L41 ("keep the strict check intact") is impossible as written; strip those strings in a `transform` hook or extend the escape list.
- **F2 [Must] Opaque-origin iframe kills MathLive.** In an iframe, MathLive replaces `window.mathVirtualKeyboard` with a proxy that calls `window.top.postMessage(msg, window.origin)`. In a `sandbox="allow-scripts"` iframe, `window.origin` is `"null"`, which throws `SyntaxError: Invalid target origin 'null'`; the field never mounts and typing does nothing. Defining a stub `window.mathVirtualKeyboard` before MathLive loads fixed it completely in my test. `mathVirtualKeyboardPolicy = "manual"` (RFC L42) does not help.
- **F3 [Must] Font PASS (RFC L19) is unverified.** Under the MCP Apps default CSP as I recall it (`default-src 'none'`, no `font-src`), all 20 `data:` fonts were blocked. There is no JS error, only `securitypolicyviolation` events, and the field renders in fallback fonts. With `font-src data:` added, everything loads. `server/mcp_server.py:56-57` declares no CSP metadata, so check `window.origin` and `[...document.fonts].map(f => f.status)` in the live sidecar before committing.
- **F4 [OK] No fetch.** With `fontsDirectory = null` and `soundsDirectory = null` there were zero `fetch()` calls and zero external requests.
- **F5 [OK, one dependency] Stylesheets.** `new CSSStyleSheet()` and `adoptedStyleSheets` work even under `style-src 'none'`. MathLive's inline `style=""` attributes do need `style-src 'unsafe-inline'`; without it layout and selection break.
- **F6 [OK] Vite config.** No `assetsInlineLimit` change is needed. `vite-plugin-singlefile` 2.3.4 already sets `assetsInlineLimit = () => true` and `cssCodeSplit = false`; the three existing fonts in `web/src/index.css:3-22` go through the same path. `import "mathlive/fonts.css"` is enough; `mathlive-static.css` (RFC L16) is not needed.
- **F7 [Must if fonts are subset].** MathLive marks fonts ready only when all 12 KaTeX families are in `document.fonts`. With five families dropped, the selection highlight never rendered. Setting `--ML__static-fonts: 1` on `:root` fixed it.

## 2. LaTeX round-trip

I ran 170 snippets through `setValue(src, {mode:"math"})` then `getValue("latex-without-placeholders")`: 111 came back exact, 29 differed in whitespace only, 30 changed.

| Input | Output | Severity |
|---|---|---|
| `x&=1\\y&=2` (align body) | `x\&=1\\y\&=2` | Corrupts every align |
| `\begin{equation}E=mc^2\label{eq:e}\end{equation}` | `\begin{align}E=mc^2\label{eq:e} & \end{align}` | Wrong environment |
| `\vec u` with a registered 1-arg macro | `\vecu` | Compile error |
| `\bm{u}`, `\boldsymbol{u}` | `\mathbf{u}` | Silent meaning change |
| `a % comment\n+ b` | `a+b` | Comment deleted |
| typing `dx` | `\differentialD x` | Not LaTeX |
| typing `Re` | `\operatorname{Re}` | Fights `\Rey` |
| Ctrl+Enter | `\displaylines{ab\\ }` | Not amsmath |
| inserted `\frac{#@}{#?}`, left empty | `\frac{}{}` | Compiles, wrong |
| `x_i^2`, `x^{2}`, `Re \approx 2040` | `x_{i}^2`, `x^2`, `Re\approx2040` | Diff churn only |

- **F8 [Must] Display equations need a defined contract.** `math_inner` is the whole environment body including `\label`, `\tag`, `\nonumber` and `&` (`server/synctex_engine.py:2225-2232`). Feeding that to MathLive gives the first row above; feeding a whole `equation` gives the second. Whole `align`, `gather`, `multline` and `eqnarray` environments did round-trip, with per-row `\label` and `\nonumber` kept in place. The RFC must say what is fed for each of the 12 environments in `_MATH_ONLY_ENVS` (`:1048-1051`), and how per-row labels survive given the single label chip at RFC L67.
- **F9 [Must] Keep a visual-safe gate.** The current editor opens in TeX mode when its parser can't handle the source (`mathEdit.tsx:1240-1242`, `:1613`). The RFC drops this. 28 of the 170 inputs render as red "unknown command" (`\label`, `\tag`, `\SI`, `\ref`, `\eqref`, `\dots`, `\substack`, `{\rm d}`). They are preserved verbatim, but the editor should open in TeX mode when `mf.errors` is non-empty or a round-trip check fails.
- **F10 [Must] Lint the output before saving.** Block Confirm while `getValue("latex")` contains `\placeholder`, rather than stripping it. Reject commands that were not in the input, the ribbon, or the document macros. Curate `inlineShortcuts` so `dx`, `Re`, `xx`, `oo` do not fire.
- **F11 [Must] Macro bridge is incomplete server-side.**
  - `extract_math_macros` skips every macro with arguments (`synctex_engine.py:688-691`, `:695`) and ignores `\def` and `\DeclareMathOperator`. The response therefore needs an argument count.
  - It seeds `\Rey`, `\Real`, `\Imag` into every document, defined or not (`:16-20`, `:674`). The ribbon would offer macros that don't compile.
  - Zero-arg and braced-arg macros did round-trip exactly (`\Rey`, `\Rec^2`, `\avg{u}`, `\pd{u}{t}`) and behave as atomic units.
  - `expand: false` is not what preserves them: only `"latex-expanded"` expands, so RFC L49-52 should be reworded.
- **F12 [Must] Specify the dirty flag.**
  - Take the baseline as `mf.getValue()` immediately after the initial `setValue`, and compare content rather than counting `input` events.
  - If the user last edited in TeX mode, save the textarea verbatim and never pass it through MathLive.
  - A TeX → visual → Confirm path with no visual edit must return the original string.
  - Sync the two surfaces only on toggle; "instant sync" (RFC L58) would rewrite the textarea while typing.
  - Always pass `{mode:"math"}` to `setValue`. In one run without it, 133 inputs came back wrapped as `\text{\textbackslash frac…}`; I could not isolate the trigger.
  - Call `mf.resetUndo()` after each programmatic `setValue`. Without it, Ctrl+Z undid a programmatic load and went back past the initial one.
- **F13 [Nice]** Multi-line source collapses to one line on any visual edit, which coarsens SyncTeX line mapping for that equation.

## 3. Interaction conflicts

- **F14 [OK] `handleShortcut` already behaves.** The `<math-field>` host carries `contenteditable="true"` and keydown is retargeted to it, so the Backspace/Delete guard (`main.tsx:3008`) and the `nativeEditor` guard (`:3032`) both match. MathLive prevents default on Ctrl+Z/Y, so `getShortcut` returns nothing (`shortcuts.ts:52`). Ctrl+B/I/U and Ctrl+, are stopped by `:3036`. Ctrl+S still flushes autosave (`:3020-3023`), which is fine. The `composedPath()` change at RFC L76 is unnecessary; add a regression test instead, since this relies on a MathLive attribute.
- **F15 [Must] Enter and Escape need explicit wiring.**
  - Ctrl+Enter inserts `\displaylines`. A capture-phase keydown listener on the host with `preventDefault` stopped it.
  - Plain Enter fires `change`, but so does blur, so Confirm must not hang off `change`.
  - Escape in math mode switches MathLive into LaTeX mode.
  - The Radix popover at `main.tsx:3917` has no `onEscapeKeyDown`, so I expect one Escape to close the whole editor, including during IME composition or a `\alpha` suggestion.
- **F16 [Must] Click-outside.** The autocomplete list is `#mathlive-suggestion-popover`, appended to `document.body` (fixed, z-index 100), outside the Radix content. I expect clicking a suggestion to dismiss the editor. Add `onInteractOutside` handling or set `popoverPolicy = "off"`.
- **F17 [Should] Window blur discards the draft.** Clicking the parent frame fired `blur` in the iframe; `deactivate` (`main.tsx:3125-3139`) then calls `setGrounded(undefined)`. That is today's behaviour, but losing a matrix because you clicked the chat box is much worse. Keep the draft per anchor id.
- **F18 [Should] Layout.** The host is a Radix `PopoverContent`, not `ViewportSafe` (RFC L57). It is `w-[min(28rem,calc(100vw-48px))]` with `max-h-[var(--radix-popover-content-available-height)] overflow-auto` (`main.tsx:3929-3931`). A tall `cases` plus ribbon, drawer and footer will scroll Confirm out of view; make the field row sticky and give a height budget. The insert popover at `main.tsx:4116-4187` is a second host with its own label input and needs the same treatment.
- **F19 [Nice] IME.** Composition works, but a committed `中` lands in math mode as a bare character; wrap CJK in `\text{}`.
- **F20 [Must for the test plan] Playwright traps.**
  - Keys typed right after `focus()` or `click()` were dropped (0 ms: all lost; 50 ms: partly; 300 ms: fine).
  - `inputValue()` throws; `fill()`, `pressSequentially` and `keyboard.insertText` work. Read values with `evaluate(el => el.getValue("latex"))`.
  - Existing tests depend on `#direct-edit-input`, "公式项 N" and `inputValue()` (`mathEdit.tsx:982-987`, `ui_regression.mjs:1725-1728`).
  - The harness iframe is same-origin and unsandboxed (`ui_regression.mjs:26`), so it cannot catch F2 or F3. Add a sandboxed, CSP-header variant and assert on `document.fonts` status.

## 4. Bundle size and startup

- **Size is fine.** 1,022,780 B today, plus 846,701 JS, 346,392 base64 fonts and 3,012 CSS, is about 2.12 MiB before Vite re-minifies. I did not run a build.
- **Startup is the real cost.** Evaluating `mathlive.min.js` took 136–147 ms per cold load on this laptop, which may be battery-throttled, plus about 10 ms for first mount. I did not measure the current app's own startup for comparison.
- **`import()` will not defer it.** The plugin sets `inlineDynamicImports: true` for Vite 6.4.6, and Rollup documents that an inlined dynamic module executes at startup. Every sidecar open pays for it.
- **True deferral is possible.** Ship MathLive as inert text and inject it as an inline script on first formula open. This works under `script-src 'unsafe-inline'` but not under nonce or hash policies, so it depends on F3's host check.
- **Don't subset fonts.** Dropping Fraktur, SansSerif, Script and Typewriter saves about 107 KB of base64 (roughly 5% of the file) and brings in F7. Fonts cost no script time, and only 5 of 20 faces actually loaded in my runs.

## 5. Recommendations

**Must-fix before coding**
1. Probe the live Antigravity sidecar for `window.origin`, font status and CSP violations (F3), and make the keyboard stub mandatory (F2).
2. Resolve the URL guard (F1) and state the measured startup cost with a decision on deferral (§4).
3. Write the display-equation contract per environment, including per-row labels (F8).
4. Keep the visual-safe gate and add the output lint, placeholder block and shortcut curation (F9, F10).
5. Extend `extract_math_macros` for arguments and stop offering undefined defaults (F11).
6. Specify the dirty-flag and TeX-mode state machine, `mode:"math"`, and `resetUndo()` (F12).
7. Wire Enter, Ctrl+Enter, Escape and click-outside explicitly (F15, F16).
8. Rewrite the test plan around F20 and list the existing tests that must migrate.
9. Fix the file references (`mathEdit.tsx`, Radix popover, no `isEditableTarget`).

**Nice-to-have**
- Draft persistence across blur (F17), sticky Confirm row and height budget (F18).
- CJK auto-wrap in `\text{}` (F19); preserve source line breaks (F13).
- Tune smart-typing to Word habits: `e^x+1` currently gives `e^{x+1}` and `(a+b)/c` gives `\frac{\left(a+b\right)}{c}`.
- Regression test for F14.
- Credits: I found no existing license block in `main.tsx`. MIT and OFL both require their notices to travel with the bundle, so RFC L78 is new UI work.

The three probe scripts and their JSON output are in `%LOCALAPPDATA%\Temp\ml_review_scripts\` if you want to lift cases into `ui_regression.mjs`. I did not write to `docs/REVIEW-fable-formula-editor-rfc.md`, which is still empty.
