import type { Language } from "./i18n";
import type { HeatJob, HeatOverview, HeatPlan, HeatPresentation, StaleReport } from "./pages/heatModel";

export interface Settings {
  language: Language;
  data_root: string;
  data_root_is_default: boolean;
  active_project_id: string | null;
  transfer_incoming_dir: string | null;
  transfer_watch_enabled: boolean;
  transfer_scan_interval_seconds: number;
  transfer_settle_seconds: number;
}

/* ---------- DATA kataloğu ---------- */
export interface Extent {
  minx: number;
  miny: number;
  maxx: number;
  maxy: number;
  crs: string | null;
}

export interface CatalogItem {
  id: string;
  dataset_id: string;
  version: string;
  package_id: string | null;
  package_version: string | null;
  package_fingerprint: string | null;
  layer_name: string;
  place: string | null;
  source_title: string | null;
  category: string | null;
  source_institution: string | null;
  format: string | null;
  format_key: string | null;
  asset_id: string | null;
  asset_path: string | null;
  geometry_type: string | null;
  feature_count: number | null;
  role: string;
  crs_name: string | null;
  spatial_extent: Extent | null;
  temporal: {
    state: string; currency_year: string | null; valid_from: string | null; valid_to: string | null;
    /** Anlamlı zaman girdileri (tür + değer + süreklilik + durum). Kayıt tarihi kaynak tarihi yerine konmaz. */
    entries?: TemporalEntry[];
  };
  quality_status: string;
  access_class: string;
  integrity: { status: string | null; checked_at: string | null; last_successful_at: string | null };
  metadata_completeness: { total: number; present: number; partial: number; missing: number; unknown: number; not_applicable: number };
  registered_at: string | null;
  summary: string | null;
  description: string | null;
  record_issue_count: number;
  version_count: number;
  /** Kayıtlı sürümün depolama yeri; bulut kayıtları yalnız commit işareti doğrulanmışsa görünür. */
  storage?: StorageLocation;
}

export interface StorageLocation {
  backend: "local" | "r2";
  provider: string | null;
  bucket: string | null;
  committed_at: string | null;
  total_bytes: number | null;
  synced_at: string | null;
  /** Geçiş döneminde yerel kaydın doğrulanmış bulut kopyası (katalog yerel kaydı kullanmaya devam eder). */
  cloud_copy?: { bucket: string | null; committed_at: string | null; same_fingerprint: boolean } | null;
  /** Sürüm başına yetkili kaynak ve (varsa) ikincil kopyanın deposu. */
  authoritative?: "local" | "r2";
  secondary_copy?: "local" | "r2" | null;
}

export interface TemporalEntry {
  kind: string;
  start_value: string | null;
  end_value: string | null;
  continuity: string;
  status: string;
  scope: string;
  basis?: string | null;
  note?: string | null;
}

export interface VerticalReference {
  status: string;
  reason?: string | null;
  datum_name?: string | null;
  epsg?: number | null;
  height_type?: string | null;
  unit?: string | null;
  surface_model?: string | null;
  accuracy_status?: string | null;
  evidence?: { source: string; detail?: string }[];
}

export interface DataAvailability {
  reference_geography?: string | null;
  missing_semantics?: string | null;
  zero_semantics?: string | null;
  coverage?: Record<string, number | string | null> | null;
  limitation?: string | null;
}

export interface MetadataRevision {
  revision_id: string;
  created_at: string | null;
  created_by: string | null;
  reason: string | null;
  paths: string[];
  applied: boolean;
}

export interface StorageStatus {
  active_backend: string;
  cloud: {
    provider: string;
    configured: boolean;
    bucket: string | null;
    intake_bucket: string | null;
    separate_intake_bucket: boolean;
    credentials: { uploader: boolean | null; publisher: boolean | null };
    intake_enabled: boolean;
    connection: string | null;
    last_scan_finished: string | null;
    last_error: string | null;
    interval_seconds: number;
  };
  catalog: {
    cloud_release_count: number;
    local_release_count: number;
    /** Katalogdan türetilmiş (commit işaretlerindeki nesne boyutlarının toplamı); sağlayıcı fatura ölçümü değildir. */
    committed_bytes: number | null;
    committed_bytes_source: string;
    last_sync_success_at: string | null;
    last_sync_result: string | null;
    last_sync_problems: string[];
  };
  cache: { max_bytes: number; usage_bytes: number | null; status?: string };
  staging: { usage_bytes: number; max_bytes: number };
  billing_note: string;
}

export interface Finding {
  seq: number;
  exception_id: string;
  id_unique: number;
  origin: string;
  kind: string;
  category: string;
  subject: string | null;
  feature_a: string | null;
  oid_a: number | null;
  feature_b: string | null;
  oid_b: number | null;
  area_m2: number | null;
  percent_of_feature: number | null;
  evidence: string | null;
  disposition: string | null;
  source_file: string | null;
}

type Row = Record<string, string | number | null>;

export interface DatasetMetadata {
  item: CatalogItem;
  identity: Row;
  version_history: Row[];
  source: Row & { profile: Row | null; layer_metadata: Row | null; copy_verification: unknown };
  assets: Row[];
  crs: Row | null;
  geometry: Row & { extent: Extent | null };
  fields: Row[];
  dictionary: Row[];
  domains: {
    name: string; description: string | null; values: { code: string; label: string }[];
    domain_kind?: string | null; min_value?: string | null; max_value?: string | null; origin?: string | null;
    semantic_status?: string | null; unexpected_codes?: string | null;
  }[];
  temporal_entries?: TemporalEntry[];
  scientific?: { vertical_reference: VerticalReference | null; data_availability: DataAvailability | null };
  metadata_revisions?: MetadataRevision[];
  copies?: { backend: string; role: string; same_fingerprint: boolean; note: string | null }[];
  quality: {
    status: string;
    status_source: string | null;
    upgrade_policy: string | null;
    steward_disposition: string | null;
    fitness_for_use: string | null;
    gates: Row[];
    findings: Finding[];
    version_summary: { records: number; unique_exception_ids: number; duplicated_exception_ids: string[]; by_origin: Record<string, number>; by_kind: Record<string, number> };
    layer_status: Row[];
  };
  access: Record<string, string | number | boolean | null>;
  related_datasets: { id: string; layer_name: string; role: string; published: boolean; feature_count: number; shares_asset: boolean }[];
  integrity: Row & { verifications: Record<string, string>; history: Row[] };
  record_issues: Row[];
  metadata_completeness: { item: string; state: string; detail: string }[];
  registration_checks: Row[];
}

export interface SemanticField {
  layer_dataset_id: string;
  version: string;
  field: string;
  data_type: string | null;
  source_type: string | null;
  alias: string | null;
  meaning: string | null;
  description: string | null;
  status: "SOURCE_DECLARED" | "INFERRED_UNVERIFIED" | "USER_VERIFIED" | "UNKNOWN";
  origin: string | null;
  source_ref: string | null;
  unit: string | null;
  unit_status: string | null;
  unit_origin: string | null;
  domain_name: string | null;
  null_meaning: string | null;
  null_meaning_status: string | null;
  null_count: number | null;
  verified_at: string | null;
  /** Doğrulayanın beyan ettiği ad; kimlik doğrulaması değildir. */
  verified_by: string | null;
  /** İsteğin geldiği yetkili yerel kanal (ui_session / component_token / in_process). */
  verification_auth: string | null;
  field_role: "structural" | "geometry_measure" | "attribute" | null;
  proposal_compatibility: string | null;
}

export interface VerificationLogIntegrity {
  status: "ok" | "broken" | "empty";
  entries: number;
  valid: number;
  broken_at_line: number | null;
  reason: string | null;
}

export interface MetadataConflict {
  kind: string;
  subject: string | null;
  item: string | null;
  authoritative_value: string | null;
  authoritative_source: string | null;
  other_value: string | null;
  other_source: string | null;
  issue: string;
}

export interface SemanticDictionary {
  fields: SemanticField[];
  content_id: string | null;
  verification_log: VerificationLogIntegrity | null;
  conflicts: MetadataConflict[];
}

/* ---------- koleksiyon öncelikli bilimsel katalog ---------- */
export interface LocalizedText { tr: string | null; en: string | null; source?: string | null }

export interface CatalogTheme { id: string; order: number | null; title: LocalizedText | null; summary: LocalizedText | null }

export type ComponentKind = "vector" | "raster" | "raster_collection" | "table" | "time_series" | "file_collection" | "other";

export interface Resolution { value: number; unit: "m" | "arcsec" | "crs_unit" }

export interface CollectionComponent {
  id: string;
  name: string;
  title: LocalizedText;
  source_title: string | null;
  kind: ComponentKind;
  role: string | null;
  format: string | null;
  published: boolean;
  geometry_type: string | null;
  feature_count: number | null;
  item_count: number | null;
  resolution: Resolution | null;
  crs_name: string | null;
  dataset_version: string | null;
  content_id: string | null;
  /** Yalnız ayrıntı yanıtında. */
  fields?: number;
  semantics?: Record<string, number>;
  vertical_reference?: VerticalReference | null;
  data_availability?: DataAvailability | null;
  reader?: string | null;
}

export interface Limitation { code: string; params: Record<string, unknown>; text?: LocalizedText | null; source: string | null }

export interface CollectionStatus {
  publication: { state: "COMMITTED" | "REGISTERED_LOCAL" | "UNKNOWN"; backend: string | null; committed_at: string | null };
  integrity: { status: string | null; last_successful_at: string | null; checks: number; method: string | null };
  quality: { status: string | null };
  semantics: { verified: number; declared: number; inferred: number; unknown: number; total: number };
  access: { classification: string | null; physical_access: "open" | "token_required" };
  readiness: { state: string; source: string | null; release_readiness: string | null };
}

export interface CatalogCollection {
  id: string;
  family: string;
  place: string;
  city: { code: string; tr?: string; en?: string };
  theme: string;
  theme_title: LocalizedText | null;
  title: LocalizedText;
  summary: LocalizedText;
  source: { organization: string | null; product: string | null; citation: string | null; doi: string | null };
  version: string;
  versions: string[];
  registered_at: string | null;
  package_id: string | null;
  data_types: ComponentKind[];
  formats: string[];
  components: CollectionComponent[];
  /** Raster sahne koleksiyonu bantları (kod, kaynak başlığı, sunum başlığı); arama ve özet için. */
  variables: { code: string; source_title: string | null; title: LocalizedText }[];
  counts: { components: number; published: number; auxiliary: number; items: number | null; features: number | null };
  temporal: {
    entries: (TemporalEntry & { basis?: string | null; note?: string | null })[];
    start: string | null; end: string | null; continuity: string[]; acquisition_months: number[]; known: boolean;
  };
  spatial: { crs: string[]; resolutions: Resolution[]; geometry_types: string[] };
  status: CollectionStatus & {
    accessibility: { state: "VERIFIED_RETRIEVABLE" | "LOCAL_VERIFIED" | "NOT_VERIFIED" };
    format_support: { state: "STRUCTURED" | "PARTIAL" | "FILE_ARCHIVE" | "NONE"; readable: number; published: number };
  };
  storage: { backend: string | null; bytes: number | null; objects: number | null };
  record_issue_count: number;
  revision_count: number;
  undefined_code_domains: number;
  limitations: Limitation[];
  /** İlişkili analiz kimlikleri (girdi envanteri; erişim, hazırlık veya aşama gerekliliği anlamına gelmez). */
  analyses?: string[];
}

export interface CatalogCollections { schema: string; themes: CatalogTheme[]; cities: string[]; collections: CatalogCollection[] }

/** Analiz tanımı (ör. HEAT). Kanonik kimlik dilden bağımsızdır; başlık ve açıklama TR/EN. */
export interface AnalysisDefinition {
  id: string;
  title: { tr?: string; en?: string };
  description: { tr?: string; en?: string };
  parent_module: string | null;
  created_at: string | null; created_by: string | null; updated_at: string | null; updated_by: string | null;
  collections: string[];
  collection_count: number;
}

export interface AnalysisInventory { definitions: AnalysisDefinition[]; collection_count: number; tagged_count: number; untagged: string[] }

export interface CatalogOverview {
  cities: string[];
  counts: { collections: number; releases: number; themes: number; components: number; published_components: number;
    auxiliary_components: number; files: number; scenes: number; scene_assets: number };
  themes: (CatalogTheme & { collections: number; components: number })[];
  temporal: { start: string | null; end: string | null; without_known_dates: number };
  quality: Record<string, number>;
  readiness: Record<string, number>;
  accessibility: Record<string, number>;
  format_support: Record<string, number>;
  access: Record<string, number>;
  publication: { committed: number; integrity_pass: number; verified_releases: number; cloud_bytes: number; cloud_objects: number };
  semantics: { verified: number; declared: number; inferred: number; unknown: number; total: number };
}

export interface CollectionDetail extends CatalogCollection {
  variables: { code: string; stac_key: string | null; source_title: string | null; role: string | null; unit: string | null; occurrences: number;
    title: LocalizedText; native_gsd_m: number | null }[];
  /** Dağıtılan ürün ızgarası (sahne özellikleri) ve bant başına özgün algılayıcı örnekleme aralığı (STAC eo:bands.gsd). */
  resolution_detail: { product_grid_m: Record<string, number>; native_gsd_m: [string, number][] };
  scene_groups: { platform: string | null; sensor: string | null; n: number; first: string | null; last: string | null; cloud: number | null }[];
  domains: { name: string; domain_kind: string | null; origin: string | null; semantic_status: string | null; assessment: string | null; undefined_codes: Record<string, number> | null }[];
  quality_detail: { status: string | null; fitness_for_use: string | null; steward_disposition: string | null;
    gates: { gate_id: string; status: string; detail: string | null }[]; findings_by_category: { category: string; n: number }[] };
  access_detail: { classification: string | null; physical_access: string; redistribution: string; policy: string | null; conditions: string[]; mechanisms: string[] };
  technical: {
    dataset_id: string; package_id: string | null; package_fingerprint: string | null; fingerprint_source: string | null; ingest_id: string | null;
    registered_at: string | null; tool: string | null; gdal: string | null;
    storage: { backend: string; provider: string | null; bucket: string | null; committed_at: string | null; commit_operation: string | null;
      object_count: number | null; total_bytes: number | null; synced_at: string | null } | null;
    revisions: MetadataRevision[]; copies: { backend: string; role: string; same_fingerprint: boolean; note: string | null }[];
  };
}

export interface VariableHit {
  dataset_id: string; layer_dataset_id: string; layer_name: string; field: string; alias: string | null; meaning: string | null;
  unit: string | null; status: string; domain_name: string | null; null_meaning: string | null;
  field_role: string | null; category: "technical" | "attribute";
}

export interface VariablePage {
  total: number; offset: number; limit: number; fields: VariableHit[]; truncated: boolean;
  facets: { status: Record<string, number>; category: Record<string, number> };
}

export interface SessionStatus {
  verification_allowed: boolean;
  channel: string | null;
  identity_verified: boolean;
}

export interface SemanticVerification {
  dataset_id: string;
  version: string;
  field: string;
  meaning?: string;
  description?: string;
  unit?: string;
  null_meaning?: string;
  note?: string;
  verified_by?: string;
}

export interface IntakePackage {
  name: string;
  path: string;
  state: string;
  reason: string;
  reason_code?: string;
  dataset_id?: string | null;
  version?: string | null;
  updated_at?: string;
  state_since?: string;
  present?: boolean;
  technical?: string;
  quality?: string;
  item_id?: string;
  result_path?: string | null;
  support_gap_path?: string | null;
  user_decision?: string | null;
  source?: string;
  /** Bulut kabulü: indirme/doğrulama ilerlemesi ve sonuç. */
  bytes_done?: number;
  bytes_total?: number;
  cloud_state?: "ACCEPTED" | "REJECTED";
  storage?: string;
  release_prefix?: string;
}

export interface IntakeStatus {
  watcher: {
    enabled: boolean;
    running: boolean;
    incoming: string | null;
    interval_seconds: number | null;
    settle_seconds: number | null;
    last_scan_finished: string | null;
    last_result: string | null;
    last_error: string | null;
    /** disabled | starting | ingesting | idle | locked_active | blocked_stale_lock | unavailable */
    state?: string;
    lock?: { classification: string; reason: string | null; pid: number | null; started_at: string | null; age_seconds: number | null } | null;
  };
  packages: IntakePackage[];
  counts: Record<string, number>;
  recent_runs: Row[];
}

export interface Project {
  schema_version: string;
  id: string;
  name: string;
  description: string;
  created_at: string;
}

export interface Health {
  status: string;
  version: string;
}

/** Sunucu hatası; `code` doğrudan `errors.<code>` çeviri anahtarına karşılık gelir. */
export class ApiError extends Error {
  constructor(public code: string) {
    super(code);
  }
}

/* ---------- türetilmiş bilimsel veri (DATA P1 okuma uçları; yalnız okuma) ---------- */
export type DerivedStatus = "authorized_current" | "stale" | "superseded" | "historical" | "revoked" | "unverified";
export interface DerivedGate { id: string; enforcement: string; applies_to: string[]; rule?: string | null }
export interface DerivedAcceptance {
  state?: string | null; entry_id?: string | null; ordinal?: string | null; decision_ref?: string | null;
  decided_at?: string | null; status?: string | null;
}
export interface DerivedRelease {
  dataset_id: string; version: string; kind: "derived"; release_id: string; access_class: string; committed_at: string;
  status: DerivedStatus | string; authorized_input: boolean; analysis_id: string; checkpoint: string; city_id: string;
  acceptance: DerivedAcceptance; components: Record<string, number>; objects: number; references: number; bytes: number;
  gates: DerivedGate[]; display?: { approved_range_degC?: number[]; decision?: string; display_only?: boolean } | null;
  limitations: string[];
}
/** Doğrulanamayan yansı gizlenmez: yalnız konum + sorun kodu ile listelenir. */
/** Doğrulanamayan yansı: API depolama yolunu göstermez; `release_ref` yalnız gösterim kimliğidir (okunamazsa null). */
export interface DerivedProblem { problem: string; release_ref: string | null }
export interface DerivedReleaseDetail extends DerivedRelease {
  identities: Record<string, unknown>;
  lineage: Record<string, unknown>;
  status_basis?: Record<string, unknown> | null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    });
  } catch {
    throw new ApiError("network");
  }
  if (!response.ok) {
    let code = response.status === 422 ? "validation" : "unknown";
    try {
      const body = await response.json();
      if (typeof body?.detail?.code === "string") code = body.detail.code;
    } catch {
      /* gövde JSON değil */
    }
    throw new ApiError(code);
  }
  return (await response.json()) as T;
}

export interface City3dModel {
  city: string;
  release: string;
  runtime: string;
  asset_count: number;
  asset_bytes: number;
  manifest_sha256: string;
  source: "local" | "r2";
  verified_at_utc: string;
  viewer_url: string;
}

export const api = {
  city3dModels: () => request<{ models: City3dModel[] }>("/city3d/v1/models"),
  health: () => request<Health>("/health"),
  settings: () => request<Settings>("/settings"),
  updateSettings: (update: Partial<Omit<Settings, "data_root_is_default">>) =>
    request<Settings>("/settings", { method: "PUT", body: JSON.stringify(update) }),
  projects: () => request<Project[]>("/projects"),
  createProject: (name: string, description: string) =>
    request<Project>("/projects", { method: "POST", body: JSON.stringify({ name, description }) }),
  catalog: () => request<{ datasets: CatalogItem[] }>("/data/catalog"),
  catalogOverview: () => request<CatalogOverview>("/data/v1/catalog/overview"),
  analyses: () => request<AnalysisInventory>("/data/v1/analyses"),
  defineAnalysis: (body: { id: string; title: { tr: string; en: string }; description?: { tr: string; en: string }; parent_module?: string }) =>
    request<AnalysisDefinition & { changed: boolean; cloud: string }>("/data/v1/analyses", { method: "POST", body: JSON.stringify(body) }),
  changeAssociations: (id: string, body: { assign?: string[]; remove?: string[] }) =>
    request<{ assigned: string[]; removed: string[]; unchanged: string[]; cloud: string }>(
      `/data/v1/analyses/${encodeURIComponent(id)}/associations`, { method: "POST", body: JSON.stringify(body) }),
  catalogCollections: () => request<CatalogCollections>("/data/v1/catalog/collections"),
  derivedReleases: () => request<{ releases: (DerivedRelease | DerivedProblem)[] }>("/data/v1/derived"),
  derivedRelease: (id: string, version: string) =>
    request<DerivedReleaseDetail>(`/data/v1/derived/release?${new URLSearchParams({ id, version })}`),
  catalogCollection: (id: string) => request<CollectionDetail>(`/data/v1/catalog/collection?${new URLSearchParams({ id })}`),
  catalogVariables: (p: { q: string; id?: string; limit?: number; offset?: number; status?: string; category?: string }) =>
    request<VariablePage>(`/data/v1/catalog/variables?${new URLSearchParams({
      q: p.q, limit: String(p.limit ?? 100), offset: String(p.offset ?? 0),
      ...(p.id ? { id: p.id } : {}), ...(p.status ? { status: p.status } : {}), ...(p.category ? { category: p.category } : {}),
    })}`),
  dataset: (id: string, version?: string) =>
    request<DatasetMetadata>(`/data/dataset?${new URLSearchParams(version ? { id, version } : { id })}`),
  intake: () => request<IntakeStatus>("/data/intake"),
  scanNow: () => request<unknown>("/data/intake/scan", { method: "POST" }),
  storage: () => request<StorageStatus>("/data/storage"),
  storageSync: () => request<unknown>("/data/storage/sync", { method: "POST" }),
  submitPackage: (path: string, expect_dataset_id?: string) =>
    request<{ accepted: boolean }>("/data/intake/submit", { method: "POST", body: JSON.stringify({ path, expect_dataset_id }) }),
  retryPackage: (key: string) => request<unknown>("/data/intake/retry", { method: "POST", body: JSON.stringify({ key }) }),
  verify: (dataset_id: string, version: string) =>
    request<{ status: string }>("/data/verify", { method: "POST", body: JSON.stringify({ dataset_id, version }) }),
  exportUrl: (format: "json" | "csv") => `/api/data/export?format=${format}`,
  semantics: (id: string, version: string) =>
    request<SemanticDictionary>(`/data/v1/semantics?${new URLSearchParams({ id, version })}`),
  session: () => request<SessionStatus>("/session"),
  claimSession: (code: string) => request<SessionStatus>("/session/claim", { method: "POST", body: JSON.stringify({ code }) }),
  verifySemantic: (body: SemanticVerification) =>
    request<SemanticField>("/data/v1/semantics/verify", { method: "POST", body: JSON.stringify(body) }),
  heatOverview: (city: string) => request<HeatOverview>(`/analysis/v1/heat/${encodeURIComponent(city)}/overview`),
  heatStale: (city: string, offline: boolean) =>
    request<StaleReport>(`/analysis/v1/heat/${encodeURIComponent(city)}/stale?offline=${offline}`),
  heatPlan: (city: string, execution: string) =>
    request<HeatPlan>(`/analysis/v1/heat/${encodeURIComponent(city)}/plan?${new URLSearchParams({ execution })}`),
  heatJobs: (city: string) => request<{ jobs: HeatJob[] }>(`/analysis/v1/heat/${encodeURIComponent(city)}/jobs`),
  heatStartJob: (city: string, execution: string, resume_run_id?: string) =>
    request<HeatJob>(`/analysis/v1/heat/${encodeURIComponent(city)}/jobs`, {
      method: "POST", body: JSON.stringify({ checkpoint: "CP01", execution, resume_run_id, confirm_production: true }),
    }),
  heatCancelJob: (city: string, jobId: string) =>
    request<HeatJob>(`/analysis/v1/heat/${encodeURIComponent(city)}/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }),
  heatPresentation: (city: string, runId: string) =>
    request<HeatPresentation>(`/analysis/v1/heat/${encodeURIComponent(city)}/runs/CP01/${encodeURIComponent(runId)}/presentation`),
  heatPreviewUrl: (city: string, runId: string, presId: string, mapId: string, locale: string) =>
    `/api/analysis/v1/heat/${encodeURIComponent(city)}/presentations/${encodeURIComponent(runId)}/${encodeURIComponent(presId)}/preview/${encodeURIComponent(mapId)}?locale=${locale}`,
};

const KNOWN_ERRORS = new Set([
  "city3d_asset_not_found",
  "project_name_exists",
  "project_not_found",
  "data_root_not_absolute",
  "data_root_not_writable",
  "path_not_absolute",
  "path_not_found",
  "path_is_link",
  "package_invalid",
  "package_dataset_mismatch",
  "dataset_not_found",
  "intake_item_not_retryable",
  "field_not_found",
  "version_not_found",
  "verification_not_authorized",
  "verification_version_mismatch",
  "verification_log_broken",
  "verification_log_busy",
  "session_code_invalid",
  "cloud_unavailable",
  "physical_access_not_authorized",
  "collection_not_found",
  "analysis_not_found",
  "analysis_change_not_authorized",
  "analysis_id_invalid",
  "analysis_title_required",
  "analysis_assign_remove_conflict",
  "cache_capacity_exceeded",
  "insufficient_disk_space",
  "validation",
  "network",
  "cp00_not_accepted",
  "prerequisite_stale",
  "runtime_dependency_missing",
  "resume_run_ambiguous",
  "interrupted",
  "locked",
  "job_already_running",
  "production_confirmation_required",
  "initial_already_done",
  "nothing_to_update",
  "resume_partial_missing",
  "registry_version_conflict",
  "registry_integrity_failure",
  "invalid_transition",
  "limitations_required",
  "job_not_active",
  "job_not_in_this_process",
  "checkpoint_not_implemented",
]);

export function errorKey(error: unknown): string {
  const code = error instanceof ApiError ? error.code : "unknown";
  return `errors.${KNOWN_ERRORS.has(code) ? code : "unknown"}`;
}
