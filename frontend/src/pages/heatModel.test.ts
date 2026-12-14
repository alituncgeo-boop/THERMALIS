import { describe, expect, it } from "vitest";
import {
  checkpointState, codeKey, currentStale, GALLERY_PAGE, galleryView, labSummary, presentationMatches, presentationOutOfDate, progressFraction, PUBLICATION_STATES, publicationTone, STALE_CODES, staleProducts,
  type HeatCheckpoint, type PublicationState, type StaleReport,
} from "./heatModel";

const base: HeatCheckpoint = {
  checkpoint: "CP01", status: "implemented", title: "t", line: "main", prerequisites: ["CP00"],
  execution_modes: [], current_entry: null, entries: [],
  publication: { state: "no_accepted_result", records: [], release: null, mismatches: [], authority: "data_ledger",
    publication_status_at_registration: null },
  owner_limitations: null,
};
const entry = (id: string, state: string) => ({
  entry_id: id, checkpoint: "CP01", run_id: "r", state, production_mode: "production", created_at: "",
  owner_decision: null, publication_status_at_registration: "NOT_PUBLISHED", publications: [], stale_flags: [], origin: null,
});

describe("heatModel", () => {
  it("uygulanmamış checkpoint sonuç göstermez", () => {
    expect(checkpointState({ ...base, status: "unimplemented" })).toBe("unimplemented");
  });
  it("tarihsel girdi kabul veya aday sayılmaz", () => {
    expect(checkpointState({ ...base, entries: [entry("a", "historical")] })).toBe("no_result");
  });
  it("aday ve kabul ayrımı", () => {
    expect(checkpointState({ ...base, entries: [entry("a", "technically_validated")] })).toBe("candidate");
    expect(checkpointState({ ...base, current_entry: "a", entries: [entry("a", "owner_accepted")] })).toBe("accepted");
    expect(checkpointState({ ...base, current_entry: "a", entries: [entry("a", "accepted_with_limitations")] }))
      .toBe("accepted_with_limitations");
  });
  it("STALE yalnız gerekçeli ürünler", () => {
    const r = staleProducts({ entry_id: "x", stale: true, products: {
      "CP00.grids": { stale: false, reasons: [], unverifiable: [] },
      "CP00.crs_registry": { stale: true, reasons: [{ product: "CP00.crs_registry", code: "owner_decision_changed", detail: "istanbul/OD-2" }], unverifiable: [] },
    } });
    expect(r).toEqual([{ product: "CP00.crs_registry", codes: ["owner_decision_changed"] }]);
  });
  it("bilinmeyen kod genel anahtara düşer", () => {
    expect(codeKey("heat.stale_code", "owner_decision_changed", STALE_CODES)).toBe("heat.stale_code.owner_decision_changed");
    expect(codeKey("heat.stale_code", "nope", STALE_CODES)).toBe("heat.stale_code.unknown");
  });
  it("RT-H04: yayın tonu yalnız doğrulanmış güncel yayında olumlu; çelişki uyarı verir", () => {
    const p = (state: string): PublicationState => ({ state, records: [], release: null, mismatches: [], authority: "data_ledger",
      publication_status_at_registration: "NOT_PUBLISHED" });
    expect(publicationTone(p("published_current"))).toBe("ok");
    expect(publicationTone(p("unverified"))).toBe("warn");
    expect(publicationTone(p("revoked"))).toBe("warn");
    expect(publicationTone(p("not_published"))).toBe("muted");
    expect(publicationTone(null)).toBe("warn");
    expect(codeKey("heat.publication_state", "published_current", PUBLICATION_STATES)).toBe("heat.publication_state.published_current");
    expect(codeKey("heat.publication_state", "NOT_AUTHORIZED", PUBLICATION_STATES)).toBe("heat.publication_state.unknown");
  });
  it("D-13: STALE yalnız güncel kabul girdisinden; eski/aday girdi karışmaz", () => {
    const reason = (code: string) => ({ stale: true, reasons: [{ product: "CP01.maps", code, detail: null }], unverifiable: [] });
    const report: StaleReport = { offline: true, checkpoints: { CP01: [
      { entry_id: "old", state: "technically_validated", stale: true, products: { "CP01.maps": reason("presentation_config_changed"), "CP01.scene_lst": reason("method_implementation_changed") } },
      { entry_id: "cur", state: "accepted_with_limitations", stale: true, products: { "CP01.maps": reason("presentation_config_changed") } },
    ] } };
    const cp = { ...base, current_entry: "cur", capabilities: { runs: true, presentation: true, jobs: true, stale_evaluation: true } };
    expect(currentStale(cp, report)).toEqual({ evaluable: true, products: [{ product: "CP01.maps", codes: ["presentation_config_changed"] }] });
    expect(currentStale({ ...cp, current_entry: null }, report).products).toEqual([]);
  });
  it("D-05: değerlendiricisi olmayan checkpoint 'değerlendirilemez' — bayat değil, güncel de değil", () => {
    const cp = { ...base, checkpoint: "CP02", current_entry: "c", capabilities: { runs: true, presentation: true, jobs: false, stale_evaluation: false } };
    expect(currentStale(cp, { offline: true, checkpoints: {} })).toEqual({ evaluable: false, products: [] });
  });
  it("D-07: LAB kartı özeti kayıttan türetilir", () => {
    const acc = { ...base, current_entry: "a", entries: [entry("a", "accepted_with_limitations")] };
    const ov = { city_id: "x", registry_version: 1, active_job: null,
      publication: { model: "derived_per_checkpoint" as const, data_authority: "available" as const },
      checkpoints: [acc, { ...acc, checkpoint: "CP02" }, { ...base, checkpoint: "CP03", status: "unimplemented" as const }] };
    expect(labSummary(ov)).toEqual({ accepted: 2, total: 3 });
    expect(labSummary(null)).toBeNull();
  });
  it("ilerleme oranı yalnız bilinen toplamla", () => {
    expect(progressFraction(null)).toBeNull();
    expect(progressFraction({ job_id: "j", checkpoint: "CP01", kind: "k", state: "running", created_at: "", started_at: null,
      finished_at: null, error: null, progress: { done: 40, total: 80 } })).toBe(0.5);
  });
});

describe("presentation binding (Codex PR #35)", () => {
  const cp = { checkpoint: "CP02", current_entry: "CP02:run-b" };
  const pres = (entry: string) => ({ state: "present" as const, checkpoint: "CP02", entry_id: entry, run_id: "run", presentation_id: "p" });
  it("shows a presentation only for the displayed acceptance entry", () => {
    expect(presentationMatches(pres("CP02:run-b"), cp)).toBe(true);
    expect(presentationMatches(pres("CP02:run-a"), cp)).toBe(false);
    expect(presentationMatches(pres("CP02:run-b"), { checkpoint: "CP01", current_entry: "CP02:run-b" })).toBe(false);
    expect(presentationMatches(pres("CP02:run-b"), { checkpoint: "CP02", current_entry: null })).toBe(false);
    expect(presentationMatches({ state: "none" }, cp)).toBe(false);
    expect(presentationMatches(null, cp)).toBe(false);
  });
  it("flags a mismatched presentation for one overview reconciliation", () => {
    expect(presentationOutOfDate(pres("CP02:run-a"), cp)).toBe(true);
    expect(presentationOutOfDate(pres("CP02:run-b"), cp)).toBe(false);
    expect(presentationOutOfDate({ state: "none" }, cp)).toBe(false);
  });
});

describe("map gallery paging (PKG-05)", () => {
  const maps = Array.from({ length: 30 }, (_, i) => ({
    map_id: `heat-istanbul-cp01-lst-q0-2013${String(i).padStart(4, "0")}-l8-v7`, item: i % 2 ? "LC08" : "LC09",
    validation_status: null, qa_status: null, locales: ["tr", "en"],
  }));
  it("renders only one page at first and counts the rest", () => {
    const v = galleryView(maps, "", GALLERY_PAGE);
    expect(v.items).toHaveLength(GALLERY_PAGE);
    expect(v.total).toBe(30);
    expect(v.matched).toBe(30);
    expect(v.remaining).toBe(30 - GALLERY_PAGE);
    expect(galleryView(maps, "", 100).remaining).toBe(0);
  });
  it("filters case-insensitively over map id and item, then pages", () => {
    const v = galleryView(maps, "  lc09 ", 5);
    expect(v.matched).toBe(15);
    expect(v.items.every((m) => m.item === "LC09")).toBe(true);
    expect(v.items).toHaveLength(5);
    expect(galleryView(maps, "20130003", 12).items.map((m) => m.map_id)).toEqual([maps[3].map_id]);
    expect(galleryView([], "x", 12)).toEqual({ items: [], total: 0, matched: 0, remaining: 0 });
    expect(galleryView(maps, "", -3).items).toHaveLength(0);
  });
});
