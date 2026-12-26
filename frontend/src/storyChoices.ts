/**
 * Optional source-choice overlay: loading, validation and per-(release, quest)
 * caching. Display lives in StoryChoices.vue; StoryReader only wires this
 * controller to the current quest lifecycle.
 *
 * Contract (docs/story-choices.md §1.2):
 * - request only when the current quest has a non-empty kind2 prompt beat;
 * - at most one attempt per (release, questId), caching success and failure;
 * - validate the exact package shape; any failure silently means "no options";
 * - abort/ignore stale responses when the quest changes, locks or unmounts.
 */
import { ref, type Ref } from 'vue'

export interface ChoiceBeatLike {
  kind: number
  text: string
}

export interface StoryChoicesHost {
  /** Fetch JSON with the reader's timeout/abort semantics. */
  fetchChoices: (url: string, signal: AbortSignal) => Promise<unknown>
  /** Build the static choices URL for a release/quest. */
  choicesUrl: (release: string, questId: number) => string
  /** True while the reader still shows this release/quest in an allowed state. */
  isStillCurrent?: (release: string, questId: number) => boolean
}

export interface StoryChoicesController {
  /** Validated option lines keyed by decimal zero-based beat index. */
  options: Ref<Record<string, string[]>>
  optionsFor: (beatIndex: number) => string[]
  load: (release: string, questId: number, beats: readonly ChoiceBeatLike[]) => void
  clear: () => void
  cancel: () => void
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isAbortLike(error: unknown): boolean {
  if (typeof error !== 'object' || error === null) return false
  const candidate = error as { code?: unknown; name?: unknown }
  return candidate.code === 'abort' || candidate.name === 'AbortError'
}

/** True when the quest has at least one kind2 prompt beat that can carry options. */
export function hasChoicePrompt(beats: readonly ChoiceBeatLike[]): boolean {
  return beats.some((beat) => beat.kind === 2 && beat.text.trim().length > 0)
}

/**
 * Validate a choices package against the current release/quest and published
 * beats. Invalid entries are dropped; a wrong release/quest or non-object
 * package yields an empty map (silently no options).
 */
export function validateQuestChoices(
  raw: unknown,
  release: string,
  questId: number,
  beats: readonly ChoiceBeatLike[],
): Record<string, string[]> {
  if (!isRecord(raw)) return {}
  if (raw.release !== release || raw.questId !== questId) return {}
  if (!isRecord(raw.lines)) return {}
  const lines: Record<string, string[]> = {}
  for (const [beatKey, rawOptions] of Object.entries(raw.lines)) {
    if (!/^(0|[1-9]\d*)$/.test(beatKey)) continue
    const beatIndex = Number(beatKey)
    if (!Number.isSafeInteger(beatIndex) || beatIndex < 0 || beatIndex >= beats.length) continue
    if (beats[beatIndex]?.kind !== 2) continue
    if (!Array.isArray(rawOptions)) continue
    const options: string[] = []
    for (const rawOption of rawOptions) {
      if (typeof rawOption !== 'string') continue
      const text = rawOption.trim()
      if (text) options.push(text)
    }
    if (options.length === 0) continue
    lines[String(beatIndex)] = options
  }
  return lines
}

export function createStoryChoicesController(host: StoryChoicesHost): StoryChoicesController {
  const options = ref<Record<string, string[]>>({})
  const cache = new Map<string, Record<string, string[]>>()
  let run = 0
  let abort: AbortController | null = null

  function cancel(): void {
    run += 1
    abort?.abort()
    abort = null
  }

  function clear(): void {
    cancel()
    options.value = {}
  }

  function optionsFor(beatIndex: number): string[] {
    return options.value[String(beatIndex)] ?? []
  }

  /** Optional on-demand choices overlay; absent/invalid package silently means no options. */
  function load(release: string, questId: number, beats: readonly ChoiceBeatLike[]): void {
    if (!release || !Number.isSafeInteger(questId) || questId < 0) {
      clear()
      return
    }
    if (host.isStillCurrent && !host.isStillCurrent(release, questId)) {
      clear()
      return
    }
    const cacheKey = `${release}:${questId}`
    if (cache.has(cacheKey)) {
      cancel()
      options.value = { ...(cache.get(cacheKey) ?? {}) }
      return
    }
    if (!hasChoicePrompt(beats)) {
      cancel()
      options.value = {}
      return
    }
    cancel()
    const myRun = run
    const controller = new AbortController()
    abort = controller
    void (async () => {
      try {
        const raw = await host.fetchChoices(host.choicesUrl(release, questId), controller.signal)
        if (myRun !== run) return
        if (host.isStillCurrent && !host.isStillCurrent(release, questId)) return
        const lines = validateQuestChoices(raw, release, questId, beats)
        cache.set(cacheKey, lines)
        options.value = { ...lines }
      } catch (error) {
        if (myRun !== run || isAbortLike(error)) return
        // Missing/404/parse/shape/timeout: optional overlay is simply absent.
        cache.set(cacheKey, {})
        if (!host.isStillCurrent || host.isStillCurrent(release, questId)) options.value = {}
      } finally {
        if (abort === controller) abort = null
      }
    })()
  }

  return { options, optionsFor, load, clear, cancel }
}
