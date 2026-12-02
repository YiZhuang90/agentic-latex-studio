# Agentic Science 平台：自底向上模块化架构蓝图

> 核心开发哲学：**先造好用的“单兵模块”，再拼成平台。**
> 不需要先搭一个庞大空洞的顶层框架。每一个模块（如写作模块 `latex-studio`、仿真模块 `agentic-cfd`、文献与绘图模块）都可以独立开发、独立打磨、立刻在真实科研项目（如 `d:\Projects\Puff`）里产生价值；只要遵守下方极简的“三件套拼接契约”，未来随时可以零重构接入顶层平台。

---

## 1. 整体形态：项目为根 + 总控与分模块专属 Session

在最终形态下，用户以**科研项目（Project）**而非零散聊天框为单位工作。一个项目包含 **1 个总调度 Agent Session** 和 **多个分模块专属多轮 Agent Sessions（Sectional Sessions）**：

- **Project Hub（全局入口）**：选择已有项目目录或从模板新建项目，维护 `.science/project.json` 与 Git 里程碑。
- **Orchestrator Session（总调度会话）**：统筹研究进度，跨模块派发任务与同步结论。
- **Sectional Sessions（分模块专属持久会话）**：
  - 仿真/实验 Session（如 `agentic-cfd`）
  - 后处理/绘图 Session（清洗数据、生成矢量图与统计表）
  - 写作专属 Session（`LaTeX Agent Session`，与 `LaTeX Studio` 双向深度绑定）
- **跨模块拼接契约（3 条极简规则）**：
  1. 所有模块工具均接收显式 `workspace_dir`（项目根目录），不依赖全局隐式路径；
  2. 模块间通过项目目录下的纯 JSON/文本事实账本（如 `.science/figures.json`、`metrics.json`）交换数据，代码零耦合；
  3. 会话通过 Antigravity 原生 `ConversationService` 的 `projectId` + `conversationGroupId` + `tags`（如 `section:writing`）按角色认领与复用。

---

## 2. LaTeX Studio 内部能力三层划分

1. **底层静默守护（零按钮，自动触发）**：
   - 保存即 `350ms` 防抖自动增量编译；
   - Agent 改稿前后自动保存本地影子快照（Checkpoints，不触碰 `.git`）；
   - 编译后 `<30ms` 纯本地几何版面检测（超页、溢出、越界、重叠），仅在检出异常或修改了公式/图表时自动触发 Agent 视觉看图自检（`latex_inspect_region`）或右下角气泡提醒。
2. **高频核心交互**：
   - PDF 划词/框选秒开批注框；
   - 单层顶栏分段切换（批注 / 诊断 / 大纲 / 版本）。
3. **顶栏单一 `Superpowers` 增强入口**：
   - **Super Checkup（深度体检，4–7 打包，可全选或单选）**：版面视觉巡检 + 图文数据一致性（尤其换图后）+ 符号一致性 + 量纲一致性；
   - **投稿门禁（8）**：按期刊 `.cls` 检查页数红线、未清红字草稿、图片内嵌字体/DPI、孤行寡字；
   - **真实引文证据检索（9）**：串联 `openalex` / `arxiv` / `europepmc` / `pubmed`，对选中的科学论断（Claim）检索支撑文献与反驳/边界条件文献，返回真实 DOI/arXiv 与标准 BibTeX（同时在划词弹窗提供一键快捷入口）。

---

## 3. 渐进式实装顺序（每次只推进一个可见小模块）

1. **Step 1**：本地版本管理（Checkpoints 存档时间线 + 一键 PDF Diff + 安全回退）
2. **Step 2**：底层静默版面/视觉闭环自检（几何快检 + 条件触发 Agent 看图自修）
3. **Step 3**：顶栏 `Superpowers` 菜单框架 + 「投稿门禁」+「真实引文正反方检索」
4. **Step 4**：`Super Checkup` 四合一深度体检（图文一致性 + 符号 + 量纲 + 版面）
5. **Step 5**：专属 Writing Agent Session 自动创建/绑定与未来 Project Hub 对接
