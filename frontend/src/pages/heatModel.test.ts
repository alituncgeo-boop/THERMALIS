import { describe, expect, it } from "vitest";
import {
  checkpointState, codeKey, progressFraction, PUBLICATION_STATES, publicationTone, STALE_CODES, staleProducts,
  type HeatCheckpoint, type PublicationState,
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
  it("ilerleme oranı yalnız bilinen toplamla", () => {
    expect(progressFraction(null)).toBeNull();
    expect(progressFraction({ job_id: "j", checkpoint: "CP01", kind: "k", state: "running", created_at: "", started_at: null,
      finished_at: null, error: null, progress: { done: 40, total: 80 } })).toBe(0.5);
  });
});
