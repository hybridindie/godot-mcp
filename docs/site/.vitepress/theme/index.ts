import DefaultTheme from 'vitepress/theme'
import { h } from 'vue'
import { useData } from 'vitepress'
import './style.css'

// Render the page's frontmatter `updated:` date under the title. The docs
// frontmatter already carries the date; VitePress's built-in lastUpdated reads
// git timestamps, which are unreliable in shallow CI clones.
export default {
  extends: DefaultTheme,
  Layout() {
    const { frontmatter } = useData()
    return h(DefaultTheme.Layout, null, {
      'doc-before': () => {
        const raw = frontmatter.value.updated
        if (!raw) return null
        const date =
          raw instanceof Date ? raw.toISOString().slice(0, 10) : String(raw).slice(0, 10)
        return h('p', { class: 'doc-updated' }, `Updated ${date}`)
      }
    })
  }
}
