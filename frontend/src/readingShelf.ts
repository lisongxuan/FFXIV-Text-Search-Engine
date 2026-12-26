/**
 * readingShelf.ts — 阅读器本机收藏 / 近期阅读 / 阅读设置的持久化与校验。
 *
 * 仅使用 localStorage，不发起任何网络请求。所有读取都逐字段校验：
 * - 键不存在：返回默认值（无异常）。
 * - JSON 损坏 / 根结构或 schema 不符：回退默认值并标记 `corrupt`。
 * - 个别条目非法或重复：跳过该条并标记 `partial`。
 * - localStorage 不可访问（隐私模式 / 被禁用）：回退默认值并标记 `unavailable`。
 * 写入失败返回 false，由调用方保留内存状态并显示可关闭提示。
 */

export type ReadingTheme = 'ink' | 'paper' | 'sage'
export type ReadingFontSize = 'sm' | 'md' | 'lg' | 'xl'
export type ReadingLineHeight = 'compact' | 'normal' | 'relaxed'

export interface ReadingPreferences {
  fontSize: ReadingFontSize
  lineHeight: ReadingLineHeight
  theme: ReadingTheme
}

export interface FavoriteLine {
  questId: number
  /** 零基 beat 下标 */
  beat: number
  release: string
  version: string
  questName: string
  speaker: string
  kind: number
  text: string
  createdAt: number
}

export interface RecentRead {
  questId: number
  /** 零基 beat 下标；没有可定位行时为 null */
  beat: number | null
  release: string
  version: string
  name: string
  updatedAt: number
}

export type ShelfStorageIssue = 'corrupt' | 'partial' | 'unavailable' | null

export interface ShelfLoadResult<T> {
  value: T
  issue: ShelfStorageIssue
}

export interface ReadingChoiceOption<T extends string> {
  value: T
  label: string
}

export const READING_PREFS_KEY = 'ffxiv.read.prefs.v1'
export const READING_FAVORITES_KEY = 'ffxiv.read.favorites.v1'
export const READING_RECENT_KEY = 'ffxiv.read.recent.v1'

export const SHELF_SCHEMA = 1
export const MAX_FAVORITES = 100
export const MAX_RECENT = 12
export const MAX_STORED_TEXT = 1000
export const MAX_STORED_NAME = 200
export const MAX_STORED_SPEAKER = 80
export const MAX_STORED_VERSION = 80

export const RELEASE_PATTERN = /^[A-Za-z0-9_-]+$/

export const FONT_SIZE_OPTIONS: readonly ReadingChoiceOption<ReadingFontSize>[] = [
  { value: 'sm', label: '小' },
  { value: 'md', label: '标准' },
  { value: 'lg', label: '大' },
  { value: 'xl', label: '特大' },
]

export const LINE_HEIGHT_OPTIONS: readonly ReadingChoiceOption<ReadingLineHeight>[] = [
  { value: 'compact', label: '紧凑' },
  { value: 'normal', label: '标准' },
  { value: 'relaxed', label: '宽松' },
]

export const THEME_OPTIONS: readonly ReadingChoiceOption<ReadingTheme>[] = [
  { value: 'ink', label: '墨夜' },
  { value: 'paper', label: '暖纸' },
  { value: 'sage', label: '护眼' },
]

export const DEFAULT_READING_PREFS: ReadingPreferences = {
  fontSize: 'md',
  lineHeight: 'normal',
  theme: 'ink',
}

export const SHELF_STORAGE_NOTICES = {
  unavailable: '无法访问本机存储，收藏、历史与阅读设置仅在当前页面有效。',
  corrupt: '检测到本机阅读数据异常，已忽略损坏内容并恢复默认值。',
  partial: '部分本机阅读数据异常，已忽略损坏条目。',
  writeFailed: '本机存储写入失败，本次更改仅在当前页面有效。',
} as const

const FONT_SIZE_VALUES = FONT_SIZE_OPTIONS.map((option) => option.value)
const LINE_HEIGHT_VALUES = LINE_HEIGHT_OPTIONS.map((option) => option.value)
const THEME_VALUES = THEME_OPTIONS.map((option) => option.value)

export function createDefaultReadingPreferences(): ReadingPreferences {
  return { ...DEFAULT_READING_PREFS }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isNonNegativeInt(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0
}

function cleanRelease(value: unknown): string | null {
  return typeof value === 'string' && RELEASE_PATTERN.test(value) ? value : null
}

function cleanString(value: unknown, maxLength: number): string {
  return typeof value === 'string' ? value.slice(0, maxLength) : ''
}

function cleanTimestamp(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : 0
}

function pickOption<T extends string>(
  value: unknown,
  allowed: readonly T[],
  fallback: T,
): { value: T; valid: boolean } {
  if (typeof value === 'string' && (allowed as readonly string[]).includes(value)) {
    return { value: value as T, valid: true }
  }
  return { value: fallback, valid: false }
}

/* ==========================================================================
 * Storage access
 * ========================================================================== */

function readRaw(key: string): { raw: string | null; issue: ShelfStorageIssue } {
  try {
    if (typeof window === 'undefined') return { raw: null, issue: null }
    const storage = window.localStorage
    if (!storage) return { raw: null, issue: 'unavailable' }
    return { raw: storage.getItem(key), issue: null }
  } catch {
    return { raw: null, issue: 'unavailable' }
  }
}

function writeRaw(key: string, value: string): boolean {
  try {
    if (typeof window === 'undefined') return false
    window.localStorage.setItem(key, value)
    return true
  } catch {
    return false
  }
}

function parseStored(raw: string): { ok: true; value: unknown } | { ok: false } {
  try {
    return { ok: true, value: JSON.parse(raw) as unknown }
  } catch {
    return { ok: false }
  }
}

/* ==========================================================================
 * Preferences
 * ========================================================================== */

interface PreferencesNormalization {
  prefs: ReadingPreferences
  valid: boolean
}

function normalizePreferencesDetailed(raw: unknown): PreferencesNormalization {
  if (!isRecord(raw)) {
    return { prefs: createDefaultReadingPreferences(), valid: false }
  }
  const fontSize = pickOption(raw.fontSize, FONT_SIZE_VALUES, DEFAULT_READING_PREFS.fontSize)
  const lineHeight = pickOption(raw.lineHeight, LINE_HEIGHT_VALUES, DEFAULT_READING_PREFS.lineHeight)
  const theme = pickOption(raw.theme, THEME_VALUES, DEFAULT_READING_PREFS.theme)
  return {
    prefs: {
      fontSize: fontSize.value,
      lineHeight: lineHeight.value,
      theme: theme.value,
    },
    valid: fontSize.valid && lineHeight.valid && theme.valid,
  }
}

/** 宽松规范化（用于更新 UI 状态/保存）：逐字段非法即回退默认。 */
export function normalizePreferences(raw: unknown): ReadingPreferences {
  return normalizePreferencesDetailed(raw).prefs
}

export function loadPreferences(): ShelfLoadResult<ReadingPreferences> {
  const { raw, issue } = readRaw(READING_PREFS_KEY)
  if (issue) return { value: createDefaultReadingPreferences(), issue }
  if (raw === null || raw === '') {
    return { value: createDefaultReadingPreferences(), issue: null }
  }
  const parsed = parseStored(raw)
  if (!parsed.ok) return { value: createDefaultReadingPreferences(), issue: 'corrupt' }
  const obj = parsed.value
  if (!isRecord(obj) || obj.schema !== SHELF_SCHEMA) {
    return { value: createDefaultReadingPreferences(), issue: 'corrupt' }
  }
  const normalized = normalizePreferencesDetailed(obj)
  return {
    value: normalized.prefs,
    issue: normalized.valid ? null : 'partial',
  }
}

export function savePreferences(preferences: ReadingPreferences): boolean {
  const clean = normalizePreferences(preferences)
  return writeRaw(
    READING_PREFS_KEY,
    JSON.stringify({
      schema: SHELF_SCHEMA,
      fontSize: clean.fontSize,
      lineHeight: clean.lineHeight,
      theme: clean.theme,
    }),
  )
}

/* ==========================================================================
 * Favorites (specific lines)
 * ========================================================================== */

export function favoriteKey(
  entry: Pick<FavoriteLine, 'release' | 'questId' | 'beat'>,
): string {
  return `${entry.release}:${entry.questId}:${entry.beat}`
}

function normalizeFavorite(raw: unknown): FavoriteLine | null {
  if (!isRecord(raw)) return null
  const questId = raw.questId
  const beat = raw.beat
  const release = cleanRelease(raw.release)
  if (!isNonNegativeInt(questId) || !isNonNegativeInt(beat) || release === null) {
    return null
  }
  return {
    questId,
    beat,
    release,
    version: cleanString(raw.version, MAX_STORED_VERSION),
    questName: cleanString(raw.questName, MAX_STORED_NAME),
    speaker: cleanString(raw.speaker, MAX_STORED_SPEAKER),
    kind: isNonNegativeInt(raw.kind) || (typeof raw.kind === 'number' && Number.isInteger(raw.kind)) ? raw.kind : -1,
    text: cleanString(raw.text, MAX_STORED_TEXT),
    createdAt: cleanTimestamp(raw.createdAt),
  }
}

function normalizeFavoriteList(raw: unknown): {
  items: FavoriteLine[]
  skipped: boolean
  fatal: boolean
} {
  if (!isRecord(raw) || raw.schema !== SHELF_SCHEMA || !Array.isArray(raw.items)) {
    return { items: [], skipped: false, fatal: true }
  }
  const items: FavoriteLine[] = []
  const seen = new Set<string>()
  let skipped = false
  for (const candidate of raw.items) {
    const favorite = normalizeFavorite(candidate)
    if (!favorite) {
      skipped = true
      continue
    }
    const key = favoriteKey(favorite)
    if (seen.has(key)) {
      skipped = true
      continue
    }
    if (items.length >= MAX_FAVORITES) continue
    seen.add(key)
    items.push(favorite)
  }
  return { items, skipped, fatal: false }
}

export function loadFavorites(): ShelfLoadResult<FavoriteLine[]> {
  const { raw, issue } = readRaw(READING_FAVORITES_KEY)
  if (issue) return { value: [], issue }
  if (raw === null || raw === '') return { value: [], issue: null }
  const parsed = parseStored(raw)
  if (!parsed.ok) return { value: [], issue: 'corrupt' }
  const normalized = normalizeFavoriteList(parsed.value)
  if (normalized.fatal) return { value: [], issue: 'corrupt' }
  return { value: normalized.items, issue: normalized.skipped ? 'partial' : null }
}

export function saveFavorites(items: readonly FavoriteLine[]): boolean {
  const normalized = normalizeFavoriteList({ schema: SHELF_SCHEMA, items })
  return writeRaw(
    READING_FAVORITES_KEY,
    JSON.stringify({ schema: SHELF_SCHEMA, items: normalized.items }),
  )
}

/* ==========================================================================
 * Recent reading history
 * ========================================================================== */

function normalizeRecent(raw: unknown): RecentRead | null {
  if (!isRecord(raw)) return null
  const questId = raw.questId
  const release = cleanRelease(raw.release)
  if (!isNonNegativeInt(questId) || release === null) return null
  let beat: number | null = null
  if (raw.beat !== null && raw.beat !== undefined) {
    if (!isNonNegativeInt(raw.beat)) return null
    beat = raw.beat
  }
  return {
    questId,
    beat,
    release,
    version: cleanString(raw.version, MAX_STORED_VERSION),
    name: cleanString(raw.name, MAX_STORED_NAME),
    updatedAt: cleanTimestamp(raw.updatedAt),
  }
}

function normalizeRecentList(raw: unknown): {
  items: RecentRead[]
  skipped: boolean
  fatal: boolean
} {
  if (!isRecord(raw) || raw.schema !== SHELF_SCHEMA || !Array.isArray(raw.items)) {
    return { items: [], skipped: false, fatal: true }
  }
  const items: RecentRead[] = []
  const seen = new Set<number>()
  let skipped = false
  for (const candidate of raw.items) {
    const entry = normalizeRecent(candidate)
    if (!entry) {
      skipped = true
      continue
    }
    // 近期阅读按任务去重（保留最新一条），同一任务换版本后不出现重复项。
    if (seen.has(entry.questId)) {
      skipped = true
      continue
    }
    if (items.length >= MAX_RECENT) continue
    seen.add(entry.questId)
    items.push(entry)
  }
  return { items, skipped, fatal: false }
}

export function loadRecent(): ShelfLoadResult<RecentRead[]> {
  const { raw, issue } = readRaw(READING_RECENT_KEY)
  if (issue) return { value: [], issue }
  if (raw === null || raw === '') return { value: [], issue: null }
  const parsed = parseStored(raw)
  if (!parsed.ok) return { value: [], issue: 'corrupt' }
  const normalized = normalizeRecentList(parsed.value)
  if (normalized.fatal) return { value: [], issue: 'corrupt' }
  return { value: normalized.items, issue: normalized.skipped ? 'partial' : null }
}

export function saveRecent(items: readonly RecentRead[]): boolean {
  const normalized = normalizeRecentList({ schema: SHELF_SCHEMA, items })
  return writeRaw(
    READING_RECENT_KEY,
    JSON.stringify({ schema: SHELF_SCHEMA, items: normalized.items }),
  )
}

/** 把多条读取结果归一为一个提示级别：不可用 > 损坏 > 部分异常。 */
export function combineShelfIssues(...issues: ShelfStorageIssue[]): ShelfStorageIssue {
  if (issues.includes('unavailable')) return 'unavailable'
  if (issues.includes('corrupt')) return 'corrupt'
  if (issues.includes('partial')) return 'partial'
  return null
}

export function shelfIssueNotice(issue: ShelfStorageIssue): string {
  if (issue === 'unavailable') return SHELF_STORAGE_NOTICES.unavailable
  if (issue === 'corrupt') return SHELF_STORAGE_NOTICES.corrupt
  if (issue === 'partial') return SHELF_STORAGE_NOTICES.partial
  return ''
}
