<script setup lang="ts">
definePageMeta({ roles: ['ops', 'supervisor'] })

const tickets = ref<any[]>([])
const pending = ref(0)
const error = ref('')
const loading = ref(true)

async function load() {
  try {
    const reply = await api<{ pending: number; tickets: any[] }>('/api/work')
    tickets.value = reply.tickets
    pending.value = reply.pending
    error.value = ''
  } catch (failure) {
    error.value = apiError(failure)
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="stack">
    <h1>My work</h1>
    <p v-if="error" class="alert alert-error" role="alert">{{ error }}</p>
    <div v-if="pending" class="banner warn">
      <strong>{{ pending }} drafted repl{{ pending === 1 ? 'y' : 'ies' }} waiting for your approval.</strong>
      <NuxtLink to="/tickets?status=Pending+review">Open them</NuxtLink>
    </div>
    <div v-else-if="!loading" class="banner ok">No drafts waiting for approval.</div>
    <section class="card">
      <TicketTable :tickets="tickets" :loading="loading" brief />
    </section>
  </div>
</template>
