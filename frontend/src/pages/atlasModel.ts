export interface AtlasItem { id: string; slug: string; title_tr: string; title_en: string; qa_status: string | null; acceptance: string | null; family?: AtlasFamily | null; coverage_pct?: number | null }
export type AtlasFamily = "complete_summer" | "descriptive" | "period" | "annual" | "land" | "chart";
const FAMILIES: AtlasFamily[] = ["complete_summer", "descriptive", "period", "annual", "land", "chart"];
export interface AtlasRelease { dataset_id: string; version: string; release_id: string; status: string; access_class: string; committed_at: string; acceptance: string }
export interface AtlasListing { checkpoint: string; items: AtlasItem[]; release?: AtlasRelease | null; qa: Record<string, AtlasQa> | null }
interface AtlasQa {
  coverage_pct?: number;
  indices?: Record<string, { coverage_pct: number; p0_fill_pct: number }>;
}
export interface AtlasRow { product: string; coverage: number; p0: number | null }

const BASE = "/api/analysis/v1/heat/istanbul/atlas";

export function atlasUrl(cp: string, id?: string, kind?: "thumb" | "sheet", locale?: "tr" | "en"): string {
  return id ? `${BASE}/${cp}/${id}/${kind}?locale=${locale}` : `${BASE}/${cp}`;
}

/** Kabul yalnız yayımlanmış ve hâlâ yetkili sürümden okunur; aksi hâlde beklemede sayılır. */
export function atlasAccepted(data: AtlasListing | null): boolean {
  return data?.release?.status === "authorized_current" && data.release.acceptance === "accepted_with_limitations";
}

/** Pafta grupları (CP03: tam yaz ve betimsel; CP06: dönem, yıllık, ERA5-Land, grafik); sıra numarası tüm listedeki yeridir. */
export function atlasGroups(items: AtlasItem[]): { family: AtlasFamily | null; rows: { item: AtlasItem; index: number }[] }[] {
  const rows = items.map((item, index) => ({ item, index }));
  if (!items.some((i) => i.family)) return [{ family: null, rows }];
  const groups = FAMILIES.map((family) => ({ family: family as AtlasFamily | null, rows: rows.filter((r) => r.item.family === family) }));
  const other = rows.filter((r) => !r.item.family);
  return [...groups, { family: null, rows: other }].filter((g) => g.rows.length > 0);
}

/** İlçe-yıl grafiklerinin tüm yıl ve yaz sürümleri aynı başlığı taşır; dönem kimliğin son ekinden okunur. */
export function atlasSeason(item: AtlasItem): "year" | "jja" | null {
  const m = item.family === "chart" ? /-(year|jja)$/.exec(item.slug) : null;
  return m ? (m[1] as "year" | "jja") : null;
}

/** QA kaydından ürün başına gerçek kapsama satırları (CP02'de indeks başına; P0 tamamlayıcı payı ayrı). */
export function atlasRows(data: AtlasListing): AtlasRow[] {
  return Object.entries(data.qa ?? {}).flatMap(([key, v]): AtlasRow[] => {
    if (v.indices) {
      return Object.entries(v.indices).map(([idx, x]) => ({ product: `${idx} ${key}`, coverage: x.coverage_pct, p0: x.p0_fill_pct }));
    }
    return v.coverage_pct === undefined ? [] : [{ product: key.replace("_K04_expanded_err_le2K", ""), coverage: v.coverage_pct, p0: null }];
  });
}
