type Options = {
  method?: 'GET' | 'POST'
  body?: Record<string, unknown> | FormData
  query?: Record<string, string | number>
}

export function api<T>(url: string, options: Options = {}): Promise<T> {
  const user = useState<{ csrf?: string } | null>('user')
  const headers: Record<string, string> = {}
  if (options.method === 'POST' && user.value?.csrf) headers['X-CSRF-Token'] = user.value.csrf
  return $fetch<T>(url, { credentials: 'include', headers, ...options })
}

export function statusOf(error: unknown): number | undefined {
  const failure = error as { statusCode?: number; status?: number }
  return failure?.statusCode ?? failure?.status
}

export function apiError(error: unknown): string {
  const failure = error as { data?: { detail?: unknown }; statusCode?: number; status?: number }
  const detail = failure?.data?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return 'Some fields are missing or too long.'
  const status = failure?.statusCode ?? failure?.status
  if (!status || status >= 502) return 'Cannot reach the Freight Hold Assistant backend. Is run.bat still running?'
  return 'Something went wrong. Please try again.'
}
