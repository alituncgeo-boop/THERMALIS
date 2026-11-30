import { Check, ChevronDown, ChevronRight, Lock, Tags } from "lucide-react";
import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api, errorKey, type AnalysisDefinition, type AnalysisInventory, type CatalogCollections, type SessionStatus } from "../api";
import { collectionTitle, pick, UNTAGGED } from "./catalogModel";
import { useDataFormat } from "./DataCatalog";

/* ---------- paylaşılan analiz envanteri (tek istek; değişiklikten sonra yenilenir) ---------- */
let cache: AnalysisInventory | null = null;
const listeners = new Set<(v: AnalysisInventory | null) => void>();

export function refreshAnalyses(): Promise<AnalysisInventory | null> {
  return api.analyses().then((v) => { cache = v; listeners.forEach((l) => l(v)); return v; }).catch(() => null);
}

export function useAnalyses(): AnalysisInventory | null {
  const [value, setValue] = useState<AnalysisInventory | null>(cache);
  useEffect(() => {
    listeners.add(setValue);
    if (!cache) void refreshAnalyses();
    return () => { listeners.delete(setValue); };
  }, []);
  return value;
}

export function analysisTitle(d: Pick<AnalysisDefinition, "id" | "title"> | undefined, lang: "tr" | "en", id: string): string {
  return d ? pick({ tr: d.title.tr ?? null, en: d.title.en ?? null }, lang, id) : id;
}

/** Kompakt analiz etiketi: kanonik kimlik (dilden bağımsız) + ipucunda yerelleştirilmiş başlık. Kalite/erişim rozetlerinden ayrı stil. */
export function AnalysisTags({ ids, compact = false }: { ids?: string[]; compact?: boolean }) {
  const f = useDataFormat();
  const inv = useAnalyses();
  if (!ids?.length) return null;
  return (
    <span className="analysis-tags" aria-label={f.t("data.ws.analysis.tags_label")}>
      {ids.map((id) => {
        const d = inv?.definitions.find((x) => x.id === id);
        const title = analysisTitle(d, f.lang, id);
        return (
          <span key={id} className="analysis-tag" title={`${f.t("data.ws.analysis.tag_hint")} — ${title}`}>
            <Tags size={11} aria-hidden /> {id}{!compact && title !== id ? <span className="analysis-tag-title"> · {title}</span> : null}
          </span>
        );
      })}
    </span>
  );
}

/* ---------- Genel bakış: analiz envanteri özeti ---------- */
export function AnalysisInventoryPanel({ catalog, onFilter }: { catalog: CatalogCollections; onFilter: (analysis: string) => void }) {
  const f = useDataFormat();
  const { t } = f;
  const inv = useAnalyses();
  const [manage, setManage] = useState(false);
  if (!inv) return null;
  return (
    <section className="panel" aria-labelledby="analysis-inv-title">
      <div className="panel-head">
        <h2 id="analysis-inv-title" className="panel-title">{t("data.ws.analysis.title")}</h2>
        <button type="button" className="ghost-button small-button outlined" aria-expanded={manage} onClick={() => setManage(!manage)}>
          {manage ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />} {t("data.ws.analysis.manage")}
        </button>
      </div>
      <p className="panel-lead">{t("data.ws.analysis.intro")}</p>
      <div className="analysis-inventory">
        {inv.definitions.map((d) => (
          <button key={d.id} type="button" className="analysis-inv-item" onClick={() => onFilter(d.id)}>
            <span className="analysis-tag"><Tags size={11} aria-hidden /> {d.id}</span>
            <span className="analysis-inv-name">{analysisTitle(d, f.lang, d.id)}</span>
            <span className="analysis-inv-n">{t("data.ws.analysis.associated", { count: d.collection_count })}</span>
          </button>
        ))}
        <button type="button" className="analysis-inv-item muted" onClick={() => onFilter(UNTAGGED)}>
          <span className="analysis-inv-name">{t("data.ws.analysis.untagged")}</span>
          <span className="analysis-inv-n">{t("data.ws.n_collections", { count: inv.untagged.length })}</span>
        </button>
        <div className="analysis-inv-summary">
          <span>{t("data.ws.analysis.registered", { count: inv.definitions.length })}</span>
          <span>{t("data.ws.analysis.tagged_line", { tagged: inv.tagged_count, total: inv.collection_count })}</span>
        </div>
      </div>
      {manage && <AnalysisManager catalog={catalog} inventory={inv} />}
    </section>
  );
}

/* ---------- Yönetim: tanım ekle/düzenle, toplu ilişkilendir/kaldır (yetkili yerel kanal) ---------- */
function AnalysisManager({ catalog, inventory }: { catalog: CatalogCollections; inventory: AnalysisInventory }) {
  const f = useDataFormat();
  const { t } = f;
  const [session, setSession] = useState<SessionStatus | null>(null);
  const [selected, setSelected] = useState<string>(inventory.definitions[0]?.id ?? "");
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [form, setForm] = useState({ id: "", tr: "", en: "", dtr: "", den: "" });
  useEffect(() => { api.session().then(setSession).catch(() => setSession(null)); }, []);
  const current = inventory.definitions.find((d) => d.id === selected);
  useEffect(() => { setChecked(new Set(current?.collections ?? [])); }, [current]);
  const editing = Boolean(form.id && inventory.definitions.some((d) => d.id === form.id.toUpperCase()));
  const allowed = Boolean(session?.verification_allowed);
  const diff = useMemo(() => {
    const before = new Set(current?.collections ?? []);
    return { assign: [...checked].filter((c) => !before.has(c)), remove: [...before].filter((c) => !checked.has(c)) };
  }, [checked, current]);

  const startEdit = useCallback((d: AnalysisDefinition) => setForm({
    id: d.id, tr: d.title.tr ?? "", en: d.title.en ?? "", dtr: d.description.tr ?? "", den: d.description.en ?? "" }), []);

  async function saveDefinition(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const r = await api.defineAnalysis({ id: form.id.trim().toUpperCase(), title: { tr: form.tr, en: form.en }, description: { tr: form.dtr, en: form.den } });
      await refreshAnalyses();
      setSelected(r.id);
      setMessage({ ok: true, text: t(r.changed ? "data.ws.analysis.saved" : "data.ws.analysis.unchanged", { id: r.id }) });
    } catch (err) {
      setMessage({ ok: false, text: t(errorKey(err)) });
    } finally {
      setBusy(false);
    }
  }

  async function saveAssociations() {
    if (!current) return;
    setBusy(true);
    setMessage(null);
    try {
      const r = await api.changeAssociations(current.id, diff);
      await refreshAnalyses();
      setMessage({ ok: true, text: t("data.ws.analysis.assoc_saved", { assigned: r.assigned.length, removed: r.removed.length }) });
    } catch (err) {
      setMessage({ ok: false, text: t(errorKey(err)) });
    } finally {
      setBusy(false);
    }
  }

  const toggle = (id: string) => setChecked((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const byTheme = catalog.themes.map((th) => ({ th, items: catalog.collections.filter((c) => c.theme === th.id) })).filter((g) => g.items.length);

  return (
    <div className="analysis-manager">
      {!allowed && (
        <p className="notice-warn small-text"><Lock size={14} aria-hidden /> {t("data.ws.analysis.not_authorized")}</p>
      )}
      <div className="manager-grid">
        <form className="manager-block" onSubmit={saveDefinition} aria-labelledby="def-form-title">
          <h3 id="def-form-title">{editing ? t("data.ws.analysis.edit_definition") : t("data.ws.analysis.new_definition")}</h3>
          <label className="field">{t("data.ws.analysis.id_label")}
            <input value={form.id} onChange={(e) => setForm({ ...form, id: e.target.value.toUpperCase() })} placeholder="HEAT" maxLength={32}
              spellCheck={false} className="mono" disabled={!allowed} />
          </label>
          <label className="field">{t("data.ws.analysis.title_tr")}
            <input value={form.tr} onChange={(e) => setForm({ ...form, tr: e.target.value })} maxLength={200} disabled={!allowed} /></label>
          <label className="field">{t("data.ws.analysis.title_en")}
            <input value={form.en} onChange={(e) => setForm({ ...form, en: e.target.value })} maxLength={200} disabled={!allowed} /></label>
          <label className="field">{t("data.ws.analysis.description_tr")}
            <textarea rows={2} value={form.dtr} onChange={(e) => setForm({ ...form, dtr: e.target.value })} maxLength={2000} disabled={!allowed} /></label>
          <label className="field">{t("data.ws.analysis.description_en")}
            <textarea rows={2} value={form.den} onChange={(e) => setForm({ ...form, den: e.target.value })} maxLength={2000} disabled={!allowed} /></label>
          <p className="cell-muted small-text">{t("data.ws.analysis.id_note")}</p>
          <button type="submit" className="primary-button small-button" disabled={!allowed || busy || !form.id || !form.tr || !form.en}>
            {editing ? t("data.ws.analysis.update") : t("data.ws.analysis.register")}
          </button>
          {inventory.definitions.length > 0 && (
            <div className="def-list">
              {inventory.definitions.map((d) => (
                <button key={d.id} type="button" className="link-button" onClick={() => startEdit(d)}>{t("data.ws.analysis.edit_x", { id: d.id })}</button>
              ))}
            </div>
          )}
        </form>

        <div className="manager-block">
          <h3>{t("data.ws.analysis.associations")}</h3>
          {inventory.definitions.length === 0 ? <p className="cell-muted small-text">{t("data.ws.analysis.none_defined")}</p> : (
            <>
              <label className="field">{t("data.ws.analysis.analysis_label")}
                <select className="select-box" value={selected} onChange={(e) => setSelected(e.target.value)}>
                  {inventory.definitions.map((d) => <option key={d.id} value={d.id}>{d.id} — {analysisTitle(d, f.lang, d.id)}</option>)}
                </select>
              </label>
              <div className="toolbar-row">
                <button type="button" className="ghost-button small-button outlined" disabled={!allowed} onClick={() => setChecked(new Set(catalog.collections.map((c) => c.id)))}>
                  {t("data.ws.analysis.select_all")}</button>
                <button type="button" className="ghost-button small-button outlined" disabled={!allowed} onClick={() => setChecked(new Set())}>{t("data.ws.analysis.clear_all")}</button>
                <span className="cell-muted small-text">{t("data.ws.analysis.diff", { assign: diff.assign.length, remove: diff.remove.length })}</span>
              </div>
              <div className="assoc-list">
                {byTheme.map(({ th, items }) => (
                  <fieldset key={th.id}>
                    <legend>{pick(th.title, f.lang, th.id)}</legend>
                    {items.map((c) => (
                      <label key={c.id} className="assoc-item">
                        <input type="checkbox" checked={checked.has(c.id)} onChange={() => toggle(c.id)} disabled={!allowed} />
                        <span>{collectionTitle(c, f.lang)}</span>
                        <span className="mono cell-muted">{c.family}</span>
                      </label>
                    ))}
                  </fieldset>
                ))}
              </div>
              <button type="button" className="primary-button small-button" onClick={() => void saveAssociations()}
                disabled={!allowed || busy || (!diff.assign.length && !diff.remove.length)}>
                <Check size={14} aria-hidden /> {t("data.ws.analysis.save_associations")}
              </button>
              {current && (
                <p className="cell-muted small-text">
                  <Link to={`/data?${new URLSearchParams({ view: "catalog", analysis: current.id })}`}>{t("data.ws.analysis.view_associated", { id: current.id })}</Link>
                  {current.updated_at && ` · ${t("data.ws.analysis.updated", { at: f.date(current.updated_at), by: current.updated_by ?? "—" })}`}
                </p>
              )}
            </>
          )}
        </div>
      </div>
      {message && <p className={message.ok ? "form-ok" : "form-error"} role="status">{message.text}</p>}
      <p className="cell-muted small-text">{t("data.ws.analysis.boundary_note")}</p>
    </div>
  );
}
