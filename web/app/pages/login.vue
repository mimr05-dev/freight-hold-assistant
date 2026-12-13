<script setup lang="ts">
definePageMeta({ layout: 'auth' })

const { login, home } = useAuth()
const route = useRoute()
const name = ref('')
const password = ref('')
const error = ref('')
const busy = ref(false)

async function submit() {
  error.value = ''
  busy.value = true
  try {
    await login(name.value, password.value)
    const next = typeof route.query.next === 'string' && route.query.next.startsWith('/') ? route.query.next : home()
    await navigateTo(next)
  } catch (failure) {
    error.value = apiError(failure)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <form class="stack" @submit.prevent="submit">
    <div class="field">
      <label for="login">Username</label>
      <input id="login" v-model="name" class="input" autocomplete="username" required autofocus maxlength="40">
    </div>
    <div class="field">
      <label for="password">Password</label>
      <input id="password" v-model="password" class="input" type="password" autocomplete="current-password" required maxlength="200">
    </div>
    <p v-if="error" class="alert alert-error" role="alert">{{ error }}</p>
    <button class="btn btn-primary btn-block" :disabled="busy">
      <span v-if="busy" class="spinner" />Sign in
    </button>
    <p class="center small muted">The demo users and passwords are printed by setup.bat (seed-demo).</p>
  </form>
</template>
