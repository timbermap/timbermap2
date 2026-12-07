'use client'
import { useUser } from '@clerk/nextjs'
import { useState, useEffect, useCallback, useRef } from 'react'
import Spinner from '@/components/Spinner'

type RequiredVectorInput = { label: string; help_text?: string; required_fields?: string[]; required?: boolean }
type Model = {
  id: string
  name: string
  description: string
  pipeline_type: string
  output_types: string[]
  is_free: boolean
  has_access: boolean
  is_visible: boolean
  required_vector_input: RequiredVectorInput | null
  required_gsd_cm: number | null
  min_bands: number | null
  requires_second_image: boolean
  image_type_note: string | null
  product_card: { value_prop?: string } | null
}
type ImageFile = {
  id: string; filename: string; status: string
  epsg: string | null; area_ha: number | null
  num_bands: number | null
  pixel_size_x: number | null; pixel_size_y: number | null
  bbox_miny: number | null; bbox_maxy: number | null
}

// Mirrors apps/api/main.py's _image_gsd_cm — pixel_size_x/y is stored in
// the source file's native CRS units, only meters if already projected.
function imageGsdCm(img: ImageFile): number | null {
  if (img.pixel_size_x == null || img.pixel_size_y == null) return null
  let px = img.pixel_size_x, py = img.pixel_size_y
  if (img.epsg === '4326') {
    const lat = ((img.bbox_miny ?? 0) + (img.bbox_maxy ?? 0)) / 2
    const mPerDegLat = 111320
    const mPerDegLon = 111320 * Math.cos(lat * Math.PI / 180)
    px *= mPerDegLon; py *= mPerDegLat
  }
  return (px + py) / 2 * 100
}

// Same tolerance as the backend check — finer imagery than required is
// fine, only meaningfully coarser imagery is rejected.
function imageIncompatibilityReason(model: Model, img: ImageFile): string | null {
  if (model.min_bands && img.num_bands != null && img.num_bands < model.min_bands) {
    return `needs ${model.min_bands}+ bands, has ${img.num_bands}`
  }
  if (model.required_gsd_cm) {
    const gsd = imageGsdCm(img)
    if (gsd != null && gsd > model.required_gsd_cm * 1.5) {
      return `needs ~${model.required_gsd_cm}cm/px or finer, this is ~${Math.round(gsd)}cm/px`
    }
  }
  return null
}
type VectorFile = { id: string; filename: string; status: string; fields?: string[] | null }
type RunState = {
  modelId: string; imageId: string; imageId2: string; vectorId: string
  aoiMode: 'none' | 'vector' | 'geojson'
  aoiGeojson: string
  running: boolean; jobId: string | null; error: string | null
}

const EMPTY_RUN = (modelId: string): RunState => ({
  modelId, imageId: '', imageId2: '', vectorId: '', aoiMode: 'none', aoiGeojson: '',
  running: false, jobId: null, error: null,
})

// ── Icons ────────────────────────────────────────────────────────────────────
const PlayIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5">
    <path d="M6.3 2.84A1.5 1.5 0 0 0 4 4.11v11.78a1.5 1.5 0 0 0 2.3 1.27l9.344-5.891a1.5 1.5 0 0 0 0-2.538L6.3 2.841Z"/>
  </svg>
)
const SpinnerIcon = () => (
  <svg className="animate-spin w-3.5 h-3.5" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24">
    <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"/>
    <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"/>
  </svg>
)
const CheckIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5">
    <path fillRule="evenodd" d="M16.704 4.153a.75.75 0 0 1 .143 1.052l-8 10.5a.75.75 0 0 1-1.127.075l-4.5-4.5a.75.75 0 0 1 1.06-1.06l3.894 3.893 7.48-9.817a.75.75 0 0 1 1.05-.143Z" clipRule="evenodd"/>
  </svg>
)
const ArrowRightIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3 h-3">
    <path fillRule="evenodd" d="M3 10a.75.75 0 0 1 .75-.75h10.638L10.23 5.29a.75.75 0 1 1 1.04-1.08l5.5 5.25a.75.75 0 0 1 0 1.08l-5.5 5.25a.75.75 0 1 1-1.04-1.08l4.158-3.96H3.75A.75.75 0 0 1 3 10Z" clipRule="evenodd"/>
  </svg>
)
const PhotoIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5">
    <path fillRule="evenodd" d="M1 5.25A2.25 2.25 0 0 1 3.25 3h13.5A2.25 2.25 0 0 1 19 5.25v9.5A2.25 2.25 0 0 1 16.75 17H3.25A2.25 2.25 0 0 1 1 14.75v-9.5Zm1.5 5.81v3.69c0 .414.336.75.75.75h13.5a.75.75 0 0 0 .75-.75v-2.69l-2.22-2.219a.75.75 0 0 0-1.06 0l-1.91 1.909.47.47a.75.75 0 1 1-1.06 1.06L6.53 8.091a.75.75 0 0 0-1.06 0l-2.97 2.97ZM12 7a1 1 0 1 1-2 0 1 1 0 0 1 2 0Z" clipRule="evenodd"/>
  </svg>
)
const MapPinIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5">
    <path fillRule="evenodd" d="m9.69 18.933.003.001C9.89 19.02 10 19 10 19s.11.02.308-.066l.002-.001.006-.003.018-.008a5.741 5.741 0 0 0 .281-.14c.186-.096.446-.24.757-.433.62-.384 1.445-.966 2.274-1.765C15.302 14.988 17 12.493 17 9A7 7 0 1 0 3 9c0 3.492 1.698 5.988 3.355 7.584a13.731 13.731 0 0 0 2.273 1.765 11.842 11.842 0 0 0 .788.472l.018.008.006.003ZM10 11.25a2.25 2.25 0 1 0 0-4.5 2.25 2.25 0 0 0 0 4.5Z" clipRule="evenodd"/>
  </svg>
)
const WarnIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5 flex-shrink-0">
    <path fillRule="evenodd" d="M8.485 2.495c.673-1.167 2.357-1.167 3.03 0l6.28 10.875c.673 1.167-.17 2.625-1.516 2.625H3.72c-1.347 0-2.189-1.458-1.515-2.625L8.485 2.495ZM10 5a.75.75 0 0 1 .75.75v3.5a.75.75 0 0 1-1.5 0v-3.5A.75.75 0 0 1 10 5Zm0 9a1 1 0 1 0 0-2 1 1 0 0 0 0 2Z" clipRule="evenodd"/>
  </svg>
)
const CatalogIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" strokeWidth={1.5} stroke="currentColor" className="w-4 h-4">
    <path strokeLinecap="round" strokeLinejoin="round" d="M3.75 6A2.25 2.25 0 0 1 6 3.75h2.25A2.25 2.25 0 0 1 10.5 6v2.25a2.25 2.25 0 0 1-2.25 2.25H6a2.25 2.25 0 0 1-2.25-2.25V6ZM3.75 15.75A2.25 2.25 0 0 1 6 13.5h2.25a2.25 2.25 0 0 1 2.25 2.25V18a2.25 2.25 0 0 1-2.25 2.25H6A2.25 2.25 0 0 1 3.75 18v-2.25ZM13.5 6a2.25 2.25 0 0 1 2.25-2.25H18A2.25 2.25 0 0 1 20.25 6v2.25A2.25 2.25 0 0 1 18 10.5h-2.25a2.25 2.25 0 0 1-2.25-2.25V6ZM13.5 15.75a2.25 2.25 0 0 1 2.25-2.25H18a2.25 2.25 0 0 1 2.25 2.25V18A2.25 2.25 0 0 1 18 20.25h-2.25A2.25 2.25 0 0 1 13.5 18v-2.25Z"/>
  </svg>
)
const ChevronDownIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5 flex-shrink-0 text-gray-400">
    <path fillRule="evenodd" d="M5.23 7.21a.75.75 0 0 1 1.06.02L10 11.168l3.71-3.938a.75.75 0 1 1 1.08 1.04l-4.25 4.5a.75.75 0 0 1-1.08 0l-4.25-4.5a.75.75 0 0 1 .02-1.06Z" clipRule="evenodd"/>
  </svg>
)
const ArrowRightSmallIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5 flex-shrink-0 text-gray-300">
    <path fillRule="evenodd" d="M7.21 14.77a.75.75 0 0 1 .02-1.06L11.168 10 7.23 6.29a.75.75 0 1 1 1.04-1.08l4.5 4.25a.75.75 0 0 1 0 1.08l-4.5 4.25a.75.75 0 0 1-1.06-.02Z" clipRule="evenodd"/>
  </svg>
)

// ── File combobox — a rich card trigger + dropdown, replacing a plain
// <select> whose only content is a cramped one-line option string ──────────
type ComboItem = { id: string; label: string; sub?: string; disabled?: boolean; disabledReason?: string }
function FileCombo({ items, value, onChange, placeholder, icon }: {
  items: ComboItem[]; value: string; onChange: (id: string) => void
  placeholder: string; icon: React.ReactNode
}) {
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    function onClickOutside(e: MouseEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onClickOutside)
    return () => document.removeEventListener('mousedown', onClickOutside)
  }, [open])

  const selectedItem = items.find(i => i.id === value)

  return (
    <div className="relative" ref={ref}>
      <button type="button" onClick={() => setOpen(o => !o)}
        className={`cursor-pointer w-full flex items-center gap-2.5 border rounded-xl px-3 py-2.5 text-left transition-all ${
          selectedItem ? 'border-[#D8E3D2] bg-[#F4F6F1]' : 'border-gray-200 bg-white hover:border-gray-300'
        }`}>
        <span className={`w-7 h-7 rounded-lg flex items-center justify-center flex-shrink-0 ${
          selectedItem ? 'bg-[#4B6355] text-white' : 'bg-[#F4F6F1] text-[#8FAE96]'
        }`}>{icon}</span>
        <div className="flex-1 min-w-0">
          {selectedItem ? (
            <>
              <p className="text-xs font-semibold text-gray-800 truncate">{selectedItem.label}</p>
              {selectedItem.sub && <p className="text-[10.5px] text-gray-400 truncate">{selectedItem.sub}</p>}
            </>
          ) : (
            <p className="text-xs font-medium text-gray-400">{placeholder}</p>
          )}
        </div>
        <ChevronDownIcon />
      </button>
      {open && (
        <div className="absolute z-20 left-0 right-0 top-[calc(100%+4px)] bg-white border border-gray-100 rounded-xl shadow-lg py-1 max-h-64 overflow-y-auto">
          {items.map(item => (
            <button key={item.id} type="button" disabled={item.disabled}
              title={item.disabledReason}
              onClick={() => { onChange(item.id); setOpen(false) }}
              className="cursor-pointer w-full flex items-center gap-2.5 px-3 py-2 text-left hover:bg-[#F4F6F1] disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-transparent transition-colors">
              <span className="w-6 h-6 rounded-md bg-[#F4F6F1] text-[#8FAE96] flex items-center justify-center flex-shrink-0">{icon}</span>
              <div className="flex-1 min-w-0">
                <p className="text-xs font-medium text-gray-700 truncate">{item.label}</p>
                {(item.sub || item.disabledReason) && (
                  <p className="text-[10px] text-gray-400 truncate">{item.disabledReason || item.sub}</p>
                )}
              </div>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

const pipelineLabel: Record<string, string> = {
  blob_detection:         'Object Detection',
  hough_lines:            'Line Detection',
  landcover_segmentation: 'Environment Segmentation',
  stand_delineation:      'Automatic Stand Delineation',
  vegetation_gaps:        'Vegetation Coverage & Gaps',
  crop_rows:              'Crop Row & Gap Analysis',
  change_detection:       'Change Detection',
}
const outputLabel: Record<string, string> = {
  raster_cog:   'Raster COG',
  geojson:      'GeoJSON',
  shapefile:    'Shapefile',
  csv:          'CSV',
  vector_tiles: 'Vector tiles',
}

export default function ModelsPage() {
  const { user, isLoaded } = useUser()
  const [allModels,  setAllModels]  = useState<Model[]>([])
  const [images,     setImages]     = useState<ImageFile[]>([])
  const [vectors,    setVectors]    = useState<VectorFile[]>([])
  const [loading,    setLoading]    = useState(true)
  const [selected,   setSelected]   = useState<string | null>(null)
  const [orgRole,    setOrgRole]    = useState<string | null>(null)
  const [run, setRun] = useState<RunState>(EMPTY_RUN(''))
  const API = process.env.NEXT_PUBLIC_API_URL || 'https://timbermap-api-tjrp7tcqaa-uc.a.run.app'
  // Invited team members only get the models their admin explicitly grants
  // them — no self-service catalog browsing/requesting.
  const isMember = orgRole === 'member'

  const fetchAll = useCallback(async () => {
    if (!isLoaded || !user) return
    try {
      const [mR, iR, vR, aR] = await Promise.all([
        fetch('/api/catalog/models'),
        fetch(`${API}/images/${user.id}`),
        fetch(`${API}/vectors/${user.id}`),
        fetch(`${API}/account/me`, { headers: { 'x-clerk-id': user.id } }).catch(() => null),
      ])
      const [mD, iD, vD] = await Promise.all([mR.json(), iR.json(), vR.json()])
      setAllModels(mD || [])
      setImages((iD.images || []).filter((i: ImageFile) => i.status === 'ready'))
      setVectors((vD.vectors || []).filter((v: VectorFile) => v.status === 'ready'))
      if (aR?.ok) { const aD = await aR.json().catch(() => null); setOrgRole(aD?.org_role ?? null) }
    } catch (e) { console.error(e) }
    finally { setLoading(false) }
  }, [user, isLoaded, API])

  useEffect(() => { if (isLoaded && user) fetchAll() }, [isLoaded, user, fetchAll])

  async function handleRun(model: Model) {
    if (!run.imageId) return
    if (model.requires_second_image && !run.imageId2) return
    setRun(r => ({ ...r, running: true, error: null, jobId: null }))
    try {
      const usesVector = model.required_vector_input ? true : run.aoiMode === 'vector'
      const res = await fetch(`${API}/jobs/run-model`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          clerk_id: user!.id, model_id: model.id,
          image_id: run.imageId,
          image_id_2: model.requires_second_image ? run.imageId2 : null,
          vector_id: usesVector ? (run.vectorId || null) : null,
          params: !model.required_vector_input && run.aoiMode === 'geojson' && run.aoiGeojson
            ? { aoi_geojson: JSON.parse(run.aoiGeojson) }
            : {},
        }),
      })
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || 'Failed')
      setRun(r => ({ ...r, running: false, jobId: data.job_id }))
    } catch (e) {
      setRun(r => ({ ...r, running: false, error: String(e) }))
    }
  }

  // Models the user can actually use (has access + visible)
  const activeModels = allModels.filter(m => m.has_access && m.is_visible)
  const proModels  = activeModels.filter(m => !m.is_free)
  const freeModels = activeModels.filter(m => m.is_free)
  const isPro = allModels.some(m => !m.is_free && m.has_access)

  const headerBtn = isMember ? null : (
    <a href="/dashboard/catalog"
      className="flex items-center gap-2 bg-[#F4F6F1] hover:bg-[#C9DCC3] text-[#4B6355] font-medium text-sm px-3.5 py-2 rounded-xl transition-colors border border-[#D8E3D2]/50 cursor-pointer">
      <CatalogIcon />
      Model catalog
    </a>
  )

  if (!isLoaded || loading) return (
    <div className="w-full">
      <div className="flex items-start justify-between mb-6">
        <div>
          <p className="text-xs font-medium tracking-widest uppercase text-[#8FAE96] mb-1">AI Models</p>
          <h1 className="text-2xl font-semibold text-[#1C1C1C]">Models</h1>
        </div>
        {headerBtn}
      </div>
      <Spinner text="Loading models..." />
    </div>
  )

  function RunPanel({ model }: { model: Model }) {
    const isThisRunning = run.running && run.modelId === model.id
    const thisJobId     = run.modelId === model.id ? run.jobId : null
    const thisError     = run.modelId === model.id ? run.error : null

    return (
      <div className="bg-white rounded-2xl border border-gray-100 shadow-sm px-6 py-5">
        <div className="flex items-center gap-2 mb-1.5">
          <h2 className="text-base font-semibold text-[#1C1C1C]">{model.name}</h2>
          <span className={`inline-flex items-center text-[10px] font-bold uppercase tracking-wide px-1.5 py-0.5 rounded-md ${
            model.is_free ? 'bg-[#F4F6F1] text-[#4B6355]' : 'bg-[#FBF6EA] text-[#96814A]'
          }`}>
            {model.is_free ? 'Free' : 'Pro'}
          </span>
          <span className="inline-flex items-center text-xs px-2 py-0.5 rounded-full font-medium bg-[#F4F6F1] text-[#4B6355] border border-[#D8E3D2]">
            {pipelineLabel[model.pipeline_type] || model.pipeline_type}
          </span>
        </div>
        {model.product_card?.value_prop && (
          <p className="text-sm font-medium text-[#405448] leading-snug max-w-xl">{model.product_card.value_prop}</p>
        )}
        {/* Custom client models (MdP/UPM) currently have description ===
            value_prop verbatim — showing both reads as a stutter, so only
            add this line when it actually says something the line above
            didn't. */}
        {model.description?.trim() !== model.product_card?.value_prop?.trim() && (
          <p className="text-sm text-gray-500 leading-relaxed max-w-xl">{model.description}</p>
        )}
        {(model.required_gsd_cm || model.image_type_note) && (
          <p className="text-xs text-[#8FAE96] font-medium mt-1">
            {model.required_gsd_cm && <span>Optimized for {model.required_gsd_cm}cm/px</span>}
            {model.required_gsd_cm && model.image_type_note && ' · '}
            {model.image_type_note}
          </p>
        )}
        {model.output_types?.length > 0 && (
          <div className="flex items-center gap-1.5 mt-2.5 flex-wrap">
            <span className="text-xs text-gray-400">Outputs:</span>
            {model.output_types.map((t, i) => (
              <span key={`${t}-${i}`} className="text-xs px-1.5 py-0.5 rounded-md bg-gray-100 text-gray-500 font-mono">
                {outputLabel[t] || t}
              </span>
            ))}
          </div>
        )}

        <div className="border-t border-gray-50 mt-5 pt-5">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 mb-4">

            {/* Image */}
            <div>
              <label className="flex items-center gap-1.5 text-xs font-medium text-gray-500 mb-2">
                <span className="text-[#8FAE96]"><PhotoIcon /></span>
                {model.requires_second_image ? 'Image (before)' : 'Image'} <span className="text-red-400">*</span>
              </label>
              {images.length === 0 ? (
                <div className="flex items-start gap-2 text-xs text-amber-600 bg-amber-50 border border-amber-100 rounded-lg px-3 py-2.5">
                  <WarnIcon />
                  No processed images. Upload one first.
                </div>
              ) : (
                <FileCombo
                  icon={<PhotoIcon />}
                  placeholder="Select an image..."
                  value={run.imageId}
                  onChange={id => setRun(r => ({ ...r, imageId: id }))}
                  items={images.map(img => {
                    const incompatible = imageIncompatibilityReason(model, img)
                    return {
                      id: img.id, label: img.filename, disabled: !!incompatible, disabledReason: incompatible || undefined,
                      sub: [img.area_ha ? `${img.area_ha.toLocaleString()} ha` : null, img.epsg ? `EPSG:${img.epsg}` : null].filter(Boolean).join(' · '),
                    }
                  })}
                />
              )}
              {(model.min_bands || model.required_gsd_cm) && (
                <p className="text-xs text-gray-400 mt-1.5">
                  Requires{model.min_bands ? ` ${model.min_bands}+ bands` : ''}
                  {model.min_bands && model.required_gsd_cm ? ' and' : ''}
                  {model.required_gsd_cm ? ` ~${model.required_gsd_cm}cm/px or finer` : ''} —
                  images that don&apos;t meet this are grayed out above.
                </p>
              )}
            </div>

            {/* Second image (change detection: compares two dates of the same area) */}
            {model.requires_second_image && (
              <div>
                <label className="flex items-center gap-1.5 text-xs font-medium text-gray-500 mb-2">
                  <span className="text-[#8FAE96]"><PhotoIcon /></span>
                  Image (after) <span className="text-red-400">*</span>
                </label>
                {images.length === 0 ? (
                  <div className="flex items-start gap-2 text-xs text-amber-600 bg-amber-50 border border-amber-100 rounded-lg px-3 py-2.5">
                    <WarnIcon />
                    No processed images. Upload one first.
                  </div>
                ) : (
                  <FileCombo
                    icon={<PhotoIcon />}
                    placeholder="Select an image..."
                    value={run.imageId2}
                    onChange={id => setRun(r => ({ ...r, imageId2: id }))}
                    items={images.map(img => {
                      const incompatible = imageIncompatibilityReason(model, img)
                      const isFirst = img.id === run.imageId
                      return {
                        id: img.id, label: img.filename,
                        disabled: !!incompatible || isFirst,
                        disabledReason: incompatible || (isFirst ? 'Already picked as the "before" image' : undefined),
                        sub: [img.area_ha ? `${img.area_ha.toLocaleString()} ha` : null, img.epsg ? `EPSG:${img.epsg}` : null].filter(Boolean).join(' · '),
                      }
                    })}
                  />
                )}
                <p className="text-xs text-gray-400 mt-1.5">Same area, a different date — the overlapping extent is compared.</p>
              </div>
            )}

            {/* Required vector input (model-specific, e.g. rodales shapefile) OR generic optional AOI */}
            {model.required_vector_input ? (() => {
              const rvi = model.required_vector_input!
              const isOptional = rvi.required === false
              const requiredFields = rvi.required_fields || []
              const selectedVector = vectors.find(v => v.id === run.vectorId)
              // null = can't tell (no vector picked, or an older vector
              // ingested before field names were captured) — anything else
              // is a real yes/no so the message can be precise instead of
              // reading like a blanket warning every time.
              // Classic Shapefile/.dbf field names cap at 10 chars, so a
              // required name longer than that (e.g. CD_USO_SOLO) routinely
              // comes back truncated (CD_USO_SOL) in real client shapefiles
              // — accept the truncated form too, not just an exact match.
              const missingFields = (selectedVector?.fields && requiredFields.length > 0)
                ? requiredFields.filter(f =>
                    !selectedVector.fields!.includes(f) &&
                    !selectedVector.fields!.includes(f.slice(0, 10)))
                : null

              return (
              <div>
                <label className="flex items-center gap-1.5 text-xs font-medium text-gray-500 mb-2">
                  <span className="text-[#8FAE96]"><MapPinIcon /></span>
                  {rvi.label}
                  {isOptional
                    ? <span className="text-gray-300 font-normal">(optional)</span>
                    : <span className="text-red-400">*</span>}
                </label>
                {vectors.length === 0 ? (
                  <div className="flex items-start gap-2 text-xs text-amber-600 bg-amber-50 border border-amber-100 rounded-lg px-3 py-2.5">
                    <WarnIcon />
                    No vectors uploaded. Upload one first.
                  </div>
                ) : (
                  <FileCombo
                    icon={<MapPinIcon />}
                    placeholder="Select shapefile..."
                    value={run.vectorId}
                    onChange={id => setRun(r => ({ ...r, vectorId: id }))}
                    items={[
                      ...(isOptional ? [{ id: '', label: 'None' }] : []),
                      ...vectors.map(vec => ({ id: vec.id, label: vec.filename })),
                    ]}
                  />
                )}
                {/* Informational, not a warning — this only affects whether
                    the optional per-stand output gets produced, it never
                    blocks the run. Amber+warning-icon read as "something's
                    wrong" even when nothing is. */}
                {requiredFields.length > 0 && missingFields !== null && missingFields.length === 0 && (
                  <p className="flex items-center gap-1.5 text-xs text-[#4B6355] mt-1.5">
                    <CheckIcon />
                    Includes {requiredFields.join(', ')} — per-stand statistics will be generated.
                  </p>
                )}
                {requiredFields.length > 0 && missingFields !== null && missingFields.length > 0 && (
                  <p className="text-xs text-gray-400 mt-1.5">
                    This shapefile is missing {missingFields.join(', ')} — the run will still work, it just won&apos;t include per-stand statistics.
                  </p>
                )}
                {requiredFields.length > 0 && missingFields === null && rvi.help_text && (
                  <p className="text-xs text-gray-400 mt-1.5">{rvi.help_text}</p>
                )}
              </div>
              )
            })() : (
              <div>
                {/* Mode toggle lives in the label row, not a row of its own
                    — an extra row here pushed this field's combo box down
                    relative to Image's, so the two columns visibly didn't
                    line up. */}
                <div className="flex items-center justify-between gap-2 mb-2">
                  <label className="flex items-center gap-1.5 text-xs font-medium text-gray-500">
                    <span className="text-[#8FAE96]"><MapPinIcon /></span>
                    AOI
                    <span className="text-gray-300 font-normal">(optional)</span>
                  </label>
                  <div className="flex gap-1">
                    {([
                      { key: 'none',    label: 'None' },
                      { key: 'vector',  label: 'Shapefile' },
                      { key: 'geojson', label: 'GeoJSON' },
                    ] as const).map(m => (
                      <button key={m.key}
                        onClick={() => setRun(r => ({ ...r, aoiMode: m.key }))}
                        className={`cursor-pointer text-xs px-2.5 py-1 rounded-lg font-medium border transition-all ${
                          run.aoiMode === m.key
                            ? 'bg-[#4B6355] text-white border-[#4B6355]'
                            : 'bg-white text-gray-500 border-gray-200 hover:border-gray-300'
                        }`}>
                        {m.label}
                      </button>
                    ))}
                  </div>
                </div>

                {run.aoiMode === 'vector' && (
                  <FileCombo
                    icon={<MapPinIcon />}
                    placeholder="Select shapefile..."
                    value={run.vectorId}
                    onChange={id => setRun(r => ({ ...r, vectorId: id }))}
                    items={vectors.map(vec => ({ id: vec.id, label: vec.filename }))}
                  />
                )}

                {run.aoiMode === 'geojson' && (
                  <div>
                    <textarea
                      value={run.aoiGeojson}
                      onChange={e => setRun(r => ({ ...r, aoiGeojson: e.target.value }))}
                      placeholder={'Paste GeoJSON here...\n{"type":"FeatureCollection","features":[...]}'}
                      rows={4}
                      className="w-full border border-gray-200 rounded-lg px-3 py-2 text-xs font-mono text-gray-700 bg-white focus:outline-none focus:border-[#8FAE96] focus:ring-2 focus:ring-[#8FAE96]/10 transition-all resize-none" />
                    <div className="flex items-center gap-2 mt-1.5">
                      <p className="text-xs text-gray-400 flex-1">
                        Paste any GeoJSON — Feature, FeatureCollection, or Geometry
                      </p>
                      <button
                        onClick={() => {
                          const stored = localStorage.getItem('map_drawn_aoi')
                          if (stored) setRun(r => ({ ...r, aoiGeojson: stored }))
                          else alert('No drawn AOI found. Draw a polygon on the Map page first.')
                        }}
                        className="cursor-pointer text-xs text-[#8FAE96] hover:text-[#4B6355] font-medium whitespace-nowrap">
                        Use drawn AOI →
                      </button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>

          {thisError && (
            <div className="mb-4 flex items-start gap-2 px-3.5 py-3 bg-red-50 border border-red-100 rounded-xl text-xs text-red-600">
              <WarnIcon />{thisError}
            </div>
          )}

          {thisJobId && (
            <div className="mb-4 flex items-center justify-between px-3.5 py-3 bg-[#F4F6F1] border border-[#D8E3D2] rounded-xl">
              <div className="flex items-center gap-2 text-[#4B6355] text-xs font-medium">
                <CheckIcon />Job queued successfully
              </div>
              <div className="flex items-center gap-4">
                <button
                  onClick={() => setRun(EMPTY_RUN(model.id))}
                  className="cursor-pointer inline-flex items-center gap-1 text-xs text-[#4B6355] hover:underline font-medium">
                  <PlayIcon />New process
                </button>
                <a href="/dashboard/jobs"
                  className="inline-flex items-center gap-1 text-xs text-[#4B6355] hover:underline font-medium cursor-pointer">
                  View in Jobs <ArrowRightIcon />
                </a>
              </div>
            </div>
          )}

          {/* Hidden once clicked — the "Job queued" message above is the
              only feedback needed, and keeping the button around invites a
              second (redundant) click while the first request is in flight. */}
          {!isThisRunning && !thisJobId && (
            <button
              onClick={() => handleRun(model)}
              disabled={!run.imageId
                || !!images.find(i => i.id === run.imageId && imageIncompatibilityReason(model, i))
                || (model.requires_second_image && (!run.imageId2 || !!images.find(i => i.id === run.imageId2 && imageIncompatibilityReason(model, i))))
                || (model.required_vector_input
                      ? (model.required_vector_input.required !== false && !run.vectorId)
                      : (run.aoiMode === 'geojson' && !run.aoiGeojson))}
              className="cursor-pointer inline-flex items-center gap-2 px-4 py-2 bg-[#4B6355] text-white rounded-xl text-xs font-medium hover:bg-[#405448] transition-colors disabled:opacity-40 disabled:cursor-not-allowed shadow-sm">
              <PlayIcon />Run model
            </button>
          )}
          {isThisRunning && (
            <div className="inline-flex items-center gap-2 px-4 py-2 bg-[#F4F6F1] text-[#4B6355] rounded-xl text-xs font-medium">
              <SpinnerIcon />Queuing...
            </div>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className="w-full">
      {/* Header */}
      <div className="mb-7">
        <div className="flex items-start justify-between mb-1">
          <div>
            <p className="text-xs font-medium tracking-widest uppercase text-[#8FAE96] mb-1">AI Models</p>
            <h1 className="text-2xl font-semibold text-[#1C1C1C]">Models</h1>
          </div>
          {headerBtn}
        </div>
        <p className="text-gray-400 mt-1 text-sm">Pick a model below — its run panel opens right there, so you can fire off several in a row</p>
      </div>

      <div className="space-y-4">

        {activeModels.length === 0 ? (
          <div className="bg-white rounded-2xl border-2 border-dashed border-[#D8E3D2]/60 px-6 py-12 text-center">
            <div className="w-12 h-12 rounded-2xl bg-[#F4F6F1] flex items-center justify-center mx-auto mb-4">
              <CatalogIcon />
            </div>
            <p className="text-gray-700 text-sm font-medium mb-1">No models enabled yet</p>
            <p className="text-gray-400 text-xs mb-5">
              {isMember ? 'Ask your team admin to grant you access to a model.' : 'To get started, enable a model from the catalog.'}
            </p>
            {!isMember && (
              <a href="/dashboard/catalog"
                className="inline-flex items-center gap-2 bg-[#4B6355] hover:bg-[#405448] text-white text-xs font-semibold px-4 py-2 rounded-xl transition-colors cursor-pointer">
                <CatalogIcon />
                Go to catalog →
              </a>
            )}
          </div>
        ) : (
          <div className="flex flex-col gap-2">
            {/* ── Wide list — full name (wraps, never truncates) + a
                one-line value-prop preview, so there's something to read
                even before picking one ── */}
            {[...freeModels, ...proModels].map(model => {
              const isSel = selected === model.id
              return (
                <button key={model.id}
                  onClick={() => {
                    setSelected(isSel ? null : model.id)
                    setRun(EMPTY_RUN(model.id))
                  }}
                  className={`cursor-pointer w-full flex items-center gap-3 bg-white rounded-2xl border px-4 py-3.5 text-left transition-colors ${
                    isSel ? 'border-[#4B6355] bg-[#F4F6F1]/60' : 'border-gray-100 shadow-sm hover:border-[#D8E3D2]'
                  }`}>
                  <span className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${isSel ? 'bg-[#4B6355]' : 'bg-gray-200'}`}/>
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-sm font-semibold text-gray-800">{model.name}</span>
                      <span className={`flex-shrink-0 text-[10px] font-bold uppercase tracking-wide px-1.5 py-0.5 rounded-md ${
                        model.is_free ? 'bg-[#F4F6F1] text-[#4B6355]' : 'bg-[#FBF6EA] text-[#96814A]'
                      }`}>
                        {model.is_free ? 'Free' : 'Pro'}
                      </span>
                    </div>
                    {model.product_card?.value_prop && (
                      <p className="text-xs text-gray-400 mt-0.5 truncate">{model.product_card.value_prop}</p>
                    )}
                  </div>
                  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor"
                    className={`w-4 h-4 flex-shrink-0 transition-transform ${isSel ? 'rotate-90 text-[#4B6355]' : 'text-gray-300'}`}>
                    <path fillRule="evenodd" d="M7.21 14.77a.75.75 0 0 1 .02-1.06L11.168 10 7.23 6.29a.75.75 0 1 1 1.04-1.08l4.5 4.25a.75.75 0 0 1 0 1.08l-4.5 4.25a.75.75 0 0 1-1.06-.02Z" clipRule="evenodd"/>
                  </svg>
                </button>
              )
            })}

            {/* ── Run panel — docks below the list once a model's picked,
                instead of squeezed beside it in a narrow side panel ── */}
            {(() => {
              const model = activeModels.find(m => m.id === selected)
              return model ? <RunPanel model={model} /> : null
            })()}
          </div>
        )}

        {/* ── Upsell strip — free users only, low-key, not a big centered box ── */}
        {!isPro && !isMember && (
          <a href="/dashboard/catalog"
            className="flex items-center justify-between gap-4 bg-[#FBF6EA]/70 hover:bg-[#FBF6EA] border border-[#EEE3C2] rounded-xl px-5 py-3.5 transition-colors cursor-pointer group">
            <div className="flex items-center gap-3">
              <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4 text-[#C9AD6C] flex-shrink-0">
                <path fillRule="evenodd" d="M10.868 2.884c-.321-.772-1.415-.772-1.736 0l-1.83 4.401-4.753.381c-.833.067-1.171 1.107-.536 1.651l3.62 3.102-1.106 4.637c-.194.813.691 1.449 1.405 1.02L10 15.591l4.069 2.485c.713.436 1.598-.207 1.404-1.02l-1.106-4.637 3.62-3.102c.635-.544.297-1.584-.536-1.65l-4.752-.382-1.831-4.401Z" clipRule="evenodd"/>
              </svg>
              <p className="text-sm text-gray-600">
                <span className="font-medium text-gray-700">More models available on Pro</span>
                {' '}— tree crowns, tillage lines, fault detection, and more.
              </p>
            </div>
            <span className="text-xs font-semibold text-[#96814A] group-hover:text-[#7A6839] whitespace-nowrap flex items-center gap-1">
              <CatalogIcon />
              View catalog →
            </span>
          </a>
        )}

      </div>
    </div>
  )
}
