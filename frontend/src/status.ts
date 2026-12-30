export type StatusLook = {
  label: string
  color: string
}

const LOOKS: Record<string, StatusLook> = {
  draft: { label: 'Draft', color: 'var(--status-draft)' },
  connecting: { label: 'Connecting', color: 'var(--status-connecting)' },
  active: { label: 'Active', color: 'var(--status-active)' },
  paused: { label: 'Paused', color: 'var(--status-paused)' },
  error: { label: 'Error', color: 'var(--status-error)' },
  disconnected: { label: 'Disconnected', color: 'var(--status-disconnected)' },
  deleting: { label: 'Deleting', color: 'var(--status-deleting)' },
  queued: { label: 'Queued', color: 'var(--status-connecting)' },
  running: { label: 'Running', color: 'var(--status-connecting)' },
  succeeded: { label: 'Succeeded', color: 'var(--status-active)' },
  failed: { label: 'Failed', color: 'var(--status-error)' },
  pending: { label: 'Pending', color: 'var(--status-connecting)' },
  expired: { label: 'Expired', color: 'var(--status-paused)' },
  revoked: { label: 'Revoked', color: 'var(--status-error)' },
}

export const INTEGRATION_STATUSES = [
  'draft',
  'connecting',
  'active',
  'paused',
  'error',
  'disconnected',
  'deleting',
] as const

export function statusLook(status: string): StatusLook {
  return LOOKS[status] ?? { label: status, color: 'var(--status-draft)' }
}
