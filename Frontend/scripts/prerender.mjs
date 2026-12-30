import { readFile, writeFile } from 'node:fs/promises'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { createServer } from 'vite'

// Render the public, anonymous page from the same components used in the
// browser. Keep it out of the shell used for sign-in and private deep links.
const vite = await createServer({
  configFile: false,
  appType: 'custom',
  server: { ws: false, middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true, include: [] },
})
try {
  const { LandingPage } = await vite.ssrLoadModule('/src/features/landing/LandingPage.tsx')
  const page = renderToStaticMarkup(createElement(MemoryRouter, null, createElement(LandingPage)))
  const shell = await readFile('dist/index.html', 'utf8')
  const root = '<div id="root"></div>'
  if (!shell.includes(root) || !page.includes('<h1')) throw new Error('Missing landing page markup')
  const workspace = shell
    .replace(/<title>[\s\S]*?<\/script>/, '<title>Buildify Labs</title>')
  if (workspace.includes('rel="canonical"') || !workspace.includes('<script type="module"')) {
    throw new Error('Invalid workspace shell')
  }
  await writeFile('dist/workspace.html', workspace)
  await writeFile('dist/index.html', shell.replace(root, () =>
    '<div id="root"><div class="public-preview">' + page + '</div></div>'))
} finally {
  await vite.close()
}
