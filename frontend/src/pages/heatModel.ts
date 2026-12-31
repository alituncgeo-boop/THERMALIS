import type { AtlasListing } from "./atlasModel";

/** HEAT çalışma alanı: API tipleri + saf yardımcılar (testli). Sayı/sonuç üretilmez; yalnız sunucu kaydı gösterilir. */

export interface HeatEntry {
  entry_id: string;
  checkpoint: string;
  run_id: string;
  state: string;
  production_mode: string | null;
  created_at: string;
  owner_decision: { decision: string; decided_by: string; decided_at: string; status?: string } | null;
  publication_status: string;
  stale_flags: unknown[];
  origin: { kind: string; presentation_id?: string } | null;
}

export interface HeatCheckpoint {
  checkpoint: string;
  status: "implemented" | "unimplemented";
  title: string;
  line: string | null;
  prerequisites: string[];
  execution_modes: string[];
  current_entry: string | null;
  entries: HeatEntry[];
}

export interface HeatOverview {
  city_id: string;
  registry_version: number;
  checkpoints: HeatCheckpoint[];
  active_job: HeatJob | null;
  publication: string;
}

export interface StaleReason {
  product: string;
  code: string;
  detail: unknown;
}

export interface StaleProduct {
  stale: boolean;
  reasons: StaleReason[];
  unverifiable: string[];
}

export interface StaleEval {
  entry_id: string;
  state?: string;
  stale: boolean | null;
  products: Record<string, StaleProduct>;
  error?: string;
  technical_revalidation?: { record_sha256: string; scope: string };
}

export interface StaleReport {
  offline: boolean;
  checkpoints: { CP00?: StaleEval; CP01?: StaleEval[] };
}

export interface HeatPlan {
  status: "ready" | "blocked";
  error?: string;
  detail?: unknown;
  execution_mode?: string;
  up_to_date?: boolean;
  reuse_runs?: string[];
  resume_run_id?: string | null;
  resume_stage?: "scientific" | "presentation";
  prerequisites?: { cp00_entry: string; cp00_run_id: string; cp00_stale_products: Record<string, StaleReason[]> };
}

export interface HeatJob {
  job_id: string;
  checkpoint: string;
  kind: string;
  state: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  progress: { stage?: string; done?: number | null; total?: number | null; current?: string } | null;
  error: { code: string } | null;
}

export interface HeatMapItem {
  map_id: string;
  item: string;
  validation_status: string;
  qa_status: string | null;
  locales: string[];
}

export interface HeatPresentation {
  state: "none" | "present";
  presentation_id?: string;
  maps?: HeatMapItem[];
  record?: { normalization?: { status: string; approved_range_degC: number[] }; compositions?: { principal_compositions: number } };
}

export const STALE_CODES = [
  "method_implementation_changed", "owner_decision_changed", "source_version_changed", "source_content_changed",
  "scene_added", "scene_removed", "member_content_changed", "parameters_changed", "spatial_grid_contract_changed",
  "presentation_config_changed", "upstream_changed", "upstream_stale",
] as const;

export const ENTRY_STATES = [
  "historical", "candidate", "technically_validated", "owner_accepted", "accepted_with_limitations", "rejected",
  "superseded", "stale",
] as const;

export const JOB_STATES = ["queued", "running", "completed", "failed", "cancelled", "up_to_date", "interrupted"] as const;

/** Bilinen kod → çeviri anahtarı; bilinmeyen kod güvenli bir genel anahtara düşer (uydurma metin yok). */
export function codeKey(prefix: string, code: string | null | undefined, known: readonly string[]): string {
  return `${prefix}.${code && known.includes(code) ? code : "unknown"}`;
}

/** Bir checkpoint'in ekranda gösterilen durumu: uygulanmamış / kabul / sınırlılıklarla kabul / aday / sonuç yok.
 * Sınırlılıklarla kabul özet tabloda da ayrı gösterilir (sınırlılık sessizce düz kabule dönüşmez). */
export function checkpointState(
  cp: HeatCheckpoint,
): "unimplemented" | "accepted" | "accepted_with_limitations" | "candidate" | "no_result" {
  const cur = cp.entries.find((e) => e.entry_id === cp.current_entry);
  if (cp.status !== "implemented") {
    // Uygulama içi çalıştırıcısı olmayan (CLI ile üretilmiş) checkpoint: yalnız kayıttaki güncel kabul gösterilir.
    if (cur?.state === "owner_accepted") return "accepted";
    if (cur?.state === "accepted_with_limitations") return "accepted_with_limitations";
    return "unimplemented";
  }
  if (cur?.state === "owner_accepted") return "accepted";
  if (cur?.state === "accepted_with_limitations") return "accepted_with_limitations";
  if (cp.entries.some((e) => e.state === "candidate" || e.state === "technically_validated")) return "candidate";
  return "no_result";
}

/** STALE ürünleri (yalnız gerekçesi olanlar), ürün adına göre sıralı. */
export function staleProducts(ev: StaleEval | undefined): { product: string; codes: string[] }[] {
  if (!ev) return [];
  return Object.entries(ev.products)
    .filter(([, p]) => p.reasons.length > 0)
    .map(([product, p]) => ({ product, codes: [...new Set(p.reasons.map((r) => r.code))].sort() }))
    .sort((a, b) => a.product.localeCompare(b.product));
}

/** Keep current acceptance separate from evaluated non-current runs.
 * A separately published atlas is not this registry entry; missing evaluation is unknown.
 */
export function checkpointStale(cp: HeatCheckpoint, report: StaleReport | null) {
  const evaluations: StaleEval[] = cp.checkpoint === "CP00"
    ? report?.checkpoints.CP00 ? [report.checkpoints.CP00] : []
    : cp.checkpoint === "CP01" ? report?.checkpoints.CP01 ?? [] : [];
  return {
    current: evaluations.find((e) => e.entry_id === cp.current_entry),
    other: evaluations.filter((e) => e.entry_id !== cp.current_entry),
    supported: cp.checkpoint === "CP00" || cp.checkpoint === "CP01",
  };
}

/** The explicitly verified rev4 annual atlas is not the old 80-sheet presentation.
 * Only the legacy presentation configuration reason moves to history; upstream and other reasons remain active.
 */
export function splitLegacyPresentation(cp: HeatCheckpoint, ev: StaleEval | undefined, atlas: AtlasListing | null | undefined) {
  const active = staleProducts(ev);
  const archived: { product: string; codes: string[] }[] = [];
  const pending: { product: string; codes: string[] }[] = [];
  const old = cp.entries.find(e => e.entry_id === cp.current_entry);
  const exactLegacy = cp.checkpoint === "CP01" && ev?.entry_id === "CP01:cp01-20261208T131212Z-b94a6d"
    && old?.origin?.presentation_id === "pres-bd504ca490187bcb"
    && ev.products["CP01.maps"]?.unverifiable.length === 0;
  const verified = exactLegacy && atlas?.checkpoint === "CP01" && atlas.items.length === 14
    && atlas.release?.dataset_id === "THERMALIS_DERIVED/HEAT_CP01_04/ISTANBUL"
    && atlas.release?.release_id === "581ca10848f3dcaf06e98e8829dcfbb47e4c805604581dde5ff954bea738b145"
    && atlas.release?.version === "4.0.0" && atlas.release?.status === "authorized_current"
    && atlas.release?.acceptance === "accepted_with_limitations";
  // undefined: independent Atlas listing pending. null: failed/unavailable; real reason remains active.
  // Only the exact legacy presentation configuration reason can be held pending; every other warning remains visible.
  if (!verified && !(exactLegacy && atlas === undefined)) return { active, archived, pending };
  const m = active.find(x => x.product === "CP01.maps");
  if (m?.codes.includes("presentation_config_changed")) {
    (verified ? archived : pending).push({ product: m.product, codes: ["presentation_config_changed"] });
    m.codes = m.codes.filter(c => c !== "presentation_config_changed");
  }
  return { active: active.filter(x => x.codes.length), archived, pending };
}

/** Only immutable current accepted CP00/CP01 identities govern the last verified active status.
 * A new non-current candidate must not invalidate this cache; it still triggers an archival recheck.
 */
export function heatStatusScope(overview: HeatOverview): string {
  return JSON.stringify(overview.checkpoints.filter(c => c.checkpoint === "CP00" || c.checkpoint === "CP01")
    .map(c => [c.checkpoint, c.current_entry, c.entries.filter(e => e.entry_id === c.current_entry)
      .map(e => [e.entry_id, e.state, e.origin?.presentation_id ?? null, e.owner_decision ?? null])]));
}
export function heatStatusAuditScope(overview: HeatOverview): string {
  return JSON.stringify(overview.checkpoints.filter(c => c.checkpoint === "CP00" || c.checkpoint === "CP01")
    .map(c => [c.checkpoint, c.current_entry, c.entries.map(e => [e.entry_id, e.state, e.origin?.presentation_id ?? null])]));
}

/** Delayed preliminary responses must not overwrite a verified online result for the same identity. */
export function mergePreliminaryStatus(previous: StaleReport | null, incoming: StaleReport, sameScope: boolean): StaleReport {
  return sameScope && previous && !previous.offline ? previous : incoming;
}

/** Offline results are incomplete diagnostics, not confirmed active warning counts. */
export function pendingStatusCell(onlineChecking: boolean): "-" | null {
  return onlineChecking ? "-" : null;
}
/** During background/first-load checks no temporary global label is shown.
 * A previous timestamp is shown separately; neither a pending check nor absence is a verified success.
 */
export function statusHeaderLabel(report: StaleReport | null, onlineChecking: boolean, onlineFailed: boolean): string | null {
  if (onlineChecking) return null;
  if (onlineFailed) return verifiedStatus(report) ? "heat.stale_last_verified" : "heat.stale_offline";
  return verifiedStatus(report) ? "heat.stale_online" : "heat.stale_offline";
}


export function verifiedStatus(report: StaleReport | null): StaleReport | null {
  return report && !report.offline ? report : null;
}

export const VERIFIED_STATUS_RECHECK_GRACE_MS = 60_000;
export interface VerifiedStatusSnapshot { city: string; scope: string; checkedAt: number; report: StaleReport }
type StatusStorage = Pick<Storage, "getItem" | "setItem">;
const snapshotKey = (city: string) => `thermalis:heat:verified-status:v1:${city}`;

export function readVerifiedStatusSnapshot(storage: StatusStorage, city: string, scope: string, now = Date.now()): VerifiedStatusSnapshot | null {
  try {
    const raw = storage.getItem(snapshotKey(city));
    if (!raw) return null;
    const v = JSON.parse(raw) as VerifiedStatusSnapshot;
    if (v.city !== city || v.scope !== scope || !Number.isFinite(v.checkedAt) || v.checkedAt <= 0 || v.checkedAt > now
      || v.report?.offline !== false || !v.report?.checkpoints || typeof v.report.checkpoints !== "object") return null;
    // The scope encodes the relevant immutable current entry identities; require the result to match them.
    const rows = JSON.parse(scope) as [string, string | null, unknown][];
    for (const [cp, current] of rows) {
      if (!current) continue;
      const results = cp === "CP00" ? [v.report.checkpoints.CP00] : v.report.checkpoints.CP01 ?? [];
      if (!results.some(r => r?.entry_id === current && typeof r.stale === "boolean" && r.products && typeof r.products === "object")) return null;
    }
    return v;
  } catch { return null; }
}

export function saveVerifiedStatusSnapshot(storage: StatusStorage, city: string, scope: string, report: StaleReport, checkedAt = Date.now()): VerifiedStatusSnapshot | null {
  if (report.offline !== false) return null;
  const snapshot = { city, scope, checkedAt, report };
  try { storage.setItem(snapshotKey(city), JSON.stringify(snapshot)); } catch { /* quota/privacy: live state works without persistence */ }
  return snapshot;
}

export function statusRecheckDelay(snapshot: VerifiedStatusSnapshot | null, manual: boolean, now = Date.now()): number {
  return manual || !snapshot ? 0 : Math.max(0, VERIFIED_STATUS_RECHECK_GRACE_MS - (now - snapshot.checkedAt));
}

export function progressFraction(job: HeatJob | null): number | null {
  const p = job?.progress;
  if (!p || p.done == null || !p.total) return null;
  return Math.max(0, Math.min(1, p.done / p.total));
}
