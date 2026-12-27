import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { EditorContent, NodeViewWrapper, ReactNodeViewRenderer, useEditor, type NodeViewProps } from '@tiptap/react'
import StarterKit from '@tiptap/starter-kit'
import Image from '@tiptap/extension-image'
import { Bold, ImagePlus, Italic, Link, List, ListOrdered, Paperclip, Video, X } from 'lucide-react'
import { api, errorMessage, useAuth } from './auth'
import { cleanContent, FileListView, isPicture, TaskImage } from './TaskContent'
import { isRichContent, type TaskAttachment } from './workspace'
import type { EditorProps } from './TaskComposer'

function InlineImage({ node, deleteNode }: NodeViewProps) {
  const src: unknown = node.attrs.src
  if (typeof src !== 'string' || !/^task-upload\/[a-f\d-]{36}$/i.test(src)) return <NodeViewWrapper />
  return <NodeViewWrapper className="inline-picture" contentEditable={false}>
    <TaskImage id={src.slice('task-upload/'.length)} alt={node.attrs.alt || '截图'} />
    <button type="button" aria-label="移除图片" onClick={deleteNode}><X size={15} /></button>
  </NodeViewWrapper>
}

const extensions = [
  StarterKit.configure({
    heading: false, horizontalRule: false,
    link: { openOnClick: false, defaultProtocol: 'https', isAllowedUri: url => /^https?:\/\//i.test(url) },
  }),
  Image.extend({
    addNodeView: () => ReactNodeViewRenderer(InlineImage),
    addInputRules: () => [],
  }),
]

export default function TaskRichEditor({ draft, label, placeholder, disabled = false, autoFocus }: EditorProps) {
  const token = useAuth(state => state.token)
  const client = useQueryClient()
  const imageInput = useRef<HTMLInputElement>(null)
  const videoInput = useRef<HTMLInputElement>(null)
  const fileInput = useRef<HTMLInputElement>(null)
  const [error, setError] = useState('')
  const [progress, setProgress] = useState('')
  const [drag, setDrag] = useState(false)
  const [link, setLink] = useState<string>()
  const attachments = useRef<{ allFiles: Map<string, TaskAttachment>; inline: Set<string> }>(null)
  if (!attachments.current) {
    attachments.current = {
      allFiles: new Map(draft.files.map(file => [file.id, file])),
      inline: new Set(draft.files.filter(file => draft.text.includes('src="task-upload/' + file.id + '"')).map(file => file.id)),
    }
  }
  const { allFiles, inline } = attachments.current
  const uploading = useRef(false)
  const [initial] = useState(() => isRichContent(draft.text)
    ? cleanContent(draft.text, draft.files).innerHTML
    : {
        type: 'doc',
        content: draft.text.split(/\r?\n/).map(line => ({
          type: 'paragraph', content: line ? [{ type: 'text', text: line }] : [],
        })),
      })
  const editor = useEditor({
    extensions,
    content: initial,
    autofocus: autoFocus ? 'end' : false,
    editable: !disabled,
    editorProps: {
      attributes: { role: 'textbox', 'aria-label': label, 'aria-multiline': 'true', 'data-placeholder': placeholder },
      transformPastedHTML: html => cleanContent(html, []).innerHTML,
    },
    onUpdate({ editor }) {
      const text = editor.isEmpty ? '' : editor.getHTML()
      const files = [...allFiles.values()].filter(file =>
        !inline.has(file.id) || text.includes('src="task-upload/' + file.id + '"'))
      draft.setDraft({ text, files })
    },
    shouldRerenderOnTransaction: true,
  })
  useEffect(() => {
    editor?.setEditable(!disabled && !draft.uploading, false)
  }, [editor, disabled, draft.uploading])

  async function upload(files: FileList | null, pictures: boolean) {
    if (!editor || !files?.length || disabled || uploading.current) return
    const items = Array.from(files)
    if (draft.files.length + items.length > 50) return setError('最多添加 50 个文件（含正文图片）。')
    uploading.current = true
    draft.setUploading(true)
    setError('')
    const failures: string[] = []
    let uploaded = false
    for (const [index, file] of items.entries()) {
      if (!file.size || file.size > 200 * 1024 * 1024) {
        failures.push(file.name + ' 需为非空且不超过 200 MB 的文件。')
        continue
      }
      if (pictures && !isPicture(file.name)) {
        failures.push(file.name + ' 请作为附件添加。')
        continue
      }
      try {
        const position = items.length > 1 ? (index + 1) + '/' + items.length + ' ' : ''
        setProgress(position + '上传中 0%')
        const body = new FormData()
        body.append('file', file)
        const { data } = await api.post<TaskAttachment>('/tasks/uploads', body, {
          headers: { Authorization: 'Bearer ' + token }, timeout: 0,
          onUploadProgress({ progress }) {
            const percent = Math.floor((progress ?? 0) * 100)
            setProgress(position + (percent === 100 ? '正在保存…' : '上传中 ' + percent + '%'))
          },
        })
        uploaded = true
        if (editor.isDestroyed) break
        allFiles.set(data.id, data)
        if (pictures) {
          inline.add(data.id)
          editor.commands.setImage({ src: 'task-upload/' + data.id, alt: data.filename })
        } else {
          draft.setDraft(prev => ({ ...prev, files: [...prev.files, data] }))
        }
      } catch (cause) {
        failures.push(file.name + ' ' + errorMessage(cause))
      }
    }
    if (uploaded) {
      void client.invalidateQueries({
        predicate: query => query.queryKey[0] === 'tasks' && query.queryKey[2] === 'files',
      })
    }
    setError(failures.join(' '))
    uploading.current = false
    draft.setUploading(false)
  }

  if (!editor) return null
  const locked = disabled || draft.uploading
  function applyLink() {
    if (!editor || !link) return
    const href = link.trim()
    if (!/^https?:\/\//i.test(href) || !URL.canParse(href)) return setError('请填写以 http:// 或 https:// 开头的链接。')
    if (editor.state.selection.empty && !editor.isActive('link')) {
      editor.chain().focus().insertContent({ type: 'text', text: href, marks: [{ type: 'link', attrs: { href } }] }).run()
    } else {
      editor.chain().focus().extendMarkRange('link').setLink({ href }).run()
    }
    setLink(undefined)
    setError('')
  }

  return <div className="task-composer" data-active={drag || undefined}
    onDragOver={event => {
      if (!event.dataTransfer.types.includes('Files')) return
      event.preventDefault()
      setDrag(!locked)
    }}
    onDragLeave={event => {
      if (!(event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget))) setDrag(false)
    }}
    onDropCapture={event => {
      if (!event.dataTransfer.files.length) return
      event.preventDefault()
      event.stopPropagation()
      setDrag(false)
      void upload(event.dataTransfer.files, false)
    }}
    onPasteCapture={event => {
      const files = event.clipboardData.files
      if (!files.length) return
      event.preventDefault()
      event.stopPropagation()
      void upload(files, Array.from(files).every(file => isPicture(file.name)))
    }}>
    <fieldset disabled={locked} className="rich-tools">
      <button type="button" aria-label="粗体" aria-pressed={editor.isActive('bold')}
        onClick={() => editor.chain().focus().toggleBold().run()}><Bold /></button>
      <button type="button" aria-label="斜体" aria-pressed={editor.isActive('italic')}
        onClick={() => editor.chain().focus().toggleItalic().run()}><Italic /></button>
      <button type="button" aria-label="无序列表" aria-pressed={editor.isActive('bulletList')}
        onClick={() => editor.chain().focus().toggleBulletList().run()}><List /></button>
      <button type="button" aria-label="有序列表" aria-pressed={editor.isActive('orderedList')}
        onClick={() => editor.chain().focus().toggleOrderedList().run()}><ListOrdered /></button>
      <button type="button" aria-label="插入图片" onClick={() => imageInput.current?.click()}><ImagePlus /></button>
      <button type="button" aria-label="添加视频" title="添加视频（支持 MOV）" onClick={() => videoInput.current?.click()}><Video /></button>
      <button type="button" aria-label="插入链接" aria-pressed={editor.isActive('link')}
        onClick={() => setLink(link === undefined ? editor.getAttributes('link').href ?? '' : undefined)}><Link /></button>
      <input type="file" hidden multiple accept="image/jpeg,image/png,image/gif,image/webp,image/bmp,image/avif" ref={imageInput}
        onChange={event => { void upload(event.target.files, true); event.target.value = '' }} />
      <input type="file" hidden multiple accept=".mov,video/quicktime,.mp4,.m4v,.webm,.ogv,video/mp4,video/webm,video/ogg" ref={videoInput}
        onChange={event => { void upload(event.target.files, false); event.target.value = '' }} />
    </fieldset>
    {link !== undefined && <div className="rich-link">
      <input type="url" autoFocus aria-label="链接地址" placeholder="https://" value={link} disabled={locked}
        onChange={event => setLink(event.target.value)}
        onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); applyLink() } }} />
      <button type="button" disabled={locked || !link} onClick={applyLink}>插入</button>
      {editor.isActive('link') && <button type="button" disabled={locked}
        onClick={() => { editor.chain().focus().unsetLink().run(); setLink(undefined) }}>移除</button>}
      <button type="button" onClick={() => setLink(undefined)}>取消</button>
    </div>}
    <EditorContent editor={editor} className="task-rich" />
    <input type="file" hidden multiple ref={fileInput} disabled={locked}
      onChange={event => { void upload(event.target.files, false); event.target.value = '' }} />
    <button type="button" disabled={locked} className="add-task-file" onClick={() => fileInput.current?.click()}>
      <Paperclip size={15} />{draft.uploading ? progress : drag ? '松开添加附件' : '添加附件或拖到这里 · 每个文件 ≤ 200 MB'}
    </button>
    <FileListView files={draft.files.filter(file => !inline.has(file.id))} remove={locked ? undefined : id => {
      allFiles.delete(id)
      draft.setDraft(prev => ({ ...prev, files: prev.files.filter(file => file.id !== id) }))
    }} />
    {error && <p role="alert" className="p-2 text-sm break-all text-red-600">{error}
      <button type="button" className="ml-2 text-brand" onClick={() => setError('')}>关闭</button></p>}
  </div>
}
