import { ArrowLeft, ShieldCheck } from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, errorKey, type CollectionDetail } from "../api";
import { EmptyState } from "../components/common";
import { RequireProject } from "../components/projects";
import { collectionTitle, componentTitle, pick, shortTime } from "./catalogModel";
import { IdLine, QualityPill, useDataFormat } from "./DataCatalog";
import { pageOf } from "./dataModel";
import { AnalysisTags } from "./AnalysisTags";
import {
  AccessChip, AccessibilityChip, componentSize, Evidence, FormatChip, IntegrityChip, kindLabel, LimitationList, PublicationChip, ReadinessChip, SemanticsMeter,
} from "./DataWorkspace";

const PAGE = 15;

function Section({ id, title, children, open = true, note }: { id: string; title: string; children: ReactNode; open?: boolean; note?: string }) {
  return (
    <details className="panel passport-section" open={open} id={id}>
      <summary className="panel-title">{title}</summary>
      {note && <p className="cell-muted small-text section-note">{note}</p>}
      {children}
    </details>
  );
}

function KV({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="kv">
      {rows.filter(([, v]) => v !== null && v !== undefined && v !== false).map(([k, v]) => (
        <div className="kv-row" key={k}><dt>{k}</dt><dd>{v}</dd></div>
      ))}
    </dl>
  );
}

export function CollectionPage() {
  const f = useDataFormat();
  const { t } = f;
  const [params] = useSearchParams();
  const id = params.get("id") ?? "";
  const [c, setC] = useState<CollectionDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState(0);
  const [varPage, setVarPage] = useState(0);
  const [verifying, setVerifying] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  useEffect(() => {
    setC(null);
    setError(null);
    setPage(0);
    api.catalogCollection(id).then(setC).catch((err) => setError(errorKey(err)));
  }, [id]);
  const kinds = useMemo(() => new Set(c?.data_types ?? []), [c]);
  if (error) return <RequireProject><div className="panel"><EmptyState icon={ArrowLeft} accent="var(--c-data)" title={t(error)} body={t("data.ws.passport.not_found")} /></div></RequireProject>;
  if (!c) return <RequireProject><div className="panel skeleton-panel" aria-busy="true"><span className="cell-muted">{t("data.meta.loading")}</span></div></RequireProject>;

  const title = collectionTitle(c, f.lang);
  const summary = pick(c.summary, f.lang);
  const comps = pageOf(c.components, page, PAGE);
  const vars = pageOf(c.variables, varPage, PAGE);
  const vr = c.components.map((x) => x.vertical_reference).find(Boolean) ?? null;
  const availability = c.components.filter((x) => x.data_availability);
  const showRaster = kinds.has("raster") || kinds.has("raster_collection");
  const showVector = kinds.has("vector");
  // Bant gruplarına göre özgün örnekleme aralığı (ör. termal B10: 100 m · yansıtıcı B1–B7: 30 m); kaynak STAC eo:bands.gsd.
  const gsdGroups = new Map<number, string[]>();
  for (const [code, gsd] of c.resolution_detail.native_gsd_m) gsdGroups.set(gsd, [...(gsdGroups.get(gsd) ?? []), code]);
  const gsdText = [...gsdGroups.entries()].sort((a, b) => b[0] - a[0])
    .map(([gsd, codes]) => t("data.ws.passport.gsd_group", { value: f.number(gsd), bands: codes.join(", ") })).join(" · ");
  const months = c.temporal.acquisition_months.map((m) => new Date(2000, m - 1, 1).toLocaleString(f.locale, { month: "long" })).join(", ");

  async function reverify() {
    if (!c) return;
    setVerifying(true);
    setNotice(null);
    try {
      const r = await api.verify(c.id, c.version);
      setNotice(t("data.ws.passport.reverified", { status: r.status }));
    } catch (err) {
      setNotice(t(errorKey(err)));
    } finally {
      setVerifying(false);
    }
  }

  return (
    <RequireProject>
      <nav className="breadcrumb" aria-label={t("data.ws.passport.breadcrumb")}>
        <Link to="/data?view=catalog"><ArrowLeft size={14} aria-hidden /> {t("data.ws.view.catalog")}</Link>
        <span aria-hidden>/</span>
        <Link to={`/data?${new URLSearchParams({ view: "catalog", theme: c.theme })}`}>{pick(c.theme_title, f.lang, t("data.ws.theme_unclassified"))}</Link>
      </nav>
      <header className="passport-head panel">
        <div className="passport-title">
          <span className="eyebrow">
            {c.place && c.place !== c.city.code
              ? t("data.ws.passport.eyebrow", { city: pick({ tr: c.city.tr ?? null, en: c.city.en ?? null }, f.lang, c.city.code), place: c.place })
              : pick({ tr: c.city.tr ?? null, en: c.city.en ?? null }, f.lang, c.city.code)}
          </span>
          <h1>{title}</h1>
          <IdLine value={c.id} className="passport-id" />
          {c.analyses && c.analyses.length > 0 && (
            <div className="passport-analyses">
              <span className="cell-muted small-text">{t("data.ws.analysis.passport_label")}</span>
              <AnalysisTags ids={c.analyses} />
              <span className="cell-muted small-cell">{t("data.ws.analysis.tag_hint")}</span>
            </div>
          )}
          {summary ? <p className="passport-summary">{summary}</p> : <p className="passport-summary cell-muted">{t("data.ws.no_summary")}</p>}
          {c.summary.source && <p className="cell-muted small-cell">{t("data.ws.passport.summary_source", { source: c.summary.source })}</p>}
        </div>
        <div className="passport-status">
          <div className="status-line"><span>{t("data.ws.col.version")}</span><span className="chip mono">v{c.version}</span></div>
          <div className="status-line"><span>{t("data.ws.col.publication")}</span><PublicationChip state={c.status.publication.state} /></div>
          <div className="status-line"><span>{t("data.ws.col.integrity")}</span><IntegrityChip status={c.status.integrity.status} method={c.status.integrity.method} /></div>
          <div className="status-line"><span>{t("data.ws.col.quality")}</span><QualityPill status={c.status.quality.status} /></div>
          <div className="status-line"><span>{t("data.ws.col.access")}</span><AccessChip access={c.status.access.classification} /></div>
          <div className="status-line"><span>{t("data.ws.col.accessibility")}</span><AccessibilityChip state={c.status.accessibility.state} /></div>
          <div className="status-line"><span>{t("data.ws.col.format_support")}</span><FormatChip s={c.status.format_support} /></div>
          <div className="status-line"><span>{t("data.ws.col.readiness")}</span><ReadinessChip state={c.status.readiness.state} /></div>
          <div className="status-line"><span>{t("data.ws.col.semantics")}</span><SemanticsMeter s={c.status.semantics} /></div>
        </div>
      </header>

      <nav className="passport-nav" aria-label={t("data.ws.passport.sections")}>
        {["overview", "components", "spatial", "temporal", "quality", "access", "technical"].map((s) => (
          <a key={s} href={`#ps-${s}`}>{t(`data.ws.passport.section.${s}`)}</a>
        ))}
      </nav>

      <div className="passport-grid">
        <Section id="ps-overview" title={t("data.ws.passport.section.overview")}>
          <KV rows={[
            [t("data.ws.col.theme"), pick(c.theme_title, f.lang, t("data.ws.theme_unclassified"))],
            [t("data.ws.col.source"), f.text(c.source.organization, f.unknown)],
            [t("data.ws.passport.product"), c.source.product ?? f.notProvided],
            [t("data.ws.passport.citation"), c.source.citation ?? null],
            [t("data.ws.passport.doi"), c.source.doi ? <span className="mono break">{c.source.doi}</span> : null],
            [t("data.ws.col.type"), c.data_types.map((k) => kindLabel(t, k)).join(", ")],
            [t("data.ws.passport.formats"), c.formats.map((x) => t(`data.format.${x}`, { defaultValue: x })).join(", ") || f.unknown],
            [t("data.ws.passport.versions"), <span className="mono">{c.versions.join(", ")}</span>],
            [t("data.detail.registered"), f.date(c.registered_at)],
          ]} />
        </Section>

        <Section id="ps-spatial" title={t("data.ws.passport.section.spatial")}>
          <KV rows={[
            [t("data.ws.passport.crs"), c.spatial.crs.length ? <span className="mono">{c.spatial.crs.join(" · ")}</span> : f.unknown],
            [t("data.ws.col.resolution"), showRaster ? (c.spatial.resolutions.length ? c.spatial.resolutions.map((r) => t(`data.ws.resolution.${r.unit}`, { value: f.number(r.value, 3) })).join(" · ") : f.unknown) : null],
            [t("data.ws.passport.product_grid"), Object.keys(c.resolution_detail.product_grid_m).length
              ? Object.entries(c.resolution_detail.product_grid_m).map(([k, v]) => t(`data.ws.passport.grid_kind.${k}`, { value: f.number(v), defaultValue: `${k}: ${v} m` })).join(" · ") : null],
            [t("data.ws.passport.native_gsd"), gsdText || null],
            [t("data.ws.passport.geometry"), showVector ? (c.spatial.geometry_types.join(", ") || f.unknown) : null],
            [t("data.ws.passport.features"), showVector || kinds.has("table") || kinds.has("time_series") ? f.number(c.counts.features) : null],
            [t("data.ws.passport.scenes"), kinds.has("raster_collection") ? f.number(c.counts.items) : null],
          ]} />
          {gsdText && <p className="section-note">{t("data.ws.passport.gsd_note")}</p>}
          {vr && (
            <>
              <h3 className="sub-title">{t("data.science.vertical")}</h3>
              <KV rows={[
                [t("data.science.col.status"), t(`data.science.status.${vr.status}`, { defaultValue: vr.status })],
                [t("data.science.datum"), vr.datum_name ? `${vr.datum_name}${vr.epsg ? ` (EPSG:${vr.epsg})` : ""}` : f.unknown],
                [t("data.science.surface_model"), f.text(vr.surface_model, f.unknown)],
                [t("data.science.accuracy"), vr.accuracy_status ? t(`data.science.status.${vr.accuracy_status}`, { defaultValue: vr.accuracy_status }) : f.unknown],
              ]} />
            </>
          )}
        </Section>

        <Section id="ps-temporal" title={t("data.ws.passport.section.temporal")} note={t("data.science.temporal_note")}>
          {c.temporal.entries.length === 0 ? <p className="cell-muted small-text">{t("data.ws.passport.no_temporal")}</p> : (
            <div className="table-scroll">
              <table className="data-table compact">
                <thead><tr><th>{t("data.science.col.kind")}</th><th>{t("data.science.col.value")}</th><th>{t("data.science.col.continuity")}</th>
                  <th>{t("data.science.col.status")}</th><th>{t("data.science.col.scope")}</th></tr></thead>
                <tbody>
                  {c.temporal.entries.map((e, i) => (
                    <tr key={i}>
                      <td className="small-cell">{t(`data.temporal.kind.${e.kind}`, { defaultValue: e.kind })}</td>
                      <td className="mono small-cell">{e.status === "UNKNOWN" ? <span className="cell-muted">{f.unknown}</span>
                        : e.end_value && e.end_value !== e.start_value ? `${shortTime(e.start_value) ?? "?"} – ${shortTime(e.end_value)}` : shortTime(e.start_value ?? e.end_value)}</td>
                      <td className="small-cell">{t(`data.temporal.continuity.${e.continuity}`, { defaultValue: e.continuity })}</td>
                      <td className="small-cell">{t(`data.science.status.${e.status}`, { defaultValue: e.status })}</td>
                      <td className="small-cell">{e.scope === "dataset" ? t("data.science.scope_dataset") : componentTitle(c.components.find((x) => x.name === e.scope) ?? { ...c.components[0], name: e.scope, title: { tr: null, en: null }, source_title: null }, f.lang)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {months && <p className="small-text">{t("data.ws.passport.acquisition_months", { months })}</p>}
          {c.scene_groups.length > 0 && (
            <ul className="small-text plain-list">
              {c.scene_groups.map((g) => (
                <li key={`${g.platform}-${g.sensor}`}>{t("data.ws.passport.scene_group", { platform: g.platform ?? f.unknown, sensor: g.sensor ?? f.unknown, n: g.n,
                  first: g.first ?? "?", last: g.last ?? "?", cloud: g.cloud === null ? f.unknown : f.number(g.cloud, 1) })}</li>
              ))}
            </ul>
          )}
        </Section>

        <Section id="ps-components" title={t("data.ws.passport.section.components_count", { count: c.components.length })}>
          <div className="table-scroll">
            <table className="data-table compact">
              <thead><tr><th>{t("data.ws.col.component")}</th><th>{t("data.ws.col.kind")}</th><th className="num">{t("data.ws.col.size")}</th>
                <th>{t("data.ws.col.semantics")}</th><th>{t("data.ws.col.original")}</th></tr></thead>
              <tbody>
                {comps.rows.map((x) => (
                  <tr key={x.id}>
                    <td>
                      {x.kind === "raster_collection" || x.kind === "file_collection" ? <span className="cell-strong">{componentTitle(x, f.lang)}</span>
                        : <Link className="cell-strong" to={`/data/dataset?${new URLSearchParams({ id: x.id, ...(x.dataset_version ? { version: x.dataset_version } : {}) })}`}>{componentTitle(x, f.lang)}</Link>}
                      {!x.published && <span className="mini-tag">{t("data.ws.auxiliary")}</span>}
                    </td>
                    <td className="small-cell">{kindLabel(t, x.kind)}{x.geometry_type ? ` · ${x.geometry_type}` : ""}</td>
                    <td className="num small-cell">{componentSize(x, f)}</td>
                    <td>{x.fields ? <SemanticsMeter s={{ verified: x.semantics?.USER_VERIFIED ?? 0, declared: x.semantics?.SOURCE_DECLARED ?? 0,
                      inferred: x.semantics?.INFERRED_UNVERIFIED ?? 0, unknown: x.semantics?.UNKNOWN ?? 0, total: x.fields }} /> : <span className="cell-muted small-cell">—</span>}</td>
                    <td className="mono small-cell cell-muted">{x.name}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {comps.pages > 1 && (
            <div className="pager">
              <span className="cell-muted small-cell">{t("data.ws.component_range", { from: comps.from, to: comps.to, total: c.components.length })}</span>
              <div className="pager-buttons">
                <button type="button" className="ghost-button small-button" disabled={page === 0} onClick={() => setPage(page - 1)}>{t("data.pager.prev")}</button>
                <button type="button" className="ghost-button small-button" disabled={page >= comps.pages - 1} onClick={() => setPage(page + 1)}>{t("data.pager.next")}</button>
              </div>
            </div>
          )}
          {c.variables.length > 0 && (
            <>
              <h3 className="sub-title">{t("data.ws.passport.variables", { count: c.variables.length })}</h3>
              <div className="table-scroll">
                <table className="data-table compact">
                  <thead><tr><th>{t("data.ws.col.variable")}</th><th>{t("data.ws.passport.source_title")}</th><th>{t("data.ws.col.role")}</th>
                    <th className="num">{t("data.ws.passport.native_gsd_col")}</th><th className="num">{t("data.ws.passport.occurrences")}</th></tr></thead>
                  <tbody>
                    {vars.rows.map((v) => (
                      <tr key={v.code}>
                        <td><span className="cell-strong">{pick(v.title, f.lang, v.source_title ?? v.code)}</span><div className="mono cell-muted small-cell">{v.code}</div></td>
                        <td className="small-cell">{v.source_title ?? "—"}</td>
                        <td className="small-cell">{t(`data.ws.band_role.${v.role}`, { defaultValue: v.role ?? "" })}</td>
                        <td className="num small-cell">{v.native_gsd_m ? `${f.number(v.native_gsd_m)} m` : "—"}</td>
                        <td className="num small-cell">{f.number(v.occurrences)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {vars.pages > 1 && (
                <div className="pager">
                  <span className="cell-muted small-cell">{t("data.ws.component_range", { from: vars.from, to: vars.to, total: c.variables.length })}</span>
                  <div className="pager-buttons">
                    <button type="button" className="ghost-button small-button" disabled={varPage === 0} onClick={() => setVarPage(varPage - 1)}>{t("data.pager.prev")}</button>
                    <button type="button" className="ghost-button small-button" disabled={varPage >= vars.pages - 1} onClick={() => setVarPage(varPage + 1)}>{t("data.pager.next")}</button>
                  </div>
                </div>
              )}
            </>
          )}
        </Section>

        <Section id="ps-quality" title={t("data.ws.passport.section.quality")}>
          <KV rows={[
            [t("data.ws.col.quality"), <QualityPill status={c.quality_detail.status} />],
            [t("data.meta.fitness"), c.quality_detail.fitness_for_use ?? null],
            [t("data.meta.steward"), c.quality_detail.steward_disposition ?? null],
            [t("data.ws.col.accessibility"), <AccessibilityChip state={c.status.accessibility.state} />],
            [t("data.ws.col.format_support"), <><FormatChip s={c.status.format_support} /> <span className="cell-muted">{t("data.ws.format_support_detail", { readable: c.status.format_support.readable, published: c.status.format_support.published })}</span></>],
            [t("data.ws.col.readiness"), <ReadinessChip state={c.status.readiness.state} />],
            [t("data.ws.col.suitability"), <span className="cell-muted">{t("data.ws.usability.suitability_value")}</span>],
          ]} />
          {c.status.readiness.source && <Evidence rows={[[t("data.ws.col.readiness"), c.status.readiness.source]]} />}
          <h3 className="sub-title">{t("data.ws.passport.limitations")}</h3>
          <LimitationList items={c.limitations} />
          {availability.map((x) => (
            <div key={x.id} className="availability">
              <h4>{t("data.science.availability")} · {componentTitle(x, f.lang)}</h4>
              <KV rows={[
                [t("data.science.reference_geography"), <span className="mono small-cell">{x.data_availability?.reference_geography ?? "—"}</span>],
                [t("data.science.missing_semantics"), x.data_availability?.missing_semantics ? t(`data.science.missing.${x.data_availability.missing_semantics}`, { defaultValue: x.data_availability.missing_semantics }) : null],
                ...Object.entries(x.data_availability?.coverage ?? {}).map(([k, v]) => [t(`data.science.coverage.${k}`, { defaultValue: k }), typeof v === "number" ? f.number(v) : String(v ?? "—")] as [string, ReactNode]),
              ]} />
            </div>
          ))}
          {c.domains.length > 0 && (
            <>
              <h3 className="sub-title">{t("data.ws.passport.domains", { count: c.domains.length })}</h3>
              <div className="table-scroll">
                <table className="data-table compact">
                  <thead><tr><th>{t("data.ws.col.domain")}</th><th>{t("data.ws.col.kind")}</th><th>{t("data.ws.col.status")}</th><th>{t("data.ws.passport.undefined_codes")}</th></tr></thead>
                  <tbody>
                    {c.domains.map((d) => (
                      <tr key={d.name}>
                        <td className="mono small-cell">{d.name}</td>
                        <td className="small-cell">{t(`data.meta.domain_kind.${d.domain_kind}`, { defaultValue: d.domain_kind ?? "" })}</td>
                        <td className="small-cell">{t(`data.meta.domain_semantic.${d.semantic_status}`, { defaultValue: d.semantic_status ?? "" })}</td>
                        <td className="small-cell">
                          {d.undefined_codes && Object.keys(d.undefined_codes).length
                            ? Object.entries(d.undefined_codes).map(([code, n]) => t("data.ws.passport.undefined_code", { code, n: f.number(n) })).join(", ")
                            : t(`data.ws.assessment.${d.assessment ?? "none"}`, { defaultValue: d.assessment ?? "" })}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
          {c.quality_detail.gates.length > 0 && (
            <div className="gates">{c.quality_detail.gates.map((g) => <span key={g.gate_id} className={`gate gate-${g.status.toLowerCase()}`} title={g.detail ?? ""}>{g.gate_id} · {g.status}</span>)}</div>
          )}
        </Section>

        <Section id="ps-access" title={t("data.ws.passport.section.access")}>
          <KV rows={[
            [t("data.ws.col.access"), <AccessChip access={c.access_detail.classification} />],
            [t("data.ws.passport.physical_access"), t(`data.ws.physical.${c.access_detail.physical_access}`)],
            [t("data.ws.passport.redistribution"), t(`data.ws.redistribution.${c.access_detail.redistribution}`)],
            [t("data.ws.passport.mechanisms"), <ul className="plain-list">{c.access_detail.mechanisms.map((m) => <li key={m}>{t(`data.ws.mechanism.${m}`, { defaultValue: m })}</li>)}</ul>],
            [t("data.ws.passport.policy"), c.access_detail.policy ?? null],
          ]} />
          {c.access_detail.conditions.length > 0 && (
            <>
              <h3 className="sub-title">{t("data.ws.passport.conditions")}</h3>
              <ul className="limitation-list">{c.access_detail.conditions.map((x) => <li key={x}>{x}</li>)}</ul>
              <p className="cell-muted small-cell">{t("data.ws.passport.conditions_note")}</p>
            </>
          )}
        </Section>

        <Section id="ps-technical" title={t("data.ws.passport.section.technical")} open={false}>
          <KV rows={[
            [t("data.ws.passport.dataset_id"), <IdLine value={c.technical.dataset_id} />],
            [t("data.meta.package_id"), <span className="mono">{c.technical.package_id ?? f.unknown}</span>],
            [t("data.meta.fingerprint"), <span className="mono break">{c.technical.package_fingerprint ?? f.unknown}</span>],
            [t("data.meta.ingest_id"), <span className="mono">{c.technical.ingest_id ?? f.unknown}</span>],
            [t("data.ws.passport.storage"), c.technical.storage ? t(`data.storage.backend.${c.technical.storage.backend}`, { defaultValue: c.technical.storage.backend }) : f.unknown],
            [t("data.ws.passport.committed"), c.technical.storage?.committed_at ? f.date(c.technical.storage.committed_at) : null],
            [t("data.ws.passport.commit_operation"), c.technical.storage?.commit_operation ? <span className="mono">{c.technical.storage.commit_operation}</span> : null],
            [t("data.ws.passport.objects"), c.technical.storage?.object_count ? `${f.number(c.technical.storage.object_count)} · ${f.bytes(c.technical.storage.total_bytes)}` : null],
            [t("data.meta.tool"), `${f.text(c.technical.tool, f.unknown)} · GDAL ${f.text(c.technical.gdal, f.unknown)}`],
          ]} />
          <h3 className="sub-title">{t("data.ws.passport.content_ids")}</h3>
          <ul className="plain-list small-text">{c.components.map((x) => <li key={x.id}><span className="mono">{x.name}</span>: <span className="mono break">{x.content_id ?? f.unknown}</span></li>)}</ul>
          <h3 className="sub-title">{t("data.science.revisions", { count: c.technical.revisions.length })}</h3>
          {c.technical.revisions.length ? (
            <ul className="plain-list small-text">{c.technical.revisions.map((r) => <li key={r.revision_id}><span className="mono">{r.revision_id}</span> · {f.date(r.created_at)} · {r.paths.join(", ")}</li>)}</ul>
          ) : <p className="cell-muted small-text">{t("data.value.none")}</p>}
          {c.technical.copies.length > 0 && (
            <>
              <h3 className="sub-title">{t("data.science.copies")}</h3>
              <ul className="plain-list small-text">{c.technical.copies.map((x) => <li key={`${x.backend}-${x.role}`}>{t(`data.storage.backend.${x.backend}`, { defaultValue: x.backend })} · {t(`data.science.role.${x.role}`, { defaultValue: x.role })}</li>)}</ul>
            </>
          )}
          <div className="detail-actions">
            {!confirming ? (
              <button type="button" className="ghost-button outlined small-button" onClick={() => setConfirming(true)} disabled={verifying}>
                <ShieldCheck size={15} aria-hidden /> {verifying ? t("data.detail.verifying") : t("data.detail.verify")}
              </button>
            ) : (
              <>
                <span className="small-text">{t("data.ws.passport.reverify_confirm", { size: f.bytes(c.storage.bytes), objects: f.number(c.storage.objects) })}</span>
                <button type="button" className="primary-button small-button" onClick={() => { setConfirming(false); void reverify(); }}>{t("data.ws.passport.reverify_go")}</button>
                <button type="button" className="ghost-button small-button" onClick={() => setConfirming(false)}>{t("common.cancel")}</button>
              </>
            )}
            {notice && <span className="small-text" role="status">{notice}</span>}
          </div>
        </Section>
      </div>
    </RequireProject>
  );
}
