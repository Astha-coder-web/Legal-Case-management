import { useState } from 'react'
import packageInfo from '../../../package.json'
import { authRequest } from '../../Auth/authApi.js'
import { useAuth } from '../../Auth/useAuth.js'
import PlanPricingGrid from './PlanPricingGrid.jsx'
import PushNotificationSettings from './PushNotificationSettings.jsx'
import SecuritySettingsPage from './SecuritySettingsPage.jsx'
import './settingsPage.css'

const sections = [
  ['profile', 'My Profile', '◉'],
  ['security', 'Security', '◇'],
  ['notifications', 'Notifications', '♧'],
  ['appearance', 'Appearance', '◐'],
  ['region', 'Language & Region', '⌖'],
  ['professional', 'Professional Details', '§'],
  ['subscription', 'My Plan & Subscription', '◇'],
  ['payments', 'Payment Preferences', '₹'],
  ['help', 'Help & Support', '?'],
]

const notificationItems = [
  ['Hearing date reminders', true],
  ['Case updates', false],
  ['Upcoming deadlines', false],
  ['Payment received notifications', false],
  ['Pending payment reminders', false],
  ['New legal amendment notifications', false],
  ['Legal Knowledge Hub updates', false],
  ['Security alerts', false],
  ['Important account notifications', false],
]

const timeZones = typeof Intl.supportedValuesOf === 'function'
  ? Intl.supportedValuesOf('timeZone')
  : ['Asia/Kolkata', 'UTC', 'Asia/Dubai', 'Asia/Singapore', 'Europe/London', 'America/New_York']

function dateLabel(value) {
  if (!value) return 'Not applicable'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? 'Not available' : date.toLocaleDateString('en-IN')
}

function priceLabel(amount, currency = 'INR') {
  return new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency,
    maximumFractionDigits: 2,
  }).format(Number(amount || 0) / 100)
}

function transactionStatus(value) {
  return String(value || 'pending').replaceAll('_', ' ')
}

function defaults() {
  return {
    profile: {
      name: '', email: '', email_verification_status: 'not_configured', phone: '', designation: '',
      bar_council_enrollment: '', office_address: '', professional_description: '', firm_name: '', photo_url: null,
    },
    notification_preferences: {
      hearing_reminders_in_app: true,
      push_hearing_reminders: false,
      push_preview: 'private',
    },
    appearance_preferences: { theme: 'system' },
    language_preferences: {
      language: 'en', time_zone: 'Asia/Kolkata', date_format: 'DD MMM YYYY', currency: 'INR', number_format: 'en-IN',
    },
    payment_preferences: {
      default_currency: 'INR', invoice_prefix: 'LS', default_due_days: 30, default_description: '',
      receipt_branding: 'firm', show_due_dates: true, show_payment_status: true,
    },
    organization: { firm_name: '', support_email: '', contact_phone: '', office_address: '', logo_url: '' },
  }
}

export default function SettingsPage({
  user,
  settings,
  settingsLoaded,
  themeMode,
  onAppearanceChange,
  onSettingsChange,
  billingUsage,
  billingHistory = [],
  onSelectPlan,
  onOpenPlans,
}) {
  const { logout, updateUser, setPage, busy: authBusy, error: authError } = useAuth()
  const [activeSection, setActiveSection] = useState('profile')
  const [profile, setProfile] = useState(() => ({ ...defaults().profile, ...(settings?.profile || {}) }))
  const [notifications, setNotifications] = useState(() => ({ ...defaults().notification_preferences, ...(settings?.notification_preferences || {}) }))
  const [appearance, setAppearance] = useState(() => ({ theme: themeMode || 'system', ...(settings?.appearance_preferences || {}) }))
  const [language, setLanguage] = useState(() => ({ ...defaults().language_preferences, ...(settings?.language_preferences || {}) }))
  const [payments, setPayments] = useState(() => ({ ...defaults().payment_preferences, ...(settings?.payment_preferences || {}) }))
  const [organization, setOrganization] = useState(() => ({ ...defaults().organization, ...(settings?.organization || {}) }))
  const [saving, setSaving] = useState(false)
  const [photoBusy, setPhotoBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [logoutDialog, setLogoutDialog] = useState(false)

  function update(setter, field, value) {
    setter((current) => ({ ...current, [field]: value }))
  }

  async function saveSection(endpoint, body, section, message) {
    setSaving(true)
    setError('')
    setNotice('')
    try {
      const saved = await authRequest(endpoint, {
        method: 'PUT',
        body: JSON.stringify(body),
      })
      if (section === 'profile') {
        setProfile((current) => ({ ...current, ...saved }))
        updateUser({ name: saved.name })
        onSettingsChange({ profile: saved })
      } else if (section === 'appearance') {
        setAppearance(saved)
        onAppearanceChange(saved.theme)
        onSettingsChange({ appearance_preferences: saved, appearance_configured: true })
      } else {
        const localSetters = {
          notification_preferences: setNotifications,
          language_preferences: setLanguage,
          payment_preferences: setPayments,
        }
        localSetters[section]?.(saved)
        onSettingsChange({ [section]: saved })
      }
      setNotice(message)
      return true
    } catch (saveError) {
      setError(saveError.message)
      return false
    } finally {
      setSaving(false)
    }
  }

  async function saveProfile(event) {
    event.preventDefault()
    await saveSection('/api/settings/profile', {
      name: profile.name,
      phone: profile.phone,
    }, 'profile', 'Profile saved.')
  }

  async function saveProfessional(event) {
    event.preventDefault()
    await saveSection('/api/settings/profile', {
      designation: profile.designation,
      bar_council_enrollment: profile.bar_council_enrollment,
      office_address: profile.office_address,
      professional_description: profile.professional_description,
      firm_name: profile.firm_name,
    }, 'profile', 'Professional details saved.')
  }

  async function uploadPhoto(event) {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    setPhotoBusy(true)
    setError('')
    setNotice('')
    try {
      const form = new FormData()
      form.append('file', file)
      const saved = await authRequest('/api/settings/profile/photo', { method: 'POST', body: form })
      setProfile((current) => ({ ...current, ...saved }))
      onSettingsChange({ profile: saved })
      setNotice('Profile photo updated.')
    } catch (uploadError) {
      setError(uploadError.message)
    } finally {
      setPhotoBusy(false)
    }
  }

  async function removePhoto() {
    setPhotoBusy(true)
    setError('')
    try {
      await authRequest('/api/settings/profile/photo', { method: 'DELETE' })
      setProfile((current) => ({ ...current, photo_url: null }))
      onSettingsChange({ profile: { ...profile, photo_url: null } })
      setNotice('Profile photo removed.')
    } catch (removeError) {
      setError(removeError.message)
    } finally {
      setPhotoBusy(false)
    }
  }

  async function saveOrganization(event) {
    event.preventDefault()
    await saveSection('/api/settings/organization', {
      ...organization,
      support_email: organization.support_email?.trim() || null,
      logo_url: organization.logo_url?.trim() || null,
    }, 'organization', 'Organization details saved.')
  }

  const activeLabel = sections.find(([id]) => id === activeSection)?.[1] || 'Settings'

  return (
    <div className="settings-page">
      <header className="settings-heading">
        <div><span className="eyebrow">YOUR WORKSPACE</span><h2>Settings<span>.</span></h2><p>Manage your profile, preferences, and account security.</p></div>
        <span className="settings-user-chip">{user?.name || profile.name || 'Account'}{user?.is_admin ? ' · Admin' : ''}</span>
      </header>

      {!settingsLoaded ? <div className="settings-skeleton" role="status"><span /><span /><span /><span /></div> : <>
        {(error || authError) && <p className="workspace-alert workspace-error" role="alert">{error || authError}</p>}
        {notice && <p className="workspace-alert workspace-success" role="status">{notice}</p>}

        <div className="settings-layout">
          <nav className="settings-nav" aria-label="Settings sections">
            {sections.map(([id, label, icon]) => <button
              aria-current={activeSection === id ? 'page' : undefined}
              className={activeSection === id ? 'is-active' : ''}
              key={id}
              onClick={() => { setActiveSection(id); setError(''); setNotice('') }}
              type="button"
            ><span aria-hidden="true">{icon}</span>{label}</button>)}
          </nav>

          <section className="settings-content" aria-label={activeLabel}>
            {activeSection === 'profile' && <section className="settings-section">
              <div className="settings-section-heading"><div><span className="eyebrow">PERSONAL INFORMATION</span><h3>My Profile</h3><p>Keep the contact details for this account up to date.</p></div></div>
              <div className="settings-card settings-photo-card">
                <div className="settings-avatar">{profile.photo_url ? <img alt="Profile" src={profile.photo_url} /> : <span>{(profile.name || user?.name || 'L').slice(0, 1).toUpperCase()}</span>}</div>
                <div className="settings-photo-copy"><strong>Profile photo</strong><small>PNG, JPEG, GIF or WebP · up to 2 MB</small></div>
                <label className="secondary-button settings-file-button">{photoBusy ? 'Uploading…' : 'Choose photo'}<input accept="image/png,image/jpeg,image/gif,image/webp" disabled={photoBusy} onChange={uploadPhoto} type="file" /></label>
                {profile.photo_url && <button className="settings-text-button" disabled={photoBusy} onClick={removePhoto} type="button">Remove</button>}
              </div>
              <form className="settings-card settings-form" onSubmit={saveProfile}>
                <div className="settings-form-grid">
                  <label className="workspace-field">Full name<input autoComplete="name" maxLength={100} onChange={(event) => update(setProfile, 'name', event.target.value)} required value={profile.name} /></label>
                  <label className="workspace-field">Email address<div className="settings-email-field"><input autoComplete="email" disabled readOnly value={profile.email} /><span className={`settings-status is-${profile.email_verification_status}`}>{profile.email_verification_status === 'verified' ? 'Verified' : 'Verification unavailable'}</span></div><small>Email changes are disabled because this app has no email verification delivery flow.</small></label>
                  <label className="workspace-field">Phone number<input autoComplete="tel" maxLength={40} onChange={(event) => update(setProfile, 'phone', event.target.value)} value={profile.phone} /></label>
                </div>
                <SaveButton busy={saving} />
              </form>
            </section>}

            {activeSection === 'security' && <section className="settings-section"><SecuritySettingsPage region={settings?.language_preferences} /></section>}

            {activeSection === 'notifications' && <section className="settings-section">
              <div className="settings-section-heading"><div><span className="eyebrow">ALERT DELIVERY</span><h3>Notifications</h3><p>Only controls connected to a working delivery channel can be enabled.</p></div></div>
              <form className="settings-card settings-notification-list" onSubmit={(event) => { event.preventDefault(); void saveSection('/api/settings/notifications', notifications, 'notification_preferences', 'Notification preferences saved.') }}>
                {notificationItems.map(([label, available]) => <div className="settings-notification-row" key={label}>
                  <div><strong>{label}</strong><small>{available ? 'Shown in the workspace and browser while the dashboard is open.' : 'No delivery mechanism is configured for this notification.'}</small></div>
                  {available ? <label className="settings-switch"><input checked={notifications.hearing_reminders_in_app} onChange={(event) => update(setNotifications, 'hearing_reminders_in_app', event.target.checked)} type="checkbox" /><span aria-hidden="true" /></label> : <span className="settings-status is-unavailable">Unavailable</span>}
                </div>)}
                <div className="settings-notification-row">
                  <div><strong>Push hearing reminders</strong><small>Deliver scheduled case hearings to registered devices when the site is closed.</small></div>
                  <label className="settings-switch"><input checked={notifications.push_hearing_reminders} onChange={(event) => update(setNotifications, 'push_hearing_reminders', event.target.checked)} type="checkbox" /><span aria-hidden="true" /></label>
                </div>
                <label className="settings-notification-row">
                  <div><strong>Lock-screen preview</strong><small>Private previews avoid showing case names on a locked device.</small></div>
                  <select aria-label="Push notification preview privacy" onChange={(event) => update(setNotifications, 'push_preview', event.target.value)} value={notifications.push_preview}>
                    <option value="private">Private (recommended)</option>
                    <option value="detailed">Show case name</option>
                  </select>
                </label>
                <p className="settings-callout">Email notification delivery is not configured, so email alerts remain unavailable.</p>
                <SaveButton busy={saving} />
              </form>
              <PushNotificationSettings
                onPreferencesChange={(saved) => {
                  setNotifications((current) => ({ ...current, ...saved }))
                  onSettingsChange({ notification_preferences: saved })
                }}
                preferences={notifications}
              />
            </section>}

            {activeSection === 'appearance' && <section className="settings-section">
              <div className="settings-section-heading"><div><span className="eyebrow">DISPLAY</span><h3>Appearance</h3><p>Choose a theme for LegalSmart.</p></div></div>
              <form className="settings-card settings-form" onSubmit={(event) => { event.preventDefault(); void saveSection('/api/settings/appearance', appearance, 'appearance', 'Appearance preference saved.') }}>
                <label className="workspace-field settings-single-field">Theme<select onChange={(event) => update(setAppearance, 'theme', event.target.value)} value={appearance.theme}><option value="system">System default</option><option value="light">Light mode</option><option value="dark">Dark mode</option></select></label>
                <div className="settings-theme-preview"><span className="settings-preview-light">Aa <small>Light</small></span><span className="settings-preview-dark">Aa <small>Dark</small></span></div>
                <p className="settings-callout">Display density and font-size controls are not available in the current layout.</p>
                <SaveButton busy={saving} />
              </form>
            </section>}

            {activeSection === 'region' && <section className="settings-section">
              <div className="settings-section-heading"><div><span className="eyebrow">LOCALIZATION</span><h3>Language & Region</h3><p>These preferences affect supported dates, numbers, and currency defaults.</p></div></div>
              <form className="settings-card settings-form" onSubmit={(event) => { event.preventDefault(); void saveSection('/api/settings/language', language, 'language_preferences', 'Language and regional preferences saved.') }}>
                <div className="settings-form-grid">
                  <label className="workspace-field">Language<select onChange={(event) => update(setLanguage, 'language', event.target.value)} value={language.language}><option value="en">English</option><option value="hi">Hindi</option></select><small>Hindi preference is saved; the application interface is currently available in English.</small></label>
                  <label className="workspace-field">Time zone<select onChange={(event) => update(setLanguage, 'time_zone', event.target.value)} value={language.time_zone}>{timeZones.map((zone) => <option key={zone} value={zone}>{zone}</option>)}</select></label>
                  <label className="workspace-field">Date format<select onChange={(event) => update(setLanguage, 'date_format', event.target.value)} value={language.date_format}><option>DD MMM YYYY</option><option>DD/MM/YYYY</option><option>YYYY-MM-DD</option></select></label>
                  <label className="workspace-field">Currency display default<select onChange={(event) => update(setLanguage, 'currency', event.target.value)} value={language.currency}><option value="INR">INR · Indian Rupee</option><option value="USD">USD · US Dollar</option><option value="GBP">GBP · Pound Sterling</option><option value="EUR">EUR · Euro</option></select></label>
                  <label className="workspace-field">Number formatting<select onChange={(event) => update(setLanguage, 'number_format', event.target.value)} value={language.number_format}><option value="en-IN">India · 1,23,456.78</option><option value="en-US">International · 123,456.78</option></select></label>
                </div>
                <SaveButton busy={saving} />
              </form>
            </section>}

            {activeSection === 'professional' && <section className="settings-section">
              <div className="settings-section-heading"><div><span className="eyebrow">PRACTICE DETAILS</span><h3>Professional Details</h3><p>These details are private to your account and are not shown to other lawyers.</p></div></div>
              <form className="settings-card settings-form" onSubmit={saveProfessional}>
                <div className="settings-form-grid">
                  <label className="workspace-field">Professional designation<input maxLength={120} onChange={(event) => update(setProfile, 'designation', event.target.value)} placeholder="Advocate, Counsel…" value={profile.designation} /></label>
                  <label className="workspace-field">Bar Council enrollment number<input maxLength={120} onChange={(event) => update(setProfile, 'bar_council_enrollment', event.target.value)} value={profile.bar_council_enrollment} /></label>
                  <label className="workspace-field">Firm name<input maxLength={180} onChange={(event) => update(setProfile, 'firm_name', event.target.value)} value={profile.firm_name} /></label>
                  <label className="workspace-field">Contact number<input maxLength={40} onChange={(event) => update(setProfile, 'phone', event.target.value)} value={profile.phone} /></label>
                  <label className="workspace-field settings-field-wide">Office address<textarea maxLength={1000} onChange={(event) => update(setProfile, 'office_address', event.target.value)} rows={3} value={profile.office_address} /></label>
                  <label className="workspace-field settings-field-wide">Professional description<textarea maxLength={2500} onChange={(event) => update(setProfile, 'professional_description', event.target.value)} rows={4} value={profile.professional_description} /></label>
                </div>
                <SaveButton busy={saving} />
              </form>
              {user?.is_admin && <form className="settings-card settings-form settings-organization" onSubmit={saveOrganization}>
                <div className="settings-section-heading"><div><span className="eyebrow">ADMINISTRATOR</span><h3>Organization details</h3><p>Only administrators can change organization-wide information.</p></div></div>
                <div className="settings-form-grid">
                  <label className="workspace-field">Organization / firm name<input maxLength={180} onChange={(event) => update(setOrganization, 'firm_name', event.target.value)} value={organization.firm_name} /></label>
                  <label className="workspace-field">Support email<input maxLength={254} onChange={(event) => update(setOrganization, 'support_email', event.target.value)} type="email" value={organization.support_email || ''} /></label>
                  <label className="workspace-field">Contact phone<input maxLength={40} onChange={(event) => update(setOrganization, 'contact_phone', event.target.value)} value={organization.contact_phone} /></label>
                  <label className="workspace-field">Firm logo URL<input maxLength={2000} onChange={(event) => update(setOrganization, 'logo_url', event.target.value)} placeholder="https://…" value={organization.logo_url || ''} /></label>
                  <label className="workspace-field settings-field-wide">Office address<textarea maxLength={1000} onChange={(event) => update(setOrganization, 'office_address', event.target.value)} rows={3} value={organization.office_address} /></label>
                </div>
                <SaveButton busy={saving} />
              </form>}
            </section>}

            {activeSection === 'subscription' && <section className="settings-section">
              <div className="settings-section-heading"><div><span className="eyebrow">PLAN &amp; USAGE</span><h3>My Plan &amp; Subscription</h3><p>Review your case quota, available features, and LegalSmart plan payments.</p></div><button className="secondary-button" onClick={onOpenPlans} type="button">Plans &amp; pricing</button></div>
              <div className="settings-card plan-settings-overview">
                <div><span>Current plan</span><strong>{billingUsage?.plan_name || 'Free'}</strong></div>
                <div><span>Subscription status</span><strong>{billingUsage?.legacy_subscription?.status || (billingUsage?.plan_status === 'exhausted' ? 'Quota used · renewal needed' : billingUsage?.plan_status || 'Active')}</strong></div>
                <div><span>Cases used</span><strong>{billingUsage?.case_limit === null ? `${billingUsage?.total_cases_created || 0} · Unlimited` : `${billingUsage?.plan_cases_used ?? billingUsage?.free_cases_used ?? 0} / ${billingUsage?.plan_case_limit ?? billingUsage?.free_case_limit ?? 5}`}</strong></div>
                <div><span>Cases remaining</span><strong>{billingUsage?.case_limit === null ? 'Unlimited' : billingUsage?.plan_cases_remaining ?? billingUsage?.free_cases_remaining ?? 0}</strong></div>
                <div><span>Started</span><strong>{dateLabel(billingUsage?.plan_started_at)}</strong></div>
                <div><span>Expires</span><strong>{dateLabel(billingUsage?.legacy_subscription?.current_period_end)}</strong></div>
              </div>
              {billingUsage?.plan_status === 'exhausted' && <p className="plan-exhausted-message" role="status">Your paid features and case creation are paused until you renew or upgrade. Saved cases, clients, and payment records are preserved.</p>}
              <div className="settings-card plan-settings-features">
                <div><span className="eyebrow">FEATURES INCLUDED</span><strong>{billingUsage?.plan_name || 'Free'}</strong></div>
                <ul>{(billingUsage?.plan === 'legacy_unlimited'
                  ? ['Unlimited case creation while the current paid period is active']
                  : billingUsage?.plans?.find((item) => item.key === billingUsage?.plan)?.features || billingUsage?.plans?.[0]?.features || []
                ).map((feature) => <li key={feature}>{feature}</li>)}</ul>
                {billingUsage?.plan === 'legacy_unlimited' && <button className="secondary-button" onClick={() => setPage('payments')} type="button">Manage legacy renewal</button>}
              </div>
              <div className="settings-card plan-settings-history">
                <div className="plan-settings-history-heading"><div><span className="eyebrow">BILLING</span><strong>Payment history</strong></div><span>{billingHistory.length} transaction{billingHistory.length === 1 ? '' : 's'}</span></div>
                {billingHistory.length ? billingHistory.slice(0, 8).map((transaction) => <div className="plan-history-row" key={transaction.id}>
                  <div><strong>{transaction.plan ? `${transaction.plan.toUpperCase()} plan quota` : transaction.purpose?.replaceAll('_', ' ') || 'LegalSmart payment'}</strong><small>{dateLabel(transaction.verified_at || transaction.created_at)}</small></div>
                  <span>{priceLabel(transaction.amount_paise, transaction.currency || 'INR')}</span>
                  <span className={`settings-status is-${transaction.payment_status || 'pending'}`}>{transactionStatus(transaction.payment_status)}</span>
                </div>) : <p className="plan-history-empty">No LegalSmart plan payments have been recorded.</p>}
              </div>
              <div className="settings-card plan-settings-available">
                <div className="settings-section-heading"><div><span className="eyebrow">AVAILABLE PLANS</span><h3>Choose a plan</h3><p>Go and Pro are one-time case quotas and renew only after their cases are used.</p></div></div>
                <PlanPricingGrid onSelectPlan={onSelectPlan} usage={billingUsage} />
              </div>
            </section>}

            {activeSection === 'payments' && <section className="settings-section">
              <div className="settings-section-heading"><div><span className="eyebrow">PAYMENT LEDGER</span><h3>Payment Preferences</h3><p>Defaults apply to new ledger records. Existing entries keep their stored currency and details.</p></div></div>
              <form className="settings-card settings-form" onSubmit={(event) => { event.preventDefault(); void saveSection('/api/settings/payments', payments, 'payment_preferences', 'Payment preferences saved.') }}>
                <div className="settings-form-grid">
                  <label className="workspace-field">Default currency<select onChange={(event) => update(setPayments, 'default_currency', event.target.value)} value={payments.default_currency}><option value="INR">INR · Indian Rupee</option><option value="USD">USD · US Dollar</option><option value="GBP">GBP · Pound Sterling</option><option value="EUR">EUR · Euro</option></select></label>
                  <label className="workspace-field">Invoice number prefix<input maxLength={20} onChange={(event) => update(setPayments, 'invoice_prefix', event.target.value)} value={payments.invoice_prefix} /><small>Stored for future invoice numbering; the current ledger does not generate invoices.</small></label>
                  <label className="workspace-field">Default due period<select onChange={(event) => update(setPayments, 'default_due_days', Number(event.target.value))} value={payments.default_due_days}><option value={0}>Due immediately</option><option value={7}>7 days</option><option value={14}>14 days</option><option value={30}>30 days</option><option value={45}>45 days</option><option value={60}>60 days</option></select></label>
                  <label className="workspace-field">Default payment description<input maxLength={160} onChange={(event) => update(setPayments, 'default_description', event.target.value)} value={payments.default_description} /></label>
                  <label className="workspace-field">Receipt branding<select onChange={(event) => update(setPayments, 'receipt_branding', event.target.value)} value={payments.receipt_branding}><option value="firm">Use firm branding</option><option value="plain">Plain</option></select><small>Preference saved; this ledger does not currently generate receipts.</small></label>
                </div>
                <fieldset className="settings-checkbox-group"><legend>Payment history display</legend><label><input checked={payments.show_due_dates} onChange={(event) => update(setPayments, 'show_due_dates', event.target.checked)} type="checkbox" /> Show due dates</label><label><input checked={payments.show_payment_status} onChange={(event) => update(setPayments, 'show_payment_status', event.target.checked)} type="checkbox" /> Show payment status</label></fieldset>
                <SaveButton busy={saving} />
              </form>
            </section>}

            {activeSection === 'help' && <section className="settings-section">
              <div className="settings-section-heading"><div><span className="eyebrow">HELP DESK</span><h3>Help & Support</h3><p>Find answers about the features available in this workspace.</p></div></div>
              <div className="settings-card settings-help-list">
                <details><summary>How do I secure my account?</summary><p>Use Security to update your password, review active browser sessions, revoke devices, or sign out all sessions.</p></details>
                <details><summary>Where are my cases and payments stored?</summary><p>Case and payment records are saved to your authenticated account. Profile and preference data is stored separately under your account.</p></details>
                <details><summary>Does LegalSmart send email alerts?</summary><p>Email delivery is not configured. Hearing reminders can appear in the workspace and browser while the dashboard is open.</p></details>
                <details><summary>Does the payment ledger process payments?</summary><p>No. It records payment information and does not process card payments or generate invoices or receipts.</p></details>
              </div>
              <div className="settings-card settings-support-card">
                <div><span className="eyebrow">CONTACT</span><h4>Support</h4>{settings?.organization?.support_email ? <a href={`mailto:${settings.organization.support_email}`}>{settings.organization.support_email}</a> : <p>No support contact has been configured for this organization.</p>}</div>
                {settings?.organization?.contact_phone && <p>{settings.organization.contact_phone}</p>}
              </div>
              <div className="settings-card settings-links-card"><div><strong>User guide</strong><span>Use the sections in this page to update your account and preferences.</span></div><div><strong>Privacy policy</strong><span>No published privacy policy link is configured.</span></div><div><strong>Terms and conditions</strong><span>No published terms link is configured.</span></div><div><strong>Application version</strong><span>{packageInfo.version}</span></div></div>
            </section>}
          </section>
        </div>
      </>}

      <section className="settings-logout-section" aria-labelledby="settings-logout-heading">
        <div><span className="eyebrow">END YOUR SESSION</span><h3 id="settings-logout-heading">Sign out</h3><p>Sign out of this browser and revoke its current session.</p></div>
        <button className="settings-logout-button" disabled={authBusy} onClick={() => setLogoutDialog(true)} type="button">Sign Out of LegalSmart</button>
      </section>

      {logoutDialog && <div className="settings-dialog-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) setLogoutDialog(false) }}>
        <section aria-labelledby="settings-logout-dialog-title" aria-modal="true" className="settings-dialog" role="alertdialog">
          <span className="eyebrow">SIGN OUT</span><h3 id="settings-logout-dialog-title">Are you sure you want to sign out of LegalSmart?</h3><p>Your current session will be revoked and you will return to the sign-in page.</p>
          <div><button className="secondary-button" disabled={authBusy} onClick={() => setLogoutDialog(false)} type="button">Cancel</button><button className="settings-logout-button" disabled={authBusy} onClick={async () => { setError(''); await logout() }} type="button">{authBusy ? 'Signing out…' : 'Sign out'}</button></div>
        </section>
      </div>}
    </div>
  )
}

function SaveButton({ busy }) {
  return <div className="settings-save-row"><button className="primary-button compact-button" disabled={busy} type="submit">{busy ? 'Saving…' : 'Save Changes'}</button></div>
}
