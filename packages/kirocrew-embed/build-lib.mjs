/**
 * Build the SDK: an ES module (`kirocrew-embed.mjs`) and a browser script
 * (`kirocrew-embed.js`, IIFE, global `KiroCrewEmbed`).
 *
 * `buildEmbedSdk(build)` returns the files in memory and takes Vite's `build`
 * as an argument, so it imports no Vite itself: the dashboard build emits the
 * files with the Vite it already has (`website/scripts/embed-sdk-plugin.mjs`),
 * and `build.mjs` writes them to `dist/` with this package's own.
 */
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const HERE = path.dirname(fileURLToPath(import.meta.url))
export const SDK_ENTRY = path.join(HERE, 'src', 'index.ts')
export const SDK_PACKAGE_DIR = HERE
export const SDK_FILES = { es: 'kirocrew-embed.mjs', iife: 'kirocrew-embed.js' }

/**
 * @param {typeof import('vite').build} build Vite's `build` function.
 * @returns {Promise<{ fileName: string, code: string }[]>}
 */
export async function buildEmbedSdk(build) {
  const result = await build({
    configFile: false,
    root: HERE,
    logLevel: 'warn',
    publicDir: false,
    build: {
      write: false,
      emptyOutDir: false,
      minify: true,
      sourcemap: false,
      target: 'es2019',
      lib: {
        entry: SDK_ENTRY,
        name: 'KiroCrewEmbed',
        formats: ['es', 'iife'],
        fileName: format => SDK_FILES[format],
      },
    },
  })
  const outputs = (Array.isArray(result) ? result : [result]).flatMap(r => r.output)
  return outputs
    .filter(chunk => chunk.type === 'chunk')
    .map(chunk => ({ fileName: chunk.fileName, code: chunk.code }))
}
