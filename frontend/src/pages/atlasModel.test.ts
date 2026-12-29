import { describe, expect, it } from "vitest";
import { atlasRows, atlasUrl } from "./atlasModel";

describe("atlas model", () => {
  it("builds per-product coverage rows", () => {
    expect(atlasRows({ checkpoint: "CP02", items: [], qa: { "2014": { indices: { NDVI: { coverage_pct: 98.67, p0_fill_pct: 7.61 } } } } }))
      .toEqual([{ product: "NDVI 2014", coverage: 98.67, p0: 7.61 }]);
    expect(atlasRows({ checkpoint: "CP04", items: [], qa: { Terra_Day_K04_expanded_err_le2K: { coverage_pct: 98.72 } } }))
      .toEqual([{ product: "Terra_Day", coverage: 98.72, p0: null }]);
    expect(atlasRows({ checkpoint: "CP01", items: [], qa: null })).toEqual([]);
  });

  it("requests full sheets only by id", () => {
    expect(atlasUrl("CP01")).toBe("/api/analysis/v1/heat/istanbul/atlas/CP01");
    expect(atlasUrl("CP01", "x", "thumb", "tr")).toBe("/api/analysis/v1/heat/istanbul/atlas/CP01/x/thumb?locale=tr");
  });
});
