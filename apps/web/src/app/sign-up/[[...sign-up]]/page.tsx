'use client'
import { SignUp, ClerkLoading, ClerkLoaded } from '@clerk/nextjs'
import Link from 'next/link'
import { usePathname } from 'next/navigation'

export default function SignUpPage() {
  const pathname = usePathname()
  // Clerk owns everything under /sign-up/* (routing="path"), including the
  // OAuth handshake screen at /sign-up/sso-callback — a blank white card
  // with just a spinner, rendered entirely inside Clerk's widget. This
  // shell still renders around it, so show our own message alongside it.
  const isSsoCallback = pathname?.includes('sso-callback')

  return (
    <div className="min-h-screen flex flex-col items-center justify-center bg-[#14231C] px-6 py-16">
      <Link href="/" className="mb-10">
        <svg width="150" height="36" viewBox="0 0 300 72" fill="none" xmlns="http://www.w3.org/2000/svg">
          <g transform="translate(2,1) scale(1.35)">
            <path d="M20 4C12 4 6 10 6 18c0 11 14 18 14 18s14-7 14-18c0-8-6-14-14-14Z" fill="#8FAE96"/>
            <circle cx="20" cy="13.5" r="4.3" fill="#223027"/>
            <circle cx="14.5" cy="21.5" r="3.6" fill="#223027"/>
            <circle cx="25.5" cy="21.5" r="3.6" fill="#223027"/>
          </g>
          <text x="68" y="28" fontFamily="'Plus Jakarta Sans',system-ui,sans-serif" fontSize="26" fontWeight="700" letterSpacing="2" fill="#F0F7F6">TIMBERMAP</text>
          <text x="68" y="46" fontFamily="'Plus Jakarta Sans',system-ui,sans-serif" fontSize="12" fontWeight="400" fill="#8FAE96">Powered by Forestech Uy</text>
        </svg>
      </Link>

      {isSsoCallback && (
        <p className="text-[#D8E3D2] text-sm mb-4">Preparando tu cuenta...</p>
      )}

      <ClerkLoading>
        <div className="flex flex-col items-center gap-4 py-10">
          <span className="w-8 h-8 border-2 border-[#4B6355] border-t-transparent rounded-full animate-spin"/>
          <p className="text-[#D8E3D2] text-sm font-medium">Creating account…</p>
        </div>
      </ClerkLoading>

      <ClerkLoaded>
        <SignUp
          path="/sign-up"
          routing="path"
          forceRedirectUrl="/dashboard"
          appearance={{
            elements: {
              rootBox: 'w-full max-w-sm',
              card: 'shadow-2xl border-0 rounded-2xl w-full',
              formButtonPrimary: 'bg-[#2C5F45] hover:bg-[#3D7A5A] text-white text-sm',
              footerActionLink: 'text-[#4B6355] hover:text-[#405448]',
              formFieldInput: 'focus:border-[#8FAE96] focus:ring-[#8FAE96]',
            }
          }}
        />
      </ClerkLoaded>

      <Link href="/" className="mt-6 text-sm text-[#8FAE96] hover:text-[#D8E3D2] transition-colors">
        ← Back to timbermap.com
      </Link>

      <style>{`
        @import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@300;400;500;600;700&display=swap');
      `}</style>
    </div>
  )
}
