import { createRouter, createWebHashHistory } from 'vue-router'
import { session } from './api.js'

const routes = [
  { path: '/login', component: () => import('./views/Login.vue'), meta: { bare: true } },
  { path: '/', component: () => import('./views/Home.vue'), meta: { tab: 'home', depth: 0 } },
  { path: '/new', component: () => import('./views/NewSim.vue'), meta: { tab: 'new', depth: 0 } },
  { path: '/settings', component: () => import('./views/Settings.vue'), meta: { tab: 'settings', depth: 0 } },
  { path: '/settings/models', component: () => import('./views/Models.vue'), meta: { depth: 1, bare: true } },
  { path: '/settings/zep', component: () => import('./views/Zep.vue'), meta: { depth: 1, bare: true } },
  { path: '/settings/backups', component: () => import('./views/Backups.vue'), meta: { depth: 1, bare: true } },
  { path: '/p/:projectId', component: () => import('./views/Detail.vue'), meta: { tab: 'home', depth: 1 } },
  { path: '/p/:projectId/feed/:simulationId', component: () => import('./views/Feed.vue'), meta: { depth: 2, bare: true } },
  { path: '/report/:reportId', component: () => import('./views/Report.vue'), meta: { depth: 2, bare: true } },
  { path: '/chat/:reportId', component: () => import('./views/Chat.vue'), meta: { depth: 3, bare: true } },
  { path: '/:rest(.*)*', redirect: '/' }
]

export const router = createRouter({ history: createWebHashHistory(), routes })

router.beforeEach(to => {
  if (!session.token && to.path !== '/login') return '/login'
  if (session.token && to.path === '/login') return '/'
})
