import { test } from 'node:test'
import assert from 'node:assert/strict'
import { endpoint } from './src/pair.js'
test('pair only with an HTTPS origin', () => {
  assert.equal(endpoint('https://demo.example:8443/'), 'https://demo.example:8443')
  for (const value of ['http://demo.example', 'https://user@test.example', 'https://demo.example/a', 'https://demo.example?q=x', 'file:///tmp']) {
    assert.throws(() => endpoint(value))
  }
})
