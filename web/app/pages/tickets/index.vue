<script setup lang="ts">
definePageMeta({ roles: ['ops', 'supervisor'] })

const route = useRoute()
const tickets = ref<any[]>([])
const statuses = ref<string[]>([])
const status = ref('')
const error = ref('')
const loading = ref(true)
const overdue = computed(() => route.query.overdue === '1')

async function load() {
  loading.value = true
  status.value = typeof route.query.status === 'string' ? route.query.status : ''
  const query: Record<string, string> = {}
  for (const key of ['status', 'mine', 'overdue']) {
    if (typeof route.query[key] === 'string' && route.query[key]) query[key] = route.query[key] as string
  }
  try {
    const reply = await api<{ statuses: string[]; tickets: any[] }>('/api/tickets', { query })
    tickets.value = reply.tickets
    statuses.value = reply.statuses
    error.value = ''
  } catch (failure) {
    error.value = apiError(failure)
  } finally {
    loading.value = false
  }
}

function filter() {
  navigateTo({ path: '/tickets', query: status.value ? { status: status.value } : {} })
}

watch(() => route.fullPath, load)
onMounted(load)
</script>

<template>
  <div class="stack">
    <h1>Tickets <span v-if="overdue" class="chip warn">overdue drafts</span><span v-if="route.query.mine" class="chip info">assigned to me</span></h1>
    <p v-if="error" class="alert alert-error" role="alert">{{ error }}</p>
    <form v-if="!overdue" class="card row" @submit.prevent="filter">
      <label class="muted small" for="status">Status</label>
      <select id="status" v-model="status">
        <option value="">All</option>
        <option v-for="name in statuses" :key="name" :value="name">{{ name }}</option>
      </select>
      <button class="btn btn-primary">Filter</button>
    </form>
    <section class="card">
      <TicketTable :tickets="tickets" :loading="loading" />
    </section>
  </div>
</template>
