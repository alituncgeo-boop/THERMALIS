import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { SingleFigure } from "./ReleaseArchive";
import { formatBytes } from "./releaseModel";

const BASE = "/api/analysis/v1/heat/istanbul/cp04-review";
const METHOD = ["data", "grid", "quality", "scale", "season", "period", "contrast", "diagnostics"] as const;
const LIMITS = ["pending", "heuristic", "selective", "platforms", "no_local", "no_daily", "no_trend", "not_air", "area", "datum"] as const;
const KINDS = ["absolute", "contrast", "support", "admin"] as const;

interface Sheet { id: string; kind: string; platform: string; phase: string; locale: "tr" | "en" }
interface Product { id: string; platform: string; phase: string; profile: string; supported_cells: number; p10_p50_p90: number[] | null; unit: string }
interface Coverage { product: string; layer: string; units: number; absent: number; less_than_half: number }
interface Review {
  status: string; package_sha256: string; sheets: Sheet[]; products: Product[]; coverage: Coverage[];
  files: { id: string; name: string; size: number }[];
}

/** CP04 MODIS özel inceleme paketi (REVIEW_PENDING): yalnız seçilen pafta okunur; mahalle değeri gösterilmez. */
export default function Cp04Review({ hideSheets = false, atlasAccepted = false }: { hideSheets?: boolean; atlasAccepted?: boolean }) {
  const { t, i18n } = useTranslation();
  const lang: "tr" | "en" = i18n.language?.toLowerCase().startsWith("tr") ? "tr" : "en";
  const [data, setData] = useState<Review | null>(null);
  const [failed, setFailed] = useState(false);
  const [key, setKey] = useState("");
  const [loc, setLoc] = useState<"tr" | "en">(lang);
  const [caption, setCaption] = useState<string | null>(null);
  const [fileId, setFileId] = useState("");

  useEffect(() => {
    const ac = new AbortController();
    fetch(BASE, { credentials: "same-origin", cache: "no-store", signal: ac.signal })
      .then((r) => { if (!r.ok) throw new Error("review"); return r.json() as Promise<Review>; })
      .then(setData)
      .catch((e) => { if (e?.name !== "AbortError") setFailed(true); });
    return () => ac.abort();
  }, []);

  const keyOf = (s: Sheet) => `${s.kind}:${s.platform}:${s.phase}`;
  const sheet = data?.sheets.find((s) => keyOf(s) === key && s.locale === loc) ?? null;
  const sheetId = sheet?.id ?? null;

  useEffect(() => {
    setCaption(null);
    if (!sheetId) return undefined;
    const ac = new AbortController();
    fetch(`${BASE}/sheet/${sheetId}/caption`, { credentials: "same-origin", cache: "no-store", signal: ac.signal })
      .then((r) => (r.ok ? r.json() : null))
      .then((j) => setCaption(j?.caption ?? null))
      .catch(() => { /* altyazı isteğe bağlı */ });
    return () => ac.abort();
  }, [sheetId]);

  if (failed) return <section className="panel"><p role="alert">{t("cp04review.unavailable")}</p></section>;
  if (!data) return <section className="panel"><p role="status">{t("heatrelease.loading")}</p></section>;

  const limits = LIMITS.filter((k) => !(atlasAccepted && k === "pending"));
  const nf = (n: number, d = 0) => n.toLocaleString(i18n.language, { maximumFractionDigits: d });
  const label = (s: Sheet) => `${s.platform} · ${t(`cp04review.phase.${s.phase}`)}`;
  const unique = data.sheets.filter((s) => s.locale === loc);
  const file = data.files.find((f) => f.id === fileId) ?? null;
  const primary = data.products.filter((p) => p.profile === "00_primary");

  return (
    <section className="panel" aria-labelledby="cp04review-title" style={{ overflowWrap: "anywhere" }}>
      <h3 className="panel-title" id="cp04review-title">{t("cp04review.title")}</h3>
      <div className="chip-row">
        {!atlasAccepted && <span className="badge badge-warn">{data.status}</span>}
        <span className="chip">{t(atlasAccepted ? "cp04review.atlas_accepted" : "cp04review.not_accepted")}</span>
      </div>
      <p className="panel-lead">{t(atlasAccepted ? "cp04review.lead_accepted" : "cp04review.lead")}</p>

      <details>
        <summary className="small">{t("cp04review.method_title")}</summary>
        <ul className="small">{METHOD.map((k) => <li key={k}>{t(`cp04review.method.${k}`)}</li>)}</ul>
      </details>
      <details open>
        <summary className="small">{t("cp04review.limits_title", { count: limits.length })}</summary>
        <ul className="small">{limits.map((k) => <li key={k}>{t(`cp04review.limits.${k}`)}</li>)}</ul>
      </details>

      <h4>{t("cp04review.regional_title")}</h4>
      <p className="muted small">{t("cp04review.regional_note")}</p>
      <table className="small">
        <thead><tr>{["product", "unit", "cells", "p10", "p50", "p90"].map((c) => <th key={c} align="left">{t(`cp04review.col.${c}`)}</th>)}</tr></thead>
        <tbody>
          {primary.map((p) => (
            <tr key={p.id}>
              <td>{p.platform} · {t(`cp04review.phase.${p.phase}`)}</td>
              <td>{p.unit === "C" ? "°C" : p.unit}</td>
              <td>{nf(p.supported_cells)}</td>
              {(p.p10_p50_p90 ?? [null, null, null]).map((v, i) => <td key={i}>{v === null ? "—" : nf(v, 1)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>

      {!hideSheets && (
      <>
      <h4>{t("cp04review.maps_title")}</h4>
      <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
        <label>
          {t("heatrelease.map")}{" "}
          <select value={key} onChange={(e) => setKey(e.target.value)}>
            <option value="">{t("heatrelease.choose")}</option>
            {KINDS.map((k) => (
              <optgroup key={k} label={t(`cp04review.kind.${k}`)}>
                {unique.filter((s) => s.kind === k).map((s) => <option key={keyOf(s)} value={keyOf(s)}>{label(s)}</option>)}
              </optgroup>
            ))}
          </select>
        </label>
        <label>
          {t("cp03view.map.language")}{" "}
          <select value={loc} onChange={(e) => setLoc(e.target.value as "tr" | "en")}>
            {(["tr", "en"] as const).map((l) => <option key={l} value={l}>{t(`cp03view.map.${l}`)}</option>)}
          </select>
        </label>
      </div>
      {sheet && (
        <dl className="kv">
          <div className="kv-row"><dt>{t("cp04review.field.title")}</dt><dd>{label(sheet)} — {t(`cp04review.kind.${sheet.kind}`)}</dd></div>
          <div className="kv-row"><dt>{t("cp04review.field.metric")}</dt><dd>{t(`cp04review.metric.${sheet.kind}`)}</dd></div>
          <div className="kv-row"><dt>{t("cp04review.field.period")}</dt><dd>{t("cp04review.period")}</dd></div>
          <div className="kv-row"><dt>{t("cp04review.field.unit")}</dt><dd>{t(`cp04review.unit.${sheet.kind}`)}</dd></div>
          <div className="kv-row"><dt>{t("cp04review.field.support")}</dt><dd>{t("cp04review.support_text")}</dd></div>
          {caption && <div className="kv-row"><dt>{t("cp04review.field.source")}</dt><dd>{caption}</dd></div>}
        </dl>
      )}
      <SingleFigure url={sheet ? `${BASE}/sheet/${sheet.id}` : null} alt={sheet ? label(sheet) : ""} />
      </>
      )}

      <h4>{t("cp04review.coverage_title")}</h4>
      <p className="muted small">{t("cp04review.coverage_note")}</p>
      <table className="small">
        <thead><tr>{["product", "layer", "units", "absent", "half"].map((c) => <th key={c} align="left">{t(`cp04review.col.${c}`)}</th>)}</tr></thead>
        <tbody>
          {data.coverage.map((c) => (
            <tr key={`${c.product}-${c.layer}`}>
              <td><code>{c.product.replace("_K04_00_primary", "")}</code></td>
              <td>{t(`cp04review.layer.${c.layer}`, { defaultValue: c.layer })}</td>
              <td>{nf(c.units)}</td><td>{nf(c.absent)}</td><td>{nf(c.less_than_half)}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h4>{t("cp04review.files_title")}</h4>
      <p className="muted small">{t("cp04review.files_note")}</p>
      <label>
        {t("heatrelease.item")}{" "}
        <select value={fileId} onChange={(e) => setFileId(e.target.value)} style={{ maxWidth: "60ch" }}>
          <option value="">{t("heatrelease.choose")}</option>
          {data.files.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
        </select>
      </label>
      {file && (
        <p>
          <a className="ghost-button" href={`${BASE}/file/${file.id}`} download={file.name}>{t("heatrelease.download")}</a>{" "}
          <span className="muted small">{formatBytes(file.size, i18n.language)}</span>
        </p>
      )}
      <p className="muted small">SHA-256 <code>{data.package_sha256}</code></p>
    </section>
  );
}
