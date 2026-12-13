const ALLOWED: Array<[string, RegExp]> = [
  ['GET', /^auth\/me$/],
  ['POST', /^auth\/(login|logout)$/],
  ['GET', /^(notifications|work|tickets|shipments|audit|stats)$/],
  ['GET', /^tickets\/\d{1,9}$/],
  ['POST', /^tickets\/\d{1,9}\/(approve|reject|reopen|close|reassign)$/],
  ['POST', /^chat$/],
  ['GET', /^files\/(procedures|cases|documents|redacted)\/[A-Za-z0-9_.-]{1,120}$/],
  ['GET', /^admin\/(users|chats|procedures)$/],
  ['POST', /^admin\/(users|chats|procedures)$/],
]

export default defineEventHandler(async (event) => {
  const path = getRouterParam(event, 'path') || ''
  const method = event.method === 'HEAD' ? 'GET' : event.method
  const allowed = ALLOWED.some(([verb, pattern]) => verb === method && pattern.test(path))
  if (!allowed) {
    setResponseStatus(event, 404)
    return { detail: 'This address is not part of the Freight Hold Assistant.' }
  }
  const { backendUrl } = useRuntimeConfig(event)
  const search = getRequestURL(event).search
  return proxyRequest(event, `${backendUrl}/api/${path}${search}`)
})
