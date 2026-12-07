import { NOW } from "@/data/runs";

export const usd = (x: number) => (x === 0 ? "$0" : `$${x.toFixed(2)}`);

export const clock = (iso: string) =>
  new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "UTC" });

export function ago(iso: string, now = NOW): string {
  const s = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  if (s < 60) return `${s}s`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ${m % 60}m`;
  return `${Math.floor(h / 24)}d`;
}

export function span(fromIso: string, toIso?: string): string {
  return ago(fromIso, toIso ? new Date(toIso).getTime() : NOW);
}

export function day(iso: string, now = NOW): "Today" | "Yesterday" | "Earlier" {
  const d = new Date(iso);
  const n = new Date(now);
  const days = Math.floor((Date.UTC(n.getUTCFullYear(), n.getUTCMonth(), n.getUTCDate()) - Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate())) / 86_400_000);
  return days <= 0 ? "Today" : days === 1 ? "Yesterday" : "Earlier";
}

export const dateLabel = (iso: string) =>
  new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });

export const kTokens = (n: number) => `${Math.round(n / 1000)}k`;
