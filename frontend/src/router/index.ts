import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'

/**
 * 路由表（架构设计文档 §4.1「路由层」）。
 *
 * 约定：路由不写业务逻辑，只做「模块 + 页面」的地址映射；查询条件、分页等
 * 业务状态放在 `query` store，路由只承载 `target` 以便分享链接。
 */
const routes: RouteRecordRaw[] = [
  { path: '/', redirect: '/overview' },
  {
    path: '/overview',
    name: 'overview',
    component: () => import('@/views/OverviewView.vue'),
    meta: { title: '数据总览' },
  },
  {
    path: '/query',
    name: 'query',
    component: () => import('@/views/QueryView.vue'),
    meta: { title: '多条件查询' },
  },
  {
    path: '/editor',
    name: 'editor',
    component: () => import('@/views/RecordEditorView.vue'),
    meta: { title: '新增 / 修改' },
  },
  {
    path: '/compare',
    name: 'compare',
    component: () => import('@/views/CompareView.vue'),
    meta: { title: '对比' },
  },
  {
    path: '/maintenance',
    name: 'maintenance',
    component: () => import('@/views/MaintenanceView.vue'),
    meta: { title: '维护' },
  },
  { path: '/:pathMatch(.*)*', redirect: '/overview' },
]

export const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.afterEach((to) => {
  const title = (to.meta.title as string | undefined) ?? ''
  document.title = title ? `${title} · 中医知识库` : '中医知识库 · 数据管理台'
})

export default router
