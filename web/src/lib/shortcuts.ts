export const headingLevels = ["body", "h1", "h2", "h3"] as const;
export type HeadingLevel = (typeof headingLevels)[number];

export function headingConflict(level: HeadingLevel, preceding?: number) {
  const depth = headingLevels.indexOf(level);
  if (preceding === 0 && depth >= 2) return "上方尚无 H1，避免产生 0.1 编号";
  if (preceding === 1 && depth === 3) return "当前 H1 下尚无 H2，避免产生 x.0.1 编号";
}

export const shortcutGroups = [
  ["编辑与格式", [
    ["undo", "撤销", [["Z"]]],
    ["redo", "重做", [["Shift", "Z"], ["Y"]]],
    ["bold", "加粗", [["B"]]],
    ["italic", "斜体", [["I"]]],
    ["underline", "下划线", [["U"]]],
    ["body", "正文", [["Alt", "0"]]],
    ["h1", "H1", [["Alt", "1"]]],
    ["h2", "H2", [["Alt", "2"]]],
    ["h3", "H3", [["Alt", "3"]]],
    ["cut", "剪切", [["X"]]],
    ["copy", "复制", [["C"]]],
  ]],
  ["文档与视图", [
    ["save", "立即落盘保存", [["S"]]],
    ["find", "在 PDF 中查找", [["F"]]],
    ["zoomIn", "放大", [["="], ["+"]]],
    ["zoomOut", "缩小", [["−"]]],
    ["zoomReset", "重置缩放", [["0"]]],
    ["export", "导出", [["Shift", "E"]]],
    ["settings", "打开设置", [[","]]],
  ]],
  ["学术插入", [
    ["citation", "插入引文", [["Shift", "C"]]],
    ["formula", "插入公式", [["Shift", "M"]]],
  ]],
] as const;

type Shortcut = (typeof shortcutGroups)[number][1][number][0];

const shortcuts = new Map<string, Shortcut>();
for (const [, rows] of shortcutGroups) {
  for (const [action, , chords] of rows) {
    for (const chord of chords) shortcuts.set(chord.join("+"), action);
  }
}

type ShortcutEvent = Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "shiftKey" | "altKey" | "isComposing" | "defaultPrevented">;

export function getShortcut(event: ShortcutEvent): Shortcut | undefined {
  const mod = event.ctrlKey || event.metaKey;
  if (!mod || event.defaultPrevented || event.isComposing) return;
  const key = event.key === "-" ? "−" : event.key.toUpperCase();
  if (event.altKey) return event.shiftKey ? undefined : shortcuts.get(`Alt+${key}`);
  // Shift produces the Plus character on many layouts. The numpad sends it directly.
  const chord = event.shiftKey && key !== "+" && key !== "=" ? `Shift+${key}` : key;
  return shortcuts.get(chord);
}
