// From web/: npm ci && npx playwright install chromium && npm run build && npm run test:ui
import assert from "node:assert/strict";
import { once } from "node:events";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { after, before, test } from "node:test";
import { chromium } from "playwright";

const bundle = await readFile(new URL("../../dist/app.html", import.meta.url));
const repository = "https://github.com/YiZhuang90/agentic-latex-studio";
const texPath = "C:/ui-regression/main.tex";
const reloadNotice = /后端服务需要重载。.*Plugins Manager.*关闭并重新开启 latex-studio.*Turbo 撤销/;
const pixel = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a/qQAAAAASUVORK5CYII=";

// Serve the real bundle inside an iframe so the SDK uses its normal postMessage transport.
const host = `<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,">
<style>body { margin: 0 } iframe { display: block; width: 100vw; height: 100vh; border: 0 }</style>
<script>
  window.addEventListener("message", async event => {
    const frame = document.querySelector("iframe");
    const request = event.data;
    if (event.source !== frame.contentWindow || event.origin !== location.origin || request?.id == null) return;
    const reply = await window.replyToMcp(request);
    event.source.postMessage({ jsonrpc: "2.0", id: request.id, ...reply }, event.origin);
  });
</script><iframe src="/app.html" title="Studio"></iframe>`;
const server = createServer((request, response) => {
  response.setHeader("Content-Type", "text/html; charset=utf-8");
  if (request.url === "/") response.end(host);
  else if (request.url === "/app.html") response.end(bundle);
  else response.writeHead(404).end();
});
let browser;
let origin;

before(async () => {
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  origin = `http://127.0.0.1:${server.address().port}`;
  browser = await chromium.launch();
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

function mockMcp({ apiVersion, theme = "light" }) {
  let seq = 1;
  let mode = "normal";
  let word = "Sample";
  const directEdits = [];
  const insertLookups = [];
  const insertions = [];
  const unexpected = [];
  const buildId = () => `build-${seq}`;
  const state = (changed = true) => ({
    ...(apiVersion === undefined ? {} : { backend_api_version: apiVersion }),
    state_seq: seq,
    changed,
    stale_source: false,
    build_in_progress: false,
    workspace_dir: "C:/ui-regression",
    available_tex_files: [texPath],
    active_doc: {
      tex_path: texPath, doc_mode: mode, build_id: buildId(), page_count: 1,
      page_sizes_bp: [[300, 400]], page_fps: [buildId()], timing_ms: 15,
    },
    diagnostics: null,
    focus_target: null,
    text_layer: [[[40, 45, 88, 58, word]]],
  });
  const ok = structuredContent => ({ result: { content: [], structuredContent } });
  const error = text => ({ result: { content: [{ type: "text", text }], isError: true } });

  function reply(request) {
    if (request.method === "ui/initialize") return { result: {
      protocolVersion: request.params.protocolVersion,
      hostInfo: { name: "UI regression host", version: "1.0.0" },
      hostCapabilities: {},
      hostContext: { theme },
    } };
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
        case "latex_studio_app_action":
          if (args.action === "resolve_paragraph_edit") return ok({ direct_editable: false });
          if (args.action === "resolve_insert_anchor") {
            insertLookups.push(args);
            if ((apiVersion ?? 1) < 2 && "selected_text" in args) {
              return { error: { code: -32602, message: "Unknown argument: selected_text" } };
            }
            return ok({ file: texPath, line: 1, anchor_preview: word });
          }
          if (args.action === "insert_at_anchor") {
            insertions.push(args);
            seq++;
            return ok(state());
          }
          break;
        case "latex_studio_app_synctex_lookup": return ok({
          build_id: buildId(), file: texPath, direct_editable: true, source_sha256: "fixture-sha",
          edit_span: [0, word.length], tex_snippet: word, selected_text: word,
        });
        case "latex_studio_app_direct_edit":
          directEdits.push(args);
          if ((apiVersion ?? 1) < 2 && "page" in args) return error("Unknown argument: page");
          word = args.replacement;
          seq++;
          return ok(state());
        case "latex_studio_app_compile":
          mode = args.doc_mode;
          seq++;
          return ok({ status: "ok", tex_path: texPath, doc_mode: mode });
      }
    }
    const label = name ? `${name} ${JSON.stringify(args)}` : request.method;
    unexpected.push(label);
    return error(`Unexpected mock request: ${label}`);
  }

  return { reply, directEdits, insertLookups, insertions, unexpected };
}

async function withStudio(options, run) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  page.setDefaultTimeout(5_000);
  const mock = mockMcp(options);
  const external = [];
  const pageErrors = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  await page.route("**/*", route => {
    const url = route.request().url();
    if (url === `${origin}/` || url === `${origin}/app.html`) return route.continue();
    external.push(url);
    return route.abort();
  });
  await page.exposeFunction("replyToMcp", mock.reply);
  try {
    await page.goto(origin);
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

test("the release bundle is a standalone HTML file under 1 MiB", () => {
  assert.ok(bundle.length < 1_048_576, `${bundle.length} bytes exceeds the bundle budget`);
  const html = bundle.toString("utf8");
  const allowed = new Set([repository, ...["pulls", "issues/new", "compare"].map(path => `${repository}/${path}`)]);
  for (const url of html.match(/https?:\/\/[^\s"'`<>\\)]+/gi) ?? []) {
    assert.ok(allowed.has(url), `unauthorized URL: ${url}`);
  }
  assert.doesNotMatch(html, /<(?:script|link|img)\b[^>]*\s(?:src|href)\s*=|(?:src|href)\s*=\s*["']\s*\/\/|url\(\s*["']?\s*\/\//i);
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
  test(`toolbar mode highlights survive tooltip close in ${theme} mode`, async () => {
    await withStudio({ apiVersion: 2, theme }, async ({ page, app }) => {
      assert.equal(await app.locator("html").evaluate(node => node.classList.contains("dark")), theme === "dark");
      for (const name of ["划词批注", "框选区域", "直接改"]) {
        await tab(app, name).click();
        await assertToolbarHighlight(page, app, "PDF 交互模式", name);
      }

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

async function selectSample(page, app) {
  await tab(app, "直接改").click();
  const bounds = await app.getByLabel("第 1 页", { exact: true }).boundingBox();
  assert.ok(bounds, "PDF page is visible");
  const x = bp => bounds.x + bounds.width * bp / 300;
  const y = bounds.y + bounds.height * 51 / 400;
  await page.mouse.move(x(41), y);
  await page.mouse.down();
  await page.mouse.move(x(87), y, { steps: 5 });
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
    await insert.getByRole("textbox", { name: "公式 LaTeX 内容" }).fill("x^2");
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
