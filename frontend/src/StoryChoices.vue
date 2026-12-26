<script setup lang="ts">
interface StoryChoicesProps {
  /** Zero-based beat index of the kind2 prompt card. */
  beat: number
  /** Validated source option texts in source order. */
  options: string[]
}

defineProps<StoryChoicesProps>()
</script>

<template>
  <div
    v-if="options.length > 0"
    class="sr-choices"
    data-testid="choice-options"
    :data-beat="beat"
  >
    <ol class="sr-choice-list" aria-label="原始选项">
      <li
        v-for="(option, optionIndex) in options"
        :key="optionIndex"
        class="sr-choice-option"
        data-testid="choice-option"
      >{{ option }}</li>
    </ol>
    <p class="sr-choice-note" data-testid="choice-options-note">
      选项来自原始文本，仅列出明确选项；条件与分支未还原，不影响正文阅读。
    </p>
  </div>
</template>

<style scoped>
.sr-choices {
  margin-top: 10px;
  padding: 9px 11px 9px;
  border: 1px dashed rgba(226, 193, 127, 0.3);
  border-radius: 10px;
  background: rgba(226, 193, 127, 0.055);
}

.sr-choice-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.sr-choice-option {
  position: relative;
  padding-left: 14px;
  color: var(--sr-ink);
  font-family: var(--sr-serif);
  font-size: 14px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.sr-choice-option::before {
  content: "";
  position: absolute;
  top: 0.64em;
  left: 2px;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--sr-gold);
  opacity: 0.85;
}

.sr-choice-note {
  margin-top: 7px;
  color: var(--sr-muted);
  font-family: var(--sr-sans);
  font-size: 10.5px;
  letter-spacing: 0.02em;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

@media (max-width: 720px) {
  .sr-choice-option {
    font-size: 14px;
    line-height: 1.7;
  }

  .sr-choice-note {
    font-size: 11px;
  }

  .sr-choices {
    padding: 9px 10px;
  }
}

.sr-root.is-light-theme .sr-choices {
  border-color: color-mix(in srgb, var(--sr-gold) 38%, transparent);
  background: color-mix(in srgb, var(--sr-gold) 7%, var(--sr-paper-soft));
}
</style>
