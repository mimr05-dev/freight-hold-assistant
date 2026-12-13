const PUBLIC = ['/login']

export default defineNuxtRouteMiddleware(async (to) => {
  const { user, loaded, refresh, home } = useAuth()
  if (!loaded.value) await refresh()
  const isPublic = PUBLIC.includes(to.path)
  if (!user.value && !isPublic) {
    return navigateTo({ path: '/login', query: to.path === '/' ? {} : { next: to.fullPath } })
  }
  if (user.value && isPublic) {
    return navigateTo(home())
  }
  const roles = to.meta.roles as string[] | undefined
  if (user.value && roles && !roles.includes(user.value.role)) {
    return navigateTo(home())
  }
})
