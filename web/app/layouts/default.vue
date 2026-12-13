<script setup lang="ts">
const { user, logout, is } = useAuth()
const route = useRoute()
const pending = ref(0)
const toast = ref('')
let timer: ReturnType<typeof setInterval> | null = null

const links = computed(() => {
  const list: Array<{ to: string; label: string }> = []
  if (is('ops', 'supervisor')) list.push({ to: '/', label: 'My work' }, { to: '/tickets', label: 'Tickets' }, { to: '/shipments', label: 'Shipment lookup' })
  list.push({ to: '/chat', label: 'Staff chatbot' })
  if (is('supervisor')) list.push({ to: '/tickets?overdue=1', label: 'Overdue' }, { to: '/audit', label: 'Approvals & audit' }, { to: '/stats', label: 'Stats' })
  if (is('admin')) list.push({ to: '/admin/users', label: 'Users' }, { to: '/admin/chats', label: 'Telegram chats' }, { to: '/admin/procedures', label: 'Procedures' })
  return list
})

function active(to: string) {
  return route.fullPath === to || (to === '/tickets' && route.path.startsWith('/tickets') && !route.query.overdue)
}

async function poll() {
  try {
    const reply = await api<{ pending: number }>('/api/notifications')
    if (reply.pending > pending.value && timer) {
      toast.value = `New draft waiting for approval (${reply.pending} pending)`
      setTimeout(() => { toast.value = '' }, 6000)
    }
    pending.value = reply.pending
  } catch (failure) {
    if (statusOf(failure) === 401) {
      user.value = null
      await navigateTo('/login')
    }
  }
}

onMounted(async () => {
  if (is('admin')) return
  await poll()
  timer = setInterval(poll, 15000)
})
onBeforeUnmount(() => { if (timer) clearInterval(timer) })
</script>

<template>
  <div class="shell">
    <header class="nav">
      <NuxtLink to="/" class="brand"><span class="logo">F</span><span>Freight Hold Assistant</span></NuxtLink>
      <span v-if="user?.screen_masked" class="chip warn">masked screen</span>
      <div class="who">
        <NuxtLink v-if="!is('admin')" to="/tickets?status=Pending+review" class="drafts" title="Drafts waiting for approval">
          Drafts <span class="chip" :class="pending ? 'bad' : 'gray'">{{ pending }}</span>
        </NuxtLink>
        <span class="name">{{ user?.display_name }} <span class="tag">{{ user?.role }}</span></span>
        <button class="btn btn-ghost small" @click="logout">Sign out</button>
      </div>
    </header>
    <nav class="links">
      <NuxtLink v-for="link in links" :key="link.to" :to="link.to" :class="{ active: active(link.to) }">{{ link.label }}</NuxtLink>
    </nav>
    <main class="page">
      <slot />
    </main>
    <div v-if="toast" class="toast" role="status">{{ toast }}</div>
  </div>
</template>

<style scoped>
.shell { min-height: 100vh; display: flex; flex-direction: column; }
.nav {
  position: sticky; top: 0; z-index: 10;
  display: flex; align-items: center; gap: 1rem; flex-wrap: wrap;
  padding: 0.6rem 1.25rem;
  background: rgba(15, 16, 32, 0.92); backdrop-filter: blur(10px);
  border-bottom: 1px solid var(--line);
}
.brand { color: var(--text); }
.brand:hover { text-decoration: none; }
.who { margin-left: auto; display: flex; align-items: center; gap: 0.8rem; }
.drafts { color: var(--text); font-weight: 600; }
.name { font-weight: 600; font-size: 0.9rem; }
.links { display: flex; gap: 0.25rem; padding: 0.4rem 1.25rem; border-bottom: 1px solid var(--line); background: var(--bg-2); flex-wrap: wrap; }
.links a { padding: 0.4rem 0.8rem; border-radius: 10px; color: var(--muted); font-weight: 600; font-size: 0.92rem; }
.links a:hover { color: var(--text); text-decoration: none; background: var(--panel); }
.links a.active { color: var(--text); background: var(--panel-2); }
.page { width: 100%; max-width: 1300px; margin: 0 auto; padding: 1.25rem 1.25rem 4rem; flex: 1; }
</style>
