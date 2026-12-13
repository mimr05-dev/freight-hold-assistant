<script setup lang="ts">
const props = defineProps<{ analysis: any }>()
const cause = computed(() => props.analysis?.primary_cause)
const dnd = computed(() => props.analysis?.dnd || {})

function documentLink(id: string) {
  return `/api/files/documents/${id.split('#')[0]}.pdf`
}
</script>

<template>
  <div v-if="analysis?.found" class="stack">
    <section class="card grid-3">
      <div>
        <div class="muted small">Job</div>
        <strong>{{ analysis.job_no }}</strong> <span class="chip gray">{{ analysis.direction }}</span>
        <div class="small">B/L {{ analysis.bl_no }} · {{ analysis.vessel }} · ETA {{ analysis.eta }} · {{ analysis.terminal || '' }}</div>
      </div>
      <div>
        <div class="muted small">System status</div>
        <strong>{{ analysis.status }}</strong> - {{ analysis.status_text }}
      </div>
      <div>
        <div class="muted small">Containers</div>
        <span v-for="box in analysis.containers" :key="box.cntr_no" class="chip info">{{ box.cntr_no }} {{ box.size }}'</span>
      </div>
    </section>

    <section class="card">
      <h2>Most likely cause</h2>
      <div v-if="analysis.evidence_verdict === 'insufficient'" class="banner bad"><strong>Not enough evidence.</strong> Do not state a cause.</div>
      <div v-else-if="analysis.evidence_verdict === 'weak'" class="banner warn"><strong>Weak evidence</strong> (tracker remark only). Confirm before replying.</div>
      <div v-else-if="analysis.evidence_verdict === 'conflicting'" class="banner warn"><strong>Conflicting evidence.</strong> See below.</div>
      <template v-if="cause">
        <div class="kv">
          <div>Cause</div>
          <div>
            <strong>{{ cause.label }}</strong>
            <span v-if="cause.open" class="chip bad">still open</span>
            <span v-else class="chip ok">resolved {{ cause.end || '' }}</span>
          </div>
          <div>Since</div><div>{{ cause.start || 'date not recorded' }}</div>
          <div>Responsible party</div><div>{{ cause.responsible }} - pays: {{ cause.paid_by }} (POL-01 s.3)</div>
          <div>Procedure</div><div>{{ cause.procedure }}</div>
        </div>
        <h2 style="margin-top: 1rem">Evidence</h2>
        <ul class="plain">
          <li v-for="(item, i) in cause.evidence" :key="i">
            <span class="chip gray">{{ item.type }}</span> {{ item.date || '' }} - {{ item.detail }}
            <div class="cite muted">
              {{ item.source }}
              <template v-if="item.type === 'email'"> · {{ item.id }}</template>
              <template v-else-if="item.type === 'document'"> · <a :href="documentLink(item.id)" target="_blank">open document</a></template>
            </div>
          </li>
        </ul>
      </template>
      <template v-if="analysis.other_causes?.length">
        <h2>Other causes on file</h2>
        <ul class="plain">
          <li v-for="(other, i) in analysis.other_causes" :key="i">
            {{ other.label }} <span v-if="other.open">(open)</span> - evidence score {{ other.score }}
            <div v-if="other.evidence?.length" class="cite muted">{{ other.evidence[0].source }}</div>
          </li>
        </ul>
      </template>
      <template v-if="analysis.conflicts?.length">
        <h2 class="warn">Conflicting evidence</h2>
        <ul class="plain">
          <li v-for="(conflict, i) in analysis.conflicts" :key="i">{{ conflict.detail }} <span class="cite muted">({{ conflict.source }})</span></li>
        </ul>
      </template>
      <template v-if="analysis.missing_evidence?.length">
        <h2>Missing evidence</h2>
        <ul class="plain"><li v-for="(missing, i) in analysis.missing_evidence" :key="i">{{ missing }}</li></ul>
      </template>
    </section>

    <section class="card">
      <h2>Demurrage and detention <small>calculated in code</small></h2>
      <p>
        {{ dnd.carrier }} · free time {{ dnd.free_days }} days · tariff {{ dnd.tariff }}
        <span v-if="dnd.running" class="chip warn">still running (counted to today)</span>
      </p>
      <table class="table">
        <thead><tr><th>Container</th><th>Size</th><th>From</th><th>To</th><th class="num">Days used</th><th class="num">Chargeable</th><th>Tiers</th><th class="num">Amount</th></tr></thead>
        <tbody>
          <tr v-for="box in dnd.containers" :key="box.container">
            <td>{{ box.container }}</td><td>{{ box.size }}'</td><td>{{ box.start || '' }}</td><td>{{ box.end || '' }}</td>
            <td class="num">{{ box.days_used || 0 }}</td><td class="num">{{ box.chargeable_days }}</td>
            <td class="small"><span v-for="(tier, i) in box.tiers || []" :key="i">{{ tier.days }} x RM{{ Math.round(tier.rate) }} </span>{{ box.note || '' }}</td>
            <td class="num">{{ rm(box.amount) }}</td>
          </tr>
          <tr><th colspan="7">Total ({{ dnd.chargeable_days }} chargeable days)</th><th class="num">{{ rm(dnd.total) }}</th></tr>
        </tbody>
      </table>
      <template v-if="dnd.split?.length">
        <h2 style="margin-top: 1rem">Split by cause and party <small>POL-01 s.2</small></h2>
        <table class="table">
          <thead><tr><th>Cause</th><th>Hold window</th><th class="num">Days</th><th class="num">Amount</th><th>Paid by</th></tr></thead>
          <tbody>
            <tr v-for="(part, i) in dnd.split" :key="i">
              <td>{{ part.label }}</td><td>{{ (part.window || ['', '']).join(' to ') }}</td>
              <td class="num">{{ part.days }}</td><td class="num">{{ rm(part.amount) }}</td><td>{{ part.paid_by }}</td>
            </tr>
          </tbody>
        </table>
      </template>
      <p v-if="dnd.storage?.length" style="margin-top: 0.8rem">
        Port storage (rolled export, TAR-01 s.4):
        <span v-for="store in dnd.storage" :key="store.container">{{ store.container }} {{ store.storage_days }} d = {{ rm(store.amount) }}; </span>
      </p>
      <p class="small muted" style="margin-top: 0.8rem">
        Billed in LEGACY_CHARGES: D&D {{ rm(analysis.billed?.total) }}, storage {{ rm(analysis.billed?.storage) }}<template v-if="analysis.billed?.credits">, credit notes {{ rm(analysis.billed.credits) }}</template>.
        <template v-if="analysis.carrier_invoice"> Carrier invoice: {{ analysis.carrier_invoice.chargeable_days }} days, {{ rm(analysis.carrier_invoice.total) }}.</template>
      </p>
      <div v-for="(check, i) in analysis.dnd_checks" :key="i" class="banner warn">{{ check }}</div>
    </section>

    <section v-if="analysis.mismatches?.length" class="card">
      <h2>Document comparison</h2>
      <table class="table">
        <thead><tr><th>Field</th><th>Document A</th><th>Value</th><th>Document B</th><th>Value</th><th>Result</th></tr></thead>
        <tbody>
          <tr v-for="(mismatch, i) in analysis.mismatches" :key="i">
            <td>{{ mismatch.field }}</td><td class="small">{{ mismatch.doc_a }}</td><td>{{ mismatch.value_a }}</td>
            <td class="small">{{ mismatch.doc_b }}</td><td>{{ mismatch.value_b }}</td>
            <td><span class="chip" :class="mismatch.severity === 'real' ? 'bad' : 'gray'">{{ mismatch.severity }}</span> <span class="small">{{ mismatch.note }}</span></td>
          </tr>
        </tbody>
      </table>
    </section>

    <section class="card">
      <h2>Timeline</h2>
      <table class="table">
        <thead><tr><th>Date</th><th>Event</th><th>Source</th></tr></thead>
        <tbody>
          <tr v-for="(event, i) in analysis.timeline" :key="i">
            <td class="small">{{ event.date }}</td>
            <td :style="event.cause ? 'font-weight: 700' : ''">{{ (event.event || '').slice(0, 220) }}</td>
            <td class="cite muted">{{ event.source }}</td>
          </tr>
        </tbody>
      </table>
      <p v-if="analysis.tracker?.length" class="small" style="margin-top: 0.8rem">
        <span v-for="(remark, i) in analysis.tracker" :key="i">{{ remark }}<br></span>
      </p>
      <h2 style="margin-top: 1rem">Documents linked to this job</h2>
      <div class="row">
        <span v-for="(doc, i) in analysis.documents" :key="i" class="chip gray">
          {{ doc.doc_type }} <a :href="`/api/files/documents/${doc.file}#page=${doc.page_from}`" target="_blank">{{ doc.file }} p{{ doc.page_from }}</a>
          <span v-if="doc.method !== 'text'" class="gap">OCR {{ doc.ocr_quality }}</span>
          <span v-if="!doc.readable" class="gap bad">unreadable</span>
          <span v-if="doc.pii_flags" class="gap warn">{{ doc.pii_flags }}</span>
        </span>
      </div>
    </section>
  </div>
  <div v-else-if="analysis" class="banner bad">{{ analysis.message }}</div>
</template>

<style scoped>
.gap { margin-left: 0.35rem; }
.bad { color: var(--bad); }
.warn { color: var(--warn); }
</style>
