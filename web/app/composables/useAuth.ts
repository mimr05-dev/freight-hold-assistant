export interface User {
  id: number
  username: string
  display_name: string
  role: 'ops' | 'supervisor' | 'admin'
  csrf: string
  screen_masked: boolean
}

export function useAuth() {
  const user = useState<User | null>('user', () => null)
  const loaded = useState<boolean>('auth-loaded', () => false)

  async function refresh() {
    try {
      user.value = await api<User>('/api/auth/me')
    } catch {
      user.value = null
    }
    loaded.value = true
  }

  async function login(username: string, password: string) {
    user.value = await api<User>('/api/auth/login', { method: 'POST', body: { username, password } })
  }

  async function logout() {
    await api('/api/auth/logout', { method: 'POST' }).catch(() => null)
    user.value = null
    await navigateTo('/login')
  }

  function is(...roles: User['role'][]) {
    return !!user.value && roles.includes(user.value.role)
  }

  function home() {
    return user.value?.role === 'admin' ? '/admin/users' : '/'
  }

  return { user, loaded, refresh, login, logout, is, home }
}
