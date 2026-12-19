#!/usr/bin/env node
/**
 * FFXIV 剧情检索 / 阅读器 真实浏览器回归（Playwright + 本机 Chromium）
 *
 * 用法：
 *   node frontend/tests/story-e2e.mjs                    # 临时构建 + 本地样例服务（真实剧情包索引）
 *   node frontend/tests/story-e2e.mjs --real-api         # 自动拉起真实 apis/story_search.py + /tmp/ffxiv-v2-index
 *   node frontend/tests/story-e2e.mjs --api-upstream URL # 代理到已启动的真实 story_search 服务
 *   node frontend/tests/story-e2e.mjs --base-url URL     # 直接测已有站点（不临时构建、不启本地服务）
 *
 * 原则：
 *  - 只在系统临时目录临时构建，不修改仓库 dist / 源码 / 线上；
 *  - 拦截并中止所有非测试源的 HTTP(S) 请求，统计外网请求数必须为 0；
 *  - 截图输出到 /tmp/story-e2e-shots（可用 --shots-dir 覆盖），路径逐张打印并写入 INDEX.txt。
 */
import fs from 'node:fs'
import path from 'node:path'
import os from 'node:os'
import http from 'node:http'
import net from 'node:net'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'
import { spawn, spawnSync } from 'node:child_process'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND_DIR = path.resolve(__dirname, '..')
const REPO_ROOT = path.resolve(FRONTEND_DIR, '..')
const DEFAULT_STORY_DIR = process.env.STORY_PKG || '/tmp/ffxiv-v2-story'
const DEFAULT_SHOTS_DIR = process.env.E2E_SHOTS_DIR || '/tmp/story-e2e-shots'
const DEFAULT_INDEX_DIR = process.env.STORY_INDEX_DIR || '/tmp/ffxiv-v2-index'
const QUERY = '雪绒花商会'
const SEARCH_PATH = process.env.E2E_STORY_SEARCH_PATH || '/api/story/search'

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

function parseArgs(argv) {
  const opts = {
    baseUrl: process.env.E2E_BASE_URL || '',
    dist: process.env.E2E_DIST || '',
    storyDir: DEFAULT_STORY_DIR,
    shotsDir: DEFAULT_SHOTS_DIR,
    apiUpstream: process.env.E2E_API_UPSTREAM || '',
    realApi: false,
    indexDir: DEFAULT_INDEX_DIR,
    legacyMock: true,
    keepTemp: false,
    help: false,
    widths: [360, 390, 768, 1440],
  }
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i]
    const next = () => {
      const value = argv[i + 1]
      if (value === undefined) throw new Error(`参数 ${arg} 缺少值`)
      i += 1
      return value
    }
    if (arg === '--help' || arg === '-h') opts.help = true
    else if (arg === '--base-url') opts.baseUrl = next()
    else if (arg === '--dist') opts.dist = next()
    else if (arg === '--story-dir') opts.storyDir = next()
    else if (arg === '--shots-dir') opts.shotsDir = next()
    else if (arg === '--api-upstream') opts.apiUpstream = next()
    else if (arg === '--real-api') opts.realApi = true
    else if (arg === '--index-dir') opts.indexDir = next()
    else if (arg === '--no-legacy-mock') opts.legacyMock = false
    else if (arg === '--keep-temp') opts.keepTemp = true
    else if (arg === '--widths') {
      opts.widths = next()
        .split(',')
        .map((part) => Number(part.trim()))
        .filter((n) => Number.isInteger(n) && n >= 320)
    } else {
      throw new Error(`未知参数：${arg}（--help 查看用法）`)
    }
  }
  return opts
}

function printHelp() {
  console.log(`用法：node frontend/tests/story-e2e.mjs [选项]

选项：
  --real-api              自动启动 apis/story_search.py serve（使用 --index-dir，随机空闲端口，结束关闭）
  --api-upstream URL      使用已启动的真实 story_search 服务（本地静态服务代理 ${SEARCH_PATH}）
  --base-url URL          直接测试已部署可访问的站点（不临时构建、不启本地服务）
  --dist DIR              复用已有构建目录（仅本地静态服务模式；不修改该目录）
  --story-dir DIR         真实剧情静态包目录（默认 ${DEFAULT_STORY_DIR}）
  --index-dir DIR         真实检索索引目录（默认 ${DEFAULT_INDEX_DIR}）
  --shots-dir DIR         截图输出目录（默认 ${DEFAULT_SHOTS_DIR}）
  --widths 360,390,...    响应式检查宽度（默认 360,390,768,1440）
  --no-legacy-mock        本地服务不提供旧多语后端 mock（/api/versions 等）
  --keep-temp             保留临时构建目录用于排查
  -h, --help              显示帮助

环境变量：
  E2E_PLAYWRIGHT_MODULE   Playwright 包路径（默认尝试 frontend/node_modules、/tmp/pw/node_modules 等）
  E2E_CHROMIUM_PATH       Chromium 可执行文件路径（默认查找 ~/.cache/ms-playwright）
  E2E_ALLOW_ORIGINS       额外允许的本地源（逗号分隔；默认仅允许测试源，其余外网一律拦截）
  E2E_BASE_URL / E2E_API_UPSTREAM / STORY_PKG / STORY_INDEX_DIR / E2E_SHOTS_DIR 同对应参数
`)
}

function normalizeBaseUrl(raw) {
  const value = String(raw || '').trim()
  if (!value) throw new Error('base URL 为空')
  const parsed = new URL(value)
  if (!/^https?:$/.test(parsed.protocol)) throw new Error(`base URL 必须是 http(s)：${value}`)
  if (!parsed.pathname.endsWith('/')) parsed.pathname += '/'
  return parsed.toString()
}

/* ========================================================================== */
/* Playwright / Chromium 查找                                                  */
/* ========================================================================== */

function loadPlaywright() {
  const req = createRequire(import.meta.url)
  const candidates = [
    process.env.E2E_PLAYWRIGHT_MODULE,
    path.join(FRONTEND_DIR, 'node_modules', 'playwright'),
    '/tmp/pw/node_modules/playwright',
  ].filter(Boolean)
  const npxRoot = path.join(os.homedir(), '.npm', '_npx')
  try {
    for (const entry of fs.readdirSync(npxRoot)) {
      const candidate = path.join(npxRoot, entry, 'node_modules', 'playwright')
      if (fs.existsSync(candidate)) candidates.push(candidate)
    }
  } catch {
    /* ignore */
  }
  for (const candidate of candidates) {
    try {
      if (candidate.startsWith('/') && fs.existsSync(candidate)) return req(candidate)
    } catch {
      /* try next */
    }
  }
  try {
    return req('playwright')
  } catch {
    /* fallthrough */
  }
  throw new Error(
    `找不到 Playwright。请安装 playwright，或设置 E2E_PLAYWRIGHT_MODULE=/tmp/pw/node_modules/playwright（当前也尝试了 ${candidates.join(', ')}）`,
  )
}

function findChromium(playwright) {
  const candidates = [process.env.E2E_CHROMIUM_PATH]
  const roots = [
    path.join(os.homedir(), '.cache', 'ms-playwright'),
    '/vol1/@appshare/Harness/.cache/ms-playwright',
  ]
  for (const root of roots) {
    let entries = []
    try {
      entries = fs.readdirSync(root)
    } catch {
      continue
    }
    for (const entry of entries) {
      if (!entry.startsWith('chromium')) continue
      const base = path.join(root, entry)
      const subdirs = []
      try {
        subdirs.push(...fs.readdirSync(base).map((name) => path.join(base, name)))
      } catch {
        /* ignore */
      }
      for (const sub of [base, ...subdirs]) {
        for (const name of ['chrome', 'headless_shell', 'chrome-headless-shell']) {
          candidates.push(path.join(sub, name))
        }
      }
    }
  }
  try {
    if (typeof playwright.chromium.executablePath === 'function') candidates.push(playwright.chromium.executablePath())
  } catch {
    /* ignore */
  }
  for (const candidate of candidates) {
    if (candidate && fs.existsSync(candidate) && fs.statSync(candidate).isFile()) return candidate
  }
  throw new Error(
    `找不到本机 Chromium。请设置 E2E_CHROMIUM_PATH（已检查：${candidates.filter(Boolean).join(', ') || '无'}）`,
  )
}

/* ========================================================================== */
/* 真实剧情包：远端接口 / 本地样例索引 / 旧多语后端 fixture                      */
/* ========================================================================== */

function readJson(file) {
  return JSON.parse(fs.readFileSync(file, 'utf8'))
}

function validateStoryManifest(manifest) {
  if (!manifest || manifest.schema !== 1) throw new Error('story manifest schema 必须为 1')
  if (typeof manifest.release !== 'string' || !/^[A-Za-z0-9_-]+$/.test(manifest.release)) {
    throw new Error('story manifest release 格式非法')
  }
  if (typeof manifest.version !== 'string' || !manifest.version.trim()) {
    throw new Error('story manifest 缺少 version')
  }
  return manifest
}

function buildMockStoryIndex(storyDir) {
  const manifest = validateStoryManifest(readJson(path.join(storyDir, 'manifest.json')))
  const catalog = readJson(path.join(storyDir, manifest.release, 'catalog.json'))
  if (!catalog || !Array.isArray(catalog.chapters)) throw new Error('catalog.json 缺少 chapters')
  const items = []
  const questMeta = new Map()
  for (const chapter of catalog.chapters) {
    for (const quest of chapter.quests || []) {
      questMeta.set(quest.id, {
        questId: quest.id,
        questName: quest.name || '',
        chapterId: chapter.id,
        chapterTitle: chapter.title || '',
        sheet: quest.sheet || '',
      })
      const questFile = path.join(storyDir, manifest.release, 'quests', `${quest.id}.json`)
      let detail
      try {
        detail = readJson(questFile)
      } catch {
        continue
      }
      const beats = Array.isArray(detail.beats) ? detail.beats : []
      const questName = typeof detail.name === 'string' && detail.name ? detail.name : quest.name || ''
      for (let i = 0; i < beats.length; i += 1) {
        const beat = beats[i] || {}
        items.push({
          questId: quest.id,
          questName,
          chapterId: chapter.id,
          chapterTitle: chapter.title || '',
          beat: i,
          kind: Number.isFinite(Number(beat.kind)) ? Number(beat.kind) : 0,
          speaker: typeof beat.speaker === 'string' ? beat.speaker : '',
          text: typeof beat.text === 'string' ? beat.text : '',
        })
      }
    }
  }
  return { manifest, catalog, items, questMeta }
}

function makeLegacyFixture(index) {
  const hit =
    index.items.find((item) => item.text.includes(QUERY)) ||
    index.items.find((item) => item.questId === 65637 && item.beat === 4) ||
    index.items[0]
  if (!hit) return null
  const meta = index.questMeta.get(hit.questId) || {}
  return {
    questId: hit.questId,
    questName: hit.questName,
    sheet: meta.sheet || 'quest/001/ClsRog001_00101',
    text: hit.text,
  }
}

/** 无全量索引（真实上游模式）时，按需扫描目录找到一条命中 雪绒花商会 的任务，供旧对照页测试用 */
function loadLegacyFixtureFromStory(storyDir) {
  try {
    const manifest = validateStoryManifest(readJson(path.join(storyDir, 'manifest.json')))
    const catalog = readJson(path.join(storyDir, manifest.release, 'catalog.json'))
    let fallback = null
    for (const chapter of catalog.chapters || []) {
      for (const quest of chapter.quests || []) {
        let detail
        try {
          detail = readJson(path.join(storyDir, manifest.release, 'quests', `${quest.id}.json`))
        } catch {
          continue
        }
        const beats = Array.isArray(detail.beats) ? detail.beats : []
        for (const beat of beats) {
          const text = typeof beat?.text === 'string' ? beat.text : ''
          if (!fallback) fallback = { questId: quest.id, questName: quest.name || '', sheet: quest.sheet || '', text }
          if (text.includes(QUERY)) {
            return { questId: quest.id, questName: quest.name || '', sheet: quest.sheet || '', text }
          }
        }
      }
    }
    return fallback
  } catch {
    return null
  }
}

function legacyVersions() {
  return [
    { id: 1, language: 'cn', version: '7.57', run_date: '2026-01-01T00:00:00' },
    { id: 2, language: 'cn', version: '7.5', run_date: '2025-01-01T00:00:00' },
    { id: 3, language: 'en', version: '7.35', run_date: '2025-01-01T00:00:00' },
  ]
}

function buildLegacyRows(fixture) {
  const text = fixture?.text || '雪绒花商会的仓库'
  const sheet = fixture?.sheet || 'quest/001/ClsRog001_00101'
  return [
    {
      id: fixture?.questId || 65637,
      name: sheet,
      path: `./${sheet}.csv`,
      data: [
        { language: 'cn', version: '7.57', data: text },
        { language: 'cn', version: '7.5', data: text },
        { language: 'en', version: '7.35', data: 'E2E legacy English line for compare search.' },
      ],
    },
  ]
}

/* ========================================================================== */
/* 本地静态 + 样例/代理服务                                                    */
/* ========================================================================== */

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
  '.txt': 'text/plain; charset=utf-8',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
}

function contentTypeFor(file) {
  return MIME[path.extname(file).toLowerCase()] || 'application/octet-stream'
}

function sendJson(res, status, payload) {
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-store',
  })
  res.end(JSON.stringify(payload))
}

function safeJoin(root, urlPath) {
  const rootResolved = path.resolve(root)
  const target = path.resolve(rootResolved, `.${path.posix.normalize(`/${urlPath}`)}`)
  if (target !== rootResolved && !target.startsWith(`${rootResolved}${path.sep}`)) return null
  return target
}

function serveFile(res, file, { cache = 'no-store' } = {}) {
  fs.readFile(file, (error, buffer) => {
    if (error) {
      res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' })
      res.end('not found')
      return
    }
    res.writeHead(200, {
      'content-type': contentTypeFor(file),
      'cache-control': cache,
    })
    res.end(buffer)
  })
}

function runMockSearch(index, url, res) {
  const q = (url.searchParams.get('q') || '').trim()
  const speaker = (url.searchParams.get('speaker') || '').trim()
  const chapterRaw = (url.searchParams.get('chapter') || '').trim()
  const pageRaw = Number(url.searchParams.get('page') || '1')
  const page = Number.isInteger(pageRaw) && pageRaw >= 1 ? pageRaw : 1
  if (!q && !speaker) {
    sendJson(res, 400, { message: 'q or speaker is required' })
    return
  }
  if (chapterRaw && !/^\d+$/.test(chapterRaw)) {
    sendJson(res, 400, { message: 'chapter must be a positive integer' })
    return
  }
  const chapter = chapterRaw ? Number(chapterRaw) : null
  const filtered = index.items.filter((item) => {
    if (q && !item.text.includes(q)) return false
    if (speaker && !item.speaker.includes(speaker)) return false
    if (chapter !== null && item.chapterId !== chapter) return false
    return true
  })
  const pageSize = 20
  const start = (page - 1) * pageSize
  const items = filtered.slice(start, start + pageSize).map((item) => ({ ...item }))
  sendJson(res, 200, {
    release: index.manifest.release,
    version: index.manifest.version,
    total: filtered.length,
    page,
    items,
  })
}

async function proxySearch(upstreamBase, reqUrl, res) {
  try {
    const target = `${upstreamBase.replace(/\/+$/, '')}${reqUrl}`
    const upstream = await fetch(target, {
      method: 'GET',
      headers: { accept: 'application/json' },
      signal: AbortSignal.timeout(15000),
    })
    const body = Buffer.from(await upstream.arrayBuffer())
    res.writeHead(upstream.status, {
      'content-type': upstream.headers.get('content-type') || 'application/json; charset=utf-8',
      'cache-control': 'no-store',
    })
    res.end(body)
  } catch (error) {
    sendJson(res, 502, { message: `story search upstream unavailable: ${error?.message || error}` })
  }
}

async function startLocalServer({ distDir, storyDir, upstreamBase, mockIndex, legacyFixture }) {
  const hasStoryDir = fs.existsSync(path.join(storyDir, 'manifest.json'))
  const server = http.createServer(async (req, res) => {
    try {
      const url = new URL(req.url || '/', 'http://127.0.0.1')
      const pathname = decodeURIComponent(url.pathname)

      if (pathname === SEARCH_PATH) {
        if (upstreamBase) {
          await proxySearch(upstreamBase, req.url, res)
          return
        }
        if (mockIndex) {
          runMockSearch(mockIndex, url, res)
          return
        }
        sendJson(res, 503, { message: 'no story search backend configured' })
        return
      }

      if (pathname.startsWith('/api/')) {
        if (!legacyFixture) {
          sendJson(res, 404, { message: 'legacy backend not mocked' })
          return
        }
        if (pathname === '/api/versions') {
          sendJson(res, 200, legacyVersions())
          return
        }
        if (pathname === '/api/multi_language_data_around_name') {
          const rows = buildLegacyRows(legacyFixture)
          sendJson(res, 200, {
            data: rows,
            pagination: { page: 1, per_page: rows.length, total: rows.length },
          })
          return
        }
        if (pathname.includes('data_by_data')) {
          const rows = buildLegacyRows(legacyFixture)
          const page = Number(url.searchParams.get('page') || '1') || 1
          const perPage = Number(url.searchParams.get('per_page') || '10') || 10
          sendJson(res, 200, {
            data: rows,
            pagination: { page, per_page: perPage, total: rows.length },
          })
          return
        }
        sendJson(res, 404, { message: 'legacy backend route not mocked' })
        return
      }

      if (pathname.startsWith('/story/')) {
        if (!hasStoryDir) {
          res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' })
          res.end('story package missing')
          return
        }
        const file = safeJoin(storyDir, pathname.slice('/story/'.length))
        if (!file) {
          res.writeHead(403, { 'content-type': 'text/plain; charset=utf-8' })
          res.end('forbidden')
          return
        }
        serveFile(res, file, { cache: 'no-store' })
        return
      }

      if (pathname === '/' || pathname === '/index.html') {
        serveFile(res, path.join(distDir, 'index.html'), { cache: 'no-store' })
        return
      }
      const assetPath = pathname.replace(/^\/+/, '')
      const file = safeJoin(distDir, assetPath)
      if (!file) {
        res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' })
        res.end('not found')
        return
      }
      serveFile(res, file)
    } catch (error) {
      sendJson(res, 500, { message: String(error?.message || error) })
    }
  })
  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  const port = server.address().port
  return {
    baseUrl: `http://127.0.0.1:${port}/`,
    close: () => new Promise((resolve) => server.close(() => resolve())),
  }
}

/* ========================================================================== */
/* 临时构建（不碰仓库 dist）                                                   */
/* ========================================================================== */

function chmodTree(root) {
  const stat = fs.lstatSync(root)
  if (stat.isSymbolicLink()) return
  if (stat.isDirectory()) {
    fs.chmodSync(root, 0o755)
    for (const entry of fs.readdirSync(root)) chmodTree(path.join(root, entry))
  } else if (stat.isFile()) {
    fs.chmodSync(root, 0o644)
  }
}

function prepareTempFrontend() {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ffxiv-story-e2e-'))
  const entries = ['src', 'public', 'index.html', 'log.html', 'package.json', 'tsconfig.json', 'vite.config.ts']
  for (const entry of entries) {
    const source = path.join(FRONTEND_DIR, entry)
    if (!fs.existsSync(source)) continue
    fs.cpSync(source, path.join(tmpDir, entry), { recursive: true, dereference: true })
  }
  fs.symlinkSync(path.join(FRONTEND_DIR, 'node_modules'), path.join(tmpDir, 'node_modules'), 'dir')
  // 源仓库部分文件/目录权限较严（如 070 或 050），临时副本统一放宽为可读写（node_modules 符号链接跳过）
  chmodTree(tmpDir)
  return tmpDir
}

function buildTempFrontend(tmpDir) {
  const viteBin = path.join(FRONTEND_DIR, 'node_modules', 'vite', 'bin', 'vite.js')
  if (!fs.existsSync(viteBin)) throw new Error(`找不到 Vite：${viteBin}`)
  const started = Date.now()
  const result = spawnSync(process.execPath, [viteBin, 'build', '--logLevel', 'warn'], {
    cwd: tmpDir,
    env: { ...process.env, VITE_BACKEND_URL: '/api', VITE_DEFAULT_LANGUAGE: 'cn' },
    encoding: 'utf8',
    timeout: 180000,
  })
  if (result.error) throw result.error
  if (result.status !== 0) {
    throw new Error(
      `临时构建失败（exit ${result.status}）：\n${(result.stdout || '').slice(-2000)}\n${(result.stderr || '').slice(-2000)}`,
    )
  }
  console.log(`[build] 临时构建完成（${((Date.now() - started) / 1000).toFixed(1)}s，未写入仓库 dist）`)
  return path.join(tmpDir, 'dist')
}

/* ========================================================================== */
/* 真实 story_search 服务（按需，随机空闲端口，结束后关闭）                      */
/* ========================================================================== */

function findFreePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer()
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address()
      server.close(() => resolve(port))
    })
  })
}

async function startRealStoryApi(indexDir) {
  const python = path.join(REPO_ROOT, 'apis', '.venv', 'bin', 'python')
  const script = path.join(REPO_ROOT, 'apis', 'story_search.py')
  if (!fs.existsSync(python)) throw new Error(`找不到 ${python}`)
  if (!fs.existsSync(script)) throw new Error(`找不到 ${script}`)
  if (!fs.existsSync(indexDir)) throw new Error(`找不到真实索引目录 ${indexDir}`)
  const port = await findFreePort()
  const child = spawn(python, [script, 'serve', '--index-dir', indexDir, '--host', '127.0.0.1', '--port', String(port)], {
    cwd: REPO_ROOT,
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  let output = ''
  let exited = false
  child.stdout.on('data', (chunk) => {
    output += String(chunk)
  })
  child.stderr.on('data', (chunk) => {
    output += String(chunk)
  })
  child.on('exit', () => {
    exited = true
  })
  const base = `http://127.0.0.1:${port}`
  let health = null
  for (let attempt = 0; attempt < 100; attempt += 1) {
    if (exited) break
    try {
      const response = await fetch(`${base}/api/story/health`, { signal: AbortSignal.timeout(600) })
      if (response.ok) {
        const payload = await response.json()
        if (payload && payload.ok) {
          health = payload
          break
        }
      }
    } catch {
      /* retry */
    }
    await sleep(120)
  }
  if (!health) {
    try {
      child.kill('SIGKILL')
    } catch {
      /* ignore */
    }
    throw new Error(`真实 story_search 启动失败或健康检查超时：\n${output.slice(-1500)}`)
  }
  console.log(
    `[real-api] ${base} · release=${health.release} · version=${health.version} · indexed=${health.n_indexed}`,
  )
  return {
    baseUrl: base,
    health,
    stop: async () => {
      if (exited) return
      try {
        child.kill('SIGTERM')
      } catch {
        /* ignore */
      }
      for (let i = 0; i < 20 && !exited; i += 1) await sleep(50)
      if (!exited) {
        try {
          child.kill('SIGKILL')
        } catch {
          /* ignore */
        }
      }
    },
  }
}

/* ========================================================================== */
/* 浏览器上下文 / 外网拦截 / 通用断言                                          */
/* ========================================================================== */

const stats = { pass: 0, fail: 0 }
const externalRequests = []
const shots = []
let baseUrl = ''
let shotsDir = ''
let allowedOrigins = new Set()
let legacyAvailable = false
let legacyAllowance = []

function check(condition, label, detail = '') {
  if (condition) {
    stats.pass += 1
    console.log(`  PASS ${label}`)
    return true
  }
  stats.fail += 1
  throw new Error(`CHECK FAILED: ${label}${detail ? `\n  detail: ${String(detail).slice(0, 1200)}` : ''}`)
}

function normalizeWhitespace(value) {
  return String(value || '')
    .replace(/\u00a0/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

function currentHash(page) {
  try {
    return new URL(page.url()).hash
  } catch {
    return ''
  }
}

function parseHashQuery(page) {
  const hash = currentHash(page).replace(/^#/, '')
  const index = hash.indexOf('?')
  if (index < 0) return new URLSearchParams()
  return new URLSearchParams(hash.slice(index + 1))
}

async function shot(page, name) {
  await waitForScrollSettle(page)
  // 指针可能停在上一页同坐标的菜单上（如 /compare 的语言下拉）；移开避免 hover 弹层入镜
  await page.mouse.move(2, 2).catch(() => {})
  await sleep(420)
  const file = path.join(shotsDir, `${name}.png`)
  await page.screenshot({ path: file, animations: 'disabled' })
  shots.push(file)
  console.log(`  screenshot: ${file}`)
  return file
}

/**
 * Explore 搜索后会通过 scrollIntoView({behavior:'smooth'}) 滚动到结果区。
 * 在滚动尚未结束时截图，Chromium 无头截图可能把未栅格化的默认白色画布一起截入
 * （且 html/body 目前是透明背景）。等待 scrollY 稳定后再截图/量溢出，避免瞬态假象。
 */
async function waitForScrollSettle(page, { stableTicks = 3, interval = 80, maxRounds = 40 } = {}) {
  let last = null
  let stable = 0
  for (let round = 0; round < maxRounds; round += 1) {
    let y = null
    try {
      y = await page.evaluate(() => Math.round(window.scrollY))
    } catch {
      return
    }
    if (last !== null && y === last) {
      stable += 1
      if (stable >= stableTicks) return
    } else {
      stable = 0
      last = y
    }
    await sleep(interval)
  }
}

async function assertExploreCanvas(page, label) {
  const info = await page.evaluate(() => ({
    html: getComputedStyle(document.documentElement).backgroundColor,
    body: getComputedStyle(document.body).backgroundColor,
    htmlInline: document.documentElement.style.backgroundColor,
    bodyInline: document.body.style.backgroundColor,
  }))
  check(
    info.html === 'rgb(11, 16, 22)' && info.body === 'rgb(11, 16, 22)',
    `${label}：html/body 画布为 Explore 深色（非透明白底）`,
    JSON.stringify(info),
  )
}

async function assertOpaqueCanvas(page, label) {
  const info = await page.evaluate(() => ({
    html: getComputedStyle(document.documentElement).backgroundColor,
    body: getComputedStyle(document.body).backgroundColor,
  }))
  check(
    info.html !== 'rgba(0, 0, 0, 0)' &&
      info.body !== 'rgba(0, 0, 0, 0)' &&
      info.html !== 'transparent' &&
      info.body !== 'transparent',
    `${label}：html/body 画布有不透明背景`,
    JSON.stringify(info),
  )
}

async function analyzeTopWhiteness(page, pngBuffer, cropRatio) {
  const b64 = pngBuffer.toString('base64')
  return page.evaluate(
    async ({ data, ratio }) => {
      const img = new Image()
      img.src = `data:image/png;base64,${data}`
      await img.decode()
      const cropHeight = Math.max(1, Math.floor(img.height * ratio))
      const canvas = document.createElement('canvas')
      canvas.width = img.width
      canvas.height = cropHeight
      const ctx = canvas.getContext('2d', { willReadFrequently: true })
      ctx.drawImage(img, 0, 0, img.width, cropHeight, 0, 0, img.width, cropHeight)
      const pixels = ctx.getImageData(0, 0, img.width, cropHeight).data
      let white = 0
      let total = 0
      for (let y = 0; y < cropHeight; y += 4) {
        for (let x = 0; x < img.width; x += 4) {
          const offset = (y * img.width + x) * 4
          total += 1
          if (pixels[offset] >= 248 && pixels[offset + 1] >= 248 && pixels[offset + 2] >= 248) {
            white += 1
          }
        }
      }
      return { width: img.width, height: img.height, cropHeight, white, total, ratio: total ? white / total : 0 }
    },
    { data: b64, ratio: cropRatio },
  )
}

/**
 * 滚动期间断言（不等待平滑滚动结束）：
 *  - Explore 搜索会用 smooth scrollIntoView 滚到结果区；此刻若 html/body 仍为透明（白画布），
 *    Chromium 在未栅格化区域会呈现白块，真实截图与用户快速滚动/overscroll 都可能看到。
 *  - 这里先把页面滚回顶部，再触发 smooth 滚动到结果区，立刻截图取顶部 40% 检查白色像素占比；
 *    同时断言 html/body 画布已设置为 Explore 深色。
 */
async function assertNoWhiteDuringScroll(page, label) {
  const before = await page.evaluate(() => {
    const results = document.querySelector('.ex-results')
    if (results) {
      window.scrollTo({ top: 0, left: 0, behavior: 'instant' })
      results.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
    return {
      hasResults: !!results,
      scrollY: Math.round(window.scrollY),
      htmlBg: getComputedStyle(document.documentElement).backgroundColor,
      bodyBg: getComputedStyle(document.body).backgroundColor,
    }
  })
  check(before.hasResults, `${label}：结果区存在（可触发滚动）`)
  check(
    before.htmlBg === 'rgb(11, 16, 22)' && before.bodyBg === 'rgb(11, 16, 22)',
    `${label}：滚动期间画布背景为 Explore 深色`,
    JSON.stringify(before),
  )
  const buffer = await page.screenshot({ animations: 'disabled' })
  const after = await page.evaluate(() => ({ scrollY: Math.round(window.scrollY) }))
  check(after.scrollY > before.scrollY, `${label}：截图时页面处于平滑滚动过程`, JSON.stringify({ before, after }))
  const sample = await analyzeTopWhiteness(page, buffer, 0.4)
  check(
    sample.total > 0 && sample.ratio < 0.02,
    `${label}：滚动期间顶部无白块（顶部 40% 白色像素 ${sample.white}/${sample.total}）`,
    JSON.stringify({ before, after, sample }),
  )
}

function attachDiagnostics(page) {
  const info = { pageErrors: [], consoleErrors: [], requests: [] }
  page.on('pageerror', (error) => info.pageErrors.push(error?.message || String(error)))
  page.on('console', (message) => {
    if (message.type() === 'error') info.consoleErrors.push(message.text())
  })
  page.on('request', (request) => info.requests.push(request.url()))
  return info
}

function assertClean(info, label, allowedConsole = []) {
  check(info.pageErrors.length === 0, `${label}：无未捕获页面异常`, info.pageErrors.join(' | '))
  const unexpected = info.consoleErrors.filter((text) => !allowedConsole.some((re) => re.test(text)))
  check(unexpected.length === 0, `${label}：控制台无意外错误`, unexpected.join(' | '))
}

async function createContext(browser, viewport, { mobile = false } = {}) {
  const context = await browser.newContext({
    viewport,
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
    permissions: ['clipboard-read', 'clipboard-write'],
    ...(mobile ? { isMobile: true, hasTouch: true, deviceScaleFactor: 2 } : { deviceScaleFactor: 1 }),
  })
  context.setDefaultTimeout(15000)
  context.setDefaultNavigationTimeout(25000)
  await context.addCookies([
    { name: 'pageLanguage', value: encodeURIComponent('"zh"'), url: baseUrl },
  ])
  await context.route('**/*', async (route) => {
    const request = route.request()
    const raw = request.url()
    if (!/^https?:/i.test(raw)) {
      await route.continue().catch(() => {})
      return
    }
    let parsed
    try {
      parsed = new URL(raw)
    } catch {
      externalRequests.push(raw)
      await route.abort().catch(() => {})
      return
    }
    if (allowedOrigins.has(parsed.origin)) {
      await route.continue().catch(() => {})
      return
    }
    externalRequests.push(`${request.method()} ${raw}`)
    console.log(`  [blocked external] ${request.method()} ${raw}`)
    await route.abort().catch(() => {})
  })
  return context
}

async function newTestPage(context) {
  const page = await context.newPage()
  const info = attachDiagnostics(page)
  return { page, info }
}

async function assertNoOverflow(page, label, expectedWidth = null) {
  await waitForScrollSettle(page)
  const info = await page.evaluate(() => {
    const doc = document.documentElement
    const body = document.body
    const vw = window.innerWidth
    const cw = doc.clientWidth
    const overflow = doc.scrollWidth > cw + 1 || body.scrollWidth > cw + 1
    const offenders = []
    if (overflow) {
      for (const el of document.querySelectorAll('body *')) {
        const style = getComputedStyle(el)
        if (style.display === 'none' || style.visibility === 'hidden') continue
        const rect = el.getBoundingClientRect()
        if (rect.width <= 0 || rect.height <= 0) continue
        if (rect.right > cw + 1 || rect.left < -1) {
          offenders.push({
            tag: el.tagName.toLowerCase(),
            cls: String(el.className || '').slice(0, 80),
            left: Math.round(rect.left),
            right: Math.round(rect.right),
          })
          if (offenders.length >= 8) break
        }
      }
    }
    return {
      vw,
      cw,
      innerWidth: window.innerWidth,
      docScrollWidth: doc.scrollWidth,
      bodyScrollWidth: body.scrollWidth,
      offenders,
    }
  })
  const allowed = expectedWidth === null ? info.cw : expectedWidth
  check(
    info.cw <= allowed + 1 &&
      info.docScrollWidth <= allowed + 1 &&
      info.bodyScrollWidth <= allowed + 1 &&
      info.vw <= allowed + 1,
    `${label}：无横向溢出（期望 ${allowed}px，clientWidth ${info.cw}px，scrollWidth ${info.docScrollWidth}px）`,
    JSON.stringify(info),
  )
}

async function waitForExplore(page) {
  await page.locator('.ex').waitFor({ state: 'visible', timeout: 20000 })
  await page.locator('.ex-hero-title').waitFor({ state: 'visible', timeout: 20000 })
}

async function gotoHome(page) {
  await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
  await waitForExplore(page)
  await page.locator('.ex-chapters').waitFor({ state: 'visible', timeout: 25000 })
}

async function waitForExploreQuery(page, expectedQuery) {
  await page.waitForFunction(
    (expected) => {
      const hash = window.location.hash
      const index = hash.indexOf('?')
      if (index < 0) return false
      try {
        return new URLSearchParams(hash.slice(index + 1)).get('q') === expected
      } catch {
        return false
      }
    },
    expectedQuery,
    { timeout: 12000 },
  )
}

function isSearchResponse(response) {
  try {
    return new URL(response.url()).pathname.endsWith(SEARCH_PATH)
  } catch {
    return false
  }
}

async function searchExplore(page, query) {
  await page.locator('#ex-q').fill(query)
  const responsePromise = page.waitForResponse(
    (response) => response.request().method() === 'GET' && isSearchResponse(response),
    { timeout: 25000 },
  )
  await page.locator('.ex-submit').click()
  const response = await responsePromise
  let body = null
  try {
    body = await response.json()
  } catch {
    body = null
  }
  if (body && Array.isArray(body.items)) {
    if (body.items.length > 0) {
      await page.waitForFunction(
        (count) => document.querySelectorAll('.ex-hit').length === count,
        body.items.length,
        { timeout: 15000 },
      )
    } else {
      await page.locator('.ex-state').waitFor({ state: 'visible', timeout: 15000 })
    }
  }
  return { response, body }
}

async function waitForReader(page, item) {
  await page.locator('.sr-root').waitFor({ state: 'visible', timeout: 25000 })
  if (item && item.questName) {
    await page.waitForFunction(
      (name) => {
        const el = document.querySelector('#sr-quest-title')
        return !!el && el.textContent.trim() === name.trim()
      },
      item.questName,
      { timeout: 20000 },
    )
  }
}

async function waitForLocator(page, parts) {
  await page.waitForFunction(
    (expected) => {
      const el = document.querySelector('.sr-locator')
      if (!el) return false
      const text = (el.textContent || '').replace(/\s+/g, ' ')
      return expected.every((part) => text.includes(part))
    },
    parts,
    { timeout: 20000 },
  )
}

async function closeReader(page) {
  await page.locator('.sr-root .sr-close-btn').click()
  await page.waitForFunction(() => !document.querySelector('.sr-root'), null, { timeout: 15000 })
}

async function waitStoryHash(page, expectedHash) {
  await page.waitForFunction((expected) => window.location.hash === expected, expectedHash, {
    timeout: 12000,
  })
}

async function waitReaderGone(page) {
  await page.waitForFunction(() => !document.querySelector('.sr-root'), null, { timeout: 12000 })
}

async function historyBack(page) {
  try {
    await page.goBack({ timeout: 6000 })
  } catch {
    /* 同文档 hash 导航不产生 load；UI 条件等待兜底 */
  }
}

async function historyForward(page) {
  try {
    await page.goForward({ timeout: 6000 })
  } catch {
    /* 同上 */
  }
}

async function copyShareLink(page) {
  const button = page.locator('.sr-root .sr-share-btn')
  await button.waitFor({ state: 'visible', timeout: 15000 })
  await page.waitForFunction(
    () => {
      const el = document.querySelector('.sr-share-btn')
      return !!el && !el.disabled
    },
    null,
    { timeout: 15000 },
  )
  const beforeUrl = page.url()
  await button.click()
  await page.waitForFunction(
    () => {
      const el = document.querySelector('.sr-share-btn')
      return !!el && el.classList.contains('is-ok')
    },
    null,
    { timeout: 6000 },
  )
  const copied = await page.evaluate(() => navigator.clipboard.readText())
  const afterUrl = page.url()
  return { copied, beforeUrl, afterUrl }
}

async function readProgress(page) {
  return page.evaluate(() => {
    try {
      const raw = localStorage.getItem('ffxiv.read.v1')
      return raw ? JSON.parse(raw) : null
    } catch {
      return 'INVALID_JSON'
    }
  })
}

async function waitForValidProgress(page, { questId, release }) {
  await page.waitForFunction(
    ({ id, rel }) => {
      try {
        const record = JSON.parse(localStorage.getItem('ffxiv.read.v1') || 'null')
        return (
          !!record &&
          record.questId === id &&
          record.release === rel &&
          Number.isInteger(record.beat) &&
          record.beat >= 0 &&
          typeof record.name === 'string' &&
          record.name.length > 0
        )
      } catch {
        return false
      }
    },
    { id: questId, rel: release },
    { timeout: 10000 },
  )
}

/* ========================================================================== */
/* 测试 1：360/390/768/1440 响应式首页、搜索、阅读、对照                         */
/* ========================================================================== */

async function runViewportSweep(browser, opts) {
  console.log('\n[1/3] 响应式回归：360 / 390 / 768 / 1440 首页、搜索、阅读器、对照页')
  for (const width of opts.widths) {
    const height = width <= 390 ? 844 : width <= 768 ? 1024 : 900
    const mobile = width <= 390
    console.log(`\n  ── ${width}×${height}${mobile ? ' (mobile)' : ''} ──`)
    const context = await createContext(browser, { width, height }, { mobile })
    const { page, info } = await newTestPage(context)
    try {
      await gotoHome(page)
      await assertExploreCanvas(page, `首页 ${width}px`)
      await assertNoOverflow(page, `首页 ${width}px`, width)
      check(
        (await page.locator('.ex-hero-title').innerText()).includes('找一句台词'),
        `首页 ${width}px 渲染标题`,
      )
      await shot(page, `home-${width}`)

      const { response, body } = await searchExplore(page, QUERY)
      check(response.status() === 200 && body && body.items.length > 0, `${width}px 检索返回结果`, `status=${response.status()} total=${body?.total}`)
      await assertNoWhiteDuringScroll(page, `搜索结果 ${width}px`)
      await assertNoOverflow(page, `搜索结果 ${width}px`, width)
      await shot(page, `results-${width}`)

      const first = body.items[0]
      await page.locator('.ex-read-btn').first().click()
      await waitForReader(page, first)
      await waitForLocator(page, ['已定位到指定行', `第 ${first.beat + 1} 行`])
      await assertNoOverflow(page, `阅读器 ${width}px`, width)
      await shot(page, `reader-${width}`)

      await closeReader(page)
      await waitForExplore(page)
      await waitForExploreQuery(page, QUERY)

      await page.locator('.ex-compare').click()
      await page.locator('.home-root').waitFor({ state: 'visible', timeout: 15000 })
      await page.locator('.hero-title').waitFor({ state: 'visible', timeout: 15000 })
      check(currentHash(page) === '#/compare', `${width}px 对照页路由为 #/compare`)
      await assertOpaqueCanvas(page, `对照页 ${width}px`)
      await assertNoOverflow(page, `对照页 ${width}px`, width)
      await shot(page, `compare-${width}`)

      assertClean(info, `${width}px 视口`, legacyAvailable ? [] : legacyAllowance)
    } finally {
      await context.close()
    }
  }
}

/* ========================================================================== */
/* 测试 2：主流程                                                              */
/* ========================================================================== */

async function runMainFlow(browser) {
  console.log('\n[2/3] 主流程：搜雪绒花商会 → 点入精确行 → 分享 → 译文对照 → 进度/继续阅读 → 前进后退 → 对照')
  const context = await createContext(browser, { width: 1440, height: 900 }, { mobile: false })
  const { page, info } = await newTestPage(context)
  const allow = legacyAvailable ? [] : legacyAllowance
  try {
    await gotoHome(page)
    await assertExploreCanvas(page, '主流程首页 1440px')
    await assertNoOverflow(page, '主流程首页 1440px', 1440)
    check(
      !info.requests.some((raw) => {
        try {
          return new URL(raw).pathname === '/api/versions'
        } catch {
          return false
        }
      }),
      'Explore 首页不请求旧后端 /api/versions',
    )
    await shot(page, 'flow-01-home')

    const { response, body } = await searchExplore(page, QUERY)
    await assertNoWhiteDuringScroll(page, '主流程结果页 1440px')
    check(response.status() === 200, '检索接口返回 200')
    check(
      body && body.items.length > 0 && Number.isInteger(body.total) && body.total >= body.items.length,
      '检索返回真实结果',
      JSON.stringify({ total: body?.total, items: body?.items?.length, release: body?.release }),
    )
    const first = body.items[0]
    check(
      typeof first.questId === 'number' &&
        typeof first.beat === 'number' &&
        typeof first.text === 'string' &&
        first.text.includes(QUERY),
      '首条结果命中「雪绒花商会」原句',
      JSON.stringify(first).slice(0, 300),
    )
    const responseUrl = new URL(response.url())
    check(
      responseUrl.searchParams.get('q') === QUERY && responseUrl.searchParams.get('page') === '1',
      '检索请求参数 q 与 page=1 正确',
      response.url(),
    )
    await page.waitForFunction(
      (count) => document.querySelectorAll('.ex-hit').length === count,
      body.items.length,
      { timeout: 12000 },
    )
    const firstHitText = normalizeWhitespace(await page.locator('.ex-hit-text').first().innerText())
    check(firstHitText.includes(QUERY), '首条卡片展示命中台词')
    check((await page.locator('.ex-hit-text mark').count()) > 0, '首条卡片高亮命中关键词')
    check(
      (await page.locator('.ex-hit-quest').first().innerText()).includes(`#${first.questId}`),
      '首条卡片展示任务来源',
    )
    check(
      !info.requests.some((raw) => /StoryReader-[^/]*\.js(\?|$)/.test(raw)),
      '未打开阅读器前不加载 StoryReader chunk',
    )
    await assertNoOverflow(page, '主流程结果页 1440px', 1440)
    await shot(page, 'flow-02-results')

    /* ---- 点入精确行 ---- */
    await page.locator('.ex-read-btn').first().click()
    await waitForReader(page, first)
    const storyHash = `#story/${first.questId}/${first.beat}/${body.release}`
    await waitStoryHash(page, storyHash)
    check(currentHash(page) === storyHash, '点入后 URL 规范化为 #story/<qid>/<beat>/<release>', page.url())
    await waitForLocator(page, ['已定位到指定行', `第 ${first.beat + 1} 行`])
    const locatorText = normalizeWhitespace(await page.locator('.sr-locator').innerText())
    check(locatorText.includes(`第 ${first.beat + 1} 行`), '定位条标注正确行号')
    const located = page.locator(`.sr-article [data-beat-index="${first.beat}"]`).first()
    check((await located.count()) > 0, '目标 beat 节点存在')
    const locatedClass = (await located.getAttribute('class')) || ''
    check(
      locatedClass.includes('is-located') || (await located.locator('.sr-loc-tag').count()) > 0,
      '目标 beat 被标记为定位行',
    )
    await assertNoOverflow(page, '主流程阅读器 1440px', 1440)
    await shot(page, 'flow-03-reader-located')

    /* ---- 分享（复制链接不改地址栏；新上下文打开分享深链定位同一行） ---- */
    const share = await copyShareLink(page)
    const expectedShare = `${page.url().split('#')[0]}${storyHash}`
    check(share.copied === expectedShare, '复制分享链接为 #story/<qid>/<beat>/<release>', `copied=${share.copied} expected=${expectedShare}`)
    check(share.beforeUrl === share.afterUrl, '复制链接不改变当前地址栏')
    const shareContext = await createContext(browser, { width: 1440, height: 900 }, { mobile: false })
    try {
      const shared = await newTestPage(shareContext)
      await shared.page.goto(share.copied, { waitUntil: 'load' })
      await waitForReader(shared.page, first)
      await waitForLocator(shared.page, ['已定位到指定行', `第 ${first.beat + 1} 行`])
      check(currentHash(shared.page) === storyHash, '分享深链初始打开并定位同一行')
      await shot(shared.page, 'share-deeplink')
      assertClean(shared.info, '分享深链页')
    } finally {
      await shareContext.close()
    }

    /* ---- 译文对照：优先验证真实译文包；仅在包中无该行时退回 fixture ---- */
    const translationPath = `story/translations/${encodeURIComponent(body.release)}/${first.questId}.json`
    const translationUrl = new URL(translationPath, baseUrl).toString()
    let realTranslation = null
    try {
      const translationResponse = await fetch(translationUrl, { signal: AbortSignal.timeout(8000) })
      if (translationResponse.ok) {
        const payload = await translationResponse.json()
        const line = payload && payload.lines ? payload.lines[String(first.beat)] : null
        if (payload && line && (typeof line.en === 'string' || typeof line.ja === 'string')) {
          realTranslation = { payload, line }
        }
      }
    } catch {
      realTranslation = null
    }
    const transToggle = page
      .locator(`.sr-article [data-beat-index="${first.beat}"] .sr-trans-toggle`)
      .first()
    check((await transToggle.count()) > 0, '定位行提供「对照」译文入口')
    if (realTranslation) {
      const expectedPath = `/story/translations/${body.release}/${first.questId}.json`
      const translationResponsePromise = page.waitForResponse(
        (candidate) => {
          try {
            return new URL(candidate.url()).pathname === expectedPath
          } catch {
            return false
          }
        },
        { timeout: 15000 },
      )
      await transToggle.click()
      const translationResponse = await translationResponsePromise
      check(translationResponse.status() === 200, '真实译文包请求返回 200')
      const realPkg = realTranslation.payload
      const realLine = realTranslation.line
      check(
        realPkg.release === body.release &&
          realPkg.questId === first.questId &&
          typeof realPkg.version === 'string' &&
          realPkg.version.trim().length > 0,
        '真实译文包 release / questId / version 匹配',
        JSON.stringify({ release: realPkg.release, questId: realPkg.questId, version: realPkg.version }),
      )
      await page.locator('.sr-translation-panel').waitFor({ state: 'visible', timeout: 15000 })
      await page.locator('.lt-panel .lt-grid').waitFor({ state: 'visible', timeout: 15000 })
      const versionText = normalizeWhitespace(await page.locator('.lt-panel .lt-version').innerText())
      check(
        versionText.includes(realPkg.version.trim()),
        '译文对照面板标注真实译文版本',
        `versionText=${versionText} expected=${realPkg.version}`,
      )
      const jaRaw = typeof realLine.ja === 'string' && realLine.ja.trim().length > 0
      const enRaw = typeof realLine.en === 'string' && realLine.en.trim().length > 0
      check(jaRaw || enRaw, '真实译文行至少包含一种语言')
      if (jaRaw) {
        await page.locator('.lt-panel .lt-lang.lt-ja .lt-text:not(.is-empty)').waitFor({ state: 'visible', timeout: 8000 })
        check(
          normalizeWhitespace(await page.locator('.lt-panel .lt-lang.lt-ja .lt-text').innerText()).length > 0,
          '真实日文译文显示在对照面板',
        )
      }
      if (enRaw) {
        await page.locator('.lt-panel .lt-lang.lt-en .lt-text:not(.is-empty)').waitFor({ state: 'visible', timeout: 8000 })
        const enText = normalizeWhitespace(await page.locator('.lt-panel .lt-lang.lt-en .lt-text').innerText())
        check(enText.length > 0, '真实英文译文显示在对照面板')
        check(!enText.includes('E2E English translation'), '英文内容来自真实译文包而非 fixture')
      }
      check(
        (await page.locator('.lt-panel .lt-missing, .lt-panel .lt-error').count()) === 0,
        '真实译文包加载后不显示缺包/错误态',
      )
      await page.waitForFunction(
        () => {
          const panel = document.querySelector('.lt-panel')
          return !!panel && !panel.classList.contains('is-loading') && !panel.classList.contains('is-error')
        },
        null,
        { timeout: 10000 },
      )
      console.log('  (真实译文包对照：' + realPkg.version + '，quest ' + first.questId + ' beat ' + first.beat + ')')
    } else {
      console.log('  (未找到真实译文包或该行无译文，改用 fixture 验证对照组件)')
      const translationHandler = async (route) => {
        const requestUrl = route.request().url()
        const match = /\/story\/translations\/([^/]+)\/(\d+)\.json$/.exec(requestUrl.split('?')[0])
        if (!match) {
          await route.continue()
          return
        }
        await route.fulfill({
          status: 200,
          contentType: 'application/json; charset=utf-8',
          headers: { 'cache-control': 'no-store' },
          body: JSON.stringify({
            release: decodeURIComponent(match[1]),
            questId: Number(match[2]),
            version: 'e2e-7.58',
            lines: {
              [String(first.beat)]: {
                en: 'E2E English translation for the located line.',
                ja: 'E2E 日本語訳の確認行',
              },
            },
          }),
        })
      }
      await page.route('**/story/translations/**/*.json', translationHandler)
      await transToggle.click()
      await page.locator('.sr-translation-panel').waitFor({ state: 'visible', timeout: 15000 })
      await page.waitForFunction(
        () => {
          const panel = document.querySelector('.sr-translation-panel')
          if (!panel) return false
          const text = panel.textContent || ''
          return text.includes('E2E English translation') && text.includes('E2E 日本語訳')
        },
        null,
        { timeout: 15000 },
      )
      check(true, '译文对照面板显示日英译文（fixture）')
    }
    await shot(page, 'flow-04-translation')
    await transToggle.click().catch(() => {})
    await page.waitForFunction(() => !document.querySelector('.sr-translation-panel'), null, { timeout: 6000 }).catch(() => {})

    /* ---- 进度 localStorage ---- */
    await waitForValidProgress(page, { questId: first.questId, release: body.release })
    const progress = await readProgress(page)
    check(
      progress &&
        progress.questId === first.questId &&
        progress.release === body.release &&
        progress.name === first.questName,
      '阅读进度写入 localStorage ffxiv.read.v1',
      JSON.stringify(progress),
    )
    check(Number.isInteger(progress.beat) && progress.beat >= 0, '进度 beat 为合法零基索引')

    /* ---- 关闭回搜索态 + 继续阅读 ---- */
    await closeReader(page)
    await waitForExplore(page)
    await waitForExploreQuery(page, QUERY)
    check(currentHash(page) !== storyHash, '关闭阅读器后 URL 恢复搜索地址')
    await page.waitForFunction(
      (count) => document.querySelectorAll('.ex-hit').length === count,
      body.items.length,
      { timeout: 10000 },
    )
    check((await page.locator('#ex-q').inputValue()) === QUERY, '关闭阅读器后关键词保留')
    await page.locator('.ex-continue').waitFor({ state: 'visible', timeout: 10000 })
    await page.waitForFunction(
      () => {
        const button = document.querySelector('.ex-continue-btn')
        return !!button && !button.disabled
      },
      null,
      { timeout: 10000 },
    )
    check(
      normalizeWhitespace(await page.locator('.ex-continue-title').innerText()) === first.questName,
      'Explore 显示继续阅读卡片（任务名正确）',
    )
    await shot(page, 'flow-05-continue')

    await page.reload({ waitUntil: 'load' })
    await waitForExplore(page)
    await page.waitForFunction(
      (count) => document.querySelectorAll('.ex-hit').length === count,
      body.items.length,
      { timeout: 20000 },
    )
    await page.locator('.ex-continue').waitFor({ state: 'visible', timeout: 15000 })
    await page.waitForFunction(
      () => {
        const button = document.querySelector('.ex-continue-btn')
        return !!button && !button.disabled
      },
      null,
      { timeout: 10000 },
    )
    const progressAfterReload = await readProgress(page)
    check(
      progressAfterReload && progressAfterReload.questId === progress.questId,
      '刷新后继续阅读记录仍保留',
      JSON.stringify(progressAfterReload),
    )
    await page.locator('.ex-continue-btn').click()
    await waitForReader(page, { questName: progress.name })
    const continueHash = `#story/${progress.questId}/${progress.beat}/${progress.release}`
    await waitStoryHash(page, continueHash)
    await waitForLocator(page, ['已定位到指定行', `第 ${progress.beat + 1} 行`])
    check(currentHash(page) === continueHash, '继续阅读按记录的 beat/release 定位', page.url())
    await shot(page, 'flow-06-continue-reopened')

    await historyBack(page)
    await waitReaderGone(page)
    await waitForExplore(page)
    await waitForExploreQuery(page, QUERY)
    await page.waitForFunction(
      (count) => document.querySelectorAll('.ex-hit').length === count,
      body.items.length,
      { timeout: 12000 },
    )
    check((await page.locator('#ex-q').inputValue()) === QUERY, '继续阅读后浏览器后退恢复搜索状态')
    await shot(page, 'flow-07-back-restored')

    /* ---- 前进后退：搜索 → 阅读 → 后退关闭 → 前进恢复 ---- */
    await page.locator('.ex-read-btn').first().click()
    await waitForReader(page, first)
    await waitStoryHash(page, storyHash)
    await waitForLocator(page, ['已定位到指定行', `第 ${first.beat + 1} 行`])
    await historyBack(page)
    await waitReaderGone(page)
    await waitForExplore(page)
    await waitForExploreQuery(page, QUERY)
    await page.waitForFunction(
      (count) => document.querySelectorAll('.ex-hit').length === count,
      body.items.length,
      { timeout: 12000 },
    )
    check((await page.locator('#ex-q').inputValue()) === QUERY, '浏览器后退关闭阅读器并恢复搜索')
    await historyForward(page)
    await waitForReader(page, first)
    await waitStoryHash(page, storyHash)
    await waitForLocator(page, ['已定位到指定行', `第 ${first.beat + 1} 行`])
    check(currentHash(page) === storyHash, '浏览器前进恢复阅读器与定位行')
    await shot(page, 'flow-08-forward-reader')
    await historyBack(page)
    await waitReaderGone(page)
    await waitForExplore(page)
    await waitForExploreQuery(page, QUERY)
    await page.waitForFunction(
      (count) => document.querySelectorAll('.ex-hit').length === count,
      body.items.length,
      { timeout: 12000 },
    )

    /* ---- 对照页（Home /compare） ---- */
    await page.locator('.ex-compare').click()
    await page.locator('.home-root').waitFor({ state: 'visible', timeout: 15000 })
    await page.locator('.hero-title').waitFor({ state: 'visible', timeout: 15000 })
    check(currentHash(page) === '#/compare', '对照事件跳转 #/compare')
    check((await page.locator('.hero-title').innerText()).includes('多语对照'), '对照页展示多语对照标题')
    await assertOpaqueCanvas(page, '对照页 1440px')
    await assertNoOverflow(page, '对照页 1440px', 1440)
    await shot(page, 'flow-09-compare')
    if (legacyAvailable) {
      await page.locator('.search-input input').waitFor({ state: 'visible', timeout: 15000 })
      await page.locator('.search-input input').fill(QUERY)
      await page.waitForFunction(() => document.querySelectorAll('.result-card').length > 0, null, {
        timeout: 20000,
      })
      check((await page.locator('.result-card').count()) > 0, '对照页旧搜索返回结果')
      check((await page.locator('.result-card .search-hit').count()) > 0, '对照页旧搜索高亮关键词')
      await assertNoOverflow(page, '对照页结果 1440px', 1440)
      await shot(page, 'flow-10-compare-results')
      await page.locator('.back-explore').click()
      await waitForExplore(page)
      await waitForExploreQuery(page, QUERY)
      await page.waitForFunction(
        (count) => document.querySelectorAll('.ex-hit').length === count,
        body.items.length,
        { timeout: 12000 },
      )
      check((await page.locator('#ex-q').inputValue()) === QUERY, '对照页「返回探索」恢复搜索状态')
      await shot(page, 'flow-11-compare-back')

      await page.locator('.ex-compare').click()
      await page.locator('.home-root').waitFor({ state: 'visible', timeout: 15000 })
      await historyBack(page)
      await waitForExplore(page)
      await waitForExploreQuery(page, QUERY)
      await page.waitForFunction(
        (count) => document.querySelectorAll('.ex-hit').length === count,
        body.items.length,
        { timeout: 12000 },
      )
      check(true, '对照页浏览器后退恢复搜索')
      await historyForward(page)
      await page.locator('.home-root').waitFor({ state: 'visible', timeout: 15000 })
      check(currentHash(page) === '#/compare', '对照页浏览器前进恢复 #/compare')
      await historyBack(page)
      await waitForExplore(page)
    } else {
      console.log('  (旧多语后端不可用，跳过对照页旧搜索断言)')
      await page.locator('.back-explore').click()
      await waitForExplore(page)
      await waitForExploreQuery(page, QUERY)
    }
    assertClean(info, '主流程', allow)
  } finally {
    await context.close()
  }
}

/* ========================================================================== */
/* 测试 3：异常场景                                                            */
/* ========================================================================== */

async function runErrorScenarios(browser) {
  console.log('\n[3/3] 异常场景：检索失败/重试/空态、缺剧情包、阅读器加载失败重试、release 校验')

  /* ---- 1. 检索 503、重试恢复、空态 ---- */
  {
    const context = await createContext(browser, { width: 390, height: 844 }, { mobile: true })
    const { page, info } = await newTestPage(context)
    try {
      await gotoHome(page)
      const pattern = `**${SEARCH_PATH}**`
      const failHandler = async (route) => {
        await route.fulfill({
          status: 503,
          contentType: 'application/json; charset=utf-8',
          body: JSON.stringify({ message: 'E2E 模拟检索不可用' }),
        })
      }
      await page.route(pattern, failHandler)
      await page.locator('#ex-q').fill(QUERY)
      await page.locator('.ex-submit').click()
      await page.locator('.ex-state-error').waitFor({ state: 'visible', timeout: 15000 })
      const errorText = normalizeWhitespace(await page.locator('.ex-state-error').innerText())
      check(errorText.includes('检索服务暂时不可用'), '检索 503 显示错误态', errorText)
      check((await page.locator('.ex-state-error .ex-btn-primary').count()) === 1, '错误态提供重新检索按钮')
      await assertNoOverflow(page, '检索错误态 390px', 390)
      await shot(page, 'error-01-search')

      await page.unroute(pattern, failHandler)
      await page.locator('.ex-state-error .ex-btn-primary').click()
      await page.locator('.ex-hit').first().waitFor({ state: 'visible', timeout: 20000 })
      check((await page.locator('.ex-state-error').count()) === 0, '重试后错误态消失并恢复结果')
      await shot(page, 'error-01-recovered')

      await page.locator('#ex-q').fill('__e2e_no_such_line_雪绒花商会__')
      await page.locator('.ex-submit').click()
      await page.waitForFunction(
        () => {
          const state = document.querySelector('.ex-state')
          return !!state && (state.textContent || '').includes('没有找到匹配的台词')
        },
        null,
        { timeout: 15000 },
      )
      check(true, '无结果时显示空态文案')
      await assertNoOverflow(page, '检索空态 390px', 390)
      await shot(page, 'error-06-empty')
      assertClean(info, '检索失败/空态', [/Failed to load resource/i, /503/])
    } finally {
      await context.close()
    }
  }

  /* ---- 2. 缺剧情包：搜索仍可用、目录显示不可用 ---- */
  {
    const context = await createContext(browser, { width: 390, height: 844 }, { mobile: true })
    const { page, info } = await newTestPage(context)
    try {
      const missing = async (route) => {
        await route.fulfill({
          status: 404,
          contentType: 'application/json; charset=utf-8',
          body: JSON.stringify({ message: 'story package missing' }),
        })
      }
      await page.route('**/story/manifest.json', missing)
      await page.route('**/story/*/catalog.json', missing)
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitForExplore(page)
      await page.waitForFunction(
        () => (document.body.textContent || '').includes('剧情目录暂时不可用'),
        null,
        { timeout: 15000 },
      )
      check(true, '缺剧情包时目录区显示「剧情目录暂时不可用」')
      check(
        (await page.locator('.ex-directory .ex-btn-primary').count()) > 0,
        '缺包目录区提供重新载入按钮',
      )

      const { body } = await searchExplore(page, QUERY)
      check(body && body.items.length > 0, '缺剧情包时台词检索仍可用')
      check(
        (await page.locator('.ex-hit').count()) > 0 && (await page.locator('.ex-hit-text mark').count()) > 0,
        '缺包时检索结果与高亮正常',
      )
      await assertNoOverflow(page, '缺包检索结果 390px', 390)
      await shot(page, 'error-02-missing-story')
      assertClean(info, '缺剧情包', [/Failed to load resource/i, /404/])
    } finally {
      await context.close()
    }
  }

  /* ---- 3. 阅读器 chunk 加载失败 -> App 错误遮罩 -> 重试恢复 ---- */
  {
    const context = await createContext(browser, { width: 390, height: 844 }, { mobile: true })
    const { page, info } = await newTestPage(context)
    try {
      await gotoHome(page)
      const { body } = await searchExplore(page, QUERY)
      const first = body.items[0]
      const chunkPattern = '**/StoryReader-*.js'
      const abortChunk = async (route) => {
        await route.abort('failed')
      }
      await page.route(chunkPattern, abortChunk)
      await page.locator('.ex-read-btn').first().click()
      await page.locator('.story-reader-error').waitFor({ state: 'visible', timeout: 25000 })
      const errorText = normalizeWhitespace(await page.locator('.story-reader-error').innerText())
      check(errorText.includes('阅读器载入失败'), '阅读器 chunk 失败时显示错误遮罩', errorText)
      check(
        (await page.locator('.story-reader-error .story-reader-error-btn.is-primary').count()) === 1,
        '阅读器错误遮罩提供重试按钮',
      )
      check(
        (await page.locator('.story-reader-error .story-reader-error-btn').count()) === 2,
        '阅读器错误遮罩提供关闭按钮',
      )
      await assertNoOverflow(page, '阅读器错误遮罩 390px', 390)
      await shot(page, 'error-03-reader-chunk')

      await page.unroute(chunkPattern, abortChunk)
      // 重试会整页刷新重建模块图（浏览器按 URL 缓存失败的动态 import，单纯重挂载无法恢复）
      await Promise.all([
        page.waitForNavigation({ waitUntil: 'load', timeout: 20000 }).catch(() => {}),
        page.locator('.story-reader-error .story-reader-error-btn.is-primary').click(),
      ])
      await waitForReader(page, first)
      check((await page.locator('.story-reader-error').count()) === 0, '重试后阅读器正常加载')
      await waitForLocator(page, ['已定位到指定行', `第 ${first.beat + 1} 行`])
      check(
        currentHash(page) === `#story/${first.questId}/${first.beat}/${body.release}`,
        '重试后 URL 仍为规范 story hash',
      )
      await closeReader(page)
      await waitForExplore(page)
      assertClean(info, '阅读器 chunk 失败重试', [
        /Failed to load resource/i,
        /ERR_FAILED/i,
        /net::ERR/i,
        /Failed to fetch dynamically imported module/i,
        /Importing a module script failed/i,
      ])
    } finally {
      await context.close()
    }
  }

  /* ---- 4. 缺 release / release 不一致：只开任务并提示，不误标行 ---- */
  {
    const context = await createContext(browser, { width: 390, height: 844 }, { mobile: true })
    const { page, info } = await newTestPage(context)
    try {
      await gotoHome(page)
      const { body } = await searchExplore(page, QUERY)
      const first = body.items[0]

      await page.goto(`${baseUrl}#story/${first.questId}/${first.beat}`, { waitUntil: 'load' })
      await page.locator('.sr-root').waitFor({ state: 'visible', timeout: 25000 })
      await page.waitForFunction(
        (name) => {
          const el = document.querySelector('#sr-quest-title')
          return !!el && el.textContent.trim() === name.trim()
        },
        first.questName,
        { timeout: 20000 },
      )
      await page.locator('.sr-locator').waitFor({ state: 'visible', timeout: 15000 })
      const noteMissing = normalizeWhitespace(await page.locator('.sr-locator').innerText())
      check(
        noteMissing.includes('无法准确定位指定行') && noteMissing.includes('缺少版本标识'),
        'beat 链接缺少 release 时不误标并提示缺少版本标识',
        noteMissing,
      )
      check((await page.locator('.sr-article .is-located').count()) === 0, '缺少 release 时不标出任何行')
      await shot(page, 'error-04-missing-release')
      await closeReader(page)
      await waitForExplore(page)

      await page.goto(`${baseUrl}#story/${first.questId}/${first.beat}/e2e-mismatch-release`, {
        waitUntil: 'load',
      })
      await page.locator('.sr-root').waitFor({ state: 'visible', timeout: 25000 })
      await page.waitForFunction(
        (name) => {
          const el = document.querySelector('#sr-quest-title')
          return !!el && el.textContent.trim() === name.trim()
        },
        first.questName,
        { timeout: 20000 },
      )
      await page.locator('.sr-locator').waitFor({ state: 'visible', timeout: 15000 })
      const noteMismatch = normalizeWhitespace(await page.locator('.sr-locator').innerText())
      check(
        noteMismatch.includes('无法准确定位指定行') &&
          (noteMismatch.includes('不一致') || noteMismatch.includes('版本')),
        'release 不一致时不误标并提示版本不一致',
        noteMismatch,
      )
      check(
        (await page.locator('.sr-article .is-located').count()) === 0,
        'release 不一致时不标出任何行',
      )
      await shot(page, 'error-05-release-mismatch')
      await closeReader(page)
      await waitForExplore(page)
      assertClean(info, 'release 校验异常', [])
    } finally {
      await context.close()
    }
  }
}

/* ========================================================================== */
/* 入口                                                                        */
/* ========================================================================== */

async function main() {
  const opts = parseArgs(process.argv.slice(2))
  if (opts.help) {
    printHelp()
    return
  }
  legacyAllowance = [
    /Failed to fetch data/i,
    /Failed to load resource/i,
    /Network Error/i,
    /ERR_/i,
    /AxiosError/i,
    /Request failed with status code/i,
    /Axios request failed/i,
  ]

  const playwright = loadPlaywright()
  const chromiumPath = findChromium(playwright)
  console.log(`[browser] Chromium: ${chromiumPath}`)

  let realApi = null
  let localServer = null
  let tempDir = null
  let browser = null
  let pageForFailureShot = null

  try {
    shotsDir = path.resolve(opts.shotsDir)
    fs.mkdirSync(shotsDir, { recursive: true })

    if (opts.baseUrl) {
      baseUrl = normalizeBaseUrl(opts.baseUrl)
      legacyAvailable = await probeLegacyBackend(baseUrl)
      console.log(`[target] 直接测试已有站点 ${baseUrl} · legacy backend ${legacyAvailable ? 'available' : 'unavailable'}`)
    } else {
      let upstreamBase = opts.apiUpstream ? String(opts.apiUpstream).replace(/\/+$/, '') : ''
      if (opts.realApi && !upstreamBase) {
        realApi = await startRealStoryApi(opts.indexDir)
        upstreamBase = realApi.baseUrl
      }
      if (!fs.existsSync(path.join(opts.storyDir, 'manifest.json'))) {
        throw new Error(`找不到剧情静态包：${opts.storyDir}/manifest.json（可用 --story-dir 指定）`)
      }

      let distDir
      if (opts.dist) {
        distDir = path.resolve(opts.dist)
        if (!fs.existsSync(path.join(distDir, 'index.html'))) {
          throw new Error(`--dist 目录缺少 index.html：${distDir}`)
        }
        console.log(`[dist] 复用已有构建目录 ${distDir}（不修改）`)
      } else {
        tempDir = prepareTempFrontend()
        distDir = buildTempFrontend(tempDir)
      }

      let mockIndex = null
      if (!upstreamBase) {
        const started = Date.now()
        mockIndex = buildMockStoryIndex(opts.storyDir)
        console.log(
          `[mock] 样板检索服务索引：${mockIndex.items.length} beats / ${mockIndex.questMeta.size} quests（${((Date.now() - started) / 1000).toFixed(1)}s）`,
        )
      }

      let legacyFixture = null
      if (opts.legacyMock) {
        legacyFixture = mockIndex ? makeLegacyFixture(mockIndex) : loadLegacyFixtureFromStory(opts.storyDir)
        if (!legacyFixture) console.log('[mock] 旧多语后端 fixture 不可用（仅影响 /compare 旧搜索断言）')
      }
      legacyAvailable = Boolean(legacyFixture)

      localServer = await startLocalServer({
        distDir,
        storyDir: opts.storyDir,
        upstreamBase,
        mockIndex,
        legacyFixture,
      })
      baseUrl = localServer.baseUrl
      const mode = upstreamBase ? `真实检索接口 → ${upstreamBase}` : '本地样例检索服务'
      console.log(
        `[server] ${baseUrl} · ${mode} · 静态剧情包 ${opts.storyDir} · 旧对照后端 mock ${legacyAvailable ? 'on' : 'off'}`,
      )
    }

    const parsedBase = new URL(baseUrl)
    allowedOrigins = new Set([parsedBase.origin])
    for (const extra of String(process.env.E2E_ALLOW_ORIGINS || '').split(',')) {
      const value = extra.trim()
      if (!value) continue
      try {
        allowedOrigins.add(new URL(value).origin)
      } catch {
        console.warn(`[warn] 忽略非法 E2E_ALLOW_ORIGINS 项：${value}`)
      }
    }

    browser = await playwright.chromium.launch({
      headless: true,
      executablePath: chromiumPath,
      args: ['--no-sandbox', '--disable-dev-shm-usage'],
    })
    const version = await browser.version()
    console.log(`[browser] Playwright ${playwright.chromium.name()} · Chromium ${version} · headless`)

    const runStart = Date.now()
    await runViewportSweep(browser, opts)
    await runMainFlow(browser)
    await runErrorScenarios(browser)

    check(externalRequests.length === 0, '全程无外网请求（全部外网请求已拦截中止）', externalRequests.slice(0, 5).join(' | '))

    const elapsed = ((Date.now() - runStart) / 1000).toFixed(1)
    const indexFile = path.join(shotsDir, 'INDEX.txt')
    fs.writeFileSync(
      indexFile,
      [
        `FFXIV story e2e screenshots · ${new Date().toISOString()}`,
        `target: ${baseUrl}`,
        `legacy backend: ${legacyAvailable ? 'available (local mock in local-server mode)' : 'unavailable'}`,
        ...shots,
        '',
      ].join('\n'),
      'utf8',
    )
    console.log(`\n=== PASS：${stats.pass} 项检查通过，0 项失败（${elapsed}s） ===`)
    console.log(`截图目录：${shotsDir}`)
    console.log(`截图索引：${indexFile}`)
    for (const file of shots) console.log(`  ${file}`)
  } catch (error) {
    console.error('\n=== FAIL ===')
    console.error(error?.stack || error)
    if (browser) {
      try {
        const contexts = browser.contexts()
        pageForFailureShot = contexts.map((context) => context.pages()[0]).find(Boolean) || null
        if (pageForFailureShot) {
          const failureShot = path.join(shotsDir || DEFAULT_SHOTS_DIR, 'failure.png')
          fs.mkdirSync(path.dirname(failureShot), { recursive: true })
          await pageForFailureShot.screenshot({ path: failureShot })
          console.error(`失败截图：${failureShot}`)
        }
      } catch {
        /* ignore */
      }
    }
    console.error(`已通过检查：${stats.pass}；外网请求：${externalRequests.length}`)
    if (externalRequests.length) console.error(externalRequests.slice(0, 10).join('\n'))
    process.exitCode = 1
  } finally {
    try {
      await browser?.close()
    } catch {
      /* ignore */
    }
    try {
      await localServer?.close()
    } catch {
      /* ignore */
    }
    try {
      await realApi?.stop()
    } catch {
      /* ignore */
    }
    if (tempDir && !opts.keepTemp) {
      try {
        fs.rmSync(tempDir, { recursive: true, force: true })
      } catch {
        /* ignore */
      }
    } else if (tempDir) {
      console.log(`[keep] 临时构建保留：${tempDir}`)
    }
  }
}

async function probeLegacyBackend(targetBase) {
  try {
    const response = await fetch(new URL('api/versions', targetBase), {
      signal: AbortSignal.timeout(2500),
    })
    if (!response.ok) return false
    const payload = await response.json()
    return Array.isArray(payload)
  } catch {
    return false
  }
}

main().catch((error) => {
  console.error(error?.stack || error)
  process.exitCode = 1
})
