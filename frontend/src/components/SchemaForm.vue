<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { renderHelp } from '../form/help'
import {
  initialValues,
  parseSchema,
  secretState,
  settingsPayload,
  validateField,
  validateForm,
  type FormField,
} from '../form/schema'

const props = withDefaults(
  defineProps<{
    schema: Record<string, unknown>
    modelValue?: Record<string, unknown>
    errors?: Record<string, string>
    oauth?: boolean
    redirectUrl?: string | null
    reconnect?: boolean
    pending?: boolean
    allowDraft?: boolean
  }>(),
  {
    modelValue: () => ({}),
    errors: () => ({}),
    oauth: false,
    redirectUrl: null,
    reconnect: false,
    pending: false,
    allowDraft: true,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: Record<string, unknown>]
  save: [payload: { draft: boolean; settings: Record<string, unknown> }]
  connect: [payload: { settings: Record<string, unknown> }]
  dirty: [value: boolean]
}>()

const parsed = computed(() => parseSchema(props.schema))
const values = reactive<Record<string, unknown>>({})
const localErrors = reactive<Record<string, string>>({})
const replacing = reactive<Record<string, boolean>>({})
const fileNames = reactive<Record<string, string>>({})
const currentStep = ref('')
const copied = ref(false)
const baseline = ref('')

const secrets = computed(() => secretState(parsed.value.fields, props.modelValue))

const steps = computed(() => {
  if (parsed.value.steps.length > 0) return parsed.value.steps
  return [{ id: 'main', title: 'Settings' }]
})

const visibleFields = computed(() => {
  const stepId = currentStep.value
  return parsed.value.fields.filter((field) => {
    if (parsed.value.steps.length === 0) return true
    return (field.step ?? parsed.value.steps[0]?.id) === stepId
  })
})

const shownRedirect = computed(() => props.redirectUrl || parsed.value.redirectUrl)

const keptSecrets = computed(() => {
  const kept: Record<string, boolean> = {}
  for (const field of parsed.value.fields) {
    kept[field.name] = Boolean(secrets.value[field.name]?.set) && !replacing[field.name]
  }
  return kept
})

function snapshot(): string {
  return JSON.stringify({
    values: { ...values },
    replacing: { ...replacing },
    fileNames: { ...fileNames },
  })
}

function markBaseline(): void {
  baseline.value = snapshot()
  emit('dirty', false)
}

function syncFromProps(): void {
  const next = initialValues(parsed.value.fields, props.modelValue)
  for (const key of Object.keys(values)) delete values[key]
  Object.assign(values, next)
  for (const key of Object.keys(replacing)) delete replacing[key]
  for (const key of Object.keys(fileNames)) delete fileNames[key]
  for (const key of Object.keys(localErrors)) delete localErrors[key]
  if (!currentStep.value || !steps.value.some((step) => step.id === currentStep.value)) {
    currentStep.value = steps.value[0]?.id ?? 'main'
  }
  markBaseline()
}

watch(
  () => props.schema,
  () => {
    syncFromProps()
  },
  { immediate: true, deep: true },
)

watch(
  () => props.modelValue,
  () => {
    syncFromProps()
  },
)

watch(
  () => props.errors,
  (errors) => {
    const first = parsed.value.fields.find((field) => errors[field.name])
    if (first?.step) currentStep.value = first.step
  },
  { immediate: true, deep: true },
)

watch(
  values,
  () => {
    emit('update:modelValue', { ...values })
    emit('dirty', snapshot() !== baseline.value)
  },
  { deep: true },
)

function fieldError(name: string): string {
  return localErrors[name] || props.errors[name] || ''
}

function describedBy(field: FormField): string {
  const ids = [`help-${field.name}`]
  if (fieldError(field.name)) ids.push(`error-${field.name}`)
  return ids.join(' ')
}

function setValue(field: FormField, value: unknown): void {
  values[field.name] = value
  const message = validateField(field, value, {
    draft: true,
    secretKept: keptSecrets.value[field.name] ?? false,
  })
  if (message) localErrors[field.name] = message
  else delete localErrors[field.name]
}

function onText(field: FormField, event: Event): void {
  setValue(field, (event.target as HTMLInputElement).value)
}

function onNumber(field: FormField, event: Event): void {
  const raw = (event.target as HTMLInputElement).value
  setValue(field, raw === '' ? null : Number(raw))
}

function onBoolean(field: FormField, event: Event): void {
  setValue(field, (event.target as HTMLInputElement).checked)
}

function onMulti(field: FormField, option: string, event: Event): void {
  const checked = (event.target as HTMLInputElement).checked
  const current = Array.isArray(values[field.name]) ? [...(values[field.name] as string[])] : []
  const next = checked ? [...new Set([...current, option])] : current.filter((item) => item !== option)
  setValue(field, next)
}

async function onFile(field: FormField, event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) {
    fileNames[field.name] = ''
    setValue(field, field.defaultValue ?? null)
    return
  }
  try {
    const text = await file.text()
    JSON.parse(text)
    fileNames[field.name] = file.name
    setValue(field, text)
  } catch {
    fileNames[field.name] = ''
    input.value = ''
    localErrors[field.name] = 'The file must contain JSON.'
  }
}

function startReplace(name: string): void {
  replacing[name] = true
  values[name] = ''
}

function cancelReplace(name: string): void {
  replacing[name] = false
  values[name] = props.modelValue[name]
  delete localErrors[name]
}

function openFirstError(errors: Record<string, string>): void {
  const first = parsed.value.fields.find((field) => errors[field.name])
  if (first?.step) currentStep.value = first.step
}

function collectErrors(draft: boolean): Record<string, string> {
  const next = validateForm(parsed.value.fields, values, {
    draft,
    keptSecrets: keptSecrets.value,
  })
  for (const key of Object.keys(localErrors)) delete localErrors[key]
  Object.assign(localErrors, next)
  return next
}

function payload(): Record<string, unknown> {
  return settingsPayload(parsed.value.fields, values, keptSecrets.value)
}

function submit(draft: boolean): void {
  const errors = collectErrors(draft)
  if (Object.keys(errors).length > 0) {
    openFirstError(errors)
    return
  }
  emit('save', { draft, settings: payload() })
}

function onSubmit(): void {
  submit(false)
}

function onConnect(): void {
  const errors = collectErrors(false)
  if (Object.keys(errors).length > 0) {
    openFirstError(errors)
    return
  }
  emit('connect', { settings: payload() })
}

async function copyRedirect(): Promise<void> {
  if (!shownRedirect.value) return
  try {
    await navigator.clipboard.writeText(shownRedirect.value)
    copied.value = true
  } catch {
    copied.value = false
  }
}

function savedFileLabel(field: FormField): string {
  if (fileNames[field.name]) return fileNames[field.name]
  const value = values[field.name]
  if (field.type === 'json-file' && typeof value === 'string' && value !== '') return 'Saved file'
  return ''
}

function inputValue(field: FormField): string {
  const value = values[field.name]
  if (value === null || value === undefined) return ''
  if (typeof value === 'number') return String(value)
  if (typeof value === 'string') return value
  return ''
}

function checkedOptions(field: FormField): string[] {
  return Array.isArray(values[field.name]) ? (values[field.name] as string[]) : []
}

defineExpose({ markClean: markBaseline })
</script>

<template>
  <form class="schema-form" @submit.prevent="onSubmit">
    <div v-if="parsed.steps.length > 1" class="tabs" role="tablist" aria-label="Form steps">
      <button
        v-for="step in steps"
        :id="`step-${step.id}`"
        :key="step.id"
        type="button"
        role="tab"
        :aria-selected="currentStep === step.id"
        @click="currentStep = step.id"
      >
        {{ step.title }}
      </button>
    </div>

    <div
      v-for="field in visibleFields"
      :key="field.name"
      class="schema-field"
    >
      <template v-if="field.secret && keptSecrets[field.name]">
        <p class="schema-label" :id="`label-${field.name}`">{{ field.label }}</p>
        <p class="secret-set">
          Set<span v-if="secrets[field.name]?.last4"> (ends with {{ secrets[field.name]?.last4 }})</span>
        </p>
        <button type="button" class="secondary" @click="startReplace(field.name)">Replace</button>
      </template>

      <template v-else-if="field.type === 'boolean'">
        <label class="inline" :for="`field-${field.name}`">
          <input
            :id="`field-${field.name}`"
            type="checkbox"
            :checked="Boolean(values[field.name])"
            :aria-invalid="fieldError(field.name) ? 'true' : 'false'"
            :aria-describedby="describedBy(field)"
            @change="onBoolean(field, $event)"
          />
          {{ field.label }}
        </label>
      </template>

      <template v-else-if="field.type === 'multi-select'">
        <fieldset
          :id="`field-${field.name}`"
          :aria-invalid="fieldError(field.name) ? 'true' : 'false'"
          :aria-describedby="describedBy(field)"
        >
          <legend>{{ field.label }}</legend>
          <label v-for="option in field.options" :key="option" class="inline">
            <input
              type="checkbox"
              :checked="checkedOptions(field).includes(option)"
              @change="onMulti(field, option, $event)"
            />
            {{ option }}
          </label>
        </fieldset>
      </template>

      <template v-else>
        <label :for="`field-${field.name}`">
          {{ field.label }}
          <textarea
            v-if="field.type === 'textarea'"
            :id="`field-${field.name}`"
            :value="inputValue(field)"
            :aria-invalid="fieldError(field.name) ? 'true' : 'false'"
            :aria-describedby="describedBy(field)"
            @input="onText(field, $event)"
          />
          <select
            v-else-if="field.type === 'select'"
            :id="`field-${field.name}`"
            :value="inputValue(field)"
            :aria-invalid="fieldError(field.name) ? 'true' : 'false'"
            :aria-describedby="describedBy(field)"
            @change="onText(field, $event)"
          >
            <option value="">Choose…</option>
            <option v-for="option in field.options" :key="option" :value="option">{{ option }}</option>
          </select>
          <input
            v-else-if="field.type === 'json-file'"
            :id="`field-${field.name}`"
            type="file"
            accept="application/json,.json"
            :aria-invalid="fieldError(field.name) ? 'true' : 'false'"
            :aria-describedby="describedBy(field)"
            @change="onFile(field, $event)"
          />
          <input
            v-else
            :id="`field-${field.name}`"
            :type="
              field.type === 'secret'
                ? 'password'
                : field.type === 'number'
                  ? 'number'
                  : field.type === 'date'
                    ? 'date'
                    : 'text'
            "
            :value="inputValue(field)"
            :min="field.type === 'number' && field.min !== null ? field.min : undefined"
            :max="field.type === 'number' && field.max !== null ? field.max : undefined"
            :autocomplete="field.type === 'secret' ? 'new-password' : undefined"
            :aria-invalid="fieldError(field.name) ? 'true' : 'false'"
            :aria-describedby="describedBy(field)"
            @input="field.type === 'number' ? onNumber(field, $event) : onText(field, $event)"
          />
        </label>
        <p v-if="savedFileLabel(field)" :id="`file-name-${field.name}`">
          {{ savedFileLabel(field) }}
        </p>
        <button
          v-if="field.secret && replacing[field.name] && secrets[field.name]?.set"
          type="button"
          class="secondary"
          @click="cancelReplace(field.name)"
        >
          Keep current
        </button>
      </template>

      <div
        v-if="field.help"
        :id="`help-${field.name}`"
        class="hint help-text"
        v-html="renderHelp(field.help)"
      />
      <p v-if="fieldError(field.name)" :id="`error-${field.name}`" class="error">
        {{ fieldError(field.name) }}
      </p>
    </div>

    <div v-if="oauth && shownRedirect" class="redirect-row">
      <p>
        Redirect address
        <code class="full-key">{{ shownRedirect }}</code>
      </p>
      <button type="button" class="secondary" @click="copyRedirect">{{ copied ? 'Copied' : 'Copy' }}</button>
    </div>

    <div class="actions-row">
      <button v-if="allowDraft" type="button" class="secondary" :disabled="pending" @click="submit(true)">
        Save draft
      </button>
      <button type="submit" :disabled="pending">Save and test</button>
      <button v-if="oauth" type="button" :disabled="pending" @click="onConnect">
        {{ reconnect ? 'Reconnect' : 'Connect' }}
      </button>
    </div>
  </form>
</template>
