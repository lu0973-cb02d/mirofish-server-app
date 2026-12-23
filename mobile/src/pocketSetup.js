// 读 MiroFish Pocket 导出的设定，变成新建页要填的几样。手机 App 和桌面版共用。
// 完整版会从背景文字里重新整理角色，所以 Pocket 里的角色和事件写成文字，接在资料后面。
const WORDS = { characters: '角色设定', stance: '立场', relation: '关系', events: '接下来会发生的事' }

const items = value => Array.isArray(value) ? value.filter(x => x && typeof x === 'object') : []
const words = value => typeof value === 'string' ? value.trim() : ''

// Pocket 把资料和问题写在同一格，最后一个问句多半就是想研究的问题。网址里的问号不算，
// 看不准从哪里开始的英文（“U.S. …”这样的缩写）宁可留空，让用户自己写
function lastQuestion(text) {
  const asked = text.replace(/[a-z]+:\/\/[!-~]+/gi, ' ').match(/[^。！？!?\n]*(?:？|\?(?![!-~]))/g)
  const sentence = (asked || []).pop()?.split(/\.\s+/).pop().trim() || ''
  return /^[a-z]/.test(sentence) || sentence.length < 4 ? '' : sentence
}

function character(actor, say) {
  const kind = words(actor.kind), profile = actor.profile || {}
  const facts = [words(actor.goal), words(profile.bio) !== words(actor.goal) && words(profile.bio),
    words(profile.stance) && `${say.stance}: ${words(profile.stance)}`,
    words(actor.target) && `${say.relation}: ${words(actor.relation)} → ${words(actor.target)}`]
  return `- ${words(actor.name)}${kind && ` (${kind})`}: ${facts.filter(Boolean).join(' | ')}`
}

/** 不是 Pocket 的设定时返回 null。旧版 Pocket 导出的文件里没有资料，这时 complete 是 false。 */
export function readPocketSetup(text, say = WORDS) {
  let setup
  try { setup = JSON.parse(text) } catch { return null }
  const name = words(setup?.title), material = words(setup?.material)
  const actors = items(setup?.actors).filter(actor => words(actor.name))
  if (!name || !actors.length) return null
  // 排进日程的事件发生后也会记进 news，带着日程里的编号
  const events = [...items(setup.scheduled), ...items(setup.news).filter(item => item.scheduleId === undefined)]
    .filter(item => words(item.text)).sort((a, b) => a.round - b.round)
  const parts = [material, `${say.characters}\n${actors.map(actor => character(actor, say)).join('\n')}`]
  if (events.length) parts.push(`${say.events}\n${events.map((item, i) => `${i + 1}. ${words(item.text)}`).join('\n')}`)
  return { name, background: parts.filter(Boolean).join('\n\n'), question: lastQuestion(material),
    characters: actors.length, events: events.length, complete: Boolean(material) }
}

/** 从选中的文件里读设定。Pocket 的设定远小于 2 MB。 */
export const readSetupFile = async (file, say) =>
  file.size > 2e6 ? null : readPocketSetup(await new Response(file).text(), say)
