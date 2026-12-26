import { useDark, useToggle } from "@vueuse/core";

const THEME_STORAGE_PROBE_KEYS = [
  "__ffxiv_theme_storage_probe__",
  "__ffxiv_theme_storage_probe_write__",
] as const;

const STORAGE_UNAVAILABLE_ERROR_NAMES = new Set(["SecurityError", "QuotaExceededError"]);

function isStorageUnavailableError(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "name" in error &&
    typeof (error as { name?: unknown }).name === "string" &&
    STORAGE_UNAVAILABLE_ERROR_NAMES.has((error as { name: string }).name)
  );
}

/**
 * 探测 localStorage 是否可用：
 *  - 被浏览器策略禁用（SecurityError）或存储配额耗尽（QuotaExceededError）时返回 false，
 *    由调用方改用无存储的主题状态（仅内存 + 跟随系统），避免站点启动失败或 VueUse 报错；
 *  - 已有同名探针键（外部数据/历史遗留）绝不覆盖或删除；若固定探针键都已存在，
 *    使用一次性随机键探测写入能力，仍不触碰已有键；
 *  - 其它异常不吞掉，原样抛出，避免掩盖真正的脚本/环境错误；
 *  - 正常存储时探针写入后立即清理，不影响 "vueuse-color-scheme" 持久化。
 */
function canUseLocalStorage(): boolean {
  if (typeof window === "undefined") return false;
  try {
    const storage = window.localStorage;
    if (!storage) return false;
    for (const key of THEME_STORAGE_PROBE_KEYS) {
      if (storage.getItem(key) !== null) continue;
      storage.setItem(key, "1");
      storage.removeItem(key);
      return true;
    }
    const fallbackKey = `${THEME_STORAGE_PROBE_KEYS[1]}_${Date.now().toString(36)}_${Math.random()
      .toString(36)
      .slice(2, 8)}`;
    if (storage.getItem(fallbackKey) !== null) return true;
    storage.setItem(fallbackKey, "1");
    storage.removeItem(fallbackKey);
    return true;
  } catch (error) {
    if (isStorageUnavailableError(error)) return false;
    throw error;
  }
}

const storageAvailable = canUseLocalStorage();

export const isDark = useDark(storageAvailable ? undefined : { storageKey: null });
export const toggleDark = useToggle(isDark);
