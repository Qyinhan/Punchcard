import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  friendIdentity,
  friendOptionLabel,
  normalizeFriendList,
  parseFriendTargets,
  restoreFriendTargets,
  retainFriendTargets,
  selectableFriends,
} from '../src/utils/friends.ts'

const firstId = '0:1:90071992547409912345:90071992547409912348'
const secondId = '0:1:90071992547409912346:90071992547409912348'
const first = { id: firstId, name: '小明', handle: 'friend_1' }
const second = { id: secondId, name: '小明' }

test('legacy nickname providers keep their original contract', () => {
  const list = normalizeFriendList(['甲', '甲', '乙', '', null])
  assert.deepEqual(list, {
    kind: 'legacy',
    options: [{ id: '甲', name: '甲' }, { id: '乙', name: '乙' }],
  })
  assert.equal(friendOptionLabel(list.options[0], list.kind), '甲')
  assert.deepEqual(restoreFriendTargets(list, '甲,\n乙,甲', false, undefined), {
    selected: ['甲', '乙'], legacy: false, missing: false,
  })
  assert.deepEqual(selectableFriends(list, true), [])
})

test('stable options are deduplicated by exact ID, not same nickname', () => {
  const list = normalizeFriendList([
    first, second, { ...first, name: '重复 ID' },
    { id: 9007199254740992, name: '错误数字 ID' },
    { id: 'bad' }, '旧昵称',
  ])
  assert.deepEqual(list, { kind: 'id', options: [first, second] })
  assert.equal(friendOptionLabel(first, list.kind), '小明 · @friend_1')
  assert.equal(friendIdentity(second), 'ID ' + secondId)
  assert.notEqual(friendIdentity({ ...first, handle: undefined }), friendIdentity(second))
  assert.deepEqual(parseFriendTargets([firstId, secondId, firstId, 9007199254740992]), [firstId, secondId])
})

test('legacy targets never restore as IDs without explicit saved ID marker', () => {
  const legacy = normalizeFriendList(['小明', firstId])
  const modern = normalizeFriendList([first, second])
  for (const list of [legacy, modern]) {
    // Even a historical nickname identical to a new ID must not be auto-selected.
    for (const marker of [undefined, 'legacy']) {
      assert.deepEqual(restoreFriendTargets(list, [firstId, '小明'], true, marker), {
        selected: [], legacy: true, missing: false,
      })
    }
  }
  assert.deepEqual(restoreFriendTargets(modern, [firstId, secondId, '已删除 ID'], true, 'id'), {
    selected: [firstId, secondId], legacy: false, missing: true,
  })
})

test('resynchronization preserves existing IDs through nickname changes and excludes removed or added contacts', () => {
  const before = normalizeFriendList([first, second])
  const after = normalizeFriendList([
    { ...first, name: '已改昵称' },
    { id: 'new', name: second.name },
  ])
  assert.deepEqual(retainFriendTargets(before, after, [firstId, secondId], true), [firstId])
  assert.deepEqual(retainFriendTargets(before, after, [], true), [])
  assert.deepEqual(retainFriendTargets(normalizeFriendList([firstId]), after, [firstId], false), [])
  assert.deepEqual(retainFriendTargets(before, normalizeFriendList([]), [firstId], true), [])
})
