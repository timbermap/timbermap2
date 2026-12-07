'use client'
// Visor de una ronda de anotación (etapa 2): estado y acciones de la ronda,
// entrenamientos (manuales), descarga, métricas modelo vs anotación,
// alertas de calidad, cobertura y miniaturas de cada celda lista.
import { useUser } from '@clerk/nextjs'
import Link from 'next/link'
import { useParams } from 'next/navigation'
import { useCallback, useEffect, useMemo, useState } from 'react'

type Metrics = {
  n_prod: number; n_ann: number; tp: number; fp: number; fn: number
  precision: number | null; recall: number | null; f1: number | null; count_diff_pct: number | null
  duplicates: number; alerts: string[]; prod?: [number, number][]; tp_prod?: number; tp_ann?: number; n_ann_band?: number
}
type Cell = {
  id: string; job_id: string; image_name: string | null; ix: number; iy: number; status: string; purpose: 'train' | 'control'
  start_mode: 'modelo' | 'cero' | null; prod_count: number | null; n_added: number; n_deleted: number; n_points: number
  annotator_label: string | null; updated_at: string | null; metrics: Metrics | null
  points: { lon: number; lat: number; src: string }[] | null; geom: GeoJSON.Polygon
  sample_status: 'pending' | 'ok' | 'error' | null; sample_error: string | null; thumb_url?: string | null
  density_outlier?: boolean; aoi_fraction?: number; in_export?: boolean
}
type Training = { id: string; state: string; note: string | null; weights_version: string | null; result: string | null; published: boolean; created_at: string | null }
type Round = { id: string; model_id: string; model_name: string | null; number: number; state: string; created_at: string | null; closed_at: string | null; was_trained: boolean }
type Detail = { round: Round; trainings: Training[]; cells: Cell[]; match_dist_m?: number; min_aoi_fraction_export?: number; export_excluded?: number }
type Download = { status: 'none' | 'pending' | 'ok' | 'error'; url?: string | null; error?: string | null; updated_at?: string | null }

const API = process.env.NEXT_PUBLIC_API_URL || 'https://timbermap-api-tjrp7tcqaa-uc.a.run.app'
const STATE_LABEL: Record<string, string> = { en_curso: 'En curso', cerrada: 'Cerrada', en_entrenamiento: 'En entrenamiento', entrenada: 'Entrenada', archivada: 'Archivada' }
const ALERT_LABEL: Record<string, string> = {
  lista_sin_puntos: 'Lista con 0 puntos', duplicados: 'Puntos duplicados (<0,5 m)',
  conteo_lejos_del_modelo: 'Conteo muy distinto del modelo (>30 %)', densidad_atipica: 'Densidad atípica vs vecinas',
}
const pct = (v: number | null | undefined) => v === null || v === undefined ? '—' : `${(v * 100).toFixed(1)} %`
const btnCls = 'text-xs font-semibold px-2.5 py-1.5 rounded-lg border border-[#D8E3D2] bg-white text-[#223027] hover:bg-[#F4F6F1] disabled:opacity-50'
const btnPri = 'text-xs font-semibold px-2.5 py-1.5 rounded-lg bg-[#4B6355] text-white hover:bg-[#405448] disabled:opacity-50'

function agg(cells: Cell[]) {
  // P usa las copas del modelo confirmadas y R las anotadas encontradas (pueden
  // diferir por el emparejamiento a través del borde de la celda)
  let tpP = 0, tpA = 0, np = 0, na = 0
  for (const c of cells) if (c.metrics) { tpP += c.metrics.tp_prod ?? c.metrics.tp; tpA += c.metrics.tp_ann ?? c.metrics.tp; np += c.metrics.n_prod; na += c.metrics.n_ann }
  const p = np ? tpP / np : null, r = na ? tpA / na : null
  return { n: cells.length, tp: tpP, np, na, p, r, f1: p && r ? 2 * p * r / (p + r) : null, diff: na ? (np - na) / na * 100 : null }
}

// Miniatura: imagen de la muestra + puntos (anillo amarillo = modelo, punto rojo = anotación)
function Thumb({ c }: { c: Cell }) {
  const ring = c.geom.coordinates[0]
  // afín lon/lat → [0..1] con 3 esquinas: (minx,miny)→(0,1), (minx,maxy)→(0,0), (maxx,maxy)→(1,0)
  const toUV = useMemo(() => {
    const [p0, p1, p2] = [ring[0], ring[1], ring[2]]
    // u depende de (p2 - p1), v de (p0 - p1)
    const ax = p2[0] - p1[0], ay = p2[1] - p1[1], bx = p0[0] - p1[0], by = p0[1] - p1[1]
    const det = ax * by - ay * bx
    return (lon: number, lat: number) => {
      const dx = lon - p1[0], dy = lat - p1[1]
      return [(dx * by - dy * bx) / det, (ax * dy - ay * dx) / det]
    }
  }, [ring])
  const S = 168
  return (
    <div className="relative rounded-lg overflow-hidden bg-[#1F2937]" style={{ width: S, height: S }}>
      {c.thumb_url ? <img src={c.thumb_url} alt="" width={S} height={S} className="absolute inset-0" style={{ imageRendering: 'pixelated' }} />
        : <div className="absolute inset-0 flex items-center justify-center text-[11px] text-white/60 text-center px-2">
            {c.sample_status === 'error' ? `Recorte con error: ${c.sample_error || ''}` : c.sample_status === 'pending' ? 'Recorte pendiente…' : 'Sin muestra'}</div>}
      <svg viewBox="0 0 1 1" className="absolute inset-0" width={S} height={S} preserveAspectRatio="none">
        {(c.metrics?.prod || []).map(([lo, la], i) => { const [u, v] = toUV(lo, la)
          return <circle key={`p${i}`} cx={u} cy={v} r={0.026} fill="none" stroke="#FFD633" strokeWidth={0.009} /> })}
        {(c.points || []).map((p, i) => { const [u, v] = toUV(p.lon, p.lat)
          return <circle key={`a${i}`} cx={u} cy={v} r={0.014} fill={p.src === 'new' ? '#E53935' : '#FF7A3D'} stroke="#111" strokeWidth={0.004} /> })}
      </svg>
    </div>
  )
}

export default function RoundViewer() {
  const { id } = useParams<{ id: string }>()
  const { user, isLoaded } = useUser()
  const uid = user?.id || ''
  const headers = useMemo(() => ({ 'x-clerk-id': uid, 'Content-Type': 'application/json' }), [uid])
  const [d, setD] = useState<Detail | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState<string | null>(null)
  const [f, setF] = useState({ image: '', annotator: '', purpose: '', start: '', alerts: false })
  const [trForm, setTrForm] = useState({ note: '', weights_version: '' })
  const [finish, setFinish] = useState<{ id: string; result: string; weights_version: string; published: boolean } | null>(null)
  const [dl, setDl] = useState<Record<string, Download>>({})

  const load = useCallback(async () => {
    if (!uid) return
    try {
      const r = await fetch(`${API}/annotation/rounds/${id}/detail`, { headers })
      const j = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : `HTTP ${r.status}`)
      setD(j); setErr(null)
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)) }
  }, [id, uid, headers])
  useEffect(() => { if (isLoaded) load() }, [isLoaded, load])

  async function act(path: string, body?: unknown, method = 'POST') {
    setBusy(true)
    try {
      const r = await fetch(`${API}/annotation/${path}`, { method, headers, body: body ? JSON.stringify(body) : undefined })
      const j = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(typeof j.detail === 'string' ? j.detail : `HTTP ${r.status}`)
      setConfirm(null); await load(); return j
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }

  // ── Descargas (se arman en el raster-worker; se consulta el estado) ──
  const pollDl = useCallback(async (fmt: string) => {
    const r = await fetch(`${API}/annotation/rounds/${id}/download?format=${fmt}`, { headers })
    const j = r.ok ? await r.json() : { status: 'error', error: `HTTP ${r.status}` }
    setDl(prev => ({ ...prev, [fmt]: j }))
    return j as Download
  }, [id, headers])
  useEffect(() => { if (uid && d && d.round.state !== 'en_curso') { pollDl('qgis'); pollDl('npy') } }, [uid, d, pollDl])
  useEffect(() => {
    const pend = Object.entries(dl).filter(([, v]) => v?.status === 'pending').map(([k]) => k)
    if (!pend.length) return
    const t = setTimeout(() => pend.forEach(k => pollDl(k)), 4000)
    return () => clearTimeout(t)
  }, [dl, pollDl])
  async function startDl(fmt: string) {
    setDl(prev => ({ ...prev, [fmt]: { status: 'pending' } }))
    const r = await fetch(`${API}/annotation/rounds/${id}/download?format=${fmt}`, { method: 'POST', headers })
    const j = await r.json().catch(() => ({}))
    setDl(prev => ({ ...prev, [fmt]: r.ok ? j : { status: 'error', error: typeof j.detail === 'string' ? j.detail : `HTTP ${r.status}` } }))
  }

  const listas = useMemo(() => (d?.cells || []).filter(c => c.status === 'lista'), [d])
  const images = useMemo(() => [...new Set(listas.map(c => c.image_name || c.job_id))].sort(), [listas])
  const annotators = useMemo(() => [...new Set(listas.map(c => c.annotator_label || '—'))].sort(), [listas])
  const shown = useMemo(() => listas.filter(c =>
    (!f.image || (c.image_name || c.job_id) === f.image) && (!f.annotator || (c.annotator_label || '—') === f.annotator) &&
    (!f.purpose || c.purpose === f.purpose) && (!f.start || c.start_mode === f.start) &&
    (!f.alerts || !!(c.metrics?.alerts.length || c.density_outlier))), [listas, f])
  const total = agg(listas), train = listas.filter(c => c.purpose === 'train'), control = listas.filter(c => c.purpose === 'control')
  const perImage = useMemo(() => images.map(im => {
    const cs = listas.filter(c => (c.image_name || c.job_id) === im)
    return { im, cs, a: agg(cs), train: cs.filter(c => c.purpose === 'train').length, control: cs.filter(c => c.purpose === 'control').length,
      alerts: cs.filter(c => c.metrics?.alerts.length || c.density_outlier).length,
      total: (d?.cells || []).filter(c => (c.image_name || c.job_id) === im).length }
  }), [images, listas, d])
  const alerts = listas.flatMap(c => [...(c.metrics?.alerts || []), ...(c.density_outlier ? ['densidad_atipica'] : [])].map(a => ({ c, a })))
  const samples = { ok: listas.filter(c => c.sample_status === 'ok').length, pending: listas.filter(c => c.sample_status === 'pending').length,
    error: listas.filter(c => c.sample_status === 'error').length }

  if (err && !d) return <div className="max-w-3xl mx-auto mt-16 text-sm text-red-700 bg-red-50 rounded-xl px-4 py-3">No se pudo cargar la ronda: {err}</div>
  if (!d) return <p className="text-sm text-gray-400 mt-16 text-center">Cargando ronda…</p>
  const R = d.round
  // Distancia de emparejamiento y umbral de AOI: vienen de la API (constantes únicas allá)
  const matchM = (d.match_dist_m ?? 1).toLocaleString('es-UY')
  const minPct = Math.round((d.min_aoi_fraction_export ?? 0.5) * 100)
  const excluded = listas.filter(c => c.in_export === false)
  const sel = 'text-sm border border-[#D8E3D2] rounded-lg px-2 py-1 bg-white'

  return (
    <div className="max-w-6xl mx-auto space-y-6 text-[#223027]">
      <div>
        <Link href="/dashboard/annotation" className="text-xs text-[#4B6355] underline">← Anotación</Link>
        <div className="flex flex-wrap items-center gap-3 mt-1">
          <h1 className="text-2xl font-bold">{R.model_name} · Ronda {R.number}</h1>
          <span className={`text-xs font-semibold px-2 py-0.5 rounded-full ${R.state === 'en_curso' ? 'bg-amber-100 text-amber-800' : R.state === 'entrenada' ? 'bg-green-100 text-green-800' : 'bg-gray-100 text-gray-700'}`}>
            {STATE_LABEL[R.state] || R.state}</span>
        </div>
        <p className="text-sm text-[#4B6355] mt-1">{listas.length} celdas listas ({train.length} entrenamiento · {control.length} control) en {images.length} imagen{images.length === 1 ? '' : 'es'}.
          {R.closed_at && ` Cerrada el ${new Date(R.closed_at).toLocaleDateString('es-UY')}.`}</p>
      </div>
      {err && <div className="text-sm text-red-700 bg-red-50 rounded-xl px-4 py-3 flex justify-between">{err}<button onClick={() => setErr(null)}>×</button></div>}

      {/* ── Acciones de la ronda ── */}
      <section className="bg-white border border-[#D8E3D2] rounded-2xl p-4 space-y-3" aria-label="Acciones de la ronda">
        <div className="flex flex-wrap items-center gap-2">
          {R.state === 'en_curso' && (confirm === 'close' ? (
            <span className="flex flex-wrap items-center gap-2 text-sm"><span className="text-[#92400E]">¿Cerrar? Queda congelada con sus {listas.length} celdas listas; lo demás pasa a la ronda {R.number + 1}.</span>
              <button className={btnPri} disabled={busy} onClick={() => act(`rounds/${R.id}/close`)}>Sí, cerrar ronda</button>
              <button className={btnCls} onClick={() => setConfirm(null)}>Cancelar</button></span>
          ) : <button className={btnPri} disabled={!listas.length} onClick={() => setConfirm('close')}>Cerrar ronda</button>)}
          {R.state === 'cerrada' && !R.was_trained && (confirm === 'reopen' ? (
            <span className="flex flex-wrap items-center gap-2 text-sm"><span className="text-[#92400E]">¿Reabrir? Vuelve a estar en curso (solo si la ronda nueva no tiene celdas listas).</span>
              <button className={btnPri} disabled={busy} onClick={() => act(`rounds/${R.id}/reopen`)}>Sí, reabrir</button>
              <button className={btnCls} onClick={() => setConfirm(null)}>Cancelar</button></span>
          ) : <button className={btnCls} onClick={() => setConfirm('reopen')}>Reabrir</button>)}
          {(R.state === 'cerrada' || R.state === 'entrenada') && (confirm === 'archive' ? (
            <span className="flex flex-wrap items-center gap-2 text-sm"><span className="text-[#92400E]">¿Archivar la ronda?</span>
              <button className={btnPri} disabled={busy} onClick={() => act(`rounds/${R.id}/archive`)}>Sí, archivar</button>
              <button className={btnCls} onClick={() => setConfirm(null)}>Cancelar</button></span>
          ) : <button className={btnCls} onClick={() => setConfirm('archive')}>Archivar</button>)}
          <span className="text-xs text-[#4B6355]">Muestras recortadas: <b>{samples.ok}</b> ok{samples.pending ? ` · ${samples.pending} pendientes` : ''}{samples.error ? ` · ${samples.error} con error` : ''}
            {(samples.pending || samples.error) > 0 && <button className="ml-2 underline" onClick={() => act(`rounds/${R.id}/samples/retry`)}>Reintentar</button>}</span>
        </div>

        {/* Entrenamientos (manuales; el entrenamiento corre en la VM) */}
        <div>
          <p className="text-xs font-bold uppercase tracking-widest text-[#8FAE96] mb-1">Entrenamientos</p>
          {d.trainings.length === 0 && <p className="text-sm text-gray-500">Esta ronda todavía no se usó para entrenar.</p>}
          <ul className="space-y-1.5">
            {d.trainings.map(t => (
              <li key={t.id} className="text-sm border border-[#EEF3EC] rounded-lg px-3 py-2">
                <span className={`text-[11px] font-semibold px-1.5 py-0.5 rounded ${t.state === 'entrenada' ? 'bg-green-100 text-green-800' : 'bg-amber-100 text-amber-800'}`}>{t.state === 'entrenada' ? 'Entrenada' : 'En entrenamiento'}</span>
                {' '}{t.weights_version && <b>{t.weights_version}</b>} {t.published && <span className="text-xs text-green-700">· publicada</span>}
                <span className="text-xs text-gray-500"> · {t.created_at ? new Date(t.created_at).toLocaleDateString('es-UY') : ''}</span>
                {t.note && <p className="text-xs text-[#4B6355]">{t.note}</p>}
                {t.result && <p className="text-xs whitespace-pre-wrap">{t.result}</p>}
                {t.state === 'en_entrenamiento' && (finish?.id === t.id ? (
                  <div className="mt-2 space-y-1.5">
                    <textarea className="w-full text-sm border border-[#D8E3D2] rounded-lg p-2" rows={3} placeholder="Resultado (métricas, observaciones)"
                      value={finish.result} onChange={e => setFinish({ ...finish, result: e.target.value })} />
                    <div className="flex flex-wrap items-center gap-2">
                      <input className={sel} placeholder="Versión de pesos" value={finish.weights_version} onChange={e => setFinish({ ...finish, weights_version: e.target.value })} />
                      <label className="text-xs flex items-center gap-1"><input type="checkbox" checked={finish.published} onChange={e => setFinish({ ...finish, published: e.target.checked })} />Pesos publicados en producción</label>
                      <button className={btnPri} disabled={busy} onClick={() => act(`trainings/${t.id}`, { state: 'entrenada', result: finish.result, weights_version: finish.weights_version || undefined, published: finish.published }, 'PUT').then(() => setFinish(null))}>Guardar como entrenada</button>
                      <button className={btnCls} onClick={() => setFinish(null)}>Cancelar</button>
                    </div>
                  </div>
                ) : <button className="text-xs underline text-[#4B6355] mt-1" onClick={() => setFinish({ id: t.id, result: t.result || '', weights_version: t.weights_version || '', published: t.published })}>Marcar entrenada…</button>)}
              </li>
            ))}
          </ul>
          {(R.state === 'cerrada' || R.state === 'entrenada') && (
            <div className="flex flex-wrap items-center gap-2 mt-2">
              <input className={sel} placeholder="Nota (p. ej. servidor, época, lote)" value={trForm.note} onChange={e => setTrForm({ ...trForm, note: e.target.value })} />
              <input className={sel} placeholder="Versión de pesos (opcional)" value={trForm.weights_version} onChange={e => setTrForm({ ...trForm, weights_version: e.target.value })} />
              <button className={btnCls} disabled={busy} onClick={() => act(`rounds/${R.id}/trainings`, { note: trForm.note || null, weights_version: trForm.weights_version || null }).then(() => setTrForm({ note: '', weights_version: '' }))}>Marcar en entrenamiento</button>
            </div>
          )}
        </div>
      </section>

      {/* ── Descargar ── */}
      <section id="descargar" className="bg-white border border-[#D8E3D2] rounded-2xl p-4">
        <p className="text-xs font-bold uppercase tracking-widest text-[#8FAE96] mb-2">Descargar ronda</p>
        {R.state === 'en_curso' ? <p className="text-sm text-gray-500">Cerrá la ronda para descargarla (así el contenido queda congelado).</p> : (
          <>
          {excluded.length > 0 && <p className="text-xs text-amber-800 bg-amber-50 rounded-lg px-3 py-2 mb-2">
            {excluded.length} celda{excluded.length === 1 ? '' : 's'} lista{excluded.length === 1 ? '' : 's'} no entra{excluded.length === 1 ? '' : 'n'} en la descarga (&lt;{minPct} % dentro del AOI): se descargan {listas.length - excluded.length} de {listas.length}.</p>}
          <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))' }}>
            {([['qgis', 'Formato QGIS / subida', 'Por imagen: recorte al GSD del modelo (0_traindata/), grilla con train 1 / control 2 / 0 resto y puntos X,Y,id,clase (1_trainshapes/), igual que armar_subida.py.'],
               ['npy', 'Arrays Fase 0 (npy)', 'input/output_array_3bands_v<NNN>.npy por imagen (npy v1.0, discos radio 5/4/3), más valid_* (dentro del AOI) y control_*.']] as const).map(([fmt, title, desc]) => {
              const s = dl[fmt]
              return (
                <div key={fmt} className="border border-[#EEF3EC] rounded-xl p-3">
                  <p className="font-semibold text-sm">{title}</p>
                  <p className="text-xs text-[#4B6355] mt-0.5">{desc}</p>
                  <div className="mt-2 flex items-center gap-2 flex-wrap">
                    {s?.status === 'ok' && s.url && <a className={btnPri} href={s.url}>Descargar .zip</a>}
                    <button className={btnCls} disabled={s?.status === 'pending'} onClick={() => startDl(fmt)}>
                      {s?.status === 'pending' ? 'Armando…' : s?.status === 'ok' ? 'Volver a armar' : 'Armar descarga'}</button>
                    {s?.status === 'error' && <span className="text-xs text-red-700">Error: {s.error}</span>}
                    {s?.status === 'ok' && s.updated_at && <span className="text-[11px] text-gray-500">armado {new Date(s.updated_at).toLocaleString('es-UY')} · el link vence en 7 días</span>}
                  </div>
                </div>
              )
            })}
          </div>
          </>
        )}
      </section>

      {/* ── Métricas y cobertura ── */}
      <section className="bg-white border border-[#D8E3D2] rounded-2xl p-4 space-y-3">
        <p className="text-xs font-bold uppercase tracking-widest text-[#8FAE96]">Modelo vs anotación (emparejamiento a {matchM} m)</p>
        <div className="grid gap-2" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(120px, 1fr))' }}>
          {[['Precisión', pct(total.p)], ['Recall', pct(total.r)], ['F1', pct(total.f1)],
            ['Dif. de conteo', total.diff === null ? '—' : `${total.diff > 0 ? '+' : ''}${total.diff.toFixed(1)} %`],
            ['Copas anotadas', total.na.toLocaleString('es-UY')], ['Del modelo', total.np.toLocaleString('es-UY')]].map(([l, v]) => (
            <div key={l} className="rounded-xl bg-[#F4F6F1] px-3 py-2"><p className="text-lg font-bold">{v}</p><p className="text-[11px] text-[#4B6355]">{l}</p></div>
          ))}
        </div>
        <p className="text-xs text-[#4B6355]">Precisión = de las copas del modelo, cuántas confirmó el anotador · Recall = de las copas anotadas, cuántas había encontrado el modelo · Dif. = (modelo − anotación) / anotación. Entrenamiento: P {pct(agg(train).p)} · R {pct(agg(train).r)} — Control: P {pct(agg(control).p)} · R {pct(agg(control).r)}.</p>
        <div className="overflow-x-auto">
          <table className="w-full text-sm" style={{ minWidth: 640 }}>
            <thead><tr className="text-left text-[11px] uppercase tracking-wide text-[#8FAE96] border-b border-[#D8E3D2]">
              <th className="py-1.5 pr-2">Imagen</th><th className="py-1.5 px-2 text-right">Listas / celdas</th><th className="py-1.5 px-2 text-right">Entr. / control</th>
              <th className="py-1.5 px-2 text-right">P</th><th className="py-1.5 px-2 text-right">R</th><th className="py-1.5 px-2 text-right">F1</th><th className="py-1.5 px-2 text-right">Dif.</th><th className="py-1.5 pl-2 text-right">Alertas</th></tr></thead>
            <tbody>{perImage.map(r => (
              <tr key={r.im} className="border-b border-[#EEF3EC] last:border-0">
                <td className="py-1.5 pr-2 max-w-[260px] truncate" title={r.im}>{r.im}</td>
                <td className="py-1.5 px-2 text-right">{r.cs.length} / {r.total}</td><td className="py-1.5 px-2 text-right">{r.train} / {r.control}</td>
                <td className="py-1.5 px-2 text-right">{pct(r.a.p)}</td><td className="py-1.5 px-2 text-right">{pct(r.a.r)}</td><td className="py-1.5 px-2 text-right">{pct(r.a.f1)}</td>
                <td className="py-1.5 px-2 text-right">{r.a.diff === null ? '—' : `${r.a.diff.toFixed(1)} %`}</td><td className="py-1.5 pl-2 text-right">{r.alerts || '—'}</td>
              </tr>))}</tbody>
          </table>
        </div>
        <p className="text-xs text-[#4B6355]">Cobertura: {images.length} imagen{images.length === 1 ? '' : 'es'} · {listas.length} celdas listas · balance entrenamiento/control {train.length}:{control.length}
          {excluded.length > 0 && <> · <span className="text-amber-700">{excluded.length} excluida{excluded.length === 1 ? '' : 's'} de la descarga (&lt;{minPct} % dentro del AOI)</span></>}
          {listas.length > 0 && control.length / listas.length < 0.1 && <span className="text-amber-700"> · pocas celdas de control (&lt;10 %)</span>}</p>
      </section>

      {/* ── Alertas ── */}
      {alerts.length > 0 && (
        <section className="bg-white border border-amber-200 rounded-2xl p-4">
          <p className="text-xs font-bold uppercase tracking-widest text-amber-700 mb-2">Alertas de calidad ({alerts.length})</p>
          <ul className="grid gap-x-4 gap-y-1 text-sm" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))' }}>
            {alerts.map(({ c, a }, i) => (
              <li key={i} className="truncate"><Link className="underline" href={`/dashboard/map?annotate=${c.job_id}&cell=${c.ix}_${c.iy}`}>{c.image_name} · {c.ix},{c.iy}</Link> — {ALERT_LABEL[a] || a}</li>))}
          </ul>
        </section>
      )}

      {/* ── Celdas ── */}
      <section>
        <div className="flex flex-wrap items-end gap-2 mb-3">
          <p className="text-xs font-bold uppercase tracking-widest text-[#8FAE96] mr-2">Celdas listas ({shown.length})</p>
          <select className={sel} value={f.image} onChange={e => setF({ ...f, image: e.target.value })} aria-label="Imagen"><option value="">Todas las imágenes</option>{images.map(i => <option key={i}>{i}</option>)}</select>
          <select className={sel} value={f.annotator} onChange={e => setF({ ...f, annotator: e.target.value })} aria-label="Anotador"><option value="">Todos los anotadores</option>{annotators.map(i => <option key={i}>{i}</option>)}</select>
          <select className={sel} value={f.purpose} onChange={e => setF({ ...f, purpose: e.target.value })} aria-label="Uso"><option value="">Entrenamiento y control</option><option value="train">Entrenamiento</option><option value="control">Control</option></select>
          <select className={sel} value={f.start} onChange={e => setF({ ...f, start: e.target.value })} aria-label="Inicio"><option value="">Cualquier inicio</option><option value="modelo">Partió del modelo</option><option value="cero">Empezó de cero</option></select>
          <label className="text-xs flex items-center gap-1"><input type="checkbox" checked={f.alerts} onChange={e => setF({ ...f, alerts: e.target.checked })} />Solo con alertas</label>
        </div>
        <p className="text-[11px] text-[#4B6355] mb-2"><span style={{ color: '#CA8A04' }}>○</span> modelo · <span style={{ color: '#E53935' }}>●</span> anotación (agregada) · <span style={{ color: '#FF7A3D' }}>●</span> anotación (punto del modelo conservado/movido)</p>
        <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(180px, 1fr))' }}>
          {shown.map(c => (
            <div key={c.id} className="bg-white border border-[#D8E3D2] rounded-xl p-1.5" data-cell={`${c.ix}_${c.iy}`}>
              <Thumb c={c} />
              <div className="px-1 pt-1 text-[11px] leading-snug">
                <p className="font-semibold truncate" title={c.image_name || ''}>{c.image_name} · {c.ix},{c.iy}</p>
                <p className="text-[#4B6355]">{c.purpose === 'control' ? 'Control' : 'Entrenamiento'} · {c.start_mode === 'cero' ? 'de cero' : 'del modelo'} · {c.n_points} copas (modelo {c.prod_count ?? '—'})</p>
                {c.metrics && <p>P {pct(c.metrics.precision)} · R {pct(c.metrics.recall)}</p>}
                {c.in_export === false && <p className="text-amber-700" title={`${Math.round((c.aoi_fraction ?? 0) * 100)} % de la celda dentro del AOI`}>no entra en la descarga (&lt;{minPct}% dentro del AOI)</p>}
                {(c.metrics?.alerts.length || c.density_outlier) ? <p className="text-amber-700 truncate">⚠ {[...(c.metrics?.alerts || []), ...(c.density_outlier ? ['densidad_atipica'] : [])].map(a => ALERT_LABEL[a] || a).join(' · ')}</p> : null}
                <Link className="underline text-[#4B6355]" href={`/dashboard/map?annotate=${c.job_id}&cell=${c.ix}_${c.iy}`}>Abrir en el mapa</Link>
              </div>
            </div>
          ))}
        </div>
        {!shown.length && <p className="text-sm text-gray-500">No hay celdas listas con estos filtros.</p>}
      </section>
    </div>
  )
}
