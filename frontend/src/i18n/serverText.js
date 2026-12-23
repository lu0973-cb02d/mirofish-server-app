// 服务器的提示都是中文，有些还跟着项目存了下来。英文界面收到以后在这里换成英文，认不出的原样显示。
// 对照表由 tests/test_server_text.py 检查：服务器会显示给用户的每一句都要有译文。
const CJK = /[\u3400-\u9fff]/
const GAP = /\{\w+\}/g
const MARKS = { '。': '.', '；': ';', '，': ',', '：': ': ', '（': ' (', '）': ')', '、': ', ', '「': '“', '」': '”' }

const escaped = text => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
const plain = text => text.replace(/[。；，：（）、「」]/g, mark => MARKS[mark])

function pattern(source, target, gaps) {
  const literal = source.split(GAP), words = literal.join('')
  const build = gap => new RegExp('^' + literal.map(escaped).join(`(${gap})`) + '$')
  // “{0} 秒”这样短的模板，空位里只放数字和英文，免得把别的句子认错
  const short = (words.match(/[\u3400-\u9fff]/g) || []).length < 3 && build('[^\\u3400-\\u9fff]*?')
  return { gaps, target, length: words.length, strict: short || build('[^\\u3002]*?'), loose: short || build('[\\s\\S]*?') }
}

export function createTranslator(table) {
  const sentences = new Map(), patterns = []
  for (const [source, target] of Object.entries(table)) {
    const gaps = source.match(GAP)
    if (gaps) patterns.push(pattern(source, target, gaps))
    else sentences.set(source.trim(), target)
  }
  // 字越多的模板越具体，先试
  patterns.sort((a, b) => b.length - a.length)

  // 整段就是对照表里的一条。strict：空位里不能有句号，免得把后面几句也吞进去
  function whole(text, kind) {
    const known = sentences.get(text.trim())
    if (known !== undefined) return known
    for (const item of patterns) {
      const found = text.match(item[kind])
      if (found) return item.target.replace(GAP, gap => translate(found[item.gaps.indexOf(gap) + 1]))
    }
    return null
  }

  // “名字：原因”和“名字（原因）”，名字常常是用户自己起的，也可能是已经翻译好的半句或日志的时间
  function named(text) {
    const colon = text.match(/^([^。\n]{0,200}?)(?:：|: )([\s\S]+)$/)
    const found = colon || text.match(/^([^（）\n]{0,200})（([^（）]+)）$/)
    const reason = found && complete(found[2])
    if (!reason) return null
    const name = whole(found[1], 'strict') ?? found[1]
    return colon ? `${name}: ${reason}` : `${name} (${reason})`
  }

  function one(text, look) {
    const exact = look(text)
    if (exact !== null) return exact
    const mark = MARKS[text.at(-1)], body = mark && look(text.slice(0, -1))
    return body ? body + mark : null
  }

  // 几句话接在一起：从左往右，每次取能认出来的最长一段。partly：认不出的句子原样留下
  function pieces(text, look, partly) {
    const parts = text.match(partly ? /[^。；\n]*[。；\n]|[^。；\n]+$/g : /[^。；，\n]*[。；，\n]|[^。；，\n]+$/g) || []
    if (parts.length > 60) return null
    let result = ''
    for (let from = 0; from < parts.length;) {
      let to = parts.length, found = null
      for (; to > from; to--) {
        const run = parts.slice(from, to).join('')
        found = CJK.test(run) ? one(run.trimEnd(), look) : plain(run)
        if (found === null) continue
        if (run.endsWith('\n') && !found.endsWith('\n')) found += '\n'
        break
      }
      if (found === null) {
        if (!partly) return null
        found = parts[from]
        to = from + 1
      }
      result += /[\x21-\x7e”]$/.test(result) && !/^\s/.test(found) ? ' ' + found : found
      from = to
    }
    return result
  }

  // 同一段文字会从各种分法里反复试到。记下结果，不然冒号一多就要试上几百万次，页面会卡住
  const tried = []
  const once = work => {
    const results = new Map()
    tried.push(results)
    return text => {
      if (!results.has(text)) results.set(text, work(text))
      return results.get(text)
    }
  }
  const strict = once(text => whole(text, 'strict'))
  const either = once(text => strict(text) ?? named(text))
  const complete = once(text => !CJK.test(text) ? plain(text)
    : one(text, strict) ?? pieces(text, strict) ?? whole(text, 'loose') ?? one(text, named) ?? pieces(text, either))
  const translate = text => complete(text) ?? pieces(text, either, true) ?? text

  return text => {
    if (typeof text !== 'string' || !CJK.test(text)) return text
    const result = translate(text)
    for (const results of tried) results.clear()
    return result
  }
}

const SHOWN = new Set(['error', 'message', 'notice', 'reason', 'current_stage_name', 'item_description'])
const LINES = new Set(['logs', 'lines'])
// 角色发的内容、模型和工具写的内容，不能动
const CONTENT = new Set(['action_args', 'parameters', 'result', 'response'])

// 只换服务器写给用户看的字段。名字、资料和模型写的内容原样留着，有些还会再存回去
export function translateFields(value, translate, key = '') {
  if (typeof value === 'string') return SHOWN.has(key) || LINES.has(key) ? translate(value) : value
  if (Array.isArray(value)) value.forEach((item, index) => { value[index] = translateFields(item, translate, LINES.has(key) ? key : '') })
  else if (value && typeof value === 'object') {
    for (const name of Object.keys(value)) if (!CONTENT.has(name)) value[name] = translateFields(value[name], translate, name)
  }
  return value
}

// 旧项目里可能存着没整理过的报错。中文界面里，服务器写给用户看的都有中文；英文界面里只能认出程序的原始报错
export const isReadable = (text, locale) => Boolean(text) && (locale === 'en'
  ? !/Traceback|Exception|Error code|Errno|HTTPConnection|status code|[{}<>]/.test(text) : CJK.test(text))
