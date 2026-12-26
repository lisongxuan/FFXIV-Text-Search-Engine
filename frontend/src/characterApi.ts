/**
 * characterApi.ts
 *
 * 角色档案相关的共享逻辑（供 CharacterBrowser.vue 与 AppearanceList.vue 使用）：
 *  - 角色列表 / 角色出场任务的端点、GET/POST 请求构造、响应校验
 *  - 与「只看已完成」进度契约共享的严格范围判定（绑定 release === manifest.release）
 *  - 统一的 API 错误类型与进度错误分类（409 stale_release / 非法 body 等）
 *
 * 约定：
 *  - 普通模式（enabled=false）保持 GET；限定模式保留同一 URL 的 query，改 POST JSON
 *    `{release, questIds}`（空数组也 POST，绝不回退 GET 全库）。
 *  - 未绑定 / release 不一致 / 目录未 ready 时由调用方根据 progressScopeReady 拦截，不发请求。
 */
import { computed } from 'vue'
import { STORY_RELEASE_RE, storyStore } from './storyBridge'
import { useProgress } from './progress'

export const CHARACTER_PAGE_SIZE = 20

export interface CharacterItem {
  name: string
  lines: number
  quests: number
}

export interface CharactersResponse {
  release: string
  version: string
  total: number
  page: number
  items: CharacterItem[]
}

export interface AppearanceItem {
  questId: number
  questName: string
  chapterId: number
  chapterTitle: string
  lines: number
  beat: number
}

export interface AppearancesResponse {
  release: string
  version: string
  total: number
  page: number
  items: AppearanceItem[]
}

export interface ApiRequestSpec {
  url: string
  init: RequestInit
}

export interface RequestProgressScope {
  completedOnly: boolean
  boundRelease: string
  completedIds: readonly number[]
}

export interface CharactersRequestOptions {
  query?: string
  page: number
  chapter?: number | null
  progress: RequestProgressScope
}

export interface AppearancesRequestOptions {
  speaker: string
  page: number
  chapter?: number | null
  progress: RequestProgressScope
}

/* ==========================================================================
 * Pure conversion helpers
 * ========================================================================== */

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function toNonNegativeInt(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) return null
  return value
}

export function toPositiveInt(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value <= 0) return null
  return value
}

/** 只接受安全 release token；非法/空白返回空字符串。 */
export function safeReleaseToken(value: unknown): string {
  return typeof value === 'string' && STORY_RELEASE_RE.test(value.trim()) ? value.trim() : ''
}

/* ==========================================================================
 * Progress scope (strict release binding)
 * ========================================================================== */

/**
 * 共享的「只看已完成」范围状态：
 *  - progressScopeReady 严格要求目录 ready 且 bound release 与 manifest release 都合法并严格相等；
 *  - 不一致/未绑定期间调用方禁止发送请求、禁止展示范围内容；
 *  - scopeSignature 用于驱动 watcher：enabled / release / manifest / ids / 目录状态变化都会换签名。
 */
export function useCharacterProgressScope() {
  const progress = useProgress()
  const completedOnly = progress.enabled
  const completedIds = progress.ids
  const boundRelease = computed(() => safeReleaseToken(progress.release.value))
  const manifestRelease = computed(() => safeReleaseToken(storyStore.manifest?.release))
  const completedIdsKey = computed(() => completedIds.value.join(','))
  const progressScopeReady = computed(
    () =>
      storyStore.status === 'ready' &&
      Boolean(manifestRelease.value) &&
      boundRelease.value === manifestRelease.value,
  )
  const progressBlocked = computed(() => completedOnly.value && !progressScopeReady.value)
  const scopeSignature = computed(() => {
    if (!completedOnly.value) return 'off'
    if (!progressScopeReady.value) {
      return `blocked:${storyStore.status}:${boundRelease.value}:${manifestRelease.value}`
    }
    return `ready:${manifestRelease.value}:${completedIdsKey.value}`
  })
  return {
    progress,
    completedOnly,
    completedIds,
    boundRelease,
    manifestRelease,
    progressScopeReady,
    progressBlocked,
    scopeSignature,
  }
}

/* ==========================================================================
 * Endpoint & request builders
 * ========================================================================== */

/**
 * 从角色列表端点推导出场任务端点：默认 `/api/story/characters` → `/api/story/appearances`；
 * 兼容 VITE_STORY_API 自定义前缀/查询串。
 */
export function deriveAppearancesEndpoint(charactersEndpoint: string): string {
  const [pathPart, queryPart] = String(charactersEndpoint || '').split('?')
  const base = pathPart.replace(/\/+$/, '')
  const derived = base.endsWith('/characters')
    ? `${base.slice(0, -'/characters'.length)}/appearances`
    : `${base}/appearances`
  return queryPart ? `${derived}?${queryPart}` : derived
}

function withProgress(
  url: string,
  progress: RequestProgressScope,
): ApiRequestSpec {
  if (progress.completedOnly) {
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
          release: progress.boundRelease,
          questIds: [...progress.completedIds].sort((a, b) => a - b),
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

function appendChapter(params: URLSearchParams, chapter: number | null | undefined): void {
  if (chapter !== null && chapter !== undefined && Number.isSafeInteger(chapter) && chapter > 0) {
    params.set('chapter', String(chapter))
  }
}

export function buildCharactersRequest(
  endpoint: string,
  options: CharactersRequestOptions,
): ApiRequestSpec {
  const params = new URLSearchParams()
  const query = String(options.query || '').trim()
  if (query) params.set('name', query)
  params.set('page', String(Math.max(1, Math.floor(options.page) || 1)))
  appendChapter(params, options.chapter)
  const separator = endpoint.includes('?') ? '&' : '?'
  return withProgress(`${endpoint}${separator}${params.toString()}`, options.progress)
}

export function buildAppearancesRequest(
  endpoint: string,
  options: AppearancesRequestOptions,
): ApiRequestSpec {
  const params = new URLSearchParams()
  params.set('speaker', String(options.speaker || '').trim())
  params.set('page', String(Math.max(1, Math.floor(options.page) || 1)))
  appendChapter(params, options.chapter)
  const separator = endpoint.includes('?') ? '&' : '?'
  return withProgress(`${endpoint}${separator}${params.toString()}`, options.progress)
}

/* ==========================================================================
 * Response validation
 * ========================================================================== */

interface Envelope {
  release: string
  version: string
  total: number
  page: number
  rawItems: unknown[]
}

function parseEnvelope(raw: unknown): Envelope | null {
  if (!isRecord(raw)) return null
  const release = safeReleaseToken(raw.release)
  if (!release) return null
  const version = typeof raw.version === 'string' ? raw.version.trim() : ''
  const total = toNonNegativeInt(raw.total)
  const page = toPositiveInt(raw.page)
  if (total === null || page === null || !Array.isArray(raw.items)) return null
  return { release, version, total, page, rawItems: raw.items }
}

export function validateCharactersResponse(raw: unknown): CharactersResponse | null {
  const envelope = parseEnvelope(raw)
  if (!envelope) return null
  const parsedItems: CharacterItem[] = []
  for (const rawItem of envelope.rawItems) {
    if (!isRecord(rawItem)) continue
    const name = typeof rawItem.name === 'string' ? rawItem.name.trim() : ''
    if (!name) continue
    const lines = toNonNegativeInt(rawItem.lines)
    const quests = toNonNegativeInt(rawItem.quests)
    if (lines === null || quests === null) continue
    parsedItems.push({ name, lines, quests })
  }
  return {
    release: envelope.release,
    version: envelope.version,
    total: envelope.total,
    page: envelope.page,
    items: parsedItems,
  }
}

export function validateAppearancesResponse(raw: unknown): AppearancesResponse | null {
  const envelope = parseEnvelope(raw)
  if (!envelope) return null
  const parsedItems: AppearanceItem[] = []
  for (const rawItem of envelope.rawItems) {
    if (!isRecord(rawItem)) continue
    const questId = toPositiveInt(rawItem.questId)
    const chapterId = toPositiveInt(rawItem.chapterId)
    const lines = toNonNegativeInt(rawItem.lines)
    const beat = toNonNegativeInt(rawItem.beat)
    if (questId === null || chapterId === null || lines === null || beat === null) continue
    parsedItems.push({
      questId,
      questName: typeof rawItem.questName === 'string' ? rawItem.questName : '',
      chapterId,
      chapterTitle: typeof rawItem.chapterTitle === 'string' ? rawItem.chapterTitle : '',
      lines,
      beat,
    })
  }
  return {
    release: envelope.release,
    version: envelope.version,
    total: envelope.total,
    page: envelope.page,
    items: parsedItems,
  }
}

/* ==========================================================================
 * API errors & progress classification
 * ========================================================================== */

export class CharacterApiError extends Error {
  status: number
  code: string
  constructor(status: number, message: string, code = '') {
    super(message)
    this.name = 'CharacterApiError'
    this.status = status
    this.code = code
  }
}

export async function readCharacterApiError(response: Response): Promise<CharacterApiError> {
  let serverMessage = ''
  let serverCode = ''
  try {
    const payload: unknown = await response.json()
    if (isRecord(payload)) {
      if (typeof payload.message === 'string') serverMessage = payload.message.slice(0, 160)
      if (typeof payload.code === 'string') serverCode = payload.code
    }
  } catch {
    /* non-JSON error body */
  }
  return new CharacterApiError(response.status, serverMessage, serverCode)
}

export function isStaleReleaseError(error: unknown): boolean {
  return (
    error instanceof CharacterApiError &&
    error.status === 409 &&
    error.code === 'stale_release'
  )
}

const INVALID_PROGRESS_CODES = new Set([
  'bad_quest_ids',
  'bad_release',
  'bad_body',
  'unsupported_media_type',
  'payload_too_large',
])

export function isInvalidProgressError(error: unknown): boolean {
  return error instanceof CharacterApiError && INVALID_PROGRESS_CODES.has(error.code)
}
