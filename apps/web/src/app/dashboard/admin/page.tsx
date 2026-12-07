'use client'
import { useUser } from '@clerk/nextjs'
import { useState, useEffect, useCallback, useRef, Fragment } from 'react'
import { useRouter } from 'next/navigation'

// ── Types ─────────────────────────────────────────────────────────────────────
type SystemStats = {
  users: number; models: number; images: number; vectors: number
  jobs: number; running_jobs: number; queued_jobs: number
  total_storage_bytes: number; total_ha_ingested: number
}
type ModelStat = {
  id: string; name: string; slug: string; pipeline_type: string
  total_jobs: number; done_jobs: number; failed_jobs: number; running_jobs: number
  total_ha_processed: number
}
type Model = {
  id: string; name: string; slug: string; description: string
  pipeline_type: string; version: string; is_active: boolean
  is_free: boolean; is_public: boolean
  output_types: string[]; inference_config: Record<string,unknown>
  phase2_config: Record<string,unknown>
  required_vector_input: Record<string,unknown> | null
  required_gsd_cm: number | null; image_type_note: string | null
  user_count: number; job_count: number; artifact_count: number
  artifacts?: Artifact[]
  product_card?: Record<string, unknown> | null
}
type Artifact = {
  id: string; artifact_key: string; gcs_path: string
  file_size_bytes: number; uploaded_at: string
}
type User = {
  id: string; clerk_id: string; email: string; username: string
  is_superadmin: boolean; created_at: string
  plan: string; plan_expires_at: string | null; team_name: string | null; has_paid_model: boolean
  image_count: number; vector_count: number; job_count: number
  storage_bytes: number
}
type UserDetail = User & {
  account_id: string; org_role: string | null; account_plan: string; team_name: string | null
  plan_expires_at: string | null; is_organization: boolean
  storage_limit_gb_override: number | null; weekly_job_limit_override: number | null
  tier_storage_limit_gb: number | null; tier_weekly_job_limit: number | null
  teams_enabled_override: boolean | null; aliases_enabled_override: boolean | null
  teams_enabled: boolean; aliases_enabled: boolean
  stats: Record<string,number>
  account_stats: { image_count: number; job_count: number; storage_bytes: number }
  teammates: { id: string; clerk_id: string; email: string; username: string; org_role: string | null }[]
  models: { id: string; name: string; pipeline_type: string; is_free: boolean; granted_at: string }[]
  recent_jobs: { id: string; type: string; status: string; model_name?: string; created_at: string }[]
}

// Tier is a plain manually-set field now (accounts.plan) — superadmin picks
// it directly, independent of what models happen to be granted.
const tierLabel: Record<string, string> = { custom: 'Custom', pro: 'Pro', basic: 'Basic' }
const tierClass: Record<string, string> = {
  custom: 'bg-violet-50 text-violet-600 border-violet-200',
  pro:    'bg-[#F4F6F1] text-[#4B6355] border-[#D8E3D2]',
  basic:  'bg-gray-100 text-gray-500 border-gray-200',
}
function StorageBar({ bytes, limitGb }: { bytes: number; limitGb: number | null }) {
  if (limitGb == null) return <p className="text-xs text-gray-400">{fmtBytes(bytes)} · unlimited</p>
  const limit = limitGb * 1e9
  const pct = Math.min(100, (bytes / limit) * 100)
  const over = bytes > limit
  return (
    <div>
      <div className="flex items-center justify-between text-xs text-gray-400 mb-1">
        <span>{fmtBytes(bytes)} / {limitGb} GB</span>
        {over && <span className="text-red-500 font-medium">over limit</span>}
      </div>
      <div className="h-1.5 rounded-full bg-gray-100 overflow-hidden">
        <div className={`h-full rounded-full ${over ? 'bg-red-400' : 'bg-[#8FAE96]'}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  )
}
type AdminJob = {
  id: string; type: string; status: string; message: string | null
  created_at: string; started_at: string | null; finished_at: string | null
  email: string; username: string; user_label: string; owner_clerk_id: string; model_name?: string
  image_filename?: string; area_ha_processed?: number; pipeline_type?: string | null
}
type UpgradeRequest = {
  id: string; status: string; message: string; created_at: string
  user_email: string; user_username: string; model_id: string; model_name: string
}
type AdminImage = {
  id: string; filename: string; status: string; created_at: string
  email: string; username: string; gcs_path: string; clerk_id: string
  area_ha: number | null; epsg: string | null; file_size_bytes: number | null
  bbox_minx: number | null; bbox_miny: number | null; bbox_maxx: number | null; bbox_maxy: number | null
}
type AdminVector = {
  id: string; filename: string; status: string; created_at: string
  email: string; username: string; gcs_path: string; clerk_id: string
  epsg: string | null; file_size_bytes: number | null; area_ha: number | null
}

// ── Icons ─────────────────────────────────────────────────────────────────────
const ChartIcon   = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4"><path d="M15.5 2A1.5 1.5 0 0 0 14 3.5v13a1.5 1.5 0 0 0 3 0v-13A1.5 1.5 0 0 0 15.5 2ZM9.5 6A1.5 1.5 0 0 0 8 7.5v9a1.5 1.5 0 0 0 3 0v-9A1.5 1.5 0 0 0 9.5 6ZM3.5 10A1.5 1.5 0 0 0 2 11.5v5a1.5 1.5 0 0 0 3 0v-5A1.5 1.5 0 0 0 3.5 10Z"/></svg>
const CpuIcon     = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4"><path d="M14 6H6v8h8V6Z"/><path fillRule="evenodd" d="M9.25 3V1.75a.75.75 0 0 1 1.5 0V3h1.5V1.75a.75.75 0 0 1 1.5 0V3h.5A2.75 2.75 0 0 1 17 5.75v.5h1.25a.75.75 0 0 1 0 1.5H17v1.5h1.25a.75.75 0 0 1 0 1.5H17v1.5h1.25a.75.75 0 0 1 0 1.5H17v.5A2.75 2.75 0 0 1 14.25 17h-.5v1.25a.75.75 0 0 1-1.5 0V17h-1.5v1.25a.75.75 0 0 1-1.5 0V17h-1.5v1.25a.75.75 0 0 1-1.5 0V17h-.5A2.75 2.75 0 0 1 3 14.25v-.5H1.75a.75.75 0 0 1 0-1.5H3v-1.5H1.75a.75.75 0 0 1 0-1.5H3v-1.5H1.75a.75.75 0 0 1 0-1.5H3v-.5A2.75 2.75 0 0 1 5.75 3h.5V1.75a.75.75 0 0 1 1.5 0V3h1.5ZM4.5 5.75c0-.69.56-1.25 1.25-1.25h8.5c.69 0 1.25.56 1.25 1.25v8.5c0 .69-.56 1.25-1.25 1.25h-8.5c-.69 0-1.25-.56-1.25-1.25v-8.5Z" clipRule="evenodd"/></svg>
const SystemIcon  = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4"><path fillRule="evenodd" d="M2.5 4.5A1.5 1.5 0 0 1 4 3h12a1.5 1.5 0 0 1 1.5 1.5v3A1.5 1.5 0 0 1 16 9H4a1.5 1.5 0 0 1-1.5-1.5v-3ZM5 6a1 1 0 1 0 0-2 1 1 0 0 0 0 2ZM2.5 12.5A1.5 1.5 0 0 1 4 11h12a1.5 1.5 0 0 1 1.5 1.5v3A1.5 1.5 0 0 1 16 17H4a1.5 1.5 0 0 1-1.5-1.5v-3ZM5 14a1 1 0 1 0 0-2 1 1 0 0 0 0 2Z" clipRule="evenodd"/></svg>
const DbIcon      = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4"><path d="M10 3C6.13 3 3 4.12 3 5.5S6.13 8 10 8s7-1.12 7-2.5S13.87 3 10 3Z"/><path d="M3 8.5v2C3 11.88 6.13 13 10 13s7-1.12 7-2.5v-2C15.6 9.64 13 10 10 10S4.4 9.64 3 8.5Z"/><path d="M3 12.5v2C3 15.88 6.13 17 10 17s7-1.12 7-2.5v-2c-1.4 1.36-4 2-7 2s-5.6-.64-7-2Z"/></svg>
const LimitsIcon  = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4"><path fillRule="evenodd" d="M2 10a8 8 0 1 1 16 0 8 8 0 0 1-16 0Zm8-5.75a.75.75 0 0 1 .75.75v4.638l3.096 1.788a.75.75 0 1 1-.75 1.299l-3.471-2.005A.75.75 0 0 1 9.25 10V5a.75.75 0 0 1 .75-.75Z" clipRule="evenodd"/></svg>
const UsersIcon   = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4"><path d="M7 8a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM14.5 9a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5ZM1.615 16.428a1.224 1.224 0 0 1-.569-1.175 6.002 6.002 0 0 1 11.908 0c.058.467-.172.92-.57 1.174A9.953 9.953 0 0 1 7 18a9.953 9.953 0 0 1-5.385-1.572ZM14.5 16h-.106c.07-.297.088-.611.048-.933a7.47 7.47 0 0 0-1.588-3.755 4.502 4.502 0 0 1 5.874 2.636.818.818 0 0 1-.36.98A7.465 7.465 0 0 1 14.5 16Z"/></svg>
const JobsIcon    = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4"><path fillRule="evenodd" d="M2 7a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V7Zm2 3.25a.75.75 0 0 1 .75-.75h4.5a.75.75 0 0 1 0 1.5h-4.5a.75.75 0 0 1-.75-.75Zm0 3.5a.75.75 0 0 1 .75-.75h4.5a.75.75 0 0 1 0 1.5h-4.5a.75.75 0 0 1-.75-.75Z" clipRule="evenodd"/></svg>
const TrashIcon   = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="M8.75 1A2.75 2.75 0 0 0 6 3.75v.443c-.795.077-1.584.176-2.365.298a.75.75 0 1 0 .23 1.482l.149-.022.841 10.518A2.75 2.75 0 0 0 7.596 19h4.807a2.75 2.75 0 0 0 2.742-2.53l.841-10.52.149.023a.75.75 0 0 0 .23-1.482A41.03 41.03 0 0 0 14 3.193V3.75A2.75 2.75 0 0 0 11.25 1h-2.5ZM10 4c.84 0 1.673.025 2.5.075V3.75c0-.69-.56-1.25-1.25-1.25h-2.5c-.69 0-1.25.56-1.25 1.25v.325C8.327 4.025 9.16 4 10 4ZM8.58 7.72a.75.75 0 0 0-1.5.06l.3 7.5a.75.75 0 1 0 1.5-.06l-.3-7.5Zm4.34.06a.75.75 0 1 0-1.5-.06l-.3 7.5a.75.75 0 1 0 1.5.06l.3-7.5Z" clipRule="evenodd"/></svg>
const StopIcon    = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path d="M5.25 3A2.25 2.25 0 0 0 3 5.25v9.5A2.25 2.25 0 0 0 5.25 17h9.5A2.25 2.25 0 0 0 17 14.75v-9.5A2.25 2.25 0 0 0 14.75 3h-9.5Z"/></svg>
const PlusIcon    = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4"><path d="M10.75 4.75a.75.75 0 0 0-1.5 0v4.5h-4.5a.75.75 0 0 0 0 1.5h4.5v4.5a.75.75 0 0 0 1.5 0v-4.5h4.5a.75.75 0 0 0 0-1.5h-4.5v-4.5Z"/></svg>
const EditIcon    = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path d="m5.433 13.917 1.262-3.155A4 4 0 0 1 7.58 9.42l6.92-6.918a2.121 2.121 0 0 1 3 3l-6.92 6.918c-.383.383-.84.685-1.343.886l-3.154 1.262a.5.5 0 0 1-.65-.65Z"/><path d="M3.5 5.75c0-.69.56-1.25 1.25-1.25H10A.75.75 0 0 0 10 3H4.75A2.75 2.75 0 0 0 2 5.75v9.5A2.75 2.75 0 0 0 4.75 18h9.5A2.75 2.75 0 0 0 17 15.25V10a.75.75 0 0 0-1.5 0v5.25c0 .69-.56 1.25-1.25 1.25h-9.5c-.69 0-1.25-.56-1.25-1.25v-9.5Z"/></svg>
const UploadIcon  = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path d="M9.25 13.25a.75.75 0 0 0 1.5 0V4.636l2.955 3.129a.75.75 0 0 0 1.09-1.03l-4.25-4.5a.75.75 0 0 0-1.09 0l-4.25 4.5a.75.75 0 1 0 1.09 1.03L9.25 4.636v8.614Z"/><path d="M3.5 12.75a.75.75 0 0 0-1.5 0v2.5A2.75 2.75 0 0 0 4.75 18h10.5A2.75 2.75 0 0 0 18 15.25v-2.5a.75.75 0 0 0-1.5 0v2.5c0 .69-.56 1.25-1.25 1.25H4.75c-.69 0-1.25-.56-1.25-1.25v-2.5Z"/></svg>
const CheckIcon   = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="M16.704 4.153a.75.75 0 0 1 .143 1.052l-8 10.5a.75.75 0 0 1-1.127.075l-4.5-4.5a.75.75 0 0 1 1.06-1.06l3.894 3.893 7.48-9.817a.75.75 0 0 1 1.05-.143Z" clipRule="evenodd"/></svg>
const SpinIcon    = () => <svg className="animate-spin w-3.5 h-3.5" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24"><circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"/><path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"/></svg>
const XIcon       = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path d="M6.28 5.22a.75.75 0 0 0-1.06 1.06L8.94 10l-3.72 3.72a.75.75 0 1 0 1.06 1.06L10 11.06l3.72 3.72a.75.75 0 1 0 1.06-1.06L11.06 10l3.72-3.72a.75.75 0 0 0-1.06-1.06L10 8.94 6.28 5.22Z"/></svg>

const RetryIcon   = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="M15.312 11.424a5.5 5.5 0 0 1-9.201 2.466l-.312-.311h2.433a.75.75 0 0 0 0-1.5H3.989a.75.75 0 0 0-.75.75v4.242a.75.75 0 0 0 1.5 0v-2.43l.31.31a7 7 0 0 0 11.712-3.138.75.75 0 0 0-1.449-.39Zm1.23-3.723a.75.75 0 0 0 .219-.53V2.929a.75.75 0 0 0-1.5 0V5.36l-.31-.31A7 7 0 0 0 3.239 8.188a.75.75 0 1 0 1.448.389A5.5 5.5 0 0 1 13.89 6.11l.311.31h-2.432a.75.75 0 0 0 0 1.5h4.243a.75.75 0 0 0 .53-.219Z" clipRule="evenodd"/></svg>
const MapPinIcon  = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="m9.69 18.933.003.001C9.89 19.02 10 19 10 19s.11.02.308-.066l.002-.001.006-.003.018-.008a5.741 5.741 0 0 0 .281-.14c.186-.096.446-.24.757-.433.62-.384 1.445-.966 2.274-1.765C15.302 14.988 17 12.493 17 9A7 7 0 1 0 3 9c0 3.492 1.698 5.988 3.355 7.584a13.731 13.731 0 0 0 2.273 1.765 11.842 11.842 0 0 0 .788.472l.018.008.006.003ZM10 11.25a2.25 2.25 0 1 0 0-4.5 2.25 2.25 0 0 0 0 4.5Z" clipRule="evenodd"/></svg>
const ReprojIcon  = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="M13.2 2.24a.75.75 0 0 0 .04 1.06l2.1 1.95H6.75a.75.75 0 0 0 0 1.5h8.59l-2.1 1.95a.75.75 0 1 0 1.02 1.1l3.5-3.25a.75.75 0 0 0 0-1.1l-3.5-3.25a.75.75 0 0 0-1.06.04Zm-6.4 8a.75.75 0 0 0-1.06-.04l-3.5 3.25a.75.75 0 0 0 0 1.1l3.5 3.25a.75.75 0 1 0 1.02-1.1l-2.1-1.95h8.59a.75.75 0 0 0 0-1.5H4.66l2.1-1.95a.75.75 0 0 0 .04-1.06Z" clipRule="evenodd"/></svg>
const SearchIcon  = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5"><path fillRule="evenodd" d="M9 3.5a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 0-11ZM2 9a7 7 0 1 1 12.452 4.391l3.328 3.329a.75.75 0 1 1-1.06 1.06l-3.329-3.328A7 7 0 0 1 2 9Z" clipRule="evenodd"/></svg>
const LockIcon    = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3 h-3"><path fillRule="evenodd" d="M10 1a4.5 4.5 0 0 0-4.5 4.5V9H5a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6a2 2 0 0 0-2-2h-.5V5.5A4.5 4.5 0 0 0 10 1Zm3 8V5.5a3 3 0 1 0-6 0V9h6Z" clipRule="evenodd"/></svg>
type SortDir = 'asc' | 'desc'
const SortIcon = ({ dir }: { dir?: SortDir }) => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3 h-3 inline ml-1">
    {dir === 'asc'  ? <path fillRule="evenodd" d="M10 17a.75.75 0 0 1-.75-.75V5.612L5.29 9.77a.75.75 0 0 1-1.08-1.04l5.25-5.5a.75.75 0 0 1 1.08 0l5.25 5.5a.75.75 0 1 1-1.08 1.04l-3.96-4.158V16.25A.75.75 0 0 1 10 17Z" clipRule="evenodd"/> :
     dir === 'desc' ? <path fillRule="evenodd" d="M10 3a.75.75 0 0 1 .75.75v10.638l3.96-4.158a.75.75 0 1 1 1.08 1.04l-5.25 5.5a.75.75 0 0 1-1.08 0l-5.25-5.5a.75.75 0 1 1 1.08-1.04l3.96 4.158V3.75A.75.75 0 0 1 10 3Z" clipRule="evenodd"/> :
     <path fillRule="evenodd" d="M2.24 6.8a.75.75 0 0 0 1.06-.04l1.95-2.1v8.59a.75.75 0 0 0 1.5 0V4.66l1.95 2.1a.75.75 0 1 0 1.1-1.02L6.53 2.24a.75.75 0 0 0-1.1 0L2.2 5.74a.75.75 0 0 0 .04 1.06Zm8 6.4a.75.75 0 0 0-.04 1.06l3.25 3.5a.75.75 0 0 0 1.1 0l3.25-3.5a.75.75 0 1 0-1.1-1.02l-1.95 2.1V7.75a.75.75 0 0 0-1.5 0v8.59l-1.95-2.1a.75.75 0 0 0-1.06-.04Z" clipRule="evenodd"/>}
  </svg>
)
const ADMIN_PAGE_SIZE = 15
const ImagesIcon  = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4"><path fillRule="evenodd" d="M1 5.25A2.25 2.25 0 0 1 3.25 3h13.5A2.25 2.25 0 0 1 19 5.25v9.5A2.25 2.25 0 0 1 16.75 17H3.25A2.25 2.25 0 0 1 1 14.75v-9.5Zm1.5 5.81v3.69c0 .414.336.75.75.75h13.5a.75.75 0 0 0 .75-.75v-2.69l-2.22-2.219a.75.75 0 0 0-1.06 0l-1.91 1.909.47.47a.75.75 0 1 1-1.06 1.06L6.53 8.091a.75.75 0 0 0-1.06 0l-2.97 2.97ZM12 7a1 1 0 1 1-2 0 1 1 0 0 1 2 0Z" clipRule="evenodd"/></svg>
const VectorsIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4"><path d="M4.75 3a.75.75 0 0 0 0 1.5h.75v.75a.75.75 0 0 0 1.5 0V4.5h.75a.75.75 0 0 0 0-1.5h-3ZM13.25 3a.75.75 0 0 0 0 1.5H14v.75a.75.75 0 0 0 1.5 0V4.5h.75a.75.75 0 0 0 0-1.5h-3ZM4.75 14a.75.75 0 0 0 0 1.5h.75v.75a.75.75 0 0 0 1.5 0V15.5h.75a.75.75 0 0 0 0-1.5h-3ZM13.25 14a.75.75 0 0 0 0 1.5H14v.75a.75.75 0 0 0 1.5 0V15.5h.75a.75.75 0 0 0 0-1.5h-3ZM7 9.25A2.25 2.25 0 0 1 9.25 7h1.5A2.25 2.25 0 0 1 13 9.25v1.5A2.25 2.25 0 0 1 10.75 13h-1.5A2.25 2.25 0 0 1 7 10.75v-1.5Z"/></svg>
function fmtBytes(b: number) {
  if (b > 1e9) return (b / 1e9).toFixed(1) + ' GB'
  if (b > 1e6) return (b / 1e6).toFixed(1) + ' MB'
  return (b / 1e3).toFixed(0) + ' KB'
}
function fmtDate(iso: string | null) {
  if (!iso) return '—'
  return new Date(iso).toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })
}
const statusCfg: Record<string,string> = {
  queued:  'bg-gray-100 text-gray-600',
  running: 'bg-blue-50 text-blue-700',
  done:    'bg-[#F4F6F1] text-[#4B6355]',
  failed:  'bg-red-50 text-red-600',
}
const pipelineLabel: Record<string,string> = {
  blob_detection: 'Object Detection', hough_lines: 'Line Detection',
}

// ── Stat card ─────────────────────────────────────────────────────────────────
function StatCard({ label, value, sub, color = 'text-[#4B6355]' }: {
  label: string; value: string | number; sub?: string; color?: string
}) {
  return (
    <div className="bg-white rounded-2xl p-5 border border-gray-100 shadow-sm">
      <p className="text-xs font-medium tracking-widest uppercase text-gray-400 mb-3">{label}</p>
      <p className={`text-3xl font-light tabular-nums ${color}`}>{value}</p>
      {sub && <p className="text-xs text-gray-400 mt-1">{sub}</p>}
    </div>
  )
}

// ── Tab: Overview ─────────────────────────────────────────────────────────────
function OverviewTab({ clerkId, api }: { clerkId: string; api: string }) {
  const [sys, setSys]         = useState<SystemStats | null>(null)
  const [modelStats, setModelStats] = useState<ModelStat[]>([])
  const [queue, setQueue]     = useState<AdminJob[]>([])
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    const h = { 'x-clerk-id': clerkId }
    Promise.all([
      fetch(`${api}/superadmin/system`,       { headers: h }).then(r => r.json()),
      fetch(`${api}/superadmin/stats/models`, { headers: h }).then(r => r.json()),
      fetch(`${api}/superadmin/jobs/queue`,   { headers: h }).then(r => r.json()),
    ]).then(([s, m, q]) => {
      setSys(s); setModelStats(m.models || []); setQueue(q.jobs || [])
    }).finally(() => setLoading(false))
  }, [clerkId, api])

  if (loading) return <div className="flex items-center gap-2 text-gray-400 py-8"><SpinIcon />Loading...</div>
  if (!sys) return null

  return (
    <div className="space-y-6">
      {/* System stats */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        <StatCard label="Users"   value={sys.users}   sub="registered" />
        <StatCard label="Images"  value={sys.images}  sub={fmtBytes(sys.total_storage_bytes)} />
        <StatCard label="Jobs"    value={sys.jobs}     sub={`${sys.running_jobs} running`} />
        <StatCard label="Ha ingested" value={sys.total_ha_ingested.toFixed(1)} sub="total" />
      </div>

      {/* Ha by model */}
      <div className="bg-white rounded-2xl border border-gray-100 shadow-sm p-6">
        <p className="text-xs font-medium tracking-widest uppercase text-gray-400 mb-4">Hectares processed by model</p>
        {modelStats.length === 0 ? (
          <p className="text-sm text-gray-300">No ML jobs run yet</p>
        ) : (
          <div className="space-y-3">
            {modelStats.map(m => {
              const maxHa = Math.max(...modelStats.map(x => x.total_ha_processed), 1)
              const pct   = Math.round((m.total_ha_processed / maxHa) * 100)
              return (
                <div key={m.id}>
                  <div className="flex items-center justify-between mb-1">
                    <span className="text-sm font-medium text-gray-700">{m.name}</span>
                    <div className="flex items-center gap-3">
                      <span className="text-xs text-gray-400">{m.done_jobs} jobs · {m.failed_jobs} failed</span>
                      <span className="text-sm font-semibold text-[#4B6355] tabular-nums w-20 text-right">
                        {m.total_ha_processed.toFixed(1)} ha
                      </span>
                    </div>
                  </div>
                  <div className="w-full bg-gray-100 rounded-full h-2">
                    <div className="h-2 bg-[#8FAE96] rounded-full transition-all" style={{ width: `${pct}%` }} />
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </div>

      {/* Active queue */}
      <div className="bg-white rounded-2xl border border-gray-100 shadow-sm p-6">
        <p className="text-xs font-medium tracking-widest uppercase text-gray-400 mb-4">
          Active queue <span className="text-gray-300 font-normal normal-case">({queue.length})</span>
        </p>
        {queue.length === 0 ? (
          <p className="text-sm text-gray-300">Queue is empty</p>
        ) : (
          <table className="w-full text-sm">
            <thead><tr className="border-b border-gray-100">
              {['User','Model','Status','Created'].map(h => (
                <th key={h} className="text-left pb-2 text-xs font-medium tracking-widest uppercase text-gray-400">{h}</th>
              ))}
            </tr></thead>
            <tbody>
              {queue.map(j => (
                <tr key={j.id} className="border-b border-gray-50">
                  <td className="py-2.5 text-gray-700">{j.email}</td>
                  <td className="py-2.5 text-gray-500">{j.model_name || j.type}</td>
                  <td className="py-2.5"><span className={`text-xs px-2 py-0.5 rounded-full font-medium ${statusCfg[j.status]}`}>{j.status}</span></td>
                  <td className="py-2.5 text-gray-400 text-xs">{fmtDate(j.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  )
}

// ── Tab: Models ───────────────────────────────────────────────────────────────
function ModelsTab({ clerkId, api }: { clerkId: string; api: string }) {
  const [models, setModels]       = useState<Model[]>([])
  const [loading, setLoading]     = useState(true)
  const [selected, setSelected]   = useState<Model | null>(null)
  const [saving, setSaving]       = useState(false)
  const [uploadKey, setUploadKey] = useState<string>('')
  const [uploading, setUploading] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)
  const h = { 'x-clerk-id': clerkId }

  const fetchModels = useCallback(() => {
    fetch(`${api}/superadmin/models`, { headers: h })
      .then(r => r.json()).then(d => setModels(d.models || []))
      .finally(() => setLoading(false))
  }, [clerkId, api])

  useEffect(() => { fetchModels() }, [fetchModels])

  // Product Card fields — list-type ones are edited as one item per line
  // and joined/split on save/load; every other field is plain text.
  const CARD_LIST_FIELDS = new Set(['industries', 'use_cases', 'metrics_delivered', 'known_limitations'])
  const CARD_SECTIONS: { section: string; fields: { key: string; label: string; rows?: number; placeholder?: string }[] }[] = [
    { section: 'Positioning', fields: [
      { key: 'product_name', label: 'Product name (commercial)' },
      { key: 'value_prop', label: 'One-line value proposition' },
      { key: 'industries', label: 'Industries (one per line)', rows: 3 },
      { key: 'target_user', label: 'Target user / buyer' },
    ]},
    { section: 'Value & use cases', fields: [
      { key: 'problem_solved', label: 'Problem solved', rows: 2 },
      { key: 'business_value', label: 'Business value', rows: 2 },
      { key: 'why_use_it', label: 'Why use it (vs. manual/GIS)', rows: 2 },
      { key: 'use_cases', label: 'Use cases (one per line)', rows: 3 },
    ]},
    { section: 'Functionality', fields: [
      { key: 'what_it_does', label: 'What it does', rows: 3 },
      { key: 'what_it_does_not', label: 'What it does NOT do', rows: 2 },
    ]},
    { section: 'Inputs', fields: [
      { key: 'required_inputs', label: 'Required inputs' },
      { key: 'input_quality_requirements', label: 'Input quality requirements', rows: 2 },
      { key: 'preflight_check', label: 'Pre-flight quality check' },
    ]},
    { section: 'Processing & outputs', fields: [
      { key: 'processing_method', label: 'Processing method (no unnecessary IP detail)', rows: 3 },
      { key: 'outputs_detail', label: 'Outputs (formats/detail)', rows: 2 },
      { key: 'metrics_delivered', label: 'Metrics delivered (one per line)', rows: 3 },
    ]},
    { section: 'Accuracy & QA', fields: [
      { key: 'accuracy_performance', label: 'Accuracy / performance', rows: 3 },
      { key: 'validation_method', label: 'Validation method', rows: 2 },
      { key: 'confidence_qa', label: 'Confidence / QA approach', rows: 2 },
    ]},
    { section: 'Limitations & fit', fields: [
      { key: 'known_limitations', label: 'Known limitations (one per line)', rows: 3 },
      { key: 'recommended_conditions', label: 'Recommended conditions', rows: 2 },
      { key: 'unsupported_conditions', label: 'Unsupported conditions', rows: 2 },
    ]},
    { section: 'Scale & delivery', fields: [
      { key: 'scale_performance', label: 'Scale & performance', rows: 2 },
      { key: 'delivery_integration', label: 'Delivery & integration', rows: 2 },
      { key: 'data_security_ownership', label: 'Data security & ownership', rows: 2 },
    ]},
    { section: 'Commercial', fields: [
      { key: 'commercial_model', label: 'Commercial model', rows: 2 },
      { key: 'proof_example', label: 'Proof / example caption' },
      { key: 'upgrade_path', label: 'Upgrade path', rows: 2 },
    ]},
  ]
  const EMPTY_CARD: Record<string, string> = Object.fromEntries(
    CARD_SECTIONS.flatMap(s => s.fields.map(f => [f.key, '']))
  )

  // Form state (edit-only — models are created via the models/ folder + DB flow, not this panel)
  const [form, setForm] = useState({
    name: '', slug: '', description: '', pipeline_type: 'blob_detection',
    version: '1.0', output_types: '["raster_cog","geojson","shapefile"]',
    inference_config: '{}', phase2_config: '{}', required_vector_input: '',
    required_gsd_cm: '', image_type_note: '',
  })
  const [card, setCard] = useState<Record<string, string>>(EMPTY_CARD)

  function openEdit(m: Model) {
    setSelected(m)
    setForm({
      name: m.name, slug: m.slug, description: m.description,
      pipeline_type: m.pipeline_type, version: m.version,
      output_types: JSON.stringify(m.output_types || []),
      inference_config: JSON.stringify(m.inference_config || {}, null, 2),
      phase2_config: JSON.stringify(m.phase2_config || {}, null, 2),
      required_vector_input: m.required_vector_input ? JSON.stringify(m.required_vector_input, null, 2) : '',
      required_gsd_cm: m.required_gsd_cm != null ? String(m.required_gsd_cm) : '',
      image_type_note: m.image_type_note || '',
    })
    const savedCard = (m.product_card || {}) as Record<string, unknown>
    const nextCard = { ...EMPTY_CARD }
    for (const key of Object.keys(EMPTY_CARD)) {
      const val = savedCard[key]
      if (Array.isArray(val)) nextCard[key] = val.join('\n')
      else if (typeof val === 'string') nextCard[key] = val
    }
    setCard(nextCard)
  }

  async function handleSave() {
    if (!selected) return
    setSaving(true)
    try {
      const product_card: Record<string, string | string[]> = {}
      for (const key of Object.keys(card)) {
        if (!card[key].trim()) continue
        product_card[key] = CARD_LIST_FIELDS.has(key)
          ? card[key].split('\n').map(s => s.trim()).filter(Boolean)
          : card[key].trim()
      }
      const body = {
        ...form,
        output_types: JSON.parse(form.output_types),
        inference_config: JSON.parse(form.inference_config),
        phase2_config: JSON.parse(form.phase2_config),
        required_vector_input: form.required_vector_input.trim() ? JSON.parse(form.required_vector_input) : null,
        required_gsd_cm: form.required_gsd_cm.trim() ? Number(form.required_gsd_cm) : null,
        product_card,
      }
      const url    = `${api}/superadmin/models/${selected.id}`
      const method = 'PUT'
      await fetch(url, { method, headers: { ...h, 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      setSelected(null); fetchModels()
    } catch (e) { alert('Save failed: ' + e) }
    finally { setSaving(false) }
  }

  async function handleToggleActive(m: Model) {
    await fetch(`${api}/superadmin/models/${m.id}`, {
      method: 'PUT', headers: { ...h, 'Content-Type': 'application/json' },
      body: JSON.stringify({ is_active: !m.is_active }),
    })
    fetchModels()
  }

  async function handleToggleFree(m: Model) {
    await fetch(`${api}/superadmin/models/${m.id}`, {
      method: 'PUT', headers: { ...h, 'Content-Type': 'application/json' },
      body: JSON.stringify({ is_free: !m.is_free }),
    })
    fetchModels()
  }

  // is_public controls whether a model appears in the catalog at all —
  // false means "custom": still assignable and runnable via per-user
  // grants, just never listed for anyone browsing.
  async function handleTogglePublic(m: Model) {
    await fetch(`${api}/superadmin/models/${m.id}`, {
      method: 'PUT', headers: { ...h, 'Content-Type': 'application/json' },
      body: JSON.stringify({ is_public: !m.is_public }),
    })
    fetchModels()
  }

  async function handleArtifactUpload(modelId: string, file: File, key: string) {
    setUploading(true)
    try {
      const r = await fetch(`${api}/superadmin/models/${modelId}/artifacts/upload-url?artifact_key=${key}&filename=${file.name}`, { headers: h })
      const { url, gcs_path } = await r.json()
      await fetch(url, { method: 'PUT', headers: { 'Content-Type': 'application/octet-stream' }, body: file })
      await fetch(`${api}/superadmin/models/${modelId}/artifacts/confirm`, {
        method: 'POST', headers: { ...h, 'Content-Type': 'application/json' },
        body: JSON.stringify({ artifact_key: key, gcs_path, file_size: file.size }),
      })
      fetchModels()
      // Refresh selected model artifacts
      if (selected?.id === modelId) {
        const d = await fetch(`${api}/superadmin/models/${modelId}`, { headers: h }).then(r => r.json())
        setSelected(d)
      }
    } catch (e) { alert('Upload failed: ' + e) }
    finally { setUploading(false) }
  }

  async function handleDeleteArtifact(modelId: string, key: string) {
    if (!confirm(`Delete artifact "${key}"?`)) return
    await fetch(`${api}/superadmin/models/${modelId}/artifacts/${key}`, { method: 'DELETE', headers: h })
    fetchModels()
  }

  if (loading) return <div className="flex items-center gap-2 text-gray-400 py-8"><SpinIcon />Loading...</div>

  return (
    <div className="space-y-4">
      {/* Model list */}
      <div className="bg-white rounded-2xl border border-gray-100 shadow-sm overflow-hidden">
        <table className="w-full text-sm">
          <thead><tr className="border-b border-gray-100 bg-gray-50/60">
            {['Name','Pipeline','Version','Users','Jobs','Artifacts','Access','Status','Actions'].map(h => (
              <th key={h} className="text-left px-4 py-3 text-xs font-medium tracking-widest uppercase text-gray-400">{h}</th>
            ))}
          </tr></thead>
          <tbody>
            {models.map(m => (
              <tr key={m.id} className="border-b border-gray-50 hover:bg-gray-50/50 transition-colors">
                <td className="px-4 py-3">
                  <p className="font-medium text-gray-900 text-sm">{m.name}</p>
                  <p className="text-xs text-gray-400 font-mono">{m.slug}</p>
                </td>
                <td className="px-4 py-3 text-xs text-gray-500">{pipelineLabel[m.pipeline_type] || m.pipeline_type}</td>
                <td className="px-4 py-3 text-xs text-gray-500 font-mono">{m.version}</td>
                <td className="px-4 py-3 text-xs text-gray-500">{m.user_count}</td>
                <td className="px-4 py-3 text-xs text-gray-500">{m.job_count}</td>
                <td className="px-4 py-3">
                  <span className={`text-xs px-2 py-0.5 rounded-full font-medium ${m.artifact_count >= 3 ? 'bg-[#F4F6F1] text-[#4B6355]' : 'bg-amber-50 text-amber-600'}`}>
                    {m.artifact_count >= 3 ? `${m.artifact_count} artifacts` : `${m.artifact_count}/3`}
                  </span>
                </td>
                <td className="px-4 py-3">
                  <div className="flex items-center gap-1.5">
                    <button onClick={() => handleToggleFree(m)} title="Click to toggle Free/Pro"
                      className={`text-xs px-2 py-1 rounded-full font-medium transition-colors ${m.is_free ? 'bg-[#F4F6F1] text-[#4B6355] hover:bg-amber-50 hover:text-amber-600' : 'bg-amber-50 text-amber-600 hover:bg-[#F4F6F1] hover:text-[#4B6355]'}`}>
                      {m.is_free ? 'Free' : 'Pro'}
                    </button>
                    <button onClick={() => handleTogglePublic(m)} title="Public models appear in the catalog. Custom models are hidden — only assigned users can see and run them."
                      className={`text-xs px-2 py-1 rounded-full font-medium transition-colors ${m.is_public ? 'bg-gray-100 text-gray-500 hover:bg-violet-50 hover:text-violet-600' : 'bg-violet-50 text-violet-600 hover:bg-gray-100 hover:text-gray-500'}`}>
                      {m.is_public ? 'Public' : 'Custom'}
                    </button>
                  </div>
                </td>
                <td className="px-4 py-3">
                  <button onClick={() => handleToggleActive(m)}
                    className={`text-xs px-2.5 py-1 rounded-full font-medium transition-colors ${m.is_active ? 'bg-[#F4F6F1] text-[#4B6355] hover:bg-red-50 hover:text-red-600' : 'bg-gray-100 text-gray-500 hover:bg-[#F4F6F1] hover:text-[#4B6355]'}`}>
                    {m.is_active ? 'Active' : 'Inactive'}
                  </button>
                </td>
                <td className="px-4 py-3">
                  <button onClick={() => openEdit(m)}
                    className="inline-flex items-center gap-1 px-2 py-1.5 text-xs text-[#4B6355] hover:bg-[#F4F6F1] rounded-lg transition-colors">
                    <EditIcon />Edit
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Edit form modal — models are only created via the models/ folder + DB flow */}
      {selected && (
        <div className="fixed inset-0 bg-black/30 flex items-start justify-center z-50 backdrop-blur-sm pt-10 pb-10 overflow-y-auto">
          <div className="bg-white rounded-2xl w-full max-w-2xl shadow-2xl border border-gray-100 mx-4">
            <div className="flex items-center justify-between px-6 py-4 border-b border-gray-100">
              <h2 className="text-base font-semibold text-[#1C1C1C]">
                Edit — {selected.name}
              </h2>
              <button onClick={() => setSelected(null)}
                className="text-gray-400 hover:text-gray-600 transition-colors"><XIcon /></button>
            </div>

            <div className="px-6 py-5 space-y-4">
              <div className="grid grid-cols-2 gap-4">
                {[
                  { key: 'name', label: 'Name' },
                  { key: 'slug', label: 'Slug' },
                  { key: 'version', label: 'Version' },
                ].map(f => (
                  <div key={f.key} className={f.key === 'name' ? 'col-span-2' : ''}>
                    <label className="text-xs font-medium text-gray-500 block mb-1">{f.label}</label>
                    <input value={form[f.key as keyof typeof form]}
                      onChange={e => setForm(p => ({ ...p, [f.key]: e.target.value }))}
                      className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-[#8FAE96] transition-all" />
                  </div>
                ))}
                <div>
                  <label className="text-xs font-medium text-gray-500 block mb-1">Pipeline type</label>
                  <select value={form.pipeline_type} onChange={e => setForm(p => ({ ...p, pipeline_type: e.target.value }))}
                    className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-[#8FAE96] transition-all">
                    <option value="blob_detection">blob_detection</option>
                    <option value="hough_lines">hough_lines</option>
                    <option value="landcover_segmentation">landcover_segmentation</option>
                    <option value="vegetation_gaps">vegetation_gaps</option>
                    <option value="crop_rows">crop_rows</option>
                    <option value="change_detection">change_detection</option>
                    <option value="stand_delineation">stand_delineation</option>
                  </select>
                </div>
              </div>

              <div>
                <label className="text-xs font-medium text-gray-500 block mb-1">Description</label>
                <textarea value={form.description} rows={2}
                  onChange={e => setForm(p => ({ ...p, description: e.target.value }))}
                  className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-[#8FAE96] transition-all resize-none" />
              </div>

              <div className="grid grid-cols-2 gap-4">
                <div>
                  <label className="text-xs font-medium text-gray-500 block mb-1">Required GSD (cm/px)</label>
                  <input type="number" step="0.1" value={form.required_gsd_cm}
                    placeholder="e.g. 10 — empty if not resolution-sensitive"
                    onChange={e => setForm(p => ({ ...p, required_gsd_cm: e.target.value }))}
                    className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-[#8FAE96] transition-all" />
                </div>
                <div>
                  <label className="text-xs font-medium text-gray-500 block mb-1">Image type note</label>
                  <input value={form.image_type_note}
                    placeholder="e.g. RGB drone orthomosaic"
                    onChange={e => setForm(p => ({ ...p, image_type_note: e.target.value }))}
                    className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-[#8FAE96] transition-all" />
                </div>
              </div>
              <p className="text-xs text-gray-300 -mt-3">
                Shown on the Landing page and the model Run selector. Images off-GSD by more
                than 5% are auto-resampled before processing (see required_vector_input note below
                for shape inputs).
              </p>

              <div>
                <label className="text-xs font-medium text-gray-500 block mb-1">Output types (JSON array)</label>
                <input value={form.output_types} onChange={e => setForm(p => ({ ...p, output_types: e.target.value }))}
                  className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm font-mono focus:outline-none focus:border-[#8FAE96] transition-all" />
              </div>

              {[
                { key: 'inference_config', label: 'inference_config (JSON)' },
                { key: 'phase2_config',    label: 'phase2_config (JSON)' },
              ].map(f => (
                <div key={f.key}>
                  <label className="text-xs font-medium text-gray-500 block mb-1">{f.label}</label>
                  <textarea value={form[f.key as keyof typeof form]} rows={4}
                    onChange={e => setForm(p => ({ ...p, [f.key]: e.target.value }))}
                    className="w-full border border-gray-200 rounded-xl px-3 py-2 text-xs font-mono focus:outline-none focus:border-[#8FAE96] transition-all resize-none" />
                </div>
              ))}

              <div>
                <label className="text-xs font-medium text-gray-500 block mb-1">
                  required_vector_input (JSON, empty = not required)
                </label>
                <p className="text-xs text-gray-300 mb-1.5">
                  Set this when the model needs a specific vector as a real input (not just an optional AOI
                  crop) — e.g. {'{"label": "Shapefile de rodales", "help_text": "...", "required_fields": ["RODAL"]}'}.
                  The Run form will show it as a required field instead of the generic optional AOI picker.
                </p>
                <textarea value={form.required_vector_input} rows={3}
                  placeholder="(leave empty — this model doesn't require a specific vector input)"
                  onChange={e => setForm(p => ({ ...p, required_vector_input: e.target.value }))}
                  className="w-full border border-gray-200 rounded-xl px-3 py-2 text-xs font-mono focus:outline-none focus:border-[#8FAE96] transition-all resize-none" />
              </div>

              {/* Product Card — shown on the public model page + catalog */}
              <div className="pt-2 border-t border-gray-100">
                <p className="text-sm font-semibold text-[#223027] mb-1">Product Card</p>
                <p className="text-xs text-gray-400 mb-4">
                  Structured commercial/technical content shown on this model&apos;s public page and description.
                  Leave any field empty to hide that section on the public page.
                </p>
                <div className="space-y-5">
                  {CARD_SECTIONS.map(sec => (
                    <div key={sec.section}>
                      <p className="text-[11px] font-semibold tracking-widest uppercase text-[#8FAE96] mb-2">{sec.section}</p>
                      <div className="space-y-3">
                        {sec.fields.map(f => (
                          <div key={f.key}>
                            <label className="text-xs font-medium text-gray-500 block mb-1">{f.label}</label>
                            {f.rows ? (
                              <textarea value={card[f.key]} rows={f.rows}
                                onChange={e => setCard(p => ({ ...p, [f.key]: e.target.value }))}
                                className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-[#8FAE96] transition-all resize-none" />
                            ) : (
                              <input value={card[f.key]}
                                onChange={e => setCard(p => ({ ...p, [f.key]: e.target.value }))}
                                className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-[#8FAE96] transition-all" />
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              {/* Artifacts section — only for existing models */}
              {selected && (
                <div>
                  <p className="text-xs font-medium text-gray-500 mb-2">Artifacts</p>
                  <div className="space-y-2 mb-3">
                    {(selected.artifacts || []).map(a => (
                      <div key={a.artifact_key} className="flex items-center justify-between px-3 py-2 bg-gray-50 rounded-xl border border-gray-100">
                        <div>
                          <span className="text-xs font-mono font-medium text-gray-700">{a.artifact_key}</span>
                          <span className="text-xs text-gray-400 ml-2">{fmtBytes(a.file_size_bytes)}</span>
                          <span className="text-xs text-gray-300 ml-2">{fmtDate(a.uploaded_at)}</span>
                        </div>
                        <button onClick={() => handleDeleteArtifact(selected.id, a.artifact_key)}
                          className="text-gray-400 hover:text-red-500 transition-colors"><TrashIcon /></button>
                      </div>
                    ))}
                    {(selected.artifacts || []).length === 0 && (
                      <p className="text-xs text-gray-300">No artifacts uploaded yet</p>
                    )}
                  </div>
                  {/* Upload new artifact */}
                  <div className="flex gap-2">
                    <select value={uploadKey} onChange={e => setUploadKey(e.target.value)}
                      className="border border-gray-200 rounded-xl px-3 py-2 text-xs focus:outline-none focus:border-[#8FAE96] transition-all">
                      <option value="">Select artifact...</option>
                      <option value="weights">weights (.h5 — Keras models)</option>
                      <option value="weights_pth">weights_pth (.pth — PyTorch models)</option>
                      <option value="means">means (.npy)</option>
                      <option value="stds">stds (.npy)</option>
                      <option value="sample_image_small">sample image — small (catalog thumbnail)</option>
                      <option value="sample_image_large">sample image — large (model detail page)</option>
                    </select>
                    <button onClick={() => uploadKey && fileRef.current?.click()}
                      disabled={!uploadKey || uploading}
                      className="inline-flex items-center gap-1.5 px-3 py-2 text-xs bg-[#4B6355] text-white rounded-xl hover:bg-[#405448] transition-colors disabled:opacity-50">
                      {uploading ? <><SpinIcon />Uploading...</> : <><UploadIcon />Upload</>}
                    </button>
                    <input ref={fileRef} type="file" className="hidden"
                      onChange={e => {
                        const f = e.target.files?.[0]
                        if (f && selected && uploadKey) handleArtifactUpload(selected.id, f, uploadKey)
                        if (fileRef.current) fileRef.current.value = ''
                      }} />
                  </div>
                </div>
              )}
            </div>

            <div className="flex gap-2 px-6 pb-5">
              <button onClick={handleSave} disabled={saving}
                className="flex-1 bg-[#4B6355] text-white py-2.5 rounded-xl text-sm font-medium hover:bg-[#405448] transition-colors disabled:opacity-50 shadow-sm">
                {saving ? 'Saving...' : 'Save changes'}
              </button>
              <button onClick={() => setSelected(null)}
                className="flex-1 border border-gray-200 text-gray-600 py-2.5 rounded-xl text-sm hover:bg-gray-50 transition-colors">
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

// ── Tab: Users ────────────────────────────────────────────────────────────────
function UsersTab({ clerkId, api }: { clerkId: string; api: string }) {
  const [users, setUsers]           = useState<User[]>([])
  const [models, setModels]         = useState<Model[]>([])
  const [selected, setSelected]     = useState<UserDetail | null>(null)
  const [loading, setLoading]       = useState(true)
  const [loadingDetail, setLoadingDetail] = useState(false)
  const [loadingUserId, setLoadingUserId]   = useState<string | null>(null)
  const [expirationEdit, setExpirationEdit] = useState('')
  const [savingExpiration, setSavingExpiration] = useState(false)
  const [limitsEdit, setLimitsEdit] = useState({ storage: '', jobs: '' })
  const [savingLimits, setSavingLimits] = useState(false)
  const [savingFeatures, setSavingFeatures] = useState(false)
  const [savingTier, setSavingTier] = useState(false)
  const [confirmModal, setConfirmModal] = useState<{ title: string; body: string; confirmLabel: string; danger?: boolean; onConfirm: () => void } | null>(null)
  const [deleteModalUser, setDeleteModalUser] = useState<UserDetail | null>(null)
  const [deleteTyped, setDeleteTyped] = useState('')
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(1)
  const USERS_PAGE_SIZE = 20
  const h = { 'x-clerk-id': clerkId }

  useEffect(() => {
    Promise.all([
      fetch(`${api}/superadmin/users`,  { headers: h }).then(r => r.json()),
      fetch(`${api}/superadmin/models`, { headers: h }).then(r => r.json()),
    ]).then(([u, m]) => { setUsers(u.users || []); setModels(m.models || []) })
    .finally(() => setLoading(false))
  }, [clerkId, api])

  async function toggleUser(u: User) {
    if (selected?.clerk_id === u.clerk_id) { setSelected(null); return }
    setSelected(null)
    setLoadingDetail(true)
    setLoadingUserId(u.clerk_id)
    const d = await fetch(`${api}/superadmin/users/${u.clerk_id}`, { headers: h }).then(r => r.json())
    setSelected(d)
    setExpirationEdit(d.plan_expires_at || '')
    setLimitsEdit({
      storage: d.storage_limit_gb_override != null ? String(d.storage_limit_gb_override) : '',
      jobs: d.weekly_job_limit_override != null ? String(d.weekly_job_limit_override) : '',
    })
    setLoadingDetail(false)
    setLoadingUserId(null)
  }

  async function toggleModel(user: UserDetail, modelId: string, hasAccess: boolean) {
    if (hasAccess) {
      await fetch(`${api}/superadmin/users/${user.clerk_id}/models/${modelId}?user_id=${user.id}`, { method: 'DELETE', headers: h })
    } else {
      await fetch(`${api}/superadmin/users/${user.clerk_id}/models/${modelId}`, {
        method: 'POST', headers: { ...h, 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: user.id }),
      })
    }
    const d = await fetch(`${api}/superadmin/users/${user.clerk_id}`, { headers: h }).then(r => r.json())
    setSelected(d)
    // Refresh list
    const ul = await fetch(`${api}/superadmin/users`, { headers: h }).then(r => r.json())
    setUsers(ul.users || [])
  }

  function askToggleSuperadmin(user: UserDetail) {
    setConfirmModal({
      title: user.is_superadmin ? 'Remove superadmin' : 'Grant superadmin',
      body: `${user.is_superadmin ? 'Remove' : 'Grant'} superadmin access for ${user.email}?`,
      confirmLabel: user.is_superadmin ? 'Remove access' : 'Grant access',
      danger: user.is_superadmin,
      onConfirm: async () => {
        await fetch(`${api}/superadmin/users/${user.clerk_id}/superadmin`, {
          method: 'PUT', headers: { ...h, 'Content-Type': 'application/json' },
          body: JSON.stringify({ is_superadmin: !user.is_superadmin }),
        })
        const d = await fetch(`${api}/superadmin/users/${user.clerk_id}`, { headers: h }).then(r => r.json())
        setSelected(d)
        setConfirmModal(null)
      },
    })
  }

  async function confirmDeleteAccount() {
    if (!deleteModalUser || deleteTyped !== deleteModalUser.email) return
    const res = await fetch(`${api}/superadmin/users/${deleteModalUser.clerk_id}`, { method: 'DELETE', headers: h })
      .then(r => r.json()).catch(() => null)
    setSelected(null)
    setDeleteModalUser(null)
    setDeleteTyped('')
    const ul = await fetch(`${api}/superadmin/users`, { headers: h }).then(r => r.json())
    setUsers(ul.users || [])
    if (res && res.clerk_user_deleted === false) {
      alert('Data was deleted, but removing the user from Clerk failed — check the Clerk dashboard and remove them manually if needed.')
    }
  }

  async function setTier(user: UserDetail, tier: string) {
    setSavingTier(true)
    try {
      await fetch(`${api}/superadmin/users/${user.clerk_id}/plan`, {
        method: 'PUT', headers: { ...h, 'Content-Type': 'application/json' },
        body: JSON.stringify({ tier }),
      })
      const d = await fetch(`${api}/superadmin/users/${user.clerk_id}`, { headers: h }).then(r => r.json())
      setSelected(d)
      const ul = await fetch(`${api}/superadmin/users`, { headers: h }).then(r => r.json())
      setUsers(ul.users || [])
    } finally { setSavingTier(false) }
  }

  async function savePlanExpiration(user: UserDetail, dateStr: string) {
    setSavingExpiration(true)
    try {
      await fetch(`${api}/superadmin/users/${user.clerk_id}/plan-expiration`, {
        method: 'PUT', headers: { ...h, 'Content-Type': 'application/json' },
        body: JSON.stringify({ plan_expires_at: dateStr || null }),
      })
      const d = await fetch(`${api}/superadmin/users/${user.clerk_id}`, { headers: h }).then(r => r.json())
      setSelected(d)
      setExpirationEdit(d.plan_expires_at || '')
    } finally { setSavingExpiration(false) }
  }

  async function saveLimits(user: UserDetail) {
    setSavingLimits(true)
    try {
      await fetch(`${api}/superadmin/users/${user.clerk_id}/limits`, {
        method: 'PUT', headers: { ...h, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          storage_limit_gb: limitsEdit.storage.trim() === '' ? null : Number(limitsEdit.storage),
          weekly_job_limit: limitsEdit.jobs.trim() === '' ? null : Number(limitsEdit.jobs),
        }),
      })
      const d = await fetch(`${api}/superadmin/users/${user.clerk_id}`, { headers: h }).then(r => r.json())
      setSelected(d)
      setLimitsEdit({
        storage: d.storage_limit_gb_override != null ? String(d.storage_limit_gb_override) : '',
        jobs: d.weekly_job_limit_override != null ? String(d.weekly_job_limit_override) : '',
      })
    } finally { setSavingLimits(false) }
  }

  async function saveFeatures(user: UserDetail, field: 'teams_enabled' | 'aliases_enabled', value: boolean | null) {
    setSavingFeatures(true)
    try {
      await fetch(`${api}/superadmin/users/${user.clerk_id}/features`, {
        method: 'PUT', headers: { ...h, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          teams_enabled: field === 'teams_enabled' ? value : user.teams_enabled_override,
          aliases_enabled: field === 'aliases_enabled' ? value : user.aliases_enabled_override,
        }),
      })
      const d = await fetch(`${api}/superadmin/users/${user.clerk_id}`, { headers: h }).then(r => r.json())
      setSelected(d)
    } finally { setSavingFeatures(false) }
  }

  if (loading) return <div className="flex items-center gap-2 text-gray-400 py-8"><SpinIcon />Loading...</div>

  const q = search.trim().toLowerCase()
  const filteredUsers = q
    ? users.filter(u => u.email.toLowerCase().includes(q) || u.username?.toLowerCase().includes(q))
    : users
  const totalPages = Math.max(1, Math.ceil(filteredUsers.length / USERS_PAGE_SIZE))
  const curPage = Math.min(page, totalPages)
  const pagedUsers = filteredUsers.slice((curPage - 1) * USERS_PAGE_SIZE, curPage * USERS_PAGE_SIZE)

  return (
    <div className="space-y-3">
      <div className="relative max-w-xs">
        <div className="absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-300"><SearchIcon /></div>
        <input value={search} onChange={e => { setSearch(e.target.value); setPage(1) }}
          placeholder="Search by email or username..."
          className="pl-8 pr-3 py-2 text-sm border border-gray-200 rounded-xl w-full focus:outline-none focus:border-[#8FAE96]" />
      </div>

      <div className="bg-white rounded-2xl border border-gray-100 shadow-sm overflow-hidden">
        <table className="w-full text-sm">
          <thead><tr className="border-b border-gray-100 bg-gray-50/60">
            {['User','Images','Jobs','Storage',''].map(h => (
              <th key={h} className="text-left px-4 py-3 text-xs font-medium tracking-widest uppercase text-gray-400">{h}</th>
            ))}
          </tr></thead>
          <tbody>
            {pagedUsers.length === 0 ? (
              <tr><td colSpan={5} className="px-4 py-8 text-center text-sm text-gray-300">No users found</td></tr>
            ) : pagedUsers.map(u => {
              const isOpen = selected?.id === u.id
              return (
              <Fragment key={u.id}>
              <tr className={`border-b border-gray-50 hover:bg-[#F4F9F9] transition-colors cursor-pointer ${isOpen ? 'bg-[#F4F6F1]' : ''}`}
                onClick={() => toggleUser(u)}>
                <td className="px-4 py-3">
                  <p className="font-medium text-gray-900 text-sm truncate max-w-[150px]">{u.email}</p>
                  <div className="flex items-center gap-1.5 mt-0.5 flex-wrap">
                    {u.is_superadmin && <span className="text-xs px-1.5 py-0.5 rounded-full bg-amber-50 text-amber-600 font-medium">admin</span>}
                    <span className={`text-xs px-1.5 py-0.5 rounded-full font-medium border ${tierClass[u.plan]}`}>{tierLabel[u.plan] || u.plan}</span>
                    {u.team_name && <span className="text-xs px-1.5 py-0.5 rounded-full bg-blue-50 text-blue-500 font-medium">team</span>}
                    <span className="text-xs text-gray-400">{u.username}</span>
                  </div>
                </td>
                <td className="px-4 py-3 text-xs text-gray-500">{u.image_count}</td>
                <td className="px-4 py-3 text-xs text-gray-500">{u.job_count}</td>
                <td className="px-4 py-3 text-xs text-gray-500">{fmtBytes(u.storage_bytes)}</td>
                <td className="px-4 py-3 text-xs text-[#8FAE96]">{isOpen ? 'Hide ↑' : 'View ↓'}</td>
              </tr>
              {isOpen && (
                <tr>
                  <td colSpan={5} className="p-0 bg-gray-50/60">
                    <div className="p-4">
        {loadingUserId === u.clerk_id && loadingDetail && <div className="flex items-center gap-2 text-gray-400 py-8 px-4"><SpinIcon />Loading...</div>}
        {!(loadingUserId === u.clerk_id && loadingDetail) && selected && (
          <div className="space-y-3">
            {/* Info */}
            <div className="bg-white rounded-2xl border border-gray-100 shadow-sm p-5">
              <div className="flex items-start justify-between mb-3">
                <div>
                  <div className="flex items-center gap-2 flex-wrap">
                    <p className="font-semibold text-gray-900">{selected.email}</p>
                    {selected.is_organization && <span className="text-xs px-1.5 py-0.5 rounded-full bg-blue-50 text-blue-500 font-medium">Team</span>}
                  </div>
                  <p className="text-xs text-gray-400 mt-0.5">Joined {fmtDate(selected.created_at)}</p>
                </div>
                <button onClick={() => askToggleSuperadmin(selected)}
                  className={`text-xs px-2.5 py-1 rounded-full font-medium border transition-colors ${
                    selected.is_superadmin
                      ? 'bg-amber-50 text-amber-600 border-amber-200 hover:bg-red-50 hover:text-red-600 hover:border-red-200'
                      : 'bg-gray-100 text-gray-500 border-gray-200 hover:bg-amber-50 hover:text-amber-600 hover:border-amber-200'
                  }`}>
                  {selected.is_superadmin ? '⚡ Superadmin' : 'Make admin'}
                </button>
              </div>
              <div className="flex items-center gap-2 mb-3">
                <span className="text-xs text-gray-400 flex-shrink-0">Tier</span>
                <select value={selected.account_plan} disabled={savingTier}
                  onChange={e => setTier(selected, e.target.value)}
                  className={`text-xs font-medium px-2.5 py-1.5 rounded-lg border cursor-pointer disabled:opacity-50 ${tierClass[selected.account_plan] || 'border-gray-200'}`}>
                  <option value="basic">Basic</option>
                  <option value="pro">Pro</option>
                  <option value="custom">Custom</option>
                </select>
                {savingTier && <SpinIcon />}
              </div>
              <div className="flex items-center gap-2 mb-3 bg-gray-50 rounded-xl px-3 py-2">
                <span className="text-xs text-gray-400 flex-shrink-0">Plan expires</span>
                <input type="date" value={expirationEdit}
                  onChange={e => setExpirationEdit(e.target.value)}
                  className="text-xs border border-gray-200 rounded-lg px-2 py-1 bg-white focus:outline-none focus:border-[#8FAE96]" />
                <button onClick={() => savePlanExpiration(selected, expirationEdit)}
                  disabled={savingExpiration || expirationEdit === (selected.plan_expires_at || '')}
                  className="text-xs px-2.5 py-1 rounded-lg bg-[#4B6355] text-white font-medium disabled:opacity-40 hover:bg-[#405448] transition-colors">
                  {savingExpiration ? '...' : 'Save'}
                </button>
                {selected.plan_expires_at && (
                  <button onClick={() => { setExpirationEdit(''); savePlanExpiration(selected, '') }}
                    disabled={savingExpiration}
                    className="text-xs text-gray-400 hover:text-red-500 transition-colors ml-auto flex-shrink-0">
                    Clear
                  </button>
                )}
              </div>
              <div className="flex items-center gap-2 mb-3 bg-gray-50 rounded-xl px-3 py-2 flex-wrap">
                <span className="text-xs text-gray-400 flex-shrink-0">Custom limits</span>
                <input type="number" min="0" placeholder={selected.tier_storage_limit_gb != null ? `${selected.tier_storage_limit_gb} GB (tier)` : 'unlimited'}
                  value={limitsEdit.storage} onChange={e => setLimitsEdit(v => ({ ...v, storage: e.target.value }))}
                  className="text-xs border border-gray-200 rounded-lg px-2 py-1 bg-white w-32 focus:outline-none focus:border-[#8FAE96]" />
                <span className="text-xs text-gray-300">GB storage</span>
                <input type="number" min="0" placeholder={selected.tier_weekly_job_limit != null ? `${selected.tier_weekly_job_limit} (tier)` : 'unlimited'}
                  value={limitsEdit.jobs} onChange={e => setLimitsEdit(v => ({ ...v, jobs: e.target.value }))}
                  className="text-xs border border-gray-200 rounded-lg px-2 py-1 bg-white w-24 focus:outline-none focus:border-[#8FAE96]" />
                <span className="text-xs text-gray-300">jobs/week</span>
                <button onClick={() => saveLimits(selected)} disabled={savingLimits}
                  className="text-xs px-2.5 py-1 rounded-lg bg-[#4B6355] text-white font-medium disabled:opacity-40 hover:bg-[#405448] transition-colors ml-auto">
                  {savingLimits ? '...' : 'Save'}
                </button>
              </div>
              <div className="flex items-center gap-4 mb-3 bg-gray-50 rounded-xl px-3 py-2 flex-wrap">
                <span className="text-xs text-gray-400 flex-shrink-0">Features</span>
                {([
                  { key: 'teams_enabled' as const, label: 'Teams', override: selected.teams_enabled_override },
                  { key: 'aliases_enabled' as const, label: 'Share account', override: selected.aliases_enabled_override },
                ]).map(f => (
                  <div key={f.key} className="flex items-center gap-1.5">
                    <span className="text-xs text-gray-500">{f.label}</span>
                    <div className="flex rounded-lg border border-gray-200 overflow-hidden">
                      {([
                        { v: null, label: 'Default' },
                        { v: true, label: 'On' },
                        { v: false, label: 'Off' },
                      ]).map(opt => (
                        <button key={String(opt.v)} disabled={savingFeatures}
                          onClick={() => saveFeatures(selected, f.key, opt.v)}
                          className={`text-xs px-2 py-1 disabled:opacity-40 transition-colors ${
                            f.override === opt.v
                              ? 'bg-[#4B6355] text-white'
                              : 'bg-white text-gray-500 hover:bg-gray-100'
                          }`}>
                          {opt.label}
                        </button>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
              <p className="text-xs text-gray-300 mb-1.5">This user's own activity</p>
              <div className="grid grid-cols-3 gap-2 mb-3">
                {[
                  { label: 'Images', value: selected.stats.image_count },
                  { label: 'Jobs done', value: selected.stats.jobs_done },
                  { label: 'Failed', value: selected.stats.jobs_failed },
                ].map(s => (
                  <div key={s.label} className="bg-gray-50 rounded-xl p-3 text-center">
                    <p className="text-lg font-light text-[#4B6355] tabular-nums">{s.value}</p>
                    <p className="text-xs text-gray-400">{s.label}</p>
                  </div>
                ))}
              </div>
              <p className="text-xs text-gray-300 mb-1.5">
                Account total{selected.teammates.length > 0 ? ` (${selected.teammates.length + 1} people)` : ''}
              </p>
              <StorageBar
                bytes={selected.account_stats.storage_bytes || 0}
                limitGb={selected.storage_limit_gb_override ?? selected.tier_storage_limit_gb}
              />
              {(() => {
                const weekly = selected.weekly_job_limit_override ?? selected.tier_weekly_job_limit
                return weekly !== null && weekly !== undefined ? (
                  <p className="text-xs text-gray-300 mt-2">Limit: {weekly} jobs/week (not yet enforced)</p>
                ) : null
              })()}
            </div>

            {/* Team */}
            {selected.teammates.length > 0 && (
              <div className="bg-white rounded-2xl border border-gray-100 shadow-sm p-5">
                <p className="text-xs font-medium tracking-widest uppercase text-gray-400 mb-3">
                  Team {selected.org_role && <span className="normal-case text-gray-300">(this user is {selected.org_role})</span>}
                </p>
                <div className="space-y-2">
                  {selected.teammates.map(t => (
                    <div key={t.id} className="flex items-center justify-between py-1.5">
                      <div>
                        <p className="text-xs text-gray-700 font-medium">{t.email}</p>
                        <p className="text-xs text-gray-400">{t.username}</p>
                      </div>
                      <span className="text-xs px-1.5 py-0.5 rounded-full bg-gray-100 text-gray-500 font-medium">
                        {t.org_role || '—'}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Model permissions */}
            <div className="bg-white rounded-2xl border border-gray-100 shadow-sm p-5">
              <p className="text-xs font-medium tracking-widest uppercase text-gray-400 mb-3">Model access</p>
              <div className="space-y-2">
                {models.filter(m => m.is_active).map(m => {
                  const hasAccess = selected.models.some(p => p.id === m.id)
                  return (
                    <div key={m.id} className="flex items-center justify-between py-2 border-b border-gray-50 last:border-0">
                      <div>
                        <p className="text-sm text-gray-700 font-medium">{m.name}</p>
                        <p className="text-xs text-gray-400">{pipelineLabel[m.pipeline_type] || m.pipeline_type}</p>
                      </div>
                      <button onClick={() => toggleModel(selected, m.id, hasAccess)}
                        className={`inline-flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-xl font-medium border transition-all ${
                          hasAccess
                            ? 'bg-[#F4F6F1] text-[#4B6355] border-[#D8E3D2] hover:bg-red-50 hover:text-red-600 hover:border-red-200'
                            : 'bg-gray-50 text-gray-500 border-gray-200 hover:bg-[#F4F6F1] hover:text-[#4B6355] hover:border-[#D8E3D2]'
                        }`}>
                        {hasAccess ? <><CheckIcon />Enabled</> : 'Enable'}
                      </button>
                    </div>
                  )
                })}
              </div>
            </div>

            {/* Recent jobs */}
            {selected.recent_jobs.length > 0 && (
              <div className="bg-white rounded-2xl border border-gray-100 shadow-sm p-5">
                <p className="text-xs font-medium tracking-widest uppercase text-gray-400 mb-3">Recent jobs</p>
                <div className="space-y-2">
                  {selected.recent_jobs.slice(0, 5).map(j => (
                    <div key={j.id} className="flex items-center justify-between">
                      <p className="text-xs text-gray-600">{j.model_name || j.type}</p>
                      <div className="flex items-center gap-2">
                        <span className="text-xs text-gray-300">{fmtDate(j.created_at)}</span>
                        <span className={`text-xs px-2 py-0.5 rounded-full font-medium ${statusCfg[j.status] || 'bg-gray-100 text-gray-500'}`}>{j.status}</span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Danger zone */}
            <div className="bg-white rounded-2xl border border-red-100 shadow-sm p-5">
              <p className="text-xs font-medium tracking-widest uppercase text-red-400 mb-2">Danger zone</p>
              <p className="text-xs text-gray-400 mb-3">Permanently deletes this account and all its data. Cannot be undone.</p>
              <button onClick={() => { setDeleteModalUser(selected); setDeleteTyped('') }}
                className="text-xs px-3 py-1.5 rounded-xl font-medium border bg-red-50 text-red-600 border-red-200 hover:bg-red-100 transition-colors">
                Delete account
              </button>
            </div>
          </div>
        )}
                    </div>
                  </td>
                </tr>
              )}
              </Fragment>
              )
            })}
          </tbody>
        </table>
      </div>

      {totalPages > 1 && (
        <div className="flex items-center justify-between px-1">
          <p className="text-xs text-gray-400">Page {curPage} of {totalPages} — {filteredUsers.length} users</p>
          <div className="flex gap-2">
            <button onClick={() => setPage(p => Math.max(1, p - 1))} disabled={curPage === 1}
              className="px-3 py-1.5 text-xs border border-gray-200 rounded-lg text-gray-500 hover:border-gray-300 disabled:opacity-40 disabled:hover:border-gray-200">Previous</button>
            <button onClick={() => setPage(p => Math.min(totalPages, p + 1))} disabled={curPage === totalPages}
              className="px-3 py-1.5 text-xs border border-gray-200 rounded-lg text-gray-500 hover:border-gray-300 disabled:opacity-40 disabled:hover:border-gray-200">Next</button>
          </div>
        </div>
      )}

      {/* Generic confirm modal (superadmin grant/revoke, etc.) */}
      {confirmModal && (
        <div className="fixed inset-0 bg-black/30 flex items-center justify-center z-50 backdrop-blur-sm">
          <div className="bg-white rounded-2xl p-6 w-full max-w-sm shadow-2xl border border-gray-100">
            <h2 className="text-base font-semibold text-[#1C1C1C] mb-1">{confirmModal.title}</h2>
            <p className="text-sm text-gray-500 mb-5">{confirmModal.body}</p>
            <div className="flex gap-3">
              <button onClick={() => setConfirmModal(null)}
                className="flex-1 px-4 py-2.5 border border-gray-200 text-gray-600 rounded-xl text-sm hover:bg-gray-50 transition-colors">
                Cancel
              </button>
              <button onClick={confirmModal.onConfirm}
                className={`flex-1 px-4 py-2.5 rounded-xl text-sm font-medium transition-colors ${
                  confirmModal.danger ? 'bg-red-500 hover:bg-red-600 text-white' : 'bg-[#4B6355] hover:bg-[#405448] text-white'
                }`}>
                {confirmModal.confirmLabel}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Delete account modal — requires typing the exact email */}
      {deleteModalUser && (
        <div className="fixed inset-0 bg-black/30 flex items-center justify-center z-50 backdrop-blur-sm">
          <div className="bg-white rounded-2xl p-6 w-full max-w-sm shadow-2xl border border-gray-100">
            <h2 className="text-base font-semibold text-[#1C1C1C] mb-1">Delete account</h2>
            <p className="text-sm text-gray-500 mb-4">
              This permanently deletes <span className="font-medium text-gray-700">{deleteModalUser.email}</span> — all images, vectors, jobs and files. This cannot be undone.
            </p>
            <label className="block text-xs font-medium text-gray-500 mb-1">Type the email to confirm</label>
            <input value={deleteTyped} onChange={e => setDeleteTyped(e.target.value)}
              placeholder={deleteModalUser.email}
              className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm mb-5 focus:outline-none focus:border-red-300" />
            <div className="flex gap-3">
              <button onClick={() => { setDeleteModalUser(null); setDeleteTyped('') }}
                className="flex-1 px-4 py-2.5 border border-gray-200 text-gray-600 rounded-xl text-sm hover:bg-gray-50 transition-colors">
                Cancel
              </button>
              <button onClick={confirmDeleteAccount} disabled={deleteTyped !== deleteModalUser.email}
                className="flex-1 px-4 py-2.5 bg-red-500 hover:bg-red-600 text-white rounded-xl text-sm font-medium disabled:opacity-40 transition-colors">
                Delete permanently
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

// ── Tab: Jobs ─────────────────────────────────────────────────────────────────
const DownloadSmallIcon = () => (
  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-3.5 h-3.5">
    <path d="M10 3a.75.75 0 0 1 .75.75v8.69l2.72-2.72a.75.75 0 1 1 1.06 1.06l-4 4a.75.75 0 0 1-1.06 0l-4-4a.75.75 0 1 1 1.06-1.06l2.72 2.72V3.75A.75.75 0 0 1 10 3Z"/>
    <path d="M3.75 14a.75.75 0 0 1 .75.75v1.5c0 .14.11.25.25.25h10.5a.25.25 0 0 0 .25-.25v-1.5a.75.75 0 0 1 1.5 0v1.5A1.75 1.75 0 0 1 15.25 18.5H4.75A1.75 1.75 0 0 1 3 16.75v-1.5A.75.75 0 0 1 3.75 14Z"/>
  </svg>
)
function AdminJobsTab({ clerkId, api }: { clerkId: string; api: string }) {
  const [jobs, setJobs]           = useState<AdminJob[]>([])
  const [loading, setLoading]     = useState(true)
  const [statusFilter, setStatusFilter] = useState('')
  const [query, setQuery]         = useState('')
  const [page, setPage]           = useState(1)
  const [acting, setActing]       = useState<string | null>(null)
  const [openJob, setOpenJob]     = useState<string | null>(null)
  const [jobOutputs, setJobOutputs] = useState<Record<string, { label: string; download_url: string | null; file_size_bytes: number | null }[]>>({})
  const h = { 'x-clerk-id': clerkId }
  const JOBS_PAGE_SIZE = 20

  // Outputs are fetched with the owner's clerk_id: the endpoint only serves
  // files for the job's owner, same reason as View on map.
  async function toggleOutputs(job: AdminJob) {
    if (openJob === job.id) { setOpenJob(null); return }
    setOpenJob(job.id)
    if (jobOutputs[job.id]) return
    const r = await fetch(`${api}/jobs/${job.id}/outputs?clerk_id=${job.owner_clerk_id}`)
    const d = await r.json()
    setJobOutputs(prev => ({ ...prev, [job.id]: (d.outputs || []).filter((o: { download_url: string | null }) => o.download_url) }))
  }
  const totalPages = Math.max(1, Math.ceil(jobs.length / JOBS_PAGE_SIZE))
  const curPage = Math.min(page, totalPages)
  const pagedJobs = jobs.slice((curPage - 1) * JOBS_PAGE_SIZE, curPage * JOBS_PAGE_SIZE)

  const fetchJobs = useCallback(() => {
    const params = new URLSearchParams({ limit: '500' })
    if (statusFilter) params.set('status', statusFilter)
    if (query.trim()) params.set('q', query.trim())
    fetch(`${api}/superadmin/jobs?${params.toString()}`, { headers: h })
      .then(r => r.json()).then(d => setJobs(d.jobs || []))
      .finally(() => setLoading(false))
  }, [clerkId, api, statusFilter, query])

  // Debounced so typing a name doesn't fire a request per keystroke.
  useEffect(() => {
    const t = setTimeout(() => fetchJobs(), 250)
    return () => clearTimeout(t)
  }, [fetchJobs])

  async function handleCancel(jobId: string) {
    setActing(jobId)
    await fetch(`${api}/superadmin/jobs/${jobId}/cancel`, { method: 'DELETE', headers: h })
    fetchJobs(); setActing(null)
  }

  async function handleDelete(jobId: string) {
    if (!confirm('Hard delete this job and all its outputs from GCS?')) return
    setActing(jobId)
    await fetch(`${api}/superadmin/jobs/${jobId}`, { method: 'DELETE', headers: h })
    fetchJobs(); setActing(null)
  }

  async function handleRetry(jobId: string) {
    setActing(jobId)
    await fetch(`${api}/superadmin/jobs/${jobId}/retry`, { method: 'POST', headers: h })
    fetchJobs(); setActing(null)
  }

  // Same hand-off the jobs page uses: stash the job's visualizable outputs in
  // sessionStorage and open the map, which renders whatever is there.
  async function handleViewOnMap(job: AdminJob) {
    setActing(job.id)
    try {
      // Tile URLs embed the clerk_id we pass here and the tiles endpoint only
      // serves the job's owner — so use the owner's id, not the admin's.
      const r = await fetch(`${api}/jobs/${job.id}/outputs?clerk_id=${job.owner_clerk_id}`)
      const d = await r.json()
      const outputs: { id: string; label: string; output_type: string; layer_type: string | null; is_visualizable: boolean;
        view_url: string | null; tiles_url?: string | null; download_url: string | null; epsg: number | null; bbox: number[] | null }[] = d.outputs || []
      const entries = outputs
        .filter(o => o.is_visualizable && (o.view_url || o.tiles_url))
        .map(o => ({
          id: o.id, name: o.label,
          type: o.layer_type === 'vector_tiles' ? 'tiles' : o.layer_type,
          output_type: o.output_type,
          cog_url: o.layer_type === 'raster' ? o.view_url : undefined,
          geojson_url: o.layer_type === 'vector' ? o.view_url : undefined,
          tiles_url: o.layer_type === 'vector_tiles' ? o.tiles_url : undefined,
          epsg: o.epsg, bbox: o.bbox ?? null, opacity: 0.85, visible: true,
          download_url: o.download_url,
        }))
      // The input image underneath the results, when the job has one.
      const lr = await fetch(`${api}/superadmin/jobs/${job.id}/input-layer`, { headers: h })
      const ld = await lr.json()
      if (ld.layer) entries.unshift({ ...ld.layer, opacity: 0.85, visible: true, epsg: null, download_url: null } as typeof entries[number])
      sessionStorage.setItem('ml_outputs', JSON.stringify(entries))
      sessionStorage.setItem('ml_outputs_pending', '1')
      sessionStorage.setItem('ml_outputs_job_label', `${job.model_name || job.type}${job.image_filename ? ' — ' + job.image_filename : ''}`)
      window.location.href = '/dashboard/map'
    } catch (e) {
      console.error(e)
      setActing(null)
    }
  }

  async function handleEdit(job: AdminJob) {
    const status = prompt(
      `New status for this job (queued / running / done / failed / cancelled). Leave blank to keep "${job.status}":`,
      job.status
    )
    if (status === null) return
    const message = prompt('New message (leave blank to keep current):', job.message || '')
    if (message === null) return
    setActing(job.id)
    const body: Record<string, string> = {}
    if (status && status !== job.status) body.status = status
    if (message !== job.message) body.message = message
    if (Object.keys(body).length > 0) {
      await fetch(`${api}/superadmin/jobs/${job.id}`, {
        method: 'PATCH', headers: { ...h, 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
    }
    fetchJobs(); setActing(null)
  }

  return (
    <div className="space-y-4">
      {/* Filters */}
      <div className="flex items-center gap-3 flex-wrap">
        <input
          type="text"
          value={query}
          onChange={e => { setLoading(true); setPage(1); setQuery(e.target.value) }}
          placeholder="Buscar por usuario, email, modelo o imagen..."
          className="text-xs px-3 py-1.5 rounded-xl border border-gray-200 bg-white w-72 focus:outline-none focus:border-[#8FAE96]"
        />
        {['', 'running', 'queued', 'done', 'failed'].map(s => (
          <button key={s} onClick={() => { setStatusFilter(s); setPage(1); setLoading(true) }}
            className={`text-xs px-3 py-1.5 rounded-xl font-medium border transition-colors ${
              statusFilter === s ? 'bg-[#4B6355] text-white border-[#4B6355]' : 'bg-white text-gray-500 border-gray-200 hover:border-gray-300'
            }`}>
            {s || 'All'}
          </button>
        ))}
        <button onClick={() => { setLoading(true); fetchJobs() }}
          className="ml-auto text-xs text-[#8FAE96] hover:text-[#4B6355] transition-colors">
          Refresh
        </button>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 text-gray-400 py-8"><SpinIcon />Loading...</div>
      ) : (
        <div className="bg-white rounded-2xl border border-gray-100 shadow-sm overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead><tr className="border-b border-gray-100 bg-gray-50/60">
                {['User','Model','Image','Ha','Status','Created','Actions'].map(h => (
                  <th key={h} className="text-left px-4 py-3 text-xs font-medium tracking-widest uppercase text-gray-400 whitespace-nowrap">{h}</th>
                ))}
              </tr></thead>
              <tbody>
                {jobs.length === 0 ? (
                  <tr><td colSpan={7} className="px-4 py-8 text-center text-sm text-gray-300">No jobs found</td></tr>
                ) : pagedJobs.map(j => (
                  <Fragment key={j.id}>
                  <tr className="border-b border-gray-50 hover:bg-gray-50/50 transition-colors">
                    <td className="px-4 py-3 text-xs text-gray-600 max-w-[160px] truncate" title={j.user_label}>{j.user_label}</td>
                    <td className="px-4 py-3 text-xs text-gray-700 font-medium">{j.model_name || j.type}</td>
                    <td className="px-4 py-3 text-xs text-gray-400 max-w-[120px] truncate">{j.image_filename || '—'}</td>
                    <td className="px-4 py-3 text-xs text-gray-500 tabular-nums">
                      {j.area_ha_processed ? j.area_ha_processed.toFixed(1) : '—'}
                    </td>
                    <td className="px-4 py-3">
                      <span className={`text-xs px-2 py-0.5 rounded-full font-medium ${statusCfg[j.status] || 'bg-gray-100 text-gray-500'}`}>
                        {j.status}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-xs text-gray-400 whitespace-nowrap">{fmtDate(j.created_at)}</td>
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-1">
                        {(j.status === 'running' || j.status === 'queued') && (
                          <button onClick={() => handleCancel(j.id)} disabled={acting === j.id}
                            className="inline-flex items-center gap-1 px-2 py-1.5 text-xs text-orange-500 hover:bg-orange-50 rounded-lg transition-colors border border-orange-200 disabled:opacity-50">
                            {acting === j.id ? <SpinIcon /> : <StopIcon />}Cancel
                          </button>
                        )}
                        {(j.status === 'failed' || j.status === 'cancelled') && (
                          <button onClick={() => handleRetry(j.id)} disabled={acting === j.id}
                            className="inline-flex items-center gap-1 px-2 py-1.5 text-xs text-blue-500 hover:bg-blue-50 rounded-lg transition-colors border border-blue-200 disabled:opacity-50">
                            {acting === j.id ? <SpinIcon /> : <RetryIcon />}Retry
                          </button>
                        )}
                        {j.status === 'done' && (
                          <button onClick={() => toggleOutputs(j)} title="Download outputs"
                            className="inline-flex items-center gap-1 px-2 py-1.5 text-xs text-gray-500 hover:text-[#4B6355] hover:bg-[#F4F6F1] rounded-lg transition-colors border border-gray-200">
                            <DownloadSmallIcon />Descargar
                          </button>
                        )}
                        {j.status === 'done' && (
                          <button onClick={() => handleViewOnMap(j)} disabled={acting === j.id}
                            className="inline-flex items-center gap-1 px-2 py-1.5 text-xs text-[#4B6355] hover:bg-[#F4F6F1] rounded-lg transition-colors border border-[#D8E3D2] disabled:opacity-50">
                            {acting === j.id ? <SpinIcon /> : null}Ver en mapa
                          </button>
                        )}
                        <button onClick={() => handleEdit(j)} disabled={acting === j.id}
                          className="px-2 py-1.5 text-xs text-gray-400 hover:text-[#4B6355] hover:bg-[#F4F6F1] rounded-lg transition-colors disabled:opacity-50">
                          Edit
                        </button>
                        <button onClick={() => handleDelete(j.id)} disabled={acting === j.id}
                          className="p-1.5 text-gray-400 hover:text-red-500 hover:bg-red-50 rounded-lg transition-colors disabled:opacity-50">
                          <TrashIcon />
                        </button>
                      </div>
                    </td>
                  </tr>
                  {openJob === j.id && (
                    <tr className="bg-[#FAFBF8] border-b border-gray-100">
                      <td colSpan={7} className="px-6 py-3">
                        {!jobOutputs[j.id] ? (
                          <div className="flex items-center gap-2 text-xs text-gray-400"><SpinIcon />Loading outputs...</div>
                        ) : jobOutputs[j.id].length === 0 ? (
                          <p className="text-xs text-gray-300">Sin archivos para descargar</p>
                        ) : (
                          <div className="flex flex-col gap-1.5">
                            {jobOutputs[j.id].map((o, k) => (
                              <div key={k} className="flex items-center gap-3 text-xs">
                                <span className="text-gray-700 font-medium truncate max-w-[480px]">{o.label}</span>
                                <span className="text-gray-400 tabular-nums">{o.file_size_bytes ? fmtBytes(o.file_size_bytes) : ''}</span>
                                <a href={o.download_url!} target="_blank" rel="noopener noreferrer"
                                  className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-gray-200 text-gray-500 hover:text-[#4B6355] hover:bg-white">
                                  <DownloadSmallIcon />Descargar
                                </a>
                              </div>
                            ))}
                          </div>
                        )}
                      </td>
                    </tr>
                  )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
          {totalPages > 1 && (
            <div className="flex items-center justify-between px-4 py-3 border-t border-gray-100">
              <p className="text-xs text-gray-400">Page {curPage} of {totalPages} — {jobs.length} jobs</p>
              <div className="flex gap-1">
                <button onClick={() => setPage(p => Math.max(1, p - 1))} disabled={curPage === 1}
                  className="px-3 py-1 text-xs border border-gray-200 rounded-lg hover:bg-gray-50 disabled:opacity-40 bg-white">← Prev</button>
                <button onClick={() => setPage(p => Math.min(totalPages, p + 1))} disabled={curPage === totalPages}
                  className="px-3 py-1 text-xs border border-gray-200 rounded-lg hover:bg-gray-50 disabled:opacity-40 bg-white">Next →</button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

// ── Tab: All Images ───────────────────────────────────────────────────────────
type ImageSortKey = 'filename' | 'email' | 'file_size_bytes' | 'area_ha' | 'epsg' | 'status' | 'created_at'

function AllImagesTab({ clerkId, api }: { clerkId: string; api: string }) {
  const [images, setImages]     = useState<AdminImage[]>([])
  const [loading, setLoading]   = useState(true)
  const [acting, setActing]     = useState<string | null>(null)
  const [filter, setFilter]     = useState('')
  const [search, setSearch]     = useState('')
  const [sortKey, setSortKey]   = useState<ImageSortKey>('created_at')
  const [sortDir, setSortDir]   = useState<SortDir>('desc')
  const [page, setPage]         = useState(1)
  const [transformTarget, setTransformTarget] = useState<AdminImage | null>(null)
  const [transformForm, setTransformForm] = useState({ new_epsg: '', new_resolution_x: '' })
  const [transforming, setTransforming] = useState(false)
  const h = { 'x-clerk-id': clerkId }

  const fetchImages = useCallback(() => {
    fetch(`${api}/superadmin/images?limit=200`, { headers: h })
      .then(r => r.json()).then(d => setImages(d.images || []))
      .finally(() => setLoading(false))
  }, [clerkId, api])

  useEffect(() => { fetchImages() }, [fetchImages])

  async function handleReprocess(imageId: string) {
    setActing(imageId)
    await fetch(`${api}/superadmin/images/${imageId}/reprocess`, { method: 'POST', headers: h })
    fetchImages(); setActing(null)
  }

  async function handleDelete(imageId: string) {
    if (!confirm('Delete this image and all its data from GCS?')) return
    setActing(imageId)
    await fetch(`${api}/superadmin/images/${imageId}`, { method: 'DELETE', headers: h })
    fetchImages(); setActing(null)
  }

  function handleViewOnMap(img: AdminImage) {
    window.open(`/dashboard/map?viewAs=${img.clerk_id}&focus=${img.id}`, '_blank')
  }

  async function handleTransformSubmit() {
    if (!transformTarget) return
    setTransforming(true)
    try {
      await fetch(`${api}/superadmin/images/${transformTarget.id}/transform`, {
        method: 'POST', headers: { ...h, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          new_epsg: transformForm.new_epsg || null,
          new_resolution_x: transformForm.new_resolution_x ? parseFloat(transformForm.new_resolution_x) : null,
        }),
      })
      setTransformTarget(null)
      setTransformForm({ new_epsg: '', new_resolution_x: '' })
      fetchImages()
    } finally { setTransforming(false) }
  }

  function toggleSort(key: ImageSortKey) {
    if (sortKey === key) setSortDir(d => d === 'asc' ? 'desc' : 'asc')
    else { setSortKey(key); setSortDir('asc') }
    setPage(1)
  }

  const q = search.trim().toLowerCase()
  const searched = q
    ? images.filter(i => i.filename.toLowerCase().includes(q) || i.email.toLowerCase().includes(q) || i.username?.toLowerCase().includes(q))
    : images
  const filtered = filter ? searched.filter(i => i.status === filter) : searched
  const sorted = [...filtered].sort((a, b) => {
    let av: string | number = a[sortKey] ?? ''
    let bv: string | number = b[sortKey] ?? ''
    if (typeof av === 'string') av = av.toLowerCase()
    if (typeof bv === 'string') bv = bv.toLowerCase()
    if (av < bv) return sortDir === 'asc' ? -1 : 1
    if (av > bv) return sortDir === 'asc' ? 1 : -1
    return 0
  })
  const totalPages = Math.max(1, Math.ceil(sorted.length / ADMIN_PAGE_SIZE))
  const curPage = Math.min(page, totalPages)
  const paged = sorted.slice((curPage - 1) * ADMIN_PAGE_SIZE, curPage * ADMIN_PAGE_SIZE)

  const columns: { key: ImageSortKey | null; label: string }[] = [
    { key: 'email',           label: 'User' },
    { key: 'filename',        label: 'Filename' },
    { key: 'file_size_bytes', label: 'Size' },
    { key: 'area_ha',         label: 'Area (ha)' },
    { key: 'epsg',            label: 'EPSG' },
    { key: 'status',          label: 'Status' },
    { key: 'created_at',      label: 'Created' },
    { key: null,              label: 'Actions' },
  ]

  async function downloadImageFile(imageId: string) {
    const r = await fetch(`${api}/superadmin/images/${imageId}/download-url`, { headers: { 'x-clerk-id': clerkId } })
    const d = await r.json()
    if (d.url) window.open(d.url, '_blank')
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-3 flex-wrap">
        {['', 'ready', 'processing', 'failed'].map(s => (
          <button key={s} onClick={() => { setFilter(s); setPage(1) }}
            className={`text-xs px-3 py-1.5 rounded-xl font-medium border transition-colors ${
              filter === s ? 'bg-[#4B6355] text-white border-[#4B6355]' : 'bg-white text-gray-500 border-gray-200 hover:border-gray-300'
            }`}>
            {s || 'All'}
          </button>
        ))}
        <div className="relative">
          <div className="absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-300"><SearchIcon /></div>
          <input value={search} onChange={e => { setSearch(e.target.value); setPage(1) }}
            placeholder="Search filename or user..."
            className="pl-8 pr-3 py-1.5 text-xs border border-gray-200 rounded-xl w-56 focus:outline-none focus:border-[#8FAE96]" />
        </div>
        <button onClick={() => { setLoading(true); fetchImages() }} className="ml-auto text-xs text-[#8FAE96] hover:text-[#4B6355]">Refresh</button>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 text-gray-400 py-8"><SpinIcon />Loading...</div>
      ) : (
        <div className="bg-white rounded-2xl border border-gray-100 shadow-sm overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead><tr className="border-b border-gray-100 bg-gray-50/60">
                {columns.map(col => (
                  <th key={col.label}
                    className={`text-left px-4 py-3 text-xs font-medium tracking-widest uppercase text-gray-400 whitespace-nowrap ${col.key ? 'cursor-pointer hover:text-gray-600 select-none' : 'cursor-default'}`}
                    onClick={() => col.key && toggleSort(col.key)}>
                    {col.label}
                    {col.key && <SortIcon dir={sortKey === col.key ? sortDir : undefined} />}
                  </th>
                ))}
              </tr></thead>
              <tbody>
                {paged.length === 0 ? (
                  <tr><td colSpan={8} className="px-4 py-8 text-center text-sm text-gray-300">No images found</td></tr>
                ) : paged.map(img => (
                  <tr key={img.id} className="border-b border-gray-50 hover:bg-gray-50/50 transition-colors">
                    <td className="px-4 py-3 text-xs text-gray-600 max-w-[120px] truncate">{img.email || img.username || '—'}</td>
                    <td className="px-4 py-3 text-xs text-gray-700 font-medium max-w-[160px] truncate">{img.filename}</td>
                    <td className="px-4 py-3 text-xs text-gray-400 whitespace-nowrap">{img.file_size_bytes ? fmtBytes(img.file_size_bytes) : '—'}</td>
                    <td className="px-4 py-3 text-xs text-gray-500 tabular-nums">{img.area_ha ? img.area_ha.toFixed(1) : '—'}</td>
                    <td className="px-4 py-3 text-xs text-gray-400 font-mono">{img.epsg || '—'}</td>
                    <td className="px-4 py-3">
                      <span className={`text-xs px-2 py-0.5 rounded-full font-medium ${statusCfg[img.status] || 'bg-gray-100 text-gray-500'}`}>{img.status}</span>
                    </td>
                    <td className="px-4 py-3 text-xs text-gray-400 whitespace-nowrap">{fmtDate(img.created_at)}</td>
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-1">
                        {img.status === 'ready' && (
                          <button onClick={() => handleViewOnMap(img)} title="View on map"
                            className="p-1.5 text-gray-400 hover:text-[#4B6355] hover:bg-[#F4F6F1] rounded-lg transition-colors">
                            <MapPinIcon />
                          </button>
                        )}
                        {img.status === 'ready' && (
                          <button onClick={() => downloadImageFile(img.id)} title="Download"
                            className="p-1.5 text-gray-400 hover:text-[#4B6355] hover:bg-[#F4F6F1] rounded-lg transition-colors">
                            <DownloadSmallIcon />
                          </button>
                        )}
                        {img.status === 'ready' && (
                          <button onClick={() => setTransformTarget(img)} title="Transform"
                            className="p-1.5 text-gray-400 hover:text-[#4B6355] hover:bg-[#F4F6F1] rounded-lg transition-colors">
                            <ReprojIcon />
                          </button>
                        )}
                        {(img.status === 'failed' || img.status === 'processing') && (
                          <button onClick={() => handleReprocess(img.id)} disabled={acting === img.id}
                            className="inline-flex items-center gap-1 px-2 py-1.5 text-xs text-blue-500 hover:bg-blue-50 rounded-lg border border-blue-200 transition-colors disabled:opacity-50">
                            {acting === img.id ? <SpinIcon /> : <RetryIcon />}Reprocess
                          </button>
                        )}
                        <button onClick={() => handleDelete(img.id)} disabled={acting === img.id}
                          className="p-1.5 text-gray-400 hover:text-red-500 hover:bg-red-50 rounded-lg transition-colors disabled:opacity-50">
                          <TrashIcon />
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {totalPages > 1 && (
            <div className="flex items-center justify-between px-4 py-3 border-t border-gray-50">
              <p className="text-xs text-gray-400">Page {curPage} of {totalPages} — {sorted.length} images</p>
              <div className="flex gap-2">
                <button onClick={() => setPage(p => Math.max(1, p - 1))} disabled={curPage === 1}
                  className="px-3 py-1.5 text-xs border border-gray-200 rounded-lg text-gray-500 hover:border-gray-300 disabled:opacity-40 disabled:hover:border-gray-200">Previous</button>
                <button onClick={() => setPage(p => Math.min(totalPages, p + 1))} disabled={curPage === totalPages}
                  className="px-3 py-1.5 text-xs border border-gray-200 rounded-lg text-gray-500 hover:border-gray-300 disabled:opacity-40 disabled:hover:border-gray-200">Next</button>
              </div>
            </div>
          )}
        </div>
      )}

      {transformTarget && (
        <div className="fixed inset-0 bg-black/30 flex items-center justify-center z-50 backdrop-blur-sm">
          <div className="bg-white rounded-2xl p-6 w-full max-w-sm shadow-2xl border border-gray-100">
            <h2 className="text-base font-semibold text-[#1C1C1C] mb-0.5">Transform image</h2>
            <p className="text-sm text-gray-400 mb-5 truncate">{transformTarget.filename} — {transformTarget.email}</p>
            <label className="block text-xs font-medium text-gray-500 mb-1">New EPSG (optional)</label>
            <input value={transformForm.new_epsg} onChange={e => setTransformForm(f => ({ ...f, new_epsg: e.target.value }))}
              placeholder={transformTarget.epsg || 'e.g. 32721'}
              className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm mb-4 focus:outline-none focus:border-[#8FAE96]" />
            <label className="block text-xs font-medium text-gray-500 mb-1">New resolution, meters (optional)</label>
            <input value={transformForm.new_resolution_x} onChange={e => setTransformForm(f => ({ ...f, new_resolution_x: e.target.value }))}
              placeholder="e.g. 0.1" type="number" step="any"
              className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm mb-5 focus:outline-none focus:border-[#8FAE96]" />
            <div className="flex gap-3">
              <button onClick={() => setTransformTarget(null)} disabled={transforming}
                className="flex-1 px-4 py-2.5 border border-gray-200 text-gray-600 rounded-xl text-sm hover:bg-gray-50 transition-colors disabled:opacity-50">
                Cancel
              </button>
              <button onClick={handleTransformSubmit} disabled={transforming || (!transformForm.new_epsg && !transformForm.new_resolution_x)}
                className="flex-1 px-4 py-2.5 bg-[#4B6355] text-white rounded-xl text-sm hover:bg-[#405448] transition-colors font-medium disabled:opacity-50 flex items-center justify-center gap-2">
                {transforming ? <><SpinIcon />Starting...</> : 'Transform'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

// ── Tab: All Vectors ──────────────────────────────────────────────────────────
type VectorSortKey = 'filename' | 'email' | 'file_size_bytes' | 'area_ha' | 'epsg' | 'status' | 'created_at'

function AllVectorsTab({ clerkId, api }: { clerkId: string; api: string }) {
  const [vectors, setVectors]   = useState<AdminVector[]>([])
  const [loading, setLoading]   = useState(true)
  const [acting, setActing]     = useState<string | null>(null)
  const [filter, setFilter]     = useState('')
  const [search, setSearch]     = useState('')
  const [sortKey, setSortKey]   = useState<VectorSortKey>('created_at')
  const [sortDir, setSortDir]   = useState<SortDir>('desc')
  const [page, setPage]         = useState(1)
  const [transformTarget, setTransformTarget] = useState<AdminVector | null>(null)
  const [transformEpsg, setTransformEpsg] = useState('')
  const [transforming, setTransforming] = useState(false)
  const h = { 'x-clerk-id': clerkId }

  const fetchVectors = useCallback(() => {
    fetch(`${api}/superadmin/vectors?limit=200`, { headers: h })
      .then(r => r.json()).then(d => setVectors(d.vectors || []))
      .finally(() => setLoading(false))
  }, [clerkId, api])

  useEffect(() => { fetchVectors() }, [fetchVectors])

  async function handleReprocess(vectorId: string) {
    setActing(vectorId)
    await fetch(`${api}/superadmin/vectors/${vectorId}/reprocess`, { method: 'POST', headers: h })
    fetchVectors(); setActing(null)
  }

  async function handleDelete(vectorId: string) {
    if (!confirm('Delete this vector and all its data?')) return
    setActing(vectorId)
    await fetch(`${api}/superadmin/vectors/${vectorId}`, { method: 'DELETE', headers: h })
    fetchVectors(); setActing(null)
  }

  function handleViewOnMap(vec: AdminVector) {
    window.open(`/dashboard/map?viewAs=${vec.clerk_id}&focus=${vec.id}`, '_blank')
  }

  async function handleTransformSubmit() {
    if (!transformTarget || !transformEpsg) return
    setTransforming(true)
    try {
      await fetch(`${api}/superadmin/vectors/${transformTarget.id}/transform`, {
        method: 'POST', headers: { ...h, 'Content-Type': 'application/json' },
        body: JSON.stringify({ new_epsg: transformEpsg }),
      })
      setTransformTarget(null); setTransformEpsg('')
      fetchVectors()
    } finally { setTransforming(false) }
  }

  function toggleSort(key: VectorSortKey) {
    if (sortKey === key) setSortDir(d => d === 'asc' ? 'desc' : 'asc')
    else { setSortKey(key); setSortDir('asc') }
    setPage(1)
  }

  const q = search.trim().toLowerCase()
  const searched = q
    ? vectors.filter(v => v.filename.toLowerCase().includes(q) || v.email.toLowerCase().includes(q) || v.username?.toLowerCase().includes(q))
    : vectors
  const filtered = filter ? searched.filter(v => v.status === filter) : searched
  const sorted = [...filtered].sort((a, b) => {
    let av: string | number = a[sortKey] ?? ''
    let bv: string | number = b[sortKey] ?? ''
    if (typeof av === 'string') av = av.toLowerCase()
    if (typeof bv === 'string') bv = bv.toLowerCase()
    if (av < bv) return sortDir === 'asc' ? -1 : 1
    if (av > bv) return sortDir === 'asc' ? 1 : -1
    return 0
  })
  const totalPages = Math.max(1, Math.ceil(sorted.length / ADMIN_PAGE_SIZE))
  const curPage = Math.min(page, totalPages)
  const paged = sorted.slice((curPage - 1) * ADMIN_PAGE_SIZE, curPage * ADMIN_PAGE_SIZE)

  const columns: { key: VectorSortKey | null; label: string }[] = [
    { key: 'email',           label: 'User' },
    { key: 'filename',        label: 'Filename' },
    { key: 'file_size_bytes', label: 'Size' },
    { key: 'area_ha',         label: 'Area (ha)' },
    { key: 'epsg',            label: 'EPSG' },
    { key: 'status',          label: 'Status' },
    { key: 'created_at',      label: 'Created' },
    { key: null,              label: 'Actions' },
  ]

  async function downloadVectorFile(vectorId: string) {
    const r = await fetch(`${api}/superadmin/vectors/${vectorId}/download-url`, { headers: { 'x-clerk-id': clerkId } })
    const d = await r.json()
    if (d.url) window.open(d.url, '_blank')
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-3 flex-wrap">
        {['', 'ready', 'processing', 'failed'].map(s => (
          <button key={s} onClick={() => { setFilter(s); setPage(1) }}
            className={`text-xs px-3 py-1.5 rounded-xl font-medium border transition-colors ${
              filter === s ? 'bg-[#4B6355] text-white border-[#4B6355]' : 'bg-white text-gray-500 border-gray-200 hover:border-gray-300'
            }`}>
            {s || 'All'}
          </button>
        ))}
        <div className="relative">
          <div className="absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-300"><SearchIcon /></div>
          <input value={search} onChange={e => { setSearch(e.target.value); setPage(1) }}
            placeholder="Search filename or user..."
            className="pl-8 pr-3 py-1.5 text-xs border border-gray-200 rounded-xl w-56 focus:outline-none focus:border-[#8FAE96]" />
        </div>
        <button onClick={() => { setLoading(true); fetchVectors() }} className="ml-auto text-xs text-[#8FAE96] hover:text-[#4B6355]">Refresh</button>
      </div>

      {loading ? (
        <div className="flex items-center gap-2 text-gray-400 py-8"><SpinIcon />Loading...</div>
      ) : (
        <div className="bg-white rounded-2xl border border-gray-100 shadow-sm overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead><tr className="border-b border-gray-100 bg-gray-50/60">
                {columns.map(col => (
                  <th key={col.label}
                    className={`text-left px-4 py-3 text-xs font-medium tracking-widest uppercase text-gray-400 whitespace-nowrap ${col.key ? 'cursor-pointer hover:text-gray-600 select-none' : 'cursor-default'}`}
                    onClick={() => col.key && toggleSort(col.key)}>
                    {col.label}
                    {col.key && <SortIcon dir={sortKey === col.key ? sortDir : undefined} />}
                  </th>
                ))}
              </tr></thead>
              <tbody>
                {paged.length === 0 ? (
                  <tr><td colSpan={8} className="px-4 py-8 text-center text-sm text-gray-300">No vectors found</td></tr>
                ) : paged.map(vec => (
                  <tr key={vec.id} className="border-b border-gray-50 hover:bg-gray-50/50 transition-colors">
                    <td className="px-4 py-3 text-xs text-gray-600 max-w-[120px] truncate">{vec.email || vec.username || '—'}</td>
                    <td className="px-4 py-3 text-xs text-gray-700 font-medium max-w-[160px] truncate">{vec.filename}</td>
                    <td className="px-4 py-3 text-xs text-gray-400 whitespace-nowrap">{vec.file_size_bytes ? fmtBytes(vec.file_size_bytes) : '—'}</td>
                    <td className="px-4 py-3 text-xs text-gray-500 tabular-nums">{vec.area_ha ? vec.area_ha.toFixed(1) : '—'}</td>
                    <td className="px-4 py-3 text-xs text-gray-400 font-mono">{vec.epsg || '—'}</td>
                    <td className="px-4 py-3">
                      <span className={`text-xs px-2 py-0.5 rounded-full font-medium ${statusCfg[vec.status] || 'bg-gray-100 text-gray-500'}`}>{vec.status}</span>
                    </td>
                    <td className="px-4 py-3 text-xs text-gray-400 whitespace-nowrap">{fmtDate(vec.created_at)}</td>
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-1">
                        {vec.status === 'ready' && (
                          <button onClick={() => handleViewOnMap(vec)} title="View on map"
                            className="p-1.5 text-gray-400 hover:text-[#4B6355] hover:bg-[#F4F6F1] rounded-lg transition-colors">
                            <MapPinIcon />
                          </button>
                        )}
                        {vec.status === 'ready' && (
                          <button onClick={() => downloadVectorFile(vec.id)} title="Download"
                            className="p-1.5 text-gray-400 hover:text-[#4B6355] hover:bg-[#F4F6F1] rounded-lg transition-colors">
                            <DownloadSmallIcon />
                          </button>
                        )}
                        {vec.status === 'ready' && (
                          <button onClick={() => setTransformTarget(vec)} title="Transform"
                            className="p-1.5 text-gray-400 hover:text-[#4B6355] hover:bg-[#F4F6F1] rounded-lg transition-colors">
                            <ReprojIcon />
                          </button>
                        )}
                        {(vec.status === 'failed' || vec.status === 'processing') && (
                          <button onClick={() => handleReprocess(vec.id)} disabled={acting === vec.id}
                            className="inline-flex items-center gap-1 px-2 py-1.5 text-xs text-blue-500 hover:bg-blue-50 rounded-lg border border-blue-200 transition-colors disabled:opacity-50">
                            {acting === vec.id ? <SpinIcon /> : <RetryIcon />}Reprocess
                          </button>
                        )}
                        <button onClick={() => handleDelete(vec.id)} disabled={acting === vec.id}
                          className="p-1.5 text-gray-400 hover:text-red-500 hover:bg-red-50 rounded-lg transition-colors disabled:opacity-50">
                          <TrashIcon />
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {totalPages > 1 && (
            <div className="flex items-center justify-between px-4 py-3 border-t border-gray-50">
              <p className="text-xs text-gray-400">Page {curPage} of {totalPages} — {sorted.length} vectors</p>
              <div className="flex gap-2">
                <button onClick={() => setPage(p => Math.max(1, p - 1))} disabled={curPage === 1}
                  className="px-3 py-1.5 text-xs border border-gray-200 rounded-lg text-gray-500 hover:border-gray-300 disabled:opacity-40 disabled:hover:border-gray-200">Previous</button>
                <button onClick={() => setPage(p => Math.min(totalPages, p + 1))} disabled={curPage === totalPages}
                  className="px-3 py-1.5 text-xs border border-gray-200 rounded-lg text-gray-500 hover:border-gray-300 disabled:opacity-40 disabled:hover:border-gray-200">Next</button>
              </div>
            </div>
          )}
        </div>
      )}

      {transformTarget && (
        <div className="fixed inset-0 bg-black/30 flex items-center justify-center z-50 backdrop-blur-sm">
          <div className="bg-white rounded-2xl p-6 w-full max-w-sm shadow-2xl border border-gray-100">
            <h2 className="text-base font-semibold text-[#1C1C1C] mb-0.5">Transform vector</h2>
            <p className="text-sm text-gray-400 mb-5 truncate">{transformTarget.filename} — {transformTarget.email}</p>
            <label className="block text-xs font-medium text-gray-500 mb-1">New EPSG</label>
            <input value={transformEpsg} onChange={e => setTransformEpsg(e.target.value)}
              placeholder={transformTarget.epsg || 'e.g. 32721'}
              className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm mb-5 focus:outline-none focus:border-[#8FAE96]" />
            <div className="flex gap-3">
              <button onClick={() => { setTransformTarget(null); setTransformEpsg('') }} disabled={transforming}
                className="flex-1 px-4 py-2.5 border border-gray-200 text-gray-600 rounded-xl text-sm hover:bg-gray-50 transition-colors disabled:opacity-50">
                Cancel
              </button>
              <button onClick={handleTransformSubmit} disabled={transforming || !transformEpsg}
                className="flex-1 px-4 py-2.5 bg-[#4B6355] text-white rounded-xl text-sm hover:bg-[#405448] transition-colors font-medium disabled:opacity-50 flex items-center justify-center gap-2">
                {transforming ? <><SpinIcon />Starting...</> : 'Transform'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

// ── Tab: Upgrade Requests ─────────────────────────────────────────────────────
function RequestsTab({ clerkId, api }: { clerkId: string; api: string }) {
  const [requests, setRequests] = useState<UpgradeRequest[]>([])
  const [loading, setLoading]   = useState(true)
  const [acting, setActing]     = useState<string | null>(null)
  const h = { 'x-clerk-id': clerkId }

  const fetchRequests = useCallback(() => {
    fetch(`${api}/superadmin/upgrade-requests`, { headers: h })
      .then(r => r.json()).then(d => setRequests(d.requests || []))
      .finally(() => setLoading(false))
  }, [clerkId, api])

  useEffect(() => { fetchRequests() }, [fetchRequests])

  async function handleAction(id: string, action: 'approve' | 'reject') {
    setActing(id)
    try {
      await fetch(`${api}/superadmin/upgrade-requests/${id}/${action}`, {
        method: 'POST', headers: h,
      })
      fetchRequests()
    } finally { setActing(null) }
  }

  if (loading) return <div className="flex items-center gap-2 text-gray-400 py-8"><SpinIcon />Loading...</div>

  const pending  = requests.filter(r => r.status === 'pending')
  const resolved = requests.filter(r => r.status !== 'pending')

  return (
    <div className="space-y-4">
      {/* Pending */}
      <div className="bg-white rounded-2xl border border-gray-100 shadow-sm overflow-hidden">
        <div className="px-5 py-3 border-b border-gray-100 bg-gray-50/60 flex items-center justify-between">
          <span className="text-xs font-medium tracking-widest uppercase text-gray-400">Pending requests</span>
          {pending.length > 0 && (
            <span className="text-xs font-semibold bg-amber-50 text-amber-600 px-2 py-0.5 rounded-full">{pending.length}</span>
          )}
        </div>
        {pending.length === 0 ? (
          <p className="px-5 py-8 text-sm text-gray-300 text-center">No pending requests</p>
        ) : (
          <div className="divide-y divide-gray-50">
            {pending.map(r => (
              <div key={r.id} className="px-5 py-4 flex items-start gap-4">
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2 mb-0.5">
                    <span className="text-sm font-medium text-gray-800">{r.user_username}</span>
                    <span className="text-xs text-gray-400">{r.user_email}</span>
                  </div>
                  <div className="flex items-center gap-1.5 mb-1.5">
                    <span className="text-xs font-semibold text-[#4B6355] bg-[#F4F6F1] px-2 py-0.5 rounded-full">{r.model_name}</span>
                    <span className="text-xs text-gray-400">{fmtDate(r.created_at)}</span>
                  </div>
                  {r.message && (
                    <p className="text-xs text-gray-500 bg-gray-50 rounded-lg px-3 py-2 border border-gray-100 italic">"{r.message}"</p>
                  )}
                </div>
                <div className="flex items-center gap-2 flex-shrink-0 mt-1">
                  <button
                    onClick={() => handleAction(r.id, 'approve')}
                    disabled={acting === r.id}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 bg-[#4B6355] hover:bg-[#405448] text-white text-xs font-semibold rounded-lg transition-colors disabled:opacity-50">
                    {acting === r.id ? <SpinIcon /> : <CheckIcon />}Approve
                  </button>
                  <button
                    onClick={() => handleAction(r.id, 'reject')}
                    disabled={acting === r.id}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-red-200 text-red-500 hover:bg-red-50 text-xs font-semibold rounded-lg transition-colors disabled:opacity-50">
                    {acting === r.id ? <SpinIcon /> : <XIcon />}Reject
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Resolved */}
      {resolved.length > 0 && (
        <div className="bg-white rounded-2xl border border-gray-100 shadow-sm overflow-hidden">
          <div className="px-5 py-3 border-b border-gray-100 bg-gray-50/60">
            <span className="text-xs font-medium tracking-widest uppercase text-gray-400">Resolved</span>
          </div>
          <div className="divide-y divide-gray-50">
            {resolved.map(r => (
              <div key={r.id} className="px-5 py-3 flex items-center gap-4">
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-medium text-gray-600">{r.user_username}</span>
                    <span className="text-xs text-gray-400">{r.model_name}</span>
                    <span className="text-xs text-gray-300">{fmtDate(r.created_at)}</span>
                  </div>
                </div>
                <span className={`text-xs font-semibold px-2 py-0.5 rounded-full ${
                  r.status === 'approved' ? 'bg-[#F4F6F1] text-[#4B6355]' : 'bg-red-50 text-red-500'
                }`}>{r.status}</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

// ── Tab: System ───────────────────────────────────────────────────────────────
type ServiceHealth = { name: string; url: string; up: boolean; status_code: number | null; latency_ms: number }

// ── Tab: Tier limits ─────────────────────────────────────────────────────────
type TierLimit = { tier: string; storage_limit_gb: number | null; weekly_job_limit: number | null }

function LimitsTab({ clerkId, api }: { clerkId: string; api: string }) {
  const [tiers, setTiers]   = useState<TierLimit[]>([])
  const [edits, setEdits]   = useState<Record<string, { storage: string; jobs: string }>>({})
  const [loading, setLoading] = useState(true)
  const [saving, setSaving]   = useState<string | null>(null)
  const h = { 'x-clerk-id': clerkId }

  const load = useCallback(() => {
    fetch(`${api}/superadmin/tier-limits`, { headers: h })
      .then(r => r.json())
      .then(d => {
        const ts: TierLimit[] = d.tiers || []
        setTiers(ts)
        const e: Record<string, { storage: string; jobs: string }> = {}
        ts.forEach(t => { e[t.tier] = { storage: t.storage_limit_gb?.toString() ?? '', jobs: t.weekly_job_limit?.toString() ?? '' } })
        setEdits(e)
      })
      .finally(() => setLoading(false))
  }, [clerkId, api])

  useEffect(() => { load() }, [load])

  async function save(tier: string) {
    setSaving(tier)
    const e = edits[tier]
    await fetch(`${api}/superadmin/tier-limits/${tier}`, {
      method: 'PUT', headers: { ...h, 'Content-Type': 'application/json' },
      body: JSON.stringify({
        storage_limit_gb: e.storage.trim() === '' ? null : Number(e.storage),
        weekly_job_limit: e.jobs.trim() === '' ? null : Number(e.jobs),
      }),
    })
    load()
    setSaving(null)
  }

  if (loading) return <div className="flex items-center gap-2 text-gray-400 py-8"><SpinIcon />Loading...</div>

  return (
    <div className="max-w-2xl">
      <p className="text-xs text-gray-400 mb-4">
        Leave a field blank for unlimited. These are the numbers shown to users on their dashboard and on the pricing page — display only for now, not yet enforced against uploads or job runs.
      </p>
      <div className="bg-white rounded-2xl border border-gray-100 shadow-sm overflow-hidden">
        <table className="w-full text-sm">
          <thead><tr className="border-b border-gray-100 bg-gray-50/60">
            {['Tier', 'Storage (GB)', 'Jobs / week', ''].map(c => (
              <th key={c} className="text-left px-4 py-3 text-xs font-medium tracking-widest uppercase text-gray-400">{c}</th>
            ))}
          </tr></thead>
          <tbody>
            {tiers.map(t => (
              <tr key={t.tier} className="border-b border-gray-50 last:border-0">
                <td className="px-4 py-3 font-medium text-gray-700 capitalize">{t.tier}</td>
                <td className="px-4 py-3">
                  <input value={edits[t.tier]?.storage ?? ''} placeholder="unlimited"
                    onChange={e => setEdits(prev => ({ ...prev, [t.tier]: { ...prev[t.tier], storage: e.target.value } }))}
                    className="w-28 border border-gray-200 rounded-lg px-2.5 py-1.5 text-sm focus:outline-none focus:border-[#8FAE96]" />
                </td>
                <td className="px-4 py-3">
                  <input value={edits[t.tier]?.jobs ?? ''} placeholder="unlimited"
                    onChange={e => setEdits(prev => ({ ...prev, [t.tier]: { ...prev[t.tier], jobs: e.target.value } }))}
                    className="w-28 border border-gray-200 rounded-lg px-2.5 py-1.5 text-sm focus:outline-none focus:border-[#8FAE96]" />
                </td>
                <td className="px-4 py-3">
                  <button onClick={() => save(t.tier)} disabled={saving === t.tier}
                    className="text-xs font-medium px-3 py-1.5 rounded-lg bg-[#4B6355] text-white hover:bg-[#405448] transition-colors disabled:opacity-50">
                    {saving === t.tier ? 'Saving...' : 'Save'}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function SystemTab({ clerkId, api }: { clerkId: string; api: string }) {
  const [services, setServices] = useState<ServiceHealth[]>([])
  const [loading, setLoading]   = useState(true)
  const [checkedAt, setCheckedAt] = useState<Date | null>(null)
  const h = { 'x-clerk-id': clerkId }

  const check = useCallback(() => {
    setLoading(true)
    fetch(`${api}/superadmin/system/health`, { headers: h })
      .then(r => r.json())
      .then(d => { setServices(d.services || []); setCheckedAt(new Date()) })
      .finally(() => setLoading(false))
  }, [clerkId, api])

  useEffect(() => { check() }, [check])

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-xs text-gray-400">{checkedAt ? `Checked ${checkedAt.toLocaleTimeString()}` : ''}</p>
        <button onClick={check} disabled={loading}
          className="text-xs text-[#8FAE96] hover:text-[#4B6355] transition-colors disabled:opacity-50">
          {loading ? 'Checking...' : 'Recheck'}
        </button>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
        {services.map(s => (
          <div key={s.name} className="bg-white rounded-2xl border border-gray-100 shadow-sm p-4">
            <div className="flex items-center justify-between mb-1">
              <p className="text-sm font-medium text-gray-900">{s.name}</p>
              <span className={`inline-flex items-center gap-1.5 text-xs px-2 py-0.5 rounded-full font-medium ${
                s.up ? 'bg-[#F4F6F1] text-[#4B6355]' : 'bg-red-50 text-red-500'
              }`}>
                <span className={`w-1.5 h-1.5 rounded-full ${s.up ? 'bg-[#4B6355]' : 'bg-red-500'}`} />
                {s.up ? 'Up' : 'Down'}
              </span>
            </div>
            <p className="text-xs text-gray-400 truncate">{s.url.replace('https://', '')}</p>
            <p className="text-xs text-gray-300 mt-1">
              {s.status_code ?? '—'} · {s.latency_ms}ms
            </p>
          </div>
        ))}
        {loading && services.length === 0 && (
          <div className="col-span-full flex items-center gap-2 text-gray-400 py-8"><SpinIcon />Checking services...</div>
        )}
      </div>
    </div>
  )
}

// ── Tab: Database ─────────────────────────────────────────────────────────────
type DbTable = { name: string; row_count: number; readonly: boolean }
type DbRows = { table: string; columns: string[]; rows: Record<string, unknown>[]; editable: boolean }

function DatabaseTab({ clerkId, api }: { clerkId: string; api: string }) {
  const [tables, setTables]     = useState<DbTable[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [data, setData]         = useState<DbRows | null>(null)
  const [loadingTables, setLoadingTables] = useState(true)
  const [loadingRows, setLoadingRows]     = useState(false)
  const [editingCell, setEditingCell] = useState<{ row: number; col: string } | null>(null)
  const [editValue, setEditValue]     = useState('')
  const [saving, setSaving]           = useState(false)
  const h = { 'x-clerk-id': clerkId }

  useEffect(() => {
    fetch(`${api}/superadmin/db/tables`, { headers: h })
      .then(r => r.json())
      .then(d => {
        const ts: DbTable[] = d.tables || []
        setTables(ts)
        const firstEditable = ts.find(t => !t.readonly)
        if (firstEditable) setSelected(firstEditable.name)
        else if (ts.length > 0) setSelected(ts[0].name)
      })
      .finally(() => setLoadingTables(false))
  }, [clerkId, api])

  const loadRows = useCallback(() => {
    if (!selected) return
    setLoadingRows(true)
    fetch(`${api}/superadmin/db/tables/${selected}?limit=200`, { headers: h })
      .then(r => r.json())
      .then(setData)
      .finally(() => setLoadingRows(false))
  }, [selected, clerkId, api])

  useEffect(() => { loadRows() }, [loadRows])

  function cell(v: unknown): string {
    if (v === null || v === undefined) return '—'
    if (typeof v === 'object') return JSON.stringify(v)
    return String(v)
  }

  async function saveCell(rowIdx: number) {
    if (!data || !editingCell) return
    setSaving(true)
    try {
      const rowId = String(data.rows[rowIdx].id)
      await fetch(`${api}/superadmin/db/tables/${data.table}/${rowId}`, {
        method: 'PUT', headers: { ...h, 'Content-Type': 'application/json' },
        body: JSON.stringify({ [editingCell.col]: editValue }),
      })
      setEditingCell(null)
      loadRows()
    } finally { setSaving(false) }
  }

  async function deleteRow(rowIdx: number) {
    if (!data) return
    const rowId = String(data.rows[rowIdx].id)
    if (!confirm(`Delete this row from "${data.table}"? This cannot be undone.`)) return
    await fetch(`${api}/superadmin/db/tables/${data.table}/${rowId}`, { method: 'DELETE', headers: h })
    loadRows()
  }

  return (
    <div className="grid grid-cols-1 lg:grid-cols-5 gap-4">
      {/* Table list */}
      <div className="lg:col-span-1 bg-white rounded-2xl border border-gray-100 shadow-sm overflow-hidden">
        {loadingTables ? (
          <div className="flex items-center gap-2 text-gray-400 py-8 px-4 text-sm"><SpinIcon />Loading...</div>
        ) : (
          <div className="py-1">
            {tables.map(t => (
              <button key={t.name} onClick={() => { setSelected(t.name); setEditingCell(null) }}
                className={`w-full text-left px-4 py-2.5 text-sm flex items-center justify-between transition-colors ${
                  selected === t.name ? 'bg-[#F4F6F1] text-[#4B6355] font-medium' : 'text-gray-600 hover:bg-gray-50'
                }`}>
                <span className="truncate flex items-center gap-1.5">
                  {t.name}
                  {t.readonly && <span title="Read-only" className="text-gray-300"><LockIcon /></span>}
                </span>
                <span className="text-xs text-gray-300 tabular-nums">{t.row_count}</span>
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Rows */}
      <div className="lg:col-span-4 bg-white rounded-2xl border border-gray-100 shadow-sm overflow-hidden">
        {loadingRows || !data ? (
          <div className="flex items-center gap-2 text-gray-400 py-8 px-4 text-sm"><SpinIcon />Loading...</div>
        ) : (
          <>
            {!data.editable && (
              <div className="px-4 py-2 text-xs text-gray-400 bg-gray-50 border-b border-gray-100">
                Read-only — this table has its own dedicated tab that handles cleanup (storage, PostGIS) safely.
              </div>
            )}
            <div className="overflow-auto max-h-[70vh]">
              <table className="text-sm w-full">
                <thead className="sticky top-0 bg-gray-50/95 backdrop-blur">
                  <tr className="border-b border-gray-100">
                    {data.columns.map(c => (
                      <th key={c} className="text-left px-3 py-2.5 text-xs font-medium tracking-widest uppercase text-gray-400 whitespace-nowrap">
                        {c === '_owner_email' ? 'owner email' : c}
                      </th>
                    ))}
                    {data.editable && <th className="px-3 py-2.5"></th>}
                  </tr>
                </thead>
                <tbody>
                  {data.rows.length === 0 ? (
                    <tr><td colSpan={data.columns.length + 1} className="px-4 py-8 text-center text-sm text-gray-300">Empty table</td></tr>
                  ) : data.rows.map((row, i) => (
                    <tr key={i} className="border-b border-gray-50 hover:bg-gray-50/50">
                      {data.columns.map(c => {
                        const isEditing = editingCell?.row === i && editingCell?.col === c
                        const editableCol = data.editable && c !== 'id' && c !== '_owner_email'
                        return (
                          <td key={c}
                            className={`px-3 py-2 text-xs text-gray-600 whitespace-nowrap max-w-[240px] ${editableCol ? 'cursor-pointer hover:bg-[#F4F6F1]' : ''} ${isEditing ? '' : 'truncate'}`}
                            title={editableCol ? 'Click to edit' : cell(row[c])}
                            onClick={() => { if (editableCol && !isEditing) { setEditingCell({ row: i, col: c }); setEditValue(cell(row[c]) === '—' ? '' : cell(row[c])) } }}>
                            {isEditing ? (
                              <div className="flex items-center gap-1">
                                <input autoFocus value={editValue} onChange={e => setEditValue(e.target.value)}
                                  onKeyDown={e => { if (e.key === 'Enter') saveCell(i); if (e.key === 'Escape') setEditingCell(null) }}
                                  className="border border-[#8FAE96] rounded px-1.5 py-0.5 text-xs w-full min-w-[120px]" />
                                <button onClick={() => saveCell(i)} disabled={saving} className="text-[#4B6355] flex-shrink-0"><CheckIcon /></button>
                                <button onClick={() => setEditingCell(null)} className="text-gray-400 flex-shrink-0"><XIcon /></button>
                              </div>
                            ) : cell(row[c])}
                          </td>
                        )
                      })}
                      {data.editable && (
                        <td className="px-3 py-2 text-right">
                          <button onClick={() => deleteRow(i)} className="text-gray-300 hover:text-red-500 transition-colors"><TrashIcon /></button>
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

// ── Main page ─────────────────────────────────────────────────────────────────
const TABS = [
  { key: 'overview',  label: 'Overview',  icon: <ChartIcon /> },
  { key: 'models',    label: 'Models',    icon: <CpuIcon /> },
  { key: 'users',     label: 'Users',     icon: <UsersIcon /> },
  { key: 'jobs',      label: 'All jobs',  icon: <JobsIcon /> },
  { key: 'images',    label: 'Images',    icon: <ImagesIcon /> },
  { key: 'vectors',   label: 'Vectors',   icon: <VectorsIcon /> },
  { key: 'requests',  label: 'Requests',  icon: <CheckIcon /> },
  { key: 'system',    label: 'System',    icon: <SystemIcon /> },
  { key: 'database',  label: 'Database',  icon: <DbIcon /> },
  { key: 'limits',    label: 'Limits',    icon: <LimitsIcon /> },
]

export default function AdminPage() {
  const { user, isLoaded } = useUser()
  const router = useRouter()
  const [tab, setTab]             = useState('overview')
  const [authorized, setAuthorized] = useState<boolean | null>(null)
  const API = process.env.NEXT_PUBLIC_API_URL || 'https://timbermap-api-788407107542.us-central1.run.app'

  useEffect(() => {
    if (!isLoaded || !user) return
    fetch(`${API}/superadmin/health`, { headers: { 'x-clerk-id': user.id } })
      .then(r => setAuthorized(r.ok))
      .catch(() => setAuthorized(false))
  }, [isLoaded, user, API])

  useEffect(() => {
    if (authorized === false) router.replace('/dashboard')
  }, [authorized, router])

  if (!isLoaded || authorized === null || authorized === false) {
    return (
      <div className="flex items-center gap-2 text-gray-400 py-16 justify-center">
        <SpinIcon />Checking access...
      </div>
    )
  }

  return (
    <div className="flex min-h-screen">
      {/* Superadmin sidebar — separate from the client nav, with a way out */}
      <aside className="w-56 flex-shrink-0 flex flex-col sticky top-0 h-screen py-5 px-3"
        style={{ background: 'linear-gradient(180deg, #1E3835 0%, #162B28 100%)' }}>
        <a href="/dashboard"
          className="flex items-center justify-center gap-2 text-xs font-medium text-white/80 hover:text-white bg-white/10 hover:bg-white/15 rounded-xl px-3 py-2.5 mb-5 transition-colors">
          ← Salir de superadmin
        </a>
        <p className="text-[10px] font-semibold tracking-widest uppercase text-[#8FAE96] px-3 mb-2">Superadmin</p>
        <nav className="flex flex-col gap-0.5">
          {TABS.map(t => (
            <button key={t.key} onClick={() => setTab(t.key)}
              className={`cursor-pointer flex items-center gap-2.5 px-3 py-2 rounded-xl text-sm text-left transition-colors ${
                tab === t.key ? 'bg-[#4B6355]/40 text-white font-medium' : 'text-white/55 hover:text-white hover:bg-white/10'
              }`}>
              <span className={tab === t.key ? 'text-[#D8E3D2]' : 'text-white/40'}>{t.icon}</span>
              {t.label}
            </button>
          ))}
        </nav>
      </aside>

      <div className="flex-1 min-w-0 p-4 sm:p-6 lg:p-8">
      {/* Header */}
      <div className="mb-6">
        <h1 className="text-2xl font-semibold text-[#1C1C1C]">{TABS.find(t => t.key === tab)?.label}</h1>
      </div>

      {/* Tab content */}
      {tab === 'overview'  && <OverviewTab    clerkId={user!.id} api={API} />}
      {tab === 'models'    && <ModelsTab      clerkId={user!.id} api={API} />}
      {tab === 'users'     && <UsersTab       clerkId={user!.id} api={API} />}
      {tab === 'jobs'      && <AdminJobsTab   clerkId={user!.id} api={API} />}
      {tab === 'images'    && <AllImagesTab   clerkId={user!.id} api={API} />}
      {tab === 'vectors'   && <AllVectorsTab  clerkId={user!.id} api={API} />}
      {tab === 'requests'  && <RequestsTab    clerkId={user!.id} api={API} />}
      {tab === 'system'    && <SystemTab      clerkId={user!.id} api={API} />}
      {tab === 'database'  && <DatabaseTab    clerkId={user!.id} api={API} />}
      {tab === 'limits'    && <LimitsTab      clerkId={user!.id} api={API} />}
      </div>
    </div>
  )
}
