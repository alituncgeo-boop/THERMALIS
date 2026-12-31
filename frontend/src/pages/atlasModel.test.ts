import { describe, expect, it } from "vitest";
import { atlasAccepted, atlasGroups, atlasSeason, atlasRows, atlasUrl, type AtlasItem, type AtlasRelease } from "./atlasModel";

describe("atlas model", () => {
  it("builds per-product coverage rows", () => {
    expect(atlasRows({ checkpoint: "CP02", items: [], qa: { "2014": { indices: { NDVI: { coverage_pct: 98.67, p0_fill_pct: 7.61 } } } } }))
      .toEqual([{ product: "NDVI 2014", coverage: 98.67, p0: 7.61 }]);
    expect(atlasRows({ checkpoint: "CP04", items: [], qa: { Terra_Day_K04_expanded_err_le2K: { coverage_pct: 98.72 } } }))
      .toEqual([{ product: "Terra_Day", coverage: 98.72, p0: null }]);
    expect(atlasRows({ checkpoint: "CP01", items: [], qa: null })).toEqual([]);
  });

  it("keeps CP03 complete-summer and descriptive sheets apart, with list positions", () => {
    const item = (slug: string, family?: AtlasItem["family"]): AtlasItem => ({ id: slug, slug, title_tr: "", title_en: "", qa_status: null, acceptance: null, family });
    const groups = atlasGroups([item("jja-a", "complete_summer"), item("lst-a", "descriptive"), item("jja-b", "complete_summer")]);
    expect(groups.map((g) => [g.family, g.rows.map((r) => r.index)])).toEqual([["complete_summer", [0, 2]], ["descriptive", [1]]]);
    expect(atlasGroups([item("a"), item("b")])).toHaveLength(1);
  });

  it("orders CP06 groups, keeps ungrouped sheets and drops empty groups", () => {
    const item = (slug: string, family?: AtlasItem["family"]): AtlasItem => ({ id: slug, slug, title_tr: "", title_en: "", qa_status: null, acceptance: null, family });
    const groups = atlasGroups([item("p", "period"), item("a", "annual"), item("c", "chart"), item("x")]);
    expect(groups.map((g) => [g.family, g.rows.map((r) => r.index)])).toEqual([["period", [0]], ["annual", [1]], ["chart", [2]], [null, [3]]]);
  });

  it("tells the full-year and summer versions of a chart apart", () => {
    const item = (slug: string, family: AtlasItem["family"]): AtlasItem => ({ id: slug, slug, title_tr: "", title_en: "", qa_status: null, acceptance: null, family });
    expect([item("x-days-year", "chart"), item("x-days-jja", "chart"), item("station-comparison", "chart"), item("x-jja", "period")].map(atlasSeason)).toEqual(["year", "jja", null, null]);
  });

  it("never treats a working package as accepted", () => {
    const release: AtlasRelease = { dataset_id: "d", version: "0.1.0-rc1", release_id: "r", status: "historical", access_class: "RESTRICTED", committed_at: "", acceptance: "pending_owner_acceptance" };
    expect(atlasAccepted({ checkpoint: "CP06", items: [], qa: null, release })).toBe(false);
  });

  it("reports acceptance only for a currently authorized release", () => {
    const release: AtlasRelease = { dataset_id: "d", version: "4.0.0", release_id: "r", status: "authorized_current", access_class: "RESTRICTED", committed_at: "", acceptance: "accepted_with_limitations" };
    const listing = { checkpoint: "CP01", items: [], qa: null };
    expect(atlasAccepted({ ...listing, release })).toBe(true);
    expect(atlasAccepted({ ...listing, release: { ...release, status: "revoked" } })).toBe(false);
    expect(atlasAccepted({ ...listing, release: null })).toBe(false);
  });

  it("requests full sheets only by id", () => {
    expect(atlasUrl("CP01")).toBe("/api/analysis/v1/heat/istanbul/atlas/CP01");
    expect(atlasUrl("CP01", "x", "thumb", "tr")).toBe("/api/analysis/v1/heat/istanbul/atlas/CP01/x/thumb?locale=tr");
  });
});
