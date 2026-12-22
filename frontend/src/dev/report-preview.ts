import { createApp } from 'vue'
import 'element-plus/theme-chalk/base.css'
import 'element-plus/theme-chalk/el-dialog.css'
import 'element-plus/theme-chalk/el-overlay.css'
import '../styles/tokens.css'
import '../styles/base.css'
import ReportPreview from './ReportPreview.vue'

if (import.meta.env.DEV) {
  let mode: string | null = null
  try { mode = localStorage.getItem('zhimian.theme') } catch { /* preferences may be disabled */ }
  document.documentElement.dataset.themeMode = mode === 'dark' || mode === 'light' ? mode : 'system'
  createApp(ReportPreview).mount('#report-preview')
}