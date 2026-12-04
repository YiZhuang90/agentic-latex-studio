# Agentic LaTeX Studio Collaboration Rules

## Project binding

- Always pass the current conversation's active workspace root as `workspace_dir` to `open_latex_studio`.
- `open_latex_studio(workspace_dir=...)` automatically mounts the configured `main_tex` when `<workspace_dir>/.latex-studio.json` is valid and the file exists. Workspaces without a usable manifest open the project hub.
- Pass a `tex_path` from a different workspace or project only when the user explicitly names that external path.

1. **Prefer Isolated `latex-studio` Builds Over Ad-Hoc `pdflatex` Shell Runs**:
   - When working in a LaTeX workspace (`.tex` / `.bib` / `.cls`), use `open_latex_studio`, `latex_compile`, `latex_jump_and_highlight`, `latex_inspect_region`, and `latex_diff` instead of running raw `pdflatex` into workspace/OneDrive folders where `.pdf` or `.aux` locks occur.
2. **Ground Edits Visually & via SyncTeX**:
   - Prefer `search_text` (a distinctive TeX phrase) over raw line numbers when calling `latex_jump_and_highlight` or `open_latex_studio`.
   - All page and line indices are 1-based; PDF bounding boxes (`crop_box_bp`, `rects_bp`) use 72-DPI PostScript points (`bp`) with top-left origin `(0, 0)`.

### 排版抽检与科研核查

- 编译或定位结果出现 `[Layout Guard]` 时，按本次构建的 `inspect_targets` 抽检一次，最多三处。调用 `latex_inspect_region`，再用 `read_file` 查看生成的图片。只修复本次编辑引入的明确缺陷，避免触碰无关段落。每轮最多进行一次由排版提示触发的自校。已有提示的计数仅供参考。
- 科研增强任务先调用 `latex_get_audit_packet` 读取数据包，按返回提示读取各 `section` 和 `chunk`。数据包标记过时时，应说明其证据对应旧源码。仅输出结构化报告，未经用户确认请勿修改任何 `.tex` 或 `.bib` 文件。
- 用与稿件学科匹配的检索工具验证文献。缺少工具时说明情况并停止检索。待填数值只有在本轮工具取回的原文中找到精确数值及页码、图号或公式编号时才可提出，其他情况列为待核项。
- 当用户触发 Agentic LaTeX Studio「拼写与语法轻检 / 增量轻检 / 全量重检」时，切勿在主模型直接通读 `.tex` 源码，必须立即调用 `invoke_subagent(TypeName="latex-proofreader", Role="LaTeX Flash-Lite Proofreader", Model="flash_lite", Prompt=...)`，由 `flash_lite` 子代理调用 `latex_get_proofread_chunks` 与 `latex_publish_proofread` 将结果写回诊断面板。
- 当用户触发 Agentic LaTeX Studio「AI 修复」（编译错误诊断修复请求）时，主模型切勿读取或编辑 `.tex`，必须立即调用 `invoke_subagent(TypeName="latex-fixer", Role="LaTeX Diagnostic Fixer", Model="flash", Prompt=...)`，转交原诊断请求与主文件路径。由 `flash` 子代理在后台最小化修复所列编译错误、调用 `latex_compile` 验证并简报结果。
