import type { CatalogCollection, CatalogTheme, CollectionComponent, LocalizedText } from "../api";
import { matchKey } from "./dataModel";

export type Lang = "tr" | "en";

/** Yerelleştirilmiş metin: istenen dil → diğer dil → yedek. Bilinmeyen metin uydurulmaz. */
export function pick(text: LocalizedText | null | undefined, lang: Lang, fallback = ""): string {
  if (!text) return fallback;
  return (lang === "tr" ? text.tr ?? text.en : text.en ?? text.tr) ?? fallback;
}

/** Bileşen başlığı: sunum başlığı yoksa özgün teknik ad (asla uydurulmuş ad değil). */
export function componentTitle(c: CollectionComponent, lang: Lang): string {
  return pick(c.title, lang, c.source_title ?? c.name);
}

export function collectionTitle(c: CatalogCollection, lang: Lang): string {
  return pick(c.title, lang, c.family);
}

export interface CatalogFilters {
  query: string;
  theme: string;
  dataType: string;
  format: string;
  source: string;
  quality: string;
  access: string;
  readiness: string;
  /** Yıl aralığı: koleksiyonun bilinen zaman kapsamı bu aralıkla kesişmeli (bilinmeyen kapsam elenir). */
  yearFrom: string;
  yearTo: string;
  /** "" = tüm analizler, UNTAGGED = etiketsiz koleksiyonlar, aksi halde analiz kimliği (ör. HEAT). */
  analysis: string;
}

export const UNTAGGED = "__untagged__";

export const EMPTY_FILTERS: CatalogFilters = {
  query: "", theme: "", dataType: "", format: "", source: "", quality: "", access: "", readiness: "", yearFrom: "", yearTo: "", analysis: "",
};

/** Analiz filtresi seçenekleri: kayıtlı tanımlar (gerçek ilişki sayılarıyla) + etiketsiz koleksiyonlar. */
export function analysisCounts(collections: CatalogCollection[], ids: string[]): { id: string; count: number }[] {
  return [...ids.map((id) => ({ id, count: collections.filter((c) => (c.analyses ?? []).includes(id)).length })),
    { id: UNTAGGED, count: collections.filter((c) => !(c.analyses ?? []).length).length }];
}

/** Arama alanları: başlıklar (her iki dil), özgün adlar, kaynak, ürün, kimlikler, tema ve bileşen adları. */
function collectionHaystack(c: CatalogCollection, themeTitle: string): string {
  return matchKey([c.id, c.family, c.title.tr, c.title.en, c.summary.tr, c.summary.en, c.source.organization, c.source.product,
    c.package_id, themeTitle, ...c.formats, ...c.data_types, ...(c.analyses ?? []),
    ...(c.variables ?? []).flatMap((v) => [v.code, v.source_title, v.title?.tr, v.title?.en])]
    .filter((v): v is string => typeof v === "string").join(" "));
}

function componentHaystack(c: CollectionComponent): string {
  return matchKey([c.id, c.name, c.title.tr, c.title.en, c.source_title, c.role, c.format, c.geometry_type]
    .filter((v): v is string => typeof v === "string").join(" "));
}

export interface CollectionMatch {
  collection: CatalogCollection;
  /** Arama terimi yalnız bileşenlerde eşleştiyse eşleşen bileşenler; koleksiyonun kendisi eşleştiyse boş. */
  matchedComponents: CollectionComponent[];
  matchedSelf: boolean;
}

function year(value: string | null): number | null {
  const m = value ? /^(\d{4})/.exec(value) : null;
  return m ? Number(m[1]) : null;
}

/**
 * ``fieldHits``: alan/değişken aramasında eşleşen bileşenler (bileşen kimliği → eşleşen alan adları). Sunucudaki
 * anlamsal sözlükten gelir; böylece "HEIGHT_M" veya "nüfus" gibi değişken aramaları ilgili bileşeni bulur.
 */
export function filterCollections(collections: CatalogCollection[], f: CatalogFilters, themeTitle: (id: string) => string,
  fieldHits: Map<string, string[]> = new Map()): CollectionMatch[] {
  const terms = matchKey(f.query).split(" ").filter(Boolean);
  const from = f.yearFrom ? Number(f.yearFrom) : null;
  const to = f.yearTo ? Number(f.yearTo) : null;
  const out: CollectionMatch[] = [];
  for (const c of collections) {
    if (f.theme && c.theme !== f.theme) continue;
    if (f.dataType && !c.data_types.includes(f.dataType as never)) continue;
    if (f.format && !c.formats.includes(f.format)) continue;
    if (f.source && (c.source.organization ?? "") !== f.source) continue;
    if (f.quality && (c.status.quality.status ?? "UNKNOWN") !== f.quality) continue;
    if (f.access && (c.status.access.classification ?? "UNKNOWN") !== f.access) continue;
    if (f.readiness && c.status.readiness.state !== f.readiness) continue;
    if (f.analysis === UNTAGGED ? (c.analyses ?? []).length > 0 : f.analysis && !(c.analyses ?? []).includes(f.analysis)) continue;
    if (from !== null || to !== null) {
      const s = year(c.temporal.start);
      const e = year(c.temporal.end) ?? s;
      if (s === null || e === null) continue;
      if (from !== null && e < from) continue;
      if (to !== null && s > to) continue;
    }
    if (!terms.length) {
      out.push({ collection: c, matchedComponents: [], matchedSelf: true });
      continue;
    }
    const own = collectionHaystack(c, themeTitle(c.theme));
    if (terms.every((t) => own.includes(t))) {
      out.push({ collection: c, matchedComponents: [], matchedSelf: true });
      continue;
    }
    // Bileşen eşleşmesi: terimlerin tamamı bileşende ya da koleksiyon + bileşen birleşiminde bulunmalı.
    const comps = c.components.filter((comp) => {
      if (fieldHits.has(comp.id)) return true;
      const hay = `${own} ${componentHaystack(comp)}`;
      return terms.every((t) => hay.includes(t)) && terms.some((t) => componentHaystack(comp).includes(t));
    });
    if (comps.length) out.push({ collection: c, matchedComponents: comps, matchedSelf: false });
  }
  return out;
}

/** Tema sırasına göre gruplama; tanımsız tema en sona. */
export function groupByTheme(matches: CollectionMatch[], themes: CatalogTheme[]): { theme: CatalogTheme; matches: CollectionMatch[] }[] {
  const order = new Map(themes.map((t, i) => [t.id, i]));
  const groups = new Map<string, CollectionMatch[]>();
  for (const m of matches) {
    const key = m.collection.theme;
    groups.set(key, [...(groups.get(key) ?? []), m]);
  }
  return [...groups.entries()]
    .sort(([a], [b]) => (order.get(a) ?? 1e9) - (order.get(b) ?? 1e9) || a.localeCompare(b))
    .map(([id, ms]) => ({ theme: themes.find((t) => t.id === id) ?? { id, order: null, title: null, summary: null }, matches: ms }));
}

/** Filtre seçenekleri yalnız gerçek kayıtlardan çıkar (sayılarıyla). */
export function facets(collections: CatalogCollection[]) {
  const count = (values: (string | null | undefined)[]) => {
    const m = new Map<string, number>();
    for (const v of values) m.set(v ?? "UNKNOWN", (m.get(v ?? "UNKNOWN") ?? 0) + 1);
    return [...m.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  };
  const years = collections.flatMap((c) => [year(c.temporal.start), year(c.temporal.end)]).filter((y): y is number => y !== null);
  return {
    dataTypes: count(collections.flatMap((c) => c.data_types)),
    formats: count(collections.flatMap((c) => c.formats)),
    sources: count(collections.map((c) => c.source.organization)).filter(([k]) => k !== "UNKNOWN"),
    quality: count(collections.map((c) => c.status.quality.status)),
    access: count(collections.map((c) => c.status.access.classification)),
    readiness: count(collections.map((c) => c.status.readiness.state)),
    yearMin: years.length ? Math.min(...years) : null,
    yearMax: years.length ? Math.max(...years) : null,
  };
}

export function activeFilterCount(f: CatalogFilters): number {
  return (Object.keys(f) as (keyof CatalogFilters)[]).filter((k) => k !== "query" && f[k]).length;
}

/** Zaman kapsamı özeti: yalnız bilinen değerler (yıl hassasiyetinde kısaltılmış ISO). */
/** Kart özeti için yıl aralığı (ör. 2013–2026); tam tarihler pasaportta. */
export function yearSpan(start: string | null, end: string | null): string | null {
  const s = year(start);
  const e = year(end);
  if (s === null && e === null) return null;
  if (s !== null && e !== null && s !== e) return `${s}–${e}`;
  return String(s ?? e);
}

export function shortTime(value: string | null): string | null {
  if (!value) return null;
  const m = /^(\d{4})(-\d{2})?(-\d{2})?/.exec(value);
  return m ? m[0] : value;
}
