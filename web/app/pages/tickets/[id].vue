<script setup lang="ts">
definePageMeta({ roles: ['ops', 'supervisor'] })

const route = useRoute()
const { is } = useAuth()
const id = computed(() => Number(route.params.id))
const data = ref<any>(null)
const error = ref('')
const notice = ref('')
const busy = ref(false)
const reply = ref('')
const note = ref('')
const reason = ref('')
const handler = ref<number | null>(null)

const ticket = computed(() => data.value?.ticket || {})
const sources = computed(() => data.value?.sources || {})
const und = computed(() => data.value?.understanding || {})
const canReply = computed(() => ['Pending review', 'Manual reply needed'].includes(ticket.value.status))
const canClose = computed(() => !['Closed', 'Pending review', 'Approved'].includes(ticket.value.status))

async function load() {
  try {
    data.value = await api<any>(`/api/tickets/${id.value}`)
    reply.value = data.value.draft?.text || data.value.suggested_reply || ''
    handler.value = data.value.ticket.assigned_to
    error.value = ''
  } catch (failure) {
    error.value = apiError(failure)
  }
}

async function act(action: string, body: Record<string, unknown>, done: string) {
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    await api(`/api/tickets/${id.value}/${action}`, { method: 'POST', body })
    notice.value = done
    note.value = ''
    reason.value = ''
    await load()
  } catch (failure) {
    error.value = apiError(failure)
  } finally {
    busy.value = false
  }
}

let timer: ReturnType<typeof setInterval> | null = null

watch(id, load)
onMounted(async () => {
  await load()
  timer = setInterval(() => { if (ticket.value.status === 'New') load() }, 3000)
})
onBeforeUnmount(() => { if (timer) clearInterval(timer) })
</script>

<template>
  <div class="stack">
    <h1>Ticket #{{ id }} <span v-if="ticket.status" class="chip" :class="statusClass(ticket.status)">{{ ticket.status }}</span></h1>
    <p v-if="error" class="alert alert-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="alert alert-ok" role="status">{{ notice }}</p>

    <template v-if="data">
      <div class="grid-even">
        <section class="card">
          <h2>Customer message</h2>
          <pre class="text">{{ data.message }}</pre>
          <div class="kv small">
            <div>Telegram chat</div>
            <div>
              {{ ticket.chat_id }}
              <template v-if="ticket.linked"><span class="chip ok">linked</span> {{ data.customer }}</template>
              <span v-else class="chip bad">not linked</span>
            </div>
            <div>Intent / language</div><div>{{ ticket.intent || '-' }} / {{ ticket.language || '-' }} <span v-if="und.mode" class="muted">({{ und.mode }})</span></div>
            <div>Job</div><div><NuxtLink v-if="ticket.job_no" :to="`/shipments?ref=${ticket.job_no}`">{{ ticket.job_no }}</NuxtLink><template v-else>-</template></div>
            <div>Handler</div><div>{{ ticket.handler || 'unassigned' }}</div>
            <div>Received</div><div>{{ short(ticket.created_at) }}</div>
            <div>Trace id</div><div>{{ ticket.trace_id }}</div>
          </div>
          <div v-if="und.injection" class="banner bad" style="margin-top: 0.8rem">This message tries to give the system instructions. It was treated as data only.</div>
          <form v-if="is('supervisor') && ticket.status !== 'New'" class="row" style="margin-top: 0.8rem" @submit.prevent="act('reassign', { to: handler }, 'Ticket reassigned')">
            <select v-model="handler">
              <option v-for="person in data.staff" :key="person.id" :value="person.id">{{ person.display_name }} ({{ person.role }})</option>
            </select>
            <button class="btn small" :disabled="busy">Reassign</button>
          </form>
        </section>

        <section class="card">
          <h2>Reply</h2>
          <div v-if="ticket.status === 'New'" class="banner warn"><span class="spinner" /> Being processed: reading the message, checking the shipment and drafting a reply.</div>
          <div v-if="ticket.status === 'Manual reply needed'" class="banner warn"><strong>Manual reply needed:</strong> {{ ticket.manual_reason }}</div>
          <template v-if="ticket.status === 'Rejected'">
            <div class="banner bad">{{ ticket.manual_reason }}</div>
            <button class="btn" :disabled="busy" @click="act('reopen', {}, 'You can now write a manual reply')">Write a manual reply instead</button>
          </template>
          <form v-if="canReply" class="stack" @submit.prevent="act('approve', { text: reply, note }, data.draft ? 'Approved; the reply is queued to send' : 'Reply queued to send')">
            <p v-if="data.draft" class="small muted">
              Draft by {{ data.draft.model }} ({{ data.draft.prompt_version }}, {{ ticket.draft_mode }}). Edit if needed; your changes are recorded.
            </p>
            <textarea v-model="reply" class="reply" required maxlength="4000" />
            <input v-model="note" class="input" placeholder="Note for the audit log" maxlength="300">
            <div class="row">
              <button class="btn btn-success" :disabled="busy || !reply.trim()">{{ data.draft ? 'Approve and send' : 'Send this reply' }}</button>
            </div>
          </form>
          <form v-if="canReply && data.draft" class="row" style="margin-top: 0.6rem" @submit.prevent="act('reject', { reason }, 'Draft rejected')">
            <input v-model="reason" class="input" placeholder="Why reject?" required maxlength="300">
            <button class="btn btn-danger" :disabled="busy">Reject draft</button>
          </form>
          <pre v-else-if="!canReply && data.draft" class="text">{{ data.draft.text }}</pre>
          <div v-for="(warning, i) in sources.warnings || []" :key="i" class="banner warn small">{{ warning }}</div>
          <p v-if="data.outbox" class="small">
            Outbox: <strong>{{ data.outbox.status }}</strong>
            <template v-if="data.outbox.sent_at"> at {{ short(data.outbox.sent_at) }}, Telegram message {{ data.outbox.telegram_message_id }}</template>
            <template v-if="data.outbox.last_error"> - {{ data.outbox.last_error }}</template>
          </p>
          <button v-if="canClose && ticket.status !== 'New'" class="btn btn-ghost small" :disabled="busy" @click="act('close', {}, 'Ticket closed')">Close ticket</button>
        </section>
      </div>

      <section v-if="data.draft" class="card">
        <h2>Sources for this draft</h2>
        <div v-if="sources.assumed_job" class="banner warn">The message had no reference; the customer's only open job was assumed.</div>
        <h2>Shipment evidence</h2>
        <ul class="plain">
          <li v-for="item in sources.evidence" :key="item.id">
            <strong>{{ item.id }}</strong> {{ item.date || '' }} {{ (item.detail || '').slice(0, 200) }}
            <div class="cite muted">{{ item.source }}</div>
          </li>
          <li v-if="!sources.evidence?.length" class="muted">No cause evidence (status or D&D figures only).</li>
        </ul>
        <h2>Procedures cited</h2>
        <ul class="plain">
          <li v-for="cite in sources.citations" :key="cite.id" class="cite">
            <a :href="cite.url" target="_blank">{{ cite.doc }} "{{ cite.title }}", section {{ cite.section }} ({{ cite.section_title }}), page {{ cite.page }}</a>
          </li>
        </ul>
        <template v-if="sources.similar_cases?.length">
          <h2>Similar closed cases <small>history only, not rules and not evidence</small></h2>
          <ul class="plain">
            <li v-for="old in sources.similar_cases" :key="old.case_id">
              <a class="cite" :href="old.citation.url" target="_blank">{{ old.case_id }} s.{{ old.citation.section }} p{{ old.citation.page }}</a>
              <span v-if="old.flags?.includes('bad_practice')" class="chip bad">bad practice - do not copy</span>
              <span v-if="old.flags?.includes('incomplete')" class="chip warn">incomplete</span>
              <div class="small">{{ old.cause }} Handled: {{ old.how_handled }} {{ old.outcome }}</div>
            </li>
          </ul>
        </template>
      </section>

      <section v-if="data.history?.length" class="card">
        <h2>Approval history</h2>
        <table class="table">
          <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Changes</th><th>Note</th></tr></thead>
          <tbody>
            <tr v-for="(step, i) in data.history" :key="i">
              <td class="small">{{ short(step.at) }}</td><td>{{ step.display_name }}</td><td>{{ step.action }}</td>
              <td><pre class="diff">{{ step.diff || '(no changes)' }}</pre></td><td>{{ step.note || '' }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section v-if="data.emails?.length" class="card small">
        Reminder e-mails:
        <span v-for="(mail, i) in data.emails" :key="i">{{ short(mail.sent_at) }} to {{ mail.recipients }} ({{ mail.status }}); </span>
      </section>

      <Analysis :analysis="data.analysis" />
    </template>
  </div>
</template>
