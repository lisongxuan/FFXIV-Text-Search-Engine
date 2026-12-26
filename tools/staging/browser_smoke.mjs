#!/usr/bin/env node
/**
 * Optional real-browser deep-link smoke for the isolated staging edge.
 *
 * Usage:
 *   node tools/staging/browser_smoke.mjs --base-url http://127.0.0.1:PORT/ \
 *     --release <release> --out-dir DIR --result FILE
 *
 * The Playwright module and Chromium binary are intentionally NOT hardcoded:
 *   - Playwright: STAGING_PLAYWRIGHT_MODULE / E2E_PLAYWRIGHT_MODULE, the repo's
 *     frontend/node_modules, or normal require('playwright');
 *   - Chromium: STAGING_CHROMIUM_PATH / E2E_CHROMIUM_PATH, Playwright's own
 *     executablePath(), or a browser under ~/.cache/ms-playwright.
 * Exit code 3 means "browser dependencies unavailable" (the caller may skip
 * the optional smoke; HTTP deep-link checks still run).
 *
 * All requests outside the staging origin are aborted and counted (must be 0).
 * Only the given output dir/result file are written.
 */
import fs from 'node:fs'
import path from 'node:path'
import os from 'node:os'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = path.resolve(__dirname, '..', '..')

function arg(name, fallback = null) {
  const idx = process.argv.indexOf(name)
  if (idx === -1) return fallback
  const value = process.argv[idx + 1]
  if (value === undefined || value.startsWith('--')) throw new Error(`missing value for ${name}`)
  return value
}
function log(msg) {
  console.log(`[browser] ${msg}`)
}

const baseUrlRaw = arg('--base-url')
const release = arg('--release')
const outDir = path.resolve(arg('--out-dir', path.join(os.tmpdir(), 'ffxiv-staging-shots')))
const resultPath = path.resolve(arg('--result', path.join(outDir, 'browser-result.json')))
const quest = '65637'
const gatedQuest = '65638'
if (!baseUrlRaw || !release) {
  console.error('usage: browser_smoke.mjs --base-url http://127.0.0.1:PORT/ --release RELEASE [--out-dir DIR] [--result FILE]')
  process.exit(2)
}
const baseUrl = new URL(baseUrlRaw.endsWith('/') ? baseUrlRaw : `${baseUrlRaw}/`)
if (!/^http:$/.test(baseUrl.protocol) || !['127.0.0.1', 'localhost', '[::1]'].includes(baseUrl.hostname)) {
  console.error(`staging base URL must be plain HTTP loopback, got ${baseUrl.href}`)
  process.exit(2)
}
const origin = baseUrl.origin
fs.mkdirSync(outDir, { recursive: true })
fs.mkdirSync(path.dirname(resultPath), { recursive: true })

const result = {
  ok: false,
  available: false,
  baseUrl: baseUrl.href,
  release,
  checks: [],
  externalRequests: [],
  pageErrors: [],
  consoleErrors: [],
  requests: [],
  responses: [],
  screenshots: [],
  browser: null,
  error: null,
}
function check(name, ok, detail = '') {
  result.checks.push({ name, ok: Boolean(ok), detail: String(detail ?? '') })
  log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`)
}
function writeResult() {
  fs.writeFileSync(resultPath, JSON.stringify(result, null, 2) + '\n', 'utf8')
}

function loadPlaywright() {
  const req = createRequire(import.meta.url)
  const candidates = [
    process.env.STAGING_PLAYWRIGHT_MODULE,
    process.env.E2E_PLAYWRIGHT_MODULE,
    path.join(REPO_ROOT, 'frontend', 'node_modules', 'playwright'),
  ].filter(Boolean)
  for (const candidate of candidates) {
    try {
      if (fs.existsSync(candidate)) return req(candidate)
    } catch {
      /* try next */
    }
  }
  try {
    return req('playwright')
  } catch {
    return null
  }
}

function findChromium(playwright) {
  const candidates = [process.env.STAGING_CHROMIUM_PATH, process.env.E2E_CHROMIUM_PATH].filter(Boolean)
  try {
    if (typeof playwright.chromium.executablePath === 'function') candidates.push(playwright.chromium.executablePath())
  } catch {
    /* ignore */
  }
  const roots = [process.env.STAGING_CHROMIUM_ROOTS, path.join(os.homedir(), '.cache', 'ms-playwright')].filter(Boolean)
  for (const value of roots) {
    for (const root of value.split(',').map((s) => s.trim()).filter(Boolean)) {
      let entries = []
      try {
        entries = fs.readdirSync(root)
      } catch {
        continue
      }
      for (const entry of entries) {
        if (!entry.startsWith('chromium')) continue
        const base = path.join(root, entry)
        const subdirs = [base]
        try {
          subdirs.push(...fs.readdirSync(base).map((name) => path.join(base, name)))
        } catch {
          /* ignore */
        }
        for (const sub of subdirs) {
          for (const name of ['chrome', 'headless_shell', 'chrome-headless-shell']) {
            candidates.push(path.join(sub, name))
          }
        }
      }
    }
  }
  for (const candidate of candidates) {
    if (candidate && fs.existsSync(candidate) && fs.statSync(candidate).isFile()) return candidate
  }
  return null
}

let browser = null
try {
  const playwright = loadPlaywright()
  if (!playwright) {
    result.error = 'Playwright module not found (set STAGING_PLAYWRIGHT_MODULE)'
    process.exitCode = 3
  } else {
    const chromiumPath = findChromium(playwright)
    if (!chromiumPath) {
      result.error = 'Chromium executable not found (set STAGING_CHROMIUM_PATH)'
      process.exitCode = 3
    } else {
      result.available = true
      log(`playwright=${playwright.chromium.name()} chromium=${chromiumPath}`)
      browser = await playwright.chromium.launch({
        headless: true,
        executablePath: chromiumPath,
        args: [
          '--no-sandbox',
          '--disable-dev-shm-usage',
          '--disable-background-networking',
          '--disable-component-update',
          '--disable-sync',
          '--no-first-run',
          '--disable-default-apps',
        ],
      })
      result.browser = { name: playwright.chromium.name(), version: await browser.version(), executablePath: chromiumPath }

      async function newContext(extra = {}) {
        const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, ...extra })
        await context.route('**/*', async (route) => {
          const url = route.request().url()
          let parsed = null
          try {
            parsed = new URL(url)
          } catch {
            /* ignore */
          }
          if (parsed && parsed.origin === origin) {
            await route.continue()
          } else {
            result.externalRequests.push(url)
            await route.abort()
          }
        })
        return context
      }

      function wirePage(page, label) {
        page.on('request', (req) => {
          const url = req.url()
          if (url.startsWith(origin)) {
            const u = new URL(url)
            result.requests.push({ page: label, method: req.method(), path: u.pathname + u.search })
          }
        })
        page.on('response', (resp) => {
          const url = resp.url()
          if (url.startsWith(origin)) {
            const u = new URL(url)
            result.responses.push({ page: label, path: u.pathname + u.search, status: resp.status() })
          }
        })
        page.on('pageerror', (err) => result.pageErrors.push(`${label}: ${err.message}`))
        page.on('console', (msg) => {
          if (msg.type() === 'error') result.consoleErrors.push(`${label}: ${msg.text()}`)
        })
      }

      const normalUrl = `${origin}/#story/${quest}/2/${release}`

      // 1. normal deep link
      const ctxNormal = await newContext()
      const pageNormal = await ctxNormal.newPage()
      wirePage(pageNormal, 'normal')
      await pageNormal.goto(normalUrl, { waitUntil: 'domcontentloaded', timeout: 30000 })
      await pageNormal.waitForSelector('.sr-root', { timeout: 30000 })
      await pageNormal.waitForSelector('.is-located[data-beat-index="2"]', { timeout: 30000 })
      await pageNormal.waitForTimeout(350)
      const hashNormal = await pageNormal.evaluate(() => window.location.hash)
      const locatedNormal = await pageNormal.evaluate(() => {
        const el = document.querySelector('.is-located[data-beat-index="2"]')
        return el ? el.textContent.replace(/\s+/g, ' ').trim() : ''
      })
      const readerTextNormal = await pageNormal.evaluate(() => document.querySelector('.sr-root')?.textContent || '')
      const shotNormal = path.join(outDir, 'deeplink-65637.png')
      await pageNormal.screenshot({ path: shotNormal })
      result.screenshots.push(shotNormal)
      check('normal deep link keeps canonical hash', hashNormal.includes(`#story/${quest}/2/${release}`), hashNormal)
      check('normal deep link locates beat 2 ("如何加入双剑师行会")',
        locatedNormal.includes('如何加入双剑师行会'), locatedNormal.slice(0, 160))
      check('normal deep link reader shows quest name', readerTextNormal.includes('如何加入双剑师行会'))
      const normalPaths = result.responses.filter((r) => r.page === 'normal')
      const statusOf = (p) => normalPaths.filter((r) => r.path === p).map((r) => r.status)
      check('normal deep link manifest 200', statusOf('/story/manifest.json').includes(200), JSON.stringify(statusOf('/story/manifest.json')))
      check('normal deep link catalog 200', statusOf(`/story/${release}/catalog.json`).includes(200))
      check('normal deep link quest 65637 200', statusOf(`/story/${release}/quests/${quest}.json`).includes(200))
      check('normal deep link choices 65637 200', statusOf(`/story/choices/${release}/${quest}.json`).includes(200))
      check('normal deep link no failed same-origin asset/API response',
        normalPaths.every((r) => r.status < 400), JSON.stringify(normalPaths.filter((r) => r.status >= 400)))
      await ctxNormal.close()

      // 2. limited-mode gated deep link (uncompleted quest)
      const progressPayload = JSON.stringify({
        version: 1,
        enabled: true,
        byRelease: { [release]: [Number(quest)] },
      })
      const ctxLimited = await newContext()
      await ctxLimited.addInitScript(({ key, value }) => {
        try {
          window.localStorage.setItem(key, value)
        } catch {
          /* ignore */
        }
      }, { key: 'ffxiv.progress.v1', value: progressPayload })
      const pageGated = await ctxLimited.newPage()
      wirePage(pageGated, 'gated')
      await pageGated.goto(`${origin}/#story/${gatedQuest}/2/${release}`, { waitUntil: 'domcontentloaded', timeout: 30000 })
      await pageGated.waitForSelector('[data-testid="story-progress-gate"]', { timeout: 30000 })
      await pageGated.waitForTimeout(300)
      const gateReason = await pageGated.getAttribute('[data-testid="story-progress-gate"]', 'data-reason')
      const gatedReaderCount = await pageGated.locator('.sr-root').count()
      const gatedBody = await pageGated.evaluate(() => document.body.innerText || '')
      const gatedShot = path.join(outDir, 'deeplink-gated-65638.png')
      await pageGated.screenshot({ path: gatedShot })
      result.screenshots.push(gatedShot)
      check('limited gated deep link shows locked gate', gateReason === 'locked', `data-reason=${gateReason}`)
      check('limited gated deep link does not mount reader', gatedReaderCount === 0, `sr-root count=${gatedReaderCount}`)
      const gatedRequests = result.requests.filter((r) => r.page === 'gated')
      check('limited gated deep link never requests gated quest JSON',
        !gatedRequests.some((r) => r.path.includes(`/quests/${gatedQuest}.json`)),
        JSON.stringify(gatedRequests.map((r) => r.path)))
      check('limited gated deep link leaks no gated title/body in DOM',
        !gatedBody.includes('悄然声息的双剑师') && !gatedBody.includes('想要成为双剑师进行工作吗？'),
        gatedBody.replace(/\s+/g, ' ').slice(0, 200))
      await pageGated.close()

      // 3. limited-mode allowed deep link (completed quest)
      const pageAllowed = await ctxLimited.newPage()
      wirePage(pageAllowed, 'limited-allowed')
      await pageAllowed.goto(normalUrl, { waitUntil: 'domcontentloaded', timeout: 30000 })
      await pageAllowed.waitForSelector('.sr-root', { timeout: 30000 })
      await pageAllowed.waitForSelector('.is-located[data-beat-index="2"]', { timeout: 30000 })
      await pageAllowed.waitForTimeout(350)
      const locatedAllowed = await pageAllowed.evaluate(() => {
        const el = document.querySelector('.is-located[data-beat-index="2"]')
        return el ? el.textContent.replace(/\s+/g, ' ').trim() : ''
      })
      const allowedShot = path.join(outDir, 'deeplink-limited-allowed-65637.png')
      await pageAllowed.screenshot({ path: allowedShot })
      result.screenshots.push(allowedShot)
      check('limited allowed deep link locates beat 2', locatedAllowed.includes('如何加入双剑师行会'), locatedAllowed.slice(0, 160))
      check('limited allowed deep link has no gate', (await pageAllowed.locator('[data-testid="story-progress-gate"]').count()) === 0)
      const allowedFailed = result.responses.filter((r) => r.page === 'limited-allowed' && r.status >= 400)
      check('limited allowed deep link no failed same-origin response', allowedFailed.length === 0, JSON.stringify(allowedFailed))
      await ctxLimited.close()

      // global checks
      check('zero external (non-loopback) requests in browser', result.externalRequests.length === 0,
        result.externalRequests.slice(0, 5).join(' | '))
      check('zero page errors in browser', result.pageErrors.length === 0, result.pageErrors.slice(0, 5).join(' | '))
      check('zero console errors in browser', result.consoleErrors.length === 0, result.consoleErrors.slice(0, 5).join(' | '))

      result.ok = result.checks.every((c) => c.ok)
      if (!result.ok) process.exitCode = 1
    }
  }
} catch (error) {
  result.error = String(error?.stack || error)
  result.checks.push({ name: 'browser smoke completed', ok: false, detail: String(error?.message || error) })
  result.ok = false
  process.exitCode = 1
} finally {
  try {
    await browser?.close()
  } catch {
    /* ignore */
  }
  writeResult()
  log(`result written: ${resultPath} (${result.checks.filter((c) => c.ok).length}/${result.checks.length} checks ok)`)
}
