import { createElement, memo, useEffect, useState, type ReactNode } from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Download, Play, X } from 'lucide-react'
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

async function fetchFile(path: string, token: string | null, signal?: AbortSignal) {
  const response = await api.get<Blob>(path, {
    headers: { Authorization: 'Bearer ' + token }, responseType: 'blob', signal, timeout: 0,
  })
  return response.data
}

export async function downloadLegacyFile(path: string, name: string, token: string | null) {
  const link = document.createElement('a')
  link.href = URL.createObjectURL(await fetchFile(path, token))
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 30000)
}

export function useFileUrl(path: string) {
  const token = useAuth(state => state.token)
  const [url, setUrl] = useState('')
  const file = useQuery({
    queryKey: ['task-file', path],
    queryFn: ({ signal }) => fetchFile(path, token, signal),
    gcTime: 0,
    staleTime: Infinity,
    retry: false,
  })
  useEffect(() => {
    if (!file.data) return
    const src = URL.createObjectURL(file.data)
    setUrl(src)
    return () => URL.revokeObjectURL(src)
  }, [file.data])
  return { url, failed: file.isError }
}

export function TaskImage({ id, alt, path }: { id: string; alt: string; path?: string }) {
  const { url, failed } = useFileUrl(path ?? '/tasks/uploads/' + encodeURIComponent(id))
  const [brokenUrl, setBrokenUrl] = useState<string>()
  if (failed || brokenUrl === url) return <span>图片加载失败</span>
  if (!url) return <span>图片加载中…</span>
  return <Dialog.Root>
    <Dialog.Trigger type="button" className="task-thumbnail" aria-label={'放大图片 ' + alt}>
      <img src={url} alt={alt} onError={() => setBrokenUrl(url)} />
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

export async function downloadTaskFile(file: TaskAttachment, token: string | null) {
  const path = '/tasks/uploads/' + encodeURIComponent(file.id)
  await api.get(path + '/access', { headers: { Authorization: 'Bearer ' + token } })
  const anchor = document.createElement('a')
  anchor.href = api.getUri({ url: path + '/media' })
  anchor.download = file.filename
  anchor.click()
}

export function VideoPlayer({ file }: { file: TaskAttachment }) {
  const token = useAuth(state => state.token)
  const [mode, setMode] = useState<'original' | 'convert' | 'failed'>('original')
  const video = useQuery({
    queryKey: ['task-video', file.id, mode],
    queryFn: async ({ signal }) => {
      const path = '/tasks/uploads/' + encodeURIComponent(file.id)
      const response = await api.get(path + '/access', {
        headers: { Authorization: 'Bearer ' + token }, signal,
        params: { play: true, convert: mode === 'convert' },
      })
      if (response.status === 202) return null
      return api.getUri({ url: path + '/media', params: { play: true, mode } })
    },
    refetchInterval: query => query.state.data === null && !query.state.error ? 2500 : false,
    enabled: mode !== 'failed', gcTime: 0, staleTime: Infinity, retry: false,
  })
  if (video.isError || mode === 'failed') return <p role="alert">视频无法播放，请关闭后重试或下载查看。</p>
  if (video.isPending) return <p role="status">视频加载中…</p>
  if (!video.data) return <p role="status">正在转换为浏览器兼容格式，完成后自动播放。可关闭窗口，稍后再看。</p>
  return <video className="max-h-[80dvh] w-full bg-black" controls playsInline autoPlay
    src={video.data} onError={event => {
      const code = event.currentTarget.error?.code
      setMode(mode === 'original' && (code === 3 || code === 4) ? 'convert' : 'failed')
    }} />
}

function TaskVideo({ file }: { file: TaskAttachment }) {
  return <Dialog.Root>
    <Dialog.Trigger type="button" className="flex items-center gap-1 text-brand" aria-label={'播放 ' + file.filename}>
      <Play size={16} />播放
    </Dialog.Trigger>
    <Dialog.Portal>
      <Dialog.Overlay className="fixed inset-0 z-[60] bg-black/80" />
      <Dialog.Content aria-describedby={undefined} className="task-lightbox text-white">
        <div className="flex items-center justify-between gap-3 py-2">
          <Dialog.Title className="truncate">{file.filename}</Dialog.Title>
          <Dialog.Close aria-label="关闭视频" className="p-2"><X size={20} /></Dialog.Close>
        </div>
        <VideoPlayer file={file} />
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>
}

export function FileListView({ files, remove }: { files: TaskAttachment[]; remove?: (id: string) => void }) {
  const token = useAuth(state => state.token)
  const download = useMutation({
    mutationFn: (file: TaskAttachment) => downloadTaskFile(file, token),
  })
  return <>
    {files.map(file => <div key={file.id} className="task-file">
      {isPicture(file.filename) && <TaskImage id={file.id} alt={file.filename} />}
      <button type="button" className="flex min-w-0 flex-1 items-center gap-2 text-brand" disabled={download.isPending}
        onClick={() => download.mutate(file)}>
        <Download size={15} className="shrink-0" /><span className="truncate">{file.filename}</span>
      </button>
      {/\.(mp4|m4v|webm|mov|ogv)$/i.test(file.filename) && <TaskVideo file={file} />}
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
