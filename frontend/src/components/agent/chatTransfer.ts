/** A copied cell must not become a formula when pasted into a spreadsheet. */
function cell(value: unknown, separator: string) {
  let text = value == null ? '' : String(value)
  if (typeof value === 'string' && /^[\s\u0000]*[=+@-]/.test(text)) text = "'" + text
  if (separator === '\t') return text.replace(/[\r\n\t]+/g, ' ')
  return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text
}

export function serializeTable(rows: unknown[][], separator = '\t') {
  return rows.map(row => row.map(value => cell(value, separator)).join(separator)).join('\r\n')
}

export function downloadTable(rows: unknown[][], name: string) {
  const file = new Blob(['\ufeff', serializeTable(rows, ',')], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(file)
  const link = document.createElement('a')
  link.href = url
  link.download = (name.replace(/[^a-z0-9_-]+/gi, '-').slice(0, 90) || 'result') + '.csv'
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
