/** Read-only review atlas contract. Candidates never become active/accepted analysis input here. */
export type ReviewCheckpoint = "CP01" | "CP01-OLI" | "CP01-RECOMPUTE" | "CP03" | "CP05";
export interface ReviewMap {
  map_id: string;
  slug: string;
  scope: string;
  title_tr: string;
  title_en: string;
  coverage_pct: number | null;
}
export interface ReviewListing {
  checkpoint: ReviewCheckpoint;
  release_id: string;
  status: "PENDING_OWNER_REVIEW";
  authorized_input: false;
  active_science_unchanged: true;
  items: ReviewMap[];
  display_selection?: unknown;
}

export function reviewCheckpoints(cp: string): ReviewCheckpoint[] {
  if (cp === "CP01") return ["CP01-RECOMPUTE"];
  if (cp === "CP03" || cp === "CP05") return [cp];
  return [];
}

export function reviewUrl(cp: ReviewCheckpoint, mapId?: string, kind?: "sheet" | "thumb", locale?: "tr" | "en"): string {
  const base = "/api/analysis/v1/heat/istanbul/review/" + encodeURIComponent(cp);
  return mapId && kind && locale ? base + "/" + encodeURIComponent(mapId) + "/" + kind + "?locale=" + locale : base;
}

export function validReviewListing(raw: unknown, cp: ReviewCheckpoint): raw is ReviewListing {
  if (!raw || typeof raw !== "object") return false;
  const x = raw as Partial<ReviewListing>;
  if (x.checkpoint !== cp || x.status !== "PENDING_OWNER_REVIEW" || x.authorized_input !== false
    || x.active_science_unchanged !== true || typeof x.release_id !== "string" || !x.release_id
    || !Array.isArray(x.items) || !x.items.length) return false;
  const ids = new Set<string>();
  for (const m of x.items) {
    if (!m || typeof m.map_id !== "string" || !m.map_id || ids.has(m.map_id)
      || typeof m.slug !== "string" || typeof m.scope !== "string"
      || typeof m.title_tr !== "string" || typeof m.title_en !== "string"
      || (m.coverage_pct != null && (typeof m.coverage_pct !== "number" || !Number.isFinite(m.coverage_pct)))) return false;
    ids.add(m.map_id);
  }
  return true;
}


const CP03_MAIN_IDS = [
  ...["historical","protect","fixed-reference"].map(x => `heat-istanbul-cp03-jja-${x}-cov1-rev5-augmented`),
  ...["historical","protect","recent"].map(x => `heat-istanbul-cp03-lst-${x}-cov1-rev5-descriptive`),
];
const CP03_QA_IDS = ["historical","protect","fixed-reference"].map(x => `heat-istanbul-cp03-jja-${x}-cov1-rev5-strict-oli`);
const CP03_MAIN_V2 = [
  ...["historical","protect","fixed-reference"].map(x => `heat-istanbul-cp03-jja-${x}-cov1-rev6-augmented`),
  "heat-istanbul-cp03-lst-historical-cov1-rev6-descriptive",
  ...["protect","recent"].map(x => `heat-istanbul-cp03-lst-${x}-cov1-rev5-descriptive`),
];
const CP03_QA_V2 = ["historical","protect","fixed-reference"].map(x => `heat-istanbul-cp03-jja-${x}-cov1-rev6-strict-oli`);
const CP01_MAIN = Array.from({length:14},(_,i)=>`heat-istanbul-cp01-lst-${2013+i}-cov1-rev6-observed-jja`);
function exactIds(raw: unknown, expected: string[]) {
  return Array.isArray(raw) && raw.length === expected.length && new Set(raw).size === expected.length && expected.every(id => raw.includes(id));
}
/** Only exact owner-adopted presentation IDs; science remains pending and unauthorized. */
export function cp03DisplaySelection(listing: ReviewListing | null | undefined): { main: ReviewMap[]; qa: ReviewMap[] } | null {
  if (!listing || !validReviewListing(listing, "CP03")) return null;
  const selection = listing.display_selection;
  if (!selection || typeof selection !== "object") return null;
  const x = selection as Record<string, unknown>;
  const main=x.version==="2.0.0"?CP03_MAIN_V2:CP03_MAIN_IDS;
  const qa=x.version==="2.0.0"?CP03_QA_V2:CP03_QA_IDS;
  if (x.state !== "OWNER_VISUAL_ADOPTED" || x.authorized_input !== false || x.scientific_acceptance !== "PENDING_OWNER_REVIEW"
    || !exactIds(x.selected_map_ids, main) || !exactIds(x.qa_map_ids, qa)
    || !exactIds(listing.items.map(m => m.map_id), [...main,...qa])) return null;
  return { main: main.map(id => listing.items.find(m => m.map_id === id)!), qa: qa.map(id => listing.items.find(m => m.map_id === id)!) };
}

export function cp01DisplaySelection(listing: ReviewListing | null | undefined): { main: ReviewMap[]; qa: ReviewMap[] } | null {
  if (!listing || !validReviewListing(listing,"CP01-RECOMPUTE")) return null;
  const x=listing.display_selection as Record<string,unknown>|undefined;
  if (!x || x.version!=="1.0.0" || x.state!=="OWNER_VISUAL_ADOPTED" || x.authorized_input!==false || x.scientific_acceptance!=="PENDING_OWNER_REVIEW" || !exactIds(x.selected_map_ids,CP01_MAIN) || !exactIds(x.qa_map_ids,[]) || !exactIds(listing.items.map(m=>m.map_id),CP01_MAIN)) return null;
  return {main:CP01_MAIN.map(id=>listing.items.find(m=>m.map_id===id)!),qa:[]};
}


/** Presentation route is checkpoint policy, not fetch readiness or authorization.
 * Never fall back to obsolete single-map selectors; unavailable primary is a truthful error.
 */
export function primaryHeatAtlas(cp: string): "review" | "accepted" | "working" | "none" {
  if (cp === "CP01" || cp === "CP03" || cp === "CP05") return "review";
  if (cp === "CP02" || cp === "CP04") return "accepted";
  if (cp === "CP06") return "working"; // private package awaiting owner acceptance; same gallery, never shown as accepted
  return "none";
}
export function validPrimaryReviewListing(raw: unknown, cp: ReviewCheckpoint): raw is ReviewListing {
  if (!validReviewListing(raw, cp)) return false;
  if (cp === "CP01-RECOMPUTE") return cp01DisplaySelection(raw) !== null;
  if (cp === "CP03") return cp03DisplaySelection(raw) !== null;
  return cp === "CP05";
}
