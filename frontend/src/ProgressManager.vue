<script setup lang="ts">
/**
 * ProgressManager.vue
 *
 * Explore 的独立本机进度管理面板：
 *  - 普通模式：任务名/ID 筛选、多选、预览确认、批量标记；有前置包时列出保守必经前置建议
 *    （默认不勾选，显式确认）；无包/坏包仍可手动选择；支持“仅本次批量撤销”。
 *  - 只看已完成模式：只列出当前 release 已完成任务；不请求/不展示前置建议，不暴露未完成任务；
 *    支持预览确认后批量撤销所选已完成项。
 *  - 所有写入只作用于当前已绑定且与目录一致的 release（progress.ts 单例）；切换/未就绪时禁用。
 */
import {
  computed,
  nextTick,
  onActivated,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  ref,
  watch,
} from 'vue'
import { STORY_RELEASE_RE, storyStore } from './storyBridge'
import { useProgress, type ProgressBatchSnapshot } from './progress'
import {
  computePrerequisiteSuggestions,
  loadPrerequisites,
  type PrerequisitesPackage,
  type PrerequisiteSuggestionResult,
} from './prerequisites'

interface ManagerTask {
  id: number
  name: string
  chapterId: number
  chapterTitle: string
  order: number
}

interface BatchRecord {
  snapshot: ProgressBatchSnapshot
  operation: 'mark' | 'unmark'
  changeCount: number
}

type PrereqState = 'idle' | 'loading' | 'ready' | 'missing' | 'invalid'

const emit = defineEmits<{
  (e: 'close'): void
}>()

const progress = useProgress()
const completedOnly = progress.enabled
const manifestRelease = computed(() => safeRelease(storyStore.manifest?.release))
const boundRelease = computed(() => safeRelease(progress.release.value))
const releaseReady = computed(
  () =>
    storyStore.status === 'ready' &&
    Boolean(manifestRelease.value) &&
    boundRelease.value === manifestRelease.value,
)

function safeRelease(value: unknown): string {
  if (typeof value !== 'string') return ''
  const trimmed = value.trim()
  return trimmed && STORY_RELEASE_RE.test(trimmed) ? trimmed : ''
}

function chapterLabel(chapterId: number, title: string): string {
  const clean = title.trim() || '未命名章节'
  return chapterId >= 10000 ? `分类篇 · ${clean}` : `第 ${chapterId} 章 · ${clean}`
}

const allCatalogTasks = computed<ManagerTask[]>(() => {
  const catalog = storyStore.catalog
  if (!catalog) return []
  const out: ManagerTask[] = []
  let order = 0
  for (const chapter of catalog.chapters) {
    for (const quest of chapter.quests) {
      out.push({
        id: quest.id,
        name: quest.name.trim() || `任务 #${quest.id}`,
        chapterId: chapter.id,
        chapterTitle: chapter.title || '',
        order,
      })
      order += 1
    }
  }
  return out
})

const catalogTaskMap = computed(() => {
  const map = new Map<number, ManagerTask>()
  for (const task of allCatalogTasks.value) map.set(task.id, task)
  return map
})

const catalogQuestIds = computed(() => new Set(allCatalogTasks.value.map((task) => task.id)))

/** 当前模式允许管理的任务：限制模式只含已完成项；未就绪时为空。 */
const allTasks = computed<ManagerTask[]>(() => {
  if (!releaseReady.value) return []
  if (!completedOnly.value) return allCatalogTasks.value
  return allCatalogTasks.value.filter((task) => progress.completed(task.id))
})

const allTaskIdSet = computed(() => new Set(allTasks.value.map((task) => task.id)))

const filterText = ref('')
const rawFilter = computed(() => filterText.value.trim().toLowerCase())
const idFilter = computed(() => rawFilter.value.replace(/^#+/, ''))
const filteredTasks = computed<ManagerTask[]>(() => {
  const q = rawFilter.value
  if (!q) return allTasks.value
  const id = idFilter.value
  return allTasks.value.filter(
    (task) =>
      task.name.toLowerCase().includes(q) ||
      (id.length > 0 && String(task.id).includes(id)),
  )
})

const SHOW_STEP = 80
const PREVIEW_LIMIT = 200
const visibleLimit = ref(SHOW_STEP)
const visibleTasks = computed(() => filteredTasks.value.slice(0, visibleLimit.value))
const remainingTasks = computed(() => Math.max(0, filteredTasks.value.length - visibleTasks.value.length))

function showMore(): void {
  visibleLimit.value += SHOW_STEP
}

function clearFilter(): void {
  filterText.value = ''
  void nextTick(() => filterRef.value?.focus({ preventScroll: true }))
}

watch(filterText, () => {
  visibleLimit.value = SHOW_STEP
})

/* ==========================================================================
 * Selection
 * ========================================================================== */

const selectedIds = ref<Set<number>>(new Set())
const selectedCount = computed(() => selectedIds.value.size)
const selectedTasks = computed(() =>
  allTasks.value.filter((task) => selectedIds.value.has(task.id)),
)
const selectedUncompleted = computed(() =>
  selectedTasks.value.filter((task) => !progress.completed(task.id)),
)
const selectedCompleted = computed(() =>
  selectedTasks.value.filter((task) => progress.completed(task.id)),
)

function isSelected(id: number): boolean {
  return selectedIds.value.has(id)
}

function toggleSelected(id: number): void {
  if (!allTaskIdSet.value.has(id)) return
  const next = new Set(selectedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selectedIds.value = next
}

function selectAllFiltered(): void {
  if (!releaseReady.value || filteredTasks.value.length === 0) return
  const next = new Set(selectedIds.value)
  for (const task of filteredTasks.value) next.add(task.id)
  selectedIds.value = next
}

function clearSelection(): void {
  if (selectedIds.value.size === 0) return
  selectedIds.value = new Set()
}

watch(allTaskIdSet, (ids) => {
  let changed = false
  const next = new Set<number>()
  for (const id of selectedIds.value) {
    if (ids.has(id)) next.add(id)
    else changed = true
  }
  if (changed) selectedIds.value = next
})

/* ==========================================================================
 * Scope / empty / status text
 * ========================================================================== */

const scopeText = computed(() => {
  if (!releaseReady.value) {
    if (storyStore.status === 'unavailable') return '剧情目录不可用'
    return '等待剧情目录载入…'
  }
  if (completedOnly.value) return `只看已完成 · 已完成 ${allTasks.value.length} 个任务`
  return `共 ${allTasks.value.length} 个任务`
})

const qFiltered = computed(() => rawFilter.value.length > 0)

const resultCountText = computed(() => {
  if (!releaseReady.value) return ''
  const filtered = filteredTasks.value.length
  const total = allTasks.value.length
  if (completedOnly.value) {
    return qFiltered.value ? `筛选出 ${filtered} 个已完成任务` : `已完成任务 ${total} 项`
  }
  return qFiltered.value ? `筛选结果 ${filtered} / 共 ${total} 项` : `共 ${total} 项`
})

const emptyState = computed<{ title: string; desc: string } | null>(() => {
  if (!releaseReady.value) {
    if (storyStore.status === 'unavailable') {
      return {
        title: '剧情目录暂不可用',
        desc: '无法载入当前 release 的剧情目录，暂时不能管理本机进度。',
      }
    }
    return { title: '等待剧情目录载入…', desc: '目录载入并绑定当前 release 后才能管理任务。' }
  }
  if (allTasks.value.length === 0) {
    return completedOnly.value
      ? {
          title: '还没有已完成的任务',
          desc: '再看已完成模式只管理已完成任务；退出该模式后可手动选择并标记任务。',
        }
      : { title: '剧情目录为空', desc: '当前剧情目录没有可管理的任务。' }
  }
  if (filteredTasks.value.length === 0) {
    return completedOnly.value
      ? { title: '没有匹配的已完成任务', desc: '调整任务名或任务 ID 筛选条件后再试。' }
      : { title: '没有匹配的任务', desc: '调整任务名或任务 ID 筛选条件后再试。' }
  }
  return null
})

/* ==========================================================================
 * Optional prerequisites package (normal mode only)
 * ========================================================================== */

const prereqState = ref<PrereqState>('idle')
const prereqReason = ref('')
const prereqPackage = ref<PrerequisitesPackage | null>(null)
let prereqSeq = 0
let prereqAbort: AbortController | null = null

function abortPrerequisiteLoad(): void {
  prereqSeq += 1
  prereqAbort?.abort()
  prereqAbort = null
}

async function ensurePrerequisites(): Promise<void> {
  if (completedOnly.value || !releaseReady.value || !boundRelease.value) {
    abortPrerequisiteLoad()
    prereqState.value = 'idle'
    prereqPackage.value = null
    prereqReason.value = ''
    return
  }
  const release = boundRelease.value
  abortPrerequisiteLoad()
  const seq = ++prereqSeq
  const controller = new AbortController()
  prereqAbort = controller
  prereqState.value = 'loading'
  prereqReason.value = ''
  prereqPackage.value = null
  try {
    const result = await loadPrerequisites(release, controller.signal)
    if (seq !== prereqSeq || controller.signal.aborted) return
    if (
      completedOnly.value ||
      !releaseReady.value ||
      boundRelease.value !== release
    ) {
      return
    }
    if (result.status === 'ready') {
      prereqPackage.value = result.package
      prereqState.value = 'ready'
    } else {
      prereqPackage.value = null
      prereqState.value = result.status
      prereqReason.value = result.reason
    }
  } catch {
    if (seq !== prereqSeq || controller.signal.aborted) return
    prereqPackage.value = null
    prereqState.value = 'missing'
    prereqReason.value = '无法读取前置数据'
  } finally {
    if (seq === prereqSeq) prereqAbort = null
  }
}

const prereqStatusText = computed(() => {
  if (completedOnly.value || !releaseReady.value) return ''
  if (prereqState.value === 'loading') return '正在读取前置数据…'
  if (prereqState.value === 'ready') {
    return '前置数据已载入；预览中的前置任务默认不勾选，需要你勾选后才会一并标记。'
  }
  if (prereqState.value === 'missing') return '未找到前置数据，仍可直接手动选择并标记任务。'
  if (prereqState.value === 'invalid') return '前置数据格式异常，已忽略；仍可直接手动选择并标记任务。'
  return ''
})

/* ==========================================================================
 * Preview / apply / one-shot batch undo
 * ========================================================================== */

const previewOperation = ref<'' | 'mark' | 'unmark'>('')
const previewSelectedIds = ref<number[]>([])
const previewTrigger = ref<'mark' | 'unmark'>('mark')
const checkedPrereqIds = ref<Set<number>>(new Set())
const previewError = ref('')
const resultMessage = ref('')
const resultKind = ref<'success' | 'notice'>('success')
const errorMessage = ref('')
const lastBatch = ref<BatchRecord | null>(null)

const EMPTY_SUGGESTION: PrerequisiteSuggestionResult = {
  ids: [],
  unknown: false,
  cycle: false,
  missing: false,
  invalidReference: false,
}

const suggestionResult = computed<PrerequisiteSuggestionResult>(() => {
  if (
    previewOperation.value !== 'mark' ||
    completedOnly.value ||
    prereqState.value !== 'ready' ||
    !prereqPackage.value
  ) {
    return EMPTY_SUGGESTION
  }
  return computePrerequisiteSuggestions(prereqPackage.value, previewSelectedIds.value, {
    isCatalogQuest: (id) => catalogQuestIds.value.has(id),
    completedIds: new Set(progress.ids.value),
    catalogIds: catalogQuestIds.value,
  })
})

const suggestionTasks = computed<ManagerTask[]>(() => {
  if (previewOperation.value !== 'mark') return []
  const map = catalogTaskMap.value
  return suggestionResult.value.ids
    .map((id) => map.get(id))
    .filter((task): task is ManagerTask => Boolean(task))
    .sort((a, b) => a.order - b.order)
})

const previewSelectedTasks = computed<ManagerTask[]>(() => {
  const map = catalogTaskMap.value
  return previewSelectedIds.value
    .map((id) => map.get(id))
    .filter((task): task is ManagerTask => Boolean(task))
})

const previewSelectedVisible = computed(() => previewSelectedTasks.value.slice(0, PREVIEW_LIMIT))
const previewSelectedOverflow = computed(() =>
  Math.max(0, previewSelectedTasks.value.length - previewSelectedVisible.value.length),
)
const suggestionVisible = computed(() => suggestionTasks.value.slice(0, PREVIEW_LIMIT))
const suggestionOverflow = computed(() =>
  Math.max(0, suggestionTasks.value.length - suggestionVisible.value.length),
)

const alreadyCompletedSelectedCount = computed(() => {
  if (previewOperation.value !== 'mark') return 0
  return Math.max(0, selectedCompleted.value.length)
})

const previewSuggestionIds = computed(
  () => new Set(suggestionTasks.value.map((task) => task.id)),
)

function isPrereqChecked(id: number): boolean {
  return checkedPrereqIds.value.has(id)
}

function togglePrereq(id: number): void {
  if (!previewSuggestionIds.value.has(id)) return
  const next = new Set(checkedPrereqIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  checkedPrereqIds.value = next
}

const previewConfirmIds = computed<number[]>(() => {
  if (previewOperation.value === 'unmark') return [...previewSelectedIds.value]
  if (previewOperation.value !== 'mark') return []
  const selected = new Set(previewSelectedIds.value)
  const ids = [...previewSelectedIds.value]
  for (const id of checkedPrereqIds.value) {
    if (previewSuggestionIds.value.has(id) && !selected.has(id)) ids.push(id)
  }
  return ids
})

const previewConfirmCount = computed(() => previewConfirmIds.value.length)
const checkedPrereqCount = computed(() =>
  Math.max(0, previewConfirmIds.value.length - previewSelectedIds.value.length),
)
const canConfirmPreview = computed(
  () => releaseReady.value && previewOperation.value !== '' && previewConfirmCount.value > 0,
)

const previewMarkSummary = computed(() => {
  const total = previewSelectedTasks.value.length
  const hadCompleted = alreadyCompletedSelectedCount.value
  let text = `将标记所选的 ${total} 项未完成任务。`
  if (hadCompleted > 0) {
    text += ` 其中 ${hadCompleted} 项此前已完成，保持不变。`
  }
  return text
})

const previewPrereqLead = computed(() => {
  if (previewOperation.value !== 'mark' || suggestionVisible.value.length === 0) return ''
  return '以下是开始前必须先完成的任务；默认不勾选，勾选后才会随本次一并标记。'
})

const previewPrereqNote = computed(() => {
  if (previewOperation.value !== 'mark') return ''
  // 无建议时由 empty 文案统一说明；有建议时仅在存在不确定项时给一句自然语言提示。
  if (suggestionVisible.value.length === 0 || prereqState.value !== 'ready') return ''
  const flags = suggestionResult.value
  const notes: string[] = []
  if (flags.unknown || flags.missing || flags.invalidReference) {
    notes.push('部分前置关系还不明确，可能还有未列出的前置，这里不继续猜测。')
  }
  if (flags.cycle) notes.push('前置关系里有循环，这里不继续猜测。')
  if (notes.length === 0) return ''
  return `${notes.join(' ')}需要的话可在任务列表中手动选择。`
})

const previewPrereqEmptyText = computed(() => {
  if (previewOperation.value !== 'mark') return ''
  if (prereqState.value === 'missing') return '未找到前置数据，仍可直接标记所选任务。'
  if (prereqState.value === 'invalid') return '前置数据不可用，仍可直接标记所选任务。'
  if (prereqState.value === 'idle' || prereqState.value === 'loading') {
    return '正在读取前置数据；你仍可以先确认标记所选任务。'
  }
  const flags = suggestionResult.value
  const uncertain = flags.unknown || flags.missing || flags.invalidReference
  if (uncertain && flags.cycle) {
    return '前置关系不明确或存在循环，已停止推荐，避免猜错；需要的话可在任务列表中手动选择。'
  }
  if (uncertain) {
    return '前置关系还不明确，已停止推荐，避免猜错；需要的话可在任务列表中手动选择。'
  }
  if (flags.cycle) {
    return '前置关系里有循环，已停止推荐，避免猜错；需要的话可在任务列表中手动选择。'
  }
  return '没有需要额外勾选的前置任务。'
})

const previewTitleText = computed(() =>
  previewOperation.value === 'mark' ? '确认批量标记' : '确认批量撤销',
)

function openPreview(operation: 'mark' | 'unmark'): void {
  if (!releaseReady.value || previewOperation.value !== '') return
  if (operation === 'mark' && completedOnly.value) return
  const ids =
    operation === 'mark'
      ? selectedUncompleted.value.map((task) => task.id)
      : selectedCompleted.value.map((task) => task.id)
  if (ids.length === 0) return
  previewError.value = ''
  errorMessage.value = ''
  previewTrigger.value = operation
  previewSelectedIds.value = ids
  checkedPrereqIds.value = new Set()
  previewOperation.value = operation
  void nextTick(() => previewTitleRef.value?.focus({ preventScroll: true }))
}

function cancelPreview(): void {
  if (previewOperation.value === '') return
  const trigger = previewTrigger.value
  previewOperation.value = ''
  previewSelectedIds.value = []
  checkedPrereqIds.value = new Set()
  previewError.value = ''
  void nextTick(() => {
    const target = trigger === 'mark' ? previewMarkRef.value : previewUnmarkRef.value
    target?.focus({ preventScroll: true })
  })
}

function confirmPreview(): void {
  if (!releaseReady.value || previewOperation.value === '') return
  const operation = previewOperation.value
  const ids = previewConfirmIds.value
  if (ids.length === 0) return
  const snapshot = progress.applyBatch(ids, operation === 'mark')
  if (!snapshot) {
    previewError.value = '当前尚未绑定剧情目录，无法保存进度。'
    return
  }
  const before = new Set(snapshot.beforeIds)
  const after = new Set(snapshot.afterIds)
  const added = snapshot.afterIds.filter((id) => !before.has(id))
  const removed = snapshot.beforeIds.filter((id) => !after.has(id))
  const changeCount = operation === 'mark' ? added.length : removed.length
  previewOperation.value = ''
  previewSelectedIds.value = []
  checkedPrereqIds.value = new Set()
  previewError.value = ''
  selectedIds.value = new Set()
  if (changeCount > 0) {
    lastBatch.value = { snapshot, operation, changeCount }
    resultMessage.value =
      operation === 'mark'
        ? `已标记完成 ${changeCount} 项任务`
        : `已撤销 ${changeCount} 项任务的完成标记`
    resultKind.value = 'success'
  } else {
    lastBatch.value = null
    resultMessage.value =
      operation === 'mark'
        ? '所选任务此前均已完成，没有产生变更'
        : '所选任务均未处于已完成状态，没有产生变更'
    resultKind.value = 'notice'
  }
  void nextTick(() => resultRef.value?.focus({ preventScroll: true }))
}

const undoAvailable = computed(
  () =>
    previewOperation.value === '' &&
    releaseReady.value &&
    lastBatch.value !== null &&
    lastBatch.value.snapshot.release === boundRelease.value,
)

function sameIds(a: readonly number[], b: readonly number[]): boolean {
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] !== b[i]) return false
  }
  return true
}

function undoCurrentBatch(): void {
  const batch = lastBatch.value
  if (!batch || !undoAvailable.value) return
  lastBatch.value = null
  const ok = progress.undoBatch(batch.snapshot)
  if (ok) {
    resultMessage.value = '已撤销本次批量操作'
    resultKind.value = 'success'
    selectedIds.value = new Set()
  } else {
    resultMessage.value = '当前进度已变化，无法仅撤销本次批次'
    resultKind.value = 'notice'
  }
  void nextTick(() => resultRef.value?.focus({ preventScroll: true }))
}

watch(
  () => progress.ids.value,
  (ids) => {
    if (!lastBatch.value) return
    if (!sameIds(ids, lastBatch.value.snapshot.afterIds)) {
      lastBatch.value = null
    }
  },
)

/* ==========================================================================
 * Scope changes: release/mode switching must isolate every operation
 * ========================================================================== */

function resetInteraction(): void {
  selectedIds.value = new Set()
  previewOperation.value = ''
  previewSelectedIds.value = []
  checkedPrereqIds.value = new Set()
  previewError.value = ''
  errorMessage.value = ''
  resultMessage.value = ''
  resultKind.value = 'success'
  lastBatch.value = null
  filterText.value = ''
  visibleLimit.value = SHOW_STEP
}

const scopeKey = computed(
  () => `${completedOnly.value ? '1' : '0'}|${boundRelease.value}|${releaseReady.value ? '1' : '0'}`,
)

watch(
  scopeKey,
  () => {
    resetInteraction()
    if (releaseReady.value && !completedOnly.value) {
      void ensurePrerequisites()
    } else {
      abortPrerequisiteLoad()
      prereqState.value = 'idle'
      prereqPackage.value = null
      prereqReason.value = ''
    }
  },
  { immediate: true },
)

/* ==========================================================================
 * Focus / keyboard / scroll lock
 * ========================================================================== */

const dialogRef = ref<HTMLElement | null>(null)
const filterRef = ref<HTMLInputElement | null>(null)
const previewTitleRef = ref<HTMLElement | null>(null)
const previewMarkRef = ref<HTMLButtonElement | null>(null)
const previewUnmarkRef = ref<HTMLButtonElement | null>(null)
const resultRef = ref<HTMLElement | null>(null)
const liveMessage = ref('')
let liveTimer = 0
let scrollLocked = false
let previousBodyOverflow = ''
let keydownAttached = false

function announce(message: string): void {
  liveMessage.value = ''
  if (liveTimer) window.clearTimeout(liveTimer)
  liveTimer = window.setTimeout(() => {
    liveTimer = 0
    liveMessage.value = message
  }, 20)
}

const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

function focusableElements(): HTMLElement[] {
  const root = dialogRef.value
  if (!root) return []
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (el) =>
      el.getAttribute('aria-hidden') !== 'true' &&
      (el.offsetWidth > 0 || el.offsetHeight > 0 || el.getClientRects().length > 0),
  )
}

function closePanel(): void {
  emit('close')
}

function handleEscape(): void {
  if (previewOperation.value !== '') {
    cancelPreview()
    return
  }
  closePanel()
}

/** dialog 内 Esc：输入法组合态（isComposing / keyCode 229）不得当成关闭/返回。 */
function onDialogEscape(event: KeyboardEvent): void {
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  event.stopPropagation()
  handleEscape()
}

function onWindowKeydown(event: KeyboardEvent): void {
  if (event.isComposing || event.keyCode === 229) return
  if (event.key === 'Escape' || event.key === 'Esc') {
    event.preventDefault()
    event.stopPropagation()
    handleEscape()
    return
  }
  if (event.key !== 'Tab') return
  const focusables = focusableElements()
  if (focusables.length === 0) {
    event.preventDefault()
    dialogRef.value?.focus({ preventScroll: true })
    return
  }
  const first = focusables[0]
  const last = focusables[focusables.length - 1]
  const active = document.activeElement as HTMLElement | null
  if (!active || !dialogRef.value?.contains(active)) {
    event.preventDefault()
    ;(event.shiftKey ? last : first).focus()
    return
  }
  if (event.shiftKey && active === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && active === last) {
    event.preventDefault()
    first.focus()
  }
}

function lockBodyScroll(): void {
  if (scrollLocked) return
  previousBodyOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
  scrollLocked = true
}

function unlockBodyScroll(): void {
  if (!scrollLocked) return
  document.body.style.overflow = previousBodyOverflow
  scrollLocked = false
}

function attachKeydown(): void {
  if (keydownAttached) return
  window.addEventListener('keydown', onWindowKeydown)
  keydownAttached = true
}

function detachKeydown(): void {
  if (!keydownAttached) return
  window.removeEventListener('keydown', onWindowKeydown)
  keydownAttached = false
}

onMounted(() => {
  lockBodyScroll()
  attachKeydown()
  void nextTick(() => {
    filterRef.value?.focus({ preventScroll: true })
  })
})

onActivated(() => {
  lockBodyScroll()
  attachKeydown()
})

onDeactivated(() => {
  detachKeydown()
  unlockBodyScroll()
})

onBeforeUnmount(() => {
  detachKeydown()
  if (liveTimer) {
    window.clearTimeout(liveTimer)
    liveTimer = 0
  }
  unlockBodyScroll()
  abortPrerequisiteLoad()
})

watch([resultMessage, previewOperation], () => {
  if (resultMessage.value && previewOperation.value === '') announce(resultMessage.value)
})

watch(previewOperation, (value) => {
  if (value === 'mark') announce('批量标记预览已打开，前置建议默认未勾选')
  else if (value === 'unmark') announce('批量撤销预览已打开')
})
</script>

<template>
  <div
    class="pm-backdrop"
    data-testid="progress-manager-backdrop"
    @click.self="closePanel"
  >
    <section
      id="progress-manager-dialog"
      ref="dialogRef"
      class="pm-dialog"
      data-testid="progress-manager"
      :data-completed-only="completedOnly ? 'true' : 'false'"
      :data-release="boundRelease"
      role="dialog"
      aria-modal="true"
      aria-labelledby="progress-manager-title"
      tabindex="-1"
      @keydown.esc="onDialogEscape"
    >
      <p class="pm-sr" role="status" aria-live="polite">{{ liveMessage }}</p>
      <header class="pm-head">
        <div class="pm-heading">
          <p class="pm-kicker">STORY PROGRESS</p>
          <h2 id="progress-manager-title" class="pm-title" data-testid="progress-manager-title">
            进度管理
          </h2>
        </div>
        <button
          type="button"
          class="pm-close"
          data-testid="progress-manager-close"
          aria-label="关闭进度管理"
          title="关闭进度管理（Esc）"
          @click="closePanel"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M6 6l12 12M18 6 6 18" stroke-linecap="round" />
          </svg>
        </button>
      </header>

      <div class="pm-body">
        <p v-if="completedOnly" class="pm-limited-note" data-testid="manager-limited-note">
          只看已完成模式：仅列出已完成任务；未完成任务与前置建议不会展示。
        </p>

        <template v-if="previewOperation === ''">
          <div class="pm-meta-row">
            <span class="pm-scope" data-testid="manager-scope">{{ scopeText }}</span>
            <span class="pm-result-count" data-testid="manager-result-count">{{ resultCountText }}</span>
            <span class="pm-selected-count" data-testid="manager-selected-count">
              已选 {{ selectedCount }} 项
            </span>
          </div>

          <p v-if="!completedOnly && releaseReady" class="pm-prereq-status" data-testid="manager-prereq-status">
            {{ prereqStatusText }}
          </p>

          <div class="pm-toolbar">
            <label class="pm-search">
              <span class="pm-sr">按任务名或 ID 筛选</span>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
                <circle cx="10.8" cy="10.8" r="6.3" />
                <path d="m15.6 15.6 4.2 4.2" stroke-linecap="round" />
              </svg>
              <input
                id="progress-manager-filter"
                ref="filterRef"
                v-model="filterText"
                type="search"
                class="pm-search-input"
                data-testid="manager-filter"
                placeholder="按任务名或 ID 筛选"
                aria-label="按任务名或 ID 筛选"
                autocomplete="off"
                autocapitalize="off"
                spellcheck="false"
                maxlength="80"
              />
            </label>
            <button
              v-if="filterText"
              type="button"
              class="pm-tool-btn"
              data-testid="manager-filter-clear"
              @click="clearFilter"
            >
              清除筛选
            </button>
            <button
              type="button"
              class="pm-tool-btn"
              data-testid="manager-select-all"
              :disabled="!releaseReady || filteredTasks.length === 0"
              @click="selectAllFiltered"
            >
              全选当前筛选
            </button>
            <button
              type="button"
              class="pm-tool-btn"
              data-testid="manager-clear-selection"
              :disabled="selectedCount === 0"
              @click="clearSelection"
            >
              清空选择
            </button>
          </div>

          <p v-if="errorMessage" class="pm-error" data-testid="manager-error" role="alert">
            {{ errorMessage }}
          </p>

          <div
            v-if="resultMessage"
            ref="resultRef"
            class="pm-result"
            :class="`is-${resultKind}`"
            data-testid="manager-result"
            role="status"
            aria-live="polite"
            tabindex="-1"
          >
            <span class="pm-result-text">{{ resultMessage }}</span>
            <button
              v-if="undoAvailable"
              type="button"
              class="pm-undo-btn"
              data-testid="manager-undo-batch"
              title="仅撤销本次批量操作，不影响此前已完成的进度"
              @click="undoCurrentBatch"
            >
              仅撤销本次批量操作
            </button>
          </div>

          <div v-if="emptyState" class="pm-empty" data-testid="manager-empty" role="status">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
              <path d="M5 5.5h14v13H5zM8.5 9.5h7M8.5 13h5" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            <p class="pm-empty-title">{{ emptyState.title }}</p>
            <p class="pm-empty-desc">{{ emptyState.desc }}</p>
          </div>

          <template v-else>
            <ul class="pm-list" data-testid="manager-list" aria-label="任务列表">
              <li
                v-for="task in visibleTasks"
                :key="task.id"
                class="pm-task"
                :class="{ 'is-selected': isSelected(task.id), 'is-completed': progress.completed(task.id) }"
                data-testid="manager-task"
                :data-quest-id="task.id"
                :data-completed="progress.completed(task.id) ? 'true' : 'false'"
                :data-chapter-id="task.chapterId"
              >
                <label class="pm-task-main">
                  <input
                    type="checkbox"
                    class="pm-check"
                    data-testid="manager-task-check"
                    :data-quest-id="task.id"
                    :checked="isSelected(task.id)"
                    :aria-label="`选择任务 ${task.name} #${task.id}`"
                    @change="toggleSelected(task.id)"
                  />
                  <span class="pm-task-copy">
                    <span class="pm-task-name" data-testid="manager-task-name">{{ task.name }}</span>
                    <span class="pm-task-meta">
                      <span class="pm-task-id">#{{ task.id }}</span>
                      <span class="pm-dot" aria-hidden="true">·</span>
                      <span class="pm-task-chapter">{{ chapterLabel(task.chapterId, task.chapterTitle) }}</span>
                    </span>
                  </span>
                  <span
                    class="pm-state-pill"
                    :class="{ 'is-done': progress.completed(task.id) }"
                    data-testid="manager-task-status"
                  >
                    {{ progress.completed(task.id) ? '已完成' : '未完成' }}
                  </span>
                </label>
              </li>
            </ul>
            <div v-if="remainingTasks > 0" class="pm-more-row">
              <button
                type="button"
                class="pm-tool-btn"
                data-testid="manager-show-more"
                @click="showMore"
              >
                显示更多（剩余 {{ remainingTasks }} 项）
              </button>
              <span class="pm-more-hint">当前显示前 {{ visibleTasks.length }} 项，可用筛选快速缩小范围</span>
            </div>
          </template>
        </template>

        <template v-else>
          <div
            class="pm-preview"
            data-testid="manager-preview"
            :data-operation="previewOperation"
          >
            <h3
              ref="previewTitleRef"
              class="pm-preview-title"
              data-testid="manager-preview-title"
              tabindex="-1"
            >
              {{ previewTitleText }}
            </h3>

            <template v-if="previewOperation === 'mark'">
              <p class="pm-preview-summary">{{ previewMarkSummary }}</p>
              <section class="pm-preview-section" aria-labelledby="pm-preview-selected-title">
                <h4 id="pm-preview-selected-title" class="pm-preview-subtitle">本次将标记的任务</h4>
                <ul class="pm-preview-list">
                  <li
                    v-for="task in previewSelectedVisible"
                    :key="task.id"
                    class="pm-preview-item"
                    data-testid="manager-preview-task"
                    :data-quest-id="task.id"
                  >
                    <span class="pm-task-name">{{ task.name }}</span>
                    <span class="pm-task-meta">
                      <span class="pm-task-id">#{{ task.id }}</span>
                      <span class="pm-dot" aria-hidden="true">·</span>
                      <span>{{ chapterLabel(task.chapterId, task.chapterTitle) }}</span>
                    </span>
                  </li>
                </ul>
                <p v-if="previewSelectedOverflow > 0" class="pm-more-hint">
                  仅显示前 {{ PREVIEW_LIMIT }} 项，确认时仍会处理全部 {{ previewSelectedTasks.length }} 项。
                </p>
              </section>

              <section class="pm-preview-section" aria-labelledby="pm-prereq-title">
                <h4 id="pm-prereq-title" class="pm-preview-subtitle">需要先完成的前置任务</h4>
                <p
                  v-if="previewPrereqLead"
                  class="pm-prereq-lead"
                  data-testid="manager-prereq-lead"
                >
                  {{ previewPrereqLead }}
                </p>
                <p v-if="previewPrereqNote" class="pm-prereq-note" data-testid="manager-prereq-note">
                  {{ previewPrereqNote }}
                </p>
                <ul
                  v-if="suggestionVisible.length > 0"
                  class="pm-prereq-list"
                  data-testid="manager-prereq-options"
                >
                  <li
                    v-for="task in suggestionVisible"
                    :key="task.id"
                    class="pm-prereq-item"
                    data-testid="manager-prereq"
                    :data-quest-id="task.id"
                  >
                    <label class="pm-prereq-main">
                      <input
                        type="checkbox"
                        class="pm-check"
                        data-testid="manager-prereq-check"
                        :data-quest-id="task.id"
                        :checked="isPrereqChecked(task.id)"
                        :aria-label="`一并标记前置任务 ${task.name} #${task.id}`"
                        @change="togglePrereq(task.id)"
                      />
                      <span class="pm-task-copy">
                        <span class="pm-task-name">{{ task.name }}</span>
                        <span class="pm-task-meta">
                          <span class="pm-task-id">#{{ task.id }}</span>
                          <span class="pm-dot" aria-hidden="true">·</span>
                          <span>{{ chapterLabel(task.chapterId, task.chapterTitle) }}</span>
                        </span>
                      </span>
                      <span class="pm-suggest-pill">前置</span>
                    </label>
                  </li>
                </ul>
                <p v-else class="pm-prereq-empty" data-testid="manager-prereq-empty">
                  {{ previewPrereqEmptyText }}
                </p>
                <p v-if="suggestionOverflow > 0" class="pm-more-hint">
                  仅显示前 {{ PREVIEW_LIMIT }} 项前置任务；未显示的不会自动勾选。
                </p>
              </section>
            </template>

            <template v-else>
              <p class="pm-preview-summary">
                将撤销所选 {{ previewSelectedTasks.length }} 项任务的完成标记，其他已完成任务不受影响。
              </p>
              <section class="pm-preview-section" aria-labelledby="pm-preview-unmark-title">
                <h4 id="pm-preview-unmark-title" class="pm-preview-subtitle">本次将撤销的已完成任务</h4>
                <ul class="pm-preview-list">
                  <li
                    v-for="task in previewSelectedVisible"
                    :key="task.id"
                    class="pm-preview-item"
                    data-testid="manager-preview-task"
                    :data-quest-id="task.id"
                  >
                    <span class="pm-task-name">{{ task.name }}</span>
                    <span class="pm-task-meta">
                      <span class="pm-task-id">#{{ task.id }}</span>
                      <span class="pm-dot" aria-hidden="true">·</span>
                      <span>{{ chapterLabel(task.chapterId, task.chapterTitle) }}</span>
                    </span>
                  </li>
                </ul>
                <p v-if="previewSelectedOverflow > 0" class="pm-more-hint">
                  仅显示前 {{ PREVIEW_LIMIT }} 项，确认时仍会处理全部 {{ previewSelectedTasks.length }} 项。
                </p>
              </section>
            </template>

            <p v-if="previewError" class="pm-error" data-testid="manager-error" role="alert">
              {{ previewError }}
            </p>
          </div>
        </template>
      </div>

      <footer class="pm-foot">
        <template v-if="previewOperation === ''">
          <div class="pm-foot-actions">
            <button
              v-if="!completedOnly"
              ref="previewMarkRef"
              type="button"
              class="pm-btn is-primary"
              data-testid="manager-preview"
              :disabled="!releaseReady || selectedUncompleted.length === 0"
              @click="openPreview('mark')"
            >
              预览批量标记
            </button>
            <button
              ref="previewUnmarkRef"
              type="button"
              class="pm-btn"
              :class="{ 'is-primary': completedOnly }"
              data-testid="manager-preview-unmark"
              :disabled="!releaseReady || selectedCompleted.length === 0"
              @click="openPreview('unmark')"
            >
              预览批量撤销
            </button>
          </div>
          <button
            type="button"
            class="pm-btn pm-btn-ghost"
            data-testid="manager-close"
            @click="closePanel"
          >
            关闭
          </button>
        </template>
        <template v-else>
          <p v-if="previewOperation === 'mark' && checkedPrereqCount > 0" class="pm-foot-hint">
            将一并标记已勾选的 {{ checkedPrereqCount }} 项前置任务。
          </p>
          <div class="pm-foot-actions">
            <button
              type="button"
              class="pm-btn pm-btn-ghost"
              data-testid="manager-cancel"
              @click="cancelPreview"
            >
              返回列表
            </button>
            <button
              type="button"
              class="pm-btn is-primary"
              data-testid="manager-confirm"
              :disabled="!canConfirmPreview"
              @click="confirmPreview"
            >
              <template v-if="previewOperation === 'mark'">
                确认标记 {{ previewConfirmCount }} 项
              </template>
              <template v-else>确认撤销 {{ previewConfirmCount }} 项</template>
            </button>
          </div>
        </template>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.pm-sr {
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

.pm-backdrop {
  position: fixed;
  inset: 0;
  z-index: 920;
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

.pm-backdrop,
.pm-backdrop *,
.pm-backdrop *::before,
.pm-backdrop *::after {
  box-sizing: border-box;
}

.pm-backdrop :where(button, input) {
  font: inherit;
  color: inherit;
}

.pm-backdrop button:focus-visible,
.pm-backdrop input:focus-visible,
.pm-dialog:focus-visible {
  outline: 2px solid var(--ex-gold-strong, #f1d6a0);
  outline-offset: 2px;
}

.pm-backdrop input[type='search']::-webkit-search-decoration,
.pm-backdrop input[type='search']::-webkit-search-cancel-button,
.pm-backdrop input[type='search']::-webkit-search-results-button {
  -webkit-appearance: none;
  appearance: none;
}

.pm-dialog {
  width: min(760px, 100%);
  max-height: min(88vh, 860px);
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

.pm-head {
  flex: 0 0 auto;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px 10px 20px;
  border-bottom: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
}

.pm-heading {
  min-width: 0;
}

.pm-kicker {
  margin: 0 0 2px;
  color: var(--ex-gold-dim, #a68b5c);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.22em;
}

.pm-title {
  margin: 0;
  color: #f5f0e5;
  font-family: var(--ex-serif, 'Noto Serif SC', 'Source Han Serif SC', 'Songti SC', 'STSong', 'SimSun', serif);
  font-size: 20px;
  font-weight: 600;
  letter-spacing: 0.04em;
  line-height: 1.4;
}

.pm-close {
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
}

.pm-close svg {
  width: 17px;
  height: 17px;
}

.pm-close:hover {
  border-color: var(--ex-line, rgba(216, 184, 122, 0.28));
  background: rgba(216, 184, 122, 0.08);
  color: var(--ex-gold-strong, #f1d6a0);
}

.pm-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 12px 20px 14px;
  overscroll-behavior: contain;
}

.pm-limited-note {
  margin: 0 0 10px;
  padding: 8px 10px;
  border: 1px solid rgba(216, 184, 122, 0.24);
  border-radius: 9px;
  background: rgba(216, 184, 122, 0.06);
  color: var(--ex-text-soft, #c3c9d2);
  font-size: 12px;
  line-height: 1.65;
}

.pm-meta-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px 12px;
  margin-bottom: 8px;
  font-size: 12px;
  line-height: 1.6;
}

.pm-scope {
  color: var(--ex-gold-strong, #f1d6a0);
  font-weight: 600;
}

.pm-result-count,
.pm-selected-count {
  color: var(--ex-text-soft, #c3c9d2);
}

.pm-selected-count {
  margin-left: auto;
  color: var(--ex-text-soft, #c3c9d2);
  font-weight: 600;
}

.pm-prereq-status {
  margin: 0 0 8px;
  color: var(--ex-text-dim, #8c96a6);
  font-size: 11.5px;
  line-height: 1.65;
}

.pm-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.pm-search {
  position: relative;
  flex: 1 1 240px;
  min-width: 0;
  display: flex;
  align-items: center;
  min-height: 42px;
  border: 1px solid rgba(160, 178, 205, 0.2);
  border-radius: 11px;
  background: rgba(8, 12, 18, 0.62);
}

.pm-search:focus-within {
  border-color: var(--ex-gold, #d8b87a);
}

.pm-search svg {
  flex: 0 0 auto;
  width: 15px;
  height: 15px;
  margin-left: 12px;
  color: var(--ex-text-dim, #8c96a6);
}

.pm-search-input {
  flex: 1 1 auto;
  min-width: 0;
  height: 40px;
  padding: 0 12px 0 9px;
  border: 0;
  background: transparent;
  color: var(--ex-text, #ece6da);
  font-size: 13.5px;
  outline: none;
}

.pm-search-input::placeholder {
  color: var(--ex-text-dim, #8c96a6);
}

.pm-search-input:focus-visible {
  outline: none;
}

.pm-tool-btn {
  flex: 0 0 auto;
  min-height: 36px;
  padding: 0 11px;
  border: 1px solid var(--ex-line, rgba(216, 184, 122, 0.28));
  border-radius: 9px;
  background: rgba(13, 19, 28, 0.62);
  color: var(--ex-text-soft, #c3c9d2);
  font-size: 12px;
  line-height: 1.4;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}

.pm-tool-btn:hover:not(:disabled) {
  border-color: var(--ex-gold, #d8b87a);
  background: rgba(216, 184, 122, 0.12);
  color: var(--ex-gold-strong, #f1d6a0);
}

.pm-tool-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.pm-error {
  margin: 0 0 9px;
  padding: 8px 10px;
  border: 1px solid rgba(231, 160, 143, 0.34);
  border-radius: 9px;
  background: rgba(231, 160, 143, 0.08);
  color: #f0b8ac;
  font-size: 12.5px;
  line-height: 1.6;
}

.pm-result {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: 0 0 10px;
  padding: 9px 11px;
  border: 1px solid rgba(143, 185, 217, 0.32);
  border-radius: 10px;
  background: rgba(143, 185, 217, 0.08);
  color: var(--ex-text-soft, #c3c9d2);
  font-size: 12.5px;
  line-height: 1.6;
}

.pm-result.is-notice {
  border-color: rgba(216, 184, 122, 0.34);
  background: rgba(216, 184, 122, 0.09);
}

.pm-result:focus-visible {
  outline: 2px solid var(--ex-gold-strong, #f1d6a0);
  outline-offset: 2px;
}

.pm-result-text {
  min-width: 0;
  flex: 1 1 auto;
}

.pm-undo-btn {
  flex: 0 0 auto;
  min-height: 34px;
  padding: 0 11px;
  border: 1px solid rgba(216, 184, 122, 0.5);
  border-radius: 9px;
  background: rgba(216, 184, 122, 0.13);
  color: var(--ex-gold-strong, #f1d6a0);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.pm-undo-btn:hover,
.pm-undo-btn:focus-visible {
  border-color: var(--ex-gold-strong, #f1d6a0);
  background: rgba(216, 184, 122, 0.2);
}

.pm-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 180px;
  padding: 24px 16px;
  text-align: center;
  border: 1px dashed var(--ex-line-soft, rgba(160, 178, 205, 0.18));
  border-radius: 12px;
}

.pm-empty svg {
  width: 26px;
  height: 26px;
  margin-bottom: 8px;
  color: var(--ex-gold-dim, #a68b5c);
}

.pm-empty-title {
  margin: 0 0 4px;
  color: var(--ex-text, #ece6da);
  font-size: 14px;
  font-weight: 600;
}

.pm-empty-desc {
  margin: 0;
  max-width: 420px;
  color: var(--ex-text-dim, #8c96a6);
  font-size: 12.5px;
  line-height: 1.7;
}

.pm-list,
.pm-prereq-list,
.pm-preview-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.pm-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.pm-task,
.pm-prereq-item,
.pm-preview-item {
  border: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
  border-radius: 11px;
  background: rgba(13, 19, 28, 0.5);
}

.pm-task.is-selected {
  border-color: rgba(216, 184, 122, 0.52);
  background: rgba(216, 184, 122, 0.08);
}

.pm-task-main,
.pm-prereq-main {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 52px;
  padding: 8px 11px;
  cursor: pointer;
}

.pm-check {
  flex: 0 0 auto;
  width: 18px;
  height: 18px;
  margin: 0;
  accent-color: #d8b87a;
  cursor: pointer;
}

.pm-task-copy {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.pm-task-name {
  color: var(--ex-text, #ece6da);
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.pm-task-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  color: var(--ex-text-dim, #8c96a6);
  font-size: 11.5px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.pm-task-id {
  color: var(--ex-gold-dim, #a68b5c);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.pm-dot {
  opacity: 0.7;
}

.pm-state-pill,
.pm-suggest-pill {
  flex: 0 0 auto;
  padding: 2px 8px;
  border: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.18));
  border-radius: 999px;
  color: var(--ex-text-dim, #8c96a6);
  font-size: 10.5px;
  line-height: 1.6;
  white-space: nowrap;
}

.pm-state-pill.is-done,
.pm-suggest-pill {
  border-color: rgba(216, 184, 122, 0.36);
  background: rgba(216, 184, 122, 0.09);
  color: var(--ex-gold-strong, #f1d6a0);
}

.pm-more-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
}

.pm-more-hint {
  color: var(--ex-text-dim, #8c96a6);
  font-size: 11.5px;
  line-height: 1.6;
}

.pm-preview-title {
  margin: 0 0 8px;
  color: var(--ex-gold-strong, #f1d6a0);
  font-family: var(--ex-serif, 'Noto Serif SC', 'Source Han Serif SC', 'Songti SC', 'STSong', 'SimSun', serif);
  font-size: 18px;
  font-weight: 600;
  line-height: 1.4;
}

.pm-preview-title:focus-visible {
  outline: 2px solid var(--ex-gold-strong, #f1d6a0);
  outline-offset: 3px;
}

.pm-preview-summary {
  margin: 0 0 12px;
  color: var(--ex-text-soft, #c3c9d2);
  font-size: 13px;
  line-height: 1.7;
}

.pm-preview-section {
  margin: 0 0 14px;
  padding: 11px 12px;
  border: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
  border-radius: 12px;
  background: rgba(10, 15, 23, 0.42);
}

.pm-preview-subtitle {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px 10px;
  margin: 0 0 8px;
  color: var(--ex-text, #ece6da);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.5;
}

.pm-preview-optional {
  color: var(--ex-gold-dim, #a68b5c);
  font-size: 11px;
  font-weight: 500;
}

.pm-preview-list,
.pm-prereq-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.pm-preview-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 10px;
}

.pm-prereq-note {
  margin: 0 0 8px;
  padding: 7px 9px;
  border: 1px solid rgba(216, 184, 122, 0.24);
  border-radius: 8px;
  background: rgba(216, 184, 122, 0.06);
  color: var(--ex-text-soft, #c3c9d2);
  font-size: 11.5px;
  line-height: 1.65;
}

.pm-prereq-lead {
  margin: 0 0 8px;
  color: var(--ex-text-soft, #c3c9d2);
  font-size: 12px;
  line-height: 1.65;
}

.pm-prereq-empty {
  margin: 0;
  color: var(--ex-text-dim, #8c96a6);
  font-size: 12px;
  line-height: 1.65;
}

.pm-foot {
  flex: 0 0 auto;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding: 10px 20px 14px;
  border-top: 1px solid var(--ex-line-soft, rgba(160, 178, 205, 0.14));
}

.pm-foot-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.pm-foot-actions:only-child {
  margin-left: auto;
}

.pm-foot-hint {
  flex: 1 1 100%;
  margin: 0;
  color: var(--ex-text-dim, #8c96a6);
  font-size: 11.5px;
  line-height: 1.6;
}

.pm-btn {
  flex: 0 0 auto;
  min-height: 38px;
  padding: 0 14px;
  border: 1px solid var(--ex-line, rgba(216, 184, 122, 0.32));
  border-radius: 10px;
  background: rgba(13, 19, 28, 0.7);
  color: var(--ex-text, #ece6da);
  font-size: 13px;
  line-height: 1.4;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}

.pm-btn:hover:not(:disabled) {
  border-color: var(--ex-gold-strong, #f1d6a0);
  background: rgba(216, 184, 122, 0.13);
  color: var(--ex-gold-strong, #f1d6a0);
}

.pm-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.pm-btn.is-primary {
  border-color: #d8b87a;
  background: #d8b87a;
  color: #141a22;
  font-weight: 600;
}

.pm-btn.is-primary:hover:not(:disabled) {
  background: #f1d6a0;
  color: #141a22;
}

.pm-btn-ghost {
  background: transparent;
  color: var(--ex-text-soft, #c3c9d2);
}

@media (max-width: 560px) {
  .pm-backdrop {
    padding: 10px;
    align-items: flex-end;
  }

  .pm-dialog {
    max-height: min(92vh, 860px);
    border-radius: 16px 16px 12px 12px;
  }

  .pm-head {
    padding: 12px 12px 8px 14px;
  }

  .pm-body {
    padding: 10px 12px 12px;
  }

  .pm-foot {
    padding: 9px 12px 12px;
  }

  .pm-tool-btn,
  .pm-btn,
  .pm-undo-btn {
    min-height: 44px;
  }

  .pm-foot-actions {
    width: 100%;
  }

  .pm-foot-actions .pm-btn {
    flex: 1 1 auto;
  }

  .pm-task-main,
  .pm-prereq-main {
    min-height: 56px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .pm-backdrop,
  .pm-backdrop *,
  .pm-backdrop *::before,
  .pm-backdrop *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
    scroll-behavior: auto !important;
  }
}
</style>
