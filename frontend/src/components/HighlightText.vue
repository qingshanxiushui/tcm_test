<script setup lang="ts">
/** 任意文本里的关键词高亮（不用 `v-html`，避免条目内容被当作标签解析）。 */
import { computed } from 'vue'

import { highlightSegments } from '@/utils/highlight'

const props = withDefaults(
  defineProps<{ text: unknown; keyword?: string }>(),
  { keyword: '' },
)

const segments = computed(() => highlightSegments(props.text, props.keyword))
</script>

<template>
  <span><template v-for="(segment, index) in segments" :key="index"><mark v-if="segment.hit" class="tcm-mark">{{ segment.text }}</mark><template v-else>{{ segment.text }}</template></template></span>
</template>
