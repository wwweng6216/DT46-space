export type Theme = 'system' | 'light' | 'dark'

export function resolveTheme(preference: string | null, systemDark: boolean) {
  if (preference === 'light' || preference === 'dark') return preference
  return systemDark ? 'dark' : 'light'
}
