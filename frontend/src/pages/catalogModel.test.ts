import { describe, expect, it } from "vitest";
import type { CatalogCollection, CollectionComponent } from "../api";
import { activeFilterCount, analysisCounts, collectionTitle, UNTAGGED, componentTitle, EMPTY_FILTERS, facets, filterCollections, groupByTheme, pick, yearSpan } from "./catalogModel";

function comp(id: string, name: string, extra: Partial<CollectionComponent> = {}): CollectionComponent {
  return {
    id, name, title: { tr: null, en: null, source: "identifier" }, source_title: null, kind: "vector", role: "source_layer", format: "filegdb_vector",
    published: true, geometry_type: "Multi Polygon", feature_count: 10, item_count: null, resolution: null, crs_name: null, dataset_version: "1.0.0",
    content_id: null, ...extra,
  };
}

function coll(family: string, extra: Partial<CatalogCollection> = {}): CatalogCollection {
  const id = `THERMALIS_DATA/${family}/ISTANBUL`;
  return {
    id, family, place: "ISTANBUL", city: { code: "ISTANBUL" }, theme: "reference", theme_title: null,
    title: { tr: null, en: null, source: "identifier" }, summary: { tr: null, en: null, source: null },
    source: { organization: "Org", product: null, citation: null, doi: null }, version: "1.0.0", versions: ["1.0.0"], registered_at: null,
    package_id: `${family}_v1`, data_types: ["vector"], formats: ["filegdb_vector"], components: [comp(`${id}/A`, "A")], variables: [],
    counts: { components: 1, published: 1, auxiliary: 0, items: null, features: 10 },
    temporal: { entries: [], start: null, end: null, continuity: [], acquisition_months: [], known: false },
    spatial: { crs: [], resolutions: [], geometry_types: [] },
    status: {
      publication: { state: "COMMITTED", backend: "r2", committed_at: null }, integrity: { status: "PASS", last_successful_at: null, checks: 1, method: null },
      quality: { status: "QA_CONDITIONAL" }, semantics: { verified: 0, declared: 0, inferred: 0, unknown: 0, total: 0 },
      access: { classification: "RESTRICTED", physical_access: "token_required" }, readiness: { state: "NOT_READY", source: null, release_readiness: null },
      accessibility: { state: "VERIFIED_RETRIEVABLE" }, format_support: { state: "STRUCTURED", readable: 1, published: 1 },
    },
    storage: { backend: "r2", bytes: 1, objects: 1 }, record_issue_count: 0, revision_count: 0, undefined_code_domains: 0, limitations: [],
    ...extra,
  };
}

const themeTitle = (id: string) => id;

describe("collection-first catalog model", () => {
  const buildings = comp("T/HD26/ISTANBUL/BUILDINGS", "BUILDINGS", { title: { tr: "Binalar", en: "Buildings", source: "presentation" } });
  const hd26 = coll("HD26_URBAN_MORPHOLOGY", {
    theme: "terrain_morphology", title: { tr: "Kentsel Morfoloji", en: "Urban Morphology", source: "presentation" },
    components: [buildings, comp("T/HD26/ISTANBUL/LAND_USE", "LAND_USE")], counts: { components: 2, published: 2, auxiliary: 0, items: null, features: 3 },
  });
  const hd02 = coll("HD02_LANDSAT_LST", {
    theme: "climate", data_types: ["raster_collection"], formats: [], source: { organization: "USGS", product: "Landsat", citation: null, doi: null },
    status: { ...hd26.status, access: { classification: "PUBLIC", physical_access: "open" }, readiness: { state: "NOT_DECLARED", source: null, release_readiness: null } },
    temporal: { entries: [], start: "2013-06-28", end: "2026-08-27", continuity: ["selected_acquisitions"], acquisition_months: [6, 7, 8], known: true },
    variables: [{ code: "ST_B10", source_title: "Surface Temperature Band (B10)", title: { tr: "Yeryüzü Yüzey Sıcaklığı", en: "Land Surface Temperature" } }],
  });
  const all = [hd26, hd02];

  it("uses presentation titles, falls back to original names, never invents", () => {
    expect(collectionTitle(hd26, "en")).toBe("Urban Morphology");
    expect(collectionTitle(hd26, "tr")).toBe("Kentsel Morfoloji");
    expect(collectionTitle(coll("HD99_X"), "en")).toBe("HD99_X");
    expect(componentTitle(buildings, "tr")).toBe("Binalar");
    expect(componentTitle(comp("x", "LAND_USE"), "en")).toBe("LAND_USE");
    expect(pick({ tr: null, en: "Only English" }, "tr")).toBe("Only English");
  });

  it("matches collections, components and bands across languages without duplicates", () => {
    const byTitle = filterCollections(all, { ...EMPTY_FILTERS, query: "kentsel" }, themeTitle);
    expect(byTitle.map((m) => m.collection.family)).toEqual(["HD26_URBAN_MORPHOLOGY"]);
    expect(byTitle[0].matchedSelf).toBe(true);
    const byComponent = filterCollections(all, { ...EMPTY_FILTERS, query: "binalar" }, themeTitle);
    expect(byComponent).toHaveLength(1);
    expect(byComponent[0].matchedComponents.map((c) => c.name)).toEqual(["BUILDINGS"]);
    expect(filterCollections(all, { ...EMPTY_FILTERS, query: "ST_B10" }, themeTitle).map((m) => m.collection.family)).toEqual(["HD02_LANDSAT_LST"]);
    expect(filterCollections(all, { ...EMPTY_FILTERS, query: "yuzey sicakligi" }, themeTitle).map((m) => m.collection.family)).toEqual(["HD02_LANDSAT_LST"]);
    const byField = filterCollections(all, { ...EMPTY_FILTERS, query: "HEIGHT_M" }, themeTitle, new Map([[buildings.id, ["HEIGHT_M"]]]));
    expect(byField.map((m) => [m.collection.family, m.matchedComponents.map((c) => c.name)])).toEqual([["HD26_URBAN_MORPHOLOGY", ["BUILDINGS"]]]);
  });

  it("filters by independent status dimensions and by known temporal overlap only", () => {
    expect(filterCollections(all, { ...EMPTY_FILTERS, access: "PUBLIC" }, themeTitle).map((m) => m.collection.family)).toEqual(["HD02_LANDSAT_LST"]);
    expect(filterCollections(all, { ...EMPTY_FILTERS, readiness: "NOT_READY" }, themeTitle).map((m) => m.collection.family)).toEqual(["HD26_URBAN_MORPHOLOGY"]);
    expect(filterCollections(all, { ...EMPTY_FILTERS, dataType: "raster_collection" }, themeTitle)).toHaveLength(1);
    // Zaman kapsamı bilinmeyen koleksiyon yıl filtresinde varsayılmaz (elenir).
    expect(filterCollections(all, { ...EMPTY_FILTERS, yearFrom: "2020" }, themeTitle).map((m) => m.collection.family)).toEqual(["HD02_LANDSAT_LST"]);
    expect(filterCollections(all, { ...EMPTY_FILTERS, yearTo: "2012" }, themeTitle)).toHaveLength(0);
    expect(activeFilterCount({ ...EMPTY_FILTERS, query: "x", theme: "climate", yearFrom: "2020" })).toBe(2);
    expect(yearSpan("2013-06-28", "2026-08-27")).toBe("2013–2026");
    expect(yearSpan(null, null)).toBeNull();
  });

  it("filters by analysis tag and untagged, combined with theme and search", () => {
    const tagged = [{ ...hd26, analyses: ["HEAT", "FLOOD"] }, { ...hd02, analyses: [] }];
    expect(filterCollections(tagged, { ...EMPTY_FILTERS, analysis: "HEAT" }, themeTitle).map((m) => m.collection.family)).toEqual(["HD26_URBAN_MORPHOLOGY"]);
    expect(filterCollections(tagged, { ...EMPTY_FILTERS, analysis: UNTAGGED }, themeTitle).map((m) => m.collection.family)).toEqual(["HD02_LANDSAT_LST"]);
    expect(filterCollections(tagged, { ...EMPTY_FILTERS, analysis: "HEAT", theme: "climate" }, themeTitle)).toHaveLength(0);
    expect(filterCollections(tagged, { ...EMPTY_FILTERS, analysis: "HEAT", query: "binalar" }, themeTitle)[0].matchedComponents.map((c) => c.name)).toEqual(["BUILDINGS"]);
    expect(filterCollections(tagged, { ...EMPTY_FILTERS, query: "flood" }, themeTitle).map((m) => m.collection.family)).toEqual(["HD26_URBAN_MORPHOLOGY"]);
    expect(analysisCounts(tagged, ["HEAT", "FLOOD", "EMPTY"])).toEqual([
      { id: "HEAT", count: 1 }, { id: "FLOOD", count: 1 }, { id: "EMPTY", count: 0 }, { id: UNTAGGED, count: 1 }]);
    expect(activeFilterCount({ ...EMPTY_FILTERS, analysis: "HEAT" })).toBe(1);
  });

  it("groups by theme order and derives facets from real records", () => {
    const groups = groupByTheme(filterCollections(all, EMPTY_FILTERS, themeTitle), [
      { id: "climate", order: 20, title: null, summary: null }, { id: "terrain_morphology", order: 30, title: null, summary: null }]);
    expect(groups.map((g) => g.theme.id)).toEqual(["climate", "terrain_morphology"]);
    const fc = facets(all);
    expect(fc.access).toEqual([["PUBLIC", 1], ["RESTRICTED", 1]]);
    expect(fc.yearMin).toBe(2013);
    expect(fc.yearMax).toBe(2026);
  });

  it("stays fast on a large synthetic catalog (2,000 collections × 25 components)", () => {
    const big: CatalogCollection[] = Array.from({ length: 2000 }, (_, i) => coll(`HD${i}_SYN`, {
      theme: ["climate", "reference", "ecology"][i % 3],
      components: Array.from({ length: 25 }, (_, j) => comp(`S/${i}/${j}`, `LAYER_${i}_${j}`)),
      counts: { components: 25, published: 25, auxiliary: 0, items: null, features: 1 },
    }));
    const t0 = performance.now();
    const res = filterCollections(big, { ...EMPTY_FILTERS, query: "layer_1999_24" }, themeTitle);
    const groups = groupByTheme(filterCollections(big, { ...EMPTY_FILTERS, theme: "climate" }, themeTitle), []);
    facets(big);
    const elapsed = performance.now() - t0;
    expect(res).toHaveLength(1);
    expect(res[0].matchedComponents.map((c) => c.name)).toEqual(["LAYER_1999_24"]);
    expect(groups[0].matches).toHaveLength(667);
    expect(elapsed).toBeLessThan(1500);
  });
});
