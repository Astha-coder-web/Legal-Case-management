import PlanPricingGrid from './PlanPricingGrid.jsx'

const featureDetails = {
  case_limit: {
    name: 'More case creations',
    required: 'Go or Pro',
    description: 'Your case quota is used. Choose another case quota to create more cases. Payments & billing and the Legal Knowledge Hub stay free on every plan.',
  },
}

export default function PlanUpgradePrompt({ feature, usage, onClose, onSelectPlan }) {
  const details = featureDetails[feature] || featureDetails.case_limit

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
