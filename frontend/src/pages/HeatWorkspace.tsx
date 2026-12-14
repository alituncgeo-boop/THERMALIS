import { AlertTriangle, CheckCircle2, CircleDashed, Clock, Flame, Lock, Map as MapIcon, PlayCircle, RefreshCw, XCircle } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, ApiError, errorKey } from "../api";
import { EmptyState, StatusPill } from "../components/common";
import {
  checkpointState, codeKey, currentStale, ENTRY_STATES, GALLERY_PAGE, galleryView, JOB_STATES, LIMITATION_VERIFICATIONS, presentationMatches,
  presentationOutOfDate,
  progressFraction, PUBLICATION_MISMATCHES,
  PUBLICATION_STATES, publicationTone, STALE_CODES, type PublicationState,
  type HeatCheckpoint, type HeatJob, type HeatOverview, type HeatPlan, type HeatPresentation, type StaleReport,
} from "./heatModel";

const CITY = "istanbul";
const EXECUTIONS = ["initial", "update", "full", "resume"] as const;

function StateIcon({ state }: { state: ReturnType<typeof checkpointState> }) {
  if (state === "accepted" || state === "accepted_with_limitations") return <CheckCircle2 size={16} aria-hidden />;
  if (state === "candidate") return <Clock size={16} aria-hidden />;
  if (state === "unimplemented") return <Lock size={16} aria-hidden />;
  return <CircleDashed size={16} aria-hidden />;
}

export function HeatWorkspace({ accent }: { accent: string }) {
  const { t, i18n } = useTranslation();
  const [overview, setOverview] = useState<HeatOverview | null>(null);
  const [stale, setStale] = useState<StaleReport | null>(null);
  const [jobs, setJobs] = useState<HeatJob[]>([]);
  const [plan, setPlan] = useState<HeatPlan | null>(null);
  const [execution, setExecution] = useState<(typeof EXECUTIONS)[number]>("initial");
  const [confirm, setConfirm] = useState(false);
  const [canWrite, setCanWrite] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string>("CP01");
  const [presentation, setPresentation] = useState<HeatPresentation | null>(null);
  // Açık "Yenile" sunumu da yeniden ister (geçici hata sonrası kurtarma; Codex PR #35). Uzlaştırma okuması bunu artırmaz.
  const [presRetry, setPresRetry] = useState(0);

  const load = useCallback(async () => {
    try {
      const [o, s, j, sess] = await Promise.all([
        api.heatOverview(CITY), api.heatStale(CITY, true), api.heatJobs(CITY), api.session(),
      ]);
      setOverview(o); setStale(s); setJobs(j.jobs); setCanWrite(sess.verification_allowed); setError(null);
    } catch (e) {
      setError(errorKey(e));
    }
  }, []);

  useEffect(() => { void load(); }, [load]);
  // Sunum, seçili checkpoint'in GÜNCEL kabul girdisine bağlı kayıttan gelir (son üretim adayından değil; D-06).
  const selCp = overview?.checkpoints.find((c) => c.checkpoint === selected);
  const presKey = selCp?.capabilities?.presentation ? `${selected}:${selCp.current_entry ?? ""}` : null;
  const reconciled = useRef<string | null>(null);
  useEffect(() => {
    setPresentation(null);  // önceki girdinin sunumu yeni girdi altında bir an bile gösterilmez
    if (!presKey) return undefined;
    let live = true;
    api.heatCheckpointPresentation(CITY, selected)
      .then((p) => {
        if (!live) return;
        setPresentation(p);
        // Sunum farklı bir kabul girdisine bağlıysa genel bakış eskidir: bir kez yeniden oku (sonsuz döngü yok).
        const mark = `${presKey}>${p.entry_id ?? ""}`;
        if (presentationOutOfDate(p, selCp) && reconciled.current !== mark) {
          reconciled.current = mark;
          void load();
        }
      })
      .catch(() => { if (live) setPresentation(null); });
    return () => { live = false; };
    // selCp/load bilinçli olarak bağımlılık değil: yeniden okuma yalnız girdi anahtarı değişince tetiklenir.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [presKey, selected, presRetry]);
  const active = overview?.active_job ?? null;
  useEffect(() => {
    if (!active) return undefined;
    const id = window.setInterval(() => void load(), 4000);
    return () => window.clearInterval(id);
  }, [active, load]);

  const runPlan = async () => {
    try { setPlan(await api.heatPlan(CITY, execution)); setError(null); } catch (e) { setError(errorKey(e)); }
  };
  const start = async () => {
    try {
      await api.heatStartJob(CITY, execution, execution === "resume" ? plan?.resume_run_id ?? undefined : undefined);
      setConfirm(false); await load();
    } catch (e) { setError(errorKey(e)); }
  };
  const cancel = async (jobId: string) => {
    try { await api.heatCancelJob(CITY, jobId); await load(); } catch (e) { setError(errorKey(e)); }
  };

  if (!overview) {
    return (
      <div className="panel" style={{ "--accent": accent } as React.CSSProperties}>
        {error ? <p className="notice-warn"><AlertTriangle size={16} aria-hidden /> {t(error)}</p> : <p className="muted">{t("heat.loading")}</p>}
      </div>
    );
  }
  const cp = overview.checkpoints.find((c) => c.checkpoint === selected) ?? overview.checkpoints[0];
  const cpStale = (c: HeatCheckpoint) => currentStale(c, stale);
  const selStale = cpStale(cp);
  const fmtDate = (s: string | null | undefined) => (s ? new Date(s).toLocaleString(i18n.language === "tr" ? "tr-TR" : "en-GB") : "—");

  return (
    <div style={{ "--accent": accent } as React.CSSProperties}>
      {error && <p className="notice-warn" role="alert"><AlertTriangle size={16} aria-hidden /> {t(error)}</p>}
      <div className="panel">
        <div className="panel-head">
          <h2 className="panel-title"><Flame size={20} aria-hidden /> {t("heat.title", { city: "İstanbul" })}</h2>
          <button type="button" className="ghost-button" onClick={() => { setPresRetry((n) => n + 1); void load(); }}><RefreshCw size={14} aria-hidden /> {t("heat.refresh")}</button>
        </div>
        <p className="panel-lead">{t("heat.lead")}</p>
        <div className="chip-row">
          <span className="chip">{t("heat.registry_version", { version: overview.registry_version })}</span>
          <span className="chip">{t("heat.publication_authority", { state: t(`heat.publication_authority_state.${overview.publication.data_authority === "available" ? "available" : "unavailable"}`) })}</span>
          <span className="chip">{t(stale?.offline ? "heat.stale_offline" : "heat.stale_online")}</span>
        </div>
      </div>

      <div className="heat-grid">
        <div className="panel">
          <h3 className="panel-title">{t("heat.checkpoints")}</h3>
          <div className="table-scroll">
            <table className="data-table compact">
              <thead><tr><th>{t("heat.col_checkpoint")}</th><th>{t("heat.col_state")}</th><th>{t("heat.col_stale")}</th><th>{t("heat.col_publication")}</th></tr></thead>
              <tbody>
                {overview.checkpoints.map((c) => {
                  const st = checkpointState(c);
                  const sp = cpStale(c);
                  const spCell = !sp.evaluable
                    ? <span className="muted small">{t("heat.stale_not_evaluable")}</span>
                    : sp.products.length
                      ? <span className="badge badge-warn"><AlertTriangle size={12} aria-hidden /> {t("heat.stale_count", { count: sp.products.length })}</span>
                      : <span className="muted">—</span>;
                  return (
                    <tr key={c.checkpoint} tabIndex={0} className={c.checkpoint === cp.checkpoint ? "selected" : ""}
                      onClick={() => setSelected(c.checkpoint)} onKeyDown={(e) => { if (e.key === "Enter") setSelected(c.checkpoint); }}>
                      <td><strong>{c.checkpoint}</strong> <span className="muted small">{c.title}</span></td>
                      <td><span className="status-pill"><StateIcon state={st} /> {t(`heat.cp_state.${st}`)}</span></td>
                      <td>{c.status === "implemented" ? spCell : <span className="muted">—</span>}</td>
                      <td><PublicationBadge p={c.publication} /></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>

        <div className="panel">
          <h3 className="panel-title">{cp.checkpoint} · {cp.title}</h3>
          {cp.status !== "implemented" ? (
            <EmptyState icon={Lock} accent={accent} title={t("heat.unimplemented_title")} body={t("heat.unimplemented_body", { prereq: cp.prerequisites.join(", ") || "—" })} />
          ) : (
            <>
              <dl className="kv">
                <div className="kv-row"><dt>{t("heat.prerequisites")}</dt><dd>{cp.prerequisites.join(", ") || t("heat.none")}</dd></div>
                <div className="kv-row"><dt>{t("heat.execution_modes")}</dt><dd>{cp.execution_modes.length ? cp.execution_modes.map((m) => t(`heat.execution.${m}`)).join(" · ") : t("heat.execution_none")}</dd></div>
                <div className="kv-row"><dt>{t("heat.current_acceptance")}</dt><dd>{cp.current_entry ?? t("heat.none")}</dd></div>
              </dl>
              <PublicationDetail p={cp.publication} />
              {cp.owner_limitations && cp.owner_limitations.verification !== "no_decision" && (
                <details className="heat-limitations" style={{ marginTop: 14 }}>
                  <summary className="small">{t("heat.owner_limitations_title", { count: cp.owner_limitations.limitations.length })}
                    {" · "}<span className={cp.owner_limitations.verification === "verified" ? "muted" : "badge badge-warn"}>
                      {t(codeKey("heat.owner_limitations_verification", cp.owner_limitations.verification, LIMITATION_VERIFICATIONS))}</span></summary>
                  <ol className="small">{cp.owner_limitations.limitations.map((l, i) => <li key={i}>{l}</li>)}</ol>
                </details>
              )}
              <h4 className="small muted" style={{ marginTop: 18 }}>{t("heat.entries")}</h4>
              {cp.entries.length === 0 ? <p className="muted">{t("heat.no_entries")}</p> : (
                <table className="data-table compact">
                  <thead><tr><th>{t("heat.col_run")}</th><th>{t("heat.col_mode")}</th><th>{t("heat.col_state")}</th><th>{t("heat.col_decision")}</th></tr></thead>
                  <tbody>
                    {cp.entries.map((e) => (
                      <tr key={e.entry_id}>
                        <td><code>{e.run_id}</code></td>
                        <td>{t(`heat.mode.${e.production_mode === "production" ? "production" : "pilot"}`)}</td>
                        <td>{t(codeKey("heat.entry_state", e.state, ENTRY_STATES))}</td>
                        <td>{e.owner_decision ? `${e.owner_decision.decided_by} · ${e.owner_decision.decided_at?.slice(0, 10) ?? ""}` : "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              {!selStale.evaluable && <p className="muted small" style={{ marginTop: 18 }}>{t("heat.stale_not_evaluable_note")}</p>}
              {selStale.products.length > 0 && (
                <>
                  <h4 className="small muted" style={{ marginTop: 18 }}>{t("heat.stale_reasons")}</h4>
                  <ul className="heat-reasons">
                    {selStale.products.map((s) => (
                      <li key={`${cp.current_entry ?? ""}:${s.product}`}><code>{s.product}</code> — {s.codes.map((c) => t(codeKey("heat.stale_code", c, STALE_CODES))).join(", ")}</li>
                    ))}
                  </ul>
                  <p className="muted small">{t("heat.stale_note")}</p>
                </>
              )}
            </>
          )}
        </div>
      </div>

      {cp.status === "implemented" && cp.capabilities?.jobs && (
        <div className="heat-grid">
          <div className="panel">
            <h3 className="panel-title"><PlayCircle size={18} aria-hidden /> {t("heat.production_title")}</h3>
            <p className="panel-lead">{t("heat.production_lead")}</p>
            <div className="chip-row" role="radiogroup" aria-label={t("heat.execution_label")}>
              {EXECUTIONS.map((m) => (
                <button key={m} type="button" role="radio" aria-checked={execution === m}
                  className={execution === m ? "primary-button" : "ghost-button"} onClick={() => { setExecution(m); setPlan(null); }}>
                  {t(`heat.execution.${m}`)}
                </button>
              ))}
            </div>
            <p className="muted small">{t(`heat.execution_help.${execution}`)}</p>
            <div className="chip-row">
              <button type="button" className="ghost-button" onClick={() => void runPlan()}>{t("heat.check_plan")}</button>
            </div>
            {plan && (
              plan.status === "blocked" ? (
                <p className="notice-warn"><XCircle size={16} aria-hidden /> {t(errorKey(new ApiError(plan.error ?? "unknown")))}</p>
              ) : (
                <dl className="kv">
                  <div className="kv-row"><dt>{t("heat.plan_cp00")}</dt><dd><code>{plan.prerequisites?.cp00_run_id}</code></dd></div>
                  <div className="kv-row"><dt>{t("heat.plan_cp00_stale")}</dt><dd>{Object.keys(plan.prerequisites?.cp00_stale_products ?? {}).join(", ") || t("heat.none")}</dd></div>
                  <div className="kv-row"><dt>{t("heat.plan_reuse")}</dt><dd>{plan.reuse_runs?.length ? plan.reuse_runs.length : t("heat.none")}</dd></div>
                  {plan.resume_run_id && <div className="kv-row"><dt>{t("heat.plan_resume")}</dt><dd><code>{plan.resume_run_id}</code></dd></div>}
                  {plan.resume_stage && <div className="kv-row"><dt>{t("heat.plan_resume_stage")}</dt><dd>{t(`heat.resume_stage.${plan.resume_stage}`)}</dd></div>}
                  {plan.up_to_date && <div className="kv-row"><dt>{t("heat.plan_state")}</dt><dd>{t("heat.up_to_date")}</dd></div>}
                </dl>
              )
            )}
            <div className="heat-confirm">
              <label>
                <input type="checkbox" checked={confirm} disabled={!canWrite || plan?.status !== "ready"} onChange={(e) => setConfirm(e.target.checked)} />
                {" "}{t("heat.confirm_production")}
              </label>
              <button type="button" className="primary-button" disabled={!canWrite || !confirm || plan?.status !== "ready" || !!active || !!plan?.up_to_date}
                onClick={() => void start()}>{t("heat.start")}</button>
              {!canWrite && <p className="muted small">{t("heat.write_requires_session")}</p>}
            </div>
          </div>

          <div className="panel">
            <h3 className="panel-title"><Clock size={18} aria-hidden /> {t("heat.jobs")}</h3>
            {jobs.length === 0 ? <p className="muted">{t("heat.no_jobs")}</p> : (
              <table className="data-table compact">
                <thead><tr><th>{t("heat.col_job")}</th><th>{t("heat.col_state")}</th><th>{t("heat.col_progress")}</th><th /></tr></thead>
                <tbody>
                  {jobs.map((j) => {
                    const f = progressFraction(j);
                    return (
                      <tr key={j.job_id}>
                        <td><code>{j.job_id}</code><div className="muted small">{fmtDate(j.created_at)}</div></td>
                        <td>{t(codeKey("heat.job_state", j.state, JOB_STATES))}{j.error && <div className="muted small">{t(errorKey(new ApiError(j.error.code)))} <code>{j.error.code}</code></div>}</td>
                        <td>{j.progress?.stage ?? "—"}{f != null && <progress max={1} value={f} aria-label={t("heat.col_progress")} />}</td>
                        <td>{(j.state === "running" || j.state === "queued") && canWrite && (
                          <button type="button" className="ghost-button" onClick={() => void cancel(j.job_id)}>{t("heat.cancel")}</button>)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
        </div>
      )}

      {cp.status === "implemented" && cp.capabilities?.presentation && (
        <div className="panel">
          <h3 className="panel-title"><MapIcon size={18} aria-hidden /> {t("heat.maps_title")}</h3>
          {!presentation || !presentationMatches(presentation, cp) ? (
            <EmptyState icon={MapIcon} accent={accent} title={t("heat.maps_empty_title")} body={t("heat.maps_empty_body")} />
          ) : (
            <>
              <p className="muted small">{t("heat.maps_bound_to", { entry: presentation.entry_id ?? "—", presentation: presentation.presentation_id ?? "—" })}</p>
              <div className="chip-row">
                <StatusPill label={t("heat.map_count", { count: presentation.maps?.length ?? 0 })} />
                {presentation.record?.normalization && <StatusPill label={t("heat.normalization_status", { status: presentation.record.normalization.status })} />}
                {presentation.record?.compositions && <StatusPill label={t("heat.compositions", { count: presentation.record.compositions.principal_compositions })} />}
              </div>
              <MapGallery key={`${presentation.entry_id ?? ""}:${presentation.presentation_id ?? ""}`} presentation={presentation}
                checkpoint={cp.checkpoint} locale={i18n.language === "tr" ? "tr" : "en"} />
            </>
          )}
        </div>
      )}
    </div>
  );
}

// PKG-05: önizlemeler sayfa sayfa (GALLERY_PAGE) istenir; dil değişince yalnız gösterilenler yeniden istenir.
function MapGallery({ presentation, checkpoint, locale }: { presentation: HeatPresentation; checkpoint: string; locale: "tr" | "en" }) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState(GALLERY_PAGE);
  const view = galleryView(presentation.maps ?? [], query, limit);
  return (
    <>
      <div className="toolbar-row">
        <label className="small">
          {t("heat.maps_filter")}{" "}
          <input type="search" value={query} onChange={(e) => { setQuery(e.target.value); setLimit(GALLERY_PAGE); }} />
        </label>
        <span className="muted small">{t("heat.maps_showing", { shown: view.items.length, matched: view.matched, total: view.total })}</span>
      </div>
      <div className="heat-gallery">
        {view.items.map((m) => (
          <figure key={m.map_id}>
            <img loading="lazy" decoding="async" alt={m.map_id}
              src={api.heatCheckpointPreviewUrl(CITY, checkpoint, presentation.run_id ?? "", presentation.presentation_id ?? "", m.map_id, locale)} />
            <figcaption className="small muted">
              {m.map_id}
              {m.qa_status && <> · <span className={m.qa_status === "FAIL" ? "badge badge-warn" : ""}>{t("heat.map_qa", { status: m.qa_status })}</span></>}
            </figcaption>
          </figure>
        ))}
      </div>
      {view.remaining > 0 && (
        <button type="button" className="ghost-button" onClick={() => setLimit((n) => n + GALLERY_PAGE)}>
          {t("heat.maps_show_more", { count: Math.min(GALLERY_PAGE, view.remaining) })}
        </button>
      )}
    </>
  );
}

function PublicationBadge({ p }: { p: PublicationState | undefined }) {
  const { t } = useTranslation();
  if (!p || p.state === "no_accepted_result") return <span className="muted">—</span>;
  const tone = publicationTone(p);
  const label = t(codeKey("heat.publication_state", p.state, PUBLICATION_STATES));
  const ver = p.release?.version ? ` · ${p.release.version}` : "";
  return tone === "warn"
    ? <span className="badge badge-warn"><AlertTriangle size={12} aria-hidden /> {label}{ver}</span>
    : <span className={tone === "ok" ? "badge" : "muted"}>{label}{ver}</span>;
}

/** Yayın ayrıntısı: bilimsel kabul ≠ yayın kaydı ≠ sürüm durumu; çelişkiler gerekçeleriyle gösterilir. */
function PublicationDetail({ p }: { p: PublicationState | undefined }) {
  const { t, i18n } = useTranslation();
  if (!p || p.state === "no_accepted_result") return null;
  const when = p.release?.committed_at ?? p.records[0]?.published_at ?? null;
  return (
    <>
      <h4 className="small muted" style={{ marginTop: 18 }}>{t("heat.publication_title")}</h4>
      <dl className="kv">
        <div className="kv-row"><dt>{t("heat.col_state")}</dt><dd><PublicationBadge p={p} /></dd></div>
        {p.release && <div className="kv-row"><dt>{t("heat.publication_release", { version: p.release.version })}</dt><dd><code>{p.release.dataset_id}</code></dd></div>}
        {when && <div className="kv-row"><dt>{t("heat.publication_published_at")}</dt><dd>{new Date(when).toLocaleString(i18n.language === "tr" ? "tr-TR" : "en-GB")}</dd></div>}
        {p.release?.access_class && <div className="kv-row"><dt>{t("heat.publication_access_class")}</dt><dd>{p.release.access_class}</dd></div>}
        {p.release && <div className="kv-row"><dt>{t("heat.publication_input")}</dt><dd>{p.release.authorized_input
          ? t("heat.publication_input_yes", { count: p.release.restriction_gates }) : t("heat.publication_input_no")}</dd></div>}
        {p.publication_status_at_registration && <div className="kv-row"><dt>{t("heat.publication_at_registration")}</dt><dd><code>{p.publication_status_at_registration}</code></dd></div>}
      </dl>
      {p.mismatches.length > 0 && (
        <>
          <p className="small muted">{t("heat.publication_mismatches")}</p>
          <ul className="heat-reasons">{p.mismatches.map((m) => <li key={m}>{t(codeKey("heat.publication_mismatch", m, PUBLICATION_MISMATCHES))}</li>)}</ul>
        </>
      )}
    </>
  );
}