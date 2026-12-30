export type ApiErrorBody = {
  error: {
    code: string
    message: string
    hint: string
    details: unknown
    request_id: string
  }
}

export type Page<T> = { items: T[]; next_cursor: string | null }

export type Connector = {
  slug: string
  name: string
  description: string
  icon: string
  form_schema: Record<string, unknown>
  resources: string[]
  oauth: boolean
}

export type LastTestProblem = {
  field: string
  message: string
  hint: string
}

export type LastTestWarning = {
  field: string
  message: string
  hint: string
}

export type LastTest = {
  ok: boolean
  problems?: LastTestProblem[]
  email?: string
  address?: string
  messages_total?: number
  warnings?: LastTestWarning[]
}

export type Integration = {
  id: string
  connector_slug: string
  name: string
  status: string
  settings: Record<string, unknown>
  created_at: string
  updated_at: string
  last_sync_at: string | null
  last_error: string | null
  last_error_hint: string | null
  last_test: LastTest | null
  test?: LastTest | null
}

export type FilterableField = {
  path: string
  type: string
}

export type ResourceSummary = {
  name: string
  record_count: number
  searchable: boolean
  fields: string[]
  filterable_fields: FilterableField[]
}

export type StoredRecord = {
  id: string
  integration_id: string
  resource_type: string
  external_id: string
  schema_version: number
  provider_updated_at: string | null
  created_at: string
  updated_at: string
  deleted_at: string | null
  data: Record<string, unknown> | null
}

/** The part of an integration's OpenAPI document that the API tab shows. */
export type IntegrationDocument = {
  paths: Record<
    string,
    Record<string, { summary: string; 'x-codeSamples'?: { label: string; source: string }[] }>
  >
}

export type FirstRunStep = {
  name: 'public_url' | 'integration' | 'api_key' | 'first_call'
  done: boolean
}

export type FirstRun = {
  steps: FirstRunStep[]
  done: boolean
  dismissed: boolean
  public_url: string
  integration: { id: string; connector_slug: string } | null
}

export type AlertSettings = {
  enabled: boolean
  webhook_host: string | null
  last_sent_at: string | null
  last_error: string | null
  last_error_at: string | null
}

export type AlertTest = {
  ok: boolean
  message: string
  hint: string | null
}

export type Webhook = {
  id: string
  integration_id: string
  host: string
  resource_types: string[]
  events: string[]
  enabled: boolean
  disabled_reason: string | null
  waiting: number
  retry_at: string | null
  created_at: string
}

export type CreatedWebhook = Webhook & { secret: string }

export type WebhookDelivery = {
  id: string
  type: string
  resource_type: string
  external_id: string
  time: string
  status: 'queued' | 'failed' | 'delivered'
  attempts: number
  last_attempt_at: string | null
  last_error: string | null
}

export type SyncRun = {
  id: string
  job_type: string
  resource: string | null
  mode: string
  status: string
  attempt: number
  started_at: string | null
  ended_at: string | null
  records_added: number
  records_updated: number
  records_deleted: number
  error: string | null
  hint?: string | null
  created_at: string
  progress_done?: number | null
  progress_total?: number | null
}

export type StatusChange = {
  id: string
  old_status: string | null
  new_status: string
  reason: string
  fix_hint: string | null
  changed_at: string
}

export type ApiCall = {
  id: string
  time: string
  key_id: string | null
  integration_id: string | null
  method: string
  path: string
  status: number
  duration_ms: number
  request_id: string
}

export type SessionState = {
  signed_in: boolean
  setup_required: boolean
  email?: string
  csrf_token?: string
}

export type ApiKeyScopes = {
  integrations: 'all' | string | string[]
  permissions: string[]
}

export type ApiKey = {
  id: string
  name: string
  prefix: string
  scopes: ApiKeyScopes
  created_at: string
  last_used_at: string | null
  expires_at: string | null
  status: string
}

export type CreatedApiKey = ApiKey & { key: string }

export type Person = {
  id: string
  email: string
  created_at: string
  is_you: boolean
  active_api_keys: number
}

export type Invite = {
  id: string
  email: string
  invited_by: string
  created_at: string
  expires_at: string
  status: 'pending' | 'expired'
}

export type CreatedInvite = Invite & { link: string }
