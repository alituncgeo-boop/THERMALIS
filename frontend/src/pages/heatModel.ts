/** HEAT çalışma alanı: API tipleri + saf yardımcılar (testli). Sayı/sonuç üretilmez; yalnız sunucu kaydı gösterilir. */

export interface HeatEntry {
  entry_id: string;
  checkpoint: string;
  run_id: string;
  state: string;
  production_mode: string | null;
  created_at: string;
  owner_decision: { decision: string; decided_by: string; decided_at: string; status?: string } | null;
  publication_status_at_registration: string | null;
  publications: PublicationRecord[];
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
  /** Veri güdümlü yetenekler (bildirimden türetilir; checkpoint adına göre sabit kodlama yok). */
  capabilities?: CheckpointCapabilities;
  current_entry: string | null;
  entries: HeatEntry[];
  publication: PublicationState;
  owner_limitations: OwnerLimitations | null;
}

export interface HeatOverview {
  city_id: string;
  registry_version: number;
  checkpoints: HeatCheckpoint[];
  active_job: HeatJob | null;
  publication: { model: string; data_authority: "available" | "unavailable" };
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
}

export interface StaleReport {
  offline: boolean;
  checkpoints: Record<string, StaleEval | StaleEval[] | undefined>;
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
  validation_status: string | null;
  qa_status: string | null;
  scientific_acceptance_status?: string | null;
  publication_eligibility_status?: string | null;
  locales: string[] | null;
}

export interface CheckpointCapabilities {
  runs: boolean;
  presentation: boolean;
  jobs: boolean;
  stale_evaluation: boolean;
}

export interface HeatPresentation {
  state: "none" | "present" | "missing" | "no_accepted_result" | "not_supported";
  checkpoint?: string;
  entry_id?: string;
  run_id?: string;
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
  if (cp.status !== "implemented") return "unimplemented";
  const cur = cp.entries.find((e) => e.entry_id === cp.current_entry);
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

/**
 * Yalnız GÜNCEL kabul girdisinin STALE ürünleri (D-13: eski/aday girdilerin gerekçeleri karıştırılmaz).
 * Değerlendiricisi olmayan checkpoint ``evaluable: false`` döner (bayat değil, değerlendirilemez).
 */
export function currentStale(
  cp: HeatCheckpoint,
  report: StaleReport | null | undefined,
): { evaluable: boolean; products: { product: string; codes: string[] }[] } {
  if (cp.capabilities && !cp.capabilities.stale_evaluation) return { evaluable: false, products: [] };
  const raw = report?.checkpoints[cp.checkpoint];
  const list = raw === undefined ? [] : Array.isArray(raw) ? raw : [raw];
  const ev = cp.current_entry ? list.find((x) => x.entry_id === cp.current_entry) : undefined;
  return { evaluable: true, products: staleProducts(ev) };
}

/** LAB açılış kartı özeti: güncel kabulü olan checkpoint sayısı / toplam (D-07; kayıttan türetilir). */
export function labSummary(o: HeatOverview | null | undefined): { accepted: number; total: number } | null {
  if (!o) return null;
  const accepted = o.checkpoints.filter((c) => {
    const s = checkpointState(c);
    return s === "accepted" || s === "accepted_with_limitations";
  }).length;
  return { accepted, total: o.checkpoints.length };
}

/** Sunum yalnız EKRANDA gösterilen kabul girdisine aitse gösterilir (Codex PR #35): checkpoint + girdi + çalıştırma eşleşmeli. */
export function presentationMatches(p: HeatPresentation | null, cp: Pick<HeatCheckpoint, "checkpoint" | "current_entry"> | undefined): boolean {
  return !!p && !!cp && p.state === "present" && p.checkpoint === cp.checkpoint && !!p.run_id
    && !!cp.current_entry && p.entry_id === cp.current_entry;
}

/** Sunum yanıtı ekrandaki girdiden farklı bir girdiye bağlıysa genel bakış yeniden okunmalıdır (yarış/eski genel bakış). */
export function presentationOutOfDate(p: HeatPresentation | null, cp: Pick<HeatCheckpoint, "checkpoint" | "current_entry"> | undefined): boolean {
  return !!p && !!cp && p.state === "present" && p.checkpoint === cp.checkpoint && p.entry_id !== (cp.current_entry ?? undefined);
}

/** PKG-05: galeri sayfalama + metin süzgeci (önizlemeler yalnız gösterilen sayfa için istenir). */
export const GALLERY_PAGE = 12;

export function galleryView(maps: HeatMapItem[], query: string, limit: number): { items: HeatMapItem[]; total: number; matched: number; remaining: number } {
  const q = query.trim().toLocaleLowerCase("en-US");
  const hits = q ? maps.filter((m) => `${m.map_id} ${m.item ?? ""}`.toLocaleLowerCase("en-US").includes(q)) : maps;
  const n = Math.max(0, Math.floor(limit));
  return { items: hits.slice(0, n), total: maps.length, matched: hits.length, remaining: Math.max(0, hits.length - n) };
}

export function progressFraction(job: HeatJob | null): number | null {
  const p = job?.progress;
  if (!p || p.done == null || !p.total) return null;
  return Math.max(0, Math.min(1, p.done / p.total));
}

/** Yayın kaydı (kabul kaydı ``publications[]``; depolama hedefi API'de yoktur). */
export interface PublicationRecord {
  dataset_id: string | null;
  version: string | null;
  release_id: string | null;
  published_at: string | null;
}

/** Okuma anında türetilen yayın durumu (kabul kaydı + DATA sürüm defteri); sunucu hesaplar, arayüz yalnız gösterir. */
export interface PublicationState {
  state: string;
  records: PublicationRecord[];
  release: {
    dataset_id: string; version: string; release_id: string; status: string; committed_at: string | null;
    access_class: string | null; authorized_input: boolean; restriction_gates: number;
  } | null;
  mismatches: string[];
  authority: "data_ledger" | "unavailable";
  publication_status_at_registration: string | null;
}

export interface OwnerLimitations {
  limitations: string[];
  verification: string;
}

export const PUBLICATION_STATES = [
  "published_current", "published_superseded", "published_stale", "revoked", "not_published", "unverified",
  "no_accepted_result",
] as const;

export const PUBLICATION_MISMATCHES = [
  "data_authority_unavailable", "release_unverifiable", "record_without_release", "release_bound_to_other_entry",
  "record_release_identity_mismatch", "release_without_registry_record", "release_problem_unscoped",
] as const;

export const LIMITATION_VERIFICATIONS = ["verified", "sha_mismatch", "record_missing", "unresolvable_ref", "no_decision"] as const;

/** Yayın rozeti tonu: yalnız doğrulanmış güncel yayın "ok"; çelişki/doğrulanamama "warn"; diğerleri nötr. */
export function publicationTone(p: PublicationState | undefined | null): "ok" | "warn" | "muted" {
  if (!p) return "warn";
  if (p.state === "published_current") return "ok";
  if (p.state === "unverified" || p.state === "revoked" || p.state === "published_stale") return "warn";
  return "muted";
}