/** HEAT yayın arşivi görünümü: API tipleri + saf yardımcılar (testli). Değer üretilmez; yalnız sunucu listesi düzenlenir. */

export const RELEASE_CATEGORIES = [
  "atlas_sheet", "atlas_export", "atlas_record", "raster", "evidence", "table", "document", "release_record", "other",
] as const;
export type ReleaseCategory = (typeof RELEASE_CATEGORIES)[number];

export const MAP_FAMILIES = ["lst", "qa", "seasons", "valid", "ndvi", "ndmi", "mndwi"] as const;

export interface ReleaseFigure { map: string; family: string; locales: Partial<Record<"tr" | "en", string>> }
export interface ReleaseItem { id: string; category: string; path: string; name: string; size: number }
export interface ItemDetail {
  id: string; path: string; name: string; size: number; sha256: string; category: string;
  gates: { id: string | null; enforcement: string | null }[];
  kind: "image" | "text" | "table" | "binary";
  text?: string; truncated?: boolean; columns?: string[]; rows?: string[][]; total_rows?: number;
}
export interface ReleaseListing {
  checkpoint: string;
  state: string;
  version: string;
  status: string | null;
  access_class: string | null;
  stale: boolean;
  objects: number;
  payload_objects: number;
  record_objects: number;
  counts: Record<string, number>;
  limitations: string[];
  gates: { id: string | null; enforcement: string | null }[];
  figures: ReleaseFigure[];
  items: ReleaseItem[];
  items_truncated: boolean;
}

export interface MapSpecSummary {
  map: string;
  title: { tr: string | null; en: string | null };
  subtitle: { tr: string | null; en: string | null };
  analysis_stage: string | null;
  product_id: string | null;
  variable_id: string | null;
  comparison_group_id: string | null;
  unit: string | null;
  quantity_kind: string | null;
  analysis_period: string | null;
  temporal_support: string | null;
  acquisition_time: string | null;
  aggregation_method: string | null;
  measurement_support: string | null;
  acceptance_status: string | null;
  display_range: [number | null, number | null] | null;
  palette_id: string | null;
  limitations: string[];
  attribution: string[];
}

/** Bilinmeyen kategori/aile güvenli "other" anahtarına düşer. */
export function categoryKey(c: string): ReleaseCategory {
  return (RELEASE_CATEGORIES as readonly string[]).includes(c) ? (c as ReleaseCategory) : "other";
}
export function familyKey(f: string): string {
  return (MAP_FAMILIES as readonly string[]).includes(f) ? f : "other";
}

/** "heat-istanbul-cp03-lst-q0-p2013-2017-v1" → "lst q0 p2013-2017 v1" (yalnız okunabilirlik; anlam spec'ten gelir). */
export function mapLabel(slug: string): string {
  const rest = slug.replace(/^heat-[a-z0-9]+-cp\d{2}-/, "");
  return rest.replace(/-(?=[a-z])/g, " ");
}

/** Görünür kategoriler: sayısı > 0 olanlar, sabit sırada; ``exclude`` dışlanır. */
export function visibleCategories(counts: Record<string, number>, exclude: readonly string[] = []): { key: ReleaseCategory; count: number }[] {
  const acc = new Map<ReleaseCategory, number>();
  for (const [k, n] of Object.entries(counts)) {
    const key = categoryKey(k);
    if (n > 0 && !exclude.includes(key)) acc.set(key, (acc.get(key) ?? 0) + n);
  }
  return RELEASE_CATEGORIES.filter((k) => acc.has(k)).map((key) => ({ key, count: acc.get(key) ?? 0 }));
}

/** Haritaları aileye göre gruplar (aile sırası sabit, harita adına göre sıralı). */
export function groupFigures(figs: ReleaseFigure[]): { family: string; maps: ReleaseFigure[] }[] {
  const by = new Map<string, ReleaseFigure[]>();
  for (const f of figs) {
    const k = familyKey(f.family);
    by.set(k, [...(by.get(k) ?? []), f]);
  }
  const order = [...MAP_FAMILIES, "other"];
  return order.filter((k) => by.has(k)).map((family) => ({
    family, maps: (by.get(family) ?? []).slice().sort((a, b) => a.map.localeCompare(b.map)),
  }));
}

/** Tercih edilen dil varsa o, yoksa mevcut ilk dil. */
export function pickLocale(locales: readonly string[], pref: string): string | null {
  return locales.includes(pref) ? pref : locales[0] ?? null;
}

export function formatBytes(n: number, lang: string): string {
  const units = ["B", "KB", "MB", "GB"];
  let v = n;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
  return `${v.toLocaleString(lang, { maximumFractionDigits: i ? 1 : 0 })} ${units[i]}`;
}
