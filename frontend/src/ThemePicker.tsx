import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Check, Monitor, Moon, Sun } from 'lucide-react'
import { resolveTheme, type Theme } from './theme'

const choices = [
  { value: 'light', label: '浅色', Icon: Sun },
  { value: 'dark', label: '深色', Icon: Moon },
  { value: 'system', label: '跟随系统', Icon: Monitor },
] as const

const media = window.matchMedia('(prefers-color-scheme: dark)')

function initialTheme(): Theme {
  const saved = document.documentElement.style.colorScheme
  return saved === 'light' || saved === 'dark' ? saved : 'system'
}

export function ThemePicker() {
  const [theme, setTheme] = useState<Theme>(initialTheme)
  const [open, setOpen] = useState(false)
  const container = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const current = choices.find((choice) => choice.value === theme)!

  useLayoutEffect(() => {
    const root = document.documentElement
    function apply() {
      root.style.colorScheme = theme === 'system' ? '' : theme
      root.dataset.theme = resolveTheme(theme, media.matches)
    }
    apply()
    media.addEventListener('change', apply)
    return () => media.removeEventListener('change', apply)
  }, [theme])

  useEffect(() => {
    if (!open) return
    function dismiss(event: PointerEvent) {
      if (!container.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', dismiss)
    return () => document.removeEventListener('pointerdown', dismiss)
  }, [open])

  function choose(value: Theme) {
    setTheme(value)
    setOpen(false)
    trigger.current?.focus()
    try {
      localStorage.setItem('dt46.theme', value)
    } catch {
      // The selected appearance still works in a storage-restricted webview.
    }
  }

  return (
    <div
      className="theme-picker"
      ref={container}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false)
      }}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          setOpen(false)
          trigger.current?.focus()
        }
      }}
    >
      <button
        ref={trigger}
        className="icon-action"
        aria-label="切换外观"
        title={'外观 · ' + current.label}
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <current.Icon size={19} />
      </button>
      {open && (
        <div className="theme-options" role="group" aria-label="外观">
          {choices.map(({ value, label, Icon }) => (
            <button key={value} aria-pressed={theme === value} onClick={() => choose(value)}>
              <Icon size={17} />
              {label}
              {theme === value && <Check className="ml-auto" size={16} />}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
