import test from 'node:test'
import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import { babelParse, parse } from 'vue/compiler-sfc'
import { createI18n } from 'vue-i18n'

const root = new URL('../src/', import.meta.url)
const locale = name => JSON.parse(readFileSync(new URL(`../../locales/${name}.json`, import.meta.url), 'utf8'))
const zh = locale('zh'), en = locale('en')

// Chinese characters and the punctuation that goes with them.
const CHINESE = /[\u3000-\u303f\u3400-\u9fff\uff01-\uff60]/
const COMPARED = new Set(['includes', 'startsWith', 'endsWith', 'indexOf', 'lastIndexOf', 'split', 'match', 'replace', 'replaceAll', 'test'])

const flat = (node, path = '') => Object.entries(node).flatMap(([key, value]) =>
  value && typeof value === 'object' ? flat(value, `${path}${key}.`) : [[path + key, value]])
const at = (messages, key) => key.split('.').reduce((node, part) => node?.[part], messages)
const placeholders = text => [...new Set([...String(text).matchAll(/\{([A-Za-z_]\w*)\}/g)].map(match => match[1]))].sort()

/** Text that is only compared with what the server or the model wrote is never shown, nor is the console. */
function shown(node, parent, grand) {
  if (!parent) return true
  if (parent.type === 'BinaryExpression') return !/^[!=]==?$/.test(parent.operator)
  if (parent.type === 'SwitchCase') return parent.test !== node
  if (parent.type === 'ObjectProperty' || parent.type === 'ObjectMethod') return parent.key !== node
  if (parent.type === 'MemberExpression') return !COMPARED.has(parent.property.name)
  // A list of phrases to look for, as in ['a', 'b'].includes(text)
  if (parent.type === 'ArrayExpression') return shown(parent, grand)
  if (parent.type === 'CallExpression' && parent.callee.type === 'MemberExpression')
    return !COMPARED.has(parent.callee.property.name) && parent.callee.object.name !== 'console'
  return true
}

function readScript(code, line, file, out) {
  const visit = (node, parent, grand) => {
    if (!node || typeof node.type !== 'string') return
    const row = line + (node.loc?.start.line ?? 1) - 1
    const text = node.type === 'StringLiteral' ? node.value
      : node.type === 'TemplateLiteral' ? node.quasis.map(part => part.value.cooked).join('{}') : ''
    if (CHINESE.test(text) && shown(node, parent, grand)) out.text.push({ file, row, text: text.trim() })
    if (node.type === 'CallExpression' && /^\$?t$/.test(node.callee.property?.name ?? node.callee.name ?? '')
      && node.arguments[0]?.type === 'StringLiteral')
      out.keys.push({ file, row, key: node.arguments[0].value, values: node.arguments[1] })
    for (const [name, child] of Object.entries(node)) {
      if (name === 'loc' || !child || typeof child !== 'object') continue
      for (const item of Array.isArray(child) ? child : [child]) visit(item, node, parent)
    }
  }
  visit(babelParse(code, { sourceType: 'module' }).program)
}

function readExpression(code, line, file, out) {
  for (const source of [`(${code}\n)`, code]) {
    const found = { text: [], keys: [] }
    try { readScript(source, line, file, found) } catch { continue }
    out.text.push(...found.text)
    out.keys.push(...found.keys)
    return
  }
  if (CHINESE.test(code)) out.text.push({ file, row: line, text: code })
}

function readTemplate(node, file, out) {
  const line = node.loc?.start.line
  if (node.type === 2 && CHINESE.test(node.content)) out.text.push({ file, row: line, text: node.content.trim() })
  if (node.type === 5) readExpression(node.content.content, line, file, out)
  for (const prop of node.props ?? []) {
    if (prop.type === 6 && CHINESE.test(prop.value?.content ?? '')) out.text.push({ file, row: prop.loc.start.line, text: prop.value.content })
    if (prop.type === 7 && prop.exp) readExpression(prop.exp.content, prop.loc.start.line, file, out)
  }
  for (const child of node.children ?? []) readTemplate(child, file, out)
}

function read() {
  const out = { text: [], keys: [] }
  for (const file of readdirSync(root, { recursive: true }).map(name => name.replaceAll('\\', '/')).sort()) {
    if (!/\.(vue|js)$/.test(file)) continue
    const source = readFileSync(new URL(file, root), 'utf8')
    if (file.endsWith('.js')) { readScript(source, 1, file, out); continue }
    const { descriptor } = parse(source, { filename: file })
    readTemplate(descriptor.template.ast, file, out)
    for (const script of [descriptor.script, descriptor.scriptSetup]) if (script) readScript(script.content, script.loc.start.line, file, out)
  }
  return out
}
const source = read()

test('everything the pages show comes from the language files', () => {
  const left = source.text.map(({ file, row, text }) => `${file}:${row}  ${text.slice(0, 60)}`)
  assert.equal(left.length, 0, `${left.length} texts are written into the pages:\n${left.join('\n')}`)
})

test('every text exists in both languages, with the same blanks', () => {
  assert.deepEqual(flat(en).map(([key]) => key).sort(), flat(zh).map(([key]) => key).sort())
  for (const [key, text] of flat(zh)) assert.deepEqual(placeholders(at(en, key)), placeholders(text), key)
  assert.deepEqual(flat(en).filter(([, text]) => CHINESE.test(text)), [])
})

test('the pages only use texts that exist, and fill in their blanks', () => {
  for (const { file, row, key, values } of source.keys) {
    const text = at(zh, key)
    assert.notEqual(text, undefined, `${file}:${row}  ${key}`)
    if (values && values.type !== 'ObjectExpression') continue
    const given = (values?.properties ?? []).map(item => item.key?.name ?? item.key?.value)
    if ((values?.properties ?? []).some(item => item.type === 'SpreadElement')) continue
    for (const name of typeof text === 'string' ? placeholders(text) : [])
      assert.ok(given.includes(name), `${file}:${row}  ${key} needs ${name}`)
  }
})

test('no text is changed by the message syntax', () => {
  // "|" and "@" mean something to vue-i18n and have to be written as {'|'} and {'@'}.
  for (const [name, messages] of Object.entries({ zh, en })) {
    const { t } = createI18n({ legacy: false, locale: name, messages: { [name]: messages } }).global
    for (const [key, text] of flat(messages)) {
      const values = Object.fromEntries(placeholders(text).map(blank => [blank, `<${blank}>`]))
      const plain = String(text).replace(/\{'([^']*)'\}/g, '$1').replace(/\{(\w+)\}/g, '<$1>')
      assert.equal(t(key, values), plain, `${name} ${key}`)
    }
  }
})
