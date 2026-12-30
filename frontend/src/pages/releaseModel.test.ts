import { describe, expect, it } from "vitest";
import { categoryKey, familyKey, groupFigures, mapLabel, pickLocale, visibleCategories } from "./releaseModel";

describe("releaseModel", () => {
  it("bilinmeyen kategori ve aile güvenli anahtara düşer", () => {
    expect(categoryKey("table")).toBe("table");
    expect(categoryKey("<script>")).toBe("other");
    expect(familyKey("ndvi")).toBe("ndvi");
    expect(familyKey("zzz")).toBe("other");
  });
  it("harita adı okunur kısa etikete çevrilir", () => {
    expect(mapLabel("heat-istanbul-cp03-lst-q0-p2013-2017-v1")).toBe("lst q0 p2013-2017 v1");
    expect(mapLabel("heat-istanbul-cp02-ndvi-summer-2013-2017-v1")).toBe("ndvi summer-2013-2017 v1");
  });
  it("kategoriler sabit sırada, sıfırlar ve dışlananlar gizli", () => {
    const v = visibleCategories({ table: 2, atlas_sheet: 10, raster: 0, evidence: 3 }, ["atlas_sheet"]);
    expect(v).toEqual([{ key: "evidence", count: 3 }, { key: "table", count: 2 }]);
  });
  it("haritalar aileye göre gruplanır", () => {
    const g = groupFigures([
      { map: "b", family: "seasons", locales: {} }, { map: "z", family: "lst", locales: {} },
      { map: "a", family: "lst", locales: {} }, { map: "q", family: "weird", locales: {} },
    ]);
    expect(g.map((x) => x.family)).toEqual(["lst", "seasons", "other"]);
    expect(g[0].maps.map((m) => m.map)).toEqual(["a", "z"]);
  });
  it("dil seçimi", () => {
    expect(pickLocale(["en", "tr"], "tr")).toBe("tr");
    expect(pickLocale(["en"], "tr")).toBe("en");
    expect(pickLocale([], "tr")).toBeNull();
  });
});
