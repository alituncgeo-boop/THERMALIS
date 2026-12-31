import { Check, ChevronDown, ChevronUp, Cloud, CloudOff, Copy, HardDrive, Lock, RefreshCw, X } from "lucide-react";
import { useMemo, useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { api, errorKey, type CatalogItem, type IntakePackage, type IntakeStatus, type StorageLocation, type StorageStatus, type TemporalEntry } from "../api";
import { connectionTone, formatBytes, intakeBuckets, isMissing, percent } from "./dataModel";

const RETRYABLE = ["BLOCKED", "ADAPTER_REQUIRED", "FAILED"];
// Çevirisi tam açıklama olan kodlar: ham ayrıntı yalnız ipucunda (kanıt taşıyan kodlarda ikinci satırda kalır).
const SELF_EXPLANATORY = ["ARCHIVE", "ALREADY_REGISTERED", "STABILITY_CHECK", "VALIDATING", "INGESTING", "RETRY_REQUESTED", "INTERRUPTED"];
/** ADAPTER_REQUIRED durumundaki paketlerden doğrudan yayınla desteklenenler (bağdaştırıcı eksik DEĞİL). */
export const DIRECT_PUBLICATION_CODES = ["raster_collection_direct_publication", "source_bundle_direct_publication", "DIRECT_PUBLICATION"];

export function isDirectPublication(p: Pick<IntakePackage, "state" | "reason_code">): boolean {
  return p.state === "ADAPTER_REQUIRED" && DIRECT_PUBLICATION_CODES.includes(p.reason_code ?? "");
}

/* ---------- ortak biçimlendirme ---------- */
export function useDataFormat() {
  const { t, i18n } = useTranslation();
  const lang = (i18n.language === "tr" ? "tr" : "en") as "tr" | "en";
  const locale = lang === "tr" ? "tr-TR" : "en-GB";
  return useMemo(() => {
    const unknown = t("data.value.unknown");
    const notProvided = t("data.value.not_provided");
    const number = (n: number | null | undefined, digits = 0) =>
      isMissing(n) ? unknown : (n as number).toLocaleString(locale, { maximumFractionDigits: digits });
    const date = (iso: string | null | undefined) =>
      isMissing(iso) ? unknown : new Date(iso as string).toLocaleString(locale, { dateStyle: "medium", timeStyle: "short" });
    const shortDate = (iso: string | null | undefined) =>
      isMissing(iso) ? unknown : new Date(iso as string).toLocaleDateString(locale, { dateStyle: "medium" });
    const text = (v: unknown, fallback = notProvided) => (isMissing(v) ? fallback : String(v));
    const title = (item: Pick<CatalogItem, "place" | "layer_name">) => {
      const layer = t(`data.layer_name.${item.layer_name}`, { defaultValue: item.layer_name });
      return item.place ? t("data.title_pattern", { place: item.place, layer }) : layer;
    };
    const category = (c: string | null) => (c ? t(`data.dataset_category.${c}`, { defaultValue: c }) : notProvided);
    const temporalEntry = (e: TemporalEntry) => {
      const kind = t(`data.temporal.kind.${e.kind}`, { defaultValue: e.kind });
      if (e.status === "UNKNOWN" || (isMissing(e.start_value) && isMissing(e.end_value))) return t("data.temporal.entry_unknown", { kind });
      const span = e.end_value && e.end_value !== e.start_value ? `${e.start_value ?? "?"} – ${e.end_value}` : String(e.start_value ?? e.end_value);
      return t("data.temporal.entry", { kind, span });
    };
    const temporal = (tc: CatalogItem["temporal"]) => {
      // Açık zaman girdisi (gözlem dönemi, edinim, demografik referans yılı …) varsa o gösterilir; yoksa eski özet.
      const known = (tc.entries ?? []).filter((e) => e.status !== "UNKNOWN" && e.kind !== "validity_period");
      if (known.length && (!tc.currency_year || known.some((e) => e.kind !== "source_reference_date"))) {
        return known.filter((e) => e.kind !== "source_reference_date" || known.length === 1).map(temporalEntry).join(" · ");
      }
      if (tc.state === "unknown" || !tc.currency_year) return notProvided;
      const range = tc.valid_from && tc.valid_to ? `${tc.valid_from} – ${tc.valid_to}` : t("data.temporal.range_not_provided");
      return t("data.temporal.currency", { year: tc.currency_year, range });
    };
    const extent = (e: CatalogItem["spatial_extent"]) =>
      e ? t("data.extent", { minx: number(e.minx), maxx: number(e.maxx), miny: number(e.miny), maxy: number(e.maxy), crs: e.crs ?? unknown }) : unknown;
    const bytes = (n: number | null | undefined) => formatBytes(n, locale) ?? unknown;  // ondalık (GB = 10⁹ B)
    const bytesIec = (n: number | null | undefined) => formatBytes(n, locale, "iec") ?? unknown;  // ikili (GiB = 2³⁰ B)
    return { t, lang, locale, unknown, notProvided, number, date, shortDate, text, title, category, temporal, temporalEntry, extent, bytes, bytesIec };
  }, [t, locale, lang]);
}

export function QualityPill({ status }: { status: string | null }) {
  const { t } = useTranslation();
  const s = status ?? "UNKNOWN";
  return <span className={`quality-pill q-${s.toLowerCase()}`}>{t(`data.quality.${s}`, { defaultValue: s })}</span>;
}

export function AccessBadge({ access }: { access: string | null }) {
  const { t } = useTranslation();
  if (access === "RESTRICTED") return <span className="badge badge-warn"><Lock size={12} aria-hidden /> {t("data.access.RESTRICTED")}</span>;
  return <span className="badge">{t(`data.access.${access ?? "UNKNOWN"}`, { defaultValue: access ?? "" })}</span>;
}

function StateBadge({ p }: { p: IntakePackage }) {
  const { t } = useTranslation();
  // Durum kodu korunur; doğrudan yayınla desteklenen paketler "bağdaştırıcı gerekli" olarak GÖSTERİLMEZ.
  const label = isDirectPublication(p) ? t("data.intake.state.AWAITING_DIRECT_PUBLICATION") : t(`data.intake.state.${p.state}`, { defaultValue: p.state });
  const cls = isDirectPublication(p) ? "st-awaiting_direct_publication" : `st-${p.state.toLowerCase()}`;
  return <span className={`state-badge ${cls}`} title={p.state}>{label}</span>;
}

/** Sürümün depolama yeri: yerel veya bulut (yalnız doğrulanmış commit işareti olan bulut kayıtları katalogdadır). */
export function StorageBadge({ storage }: { storage?: StorageLocation | null }) {
  const { t } = useTranslation();
  const cloud = storage?.backend === "r2";
  return (
    <span className={`badge ${cloud ? "badge-cloud" : ""}`} title={cloud ? t("data.storage.location_r2", { bucket: storage?.bucket ?? "—" }) : t("data.storage.location_local")}>
      {cloud ? <Cloud size={12} aria-hidden /> : <HardDrive size={12} aria-hidden />} {t(cloud ? "data.storage.backend.r2" : "data.storage.backend.local")}
    </span>
  );
}

/** Uzun kimlik: tek satır, gerekirse kısaltılır; tam değer ipucunda ve kopyalanabilir. */
export function IdLine({ value, className = "" }: { value: string; className?: string }) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      /* pano erişimi yoksa sessizce geç: değer zaten seçilebilir */
    }
  }
  return (
    <div className={`id-line ${className}`}>
      <span className="mono ellipsis" title={value}>{value}</span>
      <button type="button" className="icon-button tiny" onClick={() => void copy()} title={t("data.detail.copy_id")} aria-label={t("data.detail.copy_id")}>
        {copied ? <Check size={13} /> : <Copy size={13} />}
      </button>
    </div>
  );
}

export function Metric({ label, value, tone, hint }: { label: string; value: ReactNode; tone?: "warn" | "bad" | "muted" | "ok"; hint?: string }) {
  return (
    <div className={`metric ${tone ?? ""}`} title={hint}>
      <span className="metric-value">{value}</span>
      <span className="metric-label">{label}</span>
    </div>
  );
}

/* ---------- depolama durumu (bulut + yerel çalışma ortamı + önbellek) ---------- */
export function StorageStrip({ status, onSync, syncing }: { status: StorageStatus | null; onSync: () => void; syncing: boolean }) {
  const f = useDataFormat();
  const { t } = f;
  if (!status) return null;
  const c = status.cloud;
  const conn = !c.configured ? "not_configured" : !c.intake_enabled ? "disabled" : c.connection ?? "pending";
  const tone = connectionTone(conn);
  const cacheShare = percent(status.cache.usage_bytes, status.cache.max_bytes);
  return (
    <section className="panel intake-strip storage-strip" aria-label={t("data.storage.title")}>
      <div className="intake-row">
        <div className="intake-source">
          {tone === "bad" || tone === "warn" ? <CloudOff size={18} aria-hidden /> : <Cloud size={18} aria-hidden />}
          <div className="intake-source-text">
            <span className="intake-title">{t("data.storage.authoritative_title")}</span>
            <span className="cell-muted">
              <span className={`conn conn-${tone}`}>{t(`data.storage.connection.${conn}`, { defaultValue: conn })}</span>
              {" · "}{t("data.storage.provider_line", { provider: t(`data.storage.provider.${c.provider}`, { defaultValue: c.provider }), bucket: c.bucket ?? "—" })}
            </span>
            {c.last_error && <span className="form-error small-text">{t(`data.storage.error.${c.last_error}`, { defaultValue: c.last_error })}</span>}
          </div>
        </div>
        <div className="metrics">
          <Metric label={t("data.storage.cloud_datasets")} value={f.number(status.catalog.cloud_release_count)} tone={status.catalog.cloud_release_count ? undefined : "muted"} />
          <Metric label={t("data.storage.published_volume")} value={<>{f.bytes(status.catalog.committed_bytes)}*</>}
            hint={`${t("data.storage.catalog_derived_note")} = ${f.bytesIec(status.catalog.committed_bytes)}`} />
          <Metric label={t("data.storage.local_cache")} value={<>{f.bytes(status.cache.usage_bytes)} / {f.bytes(status.cache.max_bytes)}</>}
            hint={t("data.storage.cache_hint", { limit: f.bytesIec(status.cache.max_bytes), share: cacheShare ?? "—" })} />
        </div>
        <div className="intake-actions">
          <button type="button" className="ghost-button small-button" onClick={onSync} disabled={!c.configured || !c.intake_enabled || syncing}
            title={c.intake_enabled ? t("data.storage.sync_now") : t("data.storage.sync_disabled")}>
            <RefreshCw size={14} aria-hidden /> {t("data.storage.sync_now")}
          </button>
        </div>
      </div>
      <div className="intake-footnote cell-muted">
        {t("data.storage.last_sync", { at: status.catalog.last_sync_success_at ? f.date(status.catalog.last_sync_success_at) : t("data.storage.never") })}
        {" · "}{t("data.storage.credentials_line", {
          uploader: t(status.cloud.credentials.uploader ? "data.storage.present" : "data.storage.absent"),
          publisher: t(status.cloud.credentials.publisher ? "data.storage.present" : "data.storage.absent"),
        })}
        {" · "}* {t("data.storage.catalog_derived_note")}
        {status.catalog.last_sync_problems.length > 0 && (
          <div className="form-error small-text">{t("data.storage.sync_problems", { count: status.catalog.last_sync_problems.length })}</div>
        )}
      </div>
      <div className="storage-explain">
        <div><strong>{t("data.storage.explain.cloud_title")}</strong><p>{t("data.storage.explain.cloud_body")}</p></div>
        <div>
          <strong>{t("data.storage.explain.local_title")}</strong>
          <p>{t("data.storage.explain.local_body", { backend: t(`data.storage.backend.${status.active_backend}`, { defaultValue: status.active_backend }) })}</p>
        </div>
        <div><strong>{t("data.storage.explain.cache_title")}</strong><p>{t("data.storage.explain.cache_body")}</p></div>
      </div>
    </section>
  );
}

/* ---------- veri kabul (izleyici ve paket durumları) ---------- */
export function IntakeStrip({ intake, items, onScan, onRetry }: { intake: IntakeStatus | null; items: { registered_at: string | null }[]; onScan: () => void; onRetry: (p: IntakePackage) => void }) {
  const f = useDataFormat();
  const { t } = f;
  const [open, setOpen] = useState(false);
  const counts = intake?.counts ?? {};
  const b = intakeBuckets(counts);
  const w = intake?.watcher;
  const visible = (intake?.packages ?? []).filter((p) => p.present !== false);
  const direct = visible.filter(isDirectPublication).length;
  const adapterMissing = Math.max(0, b.adapterRequired - direct);
  const folder = w?.incoming ?? "";
  const watchState = !w ? "unknown" : !w.enabled ? "off" : w.last_result && w.last_result !== "ok" ? "warn" : "on";

  return (
    <section className="panel intake-strip" aria-label={t("data.intake.title")}>
      <div className="intake-row">
        <div className="intake-source">
          <span className={`watch-dot w-${watchState}`} aria-hidden />
          <div className="intake-source-text">
            <span className="intake-title">{t("data.intake.title")}</span>
            <span className="cell-muted ellipsis" title={folder}>
              {!w ? f.unknown : !w.enabled ? t("data.intake.watch_off") : t("data.intake.watching", { folder: folder.split(/[\\/]/).filter(Boolean).pop() ?? folder, seconds: w.interval_seconds })}
              {w?.last_scan_finished && ` · ${t("data.intake.last_scan", { at: f.date(w.last_scan_finished) })}`}
            </span>
            {w?.last_result && w.last_result !== "ok" && (
              <span className="form-error small-text">{t(`data.intake.result.${w.last_result}`, { defaultValue: w.last_result })}</span>
            )}
            {w?.lock && (w.last_result === "stale_lock" || w.last_result === "busy") && (
              <span className="cell-muted small-text" role="note">
                {t(w.last_result === "stale_lock" ? "data.intake.stale_lock_detail" : "data.intake.busy_detail",
                  { pid: w.lock.pid ?? "—", at: w.lock.started_at ? f.date(w.lock.started_at) : "—" })}
              </span>
            )}
          </div>
        </div>
        <div className="metrics">
          <Metric label={t("data.intake.stat.packages")} value={f.number(visible.length)} />
          <Metric label={t("data.intake.stat.in_progress")} value={f.number(b.inProgress)} tone={b.inProgress ? undefined : "muted"} />
          <Metric label={t("data.intake.stat.waiting")} value={f.number(b.waiting)} tone={b.waiting ? undefined : "muted"} />
          <Metric label={t("data.intake.stat.awaiting_direct")} value={f.number(direct)} tone={direct ? undefined : "muted"} hint={t("data.intake.awaiting_direct_hint")} />
          <Metric label={t("data.intake.stat.adapter_required")} value={f.number(adapterMissing)} tone={adapterMissing ? "warn" : "muted"} />
          <Metric label={t("data.intake.stat.failed")} value={f.number(b.failed)} tone={b.failed ? "bad" : "muted"} />
        </div>
        <div className="intake-actions">
          <button type="button" className="ghost-button small-button" onClick={onScan} disabled={!w?.enabled} title={t("data.intake.scan_now")}>
            <RefreshCw size={14} aria-hidden /> {t("data.intake.scan_now")}
          </button>
          <button type="button" className="ghost-button small-button" onClick={() => setOpen(!open)} aria-expanded={open} disabled={!visible.length}>
            {open ? <ChevronUp size={14} aria-hidden /> : <ChevronDown size={14} aria-hidden />} {t("data.intake.details", { count: visible.length })}
          </button>
        </div>
      </div>
      <div className="intake-footnote cell-muted">
        {t("data.intake.registered_line", { count: items.length })}
        {b.ignored > 0 && <> · {t("data.intake.ignored_line", { count: b.ignored })}</>}
      </div>
      {open && (
        <div className="table-scroll intake-details">
          <table className="data-table compact intake-table">
            <thead>
              <tr>
                <th>{t("data.intake.col.package")}</th>
                <th>{t("data.intake.col.state")}</th>
                <th>{t("data.intake.col.dataset")}</th>
                <th>{t("data.intake.col.detail")}</th>
                <th>{t("data.intake.col.updated")}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {visible.map((p) => (
                <tr key={p.path}>
                  <td className="mono small-cell" title={p.source === "cloud" ? undefined : p.path}>
                    {p.name}
                    {p.source === "manual" && <span className="cell-muted"> · {t("data.intake.manual")}</span>}
                    {p.source === "cloud" && <span className="cell-muted"> · <Cloud size={11} aria-hidden /> {t("data.intake.cloud")}</span>}
                  </td>
                  <td>
                    <StateBadge p={p} />
                    {p.reason_code === "DOWNLOADING" && percent(p.bytes_done, p.bytes_total) !== null && (
                      <div className="meter thin" role="img" aria-label={`${percent(p.bytes_done, p.bytes_total)}%`}>
                        <span style={{ width: `${percent(p.bytes_done, p.bytes_total)}%` }} />
                      </div>
                    )}
                  </td>
                  <td className="mono small-cell">{p.dataset_id ? `${p.dataset_id} ${p.version ?? ""}` : "—"}</td>
                  <td className="small-cell" title={p.reason || undefined}>
                    {p.reason_code ? t(`data.intake.reason.${p.reason_code}`, { defaultValue: p.reason_code }) : !p.reason && "—"}
                    {p.reason && !SELF_EXPLANATORY.includes(p.reason_code ?? "") && <div className="cell-muted">{p.reason}</div>}
                    {p.user_decision && <div className="cell-muted">{p.user_decision}</div>}
                    {p.support_gap_path && <div className="cell-muted mono">{p.support_gap_path}</div>}
                  </td>
                  <td className="small-cell">{f.date(p.updated_at)}</td>
                  <td>{RETRYABLE.includes(p.state) && !isDirectPublication(p) && p.item_id && <button type="button" className="ghost-button small-button" onClick={() => onRetry(p)}>{t("data.intake.retry")}</button>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

/* ---------- elle ekleme / yeni sürüm ---------- */
export interface VersionTarget { title: string; dataset_id: string; version: string }

export function PackageDialog({ mode, targets, onClose, onSubmitted }: { mode: "add" | "version"; targets: VersionTarget[]; onClose: () => void; onSubmitted: () => void }) {
  const { t } = useTranslation();
  const [path, setPath] = useState("");
  const [target, setTarget] = useState(targets[0]?.dataset_id ?? "");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const chosen = targets.find((x) => x.dataset_id === target);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.submitPackage(path.trim(), mode === "version" ? chosen?.dataset_id : undefined);
      onSubmitted();
    } catch (err) {
      setError(errorKey(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="dialog-backdrop" role="presentation" onClick={onClose}>
      <form className="dialog" role="dialog" aria-modal="true" aria-labelledby="package-dialog-title" onClick={(e) => e.stopPropagation()} onSubmit={submit}>
        <div className="dialog-header">
          <h2 id="package-dialog-title">{mode === "add" ? t("data.add.title") : t("data.add.version_title")}</h2>
          <button type="button" className="icon-button" onClick={onClose} aria-label={t("common.cancel")}><X size={16} /></button>
        </div>
        {mode === "version" && (
          <label className="field">
            {t("data.add.target_label")}
            <select className="select-box" value={target} onChange={(e) => setTarget(e.target.value)}>
              {targets.map((x) => <option key={x.dataset_id} value={x.dataset_id}>{x.title} · {x.version}</option>)}
            </select>
            {chosen && <span className="cell-muted mono small-text">{chosen.dataset_id}</span>}
          </label>
        )}
        <p className="muted small-gap">{t("data.add.help")}</p>
        <label className="field">
          {t("data.add.path_label")}
          <input value={path} onChange={(e) => setPath(e.target.value)} placeholder={t("data.add.path_placeholder")} spellCheck={false} autoFocus />
        </label>
        <p className="muted small">{t("data.add.drop_hint")}</p>
        {error && <p className="form-error">{t(error)}</p>}
        <div className="dialog-actions">
          <button type="button" className="ghost-button" onClick={onClose}>{t("common.cancel")}</button>
          <button type="submit" className="primary-button" disabled={!path.trim() || busy || (mode === "version" && !chosen)}>{t("data.add.submit")}</button>
        </div>
      </form>
    </div>
  );
}
