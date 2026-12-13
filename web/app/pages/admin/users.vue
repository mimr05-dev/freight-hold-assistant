<script setup lang="ts">
definePageMeta({ roles: ['admin'] })

const { user } = useAuth()
const users = ref<any[]>([])
const roles = ref<string[]>([])
const error = ref('')
const notice = ref('')
const busy = ref(false)
const form = reactive({ username: '', display_name: '', email: '', role: 'ops', password: '' })

async function load() {
  try {
    const reply = await api<any>('/api/admin/users')
    users.value = reply.users
    roles.value = reply.roles
  } catch (failure) {
    error.value = apiError(failure)
  }
}

async function send(body: Record<string, unknown>, done: string) {
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    await api('/api/admin/users', { method: 'POST', body })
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

async function create() {
  if (await send({ action: 'create', ...form }, `User ${form.username} created`)) {
    Object.assign(form, { username: '', display_name: '', email: '', role: 'ops', password: '' })
  }
}

onMounted(load)
</script>

<template>
  <div class="stack">
    <h1>Users and roles</h1>
    <p class="muted">Admins manage accounts but cannot approve replies or read tickets.</p>
    <p v-if="error" class="alert alert-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="alert alert-ok" role="status">{{ notice }}</p>
    <section class="card">
      <table class="table">
        <thead><tr><th>User</th><th>Name</th><th>E-mail</th><th>Role</th><th>Active</th><th /></tr></thead>
        <tbody>
          <tr v-for="person in users" :key="person.id">
            <td>{{ person.username }}</td><td>{{ person.display_name }}</td><td>{{ person.email }}</td>
            <td>
              <div class="row">
                <select v-model="person.role" :disabled="person.id === user?.id">
                  <option v-for="role in roles" :key="role" :value="role">{{ role }}</option>
                </select>
                <button class="btn small" :disabled="busy || person.id === user?.id" @click="send({ action: 'role', id: person.id, role: person.role }, 'Role changed; that user must sign in again')">Set</button>
              </div>
            </td>
            <td><span class="chip" :class="person.active ? 'ok' : 'gray'">{{ person.active ? 'yes' : 'no' }}</span></td>
            <td>
              <button class="btn small btn-ghost" :disabled="busy || person.id === user?.id"
                      @click="send({ action: person.active ? 'deactivate' : 'activate', id: person.id }, person.active ? 'User deactivated' : 'User activated')">
                {{ person.active ? 'Deactivate' : 'Activate' }}
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </section>
    <form class="card stack" @submit.prevent="create">
      <h2>Add a user</h2>
      <div class="grid-3">
        <input v-model="form.username" class="input" placeholder="username" required maxlength="40">
        <input v-model="form.display_name" class="input" placeholder="display name" required maxlength="80">
        <input v-model="form.email" class="input" type="email" placeholder="e-mail" required maxlength="120">
        <select v-model="form.role"><option v-for="role in roles" :key="role" :value="role">{{ role }}</option></select>
        <input v-model="form.password" class="input" type="password" placeholder="password (10+ characters)" required minlength="10" maxlength="200">
        <button class="btn btn-primary" :disabled="busy">Create</button>
      </div>
    </form>
  </div>
</template>
