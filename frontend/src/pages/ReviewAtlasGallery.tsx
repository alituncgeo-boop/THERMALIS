import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { reviewCheckpoints, reviewUrl, validPrimaryReviewListing, cp03DisplaySelection, cp01DisplaySelection, type ReviewCheckpoint, type ReviewListing } from "./reviewAtlasModel";

const ZOOMS = [1, 1.5, 2, 3];
type PanelState = { cp: ReviewCheckpoint; data: ReviewListing | null; loading: boolean; error: "auth" | "unavailable" | null };

export default function ReviewAtlasGallery({ checkpoint, onCp03Adopted, onCp01Adopted }: { checkpoint: string; onCp03Adopted?: (adopted: boolean) => void; onCp01Adopted?: (adopted: boolean) => void }) {
  const { t, i18n } = useTranslation();
  const lang = i18n.language?.toLowerCase().startsWith("tr") ? "tr" : "en";
  const [locale, setLocale] = useState<"tr" | "en" | "">("");
  const loc = locale || lang;
  const [panels, setPanels] = useState<PanelState[]>([]);
  const [opened, setOpened] = useState<{ cp: ReviewCheckpoint; index: number; qa?: boolean } | null>(null);
  const [zoom, setZoom] = useState(1);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    const cps = reviewCheckpoints(checkpoint);
    const ac = new AbortController();
    setOpened(null);
    setPanels(cps.map(cp => ({ cp, data: null, loading: true, error: null })));
    for (const cp of cps) {
      fetch(reviewUrl(cp), { credentials: "same-origin", cache: "no-store", signal: ac.signal })
        .then(async r => {
          if (r.status === 401 || r.status === 403) throw new Error("auth");
          if (r.status === 404 && cp === "CP05") return null;
          if (!r.ok) throw new Error("unavailable");
          const j: unknown = await r.json();
          if (!validPrimaryReviewListing(j, cp)) throw new Error("unavailable");
          return j;
        }).then(data => {
          if (!ac.signal.aborted) setPanels(prev => prev.map(p => p.cp === cp ? { cp, data, loading: false, error: null } : p));
        }).catch(e => {
          if (!ac.signal.aborted && e?.name !== "AbortError") setPanels(prev => prev.map(p => p.cp === cp ? { cp, data: null, loading: false, error: e?.message === "auth" ? "auth" : "unavailable" } : p));
        });
    }
    return () => ac.abort();
  }, [checkpoint, revision]);

  const selection = checkpoint==="CP01" ? cp01DisplaySelection(panels.find(p=>p.cp==="CP01-RECOMPUTE")?.data) : cp03DisplaySelection(panels.find(p=>p.cp==="CP03")?.data);
  const adopted = Boolean(selection);
  useEffect(() => {
    if (checkpoint === "CP03") onCp03Adopted?.(adopted);
    if (checkpoint === "CP01") onCp01Adopted?.(adopted);
  }, [checkpoint, adopted, onCp03Adopted, onCp01Adopted]);
  const openedPanel = opened && panels.find(p => p.cp === opened.cp)?.data;
  const openedItems = opened && (opened.cp === "CP03" || opened.cp==="CP01-RECOMPUTE") && selection ? (opened.qa ? selection.qa : selection.main) : openedPanel?.items;
  const openedItem = opened && openedItems ? openedItems[opened.index] : null;
  const count = openedItems?.length ?? 0;
  const title = (m: ReviewListing["items"][number]) => loc === "tr" ? m.title_tr : m.title_en;
  const move = (step: number) => {
    if (opened && count) { setOpened({ ...opened, index: (opened.index + step + count) % count }); setZoom(1); }
  };
  useEffect(() => {
    if (!opened || !count) return;
    const handle = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpened(null);
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        const step = e.key === "ArrowRight" ? 1 : -1;
        setOpened(previous => previous ? { ...previous, index: (previous.index + step + count) % count } : null);
        setZoom(1);
      }
    };
    window.addEventListener("keydown", handle);
    return () => window.removeEventListener("keydown", handle);
  }, [opened, count]);

  if (!reviewCheckpoints(checkpoint).length) return null;
  const tiles = (p: PanelState, items: ReviewListing["items"], qa = false) => (
    <ul className="atlas-grid">
      {items.map((m, i) => (
        <li key={m.map_id}>
          <button type="button" onClick={() => { setOpened({ cp: p.cp, index: i, qa }); setZoom(1); }}>
            <img src={reviewUrl(p.cp, m.map_id, "thumb", loc)} alt="" loading="lazy" decoding="async" width={520} height={266} />
            <span>{title(m)}</span>
            <span className="chip">{t("heatreview.scope", { value: m.scope })}</span>
            {typeof m.coverage_pct === "number" && Number.isFinite(m.coverage_pct) &&
              <span className="chip">{t("heatreview.coverage", { value: m.coverage_pct.toLocaleString(i18n.language, { maximumFractionDigits: 2 }) })}</span>}
          </button>
        </li>
      ))}
    </ul>
  );
  return (
    <section className="panel" aria-labelledby="heat-review-atlas-title">
      <div className="panel-head">
        <h3 id="heat-review-atlas-title" className="panel-title">{t(adopted ? "heatreview.current" : "heatreview.title")}</h3>
        <button type="button" className="ghost-button" onClick={() => setRevision(n => n + 1)}>{t("heat.refresh")}</button>
      </div>
      <div className="chip-row">
        <span className="badge badge-warn">{t("heatreview.pending")}</span>
        <span className="chip">{t("heatreview.not_input")}</span>
        <label className="small">
          {t("cp03view.map.language")}{" "}
          <select value={loc} onChange={e => setLocale(e.target.value as "tr" | "en")}>
            {(["tr", "en"] as const).map(l => <option key={l} value={l}>{t(`cp03view.map.${l}`)}</option>)}
          </select>
        </label>
      </div>
      <p className="muted small">{t(adopted ? (checkpoint==="CP01" ? "heatreview.cp01_adopted_note" : "heatreview.cp03_adopted_note") : "heatreview.lead")}</p>
      {checkpoint === "CP05" && <p className="muted small">{t("heatreview.cp05_limits")}</p>}
      {panels.map(p => (
        <div key={p.cp} className="review-atlas-group">
          <h4>{t(adopted ? (checkpoint==="CP01" ? "heatreview.cp01_main" : "heatreview.cp03_main") : `heatreview.group.${p.cp}`)}{p.data ? ` (${selection?.main.length ?? p.data.items.length})` : ""}</h4>
          {p.loading && <p role="status" className="muted small">{t("heatrelease.loading")}</p>}
          {p.error && <p role="alert" className="notice-warn">{t(p.error === "auth" ? "heatreview.authorization_required" : "heatreview.unavailable")}</p>}
          {!p.loading && !p.error && !p.data && <p className="muted small">{t("heatreview.empty")}</p>}
          {p.data && tiles(p, selection?.main ?? p.data.items)}
          {p.data && selection && selection.qa.length>0 && <details className="muted small">
            <summary>{t("heatreview.cp03_qa")} ({selection.qa.length})</summary>
            {tiles(p, selection.qa, true)}
          </details>}
        </div>
      ))}
      {opened && openedItem && createPortal(
        <div role="dialog" aria-modal="true" aria-label={title(openedItem)} className="atlas-viewer">
          <div className="atlas-toolbar">
            <strong>{title(openedItem)}</strong>
            <span className="badge badge-warn">{t("heatreview.pending")}</span>
            <span>{opened.index + 1} / {count}</span>
            <button type="button" className="ghost-button" onClick={() => move(-1)}>{t("atlas.prev")}</button>
            <button type="button" className="ghost-button" onClick={() => move(1)}>{t("atlas.next")}</button>
            {ZOOMS.map(z => <button key={z} type="button" aria-pressed={zoom === z}
              className={zoom === z ? "primary-button" : "ghost-button"} onClick={() => setZoom(z)}>{z === 1 ? t("atlas.fit") : `${z}×`}</button>)}
            <a className="ghost-button" href={reviewUrl(opened.cp, openedItem.map_id, "sheet", loc)} download={`${openedItem.map_id}_${loc}.png`}>{t("heatrelease.download")}</a>
            <button type="button" className="ghost-button" onClick={() => setOpened(null)}>{t("heatrelease.close")}</button>
          </div>
          <div className="atlas-stage">
            <img src={reviewUrl(opened.cp, openedItem.map_id, "sheet", loc)} alt={title(openedItem)}
              style={{ width: `${zoom * 100}%` }} onClick={() => setZoom(zoom === 1 ? 2 : 1)} />
          </div>
        </div>, document.body
      )}
    </section>
  );
}
