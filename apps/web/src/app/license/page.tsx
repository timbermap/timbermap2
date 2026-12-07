import Link from 'next/link'

export const metadata = { title: 'License Terms — Timbermap' }

export default function LicenseTermsPage() {
  return (
    <div className="min-h-screen bg-[#F7F8F6]">
      <nav className="border-b border-gray-100 bg-white">
        <div className="max-w-3xl mx-auto px-6 py-4 flex items-center justify-between">
          <Link href="/" className="font-semibold text-[#2C5F45] text-lg tracking-wide">Timbermap</Link>
          <div className="flex items-center gap-5 text-sm text-gray-500">
            <Link href="/eula" className="hover:text-[#2C5F45] transition-colors">EULA</Link>
            <Link href="/privacy" className="hover:text-[#2C5F45] transition-colors">Privacy</Link>
            <Link href="/" className="hover:text-[#2C5F45] transition-colors">← Back home</Link>
          </div>
        </div>
      </nav>

      <div className="max-w-3xl mx-auto px-6 py-14">
        <p className="text-xs font-semibold text-[#8FAE96] uppercase tracking-wide mb-2">Legal</p>
        <h1 className="text-3xl font-semibold text-[#223027] mb-2">License Terms</h1>
        <p className="text-sm text-gray-400 mb-10">Last updated: September 5, 2026</p>


        <div className="space-y-8 text-[15px] leading-relaxed text-gray-700">
          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">1. Parties &amp; Acceptance</h2>
            <p>These License Terms (&quot;Terms&quot;) are entered into between <strong>Forestech Uruguay SRL</strong>, a limited liability company (sociedad de responsabilidad limitada) organized under the laws of the Oriental Republic of Uruguay (&quot;Timbermap&quot;, &quot;we&quot;, &quot;us&quot;), and the individual or entity registering for or using the Service (&quot;Customer&quot;, &quot;you&quot;). By creating an account, checking the acceptance box at signup, or otherwise accessing the Service, you agree to be bound by these Terms and by the End User License Agreement (&quot;EULA&quot;) and Privacy Policy incorporated herein by reference. If you accept on behalf of an organization, you represent that you are authorized to bind that organization, in which case &quot;Customer&quot; refers to that organization.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">2. The Service</h2>
            <p>Timbermap operates a software-as-a-service platform (the &quot;Service&quot;) that allows Customers to upload geospatial raster and vector data, run artificial intelligence models against that data, and view, download, and manage the resulting outputs. The scope of the Service — available models, storage allowance, and weekly processing quota — depends on the Customer&apos;s subscription tier (Basic, Pro, or Custom), as described at timbermap.com/pricing. Use of the AI models themselves is additionally governed by the EULA.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">3. Eligibility &amp; Registration</h2>
            <p>You must provide accurate registration information and keep it up to date. You are responsible for maintaining the confidentiality of your account credentials and for all activity that occurs under your account, including activity by teammates you invite under a Pro or Custom plan or by any party you provide shared login credentials to under the Service&apos;s account-sharing feature. You must notify us promptly at contacto@timbermap.com of any suspected unauthorized use.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">4. Fees, Plans &amp; Payment</h2>
            <p>The Basic plan is provided free of charge, subject to the storage and processing limits in effect from time to time. Pro and Custom plan fees, billing frequency, and payment terms are as communicated to Customer by Timbermap (including via invoice, order confirmation, or the Service itself) and form part of these Terms once accepted. Fees are stated and payable in the currency indicated at the time of contracting and are non-refundable except where required by applicable Uruguayan consumer-protection law (Ley N.º 17.250) or expressly agreed in writing. Timbermap may suspend access for accounts with fees more than fifteen (15) days past due, following written notice.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">5. Customer Content</h2>
            <p>Customer retains all right, title, and interest in the imagery, vector files, and other data it uploads to the Service (&quot;Customer Content&quot;), and in the model outputs generated from it. Customer grants Timbermap a limited, non-exclusive license to host, store, reproduce, and process Customer Content solely as necessary to provide the Service. Customer represents and warrants that it holds all rights necessary to upload Customer Content and that doing so does not infringe or misappropriate any third party&apos;s intellectual property, privacy, or other rights, and does not violate export-control or aviation/drone-operation law applicable to the imagery&apos;s capture.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">6. Acceptable Use</h2>
            <p>Customer will not, and will not permit any third party to: (a) upload content it lacks rights to, or content that is unlawful, infringing, or violates the privacy of any person; (b) probe, scan, or attempt to compromise the security or integrity of the Service; (c) use the Service to conduct unlawful surveillance of any individual or property; (d) circumvent storage or processing quotas through automated or abusive means; (e) resell, sublicense, or provide the Service to third parties on a service-bureau basis without Timbermap&apos;s prior written consent; or (f) use the Service in any manner that violates applicable Uruguayan or foreign law. Breach of this Section is grounds for immediate suspension pending investigation.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">7. Intellectual Property</h2>
            <p>Timbermap and its licensors retain all right, title, and interest in and to the Service, including its software, user interface, documentation, and the AI models made available through it, together with all associated intellectual property rights. Except for the limited rights expressly granted under the EULA, no rights are granted to Customer by implication, estoppel, or otherwise.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">8. Confidentiality</h2>
            <p>Each party may disclose non-public information to the other in connection with these Terms (&quot;Confidential Information&quot;). The receiving party will use Confidential Information only to perform its obligations under these Terms, will protect it using at least the same degree of care it uses for its own confidential information (and no less than reasonable care), and will not disclose it to third parties except to personnel and subcontractors bound by confidentiality obligations at least as protective as those in this Section. This Section does not apply to information that is or becomes public through no fault of the receiving party, was already known to it, or must be disclosed by law (in which case the receiving party will give prompt notice where legally permitted).</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">9. Disclaimers</h2>
            <p>Except as expressly stated in these Terms, the Service is provided &quot;as is&quot; and &quot;as available&quot;, without warranties of any kind, whether express, implied, or statutory, including implied warranties of merchantability, fitness for a particular purpose, and non-infringement, to the maximum extent permitted under Uruguayan law. Timbermap does not warrant that the Service will be uninterrupted or error-free. AI model outputs are estimates and are subject to the accuracy limitations described in the EULA.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">10. Limitation of Liability</h2>
            <p>To the maximum extent permitted by applicable law, neither party will be liable to the other for indirect, incidental, special, consequential, or punitive damages, or for loss of profits, revenue, or data, arising out of or relating to these Terms, whether in contract, tort, or otherwise, even if advised of the possibility of such damages. Each party&apos;s aggregate liability arising out of or relating to these Terms will not exceed the fees paid or payable by Customer to Timbermap in the twelve (12) months preceding the event giving rise to the claim. This Section does not limit liability that cannot be limited under mandatory Uruguayan law, including liability for willful misconduct (dolo) or gross negligence (culpa grave).</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">11. Indemnification</h2>
            <p>Customer will indemnify and hold Timbermap harmless from third-party claims arising from Customer Content or Customer&apos;s breach of Section 5 or 6 of these Terms, including reasonable attorneys&apos; fees, provided Timbermap gives Customer prompt written notice of the claim and reasonable cooperation in its defense.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">12. Term &amp; Termination</h2>
            <p>These Terms remain in effect for as long as Customer maintains an account or active subscription. Customer may terminate at any time by deleting its account or, for Pro/Custom plans, by written notice per the applicable order. Timbermap may suspend or terminate Customer&apos;s access for material breach not cured within fifteen (15) days of written notice, or immediately for breaches of Section 6. Upon termination, Customer&apos;s right to access the Service ends; Timbermap may delete Customer Content after a commercially reasonable grace period, except where retention is required by law.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">13. Governing Law &amp; Jurisdiction</h2>
            <p>These Terms are governed by the laws of the Oriental Republic of Uruguay, without regard to its conflict-of-laws principles. The parties submit to the exclusive jurisdiction of the ordinary courts of the city of Montevideo, Uruguay, for any dispute arising out of or relating to these Terms, waiving any other venue to which either party might be entitled.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">14. General Provisions</h2>
            <p>These Terms, together with the EULA and Privacy Policy, constitute the entire agreement between the parties regarding the Service and supersede prior agreements on the subject. If any provision is held unenforceable, the remaining provisions continue in full force. Neither party may assign these Terms without the other&apos;s consent, except that Timbermap may assign them in connection with a merger, acquisition, or sale of substantially all its assets. Timbermap may update these Terms from time to time; material changes will be notified through the Service or by email to Customer&apos;s registered address, and continued use after the effective date constitutes acceptance.</p>
          </section>

          <section>
            <h2 className="text-lg font-semibold text-[#223027] mb-2">15. Notices</h2>
            <p>Notices under these Terms should be sent to contacto@timbermap.com. Timbermap will send notices to the email address associated with Customer&apos;s account.</p>
          </section>

          <section className="pt-6 border-t border-gray-100">
            <h2 className="text-lg font-semibold text-[#223027] mb-2">Related documents</h2>
            <p className="flex flex-wrap gap-x-2 gap-y-1">
              <Link href="/eula" className="text-[#4B6355] font-medium hover:underline">End User License Agreement (EULA)</Link>
              <span className="text-gray-300">·</span>
              <Link href="/privacy" className="text-[#4B6355] font-medium hover:underline">Privacy Policy</Link>
            </p>
          </section>
        </div>
      </div>
    </div>
  )
}
