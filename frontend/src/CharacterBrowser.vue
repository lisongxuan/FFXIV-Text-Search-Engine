<script setup lang="ts">
/**
 * CharacterBrowser.vue
 *
 * 探索页的「角色档案」弹层：
 *  - 调用 GET /api/story/characters?name=&page=&chapter=（固定 20 条/页）
 *  - 只展示角色名与台词/任务统计，不加载或展示剧情正文、任务名（避免未经请求的剧透）
 *  - 关注常看角色到本机 localStorage['ffxiv.characters.v1']，可离线快速访问
 *  - 点选角色 emit('select', name)，由父级 Explore 写入 speaker 条件并检索
 *  - 每行附「按任务」入口进入独立 AppearanceList.vue，按任务翻阅并精确跳读；
 *    跳读通过 emit('read', {questId, beat, linkRelease}) 交给 Explore/App
 *  - 本组件只读公开 API，不直接修改 URL / 不写搜索状态
 */
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  ref,
  watch,
} from 'vue'
import AppearanceList from './AppearanceList.vue'
import {
  CHARACTER_PAGE_SIZE,
  CharacterApiError,
  buildCharactersRequest,
  deriveAppearancesEndpoint,
  isInvalidProgressError,
  isRecord,
  isStaleReleaseError,
  readCharacterApiError,
  safeReleaseToken,
  toNonNegativeInt,
  toPositiveInt,
  useCharacterProgressScope,
  validateCharactersResponse,
  type CharacterItem,
} from './characterApi'
import { ensureStoryCatalog, storyStore } from './storyBridge'

interface FullFavoriteRecord {
  name: string
  lines: number
  quests: number
  release: string
  version: string
  savedAt: number
  pendingSync?: false
}

interface PendingFavoriteRecord {
  name: string
  pendingSync: true
}

type FavoriteRecord = FullFavoriteRecord | PendingFavoriteRecord

const props = withDefaults(
  defineProps<{
    endpoint: string
    chapter?: number | null
    chapterLabel?: string
    activeSpeaker?: string
  }>(),
  {
    chapter: null,
    chapterLabel: '',
    activeSpeaker: '',
  },
)

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'select', name: string): void
  (e: 'read', payload: { questId: number; beat?: number; linkRelease?: string }): void
}>()

const FAVORITES_KEY = 'ffxiv.characters.v1'
const FAVORITES_VERSION = 1
const MAX_FAVORITES = 50
const PAGE_SIZE = CHARACTER_PAGE_SIZE
const MAX_NAME_LEN = 100
const DEBOUNCE_MS = 250
const REQUEST_TIMEOUT_MS = 15_000

const dialogRef = ref<HTMLElement | null>(null)
const bodyRef = ref<HTMLElement | null>(null)
const searchInputRef = ref<HTMLInputElement | null>(null)

const nameQuery = ref('')
const page = ref(1)
const items = ref<CharacterItem[]>([])
const total = ref(0)
const release = ref('')
const version = ref('')
const loading = ref(true)
const error = ref<{ title: string; detail: string; kind?: 'normal' | 'progress' } | null>(null)
const favorites = ref<FavoriteRecord[]>([])
const appearanceTarget = ref('')

const {
  progress,
  completedOnly,
  completedIds,
  boundRelease,
  manifestRelease,
  progressScopeReady,
  progressBlocked,
  scopeSignature,
} = useCharacterProgressScope()
const appearancesEndpoint = computed(() => deriveAppearancesEndpoint(props.endpoint))

let requestSeq = 0
let abortController: AbortController | null = null
let debounceTimer: number | null = null
let scrollLocked = false
let previousBodyOverflow = ''
let staleAutoReloaded = false

/* ==========================================================================
 * Pure helpers
 * ========================================================================== */

function foldName(value: string): string {
  return String(value || '')
    .trim()
    .replace(/\s+/g, ' ')
    .toLowerCase()
}

function clampName(value: string): string {
  return Array.from(String(value || '').trim()).slice(0, MAX_NAME_LEN).join('')
}

function initialOf(name: string): string {
  const chars = Array.from(String(name || '').trim())
  return chars[0] || '角'
}

/* ==========================================================================
 * Local favorites (localStorage, tolerant to corrupt data / denied storage)
 * ========================================================================== */

function readFavorites(): FavoriteRecord[] {
  if (typeof window === 'undefined') return []
  try {
    const raw = window.localStorage.getItem(FAVORITES_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!isRecord(parsed) || parsed.version !== FAVORITES_VERSION) return []
    if (!Array.isArray(parsed.favorites)) return []
    const seen = new Set<string>()
    const result: FavoriteRecord[] = []
    for (const rawItem of parsed.favorites) {
      if (!isRecord(rawItem)) continue
      const name = typeof rawItem.name === 'string' ? rawItem.name.trim() : ''
      if (!name || name.length > MAX_NAME_LEN) continue
      const key = foldName(name)
      if (!key) continue
      // 限定模式留下的待同步记录：只信任 name + pendingSync，丢弃任何附带的过滤统计。
      if (rawItem.pendingSync === true) {
        if (seen.has(key)) continue
        seen.add(key)
        result.push({ name, pendingSync: true })
        if (result.length >= MAX_FAVORITES) break
        continue
      }
      const lines = toNonNegativeInt(rawItem.lines)
      const quests = toNonNegativeInt(rawItem.quests)
      if (lines === null || quests === null) continue
      if (seen.has(key)) continue
      seen.add(key)
      result.push({
        name,
        lines,
        quests,
        release: typeof rawItem.release === 'string' ? rawItem.release : '',
        version: typeof rawItem.version === 'string' ? rawItem.version : '',
        savedAt:
          typeof rawItem.savedAt === 'number' && Number.isFinite(rawItem.savedAt)
            ? rawItem.savedAt
            : 0,
      })
      if (result.length >= MAX_FAVORITES) break
    }
    return result
  } catch {
    return []
  }
}

function persistFavorites(): void {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(
      FAVORITES_KEY,
      JSON.stringify({ version: FAVORITES_VERSION, favorites: favorites.value }),
    )
  } catch {
    /* 存储被禁用或配额不足：收藏仅在本次页面生命周期内生效 */
  }
}

const favoriteKeys = computed(() => {
  const keys = new Set<string>()
  for (const favorite of favorites.value) keys.add(foldName(favorite.name))
  return keys
})

function isFavorite(name: string): boolean {
  return favoriteKeys.value.has(foldName(name))
}

function toggleFavorite(item: CharacterItem): void {
  const key = foldName(item.name)
  const index = favorites.value.findIndex((favorite) => foldName(favorite.name) === key)
  if (index >= 0) {
    favorites.value.splice(index, 1)
  } else if (completedOnly.value) {
    // 限定模式拿到的 lines/quests 是过滤后的统计，绝不能写入关注快照当作全量；
    // 仅存名字并标记待同步，待普通模式拿到全量数据后再补全。
    favorites.value.unshift({ name: item.name, pendingSync: true })
    if (favorites.value.length > MAX_FAVORITES) favorites.value.length = MAX_FAVORITES
  } else {
    favorites.value.unshift({
      name: item.name,
      lines: item.lines,
      quests: item.quests,
      release: release.value,
      version: version.value,
      savedAt: Date.now(),
    })
    if (favorites.value.length > MAX_FAVORITES) favorites.value.length = MAX_FAVORITES
  }
  persistFavorites()
}

function removeFavorite(name: string): void {
  const key = foldName(name)
  const index = favorites.value.findIndex((favorite) => foldName(favorite.name) === key)
  if (index < 0) return
  favorites.value.splice(index, 1)
  persistFavorites()
}

function syncFavoriteSnapshots(list: CharacterItem[]): void {
  if (!list.length || !favorites.value.length) return
  const byKey = new Map<string, CharacterItem>()
  for (const item of list) byKey.set(foldName(item.name), item)
  let changed = false
  const next = favorites.value.map((favorite) => {
    const fresh = byKey.get(foldName(favorite.name))
    if (!fresh) return favorite
    if (favorite.pendingSync === true) {
      changed = true
      return {
        name: fresh.name,
        lines: fresh.lines,
        quests: fresh.quests,
        release: release.value,
        version: version.value,
        savedAt: Date.now(),
      }
    }
    if (
      fresh.name === favorite.name &&
      fresh.lines === favorite.lines &&
      fresh.quests === favorite.quests &&
      release.value === favorite.release &&
      version.value === favorite.version
    ) {
      return favorite
    }
    changed = true
    return {
      ...favorite,
      name: fresh.name,
      lines: fresh.lines,
      quests: fresh.quests,
      release: release.value,
      version: version.value,
    }
  })
  if (changed) {
    favorites.value = next
    persistFavorites()
  }
}

/* ==========================================================================
 * Derived UI state
 * ========================================================================== */

const trimmedQuery = computed(() => nameQuery.value.trim())
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / PAGE_SIZE)))
const scopeText = computed(() => {
  let base = '统计范围：全部章节'
  if (props.chapter !== null) {
    const label = props.chapterLabel.trim() || `章节 #${props.chapter}`
    base = `统计范围：${label}`
  }
  return completedOnly.value ? `${base} · 只看已完成` : base
})
const progressBlockedTitle = computed(() => {
  if (storyStore.status === 'unavailable') return '已完成范围暂时不可用'
  if (storyStore.status === 'idle' || storyStore.status === 'loading') return '正在载入剧情目录…'
  return '只看已完成模式尚未就绪'
})
const progressBlockedDesc = computed(() => {
  if (storyStore.status === 'unavailable') {
    return '剧情目录未能载入，无法确定已完成范围；请重新载入目录，或退出只看已完成后重试。'
  }
  if (storyStore.status === 'idle' || storyStore.status === 'loading') {
    return '只看已完成模式需要先成功载入剧情目录；载入后会自动显示已完成范围内的角色。'
  }
  return '需要先成功载入剧情目录；请稍候，或退出只看已完成后重试。'
})
const emptyTitle = computed(() => {
  if (completedOnly.value) {
    if (completedIds.value.length === 0) return '已完成范围内还没有可查看的角色'
    if (trimmedQuery.value) return '已完成范围内没有匹配的角色'
    return '已完成范围内没有可查看的角色'
  }
  return '没有找到匹配的角色'
})
const emptyDesc = computed(() => {
  if (completedOnly.value) {
    if (completedIds.value.length === 0) {
      return '当前还没有标记任何已完成任务。请先退出只看已完成，在剧情目录或检索结果中把看过的任务标记为完成。'
    }
    if (trimmedQuery.value) {
      return `在已完成范围内没有找到名字包含“${trimmedQuery.value}”的角色；可以减少名字中的字，或清空后查看已完成角色。`
    }
    if (props.chapter !== null) {
      return '当前已完成范围在该章节没有可统计的角色台词；可以切换章节或退出只看已完成。'
    }
    return '当前已完成任务中没有可统计的角色台词；标记更多看过的任务后再来看看。'
  }
  if (trimmedQuery.value) {
    return `没有找到名字包含“${trimmedQuery.value}”的角色；可以减少名字中的字，或清空后浏览全部角色。`
  }
  if (props.chapter !== null) return '当前章节没有可统计的角色台词，可以清除章节筛选后再试。'
  return '当前索引暂无可统计的角色台词。'
})
const footerSummary = computed(() => {
  if (progressBlocked.value) return '只看已完成 · 等待目录载入'
  if (loading.value) return '正在读取角色档案…'
  if (error.value) return '角色档案未载入'
  if (completedOnly.value) return `只看已完成 · 共 ${total.value} 位角色`
  return `共 ${total.value} 位角色`
})

interface FavoriteView {
  name: string
  lines: number | null
  quests: number | null
  pending: boolean
  storagePending: boolean
}

/**
 * 限制模式下只显示当前已完成结果页中出现的关注角色，且统计取自本次受限响应；
 * 不在已完成范围的关注项及其全量统计完全不渲染。
 */
const visibleFavorites = computed<FavoriteView[]>(() => {
  if (!completedOnly.value) {
    return favorites.value.map((favorite) =>
      favorite.pendingSync === true
        ? { name: favorite.name, lines: null, quests: null, pending: true, storagePending: true }
        : {
            name: favorite.name,
            lines: favorite.lines,
            quests: favorite.quests,
            pending: false,
            storagePending: false,
          },
    )
  }
  if (progressBlocked.value) return []
  const byKey = new Map<string, CharacterItem>()
  for (const item of items.value) byKey.set(foldName(item.name), item)
  const result: FavoriteView[] = []
  for (const favorite of favorites.value) {
    const hit = byKey.get(foldName(favorite.name))
    if (hit) {
      result.push({
        name: hit.name,
        lines: hit.lines,
        quests: hit.quests,
        pending: false,
        storagePending: favorite.pendingSync === true,
      })
    }
  }
  return result
})
const activeSpeakerKey = computed(() => foldName(props.activeSpeaker))

function isActive(name: string): boolean {
  return Boolean(activeSpeakerKey.value) && activeSpeakerKey.value === foldName(name)
}

/* ==========================================================================
 * Fetch / validation (race-safe, aborts stale requests)
 * ========================================================================== */

function invalidatePending(): void {
  requestSeq += 1
  if (abortController) {
    abortController.abort()
    abortController = null
  }
}

/**
 * 限定模式响应落地前被校验拒绝：清空旧行/统计并提示范围错误（不自动重载、不回退 GET）。
 */
function rejectLimitedCharacterScope(detail: string): void {
  items.value = []
  total.value = 0
  release.value = ''
  version.value = ''
  loading.value = false
  error.value = { title: '已完成范围无效', detail, kind: 'progress' }
}

async function fetchPage(targetPage: number): Promise<void> {
  const safeTarget = Math.max(1, Math.floor(Number(targetPage) || 1))
  if (completedOnly.value && !progressScopeReady.value) {
    invalidatePending()
    items.value = []
    total.value = 0
    release.value = ''
    version.value = ''
    loading.value = false
    error.value = null
    return
  }
  const seq = ++requestSeq
  if (abortController) abortController.abort()
  const controller = new AbortController()
  abortController = controller
  let timedOut = false
  const timer = window.setTimeout(() => {
    timedOut = true
    controller.abort()
  }, REQUEST_TIMEOUT_MS)

  items.value = []
  total.value = 0
  release.value = ''
  version.value = ''
  loading.value = true
  error.value = null

  try {
    // 记录本次请求是否为限定 POST 以及发起时的范围签名；响应落地前重新核对。
    const requestLimited = completedOnly.value
    const requestScopeSignature = scopeSignature.value
    const requestSpec = buildCharactersRequest(props.endpoint, {
      query: trimmedQuery.value,
      page: safeTarget,
      chapter: props.chapter,
      progress: {
        completedOnly: completedOnly.value,
        boundRelease: boundRelease.value,
        completedIds: completedIds.value,
      },
    })
    const response = await fetch(requestSpec.url, {
      ...requestSpec.init,
      signal: controller.signal,
    })
    if (seq !== requestSeq) return
    if (!response.ok) throw await readCharacterApiError(response)
    let payload: unknown
    try {
      payload = await response.json()
    } catch {
      throw new CharacterApiError(0, 'invalid json', 'invalid_payload')
    }
    if (seq !== requestSeq) return
    const parsed = validateCharactersResponse(payload)
    if (!parsed) throw new CharacterApiError(0, 'invalid payload', 'invalid_payload')

    // 限定模式 200 响应落地前重新校验：当前范围仍 ready、manifest/bound 未变、
    // 响应 release 与当前绑定/目录一致；旧 release 一律拒绝，不渲染旧行、
    // 不写关注快照、不自动重载、不回退 GET。
    if (requestLimited) {
      if (!completedOnly.value) return
      if (!progressScopeReady.value) {
        rejectLimitedCharacterScope('当前已完成范围未就绪；请重新载入目录后再试，或退出只看已完成。')
        return
      }
      if (scopeSignature.value !== requestScopeSignature) return
      if (parsed.release !== manifestRelease.value || parsed.release !== boundRelease.value) {
        rejectLimitedCharacterScope(
          '角色统计版本与当前剧情目录不一致；请重新载入目录后再试，或退出只看已完成。',
        )
        return
      }
    } else if (completedOnly.value) {
      // 普通 GET 在途期间切到限定：旧响应不落地，由 scope watcher 的 POST 查询接管。
      return
    }

    // 索引热更新后页码可能超出末页：自动回退到新的末页重新取一次
    const lastPage = Math.max(1, Math.ceil(parsed.total / PAGE_SIZE))
    if (parsed.items.length === 0 && parsed.total > 0 && safeTarget > lastPage) {
      page.value = lastPage
      if (seq === requestSeq) abortController = null
      window.clearTimeout(timer)
      void fetchPage(lastPage)
      return
    }

    staleAutoReloaded = false
    error.value = null
    items.value = parsed.items
    total.value = parsed.total
    page.value = parsed.page || safeTarget
    release.value = parsed.release
    version.value = parsed.version
    // 限制模式返回的是已完成范围的统计，绝不能写回关注列表的全量快照。
    if (!completedOnly.value) syncFavoriteSnapshots(parsed.items)
    loading.value = false
  } catch (caught) {
    if (seq !== requestSeq) return
    if (timedOut) {
      loading.value = false
      error.value = {
        title: '角色档案加载失败',
        detail: '角色统计服务响应较慢，请稍后重试。',
        kind: 'normal',
      }
      return
    }
    if (controller.signal.aborted) return
    loading.value = false
    if (caught instanceof CharacterApiError) {
      if (completedOnly.value && isStaleReleaseError(caught)) {
        if (!staleAutoReloaded) {
          staleAutoReloaded = true
          items.value = []
          total.value = 0
          release.value = ''
          version.value = ''
          error.value = null
          // 仅重载一次目录；scopeSignature watcher 会在目录 ready / 新 release
          // 绑定后自动用当前 query 重发 POST（绝不 GET 回退）。
          void ensureStoryCatalog({ force: true }).catch(() => undefined)
          return
        }
        error.value = {
          title: '已完成范围已过期',
          detail:
            caught.message ||
            '剧情目录已更新，但重新载入后仍未同步；请重新载入目录后再试，或退出只看已完成。',
          kind: 'progress',
        }
        return
      }
      if (completedOnly.value && isInvalidProgressError(caught)) {
        error.value = {
          title: '已完成范围无效',
          detail:
            caught.message ||
            '本机完成记录与当前剧情目录不一致；请重新载入目录，或退出只看已完成模式。',
          kind: 'progress',
        }
        return
      }
      if (caught.status === 400) {
        error.value = {
          title: '角色查询条件有误',
          detail: caught.message || '请检查角色名或章节范围后再试。',
          kind: 'normal',
        }
      } else if (caught.status === 503) {
        error.value = {
          title: '角色档案暂时不可用',
          detail: caught.message || '角色统计服务暂时不可用，台词检索仍可正常使用。',
          kind: 'normal',
        }
      } else if (caught.status === 404 || caught.status === 405) {
        error.value = {
          title: '角色档案暂时不可用',
          detail: '当前服务尚未提供角色档案接口，台词检索仍可正常使用。',
          kind: 'normal',
        }
      } else {
        error.value = {
          title: '角色档案加载失败',
          detail: caught.message || '请稍后重试；如果持续失败，可以稍后再回来看看。',
          kind: 'normal',
        }
      }
    } else {
      error.value = {
        title: '角色档案加载失败',
        detail: '网络连接似乎不稳定，请稍后重试。',
        kind: 'normal',
      }
    }
  } finally {
    window.clearTimeout(timer)
    if (seq === requestSeq) abortController = null
  }
}

/* ==========================================================================
 * User actions
 * ========================================================================== */

function cancelDebounce(): void {
  if (debounceTimer !== null) {
    window.clearTimeout(debounceTimer)
    debounceTimer = null
  }
}

function onNameInput(): void {
  cancelDebounce()
  invalidatePending()
  loading.value = true
  error.value = null
  debounceTimer = window.setTimeout(() => {
    debounceTimer = null
    page.value = 1
    void fetchPage(1)
  }, DEBOUNCE_MS)
}

function submitNameSearch(): void {
  cancelDebounce()
  page.value = 1
  void fetchPage(1)
}

function clearQuery(): void {
  cancelDebounce()
  nameQuery.value = ''
  page.value = 1
  void fetchPage(1)
  void nextTick(() => searchInputRef.value?.focus({ preventScroll: true }))
}

function retryLoad(): void {
  cancelDebounce()
  void fetchPage(page.value)
}

function exitCompletedOnly(): void {
  progress.setEnabled(false)
}

function reloadProgressCatalog(): void {
  if (storyStore.status === 'loading') return
  cancelDebounce()
  invalidatePending()
  items.value = []
  total.value = 0
  release.value = ''
  version.value = ''
  loading.value = false
  error.value = null
  void ensureStoryCatalog({ force: true }).catch(() => undefined)
}

function goToPage(target: number): void {
  if (loading.value || error.value) return
  const next = Math.min(Math.max(1, Math.floor(Number(target) || 1)), totalPages.value)
  if (next === page.value) return
  page.value = next
  if (bodyRef.value) bodyRef.value.scrollTop = 0
  void fetchPage(next)
}

function selectCharacter(name: string): void {
  const trimmed = String(name || '').trim()
  if (!trimmed) return
  emit('select', trimmed)
}

/* ==========================================================================
 * Appearances view integration (AppearanceList.vue)
 * ========================================================================== */

function openAppearances(name: string): void {
  const trimmed = String(name || '').trim()
  if (!trimmed) return
  cancelDebounce()
  appearanceTarget.value = trimmed
}

function closeAppearances(options: { focus?: boolean } = {}): void {
  const targetName = appearanceTarget.value
  if (!targetName) return
  appearanceTarget.value = ''
  // 出场视图期间 scope 可能变化导致角色列表已被清空；返回时按当前范围重查。
  const needFetch = !items.value.length && !loading.value && !error.value && !progressBlocked.value
  if (needFetch) void fetchPage(page.value)
  if (options.focus !== false) {
    void nextTick(() => {
      const root = dialogRef.value
      if (!root) return
      const buttons = Array.from(root.querySelectorAll<HTMLButtonElement>('.char-appear-btn'))
      const match = buttons.find((el) => el.dataset.charName === targetName)
      if (match) {
        match.focus({ preventScroll: true })
        return
      }
      searchInputRef.value?.focus({ preventScroll: true })
    })
  }
}

function handleAppearanceBack(): void {
  closeAppearances()
}

function handleAppearanceRead(payload: {
  questId: number
  beat: number
  linkRelease?: string
}): void {
  const questId = toPositiveInt(payload?.questId)
  const beat = toNonNegativeInt(payload?.beat)
  if (questId === null || beat === null) return
  // 来源版本只透传 AppearanceList 给出的合法 linkRelease（出场响应的 release），
  // 绝不回退到当前 manifestRelease；缺失/非法时不带版本，由 Explore 决定降级。
  const sourceRelease = safeReleaseToken(payload?.linkRelease)
  if (completedOnly.value) {
    // 限制模式双层校验：范围必须严格就绪、该任务已完成且来源版本与当前版本一致。
    if (!progressScopeReady.value || !progress.allows(questId)) return
    if (
      !sourceRelease ||
      sourceRelease !== manifestRelease.value ||
      sourceRelease !== boundRelease.value
    ) {
      return
    }
  }
  const request: { questId: number; beat: number; linkRelease?: string } = { questId, beat }
  if (sourceRelease) request.linkRelease = sourceRelease
  emit('read', request)
}

function requestClose(): void {
  emit('close')
}

/* ==========================================================================
 * Focus / scroll-lock / keyboard (Esc closes, Tab stays inside dialog)
 * ========================================================================== */

function lockBodyScroll(): void {
  if (typeof document === 'undefined' || scrollLocked) return
  previousBodyOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
  scrollLocked = true
}

function unlockBodyScroll(): void {
  if (typeof document === 'undefined' || !scrollLocked) return
  document.body.style.overflow = previousBodyOverflow
  scrollLocked = false
}

function focusableElements(): HTMLElement[] {
  const root = dialogRef.value
  if (!root) return []
  const selector =
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
  return Array.from(root.querySelectorAll<HTMLElement>(selector)).filter(
    (el) =>
      el.getAttribute('aria-hidden') !== 'true' &&
      (el.offsetWidth > 0 || el.offsetHeight > 0 || el.getClientRects().length > 0),
  )
}

function onWindowKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    // 输入法组合期间（isComposing 或 IME 的 keyCode 229）的 Esc 只用于取消候选/组合，
    // 不能当作关闭出场视图或角色弹层的快捷键，避免中文输入时误关弹层。
    if (event.isComposing || event.keyCode === 229) return
    event.preventDefault()
    if (appearanceTarget.value) {
      closeAppearances()
      return
    }
    requestClose()
    return
  }
  if (event.key !== 'Tab') return
  const focusables = focusableElements()
  if (!focusables.length) return
  const first = focusables[0]
  const last = focusables[focusables.length - 1]
  const activeEl = document.activeElement as HTMLElement | null
  if (!activeEl || !dialogRef.value?.contains(activeEl)) {
    event.preventDefault()
    ;(event.shiftKey ? last : first).focus()
    return
  }
  if (event.shiftKey && activeEl === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && activeEl === last) {
    event.preventDefault()
    first.focus()
  }
}

watch(completedOnly, () => {
  staleAutoReloaded = false
})

let lastScopeSignature = scopeSignature.value
watch(scopeSignature, (signature) => {
  if (signature === lastScopeSignature) return
  lastScopeSignature = signature
  cancelDebounce()
  invalidatePending()
  items.value = []
  total.value = 0
  release.value = ''
  version.value = ''
  loading.value = false
  error.value = null
  // 出场视图中由 AppearanceList 自己处理范围重查；角色列表等返回时再按需重查。
  if (progressBlocked.value || appearanceTarget.value) return
  void fetchPage(page.value)
})

watch(
  () => props.chapter,
  () => {
    cancelDebounce()
    page.value = 1
    if (bodyRef.value) bodyRef.value.scrollTop = 0
    if (appearanceTarget.value) {
      items.value = []
      total.value = 0
      release.value = ''
      version.value = ''
      loading.value = false
      error.value = null
      return
    }
    void fetchPage(1)
  },
)

onMounted(async () => {
  favorites.value = readFavorites()
  lockBodyScroll()
  window.addEventListener('keydown', onWindowKeydown)
  void fetchPage(1)
  await nextTick()
  searchInputRef.value?.focus({ preventScroll: true })
})

onDeactivated(() => {
  // Explore 被 keep-alive 缓存时若弹层仍打开：释放滚动锁并请求父级关闭，避免遮罩残留。
  cancelDebounce()
  invalidatePending()
  unlockBodyScroll()
  emit('close')
})

onBeforeUnmount(() => {
  cancelDebounce()
  invalidatePending()
  unlockBodyScroll()
  window.removeEventListener('keydown', onWindowKeydown)
})
</script>

<template>
  <div class="char-backdrop" data-testid="character-browser" @click.self="requestClose">
    <section
      ref="dialogRef"
      id="character-browser-dialog"
      class="char-dialog"
      :data-view="appearanceTarget ? 'appearances' : 'characters'"
      :data-progress-release="boundRelease"
      :data-manifest-release="manifestRelease"
      :data-progress-scope-ready="progressScopeReady ? 'true' : 'false'"
      :data-completed-only="completedOnly ? 'true' : 'false'"
      role="dialog"
      aria-modal="true"
      aria-labelledby="character-browser-title"
    >
      <header class="char-head">
        <div class="char-heading">
          <p class="char-kicker">CHARACTER ARCHIVE</p>
          <h2 id="character-browser-title" class="char-title">角色档案</h2>
        </div>
        <button
          type="button"
          class="char-close"
          data-testid="character-close"
          aria-label="关闭角色档案"
          title="关闭角色档案"
          @click="requestClose"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M6 6l12 12M18 6 6 18" stroke-linecap="round" />
          </svg>
        </button>
      </header>

      <AppearanceList
        v-if="appearanceTarget"
        :endpoint="appearancesEndpoint"
        :speaker="appearanceTarget"
        :chapter="chapter"
        :chapter-label="chapterLabel"
        @read="handleAppearanceRead"
        @back="handleAppearanceBack"
      />

      <template v-else>
      <div class="char-toolbar">
        <form class="char-search-form" role="search" novalidate @submit.prevent="submitNameSearch">
          <span class="char-search-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
              <circle cx="10.8" cy="10.8" r="6.3" />
              <path d="m15.6 15.6 4.2 4.2" stroke-linecap="round" />
            </svg>
          </span>
          <label class="char-sr" for="char-search-input">按名字搜索角色</label>
          <input
            id="char-search-input"
            ref="searchInputRef"
            v-model="nameQuery"
            class="char-search-input"
            data-testid="character-search"
            type="search"
            name="character-name"
            placeholder="按名字搜索角色…"
            aria-label="按名字搜索角色"
            autocomplete="off"
            autocapitalize="off"
            spellcheck="false"
            enterkeyhint="search"
            :maxlength="MAX_NAME_LEN"
            @input="onNameInput"
          />
          <button
            v-if="nameQuery"
            type="button"
            class="char-search-clear"
            aria-label="清空角色搜索"
            title="清空角色搜索"
            @click="clearQuery"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="M6 6l12 12M18 6 6 18" stroke-linecap="round" />
            </svg>
          </button>
        </form>
        <p class="char-scope">{{ scopeText }}</p>
      </div>

      <div ref="bodyRef" class="char-body" :aria-busy="loading ? 'true' : 'false'">
        <div v-if="loading" class="char-loading" role="status">
          <span class="char-spinner" aria-hidden="true"></span>
          <span>正在读取角色档案…</span>
        </div>

        <div
          v-else-if="progressBlocked"
          class="char-empty char-progress-empty"
          data-testid="character-progress-empty"
          role="status"
        >
          <span class="char-state-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
              <circle cx="10.8" cy="10.8" r="6.3" />
              <path d="m15.6 15.6 4.2 4.2M8.6 10.8h4.4" stroke-linecap="round" />
            </svg>
          </span>
          <p class="char-empty-title">{{ progressBlockedTitle }}</p>
          <p class="char-empty-desc">{{ progressBlockedDesc }}</p>
          <div class="char-progress-actions">
            <button
              type="button"
              class="char-progress-reload"
              data-testid="char-progress-reload"
              @click="reloadProgressCatalog"
            >
              重新载入目录
            </button>
            <button
              type="button"
              class="char-progress-exit"
              data-testid="char-progress-exit"
              @click="exitCompletedOnly"
            >
              退出只看已完成
            </button>
          </div>
        </div>

        <div v-else-if="error" class="char-error" data-testid="character-error" role="alert">
          <span class="char-state-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
              <path d="M12 3.5 21 19H3L12 3.5Z" stroke-linejoin="round" />
              <path d="M12 9.5v4.2" stroke-linecap="round" />
              <circle cx="12" cy="16.2" r=".9" fill="currentColor" stroke="none" />
            </svg>
          </span>
          <p class="char-error-title">{{ error.title }}</p>
          <p class="char-error-desc">{{ error.detail }}</p>
          <div v-if="error.kind === 'progress'" class="char-progress-actions">
            <button
              type="button"
              class="char-progress-reload"
              data-testid="char-progress-reload"
              @click="reloadProgressCatalog"
            >
              重新载入目录
            </button>
            <button
              type="button"
              class="char-progress-exit"
              data-testid="char-progress-exit"
              @click="exitCompletedOnly"
            >
              退出只看已完成
            </button>
          </div>
          <button
            v-else
            type="button"
            class="char-retry"
            data-testid="character-retry"
            @click="retryLoad"
          >
            重新载入
          </button>
        </div>

        <div
          v-else-if="items.length === 0"
          class="char-empty"
          data-testid="character-empty"
          role="status"
        >
          <span class="char-state-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
              <circle cx="10.8" cy="10.8" r="6.3" />
              <path d="m15.6 15.6 4.2 4.2M8.6 10.8h4.4" stroke-linecap="round" />
            </svg>
          </span>
          <p class="char-empty-title">{{ emptyTitle }}</p>
          <p class="char-empty-desc">{{ emptyDesc }}</p>
          <div class="char-progress-actions">
            <button
              v-if="trimmedQuery"
              type="button"
              class="char-clear-query"
              @click="clearQuery"
            >
              清空角色名
            </button>
            <button
              v-if="completedOnly"
              type="button"
              class="char-progress-exit"
              data-testid="char-progress-exit"
              @click="exitCompletedOnly"
            >
              退出只看已完成
            </button>
          </div>
        </div>

        <template v-else>
          <section
            v-if="visibleFavorites.length"
            class="char-favorites"
            data-testid="character-favorites"
            aria-labelledby="char-favorites-title"
          >
            <div class="char-favorites-head">
              <h3 id="char-favorites-title" class="char-favorites-title">我的关注</h3>
              <span class="char-favorites-count">{{ visibleFavorites.length }}</span>
            </div>
            <ul class="char-favorites-list">
              <li
                v-for="favorite in visibleFavorites"
                :key="favorite.name"
                class="char-fav-row"
                :class="{ 'is-pending': favorite.pending }"
                :data-char-name="favorite.name"
                :data-pending-sync="favorite.storagePending ? 'true' : 'false'"
              >
                <button
                  type="button"
                  class="char-fav-main"
                  :aria-label="`只看「${favorite.name}」的台词`"
                  :title="favorite.pending ? '全量统计待同步：在普通模式查看该角色后补全' : `只看 ${favorite.name} 的台词`"
                  @click="selectCharacter(favorite.name)"
                >
                  <span class="char-fav-name">{{ favorite.name }}</span>
                  <span class="char-fav-stats">
                    <template v-if="favorite.pending">
                      <span class="char-fav-pending">待同步</span>
                    </template>
                    <template v-else>
                      <span>台词 {{ favorite.lines }}</span>
                      <span class="char-fav-dot" aria-hidden="true">·</span>
                      <span>任务 {{ favorite.quests }}</span>
                    </template>
                  </span>
                </button>
                <button
                  type="button"
                  class="char-fav-remove"
                  :aria-label="`取消关注 ${favorite.name}`"
                  :title="`取消关注 ${favorite.name}`"
                  :data-char-name="favorite.name"
                  @click="removeFavorite(favorite.name)"
                >
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                    <path d="M6 6l12 12M18 6 6 18" stroke-linecap="round" />
                  </svg>
                </button>
              </li>
            </ul>
          </section>

          <ul class="char-list">
            <li
              v-for="item in items"
              :key="item.name"
              class="char-row"
              :class="{ 'is-active': isActive(item.name) }"
              :data-char-name="item.name"
              :data-active="isActive(item.name) ? 'true' : 'false'"
            >
              <button
                type="button"
                class="char-row-main"
                :aria-label="`只看「${item.name}」的台词`"
                :title="`只看 ${item.name} 的台词`"
                @click="selectCharacter(item.name)"
              >
                <span class="char-avatar" aria-hidden="true">{{ initialOf(item.name) }}</span>
                <span class="char-copy">
                  <span class="char-name-line">
                    <span class="char-name">{{ item.name }}</span>
                    <span v-if="isActive(item.name)" class="char-active-badge">当前筛选</span>
                  </span>
                  <span class="char-stats">
                    <span class="char-stat char-stat-lines">台词 {{ item.lines }}</span>
                    <span class="char-stat char-stat-quests">任务 {{ item.quests }}</span>
                  </span>
                </span>
                <span class="char-row-go" aria-hidden="true">
                  <span class="char-row-go-text">{{ isActive(item.name) ? '当前筛选' : '只看 TA' }}</span>
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                    <path d="M5 12h13m0 0-5-5m5 5-5 5" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                </span>
              </button>
              <button
                type="button"
                class="char-appear-btn"
                data-testid="character-appearances"
                :data-char-name="item.name"
                :aria-label="`按任务浏览「${item.name}」的出场`"
                :title="`按任务浏览 ${item.name} 的出场`"
                @click="openAppearances(item.name)"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
                  <path d="M5 7h9M5 12h9M5 17h6" stroke-linecap="round" />
                  <path d="m16 9 3 3-3 3" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
                <span class="char-appear-text">按任务</span>
              </button>
              <button
                type="button"
                class="char-fav-btn"
                :class="{ 'is-fav': isFavorite(item.name) }"
                data-testid="character-fav"
                :data-char-name="item.name"
                :aria-pressed="isFavorite(item.name)"
                :aria-label="isFavorite(item.name) ? `取消关注 ${item.name}` : `关注 ${item.name}`"
                :title="isFavorite(item.name) ? `取消关注 ${item.name}` : `关注 ${item.name}`"
                @click="toggleFavorite(item)"
              >
                <svg viewBox="0 0 24 24" :fill="isFavorite(item.name) ? 'currentColor' : 'none'" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
                  <path d="m12 3.6 2.6 5.3 5.9.9-4.2 4.1 1 5.9-5.3-2.8-5.3 2.8 1-5.9-4.2-4.1 5.9-.9L12 3.6Z" stroke-linejoin="round" />
                </svg>
                <span class="char-fav-text">{{ isFavorite(item.name) ? '已关注' : '关注' }}</span>
              </button>
            </li>
          </ul>
        </template>
      </div>

      <footer class="char-foot">
        <span
          class="char-total"
          data-testid="character-total"
          role="status"
          aria-live="polite"
        >{{ footerSummary }}</span>
        <nav
          v-if="!loading && !error && total > PAGE_SIZE"
          class="char-pagination"
          aria-label="角色分页"
        >
          <button
            type="button"
            class="char-page-btn char-page-prev"
            data-testid="character-prev"
            :disabled="page <= 1 || loading"
            aria-label="上一页"
            title="上一页"
            @click="goToPage(page - 1)"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="m14 6-6 6 6 6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
          <span class="char-page-info">第 {{ page }} / {{ totalPages }} 页</span>
          <button
            type="button"
            class="char-page-btn char-page-next"
            data-testid="character-next"
            :disabled="page >= totalPages || loading"
            aria-label="下一页"
            title="下一页"
            @click="goToPage(page + 1)"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="m10 6 6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </nav>
      </footer>
      </template>
    </section>
  </div>
</template>

<style scoped>
.char-backdrop {
  position: fixed;
  inset: 0;
  z-index: 900;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  overflow-y: auto;
  background: rgba(3, 6, 10, 0.74);
  backdrop-filter: blur(5px);
  color: var(--ex-text, #ece6da);
  font-family: var(--ex-sans, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans SC', system-ui, -apple-system, sans-serif);
  text-align: left;
  -webkit-text-size-adjust: 100%;
  text-size-adjust: 100%;
}

.char-backdrop,
.char-backdrop *,
.char-backdrop *::before,
.char-backdrop *::after {
  box-sizing: border-box;
}

.char-backdrop :where(button, input, select) {
  font: inherit;
  color: inherit;
}

.char-backdrop button {
  -webkit-tap-highlight-color: transparent;
}

.char-backdrop button:focus-visible,
.char-backdrop input:focus-visible {
  outline: 2px solid var(--ex-gold-strong, #f1d6a0);
  outline-offset: 2px;
}

.char-backdrop .char-search-input:focus-visible {
  outline: none;
}

.char-backdrop input[type='search']::-webkit-search-decoration,
.char-backdrop input[type='search']::-webkit-search-cancel-button,
.char-backdrop input[type='search']::-webkit-search-results-button {
  -webkit-appearance: none;
  appearance: none;
}

.char-sr {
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

.char-dialog {
  width: min(720px, 100%);
  max-height: min(84vh, 780px);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--ex-line, rgba(216, 184, 122, 0.28));
  border-radius: 18px;
  background:
    radial-gradient(700px 260px at 88% -80px, rgba(216, 184, 122, 0.08), transparent 70%),
    linear-gradient(180deg, #131b27 0%, #0d141e 100%);
  box-shadow: 0 28px 80px rgba(0, 0, 0, 0.56), inset 0 1px 0 rgba(255, 255, 255, 0.04);
}

.char-head {
  flex: 0 0 auto;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px 10px 20px;
  border-bottom: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
}

.char-heading {
  min-width: 0;
}

.char-kicker {
  margin: 0 0 2px;
  color: var(--ex-gold-dim, #a68b5c);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.22em;
}

.char-title {
  margin: 0;
  color: #f5f0e5;
  font-family: var(--ex-serif, 'Noto Serif SC', 'Source Han Serif SC', 'Songti SC', 'STSong', 'SimSun', serif);
  font-size: 20px;
  font-weight: 600;
  letter-spacing: 0.04em;
  line-height: 1.4;
}

.char-close {
  flex: 0 0 auto;
  width: 44px;
  height: 44px;
  margin: -6px -4px 0 0;
  display: grid;
  place-items: center;
  border: 1px solid transparent;
  border-radius: 11px;
  background: transparent;
  color: var(--ex-text-soft, #c3c9d2);
  cursor: pointer;
  transition: color 0.16s ease, border-color 0.16s ease, background-color 0.16s ease;
}

.char-close svg {
  width: 17px;
  height: 17px;
}

.char-close:hover {
  border-color: var(--ex-line, rgba(216, 184, 122, 0.28));
  background: rgba(216, 184, 122, 0.08);
  color: var(--ex-gold-strong, #f1d6a0);
}

.char-toolbar {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 12px 20px;
  border-bottom: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
}

.char-search-form {
  position: relative;
  flex: 1 1 280px;
  min-width: 0;
  display: flex;
  align-items: center;
  min-height: 44px;
  border: 1px solid rgba(160, 178, 205, 0.18);
  border-radius: 11px;
  background: rgba(8, 12, 18, 0.62);
  transition: border-color 0.16s ease, box-shadow 0.16s ease;
}

.char-search-form:focus-within {
  border-color: rgba(216, 184, 122, 0.62);
  box-shadow: 0 0 0 3px rgba(216, 184, 122, 0.12);
}

.char-search-icon {
  flex: 0 0 auto;
  width: 17px;
  height: 17px;
  margin-left: 11px;
  display: grid;
  place-items: center;
  color: var(--ex-gold, #d8b87a);
}

.char-search-icon svg {
  width: 17px;
  height: 17px;
}

.char-search-input {
  flex: 1 1 auto;
  min-width: 0;
  height: 42px;
  padding: 0 8px;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--ex-text, #ece6da);
  font-size: 14px;
  line-height: 1.4;
}

.char-search-input::placeholder {
  color: #7d8899;
}

.char-search-clear {
  flex: 0 0 auto;
  width: 36px;
  height: 36px;
  margin-right: 4px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 9px;
  background: transparent;
  color: var(--ex-text-dim, #8c96a6);
  cursor: pointer;
  transition: color 0.16s ease, background-color 0.16s ease;
}

.char-search-clear svg {
  width: 14px;
  height: 14px;
}

.char-search-clear:hover {
  color: var(--ex-gold-strong, #f1d6a0);
  background: rgba(216, 184, 122, 0.1);
}

.char-scope {
  flex: 1 1 auto;
  margin: 0;
  color: var(--ex-text-dim, #8c96a6);
  font-size: 11.5px;
  line-height: 1.6;
  text-align: right;
}

.char-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 12px 20px 14px;
}

/* ---------- loading / error / empty ---------- */

.char-loading {
  min-height: 220px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--ex-text-dim, #8c96a6);
  font-size: 13px;
  line-height: 1.7;
  text-align: center;
}

.char-spinner {
  width: 26px;
  height: 26px;
  border: 3px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
  border-top-color: var(--ex-gold, #d8b87a);
  border-radius: 50%;
  animation: char-spin 0.8s linear infinite;
}

@keyframes char-spin {
  100% {
    transform: rotate(360deg);
  }
}

.char-error,
.char-empty {
  min-height: 220px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 24px 12px;
  text-align: center;
}

.char-state-icon {
  display: grid;
  place-items: center;
  width: 42px;
  height: 42px;
  margin-bottom: 2px;
  border: 1px solid rgba(216, 184, 122, 0.24);
  border-radius: 12px;
  background: rgba(216, 184, 122, 0.06);
  color: var(--ex-gold, #d8b87a);
}

.char-state-icon svg {
  width: 21px;
  height: 21px;
}

.char-error-title,
.char-empty-title {
  margin: 0;
  color: #f3eee4;
  font-family: var(--ex-serif, 'Noto Serif SC', 'Source Han Serif SC', 'Songti SC', 'STSong', 'SimSun', serif);
  font-size: 16px;
  font-weight: 600;
  letter-spacing: 0.03em;
  line-height: 1.5;
}

.char-error-desc,
.char-empty-desc {
  max-width: 440px;
  margin: 0;
  color: var(--ex-text-dim, #8c96a6);
  font-size: 12.5px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}

.char-retry,
.char-clear-query {
  min-height: 40px;
  margin-top: 6px;
  padding: 0 16px;
  border: 1px solid rgba(216, 184, 122, 0.42);
  border-radius: 9px;
  background: rgba(216, 184, 122, 0.1);
  color: var(--ex-gold-strong, #f1d6a0);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease;
}

.char-retry:hover,
.char-clear-query:hover {
  border-color: rgba(216, 184, 122, 0.66);
  background: rgba(216, 184, 122, 0.16);
}

.char-progress-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 6px;
}

.char-progress-reload,
.char-progress-exit {
  min-height: 40px;
  padding: 0 14px;
  border: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
  border-radius: 9px;
  background: rgba(255, 255, 255, 0.025);
  color: var(--ex-text-soft, #c3c9d2);
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease, color 0.16s ease;
}

.char-progress-reload {
  border-color: rgba(216, 184, 122, 0.42);
  background: rgba(216, 184, 122, 0.1);
  color: var(--ex-gold-strong, #f1d6a0);
}

.char-progress-reload:hover,
.char-progress-exit:hover {
  border-color: rgba(216, 184, 122, 0.62);
  background: rgba(216, 184, 122, 0.16);
  color: var(--ex-gold-strong, #f1d6a0);
}

.char-progress-empty {
  min-height: 220px;
}

/* ---------- favorites ---------- */

.char-favorites {
  margin-bottom: 12px;
  padding: 10px 12px 11px;
  border: 1px solid rgba(216, 184, 122, 0.22);
  border-radius: 12px;
  background: rgba(216, 184, 122, 0.045);
}

.char-favorites-head {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 8px;
}

.char-favorites-title {
  margin: 0;
  color: var(--ex-gold-strong, #f1d6a0);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.08em;
}

.char-favorites-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 20px;
  height: 18px;
  padding: 0 6px;
  border-radius: 999px;
  background: rgba(216, 184, 122, 0.14);
  color: var(--ex-gold, #d8b87a);
  font-size: 10.5px;
  line-height: 1;
}

.char-favorites-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.char-fav-row {
  display: inline-flex;
  align-items: stretch;
  max-width: 100%;
  min-width: 0;
  border: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
  border-radius: 10px;
  background: rgba(8, 12, 18, 0.45);
  overflow: hidden;
  transition: border-color 0.16s ease;
}

.char-fav-row:hover {
  border-color: rgba(216, 184, 122, 0.4);
}

.char-fav-main {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px 7px;
  min-width: 0;
  min-height: 40px;
  padding: 6px 9px;
  border: 0;
  background: transparent;
  color: var(--ex-text-soft, #c3c9d2);
  font-size: 12.5px;
  line-height: 1.45;
  text-align: left;
  cursor: pointer;
}

.char-fav-main:hover {
  color: var(--ex-gold-strong, #f1d6a0);
}

.char-fav-name {
  font-weight: 600;
  overflow-wrap: anywhere;
}

.char-fav-stats {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--ex-text-dim, #8c96a6);
  font-size: 11px;
  white-space: nowrap;
}

.char-fav-pending {
  color: var(--ex-gold-strong, #f1d6a0);
  font-weight: 600;
  letter-spacing: 0.02em;
}

.char-fav-row.is-pending {
  border-color: rgba(216, 184, 122, 0.3);
  border-style: dashed;
}

.char-fav-dot {
  opacity: 0.65;
}

.char-fav-remove {
  flex: 0 0 auto;
  width: 38px;
  min-height: 40px;
  display: grid;
  place-items: center;
  border: 0;
  border-left: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
  background: transparent;
  color: var(--ex-text-dim, #8c96a6);
  cursor: pointer;
  transition: color 0.16s ease, background-color 0.16s ease;
}

.char-fav-remove svg {
  width: 13px;
  height: 13px;
}

.char-fav-remove:hover {
  background: rgba(231, 160, 143, 0.1);
  color: #f0b5a5;
}

/* ---------- character list ---------- */

.char-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.char-row {
  display: flex;
  align-items: stretch;
  gap: 7px;
  min-width: 0;
}

.char-row-main {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 58px;
  padding: 8px 10px;
  border: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
  border-radius: 12px;
  background: linear-gradient(180deg, rgba(21, 28, 39, 0.8), rgba(14, 20, 29, 0.8));
  text-align: left;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease, transform 0.12s ease;
}

.char-row-main:hover {
  border-color: rgba(216, 184, 122, 0.42);
  background: linear-gradient(180deg, rgba(26, 34, 46, 0.9), rgba(16, 23, 33, 0.9));
}

.char-row-main:active {
  transform: translateY(1px);
}

.char-row.is-active .char-row-main {
  border-color: rgba(216, 184, 122, 0.5);
  background: linear-gradient(180deg, rgba(216, 184, 122, 0.11), rgba(20, 27, 37, 0.86));
}

.char-avatar {
  flex: 0 0 auto;
  width: 34px;
  height: 34px;
  display: grid;
  place-items: center;
  border: 1px solid rgba(216, 184, 122, 0.28);
  border-radius: 10px;
  background: linear-gradient(155deg, rgba(216, 184, 122, 0.16), rgba(216, 184, 122, 0.02));
  color: var(--ex-gold-strong, #f1d6a0);
  font-family: var(--ex-serif, 'Noto Serif SC', 'Source Han Serif SC', 'Songti SC', 'STSong', 'SimSun', serif);
  font-size: 14px;
  font-weight: 600;
  line-height: 1;
  overflow: hidden;
}

.char-copy {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.char-name-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 7px;
  min-width: 0;
}

.char-name {
  color: var(--ex-text, #ece6da);
  font-size: 14.5px;
  font-weight: 600;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.char-active-badge {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border: 1px solid rgba(216, 184, 122, 0.35);
  border-radius: 999px;
  background: rgba(216, 184, 122, 0.12);
  color: var(--ex-gold-strong, #f1d6a0);
  font-size: 10px;
  line-height: 1.6;
  white-space: nowrap;
}

.char-stats {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px 10px;
  color: var(--ex-text-dim, #8c96a6);
  font-size: 11.5px;
  line-height: 1.6;
}

.char-stat {
  white-space: nowrap;
}

.char-row-go {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  color: var(--ex-gold-dim, #a68b5c);
  font-size: 11px;
  line-height: 1;
  white-space: nowrap;
  transition: color 0.16s ease;
}

.char-row-go svg {
  width: 14px;
  height: 14px;
}

.char-row-main:hover .char-row-go {
  color: var(--ex-gold-strong, #f1d6a0);
}

.char-appear-btn {
  flex: 0 0 auto;
  min-width: 68px;
  min-height: 44px;
  padding: 0 9px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  border: 1px solid rgba(216, 184, 122, 0.3);
  border-radius: 12px;
  background: rgba(216, 184, 122, 0.06);
  color: var(--ex-gold-strong, #f1d6a0);
  font-size: 11.5px;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: color 0.16s ease, border-color 0.16s ease, background-color 0.16s ease;
}

.char-appear-btn svg {
  width: 15px;
  height: 15px;
  flex: 0 0 auto;
}

.char-appear-btn:hover {
  border-color: rgba(216, 184, 122, 0.58);
  background: rgba(216, 184, 122, 0.13);
  color: var(--ex-gold-strong, #f1d6a0);
}

.char-fav-btn {
  flex: 0 0 auto;
  min-width: 68px;
  min-height: 44px;
  padding: 0 9px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  border: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
  border-radius: 12px;
  background: rgba(13, 19, 28, 0.72);
  color: var(--ex-text-dim, #8c96a6);
  font-size: 11.5px;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: color 0.16s ease, border-color 0.16s ease, background-color 0.16s ease;
}

.char-fav-btn svg {
  width: 14px;
  height: 14px;
  flex: 0 0 auto;
}

.char-fav-btn:hover {
  border-color: rgba(216, 184, 122, 0.45);
  color: var(--ex-gold-strong, #f1d6a0);
}

.char-fav-btn.is-fav {
  border-color: rgba(216, 184, 122, 0.46);
  background: rgba(216, 184, 122, 0.12);
  color: var(--ex-gold-strong, #f1d6a0);
  font-weight: 600;
}

/* ---------- footer / pagination ---------- */

.char-foot {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 10px 20px 12px;
  border-top: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
}

.char-total {
  color: var(--ex-text-dim, #8c96a6);
  font-size: 12px;
  line-height: 1.6;
}

.char-pagination {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.char-page-info {
  padding: 0 4px;
  color: var(--ex-text-soft, #c3c9d2);
  font-size: 12px;
  line-height: 1.6;
  white-space: nowrap;
}

.char-page-btn {
  width: 40px;
  height: 40px;
  display: grid;
  place-items: center;
  border: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
  border-radius: 10px;
  background: rgba(19, 26, 37, 0.7);
  color: var(--ex-text-soft, #c3c9d2);
  cursor: pointer;
  transition: border-color 0.16s ease, color 0.16s ease, background-color 0.16s ease;
}

.char-page-btn svg {
  width: 16px;
  height: 16px;
}

.char-page-btn:hover:not(:disabled) {
  border-color: rgba(216, 184, 122, 0.5);
  background: rgba(216, 184, 122, 0.1);
  color: var(--ex-gold-strong, #f1d6a0);
}

.char-page-btn:disabled {
  opacity: 0.35;
  cursor: default;
}

/* ---------- responsive (mobile bottom sheet) ---------- */

@media (max-width: 720px) {
  .char-backdrop {
    align-items: flex-end;
    padding: 0;
    overflow: hidden;
  }

  .char-dialog {
    width: 100%;
    max-height: 90vh;
    max-height: 90dvh;
    border-radius: 20px 20px 0 0;
    border-bottom: 0;
    animation: char-sheet-in 0.2s ease-out;
  }

  @keyframes char-sheet-in {
    from {
      transform: translateY(18px);
      opacity: 0;
    }
    to {
      transform: translateY(0);
      opacity: 1;
    }
  }

  .char-head {
    padding: 12px 12px 8px 16px;
  }

  .char-title {
    font-size: 18px;
  }

  .char-close {
    margin-top: -8px;
  }

  .char-toolbar {
    padding: 10px 12px;
    gap: 6px;
  }

  .char-search-form {
    flex: 1 1 100%;
    min-height: 46px;
  }

  .char-search-input {
    height: 44px;
    font-size: 16px;
  }

  .char-search-clear {
    width: 40px;
    height: 40px;
  }

  .char-scope {
    flex: 1 1 100%;
    text-align: left;
    padding: 0 2px;
  }

  .char-body {
    padding: 10px 12px 12px;
  }

  .char-fav-main {
    min-height: 44px;
  }

  .char-fav-remove {
    width: 42px;
    min-height: 44px;
  }

  .char-row {
    gap: 6px;
  }

  .char-row-main {
    gap: 8px;
    min-height: 60px;
    padding: 8px 9px;
  }

  .char-avatar {
    width: 32px;
    height: 32px;
    font-size: 13px;
  }

  .char-fav-btn {
    min-width: 62px;
    padding: 0 8px;
  }

  .char-appear-btn {
    min-width: 62px;
    padding: 0 8px;
  }

  .char-foot {
    padding: 8px 12px calc(10px + env(safe-area-inset-bottom, 0px));
  }

  .char-page-btn {
    width: 44px;
    height: 44px;
  }

  .char-retry,
  .char-clear-query,
  .char-progress-reload,
  .char-progress-exit {
    min-height: 44px;
  }
}

@media (max-width: 480px) {
  .char-row-go-text {
    display: none;
  }

  .char-row-go {
    padding-left: 1px;
  }

  .char-appear-text {
    display: none;
  }

  .char-appear-btn {
    min-width: 44px;
    width: 44px;
    padding: 0;
  }

  .char-appear-btn svg {
    width: 16px;
    height: 16px;
  }

  .char-fav-btn svg {
    width: 15px;
    height: 15px;
  }

  .char-stats {
    gap: 1px 8px;
    font-size: 11px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .char-backdrop *,
  .char-backdrop *::before,
  .char-backdrop *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
  }
}
</style>
