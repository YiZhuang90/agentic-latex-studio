---
name: pdf-fluid-interaction
description: >-
  Architectural playbook and engineering standard for "流式交互" (Fluid PDF Interaction):
  building zero-jump, Word/Figma-grade in-place editing directly on rendered PDF surfaces
  backed by a deterministic typesetting source (e.g. LaTeX `.tex` as SSOT/Agent IR).
  Activate whenever the user mentions "流式交互", "Fluid PDF Interaction", PDF-first
  in-place editing, pure-PDF blinking carets, instant optimistic overlays, or 60fps
  real-pixel PDF figure resizing.
---

# PDF 流式交互开发规范（Fluid PDF Interaction）

## 核心定义：什么是「流式交互」？

**「流式交互」**是面向确定性排版文档（如 LaTeX PDF）的人机交互范式：
- **源码退居 IR / 唯一真相源（SSOT）**：`.tex` 由编译器与 AI Agent 维护，确保出版级确定性与 Git 可审计性。
- **人类留在成稿空间，零跳动、零等待**：
  1. **阶段 A（静止/定位态 — 零 HTML 覆盖）**：放置光标、方向键移动、划选文字、右键插入时，**绝不**用 HTML 盖住原 PDF；直接在未动过的 PDF 像素上渲染原生闪烁光标、选区高亮或极简悬浮条。
  2. **阶段 B（编辑触发态 — 0 ms 瞬切流式/像素掩膜）**：一旦发生**任何真实编辑动作**（敲字、退格、删除、粘贴、IME 上屏、点选 B/I/U/S/颜色/清除样式、或拖角缩放图片），**在 0 ms 瞬间**原地挂载与原版 PDF 像素级贴合的流式编辑层或本地裁图掩膜，让改动立即可见。
  3. **静默回落（Background Reflow & Seamless Dissolve）**：后台静默写回标准源码并走高速增量编译（Pass-1 秒回），新渲染页到位后无感撤销编辑层/掩膜，无缝退回阶段 A 的纯 PDF 画面。

---

## 核心前提：两大不可缺失的底层支柱（缺一即失效）

若缺少以下任一层，「流式交互」就会退化为错位、跳动、出戏的粗糙对话框：

### 支柱 1：逐字符 + 逐行几何坐标中间层（Per-Character & Per-Line Geometry Layer）
所有交互锚定与初始视觉重合都必须建立在 PyMuPDF 单趟 `page.get_text("rawdict", flags=0)`（零图像解码）构建的几何中间层之上：
- **逐行坐标 `pdf_lines[]`**：每行包含精确的 `text`、`x0_bp`、`x1_bp`、`y0_bp`、`y1_bp`、`baseline_y_bp`（排除上下标后的真实主基线 `origin[1]`）、`width_bp`。
- **逐字母 X 边界 `char_xs_bp[]`**：单调非递减数组，严格满足 `len(char_xs_bp) == len(text) + 1`（`[c0.x0, c1.x0, ..., c_{n-1}.x1]`），自动处理连字（ligature）拆分与同基线片段合并。
- **点击落点映射**：返回精确的 `clicked_line_index` 与 `clicked_char_in_line`（`argmin |char_xs_bp[k] - x_bp|`，并自动夹紧在锁定前缀之后）。
- **核心作用**：
  1. 在 **Stage A** 决定纯 PDF 光标的 `0.1 px` 精确落点与方向键逐字/逐行移动；
  2. 在 **Stage B** 挂载瞬间驱动 `<div data-pdf-line>` 逐行坐标锁与逐行 `word-spacing`/`letter-spacing` 校准，使初始换行点、行高、末行落点与原 PDF 像素级重合。

### 支柱 2：原始排版特征完整解析（Visual Continuity & Typography Parsing）
要在进入 Stage B 时保持近乎零感知的视觉连贯性，后端必须从 PDF 原始 span（`flags=0`）解析并向前端传递完整的排版特征字典：
- **字号与垂直基线**：`font_size_bp`、`font_ascent_bp`（字形上升高）、`first_baseline_y_bp`（首行基线）、`line_height_bp`（**必须**用相邻行 `baseline_y_bp` 差值中位数，绝不用 `bbox` 高度）；前端扣除 CSS `half-leading`（`alignedTop = first_baseline_y - (0.5 * lh + 0.3375 * fs)`）实现垂直基线压齐。
- **字重与倾斜（区分前缀与正文）**：
  - 通过 PyMuPDF `span["flags"] & 16` + 字体名正则（`bold|bx|cmb|medi|demi|semibold|black|heavy`）解析 `font_weight`；通过 `flags & 2` + 字体名（`italic|ti|slant|oblique`）解析 `font_style`。
  - **必须分别采样**自动编号前缀（`prefix_weight` / `prefix_style`）与可编辑正文（`font_weight` / `font_style`），以准确还原如「正体 `2.1. ` + 斜体 `Facility`」的混合样式。
- **段落排版与缩进**：
  - 按页面版芯中线对称性精确判定 `text_align`（`center` / `left` / `justify`），且 `textAlignLast` 仅居中块用 `center`、其余一律 `left`（禁止末行强制拉满产生大白河）；
  - 精确测量 `first_line_indent_bp`（跨页续段与居中块强制归 `0`）；
  - 居中单行标题与论文标题横向撑满版芯宽，多行居中图注保持实际渲染宽 `[min(x0), max(x1)]`。
- **块类型与行内富文本还原**：区分 `block_kind`（`prose` / `heading` / `caption` / `title`），保留锁定前缀 `prefix_text`，并在编辑层中如实渲染行内 `\textbf` / `\emph` / `\underline` / `\sout` / `\textcolor` / `\note`、引文 `et al.` 斜体、紧凑 `\sqrt` 以及 `line-height: 0` 的上下标。

---

## 一、两阶段文本流式交互（Two-Stage Text Fluid Interaction）

### 1. Stage A：纯 PDF 原生光标与极简选区（Zero Overlay）
- **单击落光标**：
  - 后端通过 PyMuPDF 单趟 `page.get_text("rawdict", flags=0)` 提取当前段落每行精确的 `pdf_lines`（含 `x0_bp`, `x1_bp`, `baseline_y_bp`, `width_bp`, `char_xs_bp`）以及 `clicked_line_index` / `clicked_char_in_line`。
  - 前端不渲染白底文字层，仅在原 PDF 像素上画出 `2px` 圆角品牌色呼吸闪烁光标：
    - `topOffset = max(font_ascent_bp, 0.84 * font_size_bp) + 0.06 * font_size_bp`
    - `caretTopBp = baseline_y_bp - topOffset`
    - `caretHeightBp = 1.08 * font_size_bp`（居中贴合字高，不下坠）。
  - 隐藏聚焦 `<input>` 承接 `ArrowLeft/Right/Up/Down`（带 goal-X）、`Home/End`、`Escape`、原生 IME 组合输入与右键菜单。
- **拖选文字**：
  - 仅在选区上方浮现单行极简格式条：`[ B | I | U | S | 颜色色点 | Tₓ ]`（不弹大输入框、不加多余确认按钮）。
  - **同时在后台静默预取**所在段落的 `ParagraphEditAnchor`，并在选区中附带前后各 5 个 PDF 词（`context_before` / `context_after`）以消歧重复短语。

### 2. Stage B：首键 / 首动作 0 ms 无缝接管
- **触发条件**：任意可打印字符、`Backspace`/`Delete`、`Paste`、IME `compositionend`、点击格式/颜色/清除按钮。
- **隐形纸面原位层规范**：
  - **零装饰**：无四边方框、无左侧竖线、无右上角 `排版中…` / `✓` 悬浮徽章（绝不让人出戏）。
  - **逐行坐标初始锁（Per-Line Geometry Layer）**：挂载瞬间按 `pdf_lines` 逐行定位（`<div data-pdf-line>`），逐行微调 `word-spacing` / `letter-spacing` 锁死原始换行点、基线高度与末行落点；首次增删字时保光标无缝拆壳融合为连续 `contentEditable` 流式排版。
  - **特殊块严格保真**：
    - **跨页段落切片（`is_page_slice`）**：仅裁切当前页可见半段的源码字节区间，续页强制 `first_line_indent_bp = 0`，绝不溢出页底或盖住下一段。
    - **标题 / 图注 / 论文标题**：精确还原 `text_align`（居中/左对齐/两端对齐）、`font_weight`、`font_style`；将自动编号前缀（`1. `、`2.1. `、`Figure 1: `）渲染为 `contentEditable="false"` 锁定行内前缀并在序列化写回时自动剥离。
    - **元数据宏隔离**：含复杂模板宏的 `\author` / `\affiliation` / `\corresp` 绝不裸露原始反斜杠到纸面。
  - **纸面无缝原子芯片**：行内公式、引文、交叉引用采用 `display: inline`（支持跨行自然折行 via `data-split-chip-id`，展开/序列化自动无损合并）、零多余内边距、`sup`/`sub` 设 `line-height: 0`、`et al.` 斜体、紧跟 `figure`/`table` 的 `\ref` 只显纯数字。
  - **拖选即点即改**：点击格式/颜色/删除或直接打字替换时，立刻把变更拼接进预取的 `ParagraphEditAnchor`，以 `initialEditingActive=true` 0 ms 在纸面呈现新样式/新文本，同时后台静默保存并编译。

---

## 二、图像 60fps 流式缩放交互（Fluid Figure Resize）

1. **零解码极速外框定位**：后端绝不无条件调用 `page.get_image_info()`，而是在单趟 PDF 内容流 `q/Q/cm/Do` CTM 矩阵中同时算出 Form XObject（`.pdf`/`.eps`）与 Image XObject（`.png`/`.jpg` 单位正方形 `[0,0,1,1]`）外框（耗时 `~2–30 ms`）。
2. **0 ms 本地画布裁图 + 纸面白底掩膜**：拖拽手柄或点击预设比例瞬间，直接从前端已渲染 PDF `<canvas>` 同步裁出该图区域；原图位置铺纯白 `bg-white` 掩膜，缩放框内以 `60fps` 实时渲染真实裁剪像素图（支持常用学术宽度轻微吸附）。
3. **松手定格 + 静默回落**：松手后保持掩膜与目标尺寸真实图像不回弹，待后台 `pdflatex` 产出新页并绘制完成（`onRenderedBuild`）后再清除掩膜无缝露出真实重排画面。

---

## 三、高速静默回落与必须严守的避坑清单

1. **PyMuPDF 必须传 `flags=0`**：所有 `page.get_text("dict", flags=0)` / `page.get_text("rawdict", flags=0)` 严禁漏传 `flags=0`，否则遇到内嵌高分辨率位图（如 `.eps` 转 `.pdf`）会触发全图解码，白烧 `2–6 秒`。
2. **过滤行内数学“幽灵浮行”**：PyMuPDF 会把 TeX 的 `\sqrt` 根号 `√` 单独拆成浮在宿主行上方的极窄伪行，必须在 `pdf_lines` 提取后过滤（保留行首合法词）。
3. **重复短语上下文消歧**：同一 SyncTeX 范围出现多个相同短语（如摘要里两次 `"the transition"`）时，必须结合前端传入的 `context_before` / `context_after` 打分锁定精确位置。
4. **编译回落三件套**：
   - 自动导言区 `.fmt` 预编译缓存（无需作者手写 `\endofdump`）；
   - 渲染子进程零拷贝传本地不可变 `pdf_path`（避免通过 `stdin` 传数 MB Base64 PDF），读完即释句柄防 Windows 锁文件；
   - 交互编辑走 Pass-1 秒回（`wait=False`），Pass 2 后台静默补刷。
5. **严禁清空文字命中层（`text_layer`）**：所有编辑/调图/备注接口返回最新 `state` 时必须带 `include_text_layer=True`，且前端 `publish()` 永不用 `null` 覆盖已有 `text_layer`，防止编辑一次后失去点击命中能力。
