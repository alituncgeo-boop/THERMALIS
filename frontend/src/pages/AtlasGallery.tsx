import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { atlasAccepted, atlasGroups, atlasSeason, atlasRows, atlasUrl, type AtlasListing } from "./atlasModel";

const ZOOMS = [1, 1.5, 2, 3];

/** HEAT final atlası: tüm paftalar küçük önizleme; tam çözünürlük yalnız tıklanan pafta için yüklenir. */
export default function AtlasGallery({ cp, onState }: { cp: string; onState?: (ready: boolean, accepted: boolean) => void }) {
  const { t, i18n } = useTranslation();
  const uiLang: "tr" | "en" = i18n.language?.toLowerCase().startsWith("tr") ? "tr" : "en";
  const [data, setData] = useState<AtlasListing | null>(null);
  const [failed, setFailed] = useState<"auth"|"unavailable"|null>(null);
  const [revision, setRevision] = useState(0);
  const [loc, setLoc] = useState<"tr" | "en" | "">("");
  const [open, setOpen] = useState<number | null>(null);
  const [zoom, setZoom] = useState(1);
  const locale = loc || uiLang;

  useEffect(() => {
    const ac = new AbortController();
    setData(null); setFailed(null); setOpen(null); onState?.(false, false);
    fetch(atlasUrl(cp), { credentials: "same-origin", cache: "no-store", signal: ac.signal })
      .then((r) => { if (r.status === 401 || r.status === 403) throw new Error("auth"); if (!r.ok) throw new Error("unavailable"); return r.json() as Promise<AtlasListing>; })
      .then((j) => { setData(j); onState?.(j.items.length > 0, atlasAccepted(j)); })
      .catch((e) => { if (e?.name !== "AbortError") setFailed(e?.message === "auth" ? "auth" : "unavailable"); });
    return () => ac.abort();
  }, [cp, onState, revision]);

  const count = data?.items.length ?? 0;
  useEffect(() => {
    if (open === null) return undefined;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(null);
      else if (e.key === "ArrowRight") { setOpen((open + 1) % count); setZoom(1); }
      else if (e.key === "ArrowLeft") { setOpen((open + count - 1) % count); setZoom(1); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, count]);

  if (failed) return <section className="panel"><h3 className="panel-title">{t("atlas.title", { cp })}</h3><p role="alert">{t(failed === "auth" ? "heatreview.authorization_required" : "atlas.unavailable")}</p><button type="button" className="ghost-button" onClick={() => setRevision(n => n+1)}>{t("heat.refresh")}</button></section>;
  if (!data) return <section className="panel"><p role="status">{t("heatrelease.loading")}</p></section>;
  if (!count) return <section className="panel"><p className="muted">{t("atlas.empty")}</p></section>;

  const title = (i: number) => (locale === "tr" ? data.items[i].title_tr : data.items[i].title_en);
  const nf = (n: number) => n.toLocaleString(i18n.language, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const rows = atlasRows(data);
  const accepted = atlasAccepted(data);
  const item = open === null ? null : data.items[open];

  return (
    <section className="panel" aria-labelledby={`atlas-${cp}`}>
      <h3 className="panel-title" id={`atlas-${cp}`}>{t("atlas.title", { cp })}</h3>
      <div className="chip-row">
        <span className="chip">{t("atlas.count", { count })}</span>
        {accepted ? <span className="chip">{t("atlas.accepted")}</span> : <span className="badge badge-warn">{t(data.release?.acceptance === "pending_owner_acceptance" ? "atlas.pending_released" : "atlas.pending")}</span>}
        {data.release && <span className="chip">{t("atlas.release", { version: data.release.version, access: data.release.access_class })}</span>}
        <label className="small">
          {t("cp03view.map.language")}{" "}
          <select value={locale} onChange={(e) => setLoc(e.target.value as "tr" | "en")}>
            {(["tr", "en"] as const).map((l) => <option key={l} value={l}>{t(`cp03view.map.${l}`)}</option>)}
          </select>
        </label>
      </div>
      <p className="muted small">{t("atlas.lead")}</p>
      {atlasGroups(data.items).map((g) => (
      <div key={g.family ?? "all"}>
      {g.family && <h4>{t(`atlas.family.${g.family}.title`)}</h4>}
      {g.family && <p className="muted small">{t(`atlas.family.${g.family}.note`)}</p>}
      <ul className="atlas-grid">
        {g.rows.map(({ item: m, index: i }) => (
          <li key={m.id}>
            <button type="button" onClick={() => { setOpen(i); setZoom(1); }}>
              <img src={atlasUrl(cp, m.id, "thumb", locale)} alt="" loading="lazy" decoding="async" width={520} height={266} />
              <span>{title(i)}</span>
              {m.family && <span className="chip">{t(`atlas.family.${m.family}.label`)}</span>}
              {atlasSeason(m) && <span className="chip">{t(`atlas.season.${atlasSeason(m)}`)}</span>}
              {m.qa_status === "FAIL" && <span className="badge badge-warn">{t("atlas.qa_flag")}</span>}
              {typeof m.coverage_pct === "number" && m.coverage_pct < 95 && <span className="badge badge-warn">{t("atlas.low_coverage")}</span>}
            </button>
          </li>
        ))}
      </ul>
      </div>
      ))}

      <details>
        <summary className="small">{t("atlas.method_title")}</summary>
        <p className="small">{t(`atlas.method.${cp}`)}</p>
        <p className="small">{t(`atlas.limits.${cp}`)}</p>
      </details>
      <details>
        <summary className="small">{t("atlas.qa_title")}</summary>
        <div className="table-scroll">
          <table className="data-table compact">
            <thead><tr><th>{t("atlas.col_product")}</th><th>{t("atlas.col_coverage")}</th><th>{t("atlas.col_p0")}</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.product}><td>{r.product}</td><td>{nf(r.coverage)}</td><td>{r.p0 === null ? "—" : nf(r.p0)}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>

      {/* Portal: içerik katmanı üst menünün altında kalır; görüntüleyici sayfanın tamamını örtmeli. */}
      {item && open !== null && createPortal(
        <div role="dialog" aria-modal="true" aria-label={title(open)} className="atlas-viewer">
          <div className="atlas-toolbar">
            <strong>{title(open)}</strong>
            {item.family && <span className="chip">{t(`atlas.family.${item.family}.label`)}</span>}
            {atlasSeason(item) && <span className="chip">{t(`atlas.season.${atlasSeason(item)}`)}</span>}
            <span>{open + 1} / {count}</span>
            <button type="button" className="ghost-button" onClick={() => { setOpen((open + count - 1) % count); setZoom(1); }}>{t("atlas.prev")}</button>
            <button type="button" className="ghost-button" onClick={() => { setOpen((open + 1) % count); setZoom(1); }}>{t("atlas.next")}</button>
            {ZOOMS.map((z) => (
              <button key={z} type="button" aria-pressed={zoom === z} className={zoom === z ? "primary-button" : "ghost-button"}
                onClick={() => setZoom(z)}>{z === 1 ? t("atlas.fit") : `${z}×`}</button>
            ))}
            <a className="ghost-button" href={atlasUrl(cp, item.id, "sheet", locale)} download={`${item.id}_${locale}.png`}>{t("heatrelease.download")}</a>
            <button type="button" className="ghost-button" onClick={() => setOpen(null)}>{t("heatrelease.close")}</button>
          </div>
          <div className="atlas-stage">
            <img src={atlasUrl(cp, item.id, "sheet", locale)} alt={title(open)} style={{ width: `${zoom * 100}%` }}
              onClick={() => setZoom(zoom === 1 ? 2 : 1)} />
          </div>
        </div>,
        document.body,
      )}
    </section>
  );
}
