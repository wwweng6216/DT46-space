export type Group = { id: string; name: string; parent: string | null }
export type GroupRow = Group & { ancestors: string[]; depth: number; path: string; hasChildren: boolean }

export function flattenGroups(groups: Group[]) {
  const rows: GroupRow[] = []
  const seen = new Set<string>()
  const ids = new Set(groups.map(g => g.id))
  function visit(group: Group, ancestors: string[], path: string) {
    if (seen.has(group.id)) return
    seen.add(group.id)
    const children = groups.filter(g => g.parent === group.id)
    rows.push({ ...group, ancestors, depth: ancestors.length, path, hasChildren: !!children.length })
    for (const child of children) visit(child, [...ancestors, group.id], path + ' / ' + child.name)
  }
  for (const group of groups) {
    if (!group.parent || !ids.has(group.parent)) visit(group, [], group.name)
  }
  for (const group of groups) if (!seen.has(group.id)) visit(group, [], group.name)
  return rows
}

export function filterRoster<T extends { department_ids?: string[] }>(roster: T[], rows: GroupRow[], id: string) {
  if (id === 'none') return roster.filter(member => !member.department_ids?.length)
  const ids = new Set(rows.filter(row => row.id === id || row.ancestors.includes(id)).map(row => row.id))
  if (!ids.size) return roster
  return roster.filter(member => member.department_ids?.some(key => ids.has(key)))
}

export function taskGroupScope(rows: GroupRow[], name: string) {
  const parents = new Set(rows.filter(row => row.name === name).map(row => row.id))
  return new Set(rows.filter(row => row.name === name || row.ancestors.some(id => parents.has(id))).map(row => row.name))
}
