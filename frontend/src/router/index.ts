import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import RulePackageView from '@/views/RulePackageView.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/rule-packages', name: 'rule-packages', component: RulePackageView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
