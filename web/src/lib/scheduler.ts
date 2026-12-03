import type { App } from "@modelcontextprotocol/ext-apps";
import type { Raster, Rect } from "./contracts";

type Lane = "interactive" | "poll" | "render";
type Job = { run: () => Promise<void>; lane: Lane };

export function rasterBucket(width: number) {
  return [900, 1200, 1600, 2200, 3000].reduce((a, b) =>
    Math.abs(a - width) <= Math.abs(b - width) ? a : b);
}

export class StaleView extends Error {}

export class Scheduler {
  private queue: Job[] = [];
  private controlActive = false;
  private renderActive = 0;
  private build: string | null = null;
  private epoch = 0;
  private bitmaps = new Map<string, HTMLImageElement>();

  constructor(private app: App) {}

  get controlBusy() {
    return this.controlActive || this.queue.some(job => job.lane !== "render");
  }

  setView(build: string | null, epoch: number) {
    this.build = build;
    this.epoch = epoch;
  }

  private pump() {
    for (const lane of ["interactive", "poll", "render"] as const) {
      while (lane === "render" ? this.renderActive < 2 : !this.controlActive) {
        const index = this.queue.findIndex(job => job.lane === lane);
        if (index < 0) break;
        const [job] = this.queue.splice(index, 1);
        if (lane === "render") this.renderActive++;
        else this.controlActive = true;
        void job.run().finally(() => {
          if (lane === "render") this.renderActive--;
          else this.controlActive = false;
          this.pump();
        });
      }
    }
  }

  call<T>(name: string, args: Record<string, unknown>, lane: Lane = "interactive", valid = () => true): Promise<T> {
    return new Promise((resolve, reject) => {
      this.queue.push({ lane, run: async () => {
        try {
          resolve(await this.callToolCompat<T>(name, args, valid));
        } catch (error) {
          reject(error);
        }
      } });
      this.pump();
    });
  }

  private async callToolCompat<T>(name: string, args: Record<string, unknown>, valid: () => boolean): Promise<T> {
    const compatibleArgs = { ...args };
    for (let retries = 0; ; retries++) {
      if (!valid()) throw new StaleView();
      try {
        const result = await this.app.callServerTool({ name, arguments: compatibleArgs }, { timeout: 180_000 });
        if (!valid()) throw new StaleView();
        if (result.isError || !result.structuredContent) {
          const detail = result.content?.find(item => item.type === "text");
          throw new Error(detail?.text ?? "服务未返回有效数据");
        }
        return result.structuredContent as T;
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        const key = /Unknown argument:\s*([a-zA-Z0-9_]+)/i.exec(message)?.[1];
        if (retries >= 4 || !key || !Object.prototype.hasOwnProperty.call(compatibleArgs, key)) throw error;
        delete compatibleArgs[key];
      }
    }
  }

  async bitmap(build: string, epoch: number, page: number, fp: string, width: number, clip?: Rect) {
    const valid = () => build === this.build && epoch === this.epoch;
    if (!valid()) throw new StaleView();
    const bucket = rasterBucket(width);
    const key = `${fp}:${clip ? `${width}:${clip.join(",")}` : bucket}`;
    const cached = this.bitmaps.get(key);
    if (cached) {
      this.bitmaps.delete(key);
      this.bitmaps.set(key, cached);
      return cached;
    }
    const result = await this.call<Raster>("latex_studio_app_render_page", {
      build_id: build, page, width_px: width, view_epoch: epoch, ...(clip && { clip_bp: clip }),
    }, "render", valid);
    if (result.build_id !== build || result.view_epoch !== epoch || result.page_fp !== fp || result.page !== page) {
      throw new StaleView();
    }
    const image = new Image();
    image.src = result.data_uri;
    await image.decode();
    if (!valid()) throw new StaleView();
    this.bitmaps.set(key, image);
    if (this.bitmaps.size > 32) this.bitmaps.delete(this.bitmaps.keys().next().value!);
    return image;
  }
}
