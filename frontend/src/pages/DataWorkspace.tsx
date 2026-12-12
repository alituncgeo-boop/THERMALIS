import {
  Activity, BookOpen, ChevronDown, ChevronRight, Database, Download, Filter, FlaskConical, HardDrive, LayoutGrid, Layers, List, Plus, Search,
  ShieldCheck, Upload, X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  api, errorKey, type CatalogCollection, type CatalogCollections, type CatalogItem, type CatalogOverview, type CollectionComponent,
  type IntakeStatus, type Limitation, type StorageStatus, type VariablePage,
} from "../api";
import { EmptyState } from "../components/common";
import { PageHeader } from "../components/Layout";
import { RequireProject } from "../components/projects";
import { useApp } from "../state";
import {
  activeFilterCount, analysisCounts, collectionTitle, componentTitle, EMPTY_FILTERS, facets, filterCollections, groupByTheme, pick, shortTime,
  UNTAGGED, yearSpan,
  type CatalogFilters, type CollectionMatch,
} from "./catalogModel";
import type { TFunction } from "i18next";
import { AnalysisInventoryPanel, AnalysisTags, analysisTitle, useAnalyses } from "./AnalysisTags";
import { AccessBadge, IntakeStrip, isDirectPublication, PackageDialog, QualityPill, StorageStrip, useDataFormat } from "./DataCatalog";
import { pageOf } from "./dataModel";
import { DerivedCatalog } from "./DerivedCatalog";

const VIEWS = ["overview", "catalog", "metadata", "quality", "storage"] as const;
type View = (typeof VIEWS)[number];
const VIEW_ICONS: Record<View, typeof Database> = { overview: Activity, catalog: Layers, metadata: BookOpen, quality: ShieldCheck, storage: HardDrive };
const CATALOG_KINDS = ["source", "derived"] as const;
type CatalogKind = (typeof CATALOG_KINDS)[number];
const POLL_MS = 5000;
const COMPONENT_PAGE = 12;

/* ---------- küçük ortak parçalar ---------- */
export function ReadinessChip({ state }: { state: string }) {
  const f = useDataFormat();
  const tone = state === "NOT_DECLARED" ? "muted" : /^(READY|ANALYSIS_READY)$/i.test(state) ? "ok" : "warn";
  return (
    <span className={`status-chip sc-${tone}`} title={f.t("data.ws.readiness.hint")}>
      {f.t(`data.ws.readiness.${state}`, { defaultValue: state })}
    </span>
  );
}

/** Erişim sınıfı; "bilinmiyor" tek başına belirsiz olduğu için etiketle birlikte gösterilir. */
export function AccessChip({ access }: { access: string | null }) {
  const f = useDataFormat();
  if (!access || access === "UNKNOWN") return <span className="status-chip sc-muted" title={f.t("data.ws.limitation.ACCESS_UNKNOWN")}>{f.t("data.ws.access_unknown")}</span>;
  return <AccessBadge access={access} />;
}

export function IntegrityChip({ status, method }: { status: string | null; method?: string | null }) {
  const f = useDataFormat();
  const tone = status === "PASS" ? "ok" : status ? "bad" : "muted";
  return (
    <span className={`status-chip sc-${tone}`} title={method ? f.t(`data.ws.integrity_method.${method}`, { defaultValue: method }) : undefined}>
      {status ? f.t(`data.ws.integrity.${status}`, { defaultValue: status }) : f.unknown}
    </span>
  );
}

export function AccessibilityChip({ state }: { state: string }) {
  const f = useDataFormat();
  return <span className={`status-chip sc-${state === "NOT_VERIFIED" ? "muted" : "ok"}`} title={f.t("data.ws.usability.access_body")}>
    {f.t(`data.ws.accessibility.${state}`, { defaultValue: state })}</span>;
}

export function FormatChip({ s }: { s: { state: string; readable: number; published: number } }) {
  const f = useDataFormat();
  return <span className={`status-chip sc-${s.state === "STRUCTURED" ? "ok" : "muted"}`} title={f.t("data.ws.format_support_detail", { readable: s.readable, published: s.published })}>
    {f.t(`data.ws.format_support.${s.state}`, { defaultValue: s.state })}</span>;
}

export function PublicationChip({ state }: { state: string }) {
  const f = useDataFormat();
  return <span className={`status-chip sc-${state === "COMMITTED" ? "ok" : "muted"}`}>{f.t(`data.ws.publication.${state}`, { defaultValue: state })}</span>;
}

export function SemanticsMeter({ s }: { s: { verified: number; declared: number; inferred: number; unknown: number; total: number } }) {
  const f = useDataFormat();
  if (!s.total) return <span className="cell-muted small-cell">{f.t("data.ws.semantics.none")}</span>;
  const w = (n: number) => `${(n / s.total) * 100}%`;
  return (
    <div className="sem-meter" title={f.t("data.ws.semantics.tooltip", { ...s })}>
      <div className="sem-bar" role="img" aria-label={f.t("data.ws.semantics.tooltip", { ...s })}>
        <span className="sb-verified" style={{ width: w(s.verified) }} />
        <span className="sb-declared" style={{ width: w(s.declared) }} />
        <span className="sb-inferred" style={{ width: w(s.inferred) }} />
      </div>
      <span className="small-cell cell-muted">{f.t("data.ws.semantics.short", { known: s.verified + s.declared, total: s.total })}</span>
    </div>
  );
}

export function kindLabel(t: TFunction, kind: string) {
  return t(`data.ws.kind.${kind}`, { defaultValue: kind });
}

/** Kod + parametre olarak gelen sınırlamanın yerelleştirilmiş metni (kaynaklı serbest metin aynen gösterilir). */
export function limitationText(l: Limitation, f: ReturnType<typeof useDataFormat>): string {
  if (l.text) return pick(l.text, f.lang);
  const p = l.params ?? {};
  const months = Array.isArray(p.months) ? (p.months as number[]).map((m) => new Date(2000, m - 1, 1).toLocaleString(f.locale, { month: "short" })).join(", ") : "";
  const kinds = Array.isArray(p.kinds) ? (p.kinds as string[]).map((k) => f.t(`data.temporal.kind.${k}`, { defaultValue: k })).join(", ") : "";
  return f.t(`data.ws.limitation.${l.code}`, {
    defaultValue: l.code, ...p, months, kinds,
    state: f.t(`data.ws.readiness.${String(p.state ?? "")}`, { defaultValue: String(p.state ?? "") }),
    status: f.t(`data.quality.${String(p.status ?? "")}`, { defaultValue: String(p.status ?? "") }),
  });
}

function temporalSpan(c: CatalogCollection, f: ReturnType<typeof useDataFormat>): string {
  const s = shortTime(c.temporal.start);
  const e = shortTime(c.temporal.end);
  if (!s && !e) return f.t("data.ws.temporal_unknown");
  return s && e && s !== e ? `${s} – ${e}` : (s ?? e) as string;
}

function resolutionText(c: CatalogCollection, f: ReturnType<typeof useDataFormat>): string | null {
  if (!c.spatial.resolutions.length) return null;
  return c.spatial.resolutions.map((r) => f.t(`data.ws.resolution.${r.unit}`, { value: f.number(r.value, 3) })).join(" · ");
}

/* ---------- veri yükleme ---------- */
function useCatalog() {
  const [overview, setOverview] = useState<CatalogOverview | null>(null);
  const [catalog, setCatalog] = useState<CatalogCollections | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    Promise.all([api.catalogOverview(), api.catalogCollections()])
      .then(([o, c]) => { setOverview(o); setCatalog(c); setError(null); })
      .catch((err) => setError(errorKey(err)));
  }, []);
  useEffect(load, [load]);
  return { overview, catalog, error, reload: load };
}

/* ---------- Genel bakış ---------- */
function OverviewView({ overview, catalog, intake, storage, go }: {
  overview: CatalogOverview; catalog: CatalogCollections; intake: IntakeStatus | null; storage: StorageStatus | null; go: (v: View, theme?: string, analysis?: string) => void;
}) {
  const f = useDataFormat();
  const { t } = f;
  const o = overview;
  const byTheme = (id: string) => catalog.collections.filter((c) => c.theme === id);
  const pending = (intake?.packages ?? []).filter((p) => p.present !== false && !["ALREADY_REGISTERED", "REGISTERED", "UNSUPPORTED_INPUT"].includes(p.state));
  const dist = (rec: Record<string, number>, prefix: string, toneOf: (k: string) => string) => (
    <div className="dist">
      {Object.entries(rec).sort((a, b) => b[1] - a[1]).map(([k, n]) => (
        <div key={k} className="dist-row">
          <span className={`dist-dot sc-${toneOf(k)}`} aria-hidden />
          <span className="dist-label">{t(`${prefix}.${k}`, { defaultValue: k })}</span>
          <span className="dist-n">{f.number(n)}</span>
        </div>
      ))}
    </div>
  );
  return (
    <div className="ws-stack">
      <section className="kpi-grid" aria-label={t("data.ws.overview.kpis")}>
        <Kpi label={t("data.ws.kpi.collections")} value={f.number(o.counts.collections)} sub={t("data.ws.kpi.collections_sub", { releases: o.counts.releases, themes: o.counts.themes })} />
        <Kpi label={t("data.ws.kpi.components")} value={f.number(o.counts.published_components)}
          sub={t("data.ws.kpi.components_sub", { auxiliary: o.counts.auxiliary_components })} />
        <Kpi label={t("data.ws.kpi.assets")} value={f.number(o.counts.files)} sub={t("data.ws.kpi.assets_sub", { scenes: o.counts.scenes, bands: f.number(o.counts.scene_assets) })} />
        <Kpi label={t("data.ws.kpi.temporal")} value={o.temporal.start && o.temporal.end ? `${shortTime(o.temporal.start)?.slice(0, 4)}–${shortTime(o.temporal.end)?.slice(0, 4)}` : f.unknown}
          sub={`${t("data.ws.kpi.temporal_note")} · ${t("data.ws.kpi.temporal_sub", { count: o.temporal.without_known_dates })}`} />
        <Kpi label={t("data.ws.kpi.verified")} value={`${f.number(o.publication.verified_releases)} / ${f.number(o.counts.collections)}`} sub={t("data.ws.kpi.verified_sub")} />
        <Kpi label={t("data.ws.kpi.cloud")} value={f.bytes(o.publication.cloud_bytes)}
          sub={t("data.ws.kpi.cloud_sub", { objects: f.number(o.publication.cloud_objects), iec: f.bytesIec(o.publication.cloud_bytes) })} />
      </section>

      <section className="panel" aria-labelledby="themes-title">
        <div className="panel-head">
          <h2 id="themes-title" className="panel-title">{t("data.ws.overview.themes")}</h2>
          <button type="button" className="link-button" onClick={() => go("catalog")}>{t("data.ws.overview.open_catalog")} <ChevronRight size={14} aria-hidden /></button>
        </div>
        <div className="theme-grid">
          {o.themes.map((th) => (
            <article key={th.id} className="theme-card">
              <header>
                <h3>{pick(th.title, f.lang, t("data.ws.theme_unclassified"))}</h3>
                <span className="cell-muted small-cell">{t("data.ws.n_collections", { count: th.collections })} · {t("data.ws.n_components", { count: th.components })}</span>
              </header>
              {th.summary && <p className="cell-muted small-text">{pick(th.summary, f.lang)}</p>}
              <ul className="theme-list">
                {byTheme(th.id).map((c) => (
                  <li key={c.id}>
                    <Link to={`/data/collection?${new URLSearchParams({ id: c.id })}`}>{collectionTitle(c, f.lang)}</Link>
                    <span className="theme-item-meta">
                      {c.data_types.map((k) => kindLabel(t, k)).join(", ")} · {t("data.ws.n_components", { count: c.counts.published })}
                      {yearSpan(c.temporal.start, c.temporal.end) ? ` · ${yearSpan(c.temporal.start, c.temporal.end)}` : ""}
                    </span>
                  </li>
                ))}
              </ul>
              <button type="button" className="link-button small-text" onClick={() => go("catalog", th.id)}>{t("data.ws.overview.filter_theme")}</button>
            </article>
          ))}
        </div>
      </section>

      <AnalysisInventoryPanel catalog={catalog} onFilter={(a) => go("catalog", undefined, a)} />

      <section className="panel" aria-labelledby="usability-title">
        <div className="panel-head">
          <h2 id="usability-title" className="panel-title">{t("data.ws.usability.title")}</h2>
          <button type="button" className="link-button" onClick={() => go("quality")}>{t("data.ws.overview.open_quality")} <ChevronRight size={14} aria-hidden /></button>
        </div>
        <p className="panel-lead">{t("data.ws.usability.intro")}</p>
        <div className="usability-grid">
          <div className="usability-layer">
            <h3>{t("data.ws.usability.access_title")}</h3>
            {dist(o.accessibility, "data.ws.accessibility", (k) => (k === "NOT_VERIFIED" ? "muted" : "ok"))}
            <p>{t("data.ws.usability.access_body")}</p>
          </div>
          <div className="usability-layer">
            <h3>{t("data.ws.usability.format_title")}</h3>
            {dist(o.format_support, "data.ws.format_support", (k) => (k === "STRUCTURED" ? "ok" : "muted"))}
            <p>{t("data.ws.usability.format_body")}</p>
          </div>
          <div className="usability-layer">
            <h3>{t("data.ws.usability.declaration_title")}</h3>
            {dist(o.readiness, "data.ws.readiness", (k) => (k === "NOT_DECLARED" ? "muted" : /^(READY|ANALYSIS_READY)$/i.test(k) ? "ok" : "warn"))}
            <p>{t("data.ws.usability.declaration_body")}</p>
          </div>
          <div className="usability-layer">
            <h3>{t("data.ws.usability.suitability_title")}</h3>
            <div className="dist"><div className="dist-row"><span className="dist-dot sc-muted" aria-hidden />
              <span className="dist-label">{t("data.ws.usability.suitability_value")}</span><span className="dist-n" /></div></div>
            <p>{t("data.ws.usability.suitability_body")}</p>
          </div>
        </div>
      </section>

      <div className="overview-split">
        <section className="panel" aria-labelledby="status-title">
          <div className="panel-head">
            <h2 id="status-title" className="panel-title">{t("data.ws.overview.status")}</h2>
            <button type="button" className="link-button" onClick={() => go("quality")}>{t("data.ws.overview.open_quality")} <ChevronRight size={14} aria-hidden /></button>
          </div>
          <p className="cell-muted small-text">{t("data.ws.overview.status_note")}</p>
          <div className="dist-grid">
            <div><h3 className="group-title">{t("data.ws.col.quality")}</h3>{dist(o.quality, "data.quality", (k) => (k === "QA_PASS" ? "ok" : k === "QA_FAIL" ? "bad" : "warn"))}</div>
            <div><h3 className="group-title">{t("data.ws.col.access")}</h3>{dist(o.access, "data.access", (k) => (k === "PUBLIC" ? "ok" : k === "RESTRICTED" ? "warn" : "muted"))}</div>
            <div>
              <h3 className="group-title">{t("data.ws.col.semantics")}</h3>
              <SemanticsMeter s={o.semantics} />
              <p className="cell-muted small-text">{t("data.ws.overview.semantics_line", { ...o.semantics })}</p>
            </div>
          </div>
        </section>
        <section className="panel" aria-labelledby="ops-title">
          <div className="panel-head">
            <h2 id="ops-title" className="panel-title">{t("data.ws.overview.operations")}</h2>
            <button type="button" className="link-button" onClick={() => go("storage")}>{t("data.ws.overview.open_storage")} <ChevronRight size={14} aria-hidden /></button>
          </div>
          <dl className="kv">
            <div className="kv-row"><dt>{t("data.ws.overview.cloud_connection")}</dt>
              <dd>{storage ? t(`data.storage.connection.${storage.cloud.connection ?? "pending"}`, { defaultValue: storage.cloud.connection ?? "" }) : f.unknown}</dd></div>
            <div className="kv-row"><dt>{t("data.ws.overview.last_sync")}</dt><dd>{storage?.catalog.last_sync_success_at ? f.date(storage.catalog.last_sync_success_at) : f.unknown}</dd></div>
            <div className="kv-row"><dt>{t("data.ws.overview.intake")}</dt>
              <dd>{intake ? (pending.length ? t("data.ws.overview.intake_pending", { count: pending.length }) : t("data.ws.overview.intake_idle")) : f.unknown}</dd></div>
            <div className="kv-row"><dt>{t("data.storage.local_cache")}</dt><dd>{storage ? `${f.bytes(storage.cache.usage_bytes)} / ${f.bytes(storage.cache.max_bytes)} (${f.bytesIec(storage.cache.max_bytes)})` : f.unknown}</dd></div>
          </dl>
        </section>
      </div>
    </div>
  );
}

function Kpi({ label, value, sub }: { label: string; value: ReactNode; sub?: string }) {
  return (
    <div className="kpi">
      <span className="kpi-label">{label}</span>
      <span className="kpi-value">{value}</span>
      {sub && <span className="kpi-sub">{sub}</span>}
    </div>
  );
}

/* ---------- Katalog ---------- */
function ComponentRows({ collection, components, highlight, fieldHits }: {
  collection: CatalogCollection; components: CollectionComponent[]; highlight: Set<string>; fieldHits: Map<string, string[]>;
}) {
  const f = useDataFormat();
  const { t } = f;
  const [page, setPage] = useState(0);
  const { rows, pages, from, to } = pageOf(components, page, COMPONENT_PAGE);
  return (
    <div className="component-block">
      <table className="data-table compact component-table">
        <thead>
          <tr>
            <th>{t("data.ws.col.component")}</th>
            <th>{t("data.ws.col.kind")}</th>
            <th className="num">{t("data.ws.col.size")}</th>
            <th>{t("data.ws.col.original")}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((c) => (
            <tr key={c.id} className={highlight.has(c.id) ? "hit" : ""}>
              <td>
                <Link className="cell-strong" to={c.kind === "raster_collection" || c.kind === "file_collection"
                  ? `/data/collection?${new URLSearchParams({ id: collection.id })}`
                  : `/data/dataset?${new URLSearchParams({ id: c.id, ...(c.dataset_version ? { version: c.dataset_version } : {}) })}`}>
                  {componentTitle(c, f.lang)}
                </Link>
                {!c.published && <span className="mini-tag">{t("data.ws.auxiliary")}</span>}
                {fieldHits.has(c.id) && (
                  <div className="cell-muted small-cell">{t("data.ws.matched_fields", { fields: (fieldHits.get(c.id) ?? []).slice(0, 6).join(", ") })}</div>
                )}
              </td>
              <td className="small-cell">{kindLabel(t, c.kind)}{c.geometry_type ? ` · ${c.geometry_type}` : ""}</td>
              <td className="num small-cell">{componentSize(c, f)}</td>
              <td className="mono small-cell cell-muted ellipsis" title={c.id}>{c.name}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {pages > 1 && (
        <div className="pager">
          <span className="cell-muted small-cell">{t("data.ws.component_range", { from, to, total: components.length })}</span>
          <div className="pager-buttons">
            <button type="button" className="ghost-button small-button" disabled={page === 0} onClick={() => setPage(page - 1)}>{t("data.pager.prev")}</button>
            <button type="button" className="ghost-button small-button" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>{t("data.pager.next")}</button>
          </div>
        </div>
      )}
    </div>
  );
}

export function componentSize(c: CollectionComponent, f: ReturnType<typeof useDataFormat>): string {
  if (c.kind === "raster_collection") return f.t("data.ws.size.scenes", { n: f.number(c.item_count) });
  if (c.kind === "raster") return c.resolution ? f.t(`data.ws.resolution.${c.resolution.unit}`, { value: f.number(c.resolution.value, 3) }) : "—";
  if (c.kind === "vector") return f.t("data.ws.size.features", { n: f.number(c.feature_count) });
  if (c.kind === "table" || c.kind === "time_series") return f.t("data.ws.size.records", { n: f.number(c.feature_count) });
  return "—";
}

function CollectionCard({ m, expanded, onToggle, compact, fieldHits }: {
  m: CollectionMatch; expanded: boolean; onToggle: () => void; compact: boolean; fieldHits: Map<string, string[]>;
}) {
  const f = useDataFormat();
  const { t } = f;
  const c = m.collection;
  const summary = pick(c.summary, f.lang);
  const res = resolutionText(c, f);
  const shown = m.matchedComponents.length ? m.matchedComponents : c.components;
  const highlight = new Set(m.matchedComponents.map((x) => x.id));
  const href = `/data/collection?${new URLSearchParams({ id: c.id })}`;
  return (
    <article className={`collection-card ${compact ? "compact" : ""}`} aria-labelledby={`cc-${c.family}`}>
      <div className="cc-main">
        <div className="cc-head">
          <h3 id={`cc-${c.family}`}><Link to={href}>{collectionTitle(c, f.lang)}</Link></h3>
          <span className="cc-idline"><span className="mono cell-muted small-cell" title={c.id}>{c.family}</span><AnalysisTags ids={c.analyses} compact /></span>
        </div>
        <div className="cc-status">
          <QualityPill status={c.status.quality.status} />
          <AccessChip access={c.status.access.classification} />
          <ReadinessChip state={c.status.readiness.state} />
        </div>
        {!compact && (summary ? <p className="cc-summary clamp-2">{summary}</p> : <p className="cc-summary cell-muted">{t("data.ws.no_summary")}</p>)}
        <dl className="cc-facts">
          <div className="span-2"><dt>{t("data.ws.col.source")}</dt><dd className="ellipsis" title={c.source.organization ?? ""}>{f.text(c.source.organization, f.unknown)}</dd></div>
          <div><dt>{t("data.ws.col.type")}</dt><dd>{c.data_types.map((k) => kindLabel(t, k)).join(", ")}</dd></div>
          <div><dt>{t("data.ws.col.temporal")}</dt><dd title={temporalSpan(c, f)}>{yearSpan(c.temporal.start, c.temporal.end) ?? t("data.ws.unknown_short")}</dd></div>
          {res && <div><dt>{t("data.ws.col.resolution")}</dt><dd>{res}</dd></div>}
          <div><dt>{t("data.ws.col.components")}</dt><dd>{f.number(c.counts.published)}{c.counts.auxiliary ? ` + ${t("data.ws.aux_short", { n: c.counts.auxiliary })}` : ""}</dd></div>
          <div><dt>{t("data.ws.col.version")}</dt><dd className="mono">{c.version}</dd></div>
        </dl>
      </div>
      <div className="cc-actions">
        <button type="button" className="ghost-button small-button" aria-expanded={expanded} onClick={onToggle}>
          {expanded ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}
          {m.matchedComponents.length ? t("data.ws.matched_components", { count: m.matchedComponents.length }) : t("data.ws.show_components", { count: c.counts.components })}
        </button>
        <Link className="ghost-button small-button outlined" to={href}>{t("data.ws.open_passport")}</Link>
      </div>
      {expanded && <ComponentRows collection={c} components={shown} highlight={highlight} fieldHits={fieldHits} />}
    </article>
  );
}

/** Kaynak Veri / Türetilmiş Veri: kaynak koleksiyonlar ile kabul edilmiş analiz çıktılarının türetilmiş sürümleri ayrı listelenir. */
function CatalogView(props: { catalog: CatalogCollections; initialTheme: string; initialAnalysis: string; kind: CatalogKind; onKind: (k: CatalogKind) => void }) {
  const { t } = useDataFormat();
  return (
    <>
      <div className="segmented catalog-kind" role="group" aria-label={t("data.catalog.tabs.label")}>
        {CATALOG_KINDS.map((k) => (
          <button key={k} type="button" className={props.kind === k ? "active" : ""} aria-pressed={props.kind === k} onClick={() => props.onKind(k)}>
            {k === "source" ? <Database size={14} aria-hidden /> : <FlaskConical size={14} aria-hidden />} {t(`data.catalog.tabs.${k}`)}
          </button>
        ))}
      </div>
      {props.kind === "derived" ? <DerivedCatalog />
        : props.catalog.collections.length === 0
          ? <div className="panel"><EmptyState icon={Layers} accent="var(--c-data)" title={t("pages.data.empty_title")} body={t("data.empty_body")} /></div>
          : <SourceCatalogView {...props} />}
    </>
  );
}

function SourceCatalogView({ catalog, initialTheme, initialAnalysis }: { catalog: CatalogCollections; initialTheme: string; initialAnalysis: string }) {
  const f = useDataFormat();
  const { t } = f;
  const [filters, setFilters] = useState<CatalogFilters>({ ...EMPTY_FILTERS, theme: initialTheme, analysis: initialAnalysis });
  useEffect(() => setFilters((x) => ({ ...x, analysis: initialAnalysis })), [initialAnalysis]);
  const inventory = useAnalyses();
  const analysisOptions = useMemo(() => analysisCounts(catalog.collections, (inventory?.definitions ?? []).map((d) => d.id)), [catalog.collections, inventory]);
  const [layout, setLayout] = useState<"cards" | "list">("cards");
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [showFilters, setShowFilters] = useState(true);
  useEffect(() => setFilters((x) => ({ ...x, theme: initialTheme })), [initialTheme]);
  const themeTitle = useCallback((id: string) => pick(catalog.themes.find((x) => x.id === id)?.title, f.lang, t("data.ws.theme_unclassified")), [catalog.themes, f.lang, t]);
  // Değişken/alan araması: sunucudaki anlamsal sözlük (yalnız metadata). Kısa veya boş sorguda yapılmaz.
  const [fieldHits, setFieldHits] = useState<Map<string, string[]>>(new Map());
  useEffect(() => {
    const q = filters.query.trim();
    if (q.length < 2) { setFieldHits(new Map()); return; }
    const handle = window.setTimeout(() => {
      api.catalogVariables({ q, limit: 1000 }).then((r) => {
        const m = new Map<string, string[]>();
        for (const hit of r.fields) m.set(hit.layer_dataset_id, [...(m.get(hit.layer_dataset_id) ?? []), hit.field]);
        setFieldHits(m);
      }).catch(() => setFieldHits(new Map()));
    }, 200);
    return () => window.clearTimeout(handle);
  }, [filters.query]);
  const matches = useMemo(() => filterCollections(catalog.collections, filters, themeTitle, fieldHits), [catalog.collections, filters, themeTitle, fieldHits]);
  const groups = useMemo(() => groupByTheme(matches, catalog.themes), [matches, catalog.themes]);
  const fc = useMemo(() => facets(catalog.collections), [catalog.collections]);
  const set = (k: keyof CatalogFilters) => (v: string) => setFilters((x) => ({ ...x, [k]: v }));
  const totalComponents = matches.reduce((n, m) => n + (m.matchedComponents.length || m.collection.counts.components), 0);
  const toggle = (id: string) => setExpanded((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  // Arama bileşen düzeyinde eşleştiyse ilgili koleksiyon otomatik açılır.
  useEffect(() => {
    if (filters.query) setExpanded(new Set(matches.filter((m) => m.matchedComponents.length).map((m) => m.collection.id)));
  }, [filters.query, matches]);
  const active = activeFilterCount(filters);
  const select = (label: string, key: keyof CatalogFilters, options: [string, number][], render: (k: string) => string) => (
    <label className="filter-field">
      <span>{label}</span>
      <select className="select-box" value={filters[key]} onChange={(e) => set(key)(e.target.value)}>
        <option value="">{t("data.ws.filter.all")}</option>
        {options.map(([k, n]) => <option key={k} value={k}>{render(k)} ({n})</option>)}
      </select>
    </label>
  );
  return (
    <div className="ws-stack">
      <section className="panel catalog-toolbar" aria-label={t("data.ws.catalog.search_region")}>
        <div className="toolbar-row">
          <label className="search-box wide">
            <Search size={16} aria-hidden />
            <input value={filters.query} onChange={(e) => set("query")(e.target.value)} placeholder={t("data.ws.catalog.search_placeholder")}
              aria-label={t("data.ws.catalog.search_placeholder")} />
            {filters.query && <button type="button" className="icon-button tiny" onClick={() => set("query")("")} aria-label={t("data.clear_search")}><X size={13} /></button>}
          </label>
          <button type="button" className="ghost-button small-button outlined" aria-expanded={showFilters} onClick={() => setShowFilters(!showFilters)}>
            <Filter size={14} aria-hidden /> {t("data.ws.filter.toggle")}{active ? ` (${active})` : ""}
          </button>
          <div className="segmented" role="group" aria-label={t("data.ws.catalog.layout")}>
            <button type="button" className={layout === "cards" ? "active" : ""} aria-pressed={layout === "cards"} onClick={() => setLayout("cards")}><LayoutGrid size={14} aria-hidden /> {t("data.ws.catalog.cards")}</button>
            <button type="button" className={layout === "list" ? "active" : ""} aria-pressed={layout === "list"} onClick={() => setLayout("list")}><List size={14} aria-hidden /> {t("data.ws.catalog.list")}</button>
          </div>
        </div>
        {showFilters && (
          <div className="filter-grid">
            {select(t("data.ws.filter.theme"), "theme", catalog.themes.map((th) => [th.id, catalog.collections.filter((c) => c.theme === th.id).length] as [string, number]), themeTitle)}
            {select(t("data.ws.filter.data_type"), "dataType", fc.dataTypes, (k) => kindLabel(t, k))}
            {select(t("data.ws.filter.format"), "format", fc.formats, (k) => t(`data.format.${k}`, { defaultValue: k }))}
            {select(t("data.ws.filter.source"), "source", fc.sources, (k) => (k.length > 48 ? `${k.slice(0, 46)}…` : k))}
            {select(t("data.ws.filter.quality"), "quality", fc.quality, (k) => t(`data.quality.${k}`, { defaultValue: k }))}
            {select(t("data.ws.filter.access"), "access", fc.access, (k) => t(`data.access.${k}`, { defaultValue: k }))}
            {select(t("data.ws.filter.readiness"), "readiness", fc.readiness, (k) => t(`data.ws.readiness.${k}`, { defaultValue: k }))}
            <label className="filter-field">
              <span>{t("data.ws.filter.analysis")}</span>
              <select className="select-box" value={filters.analysis} onChange={(e) => set("analysis")(e.target.value)}>
                <option value="">{t("data.ws.analysis.all")}</option>
                {analysisOptions.map(({ id, count }) => (
                  <option key={id} value={id}>
                    {id === UNTAGGED ? t("data.ws.analysis.untagged") : `${id} — ${analysisTitle(inventory?.definitions.find((d) => d.id === id), f.lang, id)}`} ({count})
                  </option>
                ))}
              </select>
            </label>
            <label className="filter-field">
              <span>{t("data.ws.filter.years")}</span>
              <span className="year-range">
                <input type="number" inputMode="numeric" min={fc.yearMin ?? undefined} max={fc.yearMax ?? undefined} value={filters.yearFrom}
                  placeholder={fc.yearMin ? String(fc.yearMin) : ""} onChange={(e) => set("yearFrom")(e.target.value)} aria-label={t("data.ws.filter.year_from")} />
                <span aria-hidden>–</span>
                <input type="number" inputMode="numeric" min={fc.yearMin ?? undefined} max={fc.yearMax ?? undefined} value={filters.yearTo}
                  placeholder={fc.yearMax ? String(fc.yearMax) : ""} onChange={(e) => set("yearTo")(e.target.value)} aria-label={t("data.ws.filter.year_to")} />
              </span>
            </label>
            {active > 0 && <button type="button" className="link-button" onClick={() => setFilters({ ...EMPTY_FILTERS, query: filters.query })}>{t("data.ws.filter.clear")}</button>}
          </div>
        )}
        <p className="cell-muted small-text" role="status" aria-live="polite">
          {t("data.ws.catalog.result_line", { collections: matches.length, all: catalog.collections.length, components: totalComponents })}
          {filters.yearFrom || filters.yearTo ? ` · ${t("data.ws.filter.years_note")}` : ""}
        </p>
      </section>
      {!matches.length && <div className="panel"><EmptyState icon={Search} accent="var(--c-data)" title={t("data.ws.catalog.no_results")} body={t("data.ws.catalog.no_results_body")} /></div>}
      {groups.map((g) => (
        <section key={g.theme.id} className="theme-section" aria-labelledby={`th-${g.theme.id}`}>
          <header className="theme-head">
            <h2 id={`th-${g.theme.id}`}>{pick(g.theme.title, f.lang, t("data.ws.theme_unclassified"))}</h2>
            <span className="count-badge">{f.number(g.matches.length)}</span>
            {g.theme.summary && <span className="cell-muted small-text">{pick(g.theme.summary, f.lang)}</span>}
          </header>
          <div className={layout === "cards" ? "collection-grid" : "collection-list"}>
            {g.matches.map((m) => (
              <CollectionCard key={m.collection.id} m={m} compact={layout === "list"} expanded={expanded.has(m.collection.id)}
                onToggle={() => toggle(m.collection.id)} fieldHits={fieldHits} />
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}

/* ---------- Bilimsel metadata (değişken/alan sözlüğü; sunucu tarafı sayfalama, koleksiyon → bileşen gruplaması) ---------- */
const DICT_PAGE = 100;
const STATUSES = ["USER_VERIFIED", "SOURCE_DECLARED", "INFERRED_UNVERIFIED", "UNKNOWN"];

function MetadataView({ catalog }: { catalog: CatalogCollections }) {
  const f = useDataFormat();
  const { t } = f;
  const [q, setQ] = useState("");
  const [collection, setCollection] = useState("");
  const [status, setStatus] = useState("");
  const [category, setCategory] = useState("");
  const [page, setPage] = useState(0);
  const [result, setResult] = useState<VariablePage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<number>();
  useEffect(() => setPage(0), [q, collection, status, category]);
  useEffect(() => {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      api.catalogVariables({ q, id: collection || undefined, limit: DICT_PAGE, offset: page * DICT_PAGE, status: status || undefined, category: category || undefined })
        .then((r) => { setResult(r); setError(null); }).catch((err) => setError(errorKey(err)));
    }, 180);
    return () => window.clearTimeout(timer.current);
  }, [q, collection, status, category, page]);
  const comps = useMemo(() => new Map(catalog.collections.flatMap((c) => c.components.map((x) => [x.id, { c, x }] as const))), [catalog]);
  const pages = result ? Math.max(1, Math.ceil(result.total / DICT_PAGE)) : 1;
  const rows = result?.fields ?? [];
  const facet = (counts: Record<string, number> | undefined, key: string) => f.number(counts?.[key] ?? 0);
  return (
    <div className="ws-stack">
      <section className="panel">
        <h2 className="panel-title">{t("data.ws.metadata.title")}</h2>
        <p className="panel-lead">{t("data.ws.metadata.intro")}</p>
        <div className="legend-grid">
          <div className="legend-item">
            <span className="sem-badge sem-technical">{t("data.ws.metadata.technical")}</span>
            <span className="legend-text">{t("data.ws.metadata.legend.TECHNICAL")}</span>
          </div>
          {STATUSES.map((s) => (
            <div key={s} className="legend-item">
              <span className={`sem-badge sem-${s.toLowerCase()}`}>{t(`data.ws.metadata.status.${s}`)}</span>
              <span className="legend-text">{t(`data.ws.metadata.legend.${s}`)}</span>
            </div>
          ))}
          <div className="legend-item">
            <span className="sem-badge sem-unknown">{t("data.ws.metadata.undefined_codes")}</span>
            <span className="legend-text">{t("data.ws.metadata.legend.UNDEFINED_CODES")}</span>
          </div>
        </div>
        <div className="toolbar-row">
          <label className="search-box wide">
            <Search size={16} aria-hidden />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("data.ws.metadata.search_placeholder")} aria-label={t("data.ws.metadata.search_placeholder")} />
            {q && <button type="button" className="icon-button tiny" onClick={() => setQ("")} aria-label={t("data.clear_search")}><X size={13} /></button>}
          </label>
          <select className="select-box" value={collection} onChange={(e) => setCollection(e.target.value)} aria-label={t("data.ws.filter.collection")}>
            <option value="">{t("data.ws.filter.all_collections")}</option>
            {catalog.collections.map((c) => <option key={c.id} value={c.id}>{collectionTitle(c, f.lang)}</option>)}
          </select>
        </div>
        <div className="facet-row" role="group" aria-label={t("data.ws.filter.field_kind")}>
          <span className="facet-label">{t("data.ws.filter.field_kind")}</span>
          {["", "attribute", "technical"].map((k) => (
            <button key={k || "all"} type="button" className={`facet ${category === k ? "active" : ""}`} aria-pressed={category === k} onClick={() => setCategory(k)}>
              {k ? t(`data.ws.metadata.category.${k}`) : t("data.ws.filter.all")}
              {k && <span className="facet-n">{facet(result?.facets.category, k)}</span>}
            </button>
          ))}
        </div>
        <div className="facet-row" role="group" aria-label={t("data.ws.filter.semantic_status")}>
          <span className="facet-label">{t("data.ws.filter.semantic_status")}</span>
          {["", ...STATUSES].map((s) => (
            <button key={s || "all"} type="button" className={`facet ${status === s ? "active" : ""}`} aria-pressed={status === s} onClick={() => setStatus(s)}>
              {s ? t(`data.ws.metadata.status.${s}`) : t("data.ws.filter.all")}
              {s && <span className="facet-n">{facet(result?.facets.status, s)}</span>}
            </button>
          ))}
        </div>
        {error && <p className="form-error">{t(error)}</p>}
        <div className="pager top" role="status">
          <span className="cell-muted">{result ? t("data.ws.metadata.range", { from: f.number(result.total ? result.offset + 1 : 0), to: f.number(result.offset + rows.length), total: f.number(result.total) }) : t("data.meta.loading")}</span>
          <DictPager page={page} pages={pages} setPage={setPage} />
        </div>
        <div className="table-scroll var-scroll">
          <table className="data-table compact dict-table">
            <thead>
              <tr>
                <th>{t("data.ws.col.field")}</th>
                <th>{t("data.ws.col.meaning")}</th>
                <th>{t("data.ws.col.unit")}</th>
                <th>{t("data.ws.col.status")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => {
                const ref = comps.get(r.layer_dataset_id);
                const newGroup = i === 0 || rows[i - 1].layer_dataset_id !== r.layer_dataset_id;
                return [
                  newGroup && (
                    <tr key={`g-${r.layer_dataset_id}-${i}`} className="group-row">
                      <td colSpan={4}>
                        <span className="group-collection">{ref ? collectionTitle(ref.c, f.lang) : r.dataset_id}</span>
                        <span aria-hidden> › </span>
                        <Link to={`/data/dataset?${new URLSearchParams({ id: r.layer_dataset_id })}`}>{ref ? componentTitle(ref.x, f.lang) : r.layer_name}</Link>
                        <span className="mono group-id"> {r.layer_name}</span>
                      </td>
                    </tr>
                  ),
                  <tr key={`${r.layer_dataset_id}:${r.field}`}>
                    <td className="mono">{r.field}{r.alias && r.alias !== r.field && <div className="cell-muted">{r.alias}</div>}</td>
                    <td>{r.meaning ?? <span className="cell-muted">{t(r.category === "technical" ? "data.ws.metadata.technical_no_meaning" : "data.ws.metadata.no_meaning")}</span>}
                      {r.domain_name && <div className="cell-muted mono">{t("data.ws.metadata.domain", { name: r.domain_name })}</div>}</td>
                    <td>{r.unit ?? "—"}</td>
                    <td>
                      {r.category === "technical"
                        ? <span className="sem-badge sem-technical" title={t("data.ws.metadata.legend.TECHNICAL")}>{t("data.ws.metadata.technical")}</span>
                        : <span className={`sem-badge sem-${r.status.toLowerCase()}`}>{t(`data.ws.metadata.status.${r.status}`)}</span>}
                    </td>
                  </tr>,
                ];
              })}
            </tbody>
          </table>
        </div>
        {pages > 1 && <div className="pager"><span /><DictPager page={page} pages={pages} setPage={setPage} /></div>}
      </section>
    </div>
  );
}

function DictPager({ page, pages, setPage }: { page: number; pages: number; setPage: (p: number) => void }) {
  const f = useDataFormat();
  const { t } = f;
  if (pages <= 1) return null;
  return (
    <div className="pager-buttons">
      <button type="button" className="ghost-button small-button" disabled={page === 0} onClick={() => setPage(0)} aria-label={t("data.ws.pager.first")}>«</button>
      <button type="button" className="ghost-button small-button" disabled={page === 0} onClick={() => setPage(page - 1)}>{t("data.pager.prev")}</button>
      <span className="small-cell">{t("data.pager.page", { page: f.number(page + 1), pages: f.number(pages) })}</span>
      <button type="button" className="ghost-button small-button" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>{t("data.pager.next")}</button>
      <button type="button" className="ghost-button small-button" disabled={page >= pages - 1} onClick={() => setPage(pages - 1)} aria-label={t("data.ws.pager.last")}>»</button>
    </div>
  );
}

/* ---------- Kalite ve bütünlük ---------- */
function QualityView({ catalog }: { catalog: CatalogCollections }) {
  const f = useDataFormat();
  const { t } = f;
  const [open, setOpen] = useState<string | null>(null);
  return (
    <div className="ws-stack">
      <section className="panel">
        <h2 className="panel-title">{t("data.ws.quality.title")}</h2>
        <p className="cell-muted small-text">{t("data.ws.quality.intro")}</p>
        <div className="concept-grid">
          {["publication", "integrity", "quality", "semantics", "access", "accessibility", "format_support", "readiness", "suitability"].map((k) => (
            <div key={k} className="concept"><strong>{t(`data.ws.col.${k}`)}</strong><span className="cell-muted small-text">{t(`data.ws.quality.concept.${k}`)}</span></div>
          ))}
        </div>
      </section>
      <section className="panel">
        <div className="table-scroll quality-scroll">
          <table className="data-table compact quality-matrix">
            <thead>
              <tr>
                <th>{t("data.ws.col.collection")}</th>
                <th>{t("data.ws.col.publication")}</th>
                <th>{t("data.ws.col.integrity")}</th>
                <th>{t("data.ws.col.quality")}</th>
                <th>{t("data.ws.col.semantics")}</th>
                <th>{t("data.ws.col.access")}</th>
                <th>{t("data.ws.col.usability")}</th>
                <th>{t("data.ws.col.limitations")}</th>
              </tr>
            </thead>
            <tbody>
              {catalog.collections.map((c) => {
                const isOpen = open === c.id;
                return [
                  <tr key={c.id}>
                    <td><Link className="cell-strong" to={`/data/collection?${new URLSearchParams({ id: c.id })}`}>{collectionTitle(c, f.lang)}</Link>
                      <div className="mono cell-muted small-cell">{c.family} · {c.version}</div></td>
                    <td><PublicationChip state={c.status.publication.state} /></td>
                    <td><IntegrityChip status={c.status.integrity.status} method={c.status.integrity.method} /></td>
                    <td><QualityPill status={c.status.quality.status} /></td>
                    <td><SemanticsMeter s={c.status.semantics} /></td>
                    <td><AccessChip access={c.status.access.classification} /></td>
                    <td>
                      <div className="chip-stack">
                        <AccessibilityChip state={c.status.accessibility.state} />
                        <FormatChip s={c.status.format_support} />
                        <ReadinessChip state={c.status.readiness.state} />
                      </div>
                    </td>
                    <td>
                      <button type="button" className="ghost-button small-button" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : c.id)}>
                        {isOpen ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />} {f.number(c.limitations.length)}
                      </button>
                    </td>
                  </tr>,
                  isOpen && (
                    <tr key={`${c.id}-lim`} className="expand-row">
                      <td colSpan={8}><LimitationList items={c.limitations} /></td>
                    </tr>
                  ),
                ];
              })}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

export function LimitationList({ items }: { items: Limitation[] }) {
  const f = useDataFormat();
  if (!items.length) return <p className="cell-muted small-text">{f.t("data.ws.no_limitations")}</p>;
  const sources = items.filter((l) => l.source);
  return (
    <>
      <ul className="limitation-list">
        {items.map((l, i) => <li key={`${l.code}-${i}`}>{limitationText(l, f)}</li>)}
      </ul>
      {sources.length > 0 && <Evidence rows={sources.map((l) => [limitationText(l, f), l.source as string])} />}
    </>
  );
}

/** Teknik kanıt (kayıt dosyaları, kaynak referansları): bilimsel açıklamanın altında, açılır bölümde. */
export function Evidence({ rows }: { rows: [string, string][] }) {
  const f = useDataFormat();
  return (
    <details className="evidence">
      <summary>{f.t("data.ws.evidence", { count: rows.length })}</summary>
      <dl className="evidence-list">
        {rows.map(([what, ref], i) => (
          <div key={i}><dt>{what}</dt><dd className="mono">{ref}</dd></div>
        ))}
      </dl>
    </details>
  );
}

/* ---------- Depolama ve kabul ---------- */
function StorageView({ catalog, onChanged }: { catalog: CatalogCollections; onChanged: () => void }) {
  const f = useDataFormat();
  const { t } = f;
  const [intake, setIntake] = useState<IntakeStatus | null>(null);
  const [storage, setStorage] = useState<StorageStatus | null>(null);
  const [items, setItems] = useState<CatalogItem[]>([]);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [dialog, setDialog] = useState<"add" | "version" | null>(null);
  const [exportOpen, setExportOpen] = useState(false);
  const signature = useRef("");
  const load = useCallback(() => {
    api.intake().then((s) => {
      setIntake(s);
      const sig = s.packages.filter((p) => p.state === "REGISTERED").map((p) => `${p.path}@${p.updated_at}`).join("|");
      if (sig !== signature.current) { signature.current = sig; onChanged(); }
    }).catch(() => setIntake(null));
    api.storage().then(setStorage).catch(() => setStorage(null));
  }, [onChanged]);
  useEffect(() => {
    load();
    api.catalog().then((r) => setItems(r.datasets)).catch(() => setItems([]));
    const timer = window.setInterval(() => { if (document.visibilityState === "visible") load(); }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [load]);
  const targets = catalog.collections.map((c) => ({ title: collectionTitle(c, f.lang), dataset_id: c.id, version: c.version }));
  const directWaiting = (intake?.packages ?? []).filter(isDirectPublication);
  return (
    <div className="ws-stack">
      <div className="toolbar-row end">
        <button type="button" className="ghost-button outlined" onClick={() => setDialog("version")} disabled={!targets.length}><Upload size={16} aria-hidden /> {t("data.actions.upload_version")}</button>
        <div className="menu-anchor">
          <button type="button" className="ghost-button outlined" aria-expanded={exportOpen} aria-haspopup="menu" onClick={() => setExportOpen(!exportOpen)}>
            <Download size={16} aria-hidden /> {t("data.actions.export")}
          </button>
          {exportOpen && (
            <div className="menu" role="menu">
              <a role="menuitem" href={api.exportUrl("json")} download onClick={() => setExportOpen(false)}>JSON</a>
              <a role="menuitem" href={api.exportUrl("csv")} download onClick={() => setExportOpen(false)}>CSV</a>
            </div>
          )}
        </div>
        <button type="button" className="primary-button" onClick={() => setDialog("add")}><Plus size={16} aria-hidden /> {t("pages.data.add_dataset")}</button>
      </div>
      {error && <p className="form-error">{t(error)}</p>}
      {notice && <p className="form-ok">{notice}</p>}
      <StorageStrip status={storage} syncing={syncing} onSync={() => {
        setSyncing(true);
        api.storageSync().then(() => window.setTimeout(() => { load(); onChanged(); setSyncing(false); }, 3000))
          .catch((err) => { setError(errorKey(err)); setSyncing(false); });
      }} />
      <IntakeStrip intake={intake} items={items} onScan={() => void api.scanNow().then(() => window.setTimeout(load, 1500))}
        onRetry={(p) => void api.retryPackage(p.path).then(load).catch((err) => setError(errorKey(err)))} />
      {directWaiting.length > 0 && (
        <section className="panel notice-panel">
          <h3 className="group-title">{t("data.intake.state.AWAITING_DIRECT_PUBLICATION")}</h3>
          <p className="small-text">{t("data.intake.awaiting_direct_hint")}</p>
          <ul className="small-text mono">{directWaiting.map((p) => <li key={p.path}>{p.name}</li>)}</ul>
        </section>
      )}
      {dialog && (
        <PackageDialog mode={dialog} targets={targets} onClose={() => setDialog(null)}
          onSubmitted={() => { setDialog(null); setNotice(t("data.add.accepted")); window.setTimeout(load, 1000); }} />
      )}
    </div>
  );
}

/* ---------- sayfa ---------- */
export function DataPage() {
  const f = useDataFormat();
  const { t } = f;
  const project = useApp().activeProject?.name ?? "";
  const [params, setParams] = useSearchParams();
  const view = (VIEWS as readonly string[]).includes(params.get("view") ?? "") ? (params.get("view") as View) : "overview";
  const theme = params.get("theme") ?? "";
  const analysisParam = params.get("analysis") ?? "";
  const kind: CatalogKind = params.get("kind") === "derived" ? "derived" : "source";
  const { overview, catalog: rawCatalog, error, reload } = useCatalog();
  // Etiketler paylaşılan analiz envanterinden: yönetimde yapılan değişiklik kataloğu yeniden yüklemeden yansır.
  const inventory = useAnalyses();
  const catalog = useMemo(() => {
    if (!rawCatalog || !inventory) return rawCatalog;
    return { ...rawCatalog, collections: rawCatalog.collections.map((c) => ({
      ...c, analyses: inventory.definitions.filter((d) => d.collections.includes(c.id)).map((d) => d.id) })) };
  }, [rawCatalog, inventory]);
  const [intake, setIntake] = useState<IntakeStatus | null>(null);
  const [storage, setStorage] = useState<StorageStatus | null>(null);
  useEffect(() => {
    if (view !== "overview") return;
    api.intake().then(setIntake).catch(() => setIntake(null));
    api.storage().then(setStorage).catch(() => setStorage(null));
  }, [view]);
  const go = useCallback((v: View, th?: string, analysis?: string) =>
    setParams({ view: v, ...(th ? { theme: th } : {}), ...(analysis ? { analysis } : {}) }), [setParams]);
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
  function onTabKey(e: React.KeyboardEvent, i: number) {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    e.preventDefault();
    const next = (i + (e.key === "ArrowRight" ? 1 : VIEWS.length - 1)) % VIEWS.length;
    go(VIEWS[next]);
    tabRefs.current[next]?.focus();
  }
  return (
    <RequireProject>
      <PageHeader lead="THERMALIS" accent="DATA" subtitle={t("data.ws.subtitle", { project })} />
      <nav className="ws-tabs" role="tablist" aria-label={t("data.ws.views_label")}>
        {VIEWS.map((v, i) => {
          const Icon = VIEW_ICONS[v];
          return (
            <button key={v} ref={(el) => { tabRefs.current[i] = el; }} type="button" role="tab" id={`tab-${v}`} aria-selected={view === v}
              aria-controls={`panel-${v}`} tabIndex={view === v ? 0 : -1} className={view === v ? "active" : ""} onClick={() => go(v)} onKeyDown={(e) => onTabKey(e, i)}>
              <Icon size={16} aria-hidden /> {t(`data.ws.view.${v}`)}
            </button>
          );
        })}
      </nav>
      <div role="tabpanel" id={`panel-${view}`} aria-labelledby={`tab-${view}`}>
        {error && <p className="form-error">{t(error)}</p>}
        {!error && (!overview || !catalog) && <div className="panel skeleton-panel" aria-busy="true"><span className="cell-muted">{t("data.meta.loading")}</span></div>}
        {overview && catalog && catalog.collections.length === 0 && view !== "storage" && view !== "catalog" && (
          <div className="panel"><EmptyState icon={Layers} accent="var(--c-data)" title={t("pages.data.empty_title")} body={t("data.empty_body")} /></div>
        )}
        {overview && catalog && catalog.collections.length > 0 && view === "overview" && <OverviewView overview={overview} catalog={catalog} intake={intake} storage={storage} go={go} />}
        {/* Kaynak/Türetilmiş anahtarı kaynak koleksiyon olmasa da erişilebilir; kaynak boş durumu kendi panelinde gösterilir */}
        {catalog && view === "catalog" && (
          <CatalogView catalog={catalog} initialTheme={theme} initialAnalysis={analysisParam} kind={kind}
            onKind={(k) => setParams({ view: "catalog", ...(k === "derived" ? { kind: k } : {}), ...(theme ? { theme } : {}), ...(analysisParam ? { analysis: analysisParam } : {}) })} />
        )}
        {catalog && catalog.collections.length > 0 && view === "metadata" && <MetadataView catalog={catalog} />}
        {catalog && catalog.collections.length > 0 && view === "quality" && <QualityView catalog={catalog} />}
        {catalog && view === "storage" && <StorageView catalog={catalog} onChanged={reload} />}
      </div>
    </RequireProject>
  );
}
