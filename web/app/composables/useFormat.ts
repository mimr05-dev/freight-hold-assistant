export function rm(value: number | null | undefined) {
  return 'RM ' + Number(value || 0).toLocaleString('en-MY', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

export function short(value: string | null | undefined) {
  return (value || '').slice(0, 19).replace('T', ' ')
}

export function statusClass(status: string) {
  if (status === 'Pending review') return 'warn'
  if (status === 'Manual reply needed' || status === 'Rejected') return 'bad'
  if (status === 'Sent' || status === 'Approved') return 'ok'
  return 'gray'
}
