// Builds a single self-contained HTML file (open it straight from disk).
// Usage (from ts/, after `npm ci`):  node examples/local-test/build.mjs
// esbuild comes with vite, already a devDependency.
import { build } from 'esbuild';
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const out = resolve(here, 'dist');
const nodeStub = resolve(here, 'node-stub.js');
const result = await build({
    entryPoints: [resolve(here, 'main.ts')],
    bundle: true,
    format: 'iife',
    target: 'es2022',
    minify: true,
    write: false,
    // @huggingface/hub (cloud login, unused in local mode) references node built-ins.
    alias: Object.fromEntries(['fs', 'fs/promises', 'stream', 'url', 'crypto'].map((m) => [m, nodeStub])),
});
const js = result.outputFiles[0].text.replace(/<\/script/gi, '<\\/script');
const html = readFileSync(resolve(here, 'index.html'), 'utf8')
    .replace('<script type="module" src="./main.ts"></script>', `<script>${js}</script>`);
mkdirSync(out, { recursive: true });
writeFileSync(resolve(out, 'reachy-mini-local-test.html'), html);
console.log(`wrote ${resolve(out, 'reachy-mini-local-test.html')} (${Math.round(html.length / 1024)} KB)`);
