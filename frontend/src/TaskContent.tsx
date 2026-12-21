import { createElement, memo, useEffect, useState, type ReactNode } from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Download, X } from 'lucide-react'
import DOMPurify from 'dompurify'
import { api, useAuth } from './auth'
import { isRichContent, type TaskAttachment } from './workspace'

const tags = ['p', 'br', 'b', 'strong', 'i', 'em', 'ul', 'ol', 'li', 'a', 'img', 's', 'u', 'code', 'pre', 'blockquote']

export function cleanContent(html: string, files: TaskAttachment[]) {
  const clean = DOMPurify.sanitize(html, {
    ALLOWED_TAGS: tags, ALLOWED_ATTR: ['href', 'src', 'alt'], ALLOW_DATA_ATTR: false, RETURN_DOM_FRAGMENT: true,
  })
  const container = document.createElement('div')
  if (clean) container.append(clean)
  for (const image of container.querySelectorAll('img')) {
    if (!files.some(file => image.getAttribute('src') === 'task-upload/' + file.id)) image.remove()
  }
  for (const link of container.querySelectorAll('a')) {
    if (!/^https?:\/\//i.test(link.getAttribute('href') ?? '')) link.removeAttribute('href')
  }
  return container
}

export function isPicture(filename: string) {
  return /\.(jpe?g|png|webp|gif|bmp|avif)$/i.test(filename)
}

async function fetchFile(id: string, token: string | null, signal?: AbortSignal) {
  const response = await api.get<Blob>('/tasks/uploads/' + encodeURIComponent(id), {
    headers: { Authorization: 'Bearer ' + token }, responseType: 'blob', signal, timeout: 90000,
  })
  return response.data
}

export function TaskImage({ id, alt }: { id: string; alt: string }) {
  const token = useAuth(state => state.token)
  const [url, setUrl] = useState('')
  const image = useQuery({
    queryKey: ['task-image', id],
    queryFn: ({ signal }) => fetchFile(id, token, signal),
    gcTime: 0,
    staleTime: Infinity,
    retry: false,
  })
  useEffect(() => {
    if (!image.data) return
    const src = URL.createObjectURL(image.data)
    setUrl(src)
    return () => URL.revokeObjectURL(src)
  }, [image.data])
  if (image.isError) return <span>图片加载失败</span>
  if (!url) return <span>图片加载中…</span>
  return <Dialog.Root>
    <Dialog.Trigger type="button" className="task-thumbnail" aria-label={'放大图片 ' + alt}>
      <img src={url} alt={alt} />
    </Dialog.Trigger>
    <Dialog.Portal>
      <Dialog.Overlay className="fixed inset-0 z-[60] bg-black/80" />
      <Dialog.Content aria-describedby={undefined} className="task-lightbox">
        <Dialog.Title className="sr-only">{alt}</Dialog.Title>
        <img src={url} alt={alt} />
        <div className="flex items-center justify-end gap-5 py-2 text-sm text-white">
          <a className="flex min-w-0 items-center gap-2" href={url} download={alt}>
            <Download size={16} /><span className="truncate">{alt}</span>
          </a>
          <Dialog.Close aria-label="关闭图片" className="shrink-0 p-2"><X size={20} /></Dialog.Close>
        </div>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>
}

export function FileListView({ files, remove }: { files: TaskAttachment[]; remove?: (id: string) => void }) {
  const token = useAuth(state => state.token)
  const download = useMutation({
    async mutationFn(file: TaskAttachment) {
      const blob = await fetchFile(file.id, token)
      const anchor = document.createElement('a')
      anchor.href = URL.createObjectURL(blob)
      anchor.download = file.filename
      anchor.click()
      setTimeout(() => URL.revokeObjectURL(anchor.href), 30000)
    },
  })
  return <>
    {files.map(file => <div key={file.id} className="task-file">
      {isPicture(file.filename) && <TaskImage id={file.id} alt={file.filename} />}
      <button type="button" className="flex min-w-0 flex-1 items-center gap-2 text-brand" disabled={download.isPending}
        onClick={() => download.mutate(file)}>
        <Download size={15} className="shrink-0" /><span className="truncate">{file.filename}</span>
      </button>
      {remove && <button type="button" className="p-1" aria-label={'移除附件 ' + file.filename}
        onClick={() => remove(file.id)}><X size={16} /></button>}
    </div>)}
    {download.isError && <p role="alert">下载失败，请重试。</p>}
  </>
}

export const TaskContent = memo(function TaskContent({ text = '', files = [] }: { text?: string; files?: TaskAttachment[] }) {
  const inline = new Set<string>()
  function render(node: Node, key: number): ReactNode {
    if (!(node instanceof HTMLElement)) return node.textContent
    const tag = node.localName
    if (tag === 'br') return <br key={key} />
    if (tag === 'img') {
      const id = node.getAttribute('src')?.slice('task-upload/'.length)
      const file = files.find(item => item.id === id)
      if (!file) return null
      inline.add(file.id)
      return <TaskImage key={key} id={file.id} alt={file.filename} />
    }
    const children = Array.from(node.childNodes, render)
    if (tag === 'a') return <a key={key} href={node.getAttribute('href') ?? undefined}
      target="_blank" rel="noopener noreferrer">{children}</a>
    return tags.includes(tag) ? createElement(tag, { key }, children) : children
  }

  const rich = isRichContent(text)
  return <>
    {text && <div className="task-rich my-2">
      {rich ? Array.from(cleanContent(text, files).childNodes, render) : <p className="whitespace-pre-wrap">{text}</p>}
    </div>}
    <FileListView files={files.filter(file => !inline.has(file.id))} />
  </>
})
