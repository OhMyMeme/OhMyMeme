import { createApp } from 'vue'
import App from './App.vue'
import './style.css'

declare global {
  interface Window {
    focusSearch: () => void
    refreshMemes: () => void
    refreshTags: () => void
    refreshCollections: () => void
  }
}

// 主图库显式打开时聚焦搜索框。
window.focusSearch = () => {
  const el = document.getElementById('search')
  if (el) el.focus()
}

const app = createApp(App)
app.mount('#app-mount')
