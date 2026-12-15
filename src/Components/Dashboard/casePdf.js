const PAGE_WIDTH = 595
const PAGE_HEIGHT = 842
const MARGIN = 48
const encoder = new TextEncoder()

function makePage(caseItem) {
  const canvas = document.createElement('canvas')
  canvas.width = 1240
  canvas.height = 1754
  const context = canvas.getContext('2d')
  const scale = canvas.width / PAGE_WIDTH
  context.scale(scale, scale)
  context.fillStyle = '#fffdfa'
  context.fillRect(0, 0, PAGE_WIDTH, PAGE_HEIGHT)

  context.fillStyle = '#f0eee9'
  context.font = '700 32px Arial, sans-serif'
  context.textAlign = 'center'
  context.fillText('LegalSmart', PAGE_WIDTH / 2, PAGE_HEIGHT / 2)
  context.textAlign = 'left'

  context.fillStyle = '#293238'
  context.font = '700 17px Arial, sans-serif'
  context.fillText('LegalSmart', MARGIN, 52)
  context.fillStyle = '#9e7547'
  context.font = '700 10px Arial, sans-serif'
  context.fillText('CASE RECORD', MARGIN, 75)
  context.strokeStyle = '#c7c3bb'
  context.lineWidth = 0.6
  context.beginPath()
  context.moveTo(MARGIN, 88)
  context.lineTo(PAGE_WIDTH - MARGIN, 88)
  context.stroke()

  return { canvas, context, y: 108, caseItem }
}

function safeDate(value) {
  if (!value) return null
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? null : date
}

function formatDate(value, timezone) {
  const date = safeDate(value)
  if (!date) return 'Not recorded'
  try {
    return new Intl.DateTimeFormat('en-IN', {
      day: '2-digit', month: 'short', year: 'numeric',
      hour: '2-digit', minute: '2-digit', hour12: true,
      ...(timezone ? { timeZone: timezone, timeZoneName: 'short' } : {}),
    }).format(date)
  } catch {
    return new Intl.DateTimeFormat('en-IN', {
      day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: true,
    }).format(date)
  }
}

function hearingEntries(caseItem) {
  const hearings = new Map()
  for (const entry of Array.isArray(caseItem.hearing_history) ? caseItem.hearing_history : []) {
    const date = safeDate(entry?.hearing_at)
    if (!date) continue
    const key = date.getTime()
    const previous = hearings.get(key)
    hearings.set(key, {
      hearing_at: date.toISOString(),
      note: String(entry.note || previous?.note || '').trim(),
      hearing_timezone: entry.hearing_timezone || previous?.hearing_timezone || caseItem.hearing_timezone,
    })
  }

  for (const value of [caseItem.hearing_at, caseItem.next_hearing_at]) {
    const date = safeDate(value)
    if (!date) continue
    const key = date.getTime()
    const previous = hearings.get(key)
    hearings.set(key, {
      hearing_at: date.toISOString(),
      note: String(previous?.note || (value === caseItem.next_hearing_at ? caseItem.next_hearing_note : '') || '').trim(),
      hearing_timezone: previous?.hearing_timezone || caseItem.hearing_timezone,
    })
  }

  return [...hearings.values()].sort((left, right) => (
    new Date(left.hearing_at).getTime() - new Date(right.hearing_at).getTime()
  ))
}

function buildPages(caseItem) {
  const pages = []
  let current = makePage(caseItem)
  pages.push(current)

  function startPage() {
    current = makePage(caseItem)
    pages.push(current)
  }

  function writeText(value, { size = 9.5, bold = false, color = '#202629', gap = 0 } = {}) {
    const { context } = current
    context.font = `${bold ? '700' : '400'} ${size}px Arial, sans-serif`
    context.fillStyle = color
    const maxWidth = PAGE_WIDTH - 2 * MARGIN
    const lineHeight = size * 1.5

    for (const paragraph of String(value ?? '').split(/\r?\n/)) {
      if (!paragraph.trim()) {
        current.y += lineHeight
        continue
      }
      let line = ''
      for (const word of paragraph.trim().split(/\s+/)) {
        const candidate = line ? `${line} ${word}` : word
        if (line && context.measureText(candidate).width > maxWidth) {
          if (current.y + lineHeight > PAGE_HEIGHT - 62) startPage()
          current.context.font = `${bold ? '700' : '400'} ${size}px Arial, sans-serif`
          current.context.fillStyle = color
          current.context.fillText(line, MARGIN, current.y + size)
          current.y += lineHeight
          line = word
        } else {
          line = candidate
        }
      }
      if (line) {
        if (current.y + lineHeight > PAGE_HEIGHT - 62) startPage()
        current.context.font = `${bold ? '700' : '400'} ${size}px Arial, sans-serif`
        current.context.fillStyle = color
        current.context.fillText(line, MARGIN, current.y + size)
        current.y += lineHeight
      }
    }
    current.y += gap
  }

  function writeSection(title) {
    current.y += 7
    writeText(title.toLocaleUpperCase(), { size: 10, bold: true, color: '#9e7547', gap: 2 })
  }

  function writeField(label, value) {
    writeText(`${label}: ${String(value || '').trim() || 'Not specified'}`)
  }

  writeText(caseItem.case_name || 'Case record', { size: 16, bold: true, color: '#293238', gap: 5 })
  writeSection('Case details')
  writeField('Client', caseItem.client_name)
  writeField('Case number', caseItem.case_number)
  writeField('CRN number', caseItem.crn_number)
  writeField('Case type', caseItem.case_type_other || caseItem.case_type || 'Other')
  writeField('Court', caseItem.court_name)
  writeField('Status', String(caseItem.status || 'Active').replaceAll('_', ' '))
  writeField('Profile', caseItem.profile_name)

  writeSection('Hearing schedule')
  const hearings = hearingEntries(caseItem)
  if (hearings.length) {
    for (const hearing of hearings) {
      const isCurrent = safeDate(caseItem.hearing_at)?.getTime() === safeDate(hearing.hearing_at)?.getTime()
      writeText(`${formatDate(hearing.hearing_at, hearing.hearing_timezone)}${isCurrent ? ' (current hearing)' : ''}`, {
        bold: true,
      })
      if (hearing.note) writeText(`Note: ${hearing.note}`, { gap: 2 })
    }
  } else {
    writeText('No hearing dates recorded.')
  }

  writeSection('Case notes')
  writeText(caseItem.notes || 'No case notes recorded.')

  const attachments = Array.isArray(caseItem.attachments) ? caseItem.attachments : []
  if (attachments.length) {
    writeSection('Attached files')
    attachments.forEach((attachment) => writeText(attachment.filename || 'File'))
  }

  writeSection('Record details')
  if (caseItem.created_at) writeField('Created', formatDate(caseItem.created_at))
  if (caseItem.updated_at) writeField('Last updated', formatDate(caseItem.updated_at))
  writeField('Generated', formatDate(new Date()))

  pages.forEach(({ context }) => {
    context.strokeStyle = '#c7c3bb'
    context.beginPath()
    context.moveTo(MARGIN, PAGE_HEIGHT - 43)
    context.lineTo(PAGE_WIDTH - MARGIN, PAGE_HEIGHT - 43)
    context.stroke()
  })
  pages.forEach(({ context }, index) => {
    context.fillStyle = '#626565'
    context.font = '400 8px Arial, sans-serif'
    context.textAlign = 'right'
    context.fillText(`Page ${index + 1} of ${pages.length}`, PAGE_WIDTH - MARGIN, PAGE_HEIGHT - 25)
    context.textAlign = 'left'
  })

  return pages.map(({ canvas }) => canvas)
}

function concatenateBytes(parts) {
  const result = new Uint8Array(parts.reduce((total, part) => total + part.length, 0))
  let offset = 0
  for (const part of parts) {
    result.set(part, offset)
    offset += part.length
  }
  return result
}

function buildPdf(imageBytes, imageWidth, imageHeight) {
  const objects = new Map()
  const pageIds = imageBytes.map((_image, index) => 5 + index * 3)
  objects.set(1, encoder.encode('<< /Type /Catalog /Pages 2 0 R >>'))
  objects.set(2, encoder.encode(`<< /Type /Pages /Kids [${pageIds.map((id) => `${id} 0 R`).join(' ')}] /Count ${pageIds.length} >>`))
  objects.set(3, encoder.encode('<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>'))
  objects.set(4, encoder.encode('<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>'))

  imageBytes.forEach((image, index) => {
    const pageId = pageIds[index]
    const imageId = pageId + 1
    const contentId = pageId + 2
    objects.set(pageId, encoder.encode(
      `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${PAGE_WIDTH} ${PAGE_HEIGHT}] /Resources << /XObject << /Im0 ${imageId} 0 R >> >> /Contents ${contentId} 0 R >>`,
    ))
    objects.set(imageId, concatenateBytes([
      encoder.encode(`<< /Type /XObject /Subtype /Image /Width ${imageWidth} /Height ${imageHeight} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${image.length} >>\nstream\n`),
      image,
      encoder.encode('\nendstream'),
    ]))
    const content = encoder.encode(`q ${PAGE_WIDTH} 0 0 ${PAGE_HEIGHT} 0 0 cm /Im0 Do Q`)
    objects.set(contentId, concatenateBytes([
      encoder.encode(`<< /Length ${content.length} >>\nstream\n`),
      content,
      encoder.encode('\nendstream'),
    ]))
  })

  const maxObjectId = Math.max(...objects.keys())
  const parts = [encoder.encode('%PDF-1.4\n')]
  const offsets = new Array(maxObjectId + 1).fill(0)
  let length = parts[0].length
  for (let objectId = 1; objectId <= maxObjectId; objectId += 1) {
    offsets[objectId] = length
    const objectParts = [
      encoder.encode(`${objectId} 0 obj\n`),
      objects.get(objectId),
      encoder.encode('\nendobj\n'),
    ]
    parts.push(...objectParts)
    length += objectParts.reduce((total, part) => total + part.length, 0)
  }

  const xrefOffset = length
  const xref = [
    `xref\n0 ${maxObjectId + 1}`,
    '0000000000 65535 f ',
    ...offsets.slice(1).map((offset) => `${String(offset).padStart(10, '0')} 00000 n `),
  ].join('\n')
  parts.push(encoder.encode(
    `${xref}\ntrailer\n<< /Size ${maxObjectId + 1} /Root 1 0 R >>\nstartxref\n${xrefOffset}\n%%EOF`,
  ))
  return new Blob(parts, { type: 'application/pdf' })
}

export function createCasePdf(caseItem) {
  const pages = buildPages(caseItem)
  const images = pages.map((canvas) => {
    const base64 = canvas.toDataURL('image/jpeg', 0.92).split(',')[1]
    const binary = atob(base64)
    return Uint8Array.from(binary, (character) => character.charCodeAt(0))
  })
  return buildPdf(images, pages[0].width, pages[0].height)
}
