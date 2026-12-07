// The run view's notices (row R): a server reply or a refusal shown as a toast, and the local clock formats.
import { toast } from 'sonner'
import { apiUrl, errorText } from '@/api/client'
import type { TalkReply } from '@/types/api'

/** The server's reply text: a notice, or an error notice when it says it did not act (`ok` false). */
export function showReply(reply: TalkReply): void {
  if (reply.ok) toast(reply.text)
  else toast.error(reply.text)
}

/** A refused or failed request: its reason, as the server gave it. */
export function showError(error: unknown): void {
  toast.error(errorText(error))
}

/** The files of one report version, in the order the menu lists them. */
export const REPORT_FILES = ['report.html', 'report.pdf', 'report.tex'] as const

/** `/api/runs/<id>/reports/<version>/<file>` on the page's origin. */
export function reportFileUrl(runId: string, version: number, file: (typeof REPORT_FILES)[number]): string {
  return apiUrl(`/api/runs/${encodeURIComponent(runId)}/reports/${version}/${file}`)
}

const valid = (iso: string | null | undefined) => {
  if (!iso) return null
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? null : d
}

/** Local time of day, "14:52". */
export function clock(iso: string | null | undefined): string {
  const d = valid(iso)
  return d ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : ''
}

/** Local date and time, "7 Dec, 14:52". */
export function dateTime(iso: string | null | undefined): string {
  const d = valid(iso)
  return d ? d.toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : ''
}
