import { createI18n } from 'vue-i18n'
import languages from '../../../locales/languages.json'
import serverTexts from './server-en.json'
import { createTranslator, isReadable, translateFields } from './serverText'

const localeFiles = import.meta.glob('../../../locales/!(languages).json', { eager: true })

const messages = {}
const availableLocales = []

for (const path in localeFiles) {
  const key = path.match(/\/([^/]+)\.json$/)[1]
  if (languages[key]) {
    messages[key] = localeFiles[path].default
    availableLocales.push({ key, label: languages[key].label })
  }
}

const savedLocale = localStorage.getItem('locale') || 'zh'

const i18n = createI18n({
  legacy: false,
  locale: savedLocale,
  fallbackLocale: 'zh',
  messages
})

let translate
/** 把服务器返回的提示换成界面的语言。项目里存的提示是中文，或者是当时那种语言 */
export function localize(data) {
  if (i18n.global.locale.value !== 'en') return data
  translate ??= createTranslator({
    ...Object.fromEntries(['api', 'progress', 'report', 'console'].flatMap(section =>
      Object.entries(messages.zh[section]).map(([key, text]) => [text, messages.en[section][key]]))),
    ...serverTexts
  })
  return typeof data === 'string' ? translate(data) : translateFields(data, translate)
}

/** 服务器写给用户看的提示直接显示，程序的原始报错换成 fallback */
export const readable = (text, fallback) => isReadable(text, i18n.global.locale.value) ? text : fallback

export { availableLocales }
export default i18n
