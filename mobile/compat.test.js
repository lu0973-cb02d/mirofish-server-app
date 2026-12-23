import { test } from 'node:test'
import assert from 'node:assert/strict'
import { versionNotice } from './src/compat.js'

test('version notices', () => {
  assert.equal(versionNotice(null, '2.1.0'), null)
  assert.equal(versionNotice({ version: '2.1.0', api_level: 2, min_app_api: 1 }, '2.1.0'), null)
  assert.match(versionNotice({ version: '1.1.0' }, '2.1.0').text, /服务端版本较旧/)
  assert.match(versionNotice({ version: '3.0', api_level: 3, min_app_api: 3 }, '2.1.0').text, /更新 App/)
  assert.notEqual(versionNotice({ version: '1.1.0' }, '2.1.0').key, versionNotice({ version: '1.2.0' }, '2.1.0').key)
})
