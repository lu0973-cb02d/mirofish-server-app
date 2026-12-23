import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readCache, writeCache, clearCache } from './src/cache.js'

class Storage {
  getItem(key) { return this[key] ?? null }
  setItem(key, value) { this[key] = value }
  removeItem(key) { delete this[key] }
}

test('signing in again keeps what only the phone has, signing out keeps nothing', () => {
  globalThis.localStorage = new Storage()
  localStorage.setItem('theme', 'dark')
  for (const key of ['home', 'draft', 'chat:p1']) writeCache(key, { key })
  clearCache(true)
  assert.deepEqual(['home', 'draft', 'chat:p1'].map(readCache), [null, { key: 'draft' }, { key: 'chat:p1' }])
  clearCache()
  assert.deepEqual(Object.keys(localStorage), ['theme'])
})
