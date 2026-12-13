import { FlaskConical } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api, errorKey, type DerivedProblem, type DerivedRelease, type DerivedReleaseDetail } from "../api";
import { EmptyState } from "../components/common";
import { AccessBadge, IdLine, useDataFormat } from "./DataCatalog";
import { componentClass, detailFor, gateSummary, isProblem, shortHash, sortReleases, statusKey, statusTone, versionLabel } from "./derivedModel";

const DETAIL_TABS = ["overview", "lineage", "gates", "acceptance"] as const;
/** Kapı kapsamı uzun açık üye listesi olabilir (karşılaştırma kapısı); ilk birkaçı gösterilir, tamamı ipucundadır. */
const APPLIES_TO_SHOWN = 4;
type DetailTab = (typeof DETAIL_TABS)[number];

export function DerivedStatusChip({ status }: { status: string }) {
  const { t } = useDataFormat();
  const key = statusKey(status);
  return <span className={`status-chip sc-${statusTone(status)}`} title={t(`data.derived.status_hint.${key}`)}>{t(`data.derived.status.${key}`)}</span>;
}

function Kv({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="kv">
      {rows.map(([k, v]) => <div className="kv-row" key={k}><dt>{k}</dt><dd>{v}</dd></div>)}
    </dl>
  );
}

/** Yapısı sözleşmede serbest bırakılan kayıt alanları (girdi listesi, uygulama, temel) olduğu gibi, uydurmasız gösterilir. */
function Raw({ value }: { value: unknown }) {
  const { notProvided } = useDataFormat();
  if (value === null || value === undefined || (Array.isArray(value) && value.length === 0)) return <span className="cell-muted">{notProvided}</span>;
  if (typeof value !== "object") return <span className="mono">{String(value)}</span>;
  return <pre className="mono small-text derived-raw">{JSON.stringify(value, null, 2)}</pre>;
}

function Hash({ value }: { value: unknown }) {
  const { notProvided } = useDataFormat();
  if (typeof value !== "string" || !value) return <span className="cell-muted">{notProvided}</span>;
  return <span className="mono" title={value}>{shortHash(value)}</span>;
}

function ReleaseDetail({ release }: { release: DerivedRelease }) {
  const f = useDataFormat();
  const { t } = f;
  const [tab, setTab] = useState<DetailTab>("overview");
  const [detail, setDetail] = useState<DerivedReleaseDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
  useEffect(() => {
    // önceki seçimin geç gelen yanıtı yeni seçimin ayrıntısının üzerine yazmaz
    let current = true;
    setDetail(null);
    setError(null);
    api.derivedRelease(release.dataset_id, release.version)
      .then((d) => { if (current) setDetail(d); })
      .catch((err) => { if (current) setError(errorKey(err)); });
    return () => { current = false; };
  }, [release.dataset_id, release.version]);
  function onKey(e: React.KeyboardEvent, i: number) {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    e.preventDefault();
    const next = (i + (e.key === "ArrowRight" ? 1 : DETAIL_TABS.length - 1)) % DETAIL_TABS.length;
    setTab(DETAIL_TABS[next]);
    tabRefs.current[next]?.focus();
  }
  // önceki seçimin ayrıntısı (durum, kapılar, köken) yeni başlık altında bir an bile gösterilmez
  const d = detailFor(release, detail);
  const acc = d.acceptance ?? {};
  const panelId = `derived-panel-${tab}`;
  return (
    <section className="panel derived-detail" aria-label={t("data.derived.detail_title", { id: release.dataset_id, version: release.version })}>
      <div className="derived-detail-head">
        <h3 className="group-title">{release.dataset_id} <span className="cell-muted">{versionLabel(release)}</span></h3>
        {/* ayrıntı yanıtındaki güncel durum, liste yüklendiğinden beri değişmiş olabilir */}
        <DerivedStatusChip status={d.status} />
      </div>
      <nav className="ws-tabs compact" role="tablist" aria-label={t("data.derived.detail_tabs")}>
        {DETAIL_TABS.map((k, i) => (
          <button key={k} ref={(el) => { tabRefs.current[i] = el; }} type="button" role="tab" id={`derived-tab-${k}`} aria-selected={tab === k}
            aria-controls={`derived-panel-${k}`} tabIndex={tab === k ? 0 : -1} className={tab === k ? "active" : ""} onClick={() => setTab(k)} onKeyDown={(e) => onKey(e, i)}>
            {t(`data.derived.tab.${k}`)}
          </button>
        ))}
      </nav>
      <div role="tabpanel" id={panelId} aria-labelledby={`derived-tab-${tab}`}>
        {error && <p className="form-error">{t(error)}</p>}
        {tab === "overview" && (
          <>
            <Kv rows={[
              [t("data.derived.field.release_id"), <IdLine key="rid" value={d.release_id} />],
              [t("data.derived.field.analysis"), `${d.analysis_id} · ${d.checkpoint} · ${d.city_id}`],
              [t("data.derived.field.access"), <AccessBadge key="acc" access={d.access_class} />],
              [t("data.derived.field.authorized_input"), t(d.authorized_input ? "data.derived.yes" : "data.derived.no")],
              [t("data.derived.field.committed_at"), f.date(d.committed_at)],
              [t("data.derived.field.size"), t("data.derived.size_line", { bytes: f.bytes(d.bytes), objects: f.number(d.objects), references: f.number(d.references) })],
              [t("data.derived.field.display"), d.display?.approved_range_degC?.length === 2
                ? t("data.derived.display_range", { min: f.number(d.display.approved_range_degC[0], 1), max: f.number(d.display.approved_range_degC[1], 1), decision: d.display.decision ?? f.unknown })
                : <span className="cell-muted">{t("data.derived.not_applicable")}</span>],
            ]} />
            <h4 className="small-title">{t("data.derived.components_title")}</h4>
            <table className="data-table compact">
              <thead><tr><th>{t("data.derived.col.component")}</th><th>{t("data.derived.col.class")}</th><th className="num">{t("data.derived.col.files")}</th></tr></thead>
              <tbody>
                {Object.entries(d.components ?? {}).sort().map(([name, n]) => (
                  <tr key={name}>
                    <td className="mono">{name}</td>
                    <td>{t(`data.derived.component_class.${componentClass(name)}`)}</td>
                    <td className="num">{f.number(n)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <h4 className="small-title">{t("data.derived.limitations_title")}</h4>
            {d.limitations?.length ? <ul className="small-text">{d.limitations.map((l) => <li key={l}>{l}</li>)}</ul>
              : <p className="cell-muted small-text">{t("data.derived.no_limitations")}</p>}
          </>
        )}
        {tab === "lineage" && (
          !detail ? !error && <p className="cell-muted">{t("data.meta.loading")}</p> : (
            <Kv rows={[
              [t("data.derived.field.run_id"), <Raw key="run" value={detail.identities?.run_id} />],
              [t("data.derived.field.run_manifest"), <Hash key="rm" value={detail.identities?.run_manifest_sha256} />],
              [t("data.derived.field.presentation_manifest"), <Hash key="pm" value={detail.identities?.presentation_manifest_sha256} />],
              [t("data.derived.field.presentation_ids"), <Raw key="pid" value={detail.identities?.presentation_ids} />],
              [t("data.derived.field.code_commit"), <Hash key="cc" value={detail.lineage?.code_commit} />],
              [t("data.derived.field.implementation"), <Raw key="impl" value={detail.lineage?.implementation} />],
              [t("data.derived.field.inputs"), <Raw key="in" value={detail.lineage?.inputs} />],
              [t("data.derived.field.decision_records"), <Raw key="dr" value={detail.lineage?.owner_decision_records_sha256} />],
            ]} />
          )
        )}
        {tab === "gates" && (
          d.gates?.length ? (
            <table className="data-table compact">
              <thead><tr><th>{t("data.derived.col.gate")}</th><th>{t("data.derived.col.enforcement")}</th><th>{t("data.derived.col.applies_to")}</th></tr></thead>
              <tbody>
                {d.gates.map((g) => (
                  <tr key={g.id}>
                    <td className="mono">{g.id}{g.rule && <div className="cell-muted small-text">{g.rule}</div>}</td>
                    <td title={t(`data.derived.enforcement_hint.${g.enforcement}`, { defaultValue: "" }) || undefined}>
                      {t(`data.derived.enforcement.${g.enforcement}`, { defaultValue: g.enforcement })}
                    </td>
                    <td className="mono small-cell" title={(g.applies_to ?? []).length > APPLIES_TO_SHOWN ? (g.applies_to ?? []).join("\n") : undefined}>
                      {(g.applies_to ?? []).slice(0, APPLIES_TO_SHOWN).join(", ")}
                      {(g.applies_to ?? []).length > APPLIES_TO_SHOWN &&
                        <span className="cell-muted"> {t("data.derived.applies_to_more", { n: (g.applies_to ?? []).length - APPLIES_TO_SHOWN })}</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <p className="cell-muted">{t("data.derived.no_gates")}</p>
        )}
        {tab === "acceptance" && (
          <Kv rows={[
            [t("data.derived.field.acceptance_state"), acc.state ? t(`data.derived.acceptance_state.${acc.state}`, { defaultValue: acc.state }) : f.unknown],
            [t("data.derived.field.ordinal"), acc.ordinal ?? f.unknown],
            [t("data.derived.field.entry_id"), acc.entry_id ? <IdLine key="eid" value={acc.entry_id} /> : f.unknown],
            [t("data.derived.field.decided_at"), acc.decided_at ? f.shortDate(acc.decided_at) : f.unknown],
            [t("data.derived.field.acceptance_status"), acc.status ? t(`data.derived.acceptance_status.${acc.status}`, { defaultValue: acc.status }) : f.unknown],
            [t("data.derived.field.decision_ref"), acc.decision_ref ? <span className="mono small-text">{acc.decision_ref}</span> : f.unknown],
            [t("data.derived.field.status_basis"), detail ? <Raw key="sb" value={detail.status_basis} /> : t("data.meta.loading")],
          ]} />
        )}
      </div>
    </section>
  );
}

/** Türetilmiş Veri sekmesi: kabul edilmiş analiz çıktılarının DATA türetilmiş sürümleri (yalnız okuma; yayın arayüzde yok). */
export function DerivedCatalog() {
  const f = useDataFormat();
  const { t } = f;
  const [list, setList] = useState<(DerivedRelease | DerivedProblem)[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  useEffect(() => {
    api.derivedReleases().then((r) => setList(sortReleases(r.releases))).catch((err) => setError(errorKey(err)));
  }, []);
  const releases = useMemo(() => (list ?? []).filter((r): r is DerivedRelease => !isProblem(r)), [list]);
  const problems = useMemo(() => (list ?? []).filter(isProblem), [list]);
  const chosen = releases.find((r) => `${r.dataset_id}@${r.version}` === selected) ?? null;

  if (error) return <p className="form-error">{t(error)}</p>;
  if (!list) return <div className="panel skeleton-panel" aria-busy="true"><span className="cell-muted">{t("data.meta.loading")}</span></div>;
  if (!list.length) {
    return <div className="panel"><EmptyState icon={FlaskConical} accent="var(--c-data)" title={t("data.derived.empty_title")} body={t("data.derived.empty_body")} /></div>;
  }
  return (
    <div className="ws-stack">
      <section className="panel" aria-label={t("data.catalog.tabs.derived")}>
        <p className="cell-muted small-text">{t("data.derived.intro")}</p>
        <div className="table-scroll">
          <table className="data-table compact derived-table">
            <thead>
              <tr>
                <th>{t("data.derived.col.collection")}</th>
                <th>{t("data.derived.col.checkpoint")}</th>
                <th>{t("data.derived.col.version")}</th>
                <th>{t("data.derived.col.status")}</th>
                <th>{t("data.derived.col.access")}</th>
                <th className="num">{t("data.derived.col.gates")}</th>
                <th>{t("data.derived.col.accepted")}</th>
              </tr>
            </thead>
            <tbody>
              {releases.map((r) => {
                const key = `${r.dataset_id}@${r.version}`;
                const gs = gateSummary(r);
                return (
                  <tr key={key} className={selected === key ? "selected" : ""}>
                    <td>
                      <button type="button" className="link-button mono" aria-expanded={selected === key} onClick={() => setSelected(selected === key ? null : key)}>
                        {r.dataset_id}
                      </button>
                    </td>
                    <td>{r.analysis_id} · {r.checkpoint}</td>
                    <td className="mono">{versionLabel(r)}</td>
                    <td><DerivedStatusChip status={r.status} /></td>
                    <td><AccessBadge access={r.access_class} /></td>
                    <td className="num" title={Object.entries(gs.byEnforcement).map(([k, n]) => `${t(`data.derived.enforcement.${k}`, { defaultValue: k })}: ${n}`).join(" · ") || undefined}>
                      {f.number(gs.total)}
                    </td>
                    <td>{r.acceptance?.decided_at ? f.shortDate(r.acceptance.decided_at) : f.unknown}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {problems.length > 0 && (
          <div className="form-error small-text">
            {t("data.derived.problems", { count: problems.length })}
            <ul className="mono">{problems.map((p, i) => (
              <li key={`${p.release_ref ?? ""}#${i}`}>
                {p.release_ref ?? t("data.derived.problem_unidentified")} · {t(`data.derived.problem.${p.problem}`, { defaultValue: p.problem })}
              </li>
            ))}</ul>
          </div>
        )}
      </section>
      {chosen && <ReleaseDetail key={`${chosen.dataset_id}@${chosen.version}`} release={chosen} />}
    </div>
  );
}
