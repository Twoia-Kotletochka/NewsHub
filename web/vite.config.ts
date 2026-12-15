import { defineConfig } from "vite"
import fs from "node:fs"
export default defineConfig({
  base: "/static/",
  build: {
    cssCodeSplit: false,
    rollupOptions: {
      input: "main.ts",
      output: { entryFileNames: "main.js", assetFileNames: "[name][extname]" },
    },
  },
  plugins: [
    {
      name: "icons",
      generateBundle() {
        const names =
          "layout-dashboard newspaper bookmark files rss zap calendar-days send chart-column settings monitor search sun moon menu arrow-up-right globe bell layers archive arrow-right eye plus check x clock pencil trash-2 chevron-left chevron-right chevron-down sliders-horizontal bot database log-out shield download upload refresh-cw".split(
            " ",
          )
        const symbols = names.map((name) =>
          fs
            .readFileSync(
              "node_modules/lucide-static/icons/" + name + ".svg",
              "utf8",
            )
            .replace(
              /^[\s\S]*?<svg[^>]+>/,
              '<symbol id="' + name + '" viewBox="0 0 24 24">',
            )
            .replace("</svg>", "</symbol>"),
        )
        this.emitFile({
          type: "asset",
          fileName: "icons.svg",
          source:
            '<svg xmlns="http://www.w3.org/2000/svg">' +
            symbols.join("") +
            "</svg>",
        })
        this.emitFile({
          type: "asset",
          fileName: "Lucide.txt",
          source: fs.readFileSync("node_modules/lucide-static/LICENSE"),
        })
      },
    },
  ],
})
