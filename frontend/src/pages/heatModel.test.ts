import { describe, expect, it } from "vitest";
import { checkpointState, checkpointStale, codeKey, progressFraction, STALE_CODES, staleProducts, splitLegacyPresentation, heatStatusScope, mergePreliminaryStatus, verifiedStatus, type HeatOverview, type HeatCheckpoint, type StaleEval, type StaleReport } from "./heatModel";

const base: HeatCheckpoint = {
  checkpoint: "CP01", status: "implemented", title: "t", line: "main", prerequisites: ["CP00"],
  execution_modes: [], current_entry: null, entries: [],
};
const entry = (id: string, state: string) => ({
  entry_id: id, checkpoint: "CP01", run_id: "r", state, production_mode: "production", created_at: "",
  owner_decision: null, publication_status: "NOT_PUBLISHED", stale_flags: [], origin: null,
});

describe("heatModel", () => {
  it("uygulanmamış checkpoint sonuç göstermez", () => {
    expect(checkpointState({ ...base, status: "unimplemented" })).toBe("unimplemented");
  });
  it("çalıştırıcısız checkpoint yalnız güncel kabul kaydını gösterir (sınırlılık korunur)", () => {
    const cp = { ...base, status: "unimplemented" as const, current_entry: "c", entries: [entry("c", "accepted_with_limitations")] };
    expect(checkpointState(cp)).toBe("accepted_with_limitations");
    expect(checkpointState({ ...cp, entries: [entry("c", "candidate")] })).toBe("unimplemented");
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
  it("non-current stale runs are not counted against the current acceptance; reasons remain available", () => {
    const staleEval = (entry_id: string, product: string, code: string): StaleEval => ({
      entry_id, stale: true, products: { [product]: { stale: true, reasons: [{ product, code, detail: null }], unverifiable: [] } },
    });
    const old = staleEval("old", "CP01.scene_lst", "method_implementation_changed");
    const cur = staleEval("current", "CP01.maps", "presentation_config_changed");
    const cp00 = staleEval("cp00", "CP00.crs_registry", "owner_decision_changed");
    const report: StaleReport = { offline: true, checkpoints: { CP00: cp00, CP01: [old, cur] } };
    const cp = { ...base, current_entry: "current", entries: [entry("old", "technically_validated"), entry("current", "accepted_with_limitations")] };
    const e = checkpointStale(cp, report);
    expect(staleProducts(e.current)).toEqual([{ product: "CP01.maps", codes: ["presentation_config_changed"] }]);
    expect(e.other).toEqual([old]);
    expect(staleProducts(e.other[0])).toHaveLength(1);
    expect(checkpointStale({ ...cp, checkpoint: "CP00", current_entry: "cp00" }, report).current).toEqual(cp00);
    expect(checkpointStale({ ...cp, current_entry: "unavailable" }, report).current).toBeUndefined();
    expect(checkpointStale({ ...cp, current_entry: null }, report).other).toEqual([old, cur]);
    expect(checkpointStale({ ...cp, checkpoint: "CP03" }, report).supported).toBe(false);
  });
  it("bilinmeyen kod genel anahtara düşer", () => {
    expect(codeKey("heat.stale_code", "owner_decision_changed", STALE_CODES)).toBe("heat.stale_code.owner_decision_changed");
    expect(codeKey("heat.stale_code", "nope", STALE_CODES)).toBe("heat.stale_code.unknown");
  });
  it("ilerleme oranı yalnız bilinen toplamla", () => {
    expect(progressFraction(null)).toBeNull();
    expect(progressFraction({ job_id: "j", checkpoint: "CP01", kind: "k", state: "running", created_at: "", started_at: null,
      finished_at: null, error: null, progress: { done: 40, total: 80 } })).toBe(0.5);
  });
});

describe("legacy atlas separation", () => {
  const id = "CP01:cp01-20261208T131212Z-b94a6d";
  const cp = { ...base, current_entry: id, entries: [{ ...entry(id, "accepted_with_limitations"),
    origin: { kind: "run", presentation_id: "pres-bd504ca490187bcb" } }] };
  const ev: StaleEval = { entry_id: id, stale: true, products: { "CP01.maps": {
    stale: true, unverifiable: [], reasons: ["presentation_config_changed", "upstream_stale"].map(code =>
      ({ product: "CP01.maps", code, detail: null })) } } };
  const atlas = { checkpoint: "CP01", items: Array.from({length:14}, (_, i) => ({
      id: String(i), slug: String(i), title_tr: "", title_en: "", qa_status: "PASS", acceptance: "accepted_with_limitations"
    })), qa: null, release: { dataset_id: "THERMALIS_DERIVED/HEAT_CP01_04/ISTANBUL", version: "4.0.0",
      release_id: "581ca10848f3dcaf06e98e8829dcfbb47e4c805604581dde5ff954bea738b145",
      status: "authorized_current", access_class: "RESTRICTED", committed_at: "", acceptance: "accepted_with_limitations" } };
  it("archives only legacy presentation config and keeps genuine upstream reasons", () => {
    const parts = splitLegacyPresentation(cp, ev, atlas);
    expect(parts.archived).toEqual([{ product: "CP01.maps", codes: ["presentation_config_changed"] }]);
    expect(parts.active).toEqual([{ product: "CP01.maps", codes: ["upstream_stale"] }]);
  });
  it("fails closed when no verified exact release, item count or presentation identity", () => {
    for (const x of [null, { ...atlas, items: atlas.items.slice(1) }, { ...atlas, release: { ...atlas.release, release_id: "new" } }]) {
      expect(splitLegacyPresentation(cp, ev, x).archived).toEqual([]);
      expect(splitLegacyPresentation(cp, ev, x).active).toEqual(staleProducts(ev));
    }
    expect(splitLegacyPresentation({ ...cp, entries: [entry(id, "accepted_with_limitations")] }, ev, atlas).archived).toEqual([]);
  });
});

describe("online status stability", () => {
  const cp00: StaleEval = { entry_id: "CP00:a", stale: false, products: {} };
  const online: StaleReport = { offline: false, checkpoints: { CP00: cp00, CP01: [] } };
  const offline: StaleReport = { offline: true, checkpoints: { CP00: { ...cp00, stale: true, products: {
    "CP00.crs_registry": { stale: true, reasons: [{ product: "CP00.crs_registry", code: "owner_decision_changed", detail: null }], unverifiable: [] }
  } } } };
  const overview: HeatOverview = {
    city_id: "istanbul", registry_version: 23, active_job: null, publication: "",
    checkpoints: [{ ...base, checkpoint: "CP00", current_entry: "CP00:a", entries: [{ ...entry("CP00:a", "accepted_with_limitations"), checkpoint: "CP00" }] },
      { ...base, current_entry: "CP01:a", entries: [entry("CP01:a", "accepted_with_limitations")] },
      { ...base, checkpoint: "CP05", current_entry: null }]
  };
  it("offline diagnostics never generate confirmed active warning counts", () => {
    expect(verifiedStatus(offline)).toBeNull();
    expect(staleProducts(checkpointStale(overview.checkpoints[0], verifiedStatus(offline)).current)).toEqual([]);
  });
  it("delayed offline polling cannot replace verified result for unchanged scope", () => {
    let state: StaleReport | null = offline;
    state = online;
    for (let i=0; i<20; i++) state = mergePreliminaryStatus(state, offline, true);
    expect(verifiedStatus(state)).toBe(online);
    expect(staleProducts(checkpointStale(overview.checkpoints[0], state).current)).toEqual([]);
  });
  it("unrelated registry increments preserve scope, true relevant changes invalidate it", () => {
    const unrelated = { ...overview, registry_version: 24, checkpoints: overview.checkpoints.map(c =>
      c.checkpoint === "CP05" ? { ...c, current_entry: "CP05:new" } : c) };
    expect(heatStatusScope(unrelated)).toBe(heatStatusScope(overview));
    const changed = { ...overview, registry_version: 25, checkpoints: overview.checkpoints.map(c =>
      c.checkpoint === "CP00" ? { ...c, current_entry: "CP00:b" } : c) };
    expect(heatStatusScope(changed)).not.toBe(heatStatusScope(overview));
    expect(verifiedStatus(mergePreliminaryStatus(online, offline, false))).toBeNull();
  });
  it("real subsequent online warning remains a confirmed warning", () => {
    const changedOnline = { ...offline, offline: false };
    expect(staleProducts(checkpointStale(overview.checkpoints[0], verifiedStatus(changedOnline)).current))
      .toEqual([{ product: "CP00.crs_registry", codes: ["owner_decision_changed"] }]);
  });
});
