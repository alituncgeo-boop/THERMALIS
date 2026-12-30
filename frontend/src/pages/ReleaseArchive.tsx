import { useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import {
  categoryKey, formatBytes, groupFigures, mapLabel, pickLocale, visibleCategories,
  type ItemDetail, type MapSpecSummary, type ReleaseCategory, type ReleaseListing,
} from "./releaseModel";

const BASE = "/api/analysis/v1/heat/istanbul/release";
const CODE_RE = /^[a-z0-9_]{1,40}$/;

async function errorCode(r: Response): Promise<string> {
  try {
    const j = await r.json();
    const d = typeof j?.detail === "string" ? j.detail : j?.detail?.code ?? j?.code;
    if (typeof d === "string" && CODE_RE.test(d)) return d;
  } catch { /* gövde yok */ }
  return "default";
}

/** Yalnız verilen tek URL'yi (seçilmiş figür) indirir; tıklanınca tam ekran büyütür. */
export function SingleFigure({ url, alt }: { url: string | null; alt: string }) {
  const { t } = useTranslation();
  const [blob, setBlob] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [zoom, setZoom] = useState(false);

  useEffect(() => {
    setBlob(null); setFailed(false); setZoom(false);
    if (!url) return undefined;
    const ac = new AbortController();
    let obj: string | null = null;
    fetch(url, { credentials: "same-origin", cache: "no-store", signal: ac.signal })
      .then((r) => {
        if (!r.ok || r.headers.get("content-type") !== "image/png") throw new Error("map");
        return r.blob();
      })
      .then((b) => { obj = URL.createObjectURL(b); setBlob(obj); })
      .catch((e) => { if (e?.name !== "AbortError") setFailed(true); });
    return () => { ac.abort(); if (obj) URL.revokeObjectURL(obj); };
  }, [url]);

  useEffect(() => {
    if (!zoom) return undefined;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setZoom(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [zoom]);

  if (!url) return <p className="muted small">{t("heatrelease.select_prompt")}</p>;
  if (failed) return <p role="alert">{t("heatrelease.figure_failed")}</p>;
  if (!blob) return <p role="status">{t("heatrelease.loading")}</p>;
  return (
    <>
      <button type="button" className="heat-figure-button" onClick={() => setZoom(true)} title={t("heatrelease.enlarge")}
        style={{ padding: 0, border: 0, background: "none", cursor: "zoom-in", display: "block", maxWidth: "100%" }}>
        <img src={blob} alt={alt} style={{ maxWidth: "100%", display: "block" }} />
      </button>
      <p className="muted small">{t("heatrelease.enlarge_hint")}</p>
      {/* Portal: içerik katmanı üst menünün altında kalır. */}
      {zoom && createPortal(
        <div role="dialog" aria-modal="true" aria-label={alt} onClick={() => setZoom(false)}
          style={{ position: "fixed", inset: 0, zIndex: 1000, background: "rgba(0,0,0,0.85)", overflow: "auto",
            display: "flex", alignItems: "flex-start", justifyContent: "center", padding: 16, cursor: "zoom-out" }}>
          <button type="button" className="ghost-button" onClick={() => setZoom(false)}
            style={{ position: "fixed", top: 12, right: 12 }}>{t("heatrelease.close")}</button>
          <img src={blob} alt={alt} style={{ maxWidth: "none", width: "min(2400px, 100%)", height: "auto" }} />
        </div>,
        document.body,
      )}
    </>
  );
}

/** Seçilen paftanın yayın içindeki MapSpec özeti: hangi metrik, dönem, birim, destek, platform/ürün, statü. */
export function SpecPanel({ url }: { url: string | null }) {
  const { t, i18n } = useTranslation();
  const [spec, setSpec] = useState<MapSpecSummary | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setSpec(null); setErr(null);
    if (!url) return undefined;
    const ac = new AbortController();
    fetch(url, { credentials: "same-origin", cache: "no-store", signal: ac.signal, headers: { Accept: "application/json" } })
      .then(async (r) => { if (!r.ok) throw new Error(await errorCode(r)); return (await r.json()) as MapSpecSummary; })
      .then(setSpec)
      .catch((e) => { if (e?.name !== "AbortError") setErr(CODE_RE.test(e?.message ?? "") ? e.message : "default"); });
    return () => ac.abort();
  }, [url]);
  if (!url) return null;
  if (err) return <p className="muted small">{t(`heatrelease.errors.${err}`, { defaultValue: t("heatrelease.errors.default") })}</p>;
  if (!spec) return <p role="status" className="muted small">{t("heatrelease.loading")}</p>;
  const tr = i18n.language?.toLowerCase().startsWith("tr");
  const title = (tr ? spec.title.tr : spec.title.en) ?? spec.title.en ?? spec.title.tr;
  const sub = (tr ? spec.subtitle.tr : spec.subtitle.en) ?? null;
  const rng = spec.display_range && spec.display_range.every((x) => x !== null)
    ? `${spec.display_range[0]} – ${spec.display_range[1]}${spec.unit ? ` ${spec.unit}` : ""}` : null;
  const rows: [string, string | null][] = [
    ["variable", spec.variable_id], ["quantity", spec.quantity_kind], ["unit", spec.unit],
    ["period", spec.analysis_period], ["temporal_support", spec.temporal_support],
    ["acquisition_time", spec.acquisition_time], ["aggregation", spec.aggregation_method],
    ["measurement_support", spec.measurement_support], ["product", spec.product_id],
    ["stage", spec.analysis_stage], ["comparison_group", spec.comparison_group_id],
    ["display_range", rng], ["palette", spec.palette_id], ["acceptance", spec.acceptance_status],
  ];
  return (
    <div className="heat-spec">
      {title && <p><strong>{title}</strong>{sub ? <> — {sub}</> : null}</p>}
      <dl className="kv">
        {rows.filter(([, v]) => v).map(([k, v]) => (
          <div className="kv-row" key={k}><dt>{t(`heatrelease.spec.${k}`)}</dt><dd>{v}</dd></div>
        ))}
      </dl>
      {spec.limitations.length > 0 && (
        <details>
          <summary className="small">{t("heatrelease.spec.limitations", { count: spec.limitations.length })}</summary>
          <ul className="small">{spec.limitations.map((x, i) => <li key={i}>{x}</li>)}</ul>
        </details>
      )}
      {spec.attribution?.length > 0 && (
        <p className="small">{t("heatrelease.spec.attribution")}: {spec.attribution.join(" · ")}</p>
      )}
      <p className="muted small">{t("heatrelease.spec.source_note")}</p>
    </div>
  );
}

/** Seçilen TEK üyenin önizlemesi ve isteğe bağlı indirmesi. Raster/ikili üyeler yalnız indirilince okunur. */
export function ItemViewer({ url, name }: { url: string; name: string }) {
  const { t, i18n } = useTranslation();
  const [item, setItem] = useState<ItemDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setItem(null); setErr(null);
    const ac = new AbortController();
    fetch(url, { credentials: "same-origin", cache: "no-store", signal: ac.signal, headers: { Accept: "application/json" } })
      .then(async (r) => { if (!r.ok) throw new Error(await errorCode(r)); return (await r.json()) as ItemDetail; })
      .then(setItem)
      .catch((e) => { if (e?.name !== "AbortError") setErr(CODE_RE.test(e?.message ?? "") ? e.message : "default"); });
    return () => ac.abort();
  }, [url]);
  if (err) return <p role="alert">{t(`heatrelease.errors.${err}`, { defaultValue: t("heatrelease.errors.default") })}</p>;
  if (!item) return <p role="status">{t("heatrelease.loading")}</p>;
  return (
    <div>
      <dl className="kv">
        <div className="kv-row"><dt>{t("heatrelease.item_path")}</dt><dd><code>{item.path}</code></dd></div>
        <div className="kv-row"><dt>{t("heatrelease.item_size")}</dt><dd>{formatBytes(item.size, i18n.language)}</dd></div>
        <div className="kv-row"><dt>SHA-256</dt><dd><code className="small">{item.sha256}</code></dd></div>
      </dl>
      {item.gates.length > 0 && (
        <p className="small" role="note">
          <span className="badge badge-warn">{t("heatrelease.gated")}</span>{" "}
          {item.gates.map((g) => `${g.id} · ${g.enforcement}`).join(" — ")}
        </p>
      )}
      <p><a className="ghost-button" href={`${url}/file`} download={name}>{t("heatrelease.download")}</a></p>
      {item.kind === "image" && <SingleFigure url={`${url}/file`} alt={name} />}
      {item.kind === "binary" && <p className="muted small">{t("heatrelease.no_preview")}</p>}
      {item.kind === "text" && (
        <>
          <pre className="small" style={{ maxHeight: 420, overflow: "auto", whiteSpace: "pre-wrap" }}>{item.text}</pre>
          {item.truncated && <p className="muted small">{t("heatrelease.preview_truncated")}</p>}
        </>
      )}
      {item.kind === "table" && (
        <>
          <div style={{ maxHeight: 420, overflow: "auto" }}>
            <table className="small">
              <thead><tr>{(item.columns ?? []).map((c, i) => <th key={i} align="left">{c}</th>)}</tr></thead>
              <tbody>
                {(item.rows ?? []).map((r, i) => <tr key={i}>{r.map((x, j) => <td key={j}>{x}</td>)}</tr>)}
              </tbody>
            </table>
          </div>
          <p className="muted small">{t("heatrelease.rows_shown", { shown: item.rows?.length ?? 0, total: item.total_rows ?? 0 })}</p>
        </>
      )}
    </div>
  );
}

/** Kabul edilmiş + yayımlanmış CP sürümünün tüm çıktıları: kategori → öğe seçimi. Varsayılan seçim yoktur; yalnız
 * seçilen TEK pafta (ve onun MapSpec'i) indirilir, belge/tablo/raster öğeleri yalnız ad + boyut olarak listelenir. */
const NO_EXCLUDE: ReleaseCategory[] = [];

export default function ReleaseArchive({ cp, exclude = NO_EXCLUDE }: { cp: "CP01" | "CP02" | "CP03"; exclude?: ReleaseCategory[] }) {
  const { t, i18n } = useTranslation();
  const [data, setData] = useState<ReleaseListing | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const [cat, setCat] = useState<ReleaseCategory | "">("");
  const [mapSel, setMapSel] = useState("");
  const [itemSel, setItemSel] = useState("");
  const [loc, setLoc] = useState<string>(i18n.language?.toLowerCase().startsWith("tr") ? "tr" : "en");

  useEffect(() => {
    const ac = new AbortController();
    setLoading(true); setErr(null); setData(null); setCat(""); setMapSel(""); setItemSel("");
    fetch(`${BASE}/${cp}`, { credentials: "same-origin", cache: "no-store", signal: ac.signal, headers: { Accept: "application/json" } })
      .then(async (r) => { if (!r.ok) throw new Error(await errorCode(r)); return (await r.json()) as ReleaseListing; })
      .then((d) => { setData(d); setLoading(false); })
      .catch((e) => {
        if (e?.name === "AbortError") return;
        setErr(CODE_RE.test(e?.message ?? "") ? e.message : "default"); setLoading(false);
      });
    return () => ac.abort();
  }, [cp, tick]);

  const cats = useMemo(() => {
    if (!data) return [];
    const counts = { ...data.counts };
    if (data.figures.length) counts.atlas_sheet = data.figures.length;   // pafta sayısı (dil sürümü değil)
    return visibleCategories(counts, exclude);
  }, [data, exclude]);
  const groups = useMemo(() => groupFigures(data?.figures ?? []), [data]);
  const fig = data?.figures.find((f) => f.map === mapSel) ?? null;
  const figLocales = fig ? (["tr", "en"] as const).filter((l) => fig.locales[l]) : [];
  const curLoc = pickLocale(figLocales, loc);
  const figId = fig && curLoc ? fig.locales[curLoc as "tr" | "en"] ?? null : null;
  const items = useMemo(() => (data?.items ?? []).filter((x) => categoryKey(x.category) === cat), [data, cat]);
  const item = items.find((x) => x.path === itemSel) ?? null;

  return (
    <section className="panel" aria-labelledby={`release-${cp}`} style={{ overflowWrap: "anywhere" }}>
      <header style={{ display: "flex", gap: 12, alignItems: "center", justifyContent: "space-between" }}>
        <div>
          <h3 className="panel-title" id={`release-${cp}`}>{t("heatrelease.title", { cp })}</h3>
          <p className="panel-lead">{t("heatrelease.lead")}</p>
        </div>
        <button type="button" className="ghost-button" onClick={() => setTick((n) => n + 1)} disabled={loading}>{t("heatrelease.refresh")}</button>
      </header>
      {loading && <p role="status">{t("heatrelease.loading")}</p>}
      {err && <p role="alert">{t(`heatrelease.errors.${err}`, { defaultValue: t("heatrelease.errors.default") })}</p>}
      {data && (
        <>
          <div className="chip-row">
            <span className="chip">{t("heatrelease.version", { version: data.version })}</span>
            <span className="chip">{t(`heat.cp_state.${data.state === "owner_accepted" ? "accepted" : data.state}`, { defaultValue: data.state })}</span>
            {data.status && <span className="chip">{t(`heatrelease.status.${data.status}`, { defaultValue: data.status })}</span>}
            {data.access_class && <span className="chip">{data.access_class}</span>}
            <span className="chip">{t("heatrelease.objects", { count: data.objects })}</span>
            <span className="chip">{t("heatrelease.objects_split", { payload: data.payload_objects, records: data.record_objects })}</span>
            {data.stale && <span className="badge badge-warn">{t("heatrelease.stale")}</span>}
          </div>
          {(data.limitations.length > 0 || data.gates.length > 0) && (
            <details>
              <summary className="small">{t("heatrelease.restrictions", { count: data.limitations.length + data.gates.length })}</summary>
              <ul className="small">
                {data.gates.map((g, i) => <li key={`g${i}`}><code>{g.id}</code> · {g.enforcement}</li>)}
                {data.limitations.map((x, i) => <li key={`l${i}`}>{x}</li>)}
              </ul>
            </details>
          )}
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap", marginTop: 12 }}>
            <label>
              {t("heatrelease.category")}{" "}
              <select value={cat} onChange={(e) => { setCat(e.target.value as ReleaseCategory); setMapSel(""); setItemSel(""); }}>
                <option value="">{t("heatrelease.choose")}</option>
                {cats.map((c) => <option key={c.key} value={c.key}>{t(`heatrelease.cat.${c.key}`)} ({c.count})</option>)}
              </select>
            </label>
            {cat === "atlas_sheet" && (
              <>
                <label>
                  {t("heatrelease.map")}{" "}
                  <select value={mapSel} onChange={(e) => setMapSel(e.target.value)}>
                    <option value="">{t("heatrelease.choose")}</option>
                    {groups.map((g) => (
                      <optgroup key={g.family} label={t(`heatrelease.family.${g.family}`)}>
                        {g.maps.map((m) => <option key={m.map} value={m.map}>{mapLabel(m.map)}</option>)}
                      </optgroup>
                    ))}
                  </select>
                </label>
                {figLocales.length > 0 && (
                  <label>
                    {t("cp03view.map.language")}{" "}
                    <select value={curLoc ?? ""} onChange={(e) => setLoc(e.target.value)}>
                      {figLocales.map((l) => <option key={l} value={l}>{t(`cp03view.map.${l}`)}</option>)}
                    </select>
                  </label>
                )}
              </>
            )}
            {cat && cat !== "atlas_sheet" && (
              <label>
                {t("heatrelease.item")}{" "}
                <select value={itemSel} onChange={(e) => setItemSel(e.target.value)} style={{ maxWidth: "60ch" }}>
                  <option value="">{t("heatrelease.choose")}</option>
                  {items.map((x) => <option key={x.path} value={x.path}>{x.path}</option>)}
                </select>
              </label>
            )}
          </div>
          {cat === "atlas_sheet" && (
            <div style={{ marginTop: 12 }}>
              <SpecPanel url={figId ? `${BASE}/${cp}/figure/${figId}/spec` : null} />
              <SingleFigure url={figId ? `${BASE}/${cp}/figure/${figId}` : null} alt={fig ? mapLabel(fig.map) : ""} />
            </div>
          )}
          {cat && cat !== "atlas_sheet" && (
            <div style={{ marginTop: 12 }}>
              {item ? <ItemViewer url={`${BASE}/${cp}/item/${item.id}`} name={item.name} />
                : <p className="muted small">{t("heatrelease.select_prompt")}</p>}
              <p className="muted small">{t("heatrelease.item_note")}</p>
              {data.items_truncated && <p className="muted small">{t("heatrelease.truncated")}</p>}
            </div>
          )}
        </>
      )}
    </section>
  );
}
