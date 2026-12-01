import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  safeAvatarUrl,
  parseTargetUids,
  experienceProgress,
} from '../src/utils/account-profile.ts'

test('avatar URLs are HTTPS and match the exact official image hosts', () => {
  assert.equal(safeAvatarUrl('https://i0.hdslb.com/bfs/face/one.jpg'), 'https://i0.hdslb.com/bfs/face/one.jpg')
  for (const host of ['douyinpic.com', 'p3.douyinpic.com', 'p11.douyincdn.com', 'p3.byteimg.com']) {
    assert.equal(safeAvatarUrl(`https://${host}/avatar.png`), `https://${host}/avatar.png`)
  }
  for (const value of [
    'http://i0.hdslb.com/a',
    'https://i9.hdslb.com/a',
    'https://i0.hdslb.com.evil.example/a',
    'https://evil.example/i0.hdslb.com/a',
    'https://name:pass@i0.hdslb.com/a',
    'https://i0.hdslb.com:444/a',
    'https://i1.hdslb.com/a?token=example',
    'https://i2.hdslb.com/a#frag',
    'https://p3.douyinpic.com.evil.example/a',
    'https://fakedouyinpic.com/a',
    'https://p3.douyinpic.com/a?token=example',
    'http://p3.douyinpic.com/a',
    'data:image/svg+xml,x',
    '//i0.hdslb.com/a',
  ]) assert.equal(safeAvatarUrl(value), '')
})

test('UID selection preserves exact string precision and deduplicates', () => {
  assert.deepEqual(parseTargetUids('123， 9007199254740993123\n123 invalid'), ['123', '9007199254740993123'])
  assert.deepEqual(parseTargetUids([42, '42', 9007199254740992, null, 0, '0']), ['42'])
})

test('experience progress is measured within the current level and bounded', () => {
  assert.equal(experienceProgress(150, 100, 200), 50)
  assert.equal(experienceProgress(250, 100, 200), 100)
  assert.equal(experienceProgress(50, 100, 200), 0)
  assert.equal(experienceProgress(150, null, 200), null)
  assert.equal(experienceProgress(150, 100, 100), null)
})
