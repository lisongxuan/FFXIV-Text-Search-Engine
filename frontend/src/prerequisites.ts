/**
 * prerequisites.ts
 *
 * 可选静态前置包 `story/prerequisites/<release>.json` 的校验与保守必经前置计算。
 *
 * 包结构：{ release: string, quests: { "<qid>": { all: number[], any: number[], unknown: boolean } } }
 *  - all（AND 全部必经）/ any（OR 任选其一）；all/any 最多一项非空。
 *  - unknown=true 表示该任务前置不完整/语义不明：必须停止展开，不采用其 all/any 部分。
 *
 * 计算规则（只按数字 ID，绝不按任务名）：
 *  - all：并集（直接前置自身 + 其保守必经闭包）；
 *  - any：各分支 ({分支 id} ∪ 分支闭包) 的交集；
 *  - 多选任务：各任务闭包取并集（AND 并集）；
 *  - unknown / 缺失条目 / 非法引用：停止该处展开并标记；
 *  - 环：在访问栈上检测并停止该边，不重复计入；
 *  - 结果排除已选任务与已完成任务，且只保留目录内任务，按 ID 升序返回（UI 可按目录排序展示）。
 *
 * 性能实现：每个节点闭包结果按节点缓存（无环节点跨目标/多选/全选复用）；显式栈迭代
 * （不依赖 JS 调用栈，支持长链）；访问栈上的环保守停止且不缓存受环影响的中间结果；
 * 当选中 ∪ 已完成已覆盖全部目录任务（例如全选）时直接跳过闭包遍历（无候选可推荐）。
 */
import { STORY_RELEASE_RE, storyAssetUrl } from './storyBridge'

export interface PrerequisiteEntry {
  all: number[]
  any: number[]
  unknown: boolean
}

export interface PrerequisitesPackage {
  release: string
  quests: Record<string, PrerequisiteEntry>
}

export type PrerequisitesParseResult =
  | { ok: true; package: PrerequisitesPackage }
  | { ok: false; reason: string }

export type PrerequisitesLoadResult =
  | { status: 'ready'; package: PrerequisitesPackage }
  | { status: 'missing'; reason: string }
  | { status: 'invalid'; reason: string }

export interface PrerequisiteComputationOptions {
  /** 当前 release 目录内的任务 ID 判断（越界/未知 ID 不进入建议） */
  isCatalogQuest: (id: number) => boolean
  /** 当前 release 已完成的 ID；不出现在建议中（无需勾选） */
  completedIds?: ReadonlySet<number>
  /**
   * 可选：当前 release 全部目录任务 ID。提供时，若选中 ∪ 已完成覆盖全部目录任务，
   * 直接返回空建议（全选/近乎全选无候选时跳过闭包开销）。
   */
  catalogIds?: ReadonlySet<number>
}

export interface PrerequisiteSuggestionResult {
  /** 保守必经前置 ID（已排除已选/已完成/目录外，升序） */
  ids: number[]
  /** 遇到 unknown 条目、缺失条目或非法引用；只停止而不推测 */
  unknown: boolean
  /** 前置图存在环（已在环边停止） */
  cycle: boolean
  /** 选中任务或途中节点在包中缺少条目 */
  missing: boolean
  /** 包内引用指向当前目录之外的 ID */
  invalidReference: boolean
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isValidQuestId(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}

function exactKeys(value: Record<string, unknown>, keys: readonly string[]): boolean {
  const actual = Object.keys(value)
  return actual.length === keys.length && keys.every((key) => Object.prototype.hasOwnProperty.call(value, key))
}

function parseIdList(raw: unknown, where: string): { ok: true; ids: number[] } | { ok: false; reason: string } {
  if (!Array.isArray(raw)) return { ok: false, reason: `${where} 必须是数组` }
  const unique = new Set<number>()
  for (const value of raw) {
    if (!isValidQuestId(value)) return { ok: false, reason: `${where} 只能包含正整数任务 ID` }
    unique.add(value)
  }
  return { ok: true, ids: Array.from(unique).sort((a, b) => a - b) }
}

/** 严格校验前置包；任一结构/字段不合法即整包 invalid（消费端退回纯手动选择）。 */
export function parsePrerequisitesPackage(
  raw: unknown,
  expectedRelease: string,
): PrerequisitesParseResult {
  if (typeof expectedRelease !== 'string' || !STORY_RELEASE_RE.test(expectedRelease)) {
    return { ok: false, reason: 'expected release 非法' }
  }
  if (!isRecord(raw)) return { ok: false, reason: '根节点必须是对象' }
  if (!exactKeys(raw, ['release', 'quests'])) {
    return { ok: false, reason: '根节点必须且只能包含 release/quests' }
  }
  if (typeof raw.release !== 'string' || raw.release !== expectedRelease) {
    return { ok: false, reason: 'release 与当前剧情目录不一致' }
  }
  if (!isRecord(raw.quests)) return { ok: false, reason: 'quests 必须是对象' }
  const quests: Record<string, PrerequisiteEntry> = {}
  for (const [key, value] of Object.entries(raw.quests)) {
    if (!/^(0|[1-9][0-9]*)$/.test(key)) {
      return { ok: false, reason: `任务 key 不是规范正整数: ${key}` }
    }
    const qid = Number(key)
    if (!isValidQuestId(qid) || String(qid) !== key) {
      return { ok: false, reason: `任务 key 超出安全整数范围: ${key}` }
    }
    if (!isRecord(value)) {
      return { ok: false, reason: `任务 ${key} 的条目必须是对象` }
    }
    if (!exactKeys(value, ['all', 'any', 'unknown'])) {
      return { ok: false, reason: `任务 ${key} 必须且只能包含 all/any/unknown` }
    }
    if (typeof value.unknown !== 'boolean') {
      return { ok: false, reason: `任务 ${key}.unknown 必须是布尔值` }
    }
    const all = parseIdList(value.all, `任务 ${key}.all`)
    if (!all.ok) return { ok: false, reason: all.reason }
    const any = parseIdList(value.any, `任务 ${key}.any`)
    if (!any.ok) return { ok: false, reason: any.reason }
    if (all.ids.length > 0 && any.ids.length > 0) {
      return { ok: false, reason: `任务 ${key} 的 all/any 不能同时非空` }
    }
    quests[key] = { all: all.ids, any: any.ids, unknown: value.unknown }
  }
  return { ok: true, package: { release: raw.release, quests } }
}

/**
 * 读取可选前置包：404/网络失败 → missing；JSON/结构/release 不匹配 → invalid；
 * 任何失败都只代表“无前置建议”，绝不阻塞手动选择；abort 时原样抛出。
 */
export async function loadPrerequisites(
  release: string,
  signal?: AbortSignal,
): Promise<PrerequisitesLoadResult> {
  if (typeof release !== 'string' || !STORY_RELEASE_RE.test(release)) {
    return { status: 'invalid', reason: 'release 非法' }
  }
  let response: Response
  try {
    response = await fetch(storyAssetUrl(`story/prerequisites/${release}.json`), {
      method: 'GET',
      headers: { Accept: 'application/json' },
      cache: 'no-store',
      signal,
    })
  } catch (error) {
    if (signal?.aborted) throw error
    return { status: 'missing', reason: '无法访问前置数据' }
  }
  if (response.status === 404) return { status: 'missing', reason: '未找到前置数据' }
  if (!response.ok) return { status: 'missing', reason: `前置数据不可用（HTTP ${response.status}）` }
  let raw: unknown
  try {
    raw = await response.json()
  } catch (error) {
    if (signal?.aborted) throw error
    return { status: 'invalid', reason: '前置数据不是有效 JSON' }
  }
  const parsed = parsePrerequisitesPackage(raw, release)
  if (!parsed.ok) return { status: 'invalid', reason: parsed.reason }
  return { status: 'ready', package: parsed.package }
}

interface Expansion {
  ids: Set<number>
  unknown: boolean
  cycle: boolean
  missing: boolean
  invalidReference: boolean
}

function emptyExpansion(): Expansion {
  return { ids: new Set(), unknown: false, cycle: false, missing: false, invalidReference: false }
}

function mergeExpansion(target: Expansion, source: Expansion): void {
  for (const id of source.ids) target.ids.add(id)
  mergeExpansionFlags(target, source)
}

function mergeExpansionFlags(target: Expansion, source: Expansion): void {
  target.unknown = target.unknown || source.unknown
  target.cycle = target.cycle || source.cycle
  target.missing = target.missing || source.missing
  target.invalidReference = target.invalidReference || source.invalidReference
}

function intersectSets(a: Set<number>, b: Set<number>): Set<number> {
  const out = new Set<number>()
  for (const id of a) {
    if (b.has(id)) out.add(id)
  }
  return out
}

interface Frame {
  qid: number
  mode: 'all' | 'any'
  refs: number[]
  index: number
  result: Expansion
  common: Set<number> | null
  parentRef: number | null
}

type NodeStart = { done: true; result: Expansion } | { done: false; frame: Frame }

/**
 * 节点闭包缓存上限（条目数）：真实全目录最大闭包 963，全部可缓存；
 * 超长合成链/超大闭包超过上限时不再缓存，允许父节点直接接管（steal）集合，
 * 避免逐层复制导致 O(N²) 内存/时间。
 */
const NODE_CACHE_LIMIT = 1200

/**
 * 建立节点帧。missing/unknown/空前置等无需展开的节点直接得到确定结果；
 * 其余节点返回显式栈帧，由调用方迭代处理（避免递归深栈）。
 */
function startNode(
  pkg: PrerequisitesPackage,
  qid: number,
): NodeStart {
  const entry = pkg.quests[String(qid)]
  if (!entry) {
    return {
      done: true,
      result: { ...emptyExpansion(), missing: true, unknown: true },
    }
  }
  if (entry.unknown) {
    // 不可把部分列表当完整前置：停止展开、不采用 all/any。
    return { done: true, result: { ...emptyExpansion(), unknown: true } }
  }
  if (entry.all.length === 0 && entry.any.length === 0) {
    return { done: true, result: emptyExpansion() }
  }
  const allMode = entry.all.length > 0
  return {
    done: false,
    frame: {
      qid,
      mode: allMode ? 'all' : 'any',
      refs: allMode ? entry.all : entry.any,
      index: 0,
      result: emptyExpansion(),
      common: null,
      parentRef: null,
    },
  }
}

/**
 * 把子节点闭包结果并入父帧（all：含直接前置；any：并入当前分支后取交集）。
 * stealable=true 表示 child 未写入缓存且不会被复用，all 帧在自身结果为空时可直接接管集合，
 * 长链逐层合并因此为均摊 O(1)，不会造成 O(N²) 复制。
 */
function applyChildResult(
  parent: Frame,
  ref: number,
  child: Expansion,
  stealable = false,
): void {
  if (parent.mode === 'all') {
    if (stealable && parent.result.ids.size === 0 && child.ids.size > 0) {
      parent.result.ids = child.ids
    } else {
      for (const id of child.ids) parent.result.ids.add(id)
    }
    parent.result.ids.add(ref)
    mergeExpansionFlags(parent.result, child)
    return
  }
  parent.result.unknown = parent.result.unknown || child.unknown
  parent.result.cycle = parent.result.cycle || child.cycle
  parent.result.missing = parent.result.missing || child.missing
  parent.result.invalidReference = parent.result.invalidReference || child.invalidReference
  const branch = new Set<number>()
  branch.add(ref)
  for (const id of child.ids) branch.add(id)
  parent.common = parent.common === null ? branch : intersectSets(parent.common, branch)
}

/**
 * 迭代计算单个任务 qid 的保守必经前置（不含 qid 自身）。
 *  - 显式栈后序：无调用栈深度限制（长链安全）；
 *  - cache 按节点复用闭包（多选/全选共享，同一节点至多展开一次；真实全目录无环）；
 *  - active 为当前访问栈：命中即停止该边并标 cycle；
 *  - 含环/受环影响的中间结果不写入 cache（结果与访问路径相关，保守不缓存），
 *    无环节点结果确定且可安全复用。
 */
function evaluateNode(
  pkg: PrerequisitesPackage,
  root: number,
  isCatalogQuest: (id: number) => boolean,
  cache: Map<number, Expansion>,
): Expansion {
  const rootStart = startNode(pkg, root)
  if (rootStart.done) {
    if (!rootStart.result.cycle && rootStart.result.ids.size <= NODE_CACHE_LIMIT) {
      cache.set(root, rootStart.result)
    }
    return rootStart.result
  }
  const active = new Set<number>([root])
  const stack: Frame[] = [rootStart.frame]

  while (stack.length > 0) {
    const top = stack[stack.length - 1]
    let pushed = false
    while (top.index < top.refs.length) {
      const ref = top.refs[top.index]
      top.index += 1
      if (!isCatalogQuest(ref)) {
        top.result.invalidReference = true
        top.result.unknown = true
        if (top.mode === 'any') top.common = new Set<number>()
        continue
      }
      if (active.has(ref)) {
        // 环保守停止：不展开祖先边、不计入前置，只标记 cycle。
        top.result.cycle = true
        if (top.mode === 'any') top.common = new Set<number>()
        continue
      }
      const cached = cache.get(ref)
      if (cached) {
        applyChildResult(top, ref, cached)
        continue
      }
      const childStart = startNode(pkg, ref)
      if (childStart.done) {
        if (!childStart.result.cycle && childStart.result.ids.size <= NODE_CACHE_LIMIT) {
          cache.set(ref, childStart.result)
        }
        applyChildResult(top, ref, childStart.result)
        continue
      }
      childStart.frame.parentRef = ref
      active.add(ref)
      stack.push(childStart.frame)
      pushed = true
      break
    }
    if (pushed) continue

    // 帧完成
    let finalized = top.result
    if (top.mode === 'any') {
      finalized = top.result
      finalized.ids = top.common ?? new Set<number>()
    }
    active.delete(top.qid)
    stack.pop()
    const cacheable =
      !finalized.cycle && finalized.ids.size <= NODE_CACHE_LIMIT
    if (cacheable) {
      // 仅无环且规模有限的结果可复用；受环影响的结果依赖访问路径，保守不缓存。
      cache.set(top.qid, finalized)
    }
    if (stack.length === 0) return finalized
    const parent = stack[stack.length - 1]
    if (top.parentRef !== null) {
      applyChildResult(parent, top.parentRef, finalized, !cacheable)
    }
  }
  return emptyExpansion()
}

/**
 * 对选中的（尚未完成的）任务计算保守必经前置建议。
 * 多选任务取各任务闭包并集；结果排除选中任务、已完成任务与目录外 ID。
 */
export function computePrerequisiteSuggestions(
  pkg: PrerequisitesPackage | null,
  selectedIds: readonly number[],
  options: PrerequisiteComputationOptions,
): PrerequisiteSuggestionResult {
  const empty: PrerequisiteSuggestionResult = {
    ids: [],
    unknown: false,
    cycle: false,
    missing: false,
    invalidReference: false,
  }
  if (!pkg) return empty
  const selected = new Set<number>()
  for (const id of selectedIds) {
    if (isValidQuestId(id)) selected.add(id)
  }
  if (selected.size === 0) return empty
  const completed = options.completedIds ?? new Set<number>()

  // 全选/近乎全选：所有目录任务都已在选中或已完成集合中，不存在可推荐候选，
  // 直接跳过闭包遍历（O(目录数) 早退）；仅目录内选中任务可触发。
  if (options.catalogIds && options.catalogIds.size > 0) {
    let covered = true
    for (const id of options.catalogIds) {
      if (!selected.has(id) && !completed.has(id)) {
        covered = false
        break
      }
    }
    if (covered) {
      let hasInvalidSelected = false
      for (const id of selected) {
        if (!options.isCatalogQuest(id)) {
          hasInvalidSelected = true
          break
        }
      }
      return hasInvalidSelected
        ? { ...empty, invalidReference: true, unknown: true }
        : empty
    }
  }

  /** 本次计算共享的节点闭包缓存（多选/全选共享；不跨调用泄露可变引用）。 */
  const closureCache = new Map<number, Expansion>()
  const result = emptyExpansion()
  for (const target of Array.from(selected).sort((a, b) => a - b)) {
    if (!options.isCatalogQuest(target)) {
      result.invalidReference = true
      result.unknown = true
      continue
    }
    const expanded = evaluateNode(pkg, target, options.isCatalogQuest, closureCache)
    mergeExpansion(result, expanded)
  }
  const ids = Array.from(result.ids)
    .filter(
      (id) =>
        options.isCatalogQuest(id) && !selected.has(id) && !completed.has(id),
    )
    .sort((a, b) => a - b)
  return {
    ids,
    unknown: result.unknown,
    cycle: result.cycle,
    missing: result.missing,
    invalidReference: result.invalidReference,
  }
}
