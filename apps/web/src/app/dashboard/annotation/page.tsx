'use client'
// Sección "Anotación" (etapa 1c): rondas por modelo + jobs de conteo para
// anotar (todas las cuentas para superadmin; en la etapa 3, solo la propia
// para un anotador de cuenta). El permiso real lo aplica el backend.
import { useUser } from '@clerk/nextjs'
import { useCallback, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'

type Round = {
  id: string; model_id: string; model_name: string | null; number: number; state: string; created_at: string | null
  n_sin_revisar: number; n_en_edicion: number; n_lista: number; n_descartada: number
  n_lista_train: number; n_lista_control: number; total_added: number; total_deleted: number; n_jobs: number
}
type AJob = {
  id: string; created_at: string | null; model_id: string; model_name: string; n_detected: number | null
  image_name: string | null; account_id: string | null; owner_label: string | null
  n_cells: number | null; n_en_edicion: number; n_lista: number; n_descartada: number; last_annotated_at: string | null
}
type Facets = { accounts: { id: string; label: string }[]; models: { id: string; name: string }[] }

const API = process.env.NEXT_PUBLIC_API_URL || 'https://timbermap-api-tjrp7tcqaa-uc.a.run.app'
const STATE_LABEL: Record<string, string> = {
  en_curso: 'En curso', cerrada: 'Cerrada', en_entrenamiento: 'En entrenamiento', entrenada: 'Entrenada', archivada: 'Archivada',
}
const COLORS = { lista: '#22C55E', en_edicion: '#FACC15', descartada: '#6B7280', sin_revisar: '#D1D5DB' }

const fmtDate = (s: string | null) => s ? new Date(s).toLocaleDateString('es-UY', { day: '2-digit', month: '2-digit', year: 'numeric' }) : '—'

function Bar({ parts, total }: { parts: [number, string][]; total: number }) {
  if (!total) return <div className="h-1.5 rounded-full bg-gray-100" />
  return (
    <div className="h-1.5 rounded-full bg-gray-100 overflow-hidden flex">
      {parts.map(([n, c], i) => n > 0 && <div key={i} style={{ width: `${(100 * n) / total}%`, background: c }} />)}
    </div>
  )
}

export default function AnnotationPage() {
  const { user, isLoaded } = useUser()
  const [allowed, setAllowed] = useState<boolean | null>(null)
  const [rounds, setRounds] = useState<Round[] | null>(null)
  const [jobs, setJobs] = useState<AJob[] | null>(null)
  const [facets, setFacets] = useState<Facets>({ accounts: [], models: [] })
  const [err, setErr] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [f, setF] = useState({ account_id: '', model_id: '', q: '', date_from: '', date_to: '' })
  const [qDebounced, setQDebounced] = useState('')
  const [confirmClose, setConfirmClose] = useState<string | null>(null)
  const [acting, setActing] = useState(false)

  const uid = user?.id || ''
  // Depender del id (no del objeto user): un objeto nuevo por render dispararía recargas en bucle
  const headers = useMemo(() => ({ 'x-clerk-id': uid }), [uid])

  useEffect(() => {
    if (!isLoaded || !uid) return
    fetch(`${API}/annotation/me`, { headers }).then(r => r.json()).then(d => setAllowed(!!d.can_annotate)).catch(() => setAllowed(false))
  }, [isLoaded, uid, headers])

  useEffect(() => { const t = setTimeout(() => setQDebounced(f.q), 350); return () => clearTimeout(t) }, [f.q])

  const load = useCallback(async () => {
    if (!allowed) return
    setLoading(true); setErr(null)
    try {
      const p = new URLSearchParams()
      if (f.account_id) p.set('account_id', f.account_id)
      if (f.model_id) p.set('model_id', f.model_id)
      if (qDebounced) p.set('q', qDebounced)
      if (f.date_from) p.set('date_from', f.date_from)
      if (f.date_to) p.set('date_to', f.date_to)
      const [ro, jo] = await Promise.all([
        fetch(`${API}/annotation/overview`, { headers }),
        fetch(`${API}/annotation/jobs?${p}`, { headers }),
      ])
      if (!ro.ok || !jo.ok) throw new Error(`HTTP ${ro.ok ? jo.status : ro.status}`)
      const rd = await ro.json(), jd = await jo.json()
      setRounds(rd.rounds); setJobs(jd.jobs); setFacets({ accounts: jd.accounts, models: jd.models })
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)) } finally { setLoading(false) }
  }, [allowed, headers, f.account_id, f.model_id, f.date_from, f.date_to, qDebounced])

  useEffect(() => { load() }, [load])

  async function closeRound(id: string) {
    setActing(true)
    try {
      const r = await fetch(`${API}/annotation/rounds/${id}/close`, { method: 'POST', headers })
      const d = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `HTTP ${r.status}`)
      setConfirmClose(null); await load()
    } catch (e) { setErr(e instanceof Error ? e.message : String(e)) } finally { setActing(false) }
  }

  if (allowed === false) {
    return <div className="max-w-xl mx-auto mt-16 text-center text-sm text-gray-500">No tenés acceso a la anotación.</div>
  }

  const input = 'text-sm border border-[#D8E3D2] rounded-lg px-2.5 py-1.5 bg-white text-[#223027] focus:outline-none focus:border-[#4B6355]'

  return (
    <div className="max-w-6xl mx-auto space-y-8">
      <div>
        <h1 className="text-2xl font-bold text-[#223027]">Anotación</h1>
        <p className="text-sm text-[#4B6355] mt-1">
          Corregí los conteos celda por celda para reentrenar los modelos. Solo las celdas <b>Listas</b> entran en la ronda;
          las que están en edición o descartadas no.
        </p>
      </div>

      {err && <div className="text-sm text-red-700 bg-red-50 rounded-xl px-4 py-3">No se pudo cargar: {err}</div>}

      {/* ── Rondas ── */}
      <section>
        <h2 className="text-xs font-bold uppercase tracking-widest text-[#8FAE96] mb-3">Rondas por modelo</h2>
        {rounds === null ? <p className="text-sm text-gray-400">Cargando…</p> : rounds.length === 0 ? (
          <p className="text-sm text-gray-500">Todavía no hay rondas. Se crea una automáticamente al anotar el primer job de un modelo.</p>
        ) : (
          <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))' }}>
            {rounds.map(r => {
              const total = r.n_lista + r.n_en_edicion + r.n_descartada + r.n_sin_revisar
              return (
                <div key={r.id} className="bg-white border border-[#D8E3D2] rounded-2xl p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <p className="font-semibold text-[#223027] truncate">{r.model_name || r.model_id.slice(0, 8)}</p>
                      <p className="text-xs text-[#4B6355]">Ronda {r.number} · {r.n_jobs} job{r.n_jobs === 1 ? '' : 's'}</p>
                    </div>
                    <span className={`text-[11px] font-semibold px-2 py-0.5 rounded-full ${r.state === 'en_curso' ? 'bg-amber-100 text-amber-800' : 'bg-gray-100 text-gray-600'}`}>
                      {STATE_LABEL[r.state] || r.state}</span>
                  </div>
                  <div className="mt-3"><Bar total={total} parts={[[r.n_lista, COLORS.lista], [r.n_en_edicion, COLORS.en_edicion], [r.n_descartada, COLORS.descartada], [r.n_sin_revisar, COLORS.sin_revisar]]} /></div>
                  <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs text-[#223027]">
                    <span>Listas: <b>{r.n_lista}</b> <span className="text-gray-400">({r.n_lista_train} entr. / {r.n_lista_control} control)</span></span>
                    <span>En edición: <b>{r.n_en_edicion}</b></span>
                    <span>Descartadas: <b>{r.n_descartada}</b></span>
                    <span>Abiertas sin revisar: <b>{r.n_sin_revisar}</b></span>
                  </div>
                  <p className="mt-1 text-xs text-[#4B6355]">Puntos en celdas listas: <b>+{r.total_added}</b> agregados · <b>−{r.total_deleted}</b> borrados vs modelo</p>
                  {/* Etapa 2: acciones de la ronda (cerrar con confirmación en la página, sin confirm()) */}
                  <div className="mt-3 flex flex-wrap items-center gap-1.5">
                    <Link href={`/dashboard/annotation/round/${r.id}`}
                      className="text-xs font-semibold px-2.5 py-1 rounded-lg border border-[#D8E3D2] text-[#223027] hover:bg-[#F4F6F1]">Ver ronda</Link>
                    {r.state !== 'en_curso' && r.state !== 'archivada' && (
                      <Link href={`/dashboard/annotation/round/${r.id}#descargar`}
                        className="text-xs font-semibold px-2.5 py-1 rounded-lg border border-[#D8E3D2] text-[#223027] hover:bg-[#F4F6F1]">Descargar ronda</Link>
                    )}
                    {r.state === 'en_curso' && r.n_lista > 0 && (confirmClose === r.id ? (
                      <span className="flex items-center gap-1.5 text-xs">
                        <span className="text-[#92400E]">¿Cerrar la ronda {r.number}? Queda congelada con sus {r.n_lista} celdas listas y se abre la {r.number + 1}.</span>
                        <button onClick={() => closeRound(r.id)} disabled={acting} className="font-semibold px-2 py-1 rounded-lg bg-[#4B6355] text-white">Sí, cerrar</button>
                        <button onClick={() => setConfirmClose(null)} className="px-2 py-1 rounded-lg border border-[#D8E3D2]">Cancelar</button>
                      </span>
                    ) : (
                      <button onClick={() => setConfirmClose(r.id)} className="text-xs font-semibold px-2.5 py-1 rounded-lg border border-[#D8E3D2] text-[#223027] hover:bg-[#F4F6F1]">Cerrar ronda</button>
                    ))}
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </section>

      {/* ── Jobs ── */}
      <section>
        <h2 className="text-xs font-bold uppercase tracking-widest text-[#8FAE96] mb-3">Jobs de conteo para anotar</h2>
        <div className="flex flex-wrap gap-2 items-end mb-3">
          <label className="text-xs text-[#4B6355] flex flex-col gap-1">Cuenta
            <select className={input} value={f.account_id} onChange={e => setF({ ...f, account_id: e.target.value })}>
              <option value="">Todas</option>
              {facets.accounts.map(a => <option key={a.id} value={a.id}>{a.label}</option>)}
            </select></label>
          <label className="text-xs text-[#4B6355] flex flex-col gap-1">Modelo
            <select className={input} value={f.model_id} onChange={e => setF({ ...f, model_id: e.target.value })}>
              <option value="">Todos</option>
              {facets.models.map(m => <option key={m.id} value={m.id}>{m.name}</option>)}
            </select></label>
          <label className="text-xs text-[#4B6355] flex flex-col gap-1 flex-1 min-w-[180px]">Imagen / usuario
            <input className={input} placeholder="Buscar…" value={f.q} onChange={e => setF({ ...f, q: e.target.value })} /></label>
          <label className="text-xs text-[#4B6355] flex flex-col gap-1">Desde
            <input type="date" className={input} value={f.date_from} onChange={e => setF({ ...f, date_from: e.target.value })} /></label>
          <label className="text-xs text-[#4B6355] flex flex-col gap-1">Hasta
            <input type="date" className={input} value={f.date_to} onChange={e => setF({ ...f, date_to: e.target.value })} /></label>
          {(f.account_id || f.model_id || f.q || f.date_from || f.date_to) &&
            <button className="text-xs text-[#4B6355] underline pb-2" onClick={() => setF({ account_id: '', model_id: '', q: '', date_from: '', date_to: '' })}>Limpiar</button>}
          {loading && <span className="text-xs text-gray-400 pb-2">Cargando…</span>}
        </div>

        <div className="bg-white border border-[#D8E3D2] rounded-2xl overflow-x-auto">
          {/* table-layout fixed + colgroup: el ancho lo manda la tarjeta, no el
              contenido (antes un email o nombre de imagen largo empujaba la
              columna Anotar fuera de la tarjeta). */}
          <table className="w-full text-sm" style={{ tableLayout: 'fixed', minWidth: 760 }}>
            <colgroup>
              <col style={{ width: 92 }} /><col style={{ width: '20%' }} /><col style={{ width: '16%' }} /><col />
              <col style={{ width: 70 }} /><col style={{ width: 150 }} /><col style={{ width: 92 }} /><col style={{ width: 104 }} />
            </colgroup>
            <thead>
              <tr className="text-left text-[11px] uppercase tracking-wide text-[#8FAE96] border-b border-[#D8E3D2]">
                <th className="px-3 py-2.5 font-semibold">Fecha</th>
                <th className="px-3 py-2.5 font-semibold">Cuenta</th>
                <th className="px-3 py-2.5 font-semibold">Modelo</th>
                <th className="px-3 py-2.5 font-semibold">Imagen</th>
                <th className="px-3 py-2.5 font-semibold text-right">Copas</th>
                <th className="px-3 py-2.5 font-semibold">Progreso</th>
                <th className="px-3 py-2.5 font-semibold">Últ. anot.</th>
                <th className="px-3 py-2.5" />
              </tr>
            </thead>
            <tbody>
              {jobs === null ? (
                <tr><td colSpan={8} className="px-4 py-6 text-center text-gray-400">Cargando…</td></tr>
              ) : jobs.length === 0 ? (
                <tr><td colSpan={8} className="px-4 py-6 text-center text-gray-500">No hay jobs de conteo terminados con estos filtros.</td></tr>
              ) : jobs.map(j => (
                <tr key={j.id} className="border-b border-[#EEF3EC] last:border-0 hover:bg-[#F8FBF7]">
                  <td className="px-3 py-2.5 whitespace-nowrap text-[#4B6355]">{fmtDate(j.created_at)}</td>
                  <td className="px-3 py-2.5 truncate" title={j.owner_label || ''}>{j.owner_label || '—'}</td>
                  <td className="px-3 py-2.5 truncate" title={j.model_name}>{j.model_name}</td>
                  <td className="px-3 py-2.5 truncate" title={j.image_name || ''}>{j.image_name || '—'}</td>
                  <td className="px-3 py-2.5 text-right tabular-nums">{j.n_detected?.toLocaleString('es-UY') ?? '—'}</td>
                  <td className="px-3 py-2.5">
                    {j.n_cells ? <Bar total={j.n_cells} parts={[[j.n_lista, COLORS.lista], [j.n_en_edicion, COLORS.en_edicion], [j.n_descartada, COLORS.descartada]]} /> : null}
                    <p className="text-xs mt-1 text-[#223027] truncate"
                      title={`${j.n_lista} listas · ${j.n_en_edicion} en edición · ${j.n_descartada} descartadas${j.n_cells ? ` · ${j.n_cells} celdas` : ''}`}>
                      <b>{j.n_lista}</b> / {j.n_cells ?? <span className="text-gray-400" title="Se calcula al abrir el job en modo anotación">?</span>} listas
                      {j.n_en_edicion > 0 && <span className="text-amber-700"> · {j.n_en_edicion} ed.</span>}
                      {j.n_descartada > 0 && <span className="text-gray-500"> · {j.n_descartada} desc.</span>}
                    </p>
                  </td>
                  <td className="px-3 py-2.5 whitespace-nowrap text-[#4B6355]">{fmtDate(j.last_annotated_at)}</td>
                  <td className="px-3 py-2.5 text-right">
                    <Link href={`/dashboard/map?annotate=${j.id}`}
                      className="inline-flex items-center gap-1 text-xs font-semibold px-2.5 py-1.5 rounded-lg bg-[#4B6355] text-white hover:bg-[#405448] whitespace-nowrap">
                      ✎ Anotar</Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {jobs && jobs.length >= 300 && <p className="text-xs text-gray-400 mt-2">Se muestran los primeros 300; usá los filtros para acotar.</p>}
      </section>
    </div>
  )
}
