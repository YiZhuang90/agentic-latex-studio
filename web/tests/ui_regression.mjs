// From web/: npm ci && npx playwright install chromium && npm run build && npm run test:ui
import assert from "node:assert/strict";
import { once } from "node:events";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { after, before, test } from "node:test";
import { setTimeout as pause } from "node:timers/promises";
import { chromium } from "playwright";

const bundle = await readFile(new URL("../../dist/app.html", import.meta.url));
const repository = "https://github.com/YiZhuang90/agentic-latex-studio";
const texPath = "C:/ui-regression/main.tex";
const reloadNotice = /后端服务需要重载。.*Plugins Manager.*关闭并重新开启 latex-studio.*极速实时引擎的撤销/;
const pixel = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a/qQAAAAASUVORK5CYII=";

// Serve the real bundle inside an iframe so the SDK uses its normal postMessage transport.
const host = sandbox => `<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,">
<style>body { margin: 0 } iframe { display: block; width: 100vw; height: 100vh; border: 0 }</style>
<script>
  window.addEventListener("message", async event => {
    const frame = document.querySelector("iframe");
    const request = event.data;
    if (event.source !== frame.contentWindow || event.origin !== ${sandbox ? '"null"' : "location.origin"} || request?.id == null) return;
    const reply = await window.replyToMcp(request);
    event.source.postMessage({ jsonrpc: "2.0", id: request.id, ...reply }, ${sandbox ? '"*"' : "event.origin"});
  });
</script><iframe ${sandbox ? 'sandbox="allow-scripts" src="/sandbox-app.html"' : 'src="/app.html"'} title="Studio"></iframe>`;
const sandboxProbe = `<script>
  const offline = window.offlineProbe = { fetches: [], csp: [] };
  const fetch = window.fetch;
  window.fetch = (...args) => { offline.fetches.push(String(args[0])); return fetch(...args); };
  window.addEventListener("securitypolicyviolation", event => offline.csp.push({
    directive: event.violatedDirective, blocked: event.blockedURI, line: event.lineNumber,
  }));
</script>`;
const server = createServer((request, response) => {
  response.setHeader("Content-Type", "text/html; charset=utf-8");
  if (request.url === "/") response.end(host(false));
  else if (request.url === "/sandbox") response.end(host(true));
  else if (request.url === "/sandbox-app.html") {
    response.setHeader("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'");
    response.end(bundle.toString("utf8").replace(/<head>/i, "<head>" + sandboxProbe));
  }
  else if (request.url === "/app.html") response.end(bundle);
  else response.writeHead(404).end();
});
let browser;
let origin;

before(async () => {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  origin = `http://127.0.0.1:${server.address().port}`;
  browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE });
});

after(async () => {
  try {
    await browser?.close();
  } finally {
    if (server.listening) await new Promise((resolve, reject) => {
      server.close(error => error ? reject(error) : resolve());
    });
  }
});

// `turbo` serves frames that the test releases one at a time. `paragraph` resolves direct-edit clicks.
function mockMcp({ apiVersion, theme = "light", turbo = false, wordBox = [40, 45, 88, 58], paragraph, words, field,
                   actionFrames = false, existingAnnotations = [], reviewAnnotations, insertAnchor, heading, figures, documentClass,
                   message = false, diagnostics = null, fixDiagnostics, initialAvailability = turbo, deferFigureEdit = false,
                   deferTurboRender = false, undoFrame, syncRects }) {
  let seq = 1;
  let mode = "normal";
  let word = "Sample";
  const directEdits = [];
  const healthChecks = [];
  const flushes = [];
  const compiles = [];
  let health = { turbo_available: turbo, turbo_status: turbo ? "ready" : "offline",
    detail: turbo ? "" : "runtime_unavailable" };
  const insertLookups = [];
  const insertions = [];
  const turboRequests = [];
  const turboRenders = [];
  const historyRequests = [];
  const unexpected = [];
  const lookups = [];
  const annotations = [];
  const annotationMutations = [];
  const remarkActions = [];
  const messages = [];
  const messageMetadata = [];
  const figureEdits = [];
  let finishFigureEdit;
  const pdfImports = [];
  const exports = [];
  let showRemarks = false;
  let remark = "Check this derivation";
  const buildId = () => `build-${seq}`;
  const marks = () => showRemarks && remark ? [{ id: "rem_1", file: texPath, line: 1, text: remark, page: 1,
    rects_bp: [[105, 45, 177, 58]], union_box_bp: [105, 45, 177, 58] }] : [];
  const state = (changed = true) => ({
    ...(apiVersion === undefined ? {} : { backend_api_version: apiVersion }),
    state_seq: seq,
    changed,
    stale_source: false,
    build_in_progress: false,
    workspace_dir: "C:/ui-regression",
    available_tex_files: [texPath],
    turbo_available: initialAvailability,
    active_doc: {
      tex_path: texPath, doc_mode: mode, build_id: buildId(), page_count: 1,
      page_sizes_bp: [[300, 400]], page_fps: [buildId()], timing_ms: 15, show_remarks: showRemarks,
      turbo_remarks: showRemarks && actionFrames,
      document_class: documentClass,
    },
    rendered_remarks: marks(), rendered_figures: figures, annotations: existingAnnotations,
    diagnostics,
    focus_target: null,
    text_layer: [words ?? [[...wordBox, word]]],
  });
  const ok = structuredContent => ({ result: { content: [], structuredContent } });
  const error = text => ({ result: { content: [{ type: "text", text }], isError: true } });
  const actionFrame = args => ({ ok: true, turbo: true, page: args.page, png_b64: pixel.split(",")[1], page_count: 1,
    dpi: 144, show_remarks: showRemarks, remarks_count: Number(!!remark), rendered_remarks: marks(), text_lines: [] });

  function reply(request) {
    if (request.method === "ui/initialize") return { result: {
      protocolVersion: request.params.protocolVersion,
      hostInfo: { name: "UI regression host", version: "1.0.0" },
      hostCapabilities: message ? { message: {} } : {},
      hostContext: { theme },
    } };
    if (request.method === "ui/message" && message) {
      messages.push(request.params.content[0].text);
      messageMetadata.push(request.params._meta);
      return { result: {} };
    }
    const { name, arguments: args = {} } = request.params ?? {};
    if (request.method === "tools/call") {
      switch (name) {
        case "latex_studio_app_get_state": return ok(state(args.since_seq !== seq));
        case "latex_studio_app_render_page": return ok({
          build_id: args.build_id, page: args.page, page_fp: args.build_id,
          view_epoch: args.view_epoch, data_uri: pixel,
        });
        case "latex_studio_app_project": return ok({ projects: [] });
        case "latex_studio_app_checkpoints": return ok({ entries: [] });
        case "latex_studio_app_proofread": return ok({ status: "idle" });
        case "latex_studio_app_fix_diagnostics": return ok(fixDiagnostics(args));
        case "latex_studio_app_export":
          exports.push(args);
          return ok({ status: "ok", mode: args.mode, output_path: "C:/ui-regression/export.pdf",
            size_bytes: 100, file_count: 1, figure_count: 0, included_files: [], has_bbl: false, warnings: [] });
        case "latex_studio_app_action":
          if (args.action === "turbo_health") {
            healthChecks.push(args);
            return ok(health);
          }
          if (args.action === "flush_source") {
            flushes.push(args);
            return ok({ ok: true });
          }
          if (args.action === "resolve_paragraph_edit") return ok((typeof paragraph === "function" ? paragraph(args) : paragraph) ?? { direct_editable: false });
          if (args.action === "import_pdf_annotations" && reviewAnnotations) {
            pdfImports.push(args);
            const imported = pdfImports.length === 1;
            if (imported) {
              existingAnnotations = [...existingAnnotations, ...reviewAnnotations];
              seq++;
            }
            return ok({ annotations: existingAnnotations, imported_count: imported ? reviewAnnotations.length : 0,
              skipped_count: imported ? 0 : reviewAnnotations.length });
          }
          if (args.action === "turbo_prepare") return ok({ turbo_available: health.turbo_available, turbo_active: health.turbo_available });
          if (args.action === "undo" && undoFrame) {
            historyRequests.push(args);
            return ok({ ...actionFrame(args), ...undoFrame() });
          }
          if (args.action === "turbo_edit_frame" && turbo) {
            return new Promise(resolve => turboRequests.push({ args, release: frame => resolve(ok({
              ok: true, turbo: true, page: args.page, png_b64: pixel.split(",")[1], page_count: 1, band_bp: null,
              page_height_bp: 400, dpi: args.dpi ?? 144, source_sha256: `sha-${turboRequests.length}`, ...frame,
            })) }));
          }
          if (args.action === "turbo_render_page" && turbo) {
            const render = frame => ok({ ok: true, turbo: true, page: args.page, png_b64: pixel.split(",")[1],
              dpi: args.dpi, ...(args.include_text && { text_lines: [] }), ...frame });
            if (deferTurboRender) {
              return new Promise(resolve => turboRenders.push({ args, release: frame => resolve(render(frame)) }));
            }
            turboRenders.push({ args });
            return render({});
          }
          if (args.action === "resolve_insert_anchor") {
            insertLookups.push(args);
            if ((apiVersion ?? 1) < 2 && "selected_text" in args) {
              return { error: { code: -32602, message: "Unknown argument: selected_text" } };
            }
            return ok({ file: texPath, line: 1, anchor_preview: word, ...insertAnchor });
          }
          if (args.action === "insert_at_anchor") {
            insertions.push(args);
            if (actionFrames) return ok(actionFrame(args));
            seq++;
            return ok(state());
          }
          if (args.action === "update_figure" && actionFrames) {
            figureEdits.push(args);
            if (deferFigureEdit) {
              return new Promise(resolve => { finishFigureEdit = () => resolve(ok(actionFrame(args))); });
            }
            return ok(actionFrame(args));
          }
          if (actionFrames && ["toggle_remarks", "update_remark", "delete_remark"].includes(args.action)) {
            remarkActions.push(args.action);
            showRemarks = args.show_remarks;
            if (args.action === "update_remark") remark = args.new_text;
            if (args.action === "delete_remark") remark = "";
            return ok(actionFrame(args));
          }
          break;
        case "latex_studio_app_synctex_lookup":
          lookups.push(args);
          return ok({
            build_id: buildId(), file: texPath, direct_editable: true, source_sha256: "fixture-sha",
            edit_span: [0, word.length], tex_snippet: word, selected_text: word,
            ...(syncRects && { rects_bp: syncRects }),
            ...(args.semantic_field && field),
            ...(typeof heading === "function" ? heading(directEdits) : heading),
          });
        case "latex_studio_app_annotations":
          annotationMutations.push(args);
          if (args.action === "add") {
            annotations.push(args.annotation);
            existingAnnotations = [...existingAnnotations, { ...args.annotation, id: `added-${annotations.length}` }];
          } else if (args.action === "update") {
            existingAnnotations = existingAnnotations.map(entry => entry.id === args.annotation_id ? { ...entry, ...args.annotation } : entry);
          } else if (args.action === "delete") {
            existingAnnotations = existingAnnotations.filter(entry => entry.id !== args.annotation_id);
          }
          return ok({ annotations: existingAnnotations });
        case "latex_studio_app_direct_edit":
          directEdits.push(args);
          if ((apiVersion ?? 1) < 2 && "page" in args) return error("Unknown argument: page");
          if (actionFrames) return ok({ ...actionFrame(args), text_lines: undefined });
          word = args.replacement;
          seq++;
          return ok(state());
        case "latex_studio_app_compile":
          compiles.push(args);
          mode = args.doc_mode ?? "normal";
          seq++;
          return ok({ status: "ok", tex_path: texPath, doc_mode: mode });
      }
    }
    const label = name ? `${name} ${JSON.stringify(args)}` : request.method;
    unexpected.push(label);
    return error(`Unexpected mock request: ${label}`);
  }

  return { reply, directEdits, insertLookups, insertions, turboRequests, turboRenders, historyRequests, unexpected, lookups, annotations, annotationMutations,
    remarkActions, messages, messageMetadata, figureEdits, pdfImports, exports, healthChecks, flushes, compiles,
    setHealth: next => { health = next; }, finishFigureEdit: () => finishFigureEdit() };
}

async function withStudio(options, run) {
  const page = await browser.newPage({ viewport: options.viewport ?? { width: 1280, height: 900 } });
  page.setDefaultTimeout(5_000);
  const mock = mockMcp(options);
  const hostUrl = origin + (options.sandbox ? "/sandbox" : "/");
  const appUrl = origin + (options.sandbox ? "/sandbox-app.html" : "/app.html");
  const external = [];
  const pageErrors = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  await page.route("**/*", route => {
    const url = route.request().url();
    if (url === hostUrl || url === appUrl) return route.continue();
    external.push(url);
    return route.abort();
  });
  if (options.clock) await page.clock.install();
  await page.exposeFunction("replyToMcp", mock.reply);
  try {
    await page.goto(hostUrl);
    const app = page.frameLocator("iframe");
    await app.getByLabel("第 1 页", { exact: true }).waitFor();
    await app.getByText("正在加载页面…", { exact: true }).waitFor({ state: "hidden" });
    assert.equal(await app.getByText("页面加载失败", { exact: true }).count(), 0);
    await run({ page, app, mock });
    assert.deepEqual(mock.unexpected, [], "unexpected MCP calls");
    assert.deepEqual(pageErrors, [], "uncaught browser errors");
    assert.deepEqual(external, [], "the bundle attempted to load external resources");
  } finally {
    await page.close();
  }
}

const mathField = editor => editor.locator("math-field:visible");
const formulaLatex = (editor, format = "latex-without-placeholders") =>
  mathField(editor).evaluate((element, format) => element.getValue(format), format);

async function typeFormula(editor, linear, { replace = false } = {}) {
  const field = mathField(editor);
  await field.focus();
  await pause(300);
  if (replace) await field.press("Control+a");
  await field.pressSequentially(linear, { delay: 35 });
}

test("the release bundle is a standalone HTML file under 3 MiB", () => {
  assert.ok(bundle.length < 3_145_728, `${bundle.length} bytes exceeds the bundle budget`);
  const html = bundle.toString("utf8");
  const allowed = new Set([repository, ...["pulls", "issues/new", "compare"].map(path => `${repository}/${path}`)]);
  for (const url of html.match(/https?:\/\/[^\s"'`<>\\)]+/gi) ?? []) {
    assert.ok(allowed.has(url), `unauthorized URL: ${url}`);
  }
  assert.doesNotMatch(html, /<(?:script|link|img)\b[^>]*\s(?:src|href)\s*=|(?:src|href)\s*=\s*["']\s*\/\/|url\(\s*["']?\s*\/\//i);
});

test("PDF zoom reports physical size and Ctrl+wheel keeps the cursor point anchored", async () => {
  await withStudio({ apiVersion: 4, viewport: { width: 520, height: 500 } }, async ({ page, app }) => {
    const surface = app.locator("[data-page='1']");
    const preview = app.getByRole("main", { name: "PDF 预览" });
    const toolbar = app.getByRole("toolbar", { name: "PDF 导航与缩放" });
    const readout = toolbar.getByText(/^\d+%$/);
    const fit = toolbar.getByRole("button", { name: "适应宽度" });
    const physicalWidth = 300 * (96 / 72); // The mock PDF is 300 bp wide.
    const width = async () => (await surface.boundingBox()).width;
    async function assertReadout() {
      assert.equal(await readout.textContent(), `${Math.round(await width() / physicalWidth * 100)}%`);
    }
    async function waitForFit() {
      const available = () => preview.evaluate(node => node.clientWidth - 32);
      await waitUntil(async () => await width() === await available(), "PDF fits the pane");
      await assertReadout();
    }

    await waitForFit();
    const initialReadout = await readout.textContent();
    await page.setViewportSize({ width: 640, height: 500 });
    await waitForFit();
    assert.notEqual(await readout.textContent(), initialReadout);
    const fitWidth = await width();

    const point = await preview.evaluate(node => {
      node.scrollTop = 135;
      const bounds = node.getBoundingClientRect();
      return { x: bounds.left + node.clientWidth * 0.45, y: bounds.top + node.clientHeight * 0.5 };
    });
    const pagePointUnderCursor = () => surface.evaluate((node, { x, y }) => {
      const bounds = node.getBoundingClientRect();
      return [(x - bounds.left) / bounds.width, (y - bounds.top) / bounds.height];
    }, point);
    const anchor = await pagePointUnderCursor();
    async function wheel(deltaY, ctrlKey = true) {
      return preview.evaluate((node, init) => node.dispatchEvent(new WheelEvent("wheel", init)), {
        deltaY, ctrlKey, bubbles: true, cancelable: true, clientX: point.x, clientY: point.y,
      });
    }
    async function assertAnchor() {
      const current = await pagePointUnderCursor();
      assert.ok(current.every((fraction, axis) => Math.abs(fraction - anchor[axis]) < 0.003),
        `cursor moved from ${anchor} to ${current}`);
    }

    assert.equal(await wheel(-100, false), true, "plain wheel scrolling is allowed");
    assert.equal(await width(), fitWidth);
    assert.equal(await wheel(-100), false, "modified wheel cancels browser zoom");
    await waitUntil(async () => await width() > fitWidth, "wheel zooms in");
    await assertReadout();
    await assertAnchor();
    const zoomedWidth = await width();
    assert.equal(await wheel(100), false);
    await waitUntil(async () => await width() < zoomedWidth, "wheel zooms out");
    await assertReadout();
    await assertAnchor();

    await page.setViewportSize({ width: 700, height: 500 });
    assert.ok(Math.abs(await width() - fitWidth) < 1, "wheel zoom stays at its physical scale on resize");
    await toolbar.getByRole("button", { name: "放大" }).click();
    await waitUntil(async () => Math.abs(await width() - fitWidth - physicalWidth * 0.15) < 1, "zoom button adds 15 percentage points");
    await assertReadout();
    await fit.click();
    await waitForFit();
  });
});

test("narrow PDF pane keeps navigation centered and collapses the full zoom group", async () => {
  await withStudio({ apiVersion: 4, viewport: { width: 400, height: 600 } }, async ({ page, app }) => {
    const toolbar = app.getByRole("toolbar", { name: "PDF 导航与缩放" });
    const zoom = ["适应宽度", "缩小", "放大"].map(name => toolbar.getByRole("button", { name }));
    zoom.push(toolbar.getByText(/^\d+%$/), toolbar.locator("[data-orientation='vertical']"));
    for (const control of zoom) await control.waitFor({ state: "hidden" });

    const pageInput = toolbar.getByRole("textbox", { name: "页码" });
    assert.equal(await pageInput.inputValue(), "1");
    assert.ok(await toolbar.getByText("/ 1", { exact: true }).isVisible());
    for (const name of ["上一页", "下一页"]) assert.ok(await toolbar.getByRole("button", { name }).isVisible());
    const [left, center, right] = await Promise.all([
      app.getByRole("button", { name: "Superpowers" }).boundingBox(),
      toolbar.boundingBox(),
      app.getByRole("button", { name: "文档面板（批注、诊断、大纲、版本）" }).boundingBox(),
    ]);
    assert.ok(left && center && right);
    assert.ok(left.x + left.width < center.x && center.x + center.width < right.x, "bottom controls have gaps");
    assert.ok(Math.abs(center.x + center.width / 2 - 200) < 1, "page navigation is centered");
    for (const side of [left, right]) {
      assert.ok(Math.abs(side.y + side.height / 2 - center.y - center.height / 2) < 1, "controls share a row");
    }

    const surface = app.locator("[data-page='1']");
    for (const [shortcut, width] of [["Control+0", 400], ["Control+=", 460], ["Control+-", 400]]) {
      await pageInput.press(shortcut);
      await waitUntil(async () => Math.abs((await surface.boundingBox()).width - width) < 1, shortcut);
    }

    await page.setViewportSize({ width: 640, height: 600 });
    for (const control of zoom) await control.waitFor({ state: "visible" });
    assert.equal(await toolbar.getByText("100%", { exact: true }).textContent(), "100%");
  });
});

function tab(app, name) {
  return app.getByRole("tab", { name, exact: true });
}

async function assertToolbarHighlight(page, app, listName, selectedName) {
  const list = app.getByRole("tablist", { name: listName, exact: true });
  const selected = tab(list, selectedName);
  await page.mouse.move(10, 10);
  await selected.hover();
  await app.getByRole("tooltip", { name: selectedName, exact: true }).waitFor();
  await page.mouse.move(10, 10);
  await page.waitForTimeout(250); // Covers tooltip dismissal and the tab highlight transition.
  await app.getByRole("tooltip", { name: selectedName, exact: true }).waitFor({ state: "hidden" });
  assert.equal(await selected.getAttribute("aria-selected"), "true", selectedName);
  assert.equal(await selected.getAttribute("data-state"), "active", selectedName);
  assert.match(await selected.getAttribute("class"), /(?:^|\s)text-brand(?:\s|$)/, selectedName);
  const activeColor = await selected.evaluate(node => getComputedStyle(node).color);
  const inactiveColors = await list.locator('[role="tab"][aria-selected="false"]').evaluateAll(nodes =>
    nodes.map(node => getComputedStyle(node).color));
  assert.ok(inactiveColors.length && inactiveColors.every(color => color !== activeColor), `${selectedName} lost its selected color`);
  assert.notEqual(await selected.evaluate(node => getComputedStyle(node).boxShadow), "none", selectedName);
}

for (const theme of ["light", "dark"]) {
  test(`document view highlights survive tooltip close in ${theme} mode`, async () => {
    await withStudio({ apiVersion: 2, theme }, async ({ page, app }) => {
      assert.equal(await app.locator("html").evaluate(node => node.classList.contains("dark")), theme === "dark");
      assert.equal(await app.getByRole("tablist", { name: "PDF 交互模式" }).count(), 0);
      assert.equal(await app.locator("header").getByRole("button", { name: "重新编译", exact: true }).count(), 0);

      await tab(app, "对比").click();
      const diff = app.getByRole("dialog", { name: "Diff 对比" });
      await diff.getByLabel("文件路径或 Git 修订版本").fill("HEAD:main.tex");
      await diff.getByRole("button", { name: "生成对比" }).click();
      await diff.waitFor({ state: "hidden" });
      await assertToolbarHighlight(page, app, "文档视图", "对比");
      await tab(app, "预览").click();
      await assertToolbarHighlight(page, app, "文档视图", "预览");
      assert.equal(await app.getByRole("status").filter({ hasText: reloadNotice }).count(), 0);
    });
  });
}

async function pagePoint(app) {
  const bounds = await app.getByLabel("第 1 页", { exact: true }).boundingBox();
  assert.ok(bounds, "PDF page is visible");
  return (x_bp, y_bp) => [bounds.x + bounds.width * x_bp / 300, bounds.y + bounds.height * y_bp / 400];
}

test("modeless text and box drags expand their AI composer on demand", async () => {
  const words = [[40, 45, 88, 58, "Sample"], [110, 45, 152, 58, "text"], [68, 99, 115, 114, "x=42", true],
    [171, 53, 212, 66, "Table cell", true]];
  const existingAnnotations = [{ id: "saved", build_id: "build-1", page: 1, rects_bp: [[55, 150, 40, 13]],
    comment: "Saved annotation", line: 4, status: "open" }];
  const figures = [{ id: "figure-1", file: texPath, page: 1, box_bp: [170, 95, 243, 147] }];
  await withStudio({ apiVersion: 4, words, figures, existingAnnotations }, async ({ page, app, mock }) => {
    const paper = app.getByLabel("第 1 页", { exact: true });
    const point = await pagePoint(app);
    const cursor = () => paper.evaluate(node => getComputedStyle(node).cursor);
    const composer = app.locator("#annotation");
    await page.mouse.move(...point(42, 51));
    await waitUntil(async () => await cursor() === "text", "text cursor");
    await page.mouse.down();
    await page.mouse.move(...point(150, 51), { steps: 8 });
    await paper.locator(".bg-brand\\/24").first().waitFor();
    await page.mouse.up();
    const format = app.getByRole("toolbar", { name: "文本样式" });
    await format.getByRole("button", { name: "加粗" }).waitFor();
    assert.equal(await composer.count(), 0);
    await format.getByRole("button", { name: "发给 AI" }).click();
    await composer.waitFor();
    assert.equal(await composer.evaluate(node => node === node.ownerDocument.activeElement), true);
    await waitUntil(() => mock.lookups.length === 1, "text SyncTeX lookup");
    assert.equal(mock.lookups[0].crop_preview, false);
    assert.match(mock.lookups[0].selected_text, /Sample.*text/);
    await page.keyboard.press("Escape");
    await composer.waitFor({ state: "hidden" });

    for (const [start, end, alt] of [[[35, 75], [130, 113], false], [[74, 106], [125, 132], false], [[175, 58], [227, 81], false], [[177, 112], [222, 142], false], [[45, 51], [114, 81], true]]) {
      const count = mock.lookups.length;
      await page.mouse.move(...point(...start));
      if (alt) await page.keyboard.down("Alt");
      await waitUntil(async () => await cursor() === "crosshair", "box cursor");
      await page.mouse.down();
      await page.mouse.move(...point(...end), { steps: 5 });
      await paper.locator(".border-dashed").waitFor();
      await page.mouse.up();
      if (alt) await page.keyboard.up("Alt");
      const ai = app.getByRole("button", { name: "发给 AI" });
      await assertInsideViewport(page, ai, "box action");
      assert.equal(await composer.count(), 0);
      assert.equal(mock.lookups.length, count);
      await ai.click();
      await composer.waitFor();
      await waitUntil(() => mock.lookups.length === count + 1, "box SyncTeX lookup");
      assert.equal(mock.lookups.at(-1).crop_preview, true);
      assert.ok(mock.lookups.at(-1).rect_bp[2] > 20);
      await page.keyboard.press("Escape");
      await composer.waitFor({ state: "hidden" });
    }

    const boxAction = app.getByRole("button", { name: "发给 AI" });
    for (const dismiss of ["during drag", "Escape", "outside click"]) {
      await page.mouse.move(...point(35, 75));
      await page.mouse.down();
      await page.mouse.move(...point(60, 100));
      if (dismiss === "during drag") await page.keyboard.press("Escape");
      await page.mouse.up();
      if (dismiss !== "during drag") await boxAction.waitFor();
      if (dismiss === "Escape") await page.keyboard.press("Escape");
      if (dismiss === "outside click") await page.mouse.click(...point(31, 80));
      await boxAction.waitFor({ state: "hidden" });
    }
    await page.mouse.click(...point(37, 76));
    await page.mouse.click(...point(65, 156));
    const queue = app.getByRole("complementary", { name: "待发送给 Agent" });
    await queue.waitFor();
    assert.equal(await queue.getByRole("textbox", { name: "修改要求" }).inputValue(), "Saved annotation");
    assert.equal(await composer.count(), 0);
    assert.equal(mock.lookups.length, 6);
  });
});

test("modeless text drag highlights prose and skips both margin numbers", async () => {
  const words = [[15, 45, 26, 58, "97"], [48, 45, 91, 58, "Sample"], [97, 45, 134, 58, "text"],
    [48, 66, 89, 79, "across"], [95, 66, 122, 79, "lines"], [278, 66, 288, 79, "98"]];
  await withStudio({ apiVersion: 4, words }, async ({ page, app, mock }) => {
    const point = await pagePoint(app);
    await page.mouse.move(...point(49, 51));
    await page.mouse.down();
    await page.mouse.move(...point(121, 72), { steps: 10 });
    await page.mouse.up();
    const highlight = app.locator(selectionHighlight);
    await highlight.first().waitFor();
    const color = await highlight.first().evaluate(node => getComputedStyle(node).backgroundColor);
    assert.match(color, /(?:0\.24|24%)/, "selection fill remains translucent");
    await waitUntil(() => mock.lookups.length === 1, "prose lookup");
    assert.match(mock.lookups[0].selected_text, /Sample text\s+across line/);
    assert.doesNotMatch(mock.lookups[0].selected_text, /97|98/);
  });
});

async function selectSample(page, app, from = 41, to = 87) {
  const point = await pagePoint(app);
  await page.mouse.move(...point(from, 51));
  await page.mouse.down();
  await page.mouse.move(...point(to, 51), { steps: 5 });
  await page.mouse.up();
  await app.getByRole("toolbar", { name: "文本样式" }).waitFor();
}

test("a direct edit retries without page when the backend version is missing", async () => {
  await withStudio({}, async ({ page, app, mock }) => {
    const notice = app.getByRole("status").filter({ hasText: reloadNotice });
    await notice.waitFor();
    assert.equal(await notice.count(), 1);
    await notice.getByRole("button", { name: "关闭", exact: true }).click();

    await selectSample(page, app);
    await page.keyboard.press("R");

    // A changed search result confirms the retried edit published its returned state.
    await app.getByRole("button", { name: "文内搜索" }).click();
    await app.getByRole("textbox", { name: "搜索 PDF 文本…" }).fill("R");
    await app.getByRole("search").getByText("1/1", { exact: true }).waitFor();
    assert.equal(mock.directEdits.length, 2);
    const [{ page: firstPage, ...rest }, retry] = mock.directEdits;
    assert.equal(firstPage, 1);
    assert.equal(rest.original_snippet, "Sample");
    assert.equal(rest.replacement, "R");
    assert.deepEqual(retry, rest);
    assert.equal(await app.getByRole("button", { name: "报错提示" }).count(), 0);
    assert.equal(await app.getByRole("alert").count(), 0);
    assert.equal(await app.getByText("Unknown argument: page").count(), 0);
    assert.equal(await notice.count(), 0, "later state updates did not repeat the notice");

    await page.reload();
    await app.getByLabel("第 1 页", { exact: true }).waitFor();
    assert.equal(await notice.count(), 0, "the notice appears once per session");
  });
});

test("formula insertion retries a legacy MCP error with backend version 1", async () => {
  await withStudio({ apiVersion: 1 }, async ({ page, app, mock }) => {
    await app.getByRole("status").filter({ hasText: reloadNotice }).waitFor();
    await selectSample(page, app);
    await page.keyboard.press("Control+Shift+M");
    const insert = app.getByRole("dialog", { name: "确认插入" });
    await typeFormula(insert, "x^2");
    await insert.getByRole("button", { name: "确认", exact: true }).click();
    await app.getByText("已插入并刷新预览", { exact: true }).waitFor();
    assert.equal(mock.insertLookups.length, 2);
    const [{ selected_text: selected, ...rest }, retry] = mock.insertLookups;
    assert.equal(selected, "Sample");
    assert.deepEqual(retry, rest);
    assert.equal(mock.insertions.length, 1);
    assert.equal(mock.insertions[0].insert_kind, "inline_math");
    assert.equal(mock.insertions[0].file, texPath);
    assert.match(mock.insertions[0].payload.latex, /x\^2/);
    assert.equal(await app.getByRole("button", { name: "报错提示" }).count(), 0);
  });
});

async function openInsertFormula(page, app) {
  await selectSample(page, app);
  await page.keyboard.press("Control+Shift+M");
  return app.getByRole("dialog", { name: "确认插入" });
}

async function withFormula(tex, options, run) {
  const { selected = "x=1", metadata, ...studioOptions } = options;
  const field = { is_math: true, semantic_kind: "math", selected_text: selected,
    rects_bp: [[40, 45, 48, 13]], phrase_tex: tex, phrase_span: [10, 10 + Array.from(tex).length], ...metadata };
  await withStudio({ apiVersion: 4, words: [[40, 45, 88, 58, selected]], field, ...studioOptions }, async context => {
    const { page, app } = context;
    const editor = app.getByRole("dialog", { name: "公式编辑器" });
    const open = async () => {
      await page.mouse.dblclick(...(await pagePoint(app))(62, 51));
      await editor.waitFor();
    };
    await open();
    await run({ ...context, editor, open });
  });
}

test("linear a/b becomes a visual fraction and Confirm commits it", async () => {
  await withStudio({ apiVersion: 4 }, async ({ page, app, mock }) => {
    const editor = await openInsertFormula(page, app);
    await typeFormula(editor, "a/b");
    assert.equal(await formulaLatex(editor), "\\frac{a}{b}");
    await editor.getByRole("button", { name: "确认", exact: true }).click();
    await waitUntil(() => mock.insertions.length === 1, "fraction inserted");
    assert.equal(mock.insertions[0].payload.latex, "$\\frac{a}{b}$");
  });
});

test("document macros retain their names and arity in visual edits", async () => {
  const tex = "$\\Rey + \\pd{u}{t}$";
  const math_macros = {
    "\\Rey": { body: "\\mathit{Re}", args: 0 },
    "\\ReyAlias": { body: "\\textit{Re}", args: 0 },
    "\\Rec": { body: "\\mathit{Re}_{c}", args: 0 },
    "\\tauc": { body: "\\tau_c", args: 0 },
    "\\pd": { body: "\\frac{\\partial #1}{\\partial #2}", args: 2 },
  };
  await withFormula(tex, { selected: "Re+∂u/∂t", metadata: { math_macros } }, async ({ editor, mock, open }) => {
    const field = mathField(editor);
    assert.equal(await field.evaluate(el => el.errors.length), 0);
    assert.equal((await formulaLatex(editor)).replace(/\s/g, ""), "\\Rey+\\pd{u}{t}");
    await field.press("Control+z");
    assert.equal((await formulaLatex(editor)).replace(/\s/g, ""), "\\Rey+\\pd{u}{t}");
    await editor.getByRole("tab", { name: "稿件宏" }).click();
    assert.equal(await editor.getByRole("button", { name: "\\ReyAlias", exact: true }).count(), 0);
    assert.equal(await editor.getByRole("button", { name: "\\Rec", exact: true }).locator("sub").textContent(), "c");
    assert.equal(await editor.getByRole("button", { name: "\\tauc", exact: true }).locator("sub").textContent(), "c");
    await editor.getByRole("button", { name: "确认", exact: true }).click();
    await editor.waitFor({ state: "hidden" });
    assert.equal(mock.directEdits.length, 0, "an untouched formula needs no source write");
    await open();
    await mathField(editor).press("End");
    await typeFormula(editor, "+1");
    await editor.getByRole("button", { name: "确认", exact: true }).click();
    await waitUntil(() => mock.directEdits.length === 1, "macro formula saved");
    assert.equal(mock.directEdits[0].replacement.replace(/\s/g, ""), "$\\Rey+\\pd{u}{t}+1$");
  });
});

test("placeholder boxes block Confirm and Ctrl+Enter", async () => {
  await withStudio({ apiVersion: 4 }, async ({ page, app, mock }) => {
    const editor = await openInsertFormula(page, app);
    await editor.getByRole("button", { name: "分数", exact: true }).click();
    assert.match(await formulaLatex(editor, "latex"), /\\placeholder\b/);
    assert.equal(await editor.getByRole("button", { name: "确认", exact: true }).isDisabled(), true);
    await editor.getByRole("status").filter({ hasText: "请填完整公式中的占位框" }).waitFor();
    await mathField(editor).press("Control+Enter");
    assert.equal(mock.insertions.length, 0);
    assert.match(await formulaLatex(editor, "latex"), /\\placeholder\b/);
    assert.doesNotMatch(await formulaLatex(editor, "latex"), /\\displaylines\b/);
  });
});

test("dx and Re stay literal and Ctrl+Enter commits after a window blur", async () => {
  await withFormula("$x=1$", {}, async ({ app, editor, mock }) => {
    await typeFormula(editor, "dx+Re+xx+oo", { replace: true });
    assert.equal((await formulaLatex(editor)).replace(/\s/g, ""), "dx+Re+xx+oo");
    await app.locator("html").evaluate(el => el.ownerDocument.defaultView.dispatchEvent(new Event("blur")));
    assert.equal((await formulaLatex(editor)).replace(/\s/g, ""), "dx+Re+xx+oo");
    await mathField(editor).press("Control+Enter");
    await waitUntil(() => mock.directEdits.length === 1, "Ctrl+Enter committed the formula");
    assert.equal(mock.directEdits[0].replacement.replace(/\s/g, ""), "$dx+Re+xx+oo$");
  });
});

test("TeX edits are verbatim when confirmed directly or after switching back to Visual", async () => {
  await withFormula("$x^{2}$", {}, async ({ editor, mock, open }) => {
    const toggle = editor.getByRole("button", { name: "TeX", exact: true });
    const raw = editor.getByRole("textbox", { name: "公式 LaTeX 内容" });
    const visual = editor.getByRole("button", { name: "可视化", exact: true });
    const confirm = editor.getByRole("button", { name: "确认", exact: true });
    await toggle.click();
    assert.equal(await raw.inputValue(), "x^{2}");
    await visual.click();
    await confirm.click();
    await editor.waitFor({ state: "hidden" });
    assert.equal(mock.directEdits.length, 0);
    await open();
    await toggle.click();
    await raw.fill(" x  ^{3}  ");
    await visual.click();
    assert.equal(await formulaLatex(editor), "x^3");
    await confirm.click();
    await waitUntil(() => mock.directEdits.length === 1, "visual no-op retained the raw edit");
    assert.equal(mock.directEdits[0].replacement, "$ x  ^{3}  $");
    await open();
    await toggle.click();
    await raw.fill(" x % keep this comment\n + y ");
    await confirm.click();
    await waitUntil(() => mock.directEdits.length === 2, "raw edit saved");
    assert.equal(mock.directEdits[1].replacement, "$ x % keep this comment\n + y $");
  });
});

test("numbering and label changes preserve the equation body and tag", async () => {
  const body = "\n  E = mc^{2} \\tag{A}\n  \\label{eq:old}\n";
  const open = "\\begin{equation}";
  const close = "\\end{equation}";
  const label = "\\label{eq:old}";
  const tag = "\\tag{A}";
  const span = token => [body.indexOf(token), body.indexOf(token) + token.length];
  await withFormula(open + body + close, {
    metadata: { math_delim: [open, close], math_env: "equation", math_label: "eq:old", math_numbered: true,
      math_tag: tag, math_meta_spans: { tag: span(tag), label: span(label) }, math_inner: "E = mc^{2}" },
  }, async ({ editor, mock }) => {
    assert.equal((await formulaLatex(editor)).replace(/\s/g, ""), "E=mc^2");
    const labelInput = editor.getByRole("textbox", { name: "公式标签" });
    assert.equal(await labelInput.inputValue(), "eq:old");
    await labelInput.fill("eq:energy");
    await editor.getByRole("button", { name: "已编号", exact: true }).click();
    await editor.getByRole("button", { name: "确认", exact: true }).click();
    await waitUntil(() => mock.directEdits.length === 1, "equation metadata saved");
    assert.equal(mock.directEdits[0].replacement,
      "\\begin{equation*}" + body.replace("eq:old", "eq:energy") + "\\end{equation*}");
  });
});

test("comment-bearing aligned sources stay in TeX with row labels intact", async () => {
  const body = "\n  x&=1\\label{eq:x}\\\\ % first row\n  y&=2\\label{eq:y}\n";
  const tex = "\\begin{align}" + body + "\\end{align}";
  await withFormula(tex, {}, async ({ editor, mock }) => {
    const raw = editor.getByRole("textbox", { name: "公式 LaTeX 内容" });
    assert.equal(await raw.inputValue(), body);
    assert.equal(await editor.getByRole("button", { name: "可视化", exact: true }).isDisabled(), true);
    await raw.fill(body.replace("y&=2", "y&=3"));
    await editor.getByRole("button", { name: "已编号", exact: true }).click();
    await editor.getByRole("button", { name: "确认", exact: true }).click();
    await waitUntil(() => mock.directEdits.length === 1, "aligned TeX saved");
    assert.equal(mock.directEdits[0].replacement, "\\begin{align*}" + body.replace("y&=2", "y&=3") + "\\end{align*}");
  });
});

test("adding an aligned row moves the equation label to its first row", async () => {
  await withStudio({ apiVersion: 4 }, async ({ page, app, mock }) => {
    const editor = await openInsertFormula(page, app);
    await editor.getByRole("button", { name: "独立", exact: true }).click();
    await typeFormula(editor, "x=1");
    await editor.getByRole("textbox", { name: "公式标签" }).fill("eq:first");
    await editor.getByRole("button", { name: "+ 换行对齐", exact: true }).click();
    const toTex = editor.getByRole("button", { name: "TeX", exact: true });
    if (await toTex.count()) await toTex.click();
    const source = editor.getByRole("textbox", { name: "公式 LaTeX 内容" });
    const body = await source.inputValue();
    assert.equal(body.replace(/\s/g, ""), "&x=1\\label{eq:first}\\\\&");
    await source.fill(body + "y=2");
    await editor.getByRole("button", { name: "确认", exact: true }).click();
    await waitUntil(() => mock.insertions.length === 1, "aligned display inserted");
    const payload = mock.insertions[0].payload;
    assert.equal(payload.math_env, "align");
    assert.equal(payload.latex, body + "y=2");
    assert.equal(payload.label, undefined);
  });
});

test("suggestion clicks keep both formula popovers open and Escape clears suggestions first", async () => {
  async function chooseAlpha({ editor, app, page }) {
    await typeFormula(editor, "\\alp");
    const menu = app.locator("#mathlive-suggestion-popover.is-visible");
    await menu.locator("li").first().waitFor();
    await page.keyboard.press("Escape");
    await menu.waitFor({ state: "hidden" });
    await editor.waitFor();
    await typeFormula(editor, "\\alp");
    await menu.locator("li").first().click();
    await editor.waitFor();
    assert.match(await formulaLatex(editor), /\\alpha/);
    await mathField(editor).press("Enter");
    await editor.waitFor({ state: "hidden" });
  }
  await withFormula("$x=1$", {}, async context => {
    await chooseAlpha(context);
    await waitUntil(() => context.mock.directEdits.length === 1, "plain Enter committed the edit");
    assert.doesNotMatch(context.mock.directEdits[0].replacement, /\\displaylines/);
  });
  await withStudio({ apiVersion: 4 }, async context => {
    const editor = await openInsertFormula(context.page, context.app);
    await chooseAlpha({ ...context, editor });
    await waitUntil(() => context.mock.insertions.length === 1, "plain Enter committed the insertion");
    assert.equal(context.mock.insertions[0].payload.latex, "$\\alpha$");
  });
});

test("a tall matrix keeps Confirm inside the viewport while the ribbon scrolls", async () => {
  const rows = Array.from({ length: 9 }, (_, i) => i + "&" + (i + 1)).join("\\\\");
  const tex = "$\\begin{pmatrix}" + rows + "\\end{pmatrix}$";
  await withFormula(tex, { viewport: { width: 580, height: 460 }, theme: "dark" }, async ({ editor, page }) => {
    await mathField(editor).waitFor();
    await editor.getByRole("tab", { name: "希腊与物理", exact: true }).click();
    const confirm = editor.getByRole("button", { name: "确认", exact: true });
    const before = await confirm.boundingBox();
    const lowerSymbol = editor.getByRole("button", { name: "\\perp", exact: true });
    await lowerSymbol.scrollIntoViewIfNeeded();
    assert.deepEqual(await confirm.boundingBox(), before);
    await assertInsideViewport(page, confirm, "Confirm");
    await assertInsideViewport(page, editor, "Formula editor");
  });
});

test("MathLive types and loads its 20 inlined fonts under opaque iframe CSP", async () => {
  await withFormula("$x=1$", { sandbox: true }, async ({ editor }) => {
    await typeFormula(editor, "a/b", { replace: true });
    assert.equal(await formulaLatex(editor), "\\frac{a}{b}");
    const probe = await mathField(editor).evaluate(async el => {
      const doc = el.ownerDocument;
      const win = doc.defaultView;
      await doc.fonts.ready;
      const fonts = [...doc.fonts].filter(face => face.family.includes("KaTeX"));
      const rendered = fonts.filter(face => face.status === "loaded").length;
      await Promise.all(fonts.map(face => face.load()));
      return { origin: win.origin, ...win.offlineProbe, rendered,
        fonts: fonts.map(face => face.status) };
    });
    assert.equal(probe.origin, "null");
    assert.deepEqual(probe.fetches, []);
    assert.deepEqual(probe.csp, []);
    assert.ok(probe.rendered > 0);
    assert.deepEqual(probe.fonts, Array(20).fill("loaded"));
  });
});

test("insert and remark actions paint their Turbo frames without a PDF build", async () => {
  await withStudio({ apiVersion: 4, turbo: true, actionFrames: true }, async ({ page, app, mock }) => {
    const liveCanvas = app.locator('article[data-page="1"] canvas[data-turbo-strips="0"]');
    await selectSample(page, app);
    await page.keyboard.press("Control+Shift+M");
    const insert = app.getByRole("dialog", { name: "确认插入" });
    await typeFormula(insert, "x^2");
    await insert.getByRole("button", { name: "确认", exact: true }).click();
    await liveCanvas.waitFor();
    assert.equal(mock.insertions[0].insert_kind, "inline_math");

    const toggle = app.getByRole("button", { name: "正文备注" });
    await toggle.click();
    await waitUntil(async () => await toggle.getAttribute("aria-pressed") === "true", "remarks shown");
    await liveCanvas.waitFor();
    const openRemark = async () => page.mouse.click(...(await pagePoint(app))(130, 52));
    await openRemark();
    const edit = app.getByPlaceholder("输入备注内容…", { exact: true });
    await edit.fill("Revised remark");
    await app.getByRole("button", { name: "保存", exact: true }).click();
    await waitUntil(() => mock.remarkActions.includes("update_remark"), "remark updated");
    await liveCanvas.waitFor();
    await openRemark();
    assert.equal(await edit.inputValue(), "Revised remark");
    await app.getByRole("button", { name: "删除", exact: true }).click();
    await liveCanvas.waitFor();
    await toggle.click();
    await waitUntil(async () => await toggle.getAttribute("aria-pressed") === "false", "remarks hidden");
    await liveCanvas.waitFor();
    assert.deepEqual(mock.remarkActions, ["toggle_remarks", "update_remark", "delete_remark", "toggle_remarks"]);
  });
});

test("right-click insertion sends clicked prose context and shows cite and label candidates", async () => {
  const words = [[40, 45, 88, 58, "Before"], [91, 45, 137, 58, "station"], [140, 45, 180, 58, "later"]];
  const insertAnchor = { inline_char_offset: 317, source_sha256: "at-click",
    available_cites: [{ key: "avila2011", label: "Avila et al. (2011)" }],
    available_labels: [{ key: "fig:setup", category: "fig", number: "1", title: "Setup" }] };
  await withStudio({ apiVersion: 4, words, insertAnchor }, async ({ page, app, mock }) => {
    const at = (await pagePoint(app))(110, 51);
    const dialog = app.getByRole("dialog", { name: "确认插入" });
    async function open(kind) {
      await page.mouse.click(...at, { button: "right" });
      await app.getByRole("menuitem", { name: kind, exact: true }).click();
      await dialog.waitFor();
    }
    await open("引文");
    await dialog.getByText("Avila et al. (2011)", { exact: true }).waitFor();
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    await open("引用");
    await dialog.getByText("fig:setup", { exact: true }).first().waitFor();
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    await open("公式");
    await dialog.getByRole("button", { name: "独立", exact: true }).click();
    await typeFormula(dialog, "x^2");
    await dialog.getByRole("textbox", { name: "公式标签" }).fill("eq:energy");
    await dialog.getByRole("button", { name: "已编号", exact: true }).click();
    await dialog.getByRole("button", { name: "确认", exact: true }).click();
    await waitUntil(() => mock.insertions.length === 1, "display math insertion");
    assert.deepEqual(mock.insertLookups.map(({ selected_text, context_before, context_after }) =>
      [selected_text, context_before, context_after]), Array(3).fill(["station", "Before", "later"]));
    assert.equal(mock.insertions[0].insert_kind, "display_math");
    assert.deepEqual(mock.insertions[0].payload, { latex: "x^2", math_env: "equation*", label: "eq:energy" });
    assert.equal(mock.insertions[0].inline_char_offset, 317);
    assert.equal(mock.insertions[0].source_sha256, "at-click");
    assert.ok(Math.abs(mock.insertions[0].x_bp - 110) < 1);
  });
});

test("popover formula edits and committed figure drags paint live frames", async () => {
  const figures = [{ id: "figure-1", file: texPath, line: 8, path: "plot.png", page: 1,
    box_bp: [80, 152, 210, 255], current_ratio: 0.8, textwidth_bp: 162.5, width_unit: "\\textwidth" }];
  const field = { semantic_kind: "math", is_math: true, selected_text: "x=1", rects_bp: [[40, 45, 48, 13]],
    phrase_tex: "$x=1$", phrase_span: [10, 15], math_delim: ["$", "$"], math_inner: "x=1" };
  await withStudio({ apiVersion: 4, turbo: true, actionFrames: true, words: [[40, 45, 88, 58, "x=1"]], field, figures, deferFigureEdit: true },
    async ({ page, app, mock }) => {
      const point = await pagePoint(app);
      const liveCanvas = app.locator('article[data-page="1"] canvas[data-turbo-strips="0"]');
      await page.mouse.dblclick(...point(62, 51));
      const editor = app.getByRole("dialog", { name: "公式编辑器" });
      await typeFormula(editor, "x=2", { replace: true });
      await app.getByRole("button", { name: "确认", exact: true }).click();
      await liveCanvas.waitFor();
      assert.equal(mock.directEdits[0].replacement, "$x=2$");
      await page.mouse.click(...point(150, 200));
      const handle = app.getByRole("button", { name: "拖拽调整图像宽度" }).nth(1);
      await handle.hover();
      await page.mouse.down();
      await page.mouse.move(...point(188, 176), { steps: 6 });
      await page.mouse.up();
      await waitUntil(() => mock.figureEdits.length === 1, "figure resize committed");
      await handle.waitFor({ state: "hidden" });
      assert.equal(await app.getByText(/Syncing|同步中/).count(), 0);
      assert.equal(await app.getByRole("button", { name: "发给 AI" }).count(), 0);
      mock.finishFigureEdit();
      await liveCanvas.waitFor();
      assert.equal(mock.figureEdits[0].page, 1);
      assert.ok(mock.figureEdits[0].new_width_ratio < 0.8);
    });
});

test("Settings tabs, feedback links, and keyboard shortcuts", async () => {
  await withStudio({ apiVersion: 2 }, async ({ page, app }) => {
    const settings = app.getByRole("dialog", { name: "设置", exact: true });
    await app.getByRole("button", { name: "设置", exact: true }).click();
    await settings.waitFor();
    for (const name of ["通用", "快捷键", "反馈与关于"]) {
      const trigger = tab(settings, name);
      await trigger.click();
      await settings.getByRole("tabpanel", { name, exact: true }).waitFor();
      assert.equal(await trigger.getAttribute("aria-selected"), "true");
      assert.equal(await trigger.getAttribute("data-state"), "active");
    }
    for (const [name, path] of [["提交 Pull Request", "pulls"], ["反馈问题与建议", "issues/new"]]) {
      assert.equal(await settings.getByRole("link", { name }).getAttribute("href"), `${repository}/${path}`);
    }
    await settings.getByRole("button", { name: "关闭", exact: true }).click();
    await settings.waitFor({ state: "hidden" });
    await page.keyboard.press("Control+,");
    await settings.waitFor();
    await page.keyboard.press("Escape");
    await settings.waitFor({ state: "hidden" });

    const find = app.getByRole("search");
    const findButton = app.getByRole("button", { name: "文内搜索" });
    await page.keyboard.press("Control+f");
    await find.waitFor();
    const input = find.getByRole("textbox");
    await input.press("Control+f");
    await find.waitFor({ state: "hidden" });
    assert.equal(await findButton.getAttribute("aria-pressed"), "false");
    await page.keyboard.press("Control+f");
    await find.waitFor();
    assert.equal(await findButton.getAttribute("aria-pressed"), "true");
    await find.getByRole("button", { name: "关闭查找" }).click();
    await find.waitFor({ state: "hidden" });
  });
});

test("Ctrl+S flushes Auto-Save from a text field and General can force a full recompile", async () => {
  await withStudio({ apiVersion: 4 }, async ({ page, app, mock }) => {
    const header = app.locator("header");
    assert.equal(await header.getByRole("button", { name: "重新编译", exact: true }).count(), 0);
    await header.getByRole("button", { name: "文内搜索" }).click();
    const input = app.getByRole("search").getByRole("textbox");
    await input.evaluate(node => node.ownerDocument.defaultView.addEventListener("keydown", event => {
      if (event.ctrlKey && event.key.toLowerCase() === "s") node.dataset.savePrevented = String(event.defaultPrevented);
    }));
    await input.press("Control+s");
    const saved = app.getByRole("status").filter({ hasText: "已自动保存" });
    await saved.waitFor();
    assert.equal(await input.getAttribute("data-save-prevented"), "true");
    assert.deepEqual(mock.flushes, [{ action: "flush_source", tex_path: texPath }]);
    assert.equal(mock.compiles.length, 0);
    await saved.waitFor({ state: "hidden", timeout: 2500 });
    await page.keyboard.press("Escape");
    await header.getByRole("button", { name: "设置", exact: true }).click();
    const settings = app.getByRole("dialog", { name: "设置" });
    await settings.getByText("立即落盘保存", { exact: true }).waitFor();
    await tab(settings, "通用").click();
    await settings.getByText("完整重新编译").waitFor();
    await settings.getByRole("button", { name: "重新编译", exact: true }).click();
    await waitUntil(() => mock.compiles.length === 1, "forced full compile");
    assert.deepEqual([mock.compiles[0].full_clean, mock.compiles[0].recompile], [true, true]);
  });
});

test("the standalone Instant Engine button polls when visible, on focus, and on click", async () => {
  await withStudio({ apiVersion: 4, turbo: true, clock: true }, async ({ page, app, mock }) => {
    const header = app.locator("header");
    const status = header.getByRole("button", { name: "极速实时引擎", exact: true });
    const state = expected => waitUntil(async () => await status.getAttribute("data-turbo-status") === expected, expected);
    await state("ready");
    assert.equal(await status.evaluate(button => button.previousElementSibling.getAttribute("role")), "combobox");
    assert.equal(await header.getByRole("combobox").locator("svg.lucide-zap").count(), 0);
    await status.hover();
    await app.getByRole("tooltip").filter({ hasText: "极速实时引擎就绪 · 点击刷新状态" }).waitFor();

    const offline = { turbo_available: false, turbo_status: "offline", detail: "runtime_unavailable" };
    mock.setHealth(offline);
    await page.clock.fastForward(15_000);
    await state("offline");
    await status.hover();
    await app.getByRole("tooltip").filter({ hasText: "点击重试连接" }).waitFor();
    let checks = mock.healthChecks.length;
    await app.locator("html").evaluate(node => {
      Object.defineProperty(node.ownerDocument, "hidden", { configurable: true, value: true });
      node.ownerDocument.defaultView.dispatchEvent(new Event("focus"));
    });
    await page.clock.fastForward(15_000);
    assert.equal(mock.healthChecks.length, checks);

    mock.setHealth({ turbo_available: true, turbo_status: "ready", detail: "" });
    await app.locator("html").evaluate(node => {
      Reflect.deleteProperty(node.ownerDocument, "hidden");
      node.ownerDocument.defaultView.dispatchEvent(new Event("focus"));
    });
    await state("ready");
    assert.ok(mock.healthChecks.length > checks);

    checks = mock.healthChecks.length;
    mock.setHealth({ turbo_available: true, turbo_status: "checking", detail: "" });
    await status.click();
    await state("checking");
    await waitUntil(() => mock.healthChecks.slice(checks).some(request => request.recheck), "manual status check");
    mock.setHealth(offline);
    await page.clock.fastForward(600);
    await state("offline");
  });
});

test("Target Journal detects JFM, filters JFM and IEEE, and sends the selected template", async () => {
  await withStudio({ apiVersion: 4, turbo: true, documentClass: "jfm", message: true }, async ({ app, mock }) => {
    await app.getByRole("button", { name: "设置", exact: true }).click();
    const settings = app.getByRole("dialog", { name: "设置" });
    await tab(settings, "通用").click();
    await settings.getByText("极速实时引擎", { exact: true }).waitFor();
    await tab(settings, "反馈与关于").click();
    await settings.getByText("Powered by TeXpresso (MIT) & Tectonic (MIT)", { exact: true }).waitFor();
    await tab(settings, "目标期刊").click();
    const journal = settings.getByRole("tabpanel", { name: "目标期刊" });
    await journal.getByRole("heading", { name: "当前稿件模板检测" }).waitFor();
    await journal.getByText("jfm · JFM · Journal of Fluid Mechanics (Cambridge)", { exact: true }).waitFor();
    const search = journal.getByRole("textbox", { name: "目标期刊模板检索" });
    await search.fill("JFM");
    await journal.getByRole("heading", { name: /Journal of Fluid Mechanics/ }).waitFor();
    assert.equal(await journal.getByRole("listitem").count(), 1);
    await search.fill("IEEE");
    await journal.getByRole("heading", { name: "IEEE Transactions" }).waitFor();
    assert.equal(await journal.getByRole("listitem").count(), 1);
    await journal.getByRole("button", { name: "请求 AI 适配此模板" }).click();
    await journal.getByText("已发送给 Agent").waitFor();
    assert.equal(mock.messages.length, 1);
    const spec = JSON.parse(mock.messages[0].slice(mock.messages[0].indexOf("\n")));
    assert.equal(spec.documentClass, "jfm");
    assert.equal(spec.target.template, "IEEEtran");
    assert.equal(spec.target.columns, 2);
  });
});

test("Target Journal copies the template specification when the host has no messaging bridge", async () => {
  await withStudio({ apiVersion: 4, documentClass: "article" }, async ({ app, mock }) => {
    await app.locator("html").evaluate(node => {
      Object.defineProperty(node.ownerDocument.defaultView.navigator, "clipboard", {
        value: { writeText: async text => { node.dataset.copiedTemplate = text; } },
      });
    });
    await app.getByRole("button", { name: "设置", exact: true }).click();
    await tab(app, "目标期刊").click();
    const target = app.getByRole("tabpanel", { name: "目标期刊" });
    await target.getByRole("textbox", { name: "目标期刊模板检索" }).fill("CVPR");
    await target.getByRole("button", { name: "请求 AI 适配此模板" }).click();
    await target.getByText("已复制模板要求").waitFor();
    assert.match(await app.locator("html").getAttribute("data-copied-template"), /"venue": "CVPR"/);
    assert.deepEqual(mock.messages, []);
  });
});

test("heading pill and shortcuts convert H1, H2, H3 and Body while retaining an attached label", async () => {
  const begin = 20;
  let source = "\\subsection{Sample}\\label{sec:sample}";
  const heading = () => {
    const tex = source.slice(0, source.indexOf("\\label"));
    const command = /^\\(\w+)/.exec(tex)?.[1];
    return command ? { heading: { command, tex, body: "Sample", span: [begin, begin + tex.length] } } : {};
  };
  await withStudio({ apiVersion: 4, heading, turbo: true, actionFrames: true }, async ({ page, app, mock }) => {
    const liveCanvas = app.locator('article[data-page="1"] canvas[data-turbo-strips="0"]');
    const toolbar = app.getByRole("toolbar", { name: "文本样式" });
    for (const [level, shortcut, expected] of [["H1", null, "\\section{Sample}"], ["H2", "Control+Alt+2", "\\subsection{Sample}"],
      ["H3", "Control+Alt+3", "\\subsubsection{Sample}"], ["正文", "Control+Alt+0", "Sample"]]) {
      const count = mock.directEdits.length;
      await selectSample(page, app);
      const trigger = toolbar.locator('[aria-haspopup="menu"]');
      await waitUntil(() => trigger.isEnabled(), "heading toolbar ready");
      if (shortcut) await page.keyboard.press(shortcut);
      else {
        await trigger.click();
        await app.getByRole("menuitemradio", { name: /^H1 / }).click();
      }
      await waitUntil(() => mock.directEdits.length === count + 1, `saved ${level}`);
      await liveCanvas.waitFor();
      await toolbar.waitFor({ state: "hidden" });
      const edit = mock.directEdits.at(-1);
      const [start, end] = edit.edit_span.map(offset => offset - begin);
      assert.equal(source.slice(start, end), edit.original_snippet);
      source = source.slice(0, start) + edit.replacement + source.slice(end);
      assert.equal(source, `${expected}\\label{sec:sample}`);
    }
  });
});

for (const [option, expected] of [[/^H1 /, "\\section{Facility}"], ["正文", "Facility"]]) {
  test(`Facility heading dropdown replaces the outer subsection with ${expected}`, async () => {
    const command = "\\subsection{Facility}";
    const label = "\\label{sec:facility}";
    const source = command + label;
    const start = 20;
    const phraseStart = start + command.indexOf("Facility");
    const heading = { tex_snippet: source, edit_span: [start, start + source.length],
      phrase_tex: "Facility", phrase_span: [phraseStart, phraseStart + "Facility".length] };
    const words = [[40, 45, 55, 58, "1.1"], [61, 45, 111, 58, "Facility"]];
    await withStudio({ apiVersion: 4, heading, words }, async ({ page, app, mock }) => {
      await page.mouse.dblclick(...(await pagePoint(app))(81, 51));
      const toolbar = app.getByRole("toolbar", { name: "文本样式" });
      await toolbar.getByRole("button", { name: "H2", exact: true }).click();
      assert.equal(mock.lookups[0].selected_text, "Facility");
      await app.getByRole("menuitemradio", { name: option }).click();
      await waitUntil(() => mock.directEdits.length === 1, "Facility heading conversion");
      const { edit_span: span, original_snippet: original, replacement } = mock.directEdits[0];
      assert.deepEqual([span, original], [[start, start + command.length], command]);
      assert.equal(source.slice(0, span[0] - start) + replacement + source.slice(span[1] - start), expected + label);
    });
  });
}

for (const preceding of [0, 1]) {
  test(`numbered Introduction heading enforces hierarchy with preceding level ${preceding}`, async () => {
    const tex = "\\section{Introduction}";
    const start = 20;
    const heading = { heading_level: 1, preceding_heading_level: preceding, has_child_headings: true,
      phrase_tex: "Introduction", phrase_span: [start + 9, start + 21],
      heading: { command: "section", tex, body: "Introduction", span: [start, start + tex.length] } };
    const words = [[40, 45, 51, 58, "1."], [57, 45, 128, 58, "Introduction"]];
    await withStudio({ apiVersion: 4, heading, words, turbo: true, actionFrames: true }, async ({ page, app, mock }) => {
      const point = await pagePoint(app);
      await page.mouse.dblclick(...point(83, 51));
      const toolbar = app.getByRole("toolbar", { name: "文本样式" });
      const trigger = toolbar.getByRole("button", { name: "H1", exact: true });
      await trigger.waitFor();
      assert.equal(await toolbar.locator('[aria-haspopup="menu"]').count(), 1);
      assert.equal(mock.lookups[0].selected_text, "Introduction");
      const [left] = point(57, 51);
      assert.ok(Math.abs((await app.locator(selectionHighlight).boundingBox()).x - left) < 2);
      await trigger.click();
      const menu = app.getByRole("menu", { name: "标题级别" });
      await menu.waitFor();
      assert.equal(await menu.getByRole("menuitemradio").count(), 4);
      assert.equal(await menu.getByRole("menuitemradio", { name: /^H1 /, checked: true }).count(), 1);
      assert.equal(await menu.getByRole("menuitemradio", { name: /^H2 / }).isDisabled(), preceding === 0);
      assert.equal(await menu.getByRole("menuitemradio", { name: /^H3 / }).isDisabled(), true);
      await menu.getByText(preceding === 0 ? "上方尚无 H1，避免产生 0.1 编号" : "当前 H1 下尚无 H2，避免产生 x.0.1 编号").first().waitFor();
      await assertInsideViewport(page, menu, "heading menu");
      await page.keyboard.press(preceding === 0 ? "Control+Alt+2" : "Control+Alt+3");
      await app.getByRole("status").filter({ hasText: preceding === 0 ? "上方尚无 H1" : "当前 H1 下尚无 H2" }).waitFor();
      assert.equal(mock.directEdits.length, 0);
      const option = preceding === 0 ? "正文" : /^H2 /;
      await menu.getByRole("menuitemradio", { name: option }).click();
      await waitUntil(() => mock.directEdits.length === 1, "heading demotion saved");
      const edit = mock.directEdits[0];
      assert.deepEqual([edit.edit_span, edit.original_snippet, edit.replacement],
        [heading.heading.span, tex, preceding === 0 ? "Introduction" : "\\subsection{Introduction}"]);
      await app.getByRole("status").filter({ hasText: "已调整标题层级，请注意下方子标题编号变化" }).waitFor();
    });
  });
}

test("typing after double-clicking a numbered heading replaces only the heading body", async () => {
  const body = "Introduction";
  const tex = `\\section{${body}}`;
  const box = [40, 45, 40 + 8 * `1. ${body}`.length, 58];
  const paragraph = { ...stageAParagraph({ tex: body, box, chars: Array.from(`1. ${body}`) }),
    block_kind: "heading", prefix_text: "1. ", source_sha256: "fixture-sha" };
  const heading = { heading_level: 1, preceding_heading_level: 0, has_child_headings: false,
    phrase_tex: body, phrase_span: paragraph.edit_span, phrase_byte_span: paragraph.byte_span,
    heading: { command: "section", tex, body, span: [91, 91 + tex.length] } };
  const words = [[40, 45, 56, 58, "1."], [64, 45, box[2], 58, body]];
  await withStudio({ apiVersion: 4, heading, paragraph, words, turbo: true }, async ({ page, app, mock }) => {
    await page.mouse.dblclick(...(await pagePoint(app))(85, 51));
    await app.getByRole("button", { name: "H1", exact: true }).waitFor();
    await page.keyboard.type("M");
    await waitUntil(() => mock.turboRequests.length === 1, "replaced heading body");
    const first = mock.turboRequests[0];
    assert.deepEqual([first.args.byte_offset, first.args.delete_len, first.args.insert_text], [100, body.length, "M"]);
    first.release({});
    await app.locator(visualCaret).waitFor();
    await page.keyboard.type("e");
    await waitUntil(() => mock.turboRequests.length === 2, "continued typing in heading");
    const second = mock.turboRequests[1];
    assert.deepEqual([second.args.byte_offset, second.args.delete_len, second.args.insert_text], [101, 0, "e"]);
    second.release({});
    assert.equal(mock.directEdits.length, 0);
  });
});

async function waitUntil(check, message, timeout = 5_000) {
  const deadline = Date.now() + timeout;
  while (!(await check())) {
    if (Date.now() > deadline) throw new Error(`Timed out waiting for ${message}`);
    await new Promise(resolve => setTimeout(resolve, 10));
  }
}

async function assertInsideViewport(page, locator, label) {
  await page.waitForTimeout(220); // Let the 180 ms pop-in scale settle before measuring.
  const box = await locator.boundingBox();
  assert.ok(box, `${label} is visible`);
  const { width, height } = page.viewportSize();
  const gaps = { left: box.x, top: box.y, right: width - box.x - box.width, bottom: height - box.y - box.height };
  for (const [edge, gap] of Object.entries(gaps)) {
    assert.ok(gap >= 20, `${label} is ${gap.toFixed(1)} px from the ${edge} viewport edge`);
  }
  return box;
}

function stageAParagraph({ tex, box, chars = Array.from(tex) }) {
  const [x0, y0, , y1] = box;
  const xs = chars.reduce((list, _, i) => [...list, x0 + (i + 1) * 8], [x0]);
  return {
    direct_editable: true, file: texPath, line: 1, source_sha256: "sha-0", edit_span: [100, 100 + Array.from(tex).length],
    byte_span: [100, 100 + new TextEncoder().encode(tex).length], tex_snippet: tex, paragraph_box_bp: [x0, y0, xs.at(-1), y1],
    pdf_lines: [{ text: chars.join(""), x0_bp: x0, x1_bp: xs.at(-1), y0_bp: y0, y1_bp: y1, baseline_y_bp: y1 - 3,
      width_bp: xs.at(-1) - x0, char_xs_bp: xs }],
    clicked_line_index: 0, clicked_char_in_line: chars.length, first_baseline_y_bp: y1 - 3, font_size_bp: 10,
    line_height_bp: 12, line_count: 1, first_line_indent_bp: 0, caret_text_offset: chars.length,
  };
}

test("a single direct-edit click opens the display formula editor", async () => {
  const box = [40, 45, 88, 58];
  const tex = "\\begin{align}x&=42\\end{align}";
  const paragraph = { ...stageAParagraph({ tex, box, chars: Array.from("x=42") }), block_kind: "math",
    math_delim: ["\\begin{align}", "\\end{align}"], math_inner: "x&=42" };
  await withStudio({ apiVersion: 4, words: [[...box, "x=42", true]], paragraph }, async ({ page, app }) => {
    await page.mouse.click(...(await pagePoint(app))(57, 51));
    const editor = app.getByRole("dialog", { name: "公式编辑器" });
    assert.equal((await formulaLatex(editor)).replace(/\s/g, ""), tex);
  });
});

test("Stage A keeps the page prose caret height beside a 22 bp inline formula", async () => {
  const tex = "Plain prose here.\nMore prose beside $e = m \\times c^2$.";
  const plain = [40, 45, 123, 56];
  const formula = [40, 59, 210, 81];
  const cleanLine = stageAParagraph({ tex, box: plain, chars: Array.from("Plain prose here.") }).pdf_lines[0];
  const mathLine = { ...stageAParagraph({ tex, box: formula, chars: Array.from("More prose beside e = m × c².") }).pdf_lines[0],
    baseline_y_bp: 73, text_band_bp: [65, 76] };
  const paragraph = args => ({
    ...stageAParagraph({ tex, box: [40, 45, 210, 81] }),
    pdf_lines: [cleanLine, mathLine],
    clicked_line_index: args.y_bp >= 59 ? 1 : 0, clicked_char_in_line: 3,
    // The old per-paragraph font estimate would produce a much taller caret.
    font_size_bp: args.y_bp >= 59 ? 22 : 10, median_line_h_bp: 11,
  });
  await withStudio({ apiVersion: 4, turbo: true, paragraph,
    words: [[...plain, "Plain prose here."], [40, 65, 142, 76, "More prose beside"], [145, 59, 210, 81, "e = m × c²."]],
  }, async ({ page, app }) => {
    const point = await pagePoint(app);
    const caret = app.locator("[data-stage-a-caret-visual]");
    await page.mouse.click(...point(57, 50));
    await caret.waitFor();
    const first = await caret.boundingBox();
    await page.mouse.click(...point(57, 70));
    await waitUntil(async () => (await caret.boundingBox())?.y > first.y + 5, "caret on the formula line");
    const second = await caret.boundingBox();
    const elevenBp = point(0, 11)[1] - point(0, 0)[1];
    assert.ok(Math.abs(first.height - elevenBp) < 1, "plain-line caret uses the page prose height");
    assert.ok(Math.abs(second.height - first.height) <= first.height * 0.15);
    assert.ok(Math.abs(second.y + second.height / 2 - point(0, 70.5)[1]) < 1, "caret is centered on the prose band");
  });
});

test("a single or double click on either trailing script opens the full inline formula", async () => {
  const words = [[40, 45, 176, 58, "identical throughout."], [180, 45, 185, 58, "5"], [185, 36, 189, 44, "6"]];
  const tex = "$5^{6}$";
  const rects_bp = [[180, 45, 5, 13], [185, 45, 4, 13]];
  const field = { is_math: true, semantic_kind: "math", math_delim: ["$", "$"], math_inner: "5^{6}",
    phrase_span: [22, 29], phrase_tex: tex, selected_text: "5 6", rects_bp };
  const paragraph = args => args.x_bp >= 180 ? {
    ...stageAParagraph({ tex, box: [180, 45, 189, 58] }), ...field, block_kind: "math", edit_span: [22, 29],
  } : undefined;
  await withStudio({ apiVersion: 4, words, field, paragraph }, async ({ page, app, mock }) => {
    const editor = app.getByRole("dialog", { name: "公式编辑器" });
    const point = await pagePoint(app);
    for (const method of ["click", "dblclick"]) {
      for (const [x, y] of [[182, 51], [187, 40]]) {
        await page.mouse[method](...point(x, y));
        await editor.waitFor();
        assert.equal(await formulaLatex(editor), "5^6", `${method} at ${x},${y}`);
        assert.equal(await app.locator('[data-pdf-selection="math"]').count(), 2);
        if (method === "dblclick") await waitUntil(() => mock.lookups.some(request => request.semantic_field && Math.abs(request.y_bp - y) < 1), "exact semantic click");
        if (method === "dblclick" && y === 40) {
          await typeFormula(editor, "5^7", { replace: true });
          await editor.getByRole("button", { name: "确认" }).click();
          await waitUntil(() => mock.directEdits.length === 1, "trailing formula edit persisted");
          assert.deepEqual([mock.directEdits[0].edit_span, mock.directEdits[0].replacement], [[22, 29], "$5^7$"]);
        }
        await page.keyboard.press("Escape");
        await editor.waitFor({ state: "hidden" });
      }
    }
  });
});

test("the editor opens on a radical drawn between PDF text spans", async () => {
  const tex = "$\\sqrt{20^5}$";
  const rects_bp = [[123, 45, 26, 11]];
  const field = { is_math: true, semantic_kind: "math", math_delim: ["$", "$"], math_inner: "\\sqrt{20^5}",
    phrase_span: [0, tex.length], phrase_tex: tex, selected_text: "20⁵", rects_bp };
  const paragraph = { ...stageAParagraph({ tex, box: [123, 45, 149, 56] }), ...field, block_kind: "math" };
  await withStudio({ apiVersion: 4, words: [[40, 45, 120, 56, "super-exponential"], [132, 45, 149, 56, "20⁵"]],
    field, paragraph }, async ({ page, app }) => {
    const point = await pagePoint(app);
    const editor = app.getByRole("dialog", { name: "公式编辑器" });
    for (const method of ["click", "dblclick"]) {
      await page.mouse[method](...point(129, 50));
      await editor.waitFor();
      assert.equal(await formulaLatex(editor), "\\sqrt{20^5}");
      const highlight = await app.locator('[data-pdf-selection="math"]').boundingBox();
      assert.ok(Math.abs(highlight.x - point(123, 45)[0]) < 1);
      await page.keyboard.press("Escape");
      await editor.waitFor({ state: "hidden" });
    }
  });
});

test("right-click Source preserves LaTeX and uses the Turbo frame or full-build fallback", async () => {
  const box = [40, 45, 136, 58];
  for (const [turbo, tex, rendered, replacement] of [
    [true, "Test Author\\aff{1}", "Test Author1", "Test Editor\\aff{1}"],
    [false, "\\textcolor{red}{laminar flow}", "laminar flow", "\\textcolor{red}{turbulent flow}"],
  ]) {
    const paragraph = stageAParagraph({ tex, box, chars: Array.from(rendered) });
    await withStudio({ apiVersion: 4, turbo, actionFrames: turbo, words: [[...box, rendered]], paragraph }, async ({ page, app, mock }) => {
      const point = (await pagePoint(app))(60, 51);
      const popup = app.getByRole("dialog", { name: "原文窗口" });
      const input = popup.getByRole("textbox", { name: "段落 LaTeX 源文" });
      await page.mouse.click(...point, { button: "right" });
      await app.getByRole("menuitem", { name: "原文窗口" }).click();
      assert.equal(await input.inputValue(), tex);
      await input.fill("discarded");
      await popup.getByRole("button", { name: "取消" }).click();
      await popup.waitFor({ state: "hidden" });
      await page.mouse.click(...point, { button: "right" });
      await app.getByRole("menuitem", { name: "原文窗口" }).click();
      assert.equal(await input.inputValue(), tex);
      await input.fill(replacement);
      assert.equal(mock.directEdits.length, 0);
      assert.equal(await app.locator("[contenteditable=true]").count(), 0);
      await popup.getByRole("button", { name: "确认" }).click();
      await popup.waitFor({ state: "hidden" });
      assert.equal(mock.directEdits.length, 1);
      assert.deepEqual(mock.directEdits[0], { page: 1, tex_path: texPath, target_file: texPath,
        source_sha256: "sha-0", edit_span: paragraph.edit_span, original_snippet: tex,
        replacement, show_remarks: false, doc_mode: "normal" });
      if (turbo) await app.locator('canvas[data-turbo-strips="0"]').waitFor();
    });
  }
});

test("the larger Source window keeps compact branded actions and fits narrow viewports", async () => {
  const box = [236, 45, 290, 58];
  const paragraph = stageAParagraph({ tex: "Sample $x^2$", box, chars: Array.from("Sample x2") });
  await withStudio({ apiVersion: 4, theme: "dark", wordBox: box, paragraph, viewport: { width: 900, height: 620 } }, async ({ page, app }) => {
    await page.mouse.click(...(await pagePoint(app))(260, 51), { button: "right" });
    await app.getByRole("menuitem", { name: "原文窗口" }).click();
    const source = app.getByRole("dialog", { name: "原文窗口" });
    const bounds = await assertInsideViewport(page, source, "Source window");
    assert.ok(bounds.width >= 500);
    assert.equal(bounds.width, 680);
    await source.getByText("原文窗口", { exact: true }).waitFor();
    const textarea = await source.getByRole("textbox").boundingBox();
    assert.ok(textarea.height >= 260 && textarea.height <= 620 * 0.5);
    for (const name of ["取消", "确认"]) {
      const button = source.getByRole("button", { name });
      const style = await button.evaluate(node => {
        const { height, paddingLeft, fontSize } = getComputedStyle(node);
        return { height, paddingLeft, fontSize };
      });
      assert.deepEqual(style, { height: "28px", paddingLeft: "12px", fontSize: "12px" });
    }
    const confirm = source.getByRole("button", { name: "确认" });
    for (const token of ["bg-brand", "text-brand-foreground", "hover:bg-brand/90"]) {
      assert.ok((await confirm.getAttribute("class")).split(/\s+/).includes(token));
    }
    const backgrounds = await confirm.evaluate(node => {
      const brandSwatch = node.ownerDocument.createElement("span");
      brandSwatch.style.backgroundColor = "var(--brand)";
      node.append(brandSwatch);
      const colors = [getComputedStyle(node).backgroundColor, getComputedStyle(brandSwatch).backgroundColor];
      brandSwatch.remove();
      return colors;
    });
    assert.equal(backgrounds[0], backgrounds[1]);
    assert.notEqual(backgrounds[0], "rgb(255, 255, 255)");
    await page.keyboard.press("Escape");
    await source.waitFor({ state: "hidden" });
    await page.mouse.click(...(await pagePoint(app))(260, 51));
    assert.equal((await assertInsideViewport(page, source, "offline Source window")).width, 680);
    assert.ok((await source.getByRole("textbox").boundingBox()).height >= 260);
    await page.setViewportSize({ width: 410, height: 620 });
    assert.equal((await assertInsideViewport(page, source, "narrow Source window")).width, 410 - 48);
  });
});

test("popovers, bars, and dialogs keep 24 px from every viewport edge", async () => {
  const box = [236, 45, 290, 58];
  const paragraph = stageAParagraph({ tex: "Sample $x^2$", box, chars: Array.from("Sample x2") });
  await withStudio({ apiVersion: 3, wordBox: box, paragraph, viewport: { width: 760, height: 620 } }, async ({ page, app }) => {
    // The inline formula popover opens at a word near the right edge of the page.
    await selectSample(page, app, 237, 289);
    await page.keyboard.press("Control+Shift+M");
    const insert = app.getByRole("dialog", { name: "确认插入" });
    const formula = await assertInsideViewport(page, insert, "inline formula popover");
    const [wordRight] = (await pagePoint(app))(290, 51);
    assert.ok(wordRight + formula.width > 760 - 24, "the formula popover needed the collision shift");
    await page.keyboard.press("Escape");
    await insert.waitFor({ state: "hidden" });

    // The Source editor stays within the safe viewport even at the edge of the page.
    const point = await pagePoint(app);
    await page.mouse.click(...point(260, 51), { button: "right" });
    await app.getByRole("menuitem", { name: "原文窗口" }).click();
    const plain = app.getByRole("dialog", { name: "原文窗口" });
    const plainBox = await assertInsideViewport(page, plain, "Source window");
    assert.ok(760 - plainBox.x - plainBox.width >= 23.5);
    assert.ok(plainBox.x >= 23.5 && plainBox.y >= 23.5 && 620 - plainBox.y - plainBox.height >= 23.5);
    await page.keyboard.press("Escape");
    await plain.waitFor({ state: "hidden" });

    // Client points on the visible page: the middle, then just inside the bottom-right corner.
    for (const [x, y, label] of [[150, 300, "insert toolbar"], [730, 540, "insert toolbar at the viewport corner"]]) {
      await page.mouse.click(x, y, { button: "right" });
      await assertInsideViewport(page, app.getByRole("menu", { name: "插入工具栏" }), label);
      await page.keyboard.press("Escape");
    }

    await page.keyboard.press("Control+f");
    await assertInsideViewport(page, app.getByRole("search"), "find bar");
    await page.keyboard.press("Escape");
    await app.getByRole("button", { name: "设置", exact: true }).click();
    await assertInsideViewport(page, app.getByRole("dialog", { name: "设置", exact: true }), "Settings dialog");
  });
});

test("a modeless click edits prose next to a macro while engine health is still checking", async () => {
  const tex = "A turbulent flow \\custom{X} continues.";
  const rendered = "A turbulent flow * continues.";
  const box = [40, 45, 272, 58];
  const paragraph = { ...stageAParagraph({ tex, box, chars: Array.from(rendered) }), clicked_char_in_line: 11 };
  await withStudio({ apiVersion: 4, turbo: true, initialAvailability: false, paragraph, words: [[...box, rendered]] },
    async ({ page, app, mock }) => {
      mock.setHealth({ turbo_available: false, turbo_status: "checking", detail: "" });
      await app.getByRole("button", { name: "极速实时引擎" }).click();
      await waitUntil(() => mock.healthChecks.some(request => request.recheck), "transient engine check");
      await page.mouse.click(...(await pagePoint(app))(115, 51));
      await app.locator(visualCaret).waitFor();
      assert.equal(await app.getByRole("dialog", { name: "原文窗口" }).count(), 0);
      await page.keyboard.type("!");
      await waitUntil(() => mock.turboRequests.length === 1, "live edit next to a macro");
      const { insert_text, byte_offset, delete_len } = mock.turboRequests[0].args;
      assert.deepEqual([insert_text, byte_offset, delete_len], ["!", paragraph.byte_span[0] + 11, 0]);
      mock.turboRequests[0].release({});
      await page.keyboard.press("Control+s");
      await waitUntil(() => mock.flushes.length === 1, "flush while the caret is active");
      assert.equal(mock.compiles.length, 0);
    });
});

test("Turbo typing sends fast band frames, echoes at 0 ms, and settles at 144 DPI", async () => {
  const paragraph = stageAParagraph({ tex: "Sample", box: [40, 45, 88, 58] });
  await withStudio({ apiVersion: 3, turbo: true, paragraph }, async ({ page, app, mock }) => {
    await app.getByRole("textbox", { name: "页码" }).press("Control+0");
    const point = await pagePoint(app);
    await page.mouse.click(...point(64, 51));
    const input = app.getByRole("textbox", { name: "原位光标输入" });
    await input.waitFor({ state: "attached" });
    const caret = app.locator("[data-stage-a-caret-visual]");
    const echo = app.locator("[data-turbo-echo]");
    const canvas = app.locator("canvas[data-turbo-strips]");
    const caretX = async () => Number((await caret.evaluate(node => node.style.transform)).match(/translate3d\(([-\d.]+)px/)[1]);
    assert.equal(await caret.evaluate(node => node.style.transition), "none", "the first placement snaps");
    const start = await caretX();

    // First keystroke: no Turbo base yet, so a full 144 DPI page without text (no 108 DPI downsampling blur).
    await input.press("a");
    assert.equal(await echo.getAttribute("data-turbo-echo"), "a", "the echo is up before the server replies");
    assert.equal(await caret.locator(".pdf-caret-ripple").count(), 1);
    assert.match(await caret.evaluate(node => node.style.transition), /transform 60ms cubic-bezier\(0\.22, 1, 0\.36, 1\)/);
    const echoed = await caretX();
    assert.ok(echoed > start + 2, `the caret advanced by the measured glyph (${start} -> ${echoed})`);
    await waitUntil(() => mock.turboRequests.length === 1, "the first typing frame");
    const first = mock.turboRequests[0].args;
    assert.deepEqual([first.include_text, first.dpi, first.typing, first.insert_text, first.byte_offset], [false, 144, true, "a", 106]);
    assert.ok(!("clip_band_bp" in first), "no strip without a Turbo base");
    mock.turboRequests[0].release({});
    await echo.waitFor({ state: "detached" });
    await canvas.waitFor();
    assert.equal(await canvas.getAttribute("data-turbo-strips"), "0");
    assert.equal(await caretX(), echoed, "the caret keeps its optimistic advance until geometry arrives");

    // Next keystroke: a 144 DPI strip around the paragraph, composited without a full repaint.
    await input.press("b");
    assert.equal(await echo.getAttribute("data-turbo-echo"), "ab");
    await waitUntil(() => mock.turboRequests.length === 2, "the band frame");
    const second = mock.turboRequests[1].args;
    assert.deepEqual([second.clip_band_bp, second.include_text, second.dpi], [[0, 106], false, 144]);
    mock.turboRequests[1].release({ band_bp: [0, 106], dpi: 144 });
    await echo.waitFor({ state: "detached" });
    await waitUntil(async () => await canvas.getAttribute("data-turbo-strips") === "1", "the composited strip");
    assert.ok(await caretX() > echoed + 2);

    // 250 ms after the last keystroke the page settles at 144 DPI with fresh text_lines.
    await waitUntil(() => mock.turboRequests.length === 3, "the idle settle frame", 2_000);
    const settle = mock.turboRequests[2].args;
    assert.deepEqual([settle.include_text, settle.dpi, settle.typing], [true, 144, false]);
    assert.deepEqual([settle.byte_offset, settle.delete_len, settle.insert_text], [100, 0, ""]);
    assert.ok(!("clip_band_bp" in settle));
    const xs = [40, 48, 56, 64, 72, 80, 88, 95, 103];
    mock.turboRequests[2].release({ text_lines: [{ text: "Sampleab", x0_bp: 40, x1_bp: 103, y0_bp: 45, y1_bp: 58,
      baseline_y_bp: 55, width_bp: 63, char_xs_bp: xs }] });
    await waitUntil(async () => await canvas.getAttribute("data-turbo-strips") === "0", "the full settle repaint");
    const scale = (await app.getByLabel("第 1 页", { exact: true }).boundingBox()).width / 300;
    await waitUntil(async () => Math.abs(await caretX() - 103 * scale) < 0.5, "the caret on the real glyph edge");
    assert.equal(await echo.count(), 0);
    assert.equal(mock.turboRequests.length, 3, "no frames after the settle");
  });
});

const sampleBox = [40, 45, 88, 58];
const stageA = "[data-stage-a-caret]";
const visualCaret = "[data-stage-a-caret-visual]";
const echoStrip = "[data-turbo-echo]";
const selectionHighlight = "[data-pdf-selection]";
const metric = text => stageAParagraph({ tex: text, box: sampleBox }).pdf_lines[0];
const caretTargetX = locator => locator.evaluate(node => new DOMMatrix(node.style.transform).m41);

async function zoomToMaximum(app) {
  await app.getByLabel("第 1 页", { exact: true }).evaluate(paper => {
    const box = paper.getBoundingClientRect();
    for (let step = 0; step < 5; step++) {
      paper.dispatchEvent(new WheelEvent("wheel", { bubbles: true, cancelable: true, ctrlKey: true, deltaY: -120,
        clientX: box.left + box.width * 64 / 300, clientY: box.top + box.height * 51 / 400 }));
    }
  });
  await app.getByRole("toolbar", { name: "PDF 导航与缩放" }).getByText("400%", { exact: true }).waitFor();
}

test("Turbo at 400% types at 288 DPI and settles at 432 DPI", async () => {
  await withStudio({ apiVersion: 5, turbo: true, paragraph: stageAParagraph({ tex: "Sample", box: sampleBox }) },
    async ({ page, app, mock }) => {
      await app.getByRole("textbox", { name: "页码" }).press("Control+0");
      await zoomToMaximum(app);
      await page.mouse.click(...(await pagePoint(app))(64, 51));
      const input = app.locator(stageA);
      const canvas = app.locator("canvas[data-turbo-dpi]");
      await input.press("a");
      await waitUntil(() => mock.turboRequests.length === 1, "full typing frame at 400%");
      const first = mock.turboRequests[0];
      assert.deepEqual([first.args.typing, first.args.dpi, first.args.clip_band_raster], [true, 288, false]);
      first.release({ text_lines: [metric("Samplea")], text_band_bp: [0, 106] });
      await app.locator('canvas[data-turbo-dpi="288"][data-turbo-strips="0"]').waitFor();

      await input.press("b");
      await waitUntil(() => mock.turboRequests.length === 2, "same-DPI typing strip");
      const strip = mock.turboRequests[1];
      assert.deepEqual([strip.args.dpi, strip.args.clip_band_raster], [288, true]);
      strip.release({ band_bp: [0, 106], text_lines: [metric("Sampleab")], text_band_bp: [0, 106] });
      await app.locator('canvas[data-turbo-dpi="288"][data-turbo-strips="1"]').waitFor();

      await waitUntil(() => mock.turboRequests.length === 3, "sharp idle settle");
      const settle = mock.turboRequests[2];
      assert.deepEqual([settle.args.typing, settle.args.dpi, settle.args.include_text], [false, 432, true]);
      assert.equal(settle.args.clip_band_bp, undefined);
      settle.release({ text_lines: [metric("Sampleab")] });
      await app.locator('canvas[data-turbo-dpi="432"][data-turbo-strips="0"]').waitFor();
      assert.equal(mock.turboRenders.length, 0, "the draft settles without a competing zoom render");

      await input.press("c");
      await waitUntil(() => mock.turboRequests.length === 4, "new typing frame over a different-DPI base");
      const next = mock.turboRequests[3];
      assert.deepEqual([next.args.dpi, next.args.clip_band_raster, next.args.include_band_text], [288, false, true]);
      next.release({ text_lines: [metric("Sampleabc")], text_band_bp: [0, 106] });
      await waitUntil(async () => await canvas.getAttribute("data-turbo-dpi") === "288", "new full typing base");
      assert.equal(await canvas.getAttribute("data-turbo-strips"), "0");
    });
});

test("zooming in upgrades a settled 144 DPI Turbo raster and keeps its searchable text", async () => {
  await withStudio({ apiVersion: 5, turbo: true, deferTurboRender: true, paragraph: stageAParagraph({ tex: "Sample", box: sampleBox }) },
    async ({ page, app, mock }) => {
      await app.getByRole("textbox", { name: "页码" }).press("Control+0");
      await page.mouse.click(...(await pagePoint(app))(64, 51));
      await app.locator(stageA).press("a");
      await waitUntil(() => mock.turboRequests.length === 1, "100% typing frame");
      assert.equal(mock.turboRequests[0].args.dpi, 144);
      mock.turboRequests[0].release({ text_lines: [metric("Samplea")], text_band_bp: [0, 106] });
      await waitUntil(() => mock.turboRequests.length === 2, "100% settle");
      assert.equal(mock.turboRequests[1].args.dpi, 144);
      mock.turboRequests[1].release({ text_lines: [metric("Samplea")] });
      const caret = app.locator(visualCaret);
      await waitUntil(async () => await caret.getAttribute("data-caret-solid") === null, "settled caret at 100%");
      await app.locator('canvas[data-turbo-dpi="144"]').waitFor();

      await zoomToMaximum(app);
      await waitUntil(() => mock.turboRenders.length === 1, "debounced zoom upgrade");
      const { args, release } = mock.turboRenders[0];
      assert.deepEqual([args.page, args.dpi, args.include_text], [1, 432, false]);
      await app.locator('canvas[data-turbo-dpi="144"]').waitFor();
      const png = await caret.evaluate(() => {
        const raster = document.createElement("canvas");
        raster.width = 2;
        raster.height = 3;
        return raster.toDataURL().split(",")[1];
      });
      release({ png_b64: png });
      const canvas = app.locator('canvas[data-turbo-dpi="432"]');
      await canvas.waitFor();
      assert.deepEqual(await canvas.evaluate(node => [node.width, node.height]), [2, 3]);
      await app.getByRole("button", { name: "文内搜索" }).click();
      await app.getByRole("textbox", { name: "搜索 PDF 文本…" }).fill("Samplea");
      await app.getByRole("search").getByText("1/1", { exact: true }).waitFor();
    });
});

test("the Stage A caret stays solid through typing and navigation and blinks again at idle", async () => {
  await withStudio({ apiVersion: 3, turbo: true, paragraph: stageAParagraph({ tex: "Sample", box: sampleBox }) },
    async ({ page, app, mock }) => {
      await page.mouse.click(...(await pagePoint(app))(64, 51));
      const input = app.locator(stageA);
      const caret = app.locator(visualCaret);
      const solid = () => caret.getAttribute("data-caret-solid");
      const animation = () => caret.evaluate(node => getComputedStyle(node).animationName);
      await caret.waitFor();
      assert.equal(await solid(), "true", "initial placement");
      await waitUntil(async () => await solid() === null, "idle caret after placement");
      assert.equal(await animation(), "pdf-caret-blink");

      await input.press("a");
      await waitUntil(() => mock.turboRequests.length === 1, "held typing frame");
      await pause(575);
      assert.equal(await solid(), "true", "pending echo holds the caret past the activity timer");
      assert.equal(await animation(), "none");
      assert.equal(await caret.evaluate(node => getComputedStyle(node).opacity), "1");
      mock.turboRequests[0].release({ text_lines: [metric("Samplea")] });
      await waitUntil(async () => await solid() === null, "idle caret after confirmation");

      await input.press("ArrowLeft");
      assert.equal(await solid(), "true", "arrow navigation");
      await pause(300);
      await input.press("ArrowLeft");
      await pause(300);
      assert.equal(await solid(), "true", "a second arrow resets the idle timer");
      await waitUntil(async () => await solid() === null, "idle caret after navigation");
      assert.equal(await animation(), "pdf-caret-blink");
    });
});

for (const family of ["KaTeX_Main", "Times New Roman", "Arial"]) {
  test(`the instant echo matches ${family} ink advances`, async () => {
    const paragraph = stageAParagraph({ tex: "Sample", box: sampleBox });
    await withStudio({ apiVersion: 3, turbo: true, paragraph }, async ({ page, app, mock }) => {
      const paper = app.getByLabel("第 1 页", { exact: true });
      const line = paragraph.pdf_lines[0];
      const { xs, loaded } = await paper.evaluate(async (_, { family, text, x0, size }) => {
        const font = `400 ${size}px "${family}"`;
        const faces = await document.fonts.load(font, text);
        const context = document.createElement("canvas").getContext("2d");
        context.font = font;
        return { loaded: faces.some(face => face.status === "loaded"),
          xs: [x0, ...Array.from(text, (_, i) => x0 + context.measureText(text.slice(0, i + 1)).width)] };
      }, { family, text: line.text, x0: line.x0_bp, size: paragraph.font_size_bp });
      if (family === "KaTeX_Main") assert.equal(loaded, true, "bundled Computer Modern is loaded");
      line.char_xs_bp = xs;
      line.x1_bp = xs.at(-1);
      line.width_bp = line.x1_bp - line.x0_bp;
      await page.mouse.click(...(await pagePoint(app))(60, 51));
      await app.locator(stageA).press("a");
      const echo = app.locator(echoStrip).locator("text").first();
      assert.equal(await echo.evaluate(node => node.style.fontFamily.split(",")[0].replaceAll('"', "")), family);
      await waitUntil(() => mock.turboRequests.length === 1, "typing request after the echo");
      mock.turboRequests[0].release({ text_lines: [metric("Samplea")] });
    });
  });
}

test("typing test input keeps the painted caret at each Turbo glyph edge before settle", async () => {
  const original = "Sample";
  const paragraph = stageAParagraph({ tex: original, box: sampleBox });
  await withStudio({ apiVersion: 5, turbo: true, paragraph }, async ({ page, app, mock }) => {
    await page.mouse.click(...(await pagePoint(app))(85, 51));
    await app.locator(stageA).waitFor({ state: "attached" });
    const caret = app.locator(visualCaret);
    const echo = app.locator(echoStrip);
    const canvas = app.locator("canvas[data-turbo-strips]");
    const scale = (await app.locator("[data-page='1']").boundingBox()).width / 300;
    let source = original;
    for (const [i, char] of Array.from("test input ").entries()) {
      await page.keyboard.insertText(char);
      source += char;
      await waitUntil(() => mock.turboRequests.length === i + 1, `typing frame ${i + 1}`);
      const request = mock.turboRequests[i];
      assert.deepEqual([request.args.include_text, request.args.include_band_text, request.args.clip_band_raster],
        [false, true, i !== 0]);
      assert.deepEqual(request.args.clip_band_bp, [0, 106]);
      assert.equal(request.args.insert_text, char);
      const text = source.trimEnd();
      const xs = Array.from(text).reduce((edges, glyph) =>
        [...edges, edges.at(-1) + (glyph === "i" || glyph === "t" ? 4 : 7)], [40]);
      const right = xs.at(-1) + 0.4;
      request.release({
        band_bp: i === 0 ? null : [0, 106], text_band_bp: [0, 106],
        text_lines: [{ ...metric(text), x1_bp: xs.at(-1), width_bp: xs.at(-1) - xs[0], char_xs_bp: xs,
          char_rights_bp: [...xs.slice(1, -1), right] }],
      });
      await echo.waitFor({ state: "detached" });
      await waitUntil(async () => await canvas.getAttribute("data-turbo-strips") === String(i), "raster painted");
      const actual = await caret.evaluate(node => new DOMMatrix(node.ownerDocument.defaultView.getComputedStyle(node).transform).m41);
      const target = right * scale;
      assert.ok(Math.abs(await caretTargetX(caret) - target) < 0.02, `caret target for ${JSON.stringify(source)}`);
      assert.ok(Math.abs(actual - target) < 0.02, `painted caret for ${JSON.stringify(source)}: ${actual} vs ${target}`);
      assert.equal(await caret.getAttribute("data-stage-a-char"), String(text.length));
    }
    assert.equal(mock.turboRequests.length, 11, "all painted geometry came from typing requests");
  });
});

test("plain Enter splits Stage A prose in a full Turbo frame and Ctrl+Z rejoins it in one step", async () => {
  const original = "Puffs are triggered one at a time.";
  const splitAt = original.indexOf("triggered");
  const top = original.slice(0, splitAt).trimEnd();
  const bottom = original.slice(splitAt);
  const base = stageAParagraph({ tex: original, box: sampleBox });
  const paragraph = { ...base, block_kind: "prose", clicked_char_in_line: splitAt };
  const second = stageAParagraph({ tex: bottom, box: [52, 69, 150, 82] }).pdf_lines[0];
  let source = original;
  await withStudio({ apiVersion: 4, turbo: true, paragraph, undoFrame: () => {
    source = original;
    return { text_lines: base.pdf_lines, structural_change: true, invalidate_after_page: 1 };
  } }, async ({ page, app, mock }) => {
    await app.getByRole("textbox", { name: "页码" }).press("Control+0");
    await page.mouse.click(...(await pagePoint(app))(65, 51));
    const input = app.locator(stageA);
    const caret = app.locator(visualCaret);
    await input.waitFor({ state: "attached" });
    for (const modifier of ["Shift", "Control", "Alt", "Meta"]) await page.keyboard.press(modifier + "+Enter");
    await input.dispatchEvent("keydown", { key: "Enter", isComposing: true, bubbles: true });
    assert.equal(mock.turboRequests.length, 0);
    await page.keyboard.press("Enter");
    await waitUntil(() => mock.turboRequests.length === 1, "paragraph edit");
    const { args, release } = mock.turboRequests[0];
    assert.equal(args.insert_text, "\n\n");
    assert.equal(args.byte_offset, base.byte_span[0] + splitAt);
    assert.equal(args.delete_len, 0);
    assert.equal(args.include_text, true);
    assert.equal(args.dpi, 144);
    assert.equal(args.typing, false);
    assert.equal(args.clip_band_bp, undefined);
    source = source.slice(0, splitAt) + args.insert_text + source.slice(splitAt);
    assert.equal(source, "Puffs are \n\ntriggered one at a time.");
    const before = await caret.evaluate(node => new DOMMatrix(node.style.transform).m42);
    release({ text_lines: [metric(top), second], structural_change: true, invalidate_after_page: 1 });
    await app.locator("canvas[data-turbo-strips]").waitFor();
    await waitUntil(async () => await caret.getAttribute("data-stage-a-char") === "0", "first glyph of the second paragraph");
    assert.ok(await caret.evaluate(node => new DOMMatrix(node.style.transform).m42) > before);
    assert.equal(await input.evaluate(node => node === node.ownerDocument.activeElement), true);
    const scale = (await app.locator("[data-page]").boundingBox()).width / 300;
    assert.ok(Math.abs(await caretTargetX(caret) - second.x0_bp * scale) < .5);
    await page.keyboard.press("Control+z");
    await waitUntil(() => mock.historyRequests.length === 1, "one undo request");
    assert.equal(source, original);
    assert.equal(mock.directEdits.length, 0);
  });
});

test("Enter inside a heading is ignored until its end, then typing starts after the attached label", async () => {
  const heading = "Measured lifetimes";
  const tail = "}\\label{sec:lifetimes}";
  const paragraph = { ...stageAParagraph({ tex: heading, box: sampleBox }),
    block_kind: "heading", paragraph_break_tail: tail, line_ending: "\r\n", clicked_char_in_line: 4 };
  await withStudio({ apiVersion: 4, turbo: true, paragraph }, async ({ page, app, mock }) => {
    await page.mouse.click(...(await pagePoint(app))(65, 51));
    await app.locator(stageA).waitFor({ state: "attached" });
    await page.keyboard.press("Enter");
    assert.equal(mock.turboRequests.length, 0);
    await page.keyboard.press("End");
    await page.keyboard.press("Enter");
    await waitUntil(() => mock.turboRequests.length === 1, "break after heading");
    const { args, release } = mock.turboRequests[0];
    const afterLabel = paragraph.byte_span[1] + tail.length;
    assert.deepEqual([args.byte_offset, args.insert_text, args.include_text], [afterLabel, "\r\n\r\n", true]);
    await page.keyboard.press("x");
    assert.equal(mock.turboRequests.length, 1);
    release({ text_lines: paragraph.pdf_lines, structural_change: true, invalidate_after_page: 1 });
    await waitUntil(() => mock.turboRequests.length === 2, "queued character after heading break");
    assert.deepEqual([mock.turboRequests[1].args.byte_offset, mock.turboRequests[1].args.insert_text], [afterLabel + 4, "x"]);
    mock.turboRequests[1].release({ text_lines: [metric("x")] });
  });
});

test("a stalled Turbo echo stops covering the PDF and a settled or blurred editor leaves no dotted ink", async () => {
  const paragraph = stageAParagraph({ tex: "Sample", box: sampleBox });
  await withStudio({ apiVersion: 3, turbo: true, paragraph }, async ({ page, app, mock }) => {
    await page.mouse.click(...(await pagePoint(app))(85, 51));
    await app.locator(stageA).waitFor({ state: "attached" });
    await page.clock.install();
    await page.clock.pauseAt(new Date(Date.now() + 100));
    await page.keyboard.press("x");
    const echo = app.locator(echoStrip);
    const dotted = echo.locator('text[style*="dotted"]');
    await page.clock.runFor(150);
    assert.equal(await dotted.count(), 0, "typing at 150 ms has no dotted underline");
    await page.clock.runFor(299);
    assert.equal(await dotted.count(), 0, "the underline stays hidden through 449 ms");
    await page.clock.runFor(1);
    await dotted.waitFor();
    await page.clock.resume();
    await echo.waitFor({ state: "detached" });
    mock.turboRequests[0].release({});
    await waitUntil(() => mock.turboRequests.length === 2, "text geometry after a slow edit");
    mock.turboRequests[1].release({ text_lines: [metric("Samplex")] });
    const caret = app.locator(visualCaret);
    await waitUntil(async () => await caret.getAttribute("data-caret-solid") === null, "idle after the confirmed x");
    assert.equal(await caret.getAttribute("data-stage-a-char"), "7");
    await page.keyboard.press("y");
    await echo.locator('text[style*="dotted"]').waitFor();
    await app.locator("[data-page]").focus();
    await echo.waitFor({ state: "detached" });
    mock.turboRequests[2].release({ text_lines: [metric("Samplexy")] });
  });
});

for (const [label, original, index, typed] of [
  ["line end", "Sample", 6, "speed"],
  ["before punctuation", "Sample, again", 6, "speed"],
  ["mid-word with Unicode", "Sample", 3, "spéed"],
]) {
  test(`Turbo keeps the caret after the last typed character at ${label}`, async () => {
    const paragraph = stageAParagraph({ tex: original, box: sampleBox });
    paragraph.clicked_char_in_line = paragraph.caret_text_offset = index;
    await withStudio({ apiVersion: 3, turbo: true, paragraph }, async ({ page, app, mock }) => {
          await page.mouse.click(...(await pagePoint(app))(40 + 8 * index, 51));
      await app.locator(stageA).waitFor({ state: "attached" });
      const caret = app.locator(visualCaret);
      const echo = app.locator(echoStrip);
      await page.keyboard.press(typed[0]);
      await waitUntil(() => mock.turboRequests.length === 1, "first glyph request held in flight");
      for (const glyph of Array.from(typed.slice(1, -1))) await page.keyboard.insertText(glyph);
      const beforeD = await caretTargetX(caret);
      await page.keyboard.press("d");
      assert.equal(await echo.getAttribute("data-turbo-echo"), typed);
      const afterD = await caretTargetX(caret);
      assert.ok(afterD > beforeD);
      assert.equal(await caret.getAttribute("data-stage-a-char"), String(index + typed.length));
      if (index < original.length) {
        const suffix = echo.locator("[data-turbo-suffix]");
        assert.equal(await suffix.textContent(), original.slice(index));
        assert.ok(Number(await suffix.getAttribute("x")) > 40 + 8 * index);
      }

      await waitUntil(async () => await echo.locator('text[style*="dotted"]').count() > 0, "delayed dotted underline");
      mock.turboRequests[0].release({ text_lines: [metric(original.slice(0, index) + typed[0] + original.slice(index))] });
      await waitUntil(() => mock.turboRequests.length === 2, "latest request after older text frame");
      assert.equal(await caretTargetX(caret), afterD);
      assert.equal(await caret.getAttribute("data-stage-a-char"), String(index + typed.length));
      const { byte_offset, delete_len, insert_text } = mock.turboRequests[1].args;
      const previous = original.slice(0, index) + typed[0] + original.slice(index);
      assert.equal(previous.slice(0, byte_offset - 100) + insert_text + previous.slice(byte_offset - 100 + delete_len),
        original.slice(0, index) + typed + original.slice(index));
      mock.turboRequests[1].release({});
      await echo.waitFor({ state: "detached" });
      assert.equal(await caretTargetX(caret), afterD);

      await waitUntil(() => mock.turboRequests.length === 3, "settle request");
      const settled = metric(original.slice(0, index) + typed + original.slice(index));
      // Legacy geometry without the final edge must still use the PDF line's right edge.
      if (index === original.length) settled.char_xs_bp.pop();
      mock.turboRequests[2].release({ text_lines: [settled] });
      const scale = (await app.locator("[data-page]").boundingBox()).width / 300;
      await waitUntil(async () => Math.abs(await caretTargetX(caret) - (40 + 8 * (index + typed.length)) * scale) < .5,
        "settled caret at the trailing edge of d");
      assert.equal(await caret.getAttribute("data-stage-a-char"), String(index + typed.length));
      assert.equal(mock.directEdits.length, 0);
    });
  });
}

test("Turbo queues a burst-time click, arrow and edit without falling back", async () => {
  await withStudio({ apiVersion: 3, turbo: true, paragraph: stageAParagraph({ tex: "Sample", box: sampleBox }) }, async ({ page, app, mock }) => {
      const point = await pagePoint(app);
    await page.mouse.click(...point(86, 51));
    await app.locator(stageA).waitFor({ state: "attached" });
    await page.keyboard.press("a");
    await waitUntil(() => mock.turboRequests.length === 1, "typing request");
    await page.mouse.click(...point(56, 51));
    await page.keyboard.press("ArrowLeft");
    await page.keyboard.press("z");
    mock.turboRequests[0].release({});
    await waitUntil(() => mock.turboRequests.length === 2, "on-demand geometry");
    assert.equal(mock.turboRequests[1].args.include_text, true);
    mock.turboRequests[1].release({ ok: false, error: "preview temporarily busy" });
    await waitUntil(() => mock.turboRequests.length === 3, "retry for missing geometry");
    mock.turboRequests[2].release({ text_lines: [metric("Samplea")] });
    await waitUntil(() => mock.turboRequests.length === 4, "queued edit in Turbo");
    assert.deepEqual([mock.turboRequests[3].args.byte_offset, mock.turboRequests[3].args.insert_text], [101, "z"]);
    assert.equal(await app.getByRole("dialog", { name: "原文窗口" }).count(), 0);
    assert.equal(mock.directEdits.length, 0);
    mock.turboRequests[3].release({});
    await waitUntil(() => mock.turboRequests.length === 5, "settle queued edit");
    mock.turboRequests[4].release({ text_lines: [metric("Szamplea")] });
  });
});

test("a genuine Turbo failure logs its reason and persists accepted typing through the full build", async () => {
  await withStudio({ apiVersion: 3, turbo: true, paragraph: stageAParagraph({ tex: "Sample", box: sampleBox }) }, async ({ page, app, mock }) => {
    const traces = [];
    page.on("console", event => { if (event.text().includes("[turbo-trace]")) traces.push(event.text()); });
    await page.mouse.click(...(await pagePoint(app))(86, 51));
    await app.locator(stageA).waitFor({ state: "attached" });
    await page.keyboard.press("d");
    await waitUntil(() => mock.turboRequests.length === 1, "failing typing request");
    mock.turboRequests[0].release({ ok: false, error: "XeTeX engine unavailable" });
    await waitUntil(() => mock.directEdits.length === 1, "fallback edit persisted");
    assert.equal(mock.directEdits[0].replacement, "Sampled");
    assert.equal(mock.directEdits[0].force_pdflatex, true);
    assert.ok(traces.some(trace => trace.includes("XeTeX engine unavailable")));
    await app.locator(stageA).waitFor({ state: "detached" });
    mock.setHealth({ turbo_available: false, turbo_status: "offline", detail: "runtime_unavailable" });
    const engine = app.getByRole("button", { name: "极速实时引擎" });
    await engine.click();
    await waitUntil(async () => await engine.getAttribute("data-turbo-status") === "offline", "offline engine");
    await page.mouse.click(...(await pagePoint(app))(55, 51));
    await app.getByRole("textbox", { name: "段落 LaTeX 源文" }).waitFor();
    assert.equal(mock.turboRequests.length, 1);
  });
});

test("standard annotations are an opt-in for Clean and Diff PDF exports", async () => {
  await withStudio({ apiVersion: 4 }, async ({ app, mock }) => {
    await app.getByRole("button", { name: "导出论文" }).click();
    const dialog = app.getByRole("dialog", { name: "导出论文" });
    const toggle = dialog.getByRole("switch", { name: "附带标准 PDF 批注" });
    const submit = dialog.locator('button[type="submit"]');
    assert.equal(await toggle.getAttribute("aria-checked"), "false");
    await submit.click();
    await waitUntil(() => mock.exports.length === 1, "clean export");
    assert.deepEqual([mock.exports[0].mode, mock.exports[0].include_annotations], ["pdf", false]);
    await toggle.click();
    await submit.click();
    await waitUntil(() => mock.exports.length === 2, "annotated PDF export");
    assert.deepEqual([mock.exports[1].mode, mock.exports[1].include_annotations], ["pdf", true]);
    await dialog.getByRole("radio", { name: /Diff 对比 PDF/ }).click();
    await submit.click();
    await waitUntil(() => mock.exports.length === 3, "annotated Diff export");
    assert.deepEqual([mock.exports[2].mode, mock.exports[2].include_annotations], ["diff_pdf", true]);
    await dialog.getByRole("radio", { name: /arXiv/ }).click();
    await toggle.waitFor({ state: "hidden" });
  });
});

test("the annotations drawer imports reviewed PDFs and dispatches author-tagged comments", async () => {
  const imported = { id: "pdf-note", page: 1, file: texPath, line_start: 3, line_end: 3, selected_text: "Sample",
    tex_snippet: "Sample", rects_bp: [[40, 45, 48, 13]], author: "Advisor", comment: "Check the model.", status: "open" };
  await withStudio({ apiVersion: 4, message: true, reviewAnnotations: [imported] }, async ({ app, mock }) => {
    await app.getByRole("button", { name: /文档面板/ }).click();
    await app.getByRole("button", { name: "批注", exact: true }).click();
    const drawer = app.getByRole("complementary", { name: "文档详情" });
    const button = drawer.getByRole("button", { name: "导入 PDF" });
    await button.hover();
    await app.getByRole("tooltip", { name: "导入 PDF 批注" }).waitFor();
    await button.click();
    await app.getByText("已导入 1 条外部 PDF 批注", { exact: true }).waitFor();
    assert.deepEqual(mock.pdfImports, [{ action: "import_pdf_annotations", tex_path: texPath, doc_mode: "normal" }]);
    await drawer.getByRole("button", { name: "[PDF · Advisor] Check the model." }).waitFor();
    await drawer.getByRole("button", { name: "汇总全部待办批注发给 Agent" }).click();
    await waitUntil(() => mock.messages.length === 1, "imported comment sent to the agent");
    assert.match(mock.messages[0], /\[PDF · Advisor\] Check the model\./);
    await button.click();
    await app.getByText("已导入 0 条外部 PDF 批注 · 已跳过 1 条", { exact: true }).waitFor();
  });
});

test("text and box selections fly into the left Agent Queue and edited instructions are sent", async () => {
  const words = [[40, 45, 88, 58, "Sample"], [95, 45, 130, 58, "text"]];
  await withStudio({ apiVersion: 4, words, message: true }, async ({ page, app, mock }) => {
    const tray = app.locator("[data-agent-tray-btn]");
    const badge = tray.locator("[data-agent-tray-badge]");
    const drawer = app.getByRole("complementary", { name: "待发送给 Agent" });
    const point = await pagePoint(app);
    const superpowers = await app.getByRole("button", { name: "Superpowers" }).boundingBox();
    const trayBox = await tray.boundingBox();
    assert.ok(trayBox.x >= superpowers.x + superpowers.width);
    assert.ok(Math.abs(trayBox.y + trayBox.height / 2 - (superpowers.y + superpowers.height / 2)) <= 1, "the orb is centered on the toolbar row");
    assert.equal(trayBox.height, 36, "the frosted-glass orb keeps the 36px circle");
    assert.equal(trayBox.width, 36);
    assert.match(await tray.locator("svg path").first().getAttribute("d"), /^M12 2\.5C12\.55 8\.1/, "the Gemini four-pointed star outline");
    assert.equal(await tray.evaluate(node => getComputedStyle(node, "::before").content), "none", "no rainbow ring around the button");
    assert.equal(await tray.locator("[data-jar-firefly]").count(), 0, "an empty orb holds no fireflies");

    for (const [i, [start, end, comment]] of [
      [[41, 51], [127, 51], "Review the text"],
      [[45, 87], [110, 123], "Review the region"],
    ].entries()) {
      await page.mouse.move(...point(...start));
      await page.mouse.down();
      await page.mouse.move(...point(...end), { steps: 6 });
      await page.mouse.up();
      await app.getByRole("button", { name: "发给 AI" }).click();
      await app.locator("#annotation").fill(comment);
      await app.getByRole("button", { name: "加入批注" }).click();
      const orb = app.locator("[data-agent-orb]");
      await orb.first().waitFor({ state: "attached" });
      assert.equal(await orb.first().evaluate(node => getComputedStyle(node).pointerEvents), "none");
      const flight = await orb.first().evaluate(node => ({
        duration: node.getAnimations()[0]?.effect.getTiming().duration ?? 0,
        size: node.getBoundingClientRect().width,
      }));
      assert.ok(flight.duration >= 800, `firefly flight lasts ${flight.duration} ms`);
      assert.ok(flight.size >= 14, `orb is ${flight.size}px`);
      assert.ok(await orb.count() >= 3, "the orb has trailing afterimage particles");
      await orb.first().waitFor({ state: "detached" });
      await badge.filter({ hasText: new RegExp(`^${i + 1}$`) }).waitFor();
      assert.equal(await tray.locator("[data-jar-firefly]").count(), i + 1, "each queued item adds a drifting firefly");
      if (i === 0) {
        const { width, background, depth } = await tray.locator("[data-jar-firefly]").first().evaluate(node => ({
          width: getComputedStyle(node).width, background: getComputedStyle(node).backgroundImage,
          depth: node.getAnimations().find(animation => animation.animationName === "jar-depth").effect.getKeyframes()
            .map(({ offset, filter, opacity, scale }) => ({ offset, filter, opacity, scale })),
        }));
        assert.equal(width, "9px");
        assert.match(background, /radial-gradient\(circle.*(?:transparent|rgba\(0, 0, 0, 0\)) 100%\)/);
        assert.deepEqual(depth, [
          { offset: 0, filter: "blur(3px)", opacity: "0.38", scale: "0.65" },
          { offset: 0.5, filter: "blur(1.3px)", opacity: "0.95", scale: "1.35" },
          { offset: 1, filter: "blur(3px)", opacity: "0.38", scale: "0.65" },
        ]);
      }
    }
    assert.equal(await drawer.count(), 0);
    assert.equal(mock.annotations[0].crop_box_bp, undefined);
    assert.ok(mock.annotations[1].crop_box_bp);
    await tray.click();
    await drawer.waitFor();
    await waitUntil(async () => Math.abs((await drawer.boundingBox()).x) < 1, "queue drawer anchored on the left");
    assert.equal((await drawer.boundingBox()).width, 340);
    // Docked full-height split pane (like the right 文档详情 drawer), not a floating overlay.
    const dock = await drawer.boundingBox();
    const main = await app.getByRole("main").boundingBox();
    assert.ok(dock.height >= main.height - 2, `queue drawer is full height (${dock.height} vs ${main.height})`);
    assert.ok(main.x >= dock.x + dock.width - 1, "the PDF viewport sits beside the drawer, not under it");
    // Clicking the PDF must not auto-collapse the drawer.
    await page.mouse.click(...point(200, 300));
    await page.waitForTimeout(150);
    assert.equal(await drawer.count(), 1, "the queue drawer stays open after clicking the PDF");
    // Drag its right-edge handle to resize (clamped 260-560).
    const handle = app.getByRole("separator", { name: "调整队列宽度（双击重置）" });
    const hb = await handle.boundingBox();
    await page.mouse.move(hb.x + hb.width / 2, hb.y + hb.height / 2);
    await page.mouse.down();
    await page.mouse.move(hb.x + hb.width / 2 + 80, hb.y + hb.height / 2, { steps: 4 });
    await page.mouse.up();
    assert.equal(Math.round((await drawer.boundingBox()).width), 420);
    await handle.dblclick();
    assert.equal(Math.round((await drawer.boundingBox()).width), 340);
    await drawer.getByText(/Sample.*text/).waitFor();
    await drawer.getByText("PDF 区域", { exact: true }).waitFor();
    const instruction = drawer.getByRole("textbox", { name: "修改要求" }).first();
    await instruction.fill("Use the revised Reynolds number.");
    await waitUntil(() => mock.annotationMutations.some(args => args.action === "update" &&
      args.annotation.comment === "Use the revised Reynolds number."), "inline autosave");
    await drawer.getByRole("button", { name: "关闭", exact: true }).click();
    await tray.click();
    assert.equal(await instruction.inputValue(), "Use the revised Reynolds number.");
    await instruction.fill("Use the updated Reynolds number instead.");
    await drawer.getByRole("button", { name: "发送给 Agent（2 条）" }).click();
    await waitUntil(() => mock.messages.length === 1, "Agent received the queued instructions");
    assert.match(mock.messages[0], /Use the updated Reynolds number instead\./);
    assert.match(mock.messages[0], /Review the region/);
    assert.doesNotMatch(mock.messages[0], /Review the text|Use the revised Reynolds number/);
    await drawer.getByRole("button", { name: "跳转" }).first().click();
    assert.equal(await drawer.count(), 1, "jumping keeps the queue drawer open");
    await drawer.getByRole("button", { name: "移除" }).first().click();
    await badge.filter({ hasText: /^1$/ }).waitFor();
    await drawer.getByRole("button", { name: "清空", exact: true }).click();
    await badge.waitFor({ state: "hidden" });
  });
});

test("the Agent Queue skips flight with reduced motion and imports PDF notes into the tray", async () => {
  const imported = { id: "review", page: 1, file: texPath, selected_text: "Reviewed", author: "Advisor", comment: "Check this.", status: "open" };
  await withStudio({ apiVersion: 4, reviewAnnotations: [imported] }, async ({ page, app, mock }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    const tray = app.locator("[data-agent-tray-btn]");
    const badge = tray.locator("[data-agent-tray-badge]");
    const point = await pagePoint(app);
    await app.locator("body").evaluate(node => {
      new MutationObserver(records => {
        if (records.some(record => [...record.addedNodes].some(added => added instanceof HTMLElement && added.hasAttribute("data-agent-orb")))) {
          node.dataset.orbSeen = "true";
        }
      }).observe(node, { childList: true });
    });
    await page.mouse.move(...point(45, 87));
    await page.mouse.down();
    await page.mouse.move(...point(110, 123), { steps: 6 });
    await page.mouse.up();
    await app.getByRole("button", { name: "发给 AI" }).click();
    await app.locator("#annotation").fill("Review");
    await app.getByRole("button", { name: "加入批注" }).click();
    await badge.filter({ hasText: /^1$/ }).waitFor();
    assert.equal(await app.locator("body").getAttribute("data-orb-seen"), null);
    await tray.click();
    const drawer = app.getByRole("complementary", { name: "待发送给 Agent" });
    await drawer.getByRole("button", { name: "导入 PDF" }).click();
    await badge.filter({ hasText: /^2$/ }).waitFor();
    assert.equal(await drawer.getByRole("textbox").nth(1).inputValue(), "Check this.");
    assert.equal(mock.pdfImports.length, 1);
  });
});

test("saved text and box annotations stay above the live Turbo canvas and focus their queue cards", async () => {
  const words = [[13, 45, 24, 58, "42"], [55, 45, 86, 58, "Puffs"], [92, 46, 111, 58, "are"],
    [119, 44, 165, 58, "triggered"], [55, 62, 73, 75, "one"], [79, 62, 88, 75, "at"],
    [94, 62, 100, 75, "a"], [106, 62, 130, 75, "time"]];
  const syncRects = words.map(([x, y, x1, y1]) => [x, y, x1 - x, y1 - y]);
  const existingAnnotations = [{ id: "box-only", page: 1, build_id: "build-1", status: "open",
    crop_box_bp: [181, 95, 42, 32], author: "Reviewer", pdf_subtype: "Square", note: "Check the imported region." }];
  const spare = [55, 150, 95, 163];
  const paragraph = stageAParagraph({ tex: "Spare", box: spare });
  await withStudio({ apiVersion: 4, words: [...words, [...spare, "Spare"]], syncRects,
    existingAnnotations, turbo: true, paragraph }, async ({ page, app, mock }) => {
    const point = await pagePoint(app);
    await app.locator("[data-page] canvas").first().waitFor();
    const imported = app.locator('[data-annotation-id="box-only"][data-annotation-overlay="box"]');
    await imported.hover();
    const preview = app.locator("[data-annotation-preview]");
    await preview.waitFor();
    assert.equal(await preview.locator("p").textContent(), "Check the imported region.");
    assert.match(await preview.textContent(), /@Agent #1.*\[PDF · Reviewer · Square\]/s);
    const tray = app.locator("[data-agent-tray-btn]");
    for (const [i, [start, end, note]] of [
      [[56, 51], [129, 68], "Review trigger timing"],
      [[45, 92], [122, 124], "Review the box"],
    ].entries()) {
      await page.mouse.move(...point(...start));
      await page.mouse.down();
      await page.mouse.move(...point(...end), { steps: 6 });
      await page.mouse.up();
      await app.getByRole("button", { name: "发给 AI" }).click();
      await app.locator("#annotation").fill(note);
      await app.getByRole("button", { name: "加入批注" }).click();
      await tray.locator("[data-jar-firefly]").nth(i + 1).waitFor();
      assert.equal(await app.locator(selectionHighlight).count(), 0);
    }
    assert.match(mock.annotations[0].selected_text, /Puffs are triggered\s+one at a time/);
    assert.deepEqual(mock.annotations[0].rects_bp, syncRects);
    assert.ok(mock.annotations[1].crop_box_bp);

    await page.mouse.click(...point(82, 156));
    await app.locator(stageA).waitFor({ state: "attached" });
    await page.keyboard.press(".");
    await waitUntil(() => mock.turboRequests.length === 1, "live frame under annotations");
    mock.turboRequests[0].release({});
    await app.locator("canvas[data-turbo-strips]").waitFor();
    const text = app.locator('[data-annotation-overlay="text"]');
    const box = app.locator('[data-annotation-id="added-2"][data-annotation-overlay="box"]');
    assert.equal(await text.count(), 2);
    for (const [i, [left, right]] of [[55, 165], [55, 130]].entries()) {
      const bounds = await text.nth(i).boundingBox();
      assert.match(await text.nth(i).getAttribute("class"), /\bborder-blue-500\/75\b/);
      assert.match(await text.nth(i).getAttribute("class"), /\bbg-blue-500\/12\b/);
      assert.equal(await text.nth(i).evaluate(node => getComputedStyle(node).borderTopStyle), "solid");
      assert.ok(Math.abs(bounds.x - point(left, 0)[0]) < 1);
      assert.ok(Math.abs(bounds.x + bounds.width - point(right, 0)[0]) < 1);
      assert.equal(await text.nth(i).evaluate(node => node.ownerDocument.elementFromPoint(
        node.getBoundingClientRect().x + node.offsetWidth / 2, node.getBoundingClientRect().y + node.offsetHeight / 2
      ) === node), true);
    }
    assert.match(await box.getAttribute("class"), /\bborder-dashed\b/);
    assert.match(await box.getAttribute("class"), /\bborder-blue-500\/80\b/);
    assert.match(await box.getAttribute("class"), /\bbg-blue-500\/10\b/);
    assert.equal(await box.evaluate(node => getComputedStyle(node).borderTopStyle), "dashed");
    assert.equal(await box.textContent(), "#3");
    const drawer = app.getByRole("complementary", { name: "待发送给 Agent" });
    for (const [i, overlay] of [text.first(), box].entries()) {
      await overlay.hover();
      await preview.waitFor();
      assert.equal(await preview.locator("p").textContent(), i === 0 ? "Review trigger timing" : "Review the box");
      assert.match(await preview.textContent(), new RegExp(`@Agent #${i + 2}`));
      assert.equal(await preview.evaluate(node => getComputedStyle(node).pointerEvents), "none");
      const bounds = await preview.boundingBox();
      const { width, height } = page.viewportSize();
      assert.ok(bounds.x >= 0 && bounds.y >= 0 && bounds.x + bounds.width <= width && bounds.y + bounds.height <= height);
      await overlay.click();
      await preview.waitFor({ state: "hidden" });
      await drawer.waitFor();
      const item = drawer.locator(`#queue-note-added-${i + 1}`);
      await waitUntil(() => item.evaluate(node => node === node.ownerDocument.activeElement), "focused annotation");
      await drawer.getByRole("button", { name: "关闭", exact: true }).click();
    }
  });
});

test("AI Fix sends the cited compile error to a new Flash background conversation", async () => {
  const first_error = { file: texPath, line: 12, message: "Missing $ inserted" };
  const diagnostics = { first_error, errors: [first_error], error_count: 1, warnings_count: 0,
    overfull_boxes: [], undefined_citations: [], undefined_refs: [] };
  const prompt = `Agentic LaTeX Studio「AI 修复」latex-fixer ${texPath}:12`;
  const fixDiagnostics = args => {
    assert.deepEqual(args, { tex_path: texPath, agent_items: [{ kind: "error", ...first_error }] });
    return { applied_count: 0, agent_prompt: "", compile_fix_prompt: prompt };
  };
  await withStudio({ apiVersion: 4, message: true, diagnostics, fixDiagnostics }, async ({ app, mock }) => {
    await app.getByRole("button", { name: /文档面板/ }).click();
    await app.getByRole("button", { name: "诊断", exact: true }).click();
    const button = app.getByRole("button", { name: "AI 修复", exact: true });
    assert.match(await button.getAttribute("title"), /\(flash\)/);
    await button.click();
    await waitUntil(() => mock.messages.length === 1, "background repair request");
    assert.deepEqual(mock.messages, [prompt]);
    assert.deepEqual(mock.messageMetadata[0]["com.google.antigravity/message"], { target: "new", model: "flash" });
  });
});

test("window blur hides the Stage A caret and clears PDF selection after pointer departure", async () => {
  await withStudio({ apiVersion: 4, turbo: true, paragraph: stageAParagraph({ tex: "Sample", box: sampleBox }) }, async ({ page, app, mock }) => {
      const point = await pagePoint(app);
    const blur = () => app.locator("html").evaluate(node => node.ownerDocument.defaultView.dispatchEvent(new Event("blur")));
    await page.mouse.click(...point(86, 51));
    await app.locator(stageA).waitFor({ state: "attached" });
    await page.mouse.move(6, 6);
    await page.keyboard.press("a");
    assert.equal(await app.locator(echoStrip).getAttribute("data-turbo-echo"), "a");
    await page.keyboard.press("ArrowLeft");
    await page.keyboard.press("z");
    await blur();
    await app.locator(visualCaret).waitFor({ state: "detached" });
    assert.equal(await app.locator(echoStrip).count(), 0);
    await waitUntil(() => mock.turboRequests.length === 1, "accepted edit on blur");
    mock.turboRequests[0].release({});
    await waitUntil(() => mock.turboRequests.length === 2, "blur settle");
    assert.equal(mock.turboRequests[1].args.flush_source, true);
    mock.turboRequests[1].release({ text_lines: [metric("Samplea")] });
    await waitUntil(() => mock.turboRequests.length === 3, "queued edit is committed even though the caret is hidden");
    assert.deepEqual([mock.turboRequests[2].args.byte_offset, mock.turboRequests[2].args.insert_text], [106, "z"]);
    mock.turboRequests[2].release({});
    await waitUntil(() => mock.turboRequests.length === 4, "final blur settle");
    assert.equal(mock.turboRequests[3].args.flush_source, true);
    mock.turboRequests[3].release({ text_lines: [metric("Sampleza")] });

    await page.mouse.click(...point(85, 51));
    await app.locator(visualCaret).waitFor();
    await selectSample(page, app);
    await app.locator(selectionHighlight).first().waitFor();
    await app.locator("html").evaluate(node => {
      const doc = node.ownerDocument;
      Object.defineProperty(doc, "hidden", { configurable: true, value: true });
      doc.dispatchEvent(new Event("visibilitychange"));
      Reflect.deleteProperty(doc, "hidden");
    });
    await app.locator(selectionHighlight).first().waitFor({ state: "detached" });
    assert.equal(await app.locator(visualCaret).count(), 0);
  });
});

for (const [kind, selected, tex, words, rects, point] of [
  ["cite", "(Wygnanski & Champagne 1973)", "\\citep{wygnanski1973transition}",
    [[160, 45, 215, 58, "(Wygnanski"], [219, 45, 226, 58, "&"], [40, 65, 107, 78, "Champagne"], [112, 65, 148, 78, "1973)"],
      [40, 79, 90, 92, "Reynolds"]],
    [[160, 45, 66, 13], [40, 65, 108, 13]], [183, 51]],
  ["math", "2.5 × 10³", "$2.5\\times10^3$", [[40, 45, 61, 58, "2.5"], [65, 45, 72, 58, "×"], [78, 45, 95, 58, "10³"],
    [40, 59, 90, 72, "Reynolds"]],
    [[40, 45, 55, 13]], [50, 51]],
  ["math", "De = Re √𝛿≈12", "$\\De = \\Rey\\sqrt{\\delta} \\approx 12$",
    [[40, 31, 70, 44, "higher"], [74, 31, 88, 44, "Re,"], [40, 45, 65, 58, "Dean"],
      [69, 45, 104, 58, "number"], [108, 45, 121, 58, "De"], [124, 45, 128, 58, "="], [131, 45, 144, 58, "Re"],
      [146, 45, 170, 58, "√𝛿≈12"], [174, 45, 210, 58, "(White"]], [[108, 45, 62, 13]], [137, 51]],
  ["math", "x = 1\ny = 2", "\\begin{align}x&=1\\\\y&=2\\end{align}",
    [[70, 45, 100, 58, "x = 1"], [70, 65, 104, 78, "y = 2"]], [[70, 45, 30, 13], [70, 65, 34, 13]], [80, 71]],
  ["ref", "section 2.1", "section~\\ref{sec}", [[40, 45, 84, 58, "section"], [89, 45, 105, 58, "2.1"]],
    [[40, 45, 65, 13]], [95, 51]],
]) {
  test(`single and double clicks highlight the field and open its editor for ${selected.replace("\n", " / ")}`, async () => {
    const citeKey = "wygnanski1973transition";
    const field = { semantic_kind: kind, rects_bp: rects, selected_text: selected, phrase_tex: tex, phrase_span: [10, 10 + tex.length],
      is_math: kind === "math", is_citation: kind === "cite", is_cross_ref: kind === "ref",
      cite_cmd: "citep", cite_keys: [citeKey], available_cites: [{ key: citeKey, label: "Wygnanski & Champagne (1973)" },
        { key: "avila2011", label: "Avila et al. (2011)" }],
      available_labels: [{ key: "sec", number: "2.1", category: "sec", title: "Methods" },
        { key: "sec:results", number: "3", category: "sec", title: "Results" }],
      math_delim: tex.startsWith("$") ? ["$", "$"] : ["\\begin{align}", "\\end{align}"],
      math_macros: { "\\De": { body: "\\mathit{De}", args: 0 }, "\\Rey": { body: "\\mathit{Re}", args: 0 } },
      math_inner: tex.startsWith("$") ? tex.slice(1, -1) : "x&=1\\\\y&=2" };
    const paragraph = { ...stageAParagraph({ tex, box: [point[0], point[1], point[0] + 40, point[1] + 13] }),
      ...field, block_kind: kind === "math" ? "math" : "prose", edit_span: field.phrase_span };
    await withStudio({ apiVersion: 4, words, field, paragraph, viewport: { width: 760, height: 620 } }, async ({ page, app, mock }) => {
      const absolute = (await pagePoint(app))(...point);
      const editorName = { cite: "文献引用编辑器", math: "公式编辑器", ref: "交叉引用编辑器" }[kind];
      const editor = app.getByRole("dialog", { name: editorName });
      const highlights = app.locator(`[data-pdf-selection="${kind}"]`);
      async function assertHighlightStyle() {
        await waitUntil(async () => await highlights.count() === rects.length, "every field rect highlighted");
        for (const highlight of await highlights.all()) {
          for (const token of ["rounded-[4px]", "border-brand/75", "bg-brand/15"]) {
            assert.ok((await highlight.getAttribute("class")).split(/\s+/).includes(token));
          }
          const style = await highlight.evaluate(node => {
            const { borderRadius, borderTopWidth, borderTopStyle } = getComputedStyle(node);
            return { borderRadius, borderTopWidth, borderTopStyle };
          });
          assert.deepEqual(style, { borderRadius: "4px", borderTopWidth: "1px", borderTopStyle: "solid" });
          const bounds = await highlight.boundingBox();
          const position = await pagePoint(app);
          const proseHeight = position(0, 13)[1] - position(0, 0)[1];
          assert.ok(bounds.height <= proseHeight * 1.25);
        }
      }
      await page.mouse.click(...absolute);
      await editor.waitFor();
      await assertHighlightStyle();
      await page.keyboard.press("Escape");
      await editor.waitFor({ state: "hidden" });
      await page.mouse.dblclick(...absolute);
      await editor.waitFor();
      assert.equal(await app.getByRole("toolbar", { name: "文本样式" }).count(), 0);
      assert.equal(await app.locator("html").evaluate(node => node.ownerDocument.getSelection().toString()), "");
      await assertInsideViewport(page, editor, editorName);
      if (kind === "cite") {
        await editor.getByRole("button", { name: "移除 Wygnanski & Champagne (1973)" }).waitFor();
        await editor.getByText("Avila et al. (2011)", { exact: true }).waitFor();
      } else if (kind === "ref") {
        await editor.getByText("sec:results", { exact: true }).waitFor();
      }
      if (kind === "math") {
        const expected = tex.startsWith("$") ? field.math_inner : tex;
        assert.equal((await formulaLatex(editor)).replace(/\s/g, ""), expected.replace(/\s/g, ""));
      } else {
        const input = editor.getByRole("textbox", { name: kind === "cite" ? "引用 LaTeX 代码" : "交叉引用 LaTeX 代码" });
        if (!await input.count()) await editor.getByRole("button", { name: "TeX", exact: true }).click();
        assert.equal(await input.inputValue(), tex);
      }
      await assertHighlightStyle();
      const position = await pagePoint(app);
      const nextLine = words.find(word => word[4] === "Reynolds");
      for (const [i, [x, y, width, height]] of rects.entries()) {
        const highlight = highlights.nth(i);
        const bounds = await highlight.boundingBox();
        const [left, top] = position(x, y);
        const [right, bottom] = position(x + width, y + height);
        assert.ok(Math.abs(bounds.x - left) < 1 && Math.abs(bounds.x + bounds.width - right) < 1);
        assert.ok(Math.abs(bounds.y - top) < 1 && Math.abs(bounds.y + bounds.height - bottom) < 1);
        if (nextLine) assert.ok(bounds.y + bounds.height < position(0, nextLine[1])[1]);
      }
      if (selected.startsWith("De =")) {
        const lookup = mock.lookups.find(request => request.semantic_field);
        assert.equal(lookup.selected_text, "Re");
        assert.match(lookup.context_before, /Dean number De =$/);
        assert.match(lookup.context_after, /\(White/);
      }
      await editor.getByRole("button", { name: "发给 AI" }).click();
      const annotation = app.locator("#annotation");
      await annotation.fill("Review this field");
      await waitUntil(() => mock.lookups.some(request => request.semantic_field), "semantic lookup");
      await waitUntil(async () => await app.locator(selectionHighlight).count() === rects.length, "every field rect highlighted");
      await app.getByRole("button", { name: "加入批注" }).click();
      await waitUntil(() => mock.annotations.length === 1, "annotation mutation");
      assert.equal(mock.annotations[0].selected_text, selected);
      assert.deepEqual(mock.annotations[0].rects_bp, rects);

      await app.locator("[data-agent-tray-badge]").filter({ hasText: /^1$/ }).waitFor();
      assert.equal(await app.locator(selectionHighlight).count(), 0);
      await app.locator('[data-annotation-overlay="text"]').first().click();
      const queue = app.getByRole("complementary", { name: "待发送给 Agent" });
      await queue.getByRole("button", { name: "移除" }).click();
      await app.locator('[data-annotation-overlay="text"]').first().waitFor({ state: "detached" });
      await queue.getByRole("button", { name: "关闭", exact: true }).click();
      await page.mouse.dblclick(...(await pagePoint(app))(...point));
      await waitUntil(() => mock.lookups.filter(request => request.semantic_field).length === 2, "direct field lookup");
      await app.locator(`[data-pdf-selection="${kind}"]`).first().waitFor();
      await app.locator("html").evaluate(node => {
        const doc = node.ownerDocument;
        Object.defineProperty(doc.defaultView.navigator, "clipboard", {
          value: { writeText: async value => { doc.documentElement.dataset.copiedField = value; } },
        });
      });
      await page.keyboard.press("Control+c");
      await waitUntil(async () => await app.locator("html").getAttribute("data-copied-field") === selected, "full field copied");
      await page.keyboard.press("Delete");
      await waitUntil(() => mock.directEdits.length === 1, "whole-field deletion");
      assert.deepEqual([mock.directEdits[0].original_snippet, mock.directEdits[0].edit_span, mock.directEdits[0].replacement],
        [tex, field.phrase_span, ""]);
    });
  });
}
