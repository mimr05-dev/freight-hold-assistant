<script setup lang="ts">
definePageMeta({ roles: ['ops', 'supervisor'] })

const route = useRoute()
const reference = ref('')
const analysis = ref<any>(null)
const error = ref('')
const busy = ref(false)

async function load() {
  reference.value = typeof route.query.ref === 'string' ? route.query.ref : ''
  analysis.value = null
  if (!reference.value) return
  busy.value = true
  try {
    analysis.value = await api<any>('/api/shipments', { query: { ref: reference.value } })
    error.value = ''
  } catch (failure) {
    error.value = apiError(failure)
  } finally {
    busy.value = false
  }
}

function lookup() {
  navigateTo({ path: '/shipments', query: { ref: reference.value.trim() } })
}

watch(() => route.fullPath, load)
onMounted(load)
</script>

<template>
  <div class="stack">
    <h1>Shipment lookup</h1>
    <form class="card row" @submit.prevent="lookup">
      <input v-model="reference" class="input" placeholder="Job, B/L or container number (IM260097, TJMR26374111, TZWU 154977 5)" maxlength="40" required>
      <button class="btn btn-primary" :disabled="busy"><span v-if="busy" class="spinner" />Analyse</button>
    </form>
    <p v-if="error" class="alert alert-error" role="alert">{{ error }}</p>
    <Analysis :analysis="analysis" />
  </div>
</template>
