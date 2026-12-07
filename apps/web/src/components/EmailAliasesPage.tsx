'use client'
import { useUser, useReverification } from '@clerk/nextjs'
import { useState } from 'react'

const SpinIcon = () => <svg className="animate-spin w-4 h-4" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24"><circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4"/><path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"/></svg>
const CheckIcon = () => <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor" width="14" height="14"><path fillRule="evenodd" d="M16.704 4.153a.75.75 0 0 1 .143 1.052l-8 10.5a.75.75 0 0 1-1.127.075l-4.5-4.5a.75.75 0 0 1 1.06-1.06l3.894 3.893 7.48-9.817a.75.75 0 0 1 1.05-.143Z" clipRule="evenodd"/></svg>

export default function EmailAliasesPage({ compact = false }: { compact?: boolean }) {
  const { user, isLoaded } = useUser()

  // Shared username + password — works for any account, including
  // Google-linked ones, since it never touches the email at all (Clerk
  // treats an OAuth-sourced email as immutable and rejects new email
  // aliases for that user).
  const [sharedUsername, setSharedUsername] = useState('')
  const [sharedPassword, setSharedPassword] = useState('')
  const [credBusy, setCredBusy] = useState(false)
  const [credError, setCredError] = useState('')
  const [credSuccess, setCredSuccess] = useState(false)
  const updateUsername = useReverification((username: string) => {
    if (!user) throw new Error('Not signed in')
    return user.update({ username })
  })
  const updatePassword = useReverification((newPassword: string) => {
    if (!user) throw new Error('Not signed in')
    return user.updatePassword({ newPassword })
  })

  if (!isLoaded || !user) {
    return (
      <div className="flex items-center gap-2 text-gray-400 py-16 justify-center text-sm">
        <SpinIcon />Loading...
      </div>
    )
  }

  async function createSharedCredential(e: React.FormEvent) {
    e.preventDefault()
    const username = sharedUsername.trim()
    if (!username || !sharedPassword || !user) return
    setCredBusy(true); setCredError(''); setCredSuccess(false)
    try {
      await updateUsername(username)
      await updatePassword(sharedPassword)
      await user.reload()
      setCredSuccess(true)
      setSharedPassword('')
    } catch (err: unknown) {
      console.error('createSharedCredential failed', err)
      const msg = (err as { errors?: { message?: string }[] })?.errors?.[0]?.message
      setCredError(msg || (err instanceof Error ? err.message : 'Could not set the shared login'))
    } finally { setCredBusy(false) }
  }

  return (
    <div className={`max-w-lg ${compact ? 'max-h-[70vh] overflow-y-auto pr-1' : ''}`}>
      <h1 className="text-lg font-semibold text-[#223027] mb-1">Share account</h1>
      <p className="text-sm text-gray-400 mb-6">
        Give someone else access to this exact account — same data, same team, same quota. Anyone with the credentials below can also reset them, so only share with people you trust.
      </p>

      <div className="bg-white border border-gray-100 rounded-2xl p-5">
        <p className="text-xs font-medium tracking-widest uppercase text-gray-400 mb-1">Shared login</p>
        <p className="text-xs text-gray-400 mb-3">
          A username and password anyone can use to sign in directly to this account, separate from your own login.
        </p>
        {user.username && (
          <div className="flex items-center gap-2 mb-3 text-sm text-gray-700">
            <span className="text-[#4B6355]"><CheckIcon /></span>
            Current shared username: <span className="font-semibold">{user.username}</span>
          </div>
        )}
        <form onSubmit={createSharedCredential} className="space-y-2">
          <input value={sharedUsername} onChange={e => setSharedUsername(e.target.value)}
            placeholder={user.username || 'e.g. acme-team'} required minLength={4}
            className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm text-gray-700 focus:outline-none focus:border-[#8FAE96] focus:ring-1 focus:ring-[#8FAE96]" />
          <input type="password" value={sharedPassword} onChange={e => setSharedPassword(e.target.value)}
            placeholder="New shared password" required minLength={8}
            className="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm text-gray-700 focus:outline-none focus:border-[#8FAE96] focus:ring-1 focus:ring-[#8FAE96]" />
          <button type="submit" disabled={credBusy}
            className="w-full bg-[#4B6355] hover:bg-[#405448] text-white text-sm font-medium px-4 py-2 rounded-xl transition-colors disabled:opacity-50 cursor-pointer">
            {credBusy ? 'Saving...' : user.username ? 'Update shared login' : 'Set shared login'}
          </button>
        </form>
        {credError && <p className="text-xs text-red-500 mt-2">{credError}</p>}
        {credSuccess && <p className="text-xs text-[#4B6355] mt-2">Shared login set — give your teammate the username and password above.</p>}
      </div>
    </div>
  )
}
