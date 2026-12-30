<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import ApiError from '../components/ApiError.vue'
import StatusBadge from '../components/StatusBadge.vue'
import { ApiRequestError, apiSend, asApiError, fetchAll } from '../api/client'
import type { CreatedInvite, Invite, Person } from '../api/types'
import { useSessionStore } from '../stores/session'

const router = useRouter()
const session = useSessionStore()

const people = ref<Person[]>([])
const invites = ref<Invite[]>([])
const loading = ref(true)
const loadError = ref<ApiRequestError | null>(null)
const actionError = ref<ApiRequestError | null>(null)
const pending = ref(false)
const email = ref('')
const created = ref<CreatedInvite | null>(null)
const copied = ref(false)
const confirmId = ref('')
const confirmBox = ref<HTMLElement | null>(null)

const confirmPerson = computed(() => people.value.find((person) => person.id === confirmId.value))

async function load() {
  loadError.value = null
  try {
    ;[people.value, invites.value] = await Promise.all([
      fetchAll<Person>('/api/people'),
      fetchAll<Invite>('/api/people/invites'),
    ])
  } catch (caught) {
    loadError.value = asApiError(caught)
  } finally {
    loading.value = false
  }
}

onMounted(load)

function formatWhen(value: string): string {
  return new Date(value).toLocaleString()
}

function keysText(person: Person): string {
  const who = person.is_you ? 'you' : 'they'
  if (person.active_api_keys === 0) return `No API key that ${who} made is in use.`
  const keys =
    person.active_api_keys === 1 ? `1 API key that ${who} made stops` : `${person.active_api_keys} API keys that ${who} made stop`
  return `${keys} working at once. Programs that use ${person.active_api_keys === 1 ? 'it' : 'them'} need a new key from someone else.`
}

async function run(work: () => Promise<void>) {
  actionError.value = null
  pending.value = true
  try {
    await work()
  } catch (caught) {
    actionError.value = asApiError(caught)
    if (actionError.value.status === 404) {
      // Someone else did it already, so this page is out of date.
      confirmId.value = ''
      await load()
    }
  } finally {
    pending.value = false
  }
}

async function send<T>(path: string, method: string, body?: unknown): Promise<T> {
  await session.ensure()
  return apiSend<T>(path, method, session.csrfToken, body)
}

function invitePerson(address: string) {
  return run(async () => {
    created.value = null
    copied.value = false
    created.value = await send<CreatedInvite>('/api/people/invites', 'POST', { email: address })
    email.value = ''
    await load()
  })
}

async function copyLink() {
  if (!created.value) return
  try {
    await navigator.clipboard.writeText(created.value.link)
    copied.value = true
  } catch {
    actionError.value = new ApiRequestError(
      0,
      'invalid_request',
      'Could not copy the link.',
      'Select it and copy it yourself.',
    )
  }
}

function cancelInvite(invite: Invite) {
  return run(async () => {
    await send(`/api/people/invites/${invite.id}`, 'DELETE')
    if (created.value?.id === invite.id) created.value = null
    await load()
  })
}

let askedFrom: HTMLElement | null = null

function askRemove(person: Person, event: Event) {
  askedFrom = event.currentTarget as HTMLElement
  // The number of API keys may have changed since the page was opened.
  return run(async () => {
    await load()
    if (loadError.value) return
    confirmId.value = person.id
    // The question is above the table, so a long list would hide it.
    await nextTick()
    confirmBox.value?.focus()
  })
}

async function closeConfirm() {
  confirmId.value = ''
  await nextTick()
  askedFrom?.focus()
}

function removePerson(person: Person) {
  return run(async () => {
    await send(`/api/people/${person.id}`, 'DELETE')
    confirmId.value = ''
    if (person.is_you) {
      await session.load()
      await router.replace({ name: 'sign-in' })
      return
    }
    await load()
  })
}
</script>

<template>
  <section class="people-page">
    <h1>People</h1>
    <p>Everyone here is an admin and sees every integration.</p>
    <p v-if="loading" role="status">Loading people…</p>
    <ApiError :error="loadError" />
    <ApiError :error="actionError" />

    <div
      v-if="confirmPerson"
      ref="confirmBox"
      class="confirm"
      role="dialog"
      aria-labelledby="remove-title"
      tabindex="-1"
    >
      <h2 id="remove-title">
        {{ confirmPerson.is_you ? 'Remove your own account?' : `Remove ${confirmPerson.email}?` }}
      </h2>
      <p>
        {{ confirmPerson.is_you ? 'You are' : 'This person is' }} signed out everywhere and cannot sign in
        again.
      </p>
      <p class="keys-warning">
        <strong>{{ keysText(confirmPerson) }}</strong>
      </p>
      <p>
        Open invites that {{ confirmPerson.is_you ? 'you' : 'they' }} made are cancelled. Integrations and
        stored data stay. This cannot be undone.
      </p>
      <div class="actions-row">
        <button type="button" class="danger" :disabled="pending" @click="removePerson(confirmPerson)">
          {{ confirmPerson.is_you ? 'Remove my account' : 'Remove person' }}
        </button>
        <button type="button" class="secondary" :disabled="pending" @click="closeConfirm">Cancel</button>
      </div>
    </div>

    <div v-if="people.length > 0" class="table-wrap">
      <table class="people">
        <thead>
          <tr>
            <th>Email</th>
            <th>Joined</th>
            <th>API keys in use</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="person in people" :key="person.id">
            <td>{{ person.email }}<template v-if="person.is_you"> (you)</template></td>
            <td>{{ formatWhen(person.created_at) }}</td>
            <td>{{ person.active_api_keys }}</td>
            <td v-if="people.length === 1">The last admin cannot be removed.</td>
            <td v-else class="actions">
              <button type="button" class="danger" :disabled="pending" @click="askRemove(person, $event)">
                Remove
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <form @submit.prevent="invitePerson(email)">
      <h2>Invite a person</h2>
      <label>
        Email
        <input v-model="email" type="email" name="invite-email" maxlength="320" autocomplete="off" required />
      </label>
      <p class="hint">
        This app sends no email. You get a link to give to the person yourself. It works once, for 7 days.
      </p>
      <button type="submit" :disabled="pending">Create invite link</button>
    </form>

    <div v-if="created" class="revealed" role="status">
      <h2>Invite link for {{ created.email }}</h2>
      <p class="warning">
        Copy it now, it is not shown again. Send it in a private way: whoever opens it first gets the account.
      </p>
      <code class="full-key">{{ created.link }}</code>
      <p class="hint">It works until {{ formatWhen(created.expires_at) }}.</p>
      <div class="actions-row">
        <button type="button" class="copy-link" @click="copyLink">{{ copied ? 'Copied' : 'Copy link' }}</button>
        <button type="button" class="secondary" @click="created = null">Done</button>
      </div>
    </div>

    <h2>Open invites</h2>
    <p v-if="!loading && !loadError && invites.length === 0">No open invites.</p>
    <div v-else-if="invites.length > 0" class="table-wrap">
      <table class="invites">
        <thead>
          <tr>
            <th>Email</th>
            <th>Invited by</th>
            <th>Works until</th>
            <th>Status</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="invite in invites" :key="invite.id">
            <td>{{ invite.email }}</td>
            <td>{{ invite.invited_by }}</td>
            <td>{{ formatWhen(invite.expires_at) }}</td>
            <td><StatusBadge :status="invite.status" /></td>
            <td class="actions">
              <button type="button" :disabled="pending" @click="invitePerson(invite.email)">New link</button>
              <button type="button" class="danger" :disabled="pending" @click="cancelInvite(invite)">
                Cancel invite
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>
