<script setup lang="ts">
/**
 * 应用外壳（架构设计文档 §4.1「视图层」/ §4.5「模块切换」）。
 *
 * 顶栏承担三件事：
 * 1. 模块切换器 —— 唯一改变 `dataset.currentTarget` 的入口，切模块会重置查询条件；
 * 2. 页面导航；
 * 3. 页脚/右上状态 —— 数据根、索引新鲜度、最近一次请求 id（便于报障定位）。
 */
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { describeError, fetchHealth, getLastRequestId } from '@/api'
import { useDatasetStore } from '@/stores/dataset'
import { useQueryStore } from '@/stores/query'
import type { DatasetKey, HealthResponse } from '@/types/dataset'
import { formatBytes } from '@/utils/format'

const dataset = useDatasetStore()
const query = useQueryStore()
const route = useRoute()
const router = useRouter()

const healthState = ref<HealthResponse | null>(null)
const requestId = ref<string | null>(null)

const health = computed<HealthResponse | null>(() => healthState.value)

onMounted(async () => {
  await dataset.bootstrap()
  if (dataset.currentTarget) query.switchTarget(dataset.currentTarget)
  try {
    healthState.value = await fetchHealth()
  } catch (cause) {
    dataset.error = dataset.error ?? describeError(cause)
  }
  requestId.value = getLastRequestId()
})

function onTargetChange(target: DatasetKey): void {
  dataset.setTarget(target)
  query.switchTarget(target)
  void dataset.ensureSchema(target)
  if (route.name !== 'overview' && route.name !== 'maintenance') void router.push({ name: 'overview' })
}

const navItems = [
  { name: 'overview', label: '总览', icon: '📚' },
  { name: 'query', label: '多条件查询', icon: '🔍' },
  { name: 'editor', label: '新增 / 修改', icon: '✏️' },
  { name: 'compare', label: '对比', icon: '⚖️' },
  { name: 'maintenance', label: '维护', icon: '🛠️' },
]

const moduleStats = computed(() =>
  dataset.orderedModules.map((item) => {
    const summary = dataset.datasets.find((entry) => entry.target === item.target)
    return {
      target: item.target,
      label: item.label,
      count: summary?.records ?? item.record_count,
      bytes: summary?.bytes ?? 0,
      status: item.status,
    }
  }),
)

const indexStale = computed(() => dataset.indexStatus?.stale ?? health.value?.index.stale ?? null)
</script>

<template>
  <div class="shell">
    <header class="shell__head">
      <div class="shell__brand">
        <span class="shell__logo">中</span>
        <div>
          <div class="shell__title">中医知识库 · 数据管理台</div>
          <div class="shell__sub">脉诊 / 舌诊 / 证候 / 中药 / 方剂</div>
        </div>
      </div>

      <div class="shell__target">
        <span class="tcm-muted">当前模块</span>
        <el-select
          :model-value="dataset.currentTarget"
          size="default"
          style="width: 200px"
          @update:model-value="(v: unknown) => onTargetChange(v as DatasetKey)"
        >
          <el-option
            v-for="item in moduleStats"
            :key="item.target"
            :label="`${item.label}（${item.count} 条）`"
            :value="item.target"
          />
        </el-select>
      </div>

      <nav class="shell__nav">
        <router-link
          v-for="item in navItems"
          :key="item.name"
          :to="{ name: item.name }"
          class="shell__link"
          :class="{ 'shell__link--active': route.name === item.name }"
        >
          <span>{{ item.icon }}</span>{{ item.label }}
        </router-link>
      </nav>

      <div class="shell__status">
        <el-tooltip :content="`后端 ${health?.version ?? '—'} · 数据根 ${health?.data_root ?? '—'}`">
          <el-tag size="small" :type="health?.healthy ? 'success' : health ? 'danger' : 'info'" effect="plain">
            {{ health?.healthy ? '服务正常' : health ? '服务降级' : '未连上后端' }}
          </el-tag>
        </el-tooltip>
        <el-tooltip v-if="indexStale !== null" :content="indexStale ? '索引已过期，查询会退化为全量精筛' : '索引与数据文件一致'">
          <el-tag size="small" :type="indexStale ? 'warning' : 'success'" effect="plain">
            {{ indexStale ? '索引过期' : '索引新鲜' }}
          </el-tag>
        </el-tooltip>
        <span v-if="requestId" class="tcm-mono tcm-muted" :title="`X-Request-ID: ${requestId}`">
          {{ requestId.slice(0, 8) }}
        </span>
      </div>
    </header>

    <el-alert
      v-if="dataset.error"
      type="error"
      :closable="false"
      show-icon
      class="shell__alert"
      :title="dataset.error"
    >
      <template #default>
        <div>{{ dataset.error }}</div>
        <el-button size="small" text @click="dataset.bootstrap(true)">重试</el-button>
      </template>
    </el-alert>

    <main class="shell__main">
      <router-view v-slot="{ Component }">
        <keep-alive :max="5">
          <component :is="Component" />
        </keep-alive>
      </router-view>
    </main>

    <footer class="shell__foot tcm-muted">
      <span v-if="dataset.currentDataset">
        {{ dataset.currentDataset.label }} ·
        <span class="tcm-mono">{{ dataset.currentDataset.filename }}</span> ·
        {{ dataset.currentDataset.records }} 条 ·
        {{ formatBytes(dataset.currentDataset.bytes) }} ·
        sha256 <span class="tcm-mono">{{ dataset.currentDataset.sha256.slice(0, 8) }}</span>
      </span>
      <span v-else>数据文件与索引状态见「总览」页</span>
    </footer>
  </div>
</template>

<style scoped>
.shell {
  display: flex;
  flex-direction: column;
  min-height: 100vh;
}

.shell__head {
  display: flex;
  align-items: center;
  gap: 18px;
  flex-wrap: wrap;
  padding: 10px 20px;
  background: var(--tcm-surface);
  border-bottom: 1px solid var(--tcm-border);
  position: sticky;
  top: 0;
  z-index: 20;
}

.shell__brand {
  display: flex;
  align-items: center;
  gap: 10px;
}

.shell__logo {
  width: 34px;
  height: 34px;
  border-radius: 9px;
  background: var(--tcm-accent);
  color: #fff;
  display: grid;
  place-items: center;
  font-weight: 700;
}

.shell__title {
  font-size: 15px;
  font-weight: 600;
}

.shell__sub {
  font-size: 12px;
  color: var(--tcm-muted);
}

.shell__target {
  display: flex;
  align-items: center;
  gap: 8px;
}

.shell__nav {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}

.shell__link {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border-radius: 8px;
  color: var(--tcm-text);
  text-decoration: none;
  font-size: 13.5px;
}

.shell__link:hover {
  background: var(--tcm-accent-soft);
}

.shell__link--active {
  background: var(--tcm-accent-soft);
  color: var(--tcm-accent);
  font-weight: 600;
}

.shell__status {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
}

.shell__alert {
  margin: 10px 20px 0;
}

.shell__main {
  flex: 1;
}

.shell__foot {
  padding: 10px 20px;
  border-top: 1px solid var(--tcm-border);
  font-size: 12px;
}
</style>
