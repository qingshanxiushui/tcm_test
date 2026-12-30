<script setup lang="ts">
/**
 * 数据总览（架构设计文档 §4.2 `OverviewView.vue`）。
 *
 * 一屏回答四个问题：有哪些模块、各自多少条、文件排版如何、索引是否新鲜。
 * 数据全部来自 `GET /api/datasets` 与 `GET /api/modules`，前端不做统计。
 */
import { computed } from 'vue'

import JsonPreview from '@/components/JsonPreview.vue'
import SchemaTable from '@/components/SchemaTable.vue'
import { useDatasetStore } from '@/stores/dataset'
import type { DatasetKey } from '@/types/dataset'
import { formatBytes } from '@/utils/format'

const store = useDatasetStore()

const rows = computed(() =>
  store.orderedModules.map((module) => {
    const summary = store.datasets.find((item) => item.target === module.target)
    const index = summary?.index ?? null
    return {
      target: module.target,
      label: module.label,
      status: module.status,
      filename: summary?.filename ?? module.filename,
      records: summary?.records ?? module.record_count,
      fields: summary?.fields ?? module.field_names.length,
      bytes: summary?.bytes ?? 0,
      sha256: summary?.sha256 ?? '',
      mtime: summary?.mtime ?? '',
      categories: summary?.categories ?? {},
      layout: summary?.layout ?? null,
      locate: module.locate,
      uniqueKey: module.unique_key,
      topLevel: module.top_level,
      shapes: module.shapes.length,
      setFields: module.set_fields,
      indexRecords: index?.records ?? null,
      indexUpToDate: index?.up_to_date ?? null,
      indexBuiltAt: index?.built_at ?? '',
      indexFts: index?.fts ?? false,
    }
  }),
)

const totals = computed(() => {
  const records = rows.value.reduce((sum, row) => sum + row.records, 0)
  const bytes = rows.value.reduce((sum, row) => sum + row.bytes, 0)
  return { records, bytes, modules: rows.value.length }
})

const staleTargets = computed(() =>
  rows.value.filter((row) => row.indexUpToDate === false).map((row) => row.label),
)

async function select(target: DatasetKey): Promise<void> {
  store.setTarget(target)
  await store.ensureSchema(target)
}

async function refresh(): Promise<void> {
  await store.bootstrap(true)
}
</script>

<template>
  <div class="tcm-page">
    <h1 class="tcm-page__title">数据总览</h1>
    <p class="tcm-page__hint">
      五个知识模块的文件、规模、排版与索引状态。所有数值来自后端实测，前端不重复统计。
    </p>

    <el-row :gutter="12" class="stats">
      <el-col :span="6">
        <div class="tcm-card stat">
          <div class="stat__label">模块</div>
          <div class="stat__value">{{ totals.modules }}</div>
        </div>
      </el-col>
      <el-col :span="6">
        <div class="tcm-card stat">
          <div class="stat__label">条目总数</div>
          <div class="stat__value">{{ totals.records.toLocaleString() }}</div>
        </div>
      </el-col>
      <el-col :span="6">
        <div class="tcm-card stat">
          <div class="stat__label">数据体积</div>
          <div class="stat__value">{{ formatBytes(totals.bytes) }}</div>
        </div>
      </el-col>
      <el-col :span="6">
        <div class="tcm-card stat">
          <div class="stat__label">索引</div>
          <div class="stat__value">
            <el-tag v-if="store.indexStatus?.available === false" type="danger" effect="plain">不可用</el-tag>
            <el-tag v-else-if="staleTargets.length > 0" type="warning" effect="plain">落后 {{ staleTargets.length }} 个</el-tag>
            <el-tag v-else type="success" effect="plain">全部新鲜</el-tag>
          </div>
        </div>
      </el-col>
    </el-row>

    <div class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">模块清单</span>
        <div class="tcm-toolbar">
          <el-tag v-if="store.indexStatus" size="small" effect="plain">
            分词器 {{ store.indexStatus.tokenizer }}
          </el-tag>
          <el-tag v-if="store.indexStatus" size="small" :type="store.indexStatus.stale ? 'warning' : 'success'" effect="plain">
            {{ store.indexStatus.stale ? '索引已过期' : '索引新鲜' }}
          </el-tag>
          <el-button size="small" :loading="store.loading" @click="refresh">刷新</el-button>
        </div>
      </div>

      <el-table :data="rows" size="small" border stripe>
        <el-table-column label="模块" width="150">
          <template #default="{ row }">
            <a class="link" @click="select(row.target as DatasetKey)">{{ row.label }}</a>
            <div class="tcm-muted tcm-mono">{{ row.target }}</div>
          </template>
        </el-table-column>
        <el-table-column label="文件" min-width="150">
          <template #default="{ row }">
            <span class="tcm-mono">{{ row.filename }}</span>
            <div class="tcm-muted">{{ row.topLevel }} · {{ row.locate === 'composite' ? '复合键' : '单键' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="唯一键" width="130">
          <template #default="{ row }"><span class="tcm-mono">{{ row.uniqueKey }}</span></template>
        </el-table-column>
        <el-table-column label="条目" width="100" align="right">
          <template #default="{ row }">{{ row.records.toLocaleString() }}</template>
        </el-table-column>
        <el-table-column label="字段" width="70" align="right">
          <template #default="{ row }">{{ row.fields }}</template>
        </el-table-column>
        <el-table-column label="结构" width="70" align="right">
          <template #default="{ row }">{{ row.shapes }}</template>
        </el-table-column>
        <el-table-column label="体积" width="100" align="right">
          <template #default="{ row }">{{ formatBytes(row.bytes) }}</template>
        </el-table-column>
        <el-table-column label="集合字段" min-width="130">
          <template #default="{ row }">
            <el-tag v-for="field in row.setFields" :key="field" size="small" effect="plain" style="margin-right: 4px">
              {{ field }}
            </el-tag>
            <span v-if="row.setFields.length === 0" class="tcm-muted">—</span>
          </template>
        </el-table-column>
        <el-table-column label="分类分布" min-width="220">
          <template #default="{ row }">
            <div class="tcm-tag-row">
              <el-tag
                v-for="(count, key) in row.categories"
                :key="key"
                size="small"
                effect="plain"
                type="info"
              >
                {{ key }} · {{ count }}
              </el-tag>
              <span v-if="Object.keys(row.categories).length === 0" class="tcm-muted">无分类</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="索引" width="140">
          <template #default="{ row }">
            <el-tag v-if="row.indexUpToDate === null" size="small" type="info" effect="plain">未建</el-tag>
            <el-tag v-else size="small" :type="row.indexUpToDate ? 'success' : 'warning'" effect="plain">
              {{ row.indexUpToDate ? '新鲜' : '过期' }}
            </el-tag>
            <div class="tcm-muted tcm-mono">{{ row.indexRecords ?? '—' }} 条</div>
          </template>
        </el-table-column>
        <el-table-column label="排版" width="110">
          <template #default="{ row }">
            <span class="tcm-muted">
              {{ row.layout ? (row.layout.compact ? '紧凑单行' : row.layout.indent_label) : '—' }}
            </span>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <div v-if="store.currentSchema" class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">
          当前模块字段：{{ store.currentModule?.label ?? store.currentTarget }}
        </span>
        <span class="tcm-muted tcm-mono">
          {{ store.currentSchema.shape?.record_count ?? 0 }} 条 ·
          {{ store.currentSchema.fields.length }} 字段
        </span>
      </div>
      <SchemaTable :schema="store.currentSchema" />

      <el-collapse style="margin-top: 12px">
        <el-collapse-item title="查看 schema 原始响应（用于核对前后端契约）" name="raw">
          <JsonPreview :value="store.currentSchema" :layout="null" />
        </el-collapse-item>
      </el-collapse>
    </div>

    <div v-if="store.error" class="tcm-card">
      <el-alert type="error" :closable="false" show-icon :title="store.error" />
    </div>
  </div>
</template>

<style scoped>
.stats {
  margin-bottom: 4px;
}

.stat {
  margin-bottom: 12px;
}

.stat__label {
  color: var(--tcm-muted);
  font-size: 12.5px;
}

.stat__value {
  font-size: 22px;
  font-weight: 600;
  margin-top: 2px;
}

.link {
  color: var(--tcm-accent);
  cursor: pointer;
  text-decoration: underline dotted;
}
</style>
