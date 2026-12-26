/**
 * progress.ts
 *
 * 本机「只看已完成」进度单例：
 *  - 普通模式（enabled=false）不限制任何内容；开启后只允许当前 release 下已标记完成的任务。
 *  - 完成记录按 release 隔离，release 仅在目录成功载入后通过 bindRelease(release) 绑定；
 *    未绑定时 enabled 下全部不可见（allows/completed 均为 false，ids 为空）。
 *  - 持久化对应 localStorage 中按 release 分组的整数任务 ID；读取、解析、写入任何异常都静默降级，
 *    不抛错、不阻塞页面。
 */
import { computed, ref } from 'vue'
import type { ComputedRef, Ref } from 'vue'

export interface ProgressController {
  /** 是否开启「只看已完成」模式（初始值从本机存储容错恢复） */
  enabled: Ref<boolean>
  /** 当前已绑定 release 的已完成任务 ID（正整数、去重、升序）；未绑定时为空 */
  ids: ComputedRef<number[]>
  /** 当前已绑定 release；仅由 bindRelease 在目录成功载入后设置；未绑定时为空字符串 */
  release: ComputedRef<string>
  /** 由 App.vue 在目录成功载入后调用；非法 release 忽略（不会清空已绑定状态） */
  bindRelease: (release: string) => void
  /** 开关「只看已完成」模式并持久化 */
  setEnabled: (value: boolean) => void
  /** 切换当前 release 下某个任务的完成标记；非法 ID 或未绑定时忽略 */
  toggleQuest: (id: number) => void
  /** 当前模式下该任务是否可见：普通模式恒为 true；限定模式要求已绑定且已完成 */
  allows: (id: number) => boolean
  /** 当前已绑定 release 下该任务是否已被标记完成（未绑定/非法 ID 为 false） */
  completed: (id: number) => boolean
  /**
   * 批量设置当前 release 的完成状态（只写一次持久化）；返回本次批次内存快照，
   * 供 undoBatch 在不影响其它进度的情况下仅撤销本次操作；未绑定时返回 null。
   */
  applyBatch: (ids: readonly number[], completed: boolean) => ProgressBatchSnapshot | null
  /**
   * 仅当仍处于同一 release 且当前完成集合严格等于快照 afterIds 时恢复 beforeIds；
   * 否则拒绝（避免覆盖期间的单任务/其它批次修改）。成功返回 true。
   */
  undoBatch: (snapshot: ProgressBatchSnapshot) => boolean
}

export interface ProgressBatchSnapshot {
  release: string
  beforeIds: number[]
  afterIds: number[]
}

const STORAGE_KEY = 'ffxiv.progress.v1'
const STORAGE_VERSION = 1
const RELEASE_RE = /^[A-Za-z0-9_-]+$/
const MAX_IDS_PER_RELEASE = 20000
const MAX_RELEASES = 128

interface PersistedProgress {
  version: typeof STORAGE_VERSION
  enabled: boolean
  byRelease: Record<string, number[]>
}

function isValidQuestId(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}

function isValidRelease(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && RELEASE_RE.test(value)
}

function sanitizeIds(raw: unknown): number[] {
  if (!Array.isArray(raw)) return []
  const unique = new Set<number>()
  for (const value of raw) {
    if (isValidQuestId(value) && unique.size < MAX_IDS_PER_RELEASE) unique.add(value)
  }
  return Array.from(unique).sort((a, b) => a - b)
}

function sanitizePersisted(raw: unknown): PersistedProgress {
  const state: PersistedProgress = { version: STORAGE_VERSION, enabled: false, byRelease: {} }
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return state
  const record = raw as Record<string, unknown>
  state.enabled = record.enabled === true
  const groups = record.byRelease
  if (!groups || typeof groups !== 'object' || Array.isArray(groups)) return state
  let count = 0
  for (const [release, ids] of Object.entries(groups as Record<string, unknown>)) {
    if (!isValidRelease(release) || count >= MAX_RELEASES) continue
    state.byRelease[release] = sanitizeIds(ids)
    count += 1
  }
  return state
}

function readPersisted(): PersistedProgress {
  if (typeof window === 'undefined') {
    return { version: STORAGE_VERSION, enabled: false, byRelease: {} }
  }
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (!raw) return { version: STORAGE_VERSION, enabled: false, byRelease: {} }
    let parsed: unknown
    try {
      parsed = JSON.parse(raw)
    } catch {
      return { version: STORAGE_VERSION, enabled: false, byRelease: {} }
    }
    return sanitizePersisted(parsed)
  } catch {
    // localStorage 被禁用、配额异常或安全策略抛错时退回内存默认值
    return { version: STORAGE_VERSION, enabled: false, byRelease: {} }
  }
}

function createProgress(): ProgressController {
  const initial = readPersisted()
  const enabled = ref<boolean>(initial.enabled)
  const byRelease = ref<Record<string, number[]>>(initial.byRelease)
  const activeRelease = ref<string>('')

  const release = computed<string>(() => activeRelease.value)
  const ids = computed<number[]>(() => {
    const current = activeRelease.value
    if (!current) return []
    return byRelease.value[current] ?? []
  })
  const idSet = computed<Set<number>>(() => new Set(ids.value))

  function persist(): void {
    if (typeof window === 'undefined') return
    try {
      const payload: PersistedProgress = {
        version: STORAGE_VERSION,
        enabled: enabled.value,
        byRelease: byRelease.value,
      }
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(payload))
    } catch {
      // 持久化失败（隐私模式/配额满/禁用存储）不影响当前会话的内存行为
    }
  }

  function bindRelease(value: string): void {
    if (!isValidRelease(value)) return
    if (activeRelease.value === value) return
    activeRelease.value = value
  }

  function setEnabled(value: boolean): void {
    const next = value === true
    if (enabled.value === next) return
    enabled.value = next
    persist()
  }

  function toggleQuest(id: number): void {
    if (!isValidQuestId(id)) return
    const current = activeRelease.value
    if (!current) return
    const nextSet = new Set(byRelease.value[current] ?? [])
    if (nextSet.has(id)) {
      nextSet.delete(id)
    } else if (nextSet.size < MAX_IDS_PER_RELEASE) {
      nextSet.add(id)
    } else {
      return
    }
    const nextIds = Array.from(nextSet).sort((a, b) => a - b)
    byRelease.value = { ...byRelease.value, [current]: nextIds }
    persist()
  }

  function allows(id: number): boolean {
    if (!enabled.value) return true
    if (!isValidQuestId(id)) return false
    if (!activeRelease.value) return false
    return idSet.value.has(id)
  }

  function completed(id: number): boolean {
    if (!isValidQuestId(id)) return false
    if (!activeRelease.value) return false
    return idSet.value.has(id)
  }

  function isCanonicalIds(value: unknown): value is number[] {
    if (!Array.isArray(value)) return false
    for (let i = 0; i < value.length; i += 1) {
      if (!isValidQuestId(value[i])) return false
      if (i > 0 && (value[i] as number) <= (value[i - 1] as number)) return false
    }
    return true
  }

  function applyBatch(
    ids: readonly number[],
    completedTarget: boolean,
  ): ProgressBatchSnapshot | null {
    const current = activeRelease.value
    if (!current) return null
    if (!Array.isArray(ids)) return null
    const beforeIds = [...(byRelease.value[current] ?? [])]
    const nextSet = new Set(beforeIds)
    let changed = false
    for (const id of ids) {
      if (!isValidQuestId(id)) continue
      if (completedTarget === true) {
        if (nextSet.has(id)) continue
        if (nextSet.size >= MAX_IDS_PER_RELEASE) continue
        nextSet.add(id)
        changed = true
      } else if (nextSet.delete(id)) {
        changed = true
      }
    }
    const afterIds = Array.from(nextSet).sort((a, b) => a - b)
    if (changed) {
      byRelease.value = { ...byRelease.value, [current]: afterIds }
      persist()
    }
    return { release: current, beforeIds, afterIds }
  }

  function undoBatch(snapshot: ProgressBatchSnapshot): boolean {
    if (!snapshot || typeof snapshot !== 'object') return false
    if (!isValidRelease(snapshot.release) || snapshot.release !== activeRelease.value) {
      return false
    }
    if (!isCanonicalIds(snapshot.beforeIds) || !isCanonicalIds(snapshot.afterIds)) {
      return false
    }
    const current = byRelease.value[activeRelease.value] ?? []
    if (current.length !== snapshot.afterIds.length) return false
    for (let i = 0; i < current.length; i += 1) {
      if (current[i] !== snapshot.afterIds[i]) return false
    }
    byRelease.value = {
      ...byRelease.value,
      [activeRelease.value]: [...snapshot.beforeIds],
    }
    persist()
    return true
  }

  return {
    enabled,
    ids,
    release,
    bindRelease,
    setEnabled,
    toggleQuest,
    allows,
    completed,
    applyBatch,
    undoBatch,
  }
}

/** 全应用共享同一个响应式单例（所有组件读写同一份进度/模式） */
const progressSingleton: ProgressController = createProgress()

export function useProgress(): ProgressController {
  return progressSingleton
}
