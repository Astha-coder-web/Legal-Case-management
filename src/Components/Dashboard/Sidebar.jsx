const navigation = [
  { id: 'overview', label: 'Overview', icon: '○' },
  { id: 'create-case', label: 'Create new case', icon: '+' },
  { id: 'cases', label: 'View all cases', icon: '▤' },
  { id: 'payments', label: 'Payments & billing', icon: '$', feature: 'payment_management' },
  { id: 'plans', label: 'Plans & pricing', icon: '◇' },
  { id: 'clients', label: 'All clients', icon: '♧' },
  { id: 'dictionary', label: 'Dictionary', icon: 'Aa', feature: 'legal_dictionary' },
  { id: 'knowledge', label: 'Legal knowledge hub', icon: 'Aa', feature: 'legal_knowledge_hub' },
  { id: 'translate-pdf', label: 'Translate legal documents', icon: '文' },
  { id: 'legal-review', label: 'Legal data review', icon: '§', adminOnly: true },
  { id: 'settings', label: 'Settings', icon: '⚙' },
]

export default function Sidebar({ page, onNavigate, isAdmin = false, featureAccess = {}, canCreateCase = true }) {
  const activeId = page
  const handleClick = (item) => onNavigate(item.id)

  return (
    <aside className="workspace-sidebar">
      <span className="sidebar-label">WORKSPACE</span>
      <nav aria-label="Workspace pages">
        {navigation.filter((item) => (!item.adminOnly || isAdmin) && (item.id !== 'create-case' || canCreateCase)).map((item) => {
          const locked = Boolean(item.feature && !featureAccess[item.feature] && !isAdmin)
          return (
          <button
            aria-current={activeId === item.id ? 'page' : undefined}
            aria-label={locked ? `${item.label}, upgrade required` : item.label}
            className={`sidebar-link${activeId === item.id ? ' is-active' : ''}`}
            key={item.id}
            onClick={() => handleClick(item)}
            type="button"
          >
            <span className="sidebar-icon" aria-hidden="true">{item.icon}</span>
            <span>{item.label}</span>
            {locked && <span aria-hidden="true" className="sidebar-lock-indicator">⌑</span>}
          </button>
          )
        })}
      </nav>
      <div className="sidebar-help">
        <span className="sidebar-help-mark" aria-hidden="true">✧</span>
        <p>Case management<br />and client records.</p>
      </div>
    </aside>
  )
}
