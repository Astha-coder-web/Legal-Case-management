import PlanPricingGrid from './PlanPricingGrid.jsx'

const featureDetails = {
  case_limit: {
    name: 'More case creations',
    required: 'Go or Pro',
    description: 'You have used all available cases. Choose a new case quota to continue. Your saved cases and client data remain unchanged.',
  },
  payment_management: {
    name: 'Payment Management',
    required: 'Go or Pro',
    description: 'Payment Management is included with Go and Pro. Upgrade to record client payments, expenses, and invoices.',
  },
  legal_dictionary: {
    name: 'Legal Dictionary',
    required: 'Go or Pro',
    description: 'Look up legal terms and definitions with a Go or Pro case quota.',
  },
  legal_knowledge_hub: {
    name: 'Legal Knowledge Hub',
    required: 'Pro',
    description: 'Unlock the Legal Knowledge Hub, research tools, and saved learning resources with Pro.',
  },
  live_court_board: {
    name: 'Live Court Board Display',
    required: 'Pro',
    description: 'This feature is available with the Pro plan. Upgrade to Pro to unlock the Live Court Board.',
  },
  all_laws: {
    name: 'All Laws',
    required: 'Pro',
    description: 'Upgrade to Pro to unlock All Laws and the complete Legal Knowledge Hub.',
  },
}

export default function PlanUpgradePrompt({ feature, usage, onClose, onSelectPlan }) {
  const details = featureDetails[feature] || featureDetails.legal_knowledge_hub

  return (
    <div className="plan-upgrade-backdrop" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <section aria-labelledby="plan-upgrade-title" aria-modal="true" className="plan-upgrade-dialog" role="dialog">
        <button aria-label="Close" className="plan-upgrade-close" onClick={onClose} type="button">×</button>
        <span className="eyebrow">PLAN ACCESS</span>
        <h2 id="plan-upgrade-title">{details.name}</h2>
        <p>{details.description}</p>
        <div className="plan-upgrade-meta">
          <span>Current plan <strong>{usage?.plan_name || 'Free'}</strong></span>
          <span>Available with <strong>{details.required}</strong></span>
        </div>
        <PlanPricingGrid onSelectPlan={onSelectPlan} usage={usage} />
        <button className="secondary-button plan-upgrade-dismiss" onClick={onClose} type="button">Close</button>
      </section>
    </div>
  )
}
