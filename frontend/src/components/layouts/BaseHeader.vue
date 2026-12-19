// BaseHeader.vue
<template>
  <header class="site-header">
    <div ref="headerRef" class="site-header-inner">
      <router-link :to="{ path: '/' }" class="site-brand" :aria-label="ui.backHome" :title="ui.backHome">
        <span class="site-brand-mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.4">
            <path d="M12 2.6 14.4 9.6 21.4 12l-7 2.4L12 21.4 9.6 14.4 2.6 12l7-2.4L12 2.6Z" />
            <circle cx="12" cy="12" r="1.5" fill="currentColor" stroke="none" />
          </svg>
        </span>
        <span class="site-brand-text">
          <span class="site-brand-name">艾欧泽亚剧情志</span>
          <span class="site-brand-sub">FFXIV STORY ARCHIVE</span>
        </span>
        <span class="site-brand-tag">{{ ui.compareTag }}</span>
      </router-link>

      <div class="site-tools desktop-tools">
        <button
          type="button"
          class="site-tool site-tool-text"
          :aria-label="ui.switchLanguage"
          :title="ui.switchLanguage"
          @click="toggleLanguage"
        >
          <svg class="site-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
            <path d="M4 5h8M8 3v2m2.5 0c-.6 3.6-2.7 6.6-5.9 8.5M6 8c1 2.2 3 4.2 5.4 5.4" stroke-linecap="round" stroke-linejoin="round" />
            <path d="m13.5 20 3.6-8 3.6 8M14.9 17h4.4" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          <span>{{ langLabel }}</span>
        </button>
        <button
          type="button"
          class="site-tool"
          :aria-label="$t('app.setting')"
          :title="$t('app.setting')"
          @click="openSettings"
        >
          <svg class="site-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
            <circle cx="12" cy="12" r="3.1" />
            <path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1.03 1.56V21a2 2 0 1 1-4 0v-.09a1.7 1.7 0 0 0-1.11-1.56 1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.7 1.7 0 0 0 4.6 15a1.7 1.7 0 0 0-1.56-1.03H3a2 2 0 1 1 0-4h.09A1.7 1.7 0 0 0 4.65 8.86a1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.7 1.7 0 0 0 1.87.34h.01A1.7 1.7 0 0 0 10.58 3V3a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0 1.03 1.56 1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0-.34 1.87v.01a1.7 1.7 0 0 0 1.56 1.03H21a2 2 0 1 1 0 4h-.09A1.7 1.7 0 0 0 19.4 15Z" />
          </svg>
        </button>
        <button
          type="button"
          class="site-tool"
          :aria-label="ui.switchTheme"
          :title="ui.switchTheme"
          @click="toggleTheme"
        >
          <i class="site-icon" inline-flex i="dark:ep-moon ep-sunny" aria-hidden="true" />
        </button>
        <div class="site-more-wrap">
          <button
            type="button"
            class="site-tool site-tool-text"
            :aria-expanded="aboutOpen"
            aria-haspopup="menu"
            @click="toggleAbout"
          >
            <span>{{ $t('header.about') }}</span>
            <svg class="site-chevron" :class="{ 'is-open': aboutOpen }" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
              <path d="m6 9 6 6 6-6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
          <div v-if="aboutOpen" class="site-menu-panel" role="menu">
            <a class="site-menu-item" href="https://arkady14.fun" target="_blank" rel="noopener noreferrer" role="menuitem" @click="closeMenus">
              {{ $t('header.author') }}
            </a>
            <a class="site-menu-item" href="https://github.com/lisongxuan/FFXIV-text-search-engine" target="_blank" rel="noopener noreferrer" role="menuitem" @click="closeMenus">
              {{ $t('header.github') }}
            </a>
            <button type="button" class="site-menu-item" role="menuitem" @click="copyContact('selini141414@gmail.com')">
              {{ $t('header.contactmail') }}
            </button>
            <button type="button" class="site-menu-item" role="menuitem" @click="copyContact('719279154')">
              {{ $t('header.contactqq') }}
            </button>
            <div class="site-menu-sep" role="separator" />
            <router-link :to="{ path: '/log' }" class="site-menu-item" role="menuitem" @click="closeMenus">
              {{ $t('header.updatelog') }}
            </router-link>
            <router-link :to="{ path: '/' }" class="site-menu-item" role="menuitem" @click="closeMenus">
              {{ ui.backHome }}
            </router-link>
          </div>
        </div>
      </div>

      <div class="site-tools mobile-tools">
        <button
          type="button"
          class="site-tool site-tool-text site-menu-trigger"
          :aria-expanded="mobileMenuOpen"
          aria-haspopup="menu"
          :aria-label="ui.mobileMenu"
          @click="toggleMobileMenu"
        >
          <span>{{ ui.mobileMenu }}</span>
          <svg class="site-chevron" :class="{ 'is-open': mobileMenuOpen }" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
            <path d="m6 9 6 6 6-6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
        <div v-if="mobileMenuOpen" class="site-menu-panel mobile-panel" role="menu">
          <button type="button" class="site-menu-item" role="menuitem" @click="handleMobileLanguage">
            {{ ui.switchLanguage }}
          </button>
          <button type="button" class="site-menu-item" role="menuitem" @click="handleMobileSettings">
            {{ $t('app.setting') }}
          </button>
          <button type="button" class="site-menu-item" role="menuitem" @click="handleMobileTheme">
            {{ ui.switchTheme }}
          </button>
          <div class="site-menu-sep" role="separator" />
          <a class="site-menu-item" href="https://arkady14.fun" target="_blank" rel="noopener noreferrer" role="menuitem" @click="closeMenus">
            {{ $t('header.author') }}
          </a>
          <a class="site-menu-item" href="https://github.com/lisongxuan/FFXIV-text-search-engine" target="_blank" rel="noopener noreferrer" role="menuitem" @click="closeMenus">
            {{ $t('header.github') }}
          </a>
          <button type="button" class="site-menu-item" role="menuitem" @click="copyContact('selini141414@gmail.com')">
            {{ $t('header.contactmail') }}
          </button>
          <button type="button" class="site-menu-item" role="menuitem" @click="copyContact('719279154')">
            {{ $t('header.contactqq') }}
          </button>
          <div class="site-menu-sep" role="separator" />
          <router-link :to="{ path: '/log' }" class="site-menu-item" role="menuitem" @click="closeMenus">
            {{ $t('header.updatelog') }}
          </router-link>
          <router-link :to="{ path: '/' }" class="site-menu-item" role="menuitem" @click="closeMenus">
            {{ ui.backHome }}
          </router-link>
        </div>
      </div>
    </div>
  </header>
</template>

<script lang="ts" setup>
import { computed, inject, onBeforeUnmount, onMounted, ref, type Ref } from 'vue'
import { ElMessage } from 'element-plus'
import { isDark, toggleDark } from '~/composables'
import { useI18n } from 'vue-i18n'
import Cookies from 'js-cookie'

const { t, locale } = useI18n()
const dialogFormVisible = inject<Ref<Boolean>>('dialogFormVisible', ref(false))
const headerRef = ref<HTMLElement | null>(null)
const aboutOpen = ref(false)
const mobileMenuOpen = ref(false)

const isZh = computed(() => String(locale.value || '').toLowerCase().startsWith('zh'))
const ui = computed(() =>
  isZh.value
    ? {
        backHome: '返回探索首页',
        compareTag: '多语对照',
        switchLanguage: '切换界面语言（中文 / English）',
        switchTheme: '切换深浅主题',
        mobileMenu: '设置',
      }
    : {
        backHome: 'Back to Explore',
        compareTag: 'Compare',
        switchLanguage: 'Switch language (中文 / English)',
        switchTheme: 'Toggle light / dark theme',
        mobileMenu: 'Settings',
      },
)
const langLabel = computed(() => (isZh.value ? '中文' : 'EN'))

function closeMenus(): void {
  aboutOpen.value = false
  mobileMenuOpen.value = false
}

function toggleAbout(): void {
  mobileMenuOpen.value = false
  aboutOpen.value = !aboutOpen.value
}

function toggleMobileMenu(): void {
  aboutOpen.value = false
  mobileMenuOpen.value = !mobileMenuOpen.value
}

function toggleLanguage(): void {
  const next = isZh.value ? 'en' : 'zh'
  locale.value = next
  Cookies.set('pageLanguage', JSON.stringify(next), { expires: 7 })
  ElMessage({
    message: t('header.selectlanguagesuccess'),
    type: 'success',
    duration: 6000,
  })
}

function applyThemeToggle(): void {
  toggleDark()
}

function toggleTheme(): void {
  closeMenus()
  applyThemeToggle()
}

function openSettings(): void {
  closeMenus()
  dialogFormVisible.value = true
}

function copyContact(value: string): void {
  closeMenus()
  navigator.clipboard.writeText(value).then(() => {
    ElMessage({
      message: t('header.copysuccess'),
      type: 'success',
      duration: 3000,
    })
  }).catch((err) => {
    ElMessage.error({
      message: t('header.copyfail'),
      duration: 3000,
    })
    console.error(t('header.copyfail'), err)
  })
}

function handleMobileLanguage(): void {
  closeMenus()
  toggleLanguage()
}

function handleMobileSettings(): void {
  openSettings()
}

function handleMobileTheme(): void {
  toggleTheme()
}

function onDocumentPointerDown(event: PointerEvent): void {
  if (!aboutOpen.value && !mobileMenuOpen.value) return
  const target = event.target as Node | null
  if (target && headerRef.value?.contains(target)) return
  closeMenus()
}

function onDocumentKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') closeMenus()
}

onMounted(() => {
  document.addEventListener('pointerdown', onDocumentPointerDown)
  document.addEventListener('keydown', onDocumentKeydown)
})

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onDocumentPointerDown)
  document.removeEventListener('keydown', onDocumentKeydown)
})
</script>

<style scoped>
.site-header {
  position: relative;
  z-index: 40;
  background: linear-gradient(180deg, rgba(9, 13, 19, 0.96), rgba(11, 16, 22, 0.88));
  border-bottom: 1px solid rgba(216, 184, 122, 0.16);
  backdrop-filter: blur(10px);
  color: #ece6da;
  font-family: 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans SC', system-ui,
    -apple-system, sans-serif;
  text-align: left;
  -webkit-text-size-adjust: 100%;
  text-size-adjust: 100%;
}

.site-header *,
.site-header *::before,
.site-header *::after {
  box-sizing: border-box;
}

.site-header-inner {
  max-width: 1120px;
  min-height: 62px;
  margin: 0 auto;
  padding: 8px 20px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.site-brand {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  min-height: 44px;
  padding: 2px;
  border-radius: 12px;
  color: inherit;
  text-decoration: none;
  cursor: pointer;
}

.site-brand:focus-visible {
  outline: 2px solid #f1d6a0;
  outline-offset: 3px;
}

.site-brand-mark {
  flex: 0 0 auto;
  width: 34px;
  height: 34px;
  display: grid;
  place-items: center;
  color: #d8b87a;
  border: 1px solid rgba(216, 184, 122, 0.28);
  border-radius: 10px;
  background: linear-gradient(155deg, rgba(216, 184, 122, 0.18), rgba(216, 184, 122, 0.02));
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.06);
}

.site-brand-mark svg {
  width: 19px;
  height: 19px;
}

.site-brand-text {
  display: flex;
  flex-direction: column;
  line-height: 1.2;
  min-width: 0;
}

.site-brand-name {
  font-family: 'Noto Serif SC', 'Source Han Serif SC', 'Songti SC', 'STSong', 'SimSun', serif;
  font-size: 18px;
  font-weight: 600;
  letter-spacing: 0.08em;
  color: #f3eee4;
  white-space: nowrap;
}

.site-brand-sub {
  margin-top: 2px;
  font-size: 9px;
  letter-spacing: 0.22em;
  color: #8c96a6;
  white-space: nowrap;
}

.site-brand-tag {
  flex: 0 0 auto;
  margin-left: 2px;
  padding: 2px 9px;
  border: 1px solid rgba(216, 184, 122, 0.28);
  border-radius: 999px;
  background: rgba(216, 184, 122, 0.08);
  color: #d8b87a;
  font-size: 11px;
  line-height: 1.6;
  letter-spacing: 0.04em;
  white-space: nowrap;
}

.site-tools {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: 0 0 auto;
}

.mobile-tools {
  display: none;
  position: relative;
}

.site-tool {
  min-width: 40px;
  min-height: 40px;
  padding: 0 10px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  color: #c3c9d2;
  font: inherit;
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
  white-space: nowrap;
  transition: color 0.16s ease, background-color 0.16s ease, border-color 0.16s ease;
}

.site-tool:hover {
  color: #f1d6a0;
  background: rgba(216, 184, 122, 0.09);
  border-color: rgba(216, 184, 122, 0.22);
}

.site-tool:focus-visible {
  outline: 2px solid #f1d6a0;
  outline-offset: 2px;
}

.site-tool-text {
  padding: 0 11px;
  font-size: 13px;
}

.site-icon {
  width: 17px;
  height: 17px;
  flex: 0 0 auto;
}

.site-chevron {
  width: 14px;
  height: 14px;
  flex: 0 0 auto;
  transition: transform 0.16s ease;
}

.site-chevron.is-open {
  transform: rotate(180deg);
}

.site-more-wrap {
  position: relative;
}

.site-menu-panel {
  position: absolute;
  top: calc(100% + 10px);
  right: 0;
  z-index: 60;
  min-width: 232px;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  border: 1px solid rgba(216, 184, 122, 0.28);
  border-radius: 12px;
  background: #111923;
  box-shadow: 0 20px 48px rgba(0, 0, 0, 0.5), inset 0 1px 0 rgba(255, 255, 255, 0.04);
}

.mobile-panel {
  width: min(268px, calc(100vw - 24px));
  max-height: min(70vh, 480px);
  overflow-y: auto;
}

.site-menu-item {
  display: flex;
  align-items: center;
  width: 100%;
  min-height: 42px;
  padding: 8px 12px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: #ece6da;
  font: inherit;
  font-size: 13px;
  line-height: 1.5;
  text-align: left;
  text-decoration: none;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.site-menu-item:hover,
.site-menu-item:focus-visible {
  background: rgba(216, 184, 122, 0.12);
  color: #f1d6a0;
  outline: none;
}

.site-menu-sep {
  height: 1px;
  margin: 5px 4px;
  background: rgba(216, 184, 122, 0.14);
}

@media (max-width: 720px) {
  .site-header-inner {
    min-height: 56px;
    padding: 6px 12px;
    gap: 8px;
  }

  .desktop-tools {
    display: none;
  }

  .mobile-tools {
    display: flex;
  }

  .site-brand {
    gap: 8px;
    min-height: 44px;
  }

  .site-brand-mark {
    width: 32px;
    height: 32px;
  }

  .site-brand-name {
    font-size: 16.5px;
    letter-spacing: 0.06em;
  }

  .site-brand-sub {
    font-size: 8px;
    letter-spacing: 0.18em;
  }

  .site-brand-tag {
    display: none;
  }

  .site-tool-text {
    min-height: 44px;
    padding: 0 12px;
    font-size: 13px;
  }
}

@media (max-width: 380px) {
  .site-brand-name {
    font-size: 15.5px;
  }

  .site-brand-sub {
    letter-spacing: 0.12em;
  }
}
</style>
