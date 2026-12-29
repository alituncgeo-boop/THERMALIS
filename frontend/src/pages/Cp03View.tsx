import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { SingleFigure, SpecPanel } from "./ReleaseArchive";
import { groupFigures, mapLabel } from "./releaseModel";

const BASE = "/api/analysis/v1/heat/istanbul/cp03";
const LIMITS = [
  "descriptive_support_only",
  "grid_30m_not_measurement",
  "no_trend_anomaly_p90_q2_cross_regime_admin_stats",
  "cp03d_waits_cp06",
] as const;

type Raster = { name: string; item: string | null; unit: string | null; nodata: number | string | null };
type Rec = {
  metric_id: string; unit: string | null; product: string | null; quality: string; period: string | null;
  min_complete_seasons: number | null; years: number[] | null; season_months: number[] | null;
  coverage: {
    domain_cells: number | null; published_domain_cells: number | null;
    published_share_of_domain: number | null; status_label: string | null;
  };
  rasters: Raster[];
};
type MapItem = { id: string; map: string; locale: "tr" | "en" };
type Results = {
  state: string; version: string; records: Rec[]; maps: MapItem[];
  verification: { all_pass: boolean; checks: { id: string; status: string }[] };
};

async function errorCode(r: Response): Promise<string> {
  try {
    const j = await r.json();
    const d = typeof j?.detail === "string" ? j.detail : j?.detail?.code ?? j?.code;
    if (typeof d === "string" && /^[a-z0-9_]{1,40}$/.test(d)) return d;
  } catch { /* gövde yok */ }
  return "default";
}

export default function Cp03View({ hideSheets = false }: { hideSheets?: boolean }) {
  const { t, i18n } = useTranslation();
  const [data, setData] = useState<Results | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const [slug, setSlug] = useState<string | null>(null);
  const [loc, setLoc] = useState<"tr" | "en">(i18n.language?.toLowerCase().startsWith("tr") ? "tr" : "en");

  useEffect(() => {
    const ac = new AbortController();
    setLoading(true);
    setErr(null);
    setData(null);
    fetch(`${BASE}/results`, {
      credentials: "same-origin", cache: "no-store", signal: ac.signal, headers: { Accept: "application/json" },
    })
      .then(async (r) => {
        if (!r.ok) throw new Error(await errorCode(r));
        return (await r.json()) as Results;
      })
      .then((d) => { setData(d); setLoading(false); })
      .catch((e) => {
        if (e?.name === "AbortError") return;
        setErr(/^[a-z0-9_]{1,40}$/.test(e?.message ?? "") ? e.message : "default");
        setLoading(false);
      });
    return () => ac.abort();
  }, [tick]);

  const slugs = useMemo(() => Array.from(new Set((data?.maps ?? []).map((m) => m.map))).sort(), [data]);
  const groups = useMemo(
    () => groupFigures(slugs.map((s) => ({ map: s, family: /-cp03-([a-z0-9]+)-/.exec(s)?.[1] ?? "other", locales: {} }))),
    [slugs],
  );
  // Varsayılan seçim yok: kullanıcı seçmeden hiçbir pafta indirilmez.
  const curSlug = slug && slugs.includes(slug) ? slug : null;
  const locales = useMemo(
    () => (data?.maps ?? []).filter((m) => m.map === curSlug).map((m) => m.locale),
    [data, curSlug],
  );
  const curLoc = locales.includes(loc) ? loc : locales[0] ?? null;
  const mapId = (data?.maps ?? []).find((m) => m.map === curSlug && m.locale === curLoc)?.id ?? null;

  const refresh = useCallback(() => setTick((n) => n + 1), []);
  const nf = (n: number | null) => (n === null ? "—" : n.toLocaleString(i18n.language));
  const pct = (n: number | null) => (n === null ? "—" : `${(n * 100).toLocaleString(i18n.language, { maximumFractionDigits: 1 })}%`);
  const checks = data?.verification.checks ?? [];
  const passed = checks.filter((c) => c.status === "PASS").length;

  return (
    <section className="panel cp03view" style={{overflowWrap:"anywhere",overflowX:"auto"}} aria-labelledby="cp03view-title">
      <header style={{ display: "flex", gap: 12, alignItems: "center", justifyContent: "space-between" }}>
        <div>
          <h3 id="cp03view-title">{t("cp03view.title")}</h3>
          <p>{t("cp03view.subtitle")}</p>
        </div>
        <button type="button" onClick={refresh} disabled={loading}>{t("cp03view.refresh")}</button>
      </header>

      <div role="note">
        <strong>{t("cp03view.limitations_title")}</strong>
        <ul>
          {LIMITS.map((k) => <li key={k}>{t(`cp03view.limitations.${k}`)}</li>)}
        </ul>
      </div>

      {loading && <p role="status">{t("cp03view.loading")}</p>}
      {err && <p role="alert">{t(`cp03view.errors.${err}`, { defaultValue: t("cp03view.errors.default") })}</p>}

      {data && (
        <>
          <p>
            <strong>{data.version} · {t("cp03view.state")}:</strong> {t(`cp03view.states.${data.state}`, { defaultValue: data.state })}
            {" · "}
            {data.verification.all_pass
              ? t("cp03view.verification_pass", { count: checks.length })
              : t("cp03view.verification_fail", { passed, count: checks.length })}
          </p>

          <table className="data-table compact" style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
            <thead>
              <tr>
                <th align="left">{t("cp03view.columns.quality")}</th>
                <th align="left">{t("cp03view.columns.metric")}</th>
                <th align="left">{t("cp03view.columns.period")}</th>
                <th align="left">{t("cp03view.columns.support")}</th>
                <th align="left">{t("cp03view.columns.coverage")}</th>
                <th align="left">{t("cp03view.columns.status")}</th>
                <th align="left">{t("cp03view.columns.rasters")}</th>
              </tr>
            </thead>
            <tbody>
              {data.records.map((r, i) => (
                <tr key={`${r.quality}-${r.period}-${i}`}>
                  <td>{r.quality}</td>
                  <td><code>{r.metric_id}</code>{r.unit ? ` (${r.unit})` : ""}</td>
                  <td>{r.product} · {r.period ?? "—"}</td>
                  <td>
                    {r.min_complete_seasons !== null
                      ? t("cp03view.seasons", { count: r.min_complete_seasons })
                      : "—"}
                    {r.years ? ` · ${r.years.join("–")}` : ""}
                    {r.season_months ? ` · ${t("cp03view.months")} ${r.season_months.join(",")}` : ""}
                  </td>
                  <td>
                    {nf(r.coverage.published_domain_cells)} / {nf(r.coverage.domain_cells)}
                    {" ("}{pct(r.coverage.published_share_of_domain)}{")"}
                  </td>
                  <td>{r.coverage.status_label ?? "—"}</td>
                  <td>{r.rasters.length ? r.rasters.map((x) => x.name).join(", ") : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>

          {!hideSheets && <h4>{t("cp03view.map.title")}</h4>}
          {hideSheets ? null : slugs.length > 0 ? (
            <>
              <p className="muted small">{t("cp03view.map.count", { count: slugs.length })}</p>
              <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
                <label>
                  {t("cp03view.map.select")}{" "}
                  <select value={curSlug ?? ""} onChange={(e) => setSlug(e.target.value || null)}>
                    <option value="">{t("heatrelease.choose")}</option>
                    {groups.map((g) => (
                      <optgroup key={g.family} label={t(`heatrelease.family.${g.family}`)}>
                        {g.maps.map((m) => <option key={m.map} value={m.map}>{mapLabel(m.map)}</option>)}
                      </optgroup>
                    ))}
                  </select>
                </label>
                {locales.length > 0 && (
                  <label>
                    {t("cp03view.map.language")}{" "}
                    <select value={curLoc ?? ""} onChange={(e) => setLoc(e.target.value as "tr" | "en")}>
                      {locales.map((l) => <option key={l} value={l}>{t(`cp03view.map.${l}`)}</option>)}
                    </select>
                  </label>
                )}
              </div>
              <SpecPanel url={mapId ? `${BASE}/maps/${mapId}/spec` : null} />
              <SingleFigure url={mapId ? `${BASE}/maps/${mapId}` : null} alt={t("cp03view.map.alt")} />
            </>
          ) : (
            <p>{t("cp03view.map.none")}</p>
          )}
        </>
      )}
    </section>
  );
}
