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

export type LastTest = {
  ok: boolean
  problems?: LastTestProblem[]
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
