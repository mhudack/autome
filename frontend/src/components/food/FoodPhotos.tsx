import { useEffect, useRef, useState, type DragEvent } from 'react'

export function useFoodPhotos(active: boolean, pending: boolean, onChange: () => void) {
  const [files, setFiles] = useState<File[]>([])
  const [depth, setDepth] = useState(0)

  function add(selection: FileList) {
    if (!active || pending) return
    const images = Array.from(selection).filter(file => file.type.startsWith('image/'))
    if (!images.length) return
    setFiles(previous => [...previous, ...images])
    onChange()
  }

  useEffect(() => {
    if (!active || pending) return
    function paste(event: ClipboardEvent) {
      const selection = event.clipboardData?.files
      if (!selection || !Array.from(selection).some(file => file.type.startsWith('image/'))) return
      event.preventDefault()
      add(selection)
    }
    window.addEventListener('paste', paste)
    return () => window.removeEventListener('paste', paste)
  })

  const dropHandlers = {
    onDragEnter(event: DragEvent) {
      if (!active || !Array.from(event.dataTransfer.types).includes('Files')) return
      event.preventDefault()
      setDepth(d => d + 1)
    },
    onDragLeave() {
      setDepth(d => Math.max(0, d - 1))
    },
    onDragOver(event: DragEvent) {
      if (!active || !Array.from(event.dataTransfer.types).includes('Files')) return
      event.preventDefault()
      event.dataTransfer.dropEffect = pending ? 'none' : 'copy'
    },
    onDrop(event: DragEvent) {
      if (!active) return
      event.preventDefault()
      setDepth(0)
      add(event.dataTransfer.files)
    },
  }

  function remove(index: number) {
    setFiles(previous => previous.filter((_, i) => i !== index))
    onChange()
  }

  return {
    files, dropHandlers, isDragging: active && !pending && depth > 0,
    clear: () => {
      setFiles([])
      setDepth(0)
    },
    picker: { files, add, remove, pending },
  }
}

function PhotoPreview({ file, index }: { file: File; index: number }) {
  const ref = useRef<HTMLImageElement>(null)
  useEffect(() => {
    const url = URL.createObjectURL(file)
    if (ref.current) ref.current.src = url
    return () => URL.revokeObjectURL(url)
  }, [file])
  return <img ref={ref} alt={`Food photo ${index + 1}`} className="h-16 w-16 rounded-lg object-cover" />
}

export function FoodPhotos({ files, add, remove, pending }: ReturnType<typeof useFoodPhotos>['picker']) {
  const input = useRef<HTMLInputElement>(null)
  return (
    <div className="space-y-2">
      <input ref={input} type="file" accept="image/*" multiple hidden disabled={pending}
        onChange={event => {
          if (event.target.files) add(event.target.files)
          event.target.value = ''
        }} />
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" disabled={pending} onClick={() => input.current?.click()}
          className="min-h-11 rounded-lg border border-neutral-300 px-3 text-sm disabled:opacity-50 dark:border-neutral-700">
          {files.length ? 'Add more photos' : 'Add photos'}
        </button>
        <span className="text-xs text-neutral-500 dark:text-neutral-400">
          {files.length ? `${files.length} photo${files.length === 1 ? '' : 's'} · one meal` : 'Paste or drop images'}
        </span>
      </div>
      {files.length > 0 && (
        <div className="flex flex-wrap gap-3">
          {files.map((file, index) => (
            <div key={index} className="relative">
              <PhotoPreview file={file} index={index} />
              <button type="button" disabled={pending} aria-label={`Remove photo ${index + 1}`}
                onClick={() => remove(index)} className="absolute -right-2 -top-2 flex h-11 w-11 justify-end p-1">
                <span className="flex h-6 w-6 items-center justify-center rounded-full bg-black text-white">×</span>
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
