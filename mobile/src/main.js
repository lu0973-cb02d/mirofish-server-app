import { createApp } from 'vue'
import App from './App.vue'
import { router } from './router.js'
import { loadSession } from './api.js'
import { loadTheme } from './ui.js'
import './theme.css'

Promise.all([loadSession(), loadTheme()]).then(() => {
  createApp(App).use(router).mount('#app')
})
