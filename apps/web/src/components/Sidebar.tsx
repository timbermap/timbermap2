'use client'
import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { UserButton, useUser } from '@clerk/nextjs'
import { useState, useEffect } from 'react'
import SubscriptionPage from './SubscriptionPage'
import TeamPage from './TeamPage'
import EmailAliasesPage from './EmailAliasesPage'

const nav = [
  { label: 'Dashboard', href: '/dashboard', icon: <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4 flex-shrink-0"><path fillRule="evenodd" d="M9.293 2.293a1 1 0 0 1 1.414 0l7 7A1 1 0 0 1 17 11h-1v6a1 1 0 0 1-1 1h-2a1 1 0 0 1-1-1v-3a1 1 0 0 0-1-1H9a1 1 0 0 0-1 1v3a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1v-6H3a1 1 0 0 1-.707-1.707l7-7Z" clipRule="evenodd"/></svg> },
  { label: 'Images',    href: '/dashboard/images', icon: <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4 flex-shrink-0"><path fillRule="evenodd" d="M1 5.25A2.25 2.25 0 0 1 3.25 3h13.5A2.25 2.25 0 0 1 19 5.25v9.5A2.25 2.25 0 0 1 16.75 17H3.25A2.25 2.25 0 0 1 1 14.75v-9.5Zm1.5 5.81v3.69c0 .414.336.75.75.75h13.5a.75.75 0 0 0 .75-.75v-2.69l-2.22-2.219a.75.75 0 0 0-1.06 0l-1.91 1.909.47.47a.75.75 0 1 1-1.06 1.06L6.53 8.091a.75.75 0 0 0-1.06 0l-2.97 2.97ZM12 7a1 1 0 1 1-2 0 1 1 0 0 1 2 0Z" clipRule="evenodd"/></svg> },
  { label: 'Vectors',   href: '/dashboard/vectors', icon: <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4 flex-shrink-0"><path fillRule="evenodd" d="M8.157 2.176a1.5 1.5 0 0 0-1.147 0l-4.084 1.69A1.5 1.5 0 0 0 2 5.25v10.877a1.5 1.5 0 0 0 2.074 1.386l3.51-1.452 4.26 1.762a1.5 1.5 0 0 0 1.146 0l4.083-1.69A1.5 1.5 0 0 0 18 14.75V3.872a1.5 1.5 0 0 0-2.073-1.386l-3.51 1.452-4.26-1.762ZM7.5 5v11.25L5 17.5V5.75l2.5-1.034V5Zm2.5 11.25V5L12.5 3.75v11.25L10 16.25Zm2.5.5v-11.5l2.5-1.034V14.25l-2.5 1.034v-.5.466Z" clipRule="evenodd"/></svg> },
  { label: 'Models',    href: '/dashboard/models', icon: <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4 flex-shrink-0"><path d="M14 6H6v8h8V6Z"/><path fillRule="evenodd" d="M9.25 3V1.75a.75.75 0 0 1 1.5 0V3h1.5V1.75a.75.75 0 0 1 1.5 0V3h.5A2.75 2.75 0 0 1 17 5.75v.5h1.25a.75.75 0 0 1 0 1.5H17v1.5h1.25a.75.75 0 0 1 0 1.5H17v1.5h1.25a.75.75 0 0 1 0 1.5H17v.5A2.75 2.75 0 0 1 14.25 17h-.5v1.25a.75.75 0 0 1-1.5 0V17h-1.5v1.25a.75.75 0 0 1-1.5 0V17h-1.5v1.25a.75.75 0 0 1-1.5 0V17h-.5A2.75 2.75 0 0 1 3 14.25v-.5H1.75a.75.75 0 0 1 0-1.5H3v-1.5H1.75a.75.75 0 0 1 0-1.5H3v-1.5H1.75a.75.75 0 0 1 0-1.5H3v-.5A2.75 2.75 0 0 1 5.75 3h.5V1.75a.75.75 0 0 1 1.5 0V3h1.5ZM4.5 5.75c0-.69.56-1.25 1.25-1.25h8.5c.69 0 1.25.56 1.25 1.25v8.5c0 .69-.56 1.25-1.25 1.25h-8.5c-.69 0-1.25-.56-1.25-1.25v-8.5Z" clipRule="evenodd"/></svg> },
  { label: 'Jobs',      href: '/dashboard/jobs', icon: <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4 flex-shrink-0"><path fillRule="evenodd" d="M15.988 3.012A2.25 2.25 0 0 1 18 5.25v6.5A2.25 2.25 0 0 1 15.75 14H13.5V7A2.5 2.5 0 0 0 11 4.5H8.128a2.252 2.252 0 0 1 1.884-1.488A2.25 2.25 0 0 1 12.25 1h1.5a2.25 2.25 0 0 1 2.238 2.012ZM11.5 3.25a.75.75 0 0 1 .75-.75h1.5a.75.75 0 0 1 .75.75v.25h-3v-.25Z" clipRule="evenodd"/><path fillRule="evenodd" d="M2 7a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V7Zm2 3.25a.75.75 0 0 1 .75-.75h4.5a.75.75 0 0 1 0 1.5h-4.5a.75.75 0 0 1-.75-.75Zm0 3.5a.75.75 0 0 1 .75-.75h4.5a.75.75 0 0 1 0 1.5h-4.5a.75.75 0 0 1-.75-.75Z" clipRule="evenodd"/></svg> },
  { label: 'Map',       href: '/dashboard/map', icon: <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4 flex-shrink-0"><path fillRule="evenodd" d="m9.69 18.933.003.001C9.89 19.02 10 19 10 19s.11.02.308-.066l.002-.001.006-.003.018-.008a5.741 5.741 0 0 0 .281-.14c.186-.096.446-.24.757-.433.62-.384 1.445-.966 2.274-1.765C15.302 14.988 17 12.493 17 9A7 7 0 1 0 3 9c0 3.492 1.698 5.988 3.355 7.584a13.731 13.731 0 0 0 2.273 1.765 11.842 11.842 0 0 0 .788.472l.018.008.006.003ZM10 11.25a2.25 2.25 0 1 0 0-4.5 2.25 2.25 0 0 0 0 4.5Z" clipRule="evenodd"/></svg> },
]

const annotationNav = { label: 'Anotación', href: '/dashboard/annotation', icon: <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" className="w-4 h-4 flex-shrink-0"><path d="m5.433 13.917 1.262-3.155A4 4 0 0 1 7.58 9.42l6.92-6.918a2.121 2.121 0 0 1 3 3l-6.92 6.918c-.383.383-.84.685-1.343.886l-3.154 1.262a.5.5 0 0 1-.65-.65Z"/><path d="M3.5 5.75c0-.69.56-1.25 1.25-1.25H10A.75.75 0 0 0 10 3H4.75A2.75 2.75 0 0 0 2 5.75v9.5A2.75 2.75 0 0 0 4.75 18h9.5A2.75 2.75 0 0 0 17 15.25V10a.75.75 0 0 0-1.5 0v5.25c0 .69-.56 1.25-1.25 1.25h-9.5c-.69 0-1.25-.56-1.25-1.25v-9.5Z"/></svg> }

const API = process.env.NEXT_PUBLIC_API_URL || 'https://timbermap-api-tjrp7tcqaa-uc.a.run.app'

export default function Sidebar() {
  const path = usePathname()
  const { user, isLoaded } = useUser()
  const [collapsed, setCollapsed]     = useState(true)
  const [isSuperadmin, setIsSuperadmin] = useState(false)
  const [teamsEnabled, setTeamsEnabled] = useState(false)
  const [aliasesEnabled, setAliasesEnabled] = useState(false)
  // Sección "Anotación": solo para quien puede anotar (hoy superadmin; el
  // backend decide en /annotation/me y revalida en cada endpoint).
  const [canAnnotate, setCanAnnotate] = useState(false)

  useEffect(() => {
    const stored = localStorage.getItem('sidebar-collapsed')
    if (stored !== null) setCollapsed(stored === 'true')
  }, [])

  useEffect(() => {
    if (!isLoaded || !user) return
    fetch(`${API}/superadmin/am-i-admin`, { headers: { 'x-clerk-id': user.id } })
      .then(r => r.ok ? r.json() : null)
      .then(d => { if (d?.is_superadmin) setIsSuperadmin(true) })
      .catch(() => {})
    fetch(`${API}/annotation/me`, { headers: { 'x-clerk-id': user.id } })
      .then(r => r.ok ? r.json() : null)
      .then(d => setCanAnnotate(!!d?.can_annotate))
      .catch(() => {})
    fetch(`${API}/account/me`, { headers: { 'x-clerk-id': user.id } })
      .then(r => r.ok ? r.json() : null)
      .then(d => {
        setTeamsEnabled(!!d?.teams_enabled)
        setAliasesEnabled(!!d?.aliases_enabled)
      })
      .catch(() => {})
  }, [isLoaded, user])

  // Teams and Share account are plan perks by default (disabled for Basic),
  // but superadmin can override either per account — don't show a tab the
  // backend would just reject.
  const showTeam = teamsEnabled

  function toggle() {
    const next = !collapsed
    setCollapsed(next)
    localStorage.setItem('sidebar-collapsed', String(next))
  }

  const w = collapsed ? 'w-16' : 'w-60'

  return (
    <>
      <aside className={`fixed left-0 top-0 h-full flex flex-col transition-all duration-200 z-30 ${w}`}
        style={{ background: 'linear-gradient(180deg, #1E3835 0%, #162B28 100%)' }}>

        {/* Logo */}
        <div className="px-3 py-4 border-b border-white/8 flex items-center justify-between min-h-[64px]">
          {!collapsed ? (
            <Link href="/" className="flex items-center">
              <svg width="160" height="40" viewBox="0 0 300 72" fill="none" xmlns="http://www.w3.org/2000/svg">
                <g transform="translate(2,1) scale(1.35)">
                  <path d="M20 4C12 4 6 10 6 18c0 11 14 18 14 18s14-7 14-18c0-8-6-14-14-14Z" fill="#8FAE96"/>
                  <circle cx="20" cy="13.5" r="4.3" fill="#223027"/>
                  <circle cx="14.5" cy="21.5" r="3.6" fill="#223027"/>
                  <circle cx="25.5" cy="21.5" r="3.6" fill="#223027"/>
                </g>
                <text x="68" y="28" fontFamily="'Plus Jakarta Sans',system-ui,sans-serif" fontSize="26" fontWeight="700" letterSpacing="2" fill="#FFFFFF">TIMBERMAP</text>
                <text x="68" y="46" fontFamily="'Plus Jakarta Sans',system-ui,sans-serif" fontSize="12" fontWeight="400" fill="rgba(255,255,255,0.4)">Powered by Forestech Uy</text>
              </svg>
            </Link>
          ) : (
            <Link href="/" className="mx-auto">
              <svg width="40" height="40" viewBox="0 0 40 40" fill="none" xmlns="http://www.w3.org/2000/svg">
                <path d="M20 4C12 4 6 10 6 18c0 11 14 18 14 18s14-7 14-18c0-8-6-14-14-14Z" fill="#8FAE96"/>
                <circle cx="20" cy="13.5" r="4.3" fill="#223027"/>
                <circle cx="14.5" cy="21.5" r="3.6" fill="#223027"/>
                <circle cx="25.5" cy="21.5" r="3.6" fill="#223027"/>
              </svg>
            </Link>
          )}
        </div>

        {/* Nav */}
        <nav className="flex-1 px-2 py-3 space-y-0.5 overflow-y-auto">
          {[...nav, ...(canAnnotate ? [annotationNav] : [])].map(item => {
            const active = path === item.href || (item.href !== '/dashboard' && path.startsWith(item.href))
            return (
              <Link key={item.href} href={item.href}
                title={collapsed ? item.label : undefined}
                className={`flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm transition-all ${collapsed ? 'justify-center' : ''} ${
                  active ? 'bg-[#4B6355]/30 text-white font-medium' : 'text-white/55 hover:text-white hover:bg-white/10'
                }`}>
                <span className={active ? 'text-[#D8E3D2]' : 'text-white/35'}>{item.icon}</span>
                {!collapsed && <span className="truncate">{item.label}</span>}
              </Link>
            )
          })}
        </nav>

        {/* Footer */}
        <div className="border-t border-white/8 px-3 py-3">
          <div className={`flex items-center ${collapsed ? 'justify-center' : 'gap-3'} px-1 py-1`}>
            <UserButton
              appearance={{
                elements: {
                  // Hides the "Connected accounts" section of Clerk's
                  // built-in Account/Profile page — Clerk doesn't expose a
                  // prop for this, only a documented element key to target.
                  profileSection__connectedAccounts: 'hidden',
                  profilePage__connectedAccounts: 'hidden',
                },
              }}>
              <UserButton.MenuItems>
                <UserButton.Link
                  label="Stats"
                  labelIcon={
                    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" width="16" height="16">
                      <path d="M15.5 2A1.5 1.5 0 0 0 14 3.5v13a1.5 1.5 0 0 0 3 0v-13A1.5 1.5 0 0 0 15.5 2ZM9.5 6A1.5 1.5 0 0 0 8 7.5v9a1.5 1.5 0 0 0 3 0v-9A1.5 1.5 0 0 0 9.5 6ZM3.5 10A1.5 1.5 0 0 0 2 11.5v5a1.5 1.5 0 0 0 3 0v-5A1.5 1.5 0 0 0 3.5 10Z"/>
                    </svg>
                  }
                  href="/dashboard/stats"
                />
                {isSuperadmin && (
                  <UserButton.Link
                    label="Superadmin"
                    labelIcon={
                      <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" width="16" height="16">
                        <path d="M14 6H6v8h8V6Z"/>
                        <path fillRule="evenodd" d="M9.25 3V1.75a.75.75 0 0 1 1.5 0V3h1.5V1.75a.75.75 0 0 1 1.5 0V3h.5A2.75 2.75 0 0 1 17 5.75v.5h1.25a.75.75 0 0 1 0 1.5H17v1.5h1.25a.75.75 0 0 1 0 1.5H17v1.5h1.25a.75.75 0 0 1 0 1.5H17v.5A2.75 2.75 0 0 1 14.25 17h-.5v1.25a.75.75 0 0 1-1.5 0V17h-1.5v1.25a.75.75 0 0 1-1.5 0V17h-1.5v1.25a.75.75 0 0 1-1.5 0V17h-.5A2.75 2.75 0 0 1 3 14.25v-.5H1.75a.75.75 0 0 1 0-1.5H3v-1.5H1.75a.75.75 0 0 1 0-1.5H3v-1.5H1.75a.75.75 0 0 1 0-1.5H3v-.5A2.75 2.75 0 0 1 5.75 3h.5V1.75a.75.75 0 0 1 1.5 0V3h1.5ZM4.5 5.75c0-.69.56-1.25 1.25-1.25h8.5c.69 0 1.25.56 1.25 1.25v8.5c0 .69-.56 1.25-1.25 1.25h-8.5c-.69 0-1.25-.56-1.25-1.25v-8.5Z" clipRule="evenodd"/>
                      </svg>
                    }
                    href="/dashboard/admin"
                  />
                )}
              </UserButton.MenuItems>
              {/* Bare label="account"/"security" (no url/children) reorders
                  Clerk's built-in pages instead of replacing them — this is
                  what lets our custom pages interleave in a specific order:
                  Profile, Share account, Manage team, Security, Subscription. */}
              <UserButton.UserProfilePage label="account" />
              {aliasesEnabled && (
                <UserButton.UserProfilePage
                  label="Share account"
                  url="share-account"
                  labelIcon={
                    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" width="16" height="16">
                      <path d="M3 4a2 2 0 0 0-2 2v1.161l8.441 4.221a1.25 1.25 0 0 0 1.118 0L19 7.162V6a2 2 0 0 0-2-2H3Z"/>
                      <path d="M19 8.839l-7.77 3.885a2.75 2.75 0 0 1-2.46 0L1 8.839V14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V8.839Z"/>
                    </svg>
                  }>
                  <EmailAliasesPage compact />
                </UserButton.UserProfilePage>
              )}
              {showTeam && (
                <UserButton.UserProfilePage
                  label="Manage team"
                  url="team"
                  labelIcon={
                    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" width="16" height="16">
                      <path d="M10 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM6 11a2 2 0 1 0 0-4 2 2 0 0 0 0 4ZM3 15.5C3 13.567 5.239 12 8 12c.34 0 .672.024.994.07C8.373 12.85 8 13.86 8 15v.5A1.5 1.5 0 0 0 9.5 17h-5A1.5 1.5 0 0 1 3 15.5ZM14 11a2 2 0 1 0 0-4 2 2 0 0 0 0 4Z"/>
                      <path d="M17 15.5A1.5 1.5 0 0 1 15.5 17h-5A1.5 1.5 0 0 1 9 15.5v-.657C9 12.686 11.239 11 14 11s5 1.686 5 3.843v.657Z"/>
                    </svg>
                  }>
                  <TeamPage compact />
                </UserButton.UserProfilePage>
              )}
              <UserButton.UserProfilePage label="security" />
              <UserButton.UserProfilePage
                label="Subscription"
                url="subscription"
                labelIcon={
                  <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" width="16" height="16">
                    <path fillRule="evenodd" d="M2.5 4A1.5 1.5 0 0 0 1 5.5V6h18v-.5A1.5 1.5 0 0 0 17.5 4h-15ZM19 8.5H1v6A1.5 1.5 0 0 0 2.5 16h15a1.5 1.5 0 0 0 1.5-1.5v-6ZM3 13.25a.75.75 0 0 1 .75-.75h1.5a.75.75 0 0 1 0 1.5h-1.5a.75.75 0 0 1-.75-.75Zm4.75-.75a.75.75 0 0 0 0 1.5h3.5a.75.75 0 0 0 0-1.5h-3.5Z" clipRule="evenodd"/>
                  </svg>
                }>
                <SubscriptionPage />
              </UserButton.UserProfilePage>
            </UserButton>
            {!collapsed && (
              <span className="text-white/40 text-xs truncate">
                {user?.firstName || user?.emailAddresses?.[0]?.emailAddress?.split('@')[0]}
              </span>
            )}
          </div>
        </div>
      </aside>

      {/* Toggle button */}
      <button onClick={toggle}
        className="fixed top-1/2 -translate-y-1/2 z-40 w-5 h-10 flex items-center justify-center bg-[#1E3835] border border-white/10 rounded-r-lg hover:bg-[#4B6355] transition-all shadow-md"
        style={{ left: collapsed ? '64px' : '240px' }}
        title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}>
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor"
          className={`w-3 h-3 text-white/50 transition-transform duration-200 ${collapsed ? '' : 'rotate-180'}`}>
          <path fillRule="evenodd" d="M11.78 5.22a.75.75 0 0 1 0 1.06L8.06 10l3.72 3.72a.75.75 0 1 1-1.06 1.06l-4.25-4.25a.75.75 0 0 1 0-1.06l4.25-4.25a.75.75 0 0 1 1.06 0Z" clipRule="evenodd"/>
        </svg>
      </button>
    </>
  )
}