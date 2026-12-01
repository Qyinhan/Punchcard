import type { FriendOption } from '../types'

export interface FriendList {
  kind: 'legacy' | 'id' | 'empty'
  options: FriendOption[]
}

/** Normalize both API formats without converting identifiers or deduplicating by nickname. */
export function normalizeFriendList(value: unknown): FriendList {
  if (!Array.isArray(value) || !value.length) return { kind: 'empty', options: [] }
  const kind = value.some((item) => typeof item === 'object' && item !== null) ? 'id' : 'legacy'
  const options = new Map<string, FriendOption>()
  for (const item of value) {
    let option: FriendOption
    if (kind === 'legacy' && typeof item === 'string' && item.trim()) {
      option = { id: item, name: item }
    } else if (kind === 'id' && item && typeof item === 'object' &&
               typeof item.id === 'string' && item.id.trim() &&
               typeof item.name === 'string' && item.name.trim()) {
      option = { id: item.id, name: item.name }
      if (typeof item.avatar === 'string' && item.avatar) option.avatar = item.avatar
      if (typeof item.handle === 'string' && item.handle.trim()) option.handle = item.handle
    } else {
      continue
    }
    if (!options.has(option.id)) options.set(option.id, option)
  }
  return { kind, options: [...options.values()] }
}

export function selectableFriends(list: FriendList, requiresIds: boolean): FriendOption[] {
  return requiresIds && list.kind !== 'id' ? [] : list.options
}

export function parseFriendTargets(value: unknown): string[] {
  const parts = typeof value === 'string' ? value.split(/[,\n]/).map((part) => part.trim()) : value
  if (!Array.isArray(parts)) return []
  return [...new Set(parts.filter((part): part is string => typeof part === 'string' && !!part.trim()))]
}

function matchOptions(targets: string[], options: FriendOption[]): string[] {
  const ids = new Set(options.map(({ id }) => id))
  return targets.filter((target) => ids.has(target))
}

/** IDs are restored only after an explicit ID save, never from historical nickname values. */
export function restoreFriendTargets(
  list: FriendList,
  rawTargets: unknown,
  requiresIds: boolean,
  targetsKind: unknown,
): { selected: string[]; legacy: boolean; missing: boolean } {
  const targets = parseFriendTargets(rawTargets)
  const expectsIds = requiresIds || list.kind === 'id'
  const legacy = expectsIds && targets.length > 0 && targetsKind !== 'id'
  const incompatible = targetsKind === 'id' && list.kind !== 'id'
  const selected = legacy || incompatible ? [] : matchOptions(targets, selectableFriends(list, requiresIds))
  return { selected, legacy, missing: !legacy && selected.length !== targets.length }
}

/** Resync by exact ID (or the old nickname contract), never across identity formats. */
export function retainFriendTargets(
  previous: FriendList,
  next: FriendList,
  selected: string[],
  requiresIds: boolean,
): string[] {
  return previous.kind === next.kind ? matchOptions(selected, selectableFriends(next, requiresIds)) : []
}

export function friendIdentity(option: FriendOption): string {
  const handle = option.handle?.trim().replace(/^@+/, '')
  return handle ? '@' + handle : 'ID ' + option.id
}

export function friendOptionLabel(option: FriendOption, kind: FriendList['kind']): string {
  return kind === 'id' ? `${option.name} · ${friendIdentity(option)}` : option.name
}
