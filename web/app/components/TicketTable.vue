<script setup lang="ts">
defineProps<{ tickets: any[]; loading?: boolean; brief?: boolean }>()
</script>

<template>
  <table class="table">
    <thead>
      <tr>
        <th>#</th><th>Status</th><th>Job</th><th>Intent</th>
        <template v-if="brief"><th>Received</th><th>Why manual</th></template>
        <template v-else><th>Lang</th><th>Handler</th><th>Received</th><th>Draft ready</th><th>Reminder</th></template>
      </tr>
    </thead>
    <tbody>
      <tr v-for="ticket in tickets" :key="ticket.id">
        <td><NuxtLink :to="`/tickets/${ticket.id}`">#{{ ticket.id }}</NuxtLink></td>
        <td>
          <span class="chip" :class="statusClass(ticket.status)">{{ ticket.status }}</span>
          <span v-if="ticket.injection" class="chip bad">injection</span>
        </td>
        <td>{{ ticket.job_no || '-' }}</td>
        <td>{{ ticket.intent || '-' }}</td>
        <template v-if="brief">
          <td class="small">{{ short(ticket.created_at) }}</td>
          <td class="small">{{ ticket.manual_reason || '' }}</td>
        </template>
        <template v-else>
          <td>{{ ticket.language || '' }}</td>
          <td>{{ ticket.handler || 'unassigned' }}</td>
          <td class="small">{{ short(ticket.created_at) }}</td>
          <td class="small">{{ short(ticket.draft_ready_at) }}</td>
          <td class="small">{{ ticket.reminder_sent_at ? 'sent ' + short(ticket.reminder_sent_at) : '' }}</td>
        </template>
      </tr>
    </tbody>
  </table>
  <p v-if="loading" class="muted center"><span class="spinner" /> Loading</p>
  <p v-else-if="!tickets.length" class="muted center">Nothing here.</p>
</template>
