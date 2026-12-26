import { useEffect, useRef, useState, type PointerEvent } from 'react'
import { stages, type Stage } from './workspace'

type Position = { anchor: string; side: 'before' | 'after' }
type Target = { stage: Stage; position?: Position }
type Drag<T> = { card: T; target?: Target }

function targetAt(x: number, y: number, source: string): Target | undefined {
  const lane = document.elementFromPoint(x, y)?.closest<HTMLElement>('[data-lane]')
  const stage = Object.keys(stages).find((key): key is Stage => key === lane?.dataset.lane)
  if (!lane || !stage) return
  let position: Position | undefined
  for (const element of lane.querySelectorAll<HTMLElement>('[data-card]')) {
    const anchor = element.dataset.card
    if (!anchor || anchor === source) continue
    const rect = element.getBoundingClientRect()
    if (y < rect.top + rect.height / 2) return { stage, position: { anchor, side: 'before' } }
    position = { anchor, side: 'after' }
  }
  return { stage, position }
}

export function useBoardDrag<T>(drop: (card: T, target: Target) => void) {
  const [drag, setDrag] = useState<Drag<T>>()
  const ghost = useRef<HTMLDivElement>(null)
  const cancel = useRef<() => void>(undefined)
  const suppressClick = useRef(false)
  useEffect(() => () => cancel.current?.(), [])

  function begin(event: PointerEvent<HTMLElement>, card: T) {
    if (event.button !== 0 || !event.isPrimary || !(event.target instanceof Element)) return
    suppressClick.current = false
    const handle = event.target.closest('.board-grip')
    if (!handle && (event.pointerType !== 'mouse' || !event.target.closest('.board-open'))) return
    const source = event.currentTarget.dataset.card ?? ''
    if (!source) return
    cancel.current?.()
    const { clientX, clientY, pointerId } = event
    let x = clientX
    let y = clientY
    let frame = 0
    let active = false

    function update() {
      frame = 0
      const target = targetAt(x, y, source)
      // 指针移动只改变浮层位置，跨列或插入位置变化时才更新卡片。
      if (ghost.current) {
        const left = Math.max(8, Math.min(x + 12, innerWidth - 228))
        const top = Math.max(8, Math.min(y + 12, innerHeight - 72))
        ghost.current.style.transform = `translate3d(${left}px, ${top}px, 0)`
      }
      setDrag(previous => {
        const last = previous?.target
        if (previous && last?.stage === target?.stage && last?.position?.anchor === target?.position?.anchor &&
            last?.position?.side === target?.position?.side) return previous
        return { card, target }
      })
      const scroll = y < 65 ? -12 : y > innerHeight - 65 ? 12 : 0
      if (scroll) {
        window.scrollBy(0, scroll)
        frame = requestAnimationFrame(update)
      }
    }
    function move(e: globalThis.PointerEvent) {
      if (e.pointerId !== pointerId) return
      x = e.clientX
      y = e.clientY
      if (!active && Math.hypot(x - clientX, y - clientY) < 6) return
      active = true
      suppressClick.current = true
      if (!frame) frame = requestAnimationFrame(update)
    }
    function finish() {
      cancelAnimationFrame(frame)
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', release)
      window.removeEventListener('pointercancel', finish)
      window.removeEventListener('blur', finish)
      window.removeEventListener('keydown', escape)
      cancel.current = undefined
      setDrag(undefined)
    }
    function escape(e: KeyboardEvent) {
      if (e.key === 'Escape') finish()
    }
    function release(e: globalThis.PointerEvent) {
      if (e.pointerId !== pointerId) return
      finish()
      const target = targetAt(e.clientX, e.clientY, source)
      if (active && target) drop(card, target)
    }
    cancel.current = finish
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', release)
    window.addEventListener('pointercancel', finish)
    window.addEventListener('blur', finish)
    window.addEventListener('keydown', escape)
  }

  return { drag, ghost, begin, suppressClick }
}
