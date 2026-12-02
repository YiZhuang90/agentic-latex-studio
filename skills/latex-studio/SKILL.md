---
name: latex-studio
description: >-
  Agent-collaborative LaTeX compilation, live PDF sidecar preview, bidirectional
  SyncTeX source-PDF grounding, structured error/overfull diagnostics, visual
  region inspection, and token-aware LaTeX/Git revision diffs. Activate whenever
  working on .tex manuscripts, scientific papers, figures/equations layout, or
  responding to user annotations sent from Agentic LaTeX Studio.
---

# Agentic LaTeX Studio Collaboration Playbook

Use the `latex-studio_latex_studio` MCP tools whenever compiling, previewing, debugging, or co-authoring LaTeX documents (`.tex`, `.bib`, `.cls`, `.sty`).

## 1. Core Agent Workflow

1. **Open & Drive the Live Sidecar (`open_latex_studio`)**:
   - Always pass the current conversation's active workspace root as `workspace_dir` to `open_latex_studio`.
   - `open_latex_studio(workspace_dir=...)` automatically mounts the configured `main_tex` when `<workspace_dir>/.latex-studio.json` is valid and the file exists. Workspaces without a usable manifest open the project hub, where the user can bind a main document.
   - Pass a `tex_path` from a different workspace or project only when the user explicitly names that external path.
   - Calling `open_latex_studio` again with `page`, `search_text`, `line`, and `highlight_note` updates the already-open side pane directly and highlights the target passage.
2. **Fast Incremental Compile & Self-Heal (`latex_compile`)**:
   - Build outputs and snapshots live in an isolated data directory outside the project workspace and OneDrive, so compiling never collides with VS Code LaTeX Workshop or locks `.pdf`/`.aux` files on Windows.
   - Always check `diagnostics.first_error`, `diagnostics.undefined_citations`, `diagnostics.undefined_refs`, and `diagnostics.overfull_boxes` (`> 2pt`) before declaring an edit complete.
3. **Highlight Edits for the User (`latex_jump_and_highlight`)**:
   - After editing a section, equation, or caption in `.tex`, call `latex_jump_and_highlight(tex_path=..., search_text="<unique phrase from edited TeX>", note="...")` (prefer `search_text` over raw `line` numbers so SyncTeX anchors accurately even after line shifts).
4. **Visual Layout & Equation Verification (`latex_inspect_region`)**:
   - When modifying complex equations, multi-column tables, or figure widths, call `latex_inspect_region(tex_path=..., page=<N>, crop_box_bp=[x, y, w, h])` and inspect the rendered PNG with `read_file` to verify there is no clipping or margin overflow.
5. **Version & Git Diff (`latex_diff`)**:
   - Compare two files (`old_target="main.tex"`, `new_tex_path="main_v2.tex"`) or compare against Git history (`old_target="HEAD:main_v2.tex"`, `new_tex_path="main_v2.tex"`) to render a color-coded revision PDF in the viewer.

## 2. Responding to User Annotations from the PDF Sidecar

When the user sends a message or context pill from Agentic LaTeX Studio, it contains:
- Grounded `.tex` file path and `line_start`–`line_end` range
- `source_sha256` (verify whether the file changed since the user's snapshot)
- Selected PDF text and matched `.tex` source snippet
- User's revision instruction (or a batch of annotations)

Workflow:
1. Read the referenced `.tex` lines around the snippet (never rely solely on line numbers if the file was edited after `source_sha256`).
2. Apply the requested LaTeX edits cleanly.
3. Run `latex_jump_and_highlight` (or `open_latex_studio` with `search_text` + `highlight_note`) so the sidecar recompiles, scrolls to the updated passage, and pulses a highlight over your change.

### 排版抽检与科研增强

当工具返回 `[Layout Guard]` 及 `inspect_targets` 时，对本次构建做一轮建议性的视觉抽检，最多三处。按 `build_id`、`page` 和 `crop_box_bp` 调用 `latex_inspect_region`，再用 `read_file` 查看生成的图片。只修复此次编辑引入且确实可见的缺陷，避免改动无关段落。每轮最多执行一次由排版提示触发的自校，既有问题的计数仅供参考。

收到科研增强数据包 ID 后，先调用 `latex_get_audit_packet`。若返回分段提示，按 `section` 和 `chunk` 读取。注明已过时的数据包所对应的构建与证据限制。科研核查仅输出结构化报告，未经用户确认请勿修改任何 `.tex` 或 `.bib` 文件。根据学科选择检索工具，支持和反驳证据均须提供通过工具验证的标识符及取回的 BibTeX。无可用工具时，说明情况并停止检索。待填数值需要本轮工具取回的原文精确数值和页码、图号或公式编号，缺少任一项则列为待核。

### 拼写与语法轻检（Flash-Lite 原生子代理）

收到 Agentic LaTeX Studio 诊断面板触发的拼写与语法轻检请求时，不要在主模型直接通读 `.tex` 文件：立即通过 `invoke_subagent(TypeName="latex-proofreader", Role="LaTeX Flash-Lite Proofreader", Model="flash_lite", Prompt=...)` 委派子代理调用 `latex_get_proofread_chunks` 读取未缓存段落，并将客观拼写、多词、语法或标点硬伤通过 `latex_publish_proofread` 写回诊断面板缓存（面板会自动实时刷新并支持一键秒修）。
