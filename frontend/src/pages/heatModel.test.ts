import { describe, expect, it } from "vitest";
import { checkpointState, checkpointStale, codeKey, progressFraction, STALE_CODES, staleProducts, splitLegacyPresentation, heatStatusScope, heatStatusAuditScope, pendingStatusCell, statusHeaderLabel, mergePreliminaryStatus, verifiedStatus, readVerifiedStatusSnapshot, saveVerifiedStatusSnapshot, statusRecheckDelay, type HeatOverview, type HeatCheckpoint, type StaleEval, type StaleReport } from "./heatModel";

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
  it("cached legacy presentation waits neutrally for Atlas without hiding upstream warnings", () => {
    const waiting = splitLegacyPresentation(cp, ev, undefined);
    expect(waiting.pending).toEqual([{ product: "CP01.maps", codes: ["presentation_config_changed"] }]);
    expect(waiting.archived).toEqual([]);
    expect(waiting.active).toEqual([{ product: "CP01.maps", codes: ["upstream_stale"] }]);
    const confirmed = splitLegacyPresentation(cp, ev, atlas);
    expect(confirmed.pending).toEqual([]);
    expect(confirmed.archived).toEqual(waiting.pending);
    const failed = splitLegacyPresentation(cp, ev, null);
    expect(failed.pending).toEqual([]);
    expect(failed.active).toEqual(staleProducts(ev));
    const onlyLegacy = { ...ev, products: { "CP01.maps": { stale:true, unverifiable:[], reasons: [{ product:"CP01.maps", code:"presentation_config_changed", detail:null }] } } };
    expect(splitLegacyPresentation(cp, onlyLegacy, undefined).active).toEqual([]);
    expect(splitLegacyPresentation(cp, onlyLegacy, atlas).active).toEqual([]);
    const unverifiable = { ...onlyLegacy, products: { "CP01.maps": { ...onlyLegacy.products["CP01.maps"], unverifiable: ["source"] } } };
    expect(splitLegacyPresentation(cp, unverifiable, undefined).active).toEqual(staleProducts(unverifiable));
    expect(splitLegacyPresentation(cp, unverifiable, atlas).active).toEqual(staleProducts(unverifiable));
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
    const candidate = { ...overview, registry_version: 25, checkpoints: overview.checkpoints.map(c =>
      c.checkpoint === "CP01" ? { ...c, entries: [...c.entries, entry("CP01:new-candidate","technically_validated")] } : c) };
    expect(heatStatusScope(candidate)).toBe(heatStatusScope(overview));
    expect(heatStatusAuditScope(candidate)).not.toBe(heatStatusAuditScope(overview));
    const changed = { ...overview, registry_version: 25, checkpoints: overview.checkpoints.map(c =>
      c.checkpoint === "CP00" ? { ...c, current_entry: "CP00:b" } : c) };
    expect(heatStatusScope(changed)).not.toBe(heatStatusScope(overview));
    expect(verifiedStatus(mergePreliminaryStatus(online, offline, false))).toBeNull();
  });
  it("shows neutral dash only while initial check is pending, not after failure", () => {
    expect(pendingStatusCell(true)).toBe("-");
    expect(pendingStatusCell(false)).toBeNull();
  });
  it("does not render any transient global label while pending; true failures remain visible", () => {
    expect(statusHeaderLabel(null,true,false)).toBeNull();
    expect(statusHeaderLabel(offline,true,false)).toBeNull();
    expect(statusHeaderLabel(online,true,false)).toBeNull();
    expect(statusHeaderLabel(null,false,true)).toBe("heat.stale_offline");
    expect(statusHeaderLabel(online,false,true)).toBe("heat.stale_last_verified");
    expect(statusHeaderLabel(online,false,false)).toBe("heat.stale_online");
  });
  it("real subsequent online warning remains a confirmed warning", () => {
    const changedOnline = { ...offline, offline: false };
    expect(staleProducts(checkpointStale(overview.checkpoints[0], verifiedStatus(changedOnline)).current))
      .toEqual([{ product: "CP00.crs_registry", codes: ["owner_decision_changed"] }]);
  });
});

describe("last verified session snapshot", () => {
  const scope = JSON.stringify([["CP00","CP00:a",[]],["CP01","CP01:a",[]]]);
  const online: StaleReport = { offline:false, checkpoints:{
    CP00:{entry_id:"CP00:a",stale:false,products:{}},
    CP01:[{entry_id:"CP01:a",stale:false,products:{}}]
  } };
  function storage() {
    const m = new Map<string,string>();
    return { getItem:(k:string)=>m.get(k)??null, setItem:(k:string,v:string)=>{m.set(k,v);} };
  }
  it("hard reload can restore the exact verified scope and original timestamp", () => {
    const store=storage(); saveVerifiedStatusSnapshot(store,"istanbul",scope,online,1000);
    const restored=readVerifiedStatusSnapshot(store,"istanbul",scope,5000);
    expect(restored?.report).toEqual(online); expect(restored?.checkedAt).toBe(1000);
    expect(statusRecheckDelay(restored,false,5000)).toBe(56_000);
    expect(statusRecheckDelay(restored,true,5000)).toBe(0);
    expect(statusRecheckDelay(restored,false,61001)).toBe(0);
  });
  it("rejects offline snapshots, new identities, other cities and wrong current result IDs", () => {
    const store=storage();
    expect(saveVerifiedStatusSnapshot(store,"istanbul",scope,{...online,offline:true},1000)).toBeNull();
    expect(readVerifiedStatusSnapshot(store,"istanbul",scope,5000)).toBeNull();
    saveVerifiedStatusSnapshot(store,"istanbul",scope,online,1000);
    expect(readVerifiedStatusSnapshot(store,"other",scope,5000)).toBeNull();
    expect(readVerifiedStatusSnapshot(store,"istanbul",scope.replace("CP00:a","CP00:b"),5000)).toBeNull();
    saveVerifiedStatusSnapshot(store,"istanbul",scope,{...online,checkpoints:{...online.checkpoints,CP00:{entry_id:"wrong",stale:false,products:{}}}},2000);
    expect(readVerifiedStatusSnapshot(store,"istanbul",scope,5000)).toBeNull();
  });
  it("fresh genuine online changes replace previous cached zero counts", () => {
    const store=storage(); saveVerifiedStatusSnapshot(store,"istanbul",scope,online,1000);
    const updated={...online,checkpoints:{...online.checkpoints,CP00:{entry_id:"CP00:a",stale:true,products:{"CP00.crs_registry":{stale:true,reasons:[{product:"CP00.crs_registry",code:"owner_decision_changed",detail:null}],unverifiable:[]}}}}};
    saveVerifiedStatusSnapshot(store,"istanbul",scope,updated,3000);
    const restored=readVerifiedStatusSnapshot(store,"istanbul",scope,5000);
    expect(restored?.checkedAt).toBe(3000);expect(restored?.report.checkpoints.CP00?.stale).toBe(true);
  });
});
