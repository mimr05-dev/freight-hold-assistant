<script setup lang="ts">
const question = ref('')
const log = ref<Array<{ question: string; answer: any }>>([])
const error = ref('')
const busy = ref(false)

async function ask() {
  const text = question.value.trim()
  if (!text) return
  busy.value = true
  error.value = ''
  try {
    const answer = await api<any>('/api/chat', { method: 'POST', body: { question: text } })
    log.value.push({ question: text, answer })
    question.value = ''
    await nextTick()
    window.scrollTo(0, document.body.scrollHeight)
  } catch (failure) {
    error.value = apiError(failure)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="stack">
    <h1>Staff chatbot</h1>
    <p class="muted">Ask about procedures, closed cases, or tickets you may see. It only reads: it cannot approve or send anything.</p>
    <section v-for="(turn, i) in log" :key="i" class="card">
      <p><strong>You:</strong> {{ turn.question }}</p>
      <div class="row small"><strong>Assistant</strong><span class="chip info">{{ turn.answer.tool }}</span><span v-if="turn.answer.mode" class="chip gray">{{ turn.answer.mode }}</span></div>
      <p style="margin-top: 0.5rem">{{ turn.answer.answer || turn.answer.error }}</p>
      <div v-if="turn.answer.note" class="banner warn small">{{ turn.answer.note }}</div>
      <ul v-if="turn.answer.statements?.length" class="plain">
        <li v-for="(statement, j) in turn.answer.statements" :key="j">
          {{ statement.text }}
          <div class="cite">
            <a v-for="(cite, k) in statement.citations" :key="k" :href="cite.url" target="_blank">{{ cite.doc }} s.{{ cite.section }} p{{ cite.page }}<template v-if="k < statement.citations.length - 1"> · </template></a>
          </div>
        </li>
      </ul>
      <template v-if="turn.answer.cases?.length">
        <p class="small"><strong>Similar closed cases (history, not rules):</strong></p>
        <ul class="plain">
          <li v-for="(old, j) in turn.answer.cases" :key="j" class="small">
            <a :href="old.citation.url" target="_blank">{{ old.citation.doc }} s.{{ old.citation.section }} p{{ old.citation.page }}</a>
            {{ old.how_handled }} <span v-if="old.caution" class="chip bad">{{ old.caution }}</span>
          </li>
        </ul>
      </template>
      <ul v-if="turn.answer.items?.length" class="plain">
        <li v-for="(item, j) in turn.answer.items" :key="j"><NuxtLink :to="item.url">{{ item.label }}</NuxtLink></li>
      </ul>
    </section>
    <p v-if="error" class="alert alert-error" role="alert">{{ error }}</p>
    <form class="card row" @submit.prevent="ask">
      <input v-model="question" class="input" placeholder="What documents do we need for a valuation query? / Which drafts are overdue? / Status of ticket 3"
             autocomplete="off" maxlength="1000">
      <button class="btn btn-primary" :disabled="busy"><span v-if="busy" class="spinner" />Ask</button>
    </form>
  </div>
</template>
