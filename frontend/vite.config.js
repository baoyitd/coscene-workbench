import fs from "node:fs";
import path from "node:path";
import { defineConfig } from "vite";

// 同一套公共外壳，为每个实例按清单构建独立 bundle：
// 领域页面入口、主题与位置声明通过构建期生成的装配模块注入（foundation-assembly）。
const manifestPath = process.env.CF_MANIFEST;
if (!manifestPath) throw new Error("CF_MANIFEST is required (config/instances.json 中的领域包清单)");
// F09：根路径与入口都按真实路径规范化，避免符号链接目录（如 /var→/private/var）
// 误判越界；真正的越界或符号链接逃逸仍被拒绝。
const root = fs.realpathSync(path.dirname(path.resolve(manifestPath)));
const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));

// 构建期生成装配模块：把领域页面入口、清单版本与主题注入同一公共外壳。
const imports = manifest.pages.map((page, index) => {
  const entry = path.resolve(fs.realpathSync(path.resolve(root, page.entry)));
  if (!entry.startsWith(path.resolve(root) + path.sep)) throw new Error(`页面入口越出领域包: ${page.entry}`);
  return `import Page${index} from ${JSON.stringify(entry)};`;
});
const pages = manifest.pages.map((page, index) => `({...${JSON.stringify(page)}, Component: Page${index}})`);
const assembly = `${imports.join("\n")}\nexport const BUNDLE = ${JSON.stringify({
  id: manifest.id, version: manifest.version, contract: manifest.contract, theme: manifest.theme,
})};\nexport const PAGES = [${pages.join(",")}];\n`;
const generated = path.resolve(".generated");
fs.mkdirSync(generated, { recursive: true });
fs.writeFileSync(path.join(generated, "foundation-assembly.js"), assembly);

export default defineConfig({
  // 领域页面组件位于各自包目录；把共享运行时依赖显式解析到本产品前端 node_modules，
  // 保证同一份 React/Assistant UI/Ant Design 实例。
  resolve: {
    alias: {
      "foundation-assembly": path.join(generated, "foundation-assembly.js"),
      react: path.resolve("node_modules/react"),
      "react/jsx-runtime": path.resolve("node_modules/react/jsx-runtime.js"),
      "react-dom": path.resolve("node_modules/react-dom"),
      "react-dom/client": path.resolve("node_modules/react-dom/client.js"),
      "@assistant-ui/react": path.resolve("node_modules/@assistant-ui/react"),
      antd: path.resolve("node_modules/antd"),
    },
  },
  build: { outDir: path.resolve(process.env.CF_DIST_ROOT || "dist", process.env.CF_INSTANCE || manifest.id), emptyOutDir: true },
});
