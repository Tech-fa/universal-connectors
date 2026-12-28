export const FIELD_TYPES = [
  'text',
  'secret',
  'textarea',
  'number',
  'boolean',
  'select',
  'multi-select',
  'date',
  'json-file',
] as const

export type FieldType = (typeof FIELD_TYPES)[number]

export type FormStep = { id: string; title: string }

export type SecretMask = { set: boolean; last4?: string }

export type FormField = {
  name: string
  label: string
  help: string
  type: FieldType
  required: boolean
  secret: boolean
  step: string | null
  defaultValue: unknown
  pattern: string | null
  min: number | null
  max: number | null
  options: string[]
}

export type ParsedSchema = {
  fields: FormField[]
  steps: FormStep[]
  redirectUrl: string | null
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
    return value as Record<string, unknown>
  }
  return null
}

function asString(value: unknown): string | null {
  return typeof value === 'string' ? value : null
}

function asNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function isFieldType(value: unknown): value is FieldType {
  return typeof value === 'string' && (FIELD_TYPES as readonly string[]).includes(value)
}

export function isSecretMask(value: unknown): value is SecretMask {
  const record = asRecord(value)
  return record !== null && typeof record.set === 'boolean'
}

export function parseSchema(schema: Record<string, unknown> | null | undefined): ParsedSchema {
  const root = schema ?? {}
  const properties = asRecord(root.properties) ?? {}
  const formHints = asRecord(root['x-ui']) ?? {}
  const rawSteps = Array.isArray(formHints.steps) ? formHints.steps : []
  const steps: FormStep[] = []
  for (const item of rawSteps) {
    const step = asRecord(item)
    const id = asString(step?.id)
    const title = asString(step?.title)
    if (id && title) steps.push({ id, title })
  }

  const fields: FormField[] = []
  for (const [name, raw] of Object.entries(properties)) {
    const fieldSchema = asRecord(raw) ?? {}
    const hints = asRecord(fieldSchema['x-ui']) ?? {}
    const type = isFieldType(hints.type) ? hints.type : 'text'
    const options = Array.isArray(hints.options)
      ? hints.options.filter((item): item is string => typeof item === 'string')
      : []
    const defaultValue =
      'default' in hints
        ? hints.default
        : 'default' in fieldSchema
          ? fieldSchema.default
          : type === 'boolean'
            ? false
            : type === 'multi-select'
              ? []
              : type === 'number'
                ? null
                : ''
    fields.push({
      name,
      label: asString(hints.label) || asString(fieldSchema.title) || name,
      help: asString(hints.help) || asString(fieldSchema.description) || '',
      type,
      required: hints.required === true,
      secret: hints.secret === true || type === 'secret',
      step: asString(hints.step),
      defaultValue,
      pattern: asString(hints.pattern),
      min: asNumber(hints.min),
      max: asNumber(hints.max),
      options,
    })
  }

  return {
    fields,
    steps,
    redirectUrl: asString(formHints.redirect_url),
  }
}

export function initialValues(
  fields: FormField[],
  saved: Record<string, unknown> | null | undefined,
): Record<string, unknown> {
  const values: Record<string, unknown> = {}
  for (const field of fields) {
    if (saved && field.name in saved) {
      values[field.name] = saved[field.name]
      continue
    }
    if (field.defaultValue !== undefined) {
      values[field.name] = Array.isArray(field.defaultValue)
        ? [...field.defaultValue]
        : field.defaultValue
      continue
    }
    values[field.name] = field.type === 'boolean' ? false : field.type === 'multi-select' ? [] : ''
  }
  return values
}

export function secretState(
  fields: FormField[],
  saved: Record<string, unknown> | null | undefined,
): Record<string, SecretMask> {
  const secrets: Record<string, SecretMask> = {}
  if (!saved) return secrets
  for (const field of fields) {
    if (!field.secret) continue
    const value = saved[field.name]
    if (isSecretMask(value)) secrets[field.name] = value
  }
  return secrets
}

function isEmpty(value: unknown): boolean {
  return value === null || value === undefined || value === '' || (Array.isArray(value) && value.length === 0)
}

export function validateField(
  field: FormField,
  value: unknown,
  options: { draft: boolean; secretKept: boolean },
): string | null {
  if (field.secret && options.secretKept) return null
  if (isEmpty(value)) {
    if (field.required && !options.draft) return 'This field is required.'
    return null
  }

  if (field.type === 'number') {
    const number = typeof value === 'number' ? value : Number(value)
    if (!Number.isFinite(number)) return 'Enter a number.'
    if (field.min !== null && number < field.min) return `Enter a number of at least ${field.min}.`
    if (field.max !== null && number > field.max) return `Enter a number of at most ${field.max}.`
    return null
  }

  if (field.type === 'boolean') return null

  if (field.type === 'select') {
    if (typeof value !== 'string' || (field.options.length > 0 && !field.options.includes(value))) {
      return 'Choose one of the listed options.'
    }
    return null
  }

  if (field.type === 'multi-select') {
    if (!Array.isArray(value) || value.some((item) => typeof item !== 'string' || !field.options.includes(item))) {
      return 'Choose only the listed options.'
    }
    return null
  }

  if (field.type === 'date') {
    if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return 'Enter a date.'
    return null
  }

  if (typeof value !== 'string') return 'Enter a valid value.'
  if (field.min !== null && value.length < field.min) return `Use at least ${field.min} characters.`
  if (field.max !== null && value.length > field.max) return `Use at most ${field.max} characters.`
  if (field.pattern) {
    try {
      if (!new RegExp(field.pattern).test(value)) return 'This value does not match the required pattern.'
    } catch {
      return 'This value does not match the required pattern.'
    }
  }
  return null
}

export function validateForm(
  fields: FormField[],
  values: Record<string, unknown>,
  options: { draft: boolean; keptSecrets: Record<string, boolean> },
): Record<string, string> {
  const errors: Record<string, string> = {}
  for (const field of fields) {
    const message = validateField(field, values[field.name], {
      draft: options.draft,
      secretKept: Boolean(options.keptSecrets[field.name]),
    })
    if (message) errors[field.name] = message
  }
  return errors
}

export function settingsPayload(
  fields: FormField[],
  values: Record<string, unknown>,
  keptSecrets: Record<string, boolean>,
): Record<string, unknown> {
  const settings: Record<string, unknown> = {}
  for (const field of fields) {
    if (field.secret && keptSecrets[field.name]) continue
    const value = values[field.name]
    if (field.type === 'number') {
      if (value === '' || value === null || value === undefined) {
        settings[field.name] = null
      } else {
        settings[field.name] = typeof value === 'number' ? value : Number(value)
      }
      continue
    }
    if (field.type === 'multi-select') {
      settings[field.name] = Array.isArray(value) ? value : []
      continue
    }
    if (field.type === 'boolean') {
      settings[field.name] = Boolean(value)
      continue
    }
    if (isSecretMask(value)) continue
    settings[field.name] = value === undefined ? null : value
  }
  return settings
}

export function fieldErrorsFromDetails(details: unknown): Record<string, string> {
  const errors: Record<string, string> = {}
  if (!Array.isArray(details)) return errors
  for (const item of details) {
    const record = asRecord(item)
    const field = asString(record?.field)
    const message = asString(record?.message)
    if (field && message) errors[field] = message
  }
  return errors
}
