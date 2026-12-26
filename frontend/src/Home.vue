// Home.vue
<template>
  <div
    v-if="progress.enabled.value"
    class="home-root progress-lock-root"
    data-testid="home-progress-lock"
    role="alertdialog"
    aria-modal="true"
    aria-labelledby="home-progress-lock-title"
    aria-describedby="home-progress-lock-desc"
  >
    <main class="home-main progress-lock-main">
      <section class="progress-lock-card">
        <p class="progress-lock-kicker">{{ progressLockUi.kicker }}</p>
        <h1
          id="home-progress-lock-title"
          class="progress-lock-title"
          data-testid="home-progress-lock-title"
        >
          {{ progressLockUi.title }}
        </h1>
        <p
          id="home-progress-lock-desc"
          class="progress-lock-desc"
          data-testid="home-progress-lock-desc"
        >
          {{ progressLockUi.desc }}
        </p>
        <div class="progress-lock-actions">
          <button
            type="button"
            class="progress-lock-btn is-primary"
            data-testid="home-progress-lock-home"
            @click="goHomeFromLock"
          >
            {{ progressLockUi.home }}
          </button>
          <button
            type="button"
            class="progress-lock-btn"
            data-testid="home-progress-lock-exit"
            @click="exitProgressMode"
          >
            {{ progressLockUi.exit }}
          </button>
        </div>
        <p class="progress-lock-note">{{ progressLockUi.note }}</p>
      </section>
    </main>
  </div>
  <div v-else class="home-root">
    <BaseHeader />

    <main class="home-main">
      <section class="hero" aria-labelledby="home-hero-title">
        <p class="hero-eyebrow">{{ ui.heroEyebrow }}</p>
        <h1 id="home-hero-title" class="hero-title">{{ ui.heroTitle }}</h1>
        <p class="hero-desc">{{ ui.heroSubtitle }}</p>
        <button type="button" class="back-explore" @click="goExplore">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
            <path d="M19 12H5m6-6-6 6 6 6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          {{ ui.backToExplore }}
        </button>
      </section>

      <section class="search-panel" :aria-label="ui.searchAria">
        <div class="search-controls">
          <div class="search-input">
            <span class="search-field-icon" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                <circle cx="10.8" cy="10.8" r="6.3" />
                <path d="m15.6 15.6 4.2 4.2" stroke-linecap="round" />
              </svg>
            </span>
            <input
              v-model="inputValue"
              class="search-field"
              type="search"
              name="q"
              :placeholder="ui.searchPlaceholder"
              :aria-label="ui.searchPlaceholder"
              autocomplete="off"
              autocapitalize="off"
              spellcheck="false"
              @input="onSearchInput"
              @keyup.enter="handleSubmit"
            />
            <button
              v-if="inputValue"
              type="button"
              class="search-clear"
              :aria-label="ui.clearSearch"
              :title="ui.clearSearch"
              @click="clearSearchInput"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <path d="M6 6l12 12M18 6 6 18" stroke-linecap="round" />
              </svg>
            </button>
          </div>
          <div class="search-select-wrap">
            <select
              v-model="selectValue"
              class="search-select"
              :aria-label="ui.languagePlaceholder"
              @change="onSelectChange"
            >
              <option v-for="item in options" :key="item.value" :value="item.value">
                {{ item.label }}
              </option>
            </select>
            <svg class="select-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="m6 9 6 6 6-6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </div>
          <button type="button" class="search-submit" @click="handleSubmit">{{ ui.searchButton }}</button>
        </div>

        <div class="search-hint-row">
          <span class="mode-hint">{{ currentModeDescription }}</span>
          <span v-if="selectValue === 'all'" class="all-warning">{{ $t('app.searchAll') }}</span>
        </div>

        <div class="mode-bar">
          <div class="desktop-modes">
            <span class="mode-bar-label">{{ ui.modeLabel }}</span>
            <div class="mode-tabs" role="group" :aria-label="ui.modeLabel">
              <button
                v-for="mode in modeOptions"
                :key="mode.value"
                type="button"
                class="mode-tab"
                :class="{ 'is-active': headerSelected === mode.value }"
                :aria-pressed="headerSelected === mode.value"
                :title="mode.description"
                @click="setSearchMode(mode.value)"
              >
                {{ mode.label }}
              </button>
            </div>
          </div>
          <details class="mobile-modes">
            <summary class="mode-collapse-summary">
              <span class="mode-bar-label">{{ ui.modeLabel }}</span>
              <span class="mode-collapse-value">{{ currentModeLabel }}</span>
              <svg class="mode-collapse-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <path d="m6 9 6 6 6-6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </summary>
            <div class="mode-list" role="group" :aria-label="ui.modeLabel">
              <button
                v-for="mode in modeOptions"
                :key="mode.value"
                type="button"
                class="mode-option"
                :class="{ 'is-active': headerSelected === mode.value }"
                :aria-pressed="headerSelected === mode.value"
                @click="setSearchMode(mode.value, $event)"
              >
                <span class="mode-option-label">{{ mode.label }}</span>
                <span class="mode-option-desc">{{ mode.description }}</span>
              </button>
            </div>
          </details>
        </div>
      </section>

      <section class="results" aria-live="polite" :aria-busy="loading ? 'true' : 'false'">
        <div v-if="contextFlag" class="context-banner">
          <div class="context-copy">
            <span class="context-badge">{{ ui.contextBadge }}</span>
            <span class="context-text">{{ contextDescription }}</span>
          </div>
          <button type="button" class="ink-btn ink-btn-gold" @click="handleReturn">
            {{ $t('app.returnSearch') }}
          </button>
        </div>

        <template v-if="!contextFlag && (hasSearched || loading)">
          <div class="results-toolbar">
            <span class="results-summary" role="status">
              <template v-if="loading">{{ ui.searching }}</template>
              <template v-else>{{ resultsSummary }}</template>
            </span>
            <span v-if="storyVersion" class="story-data-note">
              {{ ui.dataVersion }} {{ storyVersion }}
            </span>
          </div>
        </template>

        <div v-if="searchError" class="error-banner" role="alert">
          <span>{{ searchError }}</span>
          <button type="button" class="ink-btn ink-btn-ghost" @click="contextFlag ? retryContext() : retrySearch()">
            {{ ui.retry }}
          </button>
        </div>

        <div v-if="loading && rows.length === 0" class="result-skeletons" aria-hidden="true">
          <div v-for="n in 3" :key="n" class="result-skeleton">
            <span class="skeleton is-short"></span>
            <span class="skeleton"></span>
            <span class="skeleton is-medium"></span>
          </div>
        </div>

        <div v-else-if="!hasSearched && !contextFlag && !loading && !searchError" class="welcome-empty">
          <p class="welcome-title">{{ ui.welcomeTitle }}</p>
          <p class="welcome-desc">{{ ui.welcomeDesc }}</p>
          <div class="example-chips">
            <button
              v-for="example in ui.examples"
              :key="example"
              type="button"
              class="example-chip"
              @click="useExample(example)"
            >
              {{ example }}
            </button>
          </div>
        </div>

        <div
          v-else-if="rows.length === 0 && !loading && !searchError"
          class="no-results"
        >
          <p class="no-results-title">{{ contextFlag ? ui.contextEmptyTitle : ui.noResultsTitle }}</p>
          <p class="no-results-desc">{{ contextFlag ? ui.contextEmptyDesc : ui.noResultsDesc }}</p>
        </div>

        <div v-else-if="rows.length > 0" class="result-list" :class="{ 'is-loading': loading }">
          <article v-for="row in rows" :key="row.key" class="result-card">
            <header class="result-head">
              <div class="result-position">
                <span class="position-label">{{ ui.positionLabel }}</span>
                <code class="position-value">{{ row.position || '—' }}</code>
              </div>
              <div class="result-actions">
                <button
                  v-if="storyMatchFor(row)"
                  type="button"
                  class="story-read-btn"
                  :title="readStoryTitle(row)"
                  :aria-label="readStoryTitle(row)"
                  @click="openStoryFromRow(row)"
                >
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
                    <path d="M4.5 5.5c2.6-.9 5.1-.7 7.5.8 2.4-1.5 4.9-1.7 7.5-.8v12c-2.6-.9-5.1-.7-7.5.8-2.4-1.5-4.9-1.7-7.5-.8v-12Z" stroke-linejoin="round" />
                    <path d="M12 6.3v12" />
                  </svg>
                  {{ ui.readStory }}
                </button>
                <button type="button" class="context-btn" @click="goToContext(row)">
                  {{ $t('app.jumpIntoContent') }}
                </button>
              </div>
            </header>
            <div class="result-cells">
              <div v-for="column in columns" :key="column.key" class="result-cell">
                <div class="cell-label">{{ column.text }}</div>
                <div
                  class="cell-text"
                  v-html="row.cells[column.key] ?? ''"
                ></div>
              </div>
            </div>
          </article>
        </div>

        <div
          v-if="!contextFlag && hasSearched && pagination.total > 0 && !searchError"
          class="pagination-bar"
        >
          <span class="pagination-summary">{{ resultsSummary }}</span>
          <nav class="pager" :aria-label="ui.paginationLabel">
            <button
              type="button"
              class="pager-btn pager-nav"
              :disabled="pagination.page <= 1"
              :aria-label="ui.prevPage"
              :title="ui.prevPage"
              @click="handlePageChange(pagination.page - 1)"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <path d="m14 6-6 6 6 6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </button>
            <button
              v-for="page in pageNumbers"
              :key="page"
              type="button"
              class="pager-btn pager-num"
              :class="{ 'is-active': page === pagination.page }"
              :aria-current="page === pagination.page ? 'page' : undefined"
              @click="goToPage(page)"
            >
              {{ page }}
            </button>
            <button
              type="button"
              class="pager-btn pager-nav"
              :disabled="pagination.page >= totalPages"
              :aria-label="ui.nextPage"
              :title="ui.nextPage"
              @click="handlePageChange(pagination.page + 1)"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                <path d="m10 6 6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </button>
          </nav>
        </div>
      </section>

      <section class="story-entry" aria-labelledby="story-entry-title">
        <div class="story-entry-copy">
          <div class="story-entry-heading">
            <span class="story-entry-icon" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
                <path d="M4.5 5.5c2.6-.9 5.1-.7 7.5.8 2.4-1.5 4.9-1.7 7.5-.8v12c-2.6-.9-5.1-.7-7.5.8-2.4-1.5-4.9-1.7-7.5-.8v-12Z" stroke-linejoin="round" />
                <path d="M12 6.3v12" />
              </svg>
            </span>
            <h2 id="story-entry-title" class="story-entry-title">{{ ui.storyTitle }}</h2>
            <span v-if="storyVersion" class="version-pill">{{ ui.dataVersion }} {{ storyVersion }}</span>
          </div>
          <p class="story-entry-desc">{{ ui.storyDesc }}</p>
        </div>
        <button type="button" class="story-entry-btn" @click="openStoryCatalog">
          {{ ui.catalogOpen }}
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="M5 12h13m0 0-5-5m5 5-5 5" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
      </section>
    </main>

    <footer class="site-footer">
      <p class="site-footer-brand">艾欧泽亚剧情志 · FFXIV STORY ARCHIVE</p>
      <p class="site-footer-copy">
        FINAL FANTASY is a registered trademark of Square Enix Holdings Co., Ltd.<br />
        All contents here © SQUARE ENIX
      </p>
    </footer>

    <div v-if="dialogFormVisible" class="ink-modal-backdrop" @click.self="dialogFormVisible = false">
      <section class="ink-modal settings-modal" role="dialog" aria-modal="true" aria-labelledby="settings-dialog-title">
        <header class="ink-modal-head">
          <span class="ink-modal-kicker">SETTINGS</span>
          <h2 id="settings-dialog-title" class="ink-modal-title">{{ $t('app.setting') }}</h2>
          <button type="button" class="ink-modal-close" :aria-label="ui.close" @click="dialogFormVisible = false">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="M6 6l12 12M18 6 6 18" stroke-linecap="round" />
            </svg>
          </button>
        </header>
        <div class="ink-modal-body settings-dialog">
          <h3>{{ $t('app.languageSetting') }}</h3>
          <div
            v-for="item in allVersions"
            :key="item.language"
            class="settings-group"
          >
            <h4>{{ languages[item.language] ?? item.language }}</h4>
            <div class="version-grid">
              <label v-for="version in item.versions" :key="version" class="ink-check">
                <input
                  type="checkbox"
                  :checked="(tempSelectedVersions[item.language] || []).includes(version)"
                  @change="toggleTempVersion(item.language, version, $event)"
                />
                <span class="ink-check-box" aria-hidden="true"></span>
                <span class="ink-check-label">{{ version }}</span>
              </label>
            </div>
          </div>
          <h4>{{ $t('app.defaultLanguage') }}</h4>
          <div class="ink-select-wrap">
            <select v-model="tempDefaultLanguage" class="ink-input ink-select" :aria-label="$t('app.defaultLanguage')">
              <option v-for="item in languageOptions" :key="item.value" :value="item.value">{{ item.label }}</option>
            </select>
            <svg class="select-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="m6 9 6 6 6-6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </div>
          <div class="settings-divider"></div>
          <h3>{{ $t('app.displaySetting') }}</h3>
          <h4>{{ $t('app.dataPerPage') }}</h4>
          <div class="settings-number-row">
            <input
              v-model.number="tempPaginationNumber"
              type="number"
              min="2"
              max="50"
              class="ink-input settings-number"
              :aria-label="$t('app.dataPerPage')"
            />
            <span class="settings-number-hint">2 – 50</span>
          </div>
          <div class="settings-divider"></div>
          <h5>{{ $t('app.cookieConsent') }}</h5>
        </div>
        <footer class="ink-modal-foot">
          <button type="button" class="ink-btn ink-btn-ghost" @click="dialogFormVisible = false">{{ $t('app.cancel') }}</button>
          <button type="button" class="ink-btn ink-btn-gold" @click="confirmDialog">{{ $t('app.confirm') }}</button>
        </footer>
      </section>
    </div>

    <div v-if="catalogOpen" class="ink-modal-backdrop" @click.self="catalogOpen = false">
      <section class="ink-modal catalog-modal" role="dialog" aria-modal="true" aria-labelledby="catalog-dialog-title">
        <header class="ink-modal-head">
          <span class="ink-modal-kicker">STORY CATALOG</span>
          <h2 id="catalog-dialog-title" class="ink-modal-title">{{ ui.catalogTitle }}</h2>
          <button type="button" class="ink-modal-close" :aria-label="ui.close" @click="catalogOpen = false">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="M6 6l12 12M18 6 6 18" stroke-linecap="round" />
            </svg>
          </button>
        </header>
        <div class="ink-modal-body catalog-body">
          <div v-if="storyStore.status === 'idle' || storyStore.status === 'loading'" class="catalog-state">
            <span class="catalog-spinner" aria-hidden="true"></span>
            <p>{{ ui.catalogLoading }}</p>
          </div>
          <div v-else-if="storyStore.status === 'unavailable'" class="catalog-state" role="alert">
            <p class="catalog-state-title">{{ ui.catalogUnavailableTitle }}</p>
            <p class="catalog-state-desc">{{ ui.catalogUnavailableDesc }}</p>
            <button type="button" class="ink-btn ink-btn-gold" @click="retryCatalog">{{ ui.retry }}</button>
          </div>
          <div v-else-if="catalogChapters.length === 0" class="catalog-state">
            <p class="catalog-state-title">{{ ui.catalogEmpty }}</p>
          </div>
          <template v-else>
            <div class="catalog-meta">
              <span>{{ catalogSummary }}</span>
              <span v-if="storyVersion" class="version-pill">{{ ui.dataVersion }} {{ storyVersion }}</span>
              <span v-if="storyRelease" class="release-pill">{{ ui.catalogRelease }} {{ storyRelease }}</span>
            </div>
            <div class="catalog-layout">
              <nav class="catalog-chapters" :aria-label="ui.chapterLabel">
                <button
                  v-for="chapter in catalogChapters"
                  :key="chapter.id"
                  type="button"
                  class="catalog-chapter"
                  :class="{ 'is-active': activeChapter?.id === chapter.id }"
                  :aria-current="activeChapter?.id === chapter.id ? 'true' : undefined"
                  @click="activeChapterId = chapter.id"
                >
                  <span class="catalog-chapter-title">{{ chapter.title || `#${chapter.id}` }}</span>
                  <span class="catalog-chapter-count">{{ chapter.quests.length }}</span>
                </button>
              </nav>
              <section class="catalog-quests" :aria-label="ui.questsLabel">
                <button
                  v-for="quest in activeChapter?.quests ?? []"
                  :key="quest.id"
                  type="button"
                  class="catalog-quest"
                  @click="chooseCatalogQuest(quest)"
                >
                  <span class="catalog-quest-name">{{ quest.name || `#${quest.id}` }}</span>
                  <span class="catalog-quest-id">#{{ quest.id }}</span>
                </button>
                <p v-if="!activeChapter || activeChapter.quests.length === 0" class="catalog-empty-chapter">
                  {{ ui.catalogEmptyChapter }}
                </p>
              </section>
            </div>
          </template>
        </div>
        <footer class="ink-modal-foot catalog-footer">
          <span class="catalog-footer-note">{{ ui.catalogFooterNote }}</span>
          <button type="button" class="ink-btn ink-btn-ghost" @click="catalogOpen = false">{{ ui.close }}</button>
        </footer>
      </section>
    </div>
  </div>
</template>

<script lang="ts" setup>
import { computed, inject, onBeforeUnmount, onMounted, provide, reactive, ref, watch } from 'vue'
import axios from 'axios'
import { ElMessage } from 'element-plus'
import config from './config'
import Cookies from 'js-cookie'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import {
  STORY_OPEN_KEY,
  ensureStoryCatalog,
  formatStoryHash,
  matchStoryByPath,
  retryStoryCatalog,
  storyStore,
  type StoryCatalogQuest,
  type StoryMatch,
  type StoryOpenFn,
} from './storyBridge'
import { useProgress } from './progress'

const { t, locale } = useI18n()
const router = useRouter()
const progress = useProgress()

interface Column {
  id: number
  key: string
  text: string
  language: string
  version: string
}

interface DataEntry {
  language: string
  version: string
  data: string
}

interface ApiResultItem {
  id?: number | string
  name?: string
  path?: string
  data?: Array<Partial<DataEntry>>
}

interface ResultRow {
  key: string
  position: string
  path: string
  data: DataEntry[]
  cells: Record<string, string>
}

interface Pagination {
  total: number
  page: number
  per_page: number
}

interface Version {
  language: string
  version: string
  run_date?: string
  id?: number
}

interface OrganizedVersion {
  language: string
  versions: string[]
}

const languages: { [key: string]: string } = reactive({
  en: t('app.en'),
  jp: t('app.jp'),
  cn: t('app.cn'),
  de: t('app.de'),
  fr: t('app.fr'),
  kr: t('app.kr'),
})

const headerSelected = ref<string>('include')
provide('headerSelected', headerSelected)
const dialogFormVisible = ref(false)
provide('dialogFormVisible', dialogFormVisible)

const tempPaginationNumber = ref(10)
const paginationNumber = ref(10)
const inputValue = ref('')
const versions = ref<Version[]>([])
const latestVersions = ref<{ [key: string]: string }[]>([])
const selectedVersions = ref<{ [key: string]: string }[]>([])
const allVersions = ref<OrganizedVersion[]>([])
const defaultLanguage = ref<string>(config.defaultLanguage || 'cn')
const tempDefaultLanguage = ref<any>(config.defaultLanguage || 'cn')
const tempSelectedVersions = ref<Record<string, string[]>>({})
const selectValue = ref('all')

const pagination = reactive<Pagination>({
  total: 0,
  page: 1,
  per_page: 10,
})

const rows = ref<ResultRow[]>([])
const loading = ref(false)
const hasSearched = ref(false)
const searchError = ref('')
const contextFlag = ref(false)
const contextName = ref('')
const cacheRow = ref<ResultRow | null>(null)
const cacheData = ref<ResultRow[]>([])
const cachePagination = reactive<Pagination>({
  total: 0,
  page: 1,
  per_page: 10,
})
let cacheInputValue = ''
let cacheSelectValue = 'all'
let cacheColumnsSignature = ''

let searchSeq = 0
let contextSeq = 0

const catalogOpen = ref(false)
const activeChapterId = ref<number | null>(null)

const isZh = computed(() => String(locale.value || '').toLowerCase().startsWith('zh'))

const progressLockUi = computed(() =>
  isZh.value
    ? {
        kicker: '只看已完成模式',
        title: '对照页已隐藏',
        desc: '只看已完成模式已开启，旧对照页不会加载或展示未完成内容。请返回首页查看已完成任务，或显式退出该模式。',
        note: '已完成记录按当前剧情发布 release 保存在本机；退出模式不会清除记录。',
        home: '返回首页',
        exit: '退出只看已完成模式',
      }
    : {
        kicker: 'COMPLETED ONLY',
        title: 'Compare page hidden',
        desc: 'Completed-only mode is on, so the compare page is not loaded and unfinished content is not shown. Return home to view completed quests, or explicitly exit this mode.',
        note: 'Completed quests are stored on this device per story release; exiting the mode does not clear them.',
        home: 'Back to home',
        exit: 'Exit completed-only mode',
      },
)

const ui = computed(() =>
  isZh.value
    ? {
        heroEyebrow: 'FINAL FANTASY XIV · COMPARE SEARCH',
        heroTitle: '多语对照搜索',
        heroSubtitle:
          '对照同一句台词的不同语言与版本；支持关键词、相似、短语精确与完全等值四种搜索方式。',
        backToExplore: '返回探索首页',
        storyTitle: '剧情阅读',
        storyDesc:
          '按章节与分类阅读剧情原文；来自任务文本的搜索结果可直接打开对应剧情，并定位到中文原句。',
        catalogOpen: '剧情目录',
        dataVersion: '数据版本',
        searchPlaceholder: '输入台词、关键词或完整句子…',
        searchButton: '搜索',
        languagePlaceholder: '搜索语言 / 版本',
        searchAria: '文本搜索',
        searching: '正在搜索…',
        retry: '重试',
        searchError: '搜索失败，请检查网络或稍后重试。',
        contextBadge: '上下文',
        positionLabel: '位置',
        readStory: '读剧情',
        welcomeTitle: '从一句台词开始',
        welcomeDesc: '输入至少 2 个字符搜索游戏文本；也可以点击示例快速试试。',
        examples: ['阿尔菲诺', '光之战士', '水晶'],
        noResultsTitle: '没有找到相关文本',
        noResultsDesc: '试试切换搜索方式、语言版本，或减少关键词后再搜索。',
        contextEmptyTitle: '附近没有可显示的上下文',
        contextEmptyDesc: '可以返回搜索，换一条结果再试。',
        catalogTitle: '剧情目录',
        catalogLoading: '正在载入剧情目录…',
        catalogUnavailableTitle: '剧情目录暂不可用',
        catalogUnavailableDesc:
          '未找到可用的剧情数据包，可能尚未安装或暂时无法访问。搜索及其它功能不受影响。',
        catalogEmpty: '剧情目录为空',
        catalogEmptyChapter: '这一章暂无可读任务。',
        catalogFooterNote: '章节与分类顺序与游戏内目录一致；点击任务开始阅读。',
        chapterLabel: '章节与分类',
        questsLabel: '任务列表',
        catalogRelease: '发布标识',
        close: '关闭',
        clearSearch: '清空搜索',
        modeLabel: '搜索方式',
        modeKeyword: '关键词',
        modeSimilar: '相似',
        modeExact: '短语精确',
        modeStrict: '完全等值',
        prevPage: '上一页',
        nextPage: '下一页',
        paginationLabel: '结果分页',
        selectAtLeastOne: '请至少保留一个语言版本。',
      }
    : {
        heroEyebrow: 'FINAL FANTASY XIV · COMPARE SEARCH',
        heroTitle: 'Multi-language search',
        heroSubtitle:
          'Compare the same line across languages and versions with keyword, similar, exact phrase and exact match modes.',
        backToExplore: 'Back to Explore',
        storyTitle: 'Story Reader',
        storyDesc:
          'Read story text by chapter and category. Search results from quest text can open the matching story and highlight the original Chinese line.',
        catalogOpen: 'Story catalog',
        dataVersion: 'Data version',
        searchPlaceholder: 'Enter a line, keyword or full sentence…',
        searchButton: 'Search',
        languagePlaceholder: 'Search language / version',
        searchAria: 'Text search',
        searching: 'Searching…',
        retry: 'Retry',
        searchError: 'Search failed. Please check your connection and try again.',
        contextBadge: 'Context',
        positionLabel: 'Position',
        readStory: 'Read story',
        welcomeTitle: 'Start with a line',
        welcomeDesc: 'Type at least 2 characters to search game text, or try an example below.',
        examples: ['Alphinaud', 'Warrior of Light', 'Crystal'],
        noResultsTitle: 'No matching text found',
        noResultsDesc: 'Try another search mode, language/version, or fewer keywords.',
        contextEmptyTitle: 'No context to show here',
        contextEmptyDesc: 'Return to search and try another result.',
        catalogTitle: 'Story Catalog',
        catalogLoading: 'Loading story catalog…',
        catalogUnavailableTitle: 'Story catalog unavailable',
        catalogUnavailableDesc:
          'No usable story package was found. It may not be installed or may be temporarily unreachable. Search and other features are unaffected.',
        catalogEmpty: 'The story catalog is empty',
        catalogEmptyChapter: 'No readable quests in this chapter.',
        catalogFooterNote: 'Chapters and categories follow the in-game order. Choose a quest to start reading.',
        chapterLabel: 'Chapters and categories',
        questsLabel: 'Quests',
        catalogRelease: 'Release',
        close: 'Close',
        clearSearch: 'Clear search',
        modeLabel: 'Search mode',
        modeKeyword: 'Keyword',
        modeSimilar: 'Similar',
        modeExact: 'Exact phrase',
        modeStrict: 'Exact match',
        prevPage: 'Previous page',
        nextPage: 'Next page',
        paginationLabel: 'Result pages',
        selectAtLeastOne: 'Keep at least one language version selected.',
      },
)

const compareVersionParts = (a: string, b: string): number => {
  const left = String(a)
    .split(/[^\d]+/)
    .filter(Boolean)
    .map(Number)
  const right = String(b)
    .split(/[^\d]+/)
    .filter(Boolean)
    .map(Number)
  const length = Math.max(left.length, right.length)
  for (let i = 0; i < length; i += 1) {
    const diff = (left[i] || 0) - (right[i] || 0)
    if (diff !== 0) return diff
  }
  return 0
}

const compareVersions = (a: string, b: string): number => compareVersionParts(a, b)

const normalizeDefaultLanguage = (value: unknown): string => {
  if (Array.isArray(value)) {
    const last = value[value.length - 1]
    if (typeof last === 'string' && last) return last
    const first = value[0]
    if (typeof first === 'string' && first) return first
  }
  if (typeof value === 'string' && value) return value
  return 'cn'
}

const readCookieJson = (name: string): unknown => {
  const raw = Cookies.get(name)
  if (!raw) return undefined
  try {
    return JSON.parse(raw)
  } catch {
    return undefined
  }
}

const normalizeSelectedVersions = (raw: unknown): { [key: string]: string }[] => {
  if (!Array.isArray(raw)) return []
  const result: { [key: string]: string }[] = []
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue
    const keys = Object.keys(item as Record<string, unknown>)
    if (!keys.length) continue
    const key = keys[0]
    const value = (item as Record<string, unknown>)[key]
    if (typeof key === 'string' && key && typeof value === 'string' && value) {
      result.push({ [key]: value })
    }
  }
  return result
}

const organizeVersion = (data: Version[]): OrganizedVersion[] => {
  const grouped = new Map<string, string[]>()
  for (const item of data) {
    if (!item || typeof item.language !== 'string' || typeof item.version !== 'string') continue
    const list = grouped.get(item.language) || []
    if (!list.includes(item.version)) list.push(item.version)
    grouped.set(item.language, list)
  }
  const result: OrganizedVersion[] = []
  grouped.forEach((list, language) => {
    result.push({
      language,
      versions: list.sort((a, b) => compareVersions(b, a)),
    })
  })
  result.sort((a, b) => {
    if (a.language === defaultLanguage.value) return -1
    if (b.language === defaultLanguage.value) return 1
    const av = a.versions[0] || ''
    const bv = b.versions[0] || ''
    const versionCmp = compareVersions(av, bv)
    if (versionCmp !== 0) return versionCmp
    if (a.language < b.language) return 1
    if (a.language > b.language) return -1
    return 0
  })
  return result
}

const columns = computed<Column[]>(() => {
  const result: Column[] = []
  selectedVersions.value.forEach((item, index) => {
    const language = Object.keys(item)[0]
    if (!language) return
    const version = item[language]
    if (typeof version !== 'string' || !version) return
    result.push({
      id: index,
      key: `${language}::${version}`,
      text: `${languages[language] ?? language}-${version}`,
      language,
      version,
    })
  })
  return result
})

const options = computed(() => [
  { value: 'all', label: t('app.allLanguages') },
  ...columns.value.map((column) => ({ value: column.key, label: column.text })),
])

const languageOptions = computed(() =>
  allVersions.value.map((item) => ({
    value: item.language,
    label: languages[item.language] ?? item.language,
  })),
)

const modeDescriptionKey = computed(() => {
  switch (headerSelected.value) {
    case 'similar':
      return 'header.similarDesc'
    case 'exact':
      return 'header.phraseDesc'
    case 'strict_exact':
      return 'header.exactMatchDesc'
    default:
      return 'header.keywordDesc'
  }
})
const currentModeDescription = computed(() => t(modeDescriptionKey.value))

const modeOptions = computed(() => [
  { value: 'include', label: ui.value.modeKeyword, description: t('header.keywordDesc') },
  { value: 'similar', label: ui.value.modeSimilar, description: t('header.similarDesc') },
  { value: 'exact', label: ui.value.modeExact, description: t('header.phraseDesc') },
  { value: 'strict_exact', label: ui.value.modeStrict, description: t('header.exactMatchDesc') },
])
const currentModeLabel = computed(
  () => modeOptions.value.find((mode) => mode.value === headerSelected.value)?.label || ui.value.modeKeyword,
)
const totalPages = computed(() =>
  Math.max(1, Math.ceil((pagination.total || 0) / Math.max(1, pagination.per_page || 1))),
)
const pageNumbers = computed<number[]>(() => {
  const total = totalPages.value
  const current = Math.min(Math.max(1, pagination.page || 1), total)
  if (total <= 7) return Array.from({ length: total }, (_, index) => index + 1)
  const pages = new Set<number>([1, total, current - 2, current - 1, current, current + 1, current + 2])
  return Array.from(pages)
    .filter((page) => page >= 1 && page <= total)
    .sort((a, b) => a - b)
})

const storyVersion = computed(() => storyStore.manifest?.version || '')
const storyRelease = computed(() => storyStore.manifest?.release || '')
const catalogChapters = computed(() => storyStore.catalog?.chapters ?? [])
const catalogQuestTotal = computed(() =>
  catalogChapters.value.reduce((sum, chapter) => sum + chapter.quests.length, 0),
)
const activeChapter = computed(() => {
  const chapters = catalogChapters.value
  if (!chapters.length) return null
  return (
    chapters.find((chapter) => chapter.id === activeChapterId.value) ??
    chapters.find((chapter) => chapter.quests.length > 0) ??
    chapters[0]
  )
})
const catalogSummary = computed(() =>
  isZh.value
    ? `共 ${catalogChapters.value.length} 章 · ${catalogQuestTotal.value} 个任务`
    : `${catalogChapters.value.length} chapters · ${catalogQuestTotal.value} quests`,
)
const resultsSummary = computed(() => {
  const total = pagination.total
  if (isZh.value) return `共 ${total} 条结果`
  return `${total} result${total === 1 ? '' : 's'}`
})
const contextDescription = computed(() =>
  isZh.value
    ? `正在查看「${contextName.value}」附近的上下文，已暂时停用结果分页。`
    : `Showing context around “${contextName.value}”. Result pagination is paused.`,
)

const pickDefaultColumn = (): Column | undefined => {
  const cols = columns.value
  if (!cols.length) return undefined
  const preferred = cols.filter((column) => column.language === defaultLanguage.value)
  const pool = preferred.length ? preferred : cols
  return pool.reduce(
    (best, current) => (compareVersions(current.version, best.version) > 0 ? current : best),
    pool[0],
  )
}

const syncSelectValueToDefault = () => {
  const best = pickDefaultColumn()
  selectValue.value = best ? best.key : 'all'
}

const escapeHtml = (text: string): string =>
  text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')

const escapeRegExp = (text: string): string => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

const splitKeywords = /[\s,.!?;:"'()[\]<>、。，！？；：“”（）【】《》]+/

const extractKeywords = (text: string): string[] =>
  Array.from(new Set(String(text || '').split(splitKeywords).filter(Boolean))).sort(
    (a, b) => b.length - a.length,
  )

const highlight = (text: string, keywords: string[]): string => {
  const source = typeof text === 'string' ? text : String(text ?? '')
  if (!keywords.length) return escapeHtml(source)
  const pattern = new RegExp(`(${keywords.map(escapeRegExp).join('|')})`, 'gi')
  let result = ''
  let lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = pattern.exec(source)) !== null) {
    if (match[0].length === 0) {
      pattern.lastIndex += 1
      continue
    }
    result += escapeHtml(source.slice(lastIndex, match.index))
    result += `<span class="search-hit">${escapeHtml(match[0])}</span>`
    lastIndex = match.index + match[0].length
  }
  result += escapeHtml(source.slice(lastIndex))
  return result
}

const cellKey = (language: string, version: string): string => `${language}::${version}`

const mapResultItems = (items: unknown, keywords: string[]): ResultRow[] => {
  if (!Array.isArray(items)) return []
  return items.map((rawItem, index) => {
    const item = (rawItem && typeof rawItem === 'object' ? rawItem : {}) as ApiResultItem
    const entries: DataEntry[] = Array.isArray(item.data)
      ? item.data
          .filter(
            (entry): entry is Partial<DataEntry> =>
              !!entry && typeof entry === 'object' && typeof entry.data === 'string',
          )
          .map((entry) => ({
            language: String(entry.language ?? ''),
            version: String(entry.version ?? ''),
            data: String(entry.data ?? ''),
          }))
      : []
    const row: ResultRow = {
      key: `${typeof item.path === 'string' ? item.path : ''}|${item.id ?? ''}|${index}`,
      position: typeof item.name === 'string' ? item.name : String(item.name ?? ''),
      path: typeof item.path === 'string' ? item.path : '',
      data: entries,
      cells: {},
    }
    for (const entry of entries) {
      row.cells[cellKey(entry.language, entry.version)] = highlight(entry.data, keywords)
    }
    return row
  })
}

/**
 * 只从搜索结果中取「中文原始句子」作为 targetText；
 * 没有中文数据时返回 undefined（仅打开任务，不传外文原句，也不按 id/行号猜测）。
 */
const pickChineseOriginal = (entries: DataEntry[]): string | undefined => {
  const chinese = entries.filter(
    (entry) => entry.language === 'cn' && typeof entry.data === 'string' && entry.data.length > 0,
  )
  if (!chinese.length) return undefined
  return chinese.reduce(
    (best, current) =>
      compareVersions(current.version, best.version) > 0 ? current : best,
    chinese[0],
  ).data
}

const storyMatchFor = (row: ResultRow): StoryMatch | null => matchStoryByPath(row.path)

const readStoryTitle = (row: ResultRow): string => {
  const match = storyMatchFor(row)
  if (!match) return ui.value.readStory
  const version = storyVersion.value
  if (isZh.value) {
    return version
      ? `阅读剧情：${match.questName}（数据版本 ${version}）`
      : `阅读剧情：${match.questName}`
  }
  return version
    ? `Read story: ${match.questName} (data version ${version})`
    : `Read story: ${match.questName}`
}

const injectedOpenStory = inject<StoryOpenFn | null>(STORY_OPEN_KEY, null)
const requestStoryOpen: StoryOpenFn = (request) => {
  if (injectedOpenStory) {
    injectedOpenStory(request)
    return
  }
  // 独立挂载（无父级 App）时的兜底：至少把任务 hash 写入地址栏
  const hash = formatStoryHash(request)
  if (hash) window.location.hash = hash
}

const goExplore = (): void => {
  if (typeof window !== 'undefined') {
    const state = window.history.state as { back?: unknown } | null
    if (state && typeof state.back === 'string' && state.back.startsWith('/')) {
      router.back()
      return
    }
  }
  void router.push('/')
}

const exitProgressMode = (): void => {
  progress.setEnabled(false)
}

const goHomeFromLock = (): void => {
  void router.push('/').catch(() => {})
}

const warmStoryCatalog = (nextRows: ResultRow[]): void => {
  if (progress.enabled.value) return
  if (storyStore.status !== 'idle') return
  if (!nextRows.some((row) => row.path)) return
  // 缺包时 ensureStoryCatalog 内部静默降级为 unavailable，不抛错、不干扰搜索
  void ensureStoryCatalog()
}

const openStoryFromRow = (row: ResultRow): void => {
  if (progress.enabled.value) return
  const match = storyMatchFor(row)
  if (!match) return
  const targetText = pickChineseOriginal(row.data)
  requestStoryOpen({
    questId: match.questId,
    ...(targetText ? { targetText } : {}),
  })
}

const openStoryCatalog = (): void => {
  if (progress.enabled.value) return
  catalogOpen.value = true
  if (storyStore.status === 'idle' || storyStore.status === 'unavailable') {
    void ensureStoryCatalog({ force: storyStore.status === 'unavailable' })
  }
}

const retryCatalog = (): void => {
  if (progress.enabled.value) return
  void retryStoryCatalog()
}

const chooseCatalogQuest = (quest: StoryCatalogQuest): void => {
  if (progress.enabled.value) return
  catalogOpen.value = false
  requestStoryOpen({ questId: quest.id })
}

const getMultiLanguagesDataByData = async (data: any) => {
  const queryParams = new URLSearchParams(data).toString()
  const result = await axios.get(`${config.backendUrl}/multi_language_data_by_data?${queryParams}`)
  return result.data
}
const getDataByData = async (data: any) => {
  const queryParams = new URLSearchParams(data).toString()
  const result = await axios.get(`${config.backendUrl}/multi_data_by_data?${queryParams}`)
  return result.data
}
const getIncludeMultiLanguagesDataByData = async (data: any) => {
  const queryParams = new URLSearchParams(data).toString()
  const result = await axios.get(`${config.backendUrl}/include_multi_language_data_by_data?${queryParams}`)
  return result.data
}
const getIncludeDataByData = async (data: any) => {
  const queryParams = new URLSearchParams(data).toString()
  const result = await axios.get(`${config.backendUrl}/include_multi_data_by_data?${queryParams}`)
  return result.data
}
const getExactMultiLanguagesDataByData = async (data: any) => {
  const queryParams = new URLSearchParams(data).toString()
  const result = await axios.get(`${config.backendUrl}/exact_multi_language_data_by_data?${queryParams}`)
  return result.data
}
const getExactDataByData = async (data: any) => {
  const queryParams = new URLSearchParams(data).toString()
  const result = await axios.get(`${config.backendUrl}/exact_multi_data_by_data?${queryParams}`)
  return result.data
}
const getStrictExactDataByData = async (data: any) => {
  const queryParams = new URLSearchParams(data).toString()
  const result = await axios.get(`${config.backendUrl}/strict_exact_data_by_data?${queryParams}`)
  return result.data
}
const getStrictExactMultiLanguagesDataByData = async (data: any) => {
  const queryParams = new URLSearchParams(data).toString()
  const result = await axios.get(
    `${config.backendUrl}/strict_exact_multi_language_data_by_data?${queryParams}`,
  )
  return result.data
}
const getMultiLanguagesDataAroundName = async (data: any) => {
  const queryParams = new URLSearchParams(data).toString()
  const result = await axios.get(
    `${config.backendUrl}/multi_language_data_around_name?${queryParams}`,
  )
  return result.data
}

const resetSearchView = (): void => {
  searchSeq += 1
  contextSeq += 1
  loading.value = false
  rows.value = []
  pagination.total = 0
  pagination.page = 1
  pagination.per_page = paginationNumber.value
  hasSearched.value = false
  searchError.value = ''
}

const handleInputChange = async (value: string, newSearchFlag = true): Promise<void> => {
  if (contextFlag.value || progress.enabled.value) return
  const queryText = inputValue.value
  if (!queryText || !queryText.trim()) {
    resetSearchView()
    return
  }
  if (newSearchFlag) {
    pagination.total = 0
    pagination.page = 1
    pagination.per_page = paginationNumber.value
  }
  const keywords = extractKeywords(queryText)
  const searchedLanguages = columns.value.map((column) => column.language).join(',')
  const searchedVersions = columns.value.map((column) => column.version).join(',')
  const params: Record<string, any> = {
    data: queryText,
    languages: searchedLanguages,
    versions: searchedVersions,
    page: pagination.page,
    per_page: pagination.per_page,
  }
  const mode = headerSelected.value
  let fetcher: (params: any) => Promise<any>
  if (selectValue.value === 'all') {
    fetcher =
      mode === 'similar'
        ? getMultiLanguagesDataByData
        : mode === 'include'
          ? getIncludeMultiLanguagesDataByData
          : mode === 'exact'
            ? getExactMultiLanguagesDataByData
            : getStrictExactMultiLanguagesDataByData
  } else {
    const selectedColumn =
      columns.value.find((column) => column.key === selectValue.value) ?? columns.value[0]
    if (!selectedColumn) return
    params.language = selectedColumn.language
    params.version = selectedColumn.version
    fetcher =
      mode === 'similar'
        ? getDataByData
        : mode === 'include'
          ? getIncludeDataByData
          : mode === 'exact'
            ? getExactDataByData
            : getStrictExactDataByData
  }
  const seq = ++searchSeq
  loading.value = true
  searchError.value = ''
  hasSearched.value = true
  try {
    const response = await fetcher(params)
    if (seq !== searchSeq) return
    const nextRows = mapResultItems(response?.data, keywords)
    rows.value = nextRows
    pagination.total = Number(response?.pagination?.total) || 0
    pagination.page = Number(response?.pagination?.page) || pagination.page
    pagination.per_page = Number(response?.pagination?.per_page) || pagination.per_page
    warmStoryCatalog(nextRows)
  } catch (error) {
    if (seq !== searchSeq) return
    rows.value = []
    pagination.total = 0
    searchError.value = ui.value.searchError
  } finally {
    if (seq === searchSeq) loading.value = false
  }
}

const handleSubmit = (): void => {
  if (contextFlag.value) return
  void handleInputChange(inputValue.value, true)
}

const onSearchInput = (event: Event): void => {
  const value = (event.target as HTMLInputElement | null)?.value ?? inputValue.value
  inputValue.value = value
  void handleInputChange(value)
}

const onSelectChange = (): void => {
  void handleInputChange(inputValue.value)
}

const setSearchMode = (mode: string, event?: Event): void => {
  if (event) {
    const details = (event.currentTarget as HTMLElement | null)?.closest('details')
    if (details) details.removeAttribute('open')
  }
  if (headerSelected.value === mode) return
  headerSelected.value = mode
}

const handleClear = (): void => {
  if (contextFlag.value) {
    inputValue.value = cacheInputValue
    return
  }
  resetSearchView()
}

const clearSearchInput = (): void => {
  inputValue.value = ''
  handleClear()
}

const useExample = (example: string): void => {
  if (contextFlag.value) return
  inputValue.value = example
  void handleInputChange(example, true)
}

const retrySearch = (): void => {
  if (contextFlag.value) return
  void handleInputChange(inputValue.value, false)
}

const handlePageChange = (page: number): void => {
  if (contextFlag.value) return
  const target = Number(page)
  if (!Number.isInteger(target) || target < 1 || target > totalPages.value) return
  if (target === pagination.page) return
  pagination.page = target
  void handleInputChange(inputValue.value, false)
}

const goToPage = (page: number): void => {
  handlePageChange(page)
}

const loadContext = async (name: string): Promise<void> => {
  if (progress.enabled.value) return
  contextName.value = name
  const seq = ++contextSeq
  const keywords = extractKeywords(cacheInputValue || inputValue.value)
  const searchedLanguages = columns.value.map((column) => column.language).join(',')
  const searchedVersions = columns.value.map((column) => column.version).join(',')
  loading.value = true
  searchError.value = ''
  rows.value = []
  hasSearched.value = true
  try {
    const response = await getMultiLanguagesDataAroundName({
      name,
      languages: searchedLanguages,
      versions: searchedVersions,
      near_range: Math.max(1, Math.floor(pagination.per_page / 2)),
    })
    if (seq !== contextSeq || !contextFlag.value) return
    const nextRows = mapResultItems(response?.data, keywords)
    rows.value = nextRows
    pagination.total = Number(response?.pagination?.total) || nextRows.length
    warmStoryCatalog(nextRows)
  } catch (error) {
    if (seq !== contextSeq || !contextFlag.value) return
    rows.value = []
    searchError.value = ui.value.searchError
  } finally {
    if (seq === contextSeq) loading.value = false
  }
}

const retryContext = (): void => {
  if (contextName.value) void loadContext(contextName.value)
}

const goToContext = async (row: ResultRow): Promise<void> => {
  if (!row.position) return
  if (!contextFlag.value) {
    cacheRow.value = row
    cacheData.value = rows.value.slice()
    cachePagination.total = pagination.total
    cachePagination.page = pagination.page
    cachePagination.per_page = pagination.per_page
    cacheInputValue = inputValue.value
    cacheSelectValue = selectValue.value
    cacheColumnsSignature = columns.value.map((column) => column.key).join(',')
    contextFlag.value = true
    searchSeq += 1
  } else {
    cacheRow.value = row
  }
  await loadContext(row.position)
}

const handleReturn = (): void => {
  if (!contextFlag.value) return
  contextSeq += 1
  contextFlag.value = false
  loading.value = false
  searchError.value = ''
  inputValue.value = cacheInputValue
  const sameColumns = columns.value.map((column) => column.key).join(',') === cacheColumnsSignature
  if (sameColumns) selectValue.value = cacheSelectValue
  if (sameColumns && pagination.per_page === cachePagination.per_page) {
    rows.value = cacheData.value
    pagination.total = cachePagination.total
    pagination.page = cachePagination.page
    pagination.per_page = cachePagination.per_page
    hasSearched.value = true
  } else {
    pagination.per_page = paginationNumber.value
    pagination.page = cachePagination.page || 1
    if (inputValue.value.trim()) {
      void handleInputChange(inputValue.value, false)
    } else {
      rows.value = []
    }
  }
}

watch(headerSelected, () => {
  if (contextFlag.value) return
  void handleInputChange(inputValue.value, true)
})

watch(locale, () => {
  languages.en = t('app.en')
  languages.jp = t('app.jp')
  languages.cn = t('app.cn')
  languages.de = t('app.de')
  languages.fr = t('app.fr')
  languages.kr = t('app.kr')
  document.title = t('header.title')
})

watch(paginationNumber, (newValue) => {
  Cookies.set('paginationNumber', newValue.toString(), { expires: 7 })
})

watch(selectedVersions, (newValue) => {
  Cookies.set('selectedVersions', JSON.stringify(newValue), { expires: 7 })
})

watch(defaultLanguage, (newValue) => {
  Cookies.set('defaultLanguage', JSON.stringify(newValue), { expires: 7 })
})

const resetDialogDraft = (): void => {
  tempPaginationNumber.value = paginationNumber.value
  tempDefaultLanguage.value = normalizeDefaultLanguage(defaultLanguage.value)
  const draft: Record<string, string[]> = {}
  for (const item of allVersions.value) {
    draft[item.language] = []
  }
  for (const item of selectedVersions.value) {
    const language = Object.keys(item)[0]
    const version = item[language]
    if (!language || typeof version !== 'string') continue
    if (!draft[language]) draft[language] = []
    if (!draft[language].includes(version)) draft[language].push(version)
  }
  tempSelectedVersions.value = draft
}

watch(dialogFormVisible, (visible) => {
  if (visible) resetDialogDraft()
})

const toggleTempVersion = (language: string, version: string, event: Event): void => {
  const checked = Boolean((event.target as HTMLInputElement | null)?.checked)
  const current = tempSelectedVersions.value[language] || []
  const next = checked
    ? Array.from(new Set([...current, version]))
    : current.filter((item) => item !== version)
  tempSelectedVersions.value = { ...tempSelectedVersions.value, [language]: next }
}

const confirmDialog = (): void => {
  const transformedArray: { [key: string]: string }[] = []
  Object.keys(tempSelectedVersions.value).forEach((key) => {
    const list = tempSelectedVersions.value[key] || []
    list.forEach((value) => {
      transformedArray.push({ [key]: value })
    })
  })
  if (!transformedArray.length) {
    ElMessage.warning(ui.value.selectAtLeastOne)
    return
  }
  const nextPerPage = Math.min(
    50,
    Math.max(2, Math.round(Number(tempPaginationNumber.value) || paginationNumber.value || 10)),
  )
  tempPaginationNumber.value = nextPerPage
  defaultLanguage.value = normalizeDefaultLanguage(tempDefaultLanguage.value)
  selectedVersions.value = transformedArray
  syncSelectValueToDefault()
  paginationNumber.value = nextPerPage
  pagination.per_page = nextPerPage
  dialogFormVisible.value = false
  if (!contextFlag.value) {
    if (inputValue.value.trim()) void handleInputChange(inputValue.value, false)
  } else if (cacheRow.value) {
    void goToContext(cacheRow.value)
  }
}

const anyModalOpen = computed(() => dialogFormVisible.value || catalogOpen.value)
watch(anyModalOpen, (open) => {
  if (typeof document === 'undefined') return
  document.body.style.overflow = open ? 'hidden' : ''
})

function onGlobalKeydown(event: KeyboardEvent): void {
  if (event.key !== 'Escape') return
  if (catalogOpen.value) {
    catalogOpen.value = false
    event.preventDefault()
    return
  }
  if (dialogFormVisible.value) {
    dialogFormVisible.value = false
    event.preventDefault()
  }
}

onMounted(() => {
  window.addEventListener('keydown', onGlobalKeydown)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onGlobalKeydown)
  if (typeof document !== 'undefined') document.body.style.overflow = ''
})

let homeInitialized = false

const initializeHome = async (): Promise<void> => {
  if (homeInitialized) return
  homeInitialized = true
  const storedPageLanguage = readCookieJson('pageLanguage')
  if (typeof storedPageLanguage === 'string' && storedPageLanguage) {
    locale.value = storedPageLanguage
  }
  document.title = t('header.title')

  const storedPaginationNumber = parseInt(Cookies.get('paginationNumber') || '', 10)
  if (Number.isFinite(storedPaginationNumber)) {
    const clamped = Math.min(50, Math.max(2, storedPaginationNumber))
    paginationNumber.value = clamped
    pagination.per_page = clamped
    tempPaginationNumber.value = clamped
  }

  const storedDefaultLanguage = readCookieJson('defaultLanguage')
  if (typeof storedDefaultLanguage === 'string' && storedDefaultLanguage) {
    defaultLanguage.value = storedDefaultLanguage
    tempDefaultLanguage.value = storedDefaultLanguage
  }

  try {
    const versionsResponse = await axios.get(`${config.backendUrl}/versions`)
    versions.value = Array.isArray(versionsResponse.data) ? versionsResponse.data : []
    allVersions.value = organizeVersion(versions.value)
    latestVersions.value = allVersions.value.map((item) => ({
      [item.language]: item.versions[0],
    }))
    const storedSelectedVersions = normalizeSelectedVersions(readCookieJson('selectedVersions'))
    selectedVersions.value = storedSelectedVersions.length
      ? storedSelectedVersions
      : latestVersions.value
    syncSelectValueToDefault()
    resetDialogDraft()
  } catch (error) {
    console.error('Failed to fetch data:', error)
  }
}

onMounted(() => {
  if (!progress.enabled.value) void initializeHome()
})

watch(
  () => progress.enabled.value,
  (enabled) => {
    if (enabled) {
      // 进入只看已完成：忽略/清空在途对照查询，关闭弹层；模板整页切换为遮挡页。
      searchSeq += 1
      contextSeq += 1
      loading.value = false
      dialogFormVisible.value = false
      catalogOpen.value = false
      contextFlag.value = false
      searchError.value = ''
      if (typeof document !== 'undefined') document.body.style.overflow = ''
    } else {
      void initializeHome()
    }
  },
)
</script>

<style scoped>
/* ==========================================================================
 * 对照页：与 Explore 一致的墨金视觉（深色画布 + 暖金细节 + 衬线标题）
 * ========================================================================== */
.home-root {
  --ink-bg: #0b1016;
  --ink-panel: rgba(19, 26, 37, 0.86);
  --ink-panel-deep: rgba(13, 19, 28, 0.9);
  --ink-line: rgba(216, 184, 122, 0.28);
  --ink-line-soft: rgba(160, 178, 205, 0.14);
  --ink-gold: #d8b87a;
  --ink-gold-strong: #f1d6a0;
  --ink-gold-dim: #a68b5c;
  --ink-text: #ece6da;
  --ink-text-soft: #c3c9d2;
  --ink-text-dim: #8c96a6;
  --ink-accent: #8fb9d9;
  --ink-danger: #e7a08f;
  --ink-serif: 'Noto Serif SC', 'Source Han Serif SC', 'Songti SC', 'STSong', 'SimSun', serif;
  --ink-sans: 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans SC', system-ui,
    -apple-system, sans-serif;

  display: flex;
  flex-direction: column;
  min-height: 100vh;
  color: var(--ink-text);
  font-family: var(--ink-sans);
  font-size: 15px;
  line-height: 1.6;
  text-align: left;
  background:
    radial-gradient(1100px 520px at 50% -170px, rgba(143, 185, 217, 0.1), transparent 68%),
    radial-gradient(820px 460px at 88% 4%, rgba(216, 184, 122, 0.07), transparent 72%),
    linear-gradient(180deg, #0a0f15 0%, #0c121a 52%, #090d13 100%);
  color-scheme: dark;
  -webkit-font-smoothing: antialiased;
  -webkit-text-size-adjust: 100%;
  text-size-adjust: 100%;
}

:global(html.dark) .home-root {
  --ink-panel: rgba(12, 17, 25, 0.92);
  --ink-panel-deep: rgba(8, 11, 16, 0.94);
  --ink-line: rgba(216, 184, 122, 0.36);
  --ink-line-soft: rgba(160, 178, 205, 0.18);
  background:
    radial-gradient(1100px 520px at 50% -170px, rgba(143, 185, 217, 0.09), transparent 68%),
    radial-gradient(820px 460px at 88% 4%, rgba(216, 184, 122, 0.06), transparent 72%),
    linear-gradient(180deg, #070b10 0%, #090e15 52%, #06090d 100%);
}

.home-root,
.home-root *,
.home-root *::before,
.home-root *::after {
  box-sizing: border-box;
}

.home-root :where(button, input, select) {
  font: inherit;
  color: inherit;
}

.home-root button {
  -webkit-tap-highlight-color: transparent;
}

.home-root button:focus-visible,
.home-root input:focus-visible,
.home-root select:focus-visible,
.home-root a:focus-visible {
  outline: 2px solid var(--ink-gold-strong);
  outline-offset: 2px;
}

.home-root input[type='search']::-webkit-search-decoration,
.home-root input[type='search']::-webkit-search-cancel-button,
.home-root input[type='search']::-webkit-search-results-button {
  -webkit-appearance: none;
  appearance: none;
}

.home-main {
  flex: 1 0 auto;
  width: min(1120px, calc(100% - 40px));
  margin: 0 auto;
  padding: 10px 0 26px;
  min-width: 0;
}

/* ---------- hero ---------- */

.hero {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 14px 8px 18px;
  text-align: center;
}

.hero-eyebrow {
  margin: 0;
  color: var(--ink-gold-dim);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.28em;
  text-indent: 0.28em;
}

.hero-title {
  margin: 0;
  font-family: var(--ink-serif);
  font-size: clamp(28px, 4vw, 40px);
  font-weight: 600;
  line-height: 1.3;
  letter-spacing: 0.04em;
  color: #f5f0e5;
  text-wrap: balance;
}

.hero-desc {
  max-width: 640px;
  margin: 2px auto 0;
  color: var(--ink-text-soft);
  font-size: 14px;
  line-height: 1.85;
}

.back-explore {
  margin-top: 8px;
  min-height: 38px;
  padding: 0 14px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--ink-line);
  border-radius: 999px;
  background: rgba(216, 184, 122, 0.06);
  color: var(--ink-gold-strong);
  font: inherit;
  font-size: 12.5px;
  line-height: 1;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease;
}

.back-explore svg {
  width: 14px;
  height: 14px;
  flex: 0 0 auto;
}

.back-explore:hover {
  border-color: rgba(216, 184, 122, 0.55);
  background: rgba(216, 184, 122, 0.12);
}

/* ---------- search panel ---------- */

.search-panel {
  padding: 12px;
  border: 1px solid rgba(216, 184, 122, 0.24);
  border-radius: 18px;
  background: linear-gradient(180deg, rgba(23, 30, 42, 0.94), rgba(15, 21, 30, 0.94));
  box-shadow: 0 18px 48px rgba(0, 0, 0, 0.34), inset 0 1px 0 rgba(255, 255, 255, 0.035);
  backdrop-filter: blur(6px);
}

.search-controls {
  display: flex;
  align-items: stretch;
  flex-wrap: wrap;
  gap: 8px;
}

.search-input {
  position: relative;
  flex: 1 1 320px;
  min-width: 0;
  display: flex;
  align-items: center;
  min-height: 48px;
  border: 1px solid rgba(160, 178, 205, 0.18);
  border-radius: 12px;
  background: rgba(8, 12, 18, 0.62);
  transition: border-color 0.16s ease, box-shadow 0.16s ease;
}

.search-input:focus-within {
  border-color: rgba(216, 184, 122, 0.62);
  box-shadow: 0 0 0 3px rgba(216, 184, 122, 0.12);
}

.search-field-icon {
  flex: 0 0 auto;
  margin-left: 12px;
  width: 18px;
  height: 18px;
  display: grid;
  place-items: center;
  color: var(--ink-gold);
}

.search-field-icon svg {
  width: 18px;
  height: 18px;
}

.search-field {
  flex: 1 1 auto;
  min-width: 0;
  height: 46px;
  padding: 0 8px;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--ink-text);
  font: inherit;
  font-size: 15px;
  line-height: 1.4;
}

.search-field::placeholder {
  color: #7d8899;
}

.search-clear {
  flex: 0 0 auto;
  width: 34px;
  height: 34px;
  margin-right: 6px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 9px;
  background: transparent;
  color: var(--ink-text-dim);
  cursor: pointer;
  transition: color 0.16s ease, background-color 0.16s ease;
}

.search-clear svg {
  width: 15px;
  height: 15px;
}

.search-clear:hover {
  color: var(--ink-gold-strong);
  background: rgba(216, 184, 122, 0.1);
}

.search-select-wrap {
  position: relative;
  flex: 0 0 190px;
  min-width: 0;
  display: flex;
  align-items: center;
}

.search-select {
  width: 100%;
  height: 48px;
  padding: 0 34px 0 12px;
  border: 1px solid rgba(160, 178, 205, 0.18);
  border-radius: 12px;
  background: rgba(8, 12, 18, 0.62);
  color: var(--ink-text);
  font: inherit;
  font-size: 13.5px;
  line-height: 1.4;
  appearance: none;
  cursor: pointer;
  text-overflow: ellipsis;
}

.search-select:hover {
  border-color: rgba(216, 184, 122, 0.4);
}

.search-select option {
  background: #111923;
  color: #ece6da;
}

.select-chevron {
  position: absolute;
  right: 12px;
  width: 14px;
  height: 14px;
  color: var(--ink-text-dim);
  pointer-events: none;
}

.search-submit {
  flex: 0 0 auto;
  min-width: 88px;
  height: 48px;
  padding: 0 18px;
  border: 0;
  border-radius: 12px;
  background: linear-gradient(180deg, #e7ca91, #c9a86a);
  color: #171108;
  font: inherit;
  font-size: 14.5px;
  font-weight: 700;
  letter-spacing: 0.1em;
  cursor: pointer;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.35), 0 4px 14px rgba(201, 168, 106, 0.18);
  transition: filter 0.16s ease, transform 0.12s ease;
}

.search-submit:hover {
  filter: brightness(1.05);
}

.search-submit:active {
  transform: translateY(1px);
}

.search-hint-row {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 4px 14px;
  margin-top: 9px;
  padding: 0 4px;
  color: var(--ink-text-dim);
  font-size: 12px;
  line-height: 1.65;
}

.all-warning {
  color: #e6c78f;
}

.mode-bar {
  margin-top: 9px;
  padding-top: 9px;
  border-top: 1px dashed rgba(160, 178, 205, 0.14);
}

.mode-bar-label {
  color: var(--ink-text-dim);
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.08em;
  white-space: nowrap;
}

.desktop-modes {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.mode-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.mode-tab {
  min-height: 34px;
  padding: 0 12px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-text-soft);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
  transition: color 0.16s ease, background-color 0.16s ease, border-color 0.16s ease;
}

.mode-tab:hover {
  color: var(--ink-gold-strong);
  background: rgba(216, 184, 122, 0.07);
}

.mode-tab.is-active {
  border-color: rgba(216, 184, 122, 0.4);
  background: rgba(216, 184, 122, 0.14);
  color: var(--ink-gold-strong);
  font-weight: 600;
}

.mobile-modes {
  display: none;
}

.mode-collapse-summary {
  list-style: none;
}

.mode-collapse-summary::-webkit-details-marker {
  display: none;
}

/* ---------- results ---------- */

.results {
  margin-top: 16px;
}

.context-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 12px;
  padding: 10px 12px;
  border: 1px solid rgba(216, 184, 122, 0.3);
  border-radius: 12px;
  background: rgba(216, 184, 122, 0.08);
}

.context-copy {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.context-badge {
  display: inline-flex;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--ink-gold);
  color: #171108;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.04em;
  white-space: nowrap;
}

.context-text {
  color: var(--ink-text-soft);
  font-size: 13px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.results-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 4px 12px;
  padding: 0 4px 10px;
  color: var(--ink-text-dim);
  font-size: 12.5px;
}

.results-summary {
  color: var(--ink-text-soft);
  font-weight: 600;
}

.story-data-note {
  color: var(--ink-text-dim);
}

.error-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  margin-bottom: 12px;
  padding: 10px 12px;
  border: 1px solid rgba(231, 160, 143, 0.36);
  border-radius: 12px;
  background: rgba(231, 160, 143, 0.1);
  color: #f0b5a5;
  font-size: 13px;
  line-height: 1.6;
}

.result-skeletons {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.result-skeleton {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
  border: 1px solid var(--ink-line-soft);
  border-radius: 14px;
  background: var(--ink-panel);
}

.skeleton {
  position: relative;
  display: block;
  width: 100%;
  height: 12px;
  overflow: hidden;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.06);
}

.skeleton.is-short {
  width: 28%;
}

.skeleton.is-medium {
  width: 72%;
}

.skeleton::after {
  content: '';
  position: absolute;
  inset: 0;
  background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.08), transparent);
  transform: translateX(-100%);
  animation: ink-skeleton-shimmer 1.4s infinite;
}

@keyframes ink-skeleton-shimmer {
  100% {
    transform: translateX(100%);
  }
}

.welcome-empty,
.no-results {
  padding: 30px 20px;
  border: 1px dashed rgba(216, 184, 122, 0.22);
  border-radius: 16px;
  background: rgba(13, 19, 28, 0.55);
  text-align: center;
}

.welcome-title,
.no-results-title {
  margin: 0 0 8px;
  font-family: var(--ink-serif);
  font-size: 18px;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: #f3eee4;
  line-height: 1.5;
}

.welcome-desc,
.no-results-desc {
  max-width: 540px;
  margin: 0 auto;
  color: var(--ink-text-dim);
  font-size: 13px;
  line-height: 1.8;
}

.example-chips {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin-top: 14px;
}

.example-chip {
  min-height: 36px;
  padding: 0 14px;
  border: 1px solid rgba(160, 178, 205, 0.2);
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.02);
  color: var(--ink-text-soft);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
  transition: border-color 0.16s ease, color 0.16s ease, background-color 0.16s ease;
}

.example-chip:hover {
  border-color: rgba(216, 184, 122, 0.5);
  background: rgba(216, 184, 122, 0.08);
  color: var(--ink-gold-strong);
}

.result-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  transition: opacity 0.15s ease;
}

.result-list.is-loading {
  opacity: 0.55;
}

.result-card {
  padding: 12px 16px 14px;
  border: 1px solid var(--ink-line-soft);
  border-radius: 14px;
  background: linear-gradient(180deg, rgba(19, 26, 37, 0.78), rgba(13, 19, 28, 0.78));
  box-shadow: 0 4px 18px rgba(0, 0, 0, 0.14);
  transition: border-color 0.16s ease, box-shadow 0.16s ease;
}

.result-card:hover {
  border-color: rgba(216, 184, 122, 0.3);
  box-shadow: 0 8px 26px rgba(0, 0, 0, 0.22);
}

.result-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  margin-bottom: 9px;
}

.result-position {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 4px 8px;
  min-width: 0;
}

.position-label {
  color: var(--ink-text-dim);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  white-space: nowrap;
}

.position-value {
  padding: 2px 8px;
  border-radius: 6px;
  background: rgba(255, 255, 255, 0.04);
  color: var(--ink-text-soft);
  font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace;
  font-size: 12px;
  overflow-wrap: anywhere;
}

.result-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 7px;
}

.story-read-btn,
.context-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-height: 36px;
  padding: 0 12px;
  border-radius: 9px;
  font: inherit;
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
  white-space: nowrap;
  transition: filter 0.16s ease, background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease;
}

.story-read-btn {
  border: 0;
  background: linear-gradient(180deg, #e7ca91, #c9a86a);
  color: #171108;
  font-weight: 700;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.32);
}

.story-read-btn svg {
  width: 14px;
  height: 14px;
  flex: 0 0 auto;
}

.story-read-btn:hover {
  filter: brightness(1.05);
}

.context-btn {
  border: 1px solid var(--ink-line-soft);
  background: rgba(13, 19, 28, 0.55);
  color: var(--ink-text-soft);
}

.context-btn:hover {
  border-color: rgba(216, 184, 122, 0.45);
  color: var(--ink-gold-strong);
}

.result-cells {
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.result-cell {
  display: grid;
  grid-template-columns: minmax(92px, 132px) minmax(0, 1fr);
  align-items: start;
  gap: 2px 14px;
  padding-top: 9px;
  border-top: 1px dashed rgba(160, 178, 205, 0.13);
}

.result-cell:first-child {
  padding-top: 0;
  border-top: 0;
}

.cell-label {
  padding-top: 3px;
  color: var(--ink-text-dim);
  font-size: 11.5px;
  font-weight: 600;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.cell-text {
  color: var(--ink-text);
  font-size: 15px;
  line-height: 1.85;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.cell-text :deep(.search-hit) {
  margin: 0 -1px;
  padding: 0 2px;
  border-radius: 3px;
  background: rgba(216, 184, 122, 0.24);
  box-shadow: inset 0 -2px 0 rgba(216, 184, 122, 0.55);
  color: #ffe9b8;
  -webkit-box-decoration-break: clone;
  box-decoration-break: clone;
}

.pagination-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 14px;
  padding: 0 2px;
}

.pagination-summary {
  color: var(--ink-text-dim);
  font-size: 12.5px;
}

.pager {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}

.pager-btn {
  min-width: 34px;
  min-height: 34px;
  padding: 0 9px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--ink-line-soft);
  border-radius: 8px;
  background: rgba(19, 26, 37, 0.7);
  color: var(--ink-text-soft);
  font: inherit;
  font-size: 12.5px;
  line-height: 1;
  cursor: pointer;
  transition: border-color 0.16s ease, color 0.16s ease, background-color 0.16s ease;
}

.pager-btn svg {
  width: 14px;
  height: 14px;
}

.pager-btn:hover:not(:disabled) {
  border-color: rgba(216, 184, 122, 0.45);
  color: var(--ink-gold-strong);
}

.pager-btn:disabled {
  opacity: 0.36;
  cursor: default;
}

.pager-num.is-active {
  border-color: rgba(216, 184, 122, 0.55);
  background: rgba(216, 184, 122, 0.16);
  color: var(--ink-gold-strong);
  font-weight: 700;
}

/* ---------- story entry (搜索之后) ---------- */

.story-entry {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px 16px;
  margin-top: 28px;
  padding: 14px 16px 14px 20px;
  overflow: hidden;
  border: 1px solid var(--ink-line);
  border-radius: 16px;
  background: linear-gradient(180deg, rgba(19, 26, 37, 0.72), rgba(13, 19, 28, 0.8));
}

.story-entry::before {
  content: '';
  position: absolute;
  inset: 0 auto 0 0;
  width: 3px;
  background: linear-gradient(180deg, var(--ink-gold), var(--ink-gold-dim));
}

.story-entry-copy {
  flex: 1 1 360px;
  min-width: 0;
}

.story-entry-heading {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.story-entry-icon {
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  color: var(--ink-gold);
  flex: 0 0 auto;
}

.story-entry-icon svg {
  width: 20px;
  height: 20px;
}

.story-entry-title {
  margin: 0;
  font-family: var(--ink-serif);
  font-size: 16px;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: #f3eee4;
  line-height: 1.4;
}

.version-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border: 1px solid rgba(216, 184, 122, 0.3);
  border-radius: 999px;
  background: rgba(216, 184, 122, 0.08);
  color: var(--ink-gold-strong);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.6;
  white-space: nowrap;
}

.story-entry-desc {
  margin: 5px 0 0;
  color: var(--ink-text-dim);
  font-size: 12.5px;
  line-height: 1.75;
}

.story-entry-btn {
  flex: 0 0 auto;
  min-height: 42px;
  padding: 0 15px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid rgba(216, 184, 122, 0.42);
  border-radius: 10px;
  background: rgba(216, 184, 122, 0.1);
  color: var(--ink-gold-strong);
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
  white-space: nowrap;
  transition: border-color 0.16s ease, background-color 0.16s ease;
}

.story-entry-btn svg {
  width: 15px;
  height: 15px;
}

.story-entry-btn:hover {
  border-color: rgba(216, 184, 122, 0.65);
  background: rgba(216, 184, 122, 0.16);
}

/* ---------- footer ---------- */

.site-footer {
  width: min(1120px, calc(100% - 40px));
  margin: 0 auto 26px;
  padding-top: 16px;
  border-top: 1px solid rgba(160, 178, 205, 0.1);
  color: var(--ink-text-dim);
  font-size: 11.5px;
  line-height: 1.8;
  text-align: center;
}

.site-footer-brand {
  margin: 0 0 6px;
  color: var(--ink-gold-dim);
  font-size: 10px;
  letter-spacing: 0.2em;
}

.site-footer-copy {
  margin: 0;
}

/* ---------- shared ink buttons ---------- */

.ink-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 38px;
  padding: 0 14px;
  border: 1px solid var(--ink-line-soft);
  border-radius: 9px;
  background: transparent;
  color: var(--ink-text-soft);
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  line-height: 1.2;
  cursor: pointer;
  white-space: nowrap;
  transition: border-color 0.16s ease, color 0.16s ease, background-color 0.16s ease, filter 0.16s ease;
}

.ink-btn-ghost {
  border-color: var(--ink-line-soft);
  background: rgba(255, 255, 255, 0.02);
  color: var(--ink-text-soft);
}

.ink-btn-ghost:hover {
  border-color: rgba(216, 184, 122, 0.45);
  color: var(--ink-gold-strong);
}

.ink-btn-gold {
  border: 0;
  background: linear-gradient(180deg, #e7ca91, #c9a86a);
  color: #171108;
  font-weight: 700;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.32);
}

.ink-btn-gold:hover {
  filter: brightness(1.05);
}

/* ---------- ink modals (settings / catalog) ---------- */

.ink-modal-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1000;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  overflow-y: auto;
  background: rgba(3, 6, 10, 0.74);
  backdrop-filter: blur(5px);
}

.ink-modal {
  width: min(560px, 100%);
  max-height: calc(100vh - 40px);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--ink-line);
  border-radius: 18px;
  background: linear-gradient(180deg, #111923, #0c121a);
  color: var(--ink-text);
  box-shadow: 0 26px 80px rgba(0, 0, 0, 0.55), inset 0 1px 0 rgba(255, 255, 255, 0.04);
}

.catalog-modal {
  width: min(980px, 100%);
}

.ink-modal-head {
  position: relative;
  padding: 16px 20px 12px;
  border-bottom: 1px solid var(--ink-line-soft);
}

.ink-modal-kicker {
  display: block;
  margin-bottom: 3px;
  color: var(--ink-gold-dim);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.22em;
}

.ink-modal-title {
  margin: 0;
  padding-right: 44px;
  font-family: var(--ink-serif);
  font-size: 20px;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: #f5f0e5;
  line-height: 1.4;
}

.ink-modal-close {
  position: absolute;
  top: 12px;
  right: 12px;
  width: 38px;
  height: 38px;
  display: grid;
  place-items: center;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  color: var(--ink-text-soft);
  cursor: pointer;
  transition: color 0.16s ease, border-color 0.16s ease, background-color 0.16s ease;
}

.ink-modal-close svg {
  width: 16px;
  height: 16px;
}

.ink-modal-close:hover {
  color: var(--ink-gold-strong);
  border-color: var(--ink-line);
  background: rgba(216, 184, 122, 0.08);
}

.ink-modal-body {
  padding: 14px 20px 16px;
  overflow-y: auto;
}

.ink-modal-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px;
  padding: 12px 20px 16px;
  border-top: 1px solid var(--ink-line-soft);
}

.catalog-footer {
  justify-content: space-between;
}

.catalog-footer-note {
  flex: 1 1 260px;
  color: var(--ink-text-dim);
  font-size: 11.5px;
  line-height: 1.65;
}

/* ---------- settings ---------- */

.settings-dialog h3 {
  margin: 0 0 8px;
  color: #f3eee4;
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 0.03em;
}

.settings-dialog h4 {
  margin: 12px 0 6px;
  color: var(--ink-text-soft);
  font-size: 12.5px;
  font-weight: 600;
}

.settings-dialog h5 {
  margin: 10px 0 0;
  color: var(--ink-text-dim);
  font-size: 11.5px;
  font-weight: 400;
  line-height: 1.7;
}

.settings-group {
  margin-bottom: 4px;
}

.version-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 8px;
}

.ink-check {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 34px;
  padding: 0 9px;
  border: 1px solid var(--ink-line-soft);
  border-radius: 8px;
  background: rgba(8, 12, 18, 0.4);
  color: var(--ink-text-soft);
  font-size: 12.5px;
  line-height: 1.4;
  cursor: pointer;
  transition: border-color 0.14s ease, color 0.14s ease, background-color 0.14s ease;
}

.ink-check:has(input:checked) {
  border-color: rgba(216, 184, 122, 0.45);
  background: rgba(216, 184, 122, 0.09);
  color: var(--ink-gold-strong);
}

.ink-check input {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  margin: 0;
  opacity: 0;
  cursor: pointer;
}

.ink-check-box {
  flex: 0 0 auto;
  width: 15px;
  height: 15px;
  display: grid;
  place-items: center;
  border: 1px solid rgba(160, 178, 205, 0.42);
  border-radius: 4px;
  background: rgba(255, 255, 255, 0.02);
  transition: background-color 0.14s ease, border-color 0.14s ease;
}

.ink-check input:checked + .ink-check-box {
  border-color: var(--ink-gold);
  background: var(--ink-gold);
}

.ink-check input:checked + .ink-check-box::after {
  content: '';
  width: 8px;
  height: 4px;
  border-left: 1.8px solid #171108;
  border-bottom: 1.8px solid #171108;
  transform: rotate(-45deg) translate(1px, -1px);
}

.ink-check input:focus-visible + .ink-check-box {
  outline: 2px solid var(--ink-gold-strong);
  outline-offset: 2px;
}

.ink-check-label {
  white-space: nowrap;
}

.ink-input {
  height: 40px;
  padding: 0 11px;
  border: 1px solid rgba(160, 178, 205, 0.2);
  border-radius: 9px;
  background: rgba(8, 12, 18, 0.6);
  color: var(--ink-text);
  font: inherit;
  font-size: 13px;
  line-height: 1.4;
  outline: none;
  transition: border-color 0.16s ease, box-shadow 0.16s ease;
}

.ink-input:focus {
  border-color: rgba(216, 184, 122, 0.6);
  box-shadow: 0 0 0 3px rgba(216, 184, 122, 0.1);
}

.ink-select-wrap {
  position: relative;
  display: inline-flex;
  width: min(240px, 100%);
}

.ink-select {
  width: 100%;
  padding-right: 32px;
  appearance: none;
  cursor: pointer;
}

.ink-select option {
  background: #111923;
  color: #ece6da;
}

.settings-number-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.settings-number {
  width: 110px;
}

.settings-number-hint {
  color: var(--ink-text-dim);
  font-size: 12px;
}

.settings-divider {
  height: 1px;
  margin: 14px 0 12px;
  background: var(--ink-line-soft);
}

/* ---------- catalog ---------- */

.catalog-body {
  min-height: 120px;
}

.catalog-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 30px 16px;
  color: var(--ink-text-dim);
  font-size: 13px;
  line-height: 1.8;
  text-align: center;
}

.catalog-state p {
  margin: 0;
}

.catalog-state-title {
  color: #f3eee4;
  font-family: var(--ink-serif);
  font-size: 16px;
  font-weight: 600;
}

.catalog-state-desc {
  max-width: 480px;
  margin-bottom: 4px !important;
}

.catalog-spinner {
  width: 26px;
  height: 26px;
  border: 3px solid var(--ink-line-soft);
  border-top-color: var(--ink-gold);
  border-radius: 50%;
  animation: ink-spin 0.8s linear infinite;
}

@keyframes ink-spin {
  100% {
    transform: rotate(360deg);
  }
}

.catalog-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 10px;
  margin-bottom: 12px;
  color: var(--ink-text-dim);
  font-size: 12px;
  line-height: 1.6;
}

.release-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border: 1px solid var(--ink-line-soft);
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.03);
  color: var(--ink-text-dim);
  font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace;
  font-size: 11px;
  line-height: 1.6;
  white-space: nowrap;
}

.catalog-layout {
  display: grid;
  grid-template-columns: minmax(180px, 270px) minmax(0, 1fr);
  gap: 12px;
  height: min(58vh, 540px);
}

.catalog-chapters,
.catalog-quests {
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  border: 1px solid var(--ink-line-soft);
  border-radius: 12px;
  background: rgba(8, 12, 18, 0.5);
}

.catalog-chapters {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px;
}

.catalog-chapter {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  min-height: 36px;
  padding: 7px 9px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-text-soft);
  font: inherit;
  font-size: 13px;
  line-height: 1.55;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}

.catalog-chapter:hover {
  background: rgba(216, 184, 122, 0.07);
  color: var(--ink-text);
}

.catalog-chapter.is-active {
  border-color: rgba(216, 184, 122, 0.4);
  background: rgba(216, 184, 122, 0.12);
  color: var(--ink-gold-strong);
  font-weight: 600;
}

.catalog-chapter-title {
  flex: 1 1 auto;
  min-width: 0;
  overflow-wrap: anywhere;
}

.catalog-chapter-count {
  flex: 0 0 auto;
  padding: 1px 7px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.05);
  color: var(--ink-text-dim);
  font-size: 11px;
  line-height: 1.6;
}

.catalog-chapter.is-active .catalog-chapter-count {
  color: var(--ink-gold-strong);
}

.catalog-quests {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px;
}

.catalog-quest {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  min-height: 38px;
  padding: 8px 11px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-text);
  font: inherit;
  font-size: 13.5px;
  line-height: 1.6;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}

.catalog-quest:hover {
  border-color: rgba(216, 184, 122, 0.36);
  background: rgba(216, 184, 122, 0.09);
}

.catalog-quest-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow-wrap: anywhere;
}

.catalog-quest-id {
  flex: 0 0 auto;
  color: var(--ink-text-dim);
  font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace;
  font-size: 11px;
}

.catalog-empty-chapter {
  margin: 0;
  padding: 22px 12px;
  color: var(--ink-text-dim);
  font-size: 13px;
  text-align: center;
}

/* ---------- responsive ---------- */

@media (max-width: 900px) {
  .hero {
    padding: 10px 6px 14px;
  }

  .search-select-wrap {
    flex: 1 1 170px;
  }
}

@media (max-width: 720px) {
  .home-main {
    width: calc(100% - 24px);
    padding: 4px 0 20px;
  }

  .hero {
    padding: 8px 2px 12px;
    gap: 5px;
  }

  .hero-eyebrow {
    font-size: 10px;
    letter-spacing: 0.2em;
    text-indent: 0.2em;
  }

  .hero-title {
    font-size: clamp(25px, 7.4vw, 30px);
  }

  .hero-desc {
    font-size: 13px;
    line-height: 1.75;
  }

  .back-explore {
    min-height: 40px;
    margin-top: 4px;
    padding: 0 14px;
    font-size: 13px;
  }

  .search-panel {
    padding: 10px;
    border-radius: 16px;
  }

  .search-controls {
    gap: 8px;
  }

  .search-input {
    flex: 1 1 100%;
    min-height: 48px;
  }

  .search-field {
    font-size: 16px;
  }

  .search-select-wrap {
    flex: 1 1 auto;
    min-width: 0;
  }

  .search-select {
    height: 46px;
    font-size: 14px;
  }

  .search-submit {
    min-width: 88px;
    height: 46px;
    font-size: 14px;
  }

  .desktop-modes {
    display: none;
  }

  .mobile-modes {
    display: block;
  }

  .mode-collapse-summary {
    min-height: 44px;
    padding: 0 4px;
    display: flex;
    align-items: center;
    gap: 8px;
    color: var(--ink-text-soft);
    font-size: 12.5px;
    cursor: pointer;
  }

  .mode-collapse-value {
    color: var(--ink-gold-strong);
    font-weight: 600;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .mode-collapse-chevron {
    width: 14px;
    height: 14px;
    margin-left: auto;
    flex: 0 0 auto;
    color: var(--ink-text-dim);
    transition: transform 0.16s ease;
  }

  .mobile-modes[open] .mode-collapse-chevron {
    transform: rotate(180deg);
  }

  .mode-list {
    display: flex;
    flex-direction: column;
    gap: 4px;
    padding: 4px 0 2px;
  }

  .mode-option {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 2px;
    min-height: 44px;
    padding: 8px 10px;
    border: 1px solid transparent;
    border-radius: 9px;
    background: transparent;
    color: var(--ink-text-soft);
    font: inherit;
    text-align: left;
    cursor: pointer;
  }

  .mode-option.is-active {
    border-color: rgba(216, 184, 122, 0.4);
    background: rgba(216, 184, 122, 0.12);
    color: var(--ink-gold-strong);
  }

  .mode-option-label {
    font-size: 13px;
    font-weight: 600;
  }

  .mode-option-desc {
    color: var(--ink-text-dim);
    font-size: 11.5px;
    line-height: 1.55;
  }

  .results {
    margin-top: 12px;
  }

  .result-card {
    padding: 11px 12px 12px;
  }

  .result-head {
    align-items: flex-start;
  }

  .result-actions {
    width: 100%;
  }

  .result-actions button {
    flex: 1 1 auto;
    min-height: 40px;
  }

  .result-cell {
    grid-template-columns: 1fr;
    gap: 2px;
  }

  .cell-label {
    padding-top: 0;
  }

  .pagination-bar {
    justify-content: center;
  }

  .pagination-summary {
    width: 100%;
    text-align: center;
  }

  .pager-btn {
    min-width: 40px;
    min-height: 40px;
  }

  .story-entry {
    margin-top: 18px;
    padding: 12px 12px 12px 16px;
    gap: 10px;
  }

  .story-entry-btn {
    width: 100%;
    min-height: 44px;
    justify-content: center;
  }

  .site-footer {
    width: calc(100% - 24px);
    margin-bottom: 20px;
  }

  .ink-modal-backdrop {
    align-items: flex-end;
    padding: 12px;
  }

  .ink-modal {
    width: 100%;
    max-height: calc(100vh - 24px);
    border-radius: 16px;
  }

  .ink-modal-head {
    padding: 14px 16px 10px;
  }

  .ink-modal-title {
    font-size: 18px;
  }

  .ink-modal-body {
    padding: 12px 16px;
  }

  .ink-modal-foot {
    padding: 10px 16px 14px;
  }

  .ink-btn {
    min-height: 42px;
  }

  .catalog-layout {
    grid-template-columns: 1fr;
    height: auto;
  }

  .catalog-chapters {
    max-height: 28vh;
  }

  .catalog-quests {
    max-height: 42vh;
  }

  .catalog-footer-note {
    flex-basis: 100%;
  }

  .example-chip {
    min-height: 40px;
  }
}

@media (max-width: 480px) {
  .hero-title {
    font-size: 24px;
  }

  .welcome-empty,
  .no-results {
    padding: 24px 14px;
  }

  .ink-modal-backdrop {
    padding: 8px;
  }
}

/* 只看已完成模式：对照页整页遮挡（不渲染旧对照内容，直接深链也只显示遮挡页） */
.progress-lock-root {
  justify-content: flex-start;
}
.progress-lock-root .progress-lock-main {
  flex: 1 1 auto;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  max-width: none;
  margin: 0;
  padding: 56px 24px;
}
.progress-lock-card {
  width: min(500px, 100%);
  padding: 34px 30px 28px;
  border: 1px solid var(--ink-line);
  border-radius: 20px;
  background:
    radial-gradient(520px 260px at 50% -20%, rgba(216, 184, 122, 0.14), transparent 72%),
    var(--ink-panel-deep);
  box-shadow: 0 28px 80px rgba(0, 0, 0, 0.46);
  text-align: center;
}
.progress-lock-kicker {
  margin: 0 0 10px;
  color: var(--ink-gold);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.16em;
  text-transform: uppercase;
}
.progress-lock-title {
  margin: 0 0 12px;
  color: var(--ink-gold-strong);
  font-family: var(--ink-serif);
  font-size: 26px;
  font-weight: 600;
  line-height: 1.35;
}
.progress-lock-desc {
  margin: 0 0 22px;
  color: var(--ink-text-soft);
  font-size: 14px;
  line-height: 1.78;
}
.progress-lock-actions {
  display: flex;
  justify-content: center;
  flex-wrap: wrap;
  gap: 10px;
}
.progress-lock-btn {
  min-height: 40px;
  padding: 0 18px;
  border: 1px solid rgba(216, 184, 122, 0.42);
  border-radius: 10px;
  background: rgba(13, 19, 28, 0.78);
  color: var(--ink-text);
  font-size: 14px;
  line-height: 1.4;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}
.progress-lock-btn:hover,
.progress-lock-btn:focus-visible {
  border-color: var(--ink-gold-strong);
  background: rgba(216, 184, 122, 0.14);
  color: var(--ink-gold-strong);
}
.progress-lock-btn.is-primary {
  border-color: var(--ink-gold);
  background: var(--ink-gold);
  color: #141a22;
  font-weight: 600;
}
.progress-lock-btn.is-primary:hover,
.progress-lock-btn.is-primary:focus-visible {
  background: var(--ink-gold-strong);
  color: #141a22;
}
.progress-lock-note {
  margin: 18px 0 0;
  color: var(--ink-text-dim);
  font-size: 12px;
  line-height: 1.7;
}
@media (max-width: 520px) {
  .progress-lock-root .progress-lock-main {
    padding: 28px 16px;
  }
  .progress-lock-card {
    padding: 26px 18px 22px;
  }
  .progress-lock-title {
    font-size: 22px;
  }
  .progress-lock-actions {
    flex-direction: column;
  }
  .progress-lock-btn {
    width: 100%;
  }
}
</style>
