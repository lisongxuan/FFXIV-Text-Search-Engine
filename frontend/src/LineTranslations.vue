<script setup lang="ts">
/**
 * LineTranslations.vue — 按需原句对照面板（行为阅读器对白/过场行的内嵌子组件）。
 *
 * 契约：
 *   props:  release: string, questId: number, beat: number（零基 beat 索引）
 *   emits:  close（点击“收起”时触发；不注册全局 Esc，不抢焦点）
 *   data:   ${BASE_URL}story/translations/<release>/<questId>.json
 *           { release, questId, version, lines: { "<beat>": { en, ja } } }
 *
 * 设计要点：
 *   - 完全自包含：加载中 / 日英对照 / 单语缺译 / 缺行 / 缺包（404）/ 异常重试；
 *   - 纯文本呈现（v-text，绝不 v-html）；常见 SeString 标记做温和整理，整理时可在折叠区查看未处理的日英原文，
 *     并保留中文原文可展开核对；
 *   - 严格校验 release / questId / version / lines 与当前行类型；JSON 解析失败或结构不符按错误处理；
 *   - 竞态：每次请求递增序号 + AbortController + 超时；props 变化/卸载时丢弃旧响应；
 *   - 样式 all scoped，沿用阅读器 --sr-* 主题变量并提供独立 fallback，不污染全局。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

interface LineTranslationsProps {
  /** 当前剧情发布 release（与 manifest.release 一致；仅 [A-Za-z0-9_-]+）。 */
  release: string
  /** 当前任务 id（与 catalog / quests/{id}.json 一致）。 */
  questId: number
  /** 零基 beat 索引。 */
  beat: number
  /** 可选：父级已知的中文原句；不传时展开“中文原文”会懒加载主剧情包。 */
  originalText?: string
}

const props = defineProps<LineTranslationsProps>()
const emit = defineEmits<{ (e: 'close'): void }>()

type TranslationLang = 'en' | 'ja'
type ErrorCode = 'timeout' | 'network' | 'http' | 'parse' | 'shape'
type LoadState = 'loading' | 'ready' | 'missing-package' | 'error'
type OriginalState = 'idle' | 'loading' | 'ready' | 'missing' | 'error'

interface LangDisplay {
  present: boolean
  text: string
  /** 未经整理的原始日/英文本（纯文本展示，不经过 SeString 整理）。 */
  raw: string
  hadMarkup: boolean
}

interface LineEntry {
  en: LangDisplay
  ja: LangDisplay
}

interface CachedPackage {
  release: string
  questId: number
  version: string
  lines: Record<string, unknown>
}

interface CleanedText {
  text: string
  hadMarkup: boolean
}

/* ==========================================================================
 * Constants & small utilities
 * ========================================================================== */

const RELEASE_RE = /^[A-Za-z0-9_-]+$/
const REQUEST_TIMEOUT_MS = 12_000
const PACKAGE_CACHE_LIMIT = 16
const QUEST_CACHE_LIMIT = 8

const STORY_BASE: string = (() => {
  const raw = (import.meta.env.BASE_URL || '/') as string
  return raw.endsWith('/') ? raw : raw + '/'
})()

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function emptyLang(): LangDisplay {
  return { present: false, text: '', raw: '', hadMarkup: false }
}

function cacheSet<T>(map: Map<string, T>, key: string, value: T, limit: number): void {
  map.delete(key)
  map.set(key, value)
  while (map.size > limit) {
    const oldest = map.keys().next()
    if (oldest.done) break
    map.delete(oldest.value)
  }
}

function cacheTouch<T>(map: Map<string, T>, key: string): T | undefined {
  const value = map.get(key)
  if (value !== undefined) {
    map.delete(key)
    map.set(key, value)
  }
  return value
}

function translationUrl(release: string, questId: number): string {
  return `${STORY_BASE}story/translations/${encodeURIComponent(release)}/${questId}.json`
}

function questUrl(release: string, questId: number): string {
  return `${STORY_BASE}story/${encodeURIComponent(release)}/quests/${questId}.json`
}

/* ==========================================================================
 * Pure-text SeString cleanup (no HTML interpretation)
 * ========================================================================== */

/**
 * 离线环境无法求值的游戏引用（Sheet 查表、ObjectParameter/PlayerParameter 等参数）统一用中性省略标记，
 * 不猜测其语义（例如不把任意 ObjectParameter 当作玩家名）。
 */
const UNRESOLVED_MARKER = '〔…〕'
const ALT_MARK = ' / '
const PARAM_RE = /(?:ObjectParameter|PlayerParameter|StringParameter|IntegerParameter|UnknownParameter)\(\d+\)/g
const PARAM_TEST_RE = /(?:ObjectParameter|PlayerParameter|StringParameter|IntegerParameter|UnknownParameter)\(\d+\)/

/** 与阅读器一致的换行整理：字面量 \n、CRLF 均转成真实换行（不做 HTML 解析）。 */
function displayPlainText(raw: string): string {
  return raw
    .replace(/\r\n?/g, '\n')
    .replace(/\\r\\n|\\n/g, '\n')
    .replace(/[ \t]+\n/g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

/**
 * 取 SeString 标签圆括号内的第一个参数（按括号/尖括号深度切分顶层逗号）。
 * 例如 `<Split(<Highlight>ObjectParameter(1)</Highlight>, ,1)/>` → `<Highlight>…</Highlight>`。
 */
function firstSeStringArg(attr: string): string {
  const open = attr.indexOf('(')
  if (open < 0) return ''
  let depth = 0
  let angle = 0
  let end = -1
  for (let i = open; i < attr.length; i += 1) {
    const ch = attr[i]
    if (ch === '<') {
      angle += 1
    } else if (ch === '>') {
      angle = Math.max(0, angle - 1)
    } else if (angle === 0) {
      if (ch === '(') {
        depth += 1
      } else if (ch === ')') {
        depth -= 1
        if (depth === 0) {
          end = i
          break
        }
      }
    }
  }
  if (end < 0) return ''
  const content = attr.slice(open + 1, end)
  let paren = 0
  let angle2 = 0
  for (let i = 0; i < content.length; i += 1) {
    const ch = content[i]
    if (ch === '<') {
      angle2 += 1
    } else if (ch === '>') {
      angle2 = Math.max(0, angle2 - 1)
    } else if (angle2 === 0) {
      if (ch === '(') {
        paren += 1
      } else if (ch === ')') {
        paren = Math.max(0, paren - 1)
      } else if (ch === ',' && paren === 0) {
        return content.slice(0, i)
      }
    }
  }
  return content
}

/**
 * 温和整理常见 SeString 标记（纯文本、不执行任何内容）：
 *  - 保留可见正文与格式标签（Highlight/Emphasis/UIForeground…）内部文字，仅去掉标签本身；
 *  - `<Split(...)/>` 取第一个参数；`<If>/<Else/>/<Case>` 以 “ / ” 连接分支（无法求值条件，不臆测）；
 *  - `<Sheet...(...)/>` 与 `ObjectParameter(n)` 等参数是离线无法求值的游戏引用，统一显示为 `〔…〕`（不假定为玩家名）；
 *  - 未知标签一律按标签丢弃（保留其后的可见文字），不把裸标签暴露给读者。
 */
function scanSeString(input: string, lang: TranslationLang, acc: { out: string }): void {
  const appendAlt = (): void => {
    if (!acc.out.trim()) return
    if (/\/\s*$/.test(acc.out)) return
    acc.out = acc.out.replace(/[ \t]+$/, '') + ALT_MARK
  }
  let i = 0
  while (i < input.length) {
    const ch = input[i]
    if (ch !== '<') {
      acc.out += ch
      i += 1
      continue
    }
    // 找到角度括号配平的整个标签（属性中允许嵌套标签，如 <Split(<Highlight>…</Highlight>, ,1)/>）。
    let j = i + 1
    let depth = 1
    while (j < input.length && depth > 0) {
      const c = input[j]
      if (c === '<') depth += 1
      else if (c === '>') depth -= 1
      j += 1
    }
    if (depth !== 0) {
      // 不完整标签：保留字符本身（仍以纯文本显示，绝不解析为 HTML）。
      acc.out += ch
      i += 1
      continue
    }
    const token = input.slice(i + 1, j - 1)
    const tokenStart = i
    i = j
    const closing = token.startsWith('/')
    const body = closing ? token.slice(1) : token
    const selfClosing = /\/\s*$/.test(body)
    const core = selfClosing ? body.replace(/\/\s*$/, '') : body
    const nameMatch = /^([A-Za-z_][A-Za-z0-9_]*)/.exec(core)
    const name = nameMatch ? nameMatch[1] : ''
    if (!name) {
      // 不是合法标签（例如正文里的 “x < 3 and y > 2”）：把 '<' 当普通字符保留。
      acc.out += '<'
      i = tokenStart + 1
      continue
    }
    const lower = name.toLowerCase()
    if (name === 'Split') {
      if (!closing) {
        const arg = firstSeStringArg(core.slice(name.length))
        if (arg) scanSeString(arg, lang, acc)
      }
      continue
    }
    if (name === 'Else' || name === 'Case') {
      appendAlt()
      continue
    }
    if (name === 'If' || name === 'Switch') continue
    if (lower.startsWith('sheet')) {
      if (!closing) acc.out += UNRESOLVED_MARKER
      continue
    }
    if (name === 'Clickable' || name === 'Link') continue
    // 其余格式/控制标签（Highlight、Emphasis、UIForeground、UIGlow、Indent、…）去掉标签本身，
    // 标签内部及之后的可见文字由后续字符自然保留。
  }
}

function cleanSeString(raw: string, lang: TranslationLang): CleanedText {
  const input = raw.replace(/\r\n?/g, '\n').replace(/\\r\\n|\\n/g, '\n')
  const hadMarkup = /<[A-Za-z_/!]/.test(input) || PARAM_TEST_RE.test(input)
  const acc = { out: '' }
  scanSeString(input, lang, acc)
  let text = acc.out
  text = text.replace(PARAM_RE, UNRESOLVED_MARKER)
  text = text
    .replace(/\u0000/g, '')
    .replace(/[\uE000-\uF8FF]/g, '')
    .replace(/\(-[^()\r\n]{0,60}-\)/g, '')
    .replace(/[ \t]+/g, ' ')
    .replace(/ *\n */g, '\n')
    .replace(/(?:\s*\/\s*){2,}/g, ALT_MARK)
    .replace(/\n{3,}/g, '\n\n')
    .trim()
  while (text.startsWith('/ ')) text = text.slice(2).trimStart()
  while (text.endsWith(' /')) text = text.slice(0, -2).trimEnd()
  return { text, hadMarkup }
}

/* ==========================================================================
 * Request / validation helpers
 * ========================================================================== */

class FetchFailure extends Error {
  code: ErrorCode

  constructor(code: ErrorCode, message: string) {
    super(message)
    this.name = 'FetchFailure'
    this.code = code
  }
}

function isAbortError(error: unknown): boolean {
  return (
    typeof error === 'object' &&
    error !== null &&
    'name' in error &&
    (error as { name?: unknown }).name === 'AbortError'
  )
}

function validatePackageShape(
  data: unknown,
  expectedRelease: string,
  expectedQuestId: number,
): CachedPackage {
  if (!isRecord(data)) throw new FetchFailure('shape', '译文包不是 JSON 对象')
  if (typeof data.release !== 'string' || data.release !== expectedRelease) {
    throw new FetchFailure('shape', 'release 与当前发布不匹配')
  }
  if (typeof data.questId !== 'number' || data.questId !== expectedQuestId) {
    throw new FetchFailure('shape', 'questId 与当前任务不匹配')
  }
  if (typeof data.version !== 'string' || !data.version.trim()) {
    throw new FetchFailure('shape', '缺少 version')
  }
  if (!isRecord(data.lines)) throw new FetchFailure('shape', '缺少 lines 映射')
  return {
    release: expectedRelease,
    questId: expectedQuestId,
    version: data.version.trim(),
    lines: data.lines,
  }
}

function readLang(raw: unknown, lang: TranslationLang): LangDisplay {
  if (raw === undefined || raw === null) return emptyLang()
  if (typeof raw !== 'string') throw new FetchFailure('shape', `${lang} 译文不是字符串`)
  const cleaned = cleanSeString(raw, lang)
  if (!cleaned.text) {
    return { present: false, text: '', raw, hadMarkup: cleaned.hadMarkup }
  }
  return { present: true, text: cleaned.text, raw, hadMarkup: cleaned.hadMarkup }
}

function resolveLine(pkg: CachedPackage, beat: number): LineEntry | null {
  const raw = pkg.lines[String(beat)]
  if (raw === undefined || raw === null) return null
  if (!isRecord(raw)) throw new FetchFailure('shape', `beat ${beat} 的译文条目格式异常`)
  const ja = readLang(raw.ja, 'ja')
  const en = readLang(raw.en, 'en')
  if (!ja.present && !en.present) return null
  return { ja, en }
}

function validateQuestBeats(data: unknown, expectedQuestId: number): string[] {
  if (!isRecord(data)) throw new FetchFailure('shape', '原文包不是 JSON 对象')
  if (typeof data.id !== 'number' || data.id !== expectedQuestId) {
    throw new FetchFailure('shape', '原文包 questId 与当前任务不匹配')
  }
  if (!Array.isArray(data.beats)) throw new FetchFailure('shape', '原文包缺少 beats')
  return data.beats.map((item) =>
    isRecord(item) && typeof item.text === 'string' ? item.text : '',
  )
}

/* ==========================================================================
 * Caches (module-level, bounded; release-addressed packages are immutable)
 * ========================================================================== */

const packageCache = new Map<string, CachedPackage>()
const questTextCache = new Map<string, string[]>()

/* ==========================================================================
 * Component state
 * ========================================================================== */

const state = ref<LoadState>('loading')
const errorCode = ref<ErrorCode | null>(null)
const errorDetail = ref('')
const entry = ref<LineEntry | null>(null)
const pkgVersion = ref('')

const originalState = ref<OriginalState>('idle')
const originalFetched = ref('')
const originalError = ref('')
const originalOpen = ref(false)

let mounted = false
let packageSeq = 0
let packageController: AbortController | null = null
let packageTimer: ReturnType<typeof setTimeout> | null = null
let originalSeq = 0
let originalController: AbortController | null = null
let originalTimer: ReturnType<typeof setTimeout> | null = null

const releaseValid = computed(
  () => typeof props.release === 'string' && RELEASE_RE.test(props.release),
)
const idsValid = computed(
  () =>
    Number.isInteger(props.questId) &&
    props.questId >= 0 &&
    Number.isInteger(props.beat) &&
    props.beat >= 0,
)
const targetValid = computed(() => releaseValid.value && idsValid.value)

const jaDisplay = computed<LangDisplay>(() => entry.value?.ja ?? emptyLang())
const enDisplay = computed<LangDisplay>(() => entry.value?.en ?? emptyLang())
const hasTranslation = computed(() => jaDisplay.value.present || enDisplay.value.present)
const markupNote = computed(
  () =>
    (jaDisplay.value.present && jaDisplay.value.hadMarkup) ||
    (enDisplay.value.present && enDisplay.value.hadMarkup),
)
const hasRawDiff = computed(
  () =>
    [jaDisplay.value, enDisplay.value].some(
      (item) => item.present && item.raw !== item.text,
    ),
)

const errorText = computed(() => {
  switch (errorCode.value) {
    case 'timeout':
      return '请求超时，请检查网络后重试。'
    case 'network':
      return '网络异常，无法读取译文文件。'
    case 'http':
      return `译文文件读取失败${errorDetail.value ? `（${errorDetail.value}）` : ''}。`
    case 'parse':
      return '译文文件不是有效的 JSON。'
    case 'shape':
      return `译文数据校验失败${errorDetail.value ? `：${errorDetail.value}` : ''}。`
    default:
      return '请稍后重试。'
  }
})

const originalFromProp = computed(() => {
  const raw = props.originalText
  if (typeof raw !== 'string' || !raw.trim()) return ''
  return displayPlainText(raw)
})
const resolvedOriginal = computed(() => originalFromProp.value || originalFetched.value)
const originalKey = computed(() => `${props.release}/${props.questId}/${props.beat}`)

/* ==========================================================================
 * Package loading (translation JSON)
 * ========================================================================== */

function clearPackagePending(): void {
  if (packageTimer !== null) {
    clearTimeout(packageTimer)
    packageTimer = null
  }
  if (packageController) {
    packageController.abort()
    packageController = null
  }
}

function applyLoadedPackage(pkg: CachedPackage, seq: number): void {
  if (seq !== packageSeq) return
  let line: LineEntry | null
  try {
    line = resolveLine(pkg, props.beat)
  } catch (error) {
    state.value = 'error'
    errorCode.value = error instanceof FetchFailure ? error.code : 'shape'
    errorDetail.value =
      error instanceof FetchFailure ? error.message : '译文数据格式异常'
    return
  }
  entry.value = line
  pkgVersion.value = pkg.version
  state.value = 'ready'
}

function loadPackage(force = false): void {
  const seq = ++packageSeq
  clearPackagePending()
  errorCode.value = null
  errorDetail.value = ''
  entry.value = null
  pkgVersion.value = ''
  if (!targetValid.value) {
    state.value = 'error'
    errorCode.value = 'shape'
    errorDetail.value = '译文地址参数无效'
    return
  }
  const key = `${props.release}/${props.questId}`
  if (force) {
    packageCache.delete(key)
  } else {
    const cached = cacheTouch(packageCache, key)
    if (cached) {
      applyLoadedPackage(cached, seq)
      return
    }
  }
  state.value = 'loading'
  const controller = new AbortController()
  packageController = controller
  let timedOut = false
  packageTimer = setTimeout(() => {
    timedOut = true
    controller.abort()
  }, REQUEST_TIMEOUT_MS)
  fetch(translationUrl(props.release, props.questId), {
    signal: controller.signal,
    headers: { Accept: 'application/json' },
    credentials: 'same-origin',
  })
    .then(async (response) => {
      if (seq !== packageSeq) return
      if (response.status === 404) {
        state.value = 'missing-package'
        return
      }
      if (!response.ok) throw new FetchFailure('http', `HTTP ${response.status}`)
      let data: unknown
      try {
        data = await response.json()
      } catch {
        throw new FetchFailure('parse', '返回内容不是有效 JSON')
      }
      if (seq !== packageSeq) return
      const pkg = validatePackageShape(data, props.release, props.questId)
      cacheSet(packageCache, key, pkg, PACKAGE_CACHE_LIMIT)
      applyLoadedPackage(pkg, seq)
    })
    .catch((error: unknown) => {
      if (seq !== packageSeq) return
      if (timedOut) {
        state.value = 'error'
        errorCode.value = 'timeout'
        errorDetail.value = '请求超时'
        return
      }
      if (isAbortError(error)) return
      state.value = 'error'
      if (error instanceof FetchFailure) {
        errorCode.value = error.code
        errorDetail.value = error.message
      } else {
        errorCode.value = 'network'
        errorDetail.value = '网络异常'
      }
    })
    .finally(() => {
      if (seq === packageSeq && packageTimer !== null) {
        clearTimeout(packageTimer)
        packageTimer = null
      }
    })
}

/* ==========================================================================
 * Original CN text (optional prop, otherwise lazy-loaded on expand)
 * ========================================================================== */

function clearOriginalPending(): void {
  if (originalTimer !== null) {
    clearTimeout(originalTimer)
    originalTimer = null
  }
  if (originalController) {
    originalController.abort()
    originalController = null
  }
}

function applyOriginalBeats(beats: string[], seq: number): void {
  if (seq !== originalSeq) return
  const raw = typeof beats[props.beat] === 'string' ? beats[props.beat] : ''
  const text = displayPlainText(raw)
  if (text) {
    originalFetched.value = text
    originalState.value = 'ready'
  } else {
    originalFetched.value = ''
    originalState.value = 'missing'
  }
}

function loadOriginal(force = false): void {
  const seq = ++originalSeq
  clearOriginalPending()
  originalError.value = ''
  if (!targetValid.value) {
    originalState.value = 'error'
    originalError.value = '地址参数无效'
    return
  }
  if (originalFromProp.value) {
    originalState.value = 'ready'
    return
  }
  const key = `${props.release}/${props.questId}`
  if (force) {
    questTextCache.delete(key)
  } else {
    const cached = cacheTouch(questTextCache, key)
    if (cached) {
      applyOriginalBeats(cached, seq)
      return
    }
  }
  originalState.value = 'loading'
  const controller = new AbortController()
  originalController = controller
  let timedOut = false
  originalTimer = setTimeout(() => {
    timedOut = true
    controller.abort()
  }, REQUEST_TIMEOUT_MS)
  fetch(questUrl(props.release, props.questId), {
    signal: controller.signal,
    headers: { Accept: 'application/json' },
    credentials: 'same-origin',
  })
    .then(async (response) => {
      if (seq !== originalSeq) return
      if (response.status === 404) {
        originalState.value = 'missing'
        return
      }
      if (!response.ok) throw new FetchFailure('http', `HTTP ${response.status}`)
      let data: unknown
      try {
        data = await response.json()
      } catch {
        throw new FetchFailure('parse', '原文包不是有效 JSON')
      }
      if (seq !== originalSeq) return
      const beats = validateQuestBeats(data, props.questId)
      cacheSet(questTextCache, key, beats, QUEST_CACHE_LIMIT)
      applyOriginalBeats(beats, seq)
    })
    .catch((error: unknown) => {
      if (seq !== originalSeq) return
      if (timedOut) {
        originalState.value = 'error'
        originalError.value = '请求超时'
        return
      }
      if (isAbortError(error)) return
      originalState.value = 'error'
      originalError.value = error instanceof FetchFailure ? error.message : '网络异常'
    })
    .finally(() => {
      if (seq === originalSeq && originalTimer !== null) {
        clearTimeout(originalTimer)
        originalTimer = null
      }
    })
}

function resetOriginalState(): void {
  originalSeq += 1
  clearOriginalPending()
  originalError.value = ''
  originalFetched.value = ''
  originalState.value = 'idle'
  originalOpen.value = false
}

function onToggleOriginal(event: Event): void {
  const details = event.target as HTMLDetailsElement | null
  originalOpen.value = Boolean(details && details.open)
  if (!originalOpen.value) return
  if (resolvedOriginal.value) {
    originalState.value = 'ready'
    return
  }
  if (originalState.value === 'loading' || originalState.value === 'ready') return
  loadOriginal()
}

/* ==========================================================================
 * Actions & lifecycle
 * ========================================================================== */

function requestClose(): void {
  emit('close')
}

function retryPackage(): void {
  loadPackage(true)
}

function retryOriginal(): void {
  loadOriginal(true)
}

onMounted(() => {
  mounted = true
  loadPackage(false)
})

watch(
  () => [props.release, props.questId, props.beat] as const,
  () => {
    if (!mounted) return
    resetOriginalState()
    loadPackage(false)
  },
)

onBeforeUnmount(() => {
  packageSeq += 1
  originalSeq += 1
  clearPackagePending()
  clearOriginalPending()
})
</script>

<template>
  <section
    class="lt-panel"
    :class="[`is-${state}`, { 'is-busy': state === 'loading' }]"
    aria-label="原句对照"
    :aria-busy="state === 'loading' ? 'true' : 'false'"
  >
    <header class="lt-head">
      <div class="lt-head-main">
        <span class="lt-kicker" aria-hidden="true"></span>
        <span class="lt-title">原句对照</span>
        <span
          v-if="pkgVersion"
          class="lt-version"
          :title="'译文数据版本 ' + pkgVersion"
        >译文 {{ pkgVersion }}</span>
      </div>
      <button
        type="button"
        class="lt-close"
        aria-label="收起原句对照"
        @click="requestClose"
      >
        <svg class="lt-close-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <path
            d="M6 6l12 12M18 6L6 18"
            fill="none"
            stroke="currentColor"
            stroke-width="1.8"
            stroke-linecap="round"
          />
        </svg>
        <span>收起</span>
      </button>
    </header>

    <div v-if="state === 'loading'" class="lt-state lt-loading" role="status">
      <span class="lt-spinner" aria-hidden="true"></span>
      <div class="lt-state-copy">
        <p class="lt-state-title">正在载入日英对照…</p>
        <p class="lt-state-desc">按需读取此行译文，不影响继续阅读。</p>
      </div>
    </div>

    <div v-else-if="state === 'missing-package'" class="lt-state lt-missing" role="status">
      <span class="lt-state-badge">未收录</span>
      <div class="lt-state-copy">
        <p class="lt-state-title">此发布暂未提供译文对照</p>
        <p class="lt-state-desc">译文包是可选内容，不影响继续阅读原文。</p>
      </div>
      <button type="button" class="lt-action" @click="retryPackage">重新检查</button>
    </div>

    <div v-else-if="state === 'error'" class="lt-state lt-error" role="alert">
      <span class="lt-state-badge is-error">加载失败</span>
      <div class="lt-state-copy">
        <p class="lt-state-title">译文加载失败</p>
        <p class="lt-state-desc">{{ errorText }}</p>
      </div>
      <button type="button" class="lt-action" @click="retryPackage">重试</button>
    </div>

    <div v-else-if="!hasTranslation" class="lt-state lt-missing" role="status">
      <span class="lt-state-badge">缺译</span>
      <div class="lt-state-copy">
        <p class="lt-state-title">此行暂无日英译文</p>
        <p class="lt-state-desc">该行可能不是对白或过场台词，或译文尚未收录；不影响继续阅读原文。</p>
      </div>
    </div>

    <div v-else class="lt-grid">
      <article class="lt-lang lt-ja" lang="ja">
        <header class="lt-lang-head">
          <span class="lt-lang-badge">日本語</span>
          <span class="lt-lang-name">日文原句</span>
        </header>
        <p v-if="jaDisplay.present" class="lt-text" v-text="jaDisplay.text"></p>
        <p v-else class="lt-text is-empty">暂无日文译文</p>
      </article>
      <article class="lt-lang lt-en" lang="en">
        <header class="lt-lang-head">
          <span class="lt-lang-badge">English</span>
          <span class="lt-lang-name">英文原句</span>
        </header>
        <p v-if="enDisplay.present" class="lt-text" v-text="enDisplay.text"></p>
        <p v-else class="lt-text is-empty">暂无英文译文</p>
      </article>
    </div>

    <p v-if="markupNote" class="lt-markup-note">
      已整理常见游戏文本标记并以纯文本显示；中文以原文为准。
    </p>

    <details
      v-if="hasRawDiff"
      :key="'raw-' + originalKey"
      class="lt-raw"
    >
      <summary class="lt-original-summary lt-raw-summary">
        <span class="lt-original-caret" aria-hidden="true"></span>
        <span>查看未整理的日英原始文本</span>
        <span class="lt-original-hint">纯文本，保留标签原文</span>
      </summary>
      <div class="lt-raw-body">
        <div v-if="jaDisplay.raw" class="lt-raw-item" lang="ja">
          <span class="lt-lang-badge">日本語 原文</span>
          <p class="lt-raw-text" v-text="jaDisplay.raw"></p>
        </div>
        <div v-if="enDisplay.raw" class="lt-raw-item" lang="en">
          <span class="lt-lang-badge is-en">English 原文</span>
          <p class="lt-raw-text" v-text="enDisplay.raw"></p>
        </div>
      </div>
    </details>

    <details :key="originalKey" class="lt-original" @toggle="onToggleOriginal">
      <summary class="lt-original-summary">
        <span class="lt-original-caret" aria-hidden="true"></span>
        <span>中文原文</span>
        <span class="lt-original-hint">可随时展开核对</span>
      </summary>
      <div class="lt-original-body">
        <p
          v-if="resolvedOriginal"
          class="lt-original-text"
          lang="zh-CN"
          v-text="resolvedOriginal"
        ></p>
        <p v-else-if="originalState === 'loading'" class="lt-original-state" role="status">
          正在载入中文原文…
        </p>
        <p v-else-if="originalState === 'missing'" class="lt-original-state">
          原文暂不可用；可直接查看上方当前行。
        </p>
        <div v-else-if="originalState === 'error'" class="lt-original-state is-error" role="alert">
          <span>原文载入失败{{ originalError ? '：' + originalError : '' }}；可直接查看上方当前行。</span>
          <button type="button" class="lt-action lt-action-small" @click="retryOriginal">重试</button>
        </div>
        <p v-else class="lt-original-state">展开后读取中文原文。</p>
      </div>
    </details>
  </section>
</template>

<style scoped>
.lt-panel {
  --lt-ink: var(--sr-ink, #e9e3d7);
  --lt-ink-strong: var(--sr-ink-strong, #f8f3e9);
  --lt-ink-soft: var(--sr-ink-soft, #cbc4b6);
  --lt-muted: var(--sr-muted, #9aa5b6);
  --lt-faint: var(--sr-faint, #7b8698);
  --lt-gold: var(--sr-gold, #e2c17f);
  --lt-gold-strong: var(--sr-gold-strong, #f0d49a);
  --lt-gold-dim: var(--sr-gold-dim, #b69455);
  --lt-blue: var(--sr-blue, #a8c7ff);
  --lt-rose: var(--sr-rose, #f0b4a8);
  --lt-line: var(--sr-line, rgba(226, 193, 127, 0.16));
  --lt-line-soft: var(--sr-line-soft, rgba(233, 227, 215, 0.08));
  --lt-serif: var(
    --sr-serif,
    'Noto Serif SC',
    'Source Han Serif SC',
    'Songti SC',
    'STSong',
    'SimSun',
    'Times New Roman',
    serif
  );
  --lt-sans: var(
    --sr-sans,
    'Inter',
    'Noto Sans SC',
    'PingFang SC',
    'Hiragino Sans GB',
    'Microsoft YaHei',
    '微软雅黑',
    system-ui,
    -apple-system,
    sans-serif
  );

  display: block;
  width: 100%;
  max-width: 100%;
  margin: 10px 0 4px;
  padding: 11px 13px 10px;
  border: 1px solid var(--lt-line);
  border-radius: 11px;
  background: linear-gradient(180deg, rgba(20, 30, 47, 0.86), rgba(10, 16, 27, 0.86));
  box-shadow:
    0 10px 26px rgba(0, 0, 0, 0.18),
    inset 0 1px 0 rgba(255, 255, 255, 0.025);
  color: var(--lt-ink);
  font-family: var(--lt-sans);
  font-size: 13.5px;
  line-height: 1.65;
  text-align: left;
  isolation: isolate;
  animation: lt-in 0.18s ease-out both;
}

.lt-panel,
.lt-panel *,
.lt-panel *::before,
.lt-panel *::after {
  box-sizing: border-box;
}

.lt-panel p {
  margin: 0;
}

.lt-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}

.lt-head-main {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px 8px;
  min-width: 0;
}

.lt-kicker {
  flex: none;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--lt-gold);
  box-shadow: 0 0 0 3px rgba(226, 193, 127, 0.12);
}

.lt-title {
  color: var(--lt-gold-strong);
  font-family: var(--lt-sans);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.14em;
  line-height: 1.5;
}

.lt-version {
  color: var(--lt-muted);
  font-size: 10.5px;
  letter-spacing: 0.02em;
  border: 1px solid var(--lt-line-soft);
  border-radius: 999px;
  padding: 0 7px;
  line-height: 1.7;
  white-space: nowrap;
}

.lt-close {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-height: 32px;
  padding: 4px 9px;
  appearance: none;
  border: 1px solid var(--lt-line);
  border-radius: 8px;
  background: rgba(11, 17, 27, 0.35);
  color: var(--lt-gold);
  font-family: var(--lt-sans);
  font-size: 12px;
  letter-spacing: 0.04em;
  line-height: 1.4;
  cursor: pointer;
  transition:
    color 0.16s ease,
    border-color 0.16s ease,
    background-color 0.16s ease;
}

.lt-close:hover {
  color: var(--lt-gold-strong);
  border-color: rgba(226, 193, 127, 0.42);
  background: rgba(226, 193, 127, 0.08);
}

.lt-close:active {
  background: rgba(226, 193, 127, 0.14);
}

.lt-close-icon {
  width: 13px;
  height: 13px;
  display: block;
}

.lt-close:focus-visible,
.lt-action:focus-visible,
.lt-original-summary:focus-visible {
  outline: 2px solid var(--lt-gold-strong);
  outline-offset: 2px;
}

.lt-state {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border: 1px dashed var(--lt-line-soft);
  border-radius: 9px;
  background: rgba(255, 255, 255, 0.018);
}

.lt-loading {
  align-items: center;
}

.lt-error {
  border-color: rgba(240, 180, 168, 0.3);
  background: rgba(240, 180, 168, 0.045);
}

.lt-state-badge {
  flex: none;
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  padding: 1px 7px;
  border: 1px solid var(--lt-line);
  border-radius: 999px;
  color: var(--lt-gold);
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.1em;
  line-height: 1.4;
  white-space: nowrap;
}

.lt-state-badge.is-error {
  color: var(--lt-rose);
  border-color: rgba(240, 180, 168, 0.35);
}

.lt-state-copy {
  flex: 1;
  min-width: 0;
}

.lt-state-title {
  color: var(--lt-ink-strong);
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.5;
}

.lt-panel .lt-state-desc {
  margin-top: 2px;
  color: var(--lt-muted);
  font-size: 12px;
  line-height: 1.6;
}

.lt-spinner {
  flex: none;
  width: 14px;
  height: 14px;
  margin-top: 1px;
  border: 2px solid rgba(226, 193, 127, 0.24);
  border-top-color: var(--lt-gold);
  border-radius: 50%;
  animation: lt-spin 0.8s linear infinite;
}

.lt-action {
  flex: none;
  align-self: center;
  min-height: 32px;
  padding: 4px 11px;
  appearance: none;
  border: 1px solid rgba(226, 193, 127, 0.42);
  border-radius: 8px;
  background: rgba(226, 193, 127, 0.08);
  color: var(--lt-gold-strong);
  font-family: var(--lt-sans);
  font-size: 12px;
  letter-spacing: 0.04em;
  line-height: 1.4;
  cursor: pointer;
  white-space: nowrap;
  transition:
    background-color 0.16s ease,
    border-color 0.16s ease;
}

.lt-action:hover {
  background: rgba(226, 193, 127, 0.16);
  border-color: rgba(226, 193, 127, 0.6);
}

.lt-action-small {
  min-height: 28px;
  padding: 2px 8px;
  margin-left: 6px;
  font-size: 11.5px;
}

.lt-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
}

.lt-lang {
  min-width: 0;
  padding: 9px 12px 10px;
  border: 1px solid var(--lt-line-soft);
  border-left: 2px solid rgba(226, 193, 127, 0.5);
  border-radius: 9px;
  background: linear-gradient(160deg, rgba(255, 255, 255, 0.028), rgba(255, 255, 255, 0.012));
}

.lt-lang.lt-en {
  border-left-color: rgba(168, 199, 255, 0.42);
}

.lt-lang-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 5px;
}

.lt-lang-badge {
  color: var(--lt-gold);
  font-family: var(--lt-sans);
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.12em;
  border: 1px solid var(--lt-line);
  border-radius: 4px;
  padding: 0 5px;
  line-height: 1.6;
  white-space: nowrap;
}

.lt-en .lt-lang-badge {
  color: var(--lt-blue);
  border-color: rgba(168, 199, 255, 0.28);
}

.lt-lang-name {
  color: var(--lt-muted);
  font-size: 11px;
  letter-spacing: 0.06em;
}

.lt-text {
  color: var(--lt-ink-strong);
  font-family: var(--lt-serif);
  font-size: 15px;
  line-height: 1.85;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.lt-text.is-empty {
  color: var(--lt-faint);
  font-family: var(--lt-sans);
  font-size: 12.5px;
}

.lt-panel .lt-markup-note {
  margin-top: 8px;
  padding: 0 2px;
  color: var(--lt-faint);
  font-size: 11px;
  line-height: 1.6;
}

.lt-raw {
  margin-top: 5px;
}

.lt-raw-summary {
  color: var(--lt-muted);
  font-size: 11.5px;
}

.lt-raw-summary:hover {
  color: var(--lt-gold-strong);
}

.lt-raw[open] .lt-original-caret {
  transform: rotate(90deg);
}

.lt-raw-body {
  display: grid;
  gap: 8px;
  margin: 5px 0 0 3px;
  padding: 7px 2px 2px 11px;
  border-left: 2px dashed var(--lt-line-soft);
}

.lt-raw-item {
  min-width: 0;
}

.lt-raw-item .lt-lang-badge.is-en {
  color: var(--lt-blue);
  border-color: rgba(168, 199, 255, 0.28);
}

.lt-panel .lt-raw-text {
  margin-top: 4px;
  color: var(--lt-muted);
  font-family: var(--lt-sans);
  font-size: 12px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.lt-original {
  margin-top: 9px;
  padding-top: 7px;
  border-top: 1px solid var(--lt-line-soft);
}

.lt-original-summary {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 3px 2px;
  width: fit-content;
  max-width: 100%;
  list-style: none;
  color: var(--lt-gold);
  font-family: var(--lt-sans);
  font-size: 12px;
  letter-spacing: 0.06em;
  line-height: 1.5;
  cursor: pointer;
  user-select: none;
  border-radius: 6px;
}

.lt-original-summary::-webkit-details-marker {
  display: none;
}

.lt-original-summary:hover {
  color: var(--lt-gold-strong);
}

.lt-original-caret {
  flex: none;
  width: 0;
  height: 0;
  border-left: 5px solid currentColor;
  border-top: 4px solid transparent;
  border-bottom: 4px solid transparent;
  transition: transform 0.16s ease;
}

.lt-original[open] .lt-original-caret {
  transform: rotate(90deg);
}

.lt-original-hint {
  color: var(--lt-faint);
  font-size: 10.5px;
  letter-spacing: 0;
  font-weight: 400;
}

.lt-original-body {
  margin: 5px 0 0 3px;
  padding: 7px 2px 2px 11px;
  border-left: 2px solid rgba(226, 193, 127, 0.28);
}

.lt-original-text {
  color: var(--lt-ink-soft);
  font-family: var(--lt-serif);
  font-size: 14.5px;
  line-height: 1.85;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.lt-original-state {
  color: var(--lt-muted);
  font-size: 12px;
  line-height: 1.7;
}

.lt-original-state.is-error {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px 0;
  color: var(--lt-rose);
}

@keyframes lt-in {
  from {
    opacity: 0;
    transform: translateY(-3px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes lt-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (max-width: 640px) {
  .lt-panel {
    margin: 8px 0 2px;
    padding: 10px 10px 9px;
    border-radius: 10px;
  }

  .lt-grid {
    gap: 8px;
  }

  .lt-lang {
    padding: 8px 10px 9px;
  }

  .lt-text {
    font-size: 15px;
    line-height: 1.8;
  }

  .lt-close {
    min-height: 40px;
    padding: 5px 10px;
  }

  .lt-action {
    min-height: 36px;
  }

  .lt-state {
    flex-wrap: wrap;
  }

  .lt-state .lt-action {
    margin-left: auto;
  }

  .lt-original-summary {
    min-height: 36px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .lt-panel {
    animation: none;
  }

  .lt-spinner {
    animation: none;
  }

  .lt-original-caret {
    transition: none;
  }
}
</style>
