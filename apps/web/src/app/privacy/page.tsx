import Link from 'next/link'

export const metadata = { title: 'Privacy Policy — Timbermap' }

export default function PrivacyPage() {
  return (
    <div className="min-h-screen bg-[#F7F8F6]">
      <nav className="border-b border-gray-100 bg-white">
        <div className="max-w-3xl mx-auto px-6 py-4 flex items-center justify-between">
          <Link href="/" className="font-semibold text-[#2C5F45] text-lg tracking-wide">Timbermap</Link>
          <div className="flex items-center gap-5 text-sm text-gray-500">
            <Link href="/license" className="hover:text-[#2C5F45] transition-colors">License Terms</Link>
            <Link href="/eula" className="hover:text-[#2C5F45] transition-colors">EULA</Link>
            <Link href="/" className="hover:text-[#2C5F45] transition-colors">← Back home</Link>
          </div>
        </div>
      </nav>

      <div className="max-w-3xl mx-auto px-6 py-14">
        <p className="text-xs font-semibold text-[#8FAE96] uppercase tracking-wide mb-2">Legal</p>
        <h1 className="text-3xl font-semibold text-[#223027] mb-2">Privacy Policy</h1>
        <p className="text-sm text-gray-400 mb-10">Last updated: September 5, 2026</p>


        <div className="space-y-8 text-[15px] leading-relaxed text-gray-700">
          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">1. Who We Are</h2>
            <p>This Privacy Policy describes how <strong>Forestech Uruguay SRL</strong> (&quot;Timbermap&quot;, &quot;we&quot;, &quot;us&quot;), a limited liability company organized under the laws of the Oriental Republic of Uruguay, collects, uses, and protects personal data in connection with the Timbermap platform (the &quot;Service&quot;). This Policy is issued in accordance with Uruguay&apos;s Law No. 18.331 on the Protection of Personal Data and Habeas Data Action, its regulatory decree, and the guidance of the Unidad Reguladora y de Control de Datos Personales (&quot;URCDP&quot;).</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">2. Data We Collect</h2>
            <p>We collect: (a) <strong>account data</strong> — name, email address, username, and authentication data, collected via our authentication provider (Clerk) at sign-up; (b) <strong>Customer Content</strong> — the geospatial imagery and vector files you upload, and the Model Outputs generated from them; (c) <strong>usage data</strong> — logs of jobs run, storage consumed, and features used, for billing, quota enforcement, and service reliability; and (d) <strong>communications</strong> — messages you send us via the contact form or support channels.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">3. How We Use Data</h2>
            <p>We use personal data to: provide and maintain the Service, including running AI models against Customer Content you submit; authenticate accounts and manage team access; enforce plan storage and processing limits; send transactional notifications (e.g. job completion, billing); respond to support requests; and improve the reliability and accuracy of the Service. We do not sell personal data.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">4. Legal Basis for Processing</h2>
            <p>We process personal data on the basis of: performance of the contract formed by our License Terms (to provide the Service you signed up for); our legitimate interest in operating and securing the Service; and, where applicable, your consent, which you may withdraw at any time by contacting us or deleting your account, without affecting the lawfulness of processing carried out before withdrawal.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">5. Where Data Is Stored</h2>
            <p>The Service is hosted on Google Cloud Platform infrastructure located in the United States. By using the Service, you acknowledge that your account data and Customer Content are transferred to and stored in the United States, a jurisdiction whose data-protection framework may differ from Uruguay&apos;s. We contract with our infrastructure providers under terms requiring appropriate technical and organizational safeguards for the data they process on our behalf.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">6. Data Sharing</h2>
            <p>We share personal data only with: (a) infrastructure and service providers who process it on our behalf under contract (e.g. Google Cloud for hosting and storage, Clerk for authentication, Resend for transactional email) — each bound to use the data solely to provide their service to us; (b) other members of your team or account, if you join or create one, to the extent inherent in the Service&apos;s shared-workspace design; and (c) authorities, where required by law or a valid legal process. We do not share Customer Content with other customers or use it to train Models made available to third parties, except as described in the EULA.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">7. Data Retention</h2>
            <p>We retain account data and Customer Content for as long as your account remains active, and for a reasonable period thereafter to allow recovery of an accidentally deleted account, comply with legal obligations, and resolve disputes. You may request deletion of your account and associated Customer Content at any time; deletion is generally completed within a commercially reasonable period, except for data we are required to retain by law.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">8. Security</h2>
            <p>We apply technical and organizational measures designed to protect personal data against unauthorized access, alteration, disclosure, or destruction, including access controls, encryption in transit, and restricted internal access to Customer Content. No system is completely secure, and we cannot guarantee absolute security.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">9. Your Rights</h2>
            <p>Under Law No. 18.331, you have the right to access, rectify, update, and — where applicable — request deletion of your personal data, and to be informed of any assignment of it (habeas data). You may also object to processing carried out on the basis of our legitimate interest. To exercise these rights, contact us at contacto@timbermap.com. If you believe your rights have not been adequately addressed, you may lodge a complaint with the URCDP.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">10. Cookies</h2>
            <p>We use essential cookies to maintain your authenticated session and basic preferences (such as sidebar state). We do not use third-party advertising cookies. Our authentication provider (Clerk) may set additional cookies necessary for sign-in to function.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">11. Children&apos;s Privacy</h2>
            <p>The Service is intended for business use and is not directed at individuals under 18. We do not knowingly collect personal data from minors.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">12. Changes to This Policy</h2>
            <p>We may update this Privacy Policy from time to time. Material changes will be notified through the Service or by email to your registered address. The &quot;Last updated&quot; date above reflects the most recent revision.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">13. Contact</h2>
            <p>Questions or requests regarding this Privacy Policy can be sent to contacto@timbermap.com.</p>
          </section>

          <section className="pt-6 border-t border-gray-100">
            <h2 className="text-lg font-semibold text-[#223027] mb-2">Related documents</h2>
            <p className="flex flex-wrap gap-x-2 gap-y-1">
              <Link href="/license" className="text-[#4B6355] font-medium hover:underline">License Terms</Link>
              <span className="text-gray-300">·</span>
              <Link href="/eula" className="text-[#4B6355] font-medium hover:underline">End User License Agreement (EULA)</Link>
            </p>
          </section>
        </div>
      </div>
    </div>
  )
}
