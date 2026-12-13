<script setup lang="ts">
definePageMeta({ roles: ['admin'] })

const data = ref<any>({ links: [], customers: [], unlinked: [] })
const error = ref('')
const notice = ref('')
const busy = ref(false)
const form = reactive({ chat_id: '', party_id: '', verified: '' })

async function load() {
  try {
    data.value = await api<any>('/api/admin/chats')
  } catch (failure) {
    error.value = apiError(failure)
  }
}

async function send(body: Record<string, unknown>, done: string) {
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    await api('/api/admin/chats', { method: 'POST', body })
    notice.value = done
    await load()
    return true
  } catch (failure) {
    error.value = apiError(failure)
    return false
  } finally {
    busy.value = false
  }
}

async function link() {
  if (await send({ action: 'link', ...form }, `Chat ${form.chat_id} linked`)) Object.assign(form, { chat_id: '', party_id: '', verified: '' })
}

onMounted(load)
</script>

<template>
  <div class="stack">
    <h1>Telegram chats linked to customers</h1>
    <p class="muted">
      Only linked chats receive shipment details, and only for that customer's jobs. Link a chat after verifying the person
      (a call-back to the phone number on the customer master, or the customer confirming the chat id in writing).
    </p>
    <p v-if="error" class="alert alert-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="alert alert-ok" role="status">{{ notice }}</p>
    <form class="card stack" @submit.prevent="link">
      <div class="grid-3">
        <input v-model="form.chat_id" class="input" placeholder="Telegram chat id" required maxlength="30">
        <select v-model="form.party_id" required>
          <option value="" disabled>Customer</option>
          <option v-for="customer in data.customers" :key="customer.party_id" :value="customer.party_id">{{ customer.name }} ({{ customer.party_id }})</option>
        </select>
        <input v-model="form.verified" class="input" placeholder="How was this verified?" required maxlength="80">
      </div>
      <div><button class="btn btn-primary" :disabled="busy">Link chat</button></div>
    </form>
    <section class="card">
      <table class="table">
        <thead><tr><th>Chat id</th><th>Customer</th><th>Verified</th><th>Method</th><th>Active</th><th /></tr></thead>
        <tbody>
          <tr v-for="item in data.links" :key="item.chat_id">
            <td>{{ item.chat_id }}</td><td>{{ item.customer }}</td><td class="small">{{ short(item.verified_at) }}</td>
            <td class="small">{{ item.method }}</td><td><span class="chip" :class="item.active ? 'ok' : 'gray'">{{ item.active ? 'yes' : 'no' }}</span></td>
            <td><button v-if="item.active" class="btn small btn-ghost" :disabled="busy" @click="send({ action: 'unlink', chat_id: item.chat_id }, `Chat ${item.chat_id} unlinked`)">Unlink</button></td>
          </tr>
        </tbody>
      </table>
    </section>
    <section v-if="data.unlinked.length" class="card">
      <h2>Chats that wrote in but are not linked</h2>
      <table class="table">
        <tbody><tr v-for="item in data.unlinked" :key="item.chat_id"><td>{{ item.chat_id }}</td><td>{{ item.n }} message(s)</td><td class="small">last {{ short(item.last) }}</td></tr></tbody>
      </table>
    </section>
  </div>
</template>
