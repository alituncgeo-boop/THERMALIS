import Cp03View from "./Cp03View";
import Cp04Review from "./Cp04Review";
import AtlasGallery from "./AtlasGallery";
import { atlasUrl, type AtlasListing } from "./atlasModel";
import ReleaseArchive, { SingleFigure } from "./ReleaseArchive";
import { mapLabel, type ReleaseCategory } from "./releaseModel";
import { AlertTriangle, CheckCircle2, CircleDashed, Clock, Flame, Lock, Map as MapIcon, PlayCircle, RefreshCw, XCircle } from "lucide-react";
import { useCallback, useEffect, useState, useRef } from "react";
import { useTranslation } from "react-i18next";
import { api, ApiError, errorKey } from "../api";
import { EmptyState, StatusPill } from "../components/common";
import {
  checkpointState, checkpointStale, codeKey, ENTRY_STATES, JOB_STATES, progressFraction, STALE_CODES, staleProducts, splitLegacyPresentation, heatStatusScope, mergePreliminaryStatus, verifiedStatus, readVerifiedStatusSnapshot, saveVerifiedStatusSnapshot, statusRecheckDelay,
  type HeatCheckpoint, type HeatJob, type HeatOverview, type HeatPlan, type HeatPresentation, type StaleReport,
} from "./heatModel";

const CITY = "istanbul";
const EXECUTIONS = ["initial", "update", "full", "resume"] as const;
const NO_SHEETS: ReleaseCategory[] = ["atlas_sheet"];   // eski paftalar: yeni atlas hazırsa aktif listede gösterilmez
const ATLAS_CPS = ["CP01", "CP02", "CP03", "CP04", "CP06"];

function StateIcon({ state }: { state: ReturnType<typeof checkpointState> }) {
  if (state === "accepted" || state === "accepted_with_limitations") return <CheckCircle2 size={16} aria-hidden />;
  if (state === "candidate") return <Clock size={16} aria-hidden />;
  if (state === "unimplemented") return <Lock size={16} aria-hidden />;
  return <CircleDashed size={16} aria-hidden />;
}

export function HeatWorkspace({ accent }: { accent: string }) {
  const { t, i18n } = useTranslation();
  const lastScope = useRef<string | null>(null);
  const loadSequence = useRef(0);
  const [overview, setOverview] = useState<HeatOverview | null>(null);
  const [stale, setStale] = useState<StaleReport | null>(null);
  const [onlineRefresh, setOnlineRefresh] = useState(0);
  const [onlineChecking, setOnlineChecking] = useState(true);
  const [onlineFailed, setOnlineFailed] = useState(false);
  const [verifiedAt, setVerifiedAt] = useState<number | null>(null);
  const [restoredSnapshot, setRestoredSnapshot] = useState(false);
  const [jobs, setJobs] = useState<HeatJob[]>([]);
  const [plan, setPlan] = useState<HeatPlan | null>(null);
  const [execution, setExecution] = useState<(typeof EXECUTIONS)[number]>("initial");
  const [confirm, setConfirm] = useState(false);
  const [canWrite, setCanWrite] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string>("CP01");
  const [presentation, setPresentation] = useState<HeatPresentation | null>(null);
  const [presRun, setPresRun] = useState<string | null>(null);
  const [atlasSel, setAtlasSel] = useState("");
  const [atlasLocSel, setAtlasLocSel] = useState<"" | "tr" | "en">("");
  const [cp01Atlas, setCp01Atlas] = useState<AtlasListing | null | undefined>(undefined);
  const [atlasReady, setAtlasReady] = useState(false);
  const [atlasAccepted, setAtlasAccepted] = useState(false);
  const onAtlas = useCallback((ready: boolean, accepted: boolean) => { setAtlasReady(ready); setAtlasAccepted(accepted); }, []);

  const load = useCallback(async () => {
    const sequence = ++loadSequence.current;
    try {
      const [o, j, sess] = await Promise.all([
        api.heatOverview(CITY), api.heatJobs(CITY), api.session(),
      ]);
      if (sequence !== loadSequence.current) return;
      const scope = heatStatusScope(o);
      const sameScope = lastScope.current === scope;
      lastScope.current = scope;
      if (!sameScope) {
        setCp01Atlas(undefined);
        const snapshot = readVerifiedStatusSnapshot(window.sessionStorage, CITY, scope);
        setOnlineChecking(true); setOnlineFailed(false);
        setVerifiedAt(snapshot?.checkedAt ?? null); setRestoredSnapshot(!!snapshot);
        setStale(snapshot?.report ?? null);
      }
      setOverview(o); setJobs(j.jobs); setCanWrite(sess.verification_allowed); setError(null);
      // Preliminary diagnostics must never block hydration of an already verified snapshot.
      if (!sameScope) void api.heatStale(CITY, true).then(s => {
        if (lastScope.current === scope) setStale(previous => mergePreliminaryStatus(previous, s, true));
      }).catch(() => {});
      const cp01 = o.checkpoints.find((c) => c.checkpoint === "CP01");
      const prod = cp01?.entries.filter((e) => e.production_mode === "production") ?? [];
      const run = prod.length ? prod[prod.length - 1].run_id : null;
      setPresRun(run);
      const pres = run ? await api.heatPresentation(CITY, run) : null;
      if (sequence === loadSequence.current) setPresentation(pres);
    } catch (e) {
      if (sequence === loadSequence.current) setError(errorKey(e));
    }
  }, []);

  useEffect(() => { void load(); }, [load]);
  // Fetch online DATA-dependent state separately so a slow catalogue query never blocks the first render.
  const onlineScope = overview ? heatStatusScope(overview) : null;
  useEffect(() => {
    if (!onlineScope) return;
    let cancelled = false;
    setOnlineChecking(true); setOnlineFailed(false);
    const cached = readVerifiedStatusSnapshot(window.sessionStorage, CITY, onlineScope);
    const delay = statusRecheckDelay(cached, onlineRefresh > 0);
    const timer = window.setTimeout(() => {
      void api.heatStale(CITY, false).then(s => {
        if (!cancelled) {
          if (s.offline) setOnlineFailed(true);
          else {
            const checkedAt = Date.now();
            saveVerifiedStatusSnapshot(window.sessionStorage, CITY, onlineScope, s, checkedAt);
            setStale(s); setVerifiedAt(checkedAt); setRestoredSnapshot(false);
          }
          setOnlineChecking(false);
        }
      }).catch(() => { if (!cancelled) { setOnlineChecking(false); setOnlineFailed(true); } });
    }, delay);
    const ac = new AbortController();
    void fetch(atlasUrl("CP01"), { credentials: "same-origin", cache: "no-store", signal: ac.signal })
      .then(r => { if (!r.ok) throw Error("atlas"); return r.json() as Promise<AtlasListing>; })
      .then(x => { if (!cancelled) setCp01Atlas(x); }).catch(() => { if (!cancelled) setCp01Atlas(null); });
    return () => { cancelled = true; window.clearTimeout(timer); ac.abort(); };
  }, [onlineScope, onlineRefresh]);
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
  const cpState = checkpointState(cp);
  const acceptedNoRunner = cp.status !== "implemented" && (cpState === "accepted" || cpState === "accepted_with_limitations");
  const atlasMaps = (presentation?.maps ?? []).slice().sort((a, b) => (a.item ?? "").localeCompare(b.item ?? "") || a.map_id.localeCompare(b.map_id));
  const atlasItems = Array.from(new Set(atlasMaps.map((m) => m.item ?? "—")));
  const atlasMap = atlasMaps.find((m) => m.map_id === atlasSel) ?? null;
  const atlasLoc = i18n.language?.toLowerCase().startsWith("tr") ? "tr" : "en";
  const currentStale = (c: HeatCheckpoint) => checkpointStale(c, verifiedStatus(stale));
  const cpPresentationStatus = (c: HeatCheckpoint) => splitLegacyPresentation(c, currentStale(c).current, cp01Atlas);
  const cpStale = (c: HeatCheckpoint) => cpPresentationStatus(c).active;
  const selectedStale = currentStale(cp);
  const archivedPresentation = cpPresentationStatus(cp).archived;
  const otherStale = selectedStale.other.filter((e) => staleProducts(e).length > 0);
  const fmtDate = (s: string | null | undefined) => (s ? new Date(s).toLocaleString(i18n.language === "tr" ? "tr-TR" : "en-GB") : "—");

  return (
    <div style={{ "--accent": accent } as React.CSSProperties}>
      {error && <p className="notice-warn" role="alert"><AlertTriangle size={16} aria-hidden /> {t(error)}</p>}
      <div className="panel">
        <div className="panel-head">
          <h2 className="panel-title"><Flame size={20} aria-hidden /> {t("heat.title", { city: "İstanbul" })}</h2>
          <button type="button" className="ghost-button" onClick={() => { if (!onlineChecking) { setOnlineChecking(true); setOnlineFailed(false); setOnlineRefresh(n => n + 1); } void load(); }}><RefreshCw size={14} aria-hidden /> {t("heat.refresh")}</button>
        </div>
        <p className="panel-lead">{t("heat.lead")}</p>
        <div className="chip-row">
          <span className="chip">{t("heat.registry_version", { version: overview.registry_version })}</span>
          <span className="chip">{t("heat.publication_not_authorized")}</span>
          <span className="chip">{t(onlineChecking ? (verifiedAt ? "heat.stale_rechecking" : "heat.stale_checking") : onlineFailed ? (verifiedStatus(stale) ? "heat.stale_last_verified" : "heat.stale_offline") : verifiedStatus(stale) ? "heat.stale_online" : "heat.stale_offline")}</span>
          {verifiedAt && <span className="chip">{t("heat.stale_checked_at", { time: new Date(verifiedAt).toLocaleTimeString(i18n.language === "tr" ? "tr-TR" : "en-GB") })}</span>}
        </div>
      </div>

      <div className="heat-grid">
        <div className="panel">
          <h3 className="panel-title">{t("heat.checkpoints")}</h3>
          <div className="table-scroll">
            <table className="data-table compact">
              <thead><tr><th>{t("heat.col_checkpoint")}</th><th>{t("heat.col_state")}</th><th>{t("heat.col_stale")}</th></tr></thead>
              <tbody>
                {overview.checkpoints.map((c) => {
                  const st = checkpointState(c);
                  const sp = cpStale(c);
                  return (
                    <tr key={c.checkpoint} tabIndex={0} className={c.checkpoint === cp.checkpoint ? "selected" : ""}
                      onClick={() => setSelected(c.checkpoint)} onKeyDown={(e) => { if (e.key === "Enter") setSelected(c.checkpoint); }}>
                      <td><strong>{c.checkpoint}</strong> <span className="muted small">{c.title}</span></td>
                      <td><span className="status-pill"><StateIcon state={st} /> {t(`heat.cp_state.${st}`)}</span></td>
                      <td>{sp.length ? <span className="badge badge-warn"><AlertTriangle size={12} aria-hidden /> {t("heat.stale_count", { count: sp.length })}</span>
                        : cpPresentationStatus(c).pending.length > 0
                          ? <span className="muted">-</span>
                          : currentStale(c).supported && c.current_entry && (!currentStale(c).current || currentStale(c).current?.stale == null)
                          ? <span className="muted">{t(onlineChecking ? "heat.stale_checking" : "heat.stale_unknown")}</span>
                          : <span className="muted">-</span>}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>

        <div className="panel">
          <h3 className="panel-title">{cp.checkpoint} · {cp.title}</h3>
          {cp.checkpoint === "CP04" && cp.status !== "implemented" && !acceptedNoRunner ? (
            <p className="muted small">{t(atlasAccepted ? "heat.atlas_accepted_only" : "heat.review_only")}</p>
          ) : cp.checkpoint === "CP06" && atlasReady && cp.status !== "implemented" && !acceptedNoRunner ? (
            <p className="muted small">{t("heat.cp06_review_only")}</p>
          ) : cp.status !== "implemented" && !acceptedNoRunner ? (
            <EmptyState icon={Lock} accent={accent} title={t("heat.unimplemented_title")} body={t("heat.unimplemented_body", { prereq: cp.prerequisites.join(", ") || "—" })} />
          ) : (
            <>
              {acceptedNoRunner && <p className="muted small">{t("heat.accepted_no_runner")}</p>}
              <dl className="kv">
                <div className="kv-row"><dt>{t("heat.prerequisites")}</dt><dd>{cp.prerequisites.join(", ") || t("heat.none")}</dd></div>
                {!acceptedNoRunner && <div className="kv-row"><dt>{t("heat.execution_modes")}</dt><dd>{cp.execution_modes.map((m) => t(`heat.execution.${m}`)).join(" · ")}</dd></div>}
                <div className="kv-row"><dt>{t("heat.current_acceptance")}</dt><dd>{cp.current_entry ?? t("heat.none")}</dd></div>
              </dl>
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
              {ATLAS_CPS.includes(cp.checkpoint) && cp.checkpoint !== "CP06" && <p className="muted small">{t("heat.atlas_lifecycle_scope")}</p>}
              {selectedStale.supported && cp.current_entry && (!selectedStale.current || selectedStale.current.stale == null) &&
                <p className="muted small">{t(onlineChecking ? "heat.stale_checking" : "heat.stale_unknown")}</p>}
              {cpStale(cp).length > 0 && (
                <>
                  <h4 className="small muted" style={{ marginTop: 18 }}>{t("heat.stale_reasons")}</h4>
                  <ul className="heat-reasons">
                    {cpStale(cp).map((s) => (
                      <li key={s.product}><code>{s.product}</code> — {s.codes.map((c) => t(codeKey("heat.stale_code", c, STALE_CODES))).join(", ")}</li>
                    ))}
                  </ul>
                  <p className="muted small">{t("heat.stale_note")}</p>
                </>
              )}
              {onlineChecking && <p className="muted small" role="status">{t(verifiedAt || restoredSnapshot ? "heat.stale_rechecking" : "heat.stale_checking")}</p>}
              {onlineFailed && <p className="notice-warn">{t(verifiedStatus(stale) ? "heat.stale_last_verified" : "heat.stale_offline")}</p>}
              {stale?.offline && (
                <details style={{ marginTop: 18 }}>
                  <summary className="small">{t("heat.stale_preliminary")}</summary>
                  <p className="muted small">{t("heat.stale_offline")}</p>
                  <ul className="heat-reasons">{staleProducts(checkpointStale(cp, stale).current).map(s => (
                    <li key={s.product}><code>{s.product}</code> - {s.codes.map(c => t(codeKey("heat.stale_code", c, STALE_CODES))).join(", ")}</li>
                  ))}</ul>
                </details>
              )}
              {selectedStale.current?.technical_revalidation && <p className="muted small">{t("heat.technical_revalidation")}</p>}
              {archivedPresentation.length > 0 && (
                <details style={{ marginTop: 18 }}>
                  <summary className="small">{t("heat.legacy_presentation_history")}</summary>
                  <p className="muted small">{t("heat.legacy_presentation_note")}</p>
                  <ul className="heat-reasons">{archivedPresentation.map(s => (
                    <li key={s.product}><code>{s.product}</code> - {s.codes.map(c => t(codeKey("heat.stale_code", c, STALE_CODES))).join(", ")}</li>
                  ))}</ul>
                </details>
              )}
              {otherStale.length > 0 && (
                <details style={{ marginTop: 18 }}>
                  <summary className="small">{t("heat.other_stale_title", { count: otherStale.length })}</summary>
                  <p className="muted small">{t("heat.other_stale_note")}</p>
                  {otherStale.map((e) => (
                    <div key={e.entry_id}>
                      <h5 className="small"><code>{e.entry_id}</code>{e.state ? " / " + t(codeKey("heat.entry_state", e.state, ENTRY_STATES)) : ""}</h5>
                      <ul className="heat-reasons">
                        {staleProducts(e).map((s) => (
                          <li key={s.product}><code>{s.product}</code> - {s.codes.map((c) => t(codeKey("heat.stale_code", c, STALE_CODES))).join(", ")}</li>
                        ))}
                      </ul>
                    </div>
                  ))}
                </details>
              )}
            </>
          )}
        </div>
      </div>

      {ATLAS_CPS.includes(cp.checkpoint) && <AtlasGallery key={cp.checkpoint} cp={cp.checkpoint} onState={onAtlas} />}
      {cp.checkpoint === "CP03" && <Cp03View hideSheets={atlasReady} />}
      {cp.checkpoint === "CP03" && <ReleaseArchive cp="CP03" exclude={NO_SHEETS} />}
      {cp.checkpoint === "CP02" && <ReleaseArchive cp="CP02" exclude={atlasReady ? NO_SHEETS : undefined} />}
      {cp.checkpoint === "CP04" && <Cp04Review hideSheets={atlasReady} atlasAccepted={atlasAccepted} />}

      {cp.checkpoint === "CP01" && cp.status === "implemented" && (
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

      {cp.checkpoint === "CP01" && cp.status === "implemented" && !atlasReady && (
        <div className="panel">
          <h3 className="panel-title"><MapIcon size={18} aria-hidden /> {t("heat.maps_title")}</h3>
          {!presentation || presentation.state === "none" || !presRun ? (
            <EmptyState icon={MapIcon} accent={accent} title={t("heat.maps_empty_title")} body={t("heat.maps_empty_body")} />
          ) : (
            <>
              <div className="chip-row">
                <StatusPill label={t("heat.normalization_status", { status: presentation.record?.normalization?.status ?? "—" })} />
                <StatusPill label={t("heat.compositions", { count: presentation.record?.compositions?.principal_compositions ?? 0 })} />
              </div>
              <p className="muted small">{t("heat.maps_select_lead", { count: atlasMaps.length })}</p>
              <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
                <label>
                  {t("heatrelease.map")}{" "}
                  <select value={atlasSel} onChange={(e) => setAtlasSel(e.target.value)}>
                    <option value="">{t("heatrelease.choose")}</option>
                    {atlasItems.map((it) => (
                      <optgroup key={it} label={t(`heat.map_item.${it}`, { defaultValue: it })}>
                        {atlasMaps.filter((m) => (m.item ?? "—") === it).map((m) => (
                          <option key={m.map_id} value={m.map_id}>{mapLabel(m.map_id)}</option>
                        ))}
                      </optgroup>
                    ))}
                  </select>
                </label>
                {atlasMap && (
                  <label>
                    {t("cp03view.map.language")}{" "}
                    <select value={atlasLocSel || atlasLoc} onChange={(e) => setAtlasLocSel(e.target.value as "tr" | "en")}>
                      {(["tr", "en"] as const).map((l) => <option key={l} value={l}>{t(`cp03view.map.${l}`)}</option>)}
                    </select>
                  </label>
                )}
              </div>
              {atlasMap && (
                <dl className="kv">
                  <div className="kv-row"><dt>{t("heat.map_item_label")}</dt><dd>{t(`heat.map_item.${atlasMap.item}`, { defaultValue: atlasMap.item ?? "—" })} <code className="small">{atlasMap.item}</code></dd></div>
                  <div className="kv-row"><dt>{t("heat.map_validation")}</dt><dd>{atlasMap.validation_status ?? "—"} · {atlasMap.qa_status ?? "—"}</dd></div>
                  <div className="kv-row"><dt>{t("heat.map_id")}</dt><dd><code>{atlasMap.map_id}</code></dd></div>
                </dl>
              )}
              <SingleFigure alt={atlasMap?.map_id ?? ""}
                url={atlasMap ? api.heatPreviewUrl(CITY, presRun, presentation.presentation_id ?? "", atlasMap.map_id, atlasLocSel || atlasLoc) : null} />
            </>
          )}
        </div>
      )}

      {cp.checkpoint === "CP01" && <ReleaseArchive cp="CP01" exclude={atlasReady ? NO_SHEETS : undefined} />}
    </div>
  );
}
