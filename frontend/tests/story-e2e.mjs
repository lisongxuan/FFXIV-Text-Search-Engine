#!/usr/bin/env node
/**
 * FFXIV 剧情检索 / 阅读器 真实浏览器回归（Playwright + 本机 Chromium）
 *
 * 用法：
 *   node frontend/tests/story-e2e.mjs                    # 临时构建 + 本地样例服务（真实剧情包索引）
 *   node frontend/tests/story-e2e.mjs --real-api         # 自动拉起真实 apis/story_search.py + /tmp/ffxiv-v2-index
 *   node frontend/tests/story-e2e.mjs --api-upstream URL # 代理到已启动的真实 story_search 服务
 *   node frontend/tests/story-e2e.mjs --base-url URL     # 直接测已有站点（不临时构建、不启本地服务）
 *   node frontend/tests/story-e2e.mjs --real-api --round2 # 追加二轮回归（角色/收藏/设置/存储降级/键盘导航）
 *   node frontend/tests/story-e2e.mjs --real-api --round3 # 全量：基线 + 二轮 + 三轮（只看已完成范围隔离 + 65637 选项）
 *   node frontend/tests/story-e2e.mjs --real-api --round4 # 全量：基线 + 二轮 + 三轮 + 四轮（角色出场/进度管理/前置/限定/移动键盘）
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
import { runRound4 } from './story-e2e-round4.mjs'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND_DIR = path.resolve(__dirname, '..')
const REPO_ROOT = path.resolve(FRONTEND_DIR, '..')
const DEFAULT_STORY_DIR = process.env.STORY_PKG || '/tmp/ffxiv-v2-story'
const DEFAULT_SHOTS_DIR = process.env.E2E_SHOTS_DIR || '/tmp/story-e2e-shots'
const DEFAULT_INDEX_DIR = process.env.STORY_INDEX_DIR || '/tmp/ffxiv-v2-index'
const QUERY = '雪绒花商会'
const SEARCH_PATH = process.env.E2E_STORY_SEARCH_PATH || '/api/story/search'
const CHARACTERS_PATH = process.env.E2E_STORY_CHARACTERS_PATH || '/api/story/characters'
const APPEARANCES_PATH = process.env.E2E_STORY_APPEARANCES_PATH || '/api/story/appearances'

let TOTAL_SECTIONS = 3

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
    round2: false,
    round2Only: false,
    round3: false,
    round3Only: false,
    round4: false,
    round4Only: false,
    choicesDir: process.env.STORY_CHOICES_DIR || '/tmp/ffxiv-v2-choices',
    prereqsDir: process.env.STORY_PREREQUISITES_DIR || '',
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
    else if (arg === '--round2') opts.round2 = true
    else if (arg === '--round2-only') {
      opts.round2 = true
      opts.round2Only = true
    }
    else if (arg === '--round3') {
      opts.round3 = true
      opts.round2 = true
    }
    else if (arg === '--round3-only') {
      opts.round3 = true
      opts.round3Only = true
    }
    else if (arg === '--round4') {
      opts.round4 = true
      opts.round3 = true
      opts.round2 = true
    }
    else if (arg === '--round4-only') {
      opts.round4 = true
      opts.round4Only = true
    }
    else if (arg === '--choices-dir') opts.choicesDir = next()
    else if (arg === '--prereqs-dir') opts.prereqsDir = next()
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
  --round2                追加二轮回归（角色档案/关注、收藏与历史、阅读设置、存储降级、移动端键盘导航）
  --round2-only           只跑二轮回归（自动包含 --round2；用于并行开发时快速迭代，全量验收请用 --real-api --round2）
  --round3                全量验收：基线 + 二轮 + 三轮（只看已完成范围隔离、65637 原始选项）
  --round3-only           只跑三轮回归（用于 task-38~42 并行开发时快速迭代；全量验收请用 --real-api --round3）
  --round4                全量验收：基线 + 二轮 + 三轮 + 四轮（角色出场与精确跳读、进度管理批量预览/撤销、前置建议与同名分支、限定隔离、移动键盘）
  --round4-only           只跑四轮回归（第三迭代开发/定位；全量验收请用 --real-api --round4）
  --choices-dir DIR       三轮选项包目录（默认 ${process.env.STORY_CHOICES_DIR || '/tmp/ffxiv-v2-choices'}；映射到 <base>/story/choices/*）
  --prereqs-dir DIR       四轮前置包叠加目录（默认 ${process.env.STORY_PREREQUISITES_DIR || '仅 <story-dir>/prerequisites'}；映射到 <base>/story/prerequisites/*）
  --keep-temp             保留临时构建目录用于排查
  -h, --help              显示帮助

环境变量：
  E2E_PLAYWRIGHT_MODULE   Playwright 包路径（默认尝试 frontend/node_modules、/tmp/pw/node_modules 等）
  E2E_CHROMIUM_PATH       Chromium 可执行文件路径（默认查找 ~/.cache/ms-playwright）
  E2E_ALLOW_ORIGINS       额外允许的本地源（逗号分隔；默认仅允许测试源，其余外网一律拦截）
  E2E_BASE_URL / E2E_API_UPSTREAM / STORY_PKG / STORY_INDEX_DIR / E2E_SHOTS_DIR 同对应参数
  E2E_STORY_SEARCH_PATH / E2E_STORY_CHARACTERS_PATH / E2E_STORY_APPEARANCES_PATH  覆盖 /api/story/search、/api/story/characters、/api/story/appearances 路径
  STORY_CHOICES_DIR       同 --choices-dir
  STORY_PREREQUISITES_DIR 同 --prereqs-dir
  E2E_ROUND3_STAGES       调试用：仅跑三轮指定阶段（逗号分隔：api,gate,home,explore,reader,choices,storage,race,favstats,release,clear）
  E2E_ROUND4_STAGES       调试用：仅跑四轮指定阶段（逗号分隔：api,prereqs,appearances,manager,scope,mobile,reader）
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

function runMockSearch(index, url, res, restricted = null) {
  const q = (url.searchParams.get('q') || '').trim()
  const speaker = (url.searchParams.get('speaker') || '').trim()
  const chapterRaw = (url.searchParams.get('chapter') || '').trim()
  const pageValue = (url.searchParams.get('page') || '').trim()
  let page = 1
  if (pageValue) {
    if (!/^\d+$/.test(pageValue) || Number(pageValue) < 1 || Number(pageValue) > 1_000_000_000) {
      sendJson(res, 400, { message: 'page 必须是从 1 开始的整数', code: 'bad_page' })
      return
    }
    page = Number(pageValue)
  }
  if (!q && !speaker) {
    sendJson(res, 400, { message: 'q 或 speaker 至少提供一个', code: 'missing_query' })
    return
  }
  if (chapterRaw && !/^\d+$/.test(chapterRaw)) {
    sendJson(res, 400, { message: 'chapter 必须是正整数章节 ID', code: 'bad_chapter' })
    return
  }
  const chapter = chapterRaw ? Number(chapterRaw) : null
  if (chapter !== null && !index.catalog.chapters.some((item) => item.id === chapter)) {
    sendJson(res, 400, { message: `未知章节 ID: ${chapter}`, code: 'bad_chapter' })
    return
  }
  const allowedSet = restricted ? restricted.questIdSet : null
  const filtered = index.items.filter((item) => {
    if (allowedSet && !allowedSet.has(item.questId)) return false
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

function readRequestBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = []
    req.on('data', (chunk) => chunks.push(chunk))
    req.on('end', () => resolve(chunks.length ? Buffer.concat(chunks) : Buffer.alloc(0)))
    req.on('error', reject)
  })
}

function parseRestrictedRequest(rawBody, contentType, index) {
  const ct = String(contentType || '').toLowerCase()
  if (!ct.includes('application/json')) {
    return {
      error: { status: 415, message: 'Content-Type 必须为 application/json', code: 'unsupported_media_type' },
    }
  }
  if (rawBody && rawBody.length > 1024 * 1024) {
    return { error: { status: 413, message: '请求体过大', code: 'payload_too_large' } }
  }
  let body
  try {
    body = JSON.parse(String(rawBody || '').trim())
  } catch {
    return { error: { status: 400, message: '请求体不是合法 JSON', code: 'bad_body' } }
  }
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    return { error: { status: 400, message: '请求体必须是 JSON 对象', code: 'bad_body' } }
  }
  if (
    typeof body.release !== 'string' ||
    !body.release ||
    body.release.length > 128 ||
    !/^[A-Za-z0-9_-]+$/.test(body.release)
  ) {
    return { error: { status: 400, message: 'release 缺失或格式非法', code: 'bad_release' } }
  }
  if (body.release !== index.manifest.release) {
    return { error: { status: 409, message: 'release 已过期，请重新载入剧情目录', code: 'stale_release' } }
  }
  if (!Array.isArray(body.questIds)) {
    return { error: { status: 400, message: 'questIds 必须是整数数组', code: 'bad_quest_ids' } }
  }
  if (!index.__questIds) index.__questIds = new Set(index.questMeta.keys())
  const set = new Set()
  for (const value of body.questIds) {
    if (
      typeof value !== 'number' ||
      !Number.isSafeInteger(value) ||
      value <= 0 ||
      !index.__questIds.has(value)
    ) {
      return { error: { status: 400, message: 'questIds 含非法任务 ID', code: 'bad_quest_ids' } }
    }
    set.add(value)
  }
  return { release: body.release, questIds: Array.from(set).sort((a, b) => a - b), questIdSet: set }
}

async function proxyStoryApi(upstreamBase, reqUrl, method, rawBody, contentType, res) {
  try {
    const target = `${upstreamBase.replace(/\/+$/, '')}${reqUrl}`
    const headers = { accept: 'application/json' }
    if (contentType) headers['content-type'] = contentType
    const init = {
      method,
      headers,
      signal: AbortSignal.timeout(15000),
    }
    if (rawBody && rawBody.length > 0) init.body = rawBody
    const upstream = await fetch(target, init)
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

function foldCharacterName(raw) {
  return String(raw || '')
    .trim()
    .replace(/\s+/g, ' ')
    .toLowerCase()
}

function isExcludedMockCharacterName(name) {
  const trimmed = String(name || '').trim()
  if (!trimmed) return true
  const upper = trimmed.toUpperCase()
  return (
    trimmed === '旁白' ||
    upper.startsWith('SYSTEM') ||
    trimmed.includes('_NONE_VOICE') ||
    trimmed.includes('系统') ||
    upper === 'ANNOUNCE' ||
    upper === 'MYSTERYVOICE' ||
    /NARRATION$/.test(upper) ||
    /^NAME_\d/.test(upper)
  )
}

function aggregateMockCharacters(index, { chapter = null, nameFolded = '', questIdSet = null } = {}) {
  const map = new Map()
  for (const item of index.items) {
    if (questIdSet && !questIdSet.has(item.questId)) continue
    if (chapter !== null && item.chapterId !== chapter) continue
    if (item.kind !== 3 && item.kind !== 8) continue
    const speaker = typeof item.speaker === 'string' ? item.speaker.trim() : ''
    if (!speaker || isExcludedMockCharacterName(speaker)) continue
    const fold = speaker.toLowerCase()
    if (nameFolded && !fold.includes(nameFolded)) continue
    let row = map.get(fold)
    if (!row) {
      row = { fold, name: speaker, lines: 0, questIds: new Set() }
      map.set(fold, row)
    }
    row.lines += 1
    row.questIds.add(item.questId)
    if (speaker < row.name) row.name = speaker
  }
  const stats = [...map.values()].map((row) => ({
    fold: row.fold,
    name: row.name,
    lines: row.lines,
    quests: row.questIds.size,
  }))
  stats.sort(
    (a, b) =>
      b.lines - a.lines ||
      (a.name < b.name ? -1 : a.name > b.name ? 1 : 0) ||
      (a.fold < b.fold ? -1 : a.fold > b.fold ? 1 : 0),
  )
  return stats
}

function runMockCharacters(index, url, res, restricted = null) {
  const nameRaw = url.searchParams.get('name') || ''
  if (Array.from(nameRaw).length > 100) {
    sendJson(res, 400, { message: 'name 最多 100 个字符', code: 'name_too_long' })
    return
  }
  const nameFolded = foldCharacterName(nameRaw)
  const chapterRaw = (url.searchParams.get('chapter') || '').trim()
  let chapter = null
  if (chapterRaw) {
    if (!/^\d+$/.test(chapterRaw) || Number(chapterRaw) < 1) {
      sendJson(res, 400, { message: 'chapter 必须是正整数章节 ID', code: 'bad_chapter' })
      return
    }
    chapter = Number(chapterRaw)
    if (!index.catalog.chapters.some((item) => item.id === chapter)) {
      sendJson(res, 400, { message: `未知章节 ID: ${chapter}`, code: 'bad_chapter' })
      return
    }
  }
  const pageRaw = (url.searchParams.get('page') || '').trim()
  let page = 1
  if (pageRaw) {
    if (!/^\d+$/.test(pageRaw) || Number(pageRaw) < 1 || Number(pageRaw) > 1_000_000_000) {
      sendJson(res, 400, { message: 'page 必须是从 1 开始的整数', code: 'bad_page' })
      return
    }
    page = Number(pageRaw)
  }
  const questIdSet = restricted ? restricted.questIdSet : null
  let stats
  if (chapter === null && !nameFolded && !questIdSet) {
    if (!index.__allCharacters) index.__allCharacters = aggregateMockCharacters(index)
    stats = index.__allCharacters
  } else {
    stats = aggregateMockCharacters(index, { chapter, nameFolded, questIdSet })
  }
  const total = stats.length
  const offset = (page - 1) * 20
  const items = stats.slice(offset, offset + 20).map((row) => ({
    name: row.name,
    lines: row.lines,
    quests: row.quests,
  }))
  sendJson(res, 200, {
    release: index.manifest.release,
    version: index.manifest.version,
    total,
    page,
    items,
  })
}

function runMockAppearances(index, url, res, restricted = null) {
  const speakerRaw = url.searchParams.get('speaker') || ''
  const speakerTrimmed = speakerRaw.trim()
  if (!speakerTrimmed) {
    sendJson(res, 400, { message: 'speaker 必填（角色完整名）', code: 'missing_speaker' })
    return
  }
  if (Array.from(speakerRaw).length > 100) {
    sendJson(res, 400, { message: 'speaker 最多 100 个字符', code: 'speaker_too_long' })
    return
  }
  const speakerFolded = foldCharacterName(speakerTrimmed)
  if (isExcludedMockCharacterName(speakerTrimmed)) {
    sendJson(res, 200, {
      release: index.manifest.release,
      version: index.manifest.version,
      total: 0,
      page: 1,
      items: [],
    })
    return
  }
  const chapterRaw = (url.searchParams.get('chapter') || '').trim()
  let chapter = null
  if (chapterRaw) {
    if (!/^\d+$/.test(chapterRaw) || Number(chapterRaw) < 1) {
      sendJson(res, 400, { message: 'chapter 必须是正整数章节 ID', code: 'bad_chapter' })
      return
    }
    chapter = Number(chapterRaw)
    if (!index.catalog.chapters.some((item) => item.id === chapter)) {
      sendJson(res, 400, { message: `未知章节 ID: ${chapter}`, code: 'bad_chapter' })
      return
    }
  }
  const pageRaw = (url.searchParams.get('page') || '').trim()
  let page = 1
  if (pageRaw) {
    if (!/^\d+$/.test(pageRaw) || Number(pageRaw) < 1 || Number(pageRaw) > 1_000_000_000) {
      sendJson(res, 400, { message: 'page 必须是从 1 开始的整数', code: 'bad_page' })
      return
    }
    page = Number(pageRaw)
  }
  const questIdSet = restricted ? restricted.questIdSet : null
  const rows = new Map()
  for (const item of index.items) {
    if (questIdSet && !questIdSet.has(item.questId)) continue
    if (chapter !== null && item.chapterId !== chapter) continue
    if (item.kind !== 3 && item.kind !== 8) continue
    const speaker = typeof item.speaker === 'string' ? item.speaker.trim() : ''
    if (!speaker || isExcludedMockCharacterName(speaker)) continue
    if (foldCharacterName(speaker) !== speakerFolded) continue
    if (typeof item.text === 'string' && !item.text.trim()) continue
    let row = rows.get(item.questId)
    if (!row) {
      row = {
        questId: item.questId,
        questName: item.questName || '',
        chapterId: item.chapterId,
        chapterTitle: item.chapterTitle || '',
        lines: 0,
        beat: item.beat,
      }
      rows.set(item.questId, row)
    }
    row.lines += 1
    if (item.beat < row.beat) row.beat = item.beat
  }
  const all = [...rows.values()]
  const total = all.length
  const offset = (page - 1) * 20
  sendJson(res, 200, {
    release: index.manifest.release,
    version: index.manifest.version,
    total,
    page,
    items: all.slice(offset, offset + 20),
  })
}

async function startLocalServer({ distDir, storyDir, upstreamBase, mockIndex, legacyFixture, choicesDir, prereqsDir }) {
  const hasStoryDir = fs.existsSync(path.join(storyDir, 'manifest.json'))
  const server = http.createServer(async (req, res) => {
    try {
      const method = String(req.method || 'GET').toUpperCase()
      const url = new URL(req.url || '/', 'http://127.0.0.1')
      const pathname = decodeURIComponent(url.pathname)
      let rawBody = null
      if (method === 'POST' || method === 'PUT' || method === 'PATCH') {
        rawBody = await readRequestBody(req)
      }

      if (
        pathname === SEARCH_PATH ||
        pathname === CHARACTERS_PATH ||
        pathname === APPEARANCES_PATH ||
        pathname === '/api/story/health'
      ) {
        if (upstreamBase) {
          await proxyStoryApi(upstreamBase, req.url, method, rawBody, req.headers['content-type'], res)
          return
        }
        if (pathname === '/api/story/health') {
          if (method !== 'GET') {
            sendJson(res, 405, { message: '方法不允许', code: 'method_not_allowed' })
            return
          }
          if (mockIndex) {
            sendJson(res, 200, {
              ok: true,
              release: mockIndex.manifest.release,
              version: mockIndex.manifest.version,
              n_indexed: mockIndex.items.length,
            })
          } else {
            sendJson(res, 503, { message: 'no story backend configured' })
          }
          return
        }
        if (pathname === SEARCH_PATH) {
          if (method === 'POST') {
            if (!mockIndex) {
              sendJson(res, 503, { message: 'no story search backend configured' })
              return
            }
            const parsed = parseRestrictedRequest(rawBody, req.headers['content-type'], mockIndex)
            if (parsed.error) {
              sendJson(res, parsed.error.status, { message: parsed.error.message, code: parsed.error.code })
              return
            }
            runMockSearch(mockIndex, url, res, parsed)
            return
          }
          if (method !== 'GET') {
            sendJson(res, 405, { message: '方法不允许', code: 'method_not_allowed' })
            return
          }
          if (mockIndex) {
            runMockSearch(mockIndex, url, res, null)
            return
          }
          sendJson(res, 503, { message: 'no story search backend configured' })
          return
        }
        if (pathname === CHARACTERS_PATH) {
          if (method === 'POST') {
            if (!mockIndex) {
              sendJson(res, 503, { message: 'no story characters backend configured' })
              return
            }
            const parsed = parseRestrictedRequest(rawBody, req.headers['content-type'], mockIndex)
            if (parsed.error) {
              sendJson(res, parsed.error.status, { message: parsed.error.message, code: parsed.error.code })
              return
            }
            runMockCharacters(mockIndex, url, res, parsed)
            return
          }
          if (method !== 'GET') {
            sendJson(res, 405, { message: '方法不允许', code: 'method_not_allowed' })
            return
          }
          if (mockIndex) {
            runMockCharacters(mockIndex, url, res, null)
            return
          }
          sendJson(res, 503, { message: 'no story characters backend configured' })
          return
        }
        if (pathname === APPEARANCES_PATH) {
          if (method === 'POST') {
            if (!mockIndex) {
              sendJson(res, 503, { message: 'no story appearances backend configured' })
              return
            }
            const parsed = parseRestrictedRequest(rawBody, req.headers['content-type'], mockIndex)
            if (parsed.error) {
              sendJson(res, parsed.error.status, { message: parsed.error.message, code: parsed.error.code })
              return
            }
            runMockAppearances(mockIndex, url, res, parsed)
            return
          }
          if (method !== 'GET') {
            sendJson(res, 405, { message: '方法不允许', code: 'method_not_allowed' })
            return
          }
          if (mockIndex) {
            runMockAppearances(mockIndex, url, res, null)
            return
          }
          sendJson(res, 503, { message: 'no story appearances backend configured' })
          return
        }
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

      if (pathname.startsWith('/story/choices/')) {
        const rel = pathname.slice('/story/choices/'.length)
        const candidates = []
        if (choicesDir) candidates.push(safeJoin(choicesDir, rel))
        if (hasStoryDir) candidates.push(safeJoin(storyDir, pathname.slice('/story/'.length)))
        for (const file of candidates) {
          if (file && fs.existsSync(file) && fs.statSync(file).isFile()) {
            serveFile(res, file, { cache: 'no-store' })
            return
          }
        }
        res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' })
        res.end('choices not found')
        return
      }

      if (pathname.startsWith('/story/prerequisites/')) {
        const rel = pathname.slice('/story/prerequisites/'.length)
        const candidates = []
        if (prereqsDir) candidates.push(safeJoin(prereqsDir, rel))
        if (hasStoryDir) candidates.push(safeJoin(storyDir, pathname.slice('/story/'.length)))
        for (const file of candidates) {
          if (file && fs.existsSync(file) && fs.statSync(file).isFile()) {
            serveFile(res, file, { cache: 'no-store' })
            return
          }
        }
        res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' })
        res.end('prerequisites not found')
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
let storyApiIsReal = false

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
  // 先等提交检索后的自动 smooth scroll 结束：否则同一帧里再做 scrollTo(top)+scrollIntoView
  // 会被 Chromium 合并/取消，导致 scrollY 仍为 0，白块断言误报（角色入口增高后 360px 更易触发）。
  await waitForScrollSettle(page, { stableTicks: 3, interval: 60, maxRounds: 60 })
  const before = await page.evaluate(() => {
    const results = document.querySelector('.ex-results')
    if (results) {
      window.scrollTo({ top: 0, left: 0, behavior: 'instant' })
      void document.documentElement.offsetHeight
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
  // 先让 instant 回到顶部稳定两帧，再单独触发 smooth scrollIntoView，确保它真正开始滚动
  await page.evaluate(
    () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve(null)))),
  )
  await page.evaluate(() => {
    const results = document.querySelector('.ex-results')
    if (results) results.scrollIntoView({ behavior: 'smooth', block: 'start' })
  })
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => resolve(null))))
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
  const info = { pageErrors: [], consoleErrors: [], consoleErrorDetails: [], requests: [], requestLog: [] }
  page.on('pageerror', (error) => info.pageErrors.push(error?.message || String(error)))
  page.on('console', (message) => {
    if (message.type() === 'error') {
      info.consoleErrors.push(message.text())
      try {
        const location = message.location() || {}
        info.consoleErrorDetails.push({
          text: message.text(),
          url: location.url || '',
          line: location.lineNumber,
          column: location.columnNumber,
        })
      } catch {
        /* ignore */
      }
    }
  })
  page.on('request', (request) => {
    info.requests.push(request.url())
    let postData = null
    let contentType = ''
    try {
      postData = request.postData()
    } catch {
      postData = null
    }
    try {
      contentType = String((request.headers() || {})['content-type'] || '')
    } catch {
      contentType = ''
    }
    info.requestLog.push({
      url: request.url(),
      method: String(request.method() || 'GET').toUpperCase(),
      postData,
      contentType,
    })
  })
  return info
}

function assertClean(info, label, allowedConsole = []) {
  check(info.pageErrors.length === 0, `${label}：无未捕获页面异常`, info.pageErrors.join(' | '))
  const unexpected = info.consoleErrors.filter((text) => !allowedConsole.some((re) => re.test(text)))
  const details = (info.consoleErrorDetails || [])
    .filter((entry) => !allowedConsole.some((re) => re.test(entry.text)))
    .map((entry) => `${entry.text} @ ${entry.url}:${entry.line}:${entry.column}`)
    .join(' | ')
  check(unexpected.length === 0, `${label}：控制台无意外错误`, details || unexpected.join(' | '))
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
  console.log(`\n[1/${TOTAL_SECTIONS}] 响应式回归：360 / 390 / 768 / 1440 首页、搜索、阅读器、对照页`)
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
  console.log(`\n[2/${TOTAL_SECTIONS}] 主流程：搜雪绒花商会 → 点入精确行 → 分享 → 译文对照 → 进度/继续阅读 → 前进后退 → 对照`)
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
  console.log(`\n[3/${TOTAL_SECTIONS}] 异常场景：检索失败/重试/空态、缺剧情包、阅读器加载失败重试、release 校验`)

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
/* 二轮回归：辅助 + 角色档案 / 关注 / 精确筛选                                 */
/* ========================================================================== */

function isCharactersResponse(response) {
  try {
    return new URL(response.url()).pathname.endsWith(CHARACTERS_PATH)
  } catch {
    return false
  }
}

async function fetchStoryJson(relPath, params = {}) {
  const url = new URL(String(relPath || '').replace(/^\//, ''), baseUrl)
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') url.searchParams.set(key, String(value))
  }
  const response = await fetch(url.toString(), { signal: AbortSignal.timeout(20000) })
  let body = null
  try {
    body = await response.json()
  } catch {
    body = null
  }
  return { status: response.status, ok: response.ok, body, url: url.toString(), headers: response.headers }
}

async function getStoredJson(page, key) {
  return page.evaluate((storageKey) => {
    try {
      const raw = window.localStorage.getItem(storageKey)
      if (raw === null) return { exists: false, raw: null, value: null, parseError: false }
      try {
        return { exists: true, raw, value: JSON.parse(raw), parseError: false }
      } catch {
        return { exists: true, raw, value: null, parseError: true }
      }
    } catch (error) {
      return { exists: false, raw: null, value: null, parseError: false, error: String(error) }
    }
  }, key)
}

async function seedStorageBeforeLoad(context, entries) {
  await context.addInitScript((pairs) => {
    try {
      for (const [key, value] of Object.entries(pairs || {})) window.localStorage.setItem(key, value)
    } catch {
      /* storage blocked: test will still continue */
    }
  }, entries)
}

async function activeElementInfo(page) {
  return page.evaluate(() => {
    const el = document.activeElement
    if (!el) return { tag: '', cls: '', testid: '', label: '', id: '', text: '' }
    return {
      tag: el.tagName.toLowerCase(),
      cls: String(el.className || ''),
      testid: el.getAttribute('data-testid') || '',
      label: el.getAttribute('aria-label') || '',
      id: el.id || '',
      text: (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 80),
    }
  })
}

function validateCharactersPayload(body, label) {
  check(!!body && typeof body === 'object', `${label}：响应为 JSON 对象`)
  check(/^[A-Za-z0-9_-]+$/.test(String(body.release || '')), `${label}：release 格式合法`, body.release)
  check(typeof body.version === 'string' && body.version.trim().length > 0, `${label}：version 非空`, body.version)
  check(Number.isInteger(body.total) && body.total >= 0, `${label}：total 为非负整数`, body.total)
  check(Number.isInteger(body.page) && body.page >= 1, `${label}：page 为正整数`, body.page)
  check(Array.isArray(body.items) && body.items.length <= 20, `${label}：items ≤ 20`, body.items?.length)
  check(Array.isArray(body.items) && body.items.length <= body.total, `${label}：items ≤ total`)
  let validItems = true
  let sorted = true
  for (let i = 0; i < body.items.length; i += 1) {
    const item = body.items[i]
    if (
      !item ||
      typeof item.name !== 'string' ||
      !item.name.trim() ||
      !Number.isInteger(item.lines) ||
      item.lines < 0 ||
      !Number.isInteger(item.quests) ||
      item.quests < 0
    ) {
      validItems = false
    }
    if (i > 0) {
      const prev = body.items[i - 1]
      if (prev.lines < item.lines || (prev.lines === item.lines && prev.name > item.name)) sorted = false
    }
  }
  check(validItems, `${label}：items 字段合法（name/lines/quests）`)
  check(sorted, `${label}：items 按 lines DESC / name ASC 稳定排序`)
}

async function runRound2CharactersApi() {
  console.log('\n  ── 角色档案接口契约（/api/story/characters） ──')
  const all = await fetchStoryJson(CHARACTERS_PATH, { page: 1 })
  check(all.status === 200, '角色接口 GET /api/story/characters 返回 200')
  validateCharactersPayload(all.body, '全量角色列表')
  const allPage = all.body
  const page2 = await fetchStoryJson(CHARACTERS_PATH, { page: 2 })
  validateCharactersPayload(page2.body, '角色列表第 2 页')
  check(page2.body.page === 2 && page2.body.total === allPage.total, '角色分页 total 稳定且 page 回显')
  check(new Set(allPage.items.map((i) => i.name)).size === allPage.items.length, '单页角色不重复')
  const farPage = await fetchStoryJson(CHARACTERS_PATH, { page: 999 })
  check(farPage.status === 200 && farPage.body.total === allPage.total && Array.isArray(farPage.body.items) && farPage.body.items.length === 0, '角色超末页返回 200 / items=[] / total 不变')
  const byName = await fetchStoryJson(CHARACTERS_PATH, { name: '阿尔菲诺', page: 1 })
  validateCharactersPayload(byName.body, '角色名子串查询')
  check(byName.body.total === 1 && byName.body.items[0]?.name === '阿尔菲诺', 'name=阿尔菲诺 精确返回 1 位角色', JSON.stringify(byName.body))
  const none = await fetchStoryJson(CHARACTERS_PATH, { name: '不存在的人', page: 1 })
  check(none.status === 200 && none.body.total === 0 && none.body.items.length === 0, '不存在的角色返回 total=0 空列表')
  const chOnly = await fetchStoryJson(CHARACTERS_PATH, { chapter: 69, page: 1 })
  validateCharactersPayload(chOnly.body, '章节限定角色列表')
  const chAndName = await fetchStoryJson(CHARACTERS_PATH, { chapter: 69, name: '贾可', page: 1 })
  validateCharactersPayload(chAndName.body, '章节+角色名查询')
  check(chAndName.body.total === 1 && chAndName.body.items[0]?.name === '贾可', 'chapter=69&name=贾可 → total 1', JSON.stringify(chAndName.body))
  if (storyApiIsReal) {
    check(allPage.total === 3887 && allPage.items[0]?.name === '阿尔菲诺' && allPage.items[0]?.lines === 6643 && allPage.items[0]?.quests === 533, '真实数据：共 3887 位角色，首位阿尔菲诺 6643 台词/533 任务', JSON.stringify({ total: allPage.total, first: allPage.items[0] }))
    check(allPage.items.slice(0, 5).map((i) => i.name).join(',') === '阿尔菲诺,阿莉塞,雅·修特拉,乌克·拉玛特,西德', '真实数据：全量前 5 位角色顺序正确', allPage.items.slice(0, 5).map((i) => i.name).join(','))
    check(page2.body.items[0]?.name === '埃伦维尔' && page2.body.items[0]?.lines === 1055 && page2.body.items[0]?.quests === 102, '真实数据：第 2 页首位埃伦维尔 1055/102', JSON.stringify(page2.body.items[0]))
    check(byName.body.items[0]?.lines === 6643 && byName.body.items[0]?.quests === 533, '真实数据：阿尔菲诺 6643 台词/533 任务')
    check(chOnly.body.total === 19 && chOnly.body.items[0]?.name === '贾可' && chOnly.body.items[0]?.lines === 313 && chOnly.body.items[0]?.quests === 10, '真实数据：chapter=69 → total 19，首位贾可 313/10', JSON.stringify({ total: chOnly.body.total, first: chOnly.body.items[0] }))
    const single = await fetchStoryJson(CHARACTERS_PATH, { name: '阿', page: 1 })
    check(single.body.total === 171 && single.body.items[0]?.name === '阿尔菲诺' && single.body.items[1]?.name === '阿莉塞', '真实数据：单字 name=阿 → total 171，前两位阿尔菲诺/阿莉塞', JSON.stringify({ total: single.body.total, first2: single.body.items.slice(0, 2) }))
    check(allPage.items.every((i) => i.name !== '旁白' && !/^SYSTEM/i.test(i.name) && !i.name.includes('系统') && !i.name.includes('_NONE_VOICE')), '真实数据：系统/旁白/占位说话人已被过滤')
  }
  const badPage = await fetchStoryJson(CHARACTERS_PATH, { page: 0 })
  check(badPage.status === 400 && badPage.body?.code === 'bad_page' && typeof badPage.body?.message === 'string', 'page=0 返回 400 bad_page（中文 message）', JSON.stringify(badPage.body))
  const badPageText = await fetchStoryJson(CHARACTERS_PATH, { page: 'x' })
  check(badPageText.status === 400 && badPageText.body?.code === 'bad_page', 'page=x 返回 400 bad_page')
  const bigPage = await fetchStoryJson(CHARACTERS_PATH, { page: 1000000001 })
  check(bigPage.status === 400 && bigPage.body?.code === 'bad_page', 'page 越界返回 400 bad_page')
  const badChapter = await fetchStoryJson(CHARACTERS_PATH, { chapter: 'abc' })
  check(badChapter.status === 400 && badChapter.body?.code === 'bad_chapter', 'chapter=abc 返回 400 bad_chapter')
  const unknownChapter = await fetchStoryJson(CHARACTERS_PATH, { chapter: 999999 })
  check(unknownChapter.status === 400 && unknownChapter.body?.code === 'bad_chapter' && String(unknownChapter.body?.message || '').includes('999999'), '未知 chapter 返回 400 bad_chapter 中文说明')
  const longName = await fetchStoryJson(CHARACTERS_PATH, { name: '名'.repeat(101) })
  check(longName.status === 400 && longName.body?.code === 'name_too_long', 'name 超 100 字符返回 400 name_too_long')
  const emptyName = await fetchStoryJson(CHARACTERS_PATH, { name: '   ', page: 1 })
  check(emptyName.status === 200 && emptyName.body.total === allPage.total, '空/纯空白 name 视为浏览全部角色')
  const unknownParam = await fetchStoryJson(CHARACTERS_PATH, { name: '阿尔菲诺', foo: 'bar', page: 1 })
  check(unknownParam.status === 200 && unknownParam.body.total === 1, '未知查询参数被忽略')
}

async function waitCharactersSettled(page) {
  await page.locator('.char-dialog').waitFor({ state: 'visible', timeout: 15000 })
  await page.waitForFunction(
    () => {
      const dialog = document.querySelector('.char-dialog')
      if (!dialog) return false
      if (document.querySelector('.char-loading')) return false
      return !!document.querySelector('.char-list .char-row, .char-empty, .char-error')
    },
    null,
    { timeout: 25000 },
  )
  await sleep(90)
}

async function waitCharactersResponse(page, action, { timeout = 25000, settle = true, methods = ['GET', 'POST'] } = {}) {
  const wanted = Array.isArray(methods) ? methods : [methods]
  const responsePromise = page.waitForResponse(
    (response) => wanted.includes(response.request().method()) && isCharactersResponse(response),
    { timeout },
  )
  await action()
  const response = await responsePromise
  let body = null
  try {
    body = await response.json()
  } catch {
    body = null
  }
  if (settle) await waitCharactersSettled(page).catch(() => {})
  return { response, body }
}

async function readCharacterRows(page) {
  return page.evaluate(() =>
    Array.from(document.querySelectorAll('.char-dialog .char-row')).map((row) => {
      const fav = row.querySelector('.char-fav-btn')
      const main = row.querySelector('.char-row-main')
      return {
        name: row.getAttribute('data-char-name') || '',
        lines: (row.querySelector('.char-stat-lines')?.textContent || '').replace(/\s+/g, ' ').trim(),
        quests: (row.querySelector('.char-stat-quests')?.textContent || '').replace(/\s+/g, ' ').trim(),
        favPressed: fav ? fav.getAttribute('aria-pressed') : null,
        favLabel: fav ? fav.getAttribute('aria-label') : null,
        favText: (fav?.querySelector('.char-fav-text')?.textContent || '').trim(),
        mainLabel: main ? main.getAttribute('aria-label') : null,
        active: row.classList.contains('is-active'),
      }
    }),
  )
}

async function waitDialogClosed(page) {
  await page.waitForFunction(() => !document.querySelector('.char-backdrop'), null, { timeout: 8000 })
}

async function runRound2Characters(browser) {
  console.log('\n  ── 角色档案 UI：筛选、关注持久化、结果说话人追踪 ──')
  const context = await createContext(browser, { width: 1440, height: 900 })
  const { page, info } = await newTestPage(context)
  const characterRoute = `**${CHARACTERS_PATH}*`
  try {
    await gotoHome(page)
    const entry = page.locator('.ex-char-entry[data-testid="character-entry"]')
    await entry.waitFor({ state: 'visible', timeout: 8000 })
    check(normalizeWhitespace(await entry.innerText()).includes('角色档案'), 'Explore「角色」行提供「角色档案」入口')
    check((await page.locator('.char-backdrop').count()) === 0, '角色档案初始未挂载/不占用首屏')
    check((await entry.getAttribute('aria-haspopup')) === 'dialog', '角色入口声明 aria-haspopup=dialog')

    const { response: listResp, body: listBody } = await waitCharactersResponse(page, () => entry.click())
    check(listResp.status() === 200, '角色列表接口返回 200')
    const listUrl = new URL(listResp.url())
    check(
      listUrl.searchParams.get('page') === '1' && !listUrl.searchParams.has('name') && !listUrl.searchParams.has('chapter'),
      '初始角色列表请求：page=1，无 name/chapter',
      listResp.url(),
    )
    validateCharactersPayload(listBody, '角色列表响应')
    check(listBody.items.length > 0, '角色列表返回真实角色')
    check((await page.locator('.char-dialog[role="dialog"][aria-modal="true"]').count()) === 1, '角色档案以 aria-modal 对话框呈现')
    check(normalizeWhitespace(await page.locator('.char-title').innerText()) === '角色档案', '对话框标题为「角色档案」')
    check((await page.locator('body').evaluate((el) => getComputedStyle(el).overflow)) === 'hidden', '打开角色档案时锁定 body 滚动')
    const focusAfterOpen = await activeElementInfo(page)
    check(focusAfterOpen.testid === 'character-search', '打开后焦点进入角色搜索框', JSON.stringify(focusAfterOpen))
    const rows = await readCharacterRows(page)
    check(rows.length === listBody.items.length, '角色列表条数与接口 items 一致', `${rows.length} vs ${listBody.items.length}`)
    check(rows[0] && rows[0].name === listBody.items[0].name, '首位角色名与接口一致', JSON.stringify(rows[0]))
    check(
      rows[0].lines === `台词 ${listBody.items[0].lines}` && rows[0].quests === `任务 ${listBody.items[0].quests}`,
      '首位角色台词/任务数与接口一致',
      JSON.stringify(rows[0]),
    )
    check(
      normalizeWhitespace(await page.locator('.char-total').innerText()) === `共 ${listBody.total} 位角色`,
      '角色总数文案与接口 total 一致',
    )
    if (storyApiIsReal) {
      check(
        listBody.total === 3887 && listBody.items[0].name === '阿尔菲诺' && listBody.items[0].lines === 6643 && listBody.items[0].quests === 533,
        '真实数据 UI：共 3887 位角色，首位阿尔菲诺 6643 台词/533 任务',
        JSON.stringify({ total: listBody.total, first: listBody.items[0] }),
      )
    }
    const dialogText = normalizeWhitespace(await page.locator('.char-dialog').innerText())
    check(
      !dialogText.includes('雪绒花商会的仓库') &&
        (await page.locator('.char-dialog .ex-hit, .char-dialog .sr-article, .char-dialog .ex-hit-text').count()) === 0,
      '角色档案不展示台词正文/剧情文本（无未经请求剧透）',
    )
    check(
      !info.requests.some((raw) => {
        try {
          return new URL(raw).pathname.endsWith(SEARCH_PATH)
        } catch {
          return false
        }
      }),
      '仅打开角色档案不触发剧情检索请求',
    )
    await assertNoOverflow(page, '角色档案对话框 1440px', 1440)
    await shot(page, 'r2-characters-list')

    /* ---- 角色名搜索 ---- */
    const { response: searchResp, body: searchBody } = await waitCharactersResponse(page, async () => {
      await page.locator('.char-search-input').fill('阿尔菲诺')
      await page.locator('.char-search-input').press('Enter')
    })
    check(searchResp.status() === 200, '角色名搜索返回 200')
    const searchUrl = new URL(searchResp.url())
    check(
      searchUrl.searchParams.get('name') === '阿尔菲诺' && searchUrl.searchParams.get('page') === '1',
      '按名搜索请求参数 name=阿尔菲诺&page=1',
      searchResp.url(),
    )
    validateCharactersPayload(searchBody, '角色搜索响应')
    const alItem = searchBody.items.find((item) => item.name === '阿尔菲诺')
    check(!!alItem && searchBody.total === 1, '搜索阿尔菲诺返回 1 位角色')
    const alRow = page.locator('.char-row[data-char-name="阿尔菲诺"]')
    check((await alRow.count()) === 1, '搜索列表包含阿尔菲诺行')
    check(
      (await alRow.locator('.char-stat-lines').innerText()).trim() === `台词 ${alItem.lines}` &&
        (await alRow.locator('.char-stat-quests').innerText()).trim() === `任务 ${alItem.quests}`,
      '阿尔菲诺行展示接口返回的台词/任务数',
      JSON.stringify(alItem),
    )
    if (storyApiIsReal) {
      check(alItem.lines === 6643 && alItem.quests === 533, '真实数据 UI：阿尔菲诺 6643 台词/533 任务')
    }

    /* ---- 空态 + 清空 ---- */
    const { body: emptyBody } = await waitCharactersResponse(
      page,
      async () => {
        await page.locator('.char-search-input').fill('不存在的人zz')
        await page.locator('.char-search-input').press('Enter')
      },
      { settle: false },
    )
    check(emptyBody && emptyBody.total === 0 && emptyBody.items.length === 0, '不存在角色返回 total 0 / items []')
    await page.locator('.char-empty[data-testid="character-empty"]').waitFor({ state: 'visible', timeout: 12000 })
    check(normalizeWhitespace(await page.locator('.char-empty-title').innerText()) === '没有找到匹配的角色', '角色空态标题正确')
    check((await page.locator('.char-clear-query').count()) === 1, '空态提供清空角色名按钮')
    const { response: clearResp, body: clearedBody } = await waitCharactersResponse(page, () =>
      page.locator('.char-clear-query').click(),
    )
    const clearUrl = new URL(clearResp.url())
    check(clearUrl.searchParams.get('page') === '1' && !clearUrl.searchParams.has('name'), '清空角色名后重新浏览全部角色')
    check(clearedBody.total === listBody.total && (await page.locator('.char-row').count()) === clearedBody.items.length, '清空后列表恢复全部角色')
    check((await page.locator('.char-search-input').inputValue()) === '', '清空后输入框为空')
    check((await activeElementInfo(page)).testid === 'character-search', '清空后焦点回到角色搜索框')

    /* ---- 503 错误态 + 重试 ---- */
    let failOnce = true
    const failHandler = async (route) => {
      if (failOnce) {
        failOnce = false
        await route.fulfill({
          status: 503,
          contentType: 'application/json; charset=utf-8',
          body: JSON.stringify({ message: '剧情检索索引暂不可用，请稍后重试', code: 'index_unavailable' }),
        })
      } else {
        await route.continue()
      }
    }
    await context.route(characterRoute, failHandler)
    const errorRespPromise = page.waitForResponse(
      (response) => response.request().method() === 'GET' && isCharactersResponse(response),
      { timeout: 20000 },
    )
    await page.locator('.char-search-input').fill('错误探测')
    await page.locator('.char-search-input').press('Enter')
    const errorResp = await errorRespPromise
    check(errorResp.status() === 503, '模拟 503 响应送达前端')
    await page.locator('.char-error[data-testid="character-error"]').waitFor({ state: 'visible', timeout: 12000 })
    check((await page.locator('.char-error').getAttribute('role')) === 'alert', '角色错误态 role=alert')
    check(normalizeWhitespace(await page.locator('.char-error-title').innerText()) === '角色档案暂时不可用', '503 错误标题为「角色档案暂时不可用」')
    check((await page.locator('.char-retry[data-testid="character-retry"]').count()) === 1, '角色错误态提供重新载入按钮')
    await context.unroute(characterRoute, failHandler)
    const { response: retryResp, body: retryBody } = await waitCharactersResponse(page, () =>
      page.locator('.char-retry').click(),
    )
    check(retryResp.status() === 200, '重新载入返回 200')
    validateCharactersPayload(retryBody, '角色重试响应')
    check((await page.locator('.char-error').count()) === 0, '重试成功后错误态消失')

    /* ---- 关注 / 取消关注 / 持久化 ---- */
    await waitCharactersResponse(page, async () => {
      await page.locator('.char-search-input').fill('阿尔菲诺')
      await page.locator('.char-search-input').press('Enter')
    })
    const alFav = page.locator('.char-row[data-char-name="阿尔菲诺"] .char-fav-btn[data-testid="character-fav"]')
    check((await alFav.getAttribute('aria-pressed')) === 'false' && (await alFav.getAttribute('aria-label')) === '关注 阿尔菲诺' && normalizeWhitespace(await alFav.innerText()) === '关注', '初始未关注状态/文案/aria 正确')
    const requestsBeforeFav = info.requests.length
    await alFav.click()
    await sleep(200)
    const alFavAfter = page.locator('.char-row[data-char-name="阿尔菲诺"] .char-fav-btn[data-testid="character-fav"]')
    check(
      (await alFavAfter.getAttribute('aria-pressed')) === 'true' &&
        (await alFavAfter.getAttribute('aria-label')) === '取消关注 阿尔菲诺' &&
        normalizeWhitespace(await alFavAfter.innerText()) === '已关注',
      '点击后进入已关注状态（aria-pressed/文案）',
    )
    check(await page.locator('.char-dialog').isVisible(), '切换关注不关闭角色弹层')
    check((await page.locator('.char-favorites[data-testid="character-favorites"]').count()) === 1, '有关注时展示「我的关注」区')
    let favStore = await getStoredJson(page, 'ffxiv.characters.v1')
    let favList = favStore.value && Array.isArray(favStore.value.favorites) ? favStore.value.favorites : []
    check(
      favStore.value &&
        favStore.value.version === 1 &&
        favList.length === 1 &&
        favList[0].name === '阿尔菲诺' &&
        favList[0].lines === alItem.lines &&
        favList[0].quests === alItem.quests &&
        favList[0].release === searchBody.release &&
        favList[0].version === searchBody.version &&
        typeof favList[0].savedAt === 'number' &&
        favList[0].savedAt > 0,
      '关注写入 localStorage ffxiv.characters.v1 且字段完整',
      favStore.raw,
    )
    check(
      normalizeWhitespace(await page.locator('.char-fav-row[data-char-name="阿尔菲诺"] .char-fav-stats').innerText()) ===
        `台词 ${alItem.lines} · 任务 ${alItem.quests}`,
      '我的关注项展示台词/任务数',
    )
    check(info.requests.length === requestsBeforeFav, '关注切换不重新请求角色接口')

    const { body: lwBody } = await waitCharactersResponse(page, async () => {
      await page.locator('.char-search-input').fill('隆沃尔德')
      await page.locator('.char-search-input').press('Enter')
    })
    const lwRow = page.locator('.char-row[data-char-name="隆沃尔德"]')
    const lwItem = lwBody.items.find((item) => item.name === '隆沃尔德')
    check((await lwRow.count()) === 1 && !!lwItem && lwBody.total === 1, '搜索隆沃尔德返回 1 位角色')
    if (storyApiIsReal) {
      check(lwItem.lines === 30 && lwItem.quests === 4, '真实数据 UI：隆沃尔德 30 台词/4 任务', JSON.stringify(lwItem))
    }
    await lwRow.locator('.char-fav-btn').click()
    await sleep(180)
    const favNames = await page.locator('.char-fav-row').evaluateAll((els) => els.map((el) => el.getAttribute('data-char-name')))
    check(favNames.length === 2 && favNames[0] === '隆沃尔德' && favNames[1] === '阿尔菲诺', '新关注置顶（隆沃尔德、阿尔菲诺）', JSON.stringify(favNames))

    await page.locator('.char-close[data-testid="character-close"]').click()
    await waitDialogClosed(page)
    check((await activeElementInfo(page)).testid === 'character-entry', '关闭后焦点回到角色档案入口')
    check((await page.locator('body').evaluate((el) => getComputedStyle(el).overflow)) !== 'hidden', '关闭后释放 body 滚动锁')

    /* ---- 刷新后关注保留 ---- */
    await page.reload({ waitUntil: 'load' })
    await waitForExplore(page)
    await page.locator('.ex-chapters').waitFor({ state: 'visible', timeout: 25000 })
    const { response: reloadResp, body: reloadBody } = await waitCharactersResponse(page, () => entry.click())
    check(reloadResp.status() === 200 && reloadBody.total > 0, '刷新后角色档案可再次打开')
    await page.locator('.char-favorites .char-fav-row').first().waitFor({ state: 'visible', timeout: 8000 })
    const persistedNames = await page.locator('.char-favorites .char-fav-row').evaluateAll((els) => els.map((el) => el.getAttribute('data-char-name')))
    check(persistedNames.length === 2 && persistedNames[0] === '隆沃尔德' && persistedNames[1] === '阿尔菲诺', '刷新后我的关注保留（隆沃尔德、阿尔菲诺）', JSON.stringify(persistedNames))
    const requestsBeforeRemoveFav = info.requests.length
    await page.locator('.char-fav-row[data-char-name="隆沃尔德"] .char-fav-remove').click()
    await sleep(180)
    check((await page.locator('.char-fav-row').count()) === 1 && (await page.locator('.char-fav-row[data-char-name="阿尔菲诺"]').count()) === 1, '取消关注移除对应项并保留其它关注')
    check(await page.locator('.char-dialog').isVisible(), '取消关注不关闭弹层')
    const storeAfterRemove = await getStoredJson(page, 'ffxiv.characters.v1')
    check(storeAfterRemove.value?.favorites?.length === 1 && storeAfterRemove.value.favorites[0].name === '阿尔菲诺', '取消关注同步更新 localStorage')
    check(info.requests.length === requestsBeforeRemoveFav, '取消关注不重新请求角色接口')
    await page.keyboard.press('Escape')
    await waitDialogClosed(page)
    check((await activeElementInfo(page)).testid === 'character-entry', 'Esc 关闭后焦点回到入口')

    /* ---- 当前章节范围 + 点选角色精确筛选 ---- */
    await page.locator('#ex-q').fill('双剑师')
    const chapterSearchPromise = page.waitForResponse(
      (response) => response.request().method() === 'GET' && isSearchResponse(response),
      { timeout: 25000 },
    )
    await page.locator('select[name=chapter]').selectOption('69')
    const chapterSearchResp = await chapterSearchPromise
    const chapterSearchBody = await chapterSearchResp.json().catch(() => null)
    check(chapterSearchResp.status() === 200 && chapterSearchBody && chapterSearchBody.total > 0, 'q=双剑师 + chapter=69 检索成功')
    await page.waitForFunction((count) => document.querySelectorAll('.ex-hit').length === count, chapterSearchBody.items.length, { timeout: 12000 })
    const { response: chResp, body: chBody } = await waitCharactersResponse(page, () => entry.click())
    const chUrl = new URL(chResp.url())
    check(chUrl.searchParams.get('chapter') === '69' && !chUrl.searchParams.has('name') && chUrl.searchParams.get('page') === '1', '角色列表沿用当前章节范围 chapter=69', chResp.url())
    check(normalizeWhitespace(await page.locator('.char-scope').innerText()).includes('第 69 章'), '角色档案显示统计范围「第 69 章」', await page.locator('.char-scope').innerText())
    validateCharactersPayload(chBody, '章节限定角色响应')
    if (storyApiIsReal) {
      check(chBody.total === 19 && chBody.items[0]?.name === '贾可' && chBody.items[0]?.lines === 313 && chBody.items[0]?.quests === 10, '真实数据 UI：chapter=69 → total 19，首位贾可 313/10', JSON.stringify({ total: chBody.total, first: chBody.items[0] }))
    }
    const jakeRow = page.locator('.char-row[data-char-name="贾可"] .char-row-main')
    check((await jakeRow.count()) === 1, '章节角色列表包含贾可')
    const filterPromise = page.waitForResponse((response) => response.request().method() === 'GET' && isSearchResponse(response), { timeout: 25000 })
    await jakeRow.click()
    const filterResp = await filterPromise
    const filterBody = await filterResp.json().catch(() => null)
    const filterUrl = new URL(filterResp.url())
    check(
      filterUrl.searchParams.get('q') === '双剑师' &&
        filterUrl.searchParams.get('speaker') === '贾可' &&
        filterUrl.searchParams.get('chapter') === '69' &&
        filterUrl.searchParams.get('page') === '1',
      '点选角色发真实检索：保留 q/chapter，设置 speaker=贾可，page=1',
      filterResp.url(),
    )
    check(filterResp.status() === 200 && filterBody && filterBody.total > 0, '角色精确筛选返回结果')
    await waitDialogClosed(page)
    check((await activeElementInfo(page)).testid === 'character-entry', '选择角色后关闭弹层并恢复焦点到入口')
    const eq = parseHashQuery(page)
    check(eq.get('q') === '双剑师' && eq.get('speaker') === '贾可' && eq.get('chapter') === '69' && !eq.has('page'), '选择角色后 URL 写入 speaker 且保留 q/chapter/page 归一', currentHash(page))
    check((await page.locator('input[name=speaker]').inputValue()) === '贾可', '搜索表单角色输入同步为贾可')
    check((await page.locator('.ex-hit').count()) === filterBody.items.length, '结果条数与角色筛选响应一致')
    const filterSpeakers = await page.locator('.ex-hit-speaker').evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
    check(filterSpeakers.length > 0 && filterSpeakers.every((text) => text === '贾可'), '筛选后所有结果说话人均为贾可', JSON.stringify(filterSpeakers))
    check((await page.locator('.ex-hit-speaker-btn.is-active[aria-pressed="true"]').count()) > 0, '结果说话人按钮标记当前筛选 is-active/aria-pressed')
    await assertNoOverflow(page, '角色筛选结果页 1440px', 1440)
    await shot(page, 'r2-characters-filtered')

    /* ---- 结果说话人可追踪（点击说话人覆盖 speaker，保留 q） ---- */
    await page.locator('.ex-clear-form').click()
    await page.waitForFunction(() => !document.querySelector('.ex-results'), null, { timeout: 10000 }).catch(() => {})
    await searchExplore(page, '水晶')
    const speakerBtn = page.locator('.ex-hit-speaker-btn').first()
    await speakerBtn.waitFor({ state: 'visible', timeout: 10000 })
    const spName = normalizeWhitespace(await speakerBtn.innerText())
    check(spName.length > 0 && (await speakerBtn.getAttribute('aria-label')) === `只看「${spName}」的台词`, '结果卡片对白说话人可点击且 aria-label 正确', `${spName} / ${await speakerBtn.getAttribute('aria-label')}`)
    const spRespPromise = page.waitForResponse((response) => response.request().method() === 'GET' && isSearchResponse(response), { timeout: 25000 })
    await speakerBtn.click()
    const spResp = await spRespPromise
    const spBody = await spResp.json().catch(() => null)
    const spUrl = new URL(spResp.url())
    check(
      spUrl.searchParams.get('q') === '水晶' && spUrl.searchParams.get('speaker') === spName && spUrl.searchParams.get('page') === '1',
      '点击结果说话人→真实检索覆盖 speaker 并重置 page=1',
      spResp.url(),
    )
    await page.waitForFunction((count) => document.querySelectorAll('.ex-hit').length === count, spBody.items.length, { timeout: 12000 })
    const spQuery = parseHashQuery(page)
    check(spQuery.get('speaker') === spName && spQuery.get('q') === '水晶', 'URL 同步 speaker 筛选', currentHash(page))
    const spAll = await page.locator('.ex-hit-speaker').evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
    check(spAll.length > 0 && spAll.every((text) => text === spName), '说话人筛选后结果全部属于该角色')
    const activeSpeakerBtns = page.locator('.ex-hit-speaker-btn.is-active[aria-pressed="true"]')
    check((await activeSpeakerBtns.count()) > 0, '当前说话人按钮 aria-pressed=true / is-active')
    const searchRequestsBefore = info.requests.filter((raw) => {
      try {
        return new URL(raw).pathname.endsWith(SEARCH_PATH)
      } catch {
        return false
      }
    }).length
    const activeBtn = activeSpeakerBtns.first()
    if (!(await activeBtn.isDisabled().catch(() => false))) {
      await activeBtn.click({ timeout: 2500 }).catch(() => {})
    }
    await sleep(550)
    const searchRequestsAfter = info.requests.filter((raw) => {
      try {
        return new URL(raw).pathname.endsWith(SEARCH_PATH)
      } catch {
        return false
      }
    }).length
    check(
      searchRequestsAfter === searchRequestsBefore && parseHashQuery(page).get('speaker') === spName,
      '再次点击当前说话人不重复请求/不改 URL',
    )

    /* ---- 非对白/旁白不渲染可点击说话人 ---- */
    await page.locator('.ex-clear-form').click()
    await page.waitForFunction(() => !document.querySelector('.ex-results'), null, { timeout: 10000 }).catch(() => {})
    await searchExplore(page, '如何加入双剑师行会')
    check((await page.locator('.ex-hit').count()) === 1, '搜索任务标题返回 1 条（任务开始）')
    check((await page.locator('.ex-hit-speaker-btn').count()) === 0, '任务开始等非对白卡片不渲染可点击说话人')
    await page.locator('.ex-clear-form').click()
    await page.waitForFunction(() => !document.querySelector('.ex-results'), null, { timeout: 10000 }).catch(() => {})
    await searchExplore(page, QUERY)
    const narratorCount = await page.locator('.ex-hit-speaker.is-narrator').count()
    check((await page.locator('.ex-hit-speaker-btn.is-narrator').count()) === 0, '旁白说话人不渲染为可点击按钮')
    if (narratorCount > 0) {
      check((await page.locator('.ex-hit-speaker.is-narrator').first().evaluate((el) => el.tagName.toLowerCase())) === 'span', '旁白保持非按钮 span')
    }
    await shot(page, 'r2-speaker-tracking')
    assertClean(info, '角色档案与说话人追踪流程', [/Failed to load resource: the server responded with a status of 503/i])
  } finally {
    await context.close()
  }
}

/* ========================================================================== */
/* 二轮回归：阅读书架 / 存储降级 / 移动端键盘导航                              */
/* ========================================================================== */

const R2_FAVORITES_KEY = 'ffxiv.read.favorites.v1'
const R2_RECENT_KEY = 'ffxiv.read.recent.v1'
const R2_PREFS_KEY = 'ffxiv.read.prefs.v1'
const R2_PROGRESS_KEY = 'ffxiv.read.v1'
const R2_CHAR_FAVORITES_KEY = 'ffxiv.characters.v1'

async function readReaderRootState(page) {
  return page.evaluate(() => {
    const root = document.querySelector('.sr-root')
    const textEl = document.querySelector('.sr-article .sr-text')
    const cs = textEl ? getComputedStyle(textEl) : null
    const rootCs = root ? getComputedStyle(root) : null
    return {
      theme: root?.getAttribute('data-theme') || '',
      fontSize: root?.getAttribute('data-font-size') || '',
      lineHeight: root?.getAttribute('data-line-height') || '',
      className: String(root?.className || ''),
      isLight: !!root?.classList.contains('is-light-theme'),
      textFontSize: cs?.fontSize || '',
      textLineHeight: cs?.lineHeight || '',
      textColor: cs?.color || '',
      bodySizeVar: rootCs?.getPropertyValue('--sr-body-size').trim() || '',
      bodyLeadingVar: rootCs?.getPropertyValue('--sr-body-leading').trim() || '',
    }
  })
}

async function waitShelfVisible(page) {
  await page.locator('#sr-shelf[data-testid="shelf-panel"]').waitFor({ state: 'visible', timeout: 8000 })
  await sleep(90)
}

async function waitShelfClosed(page) {
  await page.waitForFunction(
    () => {
      const panel = document.querySelector('#sr-shelf')
      if (!panel) return true
      if (panel.hidden) return true
      const cs = getComputedStyle(panel)
      return cs.display === 'none' || cs.visibility === 'hidden' || panel.offsetParent === null
    },
    null,
    { timeout: 8000 },
  )
}

async function openShelf(page, { keyboard = false } = {}) {
  const toggle = page.locator('.sr-shelf-btn[data-testid="shelf-toggle"]')
  await toggle.waitFor({ state: 'visible', timeout: 10000 })
  if ((await toggle.getAttribute('aria-expanded')) !== 'true') {
    if (keyboard) {
      await toggle.focus()
      await page.keyboard.press('Enter')
    } else {
      await toggle.click()
    }
    await waitShelfVisible(page)
    await page
      .waitForFunction(() => document.activeElement && document.activeElement.id === 'sr-shelf', null, {
        timeout: 8000,
      })
      .catch(() => {})
  }
  return toggle
}

async function closeShelf(page, { keyboard = false } = {}) {
  const panel = page.locator('#sr-shelf')
  if ((await panel.count()) === 0) return
  const visible = await panel.isVisible().catch(() => false)
  if (!visible) return
  if (keyboard) await page.keyboard.press('Escape')
  else await page.locator('[data-testid="shelf-close"]').click()
  await waitShelfClosed(page)
}

async function runRound2Reading(browser) {
  console.log('\n  ── 阅读书架：收藏/近期阅读/设置刷新 ──')
  const context = await createContext(browser, { width: 1440, height: 900 })
  const { page, info } = await newTestPage(context)
  let first = null
  let release = ''
  let version = ''
  try {
    await gotoHome(page)
    const { body } = await searchExplore(page, QUERY)
    first = body.items[0]
    release = body.release
    version = body.version
    await page.locator('.ex-read-btn').first().click()
    await waitForReader(page, first)
    await waitForLocator(page, ['已定位到指定行', `第 ${first.beat + 1} 行`])

    check((await page.locator('.sr-root[data-testid="reader-root"]').count()) === 1, '阅读器根节点带 data-testid=reader-root')
    const defaults = await readReaderRootState(page)
    check(
      defaults.theme === 'ink' && defaults.fontSize === 'md' && defaults.lineHeight === 'normal' && !defaults.isLight,
      '桌面默认阅读设置 ink/md/normal',
      JSON.stringify(defaults),
    )
    check(
      defaults.textFontSize === '17px' && Math.abs(parseFloat(defaults.textLineHeight) / parseFloat(defaults.textFontSize) - 1.95) < 0.04,
      '桌面默认正文 17px / 1.95 行高',
      JSON.stringify({ font: defaults.textFontSize, line: defaults.textLineHeight }),
    )

    /* ---- 行内收藏 ---- */
    const locatedNode = page.locator(`.sr-article [data-beat-index="${first.beat}"]`).first()
    const bookmarkBtn = locatedNode.locator('.sr-bookmark-btn[data-testid="line-bookmark"]').first()
    await bookmarkBtn.waitFor({ state: 'visible', timeout: 10000 })
    check(
      (await bookmarkBtn.getAttribute('aria-label')) === '收藏本行' &&
        (await bookmarkBtn.getAttribute('aria-pressed')) === 'false',
      '定位行提供「收藏本行」且初始未收藏',
    )
    const requestsBeforeBookmark = info.requests.length
    await bookmarkBtn.click()
    await page.waitForFunction(
      (sel) => document.querySelector(sel)?.getAttribute('aria-pressed') === 'true',
      `.sr-article [data-beat-index="${first.beat}"] .sr-bookmark-btn`,
      { timeout: 8000 },
    )
    check(
      ((await bookmarkBtn.getAttribute('class')) || '').includes('is-active'),
      '点击后行内书签 aria-pressed=true 且 is-active',
    )
    check(info.requests.length === requestsBeforeBookmark, '收藏不触发网络请求')
    let favStore = await getStoredJson(page, R2_FAVORITES_KEY)
    let favItems = Array.isArray(favStore.value?.items) ? favStore.value.items : []
    check(favStore.value?.schema === 1 && favItems.length === 1, '收藏写入 ffxiv.read.favorites.v1（schema 1）', favStore.raw)
    const fav0 = favItems[0] || {}
    check(
      fav0.questId === first.questId &&
        fav0.beat === first.beat &&
        fav0.release === release &&
        fav0.version === version &&
        fav0.questName === first.questName &&
        fav0.speaker === (first.speaker || '') &&
        fav0.kind === first.kind &&
        typeof fav0.text === 'string' &&
        fav0.text.includes(QUERY) &&
        typeof fav0.createdAt === 'number' &&
        fav0.createdAt > 0,
      '收藏条目字段完整且对应当前定位行',
      JSON.stringify(fav0).slice(0, 320),
    )

    /* ---- 打开面板：收藏 / 当前行 ---- */
    const toggle = await openShelf(page)
    check((await toggle.getAttribute('aria-expanded')) === 'true', '打开书架后 toggle aria-expanded=true')
    check(
      (await page.locator('#sr-shelf').getAttribute('role')) === 'dialog' &&
        (await page.locator('#sr-shelf').getAttribute('aria-modal')) === 'true',
      '书架面板为 aria-modal 对话框',
    )
    check(normalizeWhitespace(await page.locator('#sr-shelf-title').innerText()) === '书签与阅读设置', '书架面板标题正确')
    check((await activeElementInfo(page)).id === 'sr-shelf', '打开书架后初始焦点落在面板根 #sr-shelf')
    const favItem = page.locator('[data-testid="favorite-item"]').first()
    await favItem.waitFor({ state: 'visible', timeout: 8000 })
    check((await page.locator('[data-testid="favorite-item"]').count()) === 1, '收藏列表显示 1 条')
    check(
      (await favItem.getAttribute('data-favorite-key')) === `${release}:${first.questId}:${first.beat}` &&
        (await favItem.getAttribute('data-stale')) === 'false',
      '收藏项 key 与 data-stale 正确',
      `${await favItem.getAttribute('data-favorite-key')} / ${await favItem.getAttribute('data-stale')}`,
    )
    const favItemText = normalizeWhitespace(await favItem.innerText())
    check(
      favItemText.includes(first.questName) && favItemText.includes(`第 ${first.beat + 1} 行`) && favItemText.includes(QUERY),
      '收藏项展示任务名/行号/摘录',
      favItemText,
    )
    const favJump = favItem.locator('[data-testid="favorite-jump"]')
    const favJumpLabel = (await favJump.getAttribute('aria-label')) || ''
    check(
      favJumpLabel.includes('跳转到收藏：') && favJumpLabel.includes(`第 ${first.beat + 1} 行`),
      '收藏跳转按钮 aria-label 正确',
      favJumpLabel,
    )
    const favCurrent = page.locator('[data-testid="favorite-current"]')
    await favCurrent.waitFor({ state: 'visible', timeout: 8000 })
    check(
      (await favCurrent.getAttribute('aria-pressed')) === 'true' &&
        normalizeWhitespace(await favCurrent.innerText()).includes('已收藏当前行'),
      '面板「收藏当前行」反映当前行已收藏',
    )
    const favHint = normalizeWhitespace(await page.locator('[data-testid="favorite-current-hint"]').innerText())
    check(favHint.includes(`当前行 · 第 ${first.beat + 1} 行`), '收藏当前行提示显示行号与摘录', favHint)
    await shot(page, 'r2-shelf-open')

    /* ---- 第二条收藏：置顶 / 删除 ---- */
    await closeShelf(page)
    const bookmarkBeats = await page.evaluate(() =>
      Array.from(document.querySelectorAll('.sr-article [data-beat-index]'))
        .filter((el) => el.querySelector('.sr-bookmark-btn'))
        .map((el) => el.getAttribute('data-beat-index')),
    )
    const secondBeat = bookmarkBeats.find((beat) => beat !== String(first.beat))
    check(!!secondBeat, '阅读器内存在第二个可收藏行', JSON.stringify(bookmarkBeats.slice(0, 10)))
    await page.locator(`.sr-article [data-beat-index="${secondBeat}"] .sr-bookmark-btn`).first().click()
    await page.waitForFunction(
      (sel) => document.querySelector(sel)?.getAttribute('aria-pressed') === 'true',
      `.sr-article [data-beat-index="${secondBeat}"] .sr-bookmark-btn`,
      { timeout: 8000 },
    )
    await openShelf(page)
    let favNodes = page.locator('[data-testid="favorite-item"]')
    check(
      (await favNodes.count()) === 2 && (await favNodes.first().getAttribute('data-beat')) === String(secondBeat),
      '新收藏置顶展示',
      await favNodes.first().getAttribute('data-beat'),
    )
    await page.locator(`[data-testid="favorite-item"][data-beat="${secondBeat}"] [data-testid="favorite-remove"]`).click()
    await page.waitForFunction(() => document.querySelectorAll('[data-testid="favorite-item"]').length === 1, null, {
      timeout: 8000,
    })
    favStore = await getStoredJson(page, R2_FAVORITES_KEY)
    favItems = Array.isArray(favStore.value?.items) ? favStore.value.items : []
    check(
      favItems.length === 1 && favItems[0].beat === first.beat,
      '删除收藏同步存储且保留其余收藏',
      JSON.stringify(favItems.map((item) => item.beat)),
    )

    /* ---- 收藏清空确认：Esc / 取消 / 确认 ---- */
    const clearFav = page.locator('[data-testid="favorites-clear"]')
    check((await clearFav.count()) === 1, '收藏非空时显示清空按钮')
    await clearFav.click()
    const favConfirm = page.locator('[data-testid="favorites-clear-confirm"]')
    await favConfirm.waitFor({ state: 'visible', timeout: 6000 })
    check((await favConfirm.getAttribute('role')) === 'group', '收藏清空确认区 role=group')
    check(
      normalizeWhitespace(await favConfirm.innerText()).includes('确认清空全部 1 条收藏？此操作不可恢复。'),
      '收藏清空确认文案含数量与不可恢复提示',
      normalizeWhitespace(await favConfirm.innerText()),
    )
    check((await activeElementInfo(page)).testid === 'favorites-clear-cancel', '清空确认出现时焦点移到取消')
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => !document.querySelector('[data-testid="favorites-clear-confirm"]'), null, {
      timeout: 6000,
    })
    check(
      (await page.locator('#sr-shelf').isVisible()) && (await page.locator('[data-testid="favorite-item"]').count()) === 1,
      'Esc 仅取消清空确认，不关闭面板/不清空收藏',
    )
    check((await activeElementInfo(page)).testid === 'favorites-clear', '取消确认后焦点回到清空按钮')
    await clearFav.click()
    await favConfirm.waitFor({ state: 'visible', timeout: 6000 })
    await page.locator('[data-testid="favorites-clear-cancel"]').click()
    await page.waitForFunction(() => !document.querySelector('[data-testid="favorites-clear-confirm"]'), null, {
      timeout: 6000,
    })
    check((await page.locator('[data-testid="favorite-item"]').count()) === 1, '点击取消后收藏保留')
    await clearFav.click()
    await favConfirm.waitFor({ state: 'visible', timeout: 6000 })
    await page.locator('[data-testid="favorites-clear-confirm-btn"]').click()
    await page.waitForFunction(() => document.querySelectorAll('[data-testid="favorite-item"]').length === 0, null, {
      timeout: 8000,
    })
    check((await page.locator('[data-testid="favorites-empty"]').count()) === 1, '确认清空后显示收藏空态')
    favStore = await getStoredJson(page, R2_FAVORITES_KEY)
    check(
      favStore.value?.schema === 1 && Array.isArray(favStore.value.items) && favStore.value.items.length === 0,
      '确认清空同步写入 localStorage',
    )

    /* ---- 重新收藏 + 阅读设置 ---- */
    await closeShelf(page)
    await page.locator(`.sr-article [data-beat-index="${first.beat}"] .sr-bookmark-btn`).first().click()
    await page.waitForFunction(
      (sel) => document.querySelector(sel)?.getAttribute('aria-pressed') === 'true',
      `.sr-article [data-beat-index="${first.beat}"] .sr-bookmark-btn`,
      { timeout: 8000 },
    )
    await openShelf(page)
    check(
      normalizeWhitespace(await page.locator('[data-testid="favorite-item"]').first().innerText()).includes(first.questName),
      '收藏可再次添加并展示',
    )
    const requestsBeforePrefs = info.requests.length
    await page.locator('[data-testid="font-xl"]').click()
    await page.locator('[data-testid="lineheight-relaxed"]').click()
    await page.locator('[data-testid="theme-paper"]').click()
    await sleep(200)
    const changed = await readReaderRootState(page)
    check(
      changed.fontSize === 'xl' && changed.lineHeight === 'relaxed' && changed.theme === 'paper' && changed.isLight,
      '设置按钮切换字号/行距/主题生效',
      JSON.stringify(changed),
    )
    check(
      changed.className.includes('theme-paper') &&
        changed.className.includes('font-xl') &&
        changed.className.includes('lh-relaxed'),
      '阅读根节点同步 theme/font/lh class',
      changed.className,
    )
    check(
      changed.textFontSize === '21px' &&
        Math.abs(parseFloat(changed.textLineHeight) / parseFloat(changed.textFontSize) - 2.2) < 0.04,
      'xl/relaxed 桌面正文 21px / 2.2',
      JSON.stringify({ font: changed.textFontSize, line: changed.textLineHeight }),
    )
    check(changed.textColor !== defaults.textColor, '暖纸主题正文颜色与墨夜不同', `${defaults.textColor} -> ${changed.textColor}`)
    const pressed = await page.evaluate(() => ({
      font: document.querySelector('[data-testid="font-xl"]')?.getAttribute('aria-pressed'),
      lh: document.querySelector('[data-testid="lineheight-relaxed"]')?.getAttribute('aria-pressed'),
      theme: document.querySelector('[data-testid="theme-paper"]')?.getAttribute('aria-pressed'),
    }))
    check(
      pressed.font === 'true' && pressed.lh === 'true' && pressed.theme === 'true',
      '设置按钮 aria-pressed=true',
      JSON.stringify(pressed),
    )
    check(info.requests.length === requestsBeforePrefs, '切换阅读设置不触发网络请求')
    const prefsStore = await getStoredJson(page, R2_PREFS_KEY)
    check(
      prefsStore.value?.schema === 1 &&
        prefsStore.value.fontSize === 'xl' &&
        prefsStore.value.lineHeight === 'relaxed' &&
        prefsStore.value.theme === 'paper',
      '阅读设置写入 ffxiv.read.prefs.v1',
      prefsStore.raw,
    )
    await shot(page, 'r2-shelf-settings')

    /* ---- 刷新后：设置 / 收藏 / 近期 / 进度 ---- */
    await closeShelf(page)
    await page.reload({ waitUntil: 'load' })
    await waitForReader(page, first)
    await waitForLocator(page, ['已定位到指定行', `第 ${first.beat + 1} 行`])
    const reloaded = await readReaderRootState(page)
    check(
      reloaded.fontSize === 'xl' && reloaded.lineHeight === 'relaxed' && reloaded.theme === 'paper' && reloaded.isLight,
      '刷新后字号/行距/主题恢复',
      JSON.stringify(reloaded),
    )
    check(
      reloaded.textFontSize === '21px' &&
        Math.abs(parseFloat(reloaded.textLineHeight) / parseFloat(reloaded.textFontSize) - 2.2) < 0.04,
      '刷新后实际正文样式仍为 xl/relaxed',
      JSON.stringify({ font: reloaded.textFontSize, line: reloaded.textLineHeight }),
    )
    const progressAfter = await readProgress(page)
    check(
      !!progressAfter && progressAfter.questId === first.questId && progressAfter.release === release && Number.isInteger(progressAfter.beat),
      '刷新后既有进度 ffxiv.read.v1 保留',
      JSON.stringify(progressAfter),
    )
    await page.waitForFunction(
      (qid) => {
        try {
          const rec = JSON.parse(localStorage.getItem('ffxiv.read.recent.v1') || 'null')
          const item = Array.isArray(rec?.items) ? rec.items.find((entry) => entry.questId === qid) : null
          return !!item && Number.isInteger(item.beat) && typeof item.release === 'string'
        } catch {
          return false
        }
      },
      first.questId,
      { timeout: 8000 },
    )
    const recentStore0 = await getStoredJson(page, R2_RECENT_KEY)
    const recent0 = Array.isArray(recentStore0.value?.items) ? recentStore0.value.items : []
    const currentRecent = recent0.find((item) => item.questId === first.questId)
    check(
      recentStore0.value?.schema === 1 &&
        !!currentRecent &&
        currentRecent.release === release &&
        currentRecent.name === first.questName &&
        Number.isInteger(currentRecent.beat),
      '打开任务写入 ffxiv.read.recent.v1（含 beat/release/name）',
      recentStore0.raw,
    )
    await openShelf(page)
    await page.locator('[data-testid="favorite-item"]').first().waitFor({ state: 'visible', timeout: 8000 })
    check(
      (await page.locator('[data-testid="favorite-item"]').count()) === 1 &&
        (await page.locator('[data-testid="favorite-item"]').first().getAttribute('data-beat')) === String(first.beat),
      '刷新后收藏恢复',
    )
    const recentItem = page.locator(`[data-testid="recent-item"][data-quest-id="${first.questId}"]`).first()
    await recentItem.waitFor({ state: 'visible', timeout: 8000 })
    check(
      (await recentItem.getAttribute('data-release')) === release && (await recentItem.getAttribute('data-stale')) === 'false',
      '近期阅读项 release/data-stale 正确',
    )
    const recentText = normalizeWhitespace(await recentItem.innerText())
    check(recentText.includes(first.questName), '近期阅读项显示任务名', recentText)
    check(
      ((await recentItem.locator('[data-testid="recent-jump"]').getAttribute('aria-label')) || '').includes('继续阅读：'),
      '近期阅读跳转 aria-label 正确',
    )

    /* ---- 近期阅读跳转 / 清空确认 / 不写回 / 单条删除 ---- */
    const recentBeat = Number(await recentItem.getAttribute('data-beat'))
    check(Number.isInteger(recentBeat), '近期阅读项记录整数 beat', await recentItem.getAttribute('data-beat'))
    await recentItem.locator('[data-testid="recent-jump"]').click()
    await waitShelfClosed(page)
    await waitForLocator(page, ['已定位到指定行', `第 ${recentBeat + 1} 行`])
    check((await page.locator('.sr-article .is-located').count()) > 0, '近期阅读跳回并定位记录行')

    await openShelf(page)
    const recentClear = page.locator('[data-testid="recent-clear"]')
    await recentClear.waitFor({ state: 'visible', timeout: 6000 })
    await recentClear.click()
    const recentConfirm = page.locator('[data-testid="recent-clear-confirm"]')
    await recentConfirm.waitFor({ state: 'visible', timeout: 6000 })
    const recentCount = await page.locator('[data-testid="recent-item"]').count()
    check(recentCount >= 1, '近期阅读列表存在记录')
    check(
      normalizeWhitespace(await recentConfirm.innerText()).includes(
        `确认清空全部 ${recentCount} 条近期阅读记录？此操作不可恢复。`,
      ),
      '近期阅读清空确认文案含数量与不可恢复提示',
      normalizeWhitespace(await recentConfirm.innerText()),
    )
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => !document.querySelector('[data-testid="recent-clear-confirm"]'), null, {
      timeout: 6000,
    })
    check(
      (await page.locator('#sr-shelf').isVisible()) && (await page.locator('[data-testid="recent-item"]').count()) === recentCount,
      'Esc 取消近期阅读清空确认，面板与历史保留',
    )
    await recentClear.click()
    await recentConfirm.waitFor({ state: 'visible', timeout: 6000 })
    await page.locator('[data-testid="recent-clear-confirm-btn"]').click()
    await page.waitForFunction(() => document.querySelectorAll('[data-testid="recent-item"]').length === 0, null, {
      timeout: 8000,
    })
    check((await page.locator('[data-testid="recent-empty"]').count()) === 1, '确认清空后显示近期阅读空态')
    const recentAfterClear = await getStoredJson(page, R2_RECENT_KEY)
    check(
      recentAfterClear.value?.schema === 1 && Array.isArray(recentAfterClear.value.items) && recentAfterClear.value.items.length === 0,
      '近期阅读清空同步存储',
    )
    await closeShelf(page)
    await sleep(700)
    const recentAfterWait = await getStoredJson(page, R2_RECENT_KEY)
    check(
      Array.isArray(recentAfterWait.value?.items) && recentAfterWait.value.items.length === 0,
      '清空当前阅读任务后停留期间不被进度保存写回',
    )

    const secondQuestId = 65638
    await page.goto(`${baseUrl}#story/${secondQuestId}`, { waitUntil: 'load' })
    await page.locator('.sr-root').waitFor({ state: 'visible', timeout: 25000 })
    await page.waitForFunction(
      (qid) => {
        try {
          const rec = JSON.parse(localStorage.getItem('ffxiv.read.recent.v1') || 'null')
          return Array.isArray(rec?.items) && rec.items.some((item) => item.questId === qid)
        } catch {
          return false
        }
      },
      secondQuestId,
      { timeout: 10000 },
    )
    await openShelf(page)
    const secondRecent = page.locator(`[data-testid="recent-item"][data-quest-id="${secondQuestId}"]`).first()
    await secondRecent.waitFor({ state: 'visible', timeout: 8000 })
    check((await page.locator('[data-testid="recent-item"]').count()) === 1, '切换新任务后近期阅读重新记录')
    await secondRecent.locator('[data-testid="recent-remove"]').click()
    await page.waitForFunction(() => document.querySelectorAll('[data-testid="recent-item"]').length === 0, null, {
      timeout: 6000,
    })
    check((await page.locator('[data-testid="recent-empty"]').count()) === 1, '删除单条近期阅读后显示空态')
    const recentAfterDelete = await getStoredJson(page, R2_RECENT_KEY)
    check(
      recentAfterDelete.value?.schema === 1 && Array.isArray(recentAfterDelete.value.items) && recentAfterDelete.value.items.length === 0,
      '删除近期阅读同步存储',
    )
    await closeShelf(page)
    assertClean(info, '阅读书架流程')
  } finally {
    await context.close()
  }

  /* ---- 旧 release 收藏/历史：不误定位 ---- */
  {
    const mismatchContext = await createContext(browser, { width: 1440, height: 900 })
    const staleRelease = 'e2e-old-release'
    const staleFavorite = {
      questId: first.questId,
      beat: first.beat,
      release: staleRelease,
      version: '0.0.0',
      questName: first.questName,
      speaker: first.speaker || '',
      kind: first.kind,
      text: first.text || '旧版本收藏',
      createdAt: 1700000000000,
    }
    const staleRecent = {
      questId: 65638,
      beat: 0,
      release: staleRelease,
      version: '0.0.0',
      name: '悄然声息的双剑师',
      updatedAt: 1700000000000,
    }
    await seedStorageBeforeLoad(mismatchContext, {
      [R2_FAVORITES_KEY]: JSON.stringify({ schema: 1, items: [staleFavorite] }),
      [R2_RECENT_KEY]: JSON.stringify({ schema: 1, items: [staleRecent] }),
    })
    const { page: mpage, info: minfo } = await newTestPage(mismatchContext)
    try {
      await mpage.goto(`${baseUrl}#story/${first.questId}/${first.beat}/${encodeURIComponent(release)}`, {
        waitUntil: 'load',
      })
      await waitForReader(mpage, first)
      await waitForLocator(mpage, ['已定位到指定行', `第 ${first.beat + 1} 行`])
      await openShelf(mpage)
      const mFav = mpage.locator('[data-testid="favorite-item"]').first()
      await mFav.waitFor({ state: 'visible', timeout: 8000 })
      check(
        (await mFav.getAttribute('data-stale')) === 'true' && normalizeWhitespace(await mFav.innerText()).includes('旧版本'),
        '旧 release 收藏项标记 data-stale=true 与「旧版本」徽标',
      )
      const mRecent = mpage.locator('[data-testid="recent-item"][data-quest-id="65638"]').first()
      await mRecent.waitFor({ state: 'visible', timeout: 8000 })
      check(
        (await mRecent.getAttribute('data-stale')) === 'true' &&
          normalizeWhitespace(await mRecent.innerText()).includes('旧版本'),
        '旧 release 近期阅读项标记 data-stale=true 与「旧版本」徽标',
      )
      await mFav.locator('[data-testid="favorite-jump"]').click()
      await waitShelfClosed(mpage)
      await waitForLocator(mpage, ['无法准确定位指定行'])
      const staleLocText = normalizeWhitespace(await mpage.locator('.sr-locator').innerText())
      check(
        staleLocText.includes('不一致') || staleLocText.includes('版本'),
        '旧版本收藏跳转提示版本不一致',
        staleLocText,
      )
      check((await mpage.locator('.sr-article .is-located').count()) === 0, '旧版本收藏不按旧 beat 误标任何行')
      await shot(mpage, 'r2-stale-favorite')
      assertClean(minfo, '旧版本收藏/历史保护')
    } finally {
      await mismatchContext.close()
    }
  }
}

async function openReadingDirect(page, questId, beat, release) {
  await page.goto(`${baseUrl}#story/${questId}/${beat}/${encodeURIComponent(release)}`, { waitUntil: 'load' })
  await page.locator('.sr-root').waitFor({ state: 'visible', timeout: 25000 })
  await page.waitForFunction(
    () => {
      const el = document.querySelector('#sr-quest-title')
      return !!el && (el.textContent || '').trim().length > 0
    },
    null,
    { timeout: 20000 },
  )
}

async function runRound2Storage(browser) {
  console.log('\n  ── 损坏 / 旧版本机存储降级 ──')
  const manifestResp = await fetchStoryJson('story/manifest.json')
  check(manifestResp.status === 200 && typeof manifestResp.body?.release === 'string', '读取当前剧情包 manifest 成功')
  const release = manifestResp.body.release
  const version = manifestResp.body.version
  const sampleQuestId = 65637
  const sampleBeat = 4
  const sampleName = '如何加入双剑师行会'

  /* ---- A. 全部根损坏：回退默认 + 提示 + 新写入恢复合法 schema ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [R2_FAVORITES_KEY]: '{broken',
      [R2_RECENT_KEY]: JSON.stringify({ schema: 99, items: [{ questId: 1 }] }),
      [R2_PREFS_KEY]: '{broken',
      [R2_PROGRESS_KEY]: 'not-json',
      [R2_CHAR_FAVORITES_KEY]: '{broken',
    })
    const { page, info } = await newTestPage(context)
    try {
      await gotoHome(page)
      check((await page.locator('.ex-continue').count()) === 0, '损坏 ffxiv.read.v1 时继续阅读卡不显示且首页正常')
      const entry = page.locator('.ex-char-entry[data-testid="character-entry"]')
      await entry.waitFor({ state: 'visible', timeout: 8000 })
      const { response: chResp } = await waitCharactersResponse(page, () => entry.click())
      check(chResp.status() === 200 && (await page.locator('.char-dialog').isVisible()), '损坏关注存储时角色档案仍可打开')
      check((await page.locator('[data-testid="character-favorites"]').count()) === 0, '损坏关注存储降级为空关注')
      await page.keyboard.press('Escape')
      await waitDialogClosed(page)

      const { body } = await searchExplore(page, QUERY)
      const first = body.items[0]
      await page.locator('.ex-read-btn').first().click()
      await waitForReader(page, first)
      await waitForLocator(page, ['已定位到指定行', `第 ${first.beat + 1} 行`])
      const state = await readReaderRootState(page)
      check(
        state.theme === 'ink' && state.fontSize === 'md' && state.lineHeight === 'normal' && state.textFontSize === '17px',
        '损坏设置回退默认 ink/md/normal（桌面 17px）',
        JSON.stringify(state),
      )
      await openShelf(page)
      const warning = page.locator('[data-testid="shelf-storage-warning"]')
      await warning.waitFor({ state: 'visible', timeout: 8000 })
      const warningText = normalizeWhitespace(await warning.innerText())
      check(
        warningText.includes('本机阅读数据异常') &&
          warningText.includes('忽略损坏内容') &&
          warningText.includes('恢复默认值'),
        '全量损坏时提示检测到本机阅读数据异常并恢复默认',
        warningText,
      )
      check((await page.locator('[data-testid="favorites-empty"]').count()) === 1, '损坏收藏降级为空态')
      await page.locator('[data-testid="shelf-storage-warning-dismiss"]').click()
      await page.waitForFunction(() => !document.querySelector('[data-testid="shelf-storage-warning"]'), null, {
        timeout: 5000,
      })
      await page.locator('[data-testid="font-lg"]').click()
      await page.locator('[data-testid="theme-sage"]').click()
      await closeShelf(page)
      await page.locator(`.sr-article [data-beat-index="${first.beat}"] .sr-bookmark-btn`).first().click()
      await page.waitForFunction(
        (sel) => document.querySelector(sel)?.getAttribute('aria-pressed') === 'true',
        `.sr-article [data-beat-index="${first.beat}"] .sr-bookmark-btn`,
        { timeout: 8000 },
      )
      const prefs = await getStoredJson(page, R2_PREFS_KEY)
      const favs = await getStoredJson(page, R2_FAVORITES_KEY)
      check(
        prefs.value?.schema === 1 &&
          prefs.value.fontSize === 'lg' &&
          prefs.value.theme === 'sage' &&
          favs.value?.schema === 1 &&
          Array.isArray(favs.value.items) &&
          favs.value.items.length === 1,
        '损坏存储后新写入恢复为合法 schema',
        `${prefs.raw} | ${favs.raw}`,
      )
      await closeReader(page)
      await waitForExplore(page)
      assertClean(info, '全部根损坏降级')
    } finally {
      await context.close()
    }
  }

  /* ---- B. 旧/部分异常条目：保留合法项，忽略损坏项 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    const validFav = {
      questId: sampleQuestId,
      beat: sampleBeat,
      release,
      version,
      questName: sampleName,
      speaker: '隆沃尔德',
      kind: 3,
      text: '这里是雪绒花商会的仓库，\n非工作人员，禁止入内……',
      createdAt: 1700000000000,
    }
    const validRecent = {
      questId: sampleQuestId,
      beat: sampleBeat,
      release,
      version,
      name: sampleName,
      updatedAt: 1700000000000,
    }
    await seedStorageBeforeLoad(context, {
      [R2_FAVORITES_KEY]: JSON.stringify({ schema: 1, items: [validFav, { questId: 'bad' }, { name: 'x' }] }),
      [R2_RECENT_KEY]: JSON.stringify({ schema: 1, items: [validRecent, null, { questId: 'x' }] }),
      [R2_PREFS_KEY]: JSON.stringify({ schema: 1, fontSize: 'huge', lineHeight: 'normal', theme: 'neon' }),
    })
    const { page, info } = await newTestPage(context)
    try {
      await openReadingDirect(page, sampleQuestId, sampleBeat, release)
      const state = await readReaderRootState(page)
      check(
        state.fontSize === 'md' && state.lineHeight === 'normal' && state.theme === 'ink',
        '旧/非法设置字段逐项回退默认',
        JSON.stringify(state),
      )
      await openShelf(page)
      const warning = page.locator('[data-testid="shelf-storage-warning"]')
      await warning.waitFor({ state: 'visible', timeout: 8000 })
      const warningText = normalizeWhitespace(await warning.innerText())
      check(warningText.includes('部分本机阅读数据异常') && warningText.includes('忽略损坏条目'), '部分异常时提示忽略损坏条目', warningText)
      const favItems = page.locator('[data-testid="favorite-item"]')
      check((await favItems.count()) === 1 && (await favItems.first().getAttribute('data-beat')) === String(sampleBeat), '合法收藏保留且损坏条目被忽略')
      const recentItems = page.locator('[data-testid="recent-item"]')
      await recentItems.first().waitFor({ state: 'visible', timeout: 8000 })
      check((await recentItems.count()) >= 1, '合法近期阅读保留且损坏条目被忽略')
      await page.locator('[data-testid="favorites-clear"]').waitFor({ state: 'visible', timeout: 6000 })
      await closeShelf(page)
      assertClean(info, '部分存储异常降级')
    } finally {
      await context.close()
    }
  }
}

async function runRound2MobileKeyboard(browser) {
  console.log('\n  ── 移动端（390px）键盘导航与触控 ──')
  const context = await createContext(browser, { width: 390, height: 844 }, { mobile: true })
  const { page, info } = await newTestPage(context)
  const focusStaysIn = async (selector, times, shift = false) => {
    for (let i = 0; i < times; i += 1) {
      await page.keyboard.press(shift ? 'Shift+Tab' : 'Tab')
      const inside = await page.evaluate((sel) => {
        const root = document.querySelector(sel)
        return !!root && root.contains(document.activeElement)
      }, selector)
      if (!inside) return false
    }
    return true
  }
  try {
    await gotoHome(page)
    await assertNoOverflow(page, '二轮移动首页', 390)
    await page.locator('#ex-q').focus()
    await page.locator('#ex-q').fill('水晶')
    const searchRespPromise = page.waitForResponse(
      (response) => response.request().method() === 'GET' && isSearchResponse(response),
      { timeout: 25000 },
    )
    await page.keyboard.press('Enter')
    const searchResp = await searchRespPromise
    const searchBody = await searchResp.json().catch(() => null)
    check(searchResp.status() === 200 && searchBody && searchBody.items.length > 0, '键盘 Enter 提交移动端搜索')
    await page.waitForFunction((count) => document.querySelectorAll('.ex-hit').length === count, searchBody.items.length, {
      timeout: 12000,
    })

    const speakerBtn = page.locator('.ex-hit-speaker-btn').first()
    await speakerBtn.waitFor({ state: 'visible', timeout: 8000 })
    const spName = normalizeWhitespace(await speakerBtn.innerText())
    await speakerBtn.focus()
    const spRespPromise = page.waitForResponse(
      (response) => response.request().method() === 'GET' && isSearchResponse(response),
      { timeout: 25000 },
    )
    await page.keyboard.press('Enter')
    const spResp = await spRespPromise
    const spBody = await spResp.json().catch(() => null)
    check(
      new URL(spResp.url()).searchParams.get('speaker') === spName && parseHashQuery(page).get('speaker') === spName,
      '键盘 Enter 激活结果说话人精确筛选',
      `${new URL(spResp.url()).searchParams.get('speaker')} / ${currentHash(page)}`,
    )
    await page.waitForFunction((count) => document.querySelectorAll('.ex-hit').length === count, spBody.items.length, {
      timeout: 12000,
    })

    /* ---- 角色弹层键盘 ---- */
    await page.locator('.ex-clear-form').click()
    await page.waitForFunction(() => !document.querySelector('.ex-results'), null, { timeout: 10000 }).catch(() => {})
    const entry = page.locator('.ex-char-entry[data-testid="character-entry"]')
    await entry.waitFor({ state: 'visible', timeout: 8000 })
    await entry.focus()
    await page.keyboard.press('Enter')
    await page.locator('.char-dialog').waitFor({ state: 'visible', timeout: 10000 })
    await waitCharactersSettled(page)
    check((await activeElementInfo(page)).testid === 'character-search', '键盘打开角色档案后焦点进入搜索框')
    await assertNoOverflow(page, '移动角色档案', 390)
    await shot(page, 'r2-mobile-characters')
    const charSizes = await page.evaluate(() => {
      const box = (sel) => {
        const el = document.querySelector(sel)
        if (!el) return null
        const rect = el.getBoundingClientRect()
        return { w: Math.round(rect.width), h: Math.round(rect.height), font: getComputedStyle(el).fontSize }
      }
      return {
        close: box('.char-close'),
        search: box('.char-search-input'),
        rowMain: box('.char-row-main'),
        fav: box('.char-fav-btn'),
      }
    })
    check(
      charSizes.close &&
        charSizes.close.h >= 44 &&
        charSizes.rowMain &&
        charSizes.rowMain.h >= 44 &&
        charSizes.fav &&
        charSizes.fav.h >= 44,
      '移动角色档案关闭/行/关注触控目标 ≥44px',
      JSON.stringify(charSizes),
    )
    check(parseFloat(charSizes.search.font) >= 16, '移动角色搜索输入 ≥16px 防缩放', JSON.stringify(charSizes))
    check(await focusStaysIn('.char-dialog', 18, false), '角色弹层 Tab 焦点循环留在弹层内')
    check(await focusStaysIn('.char-dialog', 8, true), '角色弹层 Shift+Tab 焦点循环留在弹层内')
    await page.keyboard.press('Escape')
    await waitDialogClosed(page)
    check((await activeElementInfo(page)).testid === 'character-entry', 'Esc 关闭角色弹层后焦点回入口')

    await page.keyboard.press('Enter')
    await page.locator('.char-dialog').waitFor({ state: 'visible', timeout: 10000 })
    await waitCharactersSettled(page)
    const nameRespPromise = page.waitForResponse(
      (response) => response.request().method() === 'GET' && isCharactersResponse(response),
      { timeout: 20000 },
    )
    await page.locator('.char-search-input').fill('阿尔菲诺')
    await page.keyboard.press('Enter')
    await nameRespPromise
    await waitCharactersSettled(page)
    const favBtn = page.locator('.char-row[data-char-name="阿尔菲诺"] .char-fav-btn')
    await favBtn.waitFor({ state: 'visible', timeout: 8000 })
    await favBtn.focus()
    await page.keyboard.press('Space')
    await page.waitForFunction(
      () => document.querySelector('.char-row[data-char-name="阿尔菲诺"] .char-fav-btn')?.getAttribute('aria-pressed') === 'true',
      null,
      { timeout: 6000 },
    )
    check(true, '键盘 Space 切换角色关注')
    const rowMain = page.locator('.char-row[data-char-name="阿尔菲诺"] .char-row-main')
    await rowMain.focus()
    const filterRespPromise = page.waitForResponse(
      (response) => response.request().method() === 'GET' && isSearchResponse(response),
      { timeout: 25000 },
    )
    await page.keyboard.press('Enter')
    const filterResp = await filterRespPromise
    const filterBody = await filterResp.json().catch(() => null)
    check(new URL(filterResp.url()).searchParams.get('speaker') === '阿尔菲诺', '键盘 Enter 选择角色触发精确筛选')
    await waitDialogClosed(page)
    await page.waitForFunction((count) => document.querySelectorAll('.ex-hit').length === count, filterBody.items.length, {
      timeout: 12000,
    })
    await assertNoOverflow(page, '移动角色筛选结果', 390)

    /* ---- 阅读器书架：默认字号 / 键盘 / Esc 层级 ---- */
    const firstMobile = filterBody.items[0]
    await page.locator('.ex-read-btn').first().click()
    await waitForReader(page, firstMobile)
    const mobileDefault = await readReaderRootState(page)
    check(
      mobileDefault.theme === 'ink' && mobileDefault.fontSize === 'md' && mobileDefault.lineHeight === 'normal',
      '移动端默认阅读设置 ink/md/normal',
      JSON.stringify(mobileDefault),
    )
    check(
      mobileDefault.textFontSize === '16px' &&
        Math.abs(parseFloat(mobileDefault.textLineHeight) / parseFloat(mobileDefault.textFontSize) - 1.9) < 0.05,
      '移动端默认正文 16px / 1.9',
      JSON.stringify({ font: mobileDefault.textFontSize, line: mobileDefault.textLineHeight }),
    )
    const shelfToggle = page.locator('.sr-shelf-btn[data-testid="shelf-toggle"]')
    const toggleBox = await shelfToggle.evaluate((el) => {
      const rect = el.getBoundingClientRect()
      return { w: Math.round(rect.width), h: Math.round(rect.height) }
    })
    check(toggleBox.w >= 44 && toggleBox.h >= 44, '移动端书架按钮触控目标 ≥44px', JSON.stringify(toggleBox))
    await shelfToggle.focus()
    await page.keyboard.press('Enter')
    await waitShelfVisible(page)
    check((await activeElementInfo(page)).id === 'sr-shelf', '键盘打开书架后焦点落在面板根')
    check(await focusStaysIn('#sr-shelf', 20, false), '书架面板 Tab 焦点循环留在面板内')
    check(await focusStaysIn('#sr-shelf', 8, true), '书架面板 Shift+Tab 焦点循环留在面板内')
    await assertNoOverflow(page, '移动书架面板', 390)
    await shot(page, 'r2-mobile-shelf')

    const beforeTheme = await readReaderRootState(page)
    await page.locator('[data-testid="theme-paper"]').focus()
    await page.keyboard.press('Enter')
    await page.locator('[data-testid="font-lg"]').focus()
    await page.keyboard.press('Enter')
    await page.locator('[data-testid="lineheight-relaxed"]').focus()
    await page.keyboard.press('Enter')
    await sleep(180)
    const afterSettings = await readReaderRootState(page)
    check(
      afterSettings.theme === 'paper' &&
        afterSettings.isLight &&
        afterSettings.fontSize === 'lg' &&
        afterSettings.lineHeight === 'relaxed',
      '键盘 Enter 切换主题/字号/行距生效',
      JSON.stringify(afterSettings),
    )
    check(
      afterSettings.textFontSize === '18px' &&
        Math.abs(parseFloat(afterSettings.textLineHeight) / parseFloat(afterSettings.textFontSize) - 2.15) < 0.05 &&
        parseFloat(afterSettings.textFontSize) >= 16,
      '移动端 font-lg/relaxed 正文 18px / 2.15（≥16px）',
      JSON.stringify({ font: afterSettings.textFontSize, line: afterSettings.textLineHeight }),
    )
    check(afterSettings.textColor !== beforeTheme.textColor, '移动端浅色主题正文颜色与墨夜不同', `${beforeTheme.textColor} -> ${afterSettings.textColor}`)
    const settingSizes = await page.evaluate(() =>
      ['font-lg', 'lineheight-relaxed', 'theme-paper', 'prefs-reset'].map((id) => {
        const el = document.querySelector(`[data-testid="${id}"]`)
        if (!el) return null
        const rect = el.getBoundingClientRect()
        return { id, w: Math.round(rect.width), h: Math.round(rect.height) }
      }),
    )
    check(
      settingSizes.every((size) => size && size.h >= 40 && size.w >= 40),
      '移动端设置按钮触控目标 ≥40px',
      JSON.stringify(settingSizes),
    )

    const favCurrent = page.locator('[data-testid="favorite-current"]')
    check((await favCurrent.count()) === 1, '移动书架提供「收藏当前行」')
    await favCurrent.focus()
    await page.keyboard.press('Enter')
    await page.waitForFunction(
      () => document.querySelectorAll('[data-testid="favorite-item"]').length >= 1,
      null,
      { timeout: 6000 },
    )
    const mobileFavStore = await getStoredJson(page, R2_FAVORITES_KEY)
    check(
      mobileFavStore.value?.schema === 1 &&
        Array.isArray(mobileFavStore.value.items) &&
        mobileFavStore.value.items.length >= 1,
      '移动端键盘收藏当前行写入存储',
      mobileFavStore.raw,
    )
    const panelSizes = await page.evaluate(() => {
      const box = (sel) => {
        const el = document.querySelector(sel)
        if (!el) return null
        const rect = el.getBoundingClientRect()
        return { w: Math.round(rect.width), h: Math.round(rect.height) }
      }
      return {
        close: box('[data-testid="shelf-close"]'),
        remove: box('[data-testid="favorite-remove"]'),
        clear: box('[data-testid="favorites-clear"]'),
      }
    })
    check(
      panelSizes.close &&
        panelSizes.close.h >= 44 &&
        panelSizes.remove &&
        panelSizes.remove.h >= 44 &&
        panelSizes.clear &&
        panelSizes.clear.h >= 40,
      '移动书架关闭/删除/清空触控目标满足尺寸',
      JSON.stringify(panelSizes),
    )
    const clearFavMobile = page.locator('[data-testid="favorites-clear"]')
    await clearFavMobile.focus()
    await page.keyboard.press('Enter')
    await page.locator('[data-testid="favorites-clear-confirm"]').waitFor({ state: 'visible', timeout: 6000 })
    check((await activeElementInfo(page)).testid === 'favorites-clear-cancel', '移动端清空确认出现时焦点移到取消')
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => !document.querySelector('[data-testid="favorites-clear-confirm"]'), null, {
      timeout: 6000,
    })
    check(
      (await page.locator('#sr-shelf').isVisible()) &&
        (await page.locator('[data-testid="favorite-item"]').count()) >= 1,
      'Esc 层级：先取消清空确认，面板与收藏仍保留',
    )
    check((await activeElementInfo(page)).testid === 'favorites-clear', '取消确认后焦点回清空按钮')
    await page.keyboard.press('Escape')
    await waitShelfClosed(page)
    check((await activeElementInfo(page)).testid === 'shelf-toggle', 'Esc 关闭面板后焦点回书架按钮')
    check(await page.locator('.sr-root').isVisible(), '关闭面板不关闭阅读器')
    await page.keyboard.press('Escape')
    await waitReaderGone(page)
    check((await page.locator('.sr-root').count()) === 0, '面板关闭后 Esc 再关闭阅读器')
    await waitForExplore(page)
    await assertNoOverflow(page, '移动返回探索页', 390)
    // 本用例进入 66047（有 kind2 但无导出的选项包）；阅读器按需请求 choices/66047.json 预期 404，
    // 属静默降级（无选项/无 UI 错误），仅放行该资源 404 日志。
    assertClean(info, '移动端键盘导航', [/Failed to load resource: the server responded with a status of 404 \(Not Found\)/])
  } finally {
    await context.close()
  }
}

async function runRound2(browser) {
  console.log(`\n[4/${TOTAL_SECTIONS}] 二轮回归：角色档案/关注、收藏与历史、阅读设置、存储降级、移动端键盘导航`)
  await runRound2CharactersApi()
  await runRound2Characters(browser)
  await runRound2Reading(browser)
  await runRound2Storage(browser)
  await runRound2MobileKeyboard(browser)
}

/* ========================================================================== */
/* 三轮回归：只看已完成范围隔离 + 65637 原始选项                                */
/* ========================================================================== */

const R3_PROGRESS_KEY = 'ffxiv.progress.v1'
const R3_QUEST = 65637
const R3_INCOMPLETE_QUEST = 65638
const R3_RELEASE_RE = /^[A-Za-z0-9_-]+$/
const R3_SWITCH_RELEASE = 'e2e-release-b'
const R3_SWITCH_VERSION = '2026.99.01.0000.0000'
const R3_SWITCH_MANIFEST = { schema: 1, release: R3_SWITCH_RELEASE, version: R3_SWITCH_VERSION }

function r3FulfillJson(route, body, status = 200) {
  return route.fulfill({
    status,
    contentType: 'application/json; charset=utf-8',
    body: JSON.stringify(body),
  })
}

function round3StageEnabled(name) {
  const raw = String(process.env.E2E_ROUND3_STAGES || '').trim()
  if (!raw) return true
  return raw
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean)
    .includes(name)
}

function progressStorageValue(enabled, byRelease) {
  return JSON.stringify({ version: 1, enabled: enabled === true, byRelease: byRelease || {} })
}

async function seedProgress(context, { enabled = true, byRelease = {} } = {}) {
  await seedStorageBeforeLoad(context, {
    [R3_PROGRESS_KEY]: progressStorageValue(enabled, byRelease),
  })
}

async function loadRound3Fixture() {
  const manifestResp = await fetchStoryJson('story/manifest.json')
  if (
    manifestResp.status !== 200 ||
    !manifestResp.body ||
    !R3_RELEASE_RE.test(String(manifestResp.body.release || ''))
  ) {
    throw new Error(`无法读取 story manifest: ${manifestResp.status}`)
  }
  const release = manifestResp.body.release
  const version = manifestResp.body.version
  const catalogResp = await fetchStoryJson(`story/${release}/catalog.json`)
  const questById = new Map()
  const chapterById = new Map()
  for (const chapter of catalogResp.body?.chapters || []) {
    chapterById.set(chapter.id, chapter)
    for (const quest of chapter.quests || []) {
      questById.set(quest.id, {
        ...quest,
        chapterId: chapter.id,
        chapterTitle: chapter.title || '',
      })
    }
  }
  const completedQuest = questById.get(R3_QUEST) || {
    id: R3_QUEST,
    name: '如何加入双剑师行会',
    chapterId: 69,
    chapterTitle: '双剑师任务',
  }
  const incompleteQuest = questById.get(R3_INCOMPLETE_QUEST) || {
    id: R3_INCOMPLETE_QUEST,
    name: '悄然声息的双剑师',
    chapterId: 69,
    chapterTitle: '双剑师任务',
  }
  const incompleteResp = await fetchStoryJson(`story/${release}/quests/${R3_INCOMPLETE_QUEST}.json`)
  return {
    release,
    version,
    catalog: catalogResp.body,
    questById,
    chapterById,
    completedQuest,
    incompleteQuest,
    incompleteBeats: Array.isArray(incompleteResp.body?.beats) ? incompleteResp.body.beats : [],
  }
}

async function postStoryJson(pathname, params, body, options = {}) {
  const url = new URL(String(pathname || '').replace(/^\//, ''), baseUrl)
  for (const [key, value] of Object.entries(params || {})) {
    if (value !== undefined && value !== null && value !== '') url.searchParams.set(key, String(value))
  }
  const headers = { accept: 'application/json' }
  if (options.contentType !== null) headers['content-type'] = options.contentType || 'application/json'
  if (options.headers && typeof options.headers === 'object') Object.assign(headers, options.headers)
  const raw = options.rawBody !== undefined ? options.rawBody : JSON.stringify(body)
  const response = await fetch(url.toString(), {
    method: options.method || 'POST',
    headers,
    ...(raw !== undefined ? { body: raw } : {}),
    signal: AbortSignal.timeout(20000),
  })
  let json = null
  try {
    json = await response.json()
  } catch {
    json = null
  }
  return { status: response.status, ok: response.ok, body: json, headers: response.headers, url: url.toString() }
}

function requestPathOf(raw) {
  try {
    return new URL(raw).pathname
  } catch {
    return ''
  }
}

function requestQueryOf(record) {
  try {
    return new URL(record.url).searchParams
  } catch {
    return new URLSearchParams()
  }
}

function round3Requests(info, pathname, method = null) {
  return info.requestLog.filter(
    (entry) => requestPathOf(entry.url) === pathname && (!method || entry.method === method),
  )
}

function parsePostBody(record) {
  try {
    return JSON.parse(record.postData || 'null')
  } catch {
    return null
  }
}

async function waitExploreReady(page, timeout = 25000) {
  await page.locator('.ex').waitFor({ state: 'visible', timeout: 20000 })
  await page.waitForFunction(
    () => {
      const dir = document.querySelector('.ex-directory')
      if (!dir) return false
      if (document.querySelector('.ex-dir-skeleton')) return false
      if (dir.querySelector('.ex-state-loading')) return false
      return !!(
        dir.querySelector('.ex-chapters') ||
        dir.querySelector('[data-testid="directory-progress-empty"]') ||
        dir.querySelector('.ex-state-error') ||
        dir.querySelector('.ex-state-empty')
      )
    },
    null,
    { timeout },
  )
  await sleep(120)
}

async function waitScopeResultsSettled(page, timeout = 20000) {
  await page.waitForFunction(
    () => {
      const results = document.querySelector('.ex-results')
      if (!results) return true
      if (document.querySelector('.ex-skeleton-list')) return false
      if (document.querySelector('.ex-loading')) return false
      return !!(
        document.querySelector('.ex-hit') ||
        document.querySelector('.ex-state-error') ||
        document.querySelector('.ex-state-empty') ||
        document.querySelector('.ex-progress-empty')
      )
    },
    null,
    { timeout },
  )
  await sleep(90)
}

async function searchInScope(page, query) {
  await page.locator('#ex-q').fill(query)
  const responsePromise = page.waitForResponse(
    (response) => response.request().method() === 'POST' && isSearchResponse(response),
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
  await waitScopeResultsSettled(page)
  return { response, body }
}

async function waitStoryGate(page, reason = null) {
  await page.locator('[data-testid="story-progress-gate"]').waitFor({ state: 'visible', timeout: 20000 })
  if (reason) {
    await page.waitForFunction(
      (expected) =>
        document.querySelector('[data-testid="story-progress-gate"]')?.getAttribute('data-reason') === expected,
      reason,
      { timeout: 20000 },
    )
  }
  await sleep(60)
}

async function runRound3ProgressApi(fixture) {
  console.log('\n  ── POST 限定模式接口契约（search / characters，禁止回退全库） ──')
  const { release, version, questById } = fixture
  const both = [R3_QUEST, R3_INCOMPLETE_QUEST]
  const searchPost = (params, questIds) => postStoryJson(SEARCH_PATH, params, { release, questIds })
  const charsPost = (params, questIds) => postStoryJson(CHARACTERS_PATH, params, { release, questIds })
  const checkSearchEnvelope = (response, label, expect = {}) => {
    check(
      response.status === 200 &&
        response.body &&
        R3_RELEASE_RE.test(String(response.body.release || '')) &&
        response.body.version === version,
      `${label}：200 且 release/version 匹配`,
      JSON.stringify({ status: response.status, release: response.body?.release, version: response.body?.version }),
    )
    check(
      Array.isArray(response.body.items) &&
        response.body.items.length <= 20 &&
        Number.isInteger(response.body.total) &&
        (expect.total === undefined || response.body.total === expect.total) &&
        (expect.page === undefined || response.body.page === expect.page),
      `${label}：total/page/items 包络正确`,
      JSON.stringify({ total: response.body?.total, page: response.body?.page, items: response.body?.items?.length }),
    )
  }
  const checkCharsEnvelope = (response, label, expect = {}) => {
    check(
      response.status === 200 &&
        response.body &&
        R3_RELEASE_RE.test(String(response.body.release || '')) &&
        response.body.version === version,
      `${label}：200 且 release/version 匹配`,
      JSON.stringify({ status: response.status, release: response.body?.release }),
    )
    check(
      Array.isArray(response.body.items) &&
        response.body.items.every(
          (item) =>
            item &&
            typeof item.name === 'string' &&
            Number.isInteger(item.lines) &&
            item.lines >= 0 &&
            Number.isInteger(item.quests) &&
            item.quests >= 0,
        ) &&
        (expect.total === undefined || response.body.total === expect.total) &&
        (expect.page === undefined || response.body.page === expect.page),
      `${label}：characters 包络正确`,
      JSON.stringify({ total: response.body?.total, page: response.body?.page, items: response.body?.items?.length }),
    )
  }

  /* ---- 正常限定查询 + 真实数值 ---- */
  const sDual = await searchPost({ q: '双剑师', page: 1 }, [R3_QUEST])
  checkSearchEnvelope(sDual, 'POST search q=双剑师 [65637]', { page: 1 })
  check(
    sDual.body.items.length > 0 && sDual.body.items.every((item) => item.questId === R3_QUEST),
    'POST search 结果仅含 questIds 内任务',
    JSON.stringify([...new Set(sDual.body.items.map((item) => item.questId))]),
  )
  const sSnow = await searchPost({ q: '雪绒花商会', page: 1 }, [R3_QUEST])
  checkSearchEnvelope(sSnow, 'POST search q=雪绒花商会 [65637]')
  check(sSnow.body.items.every((item) => item.questId === R3_QUEST), 'POST search 雪绒花商会仅 65637')
  const sCrystal = await searchPost({ q: '水晶', page: 1 }, [R3_QUEST])
  check(
    sCrystal.status === 200 && sCrystal.body.total === 0 && sCrystal.body.items.length === 0,
    'POST search q=水晶 [65637] 返回 200 / total=0（未回退全库 3307）',
    JSON.stringify(sCrystal.body),
  )
  const sSpeaker = await searchPost({ speaker: '隆沃尔德', page: 1 }, [R3_QUEST])
  checkSearchEnvelope(sSpeaker, 'POST search speaker=隆沃尔德 [65637]')
  check(
    sSpeaker.body.items.length > 0 &&
      sSpeaker.body.items.every((item) => item.questId === R3_QUEST && item.speaker === '隆沃尔德'),
    'POST search speaker 限定保留且仅 65637',
  )
  const sChapter = await searchPost({ q: '双剑师', chapter: 69, page: 1 }, [R3_QUEST])
  checkSearchEnvelope(sChapter, 'POST search q=双剑师&chapter=69 [65637]')
  const sMissing = await searchPost({ chapter: 69, page: 1 }, [R3_QUEST])
  check(
    sMissing.status === 400 && sMissing.body?.code === 'missing_query' && typeof sMissing.body?.message === 'string',
    'POST search 仅 chapter/无 q/speaker → 400 missing_query',
    JSON.stringify(sMissing.body),
  )
  const sEmptyPage = await searchPost({ q: '水晶', page: 2 }, [R3_QUEST])
  check(
    sEmptyPage.status === 200 &&
      sEmptyPage.body.total === 0 &&
      sEmptyPage.body.page === 2 &&
      Array.isArray(sEmptyPage.body.items) &&
      sEmptyPage.body.items.length === 0,
    'POST search 限定空结果保留 page/total',
  )
  const sEmptySet = await searchPost({ q: '水晶', page: 7 }, [])
  check(
    sEmptySet.status === 200 &&
      sEmptySet.body.total === 0 &&
      sEmptySet.body.page === 7 &&
      sEmptySet.body.items.length === 0,
    'POST search questIds=[] → 200 total=0/page 回显/items=[]',
    JSON.stringify(sEmptySet.body),
  )
  if (storyApiIsReal) {
    check(sDual.body.total === 10 && sDual.body.items.length === 10, '真实数据：POST q=双剑师 [65637] → total 10', JSON.stringify({ total: sDual.body.total }))
    check(sSnow.body.total === 4, '真实数据：POST q=雪绒花商会 [65637] → total 4', JSON.stringify({ total: sSnow.body.total }))
    check(sSpeaker.body.total === 20 && sSpeaker.body.items.length === 20, '真实数据：POST speaker=隆沃尔德 [65637] → total 20', JSON.stringify({ total: sSpeaker.body.total, items: sSpeaker.body.items.length }))
    check(sChapter.body.total === 10, '真实数据：POST q=双剑师&chapter=69 [65637] → total 10', JSON.stringify({ total: sChapter.body.total }))
  }
  const sDualBoth = await searchPost({ q: '双剑师', page: 1 }, both)
  checkSearchEnvelope(sDualBoth, 'POST search q=双剑师 [65637,65638]')
  check(
    sDualBoth.body.items.every((item) => both.includes(item.questId)),
    'POST search [65637,65638] 结果仅含指定任务',
  )
  const sDualBothP2 = await searchPost({ q: '双剑师', page: 2 }, both)
  checkSearchEnvelope(sDualBothP2, 'POST search q=双剑师 [65637,65638] 第 2 页', { page: 2 })
  const sDup = await searchPost({ q: '双剑师', page: 1 }, [R3_QUEST, R3_INCOMPLETE_QUEST, R3_INCOMPLETE_QUEST])
  check(sDup.status === 200 && sDup.body.total === sDualBoth.body.total, 'POST search 重复 questIds 去重后结果一致')
  const sOrder = await searchPost({ q: '双剑师', page: 1 }, [R3_INCOMPLETE_QUEST, R3_QUEST])
  check(sOrder.status === 200 && sOrder.body.total === sDualBoth.body.total, 'POST search questIds 顺序无关')
  if (storyApiIsReal) {
    check(sDualBoth.body.total === 26 && sDualBoth.body.items.length === 20, '真实数据：POST [65637,65638] q=双剑师 → total 26 / page1 20', JSON.stringify({ total: sDualBoth.body.total, items: sDualBoth.body.items.length }))
    check(sDualBothP2.body.total === 26 && sDualBothP2.body.items.length === 6, '真实数据：POST [65637,65638] q=双剑师 page2 → 6 条', JSON.stringify({ total: sDualBothP2.body.total, items: sDualBothP2.body.items.length }))
  }
  const sJia = await searchPost({ speaker: '贾可', page: 1 }, both)
  checkSearchEnvelope(sJia, 'POST search speaker=贾可 [65637,65638]')
  check(sJia.body.items.every((item) => both.includes(item.questId) && item.speaker === '贾可'), 'POST search speaker=贾可 仅限定任务')
  if (storyApiIsReal) {
    check(sJia.body.total === 20 && sJia.body.items.length === 20, '真实数据：POST speaker=贾可 [65637,65638] → total 20', JSON.stringify({ total: sJia.body.total }))
  }

  const cOne = await charsPost({ page: 1 }, [R3_QUEST])
  checkCharsEnvelope(cOne, 'POST characters [65637]', { page: 1 })
  check(cOne.body.items.every((item) => item.name !== '阿尔菲诺'), 'POST characters [65637] 不含未完成范围角色')
  const cOneP2 = await charsPost({ page: 2 }, [R3_QUEST])
  checkCharsEnvelope(cOneP2, 'POST characters [65637] 第 2 页', { page: 2 })
  check(cOneP2.body.items.length === 0 && cOneP2.body.total === cOne.body.total, 'POST characters 超末页 items=[] / total 不变')
  const cOneJia = await charsPost({ name: '贾可' }, [R3_QUEST])
  check(cOneJia.status === 200 && cOneJia.body.total === 0 && cOneJia.body.items.length === 0, 'POST characters [65637] name=贾可 → total 0')
  const cOneLw = await charsPost({ name: '隆沃尔德' }, [R3_QUEST])
  check(cOneLw.status === 200 && cOneLw.body.total === 1 && cOneLw.body.items[0]?.name === '隆沃尔德', 'POST characters [65637] name=隆沃尔德 → total 1')
  if (storyApiIsReal) {
    check(cOne.body.total === 1 && cOne.body.items[0]?.name === '隆沃尔德' && cOne.body.items[0]?.lines === 20 && cOne.body.items[0]?.quests === 1, '真实数据：characters [65637] → [{隆沃尔德,20,1}]', JSON.stringify(cOne.body))
    check(cOneLw.body.items[0]?.lines === 20 && cOneLw.body.items[0]?.quests === 1, '真实数据：characters [65637] 隆沃尔德 20/1')
  }
  const cBoth = await charsPost({ page: 1 }, both)
  checkCharsEnvelope(cBoth, 'POST characters [65637,65638]')
  const cBothJia = await charsPost({ name: '贾可' }, both)
  const cBothLw = await charsPost({ name: '隆沃尔德' }, both)
  const cBothAl = await charsPost({ name: '阿尔菲诺' }, both)
  check(cBothAl.status === 200 && cBothAl.body.total === 0, 'POST characters [65637,65638] name=阿尔菲诺 → 0')
  const cEmpty = await charsPost({ page: 7, name: '阿' }, [])
  check(
    cEmpty.status === 200 && cEmpty.body.total === 0 && cEmpty.body.page === 7 && cEmpty.body.items.length === 0,
    'POST characters questIds=[] → 200 total=0/page 回显/items=[]',
    JSON.stringify(cEmpty.body),
  )
  if (storyApiIsReal) {
    check(cBoth.body.total === 2 && cBoth.body.items[0]?.name === '隆沃尔德' && cBoth.body.items[0]?.lines === 23 && cBoth.body.items[0]?.quests === 2 && cBoth.body.items[1]?.name === '贾可' && cBoth.body.items[1]?.lines === 20 && cBoth.body.items[1]?.quests === 1, '真实数据：characters [65637,65638] → 隆沃尔德 23/2、贾可 20/1', JSON.stringify(cBoth.body))
    check(cBothJia.body.total === 1 && cBothJia.body.items[0]?.lines === 20 && cBothJia.body.items[0]?.quests === 1, '真实数据：characters [65637,65638] 贾可 20/1')
    check(cBothLw.body.total === 1 && cBothLw.body.items[0]?.lines === 23 && cBothLw.body.items[0]?.quests === 2, '真实数据：characters [65637,65638] 隆沃尔德 23/2')
  }

  /* ---- 全量 questIds 与 GET 等价（防过滤丢数据/回退差异） ---- */
  const allIds = Array.from(questById.keys())
  if (allIds.length > 0) {
    const getSearch = await fetchStoryJson(SEARCH_PATH, { q: '水晶', page: 1 })
    const postSearch = await searchPost({ q: '水晶', page: 1 }, allIds)
    check(
      postSearch.status === 200 &&
        getSearch.status === 200 &&
        postSearch.body.total === getSearch.body.total &&
        JSON.stringify(postSearch.body.items) === JSON.stringify(getSearch.body.items),
      'POST 全量 questIds 与 GET 结果一致（search q=水晶）',
      JSON.stringify({ get: getSearch.body?.total, post: postSearch.body?.total, ids: allIds.length }),
    )
    const getChars = await fetchStoryJson(CHARACTERS_PATH, { page: 1 })
    const postChars = await charsPost({ page: 1 }, allIds)
    check(
      postChars.status === 200 &&
        getChars.status === 200 &&
        postChars.body.total === getChars.body.total &&
        JSON.stringify(postChars.body.items) === JSON.stringify(getChars.body.items),
      'POST 全量 questIds 与 GET 结果一致（characters 第 1 页）',
      JSON.stringify({ get: getChars.body?.total, post: postChars.body?.total }),
    )
  }

  /* ---- 校验/错误矩阵：任何错误都不回退全库 ---- */
  const expectError = async (label, pathname, params, body, expectedStatus, expectedCode, options = {}) => {
    const response = await postStoryJson(pathname, params, body, options)
    check(
      response.status === expectedStatus &&
        response.body &&
        response.body.code === expectedCode &&
        typeof response.body.message === 'string' &&
        response.body.message.length > 0,
      `${label} → ${expectedStatus} ${expectedCode}（message 非空）`,
      JSON.stringify({ status: response.status, body: response.body }),
    )
    return response
  }
  await expectError('search stale release（空数组）', SEARCH_PATH, { q: '水晶' }, { release: 'old-release-e2e', questIds: [] }, 409, 'stale_release')
  await expectError('search stale release（含 IDs）', SEARCH_PATH, { q: '水晶' }, { release: 'old-release-e2e', questIds: [R3_QUEST] }, 409, 'stale_release')
  await expectError('characters stale release', CHARACTERS_PATH, { page: 1 }, { release: 'old-release-e2e', questIds: [R3_QUEST] }, 409, 'stale_release')
  await expectError('search 未知 ID 999999', SEARCH_PATH, { q: '水晶' }, { release, questIds: [999999] }, 400, 'bad_quest_ids')
  await expectError('search 未知 ID 1', SEARCH_PATH, { q: '水晶' }, { release, questIds: [1] }, 400, 'bad_quest_ids')
  await expectError('search bool ID', SEARCH_PATH, { q: '水晶' }, { release, questIds: [true] }, 400, 'bad_quest_ids')
  await expectError('search float ID', SEARCH_PATH, { q: '水晶' }, { release, questIds: [65637.5] }, 400, 'bad_quest_ids')
  await expectError('search string ID', SEARCH_PATH, { q: '水晶' }, { release, questIds: ['65637'] }, 400, 'bad_quest_ids')
  await expectError('search zero ID', SEARCH_PATH, { q: '水晶' }, { release, questIds: [0] }, 400, 'bad_quest_ids')
  await expectError('search negative ID', SEARCH_PATH, { q: '水晶' }, { release, questIds: [-65637] }, 400, 'bad_quest_ids')
  await expectError('search unsafe int ID', SEARCH_PATH, { q: '水晶' }, { release, questIds: [9007199254740992] }, 400, 'bad_quest_ids')
  await expectError('search questIds 非数组', SEARCH_PATH, { q: '水晶' }, { release, questIds: {} }, 400, 'bad_quest_ids')
  await expectError('search 缺 questIds', SEARCH_PATH, { q: '水晶' }, { release }, 400, 'bad_quest_ids')
  await expectError('characters 未知 ID', CHARACTERS_PATH, { page: 1 }, { release, questIds: [999999] }, 400, 'bad_quest_ids')
  await expectError('search release 缺失', SEARCH_PATH, { q: '水晶' }, { questIds: [] }, 400, 'bad_release')
  await expectError('search release 非字符串', SEARCH_PATH, { q: '水晶' }, { release: 123, questIds: [] }, 400, 'bad_release')
  await expectError('search release 空串', SEARCH_PATH, { q: '水晶' }, { release: '', questIds: [] }, 400, 'bad_release')
  await expectError('search release 非法字符', SEARCH_PATH, { q: '水晶' }, { release: 'bad release!', questIds: [] }, 400, 'bad_release')
  await expectError('search release 超长', SEARCH_PATH, { q: '水晶' }, { release: 'a'.repeat(129), questIds: [] }, 400, 'bad_release')
  await expectError('search 无 Content-Type', SEARCH_PATH, { q: '水晶' }, { release, questIds: [] }, 415, 'unsupported_media_type', { contentType: null })
  await expectError('search text/plain', SEARCH_PATH, { q: '水晶' }, { release, questIds: [] }, 415, 'unsupported_media_type', { contentType: 'text/plain' })
  await expectError('search 空 body', SEARCH_PATH, { q: '水晶' }, null, 400, 'bad_body', { rawBody: '' })
  await expectError('search 非法 JSON', SEARCH_PATH, { q: '水晶' }, null, 400, 'bad_body', { rawBody: '{' })
  await expectError('search JSON 数组', SEARCH_PATH, { q: '水晶' }, null, 400, 'bad_body', { rawBody: '[]' })
  await expectError('search JSON null', SEARCH_PATH, { q: '水晶' }, null, 400, 'bad_body', { rawBody: 'null' })
  await expectError('search PUT 方法', SEARCH_PATH, { q: '水晶' }, { release, questIds: [] }, 405, 'method_not_allowed', { method: 'PUT' })
  const hugeBody = `{"release":"${release}","questIds":[${Array(180000).fill(String(R3_QUEST)).join(',')}]}`
  await expectError('search body 超 1MiB', SEARCH_PATH, { q: '水晶' }, null, 413, 'payload_too_large', { rawBody: hugeBody })

  const dupIds = await searchPost({ q: '双剑师', page: 1 }, [R3_QUEST, R3_QUEST, R3_QUEST])
  check(dupIds.status === 200 && dupIds.body.total === sDual.body.total, 'POST 合法重复 ID 允许并去重（200）')
  const getAfterSearch = await fetchStoryJson(SEARCH_PATH, { q: '水晶', page: 1 })
  const getAfterChars = await fetchStoryJson(CHARACTERS_PATH, { page: 1 })
  check(
    getAfterSearch.status === 200 && (storyApiIsReal ? getAfterSearch.body.total === 3307 : getAfterSearch.body.total > 0),
    '错误/POST 后 GET 普通模式 search 保持不变',
    JSON.stringify({ status: getAfterSearch.status, total: getAfterSearch.body?.total }),
  )
  check(
    getAfterChars.status === 200 && (storyApiIsReal ? getAfterChars.body.total === 3887 : getAfterChars.body.total > 0),
    '错误/POST 后 GET 普通模式 characters 保持不变',
    JSON.stringify({ status: getAfterChars.status, total: getAfterChars.body?.total }),
  )
}

async function runRound3AppGate(browser, fixture) {
  console.log('\n  ── App 深链 Gate：未完成不挂载 / 退出 / 目录不可用重试 ──')
  const { release, completedQuest, incompleteQuest, incompleteBeats } = fixture
  const incompleteTexts = incompleteBeats
    .map((beat) => (typeof beat?.text === 'string' ? beat.text.trim() : ''))
    .filter((text) => text.length >= 4)
    .slice(0, 12)

  /* 1) 已完成任务深链：正常挂载阅读器 */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedProgress(context, { enabled: true, byRelease: { [release]: [R3_QUEST] } })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#story/${R3_QUEST}/4/${release}`, { waitUntil: 'load' })
      await waitForReader(page, { questName: completedQuest.name })
      await waitForLocator(page, ['已定位到指定行', '第 5 行'])
      check((await page.locator('[data-testid="story-progress-gate"]').count()) === 0, '已完成任务深链直接挂载阅读器（无 gate）')
      check((await page.locator('.sr-article').innerText()).includes('雪绒花商会'), '已完成任务深链内容正常展示')
      assertClean(info, 'App gate 已完成深链')
    } finally {
      await context.close()
    }
  }

  /* 2) 未完成任务深链：locked gate、不渲染阅读器、不泄漏内容、不请求 quest JSON、不改存储 */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedProgress(context, { enabled: true, byRelease: { [release]: [R3_QUEST] } })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#story/${R3_INCOMPLETE_QUEST}/0/${release}`, { waitUntil: 'load' })
      await waitStoryGate(page, 'locked')
      const gate = page.locator('[data-testid="story-progress-gate"]')
      check(
        (await gate.getAttribute('role')) === 'alertdialog' && (await gate.getAttribute('aria-modal')) === 'true',
        '未完成任务 gate 为 aria-modal alertdialog',
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="story-progress-gate-title"]').innerText()) ===
          '该任务尚未标记完成',
        'locked gate 标题正确',
      )
      check(
        (await page.locator('[data-testid="story-progress-gate-home"]').count()) === 1 &&
          (await page.locator('[data-testid="story-progress-gate-exit"]').count()) === 1,
        'locked gate 提供返回首页/退出模式按钮',
      )
      check((await page.locator('[data-testid="story-progress-gate-retry"]').count()) === 0, 'locked gate 不显示重试按钮')
      check((await page.locator('.sr-root').count()) === 0, '未完成任务不挂载 StoryReader')
      const bodyText = normalizeWhitespace(await page.locator('body').innerText())
      const leaked = incompleteTexts.filter((text) => bodyText.includes(normalizeWhitespace(text)))
      check(leaked.length === 0, '未完成任务正文未泄漏到页面', leaked.join(' | ').slice(0, 200))
      check(!bodyText.includes(incompleteQuest.name), '未完成任务标题未泄漏', incompleteQuest.name)
      const questRequests = info.requestLog.filter((entry) =>
        requestPathOf(entry.url).endsWith(`/quests/${R3_INCOMPLETE_QUEST}.json`),
      )
      check(questRequests.length === 0, '未完成任务不请求 quest JSON', JSON.stringify(questRequests.map((entry) => entry.url)))
      const stored = await getStoredJson(page, R3_PROGRESS_KEY)
      check(
        stored.value?.enabled === true && stored.value?.byRelease?.[release]?.includes(R3_QUEST),
        'locked gate 不改写进度存储',
      )
      await page.locator('[data-testid="story-progress-gate-home"]').click()
      await waitForExplore(page)
      check(
        (await page.locator('[data-testid="story-progress-gate"]').count()) === 0 && currentHash(page) === '#/',
        'gate 返回首页后清除并回到 #/',
      )
    } finally {
      await context.close()
    }
  }

  /* 3) locked gate 点退出：立即进入普通模式并挂载阅读器 */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedProgress(context, { enabled: true, byRelease: { [release]: [R3_QUEST] } })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#story/${R3_INCOMPLETE_QUEST}`, { waitUntil: 'load' })
      await waitStoryGate(page, 'locked')
      await page.locator('[data-testid="story-progress-gate-exit"]').click()
      await waitForReader(page, { questName: incompleteQuest.name })
      await page.waitForFunction(() => !document.querySelector('[data-testid="story-progress-gate"]'), null, {
        timeout: 10000,
      })
      check(true, 'locked gate 点退出后立即进入普通模式并挂载阅读器')
      const stored = await getStoredJson(page, R3_PROGRESS_KEY)
      check(stored.value?.enabled === false, '退出模式后 ffxiv.progress.v1.enabled=false', stored.raw)
      assertClean(info, 'App gate locked 退出', legacyAllowance)
    } finally {
      await context.close()
    }
  }

  /* 4) 目录不可用：unavailable gate + retry；目录成功后才绑定并挂载 */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedProgress(context, { enabled: true, byRelease: { [release]: [R3_QUEST] } })
    const catalogPattern = `**/story/${release}/catalog.json`
    let failCatalog = true
    const catalogHandler = async (route) => {
      if (failCatalog) {
        failCatalog = false
        await route.fulfill({ status: 404, contentType: 'text/plain; charset=utf-8', body: 'catalog missing (test)' })
      } else {
        await route.continue()
      }
    }
    await context.route(catalogPattern, catalogHandler)
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#story/${R3_QUEST}/4/${release}`, { waitUntil: 'load' })
      await waitStoryGate(page, 'unavailable')
      check(
        normalizeWhitespace(await page.locator('[data-testid="story-progress-gate-title"]').innerText()) ===
          '剧情目录暂不可用',
        '目录不可用时 gate 标题正确',
      )
      check((await page.locator('[data-testid="story-progress-gate-retry"]').count()) === 1, 'unavailable gate 提供重试载入目录')
      check(
        (await page.locator('.sr-root').count()) === 0 && (await page.locator('.sr-article').count()) === 0,
        '目录未就绪时即使任务已完成也不挂载阅读器',
      )
      await context.unroute(catalogPattern, catalogHandler)
      await page.locator('[data-testid="story-progress-gate-retry"]').click()
      await waitForReader(page, { questName: completedQuest.name })
      await waitForLocator(page, ['已定位到指定行', '第 5 行'])
      check(
        (await page.locator('[data-testid="story-progress-gate"]').count()) === 0,
        '重试载入目录成功后绑定 release 并挂载阅读器',
      )
      assertClean(info, 'App gate 目录不可用重试', [/Failed to load resource/i, /404/i])
    } finally {
      await context.close()
    }
  }
}

async function runRound3HomeLock(browser, fixture) {
  console.log('\n  ── Home 对照页遮挡：不初始化旧后端 / 返回首页 / 退出恢复 ──')
  const { release } = fixture
  const oldBackendPath = (entry) => {
    const pathname = requestPathOf(entry.url)
    return pathname === '/api/versions' || pathname.includes('data_by_data') || pathname.includes('multi_language_data_around_name')
  }

  /* 1) enabled=true 直接深链 #/compare：仅遮挡页，零旧后端请求 */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedProgress(context, { enabled: true, byRelease: { [release]: [R3_QUEST] } })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/compare`, { waitUntil: 'load' })
      const lock = page.locator('[data-testid="home-progress-lock"]')
      await lock.waitFor({ state: 'visible', timeout: 15000 })
      await sleep(600)
      check(
        (await lock.getAttribute('role')) === 'alertdialog' && (await lock.getAttribute('aria-modal')) === 'true',
        '对照页遮挡为 aria-modal alertdialog',
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="home-progress-lock-title"]').innerText()) === '对照页已隐藏',
        '对照页遮挡标题正确',
      )
      const desc = normalizeWhitespace(await page.locator('[data-testid="home-progress-lock-desc"]').innerText())
      check(desc.includes('只看已完成') && desc.includes('未完成'), '对照页遮挡说明提示未完成内容不展示', desc)
      check((await page.locator('#home-hero-title').count()) === 0, '限制模式下普通对照页 DOM 不渲染')
      check(
        (await page.locator('.home-root .result-card, .home-root .hero-search, .home-root .search-panel').count()) === 0,
        '限制模式对照页不渲染搜索/结果内容',
      )
      const oldBackendCalls = info.requestLog.filter(oldBackendPath)
      check(
        oldBackendCalls.length === 0,
        '限制模式对照页不请求旧后端 /versions/*_data_by_data 等接口',
        JSON.stringify(oldBackendCalls.map((entry) => entry.url)),
      )
      check(!normalizeWhitespace(await page.locator('body').innerText()).includes('多语对照搜索'), '限制模式不展示旧对照搜索内容')
      check(currentHash(page) === '#/compare', '限制模式保持 #/compare 路由')
      await page.locator('[data-testid="home-progress-lock-home"]').click()
      await waitForExplore(page)
      check(
        currentHash(page) === '#/' && (await page.locator('[data-testid="home-progress-lock"]').count()) === 0,
        '遮挡页返回首页回到 #/ 且遮挡消失',
      )
    } finally {
      await context.close()
    }
  }

  /* 2) 遮挡页退出：enabled=false，对照页恢复并正常初始化 */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedProgress(context, { enabled: true, byRelease: { [release]: [R3_QUEST] } })
    const { page, info } = await newTestPage(context)
    const allow = legacyAvailable ? [] : legacyAllowance
    try {
      await page.goto(`${baseUrl}#/compare`, { waitUntil: 'load' })
      await page.locator('[data-testid="home-progress-lock"]').waitFor({ state: 'visible', timeout: 15000 })
      await page.locator('[data-testid="home-progress-lock-exit"]').click()
      await page.locator('#home-hero-title').waitFor({ state: 'visible', timeout: 15000 })
      check((await page.locator('[data-testid="home-progress-lock"]').count()) === 0, '退出只看已完成模式后对照页解除遮挡')
      check(
        normalizeWhitespace(await page.locator('#home-hero-title').innerText()) === '多语对照搜索',
        '解除遮挡后显示正常对照页标题',
      )
      await sleep(700)
      if (legacyAvailable) {
        const versionsCalls = info.requestLog.filter((entry) => requestPathOf(entry.url) === '/api/versions')
        check(versionsCalls.length >= 1, '退出模式后对照页正常初始化并请求 /api/versions')
      } else {
        check(true, '无旧后端 fixture 时仅校验对照页 DOM 恢复')
      }
      const stored = await getStoredJson(page, R3_PROGRESS_KEY)
      check(stored.value?.enabled === false, '遮挡页退出按钮持久化 enabled=false', stored.raw)
      assertClean(info, 'Home 对照页退出恢复', allow)
    } finally {
      await context.close()
    }
  }

  /* 3) 普通模式（enabled=false / 无进度存储）：对照页完全不变 */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/compare`, { waitUntil: 'load' })
      await page.locator('#home-hero-title').waitFor({ state: 'visible', timeout: 15000 })
      check(
        (await page.locator('[data-testid="home-progress-lock"]').count()) === 0 && currentHash(page) === '#/compare',
        '普通模式对照页无遮挡且路由保持 #/compare',
      )
      check(
        normalizeWhitespace(await page.locator('#home-hero-title').innerText()) === '多语对照搜索',
        '普通模式对照页标题正常',
      )
      await sleep(600)
      if (legacyAvailable) {
        check(info.requestLog.some((entry) => requestPathOf(entry.url) === '/api/versions'), '普通模式对照页请求 /api/versions')
      }
      assertClean(info, 'Home 普通模式', legacyAvailable ? [] : legacyAllowance)
    } finally {
      await context.close()
    }
  }
}

async function runRound3ExploreScope(browser, fixture) {
  console.log('\n  ── Explore 范围隔离：目录/章节/搜索/角色与关注/继续阅读 ──')
  const { release, version, completedQuest, incompleteQuest, catalog } = fixture
  const fullQuestCount = fixture.questById.size
  const fullChapterCount = catalog.chapters.length
  const otherChapterTitle = catalog.chapters.find((chapter) => chapter.id !== 69)?.title || '重生之境1'
  const favoritesSeed = JSON.stringify({
    version: 1,
    favorites: [
      { name: '隆沃尔德', lines: 30, quests: 4, release, version, savedAt: 1700000000001 },
      { name: '阿尔菲诺', lines: 6643, quests: 533, release, version, savedAt: 1700000000002 },
    ],
  })

  /* ---- E1：预置 enabled+[65637]：目录/搜索/空态/撤销/退出/普通标记/再开启 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [R3_PROGRESS_KEY]: progressStorageValue(true, { [release]: [R3_QUEST] }),
      'ffxiv.read.v1': JSON.stringify({
        questId: R3_INCOMPLETE_QUEST,
        beat: 0,
        release,
        name: incompleteQuest.name,
      }),
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      const toggle = page.locator('[data-testid="progress-toggle"]')
      check(
        (await toggle.getAttribute('aria-pressed')) === 'true' && ((await toggle.getAttribute('class')) || '').includes('is-on'),
        '预置完成态后只看已完成开关 aria-pressed=true / is-on',
      )
      check((await page.locator('[data-testid="progress-exit"]').count()) === 1, '开启后显示退出只看已完成按钮')
      check((await page.locator('[data-testid="continue-card"]').count()) === 0, '限制模式隐藏未完成任务的继续阅读卡')

      const bodyText = normalizeWhitespace(await page.locator('body').innerText())
      check(!bodyText.includes(incompleteQuest.name), '限制模式首页/目录不出现未完成任务名', incompleteQuest.name)
      check(
        normalizeWhitespace(await page.locator('[data-testid="directory-stats"]').innerText()) ===
          '只看已完成 · 1 章 · 1 个任务',
        '目录统计仅已完成范围（1 章 · 1 个任务）',
        await page.locator('[data-testid="directory-stats"]').innerText(),
      )
      check((await page.locator('.ex-chapter').count()) === 1, '限制模式仅渲染有已完成任务的 1 个章节')
      const chapterText = normalizeWhitespace(await page.locator('.ex-chapter').first().innerText())
      check(chapterText.includes('双剑师任务') && chapterText.includes('1 个任务'), '限制目录章节为第 69 章且任务数=已完成数', chapterText)
      check(
        !bodyText.includes(otherChapterTitle) && !bodyText.includes('共 265 章') && !bodyText.includes('5,215'),
        '限制模式不泄露全库章节名/统计',
        otherChapterTitle,
      )
      const chapterOptions = await page
        .locator('select[name=chapter] option')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(
        chapterOptions.length === 2 &&
          chapterOptions[0] === '全部已完成章节' &&
          chapterOptions[1].includes('第 69 章 · 双剑师任务'),
        '章节下拉仅包含已完成章节（不含未完成标题）',
        JSON.stringify(chapterOptions),
      )
      await page.locator('.ex-chapter-head').first().click()
      await page.locator('.ex-quest-row[data-quest-id="65637"]').waitFor({ state: 'visible', timeout: 6000 })
      check((await page.locator('.ex-quest-row').count()) === 1, '展开章节后仅渲染 65637 一个任务')
      check((await page.locator('.ex-quest-row[data-quest-id="65638"]').count()) === 0, '目录不渲染未完成任务 65638')
      const qmark = page.locator('.ex-quest-row[data-quest-id="65637"] .ex-mark-btn[data-testid="quest-mark"]')
      check(
        (await qmark.getAttribute('data-completed')) === 'true' &&
          (await qmark.getAttribute('aria-pressed')) === 'true' &&
          normalizeWhitespace(await qmark.innerText()) === '已完成',
        '限制目录任务展示已完成状态',
      )
      check(((await qmark.getAttribute('aria-label')) || '').includes('撤销完成：'), '已完成任务 aria-label 为撤销完成')

      /* ---- 限制模式搜索：同 URL POST + 保留 query + body {release, questIds} ---- */
      const { response, body } = await searchInScope(page, '双剑师')
      const req = response.request()
      check(req.method() === 'POST' && requestPathOf(req.url()) === SEARCH_PATH, '限制模式搜索改为同 URL POST', req.url())
      const reqQuery = requestQueryOf({ url: req.url() })
      check(
        reqQuery.get('q') === '双剑师' &&
          reqQuery.get('page') === '1' &&
          !reqQuery.has('speaker') &&
          !reqQuery.has('chapter'),
        'POST 检索保留原 query 参数',
        req.url(),
      )
      check(
        String(req.headers()['content-type'] || '').toLowerCase().includes('application/json'),
        'POST 检索 Content-Type=application/json',
        String(req.headers()['content-type'] || ''),
      )
      const postBody = parsePostBody({ postData: req.postData() })
      check(
        !!postBody &&
          postBody.release === release &&
          JSON.stringify(postBody.questIds) === JSON.stringify([R3_QUEST]),
        'POST 检索 body={release,questIds:[65637]}',
        req.postData(),
      )
      check(
        response.status() === 200 && body && body.total === 10 && body.items.length === 10,
        '真实数据：限制检索 q=双剑师 → total 10',
        JSON.stringify({ status: response.status(), total: body?.total, items: body?.items?.length }),
      )
      await waitScopeResultsSettled(page)
      const hitQuests = await page
        .locator('.ex-hit-quest')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(
        hitQuests.length === body.items.length && hitQuests.every((text) => text.includes('#65637')),
        '限制检索结果仅含已完成 65637',
        JSON.stringify(hitQuests.slice(0, 4)),
      )
      check(hitQuests.every((text) => !text.includes('65638')), '限制检索结果不含未完成 65638')
      check(
        normalizeWhitespace(await page.locator('[data-testid="results-scope-tag"]').innerText()) === '只看已完成',
        '限制结果展示「只看已完成」scope 标签',
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="results-summary"]').innerText()).includes(`共 ${body.total} 条`),
        '结果汇总 total 为限定后数量',
      )
      check(
        (await page.locator('.ex-hit-mark').count()) === body.items.length &&
          (await page.locator('.ex-hit-mark').first().getAttribute('data-completed')) === 'true',
        '结果卡片完成标记反映已完成状态',
      )
      check(
        round3Requests(info, SEARCH_PATH, 'GET').length === 0,
        '限制模式全程无 GET /api/story/search',
        JSON.stringify(round3Requests(info, SEARCH_PATH).map((entry) => entry.method)),
      )
      await assertNoOverflow(page, '限制检索结果 1440px', 1440)
      await shot(page, 'r3-scope-results')

      /* ---- 限制模式说话人追踪仍 POST ---- */
      const spBtn = page.locator('.ex-hit-speaker-btn').first()
      await spBtn.waitFor({ state: 'visible', timeout: 8000 })
      const spName = normalizeWhitespace(await spBtn.innerText())
      const spRespPromise = page.waitForResponse(
        (r) => r.request().method() === 'POST' && isSearchResponse(r),
        { timeout: 25000 },
      )
      await spBtn.click()
      const spResp = await spRespPromise
      const spBody = await spResp.json().catch(() => null)
      const spReq = spResp.request()
      const spQuery = requestQueryOf({ url: spReq.url() })
      check(
        spQuery.get('speaker') === spName && spQuery.get('q') === '双剑师',
        '限制模式说话人筛选保留 q 并设置 speaker',
        spReq.url(),
      )
      const spReqBody = parsePostBody({ postData: spReq.postData() })
      check(
        !!spReqBody && spReqBody.release === release && JSON.stringify(spReqBody.questIds) === JSON.stringify([R3_QUEST]),
        '限制模式说话人筛选仍 POST questIds=[65637]',
      )
      await waitScopeResultsSettled(page)
      const spQuests = await page
        .locator('.ex-hit-quest')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(
        !!spBody && spQuests.length === spBody.items.length && spQuests.every((text) => text.includes('#65637')),
        '限制模式说话人筛选结果仍仅 65637',
      )
      check(
        parseHashQuery(page).get('speaker') === spName && parseHashQuery(page).get('q') === '双剑师',
        '限制模式说话人筛选 URL 保留 q 并写入 speaker',
      )
      check(round3Requests(info, SEARCH_PATH, 'GET').length === 0, '说话人追踪后仍无 GET 搜索')

      /* ---- 完成集非空但无命中：空态指引，仍 POST 非全库 ---- */
      await page.locator('.ex-clear-form').click()
      await page.waitForFunction(() => !document.querySelector('.ex-results'), null, { timeout: 10000 }).catch(() => {})
      const { response: emptyResp, body: emptyBody } = await searchInScope(page, '水晶')
      const emptyReq = emptyResp.request()
      const emptyReqBody = parsePostBody({ postData: emptyReq.postData() })
      check(
        !!emptyReqBody && JSON.stringify(emptyReqBody.questIds) === JSON.stringify([R3_QUEST]),
        '限定无命中请求仍 POST [65637]（非全库）',
        emptyReq.postData(),
      )
      check(
        emptyBody && emptyBody.total === 0 && emptyBody.items.length === 0,
        '限定 q=水晶 → 200 total 0（未回退全库 3307）',
        JSON.stringify(emptyBody),
      )
      const noMatchState = page.locator('[data-testid="results-progress-empty"]')
      await noMatchState.waitFor({ state: 'visible', timeout: 8000 })
      check(
        normalizeWhitespace(await noMatchState.locator('.ex-state-title').innerText()) ===
          '已完成范围内没有匹配的剧情',
        '非空完成集无命中空态标题正确',
      )
      check(
        normalizeWhitespace(await noMatchState.innerText()).includes('已完成的 1 个任务'),
        '空态说明提及已完成 1 个任务',
      )
      check((await page.locator('.ex-hit').count()) === 0, '空态不渲染结果卡片')

      /* ---- 撤销唯一已完成任务：POST []，旧结果清空，目录/空态立即进入空集指引 ---- */
      const { body: dualBody } = await searchInScope(page, '双剑师')
      const firstMark = page.locator('.ex-hit-mark').first()
      await firstMark.waitFor({ state: 'visible', timeout: 8000 })
      const emptyPostPromise = page.waitForResponse((r) => {
        if (r.request().method() !== 'POST' || !isSearchResponse(r)) return false
        const payload = parsePostBody({ postData: r.request().postData() })
        return Array.isArray(payload?.questIds) && payload.questIds.length === 0
      }, { timeout: 25000 })
      await firstMark.click()
      const emptyPostResp = await emptyPostPromise
      const emptyPostBody = await emptyPostResp.json().catch(() => null)
      check(
        emptyPostResp.status() === 200 && emptyPostBody?.total === 0,
        '撤销唯一已完成任务后自动 POST questIds=[] 并返回空',
        JSON.stringify(emptyPostBody),
      )
      await waitScopeResultsSettled(page)
      check((await page.locator('.ex-hit').count()) === 0, '撤销后旧范围结果立即清空')
      const emptySetState = page.locator('[data-testid="results-progress-empty"]')
      await emptySetState.waitFor({ state: 'visible', timeout: 8000 })
      check(
        normalizeWhitespace(await emptySetState.locator('.ex-state-title').innerText()) ===
          '已完成范围内还没有可检索的剧情',
        '完成集为空时显示专属空态指引',
      )
      check(
        (await emptySetState.locator('[data-testid="results-progress-exit"]').count()) === 1,
        '空集空态提供退出只看已完成',
      )
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 0 个任务'),
        null,
        { timeout: 8000 },
      )
      const dirEmpty = page.locator('[data-testid="directory-progress-empty"]')
      await dirEmpty.waitFor({ state: 'visible', timeout: 8000 })
      check(
        normalizeWhitespace(await dirEmpty.locator('.ex-state-title').innerText()) ===
          '已完成范围内还没有可浏览的剧情',
        '完成集为空时目录空态标题正确',
      )
      check(
        (await page.locator('.ex-chapter').count()) === 0 && (await page.locator('.ex-quest-row').count()) === 0,
        '完成集为空时目录不渲染章节/任务',
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="directory-stats"]').innerText()) ===
          '只看已完成 · 0 章 · 0 个任务',
        '完成集为空时目录统计 0 章 0 任务',
      )
      const optsAfterEmpty = await page
        .locator('select[name=chapter] option')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(
        optsAfterEmpty.length === 1 && optsAfterEmpty[0] === '全部已完成章节',
        '完成集为空时章节下拉仅剩「全部已完成章节」',
        JSON.stringify(optsAfterEmpty),
      )
      const storedAfterUndo = await getStoredJson(page, R3_PROGRESS_KEY)
      check(
        storedAfterUndo.value?.enabled === true &&
          Array.isArray(storedAfterUndo.value?.byRelease?.[release]) &&
          storedAfterUndo.value.byRelease[release].length === 0,
        '撤销后存储 ids=[] 且 enabled 保持 true',
        storedAfterUndo.raw,
      )
      check(parseHashQuery(page).get('q') === '双剑师', '撤销后 URL 保留原 q 不变', currentHash(page))

      /* ---- 退出模式：恢复 GET 全库，目录/结果恢复 ---- */
      const getRespPromise = page.waitForResponse(
        (r) => r.request().method() === 'GET' && isSearchResponse(r),
        { timeout: 25000 },
      )
      await page.locator('[data-testid="results-progress-exit"]').click()
      const getResp = await getRespPromise
      const getBody = await getResp.json().catch(() => null)
      check(
        getResp.status() === 200 && getBody && getBody.total > dualBody.total,
        '退出只看已完成恢复普通 GET 全库检索（total 大于限定结果）',
        JSON.stringify({ total: getBody?.total }),
      )
      await waitScopeResultsSettled(page)
      check((await page.locator('[data-testid="progress-toggle"]').getAttribute('aria-pressed')) === 'false', '退出后开关 aria-pressed=false')
      check((await page.locator('[data-testid="results-scope-tag"]').count()) === 0, '退出后结果不再带只看已完成标签')
      check((await page.locator('.ex-hit-quest').count()) > 0, '退出后显示普通全库结果')
      check(
        normalizeWhitespace(await page.locator('[data-testid="directory-stats"]').innerText()) ===
          `共 ${fullChapterCount} 章 · ${fullQuestCount.toLocaleString()} 个任务`,
        '退出后目录恢复全库统计',
        await page.locator('[data-testid="directory-stats"]').innerText(),
      )

      /* ---- 普通模式：点击标记完成不重查/不改 URL；同任务多命中同步；可撤销 ---- */
      let markQuery = '双剑师'
      if ((await page.locator('.ex-hit-mark[data-quest-id="65637"]').count()) === 0) {
        await page.locator('.ex-clear-form').click()
        await page.waitForFunction(() => !document.querySelector('.ex-results'), null, { timeout: 10000 }).catch(() => {})
        await searchExplore(page, '雪绒花商会')
        markQuery = '雪绒花商会'
      }
      const markEl = page.locator('.ex-hit-mark[data-quest-id="65637"]').first()
      await markEl.waitFor({ state: 'visible', timeout: 8000 })
      const requestsBeforeMark = info.requestLog.filter((entry) => requestPathOf(entry.url) === SEARCH_PATH).length
      const hashBeforeMark = currentHash(page)
      check((await markEl.getAttribute('data-completed')) === 'false', '普通模式 65637 初始未完成')
      await markEl.click()
      await sleep(250)
      check(
        (await markEl.getAttribute('data-completed')) === 'true' &&
          (await markEl.getAttribute('aria-pressed')) === 'true' &&
          normalizeWhitespace(await markEl.innerText()) === '已完成',
        '普通模式点击标记完成即时生效',
      )
      check(
        info.requestLog.filter((entry) => requestPathOf(entry.url) === SEARCH_PATH).length === requestsBeforeMark,
        '普通模式标记完成不重查/不发请求',
      )
      check(currentHash(page) === hashBeforeMark, '普通模式标记完成不改 URL/query')
      const sameMarks = await page
        .locator('.ex-hit-mark[data-quest-id="65637"]')
        .evaluateAll((els) => els.map((el) => el.getAttribute('data-completed')))
      check(sameMarks.length > 0 && sameMarks.every((value) => value === 'true'), '同一任务多条命中共享已完成状态')
      const storedMark = await getStoredJson(page, R3_PROGRESS_KEY)
      check(
        JSON.stringify(storedMark.value?.byRelease?.[release] || []) === JSON.stringify([R3_QUEST]),
        '普通模式标记写入 ffxiv.progress.v1 byRelease[release]=[65637]',
        storedMark.raw,
      )
      await markEl.click()
      await sleep(220)
      check(
        (await markEl.getAttribute('data-completed')) === 'false' &&
          JSON.stringify((await getStoredJson(page, R3_PROGRESS_KEY)).value?.byRelease?.[release] || []) === '[]',
        '普通模式再次点击撤销完成并同步存储',
      )
      await markEl.click()
      await sleep(220)

      /* ---- 普通模式开启：自动以当前 query POST 限定重查 ---- */
      const postRespPromise = page.waitForResponse(
        (r) => r.request().method() === 'POST' && isSearchResponse(r),
        { timeout: 25000 },
      )
      await page.locator('[data-testid="progress-toggle"]').click()
      const postResp = await postRespPromise
      const postBody2 = await postResp.json().catch(() => null)
      const postReq2 = postResp.request()
      const postReqBody2 = parsePostBody({ postData: postReq2.postData() })
      check(
        !!postReqBody2 && JSON.stringify(postReqBody2.questIds) === JSON.stringify([R3_QUEST]),
        '再次开启只看已完成自动以当前 query POST [65637]',
        postReq2.postData(),
      )
      const postQuery2 = requestQueryOf({ url: postReq2.url() })
      check(
        postQuery2.get('q') === markQuery && postQuery2.get('page') === '1',
        '再次开启保留当前 query q/page',
        postReq2.url(),
      )
      await waitScopeResultsSettled(page)
      const requeryQuests = await page
        .locator('.ex-hit-quest')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(
        !!postBody2 &&
          requeryQuests.length === postBody2.items.length &&
          requeryQuests.every((text) => text.includes('#65637')),
        '再次开启后结果仅含 65637',
      )
      check(
        round3Requests(info, SEARCH_PATH, 'GET').length >= 1 && round3Requests(info, SEARCH_PATH, 'POST').length >= 1,
        '普通模式使用 GET、限制模式使用 POST（无混用回退）',
      )
      assertClean(info, 'Explore 范围隔离主流程')
    } finally {
      await context.close()
    }
  }

  /* ---- E2：目录撤销 / 继续阅读卡显隐 / 目录标记 / 再开启 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [R3_PROGRESS_KEY]: progressStorageValue(true, { [release]: [R3_QUEST] }),
      'ffxiv.read.v1': JSON.stringify({
        questId: R3_QUEST,
        beat: 4,
        release,
        name: completedQuest.name,
      }),
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      const cont = page.locator('[data-testid="continue-card"]')
      await cont.waitFor({ state: 'visible', timeout: 8000 })
      check(normalizeWhitespace(await cont.innerText()).includes(completedQuest.name), '限制模式已完成任务的继续阅读卡保留')
      await page.locator('.ex-chapter-head').first().click()
      const qmark = page.locator('.ex-quest-row[data-quest-id="65637"] .ex-mark-btn[data-testid="quest-mark"]')
      await qmark.waitFor({ state: 'visible', timeout: 6000 })
      await qmark.click()
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 0 个任务'),
        null,
        { timeout: 8000 },
      )
      check((await page.locator('[data-testid="continue-card"]').count()) === 0, '目录撤销完成后继续阅读卡立即消失')
      await page.locator('[data-testid="directory-progress-empty"]').waitFor({ state: 'visible', timeout: 8000 })
      check(
        normalizeWhitespace(await page.locator('[data-testid="directory-progress-empty"] .ex-state-title').innerText()) ===
          '已完成范围内还没有可浏览的剧情',
        '目录撤销后进入空集指引',
      )
      await page.locator('[data-testid="directory-progress-exit"]').click()
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="directory-stats"]')?.textContent || '').includes('共 265 章'),
        null,
        { timeout: 10000 },
      )
      await page.locator('[data-testid="continue-card"]').waitFor({ state: 'visible', timeout: 8000 })
      check(true, '退出模式后继续阅读卡按普通模式恢复')
      await page.locator('#ex-dir-filter').fill('如何加入双剑师行会')
      await sleep(220)
      const dirMark = page.locator('.ex-quest-row[data-quest-id="65637"] .ex-mark-btn[data-testid="quest-mark"]')
      await dirMark.waitFor({ state: 'visible', timeout: 8000 })
      await dirMark.click()
      await sleep(220)
      const stored = await getStoredJson(page, R3_PROGRESS_KEY)
      check(
        JSON.stringify(stored.value?.byRelease?.[release] || []) === JSON.stringify([R3_QUEST]),
        '普通模式目录标记完成写入存储',
        stored.raw,
      )
      check((await dirMark.getAttribute('data-completed')) === 'true', '普通模式目录标记状态更新')
      await page.locator('#ex-dir-filter').fill('')
      await sleep(150)
      await page.locator('[data-testid="progress-toggle"]').click()
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 8000 },
      )
      check((await page.locator('[data-testid="continue-card"]').count()) === 1, '再次开启后已完成任务的继续阅读卡保留')
      check(
        normalizeWhitespace(await page.locator('[data-testid="directory-stats"]').innerText()) ===
          '只看已完成 · 1 章 · 1 个任务',
        '再次开启后目录统计回到已完成范围',
      )
      assertClean(info, 'Explore 目录/继续阅读范围隔离')
    } finally {
      await context.close()
    }
  }

  /* ---- E3：预置 enabled+[] 空集：搜索/目录/角色/关注/继续阅读都为空且只 POST [] ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [R3_PROGRESS_KEY]: progressStorageValue(true, { [release]: [] }),
      'ffxiv.read.v1': JSON.stringify({
        questId: R3_QUEST,
        beat: 4,
        release,
        name: completedQuest.name,
      }),
      'ffxiv.characters.v1': favoritesSeed,
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 0 个任务'),
        null,
        { timeout: 10000 },
      )
      await page.locator('[data-testid="directory-progress-empty"]').waitFor({ state: 'visible', timeout: 8000 })
      check(
        normalizeWhitespace(await page.locator('[data-testid="directory-stats"]').innerText()) ===
          '只看已完成 · 0 章 · 0 个任务',
        '空集：目录统计 0 章 0 任务',
      )
      check((await page.locator('[data-testid="continue-card"]').count()) === 0, '空集：即使有进度记录也隐藏继续阅读卡')
      const bodyText = normalizeWhitespace(await page.locator('body').innerText())
      check(!bodyText.includes(completedQuest.name) && !bodyText.includes(incompleteQuest.name), '空集：首页不出现任何任务名')

      const { response: searchResp, body: searchBody } = await searchInScope(page, '双剑师')
      const searchReq = searchResp.request()
      const reqBody = parsePostBody({ postData: searchReq.postData() })
      check(
        searchReq.method() === 'POST' &&
          !!reqBody &&
          reqBody.release === release &&
          Array.isArray(reqBody.questIds) &&
          reqBody.questIds.length === 0,
        '空集：检索仍 POST {release,questIds:[]}（不省略、不回退 GET/全库）',
        searchReq.postData(),
      )
      check(
        searchResp.status() === 200 && searchBody && searchBody.total === 0 && searchBody.items.length === 0,
        '空集：POST questIds=[] 返回 200 空结果',
      )
      await waitScopeResultsSettled(page)
      const emptyState = page.locator('[data-testid="results-progress-empty"]')
      await emptyState.waitFor({ state: 'visible', timeout: 8000 })
      check(
        normalizeWhitespace(await emptyState.locator('.ex-state-title').innerText()) ===
          '已完成范围内还没有可检索的剧情',
        '空集：结果区显示空集指引',
      )
      check((await page.locator('.ex-hit').count()) === 0, '空集：不渲染任何结果卡片')
      check(round3Requests(info, SEARCH_PATH, 'GET').length === 0, '空集：无 GET 搜索回退')

      const entry = page.locator('.ex-char-entry[data-testid="character-entry"]')
      const { response: charsResp, body: charsBody } = await waitCharactersResponse(page, () => entry.click())
      check(charsResp.status() === 200 && charsBody && charsBody.total === 0 && charsBody.items.length === 0, '空集：角色接口 POST [] 返回空')
      const charsReq = charsResp.request()
      const charsReqBody = parsePostBody({ postData: charsReq.postData() })
      check(
        charsReq.method() === 'POST' &&
          requestPathOf(charsReq.url()) === CHARACTERS_PATH &&
          requestQueryOf({ url: charsReq.url() }).get('page') === '1' &&
          !!charsReqBody &&
          charsReqBody.release === release &&
          Array.isArray(charsReqBody.questIds) &&
          charsReqBody.questIds.length === 0,
        '空集：角色接口改为 POST {release,questIds:[]} 并保留 page',
        charsReq.url(),
      )
      await page.locator('.char-empty[data-testid="character-empty"]').waitFor({ state: 'visible', timeout: 8000 })
      const charDialogText = normalizeWhitespace(await page.locator('.char-dialog').innerText())
      check(charDialogText.includes('已完成范围内还没有可查看的角色'), '空集：角色空态标题正确', charDialogText.slice(0, 200))
      check(
        normalizeWhitespace(await page.locator('.char-total').innerText()) === '只看已完成 · 共 0 位角色',
        '空集：角色总数显示只看已完成 · 共 0 位角色',
        await page.locator('.char-total').innerText(),
      )
      check(normalizeWhitespace(await page.locator('.char-scope').innerText()).includes('只看已完成'), '空集：角色范围标注只看已完成')
      check((await page.locator('.char-row').count()) === 0, '空集：角色列表不渲染任何角色')
      check((await page.locator('[data-testid="character-favorites"]').count()) === 0, '空集：我的关注不显示（缓存关注全部隐藏）')
      check(!charDialogText.includes('阿尔菲诺') && !charDialogText.includes('隆沃尔德'), '空集：角色弹层不泄露缓存关注角色名')
      check(round3Requests(info, CHARACTERS_PATH, 'GET').length === 0, '空集：角色接口无 GET 回退')
      const exitChars = page.locator('[data-testid="char-progress-exit"]')
      check((await exitChars.count()) >= 1, '空集：角色空态提供退出只看已完成')
      const getCharsPromise = page.waitForResponse(
        (r) => r.request().method() === 'GET' && isCharactersResponse(r),
        { timeout: 25000 },
      )
      await exitChars.first().click()
      const getCharsResp = await getCharsPromise
      const getCharsBody = await getCharsResp.json().catch(() => null)
      check(getCharsResp.status() === 200 && getCharsBody && getCharsBody.total > 0, '角色弹层内退出模式后自动 GET 重载全部角色')
      await waitCharactersSettled(page)
      check((await page.locator('.char-row').count()) === getCharsBody.items.length, '退出后角色列表恢复普通全量')
      check(
        normalizeWhitespace(await page.locator('.char-total').innerText()).startsWith(`共 ${getCharsBody.total} 位角色`),
        '退出后角色总数恢复普通文案',
        await page.locator('.char-total').innerText(),
      )
      check((await page.locator('[data-testid="progress-toggle"]').getAttribute('aria-pressed')) === 'false', '角色弹层内退出后 Explore 开关同步关闭')
      await page.keyboard.press('Escape')
      await waitDialogClosed(page)
      assertClean(info, 'Explore 空集范围隔离')
    } finally {
      await context.close()
    }
  }

  /* ---- E4：旧 release bucket 隔离（当前 release 无完成项，不得混用旧 ID/全库） ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [R3_PROGRESS_KEY]: progressStorageValue(true, { 'old-release-e2e': [R3_QUEST] }),
      'ffxiv.read.v1': JSON.stringify({ questId: R3_QUEST, beat: 4, release, name: completedQuest.name }),
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 0 个任务'),
        null,
        { timeout: 10000 },
      )
      await page.locator('[data-testid="directory-progress-empty"]').waitFor({ state: 'visible', timeout: 8000 })
      check((await page.locator('[data-testid="continue-card"]').count()) === 0, '旧 release bucket 不影响当前 release：继续阅读卡隐藏')
      const { response: resp } = await searchInScope(page, '双剑师')
      const req = resp.request()
      const body = parsePostBody({ postData: req.postData() })
      check(
        !!body && body.release === release && Array.isArray(body.questIds) && body.questIds.length === 0,
        '旧 release bucket 隔离：当前 release POST questIds=[]（不发送旧 ID、不回退 GET）',
        req.postData(),
      )
      const stored = await getStoredJson(page, R3_PROGRESS_KEY)
      check(
        JSON.stringify(stored.value?.byRelease?.['old-release-e2e'] || []) === JSON.stringify([R3_QUEST]) &&
          (stored.value?.byRelease?.[release] || []).length === 0,
        '旧 release 完成记录保留且未被写入当前 release',
        stored.raw,
      )
      await page.goto(`${baseUrl}#story/${R3_QUEST}/4/${release}`, { waitUntil: 'load' })
      await waitStoryGate(page, 'locked')
      check((await page.locator('.sr-root').count()) === 0, '旧 release 完成项在当前 release 深链仍被 locked gate 拦截')
      await page.locator('[data-testid="story-progress-gate-home"]').click()
      await waitForExplore(page)
      assertClean(info, 'Explore 旧 release 隔离')
    } finally {
      await context.close()
    }
  }

  /* ---- E5：角色档案与关注过滤（POST 限定、关注交集、限定统计、不回写全量快照） ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [R3_PROGRESS_KEY]: progressStorageValue(true, { [release]: [R3_QUEST] }),
      'ffxiv.characters.v1': favoritesSeed,
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      const entry = page.locator('.ex-char-entry[data-testid="character-entry"]')
      await entry.waitFor({ state: 'visible', timeout: 8000 })
      const { response: listResp, body: listBody } = await waitCharactersResponse(page, () => entry.click())
      const listReq = listResp.request()
      check(
        listReq.method() === 'POST' &&
          requestPathOf(listReq.url()) === CHARACTERS_PATH &&
          requestQueryOf({ url: listReq.url() }).get('page') === '1',
        '限制模式角色列表改为 POST 同 URL（保留 page=1）',
        listReq.url(),
      )
      check(
        String(listReq.headers()['content-type'] || '').toLowerCase().includes('application/json'),
        '限制模式角色 POST Content-Type=application/json',
      )
      const listReqBody = parsePostBody({ postData: listReq.postData() })
      check(
        !!listReqBody &&
          listReqBody.release === release &&
          JSON.stringify(listReqBody.questIds) === JSON.stringify([R3_QUEST]),
        '限制模式角色 POST body={release,questIds:[65637]}',
        listReq.postData(),
      )
      check(
        listResp.status() === 200 && listBody && listBody.total === 1 && listBody.items.length === 1,
        '真实数据：限制角色列表 [65637] → total 1',
        JSON.stringify(listBody),
      )
      if (storyApiIsReal) {
        check(
          listBody.items[0]?.name === '隆沃尔德' && listBody.items[0]?.lines === 20 && listBody.items[0]?.quests === 1,
          '真实数据：限制角色列表仅隆沃尔德 20/1',
          JSON.stringify(listBody.items[0]),
        )
      }
      await waitCharactersSettled(page)
      const rows = await readCharacterRows(page)
      check(rows.length === 1 && rows[0].name === '隆沃尔德', '限制角色列表仅渲染隆沃尔德', JSON.stringify(rows))
      check(
        rows[0].lines === `台词 ${listBody.items[0].lines}` && rows[0].quests === `任务 ${listBody.items[0].quests}`,
        '限制角色行展示限定统计',
      )
      check(
        normalizeWhitespace(await page.locator('.char-scope').innerText()).includes('只看已完成'),
        '限制角色范围标注只看已完成',
        await page.locator('.char-scope').innerText(),
      )
      check(
        normalizeWhitespace(await page.locator('.char-total').innerText()) === `只看已完成 · 共 ${listBody.total} 位角色`,
        '限制角色总数文案为只看已完成 · 共 N 位角色',
        await page.locator('.char-total').innerText(),
      )
      const dialogText = normalizeWhitespace(await page.locator('.char-dialog').innerText())
      check(!dialogText.includes('阿尔菲诺') && !dialogText.includes('6643') && !dialogText.includes('533'), '限制角色弹层不泄露未完成角色/全量统计')
      const favRow = page.locator('.char-fav-row[data-char-name="隆沃尔德"]')
      await favRow.waitFor({ state: 'visible', timeout: 8000 })
      const favRows = await page.locator('.char-fav-row').evaluateAll((els) => els.map((el) => el.getAttribute('data-char-name')))
      check(favRows.length === 1 && favRows[0] === '隆沃尔德', '我的关注仅显示已完成范围内的关注角色（阿尔菲诺隐藏）', JSON.stringify(favRows))
      check(
        normalizeWhitespace(await favRow.locator('.char-fav-stats').innerText()) ===
          `台词 ${listBody.items[0].lines} · 任务 ${listBody.items[0].quests}`,
        '我的关注使用限定统计而非缓存全量统计',
        await favRow.locator('.char-fav-stats').innerText(),
      )
      const favStoreBefore = await getStoredJson(page, 'ffxiv.characters.v1')
      const cachedFavs = Array.isArray(favStoreBefore.value?.favorites) ? favStoreBefore.value.favorites : []
      const cachedAl = cachedFavs.find((item) => item.name === '阿尔菲诺')
      const cachedLw = cachedFavs.find((item) => item.name === '隆沃尔德')
      check(
        cachedAl?.lines === 6643 &&
          cachedAl?.quests === 533 &&
          cachedLw?.lines === 30 &&
          cachedLw?.quests === 4,
        '限制模式加载成功不回写本地关注的全量 counts 快照',
        favStoreBefore.raw,
      )
      check(round3Requests(info, CHARACTERS_PATH, 'GET').length === 0, '限制模式角色全程无 GET 回退')

      /* 按名搜索：POST 保留 name；无命中空态 */
      const { response: nameResp, body: nameBody } = await waitCharactersResponse(page, async () => {
        await page.locator('.char-search-input').fill('阿尔菲诺')
        await page.locator('.char-search-input').press('Enter')
      })
      const nameReq = nameResp.request()
      const nameReqBody = parsePostBody({ postData: nameReq.postData() })
      check(
        nameReq.method() === 'POST' &&
          requestQueryOf({ url: nameReq.url() }).get('name') === '阿尔菲诺' &&
          !!nameReqBody &&
          JSON.stringify(nameReqBody.questIds) === JSON.stringify([R3_QUEST]),
        '限制角色按名搜索 POST 保留 name 并带 questIds=[65637]',
        nameReq.url(),
      )
      check(nameResp.status() === 200 && nameBody && nameBody.total === 0 && nameBody.items.length === 0, '限制角色 name=阿尔菲诺 → total 0')
      await page.locator('.char-empty[data-testid="character-empty"]').waitFor({ state: 'visible', timeout: 8000 })
      check((await page.locator('.char-row').count()) === 0, '限制角色无命中不渲染行')
      check((await page.locator('.char-clear-query').count()) === 1, '限制角色无命中保留清空角色名')
      check((await page.locator('[data-testid="char-progress-exit"]').count()) >= 1, '限制角色无命中空态提供退出只看已完成')
      const { body: clearedBody } = await waitCharactersResponse(page, () => page.locator('.char-clear-query').click())
      check(clearedBody && clearedBody.total === listBody.total, '清空角色名后重新 POST 返回限定列表')

      /* 关注切换：仅影响可见项；未完成关注保持隐藏且缓存不被破坏 */
      const rowFav = page.locator('.char-row[data-char-name="隆沃尔德"] .char-fav-btn[data-testid="character-fav"]')
      await rowFav.waitFor({ state: 'visible', timeout: 6000 })
      await rowFav.click()
      await sleep(220)
      check((await page.locator('[data-testid="character-favorites"]').count()) === 0, '取消唯一可见关注后我的关注区隐藏（不回落缓存未完成关注）')
      const favStoreAfterRemove = await getStoredJson(page, 'ffxiv.characters.v1')
      const namesAfterRemove = (favStoreAfterRemove.value?.favorites || []).map((item) => item.name)
      check(
        namesAfterRemove.length === 1 && namesAfterRemove[0] === '阿尔菲诺',
        '取消关注仅移除可见项，未完成关注记录保留在存储',
        JSON.stringify(namesAfterRemove),
      )
      await rowFav.click()
      await sleep(220)
      await page.locator('.char-fav-row[data-char-name="隆沃尔德"]').waitFor({ state: 'visible', timeout: 8000 })
      const dialogAfterRefav = normalizeWhitespace(await page.locator('.char-dialog').innerText())
      check(!dialogAfterRefav.includes('阿尔菲诺') && !dialogAfterRefav.includes('6643'), '重新关注后仍不显示未完成关注角色')
      check(
        normalizeWhitespace(await page.locator('.char-fav-row[data-char-name="隆沃尔德"] .char-fav-stats').innerText()) ===
          `台词 ${listBody.items[0].lines} · 任务 ${listBody.items[0].quests}`,
        '重新关注后仍使用限定统计',
      )
      const favStoreAfterAdd = await getStoredJson(page, 'ffxiv.characters.v1')
      const cachedAlAfter = (favStoreAfterAdd.value?.favorites || []).find((item) => item.name === '阿尔菲诺')
      check(cachedAlAfter?.lines === 6643 && cachedAlAfter?.quests === 533, '重新关注后未完成角色缓存快照仍保持全量不变')
      await page.keyboard.press('Escape')
      await waitDialogClosed(page)
      assertClean(info, 'Explore 角色与关注范围隔离')
    } finally {
      await context.close()
    }
  }

  /* ---- E6：409 stale_release 自动重载目录一次并重跑 POST；400 错误态不 GET 回退 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedProgress(context, { enabled: true, byRelease: { [release]: [R3_QUEST] } })
    let fulfilled409 = false
    const searchRoute = `**${SEARCH_PATH}*`
    const staleHandler = async (route) => {
      const req = route.request()
      if (!fulfilled409 && req.method() === 'POST' && requestPathOf(req.url()) === SEARCH_PATH) {
        fulfilled409 = true
        await route.fulfill({
          status: 409,
          contentType: 'application/json; charset=utf-8',
          body: JSON.stringify({ message: 'release 已过期或不匹配（测试）', code: 'stale_release' }),
        })
        return
      }
      await route.continue()
    }
    await context.route(searchRoute, staleHandler)
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      const okRespPromise = page.waitForResponse(
        (r) => r.request().method() === 'POST' && isSearchResponse(r) && r.status() === 200,
        { timeout: 25000 },
      )
      await page.locator('#ex-q').fill('双剑师')
      await page.locator('.ex-submit').click()
      const okResp = await okRespPromise
      const okBody = await okResp.json().catch(() => null)
      await waitScopeResultsSettled(page)
      check(fulfilled409 === true, '模拟首次 POST 返回 409 stale_release')
      check(
        okResp.status() === 200 && okBody && okBody.total === 10 && okBody.items.length === 10,
        '409 后自动重载目录并用当前 query 重跑 POST 成功',
        JSON.stringify({ status: okResp.status(), total: okBody?.total }),
      )
      check(
        round3Requests(info, SEARCH_PATH, 'POST').length === 2 &&
          round3Requests(info, SEARCH_PATH, 'GET').length === 0,
        '409 自动恢复：恰好 2 次 POST、0 次 GET',
        JSON.stringify(round3Requests(info, SEARCH_PATH).map((entry) => entry.method)),
      )
      const catalogFetches = info.requestLog.filter((entry) =>
        requestPathOf(entry.url).endsWith(`/story/${release}/catalog.json`),
      ).length
      check(catalogFetches >= 2, '409 后强制重载剧情目录（catalog 请求 ≥2）', String(catalogFetches))
      check((await page.locator('[data-testid="results-progress-error"]').count()) === 0, '自动恢复后不残留进度错误态')
      const hitQuests = await page
        .locator('.ex-hit-quest')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(hitQuests.length === 10 && hitQuests.every((text) => text.includes('#65637')), '409 恢复后结果仍限定 65637')
      await context.unroute(searchRoute, staleHandler)
      await closeReader(page).catch(() => {})
      assertClean(info, 'Explore 409 自动重载', [/Failed to load resource: the server responded with a status of 409/i])
    } finally {
      await context.close()
    }
  }
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedProgress(context, { enabled: true, byRelease: { [release]: [R3_QUEST] } })
    const searchRoute = `**${SEARCH_PATH}*`
    const badHandler = async (route) => {
      const req = route.request()
      if (req.method() === 'POST' && requestPathOf(req.url()) === SEARCH_PATH) {
        await route.fulfill({
          status: 400,
          contentType: 'application/json; charset=utf-8',
          body: JSON.stringify({
            message: 'questIds[0]=999999 不是当前 release 的有效任务 ID',
            code: 'bad_quest_ids',
          }),
        })
        return
      }
      await route.continue()
    }
    await context.route(searchRoute, badHandler)
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      await page.locator('#ex-q').fill('双剑师')
      await page.locator('.ex-submit').click()
      const errState = page.locator('[data-testid="results-progress-error"]')
      await errState.waitFor({ state: 'visible', timeout: 15000 })
      check(
        normalizeWhitespace(await errState.locator('.ex-state-title').innerText()) === '已完成范围无效',
        '400 bad_quest_ids 在限制模式显示进度错误标题「已完成范围无效」',
      )
      const errText = normalizeWhitespace(await errState.innerText())
      check(errText.includes('questIds[0]=999999') || errText.includes('已完成范围无效'), '进度错误展示服务端说明/兜底', errText.slice(0, 200))
      check(
        (await errState.locator('[data-testid="results-progress-reload"]').count()) === 1 &&
          (await errState.locator('[data-testid="results-progress-exit"]').count()) === 1,
        '400 进度错误态提供重新载入目录/退出只看已完成',
      )
      check(round3Requests(info, SEARCH_PATH, 'GET').length === 0, '400 进度错误不回退 GET 全库')
      await context.unroute(searchRoute, badHandler)
      const getRespPromise = page.waitForResponse(
        (r) => r.request().method() === 'GET' && isSearchResponse(r),
        { timeout: 25000 },
      )
      await page.locator('[data-testid="results-progress-exit"]').click()
      const getResp = await getRespPromise
      const getBody = await getResp.json().catch(() => null)
      await waitScopeResultsSettled(page)
      check(
        getResp.status() === 200 && getBody && getBody.total > 10,
        '400 进度错误态点退出后恢复普通 GET 全库检索',
        JSON.stringify({ total: getBody?.total }),
      )
      check((await page.locator('.ex-hit').count()) > 0, '退出后正常显示全库结果')
      assertClean(info, 'Explore 400 进度错误恢复', [/Failed to load resource: the server responded with a status of 400/i])
    } finally {
      await context.close()
    }
  }
}

async function runRound3ReaderScope(browser, fixture) {
  console.log('\n  ── 阅读器范围隔离：完成标记/目录/前后任务/收藏历史/退出恢复 ──')
  const { release, version, completedQuest, incompleteQuest, catalog } = fixture
  const otherQuest =
    [...fixture.questById.values()].find((quest) => quest.id !== R3_QUEST && quest.id !== R3_INCOMPLETE_QUEST) || {
      id: 65640,
      name: '双剑于手',
    }
  const seedFavorites = JSON.stringify({
    schema: 1,
    items: [
      {
        questId: R3_QUEST,
        beat: 4,
        release,
        version,
        questName: completedQuest.name,
        speaker: '隆沃尔德',
        kind: 3,
        text: '这附近就是雪绒花商会的仓库。',
        createdAt: 1700000000100,
      },
      {
        questId: R3_INCOMPLETE_QUEST,
        beat: 0,
        release,
        version,
        questName: incompleteQuest.name,
        speaker: '',
        kind: 7,
        text: '未完成任务的收藏测试行',
        createdAt: 1700000000200,
      },
      {
        questId: R3_QUEST,
        beat: 9,
        release: 'old-release-e2e',
        version: 'old-version',
        questName: completedQuest.name,
        speaker: '隆沃尔德',
        kind: 3,
        text: '旧版本收藏测试行',
        createdAt: 1700000000300,
      },
    ],
  })
  const seedRecent = JSON.stringify({
    schema: 1,
    items: [
      {
        questId: R3_QUEST,
        beat: 4,
        release,
        version,
        name: completedQuest.name,
        updatedAt: 1700000000400,
      },
      {
        questId: R3_INCOMPLETE_QUEST,
        beat: 0,
        release,
        version,
        name: incompleteQuest.name,
        updatedAt: 1700000000500,
      },
    ],
  })

  /* ---- RDR1：限制模式主流程：完成标记、目录/分页、收藏历史过滤、清空保留隐藏项、撤销→gate→退出恢复、65637 选项 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [R3_PROGRESS_KEY]: progressStorageValue(true, { [release]: [R3_QUEST] }),
      'ffxiv.read.favorites.v1': seedFavorites,
      'ffxiv.read.recent.v1': seedRecent,
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#story/${R3_QUEST}/4/${release}`, { waitUntil: 'load' })
      await waitForReader(page, { questName: completedQuest.name })
      await waitForLocator(page, ['已定位到指定行', '第 5 行'])
      const root = page.locator('.sr-root[data-testid="reader-root"]')
      check(
        (await root.getAttribute('data-progress-enabled')) === 'true' &&
          (await root.getAttribute('data-progress-bound')) === 'true',
        '限制模式阅读器根节点 data-progress-enabled=true / bound=true',
      )
      check((await page.locator('[data-testid="story-progress-gate"]').count()) === 0, '已完成任务打开阅读器不走 gate')

      const completeBtn = page.locator('[data-testid="reader-complete-toggle"]')
      await completeBtn.waitFor({ state: 'visible', timeout: 8000 })
      check(
        (await completeBtn.getAttribute('aria-pressed')) === 'true' &&
          normalizeWhitespace(await completeBtn.innerText()) === '已完成 · 点击撤销',
        '限制模式阅读器完成任务按钮为已完成/可撤销',
      )
      const readerToggle = page.locator('[data-testid="reader-progress-toggle"]')
      check(
        (await readerToggle.getAttribute('aria-pressed')) === 'true' &&
          ((await readerToggle.getAttribute('class')) || '').includes('is-on') &&
          normalizeWhitespace(await readerToggle.innerText()).includes('已开启'),
        '阅读器目录「只看已完成」开关为开启态',
      )
      const dirMeta = page.locator('[data-testid="dir-meta"]')
      await dirMeta.waitFor({ state: 'visible', timeout: 10000 })
      check(
        normalizeWhitespace(await dirMeta.innerText()) === '只看已完成 · 1 个任务 · 1 章',
        '限制阅读器目录统计=只看已完成 · 1 个任务 · 1 章',
        await dirMeta.innerText(),
      )
      const dirText = normalizeWhitespace(await page.locator('#sr-directory').innerText())
      check(
        dirText.includes('双剑师任务') && dirText.includes(completedQuest.name),
        '限制阅读器目录只显示已完成任务/章节',
      )
      check(!dirText.includes(incompleteQuest.name), '限制阅读器目录不显示未完成任务 65638', incompleteQuest.name)
      check((await page.locator('.sr-pager').count()) === 0, '限制模式仅 1 个已完成任务时不渲染前后任务分页')

      /* 65637 原始选项：真实 choices 包 */
      const choiceBox = page.locator('.sr-choice[data-beat-index="3"] [data-testid="choice-options"]')
      await choiceBox.waitFor({ state: 'visible', timeout: 10000 })
      const choiceTexts = await choiceBox
        .locator('[data-testid="choice-option"]')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(
        JSON.stringify(choiceTexts) === JSON.stringify(['是', '否']),
        '真实 65637：beat3 题干下显示原始选项「是」「否」',
        JSON.stringify(choiceTexts),
      )
      check(
        normalizeWhitespace(await choiceBox.locator('[data-testid="choice-options-note"]').innerText()) ===
          '选项来自原始文本，仅列出明确选项；条件与分支未还原，不影响正文阅读。',
        '选项附条件/分支未还原说明',
      )
      check(
        (await choiceBox.locator('button, a, input, select, textarea, [role="button"]').count()) === 0,
        '选项为纯静态展示（无按钮/链接/输入）',
      )
      check((await page.locator('[data-testid="choice-options"]').count()) === 1, '65637 仅一个 beat 渲染选项')
      const choiceDomOrder = await page.evaluate(() => {
        const card = document.querySelector('.sr-choice[data-beat-index="3"]')
        if (!card) return null
        const text = card.querySelector('.sr-text')
        const choices = card.querySelector('[data-testid="choice-options"]')
        if (!text || !choices) return null
        return Boolean(text.compareDocumentPosition(choices) & Node.DOCUMENT_POSITION_FOLLOWING)
      })
      check(choiceDomOrder === true, '选项渲染在题干文本之后')
      const choiceCardText = normalizeWhitespace(await page.locator('.sr-choice[data-beat-index="3"] .sr-text').innerText())
      check(choiceCardText.includes('你想要加入双剑师行会吗？'), '选项挂在真实 kind2 题干 beat3 上，未改变题干')
      const choicesReq65637 = round3Requests(info, `/story/choices/${release}/65637.json`, 'GET')
      check(choicesReq65637.length === 1, '65637 choices 包按需请求一次', String(choicesReq65637.length))
      await shot(page, 'r3-reader-choices-65637')

      /* 书架：收藏/近期阅读按已完成过滤，旧 release 条目保留并标旧版本 */
      await openShelf(page)
      check(
        normalizeWhitespace(await page.locator('[data-testid="favorites-count"]').innerText()) === '2',
        '限制模式收藏计数只计已完成/允许项（2 条：当前 65637 + 旧 release 65637）',
        await page.locator('[data-testid="favorites-count"]').innerText(),
      )
      const favNodes = page.locator('[data-testid="favorite-item"]')
      check((await favNodes.count()) === 2, '限制模式收藏列表仅 2 条可见项')
      const favMeta = await favNodes.evaluateAll((els) =>
        els.map((el) => ({
          questId: el.getAttribute('data-quest-id'),
          release: el.getAttribute('data-release'),
          stale: el.getAttribute('data-stale'),
          text: (el.textContent || '').trim(),
        })),
      )
      check(
        favMeta.every((item) => item.questId === String(R3_QUEST)),
        '限制模式收藏不出现未完成 65638',
        JSON.stringify(favMeta.map((item) => item.questId)),
      )
      check(
        favMeta.some((item) => item.release === 'old-release-e2e' && item.stale === 'true' && item.text.includes('旧版本')),
        '旧 release 收藏在当前任务已完成时保留并标旧版本',
        JSON.stringify(favMeta.map((item) => ({ release: item.release, stale: item.stale }))),
      )
      check(
        favMeta.every((item) => !item.text.includes(incompleteQuest.name)),
        '收藏列表不泄露未完成任务名',
      )
      const shelfText = normalizeWhitespace(await page.locator('#sr-shelf').innerText())
      check(!shelfText.includes(incompleteQuest.name), '书架面板不泄露未完成收藏/历史任务名', incompleteQuest.name)
      check(
        normalizeWhitespace(await page.locator('[data-testid="recent-count"]').innerText()) === '1',
        '限制模式近期阅读计数只计已完成项（1 条）',
        await page.locator('[data-testid="recent-count"]').innerText(),
      )
      const recentNodes = page.locator('[data-testid="recent-item"]')
      check(
        (await recentNodes.count()) === 1 &&
          (await recentNodes.evaluateAll((els) => els.map((el) => el.getAttribute('data-quest-id')))).every(
            (id) => id === String(R3_QUEST),
          ),
        '限制模式近期阅读仅显示 65637，隐藏 65638',
      )
      check((await page.locator('[data-testid="favorite-current"]').count()) === 1, '允许任务下收藏当前行仍可用')

      /* 限制模式清空收藏：只清可见项，未完成项保留在存储 */
      const restrictedFavClear = page.locator('[data-testid="favorites-clear"]')
      const restrictedFavClearLabel = (await restrictedFavClear.getAttribute('aria-label')) || ''
      check(
        restrictedFavClearLabel !== '清空全部收藏' &&
          (restrictedFavClearLabel.includes('可见') ||
            restrictedFavClearLabel.includes('保留') ||
            restrictedFavClearLabel.includes('未完成')),
        '限制模式收藏清空按钮/aria 明确仅清当前可见项',
        restrictedFavClearLabel,
      )
      await restrictedFavClear.click()
      const favConfirm = page.locator('[data-testid="favorites-clear-confirm"]')
      await favConfirm.waitFor({ state: 'visible', timeout: 6000 })
      const favConfirmText = normalizeWhitespace(await favConfirm.innerText())
      check(
        favConfirmText.includes('确认仅清空当前可见的全部 2 条收藏') &&
          favConfirmText.includes('未显示的 1 条收藏将保留') &&
          !favConfirmText.includes('确认清空全部'),
        '限制模式收藏清空确认明确仅清可见 2 条，未显示（隐藏）的 1 条收藏保留',
        favConfirmText,
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="favorites-clear-confirm-btn"]').innerText()) ===
          '确认仅清空可见',
        '限制模式收藏清空确认按钮文案为「确认仅清空可见」',
      )
      await page.locator('[data-testid="favorites-clear-confirm-btn"]').click()
      await page.waitForFunction(() => document.querySelectorAll('[data-testid="favorite-item"]').length === 0, null, {
        timeout: 8000,
      })
      check((await page.locator('[data-testid="favorites-count"]').innerText()).trim() === '0', '清空后可见收藏计数为 0')
      check(
        (await page.locator('[data-testid="favorites-empty"]').count()) === 1,
        '清空可见收藏后显示空态（隐藏项仍不显示）',
      )
      const favAfterRestrictedClear = await getStoredJson(page, 'ffxiv.read.favorites.v1')
      const hiddenFavs = Array.isArray(favAfterRestrictedClear.value?.items)
        ? favAfterRestrictedClear.value.items
        : []
      check(
        hiddenFavs.length === 1 && hiddenFavs[0]?.questId === R3_INCOMPLETE_QUEST,
        '限制模式清空收藏仅移除可见已完成项，未完成 65638 保留在 localStorage',
        favAfterRestrictedClear.raw,
      )
      await closeShelf(page)

      /* 撤销当前任务完成 → App 立即卸载 reader 显示 locked gate；退出模式后普通阅读恢复 */
      await page.locator('[data-testid="reader-complete-toggle"]').click()
      await waitStoryGate(page, 'locked')
      check((await page.locator('.sr-root').count()) === 0, '限制模式撤销当前完成标记后立即卸载阅读器')
      const gateBodyText = normalizeWhitespace(await page.locator('body').innerText())
      check(
        !gateBodyText.includes(completedQuest.name) && !gateBodyText.includes('雪绒花商会仓库'),
        '撤销后 locked gate 不泄露任务标题/正文',
      )
      const progAfterUndo = await getStoredJson(page, R3_PROGRESS_KEY)
      check(
        progAfterUndo.value?.enabled === true && progAfterUndo.value?.byRelease?.[release]?.length === 0,
        '阅读器撤销完成写入空 ids 且保持 enabled',
        progAfterUndo.raw,
      )
      await page.locator('[data-testid="story-progress-gate-exit"]').click()
      await waitForReader(page, { questName: completedQuest.name })
      await waitForLocator(page, ['已定位到指定行', '第 5 行'])
      const rootAfterExit = page.locator('.sr-root[data-testid="reader-root"]')
      check(
        (await rootAfterExit.getAttribute('data-progress-enabled')) === 'false',
        'gate 退出后阅读器进入普通模式（data-progress-enabled=false）',
      )
      const completeBtnAfterExit = page.locator('[data-testid="reader-complete-toggle"]')
      check(
        (await completeBtnAfterExit.getAttribute('aria-pressed')) === 'false' &&
          normalizeWhitespace(await completeBtnAfterExit.innerText()) === '标记为已完成',
        '退出后完成任务按钮恢复未完成文案',
      )
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="dir-meta"]')?.textContent || '').includes('265 个章节'),
        null,
        { timeout: 10000 },
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="dir-meta"]').innerText()) ===
          `265 个章节 · ${fixture.questById.size} 个任务`,
        '退出后阅读器目录恢复普通全量统计',
        await page.locator('[data-testid="dir-meta"]').innerText(),
      )
      check((await page.locator('.sr-pager').count()) === 1, '退出后普通模式恢复前后任务分页')
      await page.locator('.sr-choice[data-beat-index="3"] [data-testid="choice-options"]').waitFor({
        state: 'visible',
        timeout: 10000,
      })
      check(true, '退出模式后 65637 选项仍正常展示')

      /* 普通模式书架：未完成收藏（65638）重新出现，说明限制清空未误删隐藏项 */
      await openShelf(page)
      const favNodesNormal = page.locator('[data-testid="favorite-item"]')
      await favNodesNormal.first().waitFor({ state: 'visible', timeout: 8000 })
      const normalFavMeta = await favNodesNormal.evaluateAll((els) =>
        els.map((el) => ({ questId: el.getAttribute('data-quest-id'), text: (el.textContent || '').trim() })),
      )
      check(
        normalFavMeta.length === 1 &&
          normalFavMeta[0].questId === String(R3_INCOMPLETE_QUEST) &&
          normalFavMeta[0].text.includes(incompleteQuest.name),
        '退出只看已完成后，限制模式清空时隐藏的 65638 收藏恢复显示',
        JSON.stringify(normalFavMeta),
      )
      const normalRecentIds = await page
        .locator('[data-testid="recent-item"]')
        .evaluateAll((els) => els.map((el) => el.getAttribute('data-quest-id')))
      check(
        normalRecentIds.includes(String(R3_QUEST)) && normalRecentIds.includes(String(R3_INCOMPLETE_QUEST)),
        '退出后近期阅读恢复显示 65637 与 65638',
        JSON.stringify(normalRecentIds),
      )
      await closeShelf(page)

      /* 普通模式在阅读器标记完成 → 再次开启只看已完成（当前任务已完成，阅读器保留） */
      await page.locator('[data-testid="reader-complete-toggle"]').click()
      await page.waitForFunction(
        () => document.querySelector('[data-testid="reader-complete-toggle"]')?.getAttribute('aria-pressed') === 'true',
        null,
        { timeout: 8000 },
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="reader-complete-toggle"]').innerText()) === '已完成 · 点击撤销',
        '普通模式阅读器标记完成生效',
      )
      const progMarked = await getStoredJson(page, R3_PROGRESS_KEY)
      check(
        JSON.stringify(progMarked.value?.byRelease?.[release] || []) === JSON.stringify([R3_QUEST]),
        '普通模式阅读器标记写入 ffxiv.progress.v1',
        progMarked.raw,
      )
      await page.locator('[data-testid="reader-progress-toggle"]').click()
      await page.waitForFunction(
        () =>
          document.querySelector('.sr-root')?.getAttribute('data-progress-enabled') === 'true' &&
          (document.querySelector('[data-testid="dir-meta"]')?.textContent || '').includes('只看已完成 · 1 个任务'),
        null,
        { timeout: 10000 },
      )
      check((await page.locator('.sr-root').count()) === 1, '阅读器内开启只看已完成且当前任务已完成时保持阅读')
      check(
        normalizeWhitespace(await page.locator('[data-testid="dir-meta"]').innerText()) === '只看已完成 · 1 个任务 · 1 章',
        '阅读器内开启后目录过滤为已完成范围',
      )
      check((await page.locator('.sr-pager').count()) === 0, '阅读器内开启后分页隐藏（仅 1 个已完成）')
      await openShelf(page)
      check(
        (await page.locator('[data-testid="favorite-item"]').count()) === 0 &&
          (await page.locator('[data-testid="favorites-empty"]').count()) === 1,
        '再次开启后收藏为空（65637 已被清空、65638 隐藏）',
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="recent-count"]').innerText()) === '1',
        '再次开启后近期阅读仅显示 65637',
      )
      await closeShelf(page)
      assertClean(info, '阅读器范围隔离（65637 选项/收藏历史/撤销恢复）')
    } finally {
      await context.close()
    }
  }

  /* ---- RDR2：限制模式多个已完成任务：前后任务只来自已完成序列 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedProgress(context, { enabled: true, byRelease: { [release]: [R3_QUEST, R3_INCOMPLETE_QUEST] } })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#story/${R3_QUEST}/4/${release}`, { waitUntil: 'load' })
      await waitForReader(page, { questName: completedQuest.name })
      await waitForLocator(page, ['已定位到指定行', '第 5 行'])
      const pager = page.locator('.sr-pager')
      await pager.waitFor({ state: 'visible', timeout: 10000 })
      const pagerText = normalizeWhitespace(await pager.innerText())
      check(
        pagerText.includes(incompleteQuest.name),
        '多已完成任务：下一任务来自已完成序列（65638）',
        pagerText,
      )
      check(!pagerText.includes(otherQuest.name), '前后任务不包含未完成任务', otherQuest.name)
      check(
        normalizeWhitespace(await page.locator('[data-testid="dir-meta"]').innerText()) === '只看已完成 · 2 个任务 · 1 章',
        '两个已完成任务目录统计=2 个任务 · 1 章',
      )
      await page.locator('.sr-pager-next').click()
      await waitForReader(page, { questName: incompleteQuest.name })
      check(true, '限制模式下一页可打开另一个已完成任务 65638')
      await page.locator('[data-testid="choice-options"]').waitFor({ state: 'visible', timeout: 10000 })
      check(
        JSON.stringify(
          await page.locator('[data-testid="choice-option"]').evaluateAll((els) => els.map((el) => (el.textContent || '').trim())),
        ) === JSON.stringify(['是', '否']),
        '65638 选项覆盖（真实包 lines["2"]）',
      )
      const pagerText2 = normalizeWhitespace(await page.locator('.sr-pager').innerText())
      check(
        pagerText2.includes(completedQuest.name) && !pagerText2.includes(otherQuest.name),
        '切到 65638 后前后任务仅含已完成任务',
        pagerText2,
      )
      assertClean(info, '阅读器多已完成任务分页过滤')
    } finally {
      await context.close()
    }
  }

  /* ---- RDR3：普通模式在阅读器标记未完成任务 → 阅读器内开启只看已完成 → 关闭恢复普通 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#story/${R3_INCOMPLETE_QUEST}/0/${release}`, { waitUntil: 'load' })
      await waitForReader(page, { questName: incompleteQuest.name })
      const completeBtn = page.locator('[data-testid="reader-complete-toggle"]')
      await completeBtn.waitFor({ state: 'visible', timeout: 8000 })
      check(
        (await completeBtn.getAttribute('aria-pressed')) === 'false' &&
          normalizeWhitespace(await completeBtn.innerText()) === '标记为已完成',
        '普通模式未完成任务显示「标记为已完成」',
      )
      await completeBtn.click()
      await page.waitForFunction(
        () => document.querySelector('[data-testid="reader-complete-toggle"]')?.getAttribute('aria-pressed') === 'true',
        null,
        { timeout: 8000 },
      )
      check(
        normalizeWhitespace(await completeBtn.innerText()) === '已完成 · 点击撤销',
        '普通模式标记完成后按钮变为「已完成 · 点击撤销」',
      )
      const prog = await getStoredJson(page, R3_PROGRESS_KEY)
      check(
        prog.value?.enabled === false &&
          JSON.stringify(prog.value?.byRelease?.[release] || []) === JSON.stringify([R3_INCOMPLETE_QUEST]),
        '普通模式阅读器标记只改完成集不改 enabled',
        prog.raw,
      )
      const toggle = page.locator('[data-testid="reader-progress-toggle"]')
      await toggle.click()
      await page.waitForFunction(
        () =>
          document.querySelector('.sr-root')?.getAttribute('data-progress-enabled') === 'true' &&
          (document.querySelector('[data-testid="dir-meta"]')?.textContent || '').includes('只看已完成 · 1 个任务'),
        null,
        { timeout: 10000 },
      )
      check((await page.locator('.sr-root').count()) === 1, '阅读器内开启只看已完成（当前任务已完成）保持阅读')
      const dirText = normalizeWhitespace(await page.locator('#sr-directory').innerText())
      check(
        dirText.includes(incompleteQuest.name) && !dirText.includes(completedQuest.name),
        '阅读器内开启后目录只含已完成的 65638',
        incompleteQuest.name,
      )
      check((await page.locator('.sr-pager').count()) === 0, '阅读器内开启后仅 1 个已完成，分页隐藏')
      const progEnabled = await getStoredJson(page, R3_PROGRESS_KEY)
      check(progEnabled.value?.enabled === true, '阅读器开关持久化 enabled=true')
      await toggle.click()
      await page.waitForFunction(
        () =>
          document.querySelector('.sr-root')?.getAttribute('data-progress-enabled') === 'false' &&
          (document.querySelector('[data-testid="dir-meta"]')?.textContent || '').includes('265 个章节'),
        null,
        { timeout: 10000 },
      )
      check(true, '阅读器内关闭只看已完成恢复普通目录')
      const progDisabled = await getStoredJson(page, R3_PROGRESS_KEY)
      check(
        progDisabled.value?.enabled === false &&
          JSON.stringify(progDisabled.value?.byRelease?.[release] || []) === JSON.stringify([R3_INCOMPLETE_QUEST]),
        '关闭只看已完成保留完成集与 enabled=false',
        progDisabled.raw,
      )
      assertClean(info, '阅读器内标记/开关')
    } finally {
      await context.close()
    }
  }
}

async function runRound3Choices(browser, fixture) {
  console.log('\n  ── 真实 65637 原始选项：包契约 / 多组 / 无包与损坏降级 ──')
  const { release, completedQuest } = fixture

  /* 静态包契约：真实 choices 根（可由 --choices-dir 或带 choices 的 release 根提供） */
  const c65637 = await fetchStoryJson(`story/choices/${release}/65637.json`)
  check(
    c65637.status === 200 &&
      c65637.body?.release === release &&
      c65637.body?.questId === 65637 &&
      JSON.stringify(c65637.body?.lines) === JSON.stringify({ 3: ['是', '否'] }),
    '真实 65637 choices 包结构/内容精确（beat3: 是/否）',
    JSON.stringify({ status: c65637.status, body: c65637.body }),
  )
  const c67669 = await fetchStoryJson(`story/choices/${release}/67669.json`)
  check(
    c67669.status === 200 &&
      Array.isArray(c67669.body?.lines?.['2']) &&
      JSON.stringify(c67669.body.lines['2']) ===
        JSON.stringify(['知道了！', '确认至今为止收集到的证词及证据', '取消']) &&
      Array.isArray(c67669.body?.lines?.['126']) &&
      JSON.stringify(c67669.body.lines['126']) === JSON.stringify(['是', '否']),
    '真实 67669 choices 包多组（beat2 三选项 / beat126 是、否）',
    JSON.stringify(c67669.body?.lines),
  )
  const c66057 = await fetchStoryJson(`story/choices/${release}/66057.json`)
  check(c66057.status === 404, '无选项任务 66057 的 choices 文件为 404（无包）', String(c66057.status))

  /* 65646：普通模式多选项（3 个）与请求 URL */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#story/65646/3/${release}`, { waitUntil: 'load' })
      await waitForReader(page, { questName: '破烂粉碎团' })
      await waitForLocator(page, ['已定位到指定行', '第 4 行'])
      const box = page.locator('.sr-choice[data-beat-index="3"] [data-testid="choice-options"]')
      await box.waitFor({ state: 'visible', timeout: 10000 })
      const options = await box
        .locator('[data-testid="choice-option"]')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(
        JSON.stringify(options) === JSON.stringify(['冰凉的麦酒', '高浓度的麦酒', '浓度超低的麦酒']),
        '真实 65646：显示 3 个原始选项（顺序与文本一致）',
        JSON.stringify(options),
      )
      const reqs = round3Requests(info, `/story/choices/${release}/65646.json`, 'GET')
      check(reqs.length === 1, '65646 choices 按需请求一次（/story/choices/<release>/65646.json）', String(reqs.length))
      check((await page.locator('.sr-choices').count()) === 1, '仅含选项的 kind2 卡片渲染选项容器')
      await shot(page, 'r3-choices-65646')
      assertClean(info, '普通模式 65646 选项')
    } finally {
      await context.close()
    }
  }

  /* 67669：多组选项 + 无导出选项的 kind2 beat 不渲染 */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#story/67669/2/${release}`, { waitUntil: 'load' })
      await waitForReader(page, { questName: '金碟游乐场的新节目' })
      await waitForLocator(page, ['已定位到指定行', '第 3 行'])
      const box2 = page.locator('.sr-choice[data-beat-index="2"] [data-testid="choice-options"]')
      await box2.waitFor({ state: 'visible', timeout: 10000 })
      const opts2 = await box2
        .locator('[data-testid="choice-option"]')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(
        JSON.stringify(opts2) === JSON.stringify(['知道了！', '确认至今为止收集到的证词及证据', '取消']),
        '真实 67669：beat2 显示 3 个选项',
        JSON.stringify(opts2),
      )
      await page.goto(`${baseUrl}#story/67669/126/${release}`, { waitUntil: 'load' })
      await waitForReader(page, { questName: '金碟游乐场的新节目' })
      await waitForLocator(page, ['已定位到指定行', '第 127 行'])
      const box126 = page.locator('.sr-choice[data-beat-index="126"] [data-testid="choice-options"]')
      await box126.waitFor({ state: 'visible', timeout: 10000 })
      const opts126 = await box126
        .locator('[data-testid="choice-option"]')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(JSON.stringify(opts126) === JSON.stringify(['是', '否']), '真实 67669：beat126 显示第 2 组选项「是」「否」', JSON.stringify(opts126))
      await page.goto(`${baseUrl}#story/67669/143/${release}`, { waitUntil: 'load' })
      await waitForReader(page, { questName: '金碟游乐场的新节目' })
      await waitForLocator(page, ['已定位到指定行', '第 144 行'])
      await sleep(500)
      const beat143ChoiceCount = await page.locator('.sr-choice[data-beat-index="143"]').count()
      const beat143OptionsCount = await page
        .locator('.sr-choice[data-beat-index="143"] [data-testid="choice-options"]')
        .count()
      const allChoiceOptions = await page
        .locator('[data-testid="choice-options"]')
        .evaluateAll((els) => els.map((el) => el.getAttribute('data-beat')))
      const beat143Info = await page.evaluate(() => {
        const nodes = Array.from(document.querySelectorAll('[data-beat-index]'))
          .map((el) => ({ index: el.getAttribute('data-beat-index'), cls: el.className }))
          .filter((item) => item.index && Number(item.index) >= 140 && Number(item.index) <= 146)
        return nodes
      })
      check(
        beat143ChoiceCount === 1 &&
          beat143OptionsCount === 0 &&
          JSON.stringify(allChoiceOptions) === JSON.stringify(['2', '126']),
        '67669 未导出选项的 kind2 beat143 不渲染选项节点；选项只在 beat2/126',
        JSON.stringify({ beat143ChoiceCount, beat143OptionsCount, allChoiceOptions, beat143Info }),
      )
      assertClean(info, '67669 多组选项与缺省')
    } finally {
      await context.close()
    }
  }

  /* 66057：真实无 choices 文件（404）→ 静默降级，正文/定位正常，无选项无错误 */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    const { page, info } = await newTestPage(context)
    try {
      const notFoundPromise = page.waitForResponse(
        (r) =>
          r.request().method() === 'GET' &&
          requestPathOf(r.url()) === `/story/choices/${release}/66057.json` &&
          r.status() === 404,
        { timeout: 20000 },
      )
      await page.goto(`${baseUrl}#story/66057/73/${release}`, { waitUntil: 'load' })
      const notFound = await notFoundPromise.catch(() => null)
      check(!!notFound && notFound.status() === 404, '66057 实际请求 choices 包并收到 404')
      await waitForReader(page, { questName: '逃离中央堡' })
      await waitForLocator(page, ['已定位到指定行', '第 74 行'])
      await sleep(400)
      check((await page.locator('[data-testid="choice-options"]').count()) === 0, '无 choices 包：不渲染选项节点')
      check((await page.locator('.sr-choices').count()) === 0, '无 choices 包：不渲染选项容器')
      const questionText = normalizeWhitespace(
        await page.locator('.sr-choice[data-beat-index="73"] .sr-text').innerText(),
      )
      check(questionText.includes('要再次突入帝国中央堡吗？'), '无 choices 包：kind2 题干与正文完整保留', questionText)
      check(
        (await page.locator('.sr-error, [data-testid="reader-progress-locked"]').count()) === 0,
        '无 choices 包：不出现错误态/锁定态',
      )
      const textCount = await page.locator('.sr-article .sr-text').count()
      check(textCount > 0, '无 choices 包：正文行正常渲染')
      assertClean(info, '无包 66057 降级（404 资源日志）', [/Failed to load resource: the server responded with a status of 404/i])
    } finally {
      await context.close()
    }
  }

  /* 65637 损坏 choices JSON：静默无选项；正文正常，无错误 */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    const pattern = `**/story/choices/${release}/65637.json`
    const badHandler = async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json; charset=utf-8',
        body: '{"release": broken-json',
      })
    }
    await context.route(pattern, badHandler)
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#story/${R3_QUEST}/4/${release}`, { waitUntil: 'load' })
      await waitForReader(page, { questName: completedQuest.name })
      await waitForLocator(page, ['已定位到指定行', '第 5 行'])
      await sleep(500)
      check((await page.locator('[data-testid="choice-options"]').count()) === 0, '损坏 choices JSON：静默不渲染选项')
      check(
        normalizeWhitespace(await page.locator('.sr-choice[data-beat-index="3"] .sr-text').innerText()).includes(
          '你想要加入双剑师行会吗？',
        ),
        '损坏 choices JSON：kind2 题干与正文正常',
      )
      check((await page.locator('.sr-article .sr-text').count()) > 0, '损坏 choices JSON：正文行正常渲染')
      check((await page.locator('.sr-error').count()) === 0, '损坏 choices JSON：无错误态')
      assertClean(info, '损坏 choices JSON 降级')
    } finally {
      await context.close()
    }
  }
}

async function runRound3Storage(browser, fixture) {
  console.log('\n  ── 禁用/损坏/非法进度存储容错 ──')
  const { release } = fixture

  /* ---- S1：localStorage 完全不可用（getItem/setItem/removeItem 抛错）→ 内存模式仍可用，刷新回默认 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await context.addInitScript(() => {
      const fail = () => {
        throw new DOMException('storage blocked (e2e)', 'SecurityError')
      }
      try {
        Object.defineProperty(Storage.prototype, 'getItem', { configurable: true, value: fail })
        Object.defineProperty(Storage.prototype, 'setItem', { configurable: true, value: fail })
        Object.defineProperty(Storage.prototype, 'removeItem', { configurable: true, value: fail })
      } catch {
        /* ignore */
      }
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      check((await page.locator('[data-testid="progress-toggle"]').getAttribute('aria-pressed')) === 'false', '禁用存储：默认普通模式（enabled=false）')
      check(
        normalizeWhitespace(await page.locator('[data-testid="directory-stats"]').innerText()) ===
          `共 ${fixture.catalog.chapters.length} 章 · ${fixture.questById.size.toLocaleString()} 个任务`,
        '禁用存储：目录/统计正常显示全库',
      )
      await searchExplore(page, '雪绒花商会')
      const hitMark = page.locator('.ex-hit-mark[data-quest-id="65637"]').first()
      await hitMark.waitFor({ state: 'visible', timeout: 8000 })
      await hitMark.click()
      await sleep(250)
      check((await hitMark.getAttribute('data-completed')) === 'true', '禁用存储：普通模式标记完成在内存生效')
      const postRespPromise = page.waitForResponse(
        (r) => r.request().method() === 'POST' && isSearchResponse(r),
        { timeout: 25000 },
      )
      await page.locator('[data-testid="progress-toggle"]').click()
      const postResp = await postRespPromise
      const postBody = await postResp.json().catch(() => null)
      const postReq = postResp.request()
      const reqBody = parsePostBody({ postData: postReq.postData() })
      check(
        !!reqBody && JSON.stringify(reqBody.questIds) === JSON.stringify([R3_QUEST]),
        '禁用存储：内存完成集仍驱动 POST questIds=[65637]',
        postReq.postData(),
      )
      await waitScopeResultsSettled(page)
      check(
        postResp.status() === 200 &&
          postBody &&
          (await page.locator('.ex-hit').count()) === postBody.items.length &&
          (await page.locator('.ex-hit-quest').evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))).every((text) =>
            text.includes('#65637'),
          ),
        '禁用存储：限制模式在内存中正常隔离 65637',
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="progress-meta"]').innerText()) === '已完成 1 个任务',
        '禁用存储：进度条显示内存完成数 1',
      )
      await page.reload({ waitUntil: 'load' })
      await waitExploreReady(page)
      check(
        (await page.locator('[data-testid="progress-toggle"]').getAttribute('aria-pressed')) === 'false' &&
          (await page.locator('[data-testid="directory-stats"]').innerText()).includes('共 265 章'),
        '禁用存储：刷新后回默认普通模式（不崩溃、不残留限制）',
      )
      await searchExplore(page, '双剑师')
      const fullQuests = await page
        .locator('.ex-hit-quest')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(fullQuests.length > 0 && fullQuests.some((text) => !text.includes('#65637')), '禁用存储：刷新后普通 GET 全库结果正常')
      check(round3Requests(info, SEARCH_PATH, 'GET').length >= 1, '禁用存储：普通模式仍使用 GET')
      // composables/dark.ts 已修复：存储被禁时改用无存储主题状态，不再产生 VueUse console.error；
      // 因此禁用存储场景同样严格断言无 pageerror / 无任何控制台错误。
      assertClean(info, '禁用存储容错')
    } finally {
      await context.close()
    }
  }

  /* ---- S2：损坏进度 JSON → 回默认普通模式；之后开启写回合法 schema ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, { [R3_PROGRESS_KEY]: '{broken-json' })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      check(
        (await page.locator('[data-testid="progress-toggle"]').getAttribute('aria-pressed')) === 'false' &&
          (await page.locator('[data-testid="directory-stats"]').innerText()).includes('共 265 章'),
        '损坏进度 JSON：回退普通模式与全库目录',
      )
      await searchExplore(page, '双剑师')
      check((await page.locator('.ex-hit').count()) > 0, '损坏进度 JSON：普通 GET 检索正常')
      await page.locator('[data-testid="progress-toggle"]').click()
      await waitScopeResultsSettled(page)
      const stored = await getStoredJson(page, R3_PROGRESS_KEY)
      check(
        stored.value?.version === 1 &&
          stored.value?.enabled === true &&
          stored.value?.byRelease &&
          typeof stored.value.byRelease === 'object',
        '损坏进度 JSON：开启后写回合法 schema（enabled=true）',
        stored.raw,
      )
      await page.locator('[data-testid="results-progress-empty"]').waitFor({ state: 'visible', timeout: 8000 })
      check(
        normalizeWhitespace(await page.locator('[data-testid="results-progress-empty"] .ex-state-title').innerText()) ===
          '已完成范围内还没有可检索的剧情',
        '损坏进度 JSON：开启后按空完成集限流（不回退全库）',
      )
      assertClean(info, '损坏进度 JSON 容错')
    } finally {
      await context.close()
    }
  }

  /* ---- S3：非法字段/条目清洗（仅保留合法正安全整数，去重升序） ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [R3_PROGRESS_KEY]: JSON.stringify({
        version: 1,
        enabled: true,
        byRelease: {
          [release]: [R3_QUEST, 'bad', 0, -1, 65637.5, 65637, R3_QUEST],
          'bad release!': [R3_QUEST],
          'old-release-e2e': [R3_INCOMPLETE_QUEST],
        },
      }),
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      check(true, '非法完成项被清洗：当前 release 仅保留合法去重后的 [65637]')
      await searchInScope(page, '双剑师')
      const posts = round3Requests(info, SEARCH_PATH, 'POST')
      check(posts.length === 1, '清洗后限流检索使用 POST')
      const reqBody = parsePostBody(posts[0])
      check(
        !!reqBody && JSON.stringify(reqBody.questIds) === JSON.stringify([R3_QUEST]),
        '清洗后 POST body questIds=[65637]（无非法/重复/旧 release 值）',
        posts[0].postData,
      )
      check((await page.locator('.ex-hit').count()) === 10, '清洗后仍返回 65637 的 10 条限定结果')
      assertClean(info, '非法进度字段清洗')
    } finally {
      await context.close()
    }
  }

	  /* ---- S4：合法但未知任务 ID 进入 POST → 400 bad_quest_ids 错误态，不 GET 回退；退出后恢复 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [R3_PROGRESS_KEY]: progressStorageValue(true, { [release]: [R3_QUEST, 999999] }),
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 2 个任务'),
        null,
        { timeout: 10000 },
      )
      const errPromise = page.waitForResponse(
        (r) => r.request().method() === 'POST' && isSearchResponse(r) && r.status() === 400,
        { timeout: 25000 },
      )
      await page.locator('#ex-q').fill('双剑师')
      await page.locator('.ex-submit').click()
      const errResp = await errPromise
      const errBody = await errResp.json().catch(() => null)
      const reqBody = parsePostBody({ postData: errResp.request().postData() })
      check(
        !!reqBody && JSON.stringify(reqBody.questIds) === JSON.stringify([R3_QUEST, 999999]),
        '未知任务 ID 随 POST questIds 提交（升序）',
        errResp.request().postData(),
      )
      check(errResp.status() === 400 && errBody?.code === 'bad_quest_ids', '未知任务 ID 被后端 400 bad_quest_ids 拒绝')
      const errState = page.locator('[data-testid="results-progress-error"]')
      await errState.waitFor({ state: 'visible', timeout: 15000 })
      check(
        normalizeWhitespace(await errState.locator('.ex-state-title').innerText()) === '已完成范围无效',
        '未知任务 ID：限制模式显示「已完成范围无效」错误态',
      )
      check(
        (await errState.locator('[data-testid="results-progress-reload"]').count()) === 1 &&
          (await errState.locator('[data-testid="results-progress-exit"]').count()) === 1,
        '未知任务 ID 错误态提供重新载入目录/退出只看已完成',
      )
      check(round3Requests(info, SEARCH_PATH, 'GET').length === 0, '未知任务 ID 错误态不回退 GET 全库')
      const getRespPromise = page.waitForResponse(
        (r) => r.request().method() === 'GET' && isSearchResponse(r),
        { timeout: 25000 },
      )
      await page.locator('[data-testid="results-progress-exit"]').click()
      const getResp = await getRespPromise
      const getBody = await getResp.json().catch(() => null)
      await waitScopeResultsSettled(page)
      check(
        getResp.status() === 200 && getBody && getBody.total > 0 && (await page.locator('.ex-hit').count()) > 0,
        '未知任务 ID 错误后点退出恢复普通 GET 检索',
      )
      check(
        (await page.locator('[data-testid="progress-toggle"]').getAttribute('aria-pressed')) === 'false',
        '退出后开关关闭',
      )
      assertClean(info, '未知任务 ID 进度错误恢复', [/Failed to load resource: the server responded with a status of 400/i])
    } finally {
      await context.close()
    }
  }
}

async function runRound3Race(browser, fixture) {
  console.log('\n  ── 切换竞态：挂起旧请求不闪现/不覆盖新范围 ──')
  const { release } = fixture

  /* ---- R1：普通 GET 在途 → 开启只看已完成 → 挂起旧 GET 释放后仍为限定结果 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedProgress(context, { enabled: false, byRelease: { [release]: [R3_QUEST] } })
    const searchRoute = `**${SEARCH_PATH}*`
    let releaseHeld = null
    const held = new Promise((resolve) => {
      releaseHeld = resolve
    })
    let heldOnce = false
    const holdHandler = async (route) => {
      const req = route.request()
      if (!heldOnce && req.method() === 'GET' && requestPathOf(req.url()) === SEARCH_PATH) {
        heldOnce = true
        await held
        await route.continue().catch(() => {})
        return
      }
      await route.continue().catch(() => {})
    }
    await context.route(searchRoute, holdHandler)
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      await page.evaluate(() => {
        window.__r3Leaks = []
        const scan = () => {
          for (const el of document.querySelectorAll('.ex-hit-quest')) {
            const text = (el.textContent || '').trim()
            if (text && !text.includes('#65637') && !window.__r3Leaks.includes(text)) window.__r3Leaks.push(text)
          }
        }
        window.__r3Scan = scan
        new MutationObserver(scan).observe(document.body, { childList: true, subtree: true, characterData: true })
      })
      const getReqPromise = page.waitForRequest(
        (req) => req.method() === 'GET' && requestPathOf(req.url()) === SEARCH_PATH,
        { timeout: 10000 },
      )
      await page.locator('#ex-q').fill('双剑师')
      await page.locator('.ex-submit').click()
      const getReq = await getReqPromise
      check(requestQueryOf({ url: getReq.url() }).get('q') === '双剑师' && heldOnce === true, '竞态 R1：普通 GET 全库请求已发出并挂起')
      const postRespPromise = page.waitForResponse(
        (r) => r.request().method() === 'POST' && isSearchResponse(r),
        { timeout: 25000 },
      )
      await page.locator('[data-testid="progress-toggle"]').click()
      const postResp = await postRespPromise
      const postBody = await postResp.json().catch(() => null)
      await waitScopeResultsSettled(page)
      check(
        postBody && postBody.total === 10 && (await page.locator('.ex-hit').count()) === 10,
        '竞态 R1：开启后立即 POST [65637] 并渲染限定 10 条结果',
        JSON.stringify(postBody),
      )
      const restrictedQuests = await page
        .locator('.ex-hit-quest')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(restrictedQuests.every((text) => text.includes('#65637')), '竞态 R1：开启后当前结果全部限定 65637')
      releaseHeld()
      await sleep(900)
      await page.evaluate(() => window.__r3Scan && window.__r3Scan())
      const leaks = await page.evaluate(() => window.__r3Leaks || [])
      check(leaks.length === 0, '竞态 R1：挂起的旧 GET 全库响应未泄露/未闪现', JSON.stringify(leaks.slice(0, 5)))
      const finalQuests = await page
        .locator('.ex-hit-quest')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(
        finalQuests.length === 10 && finalQuests.every((text) => text.includes('#65637')),
        '竞态 R1：释放旧 GET 后仍保持限定结果',
      )
      check(
        parseHashQuery(page).get('q') === '双剑师' &&
          (await page.locator('[data-testid="progress-toggle"]').getAttribute('aria-pressed')) === 'true',
        '竞态 R1：URL q 与开关状态正确',
      )
      check(
        round3Requests(info, SEARCH_PATH, 'POST').length === 1 &&
          round3Requests(info, SEARCH_PATH, 'GET').length === 1,
        '竞态 R1：请求记录 GET×1（旧）+ POST×1（新）',
        JSON.stringify(round3Requests(info, SEARCH_PATH).map((entry) => entry.method)),
      )
      const stored = await getStoredJson(page, R3_PROGRESS_KEY)
      check(stored.value?.enabled === true, '竞态 R1：开启状态已持久化')
      assertClean(info, '竞态 R1 普通→限定', [/Failed to fetch/i, /NetworkError/i, /aborted/i, /Failed to load resource/i])
    } finally {
      await context.close()
    }
  }

  /* ---- R2：限定 POST 在途 → 目录撤销已完成任务 → 空集 POST []；挂起旧 POST 释放不覆盖 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedProgress(context, { enabled: true, byRelease: { [release]: [R3_QUEST] } })
    const searchRoute = `**${SEARCH_PATH}*`
    let releaseHeld = null
    const held = new Promise((resolve) => {
      releaseHeld = resolve
    })
    let heldOnce = false
    const holdHandler = async (route) => {
      const req = route.request()
      if (!heldOnce && req.method() === 'POST' && requestPathOf(req.url()) === SEARCH_PATH) {
        heldOnce = true
        await held
        await route.continue().catch(() => {})
        return
      }
      await route.continue().catch(() => {})
    }
    await context.route(searchRoute, holdHandler)
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      await page.evaluate(() => {
        window.__r3Leaks = []
        const scan = () => {
          for (const el of document.querySelectorAll('.ex-hit-quest')) {
            const text = (el.textContent || '').trim()
            if (text && !window.__r3Leaks.includes(text)) window.__r3Leaks.push(text)
          }
        }
        window.__r3Scan = scan
        new MutationObserver(scan).observe(document.body, { childList: true, subtree: true, characterData: true })
      })
      await page.locator('#ex-dir-filter').fill('双剑师')
      await sleep(250)
      const qmark = page.locator('.ex-quest-row[data-quest-id="65637"] .ex-mark-btn[data-testid="quest-mark"]')
      await qmark.waitFor({ state: 'visible', timeout: 8000 })
      const postReqPromise = page.waitForRequest(
        (req) => req.method() === 'POST' && requestPathOf(req.url()) === SEARCH_PATH,
        { timeout: 10000 },
      )
      await page.locator('#ex-q').fill('双剑师')
      await page.locator('.ex-submit').click()
      const firstPostReq = await postReqPromise
      const firstBody = parsePostBody({ postData: firstPostReq.postData() })
      check(
        !!firstBody && JSON.stringify(firstBody.questIds) === JSON.stringify([R3_QUEST]) && heldOnce === true,
        '竞态 R2：首个限定 POST [65637] 已发出并挂起',
      )
      const emptyRespPromise = page.waitForResponse((r) => {
        if (r.request().method() !== 'POST' || !isSearchResponse(r)) return false
        const payload = parsePostBody({ postData: r.request().postData() })
        return Array.isArray(payload?.questIds) && payload.questIds.length === 0
      }, { timeout: 25000 })
      await qmark.click()
      const emptyResp = await emptyRespPromise
      const emptyBody = await emptyResp.json().catch(() => null)
      await waitScopeResultsSettled(page)
      check(emptyResp.status() === 200 && emptyBody && emptyBody.total === 0, '竞态 R2：撤销完成立即 POST [] 返回空')
      await page.locator('[data-testid="results-progress-empty"]').waitFor({ state: 'visible', timeout: 8000 })
      check(
        normalizeWhitespace(await page.locator('[data-testid="results-progress-empty"] .ex-state-title').innerText()) ===
          '已完成范围内还没有可检索的剧情',
        '竞态 R2：撤销后进入空集指引',
      )
      releaseHeld()
      await sleep(900)
      await page.evaluate(() => window.__r3Scan && window.__r3Scan())
      const leaks = await page.evaluate(() => window.__r3Leaks || [])
      check(leaks.length === 0, '竞态 R2：挂起的旧限定 POST 结果未泄露/未闪现', JSON.stringify(leaks.slice(0, 5)))
      check((await page.locator('.ex-hit').count()) === 0, '竞态 R2：释放旧 POST 后保持空集')
      const stored = await getStoredJson(page, R3_PROGRESS_KEY)
      check(
        stored.value?.enabled === true && Array.isArray(stored.value?.byRelease?.[release]) && stored.value.byRelease[release].length === 0,
        '竞态 R2：撤销状态持久化 ids=[]',
        stored.raw,
      )
      check(round3Requests(info, SEARCH_PATH, 'GET').length === 0, '竞态 R2：全程无 GET 回退')
      assertClean(info, '竞态 R2 限定 POST 期间撤销', [/Failed to fetch/i, /NetworkError/i, /aborted/i, /Failed to load resource/i])
    } finally {
      await context.close()
    }
  }
}

/* ========================================================================== */
/* task-45 回归：限定关注统计隔离、跨 release 一致性、限定清空确认文案          */
/* ========================================================================== */

async function runRound3Task45Release(browser, fixture) {
  console.log('\n  ── task-45 release 一致性：Explore / 角色档案 / 阅读器切版 ──')
  const { release, completedQuest } = fixture
  const switchCatalogRoute = `**/story/${R3_SWITCH_RELEASE}/catalog.json`
  const switchChoicesRoute = `**/story/choices/${R3_SWITCH_RELEASE}/${R3_QUEST}.json`
  const switchQuestRoute = `**/story/${R3_SWITCH_RELEASE}/quests/${R3_QUEST}.json`
  const manifestRoute = '**/story/manifest.json'

  /* ---- R1：Explore 限定模式 409 → 强制重载切到 release B（空完成集）→ 只发送 B+[]，不沿用 A ID/内容 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedProgress(context, {
      enabled: true,
      byRelease: { [release]: [R3_QUEST], [R3_SWITCH_RELEASE]: [] },
    })
    let manifestRequests = 0
    let releaseSwitchGate = null
    let markSwitchManifestSeen = null
    const switchGate = new Promise((resolve) => {
      releaseSwitchGate = resolve
    })
    const switchManifestSeen = new Promise((resolve) => {
      markSwitchManifestSeen = resolve
    })
    await context.route(manifestRoute, async (route) => {
      manifestRequests += 1
      if (manifestRequests === 1) {
        await route.continue()
        return
      }
      if (manifestRequests === 2) {
        markSwitchManifestSeen()
        await switchGate
      }
      await r3FulfillJson(route, R3_SWITCH_MANIFEST)
    })
    await context.route(switchCatalogRoute, (route) => r3FulfillJson(route, fixture.catalog))
    const searchPostBodies = []
    let fulfilled409 = false
    await context.route(`**${SEARCH_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() === 'POST' && requestPathOf(req.url()) === SEARCH_PATH) {
        const payload = parsePostBody({ postData: req.postData() })
        searchPostBodies.push(payload)
        if (!fulfilled409 && payload?.release === release) {
          fulfilled409 = true
          await r3FulfillJson(
            route,
            { message: 'release 已过期或不匹配（e2e release switch）', code: 'stale_release' },
            409,
          )
          return
        }
        if (payload?.release === R3_SWITCH_RELEASE) {
          const pageNumber = Number(requestQueryOf({ url: req.url() }).get('page') || '1') || 1
          await r3FulfillJson(route, {
            release: R3_SWITCH_RELEASE,
            version: R3_SWITCH_VERSION,
            total: 0,
            page: pageNumber,
            items: [],
          })
          return
        }
      }
      await route.continue()
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="directory-stats"]').innerText()) ===
          '只看已完成 · 1 章 · 1 个任务',
        '切版前：Explore 按 release A 完成集显示 1 章 1 任务',
      )
      await page.locator('#ex-q').fill('双剑师')
      const staleRespPromise = page.waitForResponse(
        (r) => r.request().method() === 'POST' && isSearchResponse(r) && r.status() === 409,
        { timeout: 20000 },
      )
      await page.locator('.ex-submit').click()
      const staleResp = await staleRespPromise
      check(staleResp.status() === 409, 'Explore 首次限定 POST 收到 409 stale_release（测试注入）')
      await switchManifestSeen
      await page.waitForFunction(
        () => document.querySelector('.ex')?.getAttribute('data-progress-scope-ready') === 'false',
        null,
        { timeout: 10000 },
      )
      const blocked = await page.evaluate(() => {
        const root = document.querySelector('.ex')
        return {
          scopeReady: root?.getAttribute('data-progress-scope-ready'),
          completedOnly: root?.getAttribute('data-completed-only'),
          progressRelease: root?.getAttribute('data-progress-release'),
          manifestRelease: root?.getAttribute('data-manifest-release'),
          hits: document.querySelectorAll('.ex-hit').length,
          chapters: document.querySelectorAll('.ex-chapter').length,
          progressEmpty: document.querySelectorAll('.ex-progress-empty').length,
        }
      })
      check(
        blocked.scopeReady === 'false' &&
          blocked.completedOnly === 'true' &&
          blocked.progressRelease === release &&
          blocked.manifestRelease !== release,
        '切版重载挂起：data-progress-scope-ready=false，旧绑定 release 与当前 manifest 不一致',
        JSON.stringify(blocked),
      )
      check(
        blocked.hits === 0 && blocked.chapters === 0 && blocked.progressEmpty > 0,
        '切版重载挂起：旧结果/旧章节清空并显示未就绪指引',
        JSON.stringify(blocked),
      )
      await sleep(400)
      check(
        info.requestLog.filter((entry) => requestPathOf(entry.url) === SEARCH_PATH).length === 1,
        '切版重载挂起：scope-ready=false 期间不发任何搜索 GET/POST',
        JSON.stringify(info.requestLog.filter((entry) => requestPathOf(entry.url) === SEARCH_PATH).map((entry) => entry.method)),
      )
      check(
        round3Requests(info, CHARACTERS_PATH, 'GET').length === 0 &&
          round3Requests(info, CHARACTERS_PATH, 'POST').length === 0,
        '切版重载挂起：不发角色请求',
      )
      releaseSwitchGate()
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 0 个任务'),
        null,
        { timeout: 20000 },
      )
      await waitScopeResultsSettled(page)
      await page.locator('[data-testid="results-progress-empty"]').waitFor({ state: 'visible', timeout: 10000 })
      await sleep(350)
      check(
        searchPostBodies.length === 2,
        'release 切换：恰好 2 次 POST（A 409 + B 重跑）',
        JSON.stringify(searchPostBodies),
      )
      check(
        searchPostBodies[0]?.release === release &&
          JSON.stringify(searchPostBodies[0]?.questIds) === JSON.stringify([R3_QUEST]),
        '切版前 POST 使用 release A + A 完成集 [65637]',
        JSON.stringify(searchPostBodies[0]),
      )
      check(
        searchPostBodies[1]?.release === R3_SWITCH_RELEASE &&
          Array.isArray(searchPostBodies[1]?.questIds) &&
          searchPostBodies[1].questIds.length === 0,
        '切版后 POST 使用 release B + B 空完成集（不含旧 A ID）',
        JSON.stringify(searchPostBodies[1]),
      )
      check(round3Requests(info, SEARCH_PATH, 'GET').length === 0, 'release 切换全程无 GET 回退')
      check(
        manifestRequests >= 2 &&
          round3Requests(info, `/story/${R3_SWITCH_RELEASE}/catalog.json`).length >= 1,
        'release 切换重新载入 manifest 并请求 B catalog',
        JSON.stringify({ manifestRequests, log: info.requestLog.map((entry) => requestPathOf(entry.url)).filter((p) => p.startsWith('/story/') || p.startsWith('/api/')) }),
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="progress-meta"]').innerText()) === '已完成 0 个任务',
        '切版后进度条显示 B 的完成数 0',
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="directory-stats"]').innerText()) ===
          '只看已完成 · 0 章 · 0 个任务',
        '切版后目录统计 0 章 0 任务（无旧 A 数据）',
      )
      const readyAttrs = await page.evaluate(() => {
        const root = document.querySelector('.ex')
        return {
          scopeReady: root?.getAttribute('data-progress-scope-ready'),
          completedOnly: root?.getAttribute('data-completed-only'),
          progressRelease: root?.getAttribute('data-progress-release'),
          manifestRelease: root?.getAttribute('data-manifest-release'),
        }
      })
      check(
        readyAttrs.scopeReady === 'true' &&
          readyAttrs.completedOnly === 'true' &&
          readyAttrs.progressRelease === R3_SWITCH_RELEASE &&
          readyAttrs.manifestRelease === R3_SWITCH_RELEASE,
        '切版恢复后：scope-ready=true 且 progress-release 与 manifest-release 同为 release B',
        JSON.stringify(readyAttrs),
      )
      const dirEmpty = page.locator('[data-testid="directory-progress-empty"]')
      await dirEmpty.waitFor({ state: 'visible', timeout: 8000 })
      check(
        normalizeWhitespace(await dirEmpty.locator('.ex-state-title').innerText()) ===
          '已完成范围内还没有可浏览的剧情',
        '切版后目录进入空集指引',
      )
      const emptyState = page.locator('[data-testid="results-progress-empty"]')
      check(
        normalizeWhitespace(await emptyState.locator('.ex-state-title').innerText()) ===
          '已完成范围内还没有可检索的剧情',
        '切版后检索进入空集指引（未回退全库）',
      )
      const bodyText = normalizeWhitespace(await page.locator('body').innerText())
      check(!bodyText.includes(completedQuest.name), '切版后不显示旧 release 的已完成任务', completedQuest.name)
      const stored = await getStoredJson(page, R3_PROGRESS_KEY)
      check(
        JSON.stringify(stored.value?.byRelease?.[release] || []) === JSON.stringify([R3_QUEST]) &&
          Array.isArray(stored.value?.byRelease?.[R3_SWITCH_RELEASE]) &&
          stored.value.byRelease[R3_SWITCH_RELEASE].length === 0,
        '切版不破坏各 release 独立完成集（A 保留、B 为空）',
        stored.raw,
      )
      check(parseHashQuery(page).get('q') === '双剑师', '切版重跑保留 URL q')
      assertClean(info, 'task45 Explore release 切换', [/Failed to load resource: the server responded with a status of 409/i])
    } finally {
      if (releaseSwitchGate) releaseSwitchGate()
      await context.close()
    }
  }

  /* ---- R2：CharacterBrowser 限定模式 409 → 切到 release B → 只 POST B+[]，不显示旧 A 角色/统计 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [R3_PROGRESS_KEY]: progressStorageValue(true, {
        [release]: [R3_QUEST],
        [R3_SWITCH_RELEASE]: [],
      }),
      'ffxiv.characters.v1': JSON.stringify({
        version: 1,
        favorites: [
          { name: '隆沃尔德', lines: 30, quests: 4, release, version: fixture.version, savedAt: 1700000000001 },
          { name: '阿尔菲诺', lines: 6643, quests: 533, release, version: fixture.version, savedAt: 1700000000002 },
        ],
      }),
    })
    let manifestRequests = 0
    let releaseCharGate = null
    let markCharManifestSeen = null
    const charGate = new Promise((resolve) => {
      releaseCharGate = resolve
    })
    const charManifestSeen = new Promise((resolve) => {
      markCharManifestSeen = resolve
    })
    await context.route(manifestRoute, async (route) => {
      manifestRequests += 1
      if (manifestRequests === 1) {
        await route.continue()
        return
      }
      if (manifestRequests === 2) {
        markCharManifestSeen()
        await charGate
      }
      await r3FulfillJson(route, R3_SWITCH_MANIFEST)
    })
    await context.route(switchCatalogRoute, (route) => r3FulfillJson(route, fixture.catalog))
    const charPostBodies = []
    let char409Done = false
    await context.route(`**${CHARACTERS_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() === 'POST' && requestPathOf(req.url()) === CHARACTERS_PATH) {
        const payload = parsePostBody({ postData: req.postData() })
        charPostBodies.push(payload)
        if (!char409Done && payload?.release === release) {
          char409Done = true
          await r3FulfillJson(
            route,
            { message: 'release 已过期或不匹配（e2e release switch）', code: 'stale_release' },
            409,
          )
          return
        }
        if (payload?.release === R3_SWITCH_RELEASE) {
          const pageNumber = Number(requestQueryOf({ url: req.url() }).get('page') || '1') || 1
          await r3FulfillJson(route, {
            release: R3_SWITCH_RELEASE,
            version: R3_SWITCH_VERSION,
            total: 0,
            page: pageNumber,
            items: [],
          })
          return
        }
      }
      await route.continue()
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      const entry = page.locator('.ex-char-entry[data-testid="character-entry"]')
      await entry.waitFor({ state: 'visible', timeout: 8000 })
      const firstRespPromise = page.waitForResponse(
        (r) => r.request().method() === 'POST' && requestPathOf(r.url()) === CHARACTERS_PATH && r.status() === 409,
        { timeout: 20000 },
      )
      const secondRespPromise = page.waitForResponse(
        (r) => r.request().method() === 'POST' && requestPathOf(r.url()) === CHARACTERS_PATH && r.status() === 200,
        { timeout: 25000 },
      )
      await entry.click()
      const firstResp = await firstRespPromise
      check(firstResp.status() === 409, '角色档案：首次限定 POST 收到 409 stale_release（测试注入）')
      await charManifestSeen
      await page.waitForFunction(
        () => document.querySelector('.char-dialog')?.getAttribute('data-progress-scope-ready') === 'false',
        null,
        { timeout: 10000 },
      )
      const charBlocked = await page.evaluate(() => {
        const dialog = document.querySelector('.char-dialog')
        return {
          scopeReady: dialog?.getAttribute('data-progress-scope-ready'),
          completedOnly: dialog?.getAttribute('data-completed-only'),
          progressRelease: dialog?.getAttribute('data-progress-release'),
          manifestRelease: dialog?.getAttribute('data-manifest-release'),
          rows: document.querySelectorAll('.char-row').length,
          favRows: document.querySelectorAll('.char-fav-row').length,
          progressEmpty: document.querySelectorAll('.char-progress-empty').length,
          empty: document.querySelectorAll('.char-empty').length,
        }
      })
      check(
        charBlocked.scopeReady === 'false' &&
          charBlocked.completedOnly === 'true' &&
          charBlocked.progressRelease === release &&
          charBlocked.manifestRelease !== release,
        '角色档案切版挂起：data-progress-scope-ready=false，绑定 release 与 manifest 不一致',
        JSON.stringify(charBlocked),
      )
      check(
        charBlocked.rows === 0 && charBlocked.favRows === 0 && charBlocked.empty > 0,
        '角色档案切版挂起：旧角色/旧关注清空并显示未就绪指引',
        JSON.stringify(charBlocked),
      )
      await sleep(400)
      check(
        charPostBodies.length === 1 &&
          round3Requests(info, CHARACTERS_PATH, 'GET').length === 0,
        '角色档案切版挂起：scope-ready=false 期间不发 GET/POST 请求',
        JSON.stringify({ charPostBodies: charPostBodies.length, log: info.requestLog.filter((entry) => requestPathOf(entry.url) === CHARACTERS_PATH).map((entry) => entry.method) }),
      )
      releaseCharGate()
      const secondResp = await secondRespPromise
      const secondBody = await secondResp.json().catch(() => null)
      check(
        secondResp.status() === 200 && secondBody && secondBody.total === 0 && secondBody.items.length === 0,
        '角色档案：409 后切到 release B 重跑并返回空',
        JSON.stringify(secondBody),
      )
      await page.waitForFunction(
        () => {
          const dialog = document.querySelector('.char-dialog')
          if (!dialog) return false
          if (document.querySelector('.char-loading')) return false
          return !!(document.querySelector('.char-empty, .char-list .char-row, .char-error, .char-progress-empty'))
        },
        null,
        { timeout: 15000 },
      )
      await sleep(200)
      check(
        charPostBodies.length === 2,
        '角色档案：release 切换恰好 2 次 POST（A 409 + B 重跑）',
        JSON.stringify(charPostBodies),
      )
      check(
        charPostBodies[0]?.release === release &&
          JSON.stringify(charPostBodies[0]?.questIds) === JSON.stringify([R3_QUEST]),
        '角色档案：切版前 POST 使用 release A + [65637]',
        JSON.stringify(charPostBodies[0]),
      )
      check(
        charPostBodies[1]?.release === R3_SWITCH_RELEASE &&
          Array.isArray(charPostBodies[1]?.questIds) &&
          charPostBodies[1].questIds.length === 0,
        '角色档案：切版后 POST 使用 release B + 空完成集（不含旧 A ID）',
        JSON.stringify(charPostBodies[1]),
      )
      check(round3Requests(info, CHARACTERS_PATH, 'GET').length === 0, '角色档案：release 切换全程无 GET 回退')
      check(
        manifestRequests >= 2 &&
          round3Requests(info, `/story/${R3_SWITCH_RELEASE}/catalog.json`).length >= 1,
        '角色档案：切版重新载入 manifest 并请求 B catalog',
      )
      const dialogText = normalizeWhitespace(await page.locator('.char-dialog').innerText())
      check(
        (await page.locator('.char-row').count()) === 0 &&
          !dialogText.includes('隆沃尔德') &&
          !dialogText.includes('阿尔菲诺'),
        '角色档案：切版后不显示旧 release 角色/缓存关注',
        dialogText.slice(0, 260),
      )
      check(
        normalizeWhitespace(await page.locator('.char-total').innerText()) === '只看已完成 · 共 0 位角色',
        '角色档案：切版后总数显示只看已完成 · 共 0 位角色',
        await page.locator('.char-total').innerText(),
      )
      const charEmpty = page.locator('.char-empty[data-testid="character-empty"]')
      await charEmpty.waitFor({ state: 'visible', timeout: 8000 })
      check(
        normalizeWhitespace(await charEmpty.innerText()).includes('已完成范围内还没有可查看的角色'),
        '角色档案：切版后进入空集指引',
        normalizeWhitespace(await charEmpty.innerText()).slice(0, 200),
      )
      check(
        (await page.locator('[data-testid="char-progress-exit"]').count()) >= 1,
        '角色档案：切版空态提供退出只看已完成',
      )
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 0 个任务'),
        null,
        { timeout: 10000 },
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="directory-stats"]').innerText()) ===
          '只看已完成 · 0 章 · 0 个任务',
        '角色档案切版同时更新 Explore 为 release B 空集（0 章 0 任务）',
        await page.locator('[data-testid="directory-stats"]').innerText(),
      )
      const charReadyAttrs = await page.evaluate(() => {
        const dialog = document.querySelector('.char-dialog')
        return {
          scopeReady: dialog?.getAttribute('data-progress-scope-ready'),
          completedOnly: dialog?.getAttribute('data-completed-only'),
          progressRelease: dialog?.getAttribute('data-progress-release'),
          manifestRelease: dialog?.getAttribute('data-manifest-release'),
        }
      })
      check(
        charReadyAttrs.scopeReady === 'true' &&
          charReadyAttrs.completedOnly === 'true' &&
          charReadyAttrs.progressRelease === R3_SWITCH_RELEASE &&
          charReadyAttrs.manifestRelease === R3_SWITCH_RELEASE,
        '角色档案切版恢复后：scope-ready=true 且 progress-release===manifest-release===release B',
        JSON.stringify(charReadyAttrs),
      )
      const bodyText = normalizeWhitespace(await page.locator('body').innerText())
      check(!bodyText.includes('如何加入双剑师行会'), '角色档案切版后 Explore/弹层不泄露旧 A 任务名')
      const stored = await getStoredJson(page, R3_PROGRESS_KEY)
      check(
        JSON.stringify(stored.value?.byRelease?.[release] || []) === JSON.stringify([R3_QUEST]) &&
          Array.isArray(stored.value?.byRelease?.[R3_SWITCH_RELEASE]) &&
          stored.value.byRelease[R3_SWITCH_RELEASE].length === 0,
        '角色档案切版后各 release 完成集保持隔离',
        stored.raw,
      )
      assertClean(info, 'task45 角色档案 release 切换', [/Failed to load resource: the server responded with a status of 409/i])
    } finally {
      if (releaseCharGate) releaseCharGate()
      await context.close()
    }
  }

  /* ---- R3：阅读器同任务切版：App readerKey 纳入 manifest.release → 重新挂载并加载 B 内容/choices ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    const questAResp = await fetchStoryJson(`story/${release}/quests/${R3_QUEST}.json`)
    const questA = questAResp.body
    if (!questA || !Array.isArray(questA.beats)) throw new Error('无法读取 65637 quest 数据用于 release 切换测试')
    const questB = {
      ...questA,
      name: `${completedQuest.name}（B版）`,
      beats: questA.beats.map((beat, index) =>
        index === 4 ? { ...beat, text: `${beat.text}（B版文本）` } : beat,
      ),
    }
    const choicesB = { release: R3_SWITCH_RELEASE, questId: R3_QUEST, lines: { 3: ['是', '否'] } }
    await seedProgress(context, {
      enabled: true,
      byRelease: { [release]: [R3_QUEST], [R3_SWITCH_RELEASE]: [R3_QUEST] },
    })
    let manifestCount = 0
    let bReleased = false
    let releaseManifestGate = null
    let markManifest2Seen = null
    const manifestGate = new Promise((resolve) => {
      releaseManifestGate = resolve
    })
    const manifest2Seen = new Promise((resolve) => {
      markManifest2Seen = resolve
    })
    await context.route(manifestRoute, async (route) => {
      manifestCount += 1
      if (manifestCount === 1) {
        await route.continue()
        return
      }
      if (manifestCount === 2) {
        markManifest2Seen()
        await manifestGate
        await r3FulfillJson(route, R3_SWITCH_MANIFEST)
        return
      }
      if (!bReleased) {
        await route.continue()
        return
      }
      await r3FulfillJson(route, R3_SWITCH_MANIFEST)
    })
    await context.route(switchCatalogRoute, (route) => r3FulfillJson(route, fixture.catalog))
    await context.route(switchQuestRoute, (route) => r3FulfillJson(route, questB))
    await context.route(switchChoicesRoute, (route) => r3FulfillJson(route, choicesB))
    let charPosts = 0
    await context.route(`**${CHARACTERS_PATH}*`, async (route) => {
      const req = route.request()
      if (req.method() === 'POST' && requestPathOf(req.url()) === CHARACTERS_PATH) {
        charPosts += 1
        if (charPosts === 1) {
          await r3FulfillJson(
            route,
            { message: 'release 已过期或不匹配（e2e release switch）', code: 'stale_release' },
            409,
          )
          return
        }
      }
      await route.continue()
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      const entry = page.locator('.ex-char-entry[data-testid="character-entry"]')
      await entry.waitFor({ state: 'visible', timeout: 8000 })
      const firstCharsRespP = page.waitForResponse(
        (r) => r.request().method() === 'POST' && requestPathOf(r.url()) === CHARACTERS_PATH && r.status() === 409,
        { timeout: 20000 },
      )
      await entry.click()
      await firstCharsRespP
      await manifest2Seen
      check(true, '阅读器切版：CharacterBrowser 409 触发目录强制重载并已挂起 release B manifest')
      await page.keyboard.press('Escape')
      await waitDialogClosed(page)
      await page.locator('[data-testid="progress-exit"]').click()
      await page.waitForFunction(
        () => document.querySelector('[data-testid="progress-toggle"]')?.getAttribute('aria-pressed') === 'false',
        null,
        { timeout: 8000 },
      )
      check(true, '阅读器切版：退出只看已完成，允许在目录重载挂起时以普通模式打开阅读器')
      await page.goto(`${baseUrl}#story/${R3_QUEST}`, { waitUntil: 'load' })
      await waitForReader(page, { questName: completedQuest.name })
      const aChoice = page.locator('.sr-choice[data-beat-index="3"] [data-testid="choice-options"]')
      await aChoice.waitFor({ state: 'visible', timeout: 10000 })
      check(
        normalizeWhitespace(await page.locator('#sr-quest-title').innerText()) === completedQuest.name,
        '切版前：阅读器以 release A 打开任务（A 版本标题）',
      )
      check(
        (await page.locator('.sr-root[data-testid="reader-root"]').getAttribute('data-progress-enabled')) === 'false',
        '切版前：阅读器处于普通模式（非限制模式）',
      )
      bReleased = true
      releaseManifestGate()
      await waitForReader(page, { questName: `${completedQuest.name}（B版）` })
      await page.locator('[data-testid="choice-options"]').waitFor({ state: 'visible', timeout: 15000 })
      await page.waitForFunction(
        () => document.querySelector('.sr-root')?.getAttribute('data-progress-bound') === 'true',
        null,
        { timeout: 15000 },
      )
      check(
        normalizeWhitespace(await page.locator('#sr-quest-title').innerText()) === `${completedQuest.name}（B版）`,
        'release 切换后 App readerKey 变化：阅读器重新挂载并展示 release B 任务标题',
      )
      const articleText = normalizeWhitespace(await page.locator('.sr-article').innerText())
      check(articleText.includes('（B版文本）'), 'release 切换后阅读器正文来自 B 版 quest（非沿用 A 内容）')
      const optionsB = await page
        .locator('.sr-choice[data-beat-index="3"] [data-testid="choice-option"]')
        .evaluateAll((els) => els.map((el) => (el.textContent || '').trim()))
      check(
        JSON.stringify(optionsB) === JSON.stringify(['是', '否']),
        'release 切换后 B 版 choices 正常加载（是/否）',
        JSON.stringify(optionsB),
      )
      const bCatalogReqs = info.requestLog.filter(
        (entry) => requestPathOf(entry.url) === `/story/${R3_SWITCH_RELEASE}/catalog.json`,
      )
      const bQuestReqs = info.requestLog.filter(
        (entry) => requestPathOf(entry.url) === `/story/${R3_SWITCH_RELEASE}/quests/${R3_QUEST}.json`,
      )
      const bChoicesReqs = info.requestLog.filter(
        (entry) => requestPathOf(entry.url) === `/story/choices/${R3_SWITCH_RELEASE}/${R3_QUEST}.json`,
      )
      check(
        bCatalogReqs.length >= 1 && bQuestReqs.length >= 1 && bChoicesReqs.length >= 1,
        'release 切换后阅读器重新请求 B 的 catalog/quest/choices',
        JSON.stringify({
          manifestCount,
          bCatalog: bCatalogReqs.length,
          bQuest: bQuestReqs.length,
          bChoices: bChoicesReqs.length,
        }),
      )
      check(
        (await page.locator('[data-testid="story-progress-gate"]').count()) === 0 &&
          (await page.locator('[data-testid="reader-progress-locked"]').count()) === 0,
        'release 切换后无 gate / 内部 locked 状态',
      )
      check(
        (await page.locator('.sr-root[data-testid="reader-root"]').getAttribute('data-progress-bound')) === 'true',
        'release 切换后阅读器绑定 release B（data-progress-bound=true）',
      )
      check(
        (await page.locator('.sr-root[data-testid="reader-root"]').getAttribute('data-progress-enabled')) === 'false',
        'release 切换后阅读器仍为普通模式（data-progress-enabled=false）',
      )
      await shot(page, 'r3-task45-release-switch-reader')
      assertClean(info, 'task45 阅读器 release 切换', [/Failed to load resource: the server responded with a status of 409/i])
    } finally {
      bReleased = true
      if (releaseManifestGate) releaseManifestGate()
      await context.close()
    }
  }
}

async function runRound3Task45Favorites(browser, fixture) {
  console.log('\n  ── task-45 关注统计隔离：限定新关注/重新关注不写全量；待同步；普通同步全量 ──')
  const { release, version } = fixture
  const charFavKey = 'ffxiv.characters.v1'
  const fullFav = (name, lines, quests, savedAt) => ({ name, lines, quests, release, version, savedAt })
  const readFavs = async (page) => {
    const stored = await getStoredJson(page, charFavKey)
    const favorites = Array.isArray(stored.value?.favorites) ? stored.value.favorites : []
    return { stored, favorites }
  }
  const readScopeAttrs = (page) =>
    page.evaluate(() => {
      const dialog = document.querySelector('.char-dialog')
      return {
        scopeReady: dialog?.getAttribute('data-progress-scope-ready'),
        completedOnly: dialog?.getAttribute('data-completed-only'),
        progressRelease: dialog?.getAttribute('data-progress-release'),
        manifestRelease: dialog?.getAttribute('data-manifest-release'),
      }
    })

  /* ---- F1：限定模式新关注 → 仅存 {name,pendingSync:true}；普通模式显示待同步；搜索命中后同步全量 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [R3_PROGRESS_KEY]: progressStorageValue(true, { [release]: [R3_QUEST] }),
      [charFavKey]: JSON.stringify({
        version: 1,
        favorites: [fullFav('阿尔菲诺', 6643, 533, 1700000000002)],
      }),
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      const entry = page.locator('.ex-char-entry[data-testid="character-entry"]')
      await entry.waitFor({ state: 'visible', timeout: 8000 })
      const { response: listResp, body: listBody } = await waitCharactersResponse(page, () => entry.click())
      check(listResp.request().method() === 'POST', 'F1：限定角色列表使用 POST')
      await waitCharactersSettled(page)
      const lw = listBody?.items?.[0]
      check(
        lw?.name === '隆沃尔德' && lw.lines === 20 && lw.quests === 1,
        'F1：限定角色列表隆沃尔德为受限统计 20/1',
        JSON.stringify(lw),
      )
      const attrs = await readScopeAttrs(page)
      check(
        attrs.scopeReady === 'true' &&
          attrs.completedOnly === 'true' &&
          attrs.progressRelease === release &&
          attrs.manifestRelease === release,
        'F1：限定角色对话框 data-progress-scope-ready=true 且绑定/manifest release 一致',
        JSON.stringify(attrs),
      )
      check((await page.locator('.char-fav-row').count()) === 0, 'F1：初始仅未完成范围关注（阿尔菲诺）不显示')
      const rowFav = page.locator('.char-row[data-char-name="隆沃尔德"] .char-fav-btn[data-testid="character-fav"]')
      await rowFav.waitFor({ state: 'visible', timeout: 8000 })
      check((await rowFav.getAttribute('aria-pressed')) === 'false', 'F1：隆沃尔德初始未关注')
      await rowFav.click()
      await sleep(280)
      check((await rowFav.getAttribute('aria-pressed')) === 'true', 'F1：限定模式新关注生效')
      let favStore = await readFavs(page)
      const lwStored = favStore.favorites.find((item) => item.name === '隆沃尔德')
      const alStored = favStore.favorites.find((item) => item.name === '阿尔菲诺')
      check(
        !!lwStored &&
          lwStored.pendingSync === true &&
          JSON.stringify(Object.keys(lwStored).sort()) === JSON.stringify(['name', 'pendingSync']) &&
          !('lines' in lwStored) &&
          !('quests' in lwStored) &&
          !('release' in lwStored) &&
          !('version' in lwStored) &&
          !('savedAt' in lwStored),
        'F1：限定模式新关注只存 {name,pendingSync:true}（不写过滤统计/版本字段）',
        JSON.stringify(lwStored),
      )
      check(
        alStored?.lines === 6643 &&
          alStored?.quests === 533 &&
          alStored?.pendingSync === undefined,
        'F1：原有全量关注记录保持不变',
        JSON.stringify(alStored),
      )
      const restrictedFavRow = page.locator('.char-fav-row[data-char-name="隆沃尔德"]')
      await restrictedFavRow.waitFor({ state: 'visible', timeout: 8000 })
      check(
        (await restrictedFavRow.getAttribute('data-pending-sync')) === 'true',
        'F1：限定模式待同步关注行 data-pending-sync=true',
      )
      check(
        normalizeWhitespace(await restrictedFavRow.locator('.char-fav-stats').innerText()) ===
          `台词 ${lw.lines} · 任务 ${lw.quests}`,
        'F1：限定模式关注行仍显示当前限定统计（不写回全量）',
        await restrictedFavRow.locator('.char-fav-stats').innerText(),
      )
      check(
        !normalizeWhitespace(await restrictedFavRow.innerText()).includes('待同步'),
        'F1：限定模式不显示「待同步」文案（当前统计为有效范围值）',
      )
      const restrictedDialogText = normalizeWhitespace(await page.locator('.char-dialog').innerText())
      check(
        !restrictedDialogText.includes('阿尔菲诺') && !restrictedDialogText.includes('6643'),
        'F1：限定模式不泄露未完成关注角色/全量统计',
      )
      await page.keyboard.press('Escape')
      await waitDialogClosed(page)

      /* 退出只看已完成 → 普通模式：待同步项显示「待同步」，不发按名请求；搜索命中后补全全量 */
      await page.locator('[data-testid="progress-exit"]').click()
      await page.waitForFunction(
        () => document.querySelector('[data-testid="progress-toggle"]')?.getAttribute('aria-pressed') === 'false',
        null,
        { timeout: 8000 },
      )
      const { response: normalResp } = await waitCharactersResponse(page, () => entry.click())
      check(normalResp.request().method() === 'GET', 'F1：退出限定后角色请求恢复普通 GET')
      await waitCharactersSettled(page)
      const normalAttrs = await readScopeAttrs(page)
      check(
        normalAttrs.scopeReady === 'true' &&
          normalAttrs.completedOnly === 'false' &&
          normalAttrs.progressRelease === release &&
          normalAttrs.manifestRelease === release,
        'F1：普通模式 data-progress-scope-ready=true / completed-only=false',
        JSON.stringify(normalAttrs),
      )
      const normalFavLw = page.locator('.char-fav-row[data-char-name="隆沃尔德"]')
      await normalFavLw.waitFor({ state: 'visible', timeout: 8000 })
      check(
        (await normalFavLw.getAttribute('data-pending-sync')) === 'true',
        'F1：普通模式待同步关注 data-pending-sync=true',
      )
      check(
        normalizeWhitespace(await normalFavLw.locator('.char-fav-stats').innerText()) === '待同步',
        'F1：普通模式待同步项只有「待同步」文案（不显示限定数字）',
        await normalFavLw.locator('.char-fav-stats').innerText(),
      )
      check(
        (await normalFavLw.locator('.char-fav-pending').count()) === 1 &&
          (((await normalFavLw.locator('.char-fav-main').getAttribute('title')) || '').includes('待同步') ||
            ((await normalFavLw.locator('.char-fav-main').getAttribute('title')) || '').includes('同步')),
        'F1：普通模式待同步项带 .char-fav-pending 且 title 说明待同步',
        await normalFavLw.locator('.char-fav-main').getAttribute('title'),
      )
      const normalFavAl = page.locator('.char-fav-row[data-char-name="阿尔菲诺"]')
      await normalFavAl.waitFor({ state: 'visible', timeout: 8000 })
      check(
        (await normalFavAl.getAttribute('data-pending-sync')) === 'false' &&
          normalizeWhitespace(await normalFavAl.locator('.char-fav-stats').innerText()) === '台词 6643 · 任务 533',
        'F1：普通模式全量关注仍显示全量统计',
        await normalFavAl.locator('.char-fav-stats').innerText(),
      )
      const beforeSearchFavs = await readFavs(page)
      const beforeSearchLw = beforeSearchFavs.favorites.find((item) => item.name === '隆沃尔德')
      check(
        beforeSearchLw?.pendingSync === true && !('lines' in beforeSearchLw),
        'F1：普通模式当前页未命中隆沃尔德时待同步记录保持 pending（不伪造统计）',
        JSON.stringify(beforeSearchLw),
      )

      const { response: searchResp, body: searchBody } = await waitCharactersResponse(page, async () => {
        await page.locator('.char-search-input').fill('隆沃尔德')
        await page.locator('.char-search-input').press('Enter')
      })
      check(
        searchResp.request().method() === 'GET' && searchBody?.total === 1 && searchBody.items[0]?.name === '隆沃尔德',
        'F1：普通模式按名搜索隆沃尔德返回全量条目',
      )
      const fullLw = searchBody.items[0]
      await page.waitForFunction(
        (expectedLines) => {
          try {
            const parsed = JSON.parse(localStorage.getItem('ffxiv.characters.v1') || 'null')
            const hit = (parsed?.favorites || []).find((item) => item.name === '隆沃尔德')
            return !!hit && hit.pendingSync !== true && hit.lines === expectedLines
          } catch {
            return false
          }
        },
        fullLw.lines,
        { timeout: 8000 },
      )
      favStore = await readFavs(page)
      const syncedLw = favStore.favorites.find((item) => item.name === '隆沃尔德')
      check(
        !!syncedLw &&
          syncedLw.pendingSync === undefined &&
          syncedLw.lines === fullLw.lines &&
          syncedLw.quests === fullLw.quests &&
          syncedLw.release === release &&
          syncedLw.version === version &&
          typeof syncedLw.savedAt === 'number' &&
          syncedLw.savedAt > 0 &&
          JSON.stringify(Object.keys(syncedLw).sort()) ===
            JSON.stringify(['lines', 'name', 'quests', 'release', 'savedAt', 'version']),
        'F1：普通模式命中后 pending 转为全量记录（30/4 + release/version/savedAt，无 pendingSync）',
        JSON.stringify(syncedLw),
      )
      const syncedFavRow = page.locator('.char-fav-row[data-char-name="隆沃尔德"]')
      await syncedFavRow.waitFor({ state: 'visible', timeout: 8000 })
      check(
        (await syncedFavRow.getAttribute('data-pending-sync')) === 'false' &&
          normalizeWhitespace(await syncedFavRow.locator('.char-fav-stats').innerText()) ===
            `台词 ${fullLw.lines} · 任务 ${fullLw.quests}`,
        'F1：同步后我的关注显示全量统计且 data-pending-sync=false',
        await syncedFavRow.locator('.char-fav-stats').innerText(),
      )
      const alAfter = favStore.favorites.find((item) => item.name === '阿尔菲诺')
      check(
        alAfter?.lines === 6643 && alAfter?.quests === 533 && alAfter?.pendingSync === undefined,
        'F1：同步过程不改动其它全量关注',
        JSON.stringify(alAfter),
      )
      await shot(page, 'r3-task45-favorite-sync')
      assertClean(info, 'task45 限定新关注与普通同步')
    } finally {
      await context.close()
    }
  }

  /* ---- F2：限定模式取消后重新关注既有全量关注 → 只存 pending（不写 20/1、不恢复 30/4）；普通搜索命中后补全 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [R3_PROGRESS_KEY]: progressStorageValue(true, { [release]: [R3_QUEST] }),
      [charFavKey]: JSON.stringify({
        version: 1,
        favorites: [fullFav('隆沃尔德', 30, 4, 1700000000001), fullFav('阿尔菲诺', 6643, 533, 1700000000002)],
      }),
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      await page.waitForFunction(
        () => (document.querySelector('[data-testid="progress-meta"]')?.textContent || '').includes('已完成 1 个任务'),
        null,
        { timeout: 10000 },
      )
      const entry = page.locator('.ex-char-entry[data-testid="character-entry"]')
      await entry.waitFor({ state: 'visible', timeout: 8000 })
      const { body: listBody } = await waitCharactersResponse(page, () => entry.click())
      await waitCharactersSettled(page)
      const lw = listBody?.items?.[0]
      check(lw?.name === '隆沃尔德' && lw.lines === 20 && lw.quests === 1, 'F2：限定角色列表隆沃尔德 20/1')
      const initialFavs = await readFavs(page)
      const initialLw = initialFavs.favorites.find((item) => item.name === '隆沃尔德')
      check(
        initialLw?.lines === 30 &&
          initialLw?.quests === 4 &&
          initialLw?.pendingSync === undefined &&
          initialFavs.favorites.find((item) => item.name === '阿尔菲诺')?.lines === 6643,
        'F2：限定模式加载不覆盖既有全量关注快照（隆沃尔德仍 30/4、阿尔菲诺 6643/533）',
        JSON.stringify(initialFavs.favorites),
      )
      const initialFavRow = page.locator('.char-fav-row[data-char-name="隆沃尔德"]')
      await initialFavRow.waitFor({ state: 'visible', timeout: 8000 })
      check(
        (await initialFavRow.getAttribute('data-pending-sync')) === 'false' &&
          normalizeWhitespace(await initialFavRow.locator('.char-fav-stats').innerText()) === '台词 20 · 任务 1',
        'F2：既有全量关注在限定模式显示当前限定统计且 data-pending-sync=false',
        await initialFavRow.locator('.char-fav-stats').innerText(),
      )
      const rowFav = page.locator('.char-row[data-char-name="隆沃尔德"] .char-fav-btn[data-testid="character-fav"]')
      check((await rowFav.getAttribute('aria-pressed')) === 'true', 'F2：隆沃尔德初始已关注')
      await rowFav.click()
      await sleep(280)
      let favStore = await readFavs(page)
      let names = favStore.favorites.map((item) => item.name)
      check(
        (await rowFav.getAttribute('aria-pressed')) === 'false' &&
          JSON.stringify(names) === JSON.stringify(['阿尔菲诺']),
        'F2：限定模式取消关注删除该记录，保留未完成关注记录',
        JSON.stringify(names),
      )
      check((await page.locator('.char-fav-row').count()) === 0, 'F2：取消唯一可见关注后我的关注区隐藏')
      await rowFav.click()
      await sleep(280)
      favStore = await readFavs(page)
      const reLw = favStore.favorites.find((item) => item.name === '隆沃尔德')
      const reAl = favStore.favorites.find((item) => item.name === '阿尔菲诺')
      check(
        !!reLw &&
          reLw.pendingSync === true &&
          JSON.stringify(Object.keys(reLw).sort()) === JSON.stringify(['name', 'pendingSync']),
        'F2：限定模式重新关注只存 {name,pendingSync:true}（不写 20/1，也不恢复已删除的 30/4）',
        JSON.stringify(reLw),
      )
      check(reAl?.lines === 6643 && reAl?.quests === 533, 'F2：未完成关注全量快照仍保持不变', JSON.stringify(reAl))
      const reFavRow = page.locator('.char-fav-row[data-char-name="隆沃尔德"]')
      await reFavRow.waitFor({ state: 'visible', timeout: 8000 })
      check(
        (await reFavRow.getAttribute('data-pending-sync')) === 'true' &&
          normalizeWhitespace(await reFavRow.locator('.char-fav-stats').innerText()) === '台词 20 · 任务 1' &&
          !normalizeWhitespace(await reFavRow.innerText()).includes('待同步'),
        'F2：重新关注行在限定模式仍显示限定统计，仅 data-pending-sync=true',
        await reFavRow.locator('.char-fav-stats').innerText(),
      )

      await page.keyboard.press('Escape')
      await waitDialogClosed(page)
      await page.locator('[data-testid="progress-exit"]').click()
      await page.waitForFunction(
        () => document.querySelector('[data-testid="progress-toggle"]')?.getAttribute('aria-pressed') === 'false',
        null,
        { timeout: 8000 },
      )
      await waitCharactersResponse(page, () => entry.click())
      await waitCharactersSettled(page)
      const pendingFavRow = page.locator('.char-fav-row[data-char-name="隆沃尔德"]')
      await pendingFavRow.waitFor({ state: 'visible', timeout: 8000 })
      check(
        (await pendingFavRow.getAttribute('data-pending-sync')) === 'true' &&
          normalizeWhitespace(await pendingFavRow.locator('.char-fav-stats').innerText()) === '待同步',
        'F2：普通模式重新关注项显示「待同步」',
        await pendingFavRow.locator('.char-fav-stats').innerText(),
      )
      const pendingBeforeSearch = await readFavs(page)
      const pendingBeforeLw = pendingBeforeSearch.favorites.find((item) => item.name === '隆沃尔德')
      check(
        pendingBeforeLw?.pendingSync === true && !('lines' in pendingBeforeLw),
        'F2：普通模式未命中前不写回任何数字',
        JSON.stringify(pendingBeforeLw),
      )
      const { response: searchResp, body: searchBody } = await waitCharactersResponse(page, async () => {
        await page.locator('.char-search-input').fill('隆沃尔德')
        await page.locator('.char-search-input').press('Enter')
      })
      check(
        searchResp.request().method() === 'GET' && searchBody?.total === 1 && searchBody.items[0]?.name === '隆沃尔德',
        'F2：普通模式搜索隆沃尔德返回全量 30/4',
      )
      const fullLw = searchBody.items[0]
      await page.waitForFunction(
        (expectedLines) => {
          try {
            const parsed = JSON.parse(localStorage.getItem('ffxiv.characters.v1') || 'null')
            const hit = (parsed?.favorites || []).find((item) => item.name === '隆沃尔德')
            return !!hit && hit.pendingSync !== true && hit.lines === expectedLines
          } catch {
            return false
          }
        },
        fullLw.lines,
        { timeout: 8000 },
      )
      favStore = await readFavs(page)
      const synced = favStore.favorites.find((item) => item.name === '隆沃尔德')
      check(
        synced?.lines === fullLw.lines &&
          synced.quests === fullLw.quests &&
          synced.pendingSync === undefined &&
          synced.release === release,
        'F2：普通搜索命中后重新关注项补全为全量 30/4',
        JSON.stringify(synced),
      )
      const syncedRow = page.locator('.char-fav-row[data-char-name="隆沃尔德"]')
      check(
        (await syncedRow.getAttribute('data-pending-sync')) === 'false' &&
          normalizeWhitespace(await syncedRow.locator('.char-fav-stats').innerText()) ===
            `台词 ${fullLw.lines} · 任务 ${fullLw.quests}`,
        'F2：补全后我的关注显示全量统计',
        await syncedRow.locator('.char-fav-stats').innerText(),
      )
      await shot(page, 'r3-task45-refollow-sync')
      assertClean(info, 'task45 限定重新关注统计隔离')
    } finally {
      await context.close()
    }
  }

  /* ---- F3：pending 记录即使带脏统计也按待同步读取（不显示 20/1），普通命中后写干净全量 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [charFavKey]: JSON.stringify({
        version: 1,
        favorites: [
          {
            name: '隆沃尔德',
            pendingSync: true,
            lines: 20,
            quests: 1,
            release,
            version,
            savedAt: 1700000000123,
          },
        ],
      }),
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#/`, { waitUntil: 'load' })
      await waitExploreReady(page)
      const entry = page.locator('.ex-char-entry[data-testid="character-entry"]')
      await entry.waitFor({ state: 'visible', timeout: 8000 })
      await waitCharactersResponse(page, () => entry.click())
      await waitCharactersSettled(page)
      const dirtyRow = page.locator('.char-fav-row[data-char-name="隆沃尔德"]')
      await dirtyRow.waitFor({ state: 'visible', timeout: 8000 })
      check(
        (await dirtyRow.getAttribute('data-pending-sync')) === 'true' &&
          normalizeWhitespace(await dirtyRow.locator('.char-fav-stats').innerText()) === '待同步' &&
          !normalizeWhitespace(await dirtyRow.innerText()).includes('20'),
        'F3：pendingSync 记录即使带脏统计（20/1）也清洗为待同步，不显示伪全量数字',
        normalizeWhitespace(await dirtyRow.innerText()),
      )
      const { response: searchResp, body: searchBody } = await waitCharactersResponse(page, async () => {
        await page.locator('.char-search-input').fill('隆沃尔德')
        await page.locator('.char-search-input').press('Enter')
      })
      const fullLw = searchBody?.items?.[0]
      check(searchResp.request().method() === 'GET' && fullLw?.name === '隆沃尔德', 'F3：普通模式搜索隆沃尔德命中全量')
      await page.waitForFunction(
        (expectedLines) => {
          try {
            const parsed = JSON.parse(localStorage.getItem('ffxiv.characters.v1') || 'null')
            const hit = (parsed?.favorites || []).find((item) => item.name === '隆沃尔德')
            return !!hit && hit.pendingSync !== true && hit.lines === expectedLines
          } catch {
            return false
          }
        },
        fullLw.lines,
        { timeout: 8000 },
      )
      const favStore = await readFavs(page)
      const synced = favStore.favorites.find((item) => item.name === '隆沃尔德')
      check(
        synced?.pendingSync === undefined &&
          synced.lines === fullLw.lines &&
          synced.quests === fullLw.quests &&
          !('pendingSync' in synced),
        'F3：命中后脏 pending 被干净全量记录替换（无 pendingSync/无受限数字）',
        JSON.stringify(synced),
      )
      assertClean(info, 'task45 pending 脏统计清洗')
    } finally {
      await context.close()
    }
  }
}

async function runRound3Task45Clear(browser, fixture) {
  console.log('\n  ── task-45 清空确认：限定仅清可见项/隐藏保留；普通模式仍清全部 ──')
  const { release, version, completedQuest, incompleteQuest } = fixture
  const favItems = (entries) => JSON.stringify({ schema: 1, items: entries })
  const favEntry = (questId, beat, entryRelease, text) => ({
    questId,
    beat,
    release: entryRelease,
    version,
    questName: questId === R3_QUEST ? completedQuest.name : incompleteQuest.name,
    speaker: questId === R3_QUEST ? '隆沃尔德' : '',
    kind: questId === R3_QUEST ? 3 : 7,
    text,
    createdAt: 1700000000100 + beat,
  })
  const recentItems = (entries) =>
    JSON.stringify({
      schema: 1,
      items: entries.map((entry, index) => ({
        questId: entry.questId,
        beat: entry.beat,
        release: entry.release,
        version,
        name: entry.questId === R3_QUEST ? completedQuest.name : incompleteQuest.name,
        updatedAt: 1700000000500 + index,
      })),
    })
  const buttonLabel = async (locator) =>
    [
      (await locator.getAttribute('aria-label')) || '',
      (await locator.getAttribute('title')) || '',
      normalizeWhitespace(await locator.innerText()),
    ]
      .filter(Boolean)
      .join(' ')

  /* ---- C1：限定模式：按钮/确认明确仅清当前可见项；确认后仅清可见项，隐藏项保留；退出后重现 ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      [R3_PROGRESS_KEY]: progressStorageValue(true, { [release]: [R3_QUEST] }),
      'ffxiv.read.favorites.v1': favItems([
        favEntry(R3_QUEST, 4, release, '当前已完成收藏行'),
        favEntry(R3_INCOMPLETE_QUEST, 0, release, '未完成任务的收藏测试行'),
        favEntry(R3_QUEST, 9, 'old-release-e2e', '旧版本收藏测试行'),
      ]),
      'ffxiv.read.recent.v1': recentItems([
        { questId: R3_QUEST, beat: 4, release },
        { questId: R3_INCOMPLETE_QUEST, beat: 0, release },
      ]),
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#story/${R3_QUEST}/4/${release}`, { waitUntil: 'load' })
      await waitForReader(page, { questName: completedQuest.name })
      await waitForLocator(page, ['已定位到指定行', '第 5 行'])
      await openShelf(page)
      check(
        normalizeWhitespace(await page.locator('[data-testid="favorites-count"]').innerText()) === '2' &&
          normalizeWhitespace(await page.locator('[data-testid="recent-count"]').innerText()) === '1',
        'C1：限定模式书架可见计数=收藏 2 / 近期 1（隐藏未完成项不显示）',
      )
      const favClear = page.locator('[data-testid="favorites-clear"]')
      const recentClear = page.locator('[data-testid="recent-clear"]')
      const favClearLabel = await buttonLabel(favClear)
      const recentClearLabel = await buttonLabel(recentClear)
      check(
        !favClearLabel.includes('清空全部') &&
          (favClearLabel.includes('当前可见') ||
            favClearLabel.includes('可见') ||
            favClearLabel.includes('保留') ||
            favClearLabel.includes('未完成')),
        'C1：限定模式收藏清空按钮/aria 明确仅清当前可见项',
        favClearLabel,
      )
      check(
        !recentClearLabel.includes('清空全部') &&
          (recentClearLabel.includes('当前可见') ||
            recentClearLabel.includes('可见') ||
            recentClearLabel.includes('保留') ||
            recentClearLabel.includes('未完成')),
        'C1：限定模式近期阅读清空按钮/aria 明确仅清当前可见项',
        recentClearLabel,
      )

      /* 收藏清空确认文案：可见数 2、隐藏保留、不称全部/不可恢复；取消后不删除 */
      await favClear.click()
      const favConfirm = page.locator('[data-testid="favorites-clear-confirm"]')
      await favConfirm.waitFor({ state: 'visible', timeout: 6000 })
      const favConfirmText = normalizeWhitespace(await favConfirm.innerText())
      check(
        favConfirmText.includes('确认仅清空当前可见的全部 2 条收藏') &&
          favConfirmText.includes('未显示的 1 条收藏将保留') &&
          !favConfirmText.includes('确认清空全部'),
        'C1：限定收藏清空确认明确仅清可见 2 条，未显示的 1 条收藏保留',
        favConfirmText,
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="favorites-clear-confirm-btn"]').innerText()) ===
          '确认仅清空可见',
        'C1：限定收藏确认按钮文案为「确认仅清空可见」',
      )
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => !document.querySelector('[data-testid="favorites-clear-confirm"]'), null, {
        timeout: 6000,
      })
      check((await page.locator('[data-testid="favorite-item"]').count()) === 2, 'C1：Esc 取消确认后可见收藏保留 2 条')

      /* 近期阅读清空：确认文案 → 确认后仅清可见 1 条，隐藏 65638 保留在存储，收藏不受影响 */
      await recentClear.click()
      const recentConfirm = page.locator('[data-testid="recent-clear-confirm"]')
      await recentConfirm.waitFor({ state: 'visible', timeout: 6000 })
      const recentConfirmText = normalizeWhitespace(await recentConfirm.innerText())
      check(
        recentConfirmText.includes('确认仅清空当前可见的全部 1 条近期阅读记录') &&
          recentConfirmText.includes('未显示的 1 条近期阅读记录将保留') &&
          !recentConfirmText.includes('确认清空全部'),
        'C1：限定近期阅读清空确认明确仅清可见 1 条，未显示的 1 条记录保留',
        recentConfirmText,
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="recent-clear-confirm-btn"]').innerText()) ===
          '确认仅清空可见',
        'C1：限定近期阅读确认按钮文案为「确认仅清空可见」',
      )
      await page.locator('[data-testid="recent-clear-confirm-btn"]').click()
      await page.waitForFunction(() => document.querySelectorAll('[data-testid="recent-item"]').length === 0, null, {
        timeout: 8000,
      })
      check((await page.locator('[data-testid="recent-empty"]').count()) === 1, 'C1：确认后近期阅读显示空态')
      const recentAfter = await getStoredJson(page, 'ffxiv.read.recent.v1')
      const hiddenRecent = Array.isArray(recentAfter.value?.items) ? recentAfter.value.items : []
      check(
        hiddenRecent.length === 1 && hiddenRecent[0]?.questId === R3_INCOMPLETE_QUEST,
        'C1：限定清空近期阅读仅移除可见 65637，隐藏的未完成 65638 保留在 localStorage',
        recentAfter.raw,
      )
      check(
        (await page.locator('[data-testid="favorite-item"]').count()) === 2,
        'C1：清空近期阅读不影响收藏列表',
      )
      const favStoreAfterRecent = await getStoredJson(page, 'ffxiv.read.favorites.v1')
      check(
        Array.isArray(favStoreAfterRecent.value?.items) && favStoreAfterRecent.value.items.length === 3,
        'C1：清空近期阅读不改写收藏存储（3 条含隐藏项）',
        favStoreAfterRecent.raw,
      )
      await closeShelf(page)

      /* 退出限定模式：隐藏的未完成收藏/近期阅读重新出现 */
      await page.locator('[data-testid="reader-progress-toggle"]').click()
      await page.waitForFunction(
        () => document.querySelector('.sr-root')?.getAttribute('data-progress-enabled') === 'false',
        null,
        { timeout: 10000 },
      )
      await openShelf(page)
      check(
        normalizeWhitespace(await page.locator('[data-testid="favorites-count"]').innerText()) === '3' &&
          (await page.locator('[data-testid="favorite-item"][data-quest-id="65638"]').count()) === 1,
        'C1：退出限定模式后隐藏的未完成收藏 65638 重新显示（收藏计数 3）',
      )
      const recentVisibleIdsAfter = await page
        .locator('[data-testid="recent-item"]')
        .evaluateAll((els) => els.map((el) => el.getAttribute('data-quest-id')))
      check(
        recentVisibleIdsAfter.includes(String(R3_INCOMPLETE_QUEST)),
        'C1：退出限定模式后隐藏的未完成近期阅读 65638 重新显示',
        JSON.stringify(recentVisibleIdsAfter),
      )
      await closeShelf(page)
      assertClean(info, 'task45 限定清空确认与隐藏项保留')
    } finally {
      await context.close()
    }
  }

  /* ---- C2：普通模式清空按钮/确认文案不变（全部/不可恢复），确认后清空全部（含未完成项） ---- */
  {
    const context = await createContext(browser, { width: 1440, height: 900 })
    await seedStorageBeforeLoad(context, {
      'ffxiv.read.favorites.v1': favItems([
        favEntry(R3_QUEST, 4, release, '普通模式收藏行 1'),
        favEntry(R3_QUEST, 9, 'old-release-e2e', '普通模式旧版本收藏行 2'),
      ]),
      'ffxiv.read.recent.v1': recentItems([
        { questId: R3_QUEST, beat: 4, release },
        { questId: R3_INCOMPLETE_QUEST, beat: 0, release },
      ]),
    })
    const { page, info } = await newTestPage(context)
    try {
      await page.goto(`${baseUrl}#story/${R3_QUEST}/4/${release}`, { waitUntil: 'load' })
      await waitForReader(page, { questName: completedQuest.name })
      await waitForLocator(page, ['已定位到指定行', '第 5 行'])
      await openShelf(page)
      check(
        normalizeWhitespace(await page.locator('[data-testid="favorites-count"]').innerText()) === '2' &&
          normalizeWhitespace(await page.locator('[data-testid="recent-count"]').innerText()) === '2',
        'C2：普通模式全部可见（收藏 2 / 近期 2）',
      )
      const favClear = page.locator('[data-testid="favorites-clear"]')
      const recentClear = page.locator('[data-testid="recent-clear"]')
      check(
        (await favClear.getAttribute('aria-label')) === '清空全部收藏' &&
          (await recentClear.getAttribute('aria-label')) === '清空近期阅读历史',
        'C2：普通模式清空按钮 aria-label 保持原样（清空全部收藏 / 清空近期阅读历史）',
        `${await favClear.getAttribute('aria-label')} / ${await recentClear.getAttribute('aria-label')}`,
      )
      await favClear.click()
      const favConfirm = page.locator('[data-testid="favorites-clear-confirm"]')
      await favConfirm.waitFor({ state: 'visible', timeout: 6000 })
      check(
        normalizeWhitespace(await favConfirm.innerText()).includes('确认清空全部 2 条收藏？此操作不可恢复。'),
        'C2：普通模式收藏清空确认文案保持“全部 N 条…不可恢复”',
        normalizeWhitespace(await favConfirm.innerText()),
      )
      check(
        normalizeWhitespace(await page.locator('[data-testid="favorites-clear-confirm-btn"]').innerText()) ===
          '确认清空',
        'C2：普通模式收藏确认按钮文案保持「确认清空」',
      )
      await page.keyboard.press('Escape')
      await page.waitForFunction(() => !document.querySelector('[data-testid="favorites-clear-confirm"]'), null, {
        timeout: 6000,
      })
      await recentClear.click()
      const recentConfirm = page.locator('[data-testid="recent-clear-confirm"]')
      await recentConfirm.waitFor({ state: 'visible', timeout: 6000 })
      check(
        normalizeWhitespace(await recentConfirm.innerText()).includes('确认清空全部 2 条近期阅读记录？此操作不可恢复。'),
        'C2：普通模式近期阅读清空确认文案保持“全部 N 条…不可恢复”',
        normalizeWhitespace(await recentConfirm.innerText()),
      )
      await page.locator('[data-testid="recent-clear-confirm-btn"]').click()
      await page.waitForFunction(() => document.querySelectorAll('[data-testid="recent-item"]').length === 0, null, {
        timeout: 8000,
      })
      const recentStore = await getStoredJson(page, 'ffxiv.read.recent.v1')
      check(
        Array.isArray(recentStore.value?.items) && recentStore.value.items.length === 0,
        'C2：普通模式清空近期阅读清空全部（含未完成项）',
        recentStore.raw,
      )
      await favClear.click()
      await favConfirm.waitFor({ state: 'visible', timeout: 6000 })
      await page.locator('[data-testid="favorites-clear-confirm-btn"]').click()
      await page.waitForFunction(() => document.querySelectorAll('[data-testid="favorite-item"]').length === 0, null, {
        timeout: 8000,
      })
      const favStore = await getStoredJson(page, 'ffxiv.read.favorites.v1')
      check(
        Array.isArray(favStore.value?.items) && favStore.value.items.length === 0,
        'C2：普通模式清空收藏清空全部（含旧 release 项）',
        favStore.raw,
      )
      assertClean(info, 'task45 普通模式清空确认不变')
    } finally {
      await context.close()
    }
  }
}

async function runRound3(browser) {
  console.log(`\n[5/${TOTAL_SECTIONS}] 三轮回归：只看已完成范围隔离 + 65637 原始选项`)
  const fixture = await loadRound3Fixture()
  if (round3StageEnabled('api')) await runRound3ProgressApi(fixture)
  if (round3StageEnabled('gate')) await runRound3AppGate(browser, fixture)
  if (round3StageEnabled('home')) await runRound3HomeLock(browser, fixture)
  if (round3StageEnabled('explore')) await runRound3ExploreScope(browser, fixture)
  if (round3StageEnabled('reader')) await runRound3ReaderScope(browser, fixture)
  if (round3StageEnabled('choices')) await runRound3Choices(browser, fixture)
  if (round3StageEnabled('storage')) await runRound3Storage(browser, fixture)
  if (round3StageEnabled('race')) await runRound3Race(browser, fixture)
  if (round3StageEnabled('favstats')) await runRound3Task45Favorites(browser, fixture)
  if (round3StageEnabled('release')) await runRound3Task45Release(browser, fixture)
  if (round3StageEnabled('clear')) await runRound3Task45Clear(browser, fixture)
}

/* ========================================================================== */
/* 入口                                                                        */
/* ========================================================================== */

function buildRound4Context(browser) {
  return {
    browser,
    baseUrl,
    shotsDir,
    storyApiIsReal,
    legacyAvailable,
    legacyAllowance,
    sectionIndex: TOTAL_SECTIONS,
    totalSections: TOTAL_SECTIONS,
    SEARCH_PATH,
    CHARACTERS_PATH,
    APPEARANCES_PATH,
    paths: { SEARCH_PATH, CHARACTERS_PATH, APPEARANCES_PATH },
    check,
    normalizeWhitespace,
    sleep,
    shot,
    currentHash,
    parseHashQuery,
    createContext,
    newTestPage,
    assertNoOverflow,
    assertClean,
    waitForExplore,
    waitForExploreQuery,
    gotoHome,
    waitExploreReady,
    searchExplore,
    searchInScope,
    waitScopeResultsSettled,
    waitForReader,
    waitForLocator,
    waitReaderGone,
    waitStoryHash,
    waitStoryGate,
    waitDialogClosed,
    openShelf,
    closeShelf,
    waitShelfVisible,
    waitShelfClosed,
    activeElementInfo,
    getStoredJson,
    seedStorageBeforeLoad,
    fetchStoryJson,
    requestPathOf,
    requestQueryOf,
    parsePostBody,
    isSearchResponse,
    isCharactersResponse,
    waitCharactersSettled,
    waitCharactersResponse,
    readCharacterRows,
  }
}

async function main() {
  const opts = parseArgs(process.argv.slice(2))
  if (opts.help) {
    printHelp()
    return
  }
  TOTAL_SECTIONS = opts.round4Only
    ? 1
    : opts.round4
      ? 6
      : opts.round3Only
        ? 1
        : opts.round3
          ? 5
          : opts.round2Only
            ? 1
            : opts.round2
              ? 4
              : 3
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
      storyApiIsReal = true
      legacyAvailable = await probeLegacyBackend(baseUrl)
      console.log(`[target] 直接测试已有站点 ${baseUrl} · legacy backend ${legacyAvailable ? 'available' : 'unavailable'}`)
    } else {
      let upstreamBase = opts.apiUpstream ? String(opts.apiUpstream).replace(/\/+$/, '') : ''
      if (opts.realApi && !upstreamBase) {
        realApi = await startRealStoryApi(opts.indexDir)
        upstreamBase = realApi.baseUrl
      }
      storyApiIsReal = Boolean(upstreamBase)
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
        choicesDir: opts.choicesDir,
        prereqsDir: opts.prereqsDir,
      })
      baseUrl = localServer.baseUrl
      const mode = upstreamBase ? `真实检索接口 → ${upstreamBase}` : '本地样例检索服务'
      console.log(
        `[server] ${baseUrl} · ${mode} · 静态剧情包 ${opts.storyDir} · 选项包 ${opts.choicesDir} · 前置包 ${opts.prereqsDir || '<story-dir>/prerequisites'} · 旧对照后端 mock ${legacyAvailable ? 'on' : 'off'}`,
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
    const skipBaseline = opts.round2Only || opts.round3Only || opts.round4Only
    if (!skipBaseline) {
      await runViewportSweep(browser, opts)
      await runMainFlow(browser)
      await runErrorScenarios(browser)
    }
    if (opts.round4Only) {
      await runRound4(buildRound4Context(browser))
    } else if (opts.round3Only) {
      await runRound3(browser)
    } else {
      if (opts.round2) await runRound2(browser)
      if (opts.round3) await runRound3(browser)
      if (opts.round4) await runRound4(buildRound4Context(browser))
    }

    check(externalRequests.length === 0, '全程无外网请求（全部外网请求已拦截中止）', externalRequests.slice(0, 5).join(' | '))

    const elapsed = ((Date.now() - runStart) / 1000).toFixed(1)
    const indexFile = path.join(shotsDir, 'INDEX.txt')
    fs.writeFileSync(
      indexFile,
      [
        `FFXIV story e2e screenshots · ${new Date().toISOString()}`,
        `target: ${baseUrl}`,
        `legacy backend: ${legacyAvailable ? 'available (local mock in local-server mode)' : 'unavailable'}`,
        `round2: ${opts.round2 ? 'enabled' : 'disabled'}${opts.round2Only ? ' (only)' : ''}`,
        `round3: ${opts.round3 ? 'enabled' : 'disabled'}${opts.round3Only ? ' (only)' : ''}`,
        `round4: ${opts.round4 ? 'enabled' : 'disabled'}${opts.round4Only ? ' (only)' : ''}`,
        `choices dir: ${opts.choicesDir}`,
        `prereqs dir: ${opts.prereqsDir || '<story-dir>/prerequisites'}`,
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
