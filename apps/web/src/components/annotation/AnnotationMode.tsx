'use client'
// Modo anotación online (etapa 1, solo superadmin).
//
// Se monta desde /dashboard/map?annotate=<job_id>[&cell=<ix>_<iy>] sobre la
// instancia de MapLibre del mapa. Dibuja la grilla de tiles del modelo
// (GET /annotation/grid), deja abrir una celda, corregir los puntos de conteo
// (agregar / mover / borrar / borrar en recuadro / borrar todo, con deshacer)
// y los guarda con autosave (PUT /annotation/cells/{id}, chequeo optimista de
// versión). "Celda lista" → POST /annotation/cells/{id}/ready.
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type maplibregl from 'maplibre-gl'

type Pt = { lon: number; lat: number; src: 'prod' | 'new'; k: number }
type ApiPt = { lon: number; lat: number; src: 'prod' | 'new' }
type CellStatus = 'sin_revisar' | 'en_edicion' | 'lista' | 'descartada'
type Purpose = 'train' | 'control'
type StartMode = 'modelo' | 'cero'
type Tool = 'add' | 'move' | 'delete' | 'box'

type Round = {
  id: string; model_id: string; number: number; state: string; created_at?: string
  n_sin_revisar?: number; n_en_edicion?: number; n_lista?: number; n_descartada?: number
  n_lista_train?: number; n_lista_control?: number
  total_added?: number; total_deleted?: number; total_prod?: number; total_points?: number
}
type JobCtx = {
  job: { id: string; model_id: string; model_name: string; image_name: string | null
         owner_label: string | null; count?: number | null }
  round: Round
  input_layer: { cog_url: string; bbox: [number, number, number, number] | null } | null
}
type Cell = {
  id: string; job_id: string; ix: number; iy: number; version: number
  status: CellStatus; purpose: Purpose; start_mode: StartMode | null
  points: ApiPt[] | null; prod_points: ApiPt[]; prod_count: number | null
  n_added: number; n_deleted: number
  cell_geometry: GeoJSON.Polygon; clip_geometry: GeoJSON.Geometry | null
  // Etapa 2 (borde): copas de las celdas vecinas cerca del borde (solo lectura) y ancho de la banda
  neighbor_points?: { lon: number; lat: number; cell: string; status: string }[]; band_m?: number
}
type RoundCell = { id: string; job_id: string; image_name: string | null; ix: number; iy: number
  status: CellStatus; purpose: Purpose; n_added: number; n_deleted: number; n_points: number
  prod_count: number | null; updated_at: string | null }
type SaveState = 'idle' | 'pending' | 'saving' | 'saved' | 'error' | 'conflict'

const STATUS_COLOR: Record<CellStatus, string> = { sin_revisar: '#9CA3AF', en_edicion: '#FACC15', lista: '#22C55E', descartada: '#6B7280' }
const STATUS_LABEL: Record<CellStatus, string> = { sin_revisar: 'Sin revisar', en_edicion: 'En edición', lista: 'Lista', descartada: 'Descartada' }
const TOOL_LABEL: Record<Tool, string> = { add: 'Agregar', move: 'Mover', delete: 'Borrar', box: 'Borrar en recuadro' }
const TOOL_KEY: Record<Tool, string> = { add: 'A', move: 'M', delete: 'D', box: 'B' }
// Estilo de puntos tipo QGIS: relleno opaco + borde oscuro, tamaño fijo en
// píxeles (no escala con el zoom). Amarillo = modelo, rojo = agregado/movido.
const PT_PROD = '#FFD633'
const PT_EDIT = '#E53935'
const PT_RADIUS = 3.5      // ≈ 7 px de diámetro + borde
// Orden fijo de nuestras capas, SIEMPRE arriba de todo lo demás del mapa
// (mapa base y capas propias de la cuenta que agrega /dashboard/map).
// Los puntos del modelo van DEBAJO de la grilla: con 1-2 mil copas/ha tapaban
// las líneas. Marcas de "revisar" y números de conteo, arriba de todo.
const ANN_LAYERS = ['ann-input', 'ann-model-pts', 'ann-grid-fill', 'ann-grid-casing', 'ann-grid-line', 'ann-grid-line-ctrl', 'ann-x',
  'ann-flag-casing', 'ann-flag', 'ann-count', 'ann-dim',
  'ann-active-casing', 'ann-active-tile', 'ann-active-clip', 'ann-active-band', 'ann-neigh', 'ann-prod', 'ann-pts']
// Celdas sugeridas (conteo raro vs vecinas, calculado en el backend)
const FLAG_COLOR = '#D946EF'
const FLAG_LABEL: Record<string, string> = { bajo: 'pocas copas', alto: 'muchas copas', vacia: 'vacía' }
type Suggested = { ix: number; iy: number; n: number; flag: 'bajo' | 'alto' | 'vacia'; ratio: number | null }
const MODEL_LAYERS = ['ann-model-pts', 'ann-count']
// Interruptores de la vista: grilla (líneas + cruces; el relleno queda
// transparente para poder seguir abriendo celdas con click) y sugeridas.
const GRID_LINE_LAYERS = ['ann-grid-casing', 'ann-grid-line', 'ann-grid-line-ctrl', 'ann-x']
const FLAG_LAYERS = ['ann-flag-casing', 'ann-flag']
const GRID_FILL_OPACITY = ['match', ['get', 'status'], 'sin_revisar', 0, 'lista', 0.15, 0.12] as maplibregl.ExpressionSpecification
// Capas de referencia (vectores subidos en "Vectors"): se dibujan ENTRE la
// imagen (ann-input) y los puntos/grilla. Contorno por defecto, relleno opcional.
type RefGroup = 'job' | 'mine' | 'account' | 'image' | 'other'
type RefVec = { id: string; name: string; geometry_type: string | null; area_ha: number | null; mine: boolean; owner_label: string | null
  group?: RefGroup; overlaps?: boolean | null }
const REF_GROUPS: { key: RefGroup; label: string; open: boolean }[] = [
  { key: 'job', label: 'Shape de este conteo', open: true },
  { key: 'mine', label: 'Míos', open: true },
  { key: 'account', label: 'De la cuenta del conteo', open: true },
  { key: 'image', label: 'De la cuenta de la imagen', open: true },
  { key: 'other', label: 'Otras cuentas', open: false },
]
type RefStyle = { color: string; opacity: number; fill: boolean }
const REF_COLORS = ['#38BDF8', '#F472B6', '#A3E635', '#FB923C', '#C084FC', '#F87171', '#FDE047']
const refIds = (id: string) => ({ src: `ann-ref-src-${id}`, fill: `ann-ref-${id}-fill`, line: `ann-ref-${id}-line`, pt: `ann-ref-${id}-pt` })
const REF_POLY = ['in', ['geometry-type'], ['literal', ['Polygon', 'MultiPolygon']]] as maplibregl.FilterSpecification
const REF_PT = ['in', ['geometry-type'], ['literal', ['Point', 'MultiPoint']]] as maplibregl.FilterSpecification
type PickResult = { vector_id: string; n_polygons: number; n_cells: number; to_discard: number
  already_discarded: number; skipped_lista: number; polygon: GeoJSON.Geometry }
const AUTOSAVE_MS = 2500
const HIT_PX = 7
// Cruz (X) sobre las celdas descartadas — líneas entre las esquinas del bbox
function discardedX(fc: GeoJSON.FeatureCollection | null): GeoJSON.FeatureCollection {
  const features: GeoJSON.Feature[] = []
  for (const f of fc?.features || []) {
    if (f.properties?.status !== 'descartada') continue
    const g = f.geometry as GeoJSON.Polygon | GeoJSON.MultiPolygon
    const ring = g.type === 'Polygon' ? g.coordinates[0] : g.coordinates[0][0]
    const [a, b, c, d] = ringBbox(ring)
    features.push({ type: 'Feature', properties: {}, geometry: { type: 'MultiLineString', coordinates: [[[a, b], [c, d]], [[a, d], [c, b]]] } })
  }
  return { type: 'FeatureCollection', features }
}
const GRID = (n: number): React.CSSProperties => ({ display: 'grid', gridTemplateColumns: `repeat(${n}, minmax(0, 1fr))`, gap: 6 })
const EMPTY_FC: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] }

const C = {
  bg: '#F4F9F8', border: '#D4EAE7', text: '#223027', mid: '#4B6355', low: '#8FAE96', accent: '#4B6355',
}

let _k = 1
const withKeys = (pts: ApiPt[]): Pt[] => pts.map(p => ({ lon: p.lon, lat: p.lat, src: p.src === 'prod' ? 'prod' : 'new', k: _k++ }))
const stripKeys = (pts: Pt[]): ApiPt[] => pts.map(({ lon, lat, src }) => ({ lon, lat, src }))
const ptKey = (lon: number, lat: number) => `${lon.toFixed(9)},${lat.toFixed(9)}`

// Banda de borde: se aceptan copas hasta BAND_M fuera de la celda (su disco en el
// Fase 0, radio 5 px ≈ 0,5 m, entra en parte a la celda). Celda ≈ rectángulo:
// se corre cada esquina hacia afuera por las normales de sus dos lados.
const BAND_M = 1.0
function bandRing(ring: number[][], m: number): number[][] {
  const lat0 = ring[0][1], kx = 111320 * Math.cos(lat0 * Math.PI / 180), ky = 110540
  const pts = ring.slice(0, 4).map(([x, y]) => [x * kx, y * ky])
  // orientación (área con signo) para saber hacia dónde es "afuera"
  let a = 0; for (let i = 0; i < 4; i++) { const [x1, y1] = pts[i], [x2, y2] = pts[(i + 1) % 4]; a += x1 * y2 - x2 * y1 }
  const sgn = a > 0 ? 1 : -1
  const out = pts.map((p, i) => {
    const prev = pts[(i + 3) % 4], next = pts[(i + 1) % 4]
    const n = (u: number[], v: number[]) => { const dx = v[0] - u[0], dy = v[1] - u[1], L = Math.hypot(dx, dy) || 1; return [sgn * dy / L, -sgn * dx / L] }
    const n1 = n(prev, p), n2 = n(p, next)
    return [(p[0] + (n1[0] + n2[0]) * m) / kx, (p[1] + (n1[1] + n2[1]) * m) / ky]
  })
  return [...out, out[0]]
}

function pointInRing(lon: number, lat: number, ring: number[][]) {
  let inside = false
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const [xi, yi] = ring[i], [xj, yj] = ring[j]
    if ((yi > lat) !== (yj > lat) && lon < ((xj - xi) * (lat - yi)) / (yj - yi) + xi) inside = !inside
  }
  return inside
}
function ringBbox(ring: number[][]): [number, number, number, number] {
  const xs = ring.map(c => c[0]), ys = ring.map(c => c[1])
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]
}

export default function AnnotationMode({ map, api, clerkId, jobId, initialCell, onExit }: {
  map: maplibregl.Map; api: string; clerkId: string; jobId: string
  initialCell?: string | null; onExit: () => void
}) {
  const headers = useMemo(() => ({ 'x-clerk-id': clerkId, 'Content-Type': 'application/json' }), [clerkId])

  const [ctx, setCtx] = useState<JobCtx | null>(null)
  const [fatal, setFatal] = useState<string | null>(null)
  const [grid, setGrid] = useState<GeoJSON.FeatureCollection | null>(null)
  const [gridMeta, setGridMeta] = useState<{ source: string; resampled: boolean; tile_size: number } | null>(null)
  const [rounds, setRounds] = useState<{ rounds: Round[]; open_round_cells: RoundCell[] } | null>(null)

  const [cell, setCell] = useState<Cell | null>(null)
  const [loadingCell, setLoadingCell] = useState(false)
  const [points, setPoints] = useState<Pt[]>([])
  // Historial en refs (no en updaters de estado: React los corre 2 veces en dev)
  const histRef = useRef<Pt[][]>([])
  const futRef = useRef<Pt[][]>([])
  const [, bump] = useState(0)
  const history = histRef.current, future = futRef.current
  const setHistory = (h: Pt[][]) => { histRef.current = h.slice(-100); bump(n => n + 1) }
  const setFuture = (f: Pt[][]) => { futRef.current = f.slice(0, 100); bump(n => n + 1) }
  const [tool, setTool] = useState<Tool>('add')
  const [showProd, setShowProd] = useState(true)
  const [saveState, setSaveState] = useState<SaveState>('idle')
  const [saveMsg, setSaveMsg] = useState<string | null>(null)
  const [box, setBox] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [collapsed, setCollapsed] = useState(false)
  // Aviso tras decidir una celda, con atajo a la siguiente sugerida (1e)
  const [toast, setToast] = useState<{ text: string; done: string } | null>(null)
  // Vista general: todos los puntos del modelo (vector tiles) + conteo por celda
  const [showModel, setShowModel] = useState(true)
  const [suggested, setSuggested] = useState<Suggested[]>([])
  const [modelTotal, setModelTotal] = useState<number | null>(null)
  const [sugSort, setSugSort] = useState<'score' | 'n_asc' | 'n_desc'>('score')
  const [showGrid, setShowGrid] = useState(true)
  const [showFlags, setShowFlags] = useState(true)
  const viewRef = useRef({ showGrid, showFlags })
  viewRef.current = { showGrid, showFlags }
  // Capas de referencia
  const [refVecs, setRefVecs] = useState<RefVec[] | null>(null)
  const [refOn, setRefOn] = useState<Record<string, RefStyle>>({})
  const [refOpen, setRefOpen] = useState<Partial<Record<RefGroup, boolean>>>({})
  const [refQuery, setRefQuery] = useState('')
  const refOnRef = useRef(refOn)
  refOnRef.current = refOn
  // "Descartar celdas dentro de un polígono": capa elegida → próximo click en el mapa
  const [pickVec, setPickVec] = useState<string | null>(null)
  const pickVecRef = useRef<string | null>(null)
  pickVecRef.current = pickVec
  const [pick, setPick] = useState<PickResult | null>(null)
  const [pickBusy, setPickBusy] = useState(false)
  const pickPt = useRef<{ lon: number; lat: number } | null>(null)

  // Refs para los handlers del mapa (se registran una sola vez)
  const showModelRef = useRef(true)
  showModelRef.current = showModel
  const S = useRef({ cell, points, tool, showProd })
  S.current = { cell, points, tool, showProd }
  const gridRef = useRef<GeoJSON.FeatureCollection | null>(null)
  gridRef.current = grid
  const versionRef = useRef(0)
  const dirtyRef = useRef(false)
  const metaRef = useRef<{ purpose?: Purpose; start_mode?: StartMode; status?: CellStatus }>({})
  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const inFlight = useRef<Promise<boolean> | null>(null)
  const retryN = useRef(0)
  const dragRef = useRef<{ k: number } | null>(null)
  const boxStart = useRef<{ x: number; y: number } | null>(null)
  const boxRef = useRef<{ x0: number; y0: number; x1: number; y1: number } | null>(null)

  // ── Carga inicial ──────────────────────────────────────────────────────────
  const fetchRounds = useCallback(async (modelId: string) => {
    try {
      const r = await fetch(`${api}/annotation/rounds?model_id=${modelId}`, { headers })
      if (r.ok) setRounds(await r.json())
    } catch { /* panel no crítico */ }
  }, [api, headers])

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetch(`${api}/annotation/job?job_id=${jobId}`, { headers })
        const d = await r.json().catch(() => ({}))
        if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `Error ${r.status}`)
        if (cancelled) return
        setCtx(d)
        fetchRounds(d.job.model_id)
        const g = await fetch(`${api}/annotation/grid?job_id=${jobId}`, { headers })
        const gd = await g.json().catch(() => ({}))
        if (!g.ok) throw new Error(typeof gd.detail === 'string' ? gd.detail : `Error ${g.status} al calcular la grilla`)
        if (cancelled) return
        setGrid({ type: 'FeatureCollection', features: gd.features })
        setSuggested(gd.suggested || []); setModelTotal(gd.model_total ?? null)
        setGridMeta({ source: gd.grid.source, resampled: gd.grid.resampled, tile_size: gd.grid.tile_size })
      } catch (e) {
        if (!cancelled) setFatal(e instanceof Error ? e.message : String(e))
      }
    })()
    return () => { cancelled = true }
  }, [api, headers, jobId, fetchRounds])

  // ── Capas de referencia: lista + estilo recordado (localStorage, por job) ──
  const refKey = `ann-ref-${jobId}`
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const r = await fetch(`${api}/annotation/reference-vectors?job_id=${jobId}`, { headers })
        const d = await r.json().catch(() => ({}))
        if (cancelled) return
        const list: RefVec[] = r.ok ? (d.vectors || []) : []
        setRefVecs(list)
        try {
          const raw = localStorage.getItem(refKey)
          const saved = JSON.parse(raw || '{}') as Record<string, RefStyle>
          const ok = new Set(list.map(v => v.id))
          const on = Object.fromEntries(Object.entries(saved).filter(([id]) => ok.has(id)))
          // Primera vez en este job: prender el shape del propio conteo (su AOI).
          const jobVec = list.find(v => v.group === 'job')
          if (raw === null && jobVec) on[jobVec.id] = { color: REF_COLORS[0], opacity: 1, fill: false }
          setRefOn(on)
        } catch { /* sin storage */ }
      } catch { if (!cancelled) setRefVecs([]) }
    })()
    return () => { cancelled = true }
  }, [api, headers, jobId, refKey])
  useEffect(() => { try { localStorage.setItem(refKey, JSON.stringify(refOn)) } catch { /* sin storage */ } }, [refOn, refKey])

  // Orden completo de nuestras capas: imagen → referencias → resto de ANN_LAYERS
  const annOrder = useCallback((): string[] => {
    const refs: string[] = []
    for (const id of Object.keys(refOnRef.current)) { const r = refIds(id); refs.push(r.fill, r.line, r.pt) }
    return [ANN_LAYERS[0], ...refs, 'ann-ref-pick-fill', 'ann-ref-pick-line', ...ANN_LAYERS.slice(1)]
  }, [])

  const applyView = useCallback(() => {
    const { showGrid: g, showFlags: f } = viewRef.current
    for (const id of GRID_LINE_LAYERS) if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', g ? 'visible' : 'none')
    for (const id of FLAG_LAYERS) if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', f ? 'visible' : 'none')
    if (map.getLayer('ann-grid-fill')) map.setPaintProperty('ann-grid-fill', 'fill-opacity', g ? GRID_FILL_OPACITY : 0)
  }, [map])

  const syncRefLayers = useCallback(() => {
    if (!map.isStyleLoaded()) return
    const on = refOnRef.current
    // sacar las apagadas
    for (const l of map.getStyle()?.layers || []) {
      const m = /^ann-ref-([0-9a-f-]{36})-(fill|line|pt)$/.exec(l.id)
      if (m && !on[m[1]]) map.removeLayer(l.id)
    }
    for (const src of Object.keys(map.getStyle()?.sources || {})) {
      const m = /^ann-ref-src-([0-9a-f-]{36})$/.exec(src)
      if (m && !on[m[1]]) map.removeSource(src)
    }
    for (const [id, st] of Object.entries(on)) {
      const r = refIds(id)
      if (!map.getSource(r.src)) map.addSource(r.src, { type: 'vector', minzoom: 0, maxzoom: 16,
        tiles: [`${api}/annotation/jobs/${jobId}/ref-vectors/${id}/{z}/{x}/{y}?clerk_id=${encodeURIComponent(clerkId)}`] })
      if (!map.getLayer(r.fill)) map.addLayer({ id: r.fill, type: 'fill', source: r.src, 'source-layer': 'layer', filter: REF_POLY,
        paint: { 'fill-color': st.color, 'fill-opacity': 0 } })
      if (!map.getLayer(r.line)) map.addLayer({ id: r.line, type: 'line', source: r.src, 'source-layer': 'layer',
        filter: ['!', REF_PT] as maplibregl.FilterSpecification, paint: { 'line-color': st.color, 'line-width': 2 } })
      if (!map.getLayer(r.pt)) map.addLayer({ id: r.pt, type: 'circle', source: r.src, 'source-layer': 'layer', filter: REF_PT,
        paint: { 'circle-radius': 3, 'circle-color': st.color, 'circle-stroke-color': '#111111', 'circle-stroke-width': 0.8 } })
      map.setPaintProperty(r.fill, 'fill-color', st.color)
      map.setPaintProperty(r.fill, 'fill-opacity', st.fill ? 0.3 * st.opacity : 0)
      map.setPaintProperty(r.line, 'line-color', st.color)
      map.setPaintProperty(r.line, 'line-opacity', st.opacity)
      map.setPaintProperty(r.pt, 'circle-color', st.color)
      map.setPaintProperty(r.pt, 'circle-opacity', st.opacity)
    }
  }, [map, api, jobId, clerkId])

  // ── Capas del mapa ─────────────────────────────────────────────────────────
  const dimData = useCallback((): GeoJSON.FeatureCollection => {
    const c = S.current.cell
    if (!c) return EMPTY_FC
    return { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {}, geometry: {
      type: 'Polygon', coordinates: [[[-180, -85], [180, -85], [180, 85], [-180, 85], [-180, -85]], c.cell_geometry.coordinates[0]],
    } }] }
  }, [])
  const ptsData = useCallback((pts: Pt[]): GeoJSON.FeatureCollection => {
    // Un punto del modelo cuya posición ya no coincide con la original = movido
    const orig = new Set((S.current.cell?.prod_points || []).map(p => ptKey(p.lon, p.lat)))
    return {
      type: 'FeatureCollection',
      features: pts.map(p => ({ type: 'Feature', properties: {
        k: p.k, src: p.src, edited: p.src === 'new' || !orig.has(ptKey(p.lon, p.lat)) },
        geometry: { type: 'Point', coordinates: [p.lon, p.lat] } })),
    }
  }, [])
  const prodData = useCallback((): GeoJSON.FeatureCollection => {
    const c = S.current.cell
    // Referencia del modelo: anillos en AMBOS modos mientras el toggle esté
    // activo (por defecto sí) — así se ve lo que había aunque se haya borrado.
    if (!c || !c.start_mode || !S.current.showProd) return EMPTY_FC
    return { type: 'FeatureCollection', features: c.prod_points.map(p => ({ type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [p.lon, p.lat] } })) }
  }, [])
  const neighData = useCallback((): GeoJSON.FeatureCollection => {
    const c = S.current.cell
    return { type: 'FeatureCollection', features: (c?.neighbor_points || []).map(p => ({ type: 'Feature', properties: { cell: p.cell },
      geometry: { type: 'Point', coordinates: [p.lon, p.lat] } })) }
  }, [])
  const activeData = useCallback((): GeoJSON.FeatureCollection => {
    const c = S.current.cell
    if (!c) return EMPTY_FC
    const feats: GeoJSON.Feature[] = [{ type: 'Feature', properties: { kind: 'tile', status: c.status }, geometry: c.cell_geometry }]
    if (c.clip_geometry) feats.push({ type: 'Feature', properties: { kind: 'clip' }, geometry: c.clip_geometry })
    feats.push({ type: 'Feature', properties: { kind: 'band' }, geometry: { type: 'Polygon', coordinates: [bandRing(c.cell_geometry.coordinates[0], c.band_m ?? BAND_M)] } })
    return { type: 'FeatureCollection', features: feats }
  }, [])

  const setSrc = useCallback((id: string, data: GeoJSON.FeatureCollection) => {
    const s = map.getSource(id) as maplibregl.GeoJSONSource | undefined
    if (s) s.setData(data)
  }, [map])

  const ensureLayers = useCallback(() => {
    if (!map.isStyleLoaded()) return
    const url = ctx?.input_layer?.cog_url
    if (url && !map.getSource('ann-input')) {
      map.addSource('ann-input', { type: 'raster', url: `cog://${url}`, tileSize: 256 })
      // Siempre DEBAJO de la grilla/puntos: la URL llega después que las
      // capas vectoriales, así que sin beforeId quedaba tapando todo.
      map.addLayer({ id: 'ann-input', type: 'raster', source: 'ann-input' },
        map.getLayer('ann-grid-fill') ? 'ann-grid-fill' : undefined)
    }
    const add = (id: string, data: GeoJSON.FeatureCollection) => {
      if (!map.getSource(id)) map.addSource(id, { type: 'geojson', data })
    }
    add('ann-grid', gridRef.current || EMPTY_FC)
    add('ann-dim', dimData())
    add('ann-active', activeData())
    add('ann-prod', prodData())
    add('ann-pts', ptsData(S.current.points))
    add('ann-neigh', neighData())
    add('ann-x', discardedX(gridRef.current))
    if (!map.getSource('ann-model')) {
      map.addSource('ann-model', { type: 'vector', minzoom: 13, maxzoom: 18,
        tiles: [`${api}/annotation/jobs/${jobId}/points/{z}/{x}/{y}?clerk_id=${encodeURIComponent(clerkId)}`] })
    }
    const statusColor = ['match', ['get', 'status'], 'lista', STATUS_COLOR.lista, 'en_edicion', STATUS_COLOR.en_edicion,
      'descartada', STATUS_COLOR.descartada, STATUS_COLOR.sin_revisar] as maplibregl.ExpressionSpecification
    if (!map.getLayer('ann-grid-fill')) {
      // Relleno muy suave (≤0,15) y NUNCA sobre la celda que se está editando
      // (filtro por 'key', ver efecto de la celda activa): la imagen se ve limpia.
      const ac = S.current.cell
      map.addLayer({ id: 'ann-grid-fill', type: 'fill', source: 'ann-grid',
        ...(ac ? { filter: ['!=', ['get', 'key'], `${ac.ix}_${ac.iy}`] as maplibregl.FilterSpecification } : {}), paint: {
        'fill-color': statusColor,
        'fill-opacity': GRID_FILL_OPACITY,
      } })
      // Línea de grilla con "halo" oscuro debajo: se lee sobre cualquier imagen
      map.addLayer({ id: 'ann-grid-casing', type: 'line', source: 'ann-grid', paint: {
        'line-color': '#111827', 'line-width': 4, 'line-opacity': 0.6 } })
      map.addLayer({ id: 'ann-grid-line', type: 'line', source: 'ann-grid', filter: ['!=', ['get', 'purpose'], 'control'], paint: {
        'line-color': ['match', ['get', 'status'], 'sin_revisar', '#FFFFFF', statusColor], 'line-width': 2 } })
      map.addLayer({ id: 'ann-grid-line-ctrl', type: 'line', source: 'ann-grid', filter: ['==', ['get', 'purpose'], 'control'], paint: {
        'line-color': ['match', ['get', 'status'], 'sin_revisar', '#FFFFFF', statusColor], 'line-width': 2, 'line-dasharray': [2, 1.5] } })
      map.addLayer({ id: 'ann-x', type: 'line', source: 'ann-x', paint: {
        'line-color': STATUS_COLOR.descartada, 'line-width': 2, 'line-opacity': 0.9 } })
      // Celdas sugeridas: borde magenta con halo
      const flagFilter = ['in', ['get', 'flag'], ['literal', ['bajo', 'alto', 'vacia']]] as maplibregl.FilterSpecification
      map.addLayer({ id: 'ann-flag-casing', type: 'line', source: 'ann-grid', filter: flagFilter,
        paint: { 'line-color': '#111827', 'line-width': 5, 'line-opacity': 0.6 } })
      map.addLayer({ id: 'ann-flag', type: 'line', source: 'ann-grid', filter: flagFilter,
        paint: { 'line-color': FLAG_COLOR, 'line-width': 2.5 } })
      // TODOS los puntos del modelo (tiles MVT; completos desde zoom 16)
      const vis = S.current.cell || !showModelRef.current ? 'none' : 'visible'
      map.addLayer({ id: 'ann-model-pts', type: 'circle', source: 'ann-model', 'source-layer': 'points', minzoom: 13,
        layout: { visibility: vis }, paint: {
          'circle-color': PT_PROD, 'circle-opacity': 1,
          'circle-radius': ['interpolate', ['linear'], ['zoom'], 13, 0.8, 15, 1.2, 17, 2, 19, 3.5, 21, 4.5],
          'circle-stroke-color': '#111111',
          'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 13, 0.25, 17, 0.8, 19, 1.1],
        } })
      // Conteo del modelo por celda (solo si el estilo tiene fuentes)
      if (map.getStyle()?.glyphs) {
        map.addLayer({ id: 'ann-count', type: 'symbol', source: 'ann-grid', minzoom: 16.5,
          filter: ['has', 'n_model'],
          layout: { visibility: vis, 'text-field': ['to-string', ['get', 'n_model']], 'text-size': 12,
            'text-font': ['Open Sans Bold', 'Arial Unicode MS Bold'], 'text-allow-overlap': false },
          paint: { 'text-color': '#111827', 'text-halo-color': '#FFFFFF', 'text-halo-width': 1.5 } })
      }
      map.addLayer({ id: 'ann-dim', type: 'fill', source: 'ann-dim', paint: { 'fill-color': '#000', 'fill-opacity': 0.55 } })
      map.addLayer({ id: 'ann-active-casing', type: 'line', source: 'ann-active', filter: ['==', ['get', 'kind'], 'tile'],
        paint: { 'line-color': '#111827', 'line-width': 6, 'line-opacity': 0.75 } })
      map.addLayer({ id: 'ann-active-tile', type: 'line', source: 'ann-active', filter: ['==', ['get', 'kind'], 'tile'],
        paint: { 'line-color': ['match', ['get', 'status'], 'sin_revisar', '#FFFFFF', statusColor], 'line-width': 3 } })
      // Banda de borde (1 m): contorno tenue punteado
      map.addLayer({ id: 'ann-active-band', type: 'line', source: 'ann-active', filter: ['==', ['get', 'kind'], 'band'],
        paint: { 'line-color': '#FFFFFF', 'line-width': 1, 'line-opacity': 0.55, 'line-dasharray': [2, 2] } })
      // Copas de celdas vecinas cerca del borde: referencia de solo lectura
      map.addLayer({ id: 'ann-neigh', type: 'circle', source: 'ann-neigh', paint: {
        'circle-radius': PT_RADIUS, 'circle-color': '#9CA3AF', 'circle-opacity': 0.9,
        'circle-stroke-width': 1.2, 'circle-stroke-color': '#FFFFFF' } })
      map.addLayer({ id: 'ann-active-clip', type: 'line', source: 'ann-active', filter: ['==', ['get', 'kind'], 'clip'],
        paint: { 'line-color': '#F97316', 'line-width': 1.5, 'line-dasharray': [1, 1] } })
      // Referencia del modelo: anillo amarillo hueco, más grande que el punto
      // (un punto del modelo intacto se ve como punto amarillo con su anillo)
      map.addLayer({ id: 'ann-prod', type: 'circle', source: 'ann-prod', paint: {
        'circle-radius': PT_RADIUS + 2.5, 'circle-opacity': 0,
        'circle-stroke-width': 1.6, 'circle-stroke-color': PT_PROD, 'circle-stroke-opacity': 1,
      } })
      map.addLayer({ id: 'ann-pts', type: 'circle', source: 'ann-pts', paint: {
        'circle-radius': PT_RADIUS, 'circle-opacity': 1,
        'circle-color': ['case', ['get', 'edited'], PT_EDIT, PT_PROD],
        'circle-stroke-width': 1.2, 'circle-stroke-color': '#111111', 'circle-stroke-opacity': 1,
      } })
    }
    // Polígono elegido para "descartar celdas dentro" (resaltado)
    add('ann-ref-pick', EMPTY_FC)
    if (!map.getLayer('ann-ref-pick-fill')) {
      map.addLayer({ id: 'ann-ref-pick-fill', type: 'fill', source: 'ann-ref-pick', paint: { 'fill-color': '#EF4444', 'fill-opacity': 0.2 } })
      map.addLayer({ id: 'ann-ref-pick-line', type: 'line', source: 'ann-ref-pick', paint: { 'line-color': '#EF4444', 'line-width': 3, 'line-dasharray': [2, 1] } })
    }
    syncRefLayers()
    applyView()
    // Las capas propias de la cuenta (/layers) y las de resultados llegan
    // DESPUÉS y MapLibre las agrega arriba de todo: sin esto tapaban la
    // grilla y los puntos con la imagen al 85 % de opacidad.
    const ids = (map.getStyle()?.layers || []).map(l => l.id)
    const present = annOrder().filter(id => ids.includes(id))
    const tail = ids.slice(ids.length - present.length)
    if (present.some((id, i) => tail[i] !== id)) for (const id of present) map.moveLayer(id)
  }, [map, ctx, dimData, activeData, prodData, ptsData, neighData, api, jobId, clerkId, syncRefLayers, annOrder, applyView])
  useEffect(() => { applyView() }, [showGrid, showFlags, applyView])
  // Prender/apagar/cambiar estilo de una referencia → aplicar y reordenar
  useEffect(() => { ensureLayers() }, [refOn, ensureLayers])

  useEffect(() => {
    ensureLayers()
    const onStyle = () => ensureLayers()
    map.on('style.load', onStyle)
    map.on('idle', onStyle)
    return () => { map.off('style.load', onStyle); map.off('idle', onStyle) }
  }, [map, ensureLayers])

  // Al salir del modo anotación, sacar todo lo nuestro del mapa
  useEffect(() => () => {
    for (const id of [...ANN_LAYERS].reverse())
      if (map.getLayer(id)) map.removeLayer(id)
    for (const l of map.getStyle()?.layers || []) if (l.id.startsWith('ann-ref-')) map.removeLayer(l.id)
    for (const src of Object.keys(map.getStyle()?.sources || {})) if (src.startsWith('ann-ref-')) map.removeSource(src)
    for (const id of ['ann-pts', 'ann-neigh', 'ann-prod', 'ann-active', 'ann-dim', 'ann-x', 'ann-model', 'ann-grid', 'ann-input'])
      if (map.getSource(id)) map.removeSource(id)
    map.dragPan.enable(); map.doubleClickZoom.enable()
  }, [map])

  useEffect(() => { if (grid) { setSrc('ann-grid', grid); setSrc('ann-x', discardedX(grid)) } }, [grid, setSrc])
  // Puntos/conteo del modelo: visibles en la vista general (no dentro de una
  // celda abierta, donde se editan los puntos de esa celda)
  useEffect(() => {
    const v = showModel && !cell ? 'visible' : 'none'
    for (const id of MODEL_LAYERS) if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', v)
  }, [map, showModel, cell])

  // Sin relleno sobre la celda activa
  const activeKey = cell ? `${cell.ix}_${cell.iy}` : null
  useEffect(() => {
    if (!map.getLayer('ann-grid-fill')) return
    map.setFilter('ann-grid-fill', activeKey ? ['!=', ['get', 'key'], activeKey] : null)
  }, [map, activeKey, grid])
  useEffect(() => { setSrc('ann-pts', ptsData(points)) }, [points, setSrc, ptsData])
  useEffect(() => {
    setSrc('ann-dim', dimData()); setSrc('ann-active', activeData()); setSrc('ann-prod', prodData()); setSrc('ann-neigh', neighData())
  }, [cell, showProd, setSrc, dimData, activeData, prodData, neighData])

  // Encuadre inicial a la grilla (si no se pidió una celda puntual)
  const fittedRef = useRef(false)
  useEffect(() => {
    if (!grid || fittedRef.current || initialCell) return
    fittedRef.current = true
    let [a, b, c, d] = [180, 90, -180, -90]
    for (const f of grid.features) {
      const g = f.geometry as GeoJSON.Polygon | GeoJSON.MultiPolygon
      const rings = g.type === 'Polygon' ? [g.coordinates[0]] : g.coordinates.map(p => p[0])
      for (const r of rings) for (const [x, y] of r) { a = Math.min(a, x); b = Math.min(b, y); c = Math.max(c, x); d = Math.max(d, y) }
    }
    if (a < c) map.fitBounds([[a, b], [c, d]], { padding: 60, duration: 800 })
  }, [grid, initialCell, map])

  // ── Guardado ───────────────────────────────────────────────────────────────
  const updateGridFeature = useCallback((ix: number, iy: number, props: Record<string, unknown>) => {
    setGrid(prev => prev && ({ ...prev, features: prev.features.map(f =>
      f.properties?.ix === ix && f.properties?.iy === iy ? { ...f, properties: { ...f.properties, ...props } } : f) }))
  }, [])

  const doSave = useCallback(async (): Promise<boolean> => {
    const c = S.current.cell
    if (!c) return true
    if (inFlight.current) { await inFlight.current; if (!dirtyRef.current) return true }
    if (!dirtyRef.current) return true
    dirtyRef.current = false
    const meta = metaRef.current
    metaRef.current = {}
    const body = { version: versionRef.current, points: stripKeys(S.current.points), status: meta.status ?? 'en_edicion',
                   ...(meta.purpose ? { purpose: meta.purpose } : {}), ...(meta.start_mode ? { start_mode: meta.start_mode } : {}) }
    setSaveState('saving')
    const p = (async () => {
      try {
        const r = await fetch(`${api}/annotation/cells/${c.id}`, { method: 'PUT', headers, body: JSON.stringify(body) })
        const d = await r.json().catch(() => ({}))
        if (r.status === 409 && d?.detail?.current) {
          setSaveState('conflict')
          setSaveMsg('Esta celda cambió en otra pestaña o la editó otra persona.')
          return false
        }
        if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `HTTP ${r.status}`)
        versionRef.current = d.version
        retryN.current = 0
        setCell(prev => prev && prev.id === d.id ? { ...prev, version: d.version, status: d.status, purpose: d.purpose,
          start_mode: d.start_mode, n_added: d.n_added, n_deleted: d.n_deleted } : prev)
        updateGridFeature(c.ix, c.iy, { status: d.status, purpose: d.purpose, cell_id: d.id, n_points: d.points?.length ?? 0 })
        setSaveState(dirtyRef.current ? 'pending' : 'saved'); setSaveMsg(null)
        return true
      } catch (e) {
        // Reintento con backoff; el estado local se conserva.
        dirtyRef.current = true
        metaRef.current = { ...meta, ...metaRef.current }
        retryN.current += 1
        const wait = Math.min(30000, 2000 * 2 ** (retryN.current - 1))
        setSaveState('error')
        setSaveMsg(`No se pudo guardar (${e instanceof Error ? e.message : 'error de red'}). Reintento en ${Math.round(wait / 1000)} s.`)
        if (saveTimer.current) clearTimeout(saveTimer.current)
        saveTimer.current = setTimeout(() => { doSaveRef.current() }, wait)
        return false
      }
    })()
    inFlight.current = p
    const ok = await p
    inFlight.current = null
    return ok
  }, [api, headers, updateGridFeature])
  const doSaveRef = useRef(doSave)
  doSaveRef.current = doSave

  const scheduleSave = useCallback(() => {
    dirtyRef.current = true
    setSaveState(s => (s === 'error' || s === 'conflict') ? s : 'pending')
    if (saveTimer.current) clearTimeout(saveTimer.current)
    saveTimer.current = setTimeout(() => { doSaveRef.current() }, AUTOSAVE_MS)
  }, [])

  const flush = useCallback(async () => {
    if (saveTimer.current) { clearTimeout(saveTimer.current); saveTimer.current = null }
    if (dirtyRef.current || inFlight.current) return doSaveRef.current()
    return true
  }, [])

  useEffect(() => {
    const h = (e: BeforeUnloadEvent) => { if (dirtyRef.current || inFlight.current) { e.preventDefault(); e.returnValue = '' } }
    window.addEventListener('beforeunload', h)
    return () => window.removeEventListener('beforeunload', h)
  }, [])

  // ── Edición ────────────────────────────────────────────────────────────────
  const commit = useCallback((next: Pt[]) => {
    setHistory([...histRef.current, S.current.points])
    setFuture([])
    setPoints(next)
    S.current.points = next
    scheduleSave()
  }, [scheduleSave])

  const undo = useCallback(() => {
    const h = histRef.current
    if (!h.length) return
    const prev = h[h.length - 1]
    setFuture([S.current.points, ...futRef.current])
    setHistory(h.slice(0, -1))
    setPoints(prev); S.current.points = prev; scheduleSave()
  }, [scheduleSave])
  const redo = useCallback(() => {
    const f = futRef.current
    if (!f.length) return
    const nxt = f[0]
    setHistory([...histRef.current, S.current.points])
    setFuture(f.slice(1))
    setPoints(nxt); S.current.points = nxt; scheduleSave()
  }, [scheduleSave])

  // Encuadre de la celda dejando libre el lado del panel (si no, parte de la
  // celda y sus puntos quedaban debajo del panel, sin poder clickearlos).
  const collapsedRef = useRef(false)
  collapsedRef.current = collapsed
  const cellPadding = useCallback(() => {
    const w = map.getContainer().clientWidth
    // panel fijo de 360 px + 12 de margen + aire para que la banda de 1 m del
    // borde derecho no quede debajo del panel
    const right = collapsedRef.current ? 48 : Math.min(430, Math.round(w * 0.5))
    return { top: 48, bottom: 48, left: 48, right }
  }, [map])

  const openCell = useCallback(async (ix: number, iy: number) => {
    if (S.current.cell && S.current.cell.ix === ix && S.current.cell.iy === iy) return
    const ok = await flush()
    if (!ok && dirtyRef.current) { setNotice('Hay cambios sin guardar en la celda actual — esperá a que se guarden.'); return }
    setLoadingCell(true); setNotice(null); setToast(null)
    try {
      const r = await fetch(`${api}/annotation/cells?job_id=${jobId}&ix=${ix}&iy=${iy}`, { headers })
      const d = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `HTTP ${r.status}`)
      const c = d as Cell
      versionRef.current = c.version
      dirtyRef.current = false; metaRef.current = {}; retryN.current = 0
      setSaveState('idle'); setSaveMsg(null)
      setHistory([]); setFuture([])
      const pts = c.points ? withKeys(c.points) : []
      S.current.cell = c; S.current.points = pts
      setCell(c); setPoints(pts)
      setTool('add')
      map.doubleClickZoom.disable()
      const [a, b, cc, dd] = ringBbox(c.cell_geometry.coordinates[0])
      map.fitBounds([[a, b], [cc, dd]], { padding: cellPadding(), duration: 600 })
    } catch (e) {
      setNotice(`No se pudo abrir la celda: ${e instanceof Error ? e.message : e}`)
    } finally { setLoadingCell(false) }
  }, [api, headers, jobId, flush, map, cellPadding])

  const closeCell = useCallback(async () => {
    await flush()
    S.current.cell = null; S.current.points = []
    setCell(null); setPoints([]); setHistory([]); setFuture([]); setBox(null)
    map.doubleClickZoom.enable(); map.dragPan.enable()
    if (ctx) fetchRounds(ctx.job.model_id)
  }, [flush, map, ctx, fetchRounds])

  const chooseStart = useCallback((mode: StartMode) => {
    const c = S.current.cell
    if (!c) return
    const pts = mode === 'modelo' ? withKeys(c.prod_points) : []
    const nc = { ...c, start_mode: mode, points: stripKeys(pts) }
    S.current.cell = nc; S.current.points = pts
    setCell(nc); setPoints(pts); setHistory([]); setFuture([])
    metaRef.current = { ...metaRef.current, start_mode: mode }
    dirtyRef.current = true
    flush()
  }, [flush])

  const setPurpose = useCallback((p: Purpose) => {
    const c = S.current.cell
    if (!c || c.purpose === p) return
    setCell({ ...c, purpose: p })
    metaRef.current = { ...metaRef.current, purpose: p }
    scheduleSave()
  }, [scheduleSave])

  // "Lista" y su uso (entrenamiento / control) se deciden juntos (1e)
  const markReady = useCallback(async (purpose?: Purpose) => {
    const c = S.current.cell
    if (!c || !c.start_mode) return
    if (purpose && c.purpose !== purpose) {
      const nc = { ...c, purpose }
      S.current.cell = nc; setCell(nc)
      metaRef.current = { ...metaRef.current, purpose }
      dirtyRef.current = true
    }
    if (!(await flush())) { setNotice('No se pudo guardar; la celda no se marcó lista.'); return }
    try {
      const r = await fetch(`${api}/annotation/cells/${c.id}/ready`, { method: 'POST', headers })
      const d = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `HTTP ${r.status}`)
      updateGridFeature(c.ix, c.iy, { status: 'lista', purpose: d.purpose, cell_id: d.id })
      versionRef.current = d.version
      setToast({ text: `Celda ${c.ix},${c.iy} lista · ${d.purpose === 'control' ? 'control' : 'entrenamiento'} ✓`, done: `${c.ix}_${c.iy}` })
      await closeCell()
    } catch (e) { setNotice(`No se pudo marcar lista: ${e instanceof Error ? e.message : e}`) }
  }, [api, headers, flush, closeCell, updateGridFeature])

  const discardCell = useCallback(async () => {
    const c = S.current.cell
    if (!c) return
    if (!(await flush())) { setNotice('No se pudo guardar; la celda no se descartó.'); return }
    try {
      const r = await fetch(`${api}/annotation/cells/${c.id}/discard`, { method: 'POST', headers })
      const d = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `HTTP ${r.status}`)
      updateGridFeature(c.ix, c.iy, { status: 'descartada', cell_id: d.id })
      versionRef.current = d.version
      setToast({ text: `Celda ${c.ix},${c.iy} descartada (no entra en la ronda; los puntos quedan guardados)`, done: `${c.ix}_${c.iy}` })
      await closeCell()
    } catch (e) { setNotice(`No se pudo descartar: ${e instanceof Error ? e.message : e}`) }
  }, [api, headers, flush, closeCell, updateGridFeature])

  const reopenCell = useCallback(() => {
    const c = S.current.cell
    if (!c) return
    const nc = { ...c, status: 'en_edicion' as CellStatus }
    S.current.cell = nc; setCell(nc)
    metaRef.current = { ...metaRef.current, status: 'en_edicion' }
    dirtyRef.current = true
    flush()
  }, [flush])

  // Vuelve a agregar los puntos del modelo que no estén en su posición
  // original (borrados o movidos). Deshacible como cualquier edición.
  const restoreProd = useCallback(() => {
    const c = S.current.cell
    if (!c) return
    const have = new Set(S.current.points.map(p => ptKey(p.lon, p.lat)))
    const missing = c.prod_points.filter(p => !have.has(ptKey(p.lon, p.lat)))
    if (!missing.length) { setNotice('Todos los puntos del modelo ya están en la celda.'); return }
    commit([...S.current.points, ...withKeys(missing.map(p => ({ ...p, src: 'prod' as const })))])
    setNotice(`Se restauraron ${missing.length} punto${missing.length > 1 ? 's' : ''} del modelo (Ctrl/⌘+Z para deshacer).`)
  }, [commit])

  const reloadAfterConflict = useCallback(async () => {
    const c = S.current.cell
    if (!c) return
    dirtyRef.current = false; metaRef.current = {}
    S.current.cell = null
    setCell(null)
    await openCell(c.ix, c.iy)
  }, [openCell])

  // ── Handlers del mapa ──────────────────────────────────────────────────────
  const hitPoint = useCallback((pt: { x: number; y: number }): number | null => {
    if (!map.getLayer('ann-pts')) return null
    const fs = map.queryRenderedFeatures([[pt.x - HIT_PX, pt.y - HIT_PX], [pt.x + HIT_PX, pt.y + HIT_PX]], { layers: ['ann-pts'] })
    if (!fs.length) return null
    // el más cercano
    let best: number | null = null, bd = Infinity
    for (const f of fs) {
      const [lon, lat] = (f.geometry as GeoJSON.Point).coordinates
      const p = map.project([lon, lat]); const d = (p.x - pt.x) ** 2 + (p.y - pt.y) ** 2
      if (d < bd) { bd = d; best = Number(f.properties?.k) }
    }
    return best
  }, [map])

  // ── Descartar celdas dentro de un polígono de referencia ─────────────────
  const reloadGrid = useCallback(async () => {
    try {
      const g = await fetch(`${api}/annotation/grid?job_id=${jobId}`, { headers })
      if (!g.ok) return
      const gd = await g.json()
      setGrid({ type: 'FeatureCollection', features: gd.features })
      setSuggested(gd.suggested || [])
    } catch { /* se ve al recargar */ }
  }, [api, headers, jobId])
  const clearPick = useCallback(() => {
    setPick(null); setPickVec(null); pickPt.current = null; setSrc('ann-ref-pick', EMPTY_FC)
  }, [setSrc])
  const runPick = useCallback(async (vectorId: string, lon: number, lat: number, dryRun: boolean) => {
    setPickBusy(true)
    try {
      const r = await fetch(`${api}/annotation/jobs/${jobId}/discard-in-polygon`, {
        method: 'POST', headers, body: JSON.stringify({ vector_id: vectorId, lon, lat, dry_run: dryRun }) })
      const d = await r.json().catch(() => ({}))
      if (!r.ok) { setNotice(typeof d.detail === 'string' ? d.detail : `Error ${r.status}`); return }
      if (dryRun) {
        pickPt.current = { lon, lat }
        setPick({ ...d, vector_id: vectorId })
        setSrc('ann-ref-pick', { type: 'FeatureCollection', features: [{ type: 'Feature', properties: {}, geometry: d.polygon }] })
      } else {
        clearPick()
        setToast({ text: `${d.discarded} celdas descartadas dentro del polígono.`, done: '' })
        await reloadGrid()
        if (ctx) fetchRounds(ctx.job.model_id)
      }
    } catch (e) {
      setNotice(e instanceof Error ? e.message : String(e))
    } finally { setPickBusy(false) }
  }, [api, headers, jobId, setSrc, clearPick, reloadGrid, ctx, fetchRounds])

  const handlersRef = useRef({ openCell, commit, hitPoint, scheduleSave, runPick })
  handlersRef.current = { openCell, commit, hitPoint, scheduleSave, runPick }

  useEffect(() => {
    const onClick = (e: maplibregl.MapMouseEvent) => {
      const { cell: c, tool: t, points: pts } = S.current
      const H = handlersRef.current
      if (!c) {
        if (pickVecRef.current) { H.runPick(pickVecRef.current, e.lngLat.lng, e.lngLat.lat, true); return }
        if (!map.getLayer('ann-grid-fill')) return
        const f = map.queryRenderedFeatures(e.point, { layers: ['ann-grid-fill'] })[0]
        if (f) H.openCell(Number(f.properties?.ix), Number(f.properties?.iy))
        return
      }
      if (!c.start_mode) return
      if (c.status === 'descartada' || c.status === 'lista') { setNotice('Esta celda ya está decidida: tocá "Reabrir" para editarla.'); return }
      const hit = H.hitPoint(e.point)
      if (t === 'delete' && hit !== null) { H.commit(pts.filter(p => p.k !== hit)); return }
      if (t === 'add' && hit === null) {
        const { lng, lat } = e.lngLat
        if (!pointInRing(lng, lat, bandRing(c.cell_geometry.coordinates[0], c.band_m ?? BAND_M))) {
          setNotice(`Ese punto queda fuera de la celda y de su borde de ${c.band_m ?? BAND_M} m.`); return }
        H.commit([...pts, { lon: lng, lat, src: 'new', k: _k++ }])
      }
    }
    const onDown = (e: maplibregl.MapMouseEvent) => {
      const { cell: c, tool: t } = S.current
      if (!c || !c.start_mode || c.status === 'descartada' || c.status === 'lista' || e.originalEvent.button !== 0) return
      if (t === 'box') {
        e.preventDefault(); map.dragPan.disable()
        boxStart.current = { x: e.point.x, y: e.point.y }
        boxRef.current = { x0: e.point.x, y0: e.point.y, x1: e.point.x, y1: e.point.y }
        setBox(boxRef.current)
        return
      }
      if (t === 'add' || t === 'move') {
        const hit = handlersRef.current.hitPoint(e.point)
        if (hit !== null) {
          e.preventDefault(); map.dragPan.disable()
          dragRef.current = { k: hit }
          histRef.current = [...histRef.current, S.current.points].slice(-100); futRef.current = []
        }
      }
    }
    const onMove = (e: maplibregl.MapMouseEvent) => {
      if (boxStart.current) {
        boxRef.current = { x0: boxStart.current.x, y0: boxStart.current.y, x1: e.point.x, y1: e.point.y }
        setBox(boxRef.current); return
      }
      if (dragRef.current) {
        const k = dragRef.current.k
        const next = S.current.points.map(p => p.k === k ? { ...p, lon: e.lngLat.lng, lat: e.lngLat.lat } : p)
        S.current.points = next; setPoints(next)
        return
      }
      const c = S.current.cell
      if (c && c.start_mode) {
        const over = handlersRef.current.hitPoint(e.point) !== null
        const t = S.current.tool
        map.getCanvas().style.cursor = t === 'box' ? 'crosshair' : over ? (t === 'delete' ? 'not-allowed' : 'grab') : t === 'add' ? 'crosshair' : ''
      } else if (!c && pickVecRef.current) {
        map.getCanvas().style.cursor = 'crosshair'
      } else if (!c && map.getLayer('ann-grid-fill')) {
        map.getCanvas().style.cursor = map.queryRenderedFeatures(e.point, { layers: ['ann-grid-fill'] }).length ? 'pointer' : ''
      }
    }
    const onUp = () => {
      if (boxStart.current) {
        const b = boxStart.current; boxStart.current = null
        const cur = boxRef.current; boxRef.current = null
        setBox(null)
        if (cur && (Math.abs(cur.x1 - b.x) > 3 || Math.abs(cur.y1 - b.y) > 3)) {
          const [x0, x1] = [Math.min(cur.x0, cur.x1), Math.max(cur.x0, cur.x1)]
          const [y0, y1] = [Math.min(cur.y0, cur.y1), Math.max(cur.y0, cur.y1)]
          const keep = S.current.points.filter(p => { const q = map.project([p.lon, p.lat]); return !(q.x >= x0 && q.x <= x1 && q.y >= y0 && q.y <= y1) })
          if (keep.length !== S.current.points.length) handlersRef.current.commit(keep)
        }
        map.dragPan.enable()
        return
      }
      if (dragRef.current) {
        dragRef.current = null
        map.dragPan.enable()
        const c = S.current.cell
        // Si se soltó fuera de la celda, se deshace el movimiento
        const moved = S.current.points
        if (c && moved.some(p => !pointInRing(p.lon, p.lat, bandRing(c.cell_geometry.coordinates[0], c.band_m ?? BAND_M)))) {
          const h = histRef.current, prev = h[h.length - 1]
          if (prev) { S.current.points = prev; setPoints(prev); histRef.current = h.slice(0, -1); bump(n => n + 1) }
          setNotice(`El punto no puede salir de la celda ni de su borde de ${c.band_m ?? BAND_M} m.`)
          return
        }
        handlersRef.current.scheduleSave()
      }
    }
    map.on('click', onClick)
    map.on('mousedown', onDown)
    map.on('mousemove', onMove)
    map.on('mouseup', onUp)
    return () => {
      map.off('click', onClick); map.off('mousedown', onDown); map.off('mousemove', onMove); map.off('mouseup', onUp)
      map.getCanvas().style.cursor = ''
    }
  }, [map])

  // ── Atajos de teclado ──────────────────────────────────────────────────────
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const tg = e.target as HTMLElement
      if (tg && (tg.tagName === 'INPUT' || tg.tagName === 'TEXTAREA' || tg.isContentEditable)) return
      const k = e.key.toLowerCase()
      const mod = e.metaKey || e.ctrlKey
      if (mod && k === 'z') { e.preventDefault(); if (e.shiftKey) redo(); else undo(); return }
      if (mod && k === 'y') { e.preventDefault(); redo(); return }
      if (mod) return
      if (e.key === 'Escape' && !S.current.cell && pickVecRef.current) { clearPick(); return }
      if (e.key === 'Escape') { if (boxStart.current) { boxStart.current = null; setBox(null); map.dragPan.enable() } else if (S.current.cell) closeCell(); return }
      if (k === 'g') { setShowGrid(v => !v); return }
      if (!S.current.cell) return
      if (k === 'a') setTool('add')
      else if (k === 'm') setTool('move')
      else if (k === 'd') setTool('delete')
      else if (k === 'b') setTool('box')
      else if (k === 'h') setShowProd(v => !v)
      else if (k === 'enter' && S.current.cell.status !== 'lista' && S.current.cell.status !== 'descartada') markReady('train')
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [undo, redo, closeCell, markReady, map, clearPick])

  // Celda pedida por URL (?cell=ix_iy), una vez cargada la grilla
  const initialDone = useRef(false)
  useEffect(() => {
    if (!grid || !initialCell || initialDone.current) return
    initialDone.current = true
    const [ix, iy] = initialCell.split('_').map(Number)
    if (Number.isFinite(ix) && Number.isFinite(iy)) openCell(ix, iy)
  }, [grid, initialCell, openCell])

  // ── Derivados para el panel ────────────────────────────────────────────────
  const jobCounts = useMemo(() => {
    const out = { total: 0, sin_revisar: 0, en_edicion: 0, lista: 0, descartada: 0 }
    for (const f of grid?.features || []) { out.total++; out[(f.properties?.status as CellStatus) || 'sin_revisar']++ }
    return out
  }, [grid])
  const cellStats = useMemo(() => {
    if (!cell) return null
    const prod = cell.prod_points.length
    const added = points.filter(p => p.src === 'new').length
    const kept = points.filter(p => p.src === 'prod').length
    const orig = new Set(cell.prod_points.map(p => ptKey(p.lon, p.lat)))
    const moved = points.filter(p => p.src === 'prod' && !orig.has(ptKey(p.lon, p.lat))).length
    return { prod, total: points.length, added, moved, deleted: Math.max(0, prod - kept) }
  }, [cell, points])
  const openRound = rounds?.rounds.find(r => r.state === 'en_curso') || null
  const sortedSug = useMemo(() => {
    const a = [...suggested]
    if (sugSort === 'n_asc') a.sort((x, y) => x.n - y.n)
    else if (sugSort === 'n_desc') a.sort((x, y) => y.n - x.n)
    return a
  }, [suggested, sugSort])
  const statusOf = useCallback((ix: number, iy: number) =>
    (grid?.features.find(f => f.properties?.ix === ix && f.properties?.iy === iy)?.properties?.status as CellStatus) || 'sin_revisar', [grid])

  // Diagnóstico: en prod el contenedor del mapa se salía de la ventana (la
  // barra de escala quedaba cortada). El panel ahora es position:fixed (no
  // depende de ese ancho); esto deja registrado CUÁNTO se sale y qué ancestro
  // es el que se pasa, para encontrar la causa real.
  const [overflowPx, setOverflowPx] = useState(0)
  useEffect(() => {
    const check = () => {
      const el = map.getContainer()
      const over = Math.round(el.getBoundingClientRect().right - document.documentElement.clientWidth)
      setOverflowPx(over > 1 ? over : 0)
      if (over > 1) {
        const chain: string[] = []
        for (let n: HTMLElement | null = el; n && n !== document.body; n = n.parentElement) {
          const r = n.getBoundingClientRect()
          chain.push(`${n.tagName.toLowerCase()}.${(n.className || '').toString().split(' ').slice(0, 3).join('.')} left=${Math.round(r.left)} w=${Math.round(r.width)} right=${Math.round(r.right)}`)
        }
        console.warn(`[anotación] el contenedor del mapa se sale ${over}px de la ventana (${document.documentElement.clientWidth}px):\n` + chain.join('\n'))
      }
    }
    check()
    window.addEventListener('resize', check)
    const t = setInterval(check, 3000)
    return () => { window.removeEventListener('resize', check); clearInterval(t) }
  }, [map])

  function jumpTo(rc: RoundCell) {
    if (rc.job_id === jobId) { openCell(rc.ix, rc.iy); return }
    flush().then(() => { window.location.href = `/dashboard/map?annotate=${rc.job_id}&cell=${rc.ix}_${rc.iy}` })
  }

  const saveBadge = (() => {
    switch (saveState) {
      case 'pending': return { t: 'Cambios sin guardar…', c: '#B45309' }
      case 'saving': return { t: 'Guardando…', c: C.mid }
      case 'saved': return { t: 'Guardado ✓', c: '#15803D' }
      case 'error': return { t: 'Error al guardar', c: '#B91C1C' }
      case 'conflict': return { t: 'Conflicto de versión', c: '#B91C1C' }
      default: return null
    }
  })()

  // ── UI ─────────────────────────────────────────────────────────────────────
  const btn = (active = false): React.CSSProperties => ({
    borderRadius: 8, border: `1px solid ${active ? C.accent : C.border}`, background: active ? C.accent : '#fff',
    color: active ? '#fff' : C.text, padding: '5px 8px', fontSize: 12, fontWeight: 600,
  })
  const small: React.CSSProperties = { fontSize: 11, padding: '3px 7px', borderRadius: 7, border: `1px solid ${C.border}`, background: '#fff', color: C.text }
  const H3 = ({ children }: { children: React.ReactNode }) =>
    <p className="text-[10px] font-bold uppercase tracking-wide mb-1" style={{ color: C.low }}>{children}</p>

  // Estado de la celda en una etiqueta
  const chip = (st: CellStatus, purpose: Purpose) => {
    const label = st === 'lista' ? `Lista · ${purpose === 'control' ? 'Control' : 'Entrenamiento'}` : STATUS_LABEL[st]
    return <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold whitespace-nowrap"
      style={{ background: st === 'descartada' ? '#E5E7EB' : STATUS_COLOR[st], color: '#111' }}>{label}</span>
  }
  const decided = !!cell && (cell.status === 'lista' || cell.status === 'descartada')
  const step = !cell ? 0 : !cell.start_mode ? 1 : decided ? 4 : 2   // 4 = las 3 hechas
  // Siguiente sugerida que todavía no esté decidida (ni sea la que acabo de cerrar)
  const nextSuggested = useMemo(() => sortedSug.find(sg => {
    const st = statusOf(sg.ix, sg.iy)
    return st !== 'lista' && st !== 'descartada' && `${sg.ix}_${sg.iy}` !== toast?.done && !(cell && cell.ix === sg.ix && cell.iy === sg.iy)
  }) || null, [sortedSug, statusOf, toast, cell])

  const TOOL_ICON: Record<Tool, string> = { add: '＋', move: '✥', delete: '✕', box: '⬚' }
  const totalCells = jobCounts.total || 1

  return (
    <>
      {box && (
        <div className="absolute pointer-events-none z-20" style={{
          left: Math.min(box.x0, box.x1), top: Math.min(box.y0, box.y1),
          width: Math.abs(box.x1 - box.x0), height: Math.abs(box.y1 - box.y0),
          border: '1.5px dashed #F87171', background: 'rgba(248,113,113,0.15)' }} />
      )}

      {collapsed && (
        <button onClick={() => setCollapsed(false)} className="fixed top-3 right-3 z-40 shadow-xl"
          style={{ ...btn(true), padding: '8px 12px' }} title="Mostrar el panel de anotación">
          ✎ Anotación{cell ? ` · celda ${cell.ix},${cell.iy}` : ''}{saveBadge ? ` · ${saveBadge.t}` : ''}
        </button>
      )}
      {/* Panel a TODO el alto de la ventana (fixed: no depende del ancho del mapa).
          Tres zonas: encabezado fijo · cuerpo con scroll · pie fijo con las decisiones. */}
      <div className="fixed top-3 right-3 bottom-3 z-40 flex flex-col shadow-2xl overflow-hidden" data-annotation-panel
        style={{ display: collapsed ? 'none' : 'flex', width: 'min(360px, calc(100vw - 24px))', minWidth: 0, boxSizing: 'border-box',
                 background: C.bg, border: `1px solid ${C.border}`, borderRadius: 14 }}>

        {/* ── Encabezado ── */}
        <div className="px-4 py-2.5 flex items-start justify-between gap-2 flex-shrink-0" style={{ borderBottom: `1px solid ${C.border}` }}>
          <div className="min-w-0">
            <p className="text-[10px] font-bold tracking-widest uppercase" style={{ color: C.low }}>Modo anotación</p>
            <p className="text-sm font-semibold truncate" style={{ color: C.text }}>{ctx?.job.model_name || 'Cargando…'}</p>
            {ctx && <p className="text-[11px] truncate" style={{ color: C.mid }} title={`${ctx.job.image_name} · ${ctx.job.owner_label}`}>
              {ctx.job.image_name} · {ctx.job.owner_label}</p>}
          </div>
          <div className="flex gap-1 flex-shrink-0">
            <button onClick={() => setCollapsed(true)} style={btn()} title="Plegar el panel" aria-label="Plegar el panel">⟩</button>
            <button onClick={async () => { await flush(); onExit() }} style={btn()} title="Salir del modo anotación">Salir</button>
          </div>
        </div>

        {/* ── Cuerpo (scroll) ── */}
        <div className="flex-1 overflow-y-auto px-4 py-3 space-y-4 text-xs" style={{ color: C.text, overflowX: 'hidden', minWidth: 0 }}>
          {fatal && <div className="p-3 rounded-lg" style={{ background: '#FEE2E2', color: '#991B1B' }}>{fatal}</div>}
          {!fatal && !grid && <p style={{ color: C.mid }}>Calculando la grilla del modelo…</p>}
          {overflowPx > 0 && <p className="text-[10px]" style={{ color: '#B45309' }}>
            Aviso técnico: el mapa se sale {overflowPx} px por la derecha de la ventana (detalle en la consola).</p>}
          {notice && <div className="p-2 rounded-lg flex justify-between gap-2" style={{ background: '#FEF3C7', color: '#92400E' }}>
            <span>{notice}</span><button onClick={() => setNotice(null)} aria-label="Cerrar aviso">×</button></div>}
          {loadingCell && <p style={{ color: C.mid }}>Abriendo celda…</p>}

          {/* ════════ CELDA ABIERTA ════════ */}
          {cell && cellStats && (
            <section className="space-y-3">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <div className="flex items-center gap-2 min-w-0">
                  <button onClick={closeCell} style={small} title="Volver a la grilla (Esc)" aria-label="Volver a la grilla">←</button>
                  <p className="font-semibold text-sm whitespace-nowrap" data-cell-title>Celda {cell.ix}, {cell.iy}</p>
                  {chip(cell.status, cell.purpose)}
                </div>
                {saveBadge && <span className="text-[11px] font-semibold whitespace-nowrap" style={{ color: saveBadge.c }}>{saveBadge.t}</span>}
              </div>

              {/* Stepper 1 Empezar → 2 Corregir → 3 Decidir */}
              <ol className="flex items-center gap-1" aria-label="Pasos">
                {['Empezar', 'Corregir', 'Decidir'].map((lbl, i) => {
                  const n = i + 1, done = step > n || (n === 3 && decided), cur = step === n || (n === 3 && step === 2 && false)
                  return (
                    <li key={lbl} className="flex items-center gap-1 flex-1 min-w-0">
                      <span className="inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] font-bold flex-shrink-0"
                        style={{ background: done ? '#16A34A' : cur ? C.accent : '#fff', color: done || cur ? '#fff' : C.low,
                                 border: `1px solid ${done ? '#16A34A' : cur ? C.accent : C.border}` }}>{done ? '✓' : n}</span>
                      <span className="text-[11px] truncate" style={{ color: cur ? C.text : C.mid, fontWeight: cur ? 700 : 500 }}>{lbl}</span>
                      {n < 3 && <span className="flex-1 h-px" style={{ background: C.border }} />}
                    </li>
                  )
                })}
              </ol>

              {saveMsg && <div className="p-2 rounded-lg" style={{ background: '#FEE2E2', color: '#991B1B' }}>
                {saveMsg}
                {saveState === 'conflict' && <div className="mt-1.5"><button onClick={reloadAfterConflict} style={btn()}>Recargar la celda (pierdo mis cambios)</button></div>}
                {saveState === 'error' && <div className="mt-1.5"><button onClick={() => { retryN.current = 0; flush() }} style={btn()}>Reintentar ahora</button></div>}
              </div>}

              {!cell.start_mode ? (
                <div className="space-y-2">
                  <p style={{ color: C.mid }}>El modelo detectó <b>{cell.prod_points.length}</b> copas en esta celda. ¿Cómo querés empezar?</p>
                  <button onClick={() => chooseStart('modelo')} className="w-full text-left" style={btn()}>
                    Partir del modelo<br /><span className="font-normal" style={{ color: C.mid }}>Corregir los puntos de producción</span></button>
                  <button onClick={() => chooseStart('cero')} className="w-full text-left" style={btn()}>
                    Empezar de cero<br /><span className="font-normal" style={{ color: C.mid }}>Marcar todo a mano (los del modelo quedan como anillos de referencia)</span></button>
                </div>
              ) : (
                <>
                  <div className="text-center" style={GRID(4)}>
                    {[['Puntos', cellStats.total], ['Modelo', cellStats.prod], ['+ Agreg.', cellStats.added], ['− Borr.', cellStats.deleted]].map(([l, v]) => (
                      <div key={l as string} className="rounded-lg py-1" style={{ background: '#fff', border: `1px solid ${C.border}` }}>
                        <p className="text-sm font-bold leading-tight">{v}</p><p className="text-[10px]" style={{ color: C.mid }}>{l}</p></div>
                    ))}
                  </div>
                  <p className="text-[10px] flex flex-wrap gap-x-3" style={{ color: C.mid }}>
                    <span><span style={{ color: PT_PROD, WebkitTextStroke: '0.5px #111' }}>●</span> modelo</span>
                    <span><span style={{ color: PT_EDIT }}>●</span> agregado/movido{cellStats.moved ? ` (${cellStats.moved} mov.)` : ''}</span>
                    <span><span style={{ color: '#CA8A04' }}>○</span> original del modelo</span>
                    {!!cell.neighbor_points?.length && <span><span style={{ color: '#9CA3AF' }}>●</span> de celdas vecinas (solo referencia)</span>}
                  </p>

                  {decided ? (
                    <p className="p-2 rounded-lg" style={{ background: '#fff', border: `1px solid ${C.border}`, color: C.mid }}>
                      Celda decidida: para cambiar puntos tocá <b>Reabrir</b> abajo.</p>
                  ) : (
                    <>
                      {/* Herramientas: una fila de íconos + deshacer/rehacer */}
                      <div className="flex items-stretch gap-1" role="toolbar" aria-label="Herramientas">
                        {(['add', 'move', 'delete', 'box'] as Tool[]).map(t => (
                          <button key={t} onClick={() => setTool(t)} aria-pressed={tool === t} title={`${TOOL_LABEL[t]} (${TOOL_KEY[t]})`}
                            className="flex-1 flex flex-col items-center leading-tight"
                            style={{ ...btn(tool === t), padding: '4px 2px' }}>
                            <span className="text-sm">{TOOL_ICON[t]}</span>
                            <span className="text-[10px] font-semibold">{t === 'box' ? 'Recuadro' : TOOL_LABEL[t]} <span style={{ opacity: 0.6 }}>{TOOL_KEY[t]}</span></span>
                          </button>
                        ))}
                        <button onClick={undo} disabled={!history.length} title="Deshacer (Ctrl/⌘+Z)" aria-label="Deshacer"
                          style={{ ...btn(), padding: '4px 7px', opacity: history.length ? 1 : 0.35, fontSize: 15 }}>↶</button>
                        <button onClick={redo} disabled={!future.length} title="Rehacer (Ctrl/⌘+Shift+Z)" aria-label="Rehacer"
                          style={{ ...btn(), padding: '4px 7px', opacity: future.length ? 1 : 0.35, fontSize: 15 }}>↷</button>
                      </div>
                      {/* Más acciones (secundarias, más chicas) */}
                      <div>
                        <p className="text-[10px] mb-1" style={{ color: C.low }}>Más acciones</p>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <button role="switch" aria-checked={showProd} onClick={() => setShowProd(v => !v)} style={{ ...small, display: 'inline-flex', alignItems: 'center', gap: 5 }}
                            title="Anillos = dónde puso puntos el modelo (H)">
                            <span className="inline-block relative rounded-full" style={{ width: 22, height: 12, background: showProd ? '#16A34A' : '#D1D5DB' }}>
                              <span className="absolute top-0.5 rounded-full bg-white" style={{ width: 8, height: 8, left: showProd ? 12 : 2, transition: 'left .15s' }} /></span>
                            Ver puntos del modelo (H)</button>
                          <button onClick={restoreProd} style={small} title="Vuelve a agregar los puntos del modelo que no estén en su lugar original (deshacible)">Restaurar puntos del modelo</button>
                          <button onClick={() => points.length && commit([])} disabled={!points.length}
                            style={{ ...small, color: '#B91C1C', opacity: points.length ? 1 : 0.4 }}>Borrar todo en la celda</button>
                        </div>
                      </div>
                    </>
                  )}
                </>
              )}

              {openRound && (
                <button onClick={closeCell} className="text-[11px] underline" style={{ color: C.mid }}>
                  Ronda {openRound.number}: {openRound.n_lista} lista{openRound.n_lista === 1 ? '' : 's'} → ver resumen</button>
              )}
            </section>
          )}

          {/* ════════ VISTA GENERAL ════════ */}
          {!cell && grid && (
            <>
              <section>
                <H3>Este job — {jobCounts.total} celdas</H3>
                <div className="h-2 rounded-full overflow-hidden flex" style={{ background: '#E5E7EB' }}>
                  {(['lista', 'en_edicion', 'descartada'] as CellStatus[]).map(st => jobCounts[st] > 0 &&
                    <div key={st} style={{ width: `${(100 * jobCounts[st]) / totalCells}%`, background: STATUS_COLOR[st] }} />)}
                </div>
                <div className="flex flex-wrap gap-x-3 gap-y-0.5 mt-1">
                  {(['lista', 'en_edicion', 'descartada', 'sin_revisar'] as CellStatus[]).map(st => (
                    <span key={st} className="flex items-center gap-1"><span className="inline-block w-2 h-2 rounded-sm" style={{ background: STATUS_COLOR[st] }} />
                      {STATUS_LABEL[st]}: <b>{jobCounts[st]}</b></span>))}
                </div>
              </section>

              <section className="space-y-1.5">
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <button role="switch" aria-checked={showModel} onClick={() => setShowModel(v => !v)} style={{ ...small, display: 'inline-flex', alignItems: 'center', gap: 5 }}
                    title="Todos los puntos que detectó el modelo, y el conteo por celda al acercarse">
                    <span className="inline-block relative rounded-full" style={{ width: 22, height: 12, background: showModel ? '#16A34A' : '#D1D5DB' }}>
                      <span className="absolute top-0.5 rounded-full bg-white" style={{ width: 8, height: 8, left: showModel ? 12 : 2, transition: 'left .15s' }} /></span>
                    Ver conteo del modelo</button>
                  <button role="switch" aria-checked={showGrid} onClick={() => setShowGrid(v => !v)} style={{ ...small, display: 'inline-flex', alignItems: 'center', gap: 5 }}
                    title="Líneas de la grilla (G). Apagada, igual se abre una celda con click">
                    <span className="inline-block relative rounded-full" style={{ width: 22, height: 12, background: showGrid ? '#16A34A' : '#D1D5DB' }}>
                      <span className="absolute top-0.5 rounded-full bg-white" style={{ width: 8, height: 8, left: showGrid ? 12 : 2, transition: 'left .15s' }} /></span>
                    Grilla</button>
                  <button role="switch" aria-checked={showFlags} onClick={() => setShowFlags(v => !v)} style={{ ...small, display: 'inline-flex', alignItems: 'center', gap: 5 }}
                    title="Borde magenta de las celdas con conteo raro vs vecinas">
                    <span className="inline-block relative rounded-full" style={{ width: 22, height: 12, background: showFlags ? '#16A34A' : '#D1D5DB' }}>
                      <span className="absolute top-0.5 rounded-full bg-white" style={{ width: 8, height: 8, left: showFlags ? 12 : 2, transition: 'left .15s' }} /></span>
                    Sugeridas</button>
                  {modelTotal !== null && <span>Total: <b>{modelTotal.toLocaleString('es-UY')}</b> copas</span>}
                </div>
                <p className="flex items-start gap-1.5"><span className="inline-block w-3 h-3 rounded-sm flex-shrink-0 mt-0.5" style={{ border: `2.5px solid ${FLAG_COLOR}` }} />
                  <span><b>Revisar:</b> conteo raro vs vecinas</span></p>
              </section>

              {/* Capas de referencia: vectores subidos en "Vectors", agrupados en acordeón (superadmin ve los de todas las cuentas) */}
              <section className="space-y-1.5">
                <H3>Capas de referencia</H3>
                {refVecs === null ? <p style={{ color: C.mid }}>Cargando vectores…</p> :
                  refVecs.length === 0 ? <p style={{ color: C.mid }}>No hay vectores disponibles. Subilos en <b>Vectors</b> (.zip con el shapefile).</p> : (() => {
                  const renderVec = (v: RefVec, i: number) => {
                    const st = refOn[v.id]
                    const toggle = () => setRefOn(prev => {
                      const n = { ...prev }
                      if (n[v.id]) delete n[v.id]
                      else n[v.id] = { color: REF_COLORS[i % REF_COLORS.length], opacity: 1, fill: false }
                      return n
                    })
                    const upd = (patch: Partial<RefStyle>) => setRefOn(prev => prev[v.id] ? { ...prev, [v.id]: { ...prev[v.id], ...patch } } : prev)
                    const isPoly = !v.geometry_type || /polygon/i.test(v.geometry_type)
                    return (
                      <div key={v.id} className="rounded-md px-2 py-1" style={{ background: st ? '#fff' : 'transparent', border: `1px solid ${st ? C.border : 'transparent'}` }}>
                        <label className="flex items-center gap-2 cursor-pointer min-w-0">
                          <input type="checkbox" checked={!!st} onChange={toggle} />
                          <span className="inline-block w-2.5 h-2.5 rounded-sm flex-shrink-0" style={{ background: st?.color || REF_COLORS[i % REF_COLORS.length], opacity: st ? 1 : 0.4 }} />
                          <span className="truncate" title={`${v.name}${v.mine ? '' : ` · ${v.owner_label || ''}`}`}>{v.name}</span>
                          {!v.mine && v.group !== 'job' && <span className="text-[10px] flex-shrink-0 truncate" style={{ color: C.low, maxWidth: 90 }} title={v.owner_label || ''}>{v.owner_label || 'cuenta'}</span>}
                        </label>
                        {st && (
                          <div className="flex items-center gap-2 mt-1 flex-wrap pl-6">
                            <input type="color" value={st.color} onChange={e => upd({ color: e.target.value })} aria-label="Color" style={{ width: 22, height: 18, padding: 0, border: 'none', background: 'none' }} />
                            <input type="range" min={0.2} max={1} step={0.1} value={st.opacity} onChange={e => upd({ opacity: Number(e.target.value) })}
                              aria-label="Opacidad" style={{ width: 70 }} />
                            {isPoly && <label className="flex items-center gap-1"><input type="checkbox" checked={st.fill} onChange={e => upd({ fill: e.target.checked })} />Relleno</label>}
                            {isPoly && <button onClick={() => { setPick(null); setSrc('ann-ref-pick', EMPTY_FC); setPickVec(pv => pv === v.id ? null : v.id) }}
                              style={{ ...small, ...(pickVec === v.id ? { background: '#FEE2E2', borderColor: '#FCA5A5' } : {}) }}
                              title="Hacé click en un polígono de esta capa para descartar las celdas que caen dentro">Descartar celdas…</button>}
                          </div>
                        )}
                      </div>
                    )
                  }
                  const q = refQuery.trim().toLowerCase()
                  const match = (v: RefVec) => !q || v.name.toLowerCase().includes(q) || (v.owner_label || '').toLowerCase().includes(q)
                  return <>
                    {refVecs.length > 8 && <input value={refQuery} onChange={e => setRefQuery(e.target.value)} placeholder="Buscar shape o cuenta…"
                      className="w-full rounded-md px-2 py-1" style={{ border: `1px solid ${C.border}`, fontSize: 11 }} />}
                    {REF_GROUPS.map(g => {
                      const items = refVecs.map((v, i) => ({ v, i })).filter(({ v }) => (v.group || (v.mine ? 'mine' : 'account')) === g.key && match(v))
                      if (!items.length) return null
                      const nOn = items.filter(({ v }) => refOn[v.id]).length
                      const open = q ? true : (refOpen[g.key] ?? (g.open || nOn > 0))
                      const far = items.filter(({ v }) => v.overlaps === false).length
                      return (
                        <div key={g.key} className="rounded-md" style={{ border: `1px solid ${C.border}` }}>
                          <button onClick={() => setRefOpen(p => ({ ...p, [g.key]: !open }))} aria-expanded={open}
                            className="w-full flex items-center gap-1.5 px-2 py-1 text-left" style={{ fontSize: 11, color: C.text }}>
                            <span style={{ display: 'inline-block', width: 10, transform: open ? 'rotate(90deg)' : 'none', transition: 'transform .15s' }}>▸</span>
                            <b className="flex-1 truncate">{g.label}</b>
                            {nOn > 0 && <span className="rounded-full px-1.5" style={{ background: '#DCFCE7', color: '#166534', fontSize: 10 }}>{nOn} visible{nOn > 1 ? 's' : ''}</span>}
                            <span style={{ color: C.low, fontSize: 10 }}>{items.length}</span>
                          </button>
                          {open && <div className="px-1 pb-1">
                            {items.filter(({ v }) => v.overlaps !== false).map(({ v, i }) => renderVec(v, i))}
                            {far > 0 && <p className="px-2 pt-1" style={{ color: C.low, fontSize: 10 }}>No tocan esta imagen:</p>}
                            {items.filter(({ v }) => v.overlaps === false).map(({ v, i }) => renderVec(v, i))}
                          </div>}
                        </div>
                      )
                    })}
                  </>
                })()}
                {pickVec && !pick && <p className="p-2 rounded-lg" style={{ background: '#FEF3C7', color: '#92400E' }}>
                  {pickBusy ? 'Buscando el polígono…' : <>Hacé click en un polígono de <b>{refVecs?.find(v => v.id === pickVec)?.name}</b>. Esc para cancelar.</>}</p>}
                {pick && (
                  <div className="p-2 rounded-lg space-y-1.5" style={{ background: '#FEF2F2', border: '1px solid #FCA5A5', color: '#7F1D1D' }}>
                    <p>{pick.n_polygons > 1 ? `${pick.n_polygons} polígonos` : 'Polígono'} con <b>{pick.n_cells}</b> celdas con ≥50 % adentro:
                      se descartan <b>{pick.to_discard}</b>
                      {pick.already_discarded > 0 && <>, {pick.already_discarded} ya estaban descartadas</>}
                      {pick.skipped_lista > 0 && <>, <b>{pick.skipped_lista} listas no se tocan</b></>}.</p>
                    <p className="text-[10px]" style={{ color: '#991B1B' }}>Se pueden reabrir una por una después.</p>
                    <div className="flex gap-1.5">
                      <button disabled={pickBusy || pick.to_discard === 0}
                        onClick={() => pickPt.current && runPick(pick.vector_id, pickPt.current.lon, pickPt.current.lat, false)}
                        style={{ ...btn(true), background: '#B91C1C', borderColor: '#B91C1C', opacity: pickBusy || pick.to_discard === 0 ? 0.5 : 1 }}>
                        {pickBusy ? 'Descartando…' : `Descartar ${pick.to_discard}`}</button>
                      <button onClick={clearPick} style={btn()}>Cancelar</button>
                    </div>
                  </div>
                )}
              </section>

              <section>
                <div className="flex items-center justify-between gap-2 mb-1">
                  <H3>Celdas sugeridas ({suggested.length})</H3>
                  {suggested.length > 1 && <select value={sugSort} onChange={e => setSugSort(e.target.value as typeof sugSort)} className="text-[11px] rounded-md px-1 py-0.5"
                    style={{ border: `1px solid ${C.border}`, background: '#fff' }} aria-label="Ordenar sugeridas">
                    <option value="score">Más raras primero</option>
                    <option value="n_asc">Menos copas</option>
                    <option value="n_desc">Más copas</option>
                  </select>}
                </div>
                {suggested.length === 0 ? <p style={{ color: C.mid }}>{modelTotal === null ? 'Sin conteo del modelo para este job.' : 'Ninguna celda con conteo raro respecto de sus vecinas. Elegí cualquiera en el mapa.'}</p> :
                  sortedSug.map(sg => {
                    const st = statusOf(sg.ix, sg.iy)
                    return (
                      <button key={`${sg.ix}_${sg.iy}`} onClick={() => openCell(sg.ix, sg.iy)}
                        className="w-full flex items-center gap-2 text-left px-2 py-1 rounded-md hover:bg-white">
                        <span className="inline-block w-2.5 h-2.5 rounded-sm flex-shrink-0" style={{ background: STATUS_COLOR[st], outline: `2px solid ${FLAG_COLOR}` }} />
                        <span className="flex-1 min-w-0 truncate" style={{ textDecoration: st === 'descartada' ? 'line-through' : undefined }}>
                          Celda {sg.ix},{sg.iy} · <span style={{ color: C.mid }}>{FLAG_LABEL[sg.flag]}</span></span>
                        <span className="whitespace-nowrap"><b>{sg.n}</b>{sg.ratio !== null && sg.flag !== 'vacia' && <span className="text-[10px]" style={{ color: C.mid }}> ({sg.ratio}×)</span>}</span>
                      </button>
                    )
                  })}
              </section>

              {openRound && (
                <section>
                  <H3>Ronda {openRound.number} del modelo (en curso)</H3>
                  <p className="mb-1" style={{ color: C.mid }}>Solo las celdas <b>Listas</b> entran en la ronda.</p>
                  <ul className="space-y-0.5">
                    {([['Listas — entrenamiento', openRound.n_lista_train], ['Listas — control', openRound.n_lista_control],
                       ['En edición (no entran)', openRound.n_en_edicion], ['Descartadas (no entran)', openRound.n_descartada],
                       ['Puntos agregados en listas', openRound.total_added ? `+${openRound.total_added}` : 0],
                       ['Puntos borrados en listas', openRound.total_deleted ? `−${openRound.total_deleted}` : 0]] as [string, number | string | undefined][]).map(([l, v]) => (
                      <li key={l}>{l}: <b>{v ?? 0}</b></li>
                    ))}
                  </ul>
                  {(rounds?.rounds.length || 0) > 1 && <p className="mt-1 text-[10px]" style={{ color: C.low }}>
                    Rondas anteriores: {rounds!.rounds.filter(r => r.state !== 'en_curso').map(r => `#${r.number} (${r.state})`).join(', ')}</p>}
                  {!!rounds?.open_round_cells.length && (
                    <div className="mt-2 space-y-0.5">
                      <H3>Ir a celda</H3>
                      {rounds.open_round_cells.slice(0, 60).map(rc => (
                        <button key={rc.id} onClick={() => jumpTo(rc)} className="w-full flex items-center gap-2 text-left px-2 py-1 rounded-md hover:bg-white">
                          <span className="inline-block w-2.5 h-2.5 rounded-sm flex-shrink-0" style={{ background: STATUS_COLOR[rc.status],
                            outline: rc.purpose === 'control' ? '1px dashed #111' : undefined }} />
                          <span className="truncate flex-1" style={{ textDecoration: rc.status === 'descartada' ? 'line-through' : undefined }}>
                            {rc.image_name || rc.job_id.slice(0, 8)} · {rc.ix},{rc.iy}</span>
                          <span className="whitespace-nowrap" style={{ color: C.mid }}>{rc.n_points} <span className="text-[10px]">(+{rc.n_added}/−{rc.n_deleted})</span></span>
                        </button>
                      ))}
                    </div>
                  )}
                </section>
              )}
            </>
          )}

          <details className="rounded-lg px-2 py-1.5" style={{ background: '#fff', border: `1px solid ${C.border}` }}>
            <summary className="cursor-pointer font-semibold" style={{ color: C.mid }}>¿Cómo funciona?</summary>
            <ul className="mt-1.5 space-y-1 leading-relaxed">
              <li><b>1 Empezar:</b> partir de los puntos del modelo o de cero.</li>
              <li><b>2 Corregir:</b> agregar, mover, borrar. Se autoguarda, pero una celda <b>En edición</b> <u>no entra</u> en la ronda.</li>
              <li><b>3 Decidir:</b> <b>Lista para entrenamiento</b> o <b>Lista como control</b> (entra en la ronda; control se reserva para medir el modelo, borde punteado) o <b>Descartar</b> (no entra; los puntos quedan y se puede reabrir).</li>
              <li>Colores: <span style={{ color: '#A16207', fontWeight: 600 }}>● amarillo</span> = punto del modelo · <span style={{ color: PT_EDIT, fontWeight: 600 }}>● rojo</span> = agregado o movido · ○ anillo = posición original del modelo · borde <span style={{ color: FLAG_COLOR, fontWeight: 600 }}>magenta</span> = revisar · X = descartada.</li>
              <li>Atajos: <b>A</b> agregar · <b>M</b> mover (también se arrastra en Agregar) · <b>D</b> borrar · <b>B</b> recuadro · <b>Ctrl/⌘+Z</b> deshacer · <b>Ctrl/⌘+Shift+Z</b> rehacer · <b>H</b> puntos del modelo · <b>Enter</b> lista para entrenamiento · <b>Esc</b> volver a la grilla.</li>
              {gridMeta && <li style={{ color: C.mid }}>Tiles de {gridMeta.tile_size} px{gridMeta.resampled ? ' (imagen remuestreada al GSD del modelo)' : ''}; grilla {gridMeta.source === 'summary' ? 'guardada por el worker' : 'reconstruida'}.</li>}
            </ul>
          </details>
        </div>

        {/* ── Pie fijo: decisiones ── */}
        <div className="flex-shrink-0 px-3 py-2.5 space-y-1.5" style={{ borderTop: `1px solid ${C.border}`, background: '#fff' }}>
          {cell && cell.start_mode && !decided && (
            <>
              <button onClick={() => markReady('train')} className="w-full" title="Entra en la ronda para entrenar (Enter)"
                style={{ ...btn(true), background: '#16A34A', borderColor: '#16A34A', padding: '8px 10px', fontSize: 13 }}>✓ Lista para entrenamiento</button>
              <div className="flex gap-1.5">
                <button onClick={() => markReady('control')} className="flex-1" title="Entra en la ronda como celda de control (no se entrena con ella)"
                  style={{ ...btn(), borderColor: '#16A34A', color: '#15803D' }}>✓ Lista como control</button>
                <button onClick={discardCell} title="No entra en la ronda (se conservan los puntos; se puede reabrir)"
                  style={{ ...btn(), color: C.mid, fontWeight: 500 }}>Descartar</button>
              </div>
            </>
          )}
          {cell && decided && (
            <div className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5 min-w-0">{chip(cell.status, cell.purpose)}
                <span className="text-[11px] truncate" style={{ color: C.mid }}>{cell.status === 'lista' ? 'entra en la ronda' : 'no entra en la ronda'}</span></span>
              <button onClick={reopenCell} style={btn()}>Reabrir</button>
            </div>
          )}
          {cell && !cell.start_mode && <p className="text-[11px] text-center" style={{ color: C.mid }}>Elegí cómo empezar la celda.</p>}
          {!cell && toast && (
            <div className="flex items-center justify-between gap-2 p-2 rounded-lg" style={{ background: '#F0FDF4', border: '1px solid #BBF7D0' }}>
              <span className="text-[11px]" style={{ color: '#166534' }}>{toast.text}</span>
              <button onClick={() => setToast(null)} aria-label="Cerrar aviso" style={{ color: '#166534' }}>×</button>
            </div>
          )}
          {!cell && grid && (
            <button onClick={() => nextSuggested && openCell(nextSuggested.ix, nextSuggested.iy)} disabled={!nextSuggested} className="w-full"
              style={{ ...btn(!!nextSuggested), padding: '8px 10px', fontSize: 13, opacity: nextSuggested ? 1 : 0.5 }}>
              {nextSuggested ? `Abrir siguiente sugerida → (${nextSuggested.ix},${nextSuggested.iy})` : 'No quedan sugeridas sin decidir'}</button>
          )}
        </div>
      </div>
    </>
  )
}
