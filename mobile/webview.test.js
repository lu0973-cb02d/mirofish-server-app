import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'

// 不少手机的网页组件从不更新。public/webview.js 放行的最低版本不认识下面这些写法
const NEWER = /\.(at|findLast|findLastIndex|toSorted|toReversed|toSpliced|randomUUID|withResolvers)\(|\bstructuredClone\(|Object\.(hasOwn|groupBy)\(|AbortSignal\.(timeout|any)\(/

test('the pages use nothing that the oldest accepted web view lacks', () => {
  const files = readdirSync('src', { recursive: true }).filter(name => /\.(vue|js|css)$/.test(name))
  assert.ok(files.length > 20)
  for (const name of files) {
    const text = readFileSync(`src/${name}`, 'utf8')
    assert.doesNotMatch(text, NEWER, name)
    // color-mix 前面要先写一个普通颜色
    for (const [, before, property] of text.matchAll(/(.{0,60})\b([a-z-]+):color-mix\(/g)) assert.match(before, new RegExp(`${property}:var\\(--[a-z-]+\\);$`), name)
  }
})
