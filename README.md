# 中医药知识库 · 数据管理与对比平台

面向中医知识结构（**方剂 / 中药 / 证候 / 脉诊 / 舌诊**）的数据管理平台，提供多条件组合查询、
条目增改（含改键 / 跨分类移动）、两两与批量对比、索引维护与备份恢复能力。

- **后端**：Python 3.11+ · FastAPI · Pydantic v2 · SQLite FTS5（trigram）· structlog
- **前端**：Vue 3 · TypeScript · Element Plus · Vite · Vitest
- **数据**：直接以 JSON 文件为唯一事实来源（single source of truth），写回时保留原有排版风格与字段顺序

## 目录结构

```
tcm/
├─ backend/                 FastAPI 服务
│  ├─ app/
│  │  ├─ api/               接口层（routers / schemas / 错误码映射）
│  │  ├─ services/          应用层（用例编排：校验 → 变更 → 落盘 → 索引）
│  │  ├─ domain/            领域层（数据集元信息、校验、条件树求值、相似度）
│  │  └─ infra/             基础设施（JSON 读写、备份、文件锁、SQLite 索引）
│  ├─ tests/                435 个 pytest 用例
│  ├─ pyproject.toml
│  └─ ruff.toml
├─ frontend/                Vue 3 单页应用
│  ├─ src/
│  │  ├─ api/               HTTP 封装（24 个端点）
│  │  ├─ components/        表单、条件树、差异表、JSON 预览
│  │  ├─ composables/       防抖查询、分页、对比任务轮询
│  │  ├─ stores/            Pinia：dataset / editor
│  │  ├─ types/             后端 DTO 的类型镜像
│  │  ├─ utils/             condition / format / highlight / shape
│  │  └─ views/             总览 / 查询 / 新增修改 / 对比 / 维护
│  ├─ tests/                Vitest，86 项
│  └─ vite.config.ts
├─ data/                    知识库数据（JSON 为唯一事实来源）
├─ docs/                    需求说明文档、架构设计文档、代码审查建议
└─ tcm_docs/                原始语料（数据血缘来源）
```

## 快速开始

### 后端

```bash
cd backend
pip install -e ".[dev,fuzzy]"
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

接口文档：<http://127.0.0.1:8000/docs>

> **首次运行需建索引**（索引不入库，见下文「数据与索引」）。启动后执行一次：
>
> ```bash
> curl -X POST "http://127.0.0.1:8000/api/maintenance/reindex?force=true"
> ```
>
> 也可以在前端「维护」页点「整库重建」。索引缺失时查询会退化为线性扫描，
> 结果正确但明显变慢。

### 前端

```bash
cd frontend
npm install
npm run dev
```

打开 <http://localhost:5173>。

> **代理端口**：`vite.config.ts` 的 `/api` 代理目标由环境变量 `TCM_BACKEND` 决定，缺省
> `http://127.0.0.1:8000`。后端换端口时必须显式指定，否则页面所有请求都会因代理目标
> 无监听而返回 500：
>
> ```powershell
> $env:TCM_BACKEND = "http://127.0.0.1:8021"; npm run dev
> ```

## 数据与索引

`data/` 下的 JSON 文件是唯一事实来源。索引（`data/.index/`）是从源 JSON 派生的产物，
可随时重建，因此**不纳入版本控制**：

```bash
curl -X POST "http://127.0.0.1:8000/api/maintenance/reindex?force=true"
```

`data/.backups/` 与 `data/*.lock` 同为运行期产物，定期被覆盖，同样不入库。

| 数据集 | 文件 | 条目数 |
| --- | --- | --- |
| `formula` | `data/formula.json` | 24,968 |
| `pattern` | `data/tcm_pattern.json` | 1,953 |
| `medicine` | `data/medicine.json` | 397 |
| `tongue` | `data/tongue_diagnosis.json` | 117 |
| `pulse` | `data/pulse_diagnosis.json` | 108 |

## 测试与质量门禁

```bash
# 后端
cd backend
ruff check .
pytest

# 前端
cd frontend
npm run lint
npm run typecheck
npm run test
npm run build
```

## 文档

| 文档 | 内容 |
| --- | --- |
| [需求说明文档](docs/需求说明文档.md) | 功能需求（FR-1 增 / FR-2 改 / FR-3 查 / FR-4 对比）、非功能指标、模块 × 功能划分 |
| [架构设计文档](docs/架构设计文档.md) | 前后端分层、技术选型、接口契约、数据流、落地状态与实现约束 |
| [前后端代码审查与优化建议](docs/前后端代码审查与优化建议.md) | 已发现的缺陷与改进项 |

## 行尾符约定

仓库统一按 **LF** 存储与检出（见 `.gitattributes`）。这一点对数据文件尤其重要：
后端按文件内容计算 `source_hash` 判定索引是否过期，若被 Windows 的 `core.autocrlf`
改写成 CRLF，索引会始终被判为「过期」。

## 索引不会自动构建

`app/main.py` 没有 `lifespan` / `on_event` 钩子。全新 clone 后（索引不入库）必须手动执行：

```bash
curl -X POST "http://127.0.0.1:8000/api/maintenance/reindex?force=true"
```

否则查询会走线性回退（`ALLOW_LINEAR_FALLBACK`），结果正确但速度明显下降。
