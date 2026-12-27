import { lazy, Suspense, useState } from 'react'
import type { TaskAttachment } from './workspace'
import './task-editor.css'

const RichEditor = lazy(() => import('./TaskRichEditor'))

export function useTaskDraft(text = '', files: TaskAttachment[] = []) {
  const [draft, setDraft] = useState({ text, files })
  const [uploading, setUploading] = useState(false)
  return { ...draft, setDraft, uploading, setUploading }
}

export type EditorProps = {
  draft: ReturnType<typeof useTaskDraft>
  label: string
  placeholder: string
  disabled?: boolean
  autoFocus?: boolean
}

export function TaskComposer(props: EditorProps) {
  return <Suspense fallback={<div className="task-composer p-4 text-sm" role="status">正在加载编辑器…</div>}>
    <RichEditor {...props} />
  </Suspense>
}

export function RemovalNotice({ original = [], draft, removedSingle = false }: {
  original?: TaskAttachment[]
  draft: ReturnType<typeof useTaskDraft>
  removedSingle?: boolean
}) {
  const removed = original.some(file => !draft.files.some(current => current.id === file.id))
  if (!removed && !removedSingle) return null
  return <p className="mt-2 text-sm text-slate-500">保存后，移除的文件会在「文件管理」的回收站保留 7 天。</p>
}
