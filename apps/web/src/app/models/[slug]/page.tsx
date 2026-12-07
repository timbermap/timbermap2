'use client'
import Link from 'next/link'
import { useEffect, useState } from 'react'
import { useParams } from 'next/navigation'
import { SignInButton, UserButton, useUser } from '@clerk/nextjs'

interface RequiredVectorInput {
  label: string
  help_text?: string
  required_fields?: string[]
}
interface ProductCard {
  product_name?: string
  value_prop?: string
  industries?: string[]
  use_cases?: string[]
  problem_solved?: string
  business_value?: string
  why_use_it?: string
  target_user?: string
  what_it_does?: string
  what_it_does_not?: string
  required_inputs?: string
  input_quality_requirements?: string
  preflight_check?: string
  processing_method?: string
  outputs_detail?: string
  metrics_delivered?: string[]
  accuracy_performance?: string
  validation_method?: string
  confidence_qa?: string
  known_limitations?: string[]
  recommended_conditions?: string
  unsupported_conditions?: string
  scale_performance?: string
  delivery_integration?: string
  data_security_ownership?: string
  commercial_model?: string
  proof_example?: string
  upgrade_path?: string
}
interface PublicModel {
  id: string
  name: string
  slug: string
  description: string
  output_types: string[]
  is_free: boolean
  required_gsd_cm: number | null
  image_type_note: string | null
  required_vector_input: RequiredVectorInput | null
  sample_image_large_url: string | null
  product_card: ProductCard | null
}

const OUTPUT_LABELS: Record<string, string> = {
  raster_cog: 'Raster COG', geojson: 'GeoJSON', shapefile: 'Shapefile', csv: 'CSV',
  vector_tiles: 'Vector tiles',
}
const OUTPUT_DESCRIPTIONS: Record<string, string> = {
  raster_cog: 'A cloud-optimized raster you can view directly on the map.',
  geojson: 'Vector features (points, lines or polygons) in GeoJSON.',
  shapefile: 'Vector features as a downloadable shapefile.',
  csv: 'Tabular statistics as a CSV file.',
  vector_tiles: 'A large result set served as map tiles for smooth viewing, with a shapefile export for GIS use.',
}

function Chip({ children, tone = 'neutral' }: { children: React.ReactNode; tone?: 'neutral' | 'brand' }) {
  return (
    <span className={`inline-flex items-center text-xs font-medium px-2.5 py-1 rounded-full ${
      tone === 'brand' ? 'bg-[#F4F6F1] text-[#405448]' : 'bg-gray-100 text-gray-600'
    }`}>
      {children}
    </span>
  )
}

function SectionCard({ title, icon, children }: { title: string; icon?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="bg-white rounded-2xl border border-gray-100 p-5">
      <p className="flex items-center gap-1.5 text-xs font-semibold tracking-widest uppercase text-gray-400 mb-3">
        {icon}{title}
      </p>
      {children}
    </div>
  )
}

function ContactModal({ modelName, onClose }: { modelName: string; onClose: () => void }) {
  const { user } = useUser()
  const [name, setName] = useState(user?.fullName || '')
  const [email, setEmail] = useState(user?.primaryEmailAddress?.emailAddress || '')
  const [msg, setMsg] = useState('')
  const [sending, setSending] = useState(false)
  const [sent, setSent] = useState(false)
  const [error, setError] = useState('')

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault()
    setSending(true)
    setError('')
    try {
      const formData = new FormData()
      formData.set('name', name)
      formData.set('email', email)
      formData.set('message', `[Re: ${modelName}]\n\n${msg}`)
      const r = await fetch('/api/contact', { method: 'POST', body: formData })
      if (!r.ok) throw new Error()
      setSent(true)
    } catch {
      setError('Something went wrong — please try again.')
    } finally { setSending(false) }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm p-4">
      <div className="bg-white rounded-2xl w-full max-w-md p-6 relative shadow-xl">
        <button onClick={onClose} className="cursor-pointer absolute top-4 right-4 text-gray-400 hover:text-gray-600 text-lg leading-none">✕</button>
        {sent ? (
          <div className="text-center py-6">
            <div className="w-12 h-12 rounded-full bg-[#F4F6F1] flex items-center justify-center mx-auto mb-3">
              <svg className="w-6 h-6 text-[#4B6355]" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7"/>
              </svg>
            </div>
            <p className="font-semibold text-gray-800">Message sent!</p>
            <p className="text-sm text-gray-400 mt-1">We&apos;ll get back to you shortly.</p>
          </div>
        ) : (
          <>
            <p className="text-xs font-semibold text-[#8FAE96] uppercase tracking-wide mb-1">Question about {modelName}</p>
            <h3 className="font-semibold text-gray-900 text-lg mb-4">Ask us anything</h3>
            <form onSubmit={handleSubmit} className="space-y-4">
              <div className="grid grid-cols-2 gap-3">
                <input type="text" required value={name} onChange={e => setName(e.target.value)}
                  className="w-full border border-gray-200 rounded-xl px-3 py-2.5 text-sm text-gray-800 focus:outline-none focus:border-[#8FAE96] focus:ring-1 focus:ring-[#8FAE96]"
                  placeholder="Your name"/>
                <input type="email" required value={email} onChange={e => setEmail(e.target.value)}
                  className="w-full border border-gray-200 rounded-xl px-3 py-2.5 text-sm text-gray-800 focus:outline-none focus:border-[#8FAE96] focus:ring-1 focus:ring-[#8FAE96]"
                  placeholder="Your email"/>
              </div>
              <textarea rows={4} required value={msg} onChange={e => setMsg(e.target.value)}
                className="w-full border border-gray-200 rounded-xl px-3 py-2.5 text-sm text-gray-800 resize-none focus:outline-none focus:border-[#8FAE96] focus:ring-1 focus:ring-[#8FAE96]"
                placeholder="What would you like to know?"/>
              {error && <p className="text-xs text-red-500">{error}</p>}
              <button type="submit" disabled={sending}
                className="cursor-pointer w-full bg-[#4B6355] hover:bg-[#405448] text-white font-semibold text-sm py-2.5 rounded-xl transition-colors disabled:opacity-50">
                {sending ? 'Sending...' : 'Send →'}
              </button>
            </form>
          </>
        )}
      </div>
    </div>
  )
}

export default function ModelDetailPage() {
  const { slug } = useParams<{ slug: string }>()
  const { user, isSignedIn, isLoaded } = useUser()
  const [model, setModel] = useState<PublicModel | null | 'notfound'>(null)
  const [contactOpen, setContactOpen] = useState(false)
  const [orgRole, setOrgRole] = useState<string | null>(null)
  const isMember = orgRole === 'member'

  useEffect(() => {
    const API = process.env.NEXT_PUBLIC_API_URL || 'https://timbermap-api-tjrp7tcqaa-uc.a.run.app'
    fetch(`${API}/public/models/${slug}`)
      .then(r => r.ok ? r.json() : Promise.reject())
      .then(setModel)
      .catch(() => setModel('notfound'))
  }, [slug])

  useEffect(() => {
    if (!user) return
    const API = process.env.NEXT_PUBLIC_API_URL || 'https://timbermap-api-tjrp7tcqaa-uc.a.run.app'
    fetch(`${API}/account/me`, { headers: { 'x-clerk-id': user.id } })
      .then(r => r.ok ? r.json() : null)
      .then(d => setOrgRole(d?.org_role ?? null))
      .catch(() => {})
  }, [user])

  const backHref = isSignedIn ? (isMember ? '/dashboard' : '/dashboard/catalog') : '/models'

  if (model === 'notfound') {
    return (
      <div className="min-h-screen bg-[#F7F8F6] flex flex-col items-center justify-center px-6 text-center">
        <p className="text-gray-500 mb-4">Model not found.</p>
        <Link href={backHref} className="text-[#4B6355] font-medium hover:underline">← Back to catalog</Link>
      </div>
    )
  }

  const card: ProductCard = (model && model.product_card) || {}

  return (
    <div className="min-h-screen bg-[#F7F8F6]">
      <nav className="sticky top-0 z-40 border-b border-gray-100 bg-white">
        <div className="max-w-4xl mx-auto px-6 py-4 flex items-center justify-between">
          <Link href={isSignedIn ? '/dashboard' : '/'} className="flex items-center">
            <svg width="150" height="36" viewBox="0 0 300 72" fill="none" xmlns="http://www.w3.org/2000/svg">
              <g transform="translate(2,1) scale(1.35)">
                <path d="M20 4C12 4 6 10 6 18c0 11 14 18 14 18s14-7 14-18c0-8-6-14-14-14Z" fill="#4B6355"/>
                <circle cx="20" cy="13.5" r="4.3" fill="#8FAE96"/>
                <circle cx="14.5" cy="21.5" r="3.6" fill="#8FAE96"/>
                <circle cx="25.5" cy="21.5" r="3.6" fill="#8FAE96"/>
              </g>
              <text x="68" y="28" fontFamily="'Plus Jakarta Sans',system-ui,sans-serif" fontSize="26" fontWeight="700" letterSpacing="2" fill="#223027">TIMBERMAP</text>
              <text x="68" y="46" fontFamily="'Plus Jakarta Sans',system-ui,sans-serif" fontSize="12" fontWeight="400" fill="#8FAE96">Powered by Forestech Uy</text>
            </svg>
          </Link>
          {isLoaded && (
            <div className="flex items-center gap-4">
              <Link href={backHref}
                className="inline-flex items-center gap-1.5 text-sm text-gray-500 hover:text-[#2C5F45] transition-colors">
                {isSignedIn ? (isMember ? '← Back to dashboard' : '← Back to your catalog') : '← All models'}
              </Link>
              {isSignedIn && <UserButton />}
            </div>
          )}
        </div>
      </nav>

      {model === null ? (
        <div className="flex items-center gap-2 text-gray-400 py-24 justify-center text-sm">
          <span className="w-4 h-4 border-2 border-[#4B6355] border-t-transparent rounded-full animate-spin" />
          Loading...
        </div>
      ) : (
        <div className="max-w-5xl mx-auto px-6 py-12">
          {model.sample_image_large_url && (
            <>
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={model.sample_image_large_url} alt={model.name}
                className="w-full h-64 object-cover rounded-2xl border border-gray-100" />
              {card.proof_example && (
                <p className="text-xs text-gray-400 mt-2 mb-6">{card.proof_example}</p>
              )}
            </>
          )}
          <div className={model.sample_image_large_url && !card.proof_example ? 'mt-8' : ''}>

          <div className="flex items-center gap-2 mb-3">
            <span className={`text-[10px] font-bold uppercase tracking-wide px-2 py-0.5 rounded-full ${
              model.is_free ? 'bg-[#F4F6F1] text-[#4B6355]' : 'bg-[#FBF6EA] text-[#96814A]'
            }`}>
              {model.is_free ? 'Free' : 'Pro'}
            </span>
            {(card.industries || []).map(ind => <Chip key={ind}>{ind}</Chip>)}
          </div>
          <h1 className="text-3xl font-semibold text-[#223027] mb-2">{model.name}</h1>
          {card.value_prop && (
            <p className="text-lg text-[#405448] font-medium leading-snug max-w-2xl mb-4">{card.value_prop}</p>
          )}
          <p className="text-gray-600 leading-relaxed max-w-2xl mb-4">{model.description}</p>
          {(card.problem_solved || card.why_use_it) && (
            <div className="max-w-2xl space-y-2 mb-10 text-sm text-gray-500 leading-relaxed">
              {card.problem_solved && <p><span className="font-semibold text-gray-700">The problem: </span>{card.problem_solved}</p>}
              {card.why_use_it && <p><span className="font-semibold text-gray-700">Why this model: </span>{card.why_use_it}</p>}
            </div>
          )}

          {(card.what_it_does || card.what_it_does_not) && (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-5 mb-5">
              {card.what_it_does && (
                <SectionCard title="What it does" icon={<span className="text-[#4B6355]">✓</span>}>
                  <p className="text-sm text-gray-600 leading-relaxed">{card.what_it_does}</p>
                </SectionCard>
              )}
              {card.what_it_does_not && (
                <SectionCard title="What it doesn't do" icon={<span className="text-gray-400">–</span>}>
                  <p className="text-sm text-gray-600 leading-relaxed">{card.what_it_does_not}</p>
                </SectionCard>
              )}
            </div>
          )}

          {!!card.use_cases?.length && (
            <div className="mb-5">
              <SectionCard title="Use cases">
                <ul className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-1.5 text-sm text-gray-600">
                  {card.use_cases.map((u, i) => (
                    <li key={i} className="flex items-start gap-2">
                      <span className="text-[#8FAE96] mt-1">•</span><span>{u}</span>
                    </li>
                  ))}
                </ul>
              </SectionCard>
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-5 mb-5">
            <SectionCard title="Input">
              <ul className="space-y-2 text-sm text-gray-600">
                <li>
                  Imagery{model.image_type_note ? ` — ${model.image_type_note}` : ''}
                  {model.required_gsd_cm && ` · optimized for ${model.required_gsd_cm}cm/px`}
                </li>
                {model.required_vector_input && (
                  <li>
                    {model.required_vector_input.label} (required)
                    {model.required_vector_input.help_text && (
                      <span className="block text-xs text-gray-400 mt-0.5">{model.required_vector_input.help_text}</span>
                    )}
                  </li>
                )}
                {card.input_quality_requirements && (
                  <li className="text-xs text-gray-400 pt-1 border-t border-gray-50">{card.input_quality_requirements}</li>
                )}
                {card.preflight_check && (
                  <li className="text-xs text-[#8FAE96]">✓ {card.preflight_check}</li>
                )}
              </ul>
            </SectionCard>
            <SectionCard title="Output">
              <ul className="space-y-2 text-sm text-gray-600">
                {(model.output_types || []).map((t, i) => (
                  <li key={`${t}-${i}`}>
                    <span className="font-medium text-[#223027]">{OUTPUT_LABELS[t] || t}</span>
                    {OUTPUT_DESCRIPTIONS[t] && <span className="block text-xs text-gray-400 mt-0.5">{OUTPUT_DESCRIPTIONS[t]}</span>}
                  </li>
                ))}
                {(!model.output_types || model.output_types.length === 0) && (
                  <li className="text-gray-300">Not specified yet.</li>
                )}
                {!!card.metrics_delivered?.length && (
                  <li className="pt-1 border-t border-gray-50">
                    <span className="block text-xs text-gray-400 mb-1.5">Metrics delivered</span>
                    <div className="flex flex-wrap gap-1.5">
                      {card.metrics_delivered.map(m => <Chip key={m} tone="brand">{m}</Chip>)}
                    </div>
                  </li>
                )}
              </ul>
            </SectionCard>
          </div>

          {(card.accuracy_performance || card.validation_method || card.confidence_qa) && (
            <div className="mb-5">
              <SectionCard title="Accuracy & validation" icon={
                <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5 text-[#8FAE96]">
                  <path fillRule="evenodd" d="M10 1a4.5 4.5 0 0 0-4.5 4.5V9H5a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6a2 2 0 0 0-2-2h-.5V5.5A4.5 4.5 0 0 0 10 1Zm3 8V5.5a3 3 0 1 0-6 0V9h6Z" clipRule="evenodd"/>
                </svg>
              }>
                <div className="space-y-3 text-sm text-gray-600 leading-relaxed">
                  {card.accuracy_performance && <p><span className="font-semibold text-gray-700">Accuracy: </span>{card.accuracy_performance}</p>}
                  {card.validation_method && <p><span className="font-semibold text-gray-700">How it was validated: </span>{card.validation_method}</p>}
                  {card.confidence_qa && <p><span className="font-semibold text-gray-700">Confidence & QA: </span>{card.confidence_qa}</p>}
                </div>
              </SectionCard>
            </div>
          )}

          {(card.recommended_conditions || card.unsupported_conditions || !!card.known_limitations?.length) && (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-5 mb-5">
              {(card.recommended_conditions || card.unsupported_conditions) && (
                <SectionCard title="Best-fit conditions">
                  <div className="space-y-3 text-sm">
                    {card.recommended_conditions && (
                      <p><span className="font-semibold text-[#405448]">Use it when: </span><span className="text-gray-600">{card.recommended_conditions}</span></p>
                    )}
                    {card.unsupported_conditions && (
                      <p><span className="font-semibold text-[#96814A]">Not for: </span><span className="text-gray-600">{card.unsupported_conditions}</span></p>
                    )}
                  </div>
                </SectionCard>
              )}
              {!!card.known_limitations?.length && (
                <SectionCard title="Known limitations">
                  <ul className="space-y-1.5 text-sm text-gray-600">
                    {card.known_limitations.map((l, i) => (
                      <li key={i} className="flex items-start gap-2"><span className="text-gray-300 mt-1">•</span><span>{l}</span></li>
                    ))}
                  </ul>
                </SectionCard>
              )}
            </div>
          )}

          {(card.scale_performance || card.delivery_integration || card.data_security_ownership) && (
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-5 mb-5">
              {card.scale_performance && (
                <SectionCard title="Scale"><p className="text-sm text-gray-600 leading-relaxed">{card.scale_performance}</p></SectionCard>
              )}
              {card.delivery_integration && (
                <SectionCard title="Delivery"><p className="text-sm text-gray-600 leading-relaxed">{card.delivery_integration}</p></SectionCard>
              )}
              {card.data_security_ownership && (
                <SectionCard title="Data & security"><p className="text-sm text-gray-600 leading-relaxed">{card.data_security_ownership}</p></SectionCard>
              )}
            </div>
          )}

          {(card.commercial_model || card.upgrade_path) && (
            <div className="mb-10">
              <SectionCard title="Commercial model">
                <div className="space-y-2 text-sm text-gray-600 leading-relaxed">
                  {card.commercial_model && <p>{card.commercial_model}</p>}
                  {card.upgrade_path && <p className="text-xs text-gray-400 pt-2 border-t border-gray-50">{card.upgrade_path}</p>}
                </div>
              </SectionCard>
            </div>
          )}

          {contactOpen && <ContactModal modelName={model.name} onClose={() => setContactOpen(false)} />}

          <div className="bg-[#F4F9F9] border border-dashed border-[#D8E3D2] rounded-2xl p-6 flex items-center justify-between gap-4 flex-wrap">
            {isSignedIn ? (
              <>
                <div>
                  <p className="text-sm font-semibold text-[#223027] mb-0.5">Have more questions about this model?</p>
                  <p className="text-sm text-gray-500">We&apos;re happy to walk you through it before you run it.</p>
                </div>
                <button onClick={() => setContactOpen(true)}
                  className="flex-shrink-0 inline-flex items-center gap-2 bg-[#4B6355] hover:bg-[#405448] text-white text-sm font-semibold px-4 py-2.5 rounded-xl transition-colors shadow-sm cursor-pointer">
                  Contact us →
                </button>
              </>
            ) : (
              <>
                <div>
                  <p className="text-sm font-semibold text-[#223027] mb-0.5">Ready to run this on your own imagery?</p>
                  <p className="text-sm text-gray-500">Sign in to upload an image and get results in minutes.</p>
                </div>
                <SignInButton mode="modal" forceRedirectUrl="/dashboard/models">
                  <button className="flex-shrink-0 inline-flex items-center gap-2 bg-[#4B6355] hover:bg-[#405448] text-white text-sm font-semibold px-4 py-2.5 rounded-xl transition-colors shadow-sm cursor-pointer">
                    Sign in →
                  </button>
                </SignInButton>
              </>
            )}
          </div>
          </div>
        </div>
      )}

      <footer className="border-t border-gray-100 py-6">
        <div className="max-w-4xl mx-auto px-6 flex flex-wrap items-center justify-between gap-3">
          <p className="text-xs text-gray-400">© 2026 Forestech Uruguay SRL</p>
          <div className="flex items-center gap-4 text-xs text-gray-400">
            <Link href="/license" className="hover:text-[#4B6355] transition-colors">License Terms</Link>
            <Link href="/eula" className="hover:text-[#4B6355] transition-colors">EULA</Link>
            <Link href="/privacy" className="hover:text-[#4B6355] transition-colors">Privacy</Link>
          </div>
        </div>
      </footer>
    </div>
  )
}
