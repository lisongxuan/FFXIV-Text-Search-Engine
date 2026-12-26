<script setup lang="ts">
import {
  computed,
  nextTick,
  onActivated,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  reactive,
  ref,
  watch,
} from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  STORY_RELEASE_RE,
  ensureStoryCatalog,
  retryStoryCatalog,
  storyStore,
  type StoryCatalogChapter,
  type StoryCatalogQuest,
} from './storyBridge'
import CharacterBrowser from './CharacterBrowser.vue'
import ProgressManager from './ProgressManager.vue'
import { useProgress } from './progress'

/* ==========================================================================
 * Contract
 *  - No props. Emits:
 *      compare                      -> open the old search / comparison page
 *      read { questId, beat?, linkRelease? } -> parent opens StoryReader
 *      （角色档案的出场跳读由 handleCharacterRead 校验/补 linkRelease 后转发）
 *  - Search API: GET /api/story/search?q=&speaker=&chapter=&page=
 *      q or speaker required; page is 1-based, 20 items per page.
 *      Response: { release, version, total, page, items:[{questId, questName,
 *                  chapterId, chapterTitle, beat, kind, speaker, text}] }
 *  - Character API: GET /api/story/characters?name=&page=&chapter=
 *      name / chapter optional; page is 1-based, 20 items per page.
 *      Response: { release, version, total, page, items:[{name, lines, quests}] }
 *      Used by CharacterBrowser.vue; selecting a character sets the exact
 *      speaker filter (preserving q/chapter) through applyUserSearch().
 *  - URL state lives in the hash query: #/?q=...&speaker=...&chapter=...&page=2
 *    (route.query is the single source of truth when route is the Explore page).
 *  - "ffxiv.read.v1" in localStorage is read-only here; reader owns writes.
 * ========================================================================== */

interface StoryReadRequest {
  questId: number
  beat?: number
  linkRelease?: string
}

interface SearchItem {
  questId: number
  questName: string
  chapterId: number
  chapterTitle: string
  beat: number
  kind: number
  speaker: string
  text: string
}

interface SearchResponse {
  release: string
  version: string
  total: number
  page: number
  items: SearchItem[]
}

interface SearchQueryState {
  q: string
  speaker: string
  chapter: number | null
  page: number
}

interface HighlightSegment {
  text: string
  hit: boolean
}

interface RenderedHit {
  item: SearchItem
  key: string
  segments: HighlightSegment[]
}

interface DirIndexQuest {
  quest: StoryCatalogQuest
  fold: string
  idText: string
}

interface DirIndexChapter {
  chapter: StoryCatalogChapter
  titleFold: string
  quests: DirIndexQuest[]
}

interface DirEntry {
  chapter: StoryCatalogChapter
  quests: StoryCatalogQuest[]
  titleMatch: boolean
  questMatch: boolean
}

interface ReadRecordRaw {
  questId: number
  beat?: number
  release?: string
  name: string
}

interface ContinueCard {
  questId: number
  beat?: number
  release?: string
  name: string
  meta: string
  note: string
  pending: boolean
}

const emit = defineEmits<{
  (e: 'compare'): void
  (e: 'read', request: StoryReadRequest): void
}>()

const READ_STORAGE_KEY = 'ffxiv.read.v1'
const PAGE_SIZE = 20
const MAX_Q_LEN = 200
const MAX_SPEAKER_LEN = 100
const REQUEST_TIMEOUT_MS = 15_000
const DIR_PAGE_SIZE = 12
const DIR_PAGE_STEP = 24
const QUEST_PREVIEW = 12
const SEARCH_ENDPOINT =
  (import.meta.env.VITE_STORY_API as string | undefined)?.trim() || '/api/story/search'
const CHARACTERS_ENDPOINT = (() => {
  const [pathPart, queryPart] = SEARCH_ENDPOINT.split('?')
  const base = pathPart.replace(/\/+$/, '')
  const derived = base.endsWith('/search')
    ? `${base.slice(0, -'/search'.length)}/characters`
    : `${base}/characters`
  return queryPart ? `${derived}?${queryPart}` : derived
})()

const route = useRoute()
const router = useRouter()
const progress = useProgress()
const completedOnly = progress.enabled
const completedIds = progress.ids
const progressRelease = progress.release

/* ==========================================================================
 * Small, safe helpers
 * ========================================================================== */

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function toSafePositiveInt(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value <= 0) return null
  return value
}

function toSafeNonNegativeInt(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) return null
  return value
}

function safeRelease(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined
  const trimmed = value.trim()
  return trimmed && STORY_RELEASE_RE.test(trimmed) ? trimmed : undefined
}

function parsePositiveIntString(raw: string): number | null {
  if (!/^\d+$/.test(raw)) return null
  const parsed = Number(raw)
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null
}

function clampText(text: string, maxLength: number): string {
  return Array.from(text).slice(0, maxLength).join('')
}

function firstQueryValue(value: unknown): string {
  if (Array.isArray(value)) {
    for (const item of value) {
      if (typeof item === 'string') return item
    }
    return ''
  }
  return typeof value === 'string' ? value : ''
}

function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  )
}

function scrollToElement(element: HTMLElement | null): void {
  if (!element || typeof element.scrollIntoView !== 'function') return
  element.scrollIntoView({
    behavior: prefersReducedMotion() ? 'auto' : 'smooth',
    block: 'start',
  })
}

function scrollToTop(): void {
  if (typeof window === 'undefined' || typeof window.scrollTo !== 'function') return
  window.scrollTo({ top: 0, behavior: prefersReducedMotion() ? 'auto' : 'smooth' })
}

/** Split text into plain/highlighted segments without ever injecting HTML. */
function highlightSegments(text: string, terms: string[]): HighlightSegment[] {
  const source = typeof text === 'string' ? text : ''
  if (!source) return []
  const cleanTerms = Array.from(
    new Set(
      (Array.isArray(terms) ? terms : [])
        .map((term) => (typeof term === 'string' ? term.trim() : ''))
        .filter(Boolean),
    ),
  ).sort((a, b) => b.length - a.length)
  if (!cleanTerms.length) return [{ text: source, hit: false }]

  const lowered = source.toLowerCase()
  const rawSpans: Array<[number, number]> = []
  for (const term of cleanTerms) {
    const needle = term.toLowerCase()
    if (!needle) continue
    let from = 0
    while (from <= lowered.length - needle.length) {
      const found = lowered.indexOf(needle, from)
      if (found < 0) break
      rawSpans.push([found, found + needle.length])
      from = found + needle.length
    }
  }
  if (!rawSpans.length) return [{ text: source, hit: false }]

  rawSpans.sort((a, b) => a[0] - b[0] || b[1] - a[1])
  const merged: Array<[number, number]> = []
  for (const span of rawSpans) {
    const last = merged[merged.length - 1]
    if (last && span[0] <= last[1]) {
      if (span[1] > last[1]) last[1] = span[1]
    } else {
      merged.push([span[0], span[1]])
    }
  }

  const out: HighlightSegment[] = []
  let cursor = 0
  for (const [start, end] of merged) {
    if (start > cursor) out.push({ text: source.slice(cursor, start), hit: false })
    out.push({ text: source.slice(start, end), hit: true })
    cursor = end
  }
  if (cursor < source.length) out.push({ text: source.slice(cursor), hit: false })
  return out
}

const KIND_LABELS: Record<number, string> = {
  0: '任务日志',
  1: '待办',
  2: '选择',
  3: '对白',
  4: '过场',
  5: '任务开始',
  6: '任务结束',
  7: 'CG',
  8: '过场台词',
}

const KIND_TONES: Record<number, string> = {
  0: 'journal',
  1: 'todo',
  2: 'choice',
  3: 'line',
  4: 'cutscene',
  5: 'quest',
  6: 'quest',
  7: 'cg',
  8: 'cutscene',
}

function kindLabel(kind: number): string {
  return KIND_LABELS[kind] ?? '剧情片段'
}

function kindTone(kind: number): string {
  return `is-${KIND_TONES[kind] ?? 'line'}`
}

function formatChapterLabel(chapterId: number, chapterTitle: string): string {
  const title = chapterTitle.trim() || '未命名章节'
  return chapterId >= 10000 ? `分类篇 · ${title}` : `第 ${chapterId} 章 · ${title}`
}

function chapterKindLabel(chapterId: number): string {
  return chapterId >= 10000 ? '分类篇' : `第 ${chapterId} 章`
}

function speakerLabel(item: SearchItem): string {
  const speaker = item.speaker.trim()
  if (speaker) return speaker
  if (item.kind === 3 || item.kind === 8) return '旁白'
  return ''
}

function foldSpeaker(value: string): string {
  return String(value || '')
    .trim()
    .replace(/\s+/g, ' ')
    .toLowerCase()
}

/**
 * 只有对白/过场台词里的非空、非旁白说话人才能追踪为角色筛选条件；
 * 与角色档案接口的统计范围（kind 3/8）保持一致，不把系统标签/旁白当角色。
 */
function trackableSpeaker(item: SearchItem): string {
  const speaker = item.speaker.trim()
  if (!speaker) return ''
  if (item.kind !== 3 && item.kind !== 8) return ''
  if (speaker === '旁白') return ''
  return speaker
}

/* ==========================================================================
 * Catalog (shared with Home via storyBridge; local, offline static package)
 * ========================================================================== */

const catalogChapters = computed<StoryCatalogChapter[]>(() => storyStore.catalog?.chapters ?? [])
const catalogReady = computed(() => storyStore.status === 'ready')
const catalogLoading = computed(
  () => storyStore.status === 'idle' || storyStore.status === 'loading',
)
const catalogUnavailable = computed(() => storyStore.status === 'unavailable')
const catalogQuestTotal = computed(() =>
  catalogChapters.value.reduce((sum, chapter) => sum + chapter.quests.length, 0),
)
const completedIdsKey = computed(() => completedIds.value.join(','))
const manifestRelease = computed(() => safeRelease(storyStore.manifest?.release) || '')
const boundProgressRelease = computed(() => safeRelease(progressRelease.value) || '')
const progressScopeReady = computed(
  () =>
    storyStore.status === 'ready' &&
    Boolean(manifestRelease.value) &&
    boundProgressRelease.value === manifestRelease.value,
)
const progressScopeSignature = computed(() => {
  if (!completedOnly.value) return 'off'
  if (!progressScopeReady.value) {
    return `blocked:${storyStore.status}:${boundProgressRelease.value}:${manifestRelease.value}`
  }
  return `ready:${manifestRelease.value}:${completedIdsKey.value}`
})
const canMarkQuests = computed(() => progressScopeReady.value)
const progressMetaText = computed(() => {
  if (!completedOnly.value) return ''
  if (storyStore.status === 'unavailable') return '剧情目录不可用'
  if (!progressScopeReady.value) return '等待剧情目录载入…'
  return `已完成 ${completedIds.value.length} 个任务`
})

/** 限制模式只暴露有已完成任务的章节，并只保留已完成任务本身。 */
const scopedChapters = computed<StoryCatalogChapter[]>(() => {
  if (!completedOnly.value) return catalogChapters.value
  if (!progressScopeReady.value) return []
  const scoped: StoryCatalogChapter[] = []
  for (const chapter of catalogChapters.value) {
    const quests = chapter.quests.filter((quest) => progress.allows(quest.id))
    if (quests.length) scoped.push({ ...chapter, quests })
  }
  return scoped
})
const scopedChapterIds = computed(() => new Set(scopedChapters.value.map((chapter) => chapter.id)))
const scopedQuestTotal = computed(() =>
  scopedChapters.value.reduce((sum, chapter) => sum + chapter.quests.length, 0),
)
const mainChapters = computed(() => scopedChapters.value.filter((chapter) => chapter.id < 10000))
const categoryChapters = computed(() =>
  scopedChapters.value.filter((chapter) => chapter.id >= 10000),
)

function chapterAllowed(chapterId: number): boolean {
  return !completedOnly.value || scopedChapterIds.value.has(chapterId)
}

function safeChapterLabel(chapterId: number, chapterTitle: string): string {
  if (!chapterAllowed(chapterId)) return `章节 #${chapterId}`
  return formatChapterLabel(chapterId, chapterTitle)
}

function maybeBindCatalogRelease(): void {
  if (storyStore.status !== 'ready') return
  const release = safeRelease(storyStore.manifest?.release)
  if (release) progress.bindRelease(release)
}

watch(
  () => [storyStore.status, storyStore.manifest?.release] as const,
  () => {
    maybeBindCatalogRelease()
  },
  { flush: 'sync' },
)
const chapterById = computed(() => {
  const map = new Map<number, StoryCatalogChapter>()
  for (const chapter of catalogChapters.value) map.set(chapter.id, chapter)
  return map
})
const catalogQuestIndex = computed(() => {
  const map = new Map<number, { quest: StoryCatalogQuest; chapter: StoryCatalogChapter }>()
  for (const chapter of catalogChapters.value) {
    for (const quest of chapter.quests) map.set(quest.id, { quest, chapter })
  }
  return map
})
function formatChapterOption(chapter: StoryCatalogChapter): string {
  return `第 ${chapter.id} 章 · ${chapter.title.trim() || '未命名章节'}`
}

function formatCategoryOption(chapter: StoryCatalogChapter): string {
  return `分类篇 · ${chapter.title.trim() || '未命名章节'}`
}

/* ==========================================================================
 * Search state
 * ========================================================================== */

const qInput = ref('')
const speakerInput = ref('')
const chapterInput = ref('')
const formHint = ref('')
const chapterOptionExists = computed(() => {
  const value = chapterInput.value.trim()
  if (!value) return true
  return scopedChapters.value.some((chapter) => String(chapter.id) === value)
})

const active = ref<SearchQueryState>({ q: '', speaker: '', chapter: null, page: 1 })
const items = ref<SearchItem[]>([])
const total = ref(0)
const resultRelease = ref('')
const resultVersion = ref('')
const loading = ref(false)
const error = ref<{ title: string; detail: string; kind?: 'normal' | 'progress' } | null>(null)
const dataVersion = computed(() => storyStore.manifest?.version || resultVersion.value || '')

const heroRef = ref<HTMLElement | null>(null)
const resultsRef = ref<HTMLElement | null>(null)
const qInputEl = ref<HTMLInputElement | null>(null)
const characterBrowserOpen = ref(false)
const characterEntryRef = ref<HTMLButtonElement | null>(null)
const progressManagerOpen = ref(false)
const progressManagerEntryRef = ref<HTMLButtonElement | null>(null)

const hasActiveQuery = computed(() => active.value.q !== '' || active.value.speaker !== '')
const hasFormInput = computed(
  () =>
    qInput.value.trim() !== '' ||
    speakerInput.value.trim() !== '' ||
    chapterInput.value !== '',
)
const lastPage = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))
const renderedItems = computed<RenderedHit[]>(() => {
  const terms = active.value.q ? [active.value.q] : []
  const result: RenderedHit[] = []
  items.value.forEach((item, index) => {
    result.push({
      item,
      key: `${item.questId}:${item.beat}:${index}`,
      segments: highlightSegments(item.text, terms),
    })
  })
  return result
})
const outOfRange = computed(
  () =>
    !loading.value &&
    !error.value &&
    total.value > 0 &&
    items.value.length === 0 &&
    active.value.page > 1,
)
const releaseMismatch = computed(() => {
  const local = storyStore.manifest?.release || ''
  return Boolean(
    resultRelease.value && local && resultRelease.value !== local && !loading.value && !error.value,
  )
})
const mismatchNotice = computed(() => {
  const remoteVersion = resultVersion.value || '另一版本'
  const localVersion = storyStore.manifest?.version || '本地剧情包'
  return `检索索引版本为 ${remoteVersion}，本地剧情包版本为 ${localVersion}；点击“在剧情中阅读”时可能无法定位到原句。`
})
const activeCriteriaText = computed(() => {
  const parts: string[] = []
  if (active.value.q) parts.push(`台词“${active.value.q}”`)
  if (active.value.speaker) parts.push(`角色“${active.value.speaker}”`)
  if (active.value.chapter !== null) {
    const chapter = chapterById.value.get(active.value.chapter)
    parts.push(
      chapter && chapterAllowed(active.value.chapter)
        ? `章节“${formatChapterLabel(chapter.id, chapter.title)}”`
        : `章节 #${active.value.chapter}`,
    )
  }
  return parts.join('、')
})
/**
 * 角色档案的章节范围跟随搜索表单当前选中的章节（包括尚未提交检索时），
 * 没有选择章节时回退到当前生效条件；选择角色时也用同一范围，保证统计与结果一致。
 */
const characterScopeChapter = computed<number | null>(() => {
  const raw = chapterInput.value.trim()
  if (raw) {
    const parsed = parsePositiveIntString(raw)
    if (parsed !== null) return parsed
  }
  return active.value.chapter
})
const characterScopeLabel = computed(() => {
  const chapterId = characterScopeChapter.value
  if (chapterId === null) return ''
  const chapter = chapterById.value.get(chapterId)
  return chapter && chapterAllowed(chapterId)
    ? formatChapterLabel(chapter.id, chapter.title)
    : `章节 #${chapterId}`
})
const emptyDescription = computed(() => {
  const criteria = activeCriteriaText.value
  if (!criteria) return '没有找到匹配的台词，试试更换关键词。'
  return `没有找到与${criteria}匹配的剧情文本。试试更换关键词，或调整角色与章节筛选。`
})
const canNarrowClear = computed(
  () =>
    active.value.q !== '' &&
    (active.value.speaker !== '' || active.value.chapter !== null),
)
const resultAnnouncement = computed(() => {
  if (!hasActiveQuery.value) return ''
  if (completedOnly.value && !progressScopeReady.value) {
    return storyStore.status === 'unavailable' ? '已完成范围暂时不可用' : '正在载入剧情目录'
  }
  if (loading.value) return '正在检索剧情…'
  if (error.value) return `检索失败：${error.value.title}`
  if (outOfRange.value) {
    return `共 ${total.value} 条结果，第 ${active.value.page} 页已没有内容`
  }
  if (total.value === 0) return '没有找到匹配的台词'
  return `共 ${total.value} 条结果，第 ${active.value.page} 页，共 ${lastPage.value} 页`
})

const resultsProgressGuidance = computed(() => {
  if (!progressScopeReady.value) {
    if (storyStore.status === 'unavailable') {
      return {
        title: '已完成范围暂时不可用',
        desc: '剧情目录未能载入，无法确定已完成范围；请重新载入目录，或退出只看已完成后继续使用普通检索。',
        showReload: true,
        showExit: true,
      }
    }
    if (storyStore.status === 'idle' || storyStore.status === 'loading') {
      return {
        title: '正在载入剧情目录…',
        desc: '只看已完成模式需要先成功载入剧情目录；载入后会自动用当前条件检索已完成范围。',
        showReload: false,
        showExit: true,
      }
    }
    return {
      title: '只看已完成模式尚未就绪',
      desc: '需要先成功载入剧情目录；请稍候，或退出只看已完成后继续使用普通检索。',
      showReload: true,
      showExit: true,
    }
  }
  if (completedIds.value.length === 0) {
    return {
      title: '已完成范围内还没有可检索的剧情',
      desc: '当前还没有标记任何已完成任务。先退出只看已完成，在检索结果或剧情目录中把看过的任务标记为“已完成”，再回来检索。',
      showReload: false,
      showExit: true,
    }
  }
  return {
    title: '已完成范围内没有匹配的剧情',
    desc: `只在已完成的 ${completedIds.value.length} 个任务中检索，没有找到与当前条件匹配的台词。可以调整关键词、角色或章节，或退出只看已完成查看全部剧情。`,
    showReload: false,
    showExit: true,
  }
})

const directoryProgressGuidance = computed(() => {
  if (!progressScopeReady.value) {
    if (storyStore.status === 'unavailable') {
      return {
        title: '已完成范围暂时不可用',
        desc: '剧情目录未能载入，无法确定已完成范围；请重新载入目录，或退出只看已完成后继续使用普通检索。',
        showReload: true,
        showExit: true,
        showClearFilter: false,
      }
    }
    return {
      title: '只看已完成模式等待目录载入',
      desc: '成功载入剧情目录后才能显示已完成的剧情范围；请稍候，或退出只看已完成后继续使用普通检索。',
      showReload: storyStore.status !== 'loading' && storyStore.status !== 'idle',
      showExit: true,
      showClearFilter: false,
    }
  }
  if (completedIds.value.length === 0) {
    return {
      title: '已完成范围内还没有可浏览的剧情',
      desc: '还没有标记任何已完成任务。先退出只看已完成，在检索结果或剧情目录中把看过的任务标记为“已完成”，再开启此模式。',
      showReload: false,
      showExit: true,
      showClearFilter: false,
    }
  }
  if (dirTerms.value.length) {
    return {
      title: '已完成目录里没有匹配项',
      desc: `在已完成范围内没有找到与“${dirFilter.value.trim()}”匹配的任务名或章节名。可以换个词，或退出只看已完成查看全部剧情。`,
      showReload: false,
      showExit: true,
      showClearFilter: true,
    }
  }
  return {
    title: '已完成范围内没有可浏览的剧情',
    desc: '本机完成记录与当前剧情目录不一致，或已完成任务不在目录中；可以重新载入目录，或退出只看已完成。',
    showReload: true,
    showExit: true,
    showClearFilter: false,
  }
})

/* ==========================================================================
 * URL <-> state (route.query is the single source of truth on Explore)
 * ========================================================================== */

function isExploreRoute(): boolean {
  return route.path === '/' || route.name === 'Explore'
}

function normalizeRouteQuery(raw: Record<string, unknown>): SearchQueryState {
  const q = clampText(firstQueryValue(raw.q).trim(), MAX_Q_LEN)
  const speaker = clampText(firstQueryValue(raw.speaker).trim(), MAX_SPEAKER_LEN)
  const chapter = parsePositiveIntString(firstQueryValue(raw.chapter).trim())
  let page = parsePositiveIntString(firstQueryValue(raw.page).trim()) ?? 1
  if (!q && !speaker) page = 1
  return { q, speaker, chapter, page }
}

function serializeQuery(query: SearchQueryState): string {
  return JSON.stringify([query.q, query.speaker, query.chapter, query.page])
}

function buildRouteQuery(query: SearchQueryState): Record<string, string> {
  const out: Record<string, string> = {}
  if (query.q) out.q = query.q
  if (query.speaker) out.speaker = query.speaker
  if (query.chapter !== null) out.chapter = String(query.chapter)
  if (query.page > 1) out.page = String(query.page)
  return out
}

function syncFormFromQuery(query: SearchQueryState): void {
  qInput.value = query.q
  speakerInput.value = query.speaker
  chapterInput.value = query.chapter !== null ? String(query.chapter) : ''
}

let hasSyncedOnce = false

function syncFromRoute(): void {
  if (!isExploreRoute()) return
  const next = normalizeRouteQuery(route.query as Record<string, unknown>)
  if (hasSyncedOnce && serializeQuery(next) === serializeQuery(active.value)) return
  const firstSync = !hasSyncedOnce
  hasSyncedOnce = true
  userActionToken += 1
  active.value = next
  syncFormFromQuery(next)
  formHint.value = ''
  if (next.q || next.speaker) {
    void runSearch(next, { scrollAfterLoad: firstSync })
  } else {
    cancelSearch()
    items.value = []
    total.value = 0
    resultRelease.value = ''
    resultVersion.value = ''
    loading.value = false
    error.value = null
  }
}

/* ==========================================================================
 * Search execution (race-safe via AbortController + sequence number)
 * ========================================================================== */

class SearchRequestError extends Error {
  status: number
  code: string
  constructor(status: number, message: string, code = '') {
    super(message)
    this.name = 'SearchRequestError'
    this.status = status
    this.code = code
  }
}

let searchSeq = 0
let searchAbort: AbortController | null = null
let userActionToken = 0
let staleAutoReloaded = false

function cancelSearch(): void {
  searchSeq += 1
  if (searchAbort) {
    searchAbort.abort()
    searchAbort = null
  }
}

function buildSearchUrl(query: SearchQueryState): string {
  const params = new URLSearchParams()
  if (query.q) params.set('q', query.q)
  if (query.speaker) params.set('speaker', query.speaker)
  if (query.chapter !== null) params.set('chapter', String(query.chapter))
  params.set('page', String(query.page))
  const separator = SEARCH_ENDPOINT.includes('?') ? '&' : '?'
  return `${SEARCH_ENDPOINT}${separator}${params.toString()}`
}

function validateResponse(raw: unknown): SearchResponse | null {
  if (!isRecord(raw)) return null
  const release = safeRelease(raw.release)
  if (!release) return null
  const version = typeof raw.version === 'string' ? raw.version.trim() : ''
  if (typeof raw.total !== 'number' || !Number.isFinite(raw.total) || raw.total < 0) return null
  const responsePage = toSafePositiveInt(raw.page) ?? 1
  if (!Array.isArray(raw.items)) return null

  const parsedItems: SearchItem[] = []
  for (const rawItem of raw.items) {
    if (!isRecord(rawItem)) continue
    const questId = toSafePositiveInt(rawItem.questId)
    const chapterId = toSafePositiveInt(rawItem.chapterId)
    const beat = toSafeNonNegativeInt(rawItem.beat)
    const kind = toSafeNonNegativeInt(rawItem.kind)
    if (questId === null || chapterId === null || beat === null || kind === null) continue
    parsedItems.push({
      questId,
      questName: typeof rawItem.questName === 'string' ? rawItem.questName : '',
      chapterId,
      chapterTitle: typeof rawItem.chapterTitle === 'string' ? rawItem.chapterTitle : '',
      beat,
      kind,
      speaker: typeof rawItem.speaker === 'string' ? rawItem.speaker : '',
      text: typeof rawItem.text === 'string' ? rawItem.text : '',
    })
  }
  return {
    release,
    version,
    total: Math.floor(raw.total),
    page: responsePage,
    items: parsedItems,
  }
}

interface SearchRequestSpec {
  url: string
  init: RequestInit
}

/**
 * 普通模式保持原 GET；限制模式保留同一 URL 查询参数，改为 POST JSON
 * `{release, questIds}`（空数组也发送 POST，严禁回退 GET 全库）。
 */
function buildSearchRequest(query: SearchQueryState): SearchRequestSpec {
  const url = buildSearchUrl(query)
  if (completedOnly.value) {
    return {
      url,
      init: {
        method: 'POST',
        headers: {
          Accept: 'application/json',
          'Content-Type': 'application/json',
        },
        cache: 'no-store',
        body: JSON.stringify({
          release: boundProgressRelease.value,
          questIds: [...completedIds.value].sort((a, b) => a - b),
        }),
      },
    }
  }
  return {
    url,
    init: {
      method: 'GET',
      headers: { Accept: 'application/json' },
      cache: 'no-store',
    },
  }
}

function clearSearchState(): void {
  items.value = []
  total.value = 0
  resultRelease.value = ''
  resultVersion.value = ''
  loading.value = false
  error.value = null
}

/**
 * 限定模式响应在落地前被校验拒绝：清空旧结果并提示范围错误（不自动重载、不回退 GET）。
 */
function rejectLimitedSearchScope(detail: string): void {
  clearSearchState()
  error.value = { title: '已完成范围无效', detail, kind: 'progress' }
}

interface RunSearchOptions {
  scroll?: boolean
  scrollAfterLoad?: boolean
}

async function runSearch(
  query: SearchQueryState,
  options: RunSearchOptions = {},
): Promise<void> {
  if (!query.q && !query.speaker) return
  // 限制模式在目录未载入 / release 未绑定时绝不请求（尤其绝不回退 GET 全库）。
  if (completedOnly.value && !progressScopeReady.value) {
    searchSeq += 1
    if (searchAbort) {
      searchAbort.abort()
      searchAbort = null
    }
    clearSearchState()
    if (options.scroll) {
      void nextTick(() => scrollToElement(resultsRef.value))
    }
    return
  }
  const seq = ++searchSeq
  if (searchAbort) searchAbort.abort()
  const controller = new AbortController()
  searchAbort = controller
  let timedOut = false
  const timer = setTimeout(() => {
    timedOut = true
    controller.abort()
  }, REQUEST_TIMEOUT_MS)

  clearSearchState()
  loading.value = true

  if (options.scroll) {
    void nextTick(() => scrollToElement(resultsRef.value))
  }

  try {
    // 记录本次请求是否为限定 POST 以及发起时的范围签名；响应落地前要重新核对。
    const requestLimited = completedOnly.value
    const requestScopeSignature = progressScopeSignature.value
    const requestSpec = buildSearchRequest(query)
    const response = await fetch(requestSpec.url, {
      ...requestSpec.init,
      signal: controller.signal,
    })
    if (seq !== searchSeq) return
    if (!response.ok) {
      let serverMessage = ''
      let serverCode = ''
      try {
        const payload: unknown = await response.json()
        if (isRecord(payload)) {
          if (typeof payload.message === 'string') serverMessage = payload.message.slice(0, 160)
          if (typeof payload.code === 'string') serverCode = payload.code
        }
      } catch {
        /* non-JSON error body: fall through with empty message */
      }
      throw new SearchRequestError(response.status, serverMessage, serverCode)
    }
    let payload: unknown
    try {
      payload = await response.json()
    } catch {
      throw new SearchRequestError(0, 'invalid json', 'invalid_payload')
    }
    if (seq !== searchSeq) return
    const parsed = validateResponse(payload)
    if (!parsed) throw new SearchRequestError(0, 'invalid payload', 'invalid_payload')

    // 限定模式 200 响应落地前重新校验：当前范围仍 ready、manifest/bound 未变、
    // 响应 release 与当前绑定/目录一致，且返回的每个 questId 都在允许范围内。
    // 旧 release 或越界 questId 一律拒绝整包响应，绝不显示旧内容、绝不回退 GET。
    if (requestLimited) {
      if (!completedOnly.value) return
      if (!progressScopeReady.value) {
        rejectLimitedSearchScope('当前已完成范围未就绪；请重新载入目录后再试，或退出只看已完成。')
        return
      }
      if (progressScopeSignature.value !== requestScopeSignature) return
      if (
        parsed.release !== manifestRelease.value ||
        parsed.release !== boundProgressRelease.value
      ) {
        rejectLimitedSearchScope(
          '检索结果版本与当前剧情目录不一致；请重新载入目录后再试，或退出只看已完成。',
        )
        return
      }
      if (parsed.items.some((item) => !progress.allows(item.questId))) {
        rejectLimitedSearchScope(
          '检索结果包含当前已完成范围之外的任务；请重新载入目录后再试，或退出只看已完成。',
        )
        return
      }
    } else if (completedOnly.value) {
      // 普通 GET 在途期间切到限定：旧响应不落地，由 scope watcher 的 POST 查询接管。
      return
    }

    staleAutoReloaded = false
    error.value = null
    items.value = parsed.items
    total.value = parsed.total
    resultRelease.value = parsed.release
    resultVersion.value = parsed.version
    loading.value = false
    if (options.scrollAfterLoad) {
      void nextTick(() => scrollToElement(resultsRef.value))
    }
  } catch (caught) {
    if (seq !== searchSeq) return
    if (timedOut) {
      loading.value = false
      error.value = { title: '检索超时', detail: '检索服务响应较慢，请稍后重试。', kind: 'normal' }
      return
    }
    if (controller.signal.aborted) return
    loading.value = false
    if (caught instanceof SearchRequestError) {
      // The API returns {"message": "...", "code": "..."} for 400/503 and other
      // errors, so surface that player-facing Chinese message when present.
      const serverMessage = caught.message
      if (completedOnly.value && caught.status === 409 && caught.code === 'stale_release') {
        if (!staleAutoReloaded) {
          staleAutoReloaded = true
          clearSearchState()
          // 仅重载剧情目录一次；目录 loading→ready 后由 progressScopeSignature
          // watcher 用新 release / ids 自动重发当前 query 的 POST（绝不 GET）。
          void ensureStoryCatalog({ force: true }).catch(() => undefined)
          return
        }
        error.value = {
          title: '已完成范围已过期',
          detail:
            serverMessage ||
            '剧情目录已更新，但重新载入后仍未同步；请重新载入目录后再试，或退出只看已完成。',
          kind: 'progress',
        }
        return
      }
      if (
        completedOnly.value &&
        ['bad_quest_ids', 'bad_release', 'bad_body', 'unsupported_media_type', 'payload_too_large'].includes(
          caught.code,
        )
      ) {
        error.value = {
          title: '已完成范围无效',
          detail:
            serverMessage ||
            '本机完成记录与当前剧情目录不一致；请重新载入目录，或退出只看已完成模式。',
          kind: 'progress',
        }
        return
      }
      if (caught.status === 400) {
        error.value = {
          title: '检索条件有误',
          detail: serverMessage || '请调整关键词或筛选条件后再试。',
          kind: 'normal',
        }
      } else if (caught.status === 503) {
        error.value = {
          title: '检索服务暂时不可用',
          detail: serverMessage || '请稍后重试；如果持续失败，可以稍后再回来看看。',
          kind: 'normal',
        }
      } else {
        error.value = {
          title: '检索服务暂时不可用',
          detail: '请稍后重试；如果持续失败，可以稍后再回来看看。',
          kind: 'normal',
        }
      }
    } else {
      error.value = {
        title: '检索失败',
        detail: '网络连接似乎不稳定，请稍后重试。',
        kind: 'normal',
      }
    }
  } finally {
    clearTimeout(timer)
    if (seq === searchSeq) searchAbort = null
  }
}

/* ==========================================================================
 * User actions
 * ========================================================================== */

const markAnnouncement = ref('')

function toggleCompletedOnly(): void {
  progress.setEnabled(!completedOnly.value)
}

function exitCompletedOnly(): void {
  progress.setEnabled(false)
}

function reloadProgressCatalog(): void {
  if (catalogLoading.value) return
  error.value = null
  clearSearchState()
  void ensureStoryCatalog({ force: true }).catch(() => undefined)
}

function questCompleted(id: number): boolean {
  return progress.completed(id)
}

function markLabel(id: number, name: string): string {
  const label = String(name || '').trim() || `#${id}`
  return questCompleted(id) ? `撤销完成：${label}` : `标记完成：${label}`
}

function markTitle(id: number, name: string): string {
  if (!canMarkQuests.value) return '需先载入剧情目录后才能标记完成'
  const label = String(name || '').trim() || `#${id}`
  return questCompleted(id) ? `点击撤销完成标记：${label}` : `标记为已完成：${label}`
}

function toggleQuestCompleted(id: number, name: string): void {
  if (!canMarkQuests.value) return
  const label = String(name || '').trim() || `#${id}`
  const nextCompleted = !progress.completed(id)
  progress.toggleQuest(id)
  markAnnouncement.value = nextCompleted ? `已标记完成：${label}` : `已撤销完成：${label}`
}

function handleProgressScopeChange(): void {
  userActionToken += 1
  cancelSearch()
  clearSearchState()
  markAnnouncement.value = ''
  if (hasActiveQuery.value) {
    void runSearch({ ...active.value })
  }
}

let lastProgressSignature = progressScopeSignature.value

function applyProgressScopeIfChanged(): void {
  const signature = progressScopeSignature.value
  if (signature === lastProgressSignature) return
  lastProgressSignature = signature
  handleProgressScopeChange()
}

watch(progressScopeSignature, () => {
  applyProgressScopeIfChanged()
})

watch(completedOnly, () => {
  staleAutoReloaded = false
})

function applyUserSearch(
  next: SearchQueryState,
  options: { scroll?: boolean } = {},
): void {
  const token = ++userActionToken
  active.value = next
  syncFormFromQuery(next)
  formHint.value = ''
  const navigation = Promise.resolve(
    router.replace({ path: '/', query: buildRouteQuery(next) }),
  ).catch(() => undefined)
  void navigation.then(() => {
    if (token !== userActionToken) return
    void runSearch(next, { scroll: options.scroll !== false })
  })
}

function submitSearch(): void {
  const q = clampText(qInput.value.trim(), MAX_Q_LEN)
  const speaker = clampText(speakerInput.value.trim(), MAX_SPEAKER_LEN)
  if (!q && !speaker) {
    formHint.value = '请至少输入一句台词关键词，或填写一个角色名。'
    qInputEl.value?.focus()
    return
  }
  formHint.value = ''
  const chapterValue = chapterInput.value.trim()
  const chapter = chapterValue ? parsePositiveIntString(chapterValue) : null
  applyUserSearch({ q, speaker, chapter, page: 1 }, { scroll: true })
}

function openCharacterBrowser(): void {
  if (progressManagerOpen.value) progressManagerOpen.value = false
  characterBrowserOpen.value = true
}

function closeCharacterBrowser(): void {
  characterBrowserOpen.value = false
  void nextTick(() => characterEntryRef.value?.focus({ preventScroll: true }))
}

function openProgressManager(): void {
  if (characterBrowserOpen.value) characterBrowserOpen.value = false
  progressManagerOpen.value = true
}

function closeProgressManager(): void {
  if (!progressManagerOpen.value) return
  progressManagerOpen.value = false
  void nextTick(() => progressManagerEntryRef.value?.focus({ preventScroll: true }))
}

/**
 * 角色出场列表的精确跳读（由 CharacterBrowser 的 `read` 事件触发）：
 *  - 校验 questId/beat 安全整数；
 *  - linkRelease 必须是“来源版本”且只原样透传：绝不把缺失/旧/非法来源版本替换成当前 release；
 *  - 普通模式：来源版本安全时连同 beat 原样交给 Reader（旧版本由 Reader 给出不一致提示、不误标行号）；
 *    来源版本缺失/非法时丢弃 beat，仅打开任务，避免把未知版本的行号当成当前版本；
 *  - 限制模式：必须 scope ready 且任务已完成；带 beat 跳读还要求来源版本安全且严格等于当前绑定/
 *    目录 release，否则整次跳读拒绝（不关弹层、不 emit）。
 */
function handleCharacterRead(payload: unknown): void {
  if (!payload || typeof payload !== 'object') return
  const data = payload as Record<string, unknown>
  const questId = typeof data.questId === 'number' ? toSafePositiveInt(data.questId) : null
  if (questId === null) return
  let beat: number | undefined
  if (data.beat !== undefined && data.beat !== null) {
    const parsedBeat = typeof data.beat === 'number' ? data.beat : Number(data.beat)
    if (!Number.isSafeInteger(parsedBeat) || parsedBeat < 0) return
    beat = parsedBeat
  }
  if (completedOnly.value) {
    if (!progressScopeReady.value || !progress.allows(questId)) return
  }
  const sourceRelease = safeRelease(data.linkRelease)
  if (completedOnly.value && beat !== undefined) {
    // 限定模式禁止跨版本行号：来源版本缺失/非法或与当前绑定/目录版本不一致时拒绝整次跳读。
    if (
      !sourceRelease ||
      sourceRelease !== manifestRelease.value ||
      sourceRelease !== boundProgressRelease.value
    ) {
      return
    }
  }
  const request: StoryReadRequest = { questId }
  if (beat !== undefined && sourceRelease) {
    // 原样保留安全来源版本（即使旧于当前 manifest），由 Reader 校验版本并提示；绝不补当前 release。
    request.beat = beat
    request.linkRelease = sourceRelease
  }
  characterBrowserOpen.value = false
  emit('read', request)
}

function filterByCharacter(rawName: string): void {
  const speaker = clampText(String(rawName || '').trim(), MAX_SPEAKER_LEN)
  if (!speaker) return
  characterBrowserOpen.value = false
  // 已有检索结果时保留其 q；没有生效检索时把表单里已输入的 q 一并带上。
  const nextQ = hasActiveQuery.value
    ? active.value.q
    : clampText(qInput.value.trim(), MAX_Q_LEN)
  const nextChapter = characterScopeChapter.value
  const alreadyActive =
    Boolean(active.value.speaker) &&
    foldSpeaker(active.value.speaker) === foldSpeaker(speaker) &&
    active.value.q === nextQ &&
    active.value.chapter === nextChapter
  if (!alreadyActive) {
    applyUserSearch(
      { q: nextQ, speaker, chapter: nextChapter, page: 1 },
      { scroll: true },
    )
  } else if (hasActiveQuery.value) {
    void nextTick(() => scrollToElement(resultsRef.value))
  }
  void nextTick(() => characterEntryRef.value?.focus({ preventScroll: true }))
}

function isActiveSpeaker(speaker: string): boolean {
  return Boolean(active.value.speaker) && foldSpeaker(active.value.speaker) === foldSpeaker(speaker)
}

function trackSpeaker(item: SearchItem): void {
  const speaker = trackableSpeaker(item)
  if (!speaker || isActiveSpeaker(speaker)) return
  applyUserSearch(
    { q: active.value.q, speaker, chapter: active.value.chapter, page: 1 },
    { scroll: true },
  )
}

function onChapterChange(event: Event): void {
  const target = event.target as HTMLSelectElement | null
  if (target && typeof target.value === 'string') chapterInput.value = target.value
  if (qInput.value.trim() || speakerInput.value.trim()) submitSearch()
}

function retrySearch(): void {
  if (!hasActiveQuery.value) return
  userActionToken += 1
  void runSearch({ ...active.value })
}

function clearSearch(options: { focus?: boolean; toTop?: boolean } = {}): void {
  userActionToken += 1
  cancelSearch()
  active.value = { q: '', speaker: '', chapter: null, page: 1 }
  qInput.value = ''
  speakerInput.value = ''
  chapterInput.value = ''
  formHint.value = ''
  items.value = []
  total.value = 0
  resultRelease.value = ''
  resultVersion.value = ''
  loading.value = false
  error.value = null
  void Promise.resolve(router.replace({ path: '/', query: {} })).catch(() => undefined)
  if (options.toTop) scrollToTop()
  if (options.focus !== false) void nextTick(() => qInputEl.value?.focus())
}

function goHome(): void {
  dirFilter.value = ''
  clearSearch({ focus: false, toTop: true })
}

function clearAllAndFocus(): void {
  clearSearch({ focus: true, toTop: true })
}

function focusSearch(): void {
  void nextTick(() => {
    scrollToElement(heroRef.value)
    qInputEl.value?.focus({ preventScroll: true })
  })
}

function goToPage(target: number): void {
  if (!hasActiveQuery.value) return
  const targetPage = Math.max(1, target)
  if (targetPage === active.value.page) return
  applyUserSearch({ ...active.value, page: targetPage }, { scroll: true })
}

function dropNarrowFilters(): void {
  if (!active.value.q) return
  applyUserSearch(
    { q: active.value.q, speaker: '', chapter: null, page: 1 },
    { scroll: true },
  )
}

function readSearchItem(item: SearchItem): void {
  const payload: StoryReadRequest = { questId: item.questId, beat: item.beat }
  const release = safeRelease(resultRelease.value) || safeRelease(storyStore.manifest?.release)
  if (release) payload.linkRelease = release
  emit('read', payload)
}

/* ==========================================================================
 * "Continue reading" (read-only localStorage['ffxiv.read.v1'])
 * ========================================================================== */

const readRaw = ref<ReadRecordRaw | null>(null)

function normalizeReadRecord(raw: string | null): ReadRecordRaw | null {
  if (!raw) return null
  try {
    const parsed: unknown = JSON.parse(raw)
    if (!isRecord(parsed)) return null
    const questId = toSafePositiveInt(parsed.questId)
    if (questId === null) return null
    const release = safeRelease(parsed.release)
    const beat = toSafeNonNegativeInt(parsed.beat)
    const name = typeof parsed.name === 'string' ? parsed.name.trim() : ''
    return {
      questId,
      name,
      release,
      // A beat is only trusted together with a safe release token.
      beat: release && beat !== null ? beat : undefined,
    }
  } catch {
    return null
  }
}

function refreshReadRecord(): void {
  let raw: string | null = null
  try {
    raw = typeof window !== 'undefined' ? window.localStorage.getItem(READ_STORAGE_KEY) : null
  } catch {
    raw = null
  }
  const next = normalizeReadRecord(raw)
  const prev = readRaw.value
  if (
    prev &&
    next &&
    prev.questId === next.questId &&
    prev.beat === next.beat &&
    prev.release === next.release &&
    prev.name === next.name
  ) {
    return
  }
  if (!prev && !next) return
  readRaw.value = next
}

const continueCard = computed<ContinueCard | null>(() => {
  const raw = readRaw.value
  if (!raw) return null
  if (completedOnly.value) {
    if (!progressScopeReady.value) return null
    if (!progress.allows(raw.questId)) return null
  }
  const status = storyStore.status
  if (status === 'unavailable') return null
  if (status === 'idle' || status === 'loading') {
    return {
      questId: raw.questId,
      name: raw.name || '继续上次阅读',
      meta: '正在确认阅读数据…',
      note: '',
      pending: true,
    }
  }
  const manifest = storyStore.manifest
  if (!manifest) return null
  const found = catalogQuestIndex.value.get(raw.questId)
  if (!found) return null
  const sameRelease = Boolean(raw.release && raw.release === manifest.release)
  const beat = sameRelease ? raw.beat : undefined
  const metaParts = [formatChapterLabel(found.chapter.id, found.chapter.title)]
  if (manifest.version) metaParts.push(`数据版本 ${manifest.version}`)
  return {
    questId: raw.questId,
    beat,
    release: beat !== undefined ? raw.release : undefined,
    name: raw.name || found.quest.name,
    meta: metaParts.join(' · '),
    note:
      raw.release && raw.release !== manifest.release
        ? '阅读数据已更新，将从任务开头继续。'
        : '',
    pending: false,
  }
})

function openContinue(): void {
  const card = continueCard.value
  if (!card || card.pending) return
  const payload: StoryReadRequest = { questId: card.questId }
  if (card.beat !== undefined && card.release) {
    payload.beat = card.beat
    payload.linkRelease = card.release
  }
  emit('read', payload)
}

/* ==========================================================================
 * Local catalog directory (real-time chapter / quest name matching)
 * ========================================================================== */

const dirFilter = ref('')
const dirExpanded = reactive(new Set<number>())
const dirClosed = reactive(new Set<number>())
const questsExpanded = reactive(new Set<number>())
const dirVisibleCount = ref(DIR_PAGE_SIZE)

const dirTerms = computed(() =>
  dirFilter.value
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean),
)

const dirIndex = computed<DirIndexChapter[]>(() =>
  scopedChapters.value.map((chapter) => ({
    chapter,
    titleFold: chapter.title.trim().toLowerCase(),
    quests: chapter.quests.map((quest) => ({
      quest,
      fold: quest.name.trim().toLowerCase(),
      idText: String(quest.id),
    })),
  })),
)

const dirEntries = computed<DirEntry[]>(() => {
  const terms = dirTerms.value
  if (!terms.length) {
    return dirIndex.value.map((entry) => ({
      chapter: entry.chapter,
      quests: entry.chapter.quests,
      titleMatch: false,
      questMatch: false,
    }))
  }
  const matched: DirEntry[] = []
  for (const entry of dirIndex.value) {
    const chapterIdText = String(entry.chapter.id)
    const titleMatch = terms.every(
      (term) => entry.titleFold.includes(term) || chapterIdText === term,
    )
    const questMatches = entry.quests
      .filter((item) => terms.every((term) => item.fold.includes(term) || item.idText === term))
      .map((item) => item.quest)
    if (!titleMatch && !questMatches.length) continue
    matched.push({
      chapter: entry.chapter,
      quests: titleMatch && !questMatches.length ? entry.chapter.quests : questMatches,
      titleMatch,
      questMatch: questMatches.length > 0,
    })
  }
  return matched
})

const visibleDirEntries = computed(() => dirEntries.value.slice(0, dirVisibleCount.value))
const hasMoreDir = computed(() => dirEntries.value.length > dirVisibleCount.value)
const dirMatchedQuestCount = computed(() => {
  if (!dirTerms.value.length) {
    return completedOnly.value ? scopedQuestTotal.value : catalogQuestTotal.value
  }
  return dirEntries.value.reduce((sum, entry) => sum + entry.quests.length, 0)
})

function chapterAutoOpen(entry: DirEntry): boolean {
  if (!dirTerms.value.length) return false
  if (entry.questMatch) return true
  return entry.titleMatch && dirEntries.value.length <= 4
}

function isChapterOpen(entry: DirEntry): boolean {
  const id = entry.chapter.id
  if (dirExpanded.has(id)) return true
  if (dirClosed.has(id)) return false
  return chapterAutoOpen(entry)
}

function toggleChapter(entry: DirEntry): void {
  const id = entry.chapter.id
  if (isChapterOpen(entry)) {
    dirExpanded.delete(id)
    dirClosed.add(id)
  } else {
    dirExpanded.add(id)
    dirClosed.delete(id)
  }
}

function visibleQuests(entry: DirEntry): StoryCatalogQuest[] {
  if (questsExpanded.has(entry.chapter.id)) return entry.quests
  return entry.quests.slice(0, QUEST_PREVIEW)
}

function canExpandQuests(entry: DirEntry): boolean {
  return entry.quests.length > QUEST_PREVIEW
}

function toggleQuests(chapterId: number): void {
  if (questsExpanded.has(chapterId)) questsExpanded.delete(chapterId)
  else questsExpanded.add(chapterId)
}

function showMoreDir(): void {
  dirVisibleCount.value = Math.min(dirEntries.value.length, dirVisibleCount.value + DIR_PAGE_STEP)
}

function clearDirFilter(): void {
  dirFilter.value = ''
}

function readQuest(quest: StoryCatalogQuest): void {
  emit('read', { questId: quest.id })
}

function retryCatalog(): void {
  if (catalogLoading.value) return
  void retryStoryCatalog()
}

watch(dirFilter, () => {
  dirExpanded.clear()
  dirClosed.clear()
  questsExpanded.clear()
  dirVisibleCount.value = DIR_PAGE_SIZE
})

watch(
  () => storyStore.revision,
  () => {
    dirExpanded.clear()
    dirClosed.clear()
    questsExpanded.clear()
    dirVisibleCount.value = DIR_PAGE_SIZE
  },
)

watch([qInput, speakerInput, chapterInput], () => {
  if (formHint.value) formHint.value = ''
})

/* ==========================================================================
 * Lifecycle (keep-alive aware: never clear state while on /story or /compare)
 * ========================================================================== */

function onStorage(event: StorageEvent): void {
  if (event.key === null || event.key === READ_STORAGE_KEY) refreshReadRecord()
}

function onVisibilityChange(): void {
  if (typeof document !== 'undefined' && document.visibilityState === 'visible') {
    refreshReadRecord()
  }
}

function onWindowFocus(): void {
  refreshReadRecord()
}

watch(
  () => [route.path, route.fullPath] as const,
  () => {
    if (!isExploreRoute()) return
    syncFromRoute()
  },
)

onMounted(() => {
  maybeBindCatalogRelease()
  if (storyStore.status === 'unavailable') void retryStoryCatalog()
  else void ensureStoryCatalog()
  refreshReadRecord()
  window.addEventListener('storage', onStorage)
  window.addEventListener('focus', onWindowFocus)
  document.addEventListener('visibilitychange', onVisibilityChange)
  syncFromRoute()
})

onActivated(() => {
  maybeBindCatalogRelease()
  applyProgressScopeIfChanged()
  refreshReadRecord()
  syncFromRoute()
})

onDeactivated(() => {
  if (characterBrowserOpen.value) characterBrowserOpen.value = false
  if (progressManagerOpen.value) progressManagerOpen.value = false
})

onBeforeUnmount(() => {
  userActionToken += 1
  cancelSearch()
  window.removeEventListener('storage', onStorage)
  window.removeEventListener('focus', onWindowFocus)
  document.removeEventListener('visibilitychange', onVisibilityChange)
})
</script>

<template>
  <div
    class="ex"
    :data-progress-release="boundProgressRelease"
    :data-manifest-release="manifestRelease"
    :data-progress-scope-ready="progressScopeReady ? 'true' : 'false'"
    :data-completed-only="completedOnly ? 'true' : 'false'"
  >
    <header class="ex-header">
      <div class="ex-header-inner">
        <button type="button" class="ex-brand" aria-label="返回剧情检索首页" @click="goHome">
          <span class="ex-brand-mark" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.4">
              <path d="M12 2.6 14.4 9.6 21.4 12l-7 2.4L12 21.4 9.6 14.4 2.6 12l7-2.4L12 2.6Z" />
              <circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none" />
            </svg>
          </span>
          <span class="ex-brand-text">
            <span class="ex-brand-name">艾欧泽亚剧情志</span>
            <span class="ex-brand-sub">FFXIV STORY ARCHIVE</span>
          </span>
        </button>
        <button type="button" class="ex-compare" @click="emit('compare')">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
            <path d="M4 7h11M4 7l3-3M4 7l3 3M20 17H9m11 0-3-3m3 3-3 3" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          <span class="ex-compare-long">语言 / 版本对照</span>
          <span class="ex-compare-short">对照</span>
        </button>
      </div>
    </header>

    <main class="ex-main">
      <section ref="heroRef" class="ex-hero" aria-labelledby="ex-hero-title">
        <p class="ex-eyebrow">剧情检索</p>
        <h1 id="ex-hero-title" class="ex-hero-title">找一句台词，回到那一刻。</h1>
        <p class="ex-hero-desc">
          在《最终幻想14》的剧情原文中，按台词、任务、角色与章节查找；点开命中即可在剧情阅读器里定位到原句。
        </p>

        <form class="ex-search" role="search" novalidate @submit.prevent="submitSearch">
          <div class="ex-search-row">
            <span class="ex-search-icon" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                <circle cx="10.8" cy="10.8" r="6.3" />
                <path d="m15.6 15.6 4.2 4.2" stroke-linecap="round" />
              </svg>
            </span>
            <label class="ex-sr" for="ex-q">台词或剧情文本关键词</label>
            <input
              id="ex-q"
              ref="qInputEl"
              v-model="qInput"
              class="ex-input ex-q"
              type="search"
              name="q"
              :placeholder="completedOnly ? '搜已完成剧情中的台词或关键词' : '搜台词、任务名或关键词'"
              autocomplete="off"
              autocapitalize="off"
              spellcheck="false"
              enterkeyhint="search"
              :maxlength="MAX_Q_LEN"
            />
            <button type="submit" class="ex-submit">检索</button>
          </div>

          <div class="ex-filters">
            <div class="ex-field">
              <div class="ex-field-head">
                <label class="ex-field-label" for="ex-speaker">角色</label>
                <button
                  ref="characterEntryRef"
                  type="button"
                  class="ex-char-entry"
                  data-testid="character-entry"
                  aria-label="打开角色档案"
                  aria-haspopup="dialog"
                  aria-controls="character-browser-dialog"
                  :aria-expanded="characterBrowserOpen"
                  @click="openCharacterBrowser"
                >
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
                    <circle cx="9" cy="8.2" r="3.2" />
                    <path d="M3.5 19c.4-3.1 2.6-5 5.5-5s5.1 1.9 5.5 5" stroke-linecap="round" />
                    <path d="M16 5.6a3 3 0 0 1 0 5.5M17.4 14.4c2 .6 3.3 2.2 3.6 4.6" stroke-linecap="round" />
                  </svg>
                  角色档案
                </button>
              </div>
              <input
                id="ex-speaker"
                v-model="speakerInput"
                class="ex-input"
                type="text"
                name="speaker"
                :placeholder="completedOnly ? '已完成的角色名' : '完整角色名，如：隆沃尔德'"
                autocomplete="off"
                spellcheck="false"
                :maxlength="MAX_SPEAKER_LEN"
              />
            </div>
            <label class="ex-field">
              <span class="ex-field-label">章节</span>
              <span class="ex-select-wrap">
                <select v-model="chapterInput" class="ex-input ex-select" name="chapter" @change="onChapterChange">
                  <option value="">{{ completedOnly ? '全部已完成章节' : '全部章节' }}</option>
                  <option v-if="chapterInput && !chapterOptionExists" :value="chapterInput">
                    章节 #{{ chapterInput }}
                  </option>
                  <optgroup v-if="mainChapters.length" label="主线章节">
                    <option v-for="chapter in mainChapters" :key="chapter.id" :value="String(chapter.id)">
                      {{ formatChapterOption(chapter) }}
                    </option>
                  </optgroup>
                  <optgroup v-if="categoryChapters.length" label="分类篇">
                    <option v-for="chapter in categoryChapters" :key="chapter.id" :value="String(chapter.id)">
                      {{ formatCategoryOption(chapter) }}
                    </option>
                  </optgroup>
                </select>
                <svg class="ex-select-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                  <path d="m7 10 5 5 5-5" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </span>
            </label>
            <button v-if="hasFormInput" type="button" class="ex-clear-form" @click="clearAllAndFocus">
              清空
            </button>
          </div>
          <p v-if="formHint" class="ex-form-hint" role="alert">{{ formHint }}</p>
          <div class="ex-progress-bar" data-testid="progress-bar">
            <button
              type="button"
              class="ex-progress-toggle"
              :class="{ 'is-on': completedOnly }"
              data-testid="progress-toggle"
              aria-label="只看已完成"
              :aria-pressed="completedOnly"
              @click="toggleCompletedOnly"
            >
              <span class="ex-progress-switch" aria-hidden="true"><span class="ex-progress-dot"></span></span>
              <span>只看已完成</span>
            </button>
            <button
              ref="progressManagerEntryRef"
              type="button"
              class="ex-progress-manager"
              data-testid="progress-manager-open"
              aria-haspopup="dialog"
              aria-controls="progress-manager-dialog"
              @click="openProgressManager"
            >
              管理进度
            </button>
            <template v-if="completedOnly">
              <span class="ex-progress-meta" data-testid="progress-meta" role="status">{{ progressMetaText }}</span>
              <span class="ex-progress-hint">仅显示已完成的剧情、角色与关注 · 点击“已完成”可撤销</span>
              <button
                type="button"
                class="ex-progress-exit"
                data-testid="progress-exit"
                aria-label="退出只看已完成"
                @click="exitCompletedOnly"
              >
                退出只看已完成
              </button>
            </template>
            <span v-else class="ex-progress-hint">标记看过的任务，只看已完成内容</span>
          </div>
        </form>
      </section>

      <section v-if="continueCard" class="ex-continue" aria-label="继续阅读" data-testid="continue-card">
        <span class="ex-continue-icon" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
            <path d="M4.5 5.5c2.6-.9 5.1-.7 7.5.8 2.4-1.5 4.9-1.7 7.5-.8v12c-2.6-.9-5.1-.7-7.5.8-2.4-1.5-4.9-1.7-7.5-.8v-12Z" stroke-linejoin="round" />
            <path d="M12 6.3v12" />
          </svg>
        </span>
        <div class="ex-continue-body">
          <p class="ex-continue-eyebrow">继续上次阅读</p>
          <p class="ex-continue-title">{{ continueCard.name }}</p>
          <p class="ex-continue-meta">{{ continueCard.meta }}</p>
          <p v-if="continueCard.note" class="ex-continue-note">{{ continueCard.note }}</p>
        </div>
        <button
          type="button"
          class="ex-continue-btn"
          :disabled="continueCard.pending"
          :aria-busy="continueCard.pending"
          @click="openContinue"
        >
          {{ continueCard.pending ? '载入中…' : '继续阅读' }}
          <svg v-if="!continueCard.pending" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M5 12h13m0 0-5-5m5 5-5 5" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
      </section>

      <section
        v-if="hasActiveQuery"
        ref="resultsRef"
        class="ex-results"
        :data-release="resultRelease"
        aria-labelledby="ex-results-title"
        :aria-busy="loading"
      >
        <p class="ex-sr" role="status" aria-live="polite">{{ markAnnouncement }}</p>
        <div class="ex-section-head">
          <div>
            <h2 id="ex-results-title" class="ex-section-title">检索结果</h2>
            <p class="ex-section-sub" data-testid="results-summary">
              <span v-if="completedOnly" class="ex-scope-tag" data-testid="results-scope-tag">只看已完成</span>
              <span v-if="loading">正在检索…</span>
              <template v-else-if="!error">
                共 {{ total }} 条<span v-if="lastPage > 1"> · 第 {{ active.page }} / {{ lastPage }} 页</span><span v-if="resultVersion"> · 数据版本 {{ resultVersion }}</span>
              </template>
              <span v-else>检索未完成</span>
            </p>
          </div>
          <button type="button" class="ex-text-btn" @click="focusSearch">修改条件</button>
        </div>

        <p class="ex-sr" role="status" aria-live="polite">{{ resultAnnouncement }}</p>

        <div v-if="releaseMismatch" class="ex-notice" role="status">{{ mismatchNotice }}</div>

        <div v-if="loading" class="ex-skeleton-list" aria-hidden="true">
          <div v-for="n in 3" :key="n" class="ex-skeleton-card">
            <span class="ex-skeleton-line is-short"></span>
            <span class="ex-skeleton-line"></span>
            <span class="ex-skeleton-line is-mid"></span>
          </div>
        </div>

        <div
          v-else-if="error"
          class="ex-state ex-state-error"
          :class="{ 'ex-progress-error': error.kind === 'progress' }"
          :data-testid="error.kind === 'progress' ? 'results-progress-error' : 'results-error'"
          role="alert"
        >
          <span class="ex-state-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
              <path d="M12 3.5 21 19H3L12 3.5Z" stroke-linejoin="round" />
              <path d="M12 9.5v4.2" stroke-linecap="round" />
              <circle cx="12" cy="16.2" r=".9" fill="currentColor" stroke="none" />
            </svg>
          </span>
          <h3 class="ex-state-title">{{ error.title }}</h3>
          <p class="ex-state-desc">{{ error.detail }}</p>
          <div class="ex-state-actions">
            <template v-if="error.kind === 'progress'">
              <button
                type="button"
                class="ex-btn-primary ex-progress-reload"
                data-testid="results-progress-reload"
                @click="reloadProgressCatalog"
              >
                重新载入目录
              </button>
              <button
                type="button"
                class="ex-btn-ghost ex-progress-exit-tip"
                data-testid="results-progress-exit"
                @click="exitCompletedOnly"
              >
                退出只看已完成
              </button>
            </template>
            <template v-else>
              <button type="button" class="ex-btn-primary" data-testid="search-retry" @click="retrySearch">重新检索</button>
              <button
                v-if="completedOnly"
                type="button"
                class="ex-btn-ghost ex-progress-exit-tip"
                data-testid="results-progress-exit"
                @click="exitCompletedOnly"
              >
                退出只看已完成
              </button>
            </template>
          </div>
        </div>

        <template v-else-if="renderedItems.length">
          <ul class="ex-hits">
            <li v-for="hit in renderedItems" :key="hit.key">
              <article class="ex-hit">
                <div class="ex-hit-top">
                  <span class="ex-kind" :class="kindTone(hit.item.kind)">{{ kindLabel(hit.item.kind) }}</span>
                  <template v-if="speakerLabel(hit.item)">
                    <button
                      v-if="trackableSpeaker(hit.item)"
                      type="button"
                      class="ex-hit-speaker ex-hit-speaker-btn"
                      :class="{ 'is-active': isActiveSpeaker(trackableSpeaker(hit.item)) }"
                      :data-speaker="trackableSpeaker(hit.item)"
                      :aria-label="`只看「${trackableSpeaker(hit.item)}」的台词`"
                      :aria-pressed="isActiveSpeaker(trackableSpeaker(hit.item))"
                      :title="isActiveSpeaker(trackableSpeaker(hit.item)) ? '当前已按该角色筛选' : `只看 ${trackableSpeaker(hit.item)} 的台词`"
                      @click="trackSpeaker(hit.item)"
                    >
                      <span class="ex-hit-speaker-name">{{ speakerLabel(hit.item) }}</span>
                      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
                        <circle cx="10.5" cy="10.5" r="5.8" />
                        <path d="m15 15 4 4M8.2 10.5h4.6" stroke-linecap="round" />
                      </svg>
                    </button>
                    <span
                      v-else
                      class="ex-hit-speaker"
                      :class="{ 'is-narrator': !hit.item.speaker.trim() }"
                    >{{ speakerLabel(hit.item) }}</span>
                  </template>
                  <button
                    type="button"
                    class="ex-mark-btn ex-hit-mark"
                    :class="{ 'is-completed': questCompleted(hit.item.questId) }"
                    data-testid="hit-mark"
                    :data-quest-id="hit.item.questId"
                    :data-completed="questCompleted(hit.item.questId) ? 'true' : 'false'"
                    :aria-pressed="questCompleted(hit.item.questId)"
                    :aria-label="markLabel(hit.item.questId, hit.item.questName)"
                    :title="markTitle(hit.item.questId, hit.item.questName)"
                    :disabled="!canMarkQuests"
                    @click="toggleQuestCompleted(hit.item.questId, hit.item.questName)"
                  >
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                      <circle cx="12" cy="12" r="8" />
                      <path v-if="questCompleted(hit.item.questId)" d="m8.4 12.2 2.4 2.4 4.8-5" stroke-linecap="round" stroke-linejoin="round" />
                    </svg>
                    <span class="ex-mark-text">{{ questCompleted(hit.item.questId) ? '已完成' : '标记完成' }}</span>
                  </button>
                </div>
                <p class="ex-hit-text"><template v-for="(seg, index) in hit.segments" :key="index"><mark v-if="seg.hit">{{ seg.text }}</mark><template v-else>{{ seg.text }}</template></template></p>
                <div class="ex-hit-foot">
                  <div class="ex-hit-source">
                    <span class="ex-hit-quest">#{{ hit.item.questId }} {{ hit.item.questName || '未命名任务' }}</span>
                    <span class="ex-hit-chapter">{{ safeChapterLabel(hit.item.chapterId, hit.item.chapterTitle) }}</span>
                  </div>
                  <button
                    type="button"
                    class="ex-read-btn"
                    :aria-label="'在剧情中阅读：' + (hit.item.questName || '#' + hit.item.questId)"
                    @click="readSearchItem(hit.item)"
                  >
                    在剧情中阅读
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                      <path d="M5 12h13m0 0-5-5m5 5-5 5" stroke-linecap="round" stroke-linejoin="round" />
                    </svg>
                  </button>
                </div>
              </article>
            </li>
          </ul>

          <nav v-if="lastPage > 1" class="ex-pagination" aria-label="检索结果分页">
            <button
              type="button"
              class="ex-page-btn"
              :disabled="active.page <= 1"
              @click="goToPage(active.page - 1)"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <path d="m14 6-6 6 6 6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
              上一页
            </button>
            <span class="ex-page-info">第 {{ active.page }} / {{ lastPage }} 页</span>
            <button
              type="button"
              class="ex-page-btn"
              :disabled="active.page >= lastPage"
              @click="goToPage(active.page + 1)"
            >
              下一页
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <path d="m10 6 6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </button>
          </nav>
        </template>

        <div v-else-if="outOfRange" class="ex-state">
          <span class="ex-state-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
              <path d="M5 6.5h14M5 12h14M5 17.5h9" stroke-linecap="round" />
            </svg>
          </span>
          <h3 class="ex-state-title">这一页已没有更多结果</h3>
          <p class="ex-state-desc">共找到 {{ total }} 条结果，第 {{ active.page }} 页超出了范围。</p>
          <div class="ex-state-actions">
            <button type="button" class="ex-btn-primary" @click="goToPage(1)">回到第 1 页</button>
            <button type="button" class="ex-btn-ghost" @click="goToPage(lastPage)">到最后一页</button>
          </div>
        </div>

        <div
          v-else-if="completedOnly && !progressScopeReady"
          class="ex-state ex-state-empty ex-progress-empty"
          data-testid="results-progress-empty"
        >
          <span class="ex-state-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
              <circle cx="10.8" cy="10.8" r="6.3" />
              <path d="m15.6 15.6 4.2 4.2M8.6 10.8h4.4" stroke-linecap="round" />
            </svg>
          </span>
          <h3 class="ex-state-title">{{ resultsProgressGuidance.title }}</h3>
          <p class="ex-state-desc">{{ resultsProgressGuidance.desc }}</p>
          <div class="ex-state-actions">
            <button
              v-if="resultsProgressGuidance.showReload"
              type="button"
              class="ex-btn-primary ex-progress-reload"
              data-testid="results-progress-reload"
              @click="reloadProgressCatalog"
            >
              重新载入目录
            </button>
            <button
              v-if="resultsProgressGuidance.showExit"
              type="button"
              class="ex-btn-ghost ex-progress-exit-tip"
              data-testid="results-progress-exit"
              @click="exitCompletedOnly"
            >
              退出只看已完成
            </button>
          </div>
        </div>

        <div
          v-else-if="completedOnly"
          class="ex-state ex-state-empty ex-progress-empty"
          data-testid="results-progress-empty"
        >
          <span class="ex-state-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
              <circle cx="10.8" cy="10.8" r="6.3" />
              <path d="m15.6 15.6 4.2 4.2M8.6 10.8h4.4" stroke-linecap="round" />
            </svg>
          </span>
          <h3 class="ex-state-title">{{ resultsProgressGuidance.title }}</h3>
          <p class="ex-state-desc">{{ resultsProgressGuidance.desc }}</p>
          <div class="ex-state-actions">
            <template v-if="completedIds.length === 0">
              <button
                type="button"
                class="ex-btn-primary ex-progress-exit-tip"
                data-testid="results-progress-exit"
                @click="exitCompletedOnly"
              >
                退出只看已完成
              </button>
            </template>
            <template v-else>
              <button v-if="canNarrowClear" type="button" class="ex-btn-primary" @click="dropNarrowFilters">
                去掉角色 / 章节筛选
              </button>
              <button type="button" class="ex-btn-ghost" @click="clearAllAndFocus">清除检索</button>
              <button
                type="button"
                class="ex-btn-ghost ex-progress-exit-tip"
                data-testid="results-progress-exit"
                @click="exitCompletedOnly"
              >
                退出只看已完成
              </button>
            </template>
          </div>
        </div>

        <div v-else class="ex-state ex-state-empty">
          <span class="ex-state-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
              <circle cx="10.8" cy="10.8" r="6.3" />
              <path d="m15.6 15.6 4.2 4.2M8.6 10.8h4.4" stroke-linecap="round" />
            </svg>
          </span>
          <h3 class="ex-state-title">没有找到匹配的台词</h3>
          <p class="ex-state-desc">{{ emptyDescription }}</p>
          <div class="ex-state-actions">
            <button v-if="canNarrowClear" type="button" class="ex-btn-primary" @click="dropNarrowFilters">
              去掉角色 / 章节筛选
            </button>
            <button type="button" class="ex-btn-ghost" @click="clearAllAndFocus">清除检索</button>
          </div>
        </div>
      </section>

      <section class="ex-directory" aria-labelledby="ex-dir-title">
        <div class="ex-section-head">
          <div>
            <h2 id="ex-dir-title" class="ex-section-title">剧情目录</h2>
            <p class="ex-section-sub" data-testid="directory-stats">
              <template v-if="completedOnly">
                <template v-if="catalogLoading">正在载入已完成的剧情范围…</template>
                <template v-else-if="catalogUnavailable">只看已完成 · 剧情目录暂不可用</template>
                <template v-else-if="!progressScopeReady">只看已完成 · 等待目录载入…</template>
                <template v-else>只看已完成 · {{ scopedChapters.length }} 章 · {{ scopedQuestTotal.toLocaleString() }} 个任务</template>
              </template>
              <template v-else-if="catalogReady">共 {{ catalogChapters.length }} 章 · {{ catalogQuestTotal.toLocaleString() }} 个任务</template>
              <template v-else>按章节与分类篇浏览全部剧情</template>
            </p>
          </div>
        </div>

        <div v-if="catalogLoading" class="ex-dir-skeleton" aria-hidden="true">
          <div v-for="n in 4" :key="n" class="ex-dir-skeleton-row"></div>
        </div>
        <p v-if="catalogLoading" class="ex-sr" role="status">正在载入剧情目录…</p>

        <div v-else-if="catalogUnavailable" class="ex-state ex-state-error" role="alert">
          <span class="ex-state-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
              <path d="M4.5 5.5c2.6-.9 5.1-.7 7.5.8 2.4-1.5 4.9-1.7 7.5-.8v12c-2.6-.9-5.1-.7-7.5.8-2.4-1.5-4.9-1.7-7.5-.8v-12Z" stroke-linejoin="round" />
              <path d="m9 12 6 3m0-3-6 3" stroke-linecap="round" />
            </svg>
          </span>
          <h3 class="ex-state-title">剧情目录暂时不可用</h3>
          <p class="ex-state-desc">
            {{
              completedOnly
                ? '剧情目录未能载入，无法确定已完成范围；请重新载入目录，或退出只看已完成后继续使用普通检索。'
                : '本地剧情数据包未能载入；台词检索仍可正常使用。'
            }}
          </p>
          <div class="ex-state-actions">
            <button type="button" class="ex-btn-primary" @click="retryCatalog">重新载入目录</button>
            <button
              v-if="completedOnly"
              type="button"
              class="ex-btn-ghost ex-progress-exit-tip"
              data-testid="directory-progress-exit"
              @click="exitCompletedOnly"
            >
              退出只看已完成
            </button>
          </div>
        </div>

        <template v-else>
          <div class="ex-dir-tools">
            <div class="ex-dir-filter">
              <span class="ex-dir-filter-icon" aria-hidden="true">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">
                  <circle cx="10.8" cy="10.8" r="6.3" />
                  <path d="m15.6 15.6 4.2 4.2" stroke-linecap="round" />
                </svg>
              </span>
              <label class="ex-sr" for="ex-dir-filter">筛选目录</label>
              <input
                id="ex-dir-filter"
                v-model="dirFilter"
                type="search"
                name="directory-filter"
                :placeholder="completedOnly ? '筛选已完成的任务名或章节' : '筛选任务名或章节，如：双剑师'"
                autocomplete="off"
                spellcheck="false"
                maxlength="60"
              />
              <button
                v-if="dirFilter"
                type="button"
                class="ex-icon-btn"
                aria-label="清除目录筛选"
                @click="clearDirFilter"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                  <path d="m7 7 10 10M17 7 7 17" stroke-linecap="round" />
                </svg>
              </button>
            </div>
            <p v-if="dirTerms.length" class="ex-dir-match" role="status">
              匹配 {{ dirEntries.length }} 章 · {{ dirMatchedQuestCount.toLocaleString() }} 个任务
            </p>
          </div>

          <template v-if="!dirEntries.length">
            <div
              v-if="completedOnly"
              class="ex-state ex-state-empty ex-progress-empty"
              data-testid="directory-progress-empty"
            >
              <span class="ex-state-icon" aria-hidden="true">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
                  <path d="M4.5 5.5c2.6-.9 5.1-.7 7.5.8 2.4-1.5 4.9-1.7 7.5-.8v12c-2.6-.9-5.1-.7-7.5.8-2.4-1.5-4.9-1.7-7.5-.8v-12Z" stroke-linejoin="round" />
                  <path d="M9.5 12h5" stroke-linecap="round" />
                </svg>
              </span>
              <h3 class="ex-state-title">{{ directoryProgressGuidance.title }}</h3>
              <p class="ex-state-desc">{{ directoryProgressGuidance.desc }}</p>
              <div class="ex-state-actions">
                <button
                  v-if="directoryProgressGuidance.showClearFilter"
                  type="button"
                  class="ex-btn-primary"
                  @click="clearDirFilter"
                >
                  清除目录筛选
                </button>
                <button
                  v-if="directoryProgressGuidance.showReload"
                  type="button"
                  class="ex-btn-primary ex-progress-reload"
                  data-testid="directory-progress-reload"
                  @click="reloadProgressCatalog"
                >
                  重新载入目录
                </button>
                <button
                  v-if="directoryProgressGuidance.showExit"
                  type="button"
                  class="ex-progress-exit-tip"
                  :class="progressScopeReady && completedIds.length === 0 ? 'ex-btn-primary' : 'ex-btn-ghost'"
                  data-testid="directory-progress-exit"
                  @click="exitCompletedOnly"
                >
                  退出只看已完成
                </button>
              </div>
            </div>
            <div v-else class="ex-state ex-state-empty">
              <span class="ex-state-icon" aria-hidden="true">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
                  <path d="M4.5 5.5c2.6-.9 5.1-.7 7.5.8 2.4-1.5 4.9-1.7 7.5-.8v12c-2.6-.9-5.1-.7-7.5.8-2.4-1.5-4.9-1.7-7.5-.8v-12Z" stroke-linejoin="round" />
                  <path d="M9.5 12h5" stroke-linecap="round" />
                </svg>
              </span>
              <h3 class="ex-state-title">目录里没有匹配项</h3>
              <p class="ex-state-desc">没有找到与“{{ dirFilter.trim() }}”匹配的任务名或章节名。可以换个词，或直接在上方检索台词。</p>
              <div class="ex-state-actions">
                <button type="button" class="ex-btn-ghost" @click="clearDirFilter">清除目录筛选</button>
              </div>
            </div>
          </template>

          <template v-else>
            <ul class="ex-chapters">
              <li v-for="entry in visibleDirEntries" :key="entry.chapter.id" class="ex-chapter">
                <button
                  type="button"
                  class="ex-chapter-head"
                  :class="{ 'is-open': isChapterOpen(entry) }"
                  :aria-expanded="isChapterOpen(entry)"
                  :aria-controls="isChapterOpen(entry) ? `ex-dir-panel-${entry.chapter.id}` : undefined"
                  @click="toggleChapter(entry)"
                >
                  <span class="ex-chapter-lead">
                    <span class="ex-chapter-kind">{{ chapterKindLabel(entry.chapter.id) }}</span>
                    <span class="ex-chapter-title"><template v-for="(seg, index) in highlightSegments(entry.chapter.title, dirTerms)" :key="index"><mark v-if="seg.hit">{{ seg.text }}</mark><template v-else>{{ seg.text }}</template></template></span>
                  </span>
                  <span class="ex-chapter-side">
                    <span class="ex-chapter-count">{{ entry.chapter.quests.length }} 个任务</span>
                    <svg class="ex-chapter-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                      <path d="m9 6 6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
                    </svg>
                  </span>
                </button>
                <div
                  v-if="isChapterOpen(entry)"
                  :id="`ex-dir-panel-${entry.chapter.id}`"
                  class="ex-chapter-panel"
                >
                  <ul class="ex-quest-list">
                    <li
                      v-for="quest in visibleQuests(entry)"
                      :key="quest.id"
                      class="ex-quest-row"
                      :data-quest-id="quest.id"
                    >
                      <button type="button" class="ex-quest" @click="readQuest(quest)">
                        <span class="ex-quest-name"><template v-for="(seg, index) in highlightSegments(quest.name, dirTerms)" :key="index"><mark v-if="seg.hit">{{ seg.text }}</mark><template v-else>{{ seg.text }}</template></template></span>
                        <span class="ex-quest-id">#{{ quest.id }}</span>
                      </button>
                      <button
                        type="button"
                        class="ex-mark-btn ex-quest-mark"
                        :class="{ 'is-completed': questCompleted(quest.id) }"
                        data-testid="quest-mark"
                        :data-quest-id="quest.id"
                        :data-completed="questCompleted(quest.id) ? 'true' : 'false'"
                        :aria-pressed="questCompleted(quest.id)"
                        :aria-label="markLabel(quest.id, quest.name)"
                        :title="markTitle(quest.id, quest.name)"
                        :disabled="!canMarkQuests"
                        @click="toggleQuestCompleted(quest.id, quest.name)"
                      >
                        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                          <circle cx="12" cy="12" r="8" />
                          <path v-if="questCompleted(quest.id)" d="m8.4 12.2 2.4 2.4 4.8-5" stroke-linecap="round" stroke-linejoin="round" />
                        </svg>
                        <span class="ex-mark-text">{{ questCompleted(quest.id) ? '已完成' : '标记完成' }}</span>
                      </button>
                    </li>
                  </ul>
                  <button
                    v-if="canExpandQuests(entry)"
                    type="button"
                    class="ex-more-quests"
                    @click="toggleQuests(entry.chapter.id)"
                  >
                    {{ questsExpanded.has(entry.chapter.id) ? '收起任务' : `展开全部 ${entry.quests.length} 个任务` }}
                  </button>
                </div>
              </li>
            </ul>
            <div v-if="hasMoreDir" class="ex-dir-more">
              <button type="button" class="ex-ghost-btn" @click="showMoreDir">
                显示更多章节（还有 {{ dirEntries.length - dirVisibleCount }} 章）
              </button>
            </div>
          </template>
        </template>
      </section>
    </main>

    <CharacterBrowser
      v-if="characterBrowserOpen"
      :endpoint="CHARACTERS_ENDPOINT"
      :chapter="characterScopeChapter"
      :chapter-label="characterScopeLabel"
      :active-speaker="active.speaker"
      @close="closeCharacterBrowser"
      @select="filterByCharacter"
      @read="handleCharacterRead"
    />

    <ProgressManager
      v-if="progressManagerOpen"
      @close="closeProgressManager"
    />

    <footer class="ex-footer">
      <div class="ex-footer-inner">
        <p class="ex-footer-copy">
          <span v-if="dataVersion">数据版本 {{ dataVersion }}</span>
          <span v-if="dataVersion" class="ex-footer-dot" aria-hidden="true">·</span>
          <span>剧情文本版权归 SQUARE ENIX 所有</span>
        </p>
        <button type="button" class="ex-footer-link" @click="emit('compare')">语言 / 版本对照</button>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.ex {
  --ex-bg: #0b1016;
  --ex-panel: rgba(19, 26, 37, 0.86);
  --ex-panel-deep: rgba(13, 19, 28, 0.9);
  --ex-line: rgba(216, 184, 122, 0.28);
  --ex-line-soft: rgba(160, 178, 205, 0.14);
  --ex-gold: #d8b87a;
  --ex-gold-strong: #f1d6a0;
  --ex-gold-dim: #a68b5c;
  --ex-text: #ece6da;
  --ex-text-soft: #c3c9d2;
  --ex-text-dim: #8c96a6;
  --ex-accent: #8fb9d9;
  --ex-danger: #e7a08f;
  --ex-serif: 'Noto Serif SC', 'Source Han Serif SC', 'Songti SC', 'STSong', 'SimSun', serif;
  --ex-sans: 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans SC', system-ui,
    -apple-system, sans-serif;

  position: relative;
  isolation: isolate;
  min-height: 100vh;
  overflow-x: clip;
  background:
    radial-gradient(1100px 520px at 50% -160px, rgba(143, 185, 217, 0.11), transparent 68%),
    radial-gradient(820px 460px at 88% 4%, rgba(216, 184, 122, 0.07), transparent 72%),
    linear-gradient(180deg, #0a0f15 0%, #0c121a 52%, #090d13 100%);
  color: var(--ex-text);
  font-family: var(--ex-sans);
  font-size: 16px;
  line-height: 1.6;
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
  color-scheme: dark;
}

.ex::before {
  content: '';
  position: absolute;
  inset: 0;
  z-index: -1;
  pointer-events: none;
  background-image:
    radial-gradient(circle, rgba(236, 230, 218, 0.16) 0.7px, transparent 1.2px),
    radial-gradient(circle, rgba(216, 184, 122, 0.12) 0.6px, transparent 1.1px);
  background-size: 310px 290px, 430px 390px;
  background-position: 24px 40px, 180px 140px;
  opacity: 0.42;
  mask-image: linear-gradient(180deg, rgba(0, 0, 0, 0.9), rgba(0, 0, 0, 0.3) 42%, transparent 80%);
}

.ex *,
.ex *::before,
.ex *::after {
  box-sizing: border-box;
}

.ex :where(button, input, select) {
  font: inherit;
  color: inherit;
}

.ex button {
  -webkit-tap-highlight-color: transparent;
}

.ex button:focus-visible,
.ex input:focus-visible,
.ex select:focus-visible {
  outline: 2px solid var(--ex-gold-strong);
  outline-offset: 2px;
}

.ex mark {
  color: #ffe9b8;
  background: rgba(216, 184, 122, 0.2);
  box-shadow: inset 0 -2px 0 rgba(216, 184, 122, 0.55);
  border-radius: 3px;
  padding: 0 1px;
}

.ex input[type='search']::-webkit-search-decoration,
.ex input[type='search']::-webkit-search-cancel-button,
.ex input[type='search']::-webkit-search-results-button {
  -webkit-appearance: none;
  appearance: none;
}

.ex-sr {
  position: absolute !important;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

/* ---------- header ---------- */

.ex-header {
  padding: 14px 16px 0;
}

.ex-header-inner {
  max-width: 1080px;
  margin: 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.ex-brand {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  min-height: 44px;
  padding: 4px 2px;
  border: 0;
  background: none;
  cursor: pointer;
  text-align: left;
}

.ex-brand-mark {
  flex: 0 0 auto;
  width: 32px;
  height: 32px;
  display: grid;
  place-items: center;
  color: var(--ex-gold);
  border: 1px solid var(--ex-line);
  border-radius: 10px;
  background: linear-gradient(155deg, rgba(216, 184, 122, 0.18), rgba(216, 184, 122, 0.02));
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.06);
}

.ex-brand-mark svg {
  width: 18px;
  height: 18px;
}

.ex-brand-text {
  display: flex;
  flex-direction: column;
  line-height: 1.2;
  min-width: 0;
}

.ex-brand-name {
  font-family: var(--ex-serif);
  font-size: 17px;
  font-weight: 600;
  letter-spacing: 0.08em;
  color: var(--ex-text);
  white-space: nowrap;
}

.ex-brand-sub {
  margin-top: 2px;
  font-size: 9px;
  letter-spacing: 0.22em;
  color: var(--ex-text-dim);
  white-space: nowrap;
}

.ex-compare {
  flex: 0 0 auto;
  min-height: 44px;
  padding: 0 13px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--ex-line);
  border-radius: 999px;
  background: rgba(216, 184, 122, 0.06);
  color: var(--ex-gold-strong);
  font-size: 13px;
  letter-spacing: 0.03em;
  cursor: pointer;
  white-space: nowrap;
  transition: border-color 0.18s ease, background-color 0.18s ease;
}

.ex-compare svg {
  width: 15px;
  height: 15px;
  flex: 0 0 auto;
}

.ex-compare:hover {
  border-color: rgba(216, 184, 122, 0.55);
  background: rgba(216, 184, 122, 0.12);
}

.ex-compare-short {
  display: inline;
}

.ex-compare-long {
  display: none;
}

/* ---------- layout ---------- */

.ex-main {
  max-width: 1080px;
  margin: 0 auto;
  padding: 0 16px 8px;
}

.ex-hero,
.ex-results,
.ex-directory {
  scroll-margin-top: 16px;
}

.ex-hero {
  padding-top: clamp(28px, 7vw, 58px);
  text-align: center;
}

.ex-eyebrow {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  margin: 0 0 12px;
  color: var(--ex-gold-dim);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.34em;
  text-indent: 0.34em;
}

.ex-eyebrow::before,
.ex-eyebrow::after {
  content: '';
  width: 24px;
  height: 1px;
  background: linear-gradient(90deg, transparent, rgba(216, 184, 122, 0.55));
}

.ex-eyebrow::after {
  transform: scaleX(-1);
}

.ex-hero-title {
  margin: 0 0 14px;
  font-family: var(--ex-serif);
  font-size: clamp(27px, 6.4vw, 44px);
  font-weight: 600;
  line-height: 1.34;
  letter-spacing: 0.03em;
  color: #f5f0e5;
  text-wrap: balance;
}

.ex-hero-desc {
  max-width: 580px;
  margin: 0 auto 24px;
  color: var(--ex-text-soft);
  font-size: 14.5px;
  line-height: 1.9;
}

/* ---------- search ---------- */

.ex-search {
  max-width: 780px;
  margin: 0 auto;
  padding: 12px;
  text-align: left;
  border: 1px solid rgba(216, 184, 122, 0.24);
  border-radius: 18px;
  background: linear-gradient(180deg, rgba(23, 30, 42, 0.94), rgba(15, 21, 30, 0.94));
  box-shadow: 0 18px 48px rgba(0, 0, 0, 0.34), inset 0 1px 0 rgba(255, 255, 255, 0.035);
  backdrop-filter: blur(6px);
}

.ex-search-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 58px;
  padding: 6px 6px 6px 12px;
  border: 1px solid rgba(160, 178, 205, 0.16);
  border-radius: 13px;
  background: #0b1119;
  transition: border-color 0.18s ease, box-shadow 0.18s ease;
}

.ex-search-row:focus-within {
  border-color: rgba(216, 184, 122, 0.55);
  box-shadow: 0 0 0 3px rgba(216, 184, 122, 0.12);
}

.ex-search-icon {
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  color: var(--ex-gold-dim);
}

.ex-search-icon svg {
  width: 19px;
  height: 19px;
}

.ex-input {
  width: 100%;
  height: 44px;
  padding: 0 12px;
  border: 1px solid rgba(160, 178, 205, 0.16);
  border-radius: 10px;
  background: #0b1119;
  color: var(--ex-text);
  font-size: 16px;
  line-height: 1.4;
  transition: border-color 0.18s ease, box-shadow 0.18s ease;
}

.ex-input::placeholder {
  color: #7d8899;
  opacity: 1;
}

.ex-input:focus {
  outline: none;
}

.ex-input:focus-visible {
  border-color: rgba(216, 184, 122, 0.55);
  box-shadow: 0 0 0 3px rgba(216, 184, 122, 0.12);
}

.ex-q {
  flex: 1 1 auto;
  min-width: 0;
  height: 46px;
  padding: 0 4px;
  border: 0;
  background: transparent;
  font-size: 16px;
  box-shadow: none;
}

.ex-q:focus-visible {
  box-shadow: none;
}

.ex-submit {
  flex: 0 0 auto;
  min-width: 68px;
  height: 46px;
  padding: 0 18px;
  border: 0;
  border-radius: 10px;
  background: linear-gradient(180deg, #e7ca91, #c9a86a);
  /* 深色墨字压在最亮金色端也保持高对比度（不跟随界面主题变成浅字） */
  color: #171108;
  font-size: 15px;
  font-weight: 700;
  letter-spacing: 0.12em;
  cursor: pointer;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.35), 0 4px 14px rgba(201, 168, 106, 0.2);
  transition: filter 0.16s ease, transform 0.12s ease;
}

.ex-submit:hover {
  filter: brightness(1.05);
}

.ex-submit:active {
  transform: translateY(1px);
}

.ex-filters {
  display: grid;
  grid-template-columns: 1fr;
  gap: 10px;
  margin-top: 10px;
}

.ex-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.ex-field-label {
  padding-left: 2px;
  color: var(--ex-gold-dim);
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.14em;
}

.ex-field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 28px;
}

.ex-char-entry {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-height: 28px;
  padding: 0 8px;
  border: 1px solid rgba(216, 184, 122, 0.24);
  border-radius: 999px;
  background: rgba(216, 184, 122, 0.055);
  color: var(--ex-gold-strong);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.02em;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease;
}

.ex-char-entry svg {
  width: 13px;
  height: 13px;
  flex: 0 0 auto;
}

.ex-char-entry:hover {
  border-color: rgba(216, 184, 122, 0.55);
  background: rgba(216, 184, 122, 0.12);
}

.ex-select-wrap {
  position: relative;
  display: block;
}

.ex-select {
  appearance: none;
  -webkit-appearance: none;
  padding-right: 36px;
  cursor: pointer;
  text-overflow: ellipsis;
}

.ex-select option,
.ex-select optgroup {
  background: #111822;
  color: var(--ex-text);
}

.ex-select-chevron {
  position: absolute;
  top: 50%;
  right: 12px;
  width: 16px;
  height: 16px;
  transform: translateY(-50%);
  color: var(--ex-text-dim);
  pointer-events: none;
}

.ex-clear-form {
  justify-self: start;
  min-height: 44px;
  padding: 0 14px;
  border: 1px dashed rgba(216, 184, 122, 0.3);
  border-radius: 10px;
  background: transparent;
  color: var(--ex-text-soft);
  font-size: 13px;
  cursor: pointer;
  transition: border-color 0.18s ease, color 0.18s ease;
}

.ex-clear-form:hover {
  border-color: rgba(216, 184, 122, 0.55);
  color: var(--ex-gold-strong);
}

.ex-form-hint {
  margin: 9px 4px 1px;
  color: var(--ex-danger);
  font-size: 13px;
  line-height: 1.6;
}

/* ---------- completed-only progress bar & completion marks ---------- */

.ex-progress-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 10px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed rgba(160, 178, 205, 0.14);
}

.ex-progress-toggle {
  flex: 0 0 auto;
  min-height: 36px;
  padding: 0 11px 0 8px;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  border: 1px solid var(--ex-line-soft);
  border-radius: 999px;
  background: rgba(18, 25, 36, 0.7);
  color: var(--ex-text-soft);
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease, color 0.16s ease;
}

.ex-progress-toggle:hover {
  border-color: rgba(216, 184, 122, 0.42);
  color: var(--ex-gold-strong);
}

.ex-progress-toggle.is-on {
  border-color: rgba(216, 184, 122, 0.55);
  background: rgba(216, 184, 122, 0.14);
  color: var(--ex-gold-strong);
}

.ex-progress-switch {
  position: relative;
  flex: 0 0 auto;
  width: 28px;
  height: 16px;
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border: 1px solid rgba(160, 178, 205, 0.32);
  border-radius: 999px;
  background: rgba(8, 12, 18, 0.65);
  transition: border-color 0.16s ease, background-color 0.16s ease;
}

.ex-progress-dot {
  display: block;
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--ex-text-dim);
  transition: transform 0.16s ease, background-color 0.16s ease;
}

.ex-progress-toggle.is-on .ex-progress-switch {
  border-color: rgba(216, 184, 122, 0.6);
  background: rgba(216, 184, 122, 0.18);
}

.ex-progress-toggle.is-on .ex-progress-dot {
  transform: translateX(12px);
  background: var(--ex-gold-strong);
}

.ex-progress-meta {
  color: var(--ex-gold-strong);
  font-size: 12px;
  font-weight: 600;
  line-height: 1.6;
  white-space: nowrap;
}

.ex-progress-hint {
  color: var(--ex-text-dim);
  font-size: 11.5px;
  line-height: 1.6;
}

.ex-progress-exit {
  flex: 0 0 auto;
  min-height: 36px;
  margin-left: auto;
  padding: 0 11px;
  border: 1px solid rgba(216, 184, 122, 0.36);
  border-radius: 9px;
  background: rgba(216, 184, 122, 0.08);
  color: var(--ex-gold-strong);
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease;
}

.ex-progress-manager {
  flex: 0 0 auto;
  min-height: 36px;
  padding: 0 11px;
  border: 1px solid var(--ex-line-soft);
  border-radius: 9px;
  background: rgba(13, 19, 28, 0.62);
  color: var(--ex-text-soft);
  font-size: 12px;
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease, color 0.16s ease;
}

.ex-progress-manager:hover,
.ex-progress-manager:focus-visible {
  border-color: rgba(216, 184, 122, 0.65);
  background: rgba(216, 184, 122, 0.12);
  color: var(--ex-gold-strong);
}

.ex-progress-exit:hover {
  border-color: rgba(216, 184, 122, 0.65);
  background: rgba(216, 184, 122, 0.15);
}

.ex-scope-tag {
  display: inline-flex;
  align-items: center;
  margin-right: 6px;
  padding: 1px 7px;
  border: 1px solid rgba(216, 184, 122, 0.35);
  border-radius: 999px;
  background: rgba(216, 184, 122, 0.12);
  color: var(--ex-gold-strong);
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.03em;
  line-height: 1.7;
  vertical-align: 1px;
  white-space: nowrap;
}

.ex-mark-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-height: 34px;
  padding: 0 9px;
  border: 1px solid var(--ex-line-soft);
  border-radius: 9px;
  background: rgba(13, 19, 28, 0.62);
  color: var(--ex-text-soft);
  font-size: 11.5px;
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color 0.16s ease, color 0.16s ease, background-color 0.16s ease;
}

.ex-mark-btn svg {
  width: 14px;
  height: 14px;
  flex: 0 0 auto;
}

.ex-mark-btn:hover:not(:disabled) {
  border-color: rgba(216, 184, 122, 0.48);
  color: var(--ex-gold-strong);
  background: rgba(216, 184, 122, 0.08);
}

.ex-mark-btn.is-completed {
  border-color: rgba(216, 184, 122, 0.48);
  background: rgba(216, 184, 122, 0.13);
  color: var(--ex-gold-strong);
}

.ex-mark-btn:disabled {
  opacity: 0.42;
  cursor: default;
}

.ex-hit-mark {
  flex: 0 0 auto;
  margin-left: auto;
  align-self: center;
}

/* ---------- continue reading ---------- */

.ex-continue {
  position: relative;
  max-width: 780px;
  margin: 18px auto 0;
  padding: 13px 14px 13px 17px;
  display: flex;
  align-items: center;
  gap: 12px;
  overflow: hidden;
  border: 1px solid rgba(216, 184, 122, 0.25);
  border-radius: 14px;
  background: linear-gradient(100deg, rgba(216, 184, 122, 0.11), rgba(19, 26, 37, 0.9) 55%);
  text-align: left;
}

.ex-continue::before {
  content: '';
  position: absolute;
  left: 0;
  top: 12px;
  bottom: 12px;
  width: 2px;
  border-radius: 2px;
  background: linear-gradient(180deg, var(--ex-gold-strong), rgba(216, 184, 122, 0.15));
}

.ex-continue-icon {
  flex: 0 0 auto;
  width: 38px;
  height: 38px;
  display: grid;
  place-items: center;
  border: 1px solid rgba(216, 184, 122, 0.25);
  border-radius: 50%;
  color: var(--ex-gold);
  background: rgba(216, 184, 122, 0.07);
}

.ex-continue-icon svg {
  width: 19px;
  height: 19px;
}

.ex-continue-body {
  flex: 1 1 auto;
  min-width: 0;
}

.ex-continue-eyebrow {
  margin: 0 0 2px;
  color: var(--ex-gold-dim);
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.2em;
}

.ex-continue-title {
  margin: 0;
  font-family: var(--ex-serif);
  font-size: 16.5px;
  font-weight: 600;
  letter-spacing: 0.02em;
  color: #f3eee4;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ex-continue-meta {
  margin: 3px 0 0;
  color: var(--ex-text-dim);
  font-size: 11.5px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.ex-continue-note {
  margin: 4px 0 0;
  color: #cfb98f;
  font-size: 11.5px;
  line-height: 1.6;
}

.ex-continue-btn {
  flex: 0 0 auto;
  min-height: 44px;
  padding: 0 14px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid rgba(216, 184, 122, 0.45);
  border-radius: 10px;
  background: rgba(216, 184, 122, 0.13);
  color: var(--ex-gold-strong);
  font-size: 13.5px;
  font-weight: 600;
  letter-spacing: 0.03em;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.18s ease, border-color 0.18s ease;
}

.ex-continue-btn svg {
  width: 15px;
  height: 15px;
}

.ex-continue-btn:hover:not(:disabled) {
  background: rgba(216, 184, 122, 0.22);
  border-color: rgba(216, 184, 122, 0.7);
}

.ex-continue-btn:disabled {
  opacity: 0.55;
  cursor: default;
}

/* ---------- shared section header / buttons ---------- */

.ex-section-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}

.ex-section-title {
  margin: 0;
  font-family: var(--ex-serif);
  font-size: 20px;
  font-weight: 600;
  letter-spacing: 0.05em;
  color: #f3eee4;
}

.ex-section-sub {
  margin: 4px 0 0;
  color: var(--ex-text-dim);
  font-size: 12.5px;
  line-height: 1.6;
}

.ex-text-btn {
  min-height: 44px;
  padding: 0 8px;
  border: 0;
  background: none;
  color: var(--ex-gold-dim);
  font-size: 12.5px;
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 4px;
  text-decoration-color: rgba(216, 184, 122, 0.35);
}

.ex-text-btn:hover {
  color: var(--ex-gold-strong);
}

.ex-btn-primary {
  min-height: 44px;
  padding: 0 18px;
  border: 0;
  border-radius: 10px;
  background: linear-gradient(180deg, #e7ca91, #c9a86a);
  color: #1b1409;
  font-size: 14px;
  font-weight: 700;
  letter-spacing: 0.04em;
  cursor: pointer;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.32);
}

.ex-btn-primary:hover {
  filter: brightness(1.05);
}

.ex-btn-ghost,
.ex-ghost-btn {
  min-height: 44px;
  padding: 0 16px;
  border: 1px solid var(--ex-line-soft);
  border-radius: 10px;
  background: rgba(20, 28, 40, 0.6);
  color: var(--ex-text-soft);
  font-size: 13.5px;
  cursor: pointer;
  transition: border-color 0.18s ease, color 0.18s ease, background-color 0.18s ease;
}

.ex-btn-ghost:hover,
.ex-ghost-btn:hover {
  border-color: rgba(216, 184, 122, 0.45);
  color: var(--ex-gold-strong);
  background: rgba(216, 184, 122, 0.07);
}

/* ---------- results ---------- */

.ex-results {
  max-width: 840px;
  margin: 40px auto 0;
}

.ex-notice {
  margin-bottom: 12px;
  padding: 10px 12px;
  border: 1px solid rgba(230, 192, 123, 0.28);
  border-radius: 10px;
  background: rgba(230, 192, 123, 0.07);
  color: #dcc79b;
  font-size: 12.5px;
  line-height: 1.75;
}

.ex-hits {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ex-hit {
  padding: 15px 16px 12px;
  border: 1px solid rgba(160, 178, 205, 0.13);
  border-radius: 15px;
  background: linear-gradient(180deg, rgba(21, 28, 39, 0.86), rgba(15, 21, 30, 0.86));
  box-shadow: 0 10px 26px rgba(0, 0, 0, 0.16);
  transition: border-color 0.18s ease, background-color 0.18s ease, transform 0.18s ease;
}

.ex-hit:hover {
  border-color: rgba(216, 184, 122, 0.3);
}

.ex-hit-top {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 7px;
}

.ex-kind {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  padding: 1px 8px;
  border: 1px solid rgba(160, 178, 205, 0.25);
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.1em;
  line-height: 1.6;
  color: var(--ex-text-soft);
  background: rgba(160, 178, 205, 0.07);
}

.ex-kind.is-line {
  color: #a7d3df;
  border-color: rgba(143, 185, 217, 0.35);
  background: rgba(143, 185, 217, 0.08);
}

.ex-kind.is-journal {
  color: #e4c991;
  border-color: rgba(216, 184, 122, 0.35);
  background: rgba(216, 184, 122, 0.08);
}

.ex-kind.is-todo {
  color: #a9d7ad;
  border-color: rgba(143, 214, 143, 0.3);
  background: rgba(143, 214, 143, 0.07);
}

.ex-kind.is-choice {
  color: #e6c78f;
  border-color: rgba(230, 192, 123, 0.35);
  background: rgba(230, 192, 123, 0.08);
}

.ex-kind.is-cutscene {
  color: #b5c7eb;
  border-color: rgba(143, 170, 225, 0.32);
  background: rgba(143, 170, 225, 0.08);
}

.ex-kind.is-quest {
  color: #d9c9a8;
  border-color: rgba(201, 168, 106, 0.28);
  background: rgba(201, 168, 106, 0.06);
}

.ex-kind.is-cg {
  color: #e5b7ce;
  border-color: rgba(240, 163, 200, 0.3);
  background: rgba(240, 163, 200, 0.07);
}

.ex-hit-speaker {
  color: var(--ex-gold-strong);
  font-size: 14.5px;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.ex-hit-speaker.is-narrator {
  color: var(--ex-text-dim);
  font-weight: 500;
  font-style: italic;
}

.ex-hit-speaker-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-height: 32px;
  margin: -4px 0 -4px -6px;
  padding: 0 7px 0 6px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--ex-gold-strong);
  font-size: 14.5px;
  font-weight: 600;
  letter-spacing: 0.02em;
  line-height: 1.2;
  text-align: left;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease, color 0.16s ease;
}

.ex-hit-speaker-btn svg {
  width: 13px;
  height: 13px;
  flex: 0 0 auto;
  color: var(--ex-gold-dim);
  transition: color 0.16s ease;
}

.ex-hit-speaker-btn:hover {
  border-color: rgba(216, 184, 122, 0.34);
  background: rgba(216, 184, 122, 0.09);
}

.ex-hit-speaker-btn:hover svg,
.ex-hit-speaker-btn.is-active svg {
  color: var(--ex-gold-strong);
}

.ex-hit-speaker-btn.is-active {
  border-color: rgba(216, 184, 122, 0.46);
  background: rgba(216, 184, 122, 0.14);
  color: var(--ex-gold-strong);
}

.ex-hit-text {
  margin: 0 0 12px;
  color: #ebe5d9;
  font-size: 16.5px;
  line-height: 1.95;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.ex-hit-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding-top: 10px;
  border-top: 1px dashed rgba(160, 178, 205, 0.12);
}

.ex-hit-source {
  flex: 1 1 200px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.ex-hit-quest {
  color: #d2d6dc;
  font-size: 12.5px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.ex-hit-chapter {
  color: var(--ex-text-dim);
  font-size: 11.5px;
  line-height: 1.6;
}

.ex-read-btn {
  flex: 0 0 auto;
  min-height: 44px;
  padding: 0 12px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid rgba(216, 184, 122, 0.35);
  border-radius: 10px;
  background: rgba(216, 184, 122, 0.08);
  color: var(--ex-gold-strong);
  font-size: 13.5px;
  font-weight: 600;
  letter-spacing: 0.02em;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.18s ease, border-color 0.18s ease;
}

.ex-read-btn svg {
  width: 15px;
  height: 15px;
}

.ex-read-btn:hover {
  background: rgba(216, 184, 122, 0.18);
  border-color: rgba(216, 184, 122, 0.65);
}

.ex-pagination {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  margin-top: 18px;
}

.ex-page-btn {
  min-height: 44px;
  padding: 0 13px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 1px solid var(--ex-line-soft);
  border-radius: 10px;
  background: rgba(20, 28, 40, 0.7);
  color: var(--ex-text-soft);
  font-size: 13px;
  cursor: pointer;
  transition: border-color 0.18s ease, color 0.18s ease, background-color 0.18s ease;
}

.ex-page-btn svg {
  width: 15px;
  height: 15px;
}

.ex-page-btn:hover:not(:disabled) {
  border-color: rgba(216, 184, 122, 0.45);
  color: var(--ex-gold-strong);
  background: rgba(216, 184, 122, 0.07);
}

.ex-page-btn:disabled {
  opacity: 0.38;
  cursor: default;
}

.ex-page-info {
  min-width: 96px;
  text-align: center;
  color: var(--ex-text-dim);
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
}

/* ---------- states / skeleton ---------- */

.ex-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: 30px 18px;
  border: 1px solid rgba(160, 178, 205, 0.13);
  border-radius: 15px;
  background: rgba(16, 22, 31, 0.58);
}

.ex-state-error {
  border-color: rgba(231, 160, 143, 0.24);
}

.ex-state-icon {
  width: 44px;
  height: 44px;
  display: grid;
  place-items: center;
  margin-bottom: 10px;
  border: 1px solid rgba(216, 184, 122, 0.24);
  border-radius: 50%;
  color: var(--ex-gold);
  background: rgba(216, 184, 122, 0.06);
}

.ex-state-error .ex-state-icon {
  color: var(--ex-danger);
  border-color: rgba(231, 160, 143, 0.28);
  background: rgba(231, 160, 143, 0.06);
}

.ex-state-icon svg {
  width: 21px;
  height: 21px;
}

.ex-state-title {
  margin: 0 0 6px;
  font-family: var(--ex-serif);
  font-size: 16.5px;
  font-weight: 600;
  letter-spacing: 0.03em;
  color: #f1ece2;
}

.ex-state-desc {
  max-width: 440px;
  margin: 0;
  color: var(--ex-text-dim);
  font-size: 13px;
  line-height: 1.8;
}

.ex-state-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 14px;
}

.ex-skeleton-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ex-skeleton-card {
  min-height: 116px;
  padding: 18px 16px;
  display: flex;
  flex-direction: column;
  gap: 11px;
  border: 1px solid rgba(160, 178, 205, 0.08);
  border-radius: 15px;
  background: rgba(17, 24, 34, 0.6);
}

.ex-skeleton-line,
.ex-dir-skeleton-row {
  display: block;
  height: 13px;
  border-radius: 6px;
  background: linear-gradient(
    90deg,
    rgba(160, 178, 205, 0.06) 25%,
    rgba(160, 178, 205, 0.12) 37%,
    rgba(160, 178, 205, 0.06) 63%
  );
  background-size: 400% 100%;
  animation: ex-shimmer 1.6s ease infinite;
}

.ex-skeleton-line.is-short {
  width: 26%;
  height: 11px;
}

.ex-skeleton-line.is-mid {
  width: 72%;
}

@keyframes ex-shimmer {
  0% {
    background-position: 100% 50%;
  }
  100% {
    background-position: 0 50%;
  }
}

/* ---------- directory ---------- */

.ex-directory {
  margin-top: 46px;
  padding-top: 26px;
  border-top: 1px solid rgba(160, 178, 205, 0.1);
}

.ex-dir-tools {
  display: flex;
  flex-direction: column;
  gap: 9px;
  margin-bottom: 14px;
}

.ex-dir-filter {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  max-width: 460px;
  height: 46px;
  padding: 0 8px 0 11px;
  border: 1px solid rgba(160, 178, 205, 0.16);
  border-radius: 11px;
  background: #0b1119;
  transition: border-color 0.18s ease, box-shadow 0.18s ease;
}

.ex-dir-filter:focus-within {
  border-color: rgba(216, 184, 122, 0.5);
  box-shadow: 0 0 0 3px rgba(216, 184, 122, 0.1);
}

.ex-dir-filter-icon {
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  color: var(--ex-gold-dim);
}

.ex-dir-filter-icon svg {
  width: 17px;
  height: 17px;
}

.ex-dir-filter input {
  flex: 1 1 auto;
  min-width: 0;
  height: 42px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--ex-text);
  font-size: 16px;
  outline: none;
}

.ex-dir-filter input::placeholder {
  color: #7d8899;
  opacity: 1;
}

.ex-dir-filter input:focus-visible {
  outline: none;
}

.ex-icon-btn {
  flex: 0 0 auto;
  width: 36px;
  height: 36px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--ex-text-dim);
  cursor: pointer;
}

.ex-icon-btn svg {
  width: 16px;
  height: 16px;
}

.ex-icon-btn:hover {
  color: var(--ex-gold-strong);
  background: rgba(216, 184, 122, 0.08);
}

.ex-dir-match {
  margin: 0;
  color: var(--ex-gold-dim);
  font-size: 12px;
  line-height: 1.6;
}

.ex-dir-skeleton {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ex-dir-skeleton-row {
  height: 52px;
  border: 1px solid rgba(160, 178, 205, 0.08);
  border-radius: 13px;
}

.ex-chapters {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ex-chapter {
  overflow: hidden;
  border: 1px solid rgba(160, 178, 205, 0.11);
  border-radius: 13px;
  background: linear-gradient(180deg, rgba(19, 26, 37, 0.72), rgba(14, 20, 29, 0.72));
}

.ex-chapter-head {
  width: 100%;
  min-height: 52px;
  padding: 10px 14px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  border: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.16s ease;
}

.ex-chapter-head:hover {
  background: rgba(216, 184, 122, 0.05);
}

.ex-chapter-lead {
  flex: 1 1 auto;
  min-width: 0;
  display: inline-flex;
  align-items: baseline;
  gap: 9px;
  flex-wrap: wrap;
}

.ex-chapter-kind {
  flex: 0 0 auto;
  padding: 1px 6px;
  border: 1px solid rgba(216, 184, 122, 0.22);
  border-radius: 6px;
  color: var(--ex-gold-dim);
  font-size: 10.5px;
  letter-spacing: 0.08em;
  line-height: 1.7;
  white-space: nowrap;
}

.ex-chapter-title {
  font-family: var(--ex-serif);
  font-size: 15.5px;
  font-weight: 600;
  letter-spacing: 0.02em;
  color: #ece7dc;
  overflow-wrap: anywhere;
}

.ex-chapter-side {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  color: var(--ex-text-dim);
  font-size: 11.5px;
  white-space: nowrap;
}

.ex-chapter-chevron {
  width: 16px;
  height: 16px;
  transition: transform 0.18s ease;
}

.ex-chapter-head.is-open .ex-chapter-chevron {
  transform: rotate(90deg);
}

.ex-chapter-panel {
  padding: 2px 10px 12px;
  border-top: 1px solid rgba(160, 178, 205, 0.08);
}

.ex-quest-list {
  list-style: none;
  margin: 0;
  padding: 6px 0 0;
  display: grid;
  grid-template-columns: 1fr;
  gap: 2px;
}

.ex-quest-row {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.ex-quest-row .ex-quest {
  flex: 1 1 auto;
  width: auto;
  min-width: 0;
}

.ex-quest-mark {
  flex: 0 0 auto;
}

.ex-quest {
  width: 100%;
  min-height: 44px;
  padding: 6px 10px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  border: 0;
  border-radius: 8px;
  background: none;
  color: #d8d5ce;
  font-size: 14px;
  line-height: 1.6;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.16s ease, color 0.16s ease;
}

.ex-quest:hover {
  background: rgba(216, 184, 122, 0.07);
  color: #f3eee4;
}

.ex-quest-name {
  min-width: 0;
  overflow-wrap: anywhere;
}

.ex-quest-id {
  flex: 0 0 auto;
  color: var(--ex-text-dim);
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
}

.ex-more-quests {
  min-height: 40px;
  margin: 6px 4px 0;
  padding: 6px 8px;
  border: 0;
  border-radius: 8px;
  background: none;
  color: var(--ex-gold);
  font-size: 12.5px;
  cursor: pointer;
}

.ex-more-quests:hover {
  text-decoration: underline;
  text-underline-offset: 3px;
}

.ex-dir-more {
  margin-top: 14px;
  text-align: center;
}

/* ---------- footer ---------- */

.ex-footer {
  max-width: 1080px;
  margin: 44px auto 0;
  padding: 18px 16px 36px;
  border-top: 1px solid rgba(160, 178, 205, 0.08);
}

.ex-footer-inner {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  text-align: center;
}

.ex-footer-copy {
  margin: 0;
  color: var(--ex-text-dim);
  font-size: 11.5px;
  line-height: 1.9;
}

.ex-footer-dot {
  margin: 0 6px;
  opacity: 0.6;
}

.ex-footer-link {
  min-height: 44px;
  padding: 0 10px;
  border: 0;
  background: none;
  color: var(--ex-gold-dim);
  font-size: 11.5px;
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 3px;
  text-decoration-color: rgba(216, 184, 122, 0.3);
}

.ex-footer-link:hover {
  color: var(--ex-gold-strong);
}

/* ---------- responsive ---------- */

@media (min-width: 560px) {
  .ex-compare-long {
    display: inline;
  }

  .ex-compare-short {
    display: none;
  }
}

@media (min-width: 640px) {
  .ex-header {
    padding: 18px 24px 0;
  }

  .ex-main {
    padding: 0 24px 8px;
  }

  .ex-search {
    padding: 14px;
  }

  .ex-search-row {
    padding-left: 14px;
  }

  .ex-filters {
    grid-template-columns: 1fr 1fr auto;
    align-items: end;
    gap: 10px;
  }

  .ex-continue {
    padding: 14px 16px 14px 19px;
  }

  .ex-hit {
    padding: 17px 19px 13px;
  }
}

@media (min-width: 720px) {
  .ex-dir-tools {
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
  }

  .ex-quest-list {
    grid-template-columns: 1fr 1fr;
    column-gap: 12px;
  }

  .ex-footer {
    padding: 18px 24px 34px;
  }

  .ex-footer-inner {
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
    text-align: left;
  }
}

@media (max-width: 420px) {
  .ex-brand-name {
    font-size: 15.5px;
    letter-spacing: 0.05em;
  }

  .ex-brand-sub {
    letter-spacing: 0.16em;
    font-size: 8.5px;
  }

  .ex-brand-mark {
    width: 30px;
    height: 30px;
  }

  .ex-compare {
    padding: 0 11px;
  }

  .ex-hero-desc {
    font-size: 13.5px;
  }

  .ex-search-row {
    gap: 6px;
    padding-left: 10px;
  }

  .ex-submit {
    min-width: 58px;
    padding: 0 13px;
    letter-spacing: 0.06em;
  }

  .ex-continue {
    gap: 10px;
    padding-left: 13px;
  }

  .ex-continue-icon {
    display: none;
  }

  .ex-continue-btn {
    padding: 0 11px;
  }

  .ex-hit-text {
    font-size: 16px;
  }

  .ex-hit-foot {
    align-items: stretch;
  }

  .ex-read-btn {
    justify-content: center;
  }
}

@media (max-width: 639px) {
  .ex-field-head {
    min-height: 36px;
  }

  .ex-char-entry {
    min-height: 36px;
    padding: 0 10px;
    font-size: 12px;
  }

  .ex-hit-speaker-btn {
    min-height: 40px;
    margin: -6px 0 -6px -8px;
    padding: 0 8px;
  }

  .ex-progress-toggle,
  .ex-progress-manager,
  .ex-progress-exit {
    min-height: 44px;
  }

  .ex-mark-btn {
    min-height: 44px;
  }

  .ex-hit-mark {
    padding: 0 10px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .ex *,
  .ex *::before,
  .ex *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
    scroll-behavior: auto !important;
  }
}
</style>
