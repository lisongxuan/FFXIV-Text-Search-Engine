<script setup lang="ts">
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  reactive,
  ref,
  shallowRef,
  watch,
} from 'vue'
import LineTranslations from './LineTranslations.vue'

/* ==========================================================================
 * Public contract
 * ========================================================================== */

interface StoryReaderProps {
  /** Quest to open. When omitted the reader shows the catalog welcome state. */
  questId?: number
  /** Raw CN sentence from search. Matched verbatim first, then normalized. */
  targetText?: string
  /** Zero-based beat index from a share link. Only trusted when release matches. */
  beat?: number
  /** Release carried by a share link. Safe format only. */
  linkRelease?: string
}

const props = defineProps<StoryReaderProps>()
const emit = defineEmits<{ (e: 'close'): void }>()

interface StoryManifest {
  schema: 1
  release: string
  version: string
}

interface CatalogQuest {
  id: number
  name: string
  sheet: string
}

interface CatalogChapter {
  id: number
  title: string
  quests: CatalogQuest[]
}

interface StoryCatalog {
  chapters: CatalogChapter[]
}

interface StoryBeat {
  kind: number
  speaker: string
  text: string
}

interface StoryQuest {
  id: number
  name: string
  beats: StoryBeat[]
}

type TargetRequest = {
  questId: number
  targetText: string | null
  hasBeat: boolean
  beat: number | null
  linkRelease: string | null
}

type LocateState =
  | 'none'
  | 'beat'
  | 'text'
  | 'ambiguous'
  | 'miss-text'
  | 'miss-beat'
  | 'release-mismatch'

interface SavedProgress {
  questId: number
  beat: number
  release: string
  name: string
}

/* ==========================================================================
 * Constants & small utilities
 * ========================================================================== */

const RELEASE_RE = /^[A-Za-z0-9_-]+$/
const REQUEST_TIMEOUT_MS = 15_000
const QUEST_CACHE_LIMIT = 8
const MOBILE_QUERY = '(max-width: 960px)'
const SMALL_CATALOG_QUEST_LIMIT = 200

/** Everything is served relative to Vite's BASE_URL, under `story/`. */
const STORY_BASE: string = (() => {
  const raw = (import.meta.env.BASE_URL || '/') as string
  return raw.endsWith('/') ? raw : raw + '/'
})()

function assetUrl(path: string): string {
  return STORY_BASE + path.replace(/^\/+/, '')
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function normalizeQuestId(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : null
}

function normalizeLinkRelease(value: unknown): string | null {
  return typeof value === 'string' && RELEASE_RE.test(value) ? value : null
}

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false
  try {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches
  } catch {
    return false
  }
}

/* ==========================================================================
 * Fetch / validation errors
 * ========================================================================== */

type LoadErrorCode = 'abort' | 'timeout' | 'network' | 'http' | 'parse' | 'shape'

class StoryLoadError extends Error {
  code: LoadErrorCode
  status?: number

  constructor(code: LoadErrorCode, message: string, status?: number) {
    super(message)
    this.name = 'StoryLoadError'
    this.code = code
    this.status = status
  }
}

function isAbortError(error: unknown): boolean {
  if (error instanceof StoryLoadError) return error.code === 'abort'
  if (typeof DOMException !== 'undefined' && error instanceof DOMException && error.name === 'AbortError') return true
  return false
}

function shapeError(message: string): StoryLoadError {
  return new StoryLoadError('shape', message)
}

/**
 * Fetch JSON with an external cancellation signal and an internal timeout.
 * Aborting through `signal` is reported as a silent abort, timeouts as `timeout`.
 */
async function fetchJson(url: string, signal: AbortSignal, noStore = false): Promise<unknown> {
  if (signal.aborted) throw new StoryLoadError('abort', '已取消')
  const controller = new AbortController()
  let timedOut = false
  const onAbort = () => controller.abort()
  signal.addEventListener('abort', onAbort, { once: true })
  const timer = window.setTimeout(() => {
    timedOut = true
    controller.abort()
  }, REQUEST_TIMEOUT_MS)

  try {
    let response: Response
    try {
      response = await fetch(url, {
        signal: controller.signal,
        cache: noStore ? 'no-store' : 'default',
        headers: { Accept: 'application/json' },
      })
    } catch {
      if (timedOut) throw new StoryLoadError('timeout', '请求超时')
      if (signal.aborted) throw new StoryLoadError('abort', '已取消')
      throw new StoryLoadError('network', '网络请求失败')
    }

    if (!response.ok) {
      throw new StoryLoadError('http', response.status === 404 ? '资源不存在' : `HTTP ${response.status}`, response.status)
    }

    let text: string
    try {
      text = await response.text()
    } catch {
      if (timedOut) throw new StoryLoadError('timeout', '请求超时')
      if (signal.aborted) throw new StoryLoadError('abort', '已取消')
      throw new StoryLoadError('network', '读取响应失败')
    }

    try {
      return JSON.parse(text) as unknown
    } catch {
      throw new StoryLoadError('parse', 'JSON 解析失败')
    }
  } finally {
    window.clearTimeout(timer)
    signal.removeEventListener('abort', onAbort)
  }
}

/* ---- payload validation -------------------------------------------------- */

function validateManifest(raw: unknown): StoryManifest {
  if (!isRecord(raw)) throw shapeError('剧情数据清单格式异常：根节点应为对象。')
  if (raw.schema !== 1) throw shapeError('剧情数据清单格式异常：schema 必须为 1。')
  if (typeof raw.release !== 'string' || !RELEASE_RE.test(raw.release)) {
    throw shapeError('剧情数据清单格式异常：release 缺失或包含非法字符。')
  }
  if (typeof raw.version !== 'string') throw shapeError('剧情数据清单格式异常：缺少 version 字段。')
  return { schema: 1, release: raw.release, version: raw.version }
}

function validateCatalog(raw: unknown): StoryCatalog {
  if (!isRecord(raw) || !Array.isArray(raw.chapters)) {
    throw shapeError('剧情目录格式异常：缺少 chapters 数组。')
  }
  const chapters: CatalogChapter[] = []
  raw.chapters.forEach((rawChapter, ci) => {
    if (!isRecord(rawChapter)) throw shapeError(`剧情目录格式异常：第 ${ci + 1} 章不是对象。`)
    if (typeof rawChapter.id !== 'number' || !Number.isInteger(rawChapter.id)) {
      throw shapeError(`剧情目录格式异常：第 ${ci + 1} 章缺少合法的 id。`)
    }
    if (typeof rawChapter.title !== 'string') {
      throw shapeError(`剧情目录格式异常：第 ${ci + 1} 章缺少 title。`)
    }
    if (!Array.isArray(rawChapter.quests)) {
      throw shapeError(`剧情目录格式异常：第 ${ci + 1} 章缺少 quests 数组。`)
    }
    const quests: CatalogQuest[] = []
    rawChapter.quests.forEach((rawQuest, qi) => {
      if (!isRecord(rawQuest)) {
        throw shapeError(`剧情目录格式异常：第 ${ci + 1} 章第 ${qi + 1} 个任务不是对象。`)
      }
      if (typeof rawQuest.id !== 'number' || !Number.isInteger(rawQuest.id)) {
        throw shapeError(`剧情目录格式异常：第 ${ci + 1} 章第 ${qi + 1} 个任务缺少合法 id。`)
      }
      if (typeof rawQuest.name !== 'string') {
        throw shapeError(`剧情目录格式异常：第 ${ci + 1} 章第 ${qi + 1} 个任务缺少 name。`)
      }
      if (typeof rawQuest.sheet !== 'string') {
        throw shapeError(`剧情目录格式异常：第 ${ci + 1} 章第 ${qi + 1} 个任务缺少 sheet。`)
      }
      quests.push({ id: rawQuest.id, name: rawQuest.name, sheet: rawQuest.sheet })
    })
    chapters.push({ id: rawChapter.id, title: rawChapter.title, quests })
  })
  return { chapters }
}

function validateQuest(raw: unknown, requestedId: number): StoryQuest {
  if (!isRecord(raw)) throw shapeError('任务文本格式异常：根节点应为对象。')
  if (typeof raw.id !== 'number' || !Number.isInteger(raw.id)) {
    throw shapeError('任务文本格式异常：缺少合法 id。')
  }
  if (raw.id !== requestedId) {
    throw shapeError(`任务文本格式异常：编号不匹配（请求 #${requestedId}，返回 #${raw.id}）。`)
  }
  if (typeof raw.name !== 'string') throw shapeError('任务文本格式异常：缺少 name。')
  if (!Array.isArray(raw.beats)) throw shapeError('任务文本格式异常：缺少 beats 数组。')
  const beats: StoryBeat[] = raw.beats.map((rawBeat, bi) => {
    if (!isRecord(rawBeat)) throw shapeError(`任务文本格式异常：第 ${bi + 1} 行不是对象。`)
    if (typeof rawBeat.kind !== 'number' || !Number.isFinite(rawBeat.kind)) {
      throw shapeError(`任务文本格式异常：第 ${bi + 1} 行缺少合法 kind。`)
    }
    if (typeof rawBeat.speaker !== 'string') {
      throw shapeError(`任务文本格式异常：第 ${bi + 1} 行缺少 speaker 字段。`)
    }
    if (typeof rawBeat.text !== 'string') {
      throw shapeError(`任务文本格式异常：第 ${bi + 1} 行缺少 text 字段。`)
    }
    return { kind: rawBeat.kind, speaker: rawBeat.speaker, text: rawBeat.text }
  })
  return { id: raw.id, name: raw.name, beats }
}

function describeError(error: unknown, kind: 'manifest' | 'catalog' | 'quest'): string {
  const name = kind === 'manifest' ? '剧情数据清单' : kind === 'catalog' ? '剧情目录' : '任务文本'
  if (error instanceof StoryLoadError) {
    if (error.code === 'shape') return error.message
    if (error.code === 'timeout') return `${name}加载超时，请检查网络后重试。`
    if (error.code === 'http') {
      if (error.status === 404) {
        return kind === 'quest'
          ? '未找到该任务的剧情文本（HTTP 404），该任务可能尚未收录。'
          : `${name}不存在（HTTP 404），请确认剧情数据已正确部署。`
      }
      return `${name}加载失败（HTTP ${error.status ?? '未知'}），请稍后重试。`
    }
    if (error.code === 'parse') return `${name}数据格式异常，无法解析。`
    if (error.code === 'network') return `网络异常，无法加载${name}，请检查网络后重试。`
  }
  return `${name}加载失败，请稍后重试。`
}

/* ==========================================================================
 * Text helpers: display & normalization
 * ========================================================================== */

/**
 * Plain-text rendering: the export keeps literal backslash-n in some beats, so
 * turn those sequences into real line breaks. No HTML interpretation.
 */
function displayText(raw: string): string {
  return raw.replace(/\r\n?/g, '\n').replace(/\\r\\n|\\n/g, '\n')
}

/**
 * Evidenced SeString inline markup found in the story corpus:
 *  - `(-名字-)` / `(--)` inline speaker & alias tags (always leading in the data)
 *  - `[Sheet#123]` unresolved SeString object references
 *  - Private-use area glyphs (inline controller / status icons)
 */
const EVIDENCED_TAG_PATTERNS: RegExp[] = [
  /\(-[^()\r\n]{0,60}-\)/g,
  /\[[A-Za-z][A-Za-z0-9_]*#\d+\]/g,
  /[\uE000-\uF8FF]/g,
]

/**
 * Fallback comparison key. Only applied after verbatim matching fails:
 * literal `\n` / `\r` / `\t` become whitespace, evidenced SeString markup is
 * removed, full-width spaces / newlines / all other whitespace collapse into a
 * single ASCII space, then trim. An empty key never matches.
 */
function normalizeForMatch(raw: string): string {
  let value = raw.replace(/\\r\\n|\\n|\\r|\\t/g, ' ')
  for (const pattern of EVIDENCED_TAG_PATTERNS) value = value.replace(pattern, ' ')
  return value.replace(/\s+/g, ' ').trim()
}

function combineNote(...parts: string[]): string {
  const seen = new Set<string>()
  const output: string[] = []
  for (const part of parts) {
    const value = part.trim()
    if (value && !seen.has(value)) {
      seen.add(value)
      output.push(value)
    }
  }
  return output.join(' · ')
}

function resolveSpeaker(raw: string): { name: string; narration: boolean } {
  const name = raw.trim()
  if (!name || /^system$/i.test(name) || name === '旁白') {
    return { name: '旁白', narration: true }
  }
  return { name, narration: false }
}

function avatarChar(name: string): string {
  const chars = Array.from(name.trim())
  return chars.length > 0 ? chars[0] : '？'
}

function toneFor(name: string): number {
  let hash = 0
  for (const char of name) {
    const code = char.codePointAt(0) ?? 0
    hash = (hash * 31 + code) >>> 0
  }
  return hash % 5
}

/* ==========================================================================
 * Beat view models
 * ========================================================================== */

interface RepeatFields {
  /** Number of adjacent identical dialogue beats in this run (1 when unique). */
  repeatCount: number
  /** True when this single rendered line represents the whole run. */
  folded: boolean
  /** First beat index of the run; used as the expansion toggle key. */
  runStart: number
  isFirst: boolean
  canToggle: boolean
  /** True when the run contains a locator target and must stay expanded. */
  runProtected: boolean
}

interface CutLineVm extends RepeatFields {
  index: number
  speaker: string
  narration: boolean
  text: string
}

interface CutsceneBlock {
  type: 'cutscene'
  key: number
  markerIndex: number | null
  markerNote: string
  lines: CutLineVm[]
}

interface DialogueBlock extends RepeatFields {
  type: 'dialogue'
  key: number
  index: number
  speaker: string
  narration: boolean
  text: string
  initial: string
  tone: number
}

type CardKind = 'journal' | 'todo' | 'choice' | 'cg' | 'other'

interface CardBlock {
  type: 'journal' | 'todo' | 'choice' | 'cg' | 'other'
  key: number
  index: number
  label: string
  text: string
  note: string
  /** True only when the source beat has a non-empty body (safe to offer translations). */
  translatable: boolean
}

interface BoundaryBlock {
  type: 'boundary'
  key: number
  index: number
  label: string
  note: string
}

type StoryBlock = CutsceneBlock | DialogueBlock | CardBlock | BoundaryBlock

const CARD_LABELS: Record<CardKind, string> = {
  journal: '任务日志',
  todo: '任务目标',
  choice: '选择',
  cg: '影像记录',
  other: '其他记录',
}

function makeCutLine(index: number, beat: StoryBeat): CutLineVm {
  return makeCutLineVm(index, beat, [index], false, false, false)
}

function makeCutLineVm(
  index: number,
  beat: StoryBeat,
  run: number[],
  runProtected: boolean,
  isFirst: boolean,
  folded: boolean,
): CutLineVm {
  const speaker = resolveSpeaker(beat.speaker)
  const count = run.length
  return {
    index,
    speaker: speaker.name,
    narration: speaker.narration,
    text: displayText(beat.text) || '（无文本内容）',
    repeatCount: count,
    folded: count > 1 && folded,
    runStart: run[0],
    isFirst: count > 1 && isFirst,
    canToggle: count > 1 && isFirst && !runProtected,
    runProtected: count > 1 && runProtected,
  }
}

/**
 * Confirmed export-only technical noise found in the corpus:
 *  - complete "unused / scheduled for deletion" placeholder markers (whole line)
 *  - the custom-container CG label (`自定义容器 00003.dat（归属 U）`) and raw
 *    file / cutscene identifiers
 * Ordinary dialogue that merely mentions “未使用”, “删除”, “空” or similar words
 * is never hidden. Hidden beats are still revealed whenever a locator target
 * (explicit beat or a text match) points at them, with a visible explanation.
 */
const TECH_PLACEHOLDER_RE =
  /^(?:[（(]★?未使用[／/][^（）()\r\n]{1,16}[★]?[）)]|[（(]★未使用★[）)]|★未使用★|[（(]预计删除[／/]未使用[）)]|[（(]仮[）)])/
const TECH_RAW_MARKER_RE = /自定义容器|\.dat\b|\.scd\b|CUT_SCENE/

function isTechnicalBeat(beat: StoryBeat): boolean {
  const text = beat.text.trim()
  if (text && TECH_PLACEHOLDER_RE.test(text)) return true
  if (TECH_RAW_MARKER_RE.test(beat.speaker)) return true
  return TECH_RAW_MARKER_RE.test(beat.text)
}

function makeDialogueBlock(
  index: number,
  beat: StoryBeat,
  run: number[],
  runProtected: boolean,
  isFirst: boolean,
  folded: boolean,
): DialogueBlock {
  const speaker = resolveSpeaker(beat.speaker)
  const count = run.length
  return {
    type: 'dialogue',
    key: index,
    index,
    speaker: speaker.name,
    narration: speaker.narration,
    text: displayText(beat.text) || '（无文本内容）',
    initial: avatarChar(speaker.name),
    tone: toneFor(speaker.name),
    repeatCount: count,
    folded: count > 1 && folded,
    runStart: run[0],
    isFirst: count > 1 && isFirst,
    canToggle: count > 1 && isFirst && !runProtected,
    runProtected: count > 1 && runProtected,
  }
}

function makeCardBlock(type: CardKind, index: number, beat: StoryBeat): CardBlock {
  let text = displayText(beat.text)
  const translatable = text.trim().length > 0
  let note = beat.speaker.trim()
  if (type === 'cg') {
    if (!text && note) {
      text = note
      note = ''
    }
    if (text && note && text === note) note = ''
  } else {
    if (!text && note) {
      text = note
      note = ''
    }
    if (text && note && text === note) note = ''
  }
  if (!text) text = '（无文本内容）'
  return { type, key: index, index, label: CARD_LABELS[type], text, note, translatable }
}

/* ==========================================================================
 * Reactive state
 * ========================================================================== */

/* DOM refs */
const overlayRef = ref<HTMLElement | null>(null)
const scrollRef = ref<HTMLElement | null>(null)
const mainRef = ref<HTMLElement | null>(null)
const headingRef = ref<HTMLElement | null>(null)
const sidebarRef = ref<HTMLElement | null>(null)
const dirListRef = ref<HTMLElement | null>(null)
const dirToggleRef = ref<HTMLButtonElement | null>(null)
const filterInputRef = ref<HTMLInputElement | null>(null)
const locatorRef = ref<HTMLElement | null>(null)

/* Data */
const manifest = shallowRef<StoryManifest | null>(null)
const catalog = shallowRef<StoryCatalog | null>(null)
const quest = shallowRef<StoryQuest | null>(null)
const targetSpec = shallowRef<TargetRequest | null>(null)

const manifestLoading = ref(true)
const manifestError = ref('')
const catalogLoading = ref(false)
const catalogError = ref('')
const questLoading = ref(false)
const questError = ref('')
const currentQuestId = ref<number | null>(null)
const invalidQuestNotice = ref('')

/* Locator */
const locateState = ref<LocateState>('none')
const highlightIndex = ref<number | null>(null)
const matchIndices = ref<number[]>([])
const matchPos = ref(0)
const matchTier = ref<'exact' | 'normalized'>('exact')
const locateTargetText = ref<string | null>(null)
const locateRequestedBeat = ref<number | null>(null)
const locateNote = ref('')
const locateReleaseReason = ref<'missing' | 'mismatch' | ''>('')
const locateLinkRelease = ref('')

/* Catalog UI */
const query = ref('')
const chapterOverrides = reactive(new Map<number, boolean>())
const drawerOpen = ref(false)
const isCompact = ref(false)
/** Adjacent identical dialogue runs the reader expanded manually (keyed by run start beat). */
const expandedRuns = reactive(new Set<number>())

/* Feedback */
const copyState = ref<'idle' | 'ok' | 'fail'>('idle')
const copiedLink = ref('')
const liveMessage = ref('')
const showBackTop = ref(false)
const savedProgress = ref<SavedProgress | null>(null)
/** Zero-based beat whose translation panel is open (at most one at a time). */
const openTranslationBeat = ref<number | null>(null)

/* ==========================================================================
 * Derived data
 * ========================================================================== */

const versionLabel = computed(() => (manifest.value ? manifest.value.version.trim() || '未标注' : '—'))
const releaseLabel = computed(() => manifest.value?.release ?? '')
const versionTitle = computed(() =>
  manifest.value
    ? `剧情数据版本 ${versionLabel.value} · 发布 ${releaseLabel.value}`
    : '正在读取剧情数据版本',
)
const dialogLabel = computed(() => {
  const name = quest.value?.name.trim()
  return name ? `剧情阅读：${name}` : '剧情阅读'
})
const questDisplayName = computed(() => quest.value?.name.trim() || '未命名任务')
const totalBeatCount = computed(() => quest.value?.beats.length ?? 0)
const savedProgressName = computed(() => savedProgress.value?.name.trim() || '未命名任务')
const savedProgressSameRelease = computed(
  () => !!savedProgress.value && !!manifest.value && savedProgress.value.release === manifest.value.release,
)

const catalogStats = computed(() => {
  const value = catalog.value
  if (!value) return { chapters: 0, quests: 0 }
  let quests = 0
  for (const chapter of value.chapters) quests += chapter.quests.length
  return { chapters: value.chapters.length, quests }
})

/** Catalog order is authoritative — never sort. Flat list drives prev / next. */
const flatQuests = computed<CatalogQuest[]>(() => {
  const value = catalog.value
  if (!value) return []
  const output: CatalogQuest[] = []
  const seen = new Set<number>()
  for (const chapter of value.chapters) {
    for (const item of chapter.quests) {
      if (!seen.has(item.id)) {
        seen.add(item.id)
        output.push(item)
      }
    }
  }
  return output
})

const currentIndex = computed(() => {
  const id = currentQuestId.value
  if (id === null) return -1
  return flatQuests.value.findIndex((item) => item.id === id)
})
const prevEntry = computed<CatalogQuest | null>(() =>
  currentIndex.value > 0 ? flatQuests.value[currentIndex.value - 1] : null,
)
const nextEntry = computed<CatalogQuest | null>(() =>
  currentIndex.value >= 0 && currentIndex.value < flatQuests.value.length - 1
    ? flatQuests.value[currentIndex.value + 1]
    : null,
)
const canPager = computed(() => catalog.value !== null && currentIndex.value >= 0 && flatQuests.value.length > 0)

const currentChapter = computed<CatalogChapter | null>(() => {
  const id = currentQuestId.value
  const value = catalog.value
  if (id === null || !value) return null
  for (const chapter of value.chapters) {
    if (chapter.quests.some((item) => item.id === id)) return chapter
  }
  return null
})

const matchSet = computed(() => new Set(matchIndices.value))
/** Beats that must stay rendered/expanded: every current match plus the located beat. */
const protectedSet = computed(() => {
  const set = new Set(matchIndices.value)
  if (highlightIndex.value !== null) set.add(highlightIndex.value)
  return set
})

function toggleRepeatRun(start: number): void {
  if (!expandedRuns.has(start)) {
    expandedRuns.add(start)
    return
  }
  expandedRuns.delete(start)
  // If the open translation belonged to a non-first line of this run, that line
  // is about to be folded away — close the panel instead of orphaning it.
  const open = openTranslationBeat.value
  if (open !== null && open !== start) {
    const belongsToRun = blocks.value.some(
      (block) =>
        (block.type === 'dialogue' && block.index === open && block.runStart === start) ||
        (block.type === 'cutscene' && block.lines.some((line) => line.index === open && line.runStart === start)),
    )
    if (belongsToRun) openTranslationBeat.value = null
  }
}

function buildCutLines(
  beats: StoryBeat[],
  from: number,
  protectedBeats: Set<number>,
): { lines: CutLineVm[]; next: number } {
  const lines: CutLineVm[] = []
  let i = from
  while (i < beats.length && beats[i].kind === 8) {
    const beat = beats[i]
    const technical = isTechnicalBeat(beat)
    if (technical && !protectedBeats.has(i)) {
      i += 1
      continue
    }
    if (technical) {
      // Revealed only because a locator target points here; never fold it away.
      lines.push(makeCutLineVm(i, beat, [i], true, false, false))
      i += 1
      continue
    }
    const run = [i]
    let j = i + 1
    while (
      j < beats.length &&
      beats[j].kind === 8 &&
      !isTechnicalBeat(beats[j]) &&
      beats[j].text === beat.text &&
      beats[j].speaker === beat.speaker
    ) {
      run.push(j)
      j += 1
    }
    const runProtected = run.some((idx) => protectedBeats.has(idx))
    const expanded = run.length <= 1 || runProtected || expandedRuns.has(run[0])
    if (!expanded) {
      lines.push(makeCutLineVm(i, beat, run, false, true, true))
    } else {
      run.forEach((idx, position) => {
        lines.push(makeCutLineVm(idx, beats[idx], run, runProtected, position === 0, false))
      })
    }
    i = j
  }
  return { lines, next: i }
}

const blocks = computed<StoryBlock[]>(() => {
  const value = quest.value
  if (!value) return []
  const beats = value.beats
  const protectedBeats = protectedSet.value
  const output: StoryBlock[] = []
  let i = 0
  while (i < beats.length) {
    const beat = beats[i]
    const kind = beat.kind

    if (kind === 4 || kind === 8) {
      const markerIndex = kind === 4 ? i : null
      const markerNote = kind === 4 ? combineNote(beat.speaker, beat.text) : ''
      if (kind === 4) i += 1
      const { lines, next } = buildCutLines(beats, i, protectedBeats)
      i = next
      if (markerIndex === null && lines.length === 0) continue
      const firstLine = lines.length > 0 ? lines[0].index : null
      const key = markerIndex ?? firstLine ?? 0
      output.push({ type: 'cutscene', key, markerIndex, markerNote, lines })
      continue
    }

    if (kind === 3) {
      if (isTechnicalBeat(beat) && !protectedBeats.has(i)) {
        i += 1
        continue
      }
      if (isTechnicalBeat(beat)) {
        // Revealed target beat: render it as-is, never folded.
        output.push(makeDialogueBlock(i, beat, [i], true, false, false))
        i += 1
        continue
      }
      const run = [i]
      let j = i + 1
      while (
        j < beats.length &&
        beats[j].kind === 3 &&
        !isTechnicalBeat(beats[j]) &&
        beats[j].text === beat.text &&
        beats[j].speaker === beat.speaker
      ) {
        run.push(j)
        j += 1
      }
      const runProtected = run.some((idx) => protectedBeats.has(idx))
      const expanded = run.length <= 1 || runProtected || expandedRuns.has(run[0])
      if (!expanded) {
        output.push(makeDialogueBlock(i, beat, run, false, true, true))
      } else {
        run.forEach((idx, position) => {
          output.push(makeDialogueBlock(idx, beats[idx], run, runProtected, position === 0, false))
        })
      }
      i = j
      continue
    }

    // Technical journal / objective / choice / boundary / CG / fallback beats are
    // hidden from normal reading; a locator target reveals the beat it points at.
    if (isTechnicalBeat(beat) && !protectedBeats.has(i)) {
      i += 1
      continue
    }

    if (kind === 0 || kind === 1 || kind === 2) {
      const type: CardKind = kind === 0 ? 'journal' : kind === 1 ? 'todo' : 'choice'
      output.push(makeCardBlock(type, i, beat))
      i += 1
      continue
    }

    if (kind === 5 || kind === 6) {
      output.push({
        type: 'boundary',
        key: i,
        index: i,
        label: kind === 5 ? '任务开始' : '任务结束',
        note: combineNote(beat.speaker, beat.text),
      })
      i += 1
      continue
    }

    if (kind === 7) {
      output.push(makeCardBlock('cg', i, beat))
      i += 1
      continue
    }

    output.push(makeCardBlock('other', i, beat))
    i += 1
  }
  return output
})

function isCategoryChapter(chapter: CatalogChapter): boolean {
  return chapter.id >= 10000
}

/* ==========================================================================
 * Catalog filtering
 * ========================================================================== */

interface TextPart {
  text: string
  hit: boolean
}

interface FilteredQuest {
  quest: CatalogQuest
  nameParts: TextPart[]
}

interface FilteredChapter {
  chapter: CatalogChapter
  titleParts: TextPart[]
  quests: FilteredQuest[]
  chapterMatched: boolean
}

const normalizedQuery = computed(() => query.value.trim().toLowerCase())
const isFiltering = computed(() => normalizedQuery.value.length > 0)

function highlightParts(text: string, lowerQuery: string): TextPart[] {
  if (!lowerQuery) return [{ text, hit: false }]
  const lower = text.toLowerCase()
  const parts: TextPart[] = []
  let from = 0
  let found = lower.indexOf(lowerQuery, from)
  while (found !== -1) {
    if (found > from) parts.push({ text: text.slice(from, found), hit: false })
    parts.push({ text: text.slice(found, found + lowerQuery.length), hit: true })
    from = found + lowerQuery.length
    found = lower.indexOf(lowerQuery, from)
  }
  if (from < text.length) parts.push({ text: text.slice(from), hit: false })
  if (parts.length === 0) parts.push({ text, hit: false })
  return parts
}

const filteredChapters = computed<FilteredChapter[]>(() => {
  const value = catalog.value
  if (!value) return []
  const lowerQuery = normalizedQuery.value
  const output: FilteredChapter[] = []
  for (const chapter of value.chapters) {
    const title = chapter.title || '未命名章节'
    const chapterMatched = lowerQuery.length > 0 && title.toLowerCase().includes(lowerQuery)
    const quests: FilteredQuest[] = []
    for (const item of chapter.quests) {
      const name = item.name || '未命名任务'
      const included = lowerQuery.length === 0 || chapterMatched || name.toLowerCase().includes(lowerQuery)
      if (!included) continue
      quests.push({
        quest: item,
        nameParts: lowerQuery.length > 0 ? highlightParts(name, lowerQuery) : [{ text: name, hit: false }],
      })
    }
    if (lowerQuery.length > 0 && !chapterMatched && quests.length === 0) continue
    output.push({
      chapter,
      titleParts: lowerQuery.length > 0 ? highlightParts(title, lowerQuery) : [{ text: title, hit: false }],
      quests,
      chapterMatched,
    })
  }
  return output
})

const filteredQuestTotal = computed(() => filteredChapters.value.reduce((total, item) => total + item.quests.length, 0))

const defaultExpandAll = computed(() => catalogStats.value.quests <= SMALL_CATALOG_QUEST_LIMIT)

function isChapterExpanded(chapter: CatalogChapter): boolean {
  if (isFiltering.value) return true
  const override = chapterOverrides.get(chapter.id)
  if (override !== undefined) return override
  return defaultExpandAll.value || currentChapter.value?.id === chapter.id
}

function toggleChapter(chapter: CatalogChapter): void {
  if (isFiltering.value) return
  chapterOverrides.set(chapter.id, !isChapterExpanded(chapter))
}

function ensureCurrentChapterExpanded(): void {
  const chapter = currentChapter.value
  if (chapter && chapterOverrides.get(chapter.id) === false && !isFiltering.value) {
    chapterOverrides.delete(chapter.id)
  }
}

/* ==========================================================================
 * Async loading (manifest → catalog + quest), race-safe
 * ========================================================================== */

const questCache = new Map<number, StoryQuest>()

let manifestRun = 0
let catalogRun = 0
let questRun = 0
let manifestAbort: AbortController | null = null
let catalogAbort: AbortController | null = null
let questAbort: AbortController | null = null
let disposed = false
let mounted = false
let closing = false

function cacheQuest(value: StoryQuest): void {
  if (questCache.has(value.id)) questCache.delete(value.id)
  questCache.set(value.id, value)
  while (questCache.size > QUEST_CACHE_LIMIT) {
    const oldest = questCache.keys().next().value as number | undefined
    if (oldest === undefined) break
    questCache.delete(oldest)
  }
}

function buildTargetRequest(questId: number): TargetRequest | null {
  const rawText = props.targetText
  const targetText = typeof rawText === 'string' && rawText.length > 0 ? rawText : null
  const hasBeat = typeof props.beat === 'number'
  if (!targetText && !hasBeat) return null
  return {
    questId,
    targetText,
    hasBeat,
    beat: typeof props.beat === 'number' ? props.beat : null,
    linkRelease: normalizeLinkRelease(props.linkRelease),
  }
}

/** Called after the manifest is ready and whenever the public props change. */
function syncFromProps(): void {
  if (!manifest.value) return
  const rawId = props.questId
  const id = normalizeQuestId(rawId)
  if (id === null) {
    invalidQuestNotice.value = rawId !== undefined && rawId !== null ? '链接中的任务编号无效，请从目录重新选择任务。' : ''
    targetSpec.value = null
    openTranslationBeat.value = null
    questAbort?.abort()
    questAbort = null
    questRun += 1
    currentQuestId.value = null
    quest.value = null
    questError.value = ''
    questLoading.value = false
    resetLocate()
    return
  }
  invalidQuestNotice.value = ''
  targetSpec.value = buildTargetRequest(id)

  if (quest.value && quest.value.id === id && !questError.value) {
    // Same quest already on screen: re-run the locator without refetching.
    applyLocator()
    return
  }
  if (questLoading.value && currentQuestId.value === id) {
    // Already loading this quest; the updated targetSpec is applied on arrival.
    return
  }
  void openQuest(id)
}

async function init(): Promise<void> {
  const run = ++manifestRun
  manifestAbort?.abort()
  const controller = new AbortController()
  manifestAbort = controller
  catalogAbort?.abort()
  catalogAbort = null
  questAbort?.abort()
  questAbort = null
  catalogRun += 1
  questRun += 1

  manifestLoading.value = true
  manifestError.value = ''
  manifest.value = null
  expandedRuns.clear()
  openTranslationBeat.value = null
  catalogLoading.value = false
  catalogError.value = ''
  catalog.value = null
  questLoading.value = false
  questError.value = ''
  quest.value = null
  currentQuestId.value = null
  targetSpec.value = null
  invalidQuestNotice.value = ''
  chapterOverrides.clear()
  drawerOpen.value = false
  showBackTop.value = false
  resetLocate()

  try {
    const raw = await fetchJson(assetUrl('story/manifest.json'), controller.signal, true)
    if (disposed || run !== manifestRun) return
    const value = validateManifest(raw)
    manifest.value = value
    manifestLoading.value = false
    void loadCatalog()
    syncFromProps()
  } catch (error) {
    if (disposed || run !== manifestRun || isAbortError(error)) return
    manifestLoading.value = false
    manifestError.value = describeError(error, 'manifest')
  }
}

async function loadCatalog(): Promise<void> {
  const value = manifest.value
  if (!value) return
  const run = ++catalogRun
  catalogAbort?.abort()
  const controller = new AbortController()
  catalogAbort = controller
  catalogLoading.value = true
  catalogError.value = ''
  try {
    const raw = await fetchJson(assetUrl(`story/${value.release}/catalog.json`), controller.signal)
    if (disposed || run !== catalogRun) return
    const parsed = validateCatalog(raw)
    catalog.value = parsed
    catalogLoading.value = false
    catalogError.value = ''
    chapterOverrides.clear()
    void nextTick(() => {
      ensureCurrentChapterExpanded()
      scrollActiveIntoView()
    })
  } catch (error) {
    if (disposed || run !== catalogRun || isAbortError(error)) return
    catalog.value = null
    catalogLoading.value = false
    catalogError.value = describeError(error, 'catalog')
  }
}

function applyQuestData(value: StoryQuest, run: number): void {
  if (disposed || run !== questRun) return
  quest.value = value
  questLoading.value = false
  questError.value = ''
  const focusReader = pendingFocusReader
  pendingFocusReader = false
  void nextTick(() => {
    if (disposed || run !== questRun) return
    applyLocator()
    if (focusReader) focusReaderHeading()
    scheduleProgressSave(80)
  })
}

async function openQuest(id: number): Promise<void> {
  const currentManifest = manifest.value
  if (!currentManifest) return
  const run = ++questRun
  questAbort?.abort()
  const controller = new AbortController()
  questAbort = controller

  currentQuestId.value = id
  questError.value = ''
  resetLocate()
  expandedRuns.clear()
  openTranslationBeat.value = null
  showBackTop.value = false
  if (scrollRef.value) scrollRef.value.scrollTop = 0

  const cached = questCache.get(id)
  if (cached) {
    // Refresh LRU position.
    questCache.delete(id)
    questCache.set(id, cached)
    applyQuestData(cached, run)
    return
  }

  quest.value = null
  questLoading.value = true
  try {
    const raw = await fetchJson(assetUrl(`story/${currentManifest.release}/quests/${id}.json`), controller.signal)
    if (disposed || run !== questRun) return
    const parsed = validateQuest(raw, id)
    cacheQuest(parsed)
    applyQuestData(parsed, run)
  } catch (error) {
    if (disposed || run !== questRun || isAbortError(error)) return
    quest.value = null
    questLoading.value = false
    questError.value = describeError(error, 'quest')
    if (pendingFocusReader) {
      pendingFocusReader = false
      void nextTick(() => mainRef.value?.focus({ preventScroll: true }))
    }
  }
}

function retryQuest(): void {
  if (currentQuestId.value === null || !manifest.value) return
  void openQuest(currentQuestId.value)
}

function retryDirectory(): void {
  if (!manifest.value) {
    void init()
    return
  }
  void loadCatalog()
}

/* ==========================================================================
 * Locator: explicit beat, verbatim text, normalized fallback
 * ========================================================================== */

function clearLocateState(): void {
  locateState.value = 'none'
  highlightIndex.value = null
  matchIndices.value = []
  matchPos.value = 0
  matchTier.value = 'exact'
  locateTargetText.value = null
  locateRequestedBeat.value = null
  locateNote.value = ''
  locateReleaseReason.value = ''
  locateLinkRelease.value = ''
}

function resetLocate(): void {
  cancelScheduledScroll()
  clearLocateState()
}

function findTextMatches(value: StoryQuest, target: string): { indices: number[]; tier: 'exact' | 'normalized' } {
  const exact: number[] = []
  for (let i = 0; i < value.beats.length; i += 1) {
    if (value.beats[i].text === target) exact.push(i)
  }
  if (exact.length > 0) return { indices: exact, tier: 'exact' }

  const normalizedTarget = normalizeForMatch(target)
  if (!normalizedTarget) return { indices: [], tier: 'exact' }

  const normalized: number[] = []
  for (let i = 0; i < value.beats.length; i += 1) {
    const raw = value.beats[i].text
    if (!raw) continue
    if (normalizeForMatch(raw) === normalizedTarget) normalized.push(i)
  }
  return { indices: normalized, tier: 'normalized' }
}

function applyLocator(options: { smooth?: boolean } = {}): void {
  cancelScheduledScroll()
  clearLocateState()

  const value = quest.value
  const spec = targetSpec.value
  if (!value || !spec || spec.questId !== value.id) return

  const currentRelease = manifest.value?.release ?? ''
  const smooth = options.smooth ?? false
  let beatInvalid = false
  let releaseRejected: 'missing' | 'mismatch' | null = null

  if (spec.hasBeat) {
    locateRequestedBeat.value = spec.beat
    if (spec.linkRelease === null) {
      releaseRejected = 'missing'
    } else if (spec.linkRelease !== currentRelease) {
      releaseRejected = 'mismatch'
    } else if (
      typeof spec.beat === 'number' &&
      Number.isInteger(spec.beat) &&
      spec.beat >= 0 &&
      spec.beat < value.beats.length
    ) {
      locateState.value = 'beat'
      highlightIndex.value = spec.beat
      locateNote.value = isTechnicalBeat(value.beats[spec.beat])
        ? '该行属于技术占位内容，已临时显示以便定位。'
        : ''
      announce(`已定位到第 ${spec.beat + 1} 行`)
      scheduleScrollToBeat(spec.beat, smooth)
      return
    } else {
      beatInvalid = true
    }
  }

  let ignoredBeatNote = ''
  if (releaseRejected === 'missing') ignoredBeatNote = '已忽略链接行号：缺少版本标识。'
  else if (releaseRejected === 'mismatch') ignoredBeatNote = '已忽略链接行号：链接版本与当前剧情不一致。'
  else if (beatInvalid) ignoredBeatNote = '指定行号无效，已改为按文本定位。'

  const target = spec.targetText
  if (target !== null && target.length > 0) {
    locateTargetText.value = target
    const found = findTextMatches(value, target)
    if (found.indices.length > 0) {
      const technicalTarget = found.indices.some((idx) => isTechnicalBeat(value.beats[idx]))
      locateNote.value = [
        ignoredBeatNote,
        technicalTarget ? '目标行属于技术占位内容，已临时显示以便定位。' : '',
      ]
        .filter(Boolean)
        .join(' ')
      matchTier.value = found.tier
      matchIndices.value = found.indices
      matchPos.value = 0
      highlightIndex.value = found.indices[0]
      const tierLabel = found.tier === 'exact' ? '完全匹配' : '规范化匹配'
      if (found.indices.length === 1) {
        locateState.value = 'text'
        announce(`已定位到${tierLabel}的文本，第 ${found.indices[0] + 1} 行`)
      } else {
        locateState.value = 'ambiguous'
        announce(`${tierLabel} ${found.indices.length} 处，已定位第 1 处`)
      }
      scheduleScrollToBeat(found.indices[0], smooth)
      return
    }

    // Nothing matched by either tier — never mark an unrelated line.
    let missNote = ''
    if (releaseRejected === 'missing') missNote = '已忽略链接行号：缺少版本标识；按文本也未找到匹配。'
    else if (releaseRejected === 'mismatch') missNote = '已忽略链接行号：链接版本与当前剧情不一致；按文本也未找到匹配。'
    else if (beatInvalid) missNote = '指定行号无效，按文本也未找到匹配。'
    locateNote.value = missNote
    locateState.value = 'miss-text'
    announce('未找到匹配的文本')
    scheduleScrollTop(smooth)
    return
  }

  if (releaseRejected) {
    locateReleaseReason.value = releaseRejected
    locateLinkRelease.value = releaseRejected === 'mismatch' ? spec.linkRelease ?? '' : ''
    locateState.value = 'release-mismatch'
    announce(releaseRejected === 'missing' ? '无法准确定位指定行：缺少版本标识' : '无法准确定位指定行：版本不一致')
    scheduleScrollTop(smooth)
    return
  }

  if (beatInvalid) {
    locateState.value = 'miss-beat'
    announce('未找到指定的行')
    scheduleScrollTop(smooth)
  }
}

const missBeatMessage = computed(() => {
  const total = totalBeatCount.value
  const raw = locateRequestedBeat.value
  if (raw === null || typeof raw !== 'number' || !Number.isFinite(raw) || !Number.isInteger(raw) || raw < 0) {
    return `指定的行号无效（共 ${total} 行）`
  }
  return `未找到指定行：第 ${raw + 1} 行（共 ${total} 行）`
})

const releaseMismatchMessage = computed(() => {
  if (locateReleaseReason.value === 'missing') {
    return '缺少版本标识，无法确认定位行对应的剧情版本。'
  }
  return `版本标识（${locateLinkRelease.value}）与当前剧情版本（${releaseLabel.value}）不一致。`
})

function goToMatch(delta: number): void {
  const matches = matchIndices.value
  if (locateState.value !== 'ambiguous' || matches.length < 2) return
  const next = (matchPos.value + delta + matches.length) % matches.length
  matchPos.value = next
  highlightIndex.value = matches[next]
  const tierLabel = matchTier.value === 'exact' ? '完全匹配' : '规范化匹配'
  announce(`${tierLabel}，已定位第 ${next + 1} 处，共 ${matches.length} 处`)
  scheduleScrollToBeat(matches[next], true)
}

/* ==========================================================================
 * Scroll helpers
 * ========================================================================== */

let scrollRaf = 0
let scrollToken = 0

function locateBarIsSticky(): boolean {
  return locateState.value === 'beat' || locateState.value === 'text' || locateState.value === 'ambiguous'
}

function cancelScheduledScroll(): void {
  scrollToken += 1
  if (scrollRaf) {
    if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(scrollRaf)
    scrollRaf = 0
  }
}

function scheduleScrollToBeat(index: number, smooth: boolean): void {
  cancelScheduledScroll()
  const token = scrollToken
  void nextTick(() => {
    if (disposed || token !== scrollToken) return
    scrollRaf = requestAnimationFrame(() => {
      scrollRaf = 0
      if (disposed || token !== scrollToken) return
      scrollToBeat(index, smooth)
    })
  })
}

function scheduleScrollTop(smooth: boolean): void {
  cancelScheduledScroll()
  const token = scrollToken
  void nextTick(() => {
    if (disposed || token !== scrollToken) return
    scrollRaf = requestAnimationFrame(() => {
      scrollRaf = 0
      if (disposed || token !== scrollToken) return
      const scroller = scrollRef.value
      if (!scroller) return
      scroller.scrollTo({
        top: 0,
        behavior: smooth && !prefersReducedMotion() ? 'smooth' : 'auto',
      })
      if (smooth) scheduleProgressSave(140)
      else saveProgressNow()
    })
  })
}

function scrollToBeat(index: number, smooth: boolean): void {
  const scroller = scrollRef.value
  if (!scroller) return
  const target = scroller.querySelector<HTMLElement>(`[data-beat-index="${index}"]`)
  if (!target) return
  const scrollerRect = scroller.getBoundingClientRect()
  const targetRect = target.getBoundingClientRect()
  const topInContent = targetRect.top - scrollerRect.top + scroller.scrollTop
  const locatorHeight = locateBarIsSticky() ? (locatorRef.value?.offsetHeight ?? 0) : 0
  const usable = Math.max(160, scroller.clientHeight - locatorHeight)
  const offset = locatorHeight + Math.min(Math.max(usable * 0.26, 24), 180)
  const maxScroll = Math.max(0, scroller.scrollHeight - scroller.clientHeight)
  const top = Math.min(maxScroll, Math.max(0, topInContent - offset))
  scroller.scrollTo({
    top,
    behavior: smooth && !prefersReducedMotion() ? 'smooth' : 'auto',
  })
  if (smooth) scheduleProgressSave(140)
  else saveProgressNow()
}

function backToTop(): void {
  const scroller = scrollRef.value
  if (!scroller) return
  scroller.scrollTo({
    top: 0,
    behavior: prefersReducedMotion() ? 'auto' : 'smooth',
  })
  scheduleProgressSave(220)
}

function onScroll(event: Event): void {
  const target = event.target as HTMLElement | null
  if (!target) return
  showBackTop.value = target.scrollTop > 520
  scheduleProgressSave(100)
}

let directoryScrollRaf = 0
function scrollActiveIntoView(): void {
  if (directoryScrollRaf && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(directoryScrollRaf)
  directoryScrollRaf = requestAnimationFrame(() => {
    directoryScrollRaf = 0
    const list = dirListRef.value
    const id = currentQuestId.value
    if (!list || id === null) return
    const item = list.querySelector<HTMLElement>(`[data-quest-id="${id}"]`)
    if (!item) return
    const listRect = list.getBoundingClientRect()
    const itemRect = item.getBoundingClientRect()
    if (itemRect.top < listRect.top + 8) {
      list.scrollTop -= listRect.top + 8 - itemRect.top
    } else if (itemRect.bottom > listRect.bottom - 8) {
      list.scrollTop += itemRect.bottom - (listRect.bottom - 8)
    }
  })
}

/* ==========================================================================
 * Reading progress ("继续阅读") — localStorage key: ffxiv.read.v1
 * ========================================================================== */

const PROGRESS_KEY = 'ffxiv.read.v1'
let progressTimer = 0

function readSavedProgress(): SavedProgress | null {
  try {
    if (typeof localStorage === 'undefined') return null
    const raw = localStorage.getItem(PROGRESS_KEY)
    if (!raw) return null
    const parsed: unknown = JSON.parse(raw)
    if (!isRecord(parsed)) return null
    const { questId, beat, release, name } = parsed
    if (typeof questId !== 'number' || !Number.isInteger(questId) || questId < 0) return null
    if (typeof beat !== 'number' || !Number.isInteger(beat) || beat < 0) return null
    if (typeof release !== 'string' || !RELEASE_RE.test(release)) return null
    if (typeof name !== 'string') return null
    return { questId, beat, release, name }
  } catch {
    return null
  }
}

function loadSavedProgress(): void {
  savedProgress.value = readSavedProgress()
}

/** Top-most beat visible in the reading viewport, below any sticky locator bar. */
function computeVisibleBeatIndex(): number | null {
  const scroller = scrollRef.value
  if (!scroller) return null
  const nodes = Array.from(scroller.querySelectorAll<HTMLElement>('[data-beat-index]'))
  if (nodes.length === 0) return null
  const scrollerRect = scroller.getBoundingClientRect()
  const topEdge = scrollerRect.top + (locateBarIsSticky() ? (locatorRef.value?.offsetHeight ?? 0) : 0) + 4
  for (const node of nodes) {
    const rect = node.getBoundingClientRect()
    if (rect.bottom > topEdge + 2 && rect.top < scrollerRect.bottom) {
      const index = Number(node.getAttribute('data-beat-index'))
      if (Number.isInteger(index)) return index
    }
  }
  for (let i = nodes.length - 1; i >= 0; i -= 1) {
    const rect = nodes[i].getBoundingClientRect()
    if (rect.top <= topEdge + 2) {
      const index = Number(nodes[i].getAttribute('data-beat-index'))
      if (Number.isInteger(index)) return index
    }
  }
  const first = Number(nodes[0].getAttribute('data-beat-index'))
  return Number.isInteger(first) ? first : null
}

function saveProgressNow(): void {
  const currentQuest = quest.value
  const currentManifest = manifest.value
  if (!currentQuest || !currentManifest) return
  const beat = computeVisibleBeatIndex()
  if (beat === null) return
  const data: SavedProgress = {
    questId: currentQuest.id,
    beat,
    release: currentManifest.release,
    name: currentQuest.name,
  }
  const previous = savedProgress.value
  if (
    previous &&
    previous.questId === data.questId &&
    previous.beat === data.beat &&
    previous.release === data.release &&
    previous.name === data.name
  ) {
    return
  }
  try {
    if (typeof localStorage !== 'undefined') localStorage.setItem(PROGRESS_KEY, JSON.stringify(data))
  } catch {
    /* Storage unavailable or full — progress is best-effort. */
  }
  savedProgress.value = data
}

function scheduleProgressSave(delay = 100): void {
  if (progressTimer) window.clearTimeout(progressTimer)
  progressTimer = window.setTimeout(() => {
    progressTimer = 0
    saveProgressNow()
  }, delay)
}

function flushProgressSave(): void {
  if (progressTimer) {
    window.clearTimeout(progressTimer)
    progressTimer = 0
  }
  saveProgressNow()
}

/* ==========================================================================
 * Accessibility: announcements, focus, keyboard
 * ========================================================================== */

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

let pendingFocusReader = false
let liveTimer = 0

function announce(message: string): void {
  if (liveTimer) {
    window.clearTimeout(liveTimer)
    liveTimer = 0
  }
  if (liveMessage.value !== message) {
    liveMessage.value = message
    return
  }
  // Clearing briefly lets assistive technology re-announce an identical message.
  liveMessage.value = ''
  liveTimer = window.setTimeout(() => {
    liveTimer = 0
    liveMessage.value = message
  }, 20)
}

function focusReaderHeading(): void {
  const target = headingRef.value ?? mainRef.value
  if (!target) return
  try {
    target.focus({ preventScroll: true })
  } catch {
    target.focus()
  }
}

function getFocusScope(): HTMLElement | null {
  if (isCompact.value && drawerOpen.value && sidebarRef.value) return sidebarRef.value
  return overlayRef.value
}

function getFocusable(scope: HTMLElement): HTMLElement[] {
  const nodes = Array.from(scope.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR))
  return nodes.filter((el) => {
    if (el.hasAttribute('disabled')) return false
    if (el.getAttribute('aria-hidden') === 'true') return false
    if (el.tabIndex < 0) return false
    const style = window.getComputedStyle(el)
    if (style.display === 'none' || style.visibility === 'hidden') return false
    if (el.getClientRects().length === 0) return false
    return true
  })
}

function onWindowKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' || event.key === 'Esc') {
    if (event.isComposing || event.keyCode === 229) return
    event.preventDefault()
    event.stopPropagation()
    if (typeof event.stopImmediatePropagation === 'function') event.stopImmediatePropagation()
    if (isCompact.value && drawerOpen.value) {
      closeDrawer(true)
      return
    }
    requestClose()
    return
  }

  if (event.key === 'Tab') {
    const scope = getFocusScope()
    if (!scope) return
    const focusable = getFocusable(scope)
    if (focusable.length === 0) {
      event.preventDefault()
      scope.focus({ preventScroll: true })
      return
    }
    const active = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const index = active ? focusable.indexOf(active) : -1
    if (index === -1) {
      event.preventDefault()
      focusable[event.shiftKey ? focusable.length - 1 : 0].focus()
      return
    }
    if (!event.shiftKey && index === focusable.length - 1) {
      event.preventDefault()
      focusable[0].focus()
    } else if (event.shiftKey && index === 0) {
      event.preventDefault()
      focusable[focusable.length - 1].focus()
    }
  }
}

function requestClose(): void {
  if (closing) return
  closing = true
  flushProgressSave()
  emit('close')
}

/* ==========================================================================
 * Directory & navigation interactions
 * ========================================================================== */

function openDrawer(): void {
  if (!isCompact.value) return
  drawerOpen.value = true
  void nextTick(() => {
    if (!drawerOpen.value) return
    const input = filterInputRef.value
    if (input) {
      input.focus({ preventScroll: true })
    } else {
      sidebarRef.value?.focus({ preventScroll: true })
    }
  })
}

function closeDrawer(restoreFocus = true): void {
  if (!drawerOpen.value) return
  drawerOpen.value = false
  if (restoreFocus && isCompact.value) {
    void nextTick(() => dirToggleRef.value?.focus({ preventScroll: true }))
  }
}

function focusDirectory(): void {
  if (isCompact.value) {
    openDrawer()
    return
  }
  filterInputRef.value?.focus({ preventScroll: true })
}

function openDirectoryFromMain(): void {
  focusDirectory()
}

function clearFilter(): void {
  query.value = ''
  void nextTick(() => filterInputRef.value?.focus({ preventScroll: true }))
}

function onFilterEnter(): void {
  if (!isFiltering.value) return
  const matches = filteredChapters.value
  if (matches.length === 1 && matches[0].quests.length === 1) {
    onSelectQuest(matches[0].quests[0].quest)
  }
}

function onSelectQuest(item: CatalogQuest): void {
  const fromDrawer = isCompact.value && drawerOpen.value
  goToQuest(item.id, { focusReader: fromDrawer })
}

function goToQuest(id: number, options: { focusReader?: boolean } = {}): void {
  const same = currentQuestId.value === id
  if (same && quest.value?.id === id && !questLoading.value && !questError.value) {
    if (isCompact.value && drawerOpen.value) {
      drawerOpen.value = false
      void nextTick(() => focusReaderHeading())
    } else if (options.focusReader) {
      focusReaderHeading()
    }
    return
  }
  targetSpec.value = null
  resetLocate()
  const closingDrawer = isCompact.value && drawerOpen.value
  if (closingDrawer) drawerOpen.value = false
  const shouldFocus = options.focusReader === true || closingDrawer
  if (shouldFocus) pendingFocusReader = true
  if (same && questLoading.value) return
  void openQuest(id)
}

function goRelative(delta: number): void {
  const entry = delta < 0 ? prevEntry.value : nextEntry.value
  if (!entry) return
  goToQuest(entry.id, { focusReader: true })
}

/* ---- per-line translation comparison (single panel at a time) ---- */

function toggleTranslation(beatIndex: number): void {
  openTranslationBeat.value = openTranslationBeat.value === beatIndex ? null : beatIndex
}

function closeTranslation(): void {
  openTranslationBeat.value = null
}

/** Resume the saved reading position from the welcome state. */
function continueReading(): void {
  const saved = savedProgress.value
  if (!saved || !manifest.value) return
  invalidQuestNotice.value = ''
  targetSpec.value = {
    questId: saved.questId,
    targetText: null,
    hasBeat: true,
    beat: saved.beat,
    linkRelease: saved.release,
  }
  if (isCompact.value && drawerOpen.value) drawerOpen.value = false
  pendingFocusReader = true
  void openQuest(saved.questId)
}

/* ==========================================================================
 * Share link (never mutates the address bar)
 * ========================================================================== */

let copyTimer = 0

const shareHash = computed(() => {
  const value = quest.value
  if (!value || !manifest.value) return ''
  const base = `#story/${value.id}`
  if (highlightIndex.value !== null) {
    return `${base}/${highlightIndex.value}/${manifest.value.release}`
  }
  return base
})
const canShare = computed(() => shareHash.value.length > 0)
const shareLabel = computed(() => (copyState.value === 'ok' ? '已复制' : copyState.value === 'fail' ? '复制失败' : '复制链接'))
const shareAriaLabel = computed(() =>
  copyState.value === 'ok' ? '已复制阅读链接' : copyState.value === 'fail' ? '复制链接失败，重试' : '复制链接',
)
const shareTitle = computed(() =>
  canShare.value ? `复制分享链接 ${shareHash.value}（不会改变当前地址栏）` : '任务文本加载完成后可复制分享链接',
)

function buildShareLink(): string {
  if (!shareHash.value) return ''
  const base = window.location.href.split('#')[0]
  return base + shareHash.value
}

function legacyCopyText(text: string): boolean {
  const host = overlayRef.value
  if (!host || typeof document === 'undefined') return false
  const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
  const textarea = document.createElement('textarea')
  textarea.value = text
  textarea.setAttribute('readonly', '')
  textarea.setAttribute('aria-hidden', 'true')
  textarea.tabIndex = -1
  textarea.style.position = 'fixed'
  textarea.style.top = '0'
  textarea.style.left = '-9999px'
  textarea.style.opacity = '0'
  textarea.style.pointerEvents = 'none'
  host.appendChild(textarea)
  let ok = false
  try {
    textarea.focus({ preventScroll: true })
    textarea.select()
    textarea.setSelectionRange(0, textarea.value.length)
    ok = typeof document.execCommand === 'function' && document.execCommand('copy')
  } catch {
    ok = false
  }
  textarea.remove()
  if (previous && previous.isConnected) {
    try {
      previous.focus({ preventScroll: true })
    } catch {
      /* ignore */
    }
  }
  return ok
}

async function copyShareLink(): Promise<void> {
  const link = buildShareLink()
  if (!link) return
  let ok = false
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      await navigator.clipboard.writeText(link)
      ok = true
    }
  } catch {
    ok = false
  }
  if (!ok) ok = legacyCopyText(link)
  copiedLink.value = link
  copyState.value = ok ? 'ok' : 'fail'
  announce(ok ? '阅读链接已复制' : '复制失败，请手动复制链接')
  if (copyTimer) window.clearTimeout(copyTimer)
  copyTimer = window.setTimeout(
    () => {
      copyTimer = 0
      copyState.value = 'idle'
    },
    ok ? 2600 : 6000,
  )
}

/* ==========================================================================
 * Template helper functions
 * ========================================================================== */

function showBoundaryNote(block: BoundaryBlock): boolean {
  if (!block.note) return false
  if (highlightIndex.value === block.index) return true
  return block.note !== (quest.value?.name ?? '').trim()
}

function isLocated(index: number): boolean {
  return highlightIndex.value === index
}

function isOtherMatch(index: number): boolean {
  return highlightIndex.value !== index && matchSet.value.has(index)
}

/* ==========================================================================
 * Lifecycle
 * ========================================================================== */

let previouslyFocused: HTMLElement | null = null
let previousBodyOverflow = ''
let bodyOverflowSaved = false
let keydownAttached = false
let mediaQuery: MediaQueryList | null = null
let mediaHandler: ((event: MediaQueryListEvent) => void) | null = null

watch(
  () => [props.questId, props.targetText, props.beat, props.linkRelease] as const,
  () => {
    if (!mounted || !manifest.value) return
    syncFromProps()
  },
)

watch([currentQuestId, currentChapter], () => {
  ensureCurrentChapterExpanded()
  void nextTick(() => scrollActiveIntoView())
})

watch(isFiltering, (filtering) => {
  if (!filtering) ensureCurrentChapterExpanded()
  void nextTick(() => {
    if (dirListRef.value) dirListRef.value.scrollTop = 0
    if (!filtering) scrollActiveIntoView()
  })
})

watch(query, () => {
  void nextTick(() => {
    if (dirListRef.value) dirListRef.value.scrollTop = 0
  })
})

// If the currently open translation line disappears (technical line re-hidden,
// a protected duplicate run folding, or a quest swap), close its panel.
watch(blocks, (value) => {
  const open = openTranslationBeat.value
  if (open === null) return
  const present = value.some((block) =>
    block.type === 'cutscene'
      ? block.lines.some((line) => line.index === open)
      : block.index === open,
  )
  if (!present) openTranslationBeat.value = null
})

onMounted(() => {
  mounted = true
  disposed = false
  closing = false
  loadSavedProgress()
  if (typeof document !== 'undefined') {
    previouslyFocused =
      document.activeElement instanceof HTMLElement && document.activeElement !== document.body
        ? document.activeElement
        : null
    previousBodyOverflow = document.body.style.overflow
    bodyOverflowSaved = true
    document.body.style.overflow = 'hidden'
  }
  if (typeof window !== 'undefined') {
    if (typeof window.matchMedia === 'function') {
      mediaQuery = window.matchMedia(MOBILE_QUERY)
      isCompact.value = mediaQuery.matches
      mediaHandler = (event: MediaQueryListEvent) => {
        isCompact.value = event.matches
        if (!event.matches) {
          drawerOpen.value = false
          return
        }
        const active = document.activeElement
        if (sidebarRef.value && active instanceof HTMLElement && sidebarRef.value.contains(active)) {
          void nextTick(() => dirToggleRef.value?.focus({ preventScroll: true }))
        }
      }
      if (typeof mediaQuery.addEventListener === 'function') {
        mediaQuery.addEventListener('change', mediaHandler)
      } else if (typeof mediaQuery.addListener === 'function') {
        mediaQuery.addListener(mediaHandler)
      }
    }
    window.addEventListener('keydown', onWindowKeydown, true)
    keydownAttached = true
  }
  void nextTick(() => {
    overlayRef.value?.focus({ preventScroll: true })
  })
  void init()
})

onBeforeUnmount(() => {
  flushProgressSave()
  disposed = true
  mounted = false
  manifestRun += 1
  catalogRun += 1
  questRun += 1
  manifestAbort?.abort()
  catalogAbort?.abort()
  questAbort?.abort()
  manifestAbort = null
  catalogAbort = null
  questAbort = null
  if (keydownAttached && typeof window !== 'undefined') {
    window.removeEventListener('keydown', onWindowKeydown, true)
    keydownAttached = false
  }
  if (mediaQuery && mediaHandler) {
    if (typeof mediaQuery.removeEventListener === 'function') {
      mediaQuery.removeEventListener('change', mediaHandler)
    } else if (typeof mediaQuery.removeListener === 'function') {
      mediaQuery.removeListener(mediaHandler)
    }
  }
  mediaQuery = null
  mediaHandler = null
  cancelScheduledScroll()
  if (directoryScrollRaf && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(directoryScrollRaf)
    directoryScrollRaf = 0
  }
  if (copyTimer) {
    window.clearTimeout(copyTimer)
    copyTimer = 0
  }
  if (liveTimer) {
    window.clearTimeout(liveTimer)
    liveTimer = 0
  }
  if (bodyOverflowSaved && typeof document !== 'undefined') {
    document.body.style.overflow = previousBodyOverflow
    bodyOverflowSaved = false
  }
  const restore = previouslyFocused
  previouslyFocused = null
  if (restore && restore.isConnected) {
    try {
      restore.focus({ preventScroll: true })
    } catch {
      /* ignore */
    }
  }
})
</script>

<template>
  <Teleport to="body">
    <div
      ref="overlayRef"
      class="sr-root"
      role="dialog"
      aria-modal="true"
      :aria-label="dialogLabel"
      lang="zh-CN"
      tabindex="-1"
    >
      <!-- Self-contained icon sprite (no external assets). -->
      <svg class="sr-sprite" aria-hidden="true" focusable="false" width="0" height="0">
        <symbol id="sr-i-close" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18" /></symbol>
        <symbol id="sr-i-link" viewBox="0 0 24 24">
          <path d="M10 13a5 5 0 007.54.54l3-3a5 5 0 00-7.07-7.07l-1.72 1.71" />
          <path d="M14 11a5 5 0 00-7.54-.54l-3 3a5 5 0 007.07 7.07l1.71-1.71" />
        </symbol>
        <symbol id="sr-i-check" viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7" /></symbol>
        <symbol id="sr-i-alert" viewBox="0 0 24 24">
          <path d="M12 3.5L22 20H2L12 3.5z" />
          <path d="M12 9.5v4.5" />
          <path d="M12 17.2h.01" />
        </symbol>
        <symbol id="sr-i-menu" viewBox="0 0 24 24"><path d="M4 7h16M4 12h16M4 17h10" /></symbol>
        <symbol id="sr-i-search" viewBox="0 0 24 24">
          <circle cx="11" cy="11" r="6.5" />
          <path d="M20 20l-4-4" />
        </symbol>
        <symbol id="sr-i-chevron-down" viewBox="0 0 24 24"><path d="M6 9l6 6 6-6" /></symbol>
        <symbol id="sr-i-chevron-up" viewBox="0 0 24 24"><path d="M6 15l6-6 6 6" /></symbol>
        <symbol id="sr-i-chevron-left" viewBox="0 0 24 24"><path d="M15 6l-6 6 6 6" /></symbol>
        <symbol id="sr-i-chevron-right" viewBox="0 0 24 24"><path d="M9 6l6 6-6 6" /></symbol>
        <symbol id="sr-i-arrow-left" viewBox="0 0 24 24"><path d="M19 12H5M11 18l-6-6 6-6" /></symbol>
        <symbol id="sr-i-arrow-right" viewBox="0 0 24 24"><path d="M5 12h14M13 6l6 6-6 6" /></symbol>
        <symbol id="sr-i-arrow-up" viewBox="0 0 24 24"><path d="M12 19V5M6 11l6-6 6 6" /></symbol>
        <symbol id="sr-i-target" viewBox="0 0 24 24">
          <circle cx="12" cy="12" r="7" />
          <path d="M12 2v4M12 18v4M2 12h4M18 12h4" />
          <circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none" />
        </symbol>
        <symbol id="sr-i-book" viewBox="0 0 24 24">
          <path d="M12 6.5C10 5 7 4.3 4 4.3V18c3 0 6 .7 8 2.2 2-1.5 5-2.2 8-2.2V4.3c-3 0-6 .7-8 2.2z" />
          <path d="M12 6.5V20" />
        </symbol>
        <symbol id="sr-i-todo" viewBox="0 0 24 24">
          <rect x="4" y="4" width="16" height="16" rx="3" />
          <path d="M8 12.2l2.8 2.8L16 9.5" />
        </symbol>
        <symbol id="sr-i-help" viewBox="0 0 24 24">
          <circle cx="12" cy="12" r="8.5" />
          <path d="M9.6 9.3a2.5 2.5 0 115 0c0 1.6-2.5 2-2.5 4" />
          <path d="M12 17.5h.01" />
        </symbol>
        <symbol id="sr-i-film" viewBox="0 0 24 24">
          <rect x="3" y="5" width="18" height="14" rx="2.5" />
          <path d="M7.5 5v14M16.5 5v14M3 10h4.5M3 14h4.5M16.5 10H21M16.5 14H21" />
        </symbol>
        <symbol id="sr-i-refresh" viewBox="0 0 24 24">
          <path d="M20 12a8 8 0 11-2.34-5.66" />
          <path d="M20 4.5V10h-5.5" />
        </symbol>
        <symbol id="sr-i-info" viewBox="0 0 24 24">
          <circle cx="12" cy="12" r="8.5" />
          <path d="M12 11v5" />
          <path d="M12 7.7h.01" />
        </symbol>
        <symbol id="sr-i-diamond" viewBox="0 0 24 24">
          <path d="M12 2.5l5.2 9.5-5.2 9.5L6.8 12 12 2.5z" fill="currentColor" stroke="none" />
        </symbol>
        <symbol id="sr-i-spark" viewBox="0 0 24 24">
          <path d="M12 2l2.1 7.9L22 12l-7.9 2.1L12 22l-2.1-7.9L2 12l7.9-2.1L12 2z" fill="currentColor" stroke="none" />
        </symbol>
        <symbol id="sr-i-translate" viewBox="0 0 24 24">
          <path d="M4 6h8M8 4v2M6.2 6c0 3-1.3 5.2-3.2 6.6M5.5 9.2c1.1 1.6 2.7 2.8 4.5 3.4" />
          <path d="M12.8 19.5l3.4-8.5 3.4 8.5M14 16.8h4.4" />
        </symbol>
      </svg>

      <!-- Top bar -->
      <header class="sr-topbar">
        <div class="sr-topbar-left">
          <button
            v-if="isCompact"
            ref="dirToggleRef"
            type="button"
            class="sr-top-btn sr-dir-toggle"
            :aria-expanded="drawerOpen"
            aria-controls="sr-directory"
            aria-label="打开剧情目录"
            @click="openDrawer"
          >
            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-menu" /></svg>
            <span>目录</span>
          </button>
          <div class="sr-brand" aria-hidden="true">
            <span class="sr-brand-seal">阅</span>
            <span class="sr-brand-text">
              <span class="sr-brand-title">剧情阅读</span>
              <span class="sr-brand-sub">FFXIV STORY ARCHIVE</span>
            </span>
          </div>
        </div>
        <div class="sr-topbar-right">
          <span class="sr-version-pill" :title="versionTitle">
            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-spark" /></svg>
            <span class="sr-ver-full">剧情版本 {{ versionLabel }}</span>
          </span>
          <button
            type="button"
            class="sr-top-btn sr-share-btn"
            :class="{ 'is-ok': copyState === 'ok', 'is-fail': copyState === 'fail' }"
            :disabled="!canShare"
            :aria-label="shareAriaLabel"
            :title="shareTitle"
            @click="copyShareLink"
          >
            <svg class="sr-icon" aria-hidden="true">
              <use :href="copyState === 'ok' ? '#sr-i-check' : copyState === 'fail' ? '#sr-i-alert' : '#sr-i-link'" />
            </svg>
            <span class="sr-share-text">{{ shareLabel }}</span>
          </button>
          <button
            type="button"
            class="sr-top-btn sr-close-btn"
            aria-label="关闭阅读"
            title="关闭阅读（Esc）"
            @click="requestClose"
          >
            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-close" /></svg>
            <span class="sr-close-text">关闭阅读</span>
          </button>
        </div>
      </header>

      <div class="sr-body">
        <!-- Directory -->
        <aside
          id="sr-directory"
          ref="sidebarRef"
          class="sr-sidebar"
          :class="{ 'is-open': drawerOpen }"
          :role="isCompact ? 'dialog' : undefined"
          :aria-modal="isCompact && drawerOpen ? 'true' : undefined"
          :aria-label="'剧情目录'"
          :aria-hidden="isCompact && !drawerOpen ? 'true' : undefined"
          tabindex="-1"
        >
          <div class="sr-dir-head">
            <div class="sr-dir-title-row">
              <div class="sr-dir-heading">
                <p class="sr-eyebrow">STORY CATALOG</p>
                <h2 class="sr-dir-title">剧情目录</h2>
              </div>
              <button
                v-if="isCompact"
                type="button"
                class="sr-icon-btn sr-dir-close"
                aria-label="关闭目录"
                title="关闭目录"
                @click="closeDrawer(true)"
              >
                <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-close" /></svg>
              </button>
            </div>
            <div class="sr-search">
              <span class="sr-search-icon" aria-hidden="true">
                <svg class="sr-icon"><use href="#sr-i-search" /></svg>
              </span>
              <input
                ref="filterInputRef"
                v-model="query"
                type="search"
                class="sr-search-input"
                placeholder="筛选章节或任务…"
                aria-label="筛选章节或任务"
                autocomplete="off"
                spellcheck="false"
                enterkeyhint="search"
                @keydown.enter.prevent="onFilterEnter"
              />
              <button
                v-if="query"
                type="button"
                class="sr-search-clear"
                aria-label="清除筛选"
                title="清除筛选"
                @click="clearFilter"
              >
                <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-close" /></svg>
              </button>
            </div>
            <div class="sr-dir-meta">
              <template v-if="catalog">
                <template v-if="isFiltering">匹配 {{ filteredQuestTotal }} 个任务 · {{ filteredChapters.length }} 章</template>
                <template v-else>{{ catalogStats.chapters }} 个章节 · {{ catalogStats.quests }} 个任务</template>
              </template>
              <template v-else-if="manifestLoading || catalogLoading">正在载入剧情目录…</template>
              <template v-else>剧情目录暂不可用</template>
            </div>
          </div>

          <div id="sr-dir-list" ref="dirListRef" class="sr-dir-list">
            <!-- loading -->
            <div
              v-if="manifestLoading || (catalogLoading && !catalog)"
              class="sr-dir-skeleton"
              role="status"
              aria-label="正在载入剧情目录"
            >
              <div v-for="n in 7" :key="n" class="sr-sk sr-sk--chapter" :style="{ width: 54 + ((n * 13) % 32) + '%' }"></div>
            </div>

            <!-- error -->
            <div v-else-if="manifestError || catalogError" class="sr-dir-error" role="alert">
              <span class="sr-dir-error-icon" aria-hidden="true">
                <svg class="sr-icon"><use href="#sr-i-alert" /></svg>
              </span>
              <p class="sr-dir-error-title">{{ manifestError ? '清单加载失败' : '目录加载失败' }}</p>
              <p class="sr-dir-error-msg">{{ manifestError || catalogError }}</p>
              <button type="button" class="sr-btn sr-btn--small sr-btn--primary" @click="retryDirectory">
                <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-refresh" /></svg>
                <span>重试</span>
              </button>
            </div>

            <!-- empty -->
            <div v-else-if="filteredChapters.length === 0" class="sr-dir-empty">
              <svg class="sr-icon sr-dir-empty-icon" aria-hidden="true"><use href="#sr-i-search" /></svg>
              <p>{{ isFiltering ? '没有找到匹配的章节或任务' : '剧情目录为空' }}</p>
              <button v-if="isFiltering" type="button" class="sr-btn sr-btn--small sr-btn--ghost" @click="clearFilter">
                清除筛选
              </button>
            </div>

            <!-- chapters -->
            <template v-else>
              <section
                v-for="item in filteredChapters"
                :key="item.chapter.id"
                class="sr-chapter"
                :data-chapter-id="item.chapter.id"
              >
                <button
                  type="button"
                  class="sr-chapter-head"
                  :class="{ 'is-static': isFiltering }"
                  :aria-expanded="isChapterExpanded(item.chapter)"
                  :aria-controls="'sr-ch-' + item.chapter.id"
                  :disabled="isFiltering"
                  @click="toggleChapter(item.chapter)"
                >
                  <svg
                    class="sr-icon sr-chevron"
                    :class="{ 'is-open': isChapterExpanded(item.chapter) }"
                    aria-hidden="true"
                  >
                    <use href="#sr-i-chevron-down" />
                  </svg>
                  <span class="sr-chapter-title">
                    <template v-for="(part, pi) in item.titleParts" :key="pi"><mark v-if="part.hit" class="sr-mark">{{ part.text }}</mark><template v-else>{{ part.text }}</template></template>
                  </span>
                  <span v-if="isCategoryChapter(item.chapter)" class="sr-chapter-badge">分类</span>
                  <span class="sr-chapter-count">{{ item.quests.length }}</span>
                </button>
                <ul v-if="isChapterExpanded(item.chapter)" :id="'sr-ch-' + item.chapter.id" class="sr-quest-list">
                  <li v-for="qf in item.quests" :key="qf.quest.id">
                    <button
                      type="button"
                      class="sr-quest-item"
                      :class="{ 'is-active': qf.quest.id === currentQuestId }"
                      :aria-current="qf.quest.id === currentQuestId ? 'true' : undefined"
                      :data-quest-id="qf.quest.id"
                      :title="qf.quest.sheet || undefined"
                      @click="onSelectQuest(qf.quest)"
                    >
                      <span class="sr-quest-name">
                        <template v-for="(part, pi) in qf.nameParts" :key="pi"><mark v-if="part.hit" class="sr-mark">{{ part.text }}</mark><template v-else>{{ part.text }}</template></template>
                      </span>
                      <span v-if="qf.quest.id === currentQuestId" class="sr-quest-active-dot" aria-hidden="true"></span>
                    </button>
                  </li>
                  <li v-if="item.quests.length === 0" class="sr-quest-empty">本章暂无任务</li>
                </ul>
              </section>
            </template>
          </div>
        </aside>

        <!-- Reader -->
        <main ref="mainRef" class="sr-main" tabindex="-1" aria-label="阅读区">
          <div ref="scrollRef" class="sr-scroll" @scroll.passive="onScroll">
            <!-- Locator bar -->
            <div
              v-if="quest && locateState !== 'none'"
              ref="locatorRef"
              class="sr-locator-wrap"
              :class="{
                'is-sticky':
                  locateState === 'beat' || locateState === 'text' || locateState === 'ambiguous',
              }"
            >
              <div class="sr-locator" :class="'is-' + locateState" role="group" aria-label="文本定位结果">
                <span class="sr-locator-icon" aria-hidden="true">
                  <svg class="sr-icon">
                    <use
                      :href="
                        locateState === 'beat' || locateState === 'text' || locateState === 'ambiguous'
                          ? '#sr-i-target'
                          : '#sr-i-alert'
                      "
                    />
                  </svg>
                </span>
                <div class="sr-locator-body">
                  <template v-if="locateState === 'beat'">
                    <p class="sr-locator-title">
                      已定位到指定行<span class="sr-locator-tail"><span class="sr-locator-dot" aria-hidden="true">·</span>第 {{ (highlightIndex ?? 0) + 1 }} 行</span>
                    </p>
                    <p v-if="locateNote" class="sr-locator-note">{{ locateNote }}</p>
                  </template>
                  <template v-else-if="locateState === 'text'">
                    <p class="sr-locator-title">
                      已定位到{{ matchTier === 'exact' ? '完全匹配' : '规范化匹配' }}的文本<span class="sr-locator-tail"><span class="sr-locator-dot" aria-hidden="true">·</span>第 {{ (highlightIndex ?? 0) + 1 }} 行</span>
                    </p>
                    <p class="sr-locator-quote" :title="locateTargetText ?? ''">“{{ locateTargetText }}”</p>
                    <p v-if="locateNote" class="sr-locator-note">{{ locateNote }}</p>
                  </template>
                  <template v-else-if="locateState === 'ambiguous'">
                    <p class="sr-locator-title">
                      {{ matchTier === 'exact' ? '完全匹配' : '规范化匹配' }} {{ matchIndices.length }} 处<span class="sr-locator-tail"><span class="sr-locator-dot" aria-hidden="true">·</span>当前第 {{ matchPos + 1 }} 处</span>
                    </p>
                    <p class="sr-locator-quote" :title="locateTargetText ?? ''">“{{ locateTargetText }}”</p>
                    <p v-if="locateNote" class="sr-locator-note">{{ locateNote }}</p>
                  </template>
                  <template v-else-if="locateState === 'miss-text'">
                    <p class="sr-locator-title">未找到匹配的文本</p>
                    <p class="sr-locator-quote" :title="locateTargetText ?? ''">“{{ locateTargetText }}”</p>
                    <p class="sr-locator-note">
                      {{ locateNote ? locateNote + ' ' : '' }}已按“精确匹配 → 忽略 SeString 标签与空白差异”查找，仍无结果。可能因版本差异未收录，可尝试切换前后任务，或返回搜索重新定位。
                    </p>
                  </template>
                  <template v-else-if="locateState === 'miss-beat'">
                    <p class="sr-locator-title">{{ missBeatMessage }}</p>
                    <p class="sr-locator-note">该任务共 {{ totalBeatCount }} 行。可返回搜索重新选择，或从目录浏览其他任务。</p>
                  </template>
                  <template v-else>
                    <p class="sr-locator-title">无法准确定位指定行</p>
                    <p class="sr-locator-note">
                      {{ releaseMismatchMessage }}已为你打开该任务，但未标出指定行，以免错标；可重新搜索定位，或切换其他任务。
                    </p>
                  </template>
                </div>
                <div v-if="locateState === 'ambiguous'" class="sr-locator-actions">
                  <span class="sr-match-counter" aria-hidden="true">第 {{ matchPos + 1 }} / {{ matchIndices.length }} 处</span>
                  <button type="button" class="sr-mini-btn" title="定位到上一处匹配" @click="goToMatch(-1)">
                    <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-chevron-left" /></svg>
                    <span>上一处</span>
                  </button>
                  <button type="button" class="sr-mini-btn" title="定位到下一处匹配" @click="goToMatch(1)">
                    <span>下一处</span>
                    <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-chevron-right" /></svg>
                  </button>
                </div>
              </div>
            </div>

            <!-- Manifest loading -->
            <div v-if="manifestLoading" class="sr-state sr-state--loading" role="status" aria-live="polite">
              <div class="sr-spinner" aria-hidden="true"><span></span></div>
              <p class="sr-state-title">正在打开剧情档案…</p>
              <p class="sr-state-sub">正在读取剧情数据清单</p>
            </div>

            <!-- Manifest error -->
            <div v-else-if="manifestError" class="sr-state sr-state--error" role="alert">
              <span class="sr-state-icon" aria-hidden="true">
                <svg class="sr-icon"><use href="#sr-i-alert" /></svg>
              </span>
              <h2 class="sr-state-title">剧情档案暂时无法打开</h2>
              <p class="sr-state-msg">{{ manifestError }}</p>
              <div class="sr-state-actions">
                <button type="button" class="sr-btn sr-btn--primary" @click="init">
                  <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-refresh" /></svg>
                  <span>重新加载</span>
                </button>
              </div>
              <p class="sr-state-hint">你可以稍后重试，或按 <kbd>Esc</kbd> 返回搜索。</p>
            </div>

            <!-- Quest selected -->
            <template v-else-if="currentQuestId !== null">
              <template v-if="quest">
                <article class="sr-article" :key="quest.id" aria-labelledby="sr-quest-title">
                  <header class="sr-quest-head">
                    <p class="sr-eyebrow sr-quest-eyebrow">
                      <span class="sr-eyebrow-rule" aria-hidden="true"></span>
                      <span v-if="currentChapter">
                        {{ isCategoryChapter(currentChapter) ? '分类篇 · ' : '' }}{{ currentChapter.title || '未命名章节' }}
                      </span>
                      <span v-else>剧情正文</span>
                    </p>
                    <h1 id="sr-quest-title" ref="headingRef" class="sr-quest-title" tabindex="-1">
                      {{ questDisplayName }}
                    </h1>
                    <div class="sr-quest-meta">
                      <span class="sr-meta-item">任务 #{{ quest.id }}</span>
                      <span class="sr-meta-item"><span class="sr-meta-sep" aria-hidden="true">·</span>{{ quest.beats.length }} 行文本</span>
                      <span class="sr-meta-item sr-meta-version" :title="versionTitle"><span class="sr-meta-sep" aria-hidden="true">·</span>剧情版本 {{ versionLabel }}</span>
                    </div>
                    <div class="sr-ornament" aria-hidden="true">
                      <span class="sr-ornament-line"></span>
                      <svg class="sr-icon"><use href="#sr-i-diamond" /></svg>
                      <span class="sr-ornament-line"></span>
                    </div>
                  </header>

                  <div v-if="blocks.length === 0" class="sr-empty-quest">
                    <p>{{ quest.beats.length === 0 ? '该任务暂无可显示的剧情文本。' : '该任务的内容均为技术标记，已隐藏。' }}</p>
                  </div>

                  <div v-else class="sr-beats">
                    <template v-for="block in blocks" :key="block.key">
                      <!-- Cutscene (kind 4 marker + following kind 8 lines) -->
                      <section
                        v-if="block.type === 'cutscene'"
                        class="sr-cutscene"
                        :class="{ 'is-solo': block.lines.length === 0 }"
                      >
                        <header
                          v-if="block.markerIndex !== null"
                          class="sr-cutscene-head"
                          :class="{
                            'is-located': block.markerIndex !== null && isLocated(block.markerIndex),
                            'is-match': block.markerIndex !== null && isOtherMatch(block.markerIndex),
                          }"
                          :data-beat-index="block.markerIndex"
                        >
                          <span class="sr-cutscene-badge">
                            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-film" /></svg>
                            <span>过场演出</span>
                          </span>
                          <span v-if="block.markerNote" class="sr-cutscene-note">{{ block.markerNote }}</span>
                          <span v-if="block.markerIndex !== null && isLocated(block.markerIndex)" class="sr-loc-tag">定位</span>
                        </header>
                        <header v-else class="sr-cutscene-head sr-cutscene-head--plain">
                          <span class="sr-cutscene-badge">
                            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-film" /></svg>
                            <span>过场演出</span>
                          </span>
                        </header>
                        <div v-if="block.lines.length > 0" class="sr-cut-lines">
                          <div
                            v-for="line in block.lines"
                            :key="line.index"
                            class="sr-cut-line"
                            :class="{ 'is-located': isLocated(line.index), 'is-match': isOtherMatch(line.index) }"
                            :data-beat-index="line.index"
                          >
                            <div class="sr-cut-meta">
                              <span class="sr-cut-speaker" :class="{ 'is-narration': line.narration }">{{ line.speaker }}</span>
                              <button
                                v-if="line.repeatCount > 1 && line.isFirst && line.canToggle"
                                type="button"
                                class="sr-repeat-badge is-toggle"
                                :aria-expanded="!line.folded"
                                :aria-label="(line.folded ? '展开 ' : '折叠 ') + line.repeatCount + ' 行完全相同的台词'"
                                :title="line.folded ? '相邻 ' + line.repeatCount + ' 行完全重复，点击展开' : '点击折叠相邻 ' + line.repeatCount + ' 行重复台词'"
                                @click="toggleRepeatRun(line.runStart)"
                              >
                                <svg class="sr-icon" aria-hidden="true">
                                  <use :href="line.folded ? '#sr-i-chevron-down' : '#sr-i-chevron-up'" />
                                </svg>
                                <span>重复 ×{{ line.repeatCount }}</span>
                              </button>
                              <span
                                v-else-if="line.repeatCount > 1 && line.isFirst"
                                class="sr-repeat-badge is-static"
                                title="定位目标位于重复台词中，已保持展开"
                              >
                                <span>重复 ×{{ line.repeatCount }}</span>
                              </span>
                              <span v-if="isLocated(line.index)" class="sr-loc-tag">定位</span>
                              <button
                                type="button"
                                class="sr-trans-toggle"
                                :class="{ 'is-open': openTranslationBeat === line.index }"
                                :aria-expanded="openTranslationBeat === line.index"
                                :aria-controls="'sr-trans-' + line.index"
                                aria-label="译文对照"
                                :title="openTranslationBeat === line.index ? '收起本行译文对照' : '查看本行日英译文对照'"
                                @click="toggleTranslation(line.index)"
                              >
                                <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-translate" /></svg>
                                <span>对照</span>
                              </button>
                            </div>
                            <p class="sr-text" v-text="line.text"></p>
                            <div
                              v-if="openTranslationBeat === line.index"
                              :id="'sr-trans-' + line.index"
                              class="sr-translation-panel"
                              role="region"
                              aria-label="译文对照"
                            >
                              <LineTranslations
                                :release="releaseLabel"
                                :quest-id="quest.id"
                                :beat="line.index"
                                :original-text="line.text"
                                @close="closeTranslation"
                              />
                            </div>
                          </div>
                        </div>
                      </section>

                      <!-- Quest start / end boundary (kind 5 / 6) -->
                      <div
                        v-else-if="block.type === 'boundary'"
                        class="sr-boundary"
                        :class="{ 'is-located': isLocated(block.index), 'is-match': isOtherMatch(block.index) }"
                        :data-beat-index="block.index"
                      >
                        <span class="sr-boundary-rule" aria-hidden="true"></span>
                        <span class="sr-boundary-label">
                          <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-diamond" /></svg>
                          <span>{{ block.label }}</span>
                        </span>
                        <span v-if="showBoundaryNote(block)" class="sr-boundary-note">{{ block.note }}</span>
                        <span v-if="isLocated(block.index)" class="sr-loc-tag">定位</span>
                        <span class="sr-boundary-rule" aria-hidden="true"></span>
                      </div>

                      <!-- Dialogue (kind 3) -->
                      <div
                        v-else-if="block.type === 'dialogue'"
                        class="sr-beat sr-dialogue"
                        :class="[
                          {
                            'is-located': isLocated(block.index),
                            'is-match': isOtherMatch(block.index),
                            'is-narration': block.narration,
                          },
                          'tone-' + block.tone,
                        ]"
                        :data-beat-index="block.index"
                      >
                        <div v-if="!block.narration" class="sr-avatar" :class="'tone-' + block.tone" aria-hidden="true">
                          {{ block.initial }}
                        </div>
                        <div class="sr-dialogue-body">
                          <div class="sr-dialogue-meta">
                            <span class="sr-speaker" :class="{ 'is-narration': block.narration }">{{ block.speaker }}</span>
                            <button
                              v-if="block.repeatCount > 1 && block.isFirst && block.canToggle"
                              type="button"
                              class="sr-repeat-badge is-toggle"
                              :aria-expanded="!block.folded"
                              :aria-label="(block.folded ? '展开 ' : '折叠 ') + block.repeatCount + ' 行完全相同的台词'"
                              :title="block.folded ? '相邻 ' + block.repeatCount + ' 行完全重复，点击展开' : '点击折叠相邻 ' + block.repeatCount + ' 行重复台词'"
                              @click="toggleRepeatRun(block.runStart)"
                            >
                              <svg class="sr-icon" aria-hidden="true">
                                <use :href="block.folded ? '#sr-i-chevron-down' : '#sr-i-chevron-up'" />
                              </svg>
                              <span>重复 ×{{ block.repeatCount }}</span>
                            </button>
                            <span
                              v-else-if="block.repeatCount > 1 && block.isFirst"
                              class="sr-repeat-badge is-static"
                              title="定位目标位于重复台词中，已保持展开"
                            >
                              <span>重复 ×{{ block.repeatCount }}</span>
                            </span>
                            <span v-if="isLocated(block.index)" class="sr-loc-tag">定位</span>
                            <button
                              type="button"
                              class="sr-trans-toggle"
                              :class="{ 'is-open': openTranslationBeat === block.index }"
                              :aria-expanded="openTranslationBeat === block.index"
                              :aria-controls="'sr-trans-' + block.index"
                              aria-label="译文对照"
                              :title="openTranslationBeat === block.index ? '收起本行译文对照' : '查看本行日英译文对照'"
                              @click="toggleTranslation(block.index)"
                            >
                              <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-translate" /></svg>
                              <span>对照</span>
                            </button>
                          </div>
                          <p class="sr-text" v-text="block.text"></p>
                          <div
                            v-if="openTranslationBeat === block.index"
                            :id="'sr-trans-' + block.index"
                            class="sr-translation-panel"
                            role="region"
                            aria-label="译文对照"
                          >
                            <LineTranslations
                              :release="releaseLabel"
                              :quest-id="quest.id"
                              :beat="block.index"
                              :original-text="block.text"
                              @close="closeTranslation"
                            />
                          </div>
                        </div>
                      </div>

                      <!-- Journal (kind 0) -->
                      <div
                        v-else-if="block.type === 'journal'"
                        class="sr-beat sr-card sr-journal"
                        :class="{ 'is-located': isLocated(block.index), 'is-match': isOtherMatch(block.index) }"
                        :data-beat-index="block.index"
                      >
                        <div class="sr-card-head">
                          <span class="sr-card-label">
                            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-book" /></svg>
                            <span>{{ block.label }}</span>
                          </span>
                          <span v-if="block.note" class="sr-card-note">{{ block.note }}</span>
                          <span v-if="isLocated(block.index)" class="sr-loc-tag">定位</span>
                          <button
                            v-if="block.translatable"
                            type="button"
                            class="sr-trans-toggle sr-trans-toggle--card"
                            :class="{ 'is-open': openTranslationBeat === block.index }"
                            :aria-expanded="openTranslationBeat === block.index"
                            :aria-controls="'sr-trans-' + block.index"
                            aria-label="译文对照"
                            :title="openTranslationBeat === block.index ? '收起本段译文对照' : '查看本段日英译文对照'"
                            @click="toggleTranslation(block.index)"
                          >
                            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-translate" /></svg>
                            <span>对照</span>
                          </button>
                        </div>
                        <p class="sr-text" v-text="block.text"></p>
                        <div
                          v-if="openTranslationBeat === block.index"
                          :id="'sr-trans-' + block.index"
                          class="sr-translation-panel"
                          role="region"
                          aria-label="译文对照"
                        >
                          <LineTranslations
                            :release="releaseLabel"
                            :quest-id="quest.id"
                            :beat="block.index"
                            :original-text="block.text"
                            @close="closeTranslation"
                          />
                        </div>
                      </div>

                      <!-- Todo / objective (kind 1) -->
                      <div
                        v-else-if="block.type === 'todo'"
                        class="sr-beat sr-card sr-todo"
                        :class="{ 'is-located': isLocated(block.index), 'is-match': isOtherMatch(block.index) }"
                        :data-beat-index="block.index"
                      >
                        <div class="sr-card-head">
                          <span class="sr-card-label">
                            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-todo" /></svg>
                            <span>{{ block.label }}</span>
                          </span>
                          <span v-if="block.note" class="sr-card-note">{{ block.note }}</span>
                          <span v-if="isLocated(block.index)" class="sr-loc-tag">定位</span>
                          <button
                            v-if="block.translatable"
                            type="button"
                            class="sr-trans-toggle sr-trans-toggle--card"
                            :class="{ 'is-open': openTranslationBeat === block.index }"
                            :aria-expanded="openTranslationBeat === block.index"
                            :aria-controls="'sr-trans-' + block.index"
                            aria-label="译文对照"
                            :title="openTranslationBeat === block.index ? '收起本段译文对照' : '查看本段日英译文对照'"
                            @click="toggleTranslation(block.index)"
                          >
                            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-translate" /></svg>
                            <span>对照</span>
                          </button>
                        </div>
                        <p class="sr-text" v-text="block.text"></p>
                        <div
                          v-if="openTranslationBeat === block.index"
                          :id="'sr-trans-' + block.index"
                          class="sr-translation-panel"
                          role="region"
                          aria-label="译文对照"
                        >
                          <LineTranslations
                            :release="releaseLabel"
                            :quest-id="quest.id"
                            :beat="block.index"
                            :original-text="block.text"
                            @close="closeTranslation"
                          />
                        </div>
                      </div>

                      <!-- Choice prompt (kind 2) -->
                      <div
                        v-else-if="block.type === 'choice'"
                        class="sr-beat sr-card sr-choice"
                        :class="{ 'is-located': isLocated(block.index), 'is-match': isOtherMatch(block.index) }"
                        :data-beat-index="block.index"
                      >
                        <div class="sr-card-head">
                          <span class="sr-card-label">
                            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-help" /></svg>
                            <span>{{ block.label }}</span>
                          </span>
                          <span v-if="block.note" class="sr-card-note">{{ block.note }}</span>
                          <span v-if="isLocated(block.index)" class="sr-loc-tag">定位</span>
                          <button
                            v-if="block.translatable"
                            type="button"
                            class="sr-trans-toggle sr-trans-toggle--card"
                            :class="{ 'is-open': openTranslationBeat === block.index }"
                            :aria-expanded="openTranslationBeat === block.index"
                            :aria-controls="'sr-trans-' + block.index"
                            aria-label="译文对照"
                            :title="openTranslationBeat === block.index ? '收起本段译文对照' : '查看本段日英译文对照'"
                            @click="toggleTranslation(block.index)"
                          >
                            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-translate" /></svg>
                            <span>对照</span>
                          </button>
                        </div>
                        <p class="sr-text" v-text="block.text"></p>
                        <div
                          v-if="openTranslationBeat === block.index"
                          :id="'sr-trans-' + block.index"
                          class="sr-translation-panel"
                          role="region"
                          aria-label="译文对照"
                        >
                          <LineTranslations
                            :release="releaseLabel"
                            :quest-id="quest.id"
                            :beat="block.index"
                            :original-text="block.text"
                            @close="closeTranslation"
                          />
                        </div>
                      </div>

                      <!-- CG (kind 7) -->
                      <div
                        v-else-if="block.type === 'cg'"
                        class="sr-beat sr-card sr-cg"
                        :class="{ 'is-located': isLocated(block.index), 'is-match': isOtherMatch(block.index) }"
                        :data-beat-index="block.index"
                      >
                        <div class="sr-card-head">
                          <span class="sr-card-label">
                            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-film" /></svg>
                            <span>{{ block.label }}</span>
                          </span>
                          <span v-if="block.note" class="sr-card-note">{{ block.note }}</span>
                          <span v-if="isLocated(block.index)" class="sr-loc-tag">定位</span>
                        </div>
                        <p class="sr-cg-title" v-text="block.text"></p>
                      </div>

                      <!-- Graceful fallback for any future kind -->
                      <div
                        v-else
                        class="sr-beat sr-card sr-other"
                        :class="{ 'is-located': isLocated(block.index), 'is-match': isOtherMatch(block.index) }"
                        :data-beat-index="block.index"
                      >
                        <div class="sr-card-head">
                          <span class="sr-card-label">
                            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-info" /></svg>
                            <span>{{ block.label }}</span>
                          </span>
                          <span v-if="block.note" class="sr-card-note">{{ block.note }}</span>
                          <span v-if="isLocated(block.index)" class="sr-loc-tag">定位</span>
                        </div>
                        <p class="sr-text" v-text="block.text"></p>
                      </div>
                    </template>
                  </div>

                  <footer class="sr-quest-foot">
                    <nav v-if="canPager" class="sr-pager" aria-label="前后任务">
                      <button
                        type="button"
                        class="sr-pager-btn sr-pager-prev"
                        :disabled="!prevEntry"
                        @click="goRelative(-1)"
                      >
                        <span class="sr-pager-dir">
                          <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-arrow-left" /></svg>
                          <span>上一任务</span>
                        </span>
                        <span class="sr-pager-name">{{ prevEntry ? prevEntry.name || '未命名任务' : '已是首个任务' }}</span>
                      </button>
                      <button
                        type="button"
                        class="sr-pager-btn sr-pager-next"
                        :disabled="!nextEntry"
                        @click="goRelative(1)"
                      >
                        <span class="sr-pager-dir">
                          <span>下一任务</span>
                          <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-arrow-right" /></svg>
                        </span>
                        <span class="sr-pager-name">{{ nextEntry ? nextEntry.name || '未命名任务' : '已是最后一个任务' }}</span>
                      </button>
                    </nav>
                    <div class="sr-foot-meta">
                      <span class="sr-foot-version">剧情数据版本 {{ versionLabel }}<wbr /><span class="sr-foot-release"><span class="sr-foot-release-label"><span class="sr-foot-sep" aria-hidden="true">·</span>发布 </span>{{ releaseLabel }}</span></span>
                      <span class="sr-foot-esc">按 <kbd>Esc</kbd> 返回搜索</span>
                    </div>
                  </footer>
                </article>
              </template>

              <!-- Quest error -->
              <div v-else-if="questError" class="sr-state sr-state--error" role="alert">
                <span class="sr-state-icon" aria-hidden="true">
                  <svg class="sr-icon"><use href="#sr-i-alert" /></svg>
                </span>
                <h2 class="sr-state-title">任务加载失败</h2>
                <p class="sr-state-msg">{{ questError }}</p>
                <div class="sr-state-actions">
                  <button type="button" class="sr-btn sr-btn--primary" @click="retryQuest">
                    <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-refresh" /></svg>
                    <span>重新加载</span>
                  </button>
                  <button v-if="catalog" type="button" class="sr-btn sr-btn--ghost" @click="openDirectoryFromMain">
                    <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-book" /></svg>
                    <span>打开目录</span>
                  </button>
                </div>
                <p class="sr-state-hint">
                  任务编号 #{{ currentQuestId }} · 按 <kbd>Esc</kbd> 可返回搜索。
                </p>
              </div>

              <!-- Quest loading skeleton -->
              <div v-else class="sr-quest-loading" role="status" aria-live="polite">
                <div class="sr-skeleton" aria-hidden="true">
                  <div class="sr-sk sr-sk--eyebrow"></div>
                  <div class="sr-sk sr-sk--title"></div>
                  <div class="sr-sk sr-sk--meta"></div>
                  <div class="sr-sk-orb"></div>
                  <div class="sr-sk sr-sk--line sr-sk--w90"></div>
                  <div class="sr-sk sr-sk--line sr-sk--w75"></div>
                  <div class="sr-sk sr-sk--line sr-sk--w95"></div>
                  <div class="sr-sk sr-sk--line sr-sk--w65"></div>
                  <div class="sr-sk sr-sk--line sr-sk--w85"></div>
                </div>
                <p class="sr-quest-loading-caption">正在载入剧情文本…</p>
              </div>
            </template>

            <!-- Welcome / catalog entry -->
            <div v-else class="sr-welcome">
              <div class="sr-welcome-emblem" aria-hidden="true">
                <svg class="sr-icon"><use href="#sr-i-book" /></svg>
              </div>
              <p class="sr-eyebrow">FFXIV STORY ARCHIVE</p>
              <h2 class="sr-welcome-title">择一段故事，静心阅读</h2>
              <p v-if="invalidQuestNotice" class="sr-welcome-notice" role="alert">{{ invalidQuestNotice }}</p>
              <button v-if="savedProgress" type="button" class="sr-continue-card" @click="continueReading">
                <span class="sr-continue-icon" aria-hidden="true">
                  <svg class="sr-icon"><use href="#sr-i-book" /></svg>
                </span>
                <span class="sr-continue-body">
                  <span class="sr-continue-kicker">继续阅读</span>
                  <span class="sr-continue-name">{{ savedProgressName }}</span>
                  <span class="sr-continue-meta">
                    <template v-if="savedProgressSameRelease">上次读至第 {{ savedProgress.beat + 1 }} 行</template>
                    <template v-else>上次进度来自其他剧情版本，将打开任务但不自动定位</template>
                  </span>
                </span>
                <svg class="sr-icon sr-continue-arrow" aria-hidden="true"><use href="#sr-i-arrow-right" /></svg>
              </button>
              <template v-if="catalogError">
                <p class="sr-welcome-text">剧情目录暂时无法载入。</p>
                <p class="sr-welcome-error" role="alert">{{ catalogError }}</p>
                <div class="sr-welcome-actions">
                  <button type="button" class="sr-btn sr-btn--primary" @click="retryDirectory">
                    <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-refresh" /></svg>
                    <span>重试目录</span>
                  </button>
                </div>
              </template>
              <template v-else>
                <p class="sr-welcome-text">
                  <template v-if="catalog && !catalogLoading">
                    共收录 {{ catalogStats.chapters }} 个章节、{{ catalogStats.quests }} 个任务。{{
                      isCompact ? '打开目录，选择想读的章节与任务。' : '从左侧目录选择章节与任务，开始阅读。'
                    }}
                  </template>
                  <template v-else>正在整理剧情目录…</template>
                </p>
                <div class="sr-welcome-actions">
                  <button
                    v-if="isCompact"
                    type="button"
                    class="sr-btn sr-btn--primary"
                    :disabled="!catalog || catalogLoading"
                    @click="openDrawer"
                  >
                    <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-menu" /></svg>
                    <span>打开剧情目录</span>
                  </button>
                  <button
                    v-else
                    type="button"
                    class="sr-btn sr-btn--ghost"
                    :disabled="!catalog || catalogLoading"
                    @click="focusDirectory"
                  >
                    <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-search" /></svg>
                    <span>浏览目录</span>
                  </button>
                </div>
              </template>
              <p class="sr-welcome-hint"><span>剧情数据版本 {{ versionLabel }}</span><span class="sr-welcome-tail"><span class="sr-foot-sep" aria-hidden="true">·</span>按 <kbd>Esc</kbd> 返回搜索</span></p>
            </div>
          </div>

          <button
            v-if="showBackTop"
            type="button"
            class="sr-backtop"
            aria-label="返回顶部"
            title="返回顶部"
            @click="backToTop"
          >
            <svg class="sr-icon" aria-hidden="true"><use href="#sr-i-arrow-up" /></svg>
          </button>
        </main>
      </div>

      <!-- Mobile directory backdrop -->
      <div v-if="isCompact && drawerOpen" class="sr-backdrop" aria-hidden="true" @click="closeDrawer(true)"></div>

      <!-- Copy feedback toast -->
      <Transition name="sr-toast">
        <div v-if="copyState !== 'idle'" class="sr-toast" :class="'is-' + copyState" aria-hidden="true">
          <span class="sr-toast-icon">
            <svg class="sr-icon"><use :href="copyState === 'ok' ? '#sr-i-check' : '#sr-i-alert'" /></svg>
          </span>
          <div class="sr-toast-body">
            <template v-if="copyState === 'ok'">阅读链接已复制到剪贴板</template>
            <template v-else>
              <span>复制失败，请手动复制链接：</span>
              <code class="sr-toast-link">{{ copiedLink }}</code>
            </template>
          </div>
        </div>
      </Transition>

      <!-- Screen-reader live region -->
      <p class="sr-sr-only" role="status" aria-live="polite" aria-atomic="true">{{ liveMessage }}</p>
    </div>
  </Teleport>
</template>

<style scoped>
/* ==========================================================================
 * Story reader — self-contained full-screen reading experience.
 * All selectors are scoped under .sr-root; no global styles are emitted.
 * ========================================================================== */

.sr-root {
  --sr-ink: #e9e3d7;
  --sr-ink-strong: #f8f3e9;
  --sr-ink-soft: #cbc4b6;
  --sr-muted: #9aa5b6;
  --sr-faint: #7b8698;
  --sr-gold: #e2c17f;
  --sr-gold-strong: #f0d49a;
  --sr-gold-dim: #b69455;
  --sr-blue: #a8c7ff;
  --sr-blue-soft: #c9dcff;
  --sr-mint: #b6d9c3;
  --sr-amber: #f0cf91;
  --sr-rose: #f0b4a8;
  --sr-line: rgba(226, 193, 127, 0.16);
  --sr-line-soft: rgba(233, 227, 215, 0.08);
  --sr-line-blue: rgba(168, 199, 255, 0.18);
  --sr-serif: "Noto Serif SC", "Source Han Serif SC", "Songti SC", "STSong", "SimSun", "Times New Roman", serif;
  --sr-sans: "Inter", "Noto Sans SC", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "微软雅黑", system-ui, -apple-system, sans-serif;
  --sr-topbar-h: 64px;
  --sr-sidebar-w: 328px;

  position: fixed;
  inset: 0;
  z-index: 3000;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  color: var(--sr-ink);
  font-family: var(--sr-sans);
  font-size: 15px;
  line-height: 1.6;
  text-align: left;
  color-scheme: dark;
  background:
    radial-gradient(1200px 600px at 82% -12%, rgba(92, 114, 170, 0.22), transparent 62%),
    radial-gradient(1000px 520px at 6% 110%, rgba(190, 150, 86, 0.11), transparent 60%),
    linear-gradient(180deg, #0a0f18 0%, #0b111b 46%, #080c14 100%);
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
  isolation: isolate;
  animation: sr-root-in 0.24s ease-out both;
}

.sr-root *,
.sr-root *::before,
.sr-root *::after {
  box-sizing: border-box;
}

.sr-root :where(h1, h2, h3, p, ul, ol, figure) {
  margin: 0;
}

.sr-root :where(ul, ol) {
  padding: 0;
  list-style: none;
}

.sr-root :where(button, input) {
  font: inherit;
  color: inherit;
}

.sr-root :where(button) {
  margin: 0;
  padding: 0;
  border: 0;
  background: none;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}

.sr-root :where(button:disabled) {
  cursor: not-allowed;
}

.sr-root ::selection {
  background: rgba(226, 193, 127, 0.32);
  color: #fffaf0;
}

.sr-root :focus {
  outline: none;
}

.sr-root :focus-visible {
  outline: 2px solid var(--sr-gold-strong);
  outline-offset: 2px;
}

.sr-root :where(kbd) {
  display: inline-block;
  padding: 2px 6px;
  border: 1px solid rgba(233, 227, 215, 0.2);
  border-radius: 5px;
  background: rgba(233, 227, 215, 0.06);
  color: var(--sr-ink-soft);
  font-family: var(--sr-sans);
  font-size: 0.82em;
  line-height: 1.3;
  white-space: nowrap;
}

.sr-root:focus,
.sr-root:focus-visible {
  outline: none;
}

.sr-sprite {
  position: absolute;
  width: 0;
  height: 0;
  overflow: hidden;
  pointer-events: none;
}

.sr-icon {
  flex: none;
  width: 1.15em;
  height: 1.15em;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
  vertical-align: -0.16em;
}

.sr-sr-only {
  position: absolute !important;
  width: 1px !important;
  height: 1px !important;
  margin: -1px !important;
  padding: 0 !important;
  overflow: hidden !important;
  clip: rect(0 0 0 0) !important;
  white-space: nowrap !important;
  border: 0 !important;
}

/* ==========================================================================
 * Top bar
 * ========================================================================== */

.sr-topbar {
  position: relative;
  z-index: 40;
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  height: var(--sr-topbar-h);
  padding: 0 22px;
  border-bottom: 1px solid var(--sr-line);
  background: linear-gradient(180deg, rgba(9, 13, 21, 0.9), rgba(9, 13, 21, 0.68));
  backdrop-filter: blur(18px) saturate(120%);
  -webkit-backdrop-filter: blur(18px) saturate(120%);
}

.sr-topbar::after {
  content: "";
  position: absolute;
  right: 0;
  bottom: -1px;
  left: 0;
  height: 1px;
  background: linear-gradient(
    90deg,
    transparent,
    rgba(226, 193, 127, 0.55) 22%,
    rgba(226, 193, 127, 0.12) 50%,
    rgba(226, 193, 127, 0.5) 78%,
    transparent
  );
  pointer-events: none;
}

.sr-topbar-left,
.sr-topbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.sr-brand {
  display: flex;
  flex: none;
  align-items: center;
  gap: 11px;
  min-width: 0;
}

.sr-brand-seal {
  display: grid;
  flex: none;
  place-items: center;
  width: 36px;
  height: 36px;
  border: 1px solid rgba(226, 193, 127, 0.42);
  border-radius: 9px;
  background: linear-gradient(160deg, rgba(226, 193, 127, 0.22), rgba(226, 193, 127, 0.05));
  box-shadow: inset 0 0 0 1px rgba(9, 13, 21, 0.6), 0 4px 14px rgba(0, 0, 0, 0.3);
  color: var(--sr-gold-strong);
  font-family: var(--sr-serif);
  font-size: 18px;
  font-weight: 700;
  line-height: 1;
}

.sr-brand-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
  line-height: 1.1;
}

.sr-brand-title {
  color: var(--sr-ink-strong);
  font-family: var(--sr-serif);
  font-size: 17px;
  font-weight: 600;
  letter-spacing: 0.2em;
  white-space: nowrap;
}

.sr-brand-sub {
  margin-top: 4px;
  color: var(--sr-faint);
  font-family: var(--sr-sans);
  font-size: 8.5px;
  letter-spacing: 0.3em;
  white-space: nowrap;
}

.sr-top-btn {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 7px;
  height: 36px;
  padding: 0 12px;
  border: 1px solid transparent;
  border-radius: 999px;
  color: var(--sr-ink-soft);
  font-size: 12.5px;
  letter-spacing: 0.04em;
  white-space: nowrap;
  transition: background-color 0.18s ease, border-color 0.18s ease, color 0.18s ease, opacity 0.18s ease, transform 0.12s ease;
}

.sr-top-btn:hover:not(:disabled) {
  border-color: rgba(233, 227, 215, 0.1);
  background: rgba(233, 227, 215, 0.07);
  color: var(--sr-ink-strong);
}

.sr-top-btn:active:not(:disabled) {
  transform: translateY(1px);
}

.sr-top-btn:disabled {
  opacity: 0.42;
}

.sr-dir-toggle {
  padding: 0 13px;
  border-color: var(--sr-line);
  background: rgba(233, 227, 215, 0.03);
  color: var(--sr-ink);
}

.sr-share-btn {
  border-color: rgba(226, 193, 127, 0.3);
  background: rgba(226, 193, 127, 0.08);
  color: var(--sr-gold-strong);
}

.sr-share-btn:hover:not(:disabled) {
  border-color: rgba(226, 193, 127, 0.52);
  background: rgba(226, 193, 127, 0.16);
  color: #fbe7bd;
}

.sr-share-btn.is-ok {
  border-color: rgba(182, 217, 195, 0.45);
  background: rgba(182, 217, 195, 0.12);
  color: #cdebd7;
}

.sr-share-btn.is-fail {
  border-color: rgba(240, 180, 168, 0.5);
  background: rgba(240, 180, 168, 0.12);
  color: #f6c9c0;
}

.sr-close-btn {
  border-color: rgba(233, 227, 215, 0.12);
  color: var(--sr-ink-soft);
}

.sr-version-pill {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 6px;
  max-width: 250px;
  height: 30px;
  padding: 0 11px;
  overflow: hidden;
  border: 1px solid var(--sr-line-soft);
  border-radius: 999px;
  background: rgba(233, 227, 215, 0.035);
  color: var(--sr-muted);
  font-size: 11.5px;
  letter-spacing: 0.04em;
  white-space: nowrap;
}

.sr-version-pill .sr-icon {
  width: 0.95em;
  height: 0.95em;
  color: var(--sr-gold);
}

.sr-ver-full {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* ==========================================================================
 * Layout: sidebar + reader
 * ========================================================================== */

.sr-body {
  position: relative;
  display: flex;
  flex: 1;
  min-height: 0;
}

.sr-sidebar {
  position: relative;
  display: flex;
  flex: none;
  flex-direction: column;
  width: var(--sr-sidebar-w);
  min-height: 0;
  border-right: 1px solid var(--sr-line);
  background: linear-gradient(180deg, rgba(8, 12, 20, 0.74), rgba(8, 12, 20, 0.5));
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
  outline: none;
}

.sr-sidebar:focus,
.sr-sidebar:focus-visible {
  outline: none;
}

.sr-dir-head {
  flex: none;
  padding: 20px 18px 14px;
  border-bottom: 1px solid var(--sr-line-soft);
}

.sr-dir-title-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.sr-dir-heading {
  min-width: 0;
}

.sr-eyebrow {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--sr-gold);
  font-family: var(--sr-sans);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.24em;
  line-height: 1.4;
  text-transform: uppercase;
}

.sr-dir-title {
  margin-top: 4px;
  color: var(--sr-ink-strong);
  font-family: var(--sr-serif);
  font-size: 20px;
  font-weight: 600;
  letter-spacing: 0.06em;
}

.sr-icon-btn {
  display: inline-grid;
  flex: none;
  place-items: center;
  width: 36px;
  height: 36px;
  border: 1px solid var(--sr-line-soft);
  border-radius: 50%;
  background: rgba(233, 227, 215, 0.03);
  color: var(--sr-ink-soft);
  transition: background-color 0.18s ease, border-color 0.18s ease, color 0.18s ease;
}

.sr-icon-btn:hover {
  border-color: rgba(226, 193, 127, 0.4);
  background: rgba(233, 227, 215, 0.08);
  color: var(--sr-ink-strong);
}

.sr-search {
  position: relative;
  margin-top: 14px;
}

.sr-search-icon {
  position: absolute;
  top: 50%;
  left: 12px;
  display: inline-flex;
  color: var(--sr-faint);
  font-size: 14px;
  pointer-events: none;
  transform: translateY(-50%);
}

.sr-search-input {
  display: block;
  width: 100%;
  height: 40px;
  padding: 0 38px 0 36px;
  border: 1px solid rgba(233, 227, 215, 0.12);
  border-radius: 11px;
  outline: none;
  background: rgba(6, 10, 17, 0.55);
  color: var(--sr-ink);
  font-size: 13px;
  line-height: 1.4;
  appearance: none;
  -webkit-appearance: none;
  transition: border-color 0.18s ease, box-shadow 0.18s ease, background-color 0.18s ease;
}

.sr-search-input::placeholder {
  color: var(--sr-faint);
}

.sr-search-input::-webkit-search-cancel-button,
.sr-search-input::-webkit-search-decoration {
  display: none;
  appearance: none;
  -webkit-appearance: none;
}

.sr-search-input:focus {
  border-color: rgba(226, 193, 127, 0.62);
  background: rgba(6, 10, 17, 0.82);
  box-shadow: 0 0 0 3px rgba(226, 193, 127, 0.13);
}

.sr-search-clear {
  position: absolute;
  top: 50%;
  right: 6px;
  display: inline-grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border-radius: 50%;
  color: var(--sr-muted);
  transform: translateY(-50%);
  transition: background-color 0.16s ease, color 0.16s ease;
}

.sr-search-clear:hover {
  background: rgba(233, 227, 215, 0.08);
  color: var(--sr-ink-strong);
}

.sr-dir-meta {
  margin-top: 10px;
  color: var(--sr-faint);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.03em;
  line-height: 1.5;
}

.sr-dir-list {
  flex: 1;
  min-height: 0;
  padding: 10px 10px 22px;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-color: rgba(226, 193, 127, 0.28) transparent;
  scrollbar-width: thin;
  -webkit-overflow-scrolling: touch;
}

.sr-dir-list::-webkit-scrollbar,
.sr-scroll::-webkit-scrollbar {
  width: 10px;
}

.sr-dir-list::-webkit-scrollbar-thumb,
.sr-scroll::-webkit-scrollbar-thumb {
  border: 3px solid transparent;
  border-radius: 10px;
  background: rgba(226, 193, 127, 0.24);
  background-clip: padding-box;
}

.sr-dir-list::-webkit-scrollbar-track,
.sr-scroll::-webkit-scrollbar-track {
  background: transparent;
}

/* ---- chapters & quests ---- */

.sr-chapter {
  margin-bottom: 2px;
}

.sr-chapter-head {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 9px 10px;
  border-radius: 9px;
  color: var(--sr-ink-soft);
  text-align: left;
  transition: background-color 0.16s ease, color 0.16s ease;
}

.sr-chapter-head:hover:not(:disabled) {
  background: rgba(233, 227, 215, 0.05);
  color: var(--sr-ink-strong);
}

.sr-chapter-head:disabled {
  opacity: 1;
  cursor: default;
}

.sr-chevron {
  width: 1em;
  height: 1em;
  color: var(--sr-faint);
  transform: rotate(-90deg);
  transition: transform 0.18s ease, color 0.18s ease;
}

.sr-chevron.is-open {
  color: var(--sr-gold);
  transform: rotate(0deg);
}

.sr-chapter-title {
  flex: 1;
  min-width: 0;
  font-family: var(--sr-serif);
  font-size: 13.5px;
  font-weight: 600;
  letter-spacing: 0.03em;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.sr-chapter-badge {
  flex: none;
  padding: 3px 5px;
  border: 1px solid rgba(226, 193, 127, 0.26);
  border-radius: 4px;
  background: rgba(226, 193, 127, 0.07);
  color: var(--sr-gold);
  font-size: 9.5px;
  letter-spacing: 0.08em;
  line-height: 1;
}

.sr-chapter-count {
  flex: none;
  min-width: 24px;
  color: var(--sr-faint);
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
  text-align: right;
}

.sr-quest-list {
  display: flex;
  flex-direction: column;
  gap: 1px;
  margin: 0 0 6px 16px;
  padding: 2px 0 2px 8px;
  border-left: 1px solid rgba(233, 227, 215, 0.08);
}

.sr-quest-item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 10px 7px 11px;
  border-radius: 7px;
  color: var(--sr-muted);
  font-size: 12.5px;
  line-height: 1.5;
  text-align: left;
  transition: background-color 0.16s ease, color 0.16s ease;
}

.sr-quest-item:hover {
  background: rgba(233, 227, 215, 0.055);
  color: var(--sr-ink);
}

.sr-quest-item.is-active {
  background: linear-gradient(90deg, rgba(226, 193, 127, 0.16), rgba(226, 193, 127, 0.035));
  box-shadow: inset 2px 0 0 var(--sr-gold);
  color: var(--sr-ink-strong);
}

.sr-quest-name {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}

.sr-quest-active-dot {
  flex: none;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--sr-gold-strong);
  box-shadow: 0 0 8px rgba(226, 193, 127, 0.65);
}

.sr-quest-empty {
  padding: 8px 10px;
  color: var(--sr-faint);
  font-size: 12px;
}

.sr-mark {
  padding: 0 1px;
  border-radius: 3px;
  background: rgba(226, 193, 127, 0.24);
  color: var(--sr-gold-strong);
}

.sr-dir-skeleton {
  display: flex;
  flex-direction: column;
  gap: 13px;
  padding: 16px 12px;
}

.sr-dir-error,
.sr-dir-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 9px;
  padding: 34px 16px;
  color: var(--sr-muted);
  font-size: 12.5px;
  line-height: 1.7;
  text-align: center;
}

.sr-dir-error-icon {
  display: grid;
  place-items: center;
  width: 38px;
  height: 38px;
  border: 1px solid rgba(240, 180, 168, 0.3);
  border-radius: 50%;
  background: rgba(240, 180, 168, 0.08);
  color: var(--sr-rose);
  font-size: 17px;
}

.sr-dir-error-title {
  color: var(--sr-ink);
  font-family: var(--sr-serif);
  font-size: 14px;
  font-weight: 600;
}

.sr-dir-error-msg {
  max-width: 240px;
  color: var(--sr-muted);
  overflow-wrap: anywhere;
}

.sr-dir-empty-icon {
  color: var(--sr-faint);
  font-size: 22px;
}

.sr-dir-empty p {
  max-width: 220px;
}

/* ---- buttons ---- */

.sr-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  min-height: 40px;
  padding: 0 18px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
  white-space: nowrap;
  transition: transform 0.16s ease, background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease, box-shadow 0.16s ease, opacity 0.16s ease;
}

.sr-btn--primary {
  border: 1px solid rgba(255, 236, 196, 0.5);
  background: linear-gradient(135deg, #eed196, #d5ae6a);
  box-shadow: 0 8px 22px rgba(0, 0, 0, 0.28), inset 0 1px 0 rgba(255, 255, 255, 0.35);
  color: #1c1409;
}

.sr-btn--primary:hover:not(:disabled) {
  background: linear-gradient(135deg, #f6dda7, #dfba77);
  transform: translateY(-1px);
}

.sr-btn--primary:active:not(:disabled) {
  transform: translateY(0);
}

.sr-btn--ghost {
  border: 1px solid rgba(233, 227, 215, 0.16);
  background: rgba(233, 227, 215, 0.05);
  color: var(--sr-ink);
}

.sr-btn--ghost:hover:not(:disabled) {
  border-color: rgba(226, 193, 127, 0.4);
  background: rgba(233, 227, 215, 0.1);
  color: var(--sr-ink-strong);
}

.sr-btn--small {
  min-height: 34px;
  padding: 0 14px;
  font-size: 12px;
}

.sr-btn:disabled {
  opacity: 0.45;
  transform: none;
}

.sr-dir-error .sr-btn,
.sr-dir-empty .sr-btn {
  margin-top: 4px;
}

/* ==========================================================================
 * Main reading column
 * ========================================================================== */

.sr-main {
  position: relative;
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  outline: none;
}

.sr-main:focus,
.sr-main:focus-visible {
  outline: none;
}

.sr-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-color: rgba(226, 193, 127, 0.26) transparent;
  scrollbar-width: thin;
  -webkit-overflow-scrolling: touch;
}

/* ---- locator bar ---- */

.sr-locator-wrap {
  width: 100%;
  max-width: 860px;
  margin: 0 auto;
  padding: 16px 32px 0;
}

.sr-locator-wrap.is-sticky {
  position: sticky;
  top: 0;
  z-index: 12;
  padding-top: 12px;
  padding-bottom: 10px;
  background: linear-gradient(180deg, rgba(10, 15, 24, 0.97) 0%, rgba(10, 15, 24, 0.9) 68%, rgba(10, 15, 24, 0) 100%);
}

.sr-locator {
  display: flex;
  align-items: flex-start;
  gap: 11px;
  padding: 12px 14px;
  border: 1px solid rgba(226, 193, 127, 0.28);
  border-radius: 14px;
  background: linear-gradient(135deg, rgba(35, 31, 22, 0.88), rgba(17, 24, 36, 0.92));
  box-shadow: 0 12px 34px rgba(0, 0, 0, 0.28), inset 0 1px 0 rgba(255, 255, 255, 0.05);
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
}

.sr-locator.is-ambiguous {
  border-color: rgba(226, 193, 127, 0.44);
}

.sr-locator.is-miss-text,
.sr-locator.is-miss-beat,
.sr-locator.is-release-mismatch {
  border-color: rgba(240, 180, 168, 0.35);
  background: linear-gradient(135deg, rgba(42, 27, 26, 0.88), rgba(17, 22, 33, 0.92));
}

.sr-locator-icon {
  display: grid;
  flex: none;
  place-items: center;
  width: 30px;
  height: 30px;
  margin-top: 1px;
  border: 1px solid rgba(226, 193, 127, 0.25);
  border-radius: 50%;
  background: rgba(226, 193, 127, 0.13);
  color: var(--sr-gold-strong);
  font-size: 15px;
}

.sr-locator.is-miss-text .sr-locator-icon,
.sr-locator.is-miss-beat .sr-locator-icon,
.sr-locator.is-release-mismatch .sr-locator-icon {
  border-color: rgba(240, 180, 168, 0.28);
  background: rgba(240, 180, 168, 0.1);
  color: var(--sr-rose);
}

.sr-locator-body {
  flex: 1;
  min-width: 0;
}

.sr-locator-title {
  color: var(--sr-ink-strong);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.03em;
  line-height: 1.55;
}

.sr-locator-tail {
  white-space: nowrap;
}

.sr-locator-dot {
  margin: 0 7px;
  color: var(--sr-gold);
  opacity: 0.8;
}

.sr-locator-quote {
  display: -webkit-box;
  margin-top: 3px;
  overflow: hidden;
  color: var(--sr-ink-soft);
  font-family: var(--sr-serif);
  font-size: 12.5px;
  line-height: 1.6;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.sr-locator-note {
  margin-top: 4px;
  color: var(--sr-muted);
  font-size: 12px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.sr-locator-actions {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-self: center;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
}

.sr-match-counter {
  margin-right: 4px;
  color: var(--sr-gold-strong);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.sr-mini-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  height: 32px;
  padding: 0 10px;
  border: 1px solid rgba(226, 193, 127, 0.3);
  border-radius: 999px;
  background: rgba(226, 193, 127, 0.08);
  color: var(--sr-gold-strong);
  font-size: 12px;
  white-space: nowrap;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.sr-mini-btn:hover {
  border-color: rgba(226, 193, 127, 0.58);
  background: rgba(226, 193, 127, 0.17);
  color: #fbe7bd;
}

.sr-mini-btn .sr-icon {
  width: 0.95em;
  height: 0.95em;
}

.sr-loc-tag {
  display: inline-flex;
  flex: none;
  align-items: center;
  height: 20px;
  padding: 0 7px;
  border-radius: 999px;
  background: linear-gradient(135deg, #f0d69f, #d5ae6a);
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.25);
  color: #22180a;
  font-family: var(--sr-sans);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.12em;
  line-height: 1;
  white-space: nowrap;
}

.sr-repeat-badge {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 4px;
  height: 22px;
  padding: 0 8px;
  border: 1px solid rgba(233, 227, 215, 0.14);
  border-radius: 999px;
  background: rgba(233, 227, 215, 0.045);
  color: var(--sr-muted);
  font-family: var(--sr-sans);
  font-size: 10.5px;
  font-weight: 500;
  letter-spacing: 0.06em;
  line-height: 1;
  white-space: nowrap;
}

.sr-repeat-badge .sr-icon {
  width: 0.95em;
  height: 0.95em;
}

.sr-repeat-badge.is-toggle {
  cursor: pointer;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.sr-repeat-badge.is-toggle:hover {
  border-color: rgba(226, 193, 127, 0.42);
  background: rgba(226, 193, 127, 0.1);
  color: var(--sr-gold-strong);
}

.sr-repeat-badge.is-static {
  border-color: rgba(226, 193, 127, 0.26);
  background: rgba(226, 193, 127, 0.08);
  color: var(--sr-gold);
}

.sr-cut-line .sr-repeat-badge {
  border-color: rgba(168, 199, 255, 0.18);
  background: rgba(168, 199, 255, 0.06);
  color: #b9cff0;
}

.sr-cut-line .sr-repeat-badge.is-toggle:hover {
  border-color: rgba(168, 199, 255, 0.45);
  background: rgba(168, 199, 255, 0.12);
  color: var(--sr-blue-soft);
}

.sr-trans-toggle {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 4px;
  height: 28px;
  margin-left: auto;
  padding: 0 10px;
  border: 1px solid rgba(233, 227, 215, 0.13);
  border-radius: 999px;
  background: rgba(233, 227, 215, 0.035);
  color: var(--sr-muted);
  font-family: var(--sr-sans);
  font-size: 10.5px;
  font-weight: 500;
  letter-spacing: 0.08em;
  line-height: 1;
  white-space: nowrap;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.sr-trans-toggle .sr-icon {
  width: 1.1em;
  height: 1.1em;
}

.sr-trans-toggle:hover {
  border-color: rgba(226, 193, 127, 0.4);
  background: rgba(226, 193, 127, 0.09);
  color: var(--sr-gold-strong);
}

.sr-trans-toggle.is-open {
  border-color: rgba(226, 193, 127, 0.48);
  background: rgba(226, 193, 127, 0.13);
  color: var(--sr-gold-strong);
}

.sr-cut-line .sr-trans-toggle {
  border-color: rgba(168, 199, 255, 0.18);
  background: rgba(168, 199, 255, 0.05);
  color: #b9cff0;
}

.sr-cut-line .sr-trans-toggle:hover,
.sr-cut-line .sr-trans-toggle.is-open {
  border-color: rgba(168, 199, 255, 0.48);
  background: rgba(168, 199, 255, 0.12);
  color: var(--sr-blue-soft);
}

.sr-trans-toggle--card {
  height: 28px;
  padding: 0 9px;
  border-color: transparent;
  background: transparent;
  color: var(--sr-faint);
  font-size: 10px;
}

.sr-trans-toggle--card:hover {
  border-color: rgba(226, 193, 127, 0.35);
  background: rgba(226, 193, 127, 0.08);
  color: var(--sr-gold-strong);
}

.sr-trans-toggle--card.is-open {
  border-color: rgba(226, 193, 127, 0.42);
  background: rgba(226, 193, 127, 0.11);
  color: var(--sr-gold-strong);
}

.sr-translation-panel {
  margin-top: 11px;
}

/* ---- article ---- */

.sr-article {
  max-width: 860px;
  margin: 0 auto;
  padding: 34px 32px 88px;
  animation: sr-article-in 0.32s ease-out both;
}

.sr-quest-head {
  position: relative;
  padding-bottom: 2px;
}

.sr-quest-eyebrow {
  color: var(--sr-gold);
  font-size: 10.5px;
  letter-spacing: 0.22em;
}

.sr-eyebrow-rule {
  display: inline-block;
  flex: none;
  width: 26px;
  height: 1px;
  background: linear-gradient(90deg, transparent, var(--sr-gold));
}

.sr-quest-title {
  margin-top: 14px;
  color: var(--sr-ink-strong);
  font-family: var(--sr-serif);
  font-size: clamp(28px, 3.5vw, 40px);
  font-weight: 600;
  letter-spacing: 0.035em;
  line-height: 1.32;
  overflow-wrap: anywhere;
  text-shadow: 0 2px 24px rgba(0, 0, 0, 0.35);
  text-wrap: balance;
}

.sr-quest-title:focus,
.sr-quest-title:focus-visible {
  outline: none;
}

.sr-quest-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 0;
  margin-top: 14px;
  color: var(--sr-muted);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.04em;
}

.sr-meta-item {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  white-space: nowrap;
}

.sr-meta-sep {
  flex: none;
  margin: 0 9px;
  color: var(--sr-gold-dim);
  font-size: 11px;
  line-height: 1;
  opacity: 0.75;
}

.sr-meta-version {
  white-space: normal;
  overflow-wrap: anywhere;
}

.sr-ornament {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 24px;
  color: var(--sr-gold-dim);
}

.sr-ornament-line {
  flex: 1;
  height: 1px;
  background: linear-gradient(90deg, rgba(226, 193, 127, 0.38), rgba(226, 193, 127, 0.04));
}

.sr-ornament-line:last-child {
  background: linear-gradient(90deg, rgba(226, 193, 127, 0.04), rgba(226, 193, 127, 0.38));
}

.sr-ornament .sr-icon {
  width: 10px;
  height: 10px;
}

.sr-beats {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-top: 26px;
}

.sr-beat {
  position: relative;
  border-radius: 12px;
  transition: background-color 0.2s ease, box-shadow 0.2s ease;
}

.sr-empty-quest {
  margin-top: 30px;
  padding: 30px 20px;
  border: 1px dashed var(--sr-line-soft);
  border-radius: 14px;
  color: var(--sr-muted);
  font-size: 13.5px;
  text-align: center;
}

/* ---- dialogue ---- */

.sr-dialogue {
  display: flex;
  gap: 14px;
  margin: 1px 0;
  padding: 11px 14px;
}

.sr-avatar {
  display: grid;
  flex: none;
  place-items: center;
  width: 38px;
  height: 38px;
  margin-top: 1px;
  border: 1px solid rgba(226, 193, 127, 0.36);
  border-radius: 50%;
  background: radial-gradient(circle at 30% 25%, rgba(226, 193, 127, 0.26), rgba(226, 193, 127, 0.05));
  box-shadow: inset 0 0 0 1px rgba(9, 13, 21, 0.55);
  color: var(--sr-gold-strong);
  font-family: var(--sr-serif);
  font-size: 16px;
  font-weight: 600;
  line-height: 1;
  user-select: none;
}

.sr-avatar.tone-1 {
  border-color: rgba(140, 180, 255, 0.34);
  background: radial-gradient(circle at 30% 25%, rgba(140, 180, 255, 0.24), rgba(140, 180, 255, 0.05));
  color: #bcd5ff;
}

.sr-avatar.tone-2 {
  border-color: rgba(238, 160, 140, 0.32);
  background: radial-gradient(circle at 30% 25%, rgba(238, 160, 140, 0.22), rgba(238, 160, 140, 0.05));
  color: #f1c3b8;
}

.sr-avatar.tone-3 {
  border-color: rgba(150, 214, 178, 0.3);
  background: radial-gradient(circle at 30% 25%, rgba(150, 214, 178, 0.2), rgba(150, 214, 178, 0.05));
  color: #bfe5cd;
}

.sr-avatar.tone-4 {
  border-color: rgba(180, 155, 235, 0.32);
  background: radial-gradient(circle at 30% 25%, rgba(180, 155, 235, 0.22), rgba(180, 155, 235, 0.05));
  color: #d6c6f5;
}

.sr-dialogue-body {
  flex: 1;
  min-width: 0;
}

.sr-dialogue-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-height: 20px;
  margin-bottom: 4px;
}

.sr-speaker {
  min-width: 0;
  color: var(--sr-gold-strong);
  font-family: var(--sr-sans);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.1em;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.sr-speaker.is-narration,
.sr-cut-speaker.is-narration {
  color: var(--sr-muted);
  font-weight: 500;
  letter-spacing: 0.12em;
}

.sr-dialogue.is-narration {
  padding: 9px 14px 9px 18px;
}

.sr-dialogue.is-narration .sr-dialogue-body {
  padding-left: 12px;
  border-left: 2px solid rgba(233, 227, 215, 0.14);
}

.sr-dialogue.is-narration .sr-text {
  color: #d6d1c5;
}

.sr-text {
  color: var(--sr-ink);
  font-family: var(--sr-serif);
  font-size: 17px;
  letter-spacing: 0.012em;
  line-height: 1.95;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  word-break: break-word;
}

/* ---- event cards (journal / todo / choice / CG / fallback) ---- */

.sr-card {
  margin: 8px 0;
  padding: 13px 16px 14px;
  border: 1px solid var(--sr-line-soft);
  border-radius: 13px;
}

.sr-card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 9px;
  margin-bottom: 7px;
}

.sr-card-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-family: var(--sr-sans);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.16em;
  line-height: 1.4;
}

.sr-card-label .sr-icon {
  width: 1.1em;
  height: 1.1em;
}

.sr-card-note {
  color: var(--sr-muted);
  font-size: 11.5px;
  letter-spacing: 0.06em;
}

.sr-card .sr-text {
  font-size: 15.5px;
  line-height: 1.9;
}

.sr-journal {
  border-color: rgba(160, 186, 226, 0.16);
  border-left: 3px solid rgba(160, 186, 226, 0.55);
  background: linear-gradient(135deg, rgba(122, 152, 196, 0.11), rgba(98, 122, 160, 0.04));
}

.sr-journal .sr-card-label {
  color: #b9cff0;
}

.sr-journal .sr-text {
  color: #dde5f2;
}

.sr-todo {
  border-color: rgba(170, 214, 190, 0.15);
  border-left: 3px solid rgba(150, 210, 175, 0.5);
  background: linear-gradient(135deg, rgba(128, 186, 152, 0.09), rgba(128, 186, 152, 0.025));
}

.sr-todo .sr-card-label {
  color: var(--sr-mint);
}

.sr-todo .sr-text {
  color: #dfeadf;
}

.sr-choice {
  border-color: rgba(226, 193, 127, 0.22);
  border-left: 3px solid rgba(226, 193, 127, 0.7);
  background: linear-gradient(135deg, rgba(226, 193, 127, 0.12), rgba(226, 193, 127, 0.03));
}

.sr-choice .sr-card-label {
  color: var(--sr-gold-strong);
}

.sr-choice .sr-text {
  color: #f4ead6;
  font-size: 16.5px;
  font-weight: 500;
}

.sr-cg {
  border-color: rgba(168, 199, 255, 0.23);
  border-left: 3px solid rgba(168, 199, 255, 0.65);
  background: linear-gradient(135deg, rgba(130, 150, 200, 0.14), rgba(40, 52, 84, 0.16));
}

.sr-cg .sr-card-label {
  color: var(--sr-blue);
}

.sr-cg-title {
  color: #e7edfa;
  font-family: var(--sr-serif);
  font-size: 16.5px;
  letter-spacing: 0.025em;
  line-height: 1.8;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.sr-other {
  border-color: var(--sr-line-soft);
  background: rgba(233, 227, 215, 0.04);
}

.sr-other .sr-card-label {
  color: var(--sr-muted);
}

/* ---- cutscene groups ---- */

.sr-cutscene {
  position: relative;
  margin: 22px 0;
  overflow: hidden;
  border: 1px solid var(--sr-line-blue);
  border-radius: 16px;
  background: linear-gradient(180deg, rgba(18, 29, 46, 0.84), rgba(11, 18, 30, 0.84));
  box-shadow: 0 16px 40px rgba(0, 0, 0, 0.18), inset 0 1px 0 rgba(255, 255, 255, 0.04);
}

.sr-cutscene::before {
  content: "";
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  width: 3px;
  background: linear-gradient(180deg, rgba(168, 199, 255, 0.7), rgba(168, 199, 255, 0.08));
  pointer-events: none;
}

.sr-cutscene-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
  padding: 13px 20px 11px;
  border-bottom: 1px dashed rgba(168, 199, 255, 0.16);
  border-radius: 12px 12px 0 0;
}

.sr-cutscene.is-solo .sr-cutscene-head {
  border-bottom: none;
  border-radius: 12px;
}

.sr-cutscene-badge {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  color: var(--sr-blue);
  font-family: var(--sr-sans);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.22em;
  line-height: 1.4;
}

.sr-cutscene-badge .sr-icon {
  width: 1.25em;
  height: 1.25em;
}

.sr-cutscene-note {
  color: var(--sr-muted);
  font-size: 11.5px;
  letter-spacing: 0.04em;
}

.sr-cutscene-head .sr-loc-tag {
  margin-left: auto;
}

.sr-cut-lines {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 10px 12px;
}

.sr-cut-line {
  padding: 9px 12px 10px;
  border-radius: 10px;
  transition: background-color 0.2s ease, box-shadow 0.2s ease;
}

.sr-cut-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 3px;
}

.sr-cut-meta .sr-loc-tag {
  margin-left: 0;
}

.sr-cut-speaker {
  min-width: 0;
  color: var(--sr-blue);
  font-family: var(--sr-sans);
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.12em;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.sr-cut-line .sr-text {
  color: #e9eef8;
  font-size: 16.5px;
  line-height: 1.9;
}

/* ---- quest boundary (start / end) ---- */

.sr-boundary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 12px;
  margin: 28px 4px 24px;
  padding: 6px 10px;
  border-radius: 999px;
  color: var(--sr-gold);
  transition: background-color 0.2s ease, box-shadow 0.2s ease;
}

.sr-boundary-rule {
  flex: 1 1 24px;
  height: 1px;
  background: linear-gradient(90deg, transparent, rgba(226, 193, 127, 0.32));
}

.sr-boundary-rule:last-child {
  background: linear-gradient(90deg, rgba(226, 193, 127, 0.32), transparent);
}

.sr-boundary-label {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 7px;
  color: var(--sr-gold);
  font-family: var(--sr-serif);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.26em;
  line-height: 1.5;
  white-space: nowrap;
}

.sr-boundary-label .sr-icon {
  width: 8px;
  height: 8px;
}

.sr-boundary-note {
  flex: 0 1 auto;
  max-width: 100%;
  color: var(--sr-muted);
  font-family: var(--sr-serif);
  font-size: 12.5px;
  letter-spacing: 0.04em;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

/* ---- located / alternate match highlighting (after all beat backgrounds) ---- */

.sr-beat.is-located,
.sr-cut-line.is-located,
.sr-cutscene-head.is-located,
.sr-boundary.is-located {
  background: linear-gradient(90deg, rgba(226, 193, 127, 0.18), rgba(226, 193, 127, 0.055) 62%, rgba(226, 193, 127, 0) 100%);
  box-shadow: inset 3px 0 0 var(--sr-gold-strong), 0 0 0 1px rgba(226, 193, 127, 0.14);
}

.sr-beat.is-match,
.sr-cut-line.is-match,
.sr-cutscene-head.is-match,
.sr-boundary.is-match {
  background: linear-gradient(90deg, rgba(226, 193, 127, 0.09), rgba(226, 193, 127, 0.025) 60%, transparent);
  box-shadow: inset 2px 0 0 rgba(226, 193, 127, 0.45);
}

.sr-beat.is-located {
  animation: sr-locate-pulse 1.1s ease-out 1;
}

/* ---- quest footer: prev / next + meta ---- */

.sr-quest-foot {
  margin-top: 48px;
}

.sr-pager {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.sr-pager-btn {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  min-height: 78px;
  padding: 15px 18px;
  border: 1px solid var(--sr-line-soft);
  border-radius: 14px;
  background: linear-gradient(160deg, rgba(18, 26, 40, 0.7), rgba(10, 15, 24, 0.55));
  text-align: left;
  transition: border-color 0.18s ease, background-color 0.18s ease, transform 0.18s ease, opacity 0.18s ease;
}

.sr-pager-next {
  align-items: flex-end;
  text-align: right;
}

.sr-pager-btn:hover:not(:disabled) {
  border-color: rgba(226, 193, 127, 0.4);
  background: linear-gradient(160deg, rgba(26, 34, 50, 0.86), rgba(12, 18, 28, 0.68));
  transform: translateY(-1px);
}

.sr-pager-btn:disabled {
  opacity: 0.42;
}

.sr-pager-dir {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--sr-gold);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.14em;
  line-height: 1.4;
}

.sr-pager-name {
  color: var(--sr-ink-strong);
  font-family: var(--sr-serif);
  font-size: 14.5px;
  font-weight: 500;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.sr-foot-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 16px;
  margin-top: 26px;
  padding-top: 16px;
  border-top: 1px solid var(--sr-line-soft);
  color: var(--sr-faint);
  font-size: 11.5px;
  letter-spacing: 0.04em;
  line-height: 1.6;
}

.sr-foot-version {
  overflow-wrap: anywhere;
}

.sr-foot-sep {
  margin: 0 6px;
  color: var(--sr-gold-dim);
  opacity: 0.8;
}

.sr-foot-release {
  overflow-wrap: anywhere;
}

.sr-foot-release-label {
  white-space: nowrap;
}

/* ==========================================================================
 * Loading / error / welcome states
 * ========================================================================== */

.sr-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 70vh;
  padding: 40px 24px;
  text-align: center;
}

.sr-state-icon {
  display: grid;
  place-items: center;
  width: 58px;
  height: 58px;
  margin-bottom: 18px;
  border: 1px solid rgba(240, 180, 168, 0.3);
  border-radius: 50%;
  background: radial-gradient(circle at 35% 30%, rgba(240, 180, 168, 0.16), rgba(240, 180, 168, 0.04));
  color: var(--sr-rose);
  font-size: 24px;
}

.sr-state-title {
  color: var(--sr-ink-strong);
  font-family: var(--sr-serif);
  font-size: 22px;
  font-weight: 600;
  letter-spacing: 0.05em;
  line-height: 1.45;
  text-wrap: balance;
}

.sr-state-msg {
  max-width: 480px;
  margin-top: 12px;
  color: var(--sr-muted);
  font-size: 13.5px;
  line-height: 1.85;
  overflow-wrap: anywhere;
}

.sr-state-sub {
  margin-top: 8px;
  color: var(--sr-faint);
  font-size: 12px;
  letter-spacing: 0.05em;
}

.sr-state-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 10px;
  margin-top: 22px;
}

.sr-state-hint {
  margin-top: 22px;
  color: var(--sr-faint);
  font-size: 11.5px;
  letter-spacing: 0.04em;
  line-height: 1.7;
}

.sr-spinner {
  display: grid;
  place-items: center;
  width: 46px;
  height: 46px;
  margin-bottom: 18px;
  border: 1px solid rgba(226, 193, 127, 0.25);
  border-radius: 50%;
  background: rgba(226, 193, 127, 0.04);
}

.sr-spinner span {
  width: 26px;
  height: 26px;
  border: 2px solid rgba(226, 193, 127, 0.2);
  border-top-color: var(--sr-gold-strong);
  border-radius: 50%;
  animation: sr-spin 0.9s linear infinite;
}

.sr-sk {
  position: relative;
  overflow: hidden;
  border-radius: 6px;
  background: rgba(233, 227, 215, 0.06);
}

.sr-sk::after {
  content: "";
  position: absolute;
  inset: 0;
  background: linear-gradient(90deg, transparent, rgba(233, 227, 215, 0.09), transparent);
  transform: translateX(-100%);
  animation: sr-shimmer 1.5s infinite;
}

.sr-sk--chapter {
  height: 13px;
}

.sr-quest-loading {
  max-width: 860px;
  margin: 0 auto;
  padding: 42px 32px 80px;
}

.sr-skeleton {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.sr-sk--eyebrow {
  width: 120px;
  height: 10px;
}

.sr-sk--title {
  width: 56%;
  height: 34px;
  margin-top: 12px;
  border-radius: 8px;
}

.sr-sk--meta {
  width: 210px;
  height: 11px;
  margin-top: 4px;
}

.sr-sk-orb {
  height: 1px;
  margin: 14px 0 8px;
  background: linear-gradient(90deg, transparent, rgba(226, 193, 127, 0.25), transparent);
}

.sr-sk--line {
  height: 14px;
  margin-top: 8px;
}

.sr-sk--w90 {
  width: 90%;
}

.sr-sk--w75 {
  width: 75%;
}

.sr-sk--w95 {
  width: 95%;
}

.sr-sk--w65 {
  width: 65%;
}

.sr-sk--w85 {
  width: 85%;
}

.sr-quest-loading-caption {
  margin-top: 34px;
  color: var(--sr-muted);
  font-size: 12.5px;
  letter-spacing: 0.08em;
  text-align: center;
}

/* ---- welcome ---- */

.sr-welcome {
  display: flex;
  flex-direction: column;
  align-items: center;
  max-width: 640px;
  margin: 0 auto;
  padding: 11vh 28px 70px;
  text-align: center;
}

.sr-welcome-emblem {
  display: grid;
  place-items: center;
  width: 76px;
  height: 76px;
  margin-bottom: 24px;
  border: 1px solid rgba(226, 193, 127, 0.35);
  border-radius: 50%;
  background: radial-gradient(circle at 35% 30%, rgba(226, 193, 127, 0.22), rgba(226, 193, 127, 0.04));
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.3), inset 0 0 0 6px rgba(9, 13, 21, 0.4);
  color: var(--sr-gold-strong);
  font-size: 30px;
}

.sr-welcome .sr-eyebrow {
  justify-content: center;
}

.sr-welcome-title {
  margin-top: 12px;
  color: var(--sr-ink-strong);
  font-family: var(--sr-serif);
  font-size: clamp(26px, 3.2vw, 34px);
  font-weight: 600;
  letter-spacing: 0.08em;
  line-height: 1.4;
  text-wrap: balance;
}

.sr-welcome-text {
  max-width: 540px;
  margin-top: 16px;
  color: var(--sr-muted);
  font-size: 13.5px;
  line-height: 1.9;
}

.sr-welcome-notice {
  margin-top: 16px;
  padding: 9px 14px;
  border: 1px solid rgba(240, 180, 168, 0.3);
  border-radius: 10px;
  background: rgba(240, 180, 168, 0.08);
  color: #f2c7bd;
  font-size: 12.5px;
  line-height: 1.7;
}

.sr-welcome-error {
  max-width: 460px;
  margin-top: 10px;
  color: #f2c7bd;
  font-size: 12.5px;
  line-height: 1.7;
  overflow-wrap: anywhere;
}

.sr-welcome-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 10px;
  margin-top: 24px;
}

.sr-welcome-hint {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 2px 0;
  margin-top: 30px;
  color: var(--sr-faint);
  font-size: 11.5px;
  letter-spacing: 0.04em;
  line-height: 1.7;
}

.sr-welcome-tail {
  white-space: nowrap;
}

/* ---- continue reading card ---- */

.sr-continue-card {
  display: flex;
  align-items: center;
  gap: 13px;
  width: min(100%, 470px);
  margin-top: 24px;
  padding: 14px 16px;
  border: 1px solid rgba(226, 193, 127, 0.3);
  border-radius: 15px;
  background: linear-gradient(135deg, rgba(40, 34, 23, 0.82), rgba(15, 22, 34, 0.86));
  box-shadow: 0 14px 36px rgba(0, 0, 0, 0.28), inset 0 1px 0 rgba(255, 255, 255, 0.05);
  color: var(--sr-ink);
  text-align: left;
  transition: border-color 0.18s ease, background-color 0.18s ease, transform 0.18s ease, box-shadow 0.18s ease;
}

.sr-continue-card:hover {
  border-color: rgba(226, 193, 127, 0.58);
  background: linear-gradient(135deg, rgba(48, 40, 26, 0.88), rgba(18, 26, 40, 0.9));
  box-shadow: 0 18px 42px rgba(0, 0, 0, 0.34), inset 0 1px 0 rgba(255, 255, 255, 0.06);
  transform: translateY(-1px);
}

.sr-continue-icon {
  display: grid;
  flex: none;
  place-items: center;
  width: 42px;
  height: 42px;
  border: 1px solid rgba(226, 193, 127, 0.32);
  border-radius: 50%;
  background: radial-gradient(circle at 34% 28%, rgba(226, 193, 127, 0.22), rgba(226, 193, 127, 0.04));
  color: var(--sr-gold-strong);
  font-size: 18px;
}

.sr-continue-body {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.sr-continue-kicker {
  color: var(--sr-gold);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.22em;
  line-height: 1.4;
}

.sr-continue-name {
  color: var(--sr-ink-strong);
  font-family: var(--sr-serif);
  font-size: 15.5px;
  font-weight: 600;
  letter-spacing: 0.03em;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.sr-continue-meta {
  color: var(--sr-muted);
  font-size: 11.5px;
  letter-spacing: 0.03em;
  line-height: 1.55;
}

.sr-continue-arrow {
  flex: none;
  color: var(--sr-gold);
  font-size: 16px;
}

/* ==========================================================================
 * Floating controls, backdrop, toast
 * ========================================================================== */

.sr-backtop {
  position: absolute;
  right: 26px;
  bottom: 26px;
  z-index: 14;
  display: grid;
  place-items: center;
  width: 42px;
  height: 42px;
  border: 1px solid rgba(226, 193, 127, 0.3);
  border-radius: 50%;
  background: rgba(14, 21, 33, 0.86);
  box-shadow: 0 10px 26px rgba(0, 0, 0, 0.35);
  color: var(--sr-gold-strong);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  transition: background-color 0.18s ease, border-color 0.18s ease, transform 0.18s ease;
}

.sr-backtop:hover {
  border-color: rgba(226, 193, 127, 0.55);
  background: rgba(30, 37, 48, 0.94);
  transform: translateY(-1px);
}

.sr-backdrop {
  position: fixed;
  inset: 0;
  z-index: 50;
  background: rgba(4, 7, 12, 0.62);
  backdrop-filter: blur(3px);
  -webkit-backdrop-filter: blur(3px);
  animation: sr-fade-in 0.2s ease-out both;
}

.sr-toast {
  position: fixed;
  bottom: 26px;
  left: 50%;
  z-index: 70;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  max-width: min(92vw, 600px);
  padding: 11px 16px;
  border: 1px solid rgba(226, 193, 127, 0.32);
  border-radius: 14px;
  background: rgba(13, 20, 32, 0.95);
  box-shadow: 0 18px 44px rgba(0, 0, 0, 0.5);
  color: var(--sr-ink);
  font-size: 12.5px;
  line-height: 1.6;
  transform: translateX(-50%);
  backdrop-filter: blur(16px);
  -webkit-backdrop-filter: blur(16px);
}

.sr-toast.is-fail {
  border-color: rgba(240, 180, 168, 0.4);
}

.sr-toast-icon {
  display: grid;
  flex: none;
  place-items: center;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: rgba(182, 217, 195, 0.14);
  color: var(--sr-mint);
  font-size: 12px;
}

.sr-toast.is-fail .sr-toast-icon {
  background: rgba(240, 180, 168, 0.14);
  color: var(--sr-rose);
}

.sr-toast-body {
  min-width: 0;
  overflow-wrap: anywhere;
  text-align: left;
}

.sr-toast-link {
  display: block;
  margin-top: 4px;
  color: var(--sr-gold-strong);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11.5px;
  overflow-wrap: anywhere;
  user-select: all;
  word-break: break-all;
}

.sr-toast-enter-active,
.sr-toast-leave-active {
  transition: opacity 0.2s ease, transform 0.2s ease;
}

.sr-toast-enter-from,
.sr-toast-leave-to {
  opacity: 0;
  transform: translate(-50%, 8px);
}

/* ==========================================================================
 * Animations
 * ========================================================================== */

@keyframes sr-root-in {
  from {
    opacity: 0;
  }
  to {
    opacity: 1;
  }
}

@keyframes sr-article-in {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes sr-fade-in {
  from {
    opacity: 0;
  }
  to {
    opacity: 1;
  }
}

@keyframes sr-spin {
  to {
    transform: rotate(360deg);
  }
}

@keyframes sr-shimmer {
  to {
    transform: translateX(100%);
  }
}

@keyframes sr-locate-pulse {
  0% {
    box-shadow: inset 3px 0 0 var(--sr-gold-strong), 0 0 0 0 rgba(226, 193, 127, 0.36);
  }
  100% {
    box-shadow: inset 3px 0 0 var(--sr-gold-strong), 0 0 0 10px rgba(226, 193, 127, 0);
  }
}

/* ==========================================================================
 * Responsive: tablet & mobile drawer
 * ========================================================================== */

@media (max-width: 1180px) {
  .sr-root {
    --sr-sidebar-w: 296px;
  }
}

@media (max-width: 960px) {
  .sr-root {
    --sr-topbar-h: 58px;
  }

  .sr-topbar {
    gap: 8px;
    padding: 0 12px;
  }

  .sr-sidebar {
    position: fixed;
    top: 0;
    bottom: 0;
    left: 0;
    z-index: 60;
    width: min(88vw, 360px);
    border-right: 1px solid rgba(226, 193, 127, 0.2);
    background: linear-gradient(180deg, #0b111b, #080d15);
    box-shadow: 22px 0 60px rgba(0, 0, 0, 0.55);
    opacity: 0;
    visibility: hidden;
    pointer-events: none;
    transform: translateX(-104%);
    transition: transform 0.28s cubic-bezier(0.22, 0.8, 0.26, 1), opacity 0.22s ease, visibility 0s linear 0.28s;
  }

  .sr-sidebar.is-open {
    opacity: 1;
    visibility: visible;
    pointer-events: auto;
    transform: translateX(0);
    transition: transform 0.28s cubic-bezier(0.22, 0.8, 0.26, 1), opacity 0.22s ease, visibility 0s linear 0s;
  }

  .sr-dir-head {
    padding: 18px 16px 12px;
  }

  .sr-top-btn {
    height: 40px;
  }

  .sr-icon-btn {
    width: 40px;
    height: 40px;
  }

  .sr-search-input {
    height: 44px;
  }

  .sr-search-clear {
    width: 34px;
    height: 34px;
  }

  .sr-chapter-head {
    min-height: 42px;
    padding-top: 10px;
    padding-bottom: 10px;
  }

  .sr-quest-item {
    min-height: 42px;
    padding-top: 9px;
    padding-bottom: 9px;
  }

  .sr-mini-btn {
    height: 38px;
  }

  .sr-trans-toggle {
    height: 36px;
  }

  .sr-repeat-badge.is-toggle {
    height: 30px;
  }

  .sr-btn {
    min-height: 42px;
  }

  .sr-backtop {
    width: 44px;
    height: 44px;
  }

  .sr-article {
    padding: 24px 20px 72px;
  }

  .sr-locator-wrap {
    padding: 12px 20px 0;
  }

  .sr-locator-wrap.is-sticky {
    padding-top: 10px;
    padding-bottom: 8px;
  }

  .sr-quest-loading {
    padding: 30px 20px 70px;
  }
}

@media (max-width: 720px) {
  .sr-root {
    --sr-topbar-h: 58px;
  }

  .sr-topbar {
    padding: 0 10px;
    gap: 6px;
  }

  .sr-topbar-left,
  .sr-topbar-right {
    gap: 5px;
  }

  .sr-brand {
    gap: 8px;
  }

  .sr-brand-seal {
    width: 31px;
    height: 31px;
    border-radius: 8px;
    font-size: 15px;
  }

  .sr-brand-title {
    font-size: 14.5px;
    letter-spacing: 0.14em;
  }

  .sr-brand-sub {
    display: none;
  }

  .sr-top-btn {
    height: 44px;
    padding: 0 10px;
    gap: 5px;
  }

  .sr-dir-toggle {
    padding: 0 12px;
    font-size: 12.5px;
  }

  .sr-share-btn,
  .sr-close-btn {
    width: 44px;
    padding: 0;
    justify-content: center;
  }

  .sr-share-text,
  .sr-close-text {
    position: absolute;
    width: 1px;
    height: 1px;
    margin: -1px;
    overflow: hidden;
    clip: rect(0 0 0 0);
    white-space: nowrap;
  }

  /* The task metadata keeps the complete version; the truncated top-bar pill is redundant here. */
  .sr-version-pill {
    display: none;
  }

  .sr-article {
    padding: 14px 16px 64px;
  }

  .sr-quest-title {
    margin-top: 8px;
    font-size: clamp(23px, 6.8vw, 29px);
    line-height: 1.3;
  }

  .sr-quest-meta {
    gap: 3px 0;
    margin-top: 9px;
    font-size: 11.5px;
  }

  .sr-meta-sep {
    margin: 0 6px;
  }

  .sr-ornament {
    gap: 10px;
    margin-top: 11px;
  }

  .sr-beats {
    margin-top: 12px;
    gap: 2px;
  }

  .sr-beats > :first-child {
    margin-top: 0;
  }

  .sr-dialogue {
    gap: 10px;
    padding: 9px 8px;
  }

  .sr-avatar {
    width: 32px;
    height: 32px;
    font-size: 14px;
  }

  .sr-speaker {
    font-size: 11.5px;
  }

  .sr-repeat-badge {
    height: 26px;
  }

  .sr-repeat-badge.is-toggle {
    height: 40px;
    padding: 0 12px;
  }

  .sr-trans-toggle {
    height: 40px;
    padding: 0 13px;
    font-size: 11.5px;
  }

  .sr-trans-toggle--card {
    padding: 0 10px;
    font-size: 11px;
  }

  .sr-translation-panel {
    margin-top: 9px;
  }

  .sr-text {
    font-size: 16px;
    line-height: 1.9;
  }

  .sr-dialogue.is-narration {
    padding: 8px 8px 8px 12px;
  }

  .sr-dialogue.is-narration .sr-dialogue-body {
    padding-left: 10px;
  }

  .sr-card {
    margin: 6px 0;
    padding: 11px 12px 12px;
    border-radius: 11px;
  }

  .sr-card .sr-text {
    font-size: 16px;
    line-height: 1.85;
  }

  .sr-choice .sr-text,
  .sr-cg-title {
    font-size: 16px;
  }

  .sr-cutscene {
    margin: 12px 0;
    border-radius: 13px;
  }

  .sr-cutscene-head {
    padding: 11px 14px 9px;
  }

  .sr-cutscene-badge {
    font-size: 10.5px;
    letter-spacing: 0.18em;
  }

  .sr-cut-lines {
    padding: 6px 4px 8px;
  }

  .sr-cut-line {
    padding: 8px 8px 9px;
  }

  .sr-cut-line .sr-text {
    font-size: 16px;
    line-height: 1.85;
  }

  .sr-boundary {
    gap: 6px 10px;
    margin: 12px 0 10px;
    padding: 2px 4px;
  }

  .sr-boundary-label {
    font-size: 11.5px;
    letter-spacing: 0.2em;
  }

  .sr-boundary-note {
    font-size: 12px;
  }

  .sr-locator-wrap {
    padding: 10px 14px 0;
  }

  .sr-locator-wrap.is-sticky {
    padding-top: 8px;
    padding-bottom: 7px;
  }

  .sr-locator {
    flex-wrap: wrap;
    gap: 8px 9px;
    padding: 10px 11px;
    border-radius: 12px;
  }

  .sr-locator-icon {
    width: 26px;
    height: 26px;
    font-size: 13px;
  }

  .sr-locator-title {
    font-size: 12.5px;
  }

  .sr-locator-quote,
  .sr-locator-note {
    font-size: 11.5px;
  }

  .sr-locator-actions {
    flex: 1 1 100%;
    justify-content: flex-start;
    align-self: auto;
    padding-left: 35px;
  }

  .sr-mini-btn {
    height: 40px;
    padding: 0 13px;
    font-size: 12.5px;
  }

  .sr-pager {
    grid-template-columns: 1fr;
    gap: 8px;
  }

  .sr-pager-btn {
    min-height: 72px;
    padding: 14px 15px;
  }

  .sr-pager-next {
    align-items: flex-start;
    text-align: left;
  }

  .sr-pager-name {
    font-size: 13.5px;
  }

  .sr-quest-foot {
    margin-top: 36px;
  }

  .sr-foot-meta {
    flex-direction: column;
    align-items: flex-start;
    gap: 5px;
    margin-top: 20px;
    font-size: 11px;
  }

  .sr-state {
    min-height: 62vh;
    padding: 32px 18px;
  }

  .sr-state-title {
    font-size: 19px;
  }

  .sr-quest-loading {
    padding: 24px 16px 64px;
  }

  .sr-welcome {
    padding: 9vh 20px 56px;
  }

  .sr-welcome-emblem {
    width: 64px;
    height: 64px;
    margin-bottom: 20px;
    font-size: 25px;
  }

  .sr-welcome-title {
    font-size: clamp(23px, 6.6vw, 28px);
  }

  .sr-continue-card {
    gap: 11px;
    margin-top: 20px;
    padding: 12px 13px;
    border-radius: 13px;
  }

  .sr-continue-icon {
    width: 36px;
    height: 36px;
    font-size: 16px;
  }

  .sr-continue-name {
    font-size: 14.5px;
  }

  .sr-backtop {
    right: 12px;
    bottom: 14px;
    width: 44px;
    height: 44px;
  }

  .sr-toast {
    bottom: 16px;
    padding: 10px 13px;
    font-size: 12px;
  }

  .sr-icon-btn {
    width: 44px;
    height: 44px;
  }

  .sr-search-input {
    height: 46px;
    padding-right: 48px;
  }

  .sr-search-clear {
    right: 3px;
    width: 40px;
    height: 40px;
  }

  .sr-chapter-head {
    min-height: 44px;
    padding: 10px 10px;
  }

  .sr-quest-item {
    min-height: 44px;
    padding: 10px 10px 10px 11px;
  }

  .sr-btn {
    min-height: 44px;
  }

  .sr-btn--small {
    min-height: 40px;
  }

  .sr-dir-head {
    padding: 16px 14px 12px;
  }

  .sr-dir-title {
    font-size: 18px;
  }
}

@media (max-width: 380px) {
  .sr-brand-title {
    font-size: 13px;
    letter-spacing: 0.08em;
  }

  .sr-brand-seal {
    width: 28px;
    height: 28px;
    font-size: 14px;
  }

  .sr-dir-toggle span {
    display: none;
  }

  .sr-dir-toggle {
    width: 44px;
    padding: 0;
    justify-content: center;
  }
}

@media (prefers-reduced-motion: reduce) {
  .sr-root,
  .sr-article,
  .sr-backdrop,
  .sr-sk::after,
  .sr-beat.is-located {
    animation: none !important;
  }

  .sr-sidebar,
  .sr-sidebar.is-open,
  .sr-top-btn,
  .sr-btn,
  .sr-pager-btn,
  .sr-chevron,
  .sr-toast,
  .sr-toast-enter-active,
  .sr-toast-leave-active {
    transition: none !important;
  }
}
</style>
