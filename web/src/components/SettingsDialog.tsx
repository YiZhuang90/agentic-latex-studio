import * as RadixTabs from "@radix-ui/react-tabs";
import { Bug, Check, Copy, ExternalLink, FileText, GitPullRequest, Github, Keyboard, MessageSquareHeart, SlidersHorizontal, Zap } from "lucide-react";
import { Fragment, useState } from "react";
import { createTranslator, type Lang } from "../lib/i18n";
import { shortcutGroups } from "../lib/shortcuts";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Dialog, DialogContent, DialogTitle } from "./ui/dialog";
import { Tabs, TabsContent, TabsTrigger } from "./ui/tabs";
import { cn } from "../lib/utils";

const version = "v0.2";
const repository = "https://github.com/YiZhuang90/agentic-latex-studio";
const feedbackLinks = [
  ["提交 Pull Request", `${repository}/pulls`, GitPullRequest],
  ["反馈问题与建议", `${repository}/issues/new`, Bug],
  ["查看 GitHub 仓库", repository, Github],
] as const;
const sections = [
  ["general", "通用", SlidersHorizontal],
  ["shortcuts", "快捷键", Keyboard],
  ["feedback", "反馈与关于", MessageSquareHeart],
] as const;
const keycap = "rounded-md border border-border bg-muted/65 px-1.5 py-0.5 font-mono text-[11px] leading-none";
const actionRow = "h-auto min-h-10 w-full justify-start gap-3 whitespace-normal rounded-none px-1 text-left";

export function SettingsDialog({ open, onOpenChange, lang, onLangChange, turboAvailable, pageCount, copyText, onCloseAutoFocus }: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  lang: Lang;
  onLangChange: (lang: Lang) => void;
  turboAvailable: boolean;
  pageCount: number;
  copyText: (text: string) => Promise<void>;
  onCloseAutoFocus: (event: Event) => void;
}) {
  const t = createTranslator(lang);
  const [section, setSection] = useState("shortcuts");
  const [copyStatus, setCopyStatus] = useState<"idle" | "copied" | "error">("idle");

  async function copyDiagnostics() {
    try {
      await copyText([
        `Agentic LaTeX Studio ${version}`,
        `Engine: ${turboAvailable ? "Turbo" : "pdflatex"}`,
        `Language: ${lang}`,
        `Pages: ${pageCount}`,
      ].join("\n"));
      setCopyStatus("copied");
    } catch {
      setCopyStatus("error");
    }
  }

  return (
    <Dialog open={open} onOpenChange={next => {
      if (!next) setCopyStatus("idle");
      onOpenChange(next);
    }}>
      <DialogContent aria-describedby={undefined} closeLabel={t("关闭")} onCloseAutoFocus={onCloseAutoFocus} className="h-[460px] max-h-[calc(100%-48px)] w-[calc(100%-48px)] max-w-[min(680px,calc(100vw-48px))] grid-rows-[auto_minmax(0,1fr)] gap-0 overflow-hidden p-0">
        <DialogTitle className="border-b border-border px-5 py-3">{t("设置")}</DialogTitle>
        <Tabs orientation="vertical" value={section} onValueChange={setSection}
          className="grid min-h-0 grid-cols-[minmax(0,104px)_minmax(0,1fr)] sm:grid-cols-[172px_minmax(0,1fr)]">
          <RadixTabs.List aria-label={t("设置")} className="flex min-h-0 flex-col gap-1 overflow-auto border-r border-border bg-muted/40 p-2 sm:p-3">
            {sections.map(([id, title, Icon]) => (
              <TabsTrigger key={id} value={id}
                className={cn("h-auto min-h-9 w-full justify-start gap-2 whitespace-normal rounded-md py-1.5 text-left",
                  section === id ? "bg-brand text-brand-foreground" : "text-muted-foreground hover:text-foreground")}>
                <Icon className="size-4 shrink-0" />
                {t(title)}
              </TabsTrigger>
            ))}
          </RadixTabs.List>
          <TabsContent value="general" className="min-h-0 overflow-auto px-3 py-4 sm:px-6 sm:py-5">
            <h2 className="mb-2 text-sm font-semibold">{t("通用")}</h2>
            <dl className="divide-y divide-border">
              <div className="flex flex-wrap items-center justify-between gap-2 py-4">
                <dt>{t("界面语言")}</dt>
                <dd className="inline-flex gap-0.5 rounded-md border border-border bg-muted p-0.5">
                  {(["zh", "en"] as const).map(value => (
                    <Button key={value} size="sm" variant="ghost" aria-pressed={lang === value} onClick={() => onLangChange(value)}
                      className={cn("h-6 px-2", lang === value && "bg-card shadow-xs")}>
                      {value === "zh" ? "中文" : "English"}
                    </Button>
                  ))}
                </dd>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2 py-4">
                <dt>{t("实时渲染引擎")}</dt>
                <dd className="space-y-1 text-xs sm:text-right">
                  <Badge variant={turboAvailable ? "brand" : "default"} className="gap-1">
                    {turboAvailable && <Zap className="size-3" />} {turboAvailable ? "TeXpresso Turbo (WSL2)" : t("pdflatex（本地）")}
                  </Badge>
                  {turboAvailable && <div className="text-muted-foreground">{t("实时预览约 60 ms")}</div>}
                </dd>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2 py-4">
                <dt>{t("撤销历史深度")}</dt>
                <dd className="text-muted-foreground">{t("10 步")}</dd>
              </div>
            </dl>
          </TabsContent>
          <TabsContent value="shortcuts" className="min-h-0 space-y-4 overflow-auto px-3 py-4 sm:px-6 sm:py-5">
            <h2 className="text-sm font-semibold">{t("快捷键")}</h2>
            {shortcutGroups.map(([group, rows]) => (
              <section key={group}>
                <h3 className="border-b border-border pb-2 text-xs font-medium text-muted-foreground">{t(group)}</h3>
                <dl className="divide-y divide-border">
                  {rows.map(([action, label, chords]) => (
                    <div key={action} className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1 py-2.5">
                      <dt>{t(label)}</dt>
                      <dd className="flex flex-wrap items-center justify-end gap-1.5 text-muted-foreground">
                        {chords.map((chord, i) => (
                          <Fragment key={chord.join("+")}>
                            {i > 0 && <span>/</span>}
                            <span className="inline-flex items-center gap-1">
                              {["Ctrl", ...chord].map((key, j) => (
                                <Fragment key={key}>{j > 0 && <span>+</span>}<kbd className={keycap}>{key}</kbd></Fragment>
                              ))}
                            </span>
                          </Fragment>
                        ))}
                      </dd>
                    </div>
                  ))}
                </dl>
              </section>
            ))}
            <p className="text-xs text-muted-foreground">{t("macOS 上使用 Cmd 代替 Ctrl。")}</p>
          </TabsContent>
          <TabsContent value="feedback" className="min-h-0 space-y-4 overflow-auto px-3 py-4 sm:px-6 sm:py-5">
            <div className="flex items-start gap-3 rounded-lg border border-border bg-card p-3">
              <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-brand-soft text-brand"><FileText className="size-5" /></span>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-1.5">
                  <h2 className="font-semibold">Agentic LaTeX Studio</h2>
                  <Badge>{version} · TeXpresso Turbo</Badge>
                </div>
                <p className="mt-1 text-xs text-muted-foreground">{t("在 PDF 上直接编辑 LaTeX。")}</p>
              </div>
            </div>
            <section>
              <h3 className="border-b border-border pb-2 text-xs font-medium text-muted-foreground">{t("GitHub 仓库与反馈")}</h3>
              <div className="divide-y divide-border">
                {feedbackLinks.map(([label, url, Icon]) => (
                  <Button asChild key={url} variant="ghost" className={actionRow}>
                    <a href={url} target="_blank" rel="noopener noreferrer">
                      <Icon className="shrink-0 text-muted-foreground" />
                      <span className="flex-1">{t(label)}</span>
                      <ExternalLink className="shrink-0 text-muted-foreground" />
                    </a>
                  </Button>
                ))}
                <Button variant="ghost" className={actionRow} onClick={() => void copyDiagnostics()}>
                  {copyStatus === "copied" ? <Check className="text-brand" /> : <Copy className="text-muted-foreground" />}
                  <span aria-live="polite">{t(copyStatus === "copied" ? "已复制" : copyStatus === "error" ? "复制失败，重试" : "复制诊断环境信息")}</span>
                </Button>
              </div>
            </section>
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  );
}
