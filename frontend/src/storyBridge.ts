/**
 * storyBridge.ts
 *
 * 搜索页与「剧情阅读器」之间的桥接层：
 *  - 按统一静态包契约，相对 import.meta.env.BASE_URL 加载 manifest / catalog；
 *  - 把搜索结果的 path 规范化后，与目录里唯一的 sheet 精确匹配（绝不按行号/名称猜测）；
 *  - 解析/生成 `#story/<qid>[/<beat>[/<release>]]` hash；
 *  - 缺包、网络错误或数据不合法时安静降级（返回 null），不影响搜索旧功能。
 */
import { shallowReactive } from 'vue'
import type { InjectionKey } from 'vue'

export interface StoryManifest {
  schema: 1
  release: string
  version: string
}

export interface StoryBeat {
  kind: number
  speaker: string
  text: string
}

export interface StoryQuestData {
  id: number
  name: string
  beats: StoryBeat[]
}

export interface StoryCatalogQuest {
  id: number
  name: string
  sheet: string
}

export interface StoryCatalogChapter {
  id: number
  title: string
  quests: StoryCatalogQuest[]
}

export interface StoryCatalog {
  chapters: StoryCatalogChapter[]
}

export interface StoryHashTarget {
  questId: number
  beat?: number
  /** 仅当 hash 第三段为安全格式（[A-Za-z0-9_-]+）时才有值 */
  linkRelease?: string
}

export interface StoryOpenRequest {
  questId: number
  beat?: number
  targetText?: string
  linkRelease?: string
}

export type StoryOpenFn = (request: StoryOpenRequest) => void

/** 父组件（App.vue）提供的打开剧情方法 */
export const STORY_OPEN_KEY: InjectionKey<StoryOpenFn> = Symbol('ffxiv-story-open')

export interface StoryMatch {
  questId: number
  questName: string
  chapterId: number
  chapterTitle: string
}

export type StoryCatalogStatus = 'idle' | 'loading' | 'ready' | 'unavailable'

export interface StoryStoreState {
  status: StoryCatalogStatus
  manifest: StoryManifest | null
  catalog: StoryCatalog | null
  /** 最近一次失败原因（仅用于调试/界面文案，不会抛到控制台） */
  error: string
  /** 每次目录加载/重置后递增，供模板/计算属性追踪 */
  revision: number
}

/**
 * 全局唯一的剧情目录状态。用 shallowReactive 避免深度代理整份 5k+ 任务目录；
 * 读取 status/revision 即可在目录就绪后驱动搜索结果里的「读剧情」按钮刷新。
 */
export const storyStore = shallowReactive<StoryStoreState>({
  status: 'idle',
  manifest: null,
  catalog: null,
  error: '',
  revision: 0,
})

/** 契约：release 仅允许 [A-Za-z0-9_-]+ */
export const STORY_RELEASE_RE = /^[A-Za-z0-9_-]+$/

const STORY_HASH_RE = /^#\/?story\/([^/]+)(?:\/([^/]+))?(?:\/([^/]+))?$/

function parseSafeInteger(value: string, min: number): number | null {
  if (!/^\d+$/.test(value)) return null
  const parsed = Number(value)
  if (!Number.isSafeInteger(parsed) || parsed < min) return null
  return parsed
}

/**
 * 解析剧情 hash：
 *  - `#story/<qid>`                         -> { questId }
 *  - `#story/<qid>/<beat>`                  -> { questId, beat }
 *  - `#story/<qid>/<beat>/<release>`        -> { questId, beat, linkRelease? }
 *  - 兼容 vue-router popstate 可能规范出的 `#/story/...` 别名；
 *  - beat 为 0 基；qid 必须为正整数；beat 必须为非负整数；
 *  - release 第三段不合法时仅丢弃 linkRelease（beat 仍按「无 release」定位，由 reader 给出无法定位提示），
 *    绝不把不安全字符串传给 reader。
 */
export function parseStoryHash(hash: string): StoryHashTarget | null {
  if (typeof hash !== 'string') return null
  const match = STORY_HASH_RE.exec(hash)
  if (!match) return null
  const questId = parseSafeInteger(match[1], 1)
  if (questId === null) return null
  const target: StoryHashTarget = { questId }
  if (match[2] !== undefined) {
    const beat = parseSafeInteger(match[2], 0)
    if (beat === null) return null
    target.beat = beat
    if (match[3] !== undefined && STORY_RELEASE_RE.test(match[3])) {
      target.linkRelease = match[3]
    }
  } else if (match[3] !== undefined) {
    // 不会进入这里（正则第三段依赖第二段），保留防御
    return null
  }
  return target
}

/**
 * 生成剧情 hash。
 * 分享约定：定位到某行 `#story/<qid>/<beat>/<release>`；无定位行 `#story/<qid>`。
 * linkRelease 只在同时存在 beat 且为安全格式时附加。参数非法返回 null（调用方自行决定）。
 */
export function formatStoryHash(target: {
  questId: number
  beat?: number
  linkRelease?: string
}): string | null {
  const questId = Number(target?.questId)
  if (!Number.isSafeInteger(questId) || questId <= 0) return null
  let hash = `#story/${questId}`
  if (target.beat !== undefined) {
    const beat = Number(target.beat)
    if (!Number.isSafeInteger(beat) || beat < 0) return null
    hash += `/${beat}`
    if (
      typeof target.linkRelease === 'string' &&
      STORY_RELEASE_RE.test(target.linkRelease)
    ) {
      hash += `/${target.linkRelease}`
    }
  }
  return hash
}

/** 把相对路径解析到 import.meta.env.BASE_URL 之下（自动补斜杠） */
export function storyAssetUrl(relativePath: string): string {
  const base = import.meta.env.BASE_URL || '/'
  const prefix = base.endsWith('/') ? base : `${base}/`
  return `${prefix}${String(relativePath).replace(/^\/+/, '')}`
}

export function storyManifestUrl(): string {
  return storyAssetUrl('story/manifest.json')
}

export function storyCatalogUrl(release: string): string {
  return storyAssetUrl(`story/${release}/catalog.json`)
}

export function storyQuestUrl(release: string, questId: number): string {
  return storyAssetUrl(storyQuestRelativePath(release, questId))
}

const STORY_ID_RE = /^\d+$/

/**
 * 规范化 sheet / 搜索结果的 path。
 * 实测约定：保留大小写；统一斜杠；去掉开头的 `./`；去掉尾部 `.csv`。
 * 仅做这些确定性变换，不做小写、去语言前缀、后缀包含等模糊匹配，避免错配。
 */
export function normalizeStoryPath(value: unknown): string {
  if (typeof value !== 'string') return ''
  let path = value.trim().replace(/\\/g, '/')
  if (!path) return ''
  while (path.startsWith('./')) path = path.slice(2)
  path = path.replace(/\.csv$/i, '')
  return path
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function validateManifest(value: unknown): StoryManifest | null {
  if (!isRecord(value)) return null
  if (value.schema !== 1) return null
  const release = typeof value.release === 'string' ? value.release.trim() : ''
  if (!STORY_RELEASE_RE.test(release)) return null
  const version = typeof value.version === 'string' ? value.version.trim() : ''
  if (!version) return null
  return { schema: 1, release, version }
}

function validateCatalog(value: unknown): StoryCatalog | null {
  if (!isRecord(value) || !Array.isArray(value.chapters)) return null
  const chapters: StoryCatalogChapter[] = []
  for (const rawChapter of value.chapters) {
    if (!isRecord(rawChapter)) continue
    const chapterId = Number(rawChapter.id)
    if (!Number.isFinite(chapterId)) continue
    const chapter: StoryCatalogChapter = {
      id: chapterId,
      title: typeof rawChapter.title === 'string' ? rawChapter.title : '',
      quests: [],
    }
    if (Array.isArray(rawChapter.quests)) {
      for (const rawQuest of rawChapter.quests) {
        if (!isRecord(rawQuest)) continue
        const questId = Number(rawQuest.id)
        if (!Number.isSafeInteger(questId) || questId <= 0) continue
        if (typeof rawQuest.sheet !== 'string') continue
        if (typeof rawQuest.name !== 'string') continue
        chapter.quests.push({
          id: questId,
          name: rawQuest.name,
          sheet: rawQuest.sheet,
        })
      }
    }
    chapters.push(chapter)
  }
  return { chapters }
}

let sheetLookup: Map<string, StoryMatch[]> | null = null
let catalogPromise: Promise<StoryStoreState | null> | null = null
let catalogGeneration = 0

function buildSheetLookup(catalog: StoryCatalog): Map<string, StoryMatch[]> {
  const lookup = new Map<string, StoryMatch[]>()
  for (const chapter of catalog.chapters) {
    for (const quest of chapter.quests) {
      const key = normalizeStoryPath(quest.sheet)
      if (!key) continue
      let matches = lookup.get(key)
      if (!matches) {
        matches = []
        lookup.set(key, matches)
      }
      // 同一任务重复列出视为同一候选；不同任务共用同一 sheet 则保留歧义（不可读）
      if (!matches.some((item) => item.questId === quest.id)) {
        matches.push({
          questId: quest.id,
          questName: quest.name,
          chapterId: chapter.id,
          chapterTitle: chapter.title,
        })
      }
    }
  }
  return lookup
}

async function fetchJson(url: string): Promise<unknown> {
  const response = await fetch(url, {
    cache: 'no-store',
    headers: { Accept: 'application/json' },
  })
  if (!response.ok) throw new Error(`HTTP ${response.status}`)
  return await response.json()
}

function resetCatalogState(): void {
  storyStore.status = 'idle'
  storyStore.manifest = null
  storyStore.catalog = null
  storyStore.error = ''
  sheetLookup = null
  storyStore.revision += 1
}

/**
 * 按需加载 manifest + catalog。
 *  - 已就绪：直接复用；加载中：复用同一 Promise；已判定不可用：静默返回 null；
 *  - force=true 用于用户在「剧情目录」中显式重试（会取消旧请求并重新加载）；
 *  - 任何失败都被吞掉并转为 unavailable，不抛异常、不打印错误，搜索旧功能不受影响。
 */
export function ensureStoryCatalog(options: { force?: boolean } = {}): Promise<StoryStoreState | null> {
  if (options.force) {
    catalogGeneration += 1
    catalogPromise = null
    resetCatalogState()
  }
  if (storyStore.status === 'ready') return Promise.resolve(storyStore)
  if (storyStore.status === 'unavailable') return Promise.resolve(null)
  if (catalogPromise) return catalogPromise

  const generation = ++catalogGeneration
  storyStore.status = 'loading'
  storyStore.error = ''

  const load = (async (): Promise<StoryStoreState | null> => {
    try {
      const manifestRaw = await fetchJson(storyManifestUrl())
      const manifest = validateManifest(manifestRaw)
      if (!manifest) throw new Error('invalid manifest')
      const catalogRaw = await fetchJson(storyCatalogUrl(manifest.release))
      const catalog = validateCatalog(catalogRaw)
      if (!catalog) throw new Error('invalid catalog')
      if (generation !== catalogGeneration) return null
      storyStore.manifest = manifest
      storyStore.catalog = catalog
      storyStore.error = ''
      storyStore.status = 'ready'
      sheetLookup = buildSheetLookup(catalog)
      storyStore.revision += 1
      return storyStore
    } catch (error) {
      if (generation !== catalogGeneration) return null
      storyStore.status = 'unavailable'
      storyStore.error = error instanceof Error ? error.message : 'unavailable'
      storyStore.manifest = null
      storyStore.catalog = null
      sheetLookup = null
      storyStore.revision += 1
      return null
    } finally {
      // force/新加载会递增 generation；只有仍属于本次加载时才清理 in-flight 引用
      if (generation === catalogGeneration) catalogPromise = null
    }
  })()

  catalogPromise = load
  return load
}

export function retryStoryCatalog(): Promise<StoryStoreState | null> {
  return ensureStoryCatalog({ force: true })
}

/**
 * 用搜索结果的 path 精确匹配剧情目录中的唯一 sheet。
 * 读取 store 的响应式字段，目录就绪后模板/计算属性会自动刷新。
 * 找不到、路径为空、sheet 歧义或目录未就绪都返回 null（宁可不显示入口，也不错配）。
 */
export function matchStoryByPath(path: unknown): StoryMatch | null {
  // 追踪目录状态，避免在纯函数式查找中丢失响应性
  void storyStore.revision
  if (storyStore.status !== 'ready' || !sheetLookup) return null
  const key = normalizeStoryPath(path)
  if (!key) return null
  const matches = sheetLookup.get(key)
  if (!matches || matches.length !== 1) return null
  return matches[0]
}

/** 从已加载目录里按任务 id 查任务（供目录/兜底使用） */
export function findStoryQuestById(questId: number): StoryCatalogQuest | null {
  void storyStore.revision
  if (storyStore.status !== 'ready' || !storyStore.catalog) return null
  for (const chapter of storyStore.catalog.chapters) {
    for (const quest of chapter.quests) {
      if (quest.id === questId) return quest
    }
  }
  return null
}

/**
 * 仅用于类型校验的辅助：确认契约里的 quest id 是目录/链接可用的安全正整数。
 */
export function isValidStoryQuestId(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}

/**
 * 契约里的 quest 文件路径名只允许数字 id；导出供 reader/测试复用（不发起请求）。
 */
export function storyQuestRelativePath(release: string, questId: number): string {
  if (!STORY_RELEASE_RE.test(release)) throw new Error('invalid story release')
  if (!STORY_ID_RE.test(String(questId))) throw new Error('invalid story quest id')
  return `story/${release}/quests/${questId}.json`
}
