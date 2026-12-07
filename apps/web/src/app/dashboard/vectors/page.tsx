'use client'
import { useUser } from '@clerk/nextjs'
import { useState, useRef, useEffect, useCallback } from 'react'
import Spinner from '@/components/Spinner'

type SortKey = 'filename' | 'created_at' | 'area_ha' | 'filesize' | 'status'
type SortDir = 'asc' | 'desc'

const PAGE_SIZE = 15

const SortIcon = ({ dir }: { dir?: SortDir }) => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3 h-3 inline ml-1">
    {dir === 'asc' ? <path fillRule="evenodd" d="M10 17a.75.75 0 0 1-.75-.75V5.612L5.29 9.77a.75.75 0 0 1-1.08-1.04l5.25-5.5a.75.75 0 0 1 1.08 0l5.25 5.5a.75.75 0 1 1-1.08 1.04l-3.96-4.158V16.25A.75.75 0 0 1 10 17Z" clipRule="evenodd"/> :
     dir === 'desc' ? <path fillRule="evenodd" d="M10 3a.75.75 0 0 1 .75.75v10.638l3.96-4.158a.75.75 0 1 1 1.08 1.04l-5.25 5.5a.75.75 0 0 1-1.08 0l-5.25-5.5a.75.75 0 1 1 1.08-1.04l3.96 4.158V3.75A.75.75 0 0 1 10 3Z" clipRule="evenodd"/> :
     <path fillRule="evenodd" d="M2.24 6.8a.75.75 0 0 0 1.06-.04l1.95-2.1v8.59a.75.75 0 0 0 1.5 0V4.66l1.95 2.1a.75.75 0 1 0 1.1-1.02L6.53 2.24a.75.75 0 0 0-1.1 0L2.2 5.74a.75.75 0 0 0 .04 1.06Zm8 6.4a.75.75 0 0 0-.04 1.06l3.25 3.5a.75.75 0 0 0 1.1 0l3.25-3.5a.75.75 0 1 0-1.1-1.02l-1.95 2.1V7.75a.75.75 0 0 0-1.5 0v8.59l-1.95-2.1a.75.75 0 0 0-1.06-.04Z" clipRule="evenodd"/>}
  </svg>
)

type Vector = {
  id: string; filename: string; epsg: string | null
  geometry_type: string | null; area_ha: number | null
  filesize: number | null; status: string; created_at: string
}
type Job = { id: string; type: string; status: string; input_ref: Record<string, unknown> | null; input_vector_id?: string | null }
type UploadItem = { file: File; progress: number; status: 'waiting'|'uploading'|'done'|'error'; message: string }

// FastAPI's error body is either {detail: "message"} (HTTPException) or
// {detail: [{msg: "...", loc: [...]}]} (a Pydantic validation error) — the
// latter passed straight into `new Error()` used to render as a useless
// "[object Object]" once stringified.
function extractErrorMessage(err: unknown): string {
  const detail = (err as { detail?: unknown } | null)?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail.map(d => (d && typeof d === 'object' && 'msg' in d) ? String((d as { msg: unknown }).msg) : String(d)).join(', ')
  }
  return 'Failed to get upload URL'
}

const UploadIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4"><path d="M9.25 13.25a.75.75 0 0 0 1.5 0V4.636l2.955 3.129a.75.75 0 0 0 1.09-1.03l-4.25-4.5a.75.75 0 0 0-1.09 0l-4.25 4.5a.75.75 0 1 0 1.09 1.03L9.25 4.636v8.614Z"/><path d="M3.5 12.75a.75.75 0 0 0-1.5 0v2.5A2.75 2.75 0 0 0 4.75 18h10.5A2.75 2.75 0 0 0 18 15.25v-2.5a.75.75 0 0 0-1.5 0v2.5c0 .69-.56 1.25-1.25 1.25H4.75c-.69 0-1.25-.56-1.25-1.25v-2.5Z"/></svg>
const DownloadIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path d="M10.75 2.75a.75.75 0 0 0-1.5 0v8.614L6.295 8.235a.75.75 0 1 0-1.09 1.03l4.25 4.5a.75.75 0 0 0 1.09 0l4.25-4.5a.75.75 0 0 0-1.09-1.03l-2.955 3.129V2.75Z"/><path d="M3.5 12.75a.75.75 0 0 0-1.5 0v2.5A2.75 2.75 0 0 0 4.75 18h10.5A2.75 2.75 0 0 0 18 15.25v-2.5a.75.75 0 0 0-1.5 0v2.5c0 .69-.56 1.25-1.25 1.25H4.75c-.69 0-1.25-.56-1.25-1.25v-2.5Z"/></svg>
const TrashIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="M8.75 1A2.75 2.75 0 0 0 6 3.75v.443c-.795.077-1.584.176-2.365.298a.75.75 0 1 0 .23 1.482l.149-.022.841 10.518A2.75 2.75 0 0 0 7.596 19h4.807a2.75 2.75 0 0 0 2.742-2.53l.841-10.52.149.023a.75.75 0 0 0 .23-1.482A41.03 41.03 0 0 0 14 3.193V3.75A2.75 2.75 0 0 0 11.25 1h-2.5ZM10 4c.84 0 1.673.025 2.5.075V3.75c0-.69-.56-1.25-1.25-1.25h-2.5c-.69 0-1.25.56-1.25 1.25v.325C8.327 4.025 9.16 4 10 4ZM8.58 7.72a.75.75 0 0 0-1.5.06l.3 7.5a.75.75 0 1 0 1.5-.06l-.3-7.5Zm4.34.06a.75.75 0 1 0-1.5-.06l-.3 7.5a.75.75 0 1 0 1.5.06l.3-7.5Z" clipRule="evenodd"/></svg>
const ReprojIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="M13.2 2.24a.75.75 0 0 0 .04 1.06l2.1 1.95H6.75a.75.75 0 0 0 0 1.5h8.59l-2.1 1.95a.75.75 0 1 0 1.02 1.1l3.5-3.25a.75.75 0 0 0 0-1.1l-3.5-3.25a.75.75 0 0 0-1.06.04Zm-6.4 8a.75.75 0 0 0-1.06-.04l-3.5 3.25a.75.75 0 0 0 0 1.1l3.5 3.25a.75.75 0 1 0 1.02-1.1l-2.1-1.95h8.59a.75.75 0 0 0 0-1.5H4.66l2.1-1.95a.75.75 0 0 0 .04-1.06Z" clipRule="evenodd"/></svg>
const MapIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="m9.69 18.933.003.001C9.89 19.02 10 19 10 19s.11.02.308-.066l.002-.001.006-.003.018-.008a5.741 5.741 0 0 0 .281-.14c.186-.096.446-.24.757-.433.62-.384 1.445-.966 2.274-1.765C15.302 14.988 17 12.493 17 9A7 7 0 1 0 3 9c0 3.492 1.698 5.988 3.355 7.584a13.731 13.731 0 0 0 2.273 1.765 11.842 11.842 0 0 0 .788.472l.018.008.006.003ZM10 11.25a2.25 2.25 0 1 0 0-4.5 2.25 2.25 0 0 0 0 4.5Z" clipRule="evenodd"/></svg>
const SpinIcon = () => <svg className="animate-spin w-3 h-3" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24"><circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"/><path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"/></svg>
const StopIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path d="M5.25 3A2.25 2.25 0 0 0 3 5.25v9.5A2.25 2.25 0 0 0 5.25 17h9.5A2.25 2.25 0 0 0 17 14.75v-9.5A2.25 2.25 0 0 0 14.75 3h-9.5Z"/></svg>

export default function VectorsPage() {
  const { user, isLoaded } = useUser()
  const [uploads, setUploads]         = useState<UploadItem[]>([])
  const uploadingRef = useRef(false)
  useEffect(() => {
    uploadingRef.current = uploads.some(u => u.status === 'waiting' || u.status === 'uploading')
  }, [uploads])
  useEffect(() => {
    function handleBeforeUnload(e: BeforeUnloadEvent) {
      if (!uploadingRef.current) return
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', handleBeforeUnload)
    return () => window.removeEventListener('beforeunload', handleBeforeUnload)
  }, [])
  const [vectors, setVectors]         = useState<Vector[]>([])
  const [activeVectorIds, setActiveVectorIds] = useState<Set<string>>(new Set())
  const [activeJobMap, setActiveJobMap]       = useState<Record<string, string>>({})
  const [activeJobTypeMap, setActiveJobTypeMap] = useState<Record<string, string>>({})
  const [cancellingVec, setCancellingVec]     = useState<string | null>(null)
  const [loading, setLoading]         = useState(true)
  const [selectedId, setSelectedId]             = useState<string | null>(null)
  const [showTransform, setShowTransform]       = useState(false)
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false)
  const [deletingId, setDeletingId]             = useState<string | null>(null)
  const [isDeleting, setIsDeleting]             = useState(false)
  const [transforming, setTransforming]         = useState(false)
  const [newEpsg, setNewEpsg]                   = useState('')
  const [sortKey, setSortKey] = useState<SortKey>('created_at')
  const [sortDir, setSortDir] = useState<SortDir>('desc')
  const [page, setPage]       = useState(1)
  const [confirmAll, setConfirmAll]   = useState(false)
  const [deletingAll, setDeletingAll] = useState(false)
  // Bulk select (current page)
  const [selected, setSelected]                   = useState<Set<string>>(new Set())
  const [confirmBulkDelete, setConfirmBulkDelete]  = useState(false)
  const [bulkDeleting, setBulkDeleting]            = useState(false)
  const [previewSvgs, setPreviewSvgs]   = useState<Record<string, string>>({})
  const [vectorBboxes, setVectorBboxes] = useState<Record<string, string>>({})
  const [previewId, setPreviewId]       = useState<string | null>(null)
  const fetchedPreviewIds = useRef<Set<string>>(new Set())
  const prevStatusRef     = useRef<Record<string, string>>({})
  const highlightTimer    = useRef<ReturnType<typeof setTimeout> | null>(null)
  const [highlighted, setHighlighted] = useState<Set<string>>(new Set())
  const fileRef = useRef<HTMLInputElement>(null)
  const API = process.env.NEXT_PUBLIC_API_URL || 'https://timbermap-api-tjrp7tcqaa-uc.a.run.app'

  const [accountInfo, setAccountInfo] = useState<{ account_plan: string; storage_bytes: number; storage_limit_gb: number | null } | null>(null)

  const planTier = accountInfo?.account_plan || 'basic'
  const planStorageLimitGb = accountInfo?.storage_limit_gb ?? null
  const planStorageUsedGb  = accountInfo ? accountInfo.storage_bytes / 1e9 : null

  const fetchData = useCallback(async () => {
    if (!isLoaded || !user) { setLoading(false); return }
    try {
      const [vecRes, jobsRes, accountRes] = await Promise.all([
        fetch(`${API}/vectors/${user.id}`),
        fetch(`${API}/jobs/${user.id}`),
        fetch(`${API}/account/me`, { headers: { 'x-clerk-id': user.id } }).catch(() => null),
      ])
      if (!vecRes.ok || !jobsRes.ok) throw new Error('Fetch failed')
      const vecData  = await vecRes.json()
      const jobsData = await jobsRes.json()
      // Storage usage is account-wide (shared across teammates), so it
      // needs to stay in step with the same poll/refresh cycle as the
      // vector list — not just fetched once on mount.
      if (accountRes?.ok) setAccountInfo(await accountRes.json().catch(() => null))
      const vecs: Vector[] = vecData.vectors || []
      const changed = new Set<string>()
      vecs.forEach(v => {
        const prev = prevStatusRef.current[v.id]
        if (prev !== undefined && prev !== v.status) changed.add(v.id)
        prevStatusRef.current[v.id] = v.status
      })
      setVectors(vecs)
      if (changed.size > 0) {
        if (highlightTimer.current) clearTimeout(highlightTimer.current)
        setHighlighted(changed)
        highlightTimer.current = setTimeout(() => setHighlighted(new Set()), 1500)
      }
      const active = new Set<string>()
      const jobMap: Record<string, string> = {}
      const jobTypeMap: Record<string, string> = {}
      for (const job of (jobsData.jobs || []) as Job[]) {
        if (job.status === 'queued' || job.status === 'running') {
          const vid = (job.input_ref?.vector_id as string | undefined) || job.input_vector_id || undefined
          if (vid) { active.add(vid); jobMap[vid] = job.id; jobTypeMap[vid] = job.type }
        }
      }
      setActiveVectorIds(active)
      setActiveJobMap(jobMap)
      setActiveJobTypeMap(jobTypeMap)
    } catch (e) { console.error('fetchData failed:', e) }
    finally { setLoading(false) }
  }, [user, isLoaded, API])

  useEffect(() => { if (isLoaded && user) fetchData() }, [isLoaded, user, fetchData])
  useEffect(() => { const t = setInterval(fetchData, 5000); return () => clearInterval(t) }, [fetchData])

  async function handleCancelVectorJob(vectorId: string) {
    const jobId = activeJobMap[vectorId]
    if (!jobId || !user) return
    setCancellingVec(vectorId)
    try {
      await fetch(`${API}/jobs/${jobId}/cancel?clerk_id=${user.id}`, { method: 'POST' })
      await fetchData()
    } catch (e) { console.error(e) }
    finally { setCancellingVec(null) }
  }

  useEffect(() => {
    if (!user || !vectors.length) return
    const toFetch = vectors.filter(v => v.status === 'ready' && !fetchedPreviewIds.current.has(v.id))
    if (!toFetch.length) return
    toFetch.forEach(v => fetchedPreviewIds.current.add(v.id))
    Promise.all(
      toFetch.map(v =>
        fetch(`${API}/vectors/${v.id}/preview?clerk_id=${user.id}`)
          .then(async res => {
            const bbox = res.headers.get('X-Bbox')
            const svg  = await res.text()
            return { id: v.id, svg, bbox }
          })
          .catch(() => ({ id: v.id, svg: null, bbox: null }))
      )
    ).then(results => {
      const newSvgs: Record<string, string> = {}
      const newBboxes: Record<string, string> = {}
      for (const { id, svg, bbox } of results) {
        if (svg)  newSvgs[id]   = svg
        if (bbox) newBboxes[id] = bbox
      }
      setPreviewSvgs(prev  => ({ ...prev, ...newSvgs   }))
      setVectorBboxes(prev => ({ ...prev, ...newBboxes }))
    })
  }, [vectors, user, API])

  async function uploadSingle(item: UploadItem, index: number) {
    if (!isLoaded || !user) return
    const upd = (patch: Partial<UploadItem>) =>
      setUploads(prev => prev.map((u, i) => i === index ? { ...u, ...patch } : u))
    upd({ status: 'uploading', message: 'Getting URL...' })
    try {
      const res = await fetch(`${API}/upload/signed-url`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          filename: item.file.name, content_type: 'application/zip',
          clerk_id: user.id,
          email: user.primaryEmailAddress?.emailAddress || user.emailAddresses[0]?.emailAddress || undefined,
          username: user.username || user.firstName || user.id,
          file_type: 'vector', filesize: item.file.size,
        }),
      })
      if (!res.ok) {
        const err = await res.json().catch(() => ({}))
        throw new Error(extractErrorMessage(err))
      }
      const { url, gcs_path } = await res.json()
      upd({ message: 'Uploading...' })
      await new Promise<void>((resolve, reject) => {
        const xhr = new XMLHttpRequest()
        xhr.upload.onprogress = e => { if (e.lengthComputable) upd({ progress: Math.round(e.loaded / e.total * 100) }) }
        xhr.onload  = () => xhr.status === 200 ? resolve() : reject(xhr.statusText)
        xhr.onerror = () => reject('Upload failed')
        xhr.open('PUT', url)
        xhr.setRequestHeader('Content-Type', 'application/zip')
        xhr.send(item.file)
      })
      upd({ message: 'Processing...' })
      await fetch(`${API}/upload/confirm`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ clerk_id: user.id, filename: item.file.name, gcs_path, filesize: item.file.size, file_type: 'vector' }),
      })
      upd({ status: 'done', progress: 100, message: 'Done' })
    } catch (err) { upd({ status: 'error', message: 'Failed: ' + (err instanceof Error ? err.message : String(err)) }) }
  }

  async function handleFiles(e: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(e.target.files || [])
    if (!files.length) return
    const items: UploadItem[] = files.map(f => ({ file: f, progress: 0, status: 'waiting', message: 'Waiting...' }))
    setUploads(items)
    await Promise.all(items.map((item, i) => uploadSingle(item, i)))
    await fetchData()
    setTimeout(() => setUploads([]), 3000)
    if (fileRef.current) fileRef.current.value = ''
  }

  async function handleTransform() {
    if (!user || !selectedId || !newEpsg) return
    setTransforming(true)
    try {
      await fetch(`${API}/vectors/transform`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ clerk_id: user.id, vector_id: selectedId, new_epsg: newEpsg }),
      })
      setShowTransform(false); setSelectedId(null); setNewEpsg('')
      await fetchData()
    } finally { setTransforming(false) }
  }

  async function handleDelete() {
    if (!user || !deletingId) return
    setIsDeleting(true)
    try {
      await fetch(`${API}/vectors/${deletingId}?clerk_id=${user.id}`, { method: 'DELETE' })
      setShowDeleteConfirm(false); setDeletingId(null)
      await fetchData()
    } catch (err) { console.error('Delete failed:', err) }
    finally { setIsDeleting(false) }
  }

  async function handleDeleteAll() {
    if (!user) return
    setDeletingAll(true)
    try {
      const deletable = vectors.filter(v => !activeVectorIds.has(v.id))
      await Promise.all(deletable.map(v =>
        fetch(`${API}/vectors/${v.id}?clerk_id=${user.id}`, { method: 'DELETE' }).catch(() => {})
      ))
      await fetchData()
    } finally { setDeletingAll(false); setConfirmAll(false) }
  }

  async function handleDownload(vectorId: string) {
    if (!user) return
    const res  = await fetch(`${API}/vectors/${vectorId}/download?clerk_id=${user.id}`)
    const data = await res.json()
    if (data.url) { const a = document.createElement('a'); a.href = data.url; a.download = ''; a.click() }
  }

  function viewOnMap(v: Vector) {
    const bbox = vectorBboxes[v.id]
    window.location.href = bbox ? `/dashboard/map?bbox=${bbox}` : '/dashboard/map'
  }

  function toggleSelected(id: string) {
    setSelected(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id); else next.add(id)
      return next
    })
  }
  function toggleSelectAllOnPage() {
    setSelected(prev => {
      const pagedIds = paged.map(v => v.id)
      const allSelected = pagedIds.every(id => prev.has(id))
      const next = new Set(prev)
      if (allSelected) pagedIds.forEach(id => next.delete(id))
      else pagedIds.forEach(id => next.add(id))
      return next
    })
  }
  async function handleBulkDownload() {
    const ids = vectors.filter(v => selected.has(v.id) && v.status === 'ready' && !activeVectorIds.has(v.id)).map(v => v.id)
    for (const id of ids) await handleDownload(id)
  }
  async function handleBulkDelete() {
    if (!user) return
    setBulkDeleting(true)
    try {
      const ids = vectors.filter(v => selected.has(v.id) && !activeVectorIds.has(v.id)).map(v => v.id)
      await Promise.all(ids.map(id =>
        fetch(`${API}/vectors/${id}?clerk_id=${user.id}`, { method: 'DELETE' }).catch(() => {})
      ))
      setSelected(new Set())
      await fetchData()
    } finally { setBulkDeleting(false); setConfirmBulkDelete(false) }
  }

  function toggleSort(key: SortKey) {
    if (sortKey === key) setSortDir(d => d === 'asc' ? 'desc' : 'asc')
    else { setSortKey(key); setSortDir('asc') }
    setPage(1)
  }

  function formatSize(bytes: number | null) {
    if (!bytes) return '—'
    if (bytes > 1e6) return (bytes / 1e6).toFixed(1) + ' MB'
    return (bytes / 1e3).toFixed(0) + ' KB'
  }
  function formatDate(iso: string | null) {
    if (!iso) return '—'
    return new Date(iso).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' })
  }

  const statusBadge: Record<string, string> = {
    uploaded:   'bg-blue-50 text-blue-600',
    processing: 'bg-amber-50 text-amber-600',
    ready:      'bg-[#F4F6F1] text-[#4B6355]',
    failed:     'bg-red-50 text-red-500',
  }
  const progressColor: Record<string, string> = {
    waiting: 'bg-gray-200', uploading: 'bg-[#4B6355]', done: 'bg-[#8FAE96]', error: 'bg-red-400',
  }

  const deletingFilename = vectors.find(v => v.id === deletingId)?.filename

  const sorted = [...vectors].sort((a, b) => {
    let av: string | number = a[sortKey as keyof Vector] as string | number || ''
    let bv: string | number = b[sortKey as keyof Vector] as string | number || ''
    if (typeof av === 'string') av = av.toLowerCase()
    if (typeof bv === 'string') bv = bv.toLowerCase()
    if (av < bv) return sortDir === 'asc' ? -1 : 1
    if (av > bv) return sortDir === 'asc' ? 1 : -1
    return 0
  })
  const totalPages = Math.ceil(sorted.length / PAGE_SIZE)
  const paged = sorted.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE)

  return (
    <div className="w-full">

      {/* Delete all modal */}
      {confirmAll && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm p-4">
          <div className="bg-white rounded-2xl w-full max-w-sm p-6 shadow-xl">
            <div className="w-10 h-10 rounded-full bg-rose-50 flex items-center justify-center mx-auto mb-4 text-rose-400">
              <TrashIcon />
            </div>
            <h3 className="font-semibold text-gray-900 text-center mb-1">Delete all vectors?</h3>
            {(() => {
              const skipped   = vectors.filter(v => activeVectorIds.has(v.id)).length
              const deletable = vectors.length - skipped
              return (
                <div className="text-center mb-6">
                  <p className="text-sm text-gray-500">
                    This will permanently delete <span className="font-medium text-gray-700">{deletable} vector{deletable !== 1 ? 's' : ''}</span> and all their files from storage and the database.
                  </p>
                  {skipped > 0 && (
                    <p className="text-xs text-amber-600 bg-amber-50 rounded-lg px-3 py-2 mt-3">
                      {skipped} vector{skipped !== 1 ? 's' : ''} with active jobs will be skipped.
                    </p>
                  )}
                </div>
              )
            })()}
            <div className="flex gap-3">
              <button onClick={() => setConfirmAll(false)} disabled={deletingAll}
                className="flex-1 px-4 py-2.5 border border-gray-200 text-gray-600 rounded-xl text-sm hover:bg-gray-50 transition-colors disabled:opacity-50 cursor-pointer disabled:cursor-default">
                Cancel
              </button>
              <button onClick={handleDeleteAll} disabled={deletingAll || vectors.filter(v => !activeVectorIds.has(v.id)).length === 0}
                className="flex-1 px-4 py-2.5 bg-rose-400 text-white rounded-xl text-sm hover:bg-rose-500 transition-colors font-medium disabled:opacity-50 flex items-center justify-center gap-2 cursor-pointer disabled:cursor-default">
                {deletingAll ? <><SpinIcon />Deleting...</> : 'Delete all'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Preview modal */}
      {previewId && previewSvgs[previewId] && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4"
          onClick={() => setPreviewId(null)}>
          <div className="relative max-w-2xl w-full" onClick={e => e.stopPropagation()}>
            <button onClick={() => setPreviewId(null)}
              className="absolute -top-3 -right-3 w-8 h-8 bg-white rounded-full shadow-lg flex items-center justify-center text-gray-500 hover:text-gray-800 cursor-pointer transition-colors z-10">
              <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4">
                <path d="M6.28 5.22a.75.75 0 0 0-1.06 1.06L8.94 10l-3.72 3.72a.75.75 0 1 0 1.06 1.06L10 11.06l3.72 3.72a.75.75 0 1 0 1.06-1.06L11.06 10l3.72-3.72a.75.75 0 0 0-1.06-1.06L10 8.94 6.28 5.22Z"/>
              </svg>
            </button>
            <p className="text-white/50 text-xs uppercase tracking-widest text-center mb-3">Preview vector</p>
            <div className="bg-white rounded-2xl shadow-2xl p-6 flex items-center justify-center" style={{ minHeight: 300 }}>
              <div className="w-full h-full" style={{ maxHeight: '70vh' }}
                dangerouslySetInnerHTML={{ __html: previewSvgs[previewId].replace('<svg ', '<svg width="100%" height="100%" style="max-height:65vh" ') }} />
            </div>
            <p className="text-white/70 text-xs text-center mt-3 truncate">
              {vectors.find(v => v.id === previewId)?.filename}
            </p>
          </div>
        </div>
      )}

      {/* Header */}
      <div className="mb-6 flex items-start justify-between">
        <div>
          <p className="text-xs font-medium tracking-widest uppercase text-[#8FAE96] mb-1">Catalog</p>
          <h1 className="text-2xl font-semibold text-[#1C1C1C]">Vectors</h1>
          <p className="text-gray-400 mt-1 text-sm">Upload and manage your shapefiles</p>
        </div>
        <button onClick={() => fileRef.current?.click()}
          className="inline-flex items-center gap-2 bg-[#4B6355] text-white px-4 py-2.5 rounded-xl text-sm font-medium hover:bg-[#405448] transition-colors shadow-sm cursor-pointer">
          <UploadIcon />Upload shapefile
        </button>
        <input ref={fileRef} type="file" accept=".zip" multiple className="hidden" onChange={handleFiles} />
      </div>

      {accountInfo && (
        <div className="mb-6 flex items-center gap-3 text-xs text-gray-400 flex-wrap">
          <span className="flex-shrink-0">
            Plan {planTier === 'custom' ? 'Custom' : planTier === 'pro' ? 'Pro' : 'Basic'} —{' '}
            {planStorageUsedGb !== null ? planStorageUsedGb.toFixed(1) : '–'} GB usados
            {planStorageLimitGb !== null ? ` de ${planStorageLimitGb} GB` : ' (sin límite)'}
          </span>
          {planStorageLimitGb !== null && planStorageUsedGb !== null && (
            <>
              <div className="w-28 h-1.5 rounded-full bg-gray-100 overflow-hidden flex-shrink-0">
                <div className={`h-full rounded-full ${planStorageUsedGb / planStorageLimitGb > 0.9 ? 'bg-red-400' : 'bg-[#8FAE96]'}`}
                  style={{ width: `${Math.min(100, (planStorageUsedGb / planStorageLimitGb) * 100)}%` }} />
              </div>
              <span className="font-medium text-gray-500 flex-shrink-0">
                {Math.round((planStorageUsedGb / planStorageLimitGb) * 100)}%
              </span>
            </>
          )}
          {planStorageLimitGb !== null && planStorageUsedGb !== null && planStorageUsedGb / planStorageLimitGb > 0.9 && (
            <span className="text-[#96814A] bg-[#FBF6EA] rounded-full px-2 py-0.5">Cerca del límite</span>
          )}
        </div>
      )}

      {/* Instructions */}
      <div className="mb-5 bg-[#F4F6F1] border border-[#D8E3D2] rounded-2xl p-4">
        <p className="text-sm font-medium text-[#4B6355] mb-2">How to prepare your shapefile</p>
        <ol className="text-sm text-[#405448] space-y-1 list-decimal list-inside">
          <li>Locate your folder containing .shp, .shx, .dbf, .prj files</li>
          <li>Select all files → right-click → Compress (Mac) or Send to Zip (Windows)</li>
          <li>Upload the .zip file here</li>
        </ol>
      </div>

      {/* Upload progress */}
      {uploads.length > 0 && (
        <div className="mb-5 bg-white rounded-2xl border border-gray-100 shadow-sm overflow-hidden">
          <div className="px-5 py-3 border-b border-gray-50 bg-[#F4F6F1]">
            <p className="text-xs font-medium tracking-widest uppercase text-[#8FAE96]">
              Uploading {uploads.length} file{uploads.length > 1 ? 's' : ''}
            </p>
          </div>
          {uploads.map((u, i) => (
            <div key={i} className="px-5 py-3 border-b border-gray-50 last:border-0">
              <div className="flex justify-between mb-2">
                <span className="text-sm text-gray-700 font-medium truncate">{u.file.name}</span>
                <span className="text-xs text-gray-400 ml-3">{u.message}</span>
              </div>
              <div className="w-full bg-gray-100 rounded-full h-1">
                <div className={`h-1 rounded-full transition-all ${progressColor[u.status]}`} style={{ width: `${u.progress}%` }} />
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Transform modal */}
      {showTransform && (
        <div className="fixed inset-0 bg-black/30 flex items-center justify-center z-50 backdrop-blur-sm">
          <div className="bg-white rounded-2xl p-6 w-full max-w-sm shadow-2xl border border-gray-100">
            <h2 className="text-base font-semibold text-[#1C1C1C] mb-0.5">Reproject vector</h2>
            <p className="text-sm text-gray-400 mb-5">Enter the target coordinate system</p>
            <div>
              <label className="text-xs font-medium text-gray-500 block mb-1.5">Target EPSG code</label>
              <input type="text" placeholder="e.g. 4326 or 32718"
                value={newEpsg} onChange={e => setNewEpsg(e.target.value)}
                className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-[#8FAE96] focus:ring-2 focus:ring-[#8FAE96]/10 transition-all" />
              <p className="text-xs text-gray-300 mt-1.5">Find EPSG codes at epsg.io</p>
            </div>
            <div className="flex gap-2 mt-6">
              <button onClick={handleTransform} disabled={transforming || !newEpsg}
                className="flex-1 bg-[#4B6355] text-white py-2.5 rounded-xl text-sm font-medium hover:bg-[#405448] transition-colors disabled:opacity-50 shadow-sm cursor-pointer disabled:cursor-default">
                {transforming ? 'Queuing...' : 'Run transform'}
              </button>
              <button onClick={() => { setShowTransform(false); setSelectedId(null) }}
                className="flex-1 border border-gray-200 text-gray-600 py-2.5 rounded-xl text-sm hover:bg-gray-50 transition-colors cursor-pointer">
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Delete single modal */}
      {showDeleteConfirm && (
        <div className="fixed inset-0 bg-black/30 flex items-center justify-center z-50 backdrop-blur-sm">
          <div className="bg-white rounded-2xl p-6 w-full max-w-sm shadow-2xl border border-gray-100">
            <h2 className="text-base font-semibold text-[#1C1C1C] mb-1">Delete vector</h2>
            <p className="text-sm text-gray-400 mb-3">This will permanently delete:</p>
            <p className="text-sm font-medium text-gray-700 mb-5 bg-gray-50 px-3 py-2 rounded-lg truncate">{deletingFilename}</p>
            <div className="flex gap-2">
              <button onClick={handleDelete} disabled={isDeleting}
                className="flex-1 bg-rose-400 text-white py-2.5 rounded-xl text-sm font-medium hover:bg-rose-500 transition-colors disabled:opacity-50 cursor-pointer disabled:cursor-default">
                {isDeleting ? 'Deleting...' : 'Delete permanently'}
              </button>
              <button onClick={() => { setShowDeleteConfirm(false); setDeletingId(null) }}
                className="flex-1 border border-gray-200 text-gray-600 py-2.5 rounded-xl text-sm hover:bg-gray-50 transition-colors cursor-pointer">
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Content */}
      {!isLoaded || loading ? (
        <Spinner text="Loading vectors..." />
      ) : vectors.length === 0 && uploads.length === 0 ? (
        <div className="bg-white rounded-2xl border-2 border-dashed border-gray-200 p-20 text-center cursor-pointer hover:border-[#D8E3D2] hover:bg-[#F4F9F9] transition-all group"
          onClick={() => fileRef.current?.click()}>
          <div className="w-12 h-12 rounded-2xl bg-[#F4F6F1] flex items-center justify-center mx-auto mb-4 text-[#8FAE96]">
            <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-6 h-6"><path fillRule="evenodd" d="M8.157 2.176a1.5 1.5 0 0 0-1.147 0l-4.084 1.69A1.5 1.5 0 0 0 2 5.25v10.877a1.5 1.5 0 0 0 2.074 1.386l3.51-1.452 4.26 1.762a1.5 1.5 0 0 0 1.146 0l4.083-1.69A1.5 1.5 0 0 0 18 14.75V3.872a1.5 1.5 0 0 0-2.073-1.386l-3.51 1.452-4.26-1.762ZM7.5 5v11.25L5 17.5V5.75l2.5-1.034V5Zm2.5 11.25V5L12.5 3.75v11.25L10 16.25Zm2.5.5v-11.5l2.5-1.034V14.25l-2.5 1.034v-.5.466Z" clipRule="evenodd"/></svg>
          </div>
          <p className="text-gray-500 text-sm font-medium">Click to upload shapefiles</p>
          <p className="text-gray-300 text-xs mt-1">Upload a .zip containing your shapefile components</p>
        </div>
      ) : (
        <>
          {/* Bulk action bar */}
          {selected.size > 0 && (
            <div className="mb-3 flex items-center gap-3 bg-[#223027] text-white rounded-xl px-4 py-2.5 text-sm">
              <span className="font-semibold">{selected.size} selected</span>
              <div className="flex-1" />
              <button onClick={handleBulkDownload}
                className="inline-flex items-center gap-1.5 bg-white/10 hover:bg-white/20 text-white text-xs font-semibold px-3 py-1.5 rounded-lg transition-colors cursor-pointer">
                <DownloadIcon />Download
              </button>
              <button onClick={() => setConfirmBulkDelete(true)}
                className="inline-flex items-center gap-1.5 bg-rose-400/20 hover:bg-rose-400/30 text-rose-200 text-xs font-semibold px-3 py-1.5 rounded-lg transition-colors cursor-pointer">
                <TrashIcon />Delete
              </button>
              <button onClick={() => setSelected(new Set())} title="Clear selection"
                className="text-white/50 hover:text-white transition-colors cursor-pointer px-1">
                <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4">
                  <path d="M6.28 5.22a.75.75 0 0 0-1.06 1.06L8.94 10l-3.72 3.72a.75.75 0 1 0 1.06 1.06L10 11.06l3.72 3.72a.75.75 0 1 0 1.06-1.06L11.06 10l3.72-3.72a.75.75 0 0 0-1.06-1.06L10 8.94 6.28 5.22Z"/>
                </svg>
              </button>
            </div>
          )}

          {/* Bulk delete confirm */}
          {confirmBulkDelete && (
            <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm p-4">
              <div className="bg-white rounded-2xl w-full max-w-sm p-6 shadow-xl">
                <div className="w-10 h-10 rounded-full bg-rose-50 flex items-center justify-center mx-auto mb-4 text-rose-400">
                  <TrashIcon />
                </div>
                <h3 className="font-semibold text-gray-900 text-center mb-1">Delete {selected.size} vector{selected.size !== 1 ? 's' : ''}?</h3>
                <p className="text-sm text-gray-500 text-center mb-6">This will permanently delete the selected files from storage and the database. Vectors with an active job are skipped.</p>
                <div className="flex gap-3">
                  <button onClick={() => setConfirmBulkDelete(false)} disabled={bulkDeleting}
                    className="flex-1 px-4 py-2.5 border border-gray-200 text-gray-600 rounded-xl text-sm hover:bg-gray-50 transition-colors disabled:opacity-50 cursor-pointer disabled:cursor-default">
                    Cancel
                  </button>
                  <button onClick={handleBulkDelete} disabled={bulkDeleting}
                    className="flex-1 px-4 py-2.5 bg-rose-400 text-white rounded-xl text-sm hover:bg-rose-500 transition-colors font-medium disabled:opacity-50 flex items-center justify-center gap-2 cursor-pointer disabled:cursor-default">
                    {bulkDeleting ? <><SpinIcon />Deleting...</> : 'Delete selected'}
                  </button>
                </div>
              </div>
            </div>
          )}

          <div className="bg-white rounded-2xl shadow-sm border border-gray-100 overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-gray-100 bg-gray-50/60">
                    <th className="px-4 py-3 w-8">
                      <input type="checkbox" checked={paged.length > 0 && paged.every(v => selected.has(v.id))}
                        onChange={toggleSelectAllOnPage}
                        className="cursor-pointer accent-[#4B6355]" />
                    </th>
                    <th className="text-left px-4 py-3 text-xs font-medium tracking-widest uppercase text-gray-400 w-14">Preview</th>
                    {([
                      { key: 'filename',   label: 'Filename' },
                      { key: null,         label: 'EPSG' },
                      { key: null,         label: 'Geometry' },
                      { key: 'area_ha',    label: 'Area (ha)' },
                      { key: 'filesize',   label: 'Size' },
                      { key: 'created_at', label: 'Uploaded' },
                      { key: 'status',     label: 'Status' },
                      { key: null,         label: 'Actions' },
                    ] as { key: SortKey | null, label: string }[]).map(col => (
                      <th key={col.label}
                        className={`text-left px-4 py-3 text-xs font-medium tracking-widest uppercase text-gray-400 whitespace-nowrap ${col.key ? 'cursor-pointer hover:text-gray-600 select-none' : 'cursor-default'}`}
                        onClick={() => col.key && toggleSort(col.key)}>
                        {col.label}
                        {col.key && <SortIcon dir={sortKey === col.key ? sortDir : undefined} />}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {paged.map(v => {
                    const isActive = activeVectorIds.has(v.id)
                    const activeLabel = activeJobTypeMap[v.id] === 'ml_inference' ? 'Running model' : 'Processing'
                    return (
                      <tr key={v.id} className={`border-b border-gray-50 transition-colors duration-700 ${highlighted.has(v.id) ? 'bg-[#F4F6F1]' : selected.has(v.id) ? 'bg-[#F4F9F9]' : 'hover:bg-[#F4F9F9]'}`}>
                        <td className="px-4 py-3">
                          <input type="checkbox" checked={selected.has(v.id)} onChange={() => toggleSelected(v.id)}
                            className="cursor-pointer accent-[#4B6355]" />
                        </td>
                        {/* Preview column */}
                        <td className="px-4 py-3">
                          {previewSvgs[v.id] ? (
                            <div onClick={() => setPreviewId(v.id)}
                              className="w-10 h-10 rounded-lg border border-gray-100 shadow-sm cursor-pointer hover:opacity-80 hover:scale-105 transition-all bg-[#F4F9F9] flex items-center justify-center overflow-hidden p-0.5"
                              dangerouslySetInnerHTML={{ __html: previewSvgs[v.id].replace('<svg ', '<svg width="100%" height="100%" ') }} />
                          ) : (
                            <div className="w-10 h-10 rounded-lg bg-gray-100 flex items-center justify-center">
                              {v.status === 'ready' ? (
                                <SpinIcon />
                              ) : (
                                <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4 text-gray-300">
                                  <path fillRule="evenodd" d="M8.157 2.176a1.5 1.5 0 0 0-1.147 0l-4.084 1.69A1.5 1.5 0 0 0 2 5.25v10.877a1.5 1.5 0 0 0 2.074 1.386l3.51-1.452 4.26 1.762a1.5 1.5 0 0 0 1.146 0l4.083-1.69A1.5 1.5 0 0 0 18 14.75V3.872a1.5 1.5 0 0 0-2.073-1.386l-3.51 1.452-4.26-1.762ZM7.5 5v11.25L5 17.5V5.75l2.5-1.034V5Zm2.5 11.25V5L12.5 3.75v11.25L10 16.25Zm2.5.5v-11.5l2.5-1.034V14.25l-2.5 1.034v-.5.466Z" clipRule="evenodd"/>
                                </svg>
                              )}
                            </div>
                          )}
                        </td>
                        <td className="px-4 py-3 text-gray-900 font-medium max-w-[180px]">
                          <span className="truncate block text-xs md:text-sm" title={v.filename}>{v.filename}</span>
                        </td>
                        <td className="px-4 py-3 text-gray-500 font-mono text-xs">{v.epsg || '—'}</td>
                        <td className="px-4 py-3 text-gray-500 text-xs">{v.geometry_type || '—'}</td>
                        <td className="px-4 py-3 text-gray-500 text-xs">{v.area_ha ? v.area_ha.toLocaleString() : '—'}</td>
                        <td className="px-4 py-3 text-gray-500 text-xs">{formatSize(v.filesize)}</td>
                        <td className="px-4 py-3 text-gray-400 text-xs whitespace-nowrap">{formatDate(v.created_at)}</td>
                        {/* Status */}
                        <td className="px-4 py-3 w-36 whitespace-nowrap">
                          <div className="flex items-center gap-1.5">
                            <span className={`text-xs px-2 py-1 rounded-full font-medium inline-flex items-center gap-1.5 ${isActive ? 'bg-amber-50 text-amber-600' : statusBadge[v.status] || 'bg-gray-50 text-gray-500'}`}>
                              {isActive && <SpinIcon />}{isActive ? activeLabel : v.status}
                            </span>
                            {isActive && (
                              <button onClick={() => handleCancelVectorJob(v.id)} disabled={cancellingVec === v.id}
                                title="Cancel job"
                                className="p-1 text-gray-400 hover:text-rose-500 hover:bg-rose-50 rounded-lg transition-colors disabled:opacity-40">
                                {cancellingVec === v.id ? <SpinIcon /> : <StopIcon />}
                              </button>
                            )}
                          </div>
                        </td>
                        {/* Actions: Map → Reproject → Download → Delete */}
                        <td className="px-4 py-3 w-32">
                          <div className="flex items-center gap-0.5">
                            <button onClick={() => viewOnMap(v)} title="View on map" disabled={v.status !== 'ready' || isActive}
                              className="p-1.5 text-gray-400 hover:text-[#4B6355] hover:bg-[#F4F6F1] rounded-lg transition-colors cursor-pointer disabled:opacity-25 disabled:cursor-default">
                              <MapIcon />
                            </button>
                            <button onClick={() => { setSelectedId(v.id); setShowTransform(true) }} title="Reproject" disabled={isActive}
                              className="p-1.5 text-gray-400 hover:text-[#4B6355] hover:bg-[#F4F6F1] rounded-lg transition-colors cursor-pointer disabled:opacity-25 disabled:cursor-default">
                              <ReprojIcon />
                            </button>
                            <button onClick={() => handleDownload(v.id)} title="Download" disabled={v.status !== 'ready' || isActive}
                              className="p-1.5 text-gray-400 hover:text-[#4B6355] hover:bg-[#F4F6F1] rounded-lg transition-colors cursor-pointer disabled:opacity-25 disabled:cursor-default">
                              <DownloadIcon />
                            </button>
                            <button onClick={() => { setDeletingId(v.id); setShowDeleteConfirm(true) }} title="Delete" disabled={isActive || (isDeleting && deletingId === v.id)}
                              className="p-1.5 text-gray-400 hover:text-rose-400 hover:bg-rose-50 rounded-lg transition-colors cursor-pointer disabled:opacity-25 disabled:cursor-default">
                              {isDeleting && deletingId === v.id ? <SpinIcon /> : <TrashIcon />}
                            </button>
                          </div>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </div>

          {/* Pagination */}
          {totalPages > 1 && (
            <div className="flex items-center justify-between mt-4 px-1">
              <p className="text-xs text-gray-400">{vectors.length} vectors · page {page} of {totalPages}</p>
              <div className="flex items-center gap-1">
                <button onClick={() => setPage(p => Math.max(1, p - 1))} disabled={page === 1}
                  className="px-3 py-1.5 text-xs border border-gray-200 rounded-lg hover:bg-gray-50 disabled:opacity-40 transition-colors cursor-pointer disabled:cursor-default">← Prev</button>
                {Array.from({ length: totalPages }, (_, i) => i + 1).map(p => (
                  <button key={p} onClick={() => setPage(p)}
                    className={`w-8 h-8 text-xs rounded-lg transition-colors cursor-pointer ${p === page ? 'bg-[#4B6355] text-white' : 'border border-gray-200 hover:bg-gray-50 text-gray-600'}`}>
                    {p}
                  </button>
                ))}
                <button onClick={() => setPage(p => Math.min(totalPages, p + 1))} disabled={page === totalPages}
                  className="px-3 py-1.5 text-xs border border-gray-200 rounded-lg hover:bg-gray-50 disabled:opacity-40 transition-colors cursor-pointer disabled:cursor-default">Next →</button>
              </div>
            </div>
          )}

          {/* Delete all */}
          {vectors.length > 0 && (
            <div className="flex justify-end mt-2">
              <button onClick={() => setConfirmAll(true)}
                className="inline-flex items-center gap-1.5 text-xs text-gray-400 hover:text-rose-400 transition-colors px-3 py-1.5 rounded-lg hover:bg-rose-50 cursor-pointer">
                <TrashIcon />Delete all vectors
              </button>
            </div>
          )}
        </>
      )}
    </div>
  )
}
