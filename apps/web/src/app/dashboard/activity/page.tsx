'use client'
import { useUser } from '@clerk/nextjs'
import { useState, useEffect, useCallback } from 'react'
import Link from 'next/link'

type ImageFile = { id: string; filename: string; status: string; area_ha: number | null; created_at: string }
type VectorFile = { id: string; filename: string; status: string; area_ha: number | null; created_at: string }
type Job = {
  id: string; type: string; status: string
  model_name?: string; image_filename?: string
  created_at: string; started_at?: string; finished_at?: string
}

const API = process.env.NEXT_PUBLIC_API_URL || 'https://timbermap-api-tjrp7tcqaa-uc.a.run.app'
const PAGE_SIZE = 20

const TYPE_LABEL: Record<string, string> = {
  raster_ingest:    'Raster ingest',
  vector_ingest:    'Vector ingest',
  raster_transform: 'Image transform',
  vector_transform: 'Vector transform',
  ml_inference:     'AI inference',
  model_run:        'AI inference',
  delete:           'Delete',
}

const STATUS: Record<string, { label: string; cls: string }> = {
  done:    { label: 'Completed', cls: 'bg-[#F4F6F1] text-[#4B6355]' },
  running: { label: 'Running',   cls: 'bg-blue-50 text-blue-600' },
  queued:  { label: 'Queued',    cls: 'bg-amber-50 text-amber-600' },
  failed:  { label: 'Failed',    cls: 'bg-red-50 text-red-500' },
}

function formatDuration(s?: string, f?: string) {
  if (!s || !f) return null
  const ms = new Date(f).getTime() - new Date(s).getTime()
  if (ms <= 0) return null
  const sec = Math.floor(ms / 1000)
  const min = Math.floor(sec / 60)
  return min === 0 ? `${sec}s` : `${min}m ${sec % 60}s`
}

function formatRelative(iso: string) {
  const diff = Date.now() - new Date(iso).getTime()
  const h = Math.floor(diff / 3600000)
  if (h < 1) { const m = Math.floor(diff / 60000); return m <= 0 ? 'just now' : `${m}m ago` }
  if (h < 24) return `${h}h ago`
  if (h < 48) return 'Yesterday'
  return new Date(iso).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' })
}

// ── Icons ─────────────────────────────────────────────────────────────────────
const JobIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-5 h-5 text-[#8FAE96]">
    <path d="M14 6H6v8h8V6Z"/>
    <path fillRule="evenodd" d="M9.25 3V1.75a.75.75 0 0 1 1.5 0V3h1.5V1.75a.75.75 0 0 1 1.5 0V3h.5A2.75 2.75 0 0 1 17 5.75v.5h1.25a.75.75 0 0 1 0 1.5H17v1.5h1.25a.75.75 0 0 1 0 1.5H17v1.5h1.25a.75.75 0 0 1 0 1.5H17v.5A2.75 2.75 0 0 1 14.25 17h-.5v1.25a.75.75 0 0 1-1.5 0V17h-1.5v1.25a.75.75 0 0 1-1.5 0V17h-1.5v1.25a.75.75 0 0 1-1.5 0V17h-.5A2.75 2.75 0 0 1 3 14.25v-.5H1.75a.75.75 0 0 1 0-1.5H3v-1.5H1.75a.75.75 0 0 1 0-1.5H3v-1.5H1.75a.75.75 0 0 1 0-1.5H3v-.5A2.75 2.75 0 0 1 5.75 3h.5V1.75a.75.75 0 0 1 1.5 0V3h1.5ZM4.5 5.75c0-.69.56-1.25 1.25-1.25h8.5c.69 0 1.25.56 1.25 1.25v8.5c0 .69-.56 1.25-1.25 1.25h-8.5c-.69 0-1.25-.56-1.25-1.25v-8.5Z" clipRule="evenodd"/>
  </svg>
)
const IngestIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-5 h-5 text-[#8FAE96]">
    <path d="M9.25 13.25a.75.75 0 0 0 1.5 0V4.636l2.955 3.129a.75.75 0 0 0 1.09-1.03l-4.25-4.5a.75.75 0 0 0-1.09 0l-4.25 4.5a.75.75 0 1 0 1.09 1.03L9.25 4.636v8.614Z"/>
    <path d="M3.5 12.75a.75.75 0 0 0-1.5 0v2.5A2.75 2.75 0 0 0 4.75 18h10.5A2.75 2.75 0 0 0 18 15.25v-2.5a.75.75 0 0 0-1.5 0v2.5c0 .69-.56 1.25-1.25 1.25H4.75c-.69 0-1.25-.56-1.25-1.25v-2.5Z"/>
  </svg>
)
const CloseIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-5 h-5">
    <path d="M6.28 5.22a.75.75 0 0 0-1.06 1.06L8.94 10l-3.72 3.72a.75.75 0 1 0 1.06 1.06L10 11.06l3.72 3.72a.75.75 0 1 0 1.06-1.06L11.06 10l3.72-3.72a.75.75 0 0 0-1.06-1.06L10 8.94 6.28 5.22Z"/>
  </svg>
)
const BackIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4">
    <path fillRule="evenodd" d="M11.78 5.22a.75.75 0 0 1 0 1.06L8.06 10l3.72 3.72a.75.75 0 1 1-1.06 1.06l-4.25-4.25a.75.75 0 0 1 0-1.06l4.25-4.25a.75.75 0 0 1 1.06 0Z" clipRule="evenodd"/>
  </svg>
)

function ImageModal({ url, filename, onClose }: { url: string; filename: string; onClose: () => void }) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4" onClick={onClose}>
      <div className="relative max-w-4xl w-full max-h-[90vh] flex flex-col" onClick={e => e.stopPropagation()}>
        <div className="flex items-center justify-between mb-2 px-1">
          <p className="text-white/80 text-sm truncate">{filename}</p>
          <button onClick={onClose} className="cursor-pointer text-white/60 hover:text-white ml-4 flex-shrink-0"><CloseIcon /></button>
        </div>
        <div className="flex-1 rounded-2xl overflow-hidden bg-[#111] flex items-center justify-center min-h-0" style={{ maxHeight: '80vh' }}>
          <img src={url} alt={filename} className="max-w-full max-h-full object-contain"/>
        </div>
      </div>
    </div>
  )
}

function VectorModal({ vectorId, filename, userId, onClose }: { vectorId: string; filename: string; userId: string; onClose: () => void }) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4" onClick={onClose}>
      <div className="relative max-w-2xl w-full" onClick={e => e.stopPropagation()}>
        <div className="flex items-center justify-between mb-2 px-1">
          <p className="text-white/80 text-sm truncate">{filename}</p>
          <button onClick={onClose} className="cursor-pointer text-white/60 hover:text-white ml-4 flex-shrink-0"><CloseIcon /></button>
        </div>
        <div className="rounded-2xl overflow-hidden bg-[#F4F9F8] flex items-center justify-center" style={{ minHeight: 320 }}>
          <img
            src={`${API}/vectors/${vectorId}/preview?clerk_id=${userId}`}
            alt={filename}
            className="max-w-full max-h-[70vh] object-contain p-4"
          />
        </div>
      </div>
    </div>
  )
}

type FeedEntry = {
  key: string; title: string; meta: string; created_at: string
  status: { label: string; cls: string }; icon: 'job' | 'ingest'
  imageId?: string; onClick?: () => void
}

export default function ActivityPage() {
  const { user, isLoaded } = useUser()
  const [images,  setImages]  = useState<ImageFile[]>([])
  const [vectors, setVectors] = useState<VectorFile[]>([])
  const [jobs,    setJobs]    = useState<Job[]>([])
  const [loading, setLoading] = useState(true)
  const [page,    setPage]    = useState(1)
  const [thumbnails, setThumbnails] = useState<Record<string, string>>({})

  const [imageModal,  setImageModal]  = useState<{ id: string; url: string; filename: string } | null>(null)
  const [vectorModal, setVectorModal] = useState<{ id: string; filename: string } | null>(null)

  useEffect(() => {
    if (!isLoaded || !user) return
    async function load() {
      try {
        const [iR, vR, jR] = await Promise.all([
          fetch(`${API}/images/${user!.id}`).catch(() => null),
          fetch(`${API}/vectors/${user!.id}`).catch(() => null),
          fetch(`${API}/jobs/${user!.id}`).catch(() => null),
        ])
        const [iD, vD, jD] = await Promise.all([
          (iR?.ok ? iR.json().catch(() => ({})) : {}) as { images?: ImageFile[] },
          (vR?.ok ? vR.json().catch(() => ({})) : {}) as { vectors?: VectorFile[] },
          (jR?.ok ? jR.json().catch(() => ({})) : {}) as { jobs?: Job[] },
        ])
        setImages(iD.images || [])
        setVectors(vD.vectors || [])
        setJobs(jD.jobs || [])
      } catch (e) { console.error(e) }
      finally { setLoading(false) }
    }
    load()
  }, [isLoaded, user])

  // ── Unified activity feed — uploads + jobs merged chronologically ──
  const feedEntries: FeedEntry[] = [
    ...jobs.map(job => {
      const isIngest = ['raster_ingest', 'vector_ingest'].includes(job.type)
      const dur = formatDuration(job.started_at, job.finished_at)
      const st = STATUS[job.status] || { label: job.status, cls: 'bg-gray-50 text-gray-400' }
      const title = job.model_name || TYPE_LABEL[job.type] || job.type
      return {
        key: `job-${job.id}`,
        title: job.image_filename ? `${title} — ${job.image_filename}` : title,
        meta: [formatRelative(job.created_at), dur].filter(Boolean).join(' · '),
        created_at: job.created_at, status: st, icon: isIngest ? 'ingest' as const : 'job' as const,
      }
    }),
    ...images.map(img => ({
      key: `img-${img.id}`,
      title: `Uploaded ${img.filename}`,
      meta: formatRelative(img.created_at),
      created_at: img.created_at,
      status: img.status === 'ready' ? { label: 'Ready', cls: 'bg-[#F4F6F1] text-[#4B6355]' } : { label: img.status, cls: 'bg-amber-50 text-amber-600' },
      icon: 'ingest' as const,
      imageId: img.status === 'ready' ? img.id : undefined,
    })),
    ...vectors.map(v => ({
      key: `vec-${v.id}`,
      title: `Uploaded ${v.filename}`,
      meta: formatRelative(v.created_at),
      created_at: v.created_at,
      status: v.status === 'ready' ? { label: 'Ready', cls: 'bg-[#F4F6F1] text-[#4B6355]' } : { label: v.status, cls: 'bg-amber-50 text-amber-600' },
      icon: 'ingest' as const,
      onClick: v.status === 'ready' ? () => setVectorModal({ id: v.id, filename: v.filename }) : undefined,
    })),
  ].sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime())

  const totalPages = Math.max(1, Math.ceil(feedEntries.length / PAGE_SIZE))
  const paged      = feedEntries.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE)

  // Thumbnails are fetched lazily, only for image entries actually on the
  // current page — fetching all of them up front doesn't scale once an
  // account has hundreds of uploads.
  const loadThumb = useCallback(async (imageId: string) => {
    if (!user || thumbnails[imageId]) return
    try {
      const r = await fetch(`${API}/images/${imageId}/thumbnail?clerk_id=${user.id}`)
      if (!r.ok) return
      const d = await r.json()
      setThumbnails(prev => ({ ...prev, [imageId]: d.url }))
    } catch { /* non-fatal */ }
  }, [user, thumbnails])

  useEffect(() => {
    paged.forEach(entry => { if (entry.imageId) loadThumb(entry.imageId) })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [page, jobs.length, images.length, vectors.length])

  if (!isLoaded || loading) return (
    <div className="w-full">
      <div className="flex items-center gap-3 mb-7 pt-1">
        <Link href="/dashboard" className="text-gray-400 hover:text-gray-600 transition-colors"><BackIcon /></Link>
        <h1 className="text-2xl font-semibold text-[#1C1C1C]">Recent activity</h1>
      </div>
      <div className="flex items-center justify-center py-24">
        <div className="w-6 h-6 border-2 border-[#4B6355] border-t-transparent rounded-full animate-spin"/>
      </div>
    </div>
  )

  return (
    <div className="w-full">
      {imageModal  && <ImageModal  url={imageModal.url} filename={imageModal.filename} onClose={() => setImageModal(null)}/>}
      {vectorModal && <VectorModal vectorId={vectorModal.id} filename={vectorModal.filename} userId={user!.id} onClose={() => setVectorModal(null)}/>}

      <div className="flex items-center gap-3 mb-1 pt-1">
        <Link href="/dashboard" className="text-gray-400 hover:text-gray-600 transition-colors"><BackIcon /></Link>
        <h1 className="text-2xl font-semibold text-[#1C1C1C]">Recent activity</h1>
      </div>
      <div className="flex items-center justify-between mb-7 pl-7">
        <p className="text-gray-400 text-sm">Every upload and AI job on your account, most recent first.</p>
        <Link href="/dashboard" className="cursor-pointer inline-flex items-center gap-1 text-xs text-[#8FAE96] hover:text-[#4B6355] transition-colors font-medium flex-shrink-0">
          <BackIcon /> Back to Dashboard
        </Link>
      </div>

      <div className="bg-white rounded-2xl border border-gray-100 shadow-sm">
        {feedEntries.length === 0 ? (
          <div className="px-6 py-16 text-center">
            <p className="text-sm text-gray-300">No activity yet</p>
          </div>
        ) : (
          paged.map(entry => {
            const thumb = entry.imageId ? thumbnails[entry.imageId] : undefined
            const onClick = entry.imageId
              ? (thumb ? () => setImageModal({ id: entry.imageId!, url: thumb, filename: entry.title.replace(/^Uploaded /, '') }) : undefined)
              : entry.onClick
            const Tag = onClick ? 'button' : 'div'
            return (
              <Tag key={entry.key} onClick={onClick}
                className={`w-full flex items-center gap-4 px-6 py-3.5 border-b border-gray-50 last:border-0 transition-colors text-left ${onClick ? 'cursor-pointer hover:bg-gray-50/50' : ''}`}>
                {thumb ? (
                  <img src={thumb} alt="" className="w-9 h-9 rounded-xl object-cover flex-shrink-0 border border-gray-100"/>
                ) : (
                  <div className="w-9 h-9 rounded-xl bg-[#1E3835] flex items-center justify-center flex-shrink-0">
                    {entry.icon === 'ingest' ? <IngestIcon /> : <JobIcon />}
                  </div>
                )}
                <div className="flex-1 min-w-0">
                  <p className="text-sm font-medium text-gray-800 truncate">{entry.title}</p>
                  <p className="text-xs text-gray-400 mt-0.5">{entry.meta}</p>
                </div>
                <span className={`flex-shrink-0 text-xs font-semibold px-2.5 py-1 rounded-full ${entry.status.cls}`}>{entry.status.label}</span>
              </Tag>
            )
          })
        )}
      </div>

      {totalPages > 1 && (
        <div className="flex items-center justify-between px-1 py-4">
          <p className="text-xs text-gray-400">{feedEntries.length} events · page {page} of {totalPages}</p>
          <div className="flex gap-1">
            <button onClick={() => setPage(p => Math.max(1, p - 1))} disabled={page === 1}
              className="px-3 py-1 text-xs border border-gray-200 rounded-lg hover:bg-gray-50 disabled:opacity-40 bg-white">← Prev</button>
            <button onClick={() => setPage(p => Math.min(totalPages, p + 1))} disabled={page === totalPages}
              className="px-3 py-1 text-xs border border-gray-200 rounded-lg hover:bg-gray-50 disabled:opacity-40 bg-white">Next →</button>
          </div>
        </div>
      )}
    </div>
  )
}
