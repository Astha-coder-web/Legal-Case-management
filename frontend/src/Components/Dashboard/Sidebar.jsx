const navigation = [
  { id: 'overview', label: 'Overview', icon: '○' },
  { id: 'create-case', label: 'Create new case', icon: '+' },
  { id: 'clients', label: 'All Clients', icon: '♧' },
  { id: 'cases', label: 'View all Cases', icon: '▤' },
  { id: 'dictionary', label: 'Dictionary', icon: 'Aa' },
  { id: 'knowledge', label: 'Legal Knowledge Hub', icon: 'Aa' },
  { id: 'translate-pdf', label: 'Translate legal document', icon: '文' },
  { id: 'payments', label: 'Payment records', icon: '$' },
  { id: 'plans', label: 'Plans and pricing', icon: '◇' },
  { id: 'settings', label: 'Settings', icon: '⚙' },
  { id: 'legal-review', label: 'Legal data review', icon: '§', adminOnly: true },
]

const sidebarLayoutClassName = [
  'workspace-sidebar flex flex-col border-r border-[color:var(--workspace-line)]',
  'pt-[37px] pr-[18px] pb-[28px]',
  'max-[800px]:block max-[800px]:overflow-x-auto max-[800px]:border-r-0 max-[800px]:border-b',
  'max-[800px]:px-0 max-[800px]:pt-[13px] max-[800px]:pb-[10px]',
].join(' ')
const sidebarNavClassName = 'grid gap-1 max-[800px]:flex max-[800px]:w-max max-[800px]:gap-[5px]'

export default function Sidebar({ page, onNavigate, isAdmin = false, canCreateCase = true }) {
  const activeId = page
  const handleClick = (item) => onNavigate(item.id)

  return (
    <aside className={sidebarLayoutClassName}>
      <span className="sidebar-label">WORKSPACE</span>
      <nav className={sidebarNavClassName} aria-label="Workspace pages">
        {navigation.filter((item) => (!item.adminOnly || isAdmin) && (item.id !== 'create-case' || canCreateCase)).map((item) => {
          return (
          <button
            aria-current={activeId === item.id ? 'page' : undefined}
            aria-label={item.label}
            className={`sidebar-link${activeId === item.id ? ' is-active' : ''}`}
            key={item.id}
            onClick={() => handleClick(item)}
            type="button"
          >
            <span className="sidebar-icon" aria-hidden="true">{item.icon}</span>
            <span>{item.label}</span>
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
