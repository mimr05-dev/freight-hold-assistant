<template>
  <div class="auth-page">
    <div class="card auth-card">
      <div class="brand big"><span class="logo">F</span><span>Freight Hold Assistant</span></div>
      <p class="muted small">Selat Bestari Logistics, internal use only. Activity is logged.</p>
      <slot />
    </div>
  </div>
</template>

<style scoped>
.auth-page { min-height: 100vh; display: grid; place-items: center; padding: 1rem; }
.auth-card { width: 100%; max-width: 380px; }
.big { font-size: 1.2rem; margin-bottom: 0.4rem; }
</style>
