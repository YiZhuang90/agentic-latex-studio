# RFC: Agentic LaTeX Studio — TeXpresso Turbo Engine 技术路线评审文档

> **用途**：提交给 **Claude Code (`fable 5.2`)** 进行独立架构审查与预验证清单评审。
> **核心评审问题**：
> 1. 这套新的技术路线是否存在架构性缺陷、隐蔽风险或更优替代方案？
> 2. 在正式投入工程开发前，还有哪些必须先通过最小实验验证（Pre-flight Validation / Kill-Criteria）的关键项？

---

## 1. 背景与为什么考虑路线切换

**Agentic LaTeX Studio** 是一个运行在 Google Antigravity IDE 中的本地 MCP App Sidecar 插件（离线单文件前端 `dist/app.html < 1 MiB`，Python MCP 后端，目标定位：**`.tex` 源码退居 Agent IR，人类留在成稿空间完成原位编辑、拖图缩放、批注与审阅**）。

### 1.1 现役路线 A（原生 Windows `pdflatex` + 前端流式交互模拟）的瓶颈
我们已经完成了 26 轮迭代，将现役架构优化到了原生 Windows 下的近极限：
- **后端加速**：自动导言区 `.fmt` 预编译缓存（纯 TeX `\everyjob` 钩子，免手动写 `\endofdump`）+ 渲染子进程零拷贝传 `pdf_path` + 交互编辑 Pass-1 秒回（`wait=False`）+ 零解码内容流 CTM 算图外框（`~30 ms`）。
- **前端「流式交互」（`pdf-fluid-interaction`）**：Stage A 纯 PDF 原生闪烁光标（`rawdict flags=0` 逐字符 `char_xs_bp`）→ 首键/首动作 0 ms 切入 Stage B 逐行校准 `contentEditable` 原位层 → 停手 `900 ms` 后台 `pdflatex` 静默回落。

**为什么路线 A 仍存在根本天花板**：
1. **物理延迟底线不可突破**：实测原生 Windows MiKTeX 哪怕执行空命令 `pdflatex --version`（零编译、零 I/O），进程拉起本身就需要 **`504–602 ms`**；叠加实际重排与写 `7 MB` PDF，单趟耗时约 **`1.2–2.1 s`**，物理上绝无可能达到 `0.1 s`（10+ Hz）级真 TeX 实时刷新。
2. **模拟层的“永恒补丁困境”**：路线 A 本质上是用浏览器 HTML/CSS 逆向模拟 Knuth-Plass 全局断行与 TeX 字体度量。我们已经反复处理了跨页段落切片、居中斜体小节前缀、`half-leading` 垂直基线漂移、`\sqrt` 幽灵浮行、`\note` 宏、`\author` 嵌套宏、跨行引文拆分等大量边缘情况——长远看仍会不断遭遇复杂表格、多行公式、自定义宏包的新边缘情况。

### 1.2 新提案路线 B（WSL2 `TeXpresso` 实时增量引擎 + 原生 `pdflatex` 导出兜底）
核心洞察：**用户编辑时只需要实时渲染“当前可见的那 1 页”**，后续页码收敛与最终出版级完整 PDF 封装并不具备毫秒级时效性。
- 利用 Linux 下的 **`TeXpresso`**（`let-def/texpresso`，基于 POSIX `fork()` Copy-on-Write 内存快照 + 内存 XDV 增量渲染器），跳过 `xdvipdfmx` 写整份 PDF 的巨大开销，直接以 **`~30–80 ms`** 级真 TeX 实时重排当前页；
- 最终导出（成品 PDF / Diff PDF / arXiv 投稿包 / Overleaf 源码包）及无 WSL2 环境的 Windows 用户，依然由原生 `pdflatex` 兜底。

---

## 2. 已完成的实证测试与数据（`██` 实测事实）

所有基准均在同一台测试机上完成：**Windows 11 + 已运行的 WSL2 (`Ubuntu 26.04 LTS x86_64`, `15 GiB RAM`, `/tmp` 为 `7.7 GiB` `tmpfs` 内存盘)**。
测试稿件为真实学术论文：**9 页 JFM（Journal of Fluid Mechanics）稿件 `main_v2.tex`**（含 `jfm.cls`、`bibtex`、`lineno-FLM.sty`、`upmath.sty`、以及 3 张插图：位图 `Fig2_puffs.png`、矢量 `Lifetimes_V3.pdf`、高分辨率 `Setup-schematic_v2.eps` [`3599×1947`，转 PDF 后 `5.9 MB`]）。所有实验均在 `/tmp` 副本中进行，原项目 100% 未修改。

### 2.1 原生 Windows MiKTeX `pdflatex` 基线

| 测试项 | 实测耗时 | 说明 |
| --- | --- | --- |
| `pdflatex --version`（4 次空启动） | **`504.3 ～ 602.1 ms`** | 纯进程拉起 + MiKTeX DLL 加载硬底线 |
| 热 1 趟 `pdflatex`（自动 `.fmt` 生效，`used_fmt=True`） | **`1,177 ～ 1,717 ms`** | 需重排全篇并写 `7.2 MB` PDF |
| PyMuPDF 单页光栅化（`144 DPI` PNG，普通文字页） | **`33 ～ 41 ms`** | 单页约 `250–350 KB` |
| PyMuPDF 单页光栅化（`144 DPI` PNG，第 3 页含大图） | **`~838 ms`（冷）/ `75 ms`（热）** | 首次需解码内嵌 `3599×1947` 位图 |

### 2.2 WSL2 `Tectonic 0.17.0` 兼容性与瓶颈拆解（`TeXpresso` 同源 XeTeX/Tectonic 体系）

| 测试项 | 实测结果 | 关键发现 |
| --- | --- | --- |
| 首次按需宏包缓存总大小（`~/.cache/tectonic`） | **`46 MB`** | 非常轻量，完整覆盖 `jfm.cls` + `bibtex` + `lineno-FLM` + `upmath` |
| 原生 `.eps` 兼容性 | **失败（`xdvipdfmx` 报错）** | Tectonic 不支持 PostScript `.eps`（`Setup-schematic_v2.eps`）；将该文件替换为预转换的 `Setup-schematic_v2.pdf` 后 **9 页全部编通**（`rc=0`，产出 `6.98 MB` PDF） |
| 缓存热 1 趟出完整 PDF（`--reruns 0`） | **`3,248 ～ 3,394 ms`** | 反而比 Windows `pdflatex` 更慢——瓶颈在 `xdvipdfmx` 反复重打包 `5.9 MB` 图 |
| 缓存热 1 趟**仅出 XDV**（`--reruns 0 --outfmt xdv`） | **`725 ～ 845 ms`** | **跳过 `xdvipdfmx` 直接省掉 ~2.5 秒（75% 耗时）**；这还是 9 页从零重跑 |

### 2.3 WSL2 `TeXpresso`（源码现编）真实页级增量实测

从 `let-def/texpresso` GitHub HEAD 在 WSL2 中 10 秒一次编译成功，产物极小：**`texpresso` (`1.3 MB`) + `texpresso-xetex` (`1.7 MB`)**。使用 `SDL_VIDEODRIVER=dummy` + `(open-base64 ...)` + `(change ...)` S-exp 协议在 `Puff/main_v2.tex` 上实测连续可见页单词修改：

| 操作 | 实测耗时 | 等效刷新率 | 引擎内部日志证据 |
| --- | --- | --- | --- |
| 首次冷启动建快照 | **`699.7 ～ 725.6 ms`** | — | 初始化完整文档并建页级 CoW 内存快照 |
| **第 1 页（摘要）首次修改** | **`97.6 ms`** | **10.2 Hz** | `rolling back to position 295`（落围栏） |
| **第 1 页（摘要）连续修改 #2～#5** | **`32.2 ～ 38.6 ms`** | **26 ～ 31 Hz** | `rolling back to position 373`（仅重排第 1 页 + SyncTeX） |
| **切到第 2 页连续修改 #1～#3** | **`43.9 ～ 54.5 ms`** | **18 ～ 23 Hz** | `rolling back to position 404`（停在第 1 页末，只重排第 2 页） |
| 修改不可见页（看第 1 页时改第 2 页） | **`10.4 ms`** | — | 仅回退 trace 到第 1 页末尾后惰性挂起，零浪费计算 |

### 2.4 以上实验严格证明了什么？
1. **原生 Windows `pdflatex` 无法物理突破 `0.1 s`**：`550 ms` 进程启动底线锁死了上限。
2. **75% 的编译慢来自 `xdvipdfmx` 写整份 PDF，而非 TeX 排版引擎本身**。
3. **`TeXpresso` 的 `fork()` CoW 快照 + 惰性单页 XDV 在真实顶刊 JFM 论文上可以稳定跑出 `32–55 ms`（18–31 Hz）真 TeX 增量重排**，总磁盘增量仅约 **`49 MB`**（`3 MB` 二进制 + `46 MB` 缓存）。
4. **原生 Win32 移植 `TeXpresso` 不可行**（官方 Issue #57 明确因缺少 POSIX `fork()` CoW 内核机制不支持），WSL2 是 Windows 上唯一务实的宿主机方案。

---

## 3. 拟议目标架构（`░░` 待评审设计）

```mermaid
flowchart LR
  subgraph UI["Antigravity Sidecar (React, < 1 MiB)"]
    Canvas["纯渲染画布 + 0.1px 翡翠光标"]
    Overlay["1行悬浮格式条 / 拖图手柄 / 5图标右键条"]
    Delta["按键增量 Delta (offset, len, text)"]
  end

  subgraph WinPy["Windows Python MCP Server"]
    Router{"Turbo 可用?"}
    Bridge["WSL2 TeXpresso Bridge\n(stdin/stdout 或 127.0.0.1)"]
    WinPdf["原生 Windows pdflatex\n(降级预览 + 导出 + Diff)"]
  end

  subgraph WSL["WSL2 Linux (/tmp RAM tmpfs)"]
    VFS["内存盘同步副本\n(.eps 自动映射 .pdf)"]
    Txp["魔改无头 TeXpresso\n(fork CoW + incdvi + MuPDF)"]
    Frame["内存 fz_display_list\n-> PNG/WebP 帧 + stext 逐字坐标"]
  end

  Delta --> Router
  Router -->|"Turbo 实时预览"| Bridge
  Bridge <-->|"S-exp / 二进制帧"| Txp
  VFS --- Txp
  Txp --> Frame --> Bridge --> Canvas
  Router -->|"无 WSL2 / 导出 / Diff"| WinPdf --> Canvas
```

### 关键设计思路
1. **对 `TeXpresso` 做极小无头补丁（约 50–100 行 C）**：
   - `texpresso` 原本在 `src/frontend/main.c:922` 已经把每页渲染成了 MuPDF 的 `fz_display_list *dl`，且已经链接了完整 `libmupdf`。
   - 拟新增 2 条无头命令，完全绕开 `SDL_Renderer`：
     - `(export-page-image <page> <dpi> <format>)`：直接用 `fz_new_pixmap_from_display_list` 编码当前页为 PNG/JPEG/WebP 返回；
     - `(export-page-text <page>)`：直接用 `fz_new_stext_page_from_display_list` 输出当前页逐字符 `char_xs_bp` 与行基线（用于前端 `0.1 px` 原生光标定位与点击反查）。
2. **双引擎职责边界**：
   - **日常编辑预览（Turbo 模式）**：每次敲字/改样式/拖图直接发 `(change file offset len text)` 给 `TeXpresso`，`~50–90 ms` 刷新当前页真实像素；前端彻底删掉/旁路 HTML 模拟流式层，只保留纯画布光标、拖图手柄和悬浮格式条。
   - **写盘与协同**：防抖（如 `500 ms`）原子写回 Windows 真实 `.tex` 文件（保证 `.tex` 始终是 SSOT，Git 与 AI Agent 随时可读）；当外部编辑器或 Agent 改写 `.tex` 时，通过 `(open-base64)` 同步进 `TeXpresso` VFS。
   - **最终导出 / Diff / 降级兜底**：`导出`（成品 PDF、arXiv ZIP、Overleaf ZIP）和 `Diff 对比` 始终走原生 `pdflatex` 保证与期刊投稿环境 100% 一致；未装 WSL2 的 Windows 用户自动无缝回退现有原生 `pdflatex` + `pdf-fluid-interaction` 流式交互。

---

## 4. 尚未验证的关键盲区（`○○` 诚实列出，供审查与补充）

以下 **8 个风险点尚未通过实测验证**，其中多项可能直接决定路线 B 能否成立：

1. **端到端含像素渲染与跨进程传输的真实耗时（而非仅 TeXpresso 引擎耗时）**：
   - 我们目前只测了 TeXpresso 引擎内部重排耗时（`32–55 ms`），**尚未实测** `fz_display_list -> fz_pixmap -> PNG/WebP 编码 -> WSL2 管道/TCP -> Windows Python -> Antigravity MCP iframe -> Canvas 绘制` 的完整端到端毫秒数。
   - 特别风险：**第 3 页（含 `5.9 MB` `Setup-schematic_v2.pdf`）** 在 `incdvi` 渲染器里是否真的把图像常驻缓存、单帧 `< 50 ms`，还是每次重绘都重新解码大图（重蹈 `800–1,600 ms` 覆辙）？
2. **`incdvi` 对真实论文图像与字体的视觉保真度**：
   - 我们在实测 stderr 中观察到了 `dvi_resmanager_get_fz_font: loading font NewTXMI.pfb` 及部分 `[dvi] loading ... (kind RES_VF) failure` 日志——**尚未肉眼检查** TeXpresso `incdvi` 渲染出来的 `Puff/main_v2.tex` 每一页（数学符号、`\sqrt`、JFM 字体、`Fig2_puffs.png`、`Lifetimes_V3.pdf`、`Setup-schematic_v2.pdf`）是否存在缺字、错位或漏图！
3. **参考文献（`.bbl`）与交叉引用（`.aux`）的实时一致性**：
   - 实测日志中出现 `Package natbib Warning: Citation ... undefined`，因为我们尚未将 `pdflatex` 或 `bibtex` 产出的 `.bbl`/`.aux` 注入 `TeXpresso` VFS。需要验证注入 `.bbl`/`.aux` 及 `(rerun-once)` 是否能稳定显示完整引文与图/表/公式编号。
4. **`fz_new_stext_page_from_display_list` 在 DVI 渲染列表上的逐字符提取可用性**：
   - `incdvi` 通过 MuPDF `fz_fill_text` 绘制字形（含 Type1/VF 虚拟字体）。**尚未验证**从 `incdvi` 生成的 `fz_display_list` 中提取 `stext` 时，是否拥有完整的 Unicode 映射与精确字符框（还是数学符号/连字会出现乱码或坐标缺失导致光标/选区失效）？
5. **MCP JSON-RPC 传输帧率上限**：
   - Antigravity MCP App 的 `callTool` 走 JSON-RPC（Base64 图片），在 `15–25 Hz` 连续敲字下会不会产生主线程序列化抖动或排队积压？是否需要（以及 iframe CSP 是否允许）走本地 `127.0.0.1` HTTP/WebSocket 二进制流？
6. **`XeTeX`（TeXpresso 预览）与 `pdfLaTeX`（最终导出）的排版分叉风险**：
   - 两套引擎在字体微调、`microtype`、中文方案（`CJKutf8` vs `xeCJK`）、宏包兼容（`epstopdf`、`psfrag`、特定期刊 `.cls`）上存在差异。如果预览页断行和最终 `pdflatex` 导出页断行不一致，会不会反而破坏用户对“LaTeX 确定性”的信任？
7. **长会话下 `fork()` CoW 进程树与内存增长**：
   - 连续编辑 2 小时、敲击 5,000 次后，WSL2 内 `texpresso-xetex` 的进程数、内存占用（RSS）和回滚延迟是否会劣化，或因 Windows 休眠唤醒导致 WSL2 断连？
8. **中文/CJK 论文与多文件 `\input` 项目**：
   - 目前只在英文单文件 `Puff/main_v2.tex` 上测试过；中文论文（`ctex`/`xeCJK` 字体在 WSL2 缺失 Windows 字体）和多章 `\input` 同步尚未验证。

---

## 5. 给 Claude Code (`fable 5.2`) 的具体评审请求

请从资深系统架构师与 LaTeX 引擎专家视角，逐一审视以上方案并给出坦诚、尖锐的评审意见：

1. **技术路线诊断**：
   - 路线 B（WSL2 魔改无头 `TeXpresso` 实时单页预览 + 原生 `pdflatex` 导出兜底）是否存在致命架构硬伤？
   - 对比以下替代选项，路线 B 是否真的最优？
     - 选项 1：坚持并优化路线 A（`pdflatex` + 前端流式交互）；
     - 选项 2：路线 B（WSL2 `TeXpresso` `-tectonic`）；
     - 选项 3：WSL2 `TeXpresso` **`-texlive`**（而非 `-tectonic`）或 `pdflatex` 持久守护进程（如 `latexdaemon` / `in-memory pdflatex`）；
     - 选项 4：其他更低维护成本的 `~100 ms` 单页渲染方案？
2. **执行前必做的最小验证清单（Kill-Criteria）**：
   - 在写任何正式产品代码之前，请列出你认为**必须先跑通、否则立刻止损放弃路线 B** 的 3～5 个最小实验（包括具体验收阈值，例如视觉像素 Diff、第 3 页大图渲染耗时、`stext` Unicode 完整度、帧传输机制等）。
   - 如果路线 B 值得推进，请给出你建议的**最小可行 MVP 切片顺序**与最容易踩坑的工程细节。
