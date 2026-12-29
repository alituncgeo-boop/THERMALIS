export interface AtlasItem { id: string; slug: string; title_tr: string; title_en: string; qa_status: string | null; acceptance: string | null; coverage_pct?: number | null }
export interface AtlasListing { checkpoint: string; items: AtlasItem[]; qa: Record<string, AtlasQa> | null }
interface AtlasQa {
  coverage_pct?: number;
  indices?: Record<string, { coverage_pct: number; p0_fill_pct: number }>;
}
export interface AtlasRow { product: string; coverage: number; p0: number | null }

const BASE = "/api/analysis/v1/heat/istanbul/atlas";

export function atlasUrl(cp: string, id?: string, kind?: "thumb" | "sheet", locale?: "tr" | "en"): string {
  return id ? `${BASE}/${cp}/${id}/${kind}?locale=${locale}` : `${BASE}/${cp}`;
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
