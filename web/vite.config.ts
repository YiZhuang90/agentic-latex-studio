import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { viteSingleFile } from "vite-plugin-singlefile";

export default defineConfig({
  plugins: [
    {
      name: "prune-unused-zod-locales",
      enforce: "pre",
      load(id) {
        if (/[/\\]zod[/\\]v4[/\\]locales[/\\]index\.js$/.test(id)) {
          return 'export { default as en } from "./en.js";';
        }
      },
    },
    react(), tailwindcss(), viteSingleFile(),
    {
      name: "standalone-app",
      apply: "build",
      enforce: "post",
      generateBundle: {
        order: "post",
        handler(_, bundle) {
          const app = bundle["app.html"];
          if (app?.type !== "asset" || typeof app.source !== "string") return;
          // Preserve runtime identifiers, IPv6 parsing, and the wildcard example without literal URLs.
          app.source = app.source.replace(/<script\b[^>]*>[\s\S]*?<\/script>/g, script =>
            script.replace(/(https?):\/\/(?=(?:(?:www\.w3\.org|json-schema\.org|react\.dev)\/|\[\$\{|\*\.example\.com))/g, "$1:\\x2f\\x2f")
          ).replace(/(\/\*! tailwindcss[^*]*?) \| https:\/\/tailwindcss\.com( \*\/)/g, "$1$2");
          const withoutFeedbackLinks = app.source.replace(
            /https:\/\/github\.com\/YiZhuang90\/agentic-latex-studio(?:\/(?:issues\/new|pulls|compare))?(?=["'`])/g, ""
          );
          if (/https?:\/\/|(?:src|href)\s*=\s*["']\s*\/\/|url\(\s*["']?\s*\/\//i.test(withoutFeedbackLinks)
              || /<(?:script|link|img)\b[^>]*\s(?:src|href)\s*=/i.test(app.source)) {
            this.error("External URL in standalone app.html");
          }
          const size = new TextEncoder().encode(app.source).length;
          if (size >= 1_048_576) {
            this.error(`Standalone app.html is ${size} bytes and must be smaller than 1 MiB`);
          }
        },
      },
    },
  ],
  build: { target: "es2022", outDir: "../dist", emptyOutDir: false, rollupOptions: { input: "app.html" } },
});
