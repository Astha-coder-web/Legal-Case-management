import { useLocation, useNavigate } from 'react-router-dom'

const navigation = [
  { id: 'overview',     path: '/dashboard',            label: 'Overview',        icon: '⌂' },
  { id: 'create-case',  path: '/dashboard/create-case', label: 'Create new case', icon: '+' },
  { id: 'cases',        path: '/dashboard/cases',       label: 'View all cases',  icon: '▤' },
  { id: 'payments',     path: '/dashboard/payments',    label: 'Payment',         icon: '$' },
  { id: 'clients',      path: '/dashboard/clients',     label: 'All clients',     icon: '♧' },
  { id: 'dictionary',   path: '/dashboard/dictionary',  label: 'Dictionary',      icon: 'Aa' },
]

export default function Sidebar({ onNavigate }) {
  const location = useLocation()
  const navigate = useNavigate()

  function getActiveId() {
    const p = location.pathname
    if (p === '/dashboard' || p === '/dashboard/') return 'overview'
    for (const item of navigation) {
      if (item.id !== 'overview' && p.startsWith(item.path)) return item.id
    }
    return 'overview'
  }

  const activeId = getActiveId()

  function handleClick(item) {
    navigate(item.path)
    onNavigate?.(item.id)
  }

  return (
    <aside className="workspace-sidebar">
      <span className="sidebar-label">WORKSPACE</span>
      <nav aria-label="Workspace pages">
        {navigation.map((item) => (
          <button
            aria-current={activeId === item.id ? 'page' : undefined}
            className={`sidebar-link${activeId === item.id ? ' is-active' : ''}`}
            key={item.id}
            onClick={() => handleClick(item)}
            type="button"
          >
            <span className="sidebar-icon" aria-hidden="true">{item.icon}</span>
            <span>{item.label}</span>
          </button>
        ))}
      </nav>
      <div className="sidebar-help">
        <span className="sidebar-help-mark" aria-hidden="true">✦</span>
        <p>Case management<br />and client records.</p>
      </div>
    </aside>
  )
}
