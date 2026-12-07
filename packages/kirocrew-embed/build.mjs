#!/usr/bin/env node
/** `npm run build`: write the SDK's two builds to `dist/` (see build-lib.mjs). */
import path from 'node:path'
import { mkdir, writeFile } from 'node:fs/promises'
import { build } from 'vite'
import { SDK_PACKAGE_DIR, buildEmbedSdk } from './build-lib.mjs'

const out = path.join(SDK_PACKAGE_DIR, 'dist')
await mkdir(out, { recursive: true })
for (const file of await buildEmbedSdk(build)) {
  await writeFile(path.join(out, file.fileName), file.code)
  console.log(`kirocrew-embed: wrote dist/${file.fileName}`)
}
