export function formatUserDate(value, preferences = {}, options = { dateStyle: 'medium' }) {
  const formatOptions = { ...options }
  if (formatOptions.dateStyle && preferences.date_format) {
    const timeStyle = formatOptions.timeStyle
    delete formatOptions.dateStyle
    if (timeStyle) {
      delete formatOptions.timeStyle
      formatOptions.hour = 'numeric'
      formatOptions.minute = '2-digit'
      if (timeStyle === 'medium' || timeStyle === 'long' || timeStyle === 'full') formatOptions.second = '2-digit'
      if (timeStyle === 'long' || timeStyle === 'full') formatOptions.timeZoneName = 'short'
    }
    if (preferences.date_format === 'DD/MM/YYYY') {
      Object.assign(formatOptions, { day: '2-digit', month: '2-digit', year: 'numeric' })
    } else if (preferences.date_format === 'YYYY-MM-DD') {
      Object.assign(formatOptions, { year: 'numeric', month: '2-digit', day: '2-digit' })
    } else {
      Object.assign(formatOptions, { day: '2-digit', month: 'short', year: 'numeric' })
    }
  }
  if (preferences.time_zone) formatOptions.timeZone = preferences.time_zone
  const locale = preferences.date_format === 'DD/MM/YYYY'
    ? 'en-GB'
    : preferences.date_format === 'YYYY-MM-DD'
      ? 'en-CA'
      : preferences.date_format === 'DD MMM YYYY'
        ? preferences.language === 'hi' ? 'hi-IN' : 'en-GB'
        : preferences.language === 'hi' ? 'hi-IN' : preferences.number_format || 'en-IN'
  return new Intl.DateTimeFormat(locale, formatOptions).format(new Date(value))
}
