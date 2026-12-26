<script setup lang="ts">
/**
 * AppearanceList.vue
 *
 * 角色档案内的「按任务浏览」独立视图：
 *  - GET/POST /api/story/appearances?speaker=&page=&chapter=，每页 20 个任务
 *  - 按目录首次出场顺序展示（API 保证升序），行内标明目录顺序（跨页连续）与首句位置；
 *  - 点击任务行 emit('read', { questId, beat })，beat 为零基首句位置，由 Explore/App 精确跳读；
 *  - 与「只看已完成」进度严格对齐：未就绪/释放不一致不发请求、不展示旧内容；限定模式仅 POST；
 *  - 所有请求以 seq + AbortController 去竞态，范围/角色/章节变更时先清空旧内容再重查。
 *
 * 本组件只负责出场任务视图；角色列表、关注与弹层外框由 CharacterBrowser.vue 负责。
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
import {
  CHARACTER_PAGE_SIZE,
  CharacterApiError,
  buildAppearancesRequest,
  isInvalidProgressError,
  isRecord,
  isStaleReleaseError,
  readCharacterApiError,
  safeReleaseToken,
  toNonNegativeInt,
  toPositiveInt,
  useCharacterProgressScope,
  validateAppearancesResponse,
  type AppearanceItem,
  type AppearancesResponse,
  type ApiRequestSpec,
} from './characterApi'
import { ensureStoryCatalog, storyStore } from './storyBridge'

const props = withDefaults(
  defineProps<{
    endpoint: string
    speaker: string
    chapter?: number | null
    chapterLabel?: string
  }>(),
  {
    chapter: null,
    chapterLabel: '',
  },
)

const emit = defineEmits<{
  (e: 'read', payload: { questId: number; beat: number; linkRelease?: string }): void
  (e: 'back'): void
}>()

const DEFAULT_TIMEOUT_MS = 15_000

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

const panelRef = ref<HTMLElement | null>(null)
const bodyRef = ref<HTMLElement | null>(null)
const backBtnRef = ref<HTMLButtonElement | null>(null)

const page = ref(1)
const items = ref<AppearanceItem[]>([])
const total = ref(0)
const release = ref('')
const version = ref('')
const loading = ref(true)
const error = ref<{ title: string; detail: string; kind: 'normal' | 'progress' } | null>(null)

let requestSeq = 0
let abortController: AbortController | null = null
let staleAutoReloaded = false

const speakerName = computed(() => props.speaker.trim())
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / CHARACTER_PAGE_SIZE)))

/* ==========================================================================
 * Copy / labels
 * ========================================================================== */

function formatChapterLabel(chapterId: number, chapterTitle: string): string {
  const title = chapterTitle.trim() || '未命名章节'
  return chapterId >= 10000 ? `分类篇 · ${title}` : `第 ${chapterId} 章 · ${title}`
}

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
    return '只看已完成模式需要先成功载入剧情目录；载入后会自动显示已完成范围内的出场任务。'
  }
  return '需要先成功载入剧情目录；请稍候，或退出只看已完成后重试。'
})

const emptyTitle = computed(() => {
  if (completedOnly.value) {
    if (completedIds.value.length === 0) return '已完成范围内还没有可查看的出场任务'
    return '已完成范围内没有可查看的出场任务'
  }
  return '没有找到出场任务'
})

const emptyDesc = computed(() => {
  if (completedOnly.value) {
    if (completedIds.value.length === 0) {
      return '当前还没有标记任何已完成任务。请先退出只看已完成，在剧情目录或检索结果中把看过的任务标记为完成。'
    }
    if (props.chapter !== null) {
      return `在已完成的 ${completedIds.value.length} 个任务中，该角色在当前章节范围内没有可展示的出场任务；可以切换章节范围，或退出只看已完成查看全部内容。`
    }
    return `在已完成的 ${completedIds.value.length} 个任务中，该角色没有可展示的出场任务；可以退出只看已完成查看全部内容。`
  }
  if (props.chapter !== null) return '该角色在当前章节范围内没有可展示的出场任务，可以切换章节后再试。'
  return '当前索引暂无可展示的出场任务。'
})

const footerSummary = computed(() => {
  if (progressBlocked.value) return '只看已完成 · 等待目录载入'
  if (loading.value) return '正在读取出场任务…'
  if (error.value) return '出场任务未载入'
  if (completedOnly.value) return `只看已完成 · 共 ${total.value} 个出场任务`
  return `共 ${total.value} 个出场任务`
})

function appearanceOrder(index: number): number {
  return (page.value - 1) * CHARACTER_PAGE_SIZE + index + 1
}

function rowAriaLabel(item: AppearanceItem, index: number): string {
  const order = appearanceOrder(index)
  const name = item.questName.trim() || `#${item.questId}`
  return `按目录第 ${order} 场跳读「${name}」，从第 ${item.beat + 1} 行开始`
}

/* ==========================================================================
 * Fetch / race handling
 * ========================================================================== */

function invalidatePending(): void {
  requestSeq += 1
  if (abortController) {
    abortController.abort()
    abortController = null
  }
}

function buildRequest(targetPage: number): ApiRequestSpec {
  return buildAppearancesRequest(props.endpoint, {
    speaker: speakerName.value,
    page: targetPage,
    chapter: props.chapter,
    progress: {
      completedOnly: completedOnly.value,
      boundRelease: boundRelease.value,
      completedIds: completedIds.value,
    },
  })
}

function clearData(): void {
  items.value = []
  total.value = 0
  release.value = ''
  version.value = ''
  error.value = null
}

/**
 * 限定模式响应落地前被校验拒绝：清空旧行/统计并提示范围错误（不自动重载、不回退 GET）。
 */
function rejectLimitedAppearanceScope(detail: string): void {
  clearData()
  loading.value = false
  error.value = { title: '已完成范围无效', detail, kind: 'progress' }
}

async function fetchPage(targetPage: number): Promise<void> {
  const safeTarget = Math.max(1, Math.floor(Number(targetPage) || 1))
  if (completedOnly.value && !progressScopeReady.value) {
    invalidatePending()
    clearData()
    loading.value = false
    return
  }
  if (!speakerName.value) {
    invalidatePending()
    clearData()
    loading.value = false
    error.value = {
      title: '出场查询条件有误',
      detail: '缺少角色名，无法读取出场任务。',
      kind: 'normal',
    }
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
  }, DEFAULT_TIMEOUT_MS)

  // 先清空旧内容/错误/统计，渲染层只显示 loading，避免旧范围闪现。
  clearData()
  loading.value = true

  try {
    // 记录本次请求是否为限定 POST 以及发起时的范围签名；响应落地前重新核对。
    const requestLimited = completedOnly.value
    const requestScopeSignature = scopeSignature.value
    const spec = buildRequest(safeTarget)
    const response = await fetch(spec.url, {
      ...spec.init,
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
    const parsed: AppearancesResponse | null = validateAppearancesResponse(payload)
    if (!parsed) throw new CharacterApiError(0, 'invalid payload', 'invalid_payload')

    // 限定模式 200 响应落地前重新校验：当前范围仍 ready、manifest/bound 未变、
    // 响应 release 与当前绑定/目录一致，且返回的每个 questId 都在允许范围内。
    // 旧 release / 越界任务一律拒绝整包响应，不渲染旧行、不自动 force reload、
    // 不回退 GET；普通模式完全不受影响。
    if (requestLimited) {
      if (!completedOnly.value) return
      if (!progressScopeReady.value) {
        rejectLimitedAppearanceScope('当前已完成范围未就绪；请重新载入目录后再试，或退出只看已完成。')
        return
      }
      if (scopeSignature.value !== requestScopeSignature) return
      if (parsed.release !== manifestRelease.value || parsed.release !== boundRelease.value) {
        rejectLimitedAppearanceScope(
          '出场任务版本与当前剧情目录不一致；请重新载入目录后再试，或退出只看已完成。',
        )
        return
      }
      if (parsed.items.some((item) => !progress.allows(item.questId))) {
        rejectLimitedAppearanceScope(
          '出场任务包含当前已完成范围之外的任务；请重新载入目录后再试，或退出只看已完成。',
        )
        return
      }
    } else if (completedOnly.value) {
      // 普通 GET 在途期间切到限定：旧响应不落地，由 scope watcher 的 POST 查询接管。
      return
    }

    // 范围变化后当前页可能超过新末页：回退到新的末页再取一次。
    const lastPage = Math.max(1, Math.ceil(parsed.total / CHARACTER_PAGE_SIZE))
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
    loading.value = false
  } catch (caught) {
    if (seq !== requestSeq) return
    if (timedOut) {
      loading.value = false
      error.value = {
        title: '出场任务加载失败',
        detail: '出场任务服务响应较慢，请稍后重试。',
        kind: 'normal',
      }
      return
    }
    if (controller.signal.aborted) return
    loading.value = false
    if (caught instanceof CharacterApiError) {
      const serverMessage = caught.message
      if (completedOnly.value && isStaleReleaseError(caught)) {
        if (!staleAutoReloaded) {
          staleAutoReloaded = true
          clearData()
          // 仅重载目录一次；目录 loading→ready / 新 release 绑定后由 scope watcher
          // 自动用当前 page 重发 POST（绝不 GET 回退）。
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
      if (completedOnly.value && isInvalidProgressError(caught)) {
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
          title: '出场查询条件有误',
          detail: serverMessage || '请检查角色名或章节范围后再试。',
          kind: 'normal',
        }
      } else if (caught.status === 503) {
        error.value = {
          title: '出场任务暂时不可用',
          detail: serverMessage || '出场任务服务暂时不可用，台词检索与角色列表仍可正常使用。',
          kind: 'normal',
        }
      } else if (caught.status === 404 || caught.status === 405) {
        error.value = {
          title: '出场任务暂时不可用',
          detail: '当前服务尚未提供出场任务接口，台词检索仍可正常使用。',
          kind: 'normal',
        }
      } else {
        error.value = {
          title: '出场任务加载失败',
          detail: serverMessage || '请稍后重试；如果持续失败，可以稍后再回来看看。',
          kind: 'normal',
        }
      }
    } else {
      error.value = {
        title: '出场任务加载失败',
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

function retryLoad(): void {
  void fetchPage(page.value)
}

function reloadProgressCatalog(): void {
  if (storyStore.status === 'loading') return
  invalidatePending()
  clearData()
  loading.value = false
  void ensureStoryCatalog({ force: true }).catch(() => undefined)
}

function exitCompletedOnly(): void {
  progress.setEnabled(false)
}

function goToPage(target: number): void {
  if (loading.value || error.value || progressBlocked.value) return
  const next = Math.min(Math.max(1, Math.floor(Number(target) || 1)), totalPages.value)
  if (next === page.value) return
  page.value = next
  if (bodyRef.value) bodyRef.value.scrollTop = 0
  void fetchPage(next)
}

function requestBack(): void {
  emit('back')
}

function jumpTo(item: AppearanceItem): void {
  if (completedOnly.value) {
    if (!progressScopeReady.value || !progress.allows(item.questId)) return
  }
  const questId = toPositiveInt(item.questId)
  const beat = toNonNegativeInt(item.beat)
  if (questId === null || beat === null) return
  // 来源版本取本次出场响应的 release（beat 所属版本），绝不用当前 manifest 覆盖。
  const sourceRelease = safeReleaseToken(release.value)
  if (completedOnly.value) {
    if (
      !sourceRelease ||
      sourceRelease !== manifestRelease.value ||
      sourceRelease !== boundRelease.value
    ) {
      return
    }
  }
  const payload: { questId: number; beat: number; linkRelease?: string } = { questId, beat }
  if (sourceRelease) payload.linkRelease = sourceRelease
  emit('read', payload)
}

/* ==========================================================================
 * Reactivity: scope / speaker / chapter
 * ========================================================================== */

watch(completedOnly, () => {
  staleAutoReloaded = false
})

let lastScopeSignature = scopeSignature.value
watch(scopeSignature, (signature) => {
  if (signature === lastScopeSignature) return
  lastScopeSignature = signature
  invalidatePending()
  clearData()
  loading.value = false
  if (progressBlocked.value) return
  void fetchPage(page.value)
})

watch(
  () => [props.speaker, props.chapter] as const,
  () => {
    invalidatePending()
    clearData()
    loading.value = false
    page.value = 1
    if (bodyRef.value) bodyRef.value.scrollTop = 0
    if (progressBlocked.value) return
    void fetchPage(1)
  },
)

onMounted(async () => {
  void fetchPage(1)
  await nextTick()
  backBtnRef.value?.focus({ preventScroll: true })
})

onDeactivated(() => {
  invalidatePending()
})

onBeforeUnmount(() => {
  invalidatePending()
})
</script>

<template>
  <div
    ref="panelRef"
    class="appearance-panel"
    data-testid="appearance-panel"
    role="region"
    aria-labelledby="appearance-title"
    :data-speaker="speakerName"
    :data-page="page"
    :data-total="total"
    :data-release="release"
    :data-version="version"
    :data-progress-release="boundRelease"
    :data-manifest-release="manifestRelease"
    :data-progress-scope-ready="progressScopeReady ? 'true' : 'false'"
    :data-completed-only="completedOnly ? 'true' : 'false'"
  >
    <div class="appearance-toolbar">
      <button
        ref="backBtnRef"
        type="button"
        class="appearance-back"
        data-testid="appearance-back"
        aria-label="返回角色列表"
        @click="requestBack"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
          <path d="M19 12H5m6-6-6 6 6 6" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
        <span>返回角色列表</span>
      </button>
      <div class="appearance-heading">
        <p class="appearance-kicker">APPEARANCES</p>
        <h3 id="appearance-title" class="appearance-title">
          按任务浏览
          <span class="appearance-character">{{ speakerName }}</span>
        </h3>
      </div>
    </div>

    <div class="appearance-subbar">
      <span class="appearance-scope">{{ scopeText }}</span>
      <span class="appearance-order-note">按目录首次出场顺序排列</span>
    </div>

    <div ref="bodyRef" class="appearance-body" :aria-busy="loading ? 'true' : 'false'">
      <div v-if="loading" class="appearance-loading" role="status">
        <span class="appearance-spinner" aria-hidden="true"></span>
        <span>正在读取出场任务…</span>
      </div>

      <div
        v-else-if="progressBlocked"
        class="appearance-empty appearance-progress-empty"
        data-testid="appearance-progress-empty"
        role="status"
      >
        <span class="appearance-state-icon" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
            <circle cx="10.8" cy="10.8" r="6.3" />
            <path d="m15.6 15.6 4.2 4.2M8.6 10.8h4.4" stroke-linecap="round" />
          </svg>
        </span>
        <p class="appearance-empty-title">{{ progressBlockedTitle }}</p>
        <p class="appearance-empty-desc">{{ progressBlockedDesc }}</p>
        <div class="appearance-progress-actions">
          <button
            type="button"
            class="appearance-progress-reload"
            data-testid="appearance-progress-reload"
            @click="reloadProgressCatalog"
          >
            重新载入目录
          </button>
          <button
            type="button"
            class="appearance-progress-exit"
            data-testid="appearance-progress-exit"
            @click="exitCompletedOnly"
          >
            退出只看已完成
          </button>
        </div>
      </div>

      <div v-else-if="error" class="appearance-error" data-testid="appearance-error" role="alert">
        <span class="appearance-state-icon" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
            <path d="M12 3.5 21 19H3L12 3.5Z" stroke-linejoin="round" />
            <path d="M12 9.5v4.2" stroke-linecap="round" />
            <circle cx="12" cy="16.2" r=".9" fill="currentColor" stroke="none" />
          </svg>
        </span>
        <p class="appearance-error-title">{{ error.title }}</p>
        <p class="appearance-error-desc">{{ error.detail }}</p>
        <div v-if="error.kind === 'progress'" class="appearance-progress-actions">
          <button
            type="button"
            class="appearance-progress-reload"
            data-testid="appearance-progress-reload"
            @click="reloadProgressCatalog"
          >
            重新载入目录
          </button>
          <button
            type="button"
            class="appearance-progress-exit"
            data-testid="appearance-progress-exit"
            @click="exitCompletedOnly"
          >
            退出只看已完成
          </button>
        </div>
        <button
          v-else
          type="button"
          class="appearance-retry"
          data-testid="appearance-retry"
          @click="retryLoad"
        >
          重新载入
        </button>
      </div>

      <div
        v-else-if="items.length === 0"
        class="appearance-empty"
        data-testid="appearance-empty"
        role="status"
      >
        <span class="appearance-state-icon" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
            <path d="M4.5 5.5c2.6-.9 5.1-.7 7.5.8 2.4-1.5 4.9-1.7 7.5-.8v12c-2.6-.9-5.1-.7-7.5.8-2.4-1.5-4.9-1.7-7.5-.8v-12Z" stroke-linejoin="round" />
            <path d="M9.5 12h5" stroke-linecap="round" />
          </svg>
        </span>
        <p class="appearance-empty-title">{{ emptyTitle }}</p>
        <p class="appearance-empty-desc">{{ emptyDesc }}</p>
        <div v-if="completedOnly" class="appearance-progress-actions">
          <button
            type="button"
            class="appearance-progress-exit"
            data-testid="appearance-progress-exit"
            @click="exitCompletedOnly"
          >
            退出只看已完成
          </button>
        </div>
      </div>

      <template v-else>
        <ul class="appearance-list" aria-label="角色出场任务，按目录顺序排列">
          <li
            v-for="(item, index) in items"
            :key="item.questId"
            class="appearance-row-item"
            :data-order="appearanceOrder(index)"
            :data-quest-id="item.questId"
            :data-beat="item.beat"
            :data-chapter-id="item.chapterId"
            :data-release="release"
          >
            <button
              type="button"
              class="appearance-row"
              data-testid="appearance-item"
              :aria-label="rowAriaLabel(item, index)"
              :title="`按目录第 ${appearanceOrder(index)} 场：从第 ${item.beat + 1} 行开始跳读`"
              @click="jumpTo(item)"
            >
              <span class="appearance-order">目录第 {{ appearanceOrder(index) }} 场</span>
              <span class="appearance-copy">
                <span class="appearance-quest-line">
                  <span class="appearance-quest-name">{{ item.questName || '未命名任务' }}</span>
                  <span class="appearance-quest-id">#{{ item.questId }}</span>
                </span>
                <span class="appearance-meta">
                  <span class="appearance-chapter">{{ formatChapterLabel(item.chapterId, item.chapterTitle) }}</span>
                  <span class="appearance-stats">
                    <span class="appearance-lines">台词 {{ item.lines }}</span>
                    <span class="appearance-dot" aria-hidden="true">·</span>
                    <span class="appearance-beat">首句：第 {{ item.beat + 1 }} 行</span>
                  </span>
                </span>
              </span>
              <span class="appearance-go" aria-hidden="true">
                <span class="appearance-go-text">从首句跳读</span>
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                  <path d="M5 12h13m0 0-5-5m5 5-5 5" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </span>
            </button>
          </li>
        </ul>
      </template>
    </div>

    <footer class="appearance-foot">
      <span
        class="appearance-total"
        data-testid="appearance-total"
        role="status"
        aria-live="polite"
      >{{ footerSummary }}</span>
      <nav
        v-if="!loading && !error && !progressBlocked && total > CHARACTER_PAGE_SIZE"
        class="appearance-pagination"
        aria-label="出场任务分页"
      >
        <button
          type="button"
          class="appearance-page-btn appearance-page-prev"
          data-testid="appearance-prev"
          :disabled="page <= 1 || loading"
          aria-label="上一页"
          title="上一页"
          @click="goToPage(page - 1)"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="m14 6-6 6 6 6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
        <span class="appearance-page-info">第 {{ page }} / {{ totalPages }} 页</span>
        <button
          type="button"
          class="appearance-page-btn appearance-page-next"
          data-testid="appearance-next"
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
  </div>
</template>

<style scoped>
.appearance-panel {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  color: var(--ex-text, #ece6da);
  font-family: var(--ex-sans, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans SC', system-ui, -apple-system, sans-serif);
  text-align: left;
  -webkit-text-size-adjust: 100%;
  text-size-adjust: 100%;
}

.appearance-panel,
.appearance-panel *,
.appearance-panel *::before,
.appearance-panel *::after {
  box-sizing: border-box;
}

.appearance-panel :where(button, input) {
  font: inherit;
  color: inherit;
}

.appearance-panel button {
  -webkit-tap-highlight-color: transparent;
}

.appearance-panel button:focus-visible {
  outline: 2px solid var(--ex-gold-strong, #f1d6a0);
  outline-offset: 2px;
}

.appearance-toolbar {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 14px;
  padding: 10px 20px;
  border-bottom: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
}

.appearance-back {
  flex: 0 0 auto;
  min-height: 40px;
  padding: 0 11px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  border: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
  border-radius: 10px;
  background: rgba(13, 19, 28, 0.62);
  color: var(--ex-text-soft, #c3c9d2);
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color 0.16s ease, color 0.16s ease, background-color 0.16s ease;
}

.appearance-back svg {
  width: 15px;
  height: 15px;
  flex: 0 0 auto;
}

.appearance-back:hover {
  border-color: rgba(216, 184, 122, 0.5);
  background: rgba(216, 184, 122, 0.08);
  color: var(--ex-gold-strong, #f1d6a0);
}

.appearance-heading {
  min-width: 0;
  flex: 1 1 auto;
}

.appearance-kicker {
  margin: 0 0 1px;
  color: var(--ex-gold-dim, #a68b5c);
  font-size: 9.5px;
  font-weight: 600;
  letter-spacing: 0.22em;
}

.appearance-title {
  margin: 0;
  color: #f5f0e5;
  font-family: var(--ex-serif, 'Noto Serif SC', 'Source Han Serif SC', 'Songti SC', 'STSong', 'SimSun', serif);
  font-size: 17px;
  font-weight: 600;
  letter-spacing: 0.03em;
  line-height: 1.35;
  overflow-wrap: anywhere;
}

.appearance-character {
  color: var(--ex-gold-strong, #f1d6a0);
  font-weight: 600;
}

.appearance-subbar {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 4px 12px;
  padding: 7px 20px 8px;
  border-bottom: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
  color: var(--ex-text-dim, #8c96a6);
  font-size: 11.5px;
  line-height: 1.6;
}

.appearance-scope {
  overflow-wrap: anywhere;
}

.appearance-order-note {
  color: var(--ex-gold-dim, #a68b5c);
  letter-spacing: 0.02em;
  white-space: nowrap;
}

.appearance-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 12px 20px 14px;
}

/* ---------- loading / states ---------- */

.appearance-loading,
.appearance-error,
.appearance-empty {
  min-height: 220px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 24px 12px;
  text-align: center;
}

.appearance-loading {
  color: var(--ex-text-dim, #8c96a6);
  font-size: 13px;
  line-height: 1.7;
}

.appearance-spinner {
  width: 26px;
  height: 26px;
  border: 3px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
  border-top-color: var(--ex-gold, #d8b87a);
  border-radius: 50%;
  animation: appearance-spin 0.8s linear infinite;
}

@keyframes appearance-spin {
  100% {
    transform: rotate(360deg);
  }
}

.appearance-state-icon {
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

.appearance-state-icon svg {
  width: 21px;
  height: 21px;
}

.appearance-error-title,
.appearance-empty-title {
  margin: 0;
  color: #f3eee4;
  font-family: var(--ex-serif, 'Noto Serif SC', 'Source Han Serif SC', 'Songti SC', 'STSong', 'SimSun', serif);
  font-size: 16px;
  font-weight: 600;
  letter-spacing: 0.03em;
  line-height: 1.5;
}

.appearance-error-desc,
.appearance-empty-desc {
  max-width: 460px;
  margin: 0;
  color: var(--ex-text-dim, #8c96a6);
  font-size: 12.5px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}

.appearance-retry,
.appearance-progress-reload,
.appearance-progress-exit {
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

.appearance-retry,
.appearance-progress-reload {
  margin-top: 4px;
  border-color: rgba(216, 184, 122, 0.42);
  background: rgba(216, 184, 122, 0.1);
  color: var(--ex-gold-strong, #f1d6a0);
}

.appearance-retry:hover,
.appearance-progress-reload:hover,
.appearance-progress-exit:hover {
  border-color: rgba(216, 184, 122, 0.64);
  background: rgba(216, 184, 122, 0.16);
  color: var(--ex-gold-strong, #f1d6a0);
}

.appearance-progress-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 5px;
}

/* ---------- list rows ---------- */

.appearance-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.appearance-row-item {
  margin: 0;
  padding: 0;
}

.appearance-row {
  width: 100%;
  min-height: 62px;
  padding: 9px 11px;
  display: flex;
  align-items: center;
  gap: 10px;
  border: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
  border-radius: 12px;
  background: linear-gradient(180deg, rgba(21, 28, 39, 0.82), rgba(14, 20, 29, 0.82));
  text-align: left;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease, transform 0.12s ease;
}

.appearance-row:hover {
  border-color: rgba(216, 184, 122, 0.44);
  background: linear-gradient(180deg, rgba(26, 34, 46, 0.92), rgba(16, 23, 33, 0.92));
}

.appearance-row:active {
  transform: translateY(1px);
}

.appearance-order {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 28px;
  padding: 2px 8px;
  border: 1px solid rgba(216, 184, 122, 0.28);
  border-radius: 8px;
  background: rgba(216, 184, 122, 0.07);
  color: var(--ex-gold-strong, #f1d6a0);
  font-size: 10.5px;
  font-weight: 600;
  line-height: 1.4;
  letter-spacing: 0.02em;
  white-space: nowrap;
}

.appearance-copy {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.appearance-quest-line {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 2px 7px;
  min-width: 0;
}

.appearance-quest-name {
  color: var(--ex-text, #ece6da);
  font-size: 14.5px;
  font-weight: 600;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.appearance-quest-id {
  color: var(--ex-text-dim, #8c96a6);
  font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace;
  font-size: 10.5px;
  white-space: nowrap;
}

.appearance-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px 10px;
  color: var(--ex-text-dim, #8c96a6);
  font-size: 11.5px;
  line-height: 1.65;
}

.appearance-chapter {
  overflow-wrap: anywhere;
}

.appearance-stats {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px 6px;
  color: var(--ex-text-soft, #c3c9d2);
}

.appearance-dot {
  opacity: 0.6;
}

.appearance-go {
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

.appearance-go svg {
  width: 14px;
  height: 14px;
}

.appearance-row:hover .appearance-go {
  color: var(--ex-gold-strong, #f1d6a0);
}

/* ---------- footer ---------- */

.appearance-foot {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 10px 20px 12px;
  border-top: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
}

.appearance-total {
  color: var(--ex-text-dim, #8c96a6);
  font-size: 12px;
  line-height: 1.6;
}

.appearance-pagination {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.appearance-page-info {
  padding: 0 4px;
  color: var(--ex-text-soft, #c3c9d2);
  font-size: 12px;
  line-height: 1.6;
  white-space: nowrap;
}

.appearance-page-btn {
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

.appearance-page-btn svg {
  width: 16px;
  height: 16px;
}

.appearance-page-btn:hover:not(:disabled) {
  border-color: rgba(216, 184, 122, 0.5);
  background: rgba(216, 184, 122, 0.1);
  color: var(--ex-gold-strong, #f1d6a0);
}

.appearance-page-btn:disabled {
  opacity: 0.35;
  cursor: default;
}

@media (max-width: 720px) {
  .appearance-toolbar {
    padding: 9px 12px;
    gap: 7px 10px;
  }

  .appearance-title {
    font-size: 15.5px;
  }

  .appearance-subbar {
    padding: 6px 12px 7px;
  }

  .appearance-body {
    padding: 10px 12px 12px;
  }

  .appearance-foot {
    padding: 8px 12px calc(10px + env(safe-area-inset-bottom, 0px));
  }

  .appearance-back {
    min-height: 44px;
  }

  .appearance-page-btn {
    width: 44px;
    height: 44px;
  }

  .appearance-retry,
  .appearance-progress-reload,
  .appearance-progress-exit {
    min-height: 44px;
  }

  .appearance-row {
    min-height: 64px;
    padding: 9px 10px;
    gap: 8px;
  }
}

@media (max-width: 480px) {
  .appearance-go-text {
    display: none;
  }

  .appearance-go {
    padding-left: 1px;
  }

  .appearance-order {
    min-height: 26px;
    padding: 2px 6px;
    font-size: 10px;
  }

  .appearance-quest-name {
    font-size: 14px;
  }

  .appearance-meta {
    font-size: 11px;
    gap: 1px 7px;
  }

  .appearance-stats {
    gap: 1px 5px;
  }

  .appearance-order-note {
    white-space: normal;
  }
}

@media (prefers-reduced-motion: reduce) {
  .appearance-panel *,
  .appearance-panel *::before,
  .appearance-panel *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
  }
}
</style>
