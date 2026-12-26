<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import {
  FONT_SIZE_OPTIONS,
  LINE_HEIGHT_OPTIONS,
  THEME_OPTIONS,
  favoriteKey,
  type FavoriteLine,
  type ReadingFontSize,
  type ReadingLineHeight,
  type ReadingPreferences,
  type RecentRead,
  type ReadingTheme,
} from './readingShelf'

export interface ShelfCurrentLine {
  beat: number
  excerpt: string
  favorited: boolean
}

interface ReadingShelfProps {
  favorites: FavoriteLine[]
  recent: RecentRead[]
  prefs: ReadingPreferences
  currentRelease: string
  currentVersion: string
  currentLine: ShelfCurrentLine | null
  storageNotice: string
  /** Completed-only mode: clear actions only remove the visible (allowed) entries. */
  clearLimited: boolean
  hiddenFavoritesCount: number
  hiddenRecentCount: number
}

const props = defineProps<ReadingShelfProps>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'jump', target: { questId: number; beat: number | null; release: string }): void
  (e: 'remove-favorite', target: { questId: number; beat: number; release: string }): void
  (e: 'remove-recent', target: { questId: number }): void
  (e: 'clear-favorites'): void
  (e: 'clear-recent'): void
  (e: 'update-prefs', prefs: ReadingPreferences): void
  (e: 'reset-prefs'): void
  (e: 'toggle-current-favorite'): void
  (e: 'dismiss-notice'): void
  (e: 'announce', message: string): void
}>()

type ConfirmKind = 'favorites' | 'recent'

const panelEl = ref<HTMLElement | null>(null)
const closeBtnRef = ref<HTMLButtonElement | null>(null)
const favClearRef = ref<HTMLButtonElement | null>(null)
const recentClearRef = ref<HTMLButtonElement | null>(null)
const confirmCancelRef = ref<HTMLButtonElement | null>(null)
const confirmClear = ref<ConfirmKind | null>(null)

const favoritesClearAria = computed(() =>
  props.clearLimited ? '仅清空当前可见的收藏，未显示的收藏保留' : '清空全部收藏',
)
const recentClearAria = computed(() =>
  props.clearLimited ? '仅清空当前可见的近期阅读记录，未显示的记录保留' : '清空近期阅读历史',
)
const favoritesConfirmLabel = computed(() =>
  props.clearLimited ? '确认仅清空当前可见的收藏' : '确认清空收藏',
)
const recentConfirmLabel = computed(() =>
  props.clearLimited ? '确认仅清空当前可见的近期阅读记录' : '确认清空近期阅读',
)
const favoritesConfirmText = computed(() =>
  props.clearLimited
    ? `确认仅清空当前可见的全部 ${props.favorites.length} 条收藏？未显示的 ${props.hiddenFavoritesCount} 条收藏将保留，退出只看已完成模式后可查看。此操作不可恢复。`
    : `确认清空全部 ${props.favorites.length} 条收藏？此操作不可恢复。`,
)
const recentConfirmText = computed(() =>
  props.clearLimited
    ? `确认仅清空当前可见的全部 ${props.recent.length} 条近期阅读记录？未显示的 ${props.hiddenRecentCount} 条近期阅读记录将保留，退出只看已完成模式后可查看。此操作不可恢复。`
    : `确认清空全部 ${props.recent.length} 条近期阅读记录？此操作不可恢复。`,
)
const confirmActionText = computed(() => (props.clearLimited ? '确认仅清空可见' : '确认清空'))

function questLabel(name: string): string {
  const clean = (name || '').trim()
  return clean || '未命名任务'
}

function excerptOf(text: string, max = 150): string {
  const clean = (text || '').replace(/\s+/g, ' ').trim()
  if (!clean) return '（无文本摘录）'
  return clean.length > max ? `${clean.slice(0, max)}…` : clean
}

function isStale(release: string): boolean {
  return !!props.currentRelease && release !== props.currentRelease
}

function recentMeta(item: RecentRead): string {
  return item.beat !== null && Number.isInteger(item.beat)
    ? `上次读至第 ${item.beat + 1} 行`
    : '上次位置未记录'
}

function setPref<K extends keyof ReadingPreferences>(
  key: K,
  value: ReadingPreferences[K],
): void {
  if (props.prefs[key] === value) return
  emit('update-prefs', { ...props.prefs, [key]: value })
}

function setFontSize(value: ReadingFontSize): void {
  setPref('fontSize', value)
}

function setLineHeight(value: ReadingLineHeight): void {
  setPref('lineHeight', value)
}

function setTheme(value: ReadingTheme): void {
  setPref('theme', value)
}

function focusFallback(): void {
  const target =
    panelEl.value?.querySelector<HTMLElement>('[data-testid="favorite-current"]') ??
    closeBtnRef.value
  target?.focus({ preventScroll: true })
}

function openConfirm(kind: ConfirmKind): void {
  if (confirmClear.value === kind) return
  confirmClear.value = kind
  emit(
    'announce',
    kind === 'favorites'
      ? props.clearLimited
        ? `请确认仅清空当前可见的 ${props.favorites.length} 条收藏，未显示的 ${props.hiddenFavoritesCount} 条收藏将保留`
        : `请确认清空全部 ${props.favorites.length} 条收藏`
      : props.clearLimited
        ? `请确认仅清空当前可见的 ${props.recent.length} 条近期阅读记录，未显示的 ${props.hiddenRecentCount} 条近期阅读记录将保留`
        : `请确认清空全部 ${props.recent.length} 条近期阅读记录`,
  )
  void nextTick(() => {
    confirmCancelRef.value?.focus({ preventScroll: true })
  })
}

function cancelClear(restoreFocus = true): void {
  const kind = confirmClear.value
  if (kind === null) return
  confirmClear.value = null
  emit('announce', '已取消清空')
  if (!restoreFocus) return
  void nextTick(() => {
    const target = kind === 'favorites' ? favClearRef.value : recentClearRef.value
    ;(target ?? closeBtnRef.value)?.focus({ preventScroll: true })
  })
}

function confirmClearAction(kind: ConfirmKind): void {
  confirmClear.value = null
  if (kind === 'favorites') emit('clear-favorites')
  else emit('clear-recent')
  // 列表清空后触发按钮会消失，把焦点留在面板内。
  void nextTick(() => {
    const active = document.activeElement
    if (!panelEl.value || !active || !panelEl.value.contains(active) || active === document.body) {
      closeBtnRef.value?.focus({ preventScroll: true })
    }
  })
}

function removeFavoriteAt(index: number): void {
  const entry = props.favorites[index]
  if (!entry) return
  emit('remove-favorite', {
    questId: entry.questId,
    beat: entry.beat,
    release: entry.release,
  })
  void nextTick(() => {
    const buttons = Array.from(
      panelEl.value?.querySelectorAll<HTMLElement>('[data-testid="favorite-jump"]') ?? [],
    )
    if (buttons.length > 0) {
      buttons[Math.min(index, buttons.length - 1)]?.focus({ preventScroll: true })
    } else {
      focusFallback()
    }
  })
}

function removeRecentAt(index: number): void {
  const entry = props.recent[index]
  if (!entry) return
  emit('remove-recent', { questId: entry.questId })
  void nextTick(() => {
    const buttons = Array.from(
      panelEl.value?.querySelectorAll<HTMLElement>('[data-testid="recent-jump"]') ?? [],
    )
    if (buttons.length > 0) {
      buttons[Math.min(index, buttons.length - 1)]?.focus({ preventScroll: true })
    } else {
      closeBtnRef.value?.focus({ preventScroll: true })
    }
  })
}

/** Esc 的第一层：有清空确认时只取消确认；返回 true 表示已消费。 */
function dismissTopLayer(): boolean {
  if (confirmClear.value !== null) {
    cancelClear(true)
    return true
  }
  return false
}

defineExpose({ dismissTopLayer })
</script>

<template>
  <div class="rs-layer">
    <svg class="rs-sprite" aria-hidden="true" focusable="false" width="0" height="0">
      <symbol id="rs-i-close" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18" /></symbol>
      <symbol id="rs-i-bookmark" viewBox="0 0 24 24">
        <path d="M7 4.5h10a1.5 1.5 0 011.5 1.5v14.2L12 16.9 5.5 20.2V6A1.5 1.5 0 017 4.5z" />
      </symbol>
      <symbol id="rs-i-clock" viewBox="0 0 24 24">
        <circle cx="12" cy="12" r="8.2" />
        <path d="M12 7.5V12l3 2" />
      </symbol>
      <symbol id="rs-i-sliders" viewBox="0 0 24 24">
        <path d="M4 7h9M17 7h3M4 12h3M11 12h9M4 17h11M19 17h1" />
        <circle cx="15" cy="7" r="2" />
        <circle cx="9" cy="12" r="2" />
        <circle cx="17" cy="17" r="2" />
      </symbol>
      <symbol id="rs-i-trash" viewBox="0 0 24 24">
        <path d="M4 7h16M9 7V4.8h6V7M6.5 7l.8 12.2h9.4L17.5 7M10 11v5M14 11v5" />
      </symbol>
    </svg>

    <div
      class="rs-backdrop"
      data-testid="shelf-backdrop"
      aria-hidden="true"
      @click="emit('close')"
    ></div>

    <section
      id="sr-shelf"
      ref="panelEl"
      class="rs-panel"
      :class="'rs-theme-' + prefs.theme"
      :data-theme="prefs.theme"
      role="dialog"
      aria-modal="true"
      aria-labelledby="sr-shelf-title"
      data-testid="shelf-panel"
      tabindex="-1"
    >
      <header class="rs-head">
        <div class="rs-head-copy">
          <p class="rs-eyebrow">READING SHELF</p>
          <h2 id="sr-shelf-title" class="rs-title">书签与阅读设置</h2>
        </div>
        <button
          ref="closeBtnRef"
          type="button"
          class="rs-close"
          data-testid="shelf-close"
          aria-label="关闭书签与阅读设置"
          title="关闭（Esc）"
          @click="emit('close')"
        >
          <svg class="rs-icon" aria-hidden="true"><use href="#rs-i-close" /></svg>
        </button>
      </header>

      <div class="rs-body">
        <p
          v-if="storageNotice"
          class="rs-notice"
          role="status"
          data-testid="shelf-storage-warning"
        >
          <span class="rs-notice-mark" aria-hidden="true">!</span>
          <span class="rs-notice-text">{{ storageNotice }}</span>
          <button
            type="button"
            class="rs-notice-dismiss"
            data-testid="shelf-storage-warning-dismiss"
            aria-label="关闭存储提示"
            title="关闭提示"
            @click="emit('dismiss-notice')"
          >
            <svg class="rs-icon" aria-hidden="true"><use href="#rs-i-close" /></svg>
          </button>
        </p>

        <!-- 收藏的行 -->
        <section class="rs-section" aria-labelledby="rs-fav-title">
          <div class="rs-section-head">
            <h3 id="rs-fav-title" class="rs-section-title">
              <svg class="rs-icon" aria-hidden="true"><use href="#rs-i-bookmark" /></svg>
              <span>收藏的行</span>
              <span class="rs-count" data-testid="favorites-count">{{ favorites.length }}</span>
            </h3>
            <button
              v-if="favorites.length > 0"
              ref="favClearRef"
              type="button"
              class="rs-clear-btn"
              data-testid="favorites-clear"
              :aria-expanded="confirmClear === 'favorites'"
              :aria-label="favoritesClearAria"
              :data-clear-scope="clearLimited ? 'visible' : 'all'"
              :data-hidden-count="hiddenFavoritesCount"
              @click="openConfirm('favorites')"
            >
              {{ clearLimited ? '清空可见' : '清空' }}
            </button>
          </div>

          <div v-if="currentLine" class="rs-current" data-testid="favorite-current-row">
            <button
              type="button"
              class="rs-current-btn"
              :class="{ 'is-active': currentLine.favorited }"
              :aria-pressed="currentLine.favorited"
              data-testid="favorite-current"
              @click="emit('toggle-current-favorite')"
            >
              <svg class="rs-icon" aria-hidden="true"><use href="#rs-i-bookmark" /></svg>
              <span>{{ currentLine.favorited ? '已收藏当前行' : '收藏当前行' }}</span>
            </button>
            <p class="rs-current-hint" data-testid="favorite-current-hint">
              当前行 · 第 {{ currentLine.beat + 1 }} 行：{{ currentLine.excerpt }}
            </p>
          </div>

          <div
            v-if="confirmClear === 'favorites'"
            class="rs-confirm"
            role="group"
            :aria-label="favoritesConfirmLabel"
            data-testid="favorites-clear-confirm"
            :data-clear-scope="clearLimited ? 'visible' : 'all'"
            :data-hidden-count="hiddenFavoritesCount"
          >
            <p class="rs-confirm-text" data-testid="favorites-clear-confirm-text">{{ favoritesConfirmText }}</p>
            <div class="rs-confirm-actions">
              <button
                ref="confirmCancelRef"
                type="button"
                class="rs-btn rs-btn--ghost"
                data-testid="favorites-clear-cancel"
                @click="cancelClear(true)"
              >
                取消
              </button>
              <button
                type="button"
                class="rs-btn rs-btn--danger"
                data-testid="favorites-clear-confirm-btn"
                @click="confirmClearAction('favorites')"
              >
                {{ confirmActionText }}
              </button>
            </div>
          </div>

          <ul v-if="favorites.length > 0" class="rs-list rs-fav-list">
            <li
              v-for="(fav, index) in favorites"
              :key="favoriteKey(fav)"
              class="rs-item"
              data-testid="favorite-item"
              :data-favorite-key="favoriteKey(fav)"
              :data-quest-id="fav.questId"
              :data-beat="fav.beat"
              :data-release="fav.release"
              :data-stale="isStale(fav.release) ? 'true' : 'false'"
            >
              <button
                type="button"
                class="rs-item-main"
                data-testid="favorite-jump"
                :aria-label="'跳转到收藏：' + questLabel(fav.questName) + ' 第 ' + (fav.beat + 1) + ' 行'"
                @click="
                  emit('jump', {
                    questId: fav.questId,
                    beat: fav.beat,
                    release: fav.release,
                  })
                "
              >
                <span class="rs-item-top">
                  <span class="rs-item-quest">{{ questLabel(fav.questName) }}</span>
                  <span v-if="isStale(fav.release)" class="rs-badge rs-badge--stale">旧版本</span>
                </span>
                <span class="rs-item-excerpt">{{ excerptOf(fav.text) }}</span>
                <span class="rs-item-meta">
                  第 {{ fav.beat + 1 }} 行<span v-if="fav.speaker"> · {{ fav.speaker }}</span>
                </span>
              </button>
              <button
                type="button"
                class="rs-item-remove"
                data-testid="favorite-remove"
                :aria-label="'删除收藏：' + questLabel(fav.questName) + ' 第 ' + (fav.beat + 1) + ' 行'"
                title="删除收藏"
                @click="removeFavoriteAt(index)"
              >
                <svg class="rs-icon" aria-hidden="true"><use href="#rs-i-trash" /></svg>
              </button>
            </li>
          </ul>
          <p v-else class="rs-empty" data-testid="favorites-empty">
            还没有收藏。阅读时点击正文行右侧的书签图标，或在有可见行时点上方「收藏当前行」，即可在本机收藏这一行。
          </p>
        </section>

        <!-- 近期阅读 -->
        <section class="rs-section" aria-labelledby="rs-recent-title">
          <div class="rs-section-head">
            <h3 id="rs-recent-title" class="rs-section-title">
              <svg class="rs-icon" aria-hidden="true"><use href="#rs-i-clock" /></svg>
              <span>近期阅读</span>
              <span class="rs-count" data-testid="recent-count">{{ recent.length }}</span>
            </h3>
            <button
              v-if="recent.length > 0"
              ref="recentClearRef"
              type="button"
              class="rs-clear-btn"
              data-testid="recent-clear"
              :aria-expanded="confirmClear === 'recent'"
              :aria-label="recentClearAria"
              :data-clear-scope="clearLimited ? 'visible' : 'all'"
              :data-hidden-count="hiddenRecentCount"
              @click="openConfirm('recent')"
            >
              {{ clearLimited ? '清空可见' : '清空' }}
            </button>
          </div>

          <div
            v-if="confirmClear === 'recent'"
            class="rs-confirm"
            role="group"
            :aria-label="recentConfirmLabel"
            data-testid="recent-clear-confirm"
            :data-clear-scope="clearLimited ? 'visible' : 'all'"
            :data-hidden-count="hiddenRecentCount"
          >
            <p class="rs-confirm-text" data-testid="recent-clear-confirm-text">{{ recentConfirmText }}</p>
            <div class="rs-confirm-actions">
              <button
                ref="confirmCancelRef"
                type="button"
                class="rs-btn rs-btn--ghost"
                data-testid="recent-clear-cancel"
                @click="cancelClear(true)"
              >
                取消
              </button>
              <button
                type="button"
                class="rs-btn rs-btn--danger"
                data-testid="recent-clear-confirm-btn"
                @click="confirmClearAction('recent')"
              >
                {{ confirmActionText }}
              </button>
            </div>
          </div>

          <ul v-if="recent.length > 0" class="rs-list rs-recent-list">
            <li
              v-for="(item, index) in recent"
              :key="item.questId"
              class="rs-item"
              data-testid="recent-item"
              :data-quest-id="item.questId"
              :data-beat="item.beat === null ? '' : item.beat"
              :data-release="item.release"
              :data-stale="isStale(item.release) ? 'true' : 'false'"
            >
              <button
                type="button"
                class="rs-item-main"
                data-testid="recent-jump"
                :aria-label="'继续阅读：' + questLabel(item.name)"
                @click="
                  emit('jump', {
                    questId: item.questId,
                    beat: item.beat,
                    release: item.release,
                  })
                "
              >
                <span class="rs-item-top">
                  <span class="rs-item-quest">{{ questLabel(item.name) }}</span>
                  <span v-if="isStale(item.release)" class="rs-badge rs-badge--stale">旧版本</span>
                </span>
                <span class="rs-item-meta rs-item-meta--recent">{{ recentMeta(item) }}</span>
              </button>
              <button
                type="button"
                class="rs-item-remove"
                data-testid="recent-remove"
                :aria-label="'从近期阅读中删除：' + questLabel(item.name)"
                title="从近期阅读中删除"
                @click="removeRecentAt(index)"
              >
                <svg class="rs-icon" aria-hidden="true"><use href="#rs-i-trash" /></svg>
              </button>
            </li>
          </ul>
          <p v-else class="rs-empty" data-testid="recent-empty">
            暂无近期阅读记录。打开任意任务后会自动记在这里。
          </p>
        </section>

        <!-- 阅读设置 -->
        <section class="rs-section rs-section--prefs" aria-labelledby="rs-prefs-title">
          <div class="rs-section-head">
            <h3 id="rs-prefs-title" class="rs-section-title">
              <svg class="rs-icon" aria-hidden="true"><use href="#rs-i-sliders" /></svg>
              <span>阅读设置</span>
            </h3>
            <button
              type="button"
              class="rs-clear-btn rs-reset-btn"
              data-testid="prefs-reset"
              title="恢复默认字号、行距与主题"
              @click="emit('reset-prefs')"
            >
              恢复默认
            </button>
          </div>

          <fieldset class="rs-field">
            <legend class="rs-legend">字号</legend>
            <div class="rs-seg rs-seg--4" role="group" aria-label="字号">
              <button
                v-for="option in FONT_SIZE_OPTIONS"
                :key="option.value"
                type="button"
                class="rs-seg-btn"
                :class="{ 'is-active': prefs.fontSize === option.value }"
                :aria-pressed="prefs.fontSize === option.value"
                :aria-label="'字号：' + option.label"
                :data-testid="'font-' + option.value"
                :data-value="option.value"
                @click="setFontSize(option.value)"
              >
                {{ option.label }}
              </button>
            </div>
          </fieldset>

          <fieldset class="rs-field">
            <legend class="rs-legend">行距</legend>
            <div class="rs-seg rs-seg--3" role="group" aria-label="行距">
              <button
                v-for="option in LINE_HEIGHT_OPTIONS"
                :key="option.value"
                type="button"
                class="rs-seg-btn"
                :class="{ 'is-active': prefs.lineHeight === option.value }"
                :aria-pressed="prefs.lineHeight === option.value"
                :aria-label="'行距：' + option.label"
                :data-testid="'lineheight-' + option.value"
                :data-value="option.value"
                @click="setLineHeight(option.value)"
              >
                {{ option.label }}
              </button>
            </div>
          </fieldset>

          <fieldset class="rs-field">
            <legend class="rs-legend">主题</legend>
            <div class="rs-seg rs-seg--3" role="group" aria-label="主题">
              <button
                v-for="option in THEME_OPTIONS"
                :key="option.value"
                type="button"
                class="rs-seg-btn rs-seg-btn--theme"
                :class="{ 'is-active': prefs.theme === option.value }"
                :aria-pressed="prefs.theme === option.value"
                :aria-label="'主题：' + option.label"
                :data-testid="'theme-' + option.value"
                :data-value="option.value"
                @click="setTheme(option.value)"
              >
                <span class="rs-swatch" :class="'rs-swatch--' + option.value" aria-hidden="true"></span>
                <span>{{ option.label }}</span>
              </button>
            </div>
          </fieldset>

          <p class="rs-foot-note">收藏、近期阅读与阅读设置只保存在本机浏览器，不会上传。</p>
        </section>
      </div>
    </section>
  </div>
</template>

<style scoped>
.rs-layer {
  position: fixed;
  inset: 0;
  z-index: 64;
  pointer-events: none;
}

.rs-sprite {
  position: absolute;
  width: 0;
  height: 0;
  overflow: hidden;
  pointer-events: none;
}

.rs-icon {
  flex: none;
  width: 1.15em;
  height: 1.15em;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
  vertical-align: -0.16em;
}

.rs-backdrop {
  position: fixed;
  inset: 0;
  z-index: 0;
  background: var(--sr-shelf-scrim, rgba(4, 7, 12, 0.62));
  backdrop-filter: blur(3px);
  -webkit-backdrop-filter: blur(3px);
  pointer-events: auto;
  touch-action: none;
  animation: rs-fade-in 0.18s ease-out both;
}

.rs-panel {
  --rs-panel-bg: var(
    --sr-shelf-bg,
    linear-gradient(165deg, rgba(18, 27, 43, 0.985), rgba(10, 16, 27, 0.985))
  );
  --rs-surface: var(--sr-shelf-surface, rgba(233, 227, 215, 0.045));
  --rs-surface-hover: var(--sr-shelf-surface-hover, rgba(233, 227, 215, 0.085));
  --rs-input-bg: var(--sr-shelf-input-bg, rgba(8, 13, 22, 0.55));
  --rs-active-bg: var(--sr-shelf-active-bg, rgba(226, 193, 127, 0.16));
  --rs-active-border: var(--sr-shelf-active-border, rgba(226, 193, 127, 0.45));
  --rs-danger-bg: var(--sr-shelf-danger-bg, rgba(240, 180, 168, 0.09));
  --rs-danger-border: var(--sr-shelf-danger-border, rgba(240, 180, 168, 0.36));
  --rs-danger-ink: var(--sr-shelf-danger-ink, #f0b4a8);
  --rs-shadow: var(--sr-shelf-shadow, 0 26px 70px rgba(0, 0, 0, 0.56));
  --rs-ink: var(--sr-ink, #e9e3d7);
  --rs-ink-strong: var(--sr-ink-strong, #f8f3e9);
  --rs-ink-soft: var(--sr-ink-soft, #cbc4b6);
  --rs-muted: var(--sr-muted, #9aa5b6);
  --rs-faint: var(--sr-faint, #7b8698);
  --rs-gold: var(--sr-gold, #e2c17f);
  --rs-gold-strong: var(--sr-gold-strong, #f0d49a);
  --rs-gold-dim: var(--sr-gold-dim, #b69455);
  --rs-line: var(--sr-line, rgba(226, 193, 127, 0.16));
  --rs-line-soft: var(--sr-line-soft, rgba(233, 227, 215, 0.08));
  --rs-serif: var(
    --sr-serif,
    'Noto Serif SC',
    'Source Han Serif SC',
    'Songti SC',
    'STSong',
    'SimSun',
    'Times New Roman',
    serif
  );
  --rs-sans: var(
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

  position: fixed;
  top: calc(var(--sr-topbar-h, 64px) + 10px);
  right: 16px;
  z-index: 1;
  display: flex;
  flex-direction: column;
  width: min(392px, calc(100vw - 32px));
  max-height: calc(100vh - var(--sr-topbar-h, 64px) - 26px);
  overflow: hidden;
  border: 1px solid var(--rs-line);
  border-radius: 16px;
  background: var(--rs-panel-bg);
  box-shadow: var(--rs-shadow);
  color: var(--rs-ink);
  font-family: var(--rs-sans);
  font-size: 13px;
  line-height: 1.6;
  text-align: left;
  pointer-events: auto;
  outline: none;
  animation: rs-panel-in 0.2s ease-out both;
}

.rs-panel:focus,
.rs-panel:focus-visible {
  outline: none;
}

.rs-panel :where(h2, h3, p, ul) {
  margin: 0;
}

.rs-panel :where(ul) {
  padding: 0;
  list-style: none;
}

.rs-panel :where(button) {
  margin: 0;
  padding: 0;
  border: 0;
  background: none;
  color: inherit;
  font: inherit;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}

.rs-panel :where(button:disabled) {
  cursor: not-allowed;
}

.rs-panel :where(fieldset) {
  min-width: 0;
  margin: 0;
  padding: 0;
  border: 0;
}

.rs-panel :focus-visible,
.rs-backdrop:focus-visible {
  outline: 2px solid var(--rs-gold-strong);
  outline-offset: 2px;
}

.rs-panel ::selection {
  background: var(--rs-active-bg);
  color: var(--rs-ink-strong);
}

.rs-head {
  display: flex;
  flex: none;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 16px 16px 12px 18px;
  border-bottom: 1px solid var(--rs-line-soft);
}

.rs-head-copy {
  min-width: 0;
}

.rs-eyebrow {
  color: var(--rs-gold);
  font-size: 9.5px;
  font-weight: 600;
  letter-spacing: 0.24em;
  line-height: 1.4;
}

.rs-title {
  margin-top: 3px;
  color: var(--rs-ink-strong);
  font-family: var(--rs-serif);
  font-size: 19px;
  font-weight: 600;
  letter-spacing: 0.06em;
  line-height: 1.35;
}

.rs-close {
  display: inline-grid;
  flex: none;
  place-items: center;
  width: 38px;
  height: 38px;
  border: 1px solid var(--rs-line-soft);
  border-radius: 50%;
  background: var(--rs-surface);
  color: var(--rs-ink-soft);
  font-size: 15px;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.rs-close:hover {
  border-color: var(--rs-active-border);
  background: var(--rs-surface-hover);
  color: var(--rs-ink-strong);
}

.rs-body {
  flex: 1;
  min-height: 0;
  padding: 4px 16px 16px;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-width: thin;
  scrollbar-color: var(--rs-gold-dim) transparent;
  -webkit-overflow-scrolling: touch;
}

.rs-body::-webkit-scrollbar {
  width: 8px;
}

.rs-body::-webkit-scrollbar-thumb {
  border: 2px solid transparent;
  border-radius: 8px;
  background: var(--rs-line);
  background-clip: padding-box;
}

/* ---- storage notice ---- */

.rs-notice {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-top: 10px;
  padding: 8px 8px 8px 10px;
  border: 1px solid var(--rs-danger-border);
  border-radius: 10px;
  background: var(--rs-danger-bg);
  color: var(--rs-ink-soft);
  font-size: 11.5px;
  line-height: 1.65;
}

.rs-notice-mark {
  display: inline-grid;
  flex: none;
  place-items: center;
  width: 18px;
  height: 18px;
  margin-top: 1px;
  border-radius: 50%;
  background: var(--rs-danger-bg);
  color: var(--rs-danger-ink);
  font-size: 11px;
  font-weight: 700;
}

.rs-notice-text {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}

.rs-notice-dismiss {
  display: inline-grid;
  flex: none;
  place-items: center;
  width: 32px;
  height: 32px;
  margin: -4px -2px -4px 0;
  border-radius: 50%;
  color: var(--rs-muted);
  font-size: 12px;
  transition: background-color 0.16s ease, color 0.16s ease;
}

.rs-notice-dismiss:hover {
  background: var(--rs-surface-hover);
  color: var(--rs-ink-strong);
}

/* ---- sections ---- */

.rs-section {
  padding-top: 13px;
}

.rs-section + .rs-section {
  margin-top: 13px;
  border-top: 1px solid var(--rs-line-soft);
}

.rs-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 30px;
  margin-bottom: 7px;
}

.rs-section-title {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  color: var(--rs-ink-strong);
  font-family: var(--rs-serif);
  font-size: 13.5px;
  font-weight: 600;
  letter-spacing: 0.05em;
  line-height: 1.4;
}

.rs-section-title .rs-icon {
  color: var(--rs-gold);
  font-size: 13px;
}

.rs-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 20px;
  height: 18px;
  padding: 0 6px;
  border: 1px solid var(--rs-line-soft);
  border-radius: 999px;
  background: var(--rs-surface);
  color: var(--rs-muted);
  font-family: var(--rs-sans);
  font-size: 10px;
  font-variant-numeric: tabular-nums;
  font-weight: 500;
  letter-spacing: 0;
  line-height: 1;
}

.rs-clear-btn {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  min-height: 30px;
  padding: 0 10px;
  border: 1px solid transparent;
  border-radius: 999px;
  color: var(--rs-muted);
  font-size: 11px;
  letter-spacing: 0.04em;
  white-space: nowrap;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.rs-clear-btn:hover {
  border-color: var(--rs-danger-border);
  background: var(--rs-danger-bg);
  color: var(--rs-danger-ink);
}

.rs-reset-btn:hover {
  border-color: var(--rs-active-border);
  background: var(--rs-surface-hover);
  color: var(--rs-gold-strong);
}

/* ---- current line quick favorite ---- */

.rs-current {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-bottom: 8px;
  padding: 8px;
  border: 1px dashed var(--rs-line);
  border-radius: 11px;
  background: var(--rs-surface);
}

.rs-current-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  width: 100%;
  min-height: 36px;
  padding: 0 10px;
  border: 1px solid var(--rs-active-border);
  border-radius: 9px;
  background: var(--rs-active-bg);
  color: var(--rs-gold-strong);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.05em;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.rs-current-btn:hover {
  border-color: var(--rs-gold);
  background: var(--rs-surface-hover);
}

.rs-current-btn.is-active {
  border-color: var(--rs-gold);
  background: var(--rs-active-bg);
  color: var(--rs-ink-strong);
}

.rs-current-btn.is-active .rs-icon {
  fill: currentColor;
  color: var(--rs-gold-strong);
}

.rs-current-btn .rs-icon {
  font-size: 13px;
}

.rs-current-hint {
  color: var(--rs-muted);
  font-family: var(--rs-serif);
  font-size: 11.5px;
  line-height: 1.6;
  overflow: hidden;
  display: -webkit-box;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

/* ---- confirm ---- */

.rs-confirm {
  margin-bottom: 8px;
  padding: 9px 10px;
  border: 1px solid var(--rs-danger-border);
  border-radius: 10px;
  background: var(--rs-danger-bg);
}

.rs-confirm-text {
  color: var(--rs-ink);
  font-size: 12px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.rs-confirm-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 6px;
  margin-top: 8px;
}

.rs-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 36px;
  padding: 0 13px;
  border: 1px solid transparent;
  border-radius: 9px;
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.04em;
  white-space: nowrap;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.rs-btn--ghost {
  border-color: var(--rs-line-soft);
  background: var(--rs-surface);
  color: var(--rs-ink-soft);
}

.rs-btn--ghost:hover {
  border-color: var(--rs-active-border);
  background: var(--rs-surface-hover);
  color: var(--rs-ink-strong);
}

.rs-btn--danger {
  border-color: var(--rs-danger-border);
  background: var(--rs-danger-bg);
  color: var(--rs-danger-ink);
}

.rs-btn--danger:hover {
  border-color: var(--rs-danger-ink);
  background: var(--rs-danger-bg);
  color: var(--rs-ink-strong);
}

/* ---- lists ---- */

.rs-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.rs-item {
  display: flex;
  align-items: stretch;
  gap: 2px;
  border: 1px solid var(--rs-line-soft);
  border-radius: 11px;
  background: var(--rs-surface);
  transition: background-color 0.16s ease, border-color 0.16s ease;
}

.rs-item:hover,
.rs-item:focus-within {
  border-color: var(--rs-line);
  background: var(--rs-surface-hover);
}

.rs-item-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  align-items: stretch;
  gap: 3px;
  min-width: 0;
  min-height: 44px;
  padding: 8px 4px 8px 11px;
  border-radius: 10px;
  text-align: left;
}

.rs-item-main:focus-visible {
  outline-offset: -2px;
}

.rs-item-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.rs-item-quest {
  min-width: 0;
  overflow: hidden;
  color: var(--rs-gold-strong);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.06em;
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rs-badge {
  display: inline-flex;
  flex: none;
  align-items: center;
  height: 17px;
  padding: 0 6px;
  border: 1px solid var(--rs-danger-border);
  border-radius: 999px;
  background: var(--rs-danger-bg);
  color: var(--rs-danger-ink);
  font-family: var(--rs-sans);
  font-size: 9.5px;
  font-weight: 600;
  letter-spacing: 0.06em;
  line-height: 1;
}

.rs-item-excerpt {
  display: -webkit-box;
  overflow: hidden;
  color: var(--rs-ink);
  font-family: var(--rs-serif);
  font-size: 13px;
  line-height: 1.65;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.rs-item-meta {
  color: var(--rs-faint);
  font-size: 10.5px;
  letter-spacing: 0.03em;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.rs-item-remove {
  display: inline-grid;
  flex: none;
  place-items: center;
  align-self: center;
  width: 38px;
  height: 38px;
  margin-right: 3px;
  border-radius: 9px;
  color: var(--rs-faint);
  font-size: 14px;
  transition: background-color 0.16s ease, color 0.16s ease;
}

.rs-item-remove:hover {
  background: var(--rs-danger-bg);
  color: var(--rs-danger-ink);
}

.rs-empty {
  padding: 6px 2px 4px;
  color: var(--rs-muted);
  font-size: 11.5px;
  line-height: 1.75;
  overflow-wrap: anywhere;
}

/* ---- preferences ---- */

.rs-field {
  margin-top: 9px;
}

.rs-legend {
  margin-bottom: 5px;
  padding: 0;
  color: var(--rs-muted);
  font-family: var(--rs-sans);
  font-size: 10.5px;
  font-weight: 500;
  letter-spacing: 0.12em;
  line-height: 1.4;
}

.rs-seg {
  display: grid;
  gap: 3px;
  padding: 3px;
  border: 1px solid var(--rs-line-soft);
  border-radius: 11px;
  background: var(--rs-surface);
}

.rs-seg--4 {
  grid-template-columns: repeat(4, minmax(0, 1fr));
}

.rs-seg--3 {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

.rs-seg-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-height: 34px;
  padding: 0 4px;
  border: 1px solid transparent;
  border-radius: 8px;
  color: var(--rs-muted);
  font-size: 11.5px;
  letter-spacing: 0.04em;
  line-height: 1.2;
  white-space: nowrap;
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.rs-seg-btn:hover {
  background: var(--rs-surface-hover);
  color: var(--rs-ink);
}

.rs-seg-btn.is-active {
  border-color: var(--rs-active-border);
  background: var(--rs-active-bg);
  color: var(--rs-gold-strong);
  font-weight: 600;
}

.rs-swatch {
  flex: none;
  width: 11px;
  height: 11px;
  border-radius: 50%;
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.22);
}

.rs-swatch--ink {
  background: linear-gradient(145deg, #26344e, #0c1320);
}

.rs-swatch--paper {
  background: linear-gradient(145deg, #fbf5e6, #e9d9b8);
}

.rs-swatch--sage {
  background: linear-gradient(145deg, #eaf1e3, #c6d7bf);
}

.rs-foot-note {
  margin-top: 12px;
  color: var(--rs-faint);
  font-size: 10.5px;
  line-height: 1.7;
  letter-spacing: 0.02em;
}

@keyframes rs-fade-in {
  from {
    opacity: 0;
  }
  to {
    opacity: 1;
  }
}

@keyframes rs-panel-in {
  from {
    opacity: 0;
    transform: translateY(-6px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes rs-sheet-in {
  from {
    opacity: 0;
    transform: translateY(22px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@media (max-width: 720px) {
  .rs-panel {
    top: auto;
    right: 0;
    bottom: 0;
    left: 0;
    width: 100%;
    max-width: none;
    max-height: min(86vh, 760px);
    border-right: 0;
    border-bottom: 0;
    border-left: 0;
    border-radius: 18px 18px 0 0;
    padding-bottom: env(safe-area-inset-bottom, 0px);
    animation: rs-sheet-in 0.24s cubic-bezier(0.22, 0.8, 0.26, 1) both;
  }

  .rs-head {
    padding: 14px 12px 10px 16px;
  }

  .rs-title {
    font-size: 18px;
  }

  .rs-close {
    width: 44px;
    height: 44px;
    font-size: 16px;
  }

  .rs-body {
    padding: 2px 14px 14px;
  }

  .rs-clear-btn {
    min-height: 40px;
    padding: 0 12px;
    font-size: 11.5px;
  }

  .rs-current {
    padding: 9px;
  }

  .rs-current-btn {
    min-height: 42px;
    font-size: 12.5px;
  }

  .rs-current-hint {
    font-size: 12px;
  }

  .rs-btn {
    min-height: 42px;
    padding: 0 15px;
    font-size: 12.5px;
  }

  .rs-notice-dismiss {
    width: 40px;
    height: 40px;
    margin: -6px -4px -6px 0;
  }

  .rs-item-main {
    min-height: 48px;
    padding: 9px 4px 9px 12px;
  }

  .rs-item-excerpt {
    font-size: 13.5px;
  }

  .rs-item-remove {
    width: 44px;
    height: 44px;
    font-size: 15px;
  }

  .rs-seg-btn {
    min-height: 42px;
    font-size: 12px;
  }

  .rs-legend {
    font-size: 11px;
  }
}

@media (max-width: 380px) {
  .rs-head {
    padding-left: 14px;
  }

  .rs-body {
    padding-right: 12px;
    padding-left: 12px;
  }

  .rs-seg-btn {
    padding: 0 2px;
    font-size: 11.5px;
    gap: 4px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .rs-backdrop,
  .rs-panel {
    animation: none !important;
  }

  .rs-panel :where(button) {
    transition: none !important;
  }
}
</style>
