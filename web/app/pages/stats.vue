<script setup lang="ts">
definePageMeta({ roles: ['supervisor'] })

const data = ref<any>(null)
const error = ref('')

onMounted(async () => {
  try {
    data.value = await api<any>('/api/stats')
  } catch (failure) {
    error.value = apiError(failure)
  }
})
</script>

<template>
  <div class="stack">
    <h1>Response times and common causes</h1>
    <p v-if="error" class="alert alert-error" role="alert">{{ error }}</p>
    <template v-if="data">
      <div class="grid-3">
        <section class="card"><div class="muted">Tickets</div><div class="big-number">{{ data.summary.tickets }}</div></section>
        <section class="card"><div class="muted">Median draft-to-approval (min)</div><div class="big-number">{{ data.summary.median_review_min ?? '-' }}</div></section>
        <section class="card"><div class="muted">90th percentile (min)</div><div class="big-number">{{ data.summary.p90_review_min ?? '-' }}</div></section>
      </div>
      <div class="grid-even">
        <section class="card">
          <h2>Common causes in customer questions</h2>
          <table class="table"><tbody><tr v-for="[cause, count] in data.causes" :key="cause"><td>{{ cause }}</td><td class="num">{{ count }}</td></tr></tbody></table>
        </section>
        <section class="card">
          <h2>Tickets by status</h2>
          <table class="table"><tbody><tr v-for="(count, status) in data.statuses" :key="status"><td>{{ status }}</td><td class="num">{{ count }}</td></tr></tbody></table>
        </section>
      </div>
    </template>
  </div>
</template>
