// App.vue
<template>
  <router-view v-slot="{ Component }">
    <keep-alive>
      <component :is="Component" v-on="pageListeners" />
    </keep-alive>
  </router-view>
  <template v-if="storySession.visible && storySession.questId !== undefined">
    <StoryReader
      :key="readerKey"
      :quest-id="storySession.questId"
      :target-text="storySession.targetText"
      :beat="storySession.beat"
      :link-release="storySession.linkRelease"
      @close="handleReaderClose"
    />
    <div v-if="readerLoadFailed" class="story-reader-error" role="alert">
      <div class="story-reader-error-card">
        <p class="story-reader-error-kicker">{{ appUi.readerLoadFailedTitle }}</p>
        <h2 class="story-reader-error-title">{{ appUi.readerLoadFailedHeading }}</h2>
        <p class="story-reader-error-desc">{{ appUi.readerLoadFailedDesc }}</p>
        <div class="story-reader-error-actions">
          <button type="button" class="story-reader-error-btn is-primary" @click="retryReaderLoad">
            {{ appUi.retry }}
          </button>
          <button type="button" class="story-reader-error-btn" @click="handleReaderClose">
            {{ appUi.close }}
          </button>
        </div>
      </div>
    </div>
  </template>
</template>

<script lang="ts" setup>
import {
  computed,
  defineAsyncComponent,
  defineComponent,
  h,
  provide,
  reactive,
  ref,
  watch,
} from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type { RouteLocationRaw } from 'vue-router'
import { useI18n } from 'vue-i18n'
import {
  STORY_OPEN_KEY,
  STORY_RELEASE_RE,
  formatStoryHash,
  parseStoryHash,
  type StoryHashTarget,
  type StoryOpenRequest,
} from './storyBridge'

const EXPLORE_ROUTE_NAME = 'Explore'
const STORY_ROUTE_NAME = 'Story'
const COMPARE_ROUTE_NAME = 'Compare'
const UPDATE_LOG_ROUTE_NAME = 'UpdateLog'
const EXPLORE_CANVAS_BG = '#0b1016'
const DEFAULT_CANVAS_BG = 'var(--ep-bg-color, #f5f7fa)'

const route = useRoute()
const router = useRouter()
const { locale } = useI18n()

/**
 * 画布背景：Explore/阅读器为深色沉浸页，如果只给 .ex 上背景，html/body 仍是透明的
 * 默认白画布；平滑滚动、快速滚动或 overscroll 时新暴露区域可能闪白/截图出现白块。
 * 按路由给 html/body 设置不透明画布背景（Compare/日志页用 Element Plus 主题底色）。
 */
function setCanvasBackground(value: string): void {
  if (typeof document === 'undefined') return
  document.documentElement.style.backgroundColor = value
  document.body.style.backgroundColor = value
}

function canvasBackgroundForRoute(name: unknown): string | null {
  if (
    name === EXPLORE_ROUTE_NAME ||
    name === STORY_ROUTE_NAME ||
    name === COMPARE_ROUTE_NAME
  ) {
    return EXPLORE_CANVAS_BG
  }
  if (name === UPDATE_LOG_ROUTE_NAME) return DEFAULT_CANVAS_BG
  return null
}

if (typeof window !== 'undefined' && typeof document !== 'undefined') {
  // 路由就绪前先按当前 hash 定画布，避免首帧白底（默认进入 Explore，深色）
  const initialHash = window.location.hash || ''
  if (initialHash.startsWith('#/log')) {
    setCanvasBackground(DEFAULT_CANVAS_BG)
  } else {
    setCanvasBackground(EXPLORE_CANVAS_BG)
  }
}

const appUi = computed(() => {
  const zh = String(locale.value || '').toLowerCase().startsWith('zh')
  return zh
    ? {
        readerLoading: '正在载入剧情阅读器…',
        readerLoadFailedTitle: '剧情阅读',
        readerLoadFailedHeading: '阅读器载入失败',
        readerLoadFailedDesc: '剧情阅读组件未能正常载入，搜索与其它功能不受影响。',
        retry: '重试',
        close: '关闭',
      }
    : {
        readerLoading: 'Loading story reader…',
        readerLoadFailedTitle: 'Story',
        readerLoadFailedHeading: 'Could not load the reader',
        readerLoadFailedDesc: 'The story reader failed to load. Search and other features are unaffected.',
        retry: 'Retry',
        close: 'Close',
      }
})

const ReaderLoading = defineComponent({
  name: 'StoryReaderLoading',
  setup() {
    return () =>
      h(
        'div',
        {
          class: 'story-reader-boot',
          role: 'status',
          'aria-live': 'polite',
          'aria-label': appUi.value.readerLoading,
          style:
            'position:fixed;inset:0;z-index:3000;display:flex;align-items:center;justify-content:center;gap:12px;background:var(--ep-bg-color,#ffffff);color:var(--ep-text-color-primary,#303133);font:15px/1.6 Inter,system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;',
        },
        [
          h('span', {
            'aria-hidden': 'true',
            style:
              'width:18px;height:18px;border-radius:50%;border:2px solid rgba(127,127,127,.25);border-top-color:var(--ep-color-primary,#21ba45);display:inline-block;',
          }),
          h('span', appUi.value.readerLoading),
        ],
      )
  },
})

const readerLoadFailed = ref(false)
const readerAttempt = ref(0)

// 按需异步加载 StoryReader.vue；未打开剧情前不会请求该 chunk。
const StoryReader = defineAsyncComponent({
  loader: () => import('./StoryReader.vue'),
  loadingComponent: ReaderLoading,
  delay: 0,
  timeout: 30000,
  onError(_error, _retry, fail) {
    // 浏览器会按 URL 缓存失败的动态 import，组件内重挂载无法真正重新请求 chunk；
    // 自动 retry 只会复用同一个失败结果，因此直接进入错误遮罩，由用户点「重试」整页刷新恢复。
    readerLoadFailed.value = true
    fail()
  },
})

interface StorySessionState {
  visible: boolean
  questId?: number
  beat?: number
  linkRelease?: string
  targetText?: string
}

const storySession = reactive<StorySessionState>({ visible: false })

const readerKey = computed(() =>
  [
    storySession.questId ?? '',
    storySession.beat ?? '',
    storySession.linkRelease ?? '',
    storySession.targetText ?? '',
    readerAttempt.value,
  ].join('|'),
)

/**
 * 路由与历史：
 *  - `/` Explore 首页（查询状态在 hash 内 query，如 `#/?q=...`）
 *  - `/compare` Home 多语对照/旧搜索页
 *  - `/log` 旧更新日志链接
 *  - `/story/...` 阅读器舞台路由：App 在任意页面 push 进入，URL 规范化为
 *    `#story/<qid>[/<beat>[/<release>]]`；关闭时从应用内打开则 `router.back()`，
 *    初始深链/外部改 hash 则 `router.replace` 回原页面，搜索状态由 keep-alive 保留、滚动由
 *    router.scrollBehavior 恢复。
 *  - 目标页面与 History 记录上都带 internal marker，用来在前进/后退时恢复搜索结果里
 *    传入的中文原句 targetText。
 */
const STORY_MARKER_KEY = '__ffxivStory'

interface StoryHistoryMarker {
  openedInApp?: boolean
  targetText?: string
}

let lastBaseRoute = '/'
let openStorySeq = 0

function normalizeBaseRoute(fullPath: unknown): string {
  if (typeof fullPath !== 'string' || !fullPath || !fullPath.startsWith('/')) return '/'
  if (fullPath === '/story' || fullPath.startsWith('/story/') || fullPath.startsWith('/story?')) return '/'
  return fullPath
}

function readMarker(state: unknown): StoryHistoryMarker | null {
  if (!state || typeof state !== 'object') return null
  const marker = (state as Record<string, unknown>)[STORY_MARKER_KEY]
  if (!marker || typeof marker !== 'object') return null
  const record = marker as Record<string, unknown>
  return {
    openedInApp: record.openedInApp === true,
    ...(typeof record.targetText === 'string' && record.targetText
      ? { targetText: record.targetText }
      : {}),
  }
}

function applyStorySession(target: StoryHashTarget, targetText?: string): void {
  storySession.visible = true
  storySession.questId = target.questId
  storySession.beat = target.beat
  storySession.targetText = targetText || undefined
  storySession.linkRelease =
    target.linkRelease && STORY_RELEASE_RE.test(target.linkRelease)
      ? target.linkRelease
      : undefined
  if (readerLoadFailed.value) {
    readerLoadFailed.value = false
    readerAttempt.value += 1
  }
}

function clearStorySession(): void {
  storySession.visible = false
  storySession.questId = undefined
  storySession.beat = undefined
  storySession.linkRelease = undefined
  storySession.targetText = undefined
  readerLoadFailed.value = false
}

/** 把 vue-router 生成的 `#/story/...`（或外部带斜杠别名）规范回 `#story/...`，不改动 router 状态 */
function normalizeStoryUrl(target: StoryHashTarget): void {
  if (typeof window === 'undefined') return
  const canonical = formatStoryHash({
    questId: target.questId,
    beat: target.beat,
    linkRelease: target.linkRelease,
  })
  if (!canonical || window.location.hash === canonical) return
  try {
    window.history.replaceState(window.history.state, '', canonical)
  } catch {
    /* 极少数环境不允许改写时仍可用 #/story/... 别名 */
  }
}

/** 依据当前路由同步阅读器（初始深链、push、前进/后退、外部 hash 变化、关闭都走这里） */
function syncFromRoute(): void {
  if (route.name !== STORY_ROUTE_NAME) {
    if (storySession.visible) clearStorySession()
    return
  }
  const parsed = parseStoryHash(`#${route.path}`)
  if (!parsed) {
    // 非法 story hash：回到最近的非 story 页面（默认首页），不留下空白舞台
    if (storySession.visible) clearStorySession()
    const fallback = normalizeBaseRoute(lastBaseRoute)
    void router.replace(fallback).catch(() => {})
    return
  }
  const marker = typeof window !== 'undefined' ? readMarker(window.history.state) : null
  const targetText = marker?.targetText
  if (
    storySession.visible &&
    storySession.questId === parsed.questId &&
    storySession.beat === parsed.beat &&
    storySession.linkRelease === parsed.linkRelease &&
    storySession.targetText === targetText
  ) {
    normalizeStoryUrl(parsed)
    return
  }
  applyStorySession(parsed, targetText)
  normalizeStoryUrl(parsed)
}

// 用 route 对象自身记录上一次命中的路由，避免依赖 watch 的 oldValue 快照
let previousRouteName: unknown = undefined
let previousRouteFullPath = '/'

watch(
  () => route.name,
  (name) => {
    const background = canvasBackgroundForRoute(name)
    if (background) setCanvasBackground(background)
  },
  { immediate: true },
)

watch(
  () => `${String(route.name ?? '')}|${route.fullPath}`,
  () => {
    const currentName = route.name
    const currentFullPath = route.fullPath || '/'
    if (currentName === STORY_ROUTE_NAME) {
      if (
        previousRouteName &&
        previousRouteName !== STORY_ROUTE_NAME &&
        typeof previousRouteFullPath === 'string'
      ) {
        lastBaseRoute = normalizeBaseRoute(previousRouteFullPath)
      }
    } else if (currentName) {
      lastBaseRoute = normalizeBaseRoute(currentFullPath)
    }
    previousRouteName = currentName
    previousRouteFullPath = currentFullPath
    syncFromRoute()
  },
  { immediate: true },
)

/** 打开剧情阅读器：可由 Explore 的 read 事件、Home 的目录/搜索结果调用 */
async function openStory(request: StoryOpenRequest): Promise<void> {
  if (typeof window === 'undefined' || !request || typeof request !== 'object') return
  const questId = Number(request.questId)
  if (!Number.isSafeInteger(questId) || questId <= 0) return
  let beat: number | undefined
  if (request.beat !== undefined) {
    const parsedBeat = Number(request.beat)
    if (!Number.isSafeInteger(parsedBeat) || parsedBeat < 0) return
    beat = parsedBeat
  }
  const linkRelease =
    beat !== undefined &&
    typeof request.linkRelease === 'string' &&
    STORY_RELEASE_RE.test(request.linkRelease)
      ? request.linkRelease
      : undefined
  const canonicalHash = formatStoryHash({ questId, beat, linkRelease })
  if (!canonicalHash) return
  const targetText =
    typeof request.targetText === 'string' && request.targetText.length > 0
      ? request.targetText
      : undefined
  const storyPath = `/${canonicalHash.slice(1)}`
  const location: RouteLocationRaw = {
    path: storyPath,
    state: {
      [STORY_MARKER_KEY]: {
        openedInApp: true,
        ...(targetText ? { targetText } : {}),
      },
    },
  }
  const seq = ++openStorySeq
  try {
    const failure =
      route.name === STORY_ROUTE_NAME
        ? await router.replace(location)
        : await router.push(location)
    if (failure) return
    if (seq !== openStorySeq) return
    if (route.name === STORY_ROUTE_NAME) {
      // 路由 watcher 已同步，这里再次确保规范化（处理特殊时序）
      normalizeStoryUrl({ questId, beat, linkRelease })
    }
  } catch {
    /* 路由错误不阻塞搜索/首页 */
  }
}

function handleReaderClose(): void {
  if (!storySession.visible) return
  const marker = readMarker(typeof window !== 'undefined' ? window.history.state : null)
  clearStorySession()
  if (marker?.openedInApp) {
    router.back()
    return
  }
  const fallback = normalizeBaseRoute(lastBaseRoute)
  void router.replace(fallback).catch(() => {})
}

function retryReaderLoad(): void {
  readerLoadFailed.value = false
  if (typeof window !== 'undefined') {
    // 整页刷新重建模块图（保留当前 #story/... 与 history.state，关闭阅读器仍可回到原搜索）
    window.location.reload()
    return
  }
  readerAttempt.value += 1
}

function handleCompare(): void {
  if (route.name !== EXPLORE_ROUTE_NAME) return
  void router.push('/compare')
}

function handleRead(payload: unknown): void {
  if (!payload || typeof payload !== 'object') return
  const data = payload as Record<string, unknown>
  const request: StoryOpenRequest = { questId: Number(data.questId) }
  if (data.beat !== undefined && data.beat !== null) {
    request.beat = Number(data.beat)
  }
  if (typeof data.linkRelease === 'string') {
    request.linkRelease = data.linkRelease
  }
  void openStory(request)
}

// Explore 只声明 compare/read 两个事件；其余页面不挂监听，避免属性透传
const pageListeners = computed(() => {
  const listeners: Record<string, (...args: any[]) => void> = {}
  if (route.name !== EXPLORE_ROUTE_NAME) return listeners
  listeners.compare = handleCompare
  listeners.read = handleRead
  return listeners
})

provide(STORY_OPEN_KEY, (request: StoryOpenRequest) => {
  void openStory(request)
})
</script>

<style scoped>
.story-reader-error {
  position: fixed;
  inset: 0;
  z-index: 4000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(15, 23, 42, 0.5);
  backdrop-filter: blur(4px);
}
.story-reader-error-card {
  width: min(420px, 100%);
  padding: 26px 24px 22px;
  border: 1px solid var(--ep-border-color-light, #e4e7ed);
  border-radius: 16px;
  background: var(--ep-bg-color-overlay, #ffffff);
  color: var(--ep-text-color-primary, #303133);
  text-align: center;
  box-shadow: 0 24px 70px rgba(0, 0, 0, 0.24);
}
.story-reader-error-kicker {
  margin: 0 0 6px;
  color: var(--ep-color-primary, #21ba45);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}
.story-reader-error-title {
  margin: 0 0 10px;
  font-size: 20px;
  line-height: 1.35;
}
.story-reader-error-desc {
  margin: 0 0 20px;
  color: var(--ep-text-color-regular, #606266);
  font-size: 14px;
  line-height: 1.7;
}
.story-reader-error-actions {
  display: flex;
  justify-content: center;
  gap: 10px;
  flex-wrap: wrap;
}
.story-reader-error-btn {
  min-width: 92px;
  height: 36px;
  padding: 0 16px;
  border: 1px solid var(--ep-border-color, #dcdfe6);
  border-radius: 9px;
  background: transparent;
  color: var(--ep-text-color-primary, #303133);
  font-size: 14px;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}
.story-reader-error-btn:hover,
.story-reader-error-btn:focus-visible {
  border-color: var(--ep-color-primary, #21ba45);
  color: var(--ep-color-primary, #21ba45);
  outline: none;
}
.story-reader-error-btn.is-primary {
  border-color: var(--ep-color-primary, #21ba45);
  background: var(--ep-color-primary, #21ba45);
  color: #ffffff;
}
.story-reader-error-btn.is-primary:hover,
.story-reader-error-btn.is-primary:focus-visible {
  color: #ffffff;
  filter: brightness(1.06);
}
</style>
