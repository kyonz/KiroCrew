/**
 * Emit the embedding SDK's browser script (`packages/kirocrew-embed`, IIFE,
 * global `KiroCrewEmbed`) into the dashboard build as
 * `embed-sdk/kirocrew-embed.js`. The gateway serves the folder at `/embed-sdk/`
 * without authentication, so a host page can load the SDK from the very Crew
 * it frames with a plain `<script src>`. The ES module build is for npm, where
 * a host bundles it; serving it here would need CORS for a cross-origin
 * `import`, which nothing asks for. Built from source, never committed.
 *
 * The dev server answers the same URL by building on first request.
 */
import path from 'node:path'
import { build } from 'vite'
import { SDK_FILES, SDK_PACKAGE_DIR, buildEmbedSdk } from '../../packages/kirocrew-embed/build-lib.mjs'

export const EMBED_SDK_DIR = 'embed-sdk'

/** The browser build alone, out of the SDK's two. */
async function browserScript() {
  const files = await buildEmbedSdk(build)
  return files.filter(f => f.fileName === SDK_FILES.iife)
}

export function embedSdkPlugin() {
  let devFiles = null
  return {
    name: 'kirocrew-embed-sdk',
    // The SDK's sources and tests live outside `website/`; vitest loads them
    // through the dev server, which serves only allowed roots. Naming any
    // root replaces Vite's workspace detection, so `website/` is named too.
    config(config) {
      return { server: { fs: { allow: [path.resolve(config.root ?? process.cwd()), SDK_PACKAGE_DIR] } } }
    },
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const url = (req.url || '').split('?')[0]
        if (!url.startsWith(`/${EMBED_SDK_DIR}/`)) return next()
        devFiles ??= browserScript()
        devFiles.then(files => {
          const hit = files.find(f => `/${EMBED_SDK_DIR}/${f.fileName}` === url)
          if (!hit) return next()
          res.setHeader('Content-Type', 'text/javascript; charset=utf-8')
          res.end(hit.code)
        }, next)
      })
    },
    async generateBundle() {
      for (const file of await browserScript()) {
        this.emitFile({ type: 'asset', fileName: `${EMBED_SDK_DIR}/${file.fileName}`, source: file.code })
      }
    },
  }
}
