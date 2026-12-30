<script setup lang="ts">
/**
 * 维护（架构设计文档 §4.2「MaintenanceView」；需求文档 FR-4.9 与 §8.4）。
 *
 * 四件事：
 * 1. **全库体检** —— `/api/maintenance/validate` 跑五个数据集的字段级校验；
 * 2. **索引重建** —— `/api/maintenance/reindex` 是整库粒度（索引是单一 SQLite 文件，
 *    没有单表重建），`target` 只用于在响应里报告该模块状态；
 * 3. **备份与恢复** —— 列出 `data/.backups` 下的快照并整份恢复；
 * 4. **健康检查** —— 与总览页同源，方便在数据异常时快速定位。
 *
 * 所有写操作都要显式 `dry_run` 复核后再实执行：恢复会整份覆盖数据文件，不可撤销。
 */
import { computed, onMounted, ref } from 'vue'

import JsonPreview from '@/components/JsonPreview.vue'
import { describeError, fetchHealth, listBackups, reindex, restoreBackup, validateAll } from '@/api'
import { useDatasetStore } from '@/stores/dataset'
import type { BackupItem, MaintenanceValidateResponse, ValidationReport } from '@/types/records'
import type { DatasetKey, HealthResponse } from '@/types/dataset'
import { formatBytes, formatMs, formatTime } from '@/utils/format'

const dataset = useDatasetStore()

const health = ref<HealthResponse | null>(null)
const backups = ref<BackupItem[]>([])
const backupDirectory = ref('')
const backupKeep = ref(0)
const reports = ref<ValidationReport[]>([])
const validation = ref<MaintenanceValidateResponse | null>(null)
const reindexResult = ref<Record<string, unknown> | null>(null)

const loading = ref<Record<string, boolean>>({})
const error = ref<string | null>(null)
const notice = ref<string | null>(null)
const restoreId = ref<string | null>(null)

const target = computed<DatasetKey | null>(() => dataset.currentTarget)
const totalErrors = computed(() => validation.value?.total_errors ?? 0)
const totalWarnings = computed(() => validation.value?.total_warnings ?? 0)

function busy(key: string, value: boolean): void {
  loading.value = { ...loading.value, [key]: value }
}

function isBusy(key: string): boolean {
  return Boolean(loading.value[key])
}

async function loadHealth(): Promise<void> {
  busy('health', true)
  try {
    health.value = await fetchHealth()
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    busy('health', false)
  }
}

async function loadBackups(): Promise<void> {
  const key = target.value
  if (!key) return
  busy('backups', true)
  error.value = null
  try {
    const response = await listBackups(key)
    backups.value = response.items
    backupDirectory.value = response.directory
    backupKeep.value = response.keep
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    busy('backups', false)
  }
}

async function runValidate(): Promise<void> {
  busy('validate', true)
  error.value = null
  notice.value = null
  try {
    const response = await validateAll()
    validation.value = response
    reports.value = response.items
    notice.value = `体检完成：${response.datasets} 个数据集，错误 ${response.total_errors}，警告 ${response.total_warnings}，耗时 ${formatMs(response.elapsed_ms)}`
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    busy('validate', false)
  }
}

async function runReindex(force: boolean): Promise<void> {
  busy('reindex', true)
  error.value = null
  notice.value = null
  try {
    const response = await reindex(force, target.value)
    reindexResult.value = response as unknown as Record<string, unknown>
    notice.value = `索引重建完成（force=${force}），耗时 ${formatMs(response.elapsed_ms)}`
    await loadHealth()
    await dataset.loadDatasets(true)
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    busy('reindex', false)
  }
}

/**
 * 恢复必须先干跑：`dry_run=true` 会回报将被覆盖的文件与快照，但不写入磁盘。
 */
async function runRestore(backup: BackupItem): Promise<void> {
  const key = target.value
  if (!key) return
  restoreId.value = backup.id
  busy('restore', true)
  error.value = null
  notice.value = null
  try {
    const preview = await restoreBackup(key, backup.id, { dry_run: true })
    notice.value = `预演：将从快照 ${backup.id}（${formatBytes(backup.bytes)}）恢复整份 ${key} 数据文件。请确认后再点「确认恢复」。`
    reindexResult.value = preview as unknown as Record<string, unknown>
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    busy('restore', false)
  }
}

async function confirmRestore(): Promise<void> {
  const key = target.value
  const id = restoreId.value
  if (!key || !id) return
  busy('restore', true)
  error.value = null
  notice.value = null
  try {
    const response = await restoreBackup(key, id, { dry_run: false })
    notice.value = `已从快照 ${id} 恢复，applied=${String(response.applied)}。数据文件已被整份覆盖，索引需要重建。`
    reindexResult.value = response as unknown as Record<string, unknown>
    await dataset.loadDatasets(true)
    await dataset.ensureSchema(key, true)
    await loadBackups()
    await loadHealth()
  } catch (cause) {
    error.value = describeError(cause)
  } finally {
    restoreId.value = null
    busy('restore', false)
  }
}

const reportRows = computed(() =>
  reports.value.map((report) => ({
    target: report.target,
    label: report.label,
    status: report.status,
    records: Number(report.stats.records ?? 0),
    fields: Number(report.stats.fields ?? 0),
    errors: report.errors.length,
    warnings: report.warnings.length,
    indexState: report.index ? (report.index as { up_to_date?: boolean }).up_to_date : undefined,
    report,
  })),
)

function changeTarget(next: DatasetKey): void {
  dataset.setTarget(next)
  void loadBackups()
}

onMounted(async () => {
  await Promise.all([loadHealth(), loadBackups()])
})
</script>

<template>
  <div class="tcm-page">
    <h1 class="tcm-page__title">维护</h1>
    <p class="tcm-page__hint">
      全库体检、索引重建、备份恢复与健康检查。恢复会整份覆盖数据文件，务必先看预演结果。
    </p>

    <el-alert v-if="error" type="error" :closable="false" show-icon :title="error" style="margin-bottom: 12px" />
    <el-alert v-if="notice" type="info" :closable="false" show-icon :title="notice" style="margin-bottom: 12px" />

    <el-row :gutter="12">
      <el-col :span="12">
        <div class="tcm-card">
          <div class="tcm-card__head">
            <span class="tcm-card__title">健康检查</span>
            <el-button size="small" :loading="isBusy('health')" @click="loadHealth">刷新</el-button>
          </div>
          <el-descriptions v-if="health" :column="1" size="small" border>
            <el-descriptions-item label="状态">
              <el-tag :type="health.healthy ? 'success' : 'danger'" effect="plain" size="small">
                {{ health.status }}
              </el-tag>
              <span class="tcm-muted" style="margin-left: 8px">版本 {{ health.version }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="数据根目录">
              <span class="tcm-mono">{{ health.data_root }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="索引">
              <el-tag size="small" :type="health.index.available ? (health.index.stale ? 'warning' : 'success') : 'danger'" effect="plain">
                {{ health.index.available ? (health.index.stale ? '已过期' : '可用') : '不可用' }}
              </el-tag>
              <span class="tcm-muted" style="margin-left: 8px">分词器 {{ health.index.tokenizer }}</span>
            </el-descriptions-item>
            <el-descriptions-item label="数据集">
              <div class="tcm-tag-row">
                <el-tag
                  v-for="item in health.datasets"
                  :key="item.target"
                  size="small"
                  :type="item.available ? 'success' : 'danger'"
                  effect="plain"
                >
                  {{ item.target }} · {{ item.available ? `${item.records ?? 0} 条` : item.error }}
                </el-tag>
              </div>
            </el-descriptions-item>
          </el-descriptions>
          <div v-else class="tcm-empty">尚未获取</div>
        </div>
      </el-col>

      <el-col :span="12">
        <div class="tcm-card">
          <div class="tcm-card__head">
            <span class="tcm-card__title">索引</span>
            <div class="tcm-toolbar">
              <el-button size="small" :loading="isBusy('reindex')" type="primary" plain @click="runReindex(true)">
                整库重建
              </el-button>
              <el-button size="small" :loading="isBusy('reindex')" @click="runReindex(false)">
                仅在过期时重建
              </el-button>
            </div>
          </div>
          <div class="tcm-muted">
            索引是跨数据集的单一 SQLite 文件，没有单表重建；`target` 只用于在响应里报告该模块的状态。
          </div>
          <el-collapse v-if="reindexResult" style="margin-top: 8px">
            <el-collapse-item title="最近一次索引 / 恢复响应" name="raw">
              <JsonPreview :value="reindexResult" :layout="null" max-height="280px" />
            </el-collapse-item>
          </el-collapse>
        </div>
      </el-col>
    </el-row>

    <div class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">全库体检</span>
        <div class="tcm-toolbar">
          <el-button size="small" type="primary" :loading="isBusy('validate')" @click="runValidate">
            开始体检
          </el-button>
          <span v-if="validation" class="tcm-muted">
            {{ validation.datasets }} 个数据集 · 错误 {{ totalErrors }} · 警告 {{ totalWarnings }} · 耗时
            {{ formatMs(validation.elapsed_ms) }}
          </span>
        </div>
      </div>

      <el-alert
        v-if="validation && totalErrors === 0 && totalWarnings === 0"
        type="success"
        :closable="false"
        show-icon
        title="全部数据集通过字段级校验，没有错误也没有警告"
        style="margin-bottom: 10px"
      />

      <el-table :data="reportRows" size="small" border stripe>
        <el-table-column label="模块" width="150">
          <template #default="{ row }">
            <div>{{ row.label }}</div>
            <div class="tcm-muted tcm-mono">{{ row.target }}</div>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag
              size="small"
              :type="row.status === 'ok' ? 'success' : row.status === 'warning' ? 'warning' : 'danger'"
              effect="plain"
            >
              {{ row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="records" label="条目" width="100" align="right" />
        <el-table-column prop="errors" label="错误" width="80" align="right" />
        <el-table-column prop="warnings" label="警告" width="80" align="right" />
        <el-table-column label="索引" width="100">
          <template #default="{ row }">
            <el-tag v-if="row.indexState === undefined" size="small" type="info" effect="plain">未建</el-tag>
            <el-tag v-else size="small" :type="row.indexState ? 'success' : 'warning'" effect="plain">
              {{ row.indexState ? '新鲜' : '过期' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column type="expand">
          <template #default="{ row }">
            <div class="expand">
              <div v-if="row.report.stats" class="expand__block">
                <div class="tcm-card__title">统计</div>
                <JsonPreview :value="row.report.stats" :layout="null" max-height="160px" />
              </div>
              <div v-if="row.report.errors.length > 0" class="expand__block">
                <div class="tcm-card__title">错误（{{ row.report.errors.length }}）</div>
                <el-table :data="row.report.errors" size="small" border>
                  <el-table-column prop="code" label="错误码" width="170">
                    <template #default="{ row: issue }"><span class="tcm-mono">{{ issue.code }}</span></template>
                  </el-table-column>
                  <el-table-column prop="field" label="字段" width="130">
                    <template #default="{ row: issue }"><span class="tcm-mono">{{ issue.field ?? '—' }}</span></template>
                  </el-table-column>
                  <el-table-column prop="message" label="说明" min-width="240" />
                  <el-table-column prop="hint" label="建议" min-width="200">
                    <template #default="{ row: issue }"><span class="tcm-muted">{{ issue.hint ?? '—' }}</span></template>
                  </el-table-column>
                </el-table>
              </div>
              <div v-if="row.report.warnings.length > 0" class="expand__block">
                <div class="tcm-card__title">警告（{{ row.report.warnings.length }}）</div>
                <el-table :data="row.report.warnings" size="small" border>
                  <el-table-column prop="code" label="警告码" width="170">
                    <template #default="{ row: issue }"><span class="tcm-mono">{{ issue.code }}</span></template>
                  </el-table-column>
                  <el-table-column prop="field" label="字段" width="130">
                    <template #default="{ row: issue }"><span class="tcm-mono">{{ issue.field ?? '—' }}</span></template>
                  </el-table-column>
                  <el-table-column prop="message" label="说明" min-width="240" />
                </el-table>
              </div>
            </div>
          </template>
        </el-table-column>
        <template #empty>
          <div class="tcm-empty">尚未运行体检</div>
        </template>
      </el-table>
    </div>

    <div class="tcm-card">
      <div class="tcm-card__head">
        <span class="tcm-card__title">备份与恢复</span>
        <div class="tcm-toolbar">
          <el-select
            :model-value="target"
            size="small"
            style="width: 170px"
            @update:model-value="(v: unknown) => changeTarget(v as DatasetKey)"
          >
            <el-option v-for="item in dataset.orderedModules" :key="item.target" :label="item.label" :value="item.target" />
          </el-select>
          <el-button size="small" :loading="isBusy('backups')" @click="loadBackups">刷新</el-button>
          <el-tag v-if="backupKeep > 0" size="small" effect="plain">保留最近 {{ backupKeep }} 份</el-tag>
        </div>
      </div>

      <div v-if="backupDirectory" class="tcm-muted tcm-mono" style="margin-bottom: 8px">
        {{ backupDirectory }}
      </div>

      <el-table :data="backups" size="small" border stripe>
        <el-table-column label="快照" min-width="220">
          <template #default="{ row }"><span class="tcm-mono">{{ row.id }}</span></template>
        </el-table-column>
        <el-table-column label="体积" width="110" align="right">
          <template #default="{ row }">{{ formatBytes(row.bytes) }}</template>
        </el-table-column>
        <el-table-column label="创建时间" width="170">
          <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="路径" min-width="260">
          <template #default="{ row }"><span class="tcm-muted tcm-mono">{{ row.path }}</span></template>
        </el-table-column>
        <el-table-column label="操作" width="200">
          <template #default="{ row }">
            <el-button size="small" text :loading="isBusy('restore')" @click="runRestore(row)">预演恢复</el-button>
            <el-button
              v-if="restoreId === row.id"
              size="small"
              text
              type="danger"
              :loading="isBusy('restore')"
              @click="confirmRestore"
            >
              确认恢复
            </el-button>
          </template>
        </el-table-column>
        <template #empty>
          <div class="tcm-empty">该模块暂无备份快照</div>
        </template>
      </el-table>

      <el-alert
        type="warning"
        :closable="false"
        show-icon
        title="恢复是整份文件覆盖，不可撤销；恢复后索引会失效，需重建索引。"
        style="margin-top: 10px"
      />
    </div>
  </div>
</template>

<style scoped>
.expand {
  padding: 8px 12px;
  background: #fbfaf7;
}

.expand__block {
  margin-bottom: 12px;
}
</style>
