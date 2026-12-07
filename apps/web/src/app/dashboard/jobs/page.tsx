'use client'
import { useUser } from '@clerk/nextjs'
import React from 'react'
import { useState, useEffect, useCallback, useRef } from 'react'
import Spinner from '@/components/Spinner'

type Job = {
  id: string; type: string; status: string; message: string | null
  input_ref: Record<string, unknown> | null
  summary: Record<string, unknown> | null
  model_id?: string | null; model_name?: string | null; image_filename?: string | null
  pipeline_type?: string | null
  vector_filename?: string | null; input_image_id?: string | null
  created_at: string; started_at: string | null; finished_at: string | null
}
type JobOutput = {
  id: string; job_id: string; output_type: string; label: string; gcs_path: string
  file_size_bytes: number | null; is_visualizable: boolean; layer_type: string | null
  epsg: number | null; bbox: [number,number,number,number] | null
  download_url: string | null; view_url: string | null; tiles_url?: string | null
}

const PAGE_SIZE = 15

// ── Icons ────────────────────────────────────────────────────────────────────
const ChevronRightIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4"><path fillRule="evenodd" d="M8.22 5.22a.75.75 0 0 1 1.06 0l4.25 4.25a.75.75 0 0 1 0 1.06l-4.25 4.25a.75.75 0 0 1-1.06-1.06L11.94 10 8.22 6.28a.75.75 0 0 1 0-1.06Z" clipRule="evenodd"/></svg>
const RefreshIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4"><path fillRule="evenodd" d="M15.312 11.424a5.5 5.5 0 0 1-9.201 2.466l-.312-.311h2.433a.75.75 0 0 0 0-1.5H3.989a.75.75 0 0 0-.75.75v4.242a.75.75 0 0 0 1.5 0v-2.43l.31.31a7 7 0 0 0 11.712-3.138.75.75 0 0 0-1.449-.39Zm1.23-3.723a.75.75 0 0 0 .219-.53V2.929a.75.75 0 0 0-1.5 0V5.36l-.31-.31A7 7 0 0 0 3.239 8.188a.75.75 0 1 0 1.448.389A5.5 5.5 0 0 1 13.89 6.11l.311.31h-2.432a.75.75 0 0 0 0 1.5h4.243a.75.75 0 0 0 .53-.219Z" clipRule="evenodd"/></svg>
const EyeIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path d="M10 12.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5Z"/><path fillRule="evenodd" d="M.664 10.59a1.651 1.651 0 0 1 0-1.186A10.004 10.004 0 0 1 10 3c4.257 0 7.893 2.66 9.336 6.41.147.381.146.804 0 1.186A10.004 10.004 0 0 1 10 17c-4.257 0-7.893-2.66-9.336-6.41Z" clipRule="evenodd"/></svg>
const DownIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="M10 3a.75.75 0 0 1 .75.75v10.638l3.96-4.158a.75.75 0 1 1 1.08 1.04l-5.25 5.5a.75.75 0 0 1-1.08 0l-5.25-5.5a.75.75 0 1 1 1.08-1.04l3.96 4.158V3.75A.75.75 0 0 1 10 3Z" clipRule="evenodd"/></svg>
const TrashIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="M8.75 1A2.75 2.75 0 0 0 6 3.75v.443c-.795.077-1.584.176-2.365.298a.75.75 0 1 0 .23 1.482l.149-.022.841 10.518A2.75 2.75 0 0 0 7.596 19h4.807a2.75 2.75 0 0 0 2.742-2.53l.841-10.52.149.023a.75.75 0 0 0 .23-1.482A41.03 41.03 0 0 0 14 3.193V3.75A2.75 2.75 0 0 0 11.25 1h-2.5ZM10 4c.84 0 1.673.025 2.5.075V3.75c0-.69-.56-1.25-1.25-1.25h-2.5c-.69 0-1.25.56-1.25 1.25v.325C8.327 4.025 9.16 4 10 4ZM8.58 7.72a.75.75 0 0 0-1.5.06l.3 7.5a.75.75 0 1 0 1.5-.06l-.3-7.5Zm4.34.06a.75.75 0 1 0-1.5-.06l-.3 7.5a.75.75 0 1 0 1.5.06l.3-7.5Z" clipRule="evenodd"/></svg>
const StopIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path d="M5.25 3A2.25 2.25 0 0 0 3 5.25v9.5A2.25 2.25 0 0 0 5.25 17h9.5A2.25 2.25 0 0 0 17 14.75v-9.5A2.25 2.25 0 0 0 14.75 3h-9.5Z"/></svg>
const SpinIcon = () => <svg className="animate-spin w-3 h-3" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24"><circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"/><path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"/></svg>
const PhotoIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3 h-3"><path fillRule="evenodd" d="M1 5.25A2.25 2.25 0 0 1 3.25 3h13.5A2.25 2.25 0 0 1 19 5.25v9.5A2.25 2.25 0 0 1 16.75 17H3.25A2.25 2.25 0 0 1 1 14.75v-9.5Zm1.5 5.81v3.69c0 .414.336.75.75.75h13.5a.75.75 0 0 0 .75-.75v-2.69l-2.22-2.219a.75.75 0 0 0-1.06 0l-1.91 1.909.47.47a.75.75 0 1 1-1.06 1.06L6.53 8.091a.75.75 0 0 0-1.06 0l-2.97 2.97ZM12 7a1 1 0 1 1-2 0 1 1 0 0 1 2 0Z" clipRule="evenodd"/></svg>
const MapIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="M8.157 2.176a1.5 1.5 0 0 0-1.147 0l-4.084 1.69A1.5 1.5 0 0 0 2 5.25v10.877a1.5 1.5 0 0 0 2.074 1.386l3.51-1.452 4.26 1.763a1.5 1.5 0 0 0 1.146 0l4.083-1.69A1.5 1.5 0 0 0 18 14.75V3.872a1.5 1.5 0 0 0-2.073-1.386l-3.51 1.452-4.26-1.762ZM7.58 5a.75.75 0 0 1 .75.75v6.5a.75.75 0 0 1-1.5 0v-6.5A.75.75 0 0 1 7.58 5Zm5.59 2.75a.75.75 0 0 0-1.5 0v6.5a.75.75 0 0 0 1.5 0v-6.5Z" clipRule="evenodd"/></svg>
const AlertIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-[18px] h-[18px]"><path fillRule="evenodd" d="M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0Zm-8-5a.75.75 0 0 1 .75.75v4.5a.75.75 0 0 1-1.5 0v-4.5A.75.75 0 0 1 10 5Zm0 10a1 1 0 1 0 0-2 1 1 0 0 0 0 2Z" clipRule="evenodd"/></svg>
const ClockIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-[18px] h-[18px]"><path fillRule="evenodd" d="M10 18a8 8 0 1 0 0-16 8 8 0 0 0 0 16Zm.75-13a.75.75 0 0 0-1.5 0v5c0 .414.336.75.75.75h4a.75.75 0 0 0 0-1.5h-3.25V5Z" clipRule="evenodd"/></svg>
const ModelIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-[18px] h-[18px]"><path d="M10 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM6 11a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z"/><path d="M17 11a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z"/><path d="M3 15.5C3 13.567 5.239 12 8 12c.34 0 .672.024.994.07C8.373 12.85 8 13.86 8 15v.5A1.5 1.5 0 0 0 9.5 17h-5A1.5 1.5 0 0 1 3 15.5ZM17 15.5A1.5 1.5 0 0 1 15.5 17h-5A1.5 1.5 0 0 1 9 15.5v-.657C9 12.686 11.239 11 14 11s5 1.686 5 3.843v.657Z"/></svg>

const statusCfg: Record<string, { bg: string; text: string; dot: string }> = {
  queued:  { bg: 'bg-gray-100',  text: 'text-gray-600',  dot: 'bg-gray-400' },
  running: { bg: 'bg-blue-50',   text: 'text-blue-700',  dot: 'bg-blue-500' },
  done:    { bg: 'bg-[#F4F6F1]', text: 'text-[#4B6355]', dot: 'bg-[#8FAE96]' },
  failed:  { bg: 'bg-red-50',    text: 'text-red-700',   dot: 'bg-red-500' },
}
const cardIconCfg: Record<string, { bg: string; fg: string }> = {
  queued:  { bg: 'bg-gray-100',   fg: 'text-gray-400' },
  running: { bg: 'bg-blue-50',    fg: 'text-blue-600' },
  done:    { bg: 'bg-[#F4F6F1]',  fg: 'text-[#4B6355]' },
  failed:  { bg: 'bg-red-50',     fg: 'text-red-500' },
}

const typeLabel: Record<string, string> = {
  raster_ingest: 'Raster ingest', vector_ingest: 'Vector ingest',
  raster_transform: 'Image transform', vector_transform: 'Vector transform',
  ml_inference: 'Running AI', model_run: 'Running AI', delete: 'Delete',
}
const typeGroup: Record<string, string> = {
  raster_ingest: 'rasters', raster_transform: 'rasters',
  vector_ingest: 'vectors', vector_transform: 'vectors',
  model_run: 'models', ml_inference: 'models', delete: 'rasters',
}
const groups = [
  { key: 'models',  label: 'AI Jobs',  defaultOpen: true },
  { key: 'rasters', label: 'Images',   defaultOpen: false },
  { key: 'vectors', label: 'Vectors',  defaultOpen: false },
]
const outputIcon: Record<string, React.ReactNode> = {
  raster_cog: <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="M1 5.25A2.25 2.25 0 0 1 3.25 3h13.5A2.25 2.25 0 0 1 19 5.25v9.5A2.25 2.25 0 0 1 16.75 17H3.25A2.25 2.25 0 0 1 1 14.75v-9.5Zm1.5 5.81v3.69c0 .414.336.75.75.75h13.5a.75.75 0 0 0 .75-.75v-2.69l-2.22-2.219a.75.75 0 0 0-1.06 0l-1.91 1.909.47.47a.75.75 0 1 1-1.06 1.06L6.53 8.091a.75.75 0 0 0-1.06 0l-2.97 2.97ZM12 7a1 1 0 1 1-2 0 1 1 0 0 1 2 0Z" clipRule="evenodd"/></svg>,
  geojson:    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="M9.69 18.933l.003.001C9.89 19.02 10 19 10 19s.11.02.308-.066l.002-.001.006-.003.018-.008a5.741 5.741 0 0 0 .281-.14c.186-.096.446-.24.757-.433.62-.384 1.445-.966 2.274-1.765C15.302 14.988 17 12.493 17 9A7 7 0 1 0 3 9c0 3.492 1.698 5.988 3.355 7.584a13.731 13.731 0 0 0 2.273 1.765 11.842 11.842 0 0 0 .788.472l.018.008.006.003ZM10 11.25a2.25 2.25 0 1 0 0-4.5 2.25 2.25 0 0 0 0 4.5Z" clipRule="evenodd"/></svg>,
  shapefile:  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path d="M2 3a1 1 0 0 0-1 1v1a1 1 0 0 0 1 1h16a1 1 0 0 0 1-1V4a1 1 0 0 0-1-1H2Z"/><path fillRule="evenodd" d="M2 7.5h16l-.811 7.71a2 2 0 0 1-1.99 1.79H4.802a2 2 0 0 1-1.99-1.79L2 7.5ZM7 11a1 1 0 0 1 1-1h4a1 1 0 1 1 0 2H8a1 1 0 0 1-1-1Z" clipRule="evenodd"/></svg>,
}

function fmtBytes(b: number | null) {
  if (!b) return '—'
  if (b > 1e6) return (b / 1e6).toFixed(1) + ' MB'
  return (b / 1e3).toFixed(0) + ' KB'
}
function fmtDate(iso: string | null) {
  if (!iso) return '—'
  return new Date(iso).toLocaleString()
}
function fmtDuration(start: string | null, end: string | null) {
  if (!start || !end) return '—'
  const ms = new Date(end).getTime() - new Date(start).getTime()
  return ms < 60000 ? `${(ms / 1000).toFixed(0)}s` : `${(ms / 60000).toFixed(1)}m`
}
function extractProgress(msg: string | null, status: string) {
  if (status === 'done') return '100%'
  if (status === 'failed' || status === 'queued') return null
  if (!msg) return null
  const m = msg.match(/(\d+)%/)
  return m ? `${m[1]}%` : null
}

// Some pipelines run multiple sequential phases (e.g. "[1/2] Inference —
// 95%" then "[2/2] Counting — 0%") — without surfacing the phase, that
// looks like progress went backwards instead of moving to a new stage.
function extractStage(msg: string | null) {
  if (!msg) return null
  const m = msg.match(/^\[(\d+)\/(\d+)\]\s*([^—-]+)/)
  return m ? { step: m[1], total: m[2], label: m[3].trim() } : null
}

// ── Outputs strip — always visible on a done AI job's card, no expand needed ──
function OutputsStrip({ jobId, clerkId, api, imageId, jobSummary, jobLabel, modelId, onDelete, deleting }: {
  jobId: string; clerkId: string; api: string; imageId?: string | null
  jobSummary?: Record<string, unknown> | null; jobLabel?: string; modelId?: string | null
  onDelete?: () => void; deleting?: boolean
}) {
  const [outputs, setOutputs] = useState<JobOutput[] | null>(null)
  const [loadingMap, setLoadingMap] = useState(false)
  const [downloadingAll, setDownloadingAll] = useState(false)
  const [expanded, setExpanded] = useState(false)

  useEffect(() => {
    let cancelled = false
    fetch(`${api}/jobs/${jobId}/outputs?clerk_id=${clerkId}`)
      .then(r => r.json()).then(d => { if (!cancelled) setOutputs(d.outputs || []) }).catch(() => { if (!cancelled) setOutputs([]) })
    return () => { cancelled = true }
  }, [jobId, clerkId, api])

  async function viewAllOnMap() {
    setLoadingMap(true)
    try {
      const summaryBbox = jobSummary?.bbox as [number,number,number,number] | undefined
      // The map's download button should always offer the shapefile, never
      // the geojson/tiles output it's attached to — geojson doesn't scale
      // (some models produce 200k+ features) and tiles have no single file
      // at all, so the shapefile is the only thing worth downloading here.
      const shapefileOutput = (outputs || []).find(o => o.output_type === 'shapefile')
      const newEntries = (outputs || [])
        .filter(o => o.is_visualizable && (o.view_url || o.tiles_url))
        .map(o => ({
          id: o.id, name: o.label,
          type: o.layer_type === 'vector_tiles' ? 'tiles' : o.layer_type,
          output_type: o.output_type,
          cog_url: o.layer_type === 'raster' ? o.view_url : undefined,
          geojson_url: o.layer_type === 'vector' ? o.view_url : undefined,
          tiles_url: o.layer_type === 'vector_tiles' ? o.tiles_url : undefined,
          epsg: o.epsg,
          bbox: o.bbox ?? summaryBbox ?? null,
          opacity: 0.85, visible: true,
          image_id: imageId,
          model_id: modelId,
          download_url: shapefileOutput?.download_url ?? o.download_url,
        }))
      sessionStorage.setItem('ml_outputs', JSON.stringify(newEntries))
      sessionStorage.setItem('ml_outputs_pending', '1')
      if (jobLabel) sessionStorage.setItem('ml_outputs_job_label', jobLabel)
      else sessionStorage.removeItem('ml_outputs_job_label')
      window.location.href = '/dashboard/map'
    } catch (e) { console.error(e); setLoadingMap(false) }
  }

  async function downloadAll() {
    // Firing multiple a.click() downloads in a loop — even staggered with
    // setTimeout — only reliably gets the first one past the browser: Chrome
    // specifically blocks/prompts for every automatic download after the
    // first one in a tab, regardless of timing. The only approach that
    // survives that is a single download: fetch every file's bytes and
    // bundle them into one zip client-side (the bucket's CORS policy
    // already allows cross-origin GET reads).
    const targets = (outputs || []).filter(o => o.download_url)
    if (targets.length === 0) return
    if (targets.length === 1) { downloadOne(targets[0]); return }

    setDownloadingAll(true)
    try {
      const JSZip = (await import('jszip')).default
      const zip = new JSZip()
      const used = new Set<string>()
      await Promise.all(targets.map(async o => {
        const res = await fetch(o.download_url!)
        if (!res.ok) return
        const blob = await res.blob()
        let filename = o.gcs_path.split('/').pop() || `${o.label}.bin`
        if (used.has(filename)) filename = `${o.id.slice(0, 8)}_${filename}`
        used.add(filename)
        zip.file(filename, blob)
      }))
      const content = await zip.generateAsync({ type: 'blob' })
      const url = URL.createObjectURL(content)
      const a = document.createElement('a')
      a.href = url
      // Prefer the image/model name over the job's UUID — a client with
      // several downloaded zips can't tell them apart by "job_a3f9c2d1.zip".
      const safeLabel = (jobLabel || '')
        .replace(/[\\/:*?"<>|]/g, '')
        .replace(/\s+—\s+/g, '_').replace(/\s+/g, '_')
        .slice(0, 80)
      a.download = safeLabel ? `${safeLabel}_${jobId.slice(0, 8)}.zip` : `timbermap_job_${jobId.slice(0, 8)}.zip`
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
    } catch (e) {
      console.error('Download all failed', e)
    } finally {
      setDownloadingAll(false)
    }
  }

  function downloadOne(o: JobOutput) {
    if (!o.download_url) return
    const a = document.createElement('a')
    a.href = o.download_url
    a.download = ''
    document.body.appendChild(a)
    a.click()
    a.remove()
  }

  if (outputs === null) return (
    <div className="px-5 py-3 border-t border-gray-100 flex items-center gap-2 text-xs text-gray-400">
      <SpinIcon />Loading outputs...
    </div>
  )
  // A done job with zero outputs (model found nothing) still needs to stay
  // deletable — the kebab menu is hidden for done AI jobs (this strip is
  // meant to be the one place for that), so this strip must render at least
  // the delete button rather than disappearing entirely.
  if (outputs.length === 0 && !onDelete) return null

  // A vector_tiles output (e.g. the count grid) has no view_url — it's
  // rendered via tiles_url instead — so this must accept either, or a job
  // whose only visualizable output is a tiled grid loses its "View on map"
  // button entirely.
  const visualizable = outputs.filter(o => o.is_visualizable && (o.view_url || o.tiles_url))
  const downloadable  = outputs.filter(o => o.download_url)
  const totalBytes = outputs.reduce((sum, o) => sum + (o.file_size_bytes || 0), 0)

  return (
    <div className="border-t border-gray-100 bg-gray-50/60">
      {/* Collapsed by default — a job list with several done jobs otherwise
          turns into a wall of file chips; the summary + primary actions are
          all most people need without expanding. */}
      <div className="px-5 py-3 flex items-center gap-2.5 flex-wrap">
        {outputs.length > 0 && (
          <button onClick={() => setExpanded(e => !e)}
            className="inline-flex items-center gap-1.5 text-xs text-gray-500 hover:text-gray-700 font-medium">
            <span className={`text-gray-400 transition-transform duration-150 ${expanded ? 'rotate-90' : ''}`}><ChevronRightIcon /></span>
            {outputs.length} output{outputs.length === 1 ? '' : 's'} · {fmtBytes(totalBytes)}
          </button>
        )}
        <div className="flex items-center gap-2 ml-auto">
          {downloadable.length > 0 && (
            <button onClick={downloadAll} disabled={downloadingAll}
              className="inline-flex items-center gap-1.5 text-xs px-3 py-1.5 border border-gray-200 text-gray-600 rounded-lg hover:bg-gray-100 transition-colors font-medium disabled:opacity-50">
              {downloadingAll ? <SpinIcon /> : <DownIcon />}
              {downloadingAll ? 'Zipping...' : 'Download all'}
            </button>
          )}
          {visualizable.length > 0 && (
            <button onClick={viewAllOnMap} disabled={loadingMap}
              className="inline-flex items-center gap-1.5 text-xs px-3 py-1.5 bg-[#4B6355] text-white rounded-lg hover:bg-[#405448] transition-colors font-medium disabled:opacity-50">
              {loadingMap ? <SpinIcon /> : <EyeIcon />}
              {loadingMap ? 'Loading...' : 'View on map'}
            </button>
          )}
          {onDelete && (
            <button onClick={onDelete} disabled={deleting} title="Delete job"
              className="inline-flex items-center justify-center w-8 h-8 rounded-lg border border-gray-200 text-gray-400 hover:text-red-500 hover:border-red-200 hover:bg-red-50 transition-colors disabled:opacity-50 flex-shrink-0">
              {deleting ? <SpinIcon /> : <TrashIcon />}
            </button>
          )}
        </div>
      </div>

      {expanded && (
        <div className="px-5 pb-3.5 flex items-center gap-2.5 flex-wrap">
          {outputs.map(o => (
            <div key={o.id} className="inline-flex items-center gap-2 bg-white border border-gray-100 rounded-xl pl-3 pr-1.5 py-1.5 text-xs text-gray-600">
              <span className="text-[#8FAE96]">{outputIcon[o.output_type] || <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path d="M3 3.5A1.5 1.5 0 0 1 4.5 2h6.879a1.5 1.5 0 0 1 1.06.44l4.122 4.12A1.5 1.5 0 0 1 17 7.622V16.5a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 16.5v-13Z"/></svg>}</span>
              <span className="font-medium text-gray-700">{o.label}</span>
              <span className="text-gray-400">· {fmtBytes(o.file_size_bytes)}</span>
              {!!o.download_url && (
                <button onClick={() => downloadOne(o)} title={`Download ${o.label}`}
                  className="flex items-center justify-center w-6 h-6 rounded-lg text-gray-400 hover:text-[#4B6355] hover:bg-[#F4F6F1] transition-colors">
                  <DownIcon />
                </button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// ── Kebab menu — Cancel/Delete, one click away on purpose (destructive) ───────
function JobKebabMenu({ job, cancelling, deleting, onCancel, onDelete }: {
  job: Job; cancelling: boolean; deleting: boolean; onCancel: () => void; onDelete: () => void
}) {
  const [open, setOpen] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  const isActive = job.status === 'running' || job.status === 'queued'

  useEffect(() => {
    if (!open) return
    function onClickOutside(e: MouseEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) { setOpen(false); setConfirming(false) }
    }
    document.addEventListener('mousedown', onClickOutside)
    return () => document.removeEventListener('mousedown', onClickOutside)
  }, [open])

  return (
    <div className="relative" ref={ref}>
      <button onClick={() => setOpen(o => !o)}
        className="w-7 h-7 flex items-center justify-center rounded-lg border border-gray-200 bg-white text-gray-500 hover:text-gray-700 hover:bg-gray-100 transition-colors"
        title="More actions">
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4">
          <path d="M10 3a1.5 1.5 0 1 1 0 3 1.5 1.5 0 0 1 0-3Zm0 5.5a1.5 1.5 0 1 1 0 3 1.5 1.5 0 0 1 0-3Zm0 5.5a1.5 1.5 0 1 1 0 3 1.5 1.5 0 0 1 0-3Z"/>
        </svg>
      </button>
      {open && (
        <div className="absolute right-0 top-8 z-10 bg-white border border-gray-100 rounded-xl shadow-lg py-1 w-44">
          {isActive ? (
            !confirming ? (
              <button onClick={() => setConfirming(true)}
                className="w-full text-left px-3 py-2 text-xs text-[#4B6355] hover:bg-[#F4F6F1] flex items-center gap-2">
                <StopIcon />Cancel job
              </button>
            ) : (
              <button onClick={onCancel} disabled={cancelling}
                className="w-full text-left px-3 py-2 text-xs text-white bg-[#4B6355] hover:bg-[#405448] flex items-center gap-2 disabled:opacity-50">
                {cancelling ? <SpinIcon /> : <StopIcon />}{cancelling ? 'Cancelling...' : 'Confirm cancel'}
              </button>
            )
          ) : (
            // Delete opens the card's own confirmation modal instead of a
            // second inline step here — one confirmation, not two.
            <button onClick={() => { onDelete(); setOpen(false) }}
              className="w-full text-left px-3 py-2 text-xs text-gray-500 hover:text-red-600 hover:bg-red-50 flex items-center gap-2">
              <TrashIcon />Delete job
            </button>
          )}
        </div>
      )}
    </div>
  )
}

// ── Job card ──────────────────────────────────────────────────────────────────
function JobCard({ job, clerkId, api, onRefresh, isHighlighted, selected, onToggleSelect }: {
  job: Job; clerkId: string; api: string; onRefresh: () => void; isHighlighted?: boolean
  selected?: boolean; onToggleSelect?: () => void
}) {
  const [cancelling, setCancelling] = useState(false)
  const [deleting, setDeleting]     = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const isML  = job.type === 'ml_inference' || job.type === 'model_run'
  const isActive = job.status === 'running' || job.status === 'queued'
  const cfg    = statusCfg[job.status] || statusCfg.queued
  const iconCfg = cardIconCfg[job.status] || cardIconCfg.queued
  const progress = extractProgress(job.message, job.status)
  const stage = job.status === 'running' ? extractStage(job.message) : null

  const inputName = job.image_filename
    || (job.input_ref?.filename as string)
    || (job.input_ref?.gcs_path
        ? (job.input_ref.gcs_path as string).split('/').pop()
        : null)
    || null
  const vectorName = job.vector_filename || null
  const jobTypeLabel = isML && job.model_name ? job.model_name : typeLabel[job.type] || job.type
  const jobLabel = inputName ? `${jobTypeLabel} — ${inputName}` : jobTypeLabel

  async function handleCancel() {
    setCancelling(true)
    try { await fetch(`${api}/jobs/${job.id}/cancel?clerk_id=${clerkId}`, { method: 'POST' }); onRefresh() }
    catch (e) { console.error(e) } finally { setCancelling(false) }
  }

  async function handleDelete() {
    setDeleting(true)
    try {
      const outRes = await fetch(`${api}/jobs/${job.id}/outputs?clerk_id=${clerkId}`)
      const outData = outRes.ok ? await outRes.json() : { outputs: [] }
      await fetch(`${api}/jobs/${job.id}?clerk_id=${clerkId}`, { method: 'DELETE' })
      const existing = JSON.parse(sessionStorage.getItem('ml_outputs') || '[]')
      const outputIds = (outData.outputs || []).map((o: JobOutput) => o.id)
      sessionStorage.setItem('ml_outputs', JSON.stringify(
        existing.filter((e: { id: string }) => !outputIds.includes(e.id))
      ))
      onRefresh()
    } catch (e) { console.error(e) } finally { setDeleting(false); setConfirmDelete(false) }
  }

  const cardIcon = job.status === 'failed' ? <AlertIcon />
    : job.status === 'queued' ? <ClockIcon />
    : isML ? <ModelIcon />
    : <PhotoIcon />

  return (
    <div className={`bg-white rounded-2xl border shadow-sm overflow-hidden transition-colors duration-700 ${isHighlighted ? 'border-[#D8E3D2] bg-[#F4F6F1]/40' : selected ? 'border-[#8FAE96] bg-[#F4F9F9]/40' : 'border-gray-100'}`}>
      {/* Confirm delete modal — one confirmation, whether triggered from the
          kebab or the icon button in the outputs strip below. */}
      {confirmDelete && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm p-4" onClick={() => !deleting && setConfirmDelete(false)}>
          <div className="bg-white rounded-2xl w-full max-w-sm p-6 shadow-xl" onClick={e => e.stopPropagation()}>
            <div className="w-10 h-10 rounded-full bg-red-50 flex items-center justify-center mx-auto mb-4 text-red-500">
              <TrashIcon />
            </div>
            <h3 className="font-semibold text-gray-900 text-center mb-1">Delete job?</h3>
            <p className="text-sm text-gray-500 text-center mb-3">This will permanently delete:</p>
            <p className="text-sm font-medium text-gray-700 text-center mb-6 bg-gray-50 px-3 py-2 rounded-lg truncate">{jobLabel}</p>
            <div className="flex gap-3">
              <button onClick={() => setConfirmDelete(false)} disabled={deleting}
                className="flex-1 px-4 py-2.5 border border-gray-200 text-gray-600 rounded-xl text-sm hover:bg-gray-50 transition-colors disabled:opacity-50">
                Cancel
              </button>
              <button onClick={handleDelete} disabled={deleting}
                className="flex-1 px-4 py-2.5 bg-red-500 text-white rounded-xl text-sm hover:bg-red-600 transition-colors font-medium disabled:opacity-50 flex items-center justify-center gap-2">
                {deleting ? <><SpinIcon />Deleting...</> : 'Delete permanently'}
              </button>
            </div>
          </div>
        </div>
      )}
      {/* Top row */}
      <div className="flex items-center gap-3.5 px-5 py-4">
        {onToggleSelect && !isActive && (
          <input type="checkbox" checked={!!selected} onChange={onToggleSelect}
            title="Select job"
            className="w-4 h-4 rounded border-gray-300 text-[#4B6355] focus:ring-[#4B6355] flex-shrink-0 cursor-pointer" />
        )}
        <span className={`w-10 h-10 rounded-xl flex items-center justify-center flex-shrink-0 ${iconCfg.bg} ${iconCfg.fg}`}>
          {cardIcon}
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold text-gray-900 truncate">
            {jobTypeLabel}
          </p>
          {(inputName || vectorName) && (
            <div className="flex items-center gap-2 flex-wrap mt-0.5">
              {inputName && (
                <span className="inline-flex items-center gap-1 text-xs text-gray-500">
                  <span className="text-gray-300"><PhotoIcon /></span>
                  <span className="truncate max-w-[220px]">{inputName}</span>
                </span>
              )}
              {vectorName && (
                <span className="inline-flex items-center gap-1 text-xs text-gray-400">
                  <span>📐</span>
                  <span className="truncate max-w-[220px]">{vectorName}</span>
                </span>
              )}
            </div>
          )}
        </div>
        <div className="text-right flex-shrink-0 flex items-start gap-1">
          <div>
            <span className={`inline-flex items-center gap-1.5 text-xs px-2.5 py-1 rounded-full font-medium ${cfg.bg} ${cfg.text}`}>
              {job.status === 'running' ? <SpinIcon /> : <span className={`w-1.5 h-1.5 rounded-full ${cfg.dot}`} />}
              {job.status}
            </span>
            <p className="text-xs text-gray-400 mt-1.5">
              {fmtDate(job.created_at)}
              {job.status === 'done' && job.started_at && job.finished_at && ` · ${fmtDuration(job.started_at, job.finished_at)}`}
            </p>
          </div>
          {/* Done AI jobs get their own visible "Delete job" button below,
              next to Download all / View on map — showing this menu too
              would just be a second, redundant way to do the same thing. */}
          {!(isML && job.status === 'done') && (
            <JobKebabMenu job={job} cancelling={cancelling} deleting={deleting} onCancel={handleCancel} onDelete={() => setConfirmDelete(true)} />
          )}
        </div>
      </div>

      {/* Running: stage + progress */}
      {job.status === 'running' && progress && (
        <div className="px-5 pb-4">
          {stage && (
            <p className="text-[10px] font-semibold uppercase tracking-wide text-gray-400 mb-1.5">
              {stage.label} ({stage.step}/{stage.total})
            </p>
          )}
          <div className="flex items-center gap-2.5">
            <div className="flex-1 h-1.5 bg-gray-100 rounded-full overflow-hidden">
              <div className="h-full bg-gradient-to-r from-[#8FAE96] to-[#4B6355] rounded-full transition-all" style={{ width: progress }} />
            </div>
            <span className="text-xs text-gray-500 font-mono flex-shrink-0">{progress}</span>
          </div>
        </div>
      )}

      {/* Failed: full error message, not truncated */}
      {job.status === 'failed' && job.message && (
        <div className="px-5 pb-4">
          <p className="text-xs text-red-600 bg-red-50 rounded-xl px-3.5 py-2.5 leading-relaxed">{job.message}</p>
        </div>
      )}

      {/* Outputs — always visible for a done AI job, no click needed */}
      {isML && job.status === 'done' && (
        <OutputsStrip jobId={job.id} clerkId={clerkId} api={api} imageId={job.input_image_id} jobSummary={job.summary} jobLabel={jobLabel} modelId={job.model_id} onDelete={() => setConfirmDelete(true)} deleting={deleting} />
      )}
    </div>
  )
}

// ── Compact queue row — full JobCard chrome is overkill for "waiting" ─────────
function QueueRow({ job, position, clerkId, api, onRefresh }: {
  job: Job; position: number; clerkId: string; api: string; onRefresh: () => void
}) {
  const [cancelling, setCancelling] = useState(false)
  const isML = job.type === 'ml_inference' || job.type === 'model_run'
  const inputName = job.image_filename
    || (job.input_ref?.filename as string)
    || (job.input_ref?.gcs_path ? (job.input_ref.gcs_path as string).split('/').pop() : null)
    || job.vector_filename || null
  const jobTypeLabel = isML && job.model_name ? job.model_name : typeLabel[job.type] || job.type

  async function handleCancel() {
    setCancelling(true)
    try { await fetch(`${api}/jobs/${job.id}/cancel?clerk_id=${clerkId}`, { method: 'POST' }); onRefresh() }
    catch (e) { console.error(e) } finally { setCancelling(false) }
  }

  return (
    <div className="flex items-center gap-3 border border-gray-100 rounded-xl px-4 py-2.5 mb-2 bg-white">
      <span className="text-xs font-bold text-[#4B6355] tabular-nums w-4">{position}</span>
      <ClockIcon />
      <span className="text-xs text-gray-700 font-medium truncate">{jobTypeLabel}</span>
      {inputName && <span className="text-xs text-gray-400 truncate">— {inputName}</span>}
      <span className="ml-auto flex-shrink-0">
        <JobKebabMenu job={job} cancelling={cancelling} deleting={false} onCancel={handleCancel} onDelete={() => {}} />
      </span>
    </div>
  )
}

// ── Status-tiered list — Running → Queue → Done, within one type tab ──────────
function StatusSections({ jobs, clerkId, api, onRefresh, highlighted, selected, setSelected }: {
  jobs: Job[]; clerkId: string; api: string; onRefresh: () => void; highlighted: Set<string>
  selected: Set<string>; setSelected: React.Dispatch<React.SetStateAction<Set<string>>>
}) {
  const [donePage, setDonePage] = useState(1)
  const running = jobs.filter(j => j.status === 'running')
  const queued  = jobs.filter(j => j.status === 'queued')
  const finished = jobs.filter(j => j.status === 'done' || j.status === 'failed')
  const totalPages = Math.ceil(finished.length / PAGE_SIZE)
  const pagedFinished = finished.slice((donePage - 1) * PAGE_SIZE, donePage * PAGE_SIZE)
  const allPagedSelected = pagedFinished.length > 0 && pagedFinished.every(j => selected.has(j.id))

  function toggleOne(id: string) {
    setSelected(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id); else next.add(id)
      return next
    })
  }

  function toggleAllPaged() {
    setSelected(prev => {
      const next = new Set(prev)
      if (allPagedSelected) pagedFinished.forEach(j => next.delete(j.id))
      else pagedFinished.forEach(j => next.add(j.id))
      return next
    })
  }

  if (jobs.length === 0) return (
    <div className="bg-white rounded-2xl border-2 border-dashed border-gray-200 p-12 text-center">
      <p className="text-gray-400 text-sm">No jobs here</p>
    </div>
  )

  return (
    <div>
      {running.length > 0 && (
        <div className="mb-5">
          <p className="text-xs font-semibold uppercase tracking-wide text-gray-400 mb-2.5">Running now · {running.length}</p>
          <div className="flex flex-col gap-3">
            {running.map(job => <JobCard key={job.id} job={job} clerkId={clerkId} api={api} onRefresh={onRefresh} isHighlighted={highlighted.has(job.id)} />)}
          </div>
        </div>
      )}
      {queued.length > 0 && (
        <div className="mb-5">
          <p className="text-xs font-semibold uppercase tracking-wide text-gray-400 mb-2.5">In queue · {queued.length}</p>
          {queued.map((job, i) => <QueueRow key={job.id} job={job} position={i + 1} clerkId={clerkId} api={api} onRefresh={onRefresh} />)}
        </div>
      )}
      {finished.length > 0 && (
        <div>
          <div className="flex items-center gap-2 mb-2.5">
            <input type="checkbox" checked={allPagedSelected} onChange={toggleAllPaged}
              title="Select all on this page"
              className="w-4 h-4 rounded border-gray-300 text-[#4B6355] focus:ring-[#4B6355] cursor-pointer" />
            <p className="text-xs font-semibold uppercase tracking-wide text-gray-400">Completed · {finished.length}</p>
          </div>
          <div className="flex flex-col gap-3">
            {pagedFinished.map(job => (
              <JobCard key={job.id} job={job} clerkId={clerkId} api={api} onRefresh={onRefresh} isHighlighted={highlighted.has(job.id)}
                selected={selected.has(job.id)} onToggleSelect={() => toggleOne(job.id)} />
            ))}
          </div>
          {totalPages > 1 && (
            <div className="flex items-center justify-between px-1 py-3">
              <p className="text-xs text-gray-400">{finished.length} jobs · page {donePage} of {totalPages}</p>
              <div className="flex gap-1">
                <button onClick={() => setDonePage(p => Math.max(1, p - 1))} disabled={donePage === 1}
                  className="px-3 py-1 text-xs border border-gray-200 rounded-lg hover:bg-gray-50 disabled:opacity-40 bg-white">← Prev</button>
                <button onClick={() => setDonePage(p => Math.min(totalPages, p + 1))} disabled={donePage === totalPages}
                  className="px-3 py-1 text-xs border border-gray-200 rounded-lg hover:bg-gray-50 disabled:opacity-40 bg-white">Next →</button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

// ── Table view — one row per output file, for scanning many jobs at once ──────
function JobsTable({ jobs, clerkId, api }: { jobs: Job[]; clerkId: string; api: string }) {
  const [outputsByJob, setOutputsByJob] = useState<Record<string, JobOutput[]>>({})
  const doneMLJobs = jobs.filter(j => (j.type === 'ml_inference' || j.type === 'model_run') && j.status === 'done')

  useEffect(() => {
    let cancelled = false
    Promise.all(doneMLJobs.map(j =>
      fetch(`${api}/jobs/${j.id}/outputs?clerk_id=${clerkId}`)
        .then(r => r.json()).then(d => ({ id: j.id, outputs: d.outputs || [] }))
        .catch(() => ({ id: j.id, outputs: [] }))
    )).then(results => {
      if (cancelled) return
      const map: Record<string, JobOutput[]> = {}
      results.forEach(r => { map[r.id] = r.outputs })
      setOutputsByJob(map)
    })
    return () => { cancelled = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobs.map(j => j.id).join(','), clerkId, api])

  function downloadOne(o: JobOutput) {
    if (!o.download_url) return
    const a = document.createElement('a')
    a.href = o.download_url; a.download = ''
    document.body.appendChild(a); a.click(); a.remove()
  }

  const rows: { job: Job; output: JobOutput | null }[] = []
  jobs.forEach(j => {
    const outs = outputsByJob[j.id]
    if ((j.type === 'ml_inference' || j.type === 'model_run') && j.status === 'done') {
      if (outs === undefined) { rows.push({ job: j, output: null }); return }
      if (outs.length === 0) { rows.push({ job: j, output: null }); return }
      outs.forEach(o => rows.push({ job: j, output: o }))
    } else {
      rows.push({ job: j, output: null })
    }
  })

  const inputNameOf = (j: Job) => j.image_filename
    || (j.input_ref?.filename as string)
    || (j.input_ref?.gcs_path ? (j.input_ref.gcs_path as string).split('/').pop() : null)
    || j.vector_filename || '—'

  return (
    <div className="bg-white rounded-2xl border border-gray-100 shadow-sm overflow-hidden mb-5">
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="border-b border-gray-100 text-left text-gray-400 uppercase tracking-wide">
              <th className="px-4 py-2.5 font-medium">Job</th>
              <th className="px-4 py-2.5 font-medium">Input</th>
              <th className="px-4 py-2.5 font-medium">Output</th>
              <th className="px-4 py-2.5 font-medium">Size</th>
              <th className="px-4 py-2.5 font-medium">Status</th>
              <th className="px-4 py-2.5 font-medium">Date</th>
              <th className="px-4 py-2.5 font-medium text-right">—</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => {
              const cfg = statusCfg[r.job.status] || statusCfg.queued
              const jobTypeLabel = (r.job.type === 'ml_inference' || r.job.type === 'model_run') && r.job.model_name
                ? r.job.model_name : typeLabel[r.job.type] || r.job.type
              return (
                <tr key={`${r.job.id}-${r.output?.id || i}`} className="border-b border-gray-50 last:border-0 hover:bg-gray-50/60">
                  <td className="px-4 py-2.5 text-gray-700 font-medium whitespace-nowrap">{jobTypeLabel}</td>
                  <td className="px-4 py-2.5 text-gray-500 max-w-[180px] truncate">{inputNameOf(r.job)}</td>
                  <td className="px-4 py-2.5 text-gray-600">
                    {r.output ? r.output.label
                      : r.job.status === 'done' ? <span className="text-gray-300">no outputs</span>
                      : <span className="text-gray-300">—</span>}
                  </td>
                  <td className="px-4 py-2.5 text-gray-400 whitespace-nowrap">{r.output ? fmtBytes(r.output.file_size_bytes) : '—'}</td>
                  <td className="px-4 py-2.5">
                    <span className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full font-medium ${cfg.bg} ${cfg.text}`}>
                      <span className={`w-1.5 h-1.5 rounded-full ${cfg.dot}`} />{r.job.status}
                    </span>
                  </td>
                  <td className="px-4 py-2.5 text-gray-400 whitespace-nowrap">{fmtDate(r.job.created_at)}</td>
                  <td className="px-4 py-2.5 text-right">
                    {r.output?.download_url && (
                      <button onClick={() => downloadOne(r.output!)} title={`Download ${r.output!.label}`}
                        className="inline-flex items-center justify-center w-6 h-6 rounded-lg text-gray-400 hover:text-[#4B6355] hover:bg-[#F4F6F1] transition-colors">
                        <DownIcon />
                      </button>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

// ── Main ──────────────────────────────────────────────────────────────────────
export default function JobsPage() {
  const { user, isLoaded } = useUser()
  const [jobs, setJobs]         = useState<Job[]>([])
  const [loading, setLoading]   = useState(true)
  const [confirmAll, setConfirmAll] = useState(false)
  const [deletingAll, setDeletingAll] = useState(false)
  const [statusFilter, setStatusFilter] = useState<string>('all')
  const [modelFilter, setModelFilter]   = useState<string>('all')
  const [viewMode, setViewMode] = useState<'cards' | 'table'>('cards')
  const [activeTab, setActiveTab] = useState<string>('models')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [confirmBulk, setConfirmBulk] = useState(false)
  const [bulkDeleting, setBulkDeleting] = useState(false)
  const prevStatusRef  = useRef<Record<string, string>>({})
  const highlightTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const [highlighted, setHighlighted] = useState<Set<string>>(new Set())
  const API = process.env.NEXT_PUBLIC_API_URL || 'https://timbermap-api-tjrp7tcqaa-uc.a.run.app'

  const fetchJobs = useCallback(async (signal?: AbortSignal) => {
    if (!isLoaded || !user) { setLoading(false); return }
    try {
      const res = await fetch(`${API}/jobs/${user.id}`, { signal })
      if (!res.ok) throw new Error(`HTTP ${res.status}`)
      const data = await res.json()
      const newJobs: Job[] = data.jobs || []
      const changed = new Set<string>()
      newJobs.forEach(j => {
        const prev = prevStatusRef.current[j.id]
        if (prev !== undefined && prev !== j.status) changed.add(j.id)
        prevStatusRef.current[j.id] = j.status
      })
      setJobs(newJobs)
      if (changed.size > 0) {
        if (highlightTimer.current) clearTimeout(highlightTimer.current)
        setHighlighted(changed)
        highlightTimer.current = setTimeout(() => setHighlighted(new Set()), 1500)
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === 'AbortError') return
    } finally { setLoading(false) }
  }, [user, isLoaded, API])

  useEffect(() => {
    if (!isLoaded || !user) return
    const ctrl = new AbortController()
    fetchJobs(ctrl.signal)
    const t = setInterval(() => fetchJobs(ctrl.signal), 5000)
    return () => { ctrl.abort(); clearInterval(t) }
  }, [user, isLoaded, fetchJobs])

  // Selection is tied to what's currently on screen — a job selected under
  // one tab/filter has no meaning once you switch away from it.
  useEffect(() => { setSelected(new Set()) }, [activeTab, statusFilter, modelFilter])

  async function handleBulkDelete() {
    if (!user) return
    setBulkDeleting(true)
    try {
      await Promise.all(Array.from(selected).map(id =>
        fetch(`${API}/jobs/${id}?clerk_id=${user.id}`, { method: 'DELETE' }).catch(() => {})
      ))
      setSelected(new Set())
      await fetchJobs()
    } finally {
      setBulkDeleting(false)
      setConfirmBulk(false)
    }
  }

  async function handleDeleteAll() {
    if (!user) return
    setDeletingAll(true)
    try {
      await Promise.all(jobs.map(j =>
        fetch(`${API}/jobs/${j.id}?clerk_id=${user.id}`, { method: 'DELETE' }).catch(() => {})
      ))
      sessionStorage.removeItem('ml_outputs')
      sessionStorage.removeItem('ml_outputs_pending')
      await fetchJobs()
    } finally {
      setDeletingAll(false)
      setConfirmAll(false)
    }
  }

  const modelOptions = Array.from(new Set(jobs.map(j => j.model_name).filter(Boolean))) as string[]

  const filteredJobs = jobs.filter(j =>
    (statusFilter === 'all' || j.status === statusFilter) &&
    (modelFilter === 'all' || j.model_name === modelFilter)
  )

  const grouped = groups.map(g => ({
    ...g,
    jobs: filteredJobs.filter(j => (typeGroup[j.type] || 'rasters') === g.key),
  }))
  const activeTabJobs = grouped.find(g => g.key === activeTab)?.jobs || []

  return (
    <div className="w-full">
      {/* Confirm delete all modal */}
      {confirmAll && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm p-4">
          <div className="bg-white rounded-2xl w-full max-w-sm p-6 shadow-xl">
            <div className="w-10 h-10 rounded-full bg-red-50 flex items-center justify-center mx-auto mb-4">
              <TrashIcon />
            </div>
            <h3 className="font-semibold text-gray-900 text-center mb-1">Delete all jobs?</h3>
            <p className="text-sm text-gray-500 text-center mb-6">
              This will permanently delete all {jobs.length} jobs and their output files. Images and vectors won't be affected.
            </p>
            <div className="flex gap-3">
              <button onClick={() => setConfirmAll(false)} disabled={deletingAll}
                className="flex-1 px-4 py-2.5 border border-gray-200 text-gray-600 rounded-xl text-sm hover:bg-gray-50 transition-colors disabled:opacity-50">
                Cancel
              </button>
              <button onClick={handleDeleteAll} disabled={deletingAll}
                className="flex-1 px-4 py-2.5 bg-red-500 text-white rounded-xl text-sm hover:bg-red-600 transition-colors font-medium disabled:opacity-50 flex items-center justify-center gap-2">
                {deletingAll ? <><SpinIcon />Deleting...</> : 'Delete all'}
              </button>
            </div>
          </div>
        </div>
      )}

      <div className="mb-6 flex items-start justify-between">
        <div>
          <p className="text-xs font-medium tracking-widest uppercase text-[#8FAE96] mb-1">Processing</p>
          <h1 className="text-2xl font-semibold text-[#1C1C1C]">Jobs</h1>
          <p className="text-gray-400 mt-1 text-sm">All background processing tasks — refreshes every 5 seconds</p>
        </div>
        <button onClick={() => fetchJobs()}
          className="inline-flex items-center gap-2 border border-gray-200 text-gray-600 px-4 py-2 rounded-xl text-sm hover:bg-gray-50 transition-colors">
          <RefreshIcon />Refresh
        </button>
      </div>

      {loading ? (
        <Spinner text="Loading jobs..." />
      ) : jobs.length === 0 ? (
        <div className="bg-white rounded-2xl border-2 border-dashed border-gray-200 p-16 text-center">
          <p className="text-gray-400 text-sm">No jobs yet</p>
          <p className="text-gray-300 text-xs mt-1">Jobs appear automatically when you upload or run a model</p>
        </div>
      ) : (
        <div>
          {/* Type tabs — primary navigation, replaces the old type accordion */}
          <div className="flex items-center gap-1 mb-5 border-b border-gray-100">
            {grouped.map(g => (
              <button key={g.key} onClick={() => setActiveTab(g.key)}
                className={`relative px-4 py-2.5 text-sm font-medium transition-colors ${activeTab === g.key ? 'text-[#4B6355]' : 'text-gray-400 hover:text-gray-600'}`}>
                {g.label}
                <span className={`ml-1.5 text-xs ${activeTab === g.key ? 'text-[#8FAE96]' : 'text-gray-300'}`}>{g.jobs.length}</span>
                {activeTab === g.key && <span className="absolute left-0 right-0 -bottom-px h-0.5 bg-[#4B6355] rounded-full" />}
              </button>
            ))}
          </div>

          {/* Filters + view toggle */}
          <div className="flex items-center gap-2 flex-wrap mb-4">
            <select value={statusFilter} onChange={e => setStatusFilter(e.target.value)}
              className="text-xs border border-gray-200 rounded-lg px-2.5 py-1.5 text-gray-600 bg-white hover:bg-gray-50">
              <option value="all">All statuses</option>
              <option value="queued">Queued</option>
              <option value="running">Running</option>
              <option value="done">Done</option>
              <option value="failed">Failed</option>
            </select>
            {modelOptions.length > 0 && (
              <select value={modelFilter} onChange={e => setModelFilter(e.target.value)}
                className="text-xs border border-gray-200 rounded-lg px-2.5 py-1.5 text-gray-600 bg-white hover:bg-gray-50">
                <option value="all">All models</option>
                {modelOptions.map(m => <option key={m} value={m}>{m}</option>)}
              </select>
            )}
            {(statusFilter !== 'all' || modelFilter !== 'all') && (
              <button onClick={() => { setStatusFilter('all'); setModelFilter('all') }}
                className="text-xs text-gray-400 hover:text-gray-600 px-2 py-1.5">Clear filters</button>
            )}
            <div className="ml-auto inline-flex items-center bg-gray-100 rounded-lg p-0.5">
              <button onClick={() => setViewMode('cards')}
                className={`text-xs px-3 py-1.5 rounded-md font-medium transition-colors ${viewMode === 'cards' ? 'bg-white text-gray-800 shadow-sm' : 'text-gray-500 hover:text-gray-700'}`}>
                Cards
              </button>
              <button onClick={() => setViewMode('table')}
                className={`text-xs px-3 py-1.5 rounded-md font-medium transition-colors ${viewMode === 'table' ? 'bg-white text-gray-800 shadow-sm' : 'text-gray-500 hover:text-gray-700'}`}>
                Table
              </button>
            </div>
          </div>

          {/* Bulk action bar — cards view only, once at least one finished job is ticked */}
          {viewMode === 'cards' && selected.size > 0 && (
            <div className="mb-3 flex items-center gap-3 bg-[#223027] text-white rounded-xl px-4 py-2.5 text-sm">
              <span className="font-semibold">{selected.size} selected</span>
              <div className="flex-1" />
              <button onClick={() => setConfirmBulk(true)}
                className="inline-flex items-center gap-1.5 bg-red-400/20 hover:bg-red-400/30 text-red-200 text-xs font-semibold px-3 py-1.5 rounded-lg transition-colors">
                <TrashIcon />Delete
              </button>
              <button onClick={() => setSelected(new Set())} title="Clear selection"
                className="text-white/50 hover:text-white transition-colors px-1">
                <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4">
                  <path d="M6.28 5.22a.75.75 0 0 0-1.06 1.06L8.94 10l-3.72 3.72a.75.75 0 1 0 1.06 1.06L10 11.06l3.72 3.72a.75.75 0 1 0 1.06-1.06L11.06 10l3.72-3.72a.75.75 0 0 0-1.06-1.06L10 8.94 6.28 5.22Z"/>
                </svg>
              </button>
            </div>
          )}

          {/* Bulk delete confirm */}
          {confirmBulk && (
            <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm p-4">
              <div className="bg-white rounded-2xl w-full max-w-sm p-6 shadow-xl">
                <div className="w-10 h-10 rounded-full bg-red-50 flex items-center justify-center mx-auto mb-4 text-red-500">
                  <TrashIcon />
                </div>
                <h3 className="font-semibold text-gray-900 text-center mb-1">Delete {selected.size} job{selected.size !== 1 ? 's' : ''}?</h3>
                <p className="text-sm text-gray-500 text-center mb-6">This will permanently delete the selected jobs and their output files. Images and vectors won't be affected.</p>
                <div className="flex gap-3">
                  <button onClick={() => setConfirmBulk(false)} disabled={bulkDeleting}
                    className="flex-1 px-4 py-2.5 border border-gray-200 text-gray-600 rounded-xl text-sm hover:bg-gray-50 transition-colors disabled:opacity-50">
                    Cancel
                  </button>
                  <button onClick={handleBulkDelete} disabled={bulkDeleting}
                    className="flex-1 px-4 py-2.5 bg-red-500 text-white rounded-xl text-sm hover:bg-red-600 transition-colors font-medium disabled:opacity-50 flex items-center justify-center gap-2">
                    {bulkDeleting ? <><SpinIcon />Deleting...</> : 'Delete selected'}
                  </button>
                </div>
              </div>
            </div>
          )}

          {activeTabJobs.length === 0 ? (
            <div className="bg-white rounded-2xl border-2 border-dashed border-gray-200 p-12 text-center">
              <p className="text-gray-400 text-sm">No jobs match these filters</p>
            </div>
          ) : viewMode === 'table' ? (
            <JobsTable jobs={activeTabJobs} clerkId={user?.id || ''} api={API} />
          ) : (
            <StatusSections jobs={activeTabJobs} clerkId={user?.id || ''} api={API} onRefresh={() => fetchJobs()} highlighted={highlighted} selected={selected} setSelected={setSelected} />
          )}
          <div className="flex justify-end mt-2">
            <button onClick={() => setConfirmAll(true)}
              className="inline-flex items-center gap-1.5 text-xs text-gray-400 hover:text-red-500 transition-colors px-3 py-1.5 rounded-lg hover:bg-red-50">
              <TrashIcon />Delete all jobs
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
