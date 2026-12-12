import { describe, expect, it } from "vitest";
import type { DerivedProblem, DerivedRelease } from "../api";
import { componentClass, detailFor, gateSummary, isProblem, shortHash, sortReleases, statusKey, statusTone, versionLabel } from "./derivedModel";

function rel(dataset_id: string, version: string, extra: Partial<DerivedRelease> = {}): DerivedRelease {
  return {
    dataset_id, version, kind: "derived", release_id: `r-${version}`, access_class: "SYNTHETIC", committed_at: "2026-12-01T00:00:00Z",
    status: "authorized_current", authorized_input: true, analysis_id: "HEAT", checkpoint: "CP01", city_id: "testkent",
    acceptance: { ordinal: null }, components: {}, objects: 0, references: 0, bytes: 0, gates: [], limitations: [], ...extra,
  };
}

describe("detail selection", () => {
  it("never shows a previous selection's detail under a newly selected release", () => {
    const a = rel("THERMALIS_DERIVED/HEAT_CP01/TESTKENT", "1.0.0");
    const b = rel("THERMALIS_DERIVED/HEAT_CP01/TESTKENT", "2.0.0", { status: "stale" });
    const aDetail = { ...a, status: "revoked", gates: [{ id: "G1", enforcement: "exclude_cells", applies_to: [], rule: null }] } as DerivedRelease;
    expect(detailFor(b, aDetail)).toBe(b);
    expect(detailFor(b, aDetail).status).toBe("stale");
    expect(detailFor(rel("THERMALIS_DERIVED/OTHER/TESTKENT", "1.0.0"), aDetail).status).toBe("authorized_current");
    expect(detailFor(a, aDetail)).toBe(aDetail);
    expect(detailFor(a, null)).toBe(a);
  });
});

describe("derived status", () => {
  it("maps known statuses and treats anything unknown as unverified (fail-closed)", () => {
    expect(statusKey("stale")).toBe("stale");
    expect(statusKey("something_new")).toBe("unverified");
    expect(statusKey(undefined)).toBe("unverified");
    expect(statusTone("authorized_current")).toBe("ok");
    expect(statusTone("stale")).toBe("warn");
    expect(statusTone("superseded")).toBe("muted");
    expect(statusTone("historical")).toBe("muted");
    expect(statusTone("revoked")).toBe("bad");
    expect(statusTone("garbage")).toBe("bad");
  });
});

describe("derived release list", () => {
  it("groups by collection, newest SemVer first (numeric, not lexical), problems last", () => {
    const problem: DerivedProblem = { release_ref: "THERMALIS_DERIVED/X/Y@1.0.0", problem: "derived_mirror_tampered" };
    const unknown: DerivedProblem = { release_ref: null, problem: "derived_release_not_synced" };
    const out = sortReleases([rel("THERMALIS_DERIVED/HEAT_CP01/TESTKENT", "2.0.0"), unknown, problem,
      rel("THERMALIS_DERIVED/HEAT_CP00/TESTKENT", "1.0.0"), rel("THERMALIS_DERIVED/HEAT_CP01/TESTKENT", "10.0.0")]);
    expect(out.map((r) => (isProblem(r) ? r.problem : `${r.dataset_id}@${r.version}`))).toEqual([
      "THERMALIS_DERIVED/HEAT_CP00/TESTKENT@1.0.0",
      "THERMALIS_DERIVED/HEAT_CP01/TESTKENT@10.0.0",
      "THERMALIS_DERIVED/HEAT_CP01/TESTKENT@2.0.0",
      "derived_mirror_tampered",
      "derived_release_not_synced",
    ]);
  });

  it("labels versions with the acceptance ordinal only when recorded", () => {
    expect(versionLabel(rel("A", "1.0.0", { acceptance: { ordinal: "a1" } }))).toBe("1.0.0 · a1");
    expect(versionLabel(rel("A", "1.0.0"))).toBe("1.0.0");
  });

  it("counts gates by enforcement without inventing any", () => {
    expect(gateSummary(rel("A", "1.0.0"))).toEqual({ total: 0, byEnforcement: {} });
    const gs = gateSummary(rel("A", "1.0.0", { gates: [
      { id: "CP01-G1", enforcement: "exclude_cells", applies_to: ["scientific/lst_scene/*.tif"] },
      { id: "STALE-CP00.crs_registry", enforcement: "not_authorized_input", applies_to: ["evidence/crs_registry.json"] },
    ] }));
    expect(gs).toEqual({ total: 2, byEnforcement: { exclude_cells: 1, not_authorized_input: 1 } });
  });

  it("classifies components and shortens only hash-like values", () => {
    expect(componentClass("scientific")).toBe("scientific");
    expect(componentClass("archive_figures")).toBe("archive_figures");
    expect(componentClass("records")).toBe("other");
    expect(shortHash("d2598e6e8c7c1296ff1d5cdff7c1ba830bed53af0ba484d37537e21a2932537a")).toBe("d2598e6e8c7c…");
    expect(shortHash("run-01")).toBe("run-01");
  });
});
