import type { DerivedProblem, DerivedRelease } from "../api";

/** Türetilmiş sürüm durumları; sunucu sözleşmesi (thermalis.cloud.derived) ile aynı küme. Bilinmeyen durum "unverified" sayılır. */
export const DERIVED_STATUSES = ["authorized_current", "stale", "superseded", "historical", "revoked", "unverified"] as const;

/** Ayrıntı yanıtı yalnız seçili sürüme aitse kullanılır; aksi halde (seçim değişti, yanıt eski) liste satırı gösterilir. */
export function detailFor<T extends DerivedRelease>(release: DerivedRelease, detail: T | null): T | DerivedRelease {
  return detail && detail.dataset_id === release.dataset_id && detail.version === release.version ? detail : release;
}

export function isProblem(r: DerivedRelease | DerivedProblem): r is DerivedProblem {
  return typeof (r as DerivedProblem).problem === "string";
}

export function statusKey(status: string | null | undefined): (typeof DERIVED_STATUSES)[number] {
  return (DERIVED_STATUSES as readonly string[]).includes(status ?? "") ? (status as (typeof DERIVED_STATUSES)[number]) : "unverified";
}

/** Rozet tonu: yalnız yetkili güncel sürüm analiz girdisi olabilir; geri çekilmiş/doğrulanamayan kırmızı. */
export function statusTone(status: string | null | undefined): "ok" | "warn" | "bad" | "muted" {
  switch (statusKey(status)) {
    case "authorized_current": return "ok";
    case "stale": return "warn";
    case "superseded":
    case "historical": return "muted";
    default: return "bad";
  }
}

/** Bileşen sınıfı (payload/<sınıf>/…): bilimsel ürünler ve arşiv figürleri ayrı gösterilir; bilinmeyen sınıf adıyla kalır. */
export function componentClass(name: string): "scientific" | "archive_figures" | "other" {
  return name === "scientific" ? "scientific" : name === "archive_figures" ? "archive_figures" : "other";
}

/** "2.0.0" → [2,0,0]; sayısal olmayan parça 0 sayılır (sıralama için; gösterim değişmez). */
function semver(v: string): number[] {
  return v.split(/[.-]/).slice(0, 3).map((p) => (/^\d+$/.test(p) ? Number(p) : 0));
}

/** Koleksiyon kimliğine göre gruplu, her koleksiyonda en yeni sürüm üstte; sorunlu yansılar en sonda. */
export function sortReleases(list: (DerivedRelease | DerivedProblem)[]): (DerivedRelease | DerivedProblem)[] {
  const ok = list.filter((r): r is DerivedRelease => !isProblem(r));
  const bad = list.filter(isProblem);
  ok.sort((a, b) => {
    if (a.dataset_id !== b.dataset_id) return a.dataset_id < b.dataset_id ? -1 : 1;
    const va = semver(a.version);
    const vb = semver(b.version);
    for (let i = 0; i < 3; i++) if (va[i] !== vb[i]) return vb[i] - va[i];
    return 0;
  });
  // kimliği okunabilenler kimliğe göre, tanımlanamayanlar en sonda (sabit sıra)
  const ref = (p: DerivedProblem) => p.release_ref ?? "￿";
  bad.sort((a, b) => (ref(a) < ref(b) ? -1 : ref(a) > ref(b) ? 1 : 0));
  return [...ok, ...bad];
}

/** Sürüm etiketi: DATA sürümü (SemVer) + kabul sırası (a<N>) varsa. */
export function versionLabel(r: Pick<DerivedRelease, "version" | "acceptance">): string {
  const ordinal = r.acceptance?.ordinal;
  return ordinal ? `${r.version} · ${ordinal}` : r.version;
}

/** Kapı sayıları, uygulama türüne göre (exclude_cells / not_authorized_input / diğer). */
export function gateSummary(r: Pick<DerivedRelease, "gates">): { total: number; byEnforcement: Record<string, number> } {
  const byEnforcement: Record<string, number> = {};
  for (const g of r.gates ?? []) byEnforcement[g.enforcement] = (byEnforcement[g.enforcement] ?? 0) + 1;
  return { total: (r.gates ?? []).length, byEnforcement };
}

/** Kısa SHA-256 gösterimi (tam değer ipucunda kalır). */
export function shortHash(v: unknown): string {
  return typeof v === "string" && /^[0-9a-f]{16,}$/i.test(v) ? `${v.slice(0, 12)}…` : String(v ?? "");
}
