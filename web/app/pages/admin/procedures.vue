<script setup lang="ts">
definePageMeta({ roles: ['admin'] })

const data = ref<any>({ register: [], uploaded: [], index: {} })
const error = ref('')
const notice = ref('')
const busy = ref(false)
const form = reactive({ doc_code: '', version: 1, title: '', effective_date: '' })
const file = ref<File | null>(null)

async function load() {
  try {
    data.value = await api<any>('/api/admin/procedures')
  } catch (failure) {
    error.value = apiError(failure)
  }
}

function pick(event: Event) {
  file.value = (event.target as HTMLInputElement).files?.[0] || null
}

async function upload() {
  if (!file.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  const body = new FormData()
  for (const [key, value] of Object.entries(form)) body.append(key, String(value))
  body.append('file', file.value)
  try {
    await api('/api/admin/procedures', { method: 'POST', body })
    notice.value = `${form.doc_code} v${form.version} uploaded and the search index rebuilt`
    await load()
  } catch (failure) {
    error.value = apiError(failure)
  } finally {
    busy.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="stack">
    <h1>Procedure documents</h1>
    <p class="muted">
      Only current versions are searched. Superseded versions stay on file but are never used for answers.
      Index: {{ data.index.method || 'not built' }}, {{ data.index.chunks || 0 }} chunks, built {{ short(data.index.built_at) }}.
    </p>
    <p v-if="error" class="alert alert-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="alert alert-ok" role="status">{{ notice }}</p>
    <section class="card">
      <table class="table">
        <thead><tr><th>Code</th><th>Version</th><th>Title</th><th>Effective</th><th>Status</th><th>File</th></tr></thead>
        <tbody>
          <tr v-for="doc in data.register" :key="doc.file">
            <td>{{ doc.doc_code }}</td><td>{{ doc.version }}</td><td>{{ doc.title }}</td><td>{{ doc.effective_date }}</td>
            <td><span class="chip" :class="doc.status === 'Current' ? 'ok' : 'gray'">{{ doc.status }}</span></td>
            <td><a :href="`/api/files/procedures/${doc.file}`" target="_blank">{{ doc.file }}</a></td>
          </tr>
          <tr v-for="doc in data.uploaded" :key="doc.id">
            <td>{{ doc.doc_code }}</td><td>{{ doc.version }}</td><td>{{ doc.title }} <span class="chip info">uploaded</span></td><td>{{ doc.effective_date }}</td>
            <td><span class="chip" :class="doc.status === 'Current' ? 'ok' : 'gray'">{{ doc.status }}</span></td>
            <td><a :href="`/api/files/procedures/${doc.file}`" target="_blank">{{ doc.file }}</a></td>
          </tr>
        </tbody>
      </table>
    </section>
    <form class="card stack" @submit.prevent="upload">
      <h2>Upload a new version</h2>
      <div class="grid-3">
        <input v-model="form.doc_code" class="input" placeholder="SOP-IMP-04" required maxlength="12">
        <input v-model.number="form.version" class="input" type="number" min="1" placeholder="version" required>
        <input v-model="form.title" class="input" placeholder="title" required maxlength="120">
        <input v-model="form.effective_date" class="input" placeholder="effective date dd/mm/yyyy" maxlength="10">
        <input class="input" type="file" accept="application/pdf" required @change="pick">
        <button class="btn btn-primary" :disabled="busy"><span v-if="busy" class="spinner" />Upload and re-index</button>
      </div>
      <p class="small muted">PDF only, up to 10 MB. The previous version of the same code becomes superseded.</p>
    </form>
  </div>
</template>
