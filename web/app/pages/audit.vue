<script setup lang="ts">
definePageMeta({ roles: ['supervisor'] })

const data = ref<any>({ approvals: [], log: [] })
const error = ref('')

onMounted(async () => {
  try {
    data.value = await api<any>('/api/audit')
  } catch (failure) {
    error.value = apiError(failure)
  }
})
</script>

<template>
  <div class="stack">
    <h1>Approvals and audit log</h1>
    <p v-if="error" class="alert alert-error" role="alert">{{ error }}</p>
    <section class="card">
      <h2>Who approved what</h2>
      <table class="table">
        <thead><tr><th>When</th><th>Ticket</th><th>Who</th><th>Action</th><th>Changes made</th><th>Note</th></tr></thead>
        <tbody>
          <tr v-for="(step, i) in data.approvals" :key="i">
            <td class="small">{{ short(step.at) }}</td><td><NuxtLink :to="`/tickets/${step.ticket_id}`">#{{ step.ticket_id }}</NuxtLink></td>
            <td>{{ step.display_name }}</td><td>{{ step.action }}</td><td><pre class="diff">{{ step.diff || '' }}</pre></td><td>{{ step.note || '' }}</td>
          </tr>
        </tbody>
      </table>
    </section>
    <section class="card">
      <h2>Audit log <small>latest 300</small></h2>
      <table class="table small">
        <thead><tr><th>When</th><th>User</th><th>Action</th><th>Target</th><th>Detail</th><th>IP</th></tr></thead>
        <tbody>
          <tr v-for="(entry, i) in data.log" :key="i">
            <td>{{ short(entry.at) }}</td><td>{{ entry.username }}</td><td>{{ entry.action }}</td><td>{{ entry.target }}</td><td>{{ entry.detail }}</td><td>{{ entry.ip || '' }}</td>
          </tr>
        </tbody>
      </table>
    </section>
  </div>
</template>
