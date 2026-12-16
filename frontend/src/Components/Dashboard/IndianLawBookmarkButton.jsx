export default function IndianLawBookmarkButton({ saved, onClick, disabled = false }) {
  const label = saved ? 'Remove from saved' : 'Save law'
  return (
    <button
      aria-label={label}
      aria-pressed={saved}
      className={`indian-law-bookmark${saved ? ' is-saved' : ''}`}
      data-tooltip={label}
      disabled={disabled}
      onClick={onClick}
      type="button"
    >
      <svg aria-hidden="true" viewBox="0 0 20 20">
        <path d="M5.25 3.75h9.5v13L10 13.5l-4.75 3.25v-13Z" />
      </svg>
    </button>
  )
}
