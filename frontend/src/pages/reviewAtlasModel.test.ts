import { describe, expect, it } from "vitest";
import { reviewCheckpoints, reviewUrl, validReviewListing, primaryHeatAtlas, validPrimaryReviewListing, cp03DisplaySelection, cp01DisplaySelection } from "./reviewAtlasModel";
const candidate = {
  checkpoint: "CP05",
  release_id: "candidate-local-1",
  status: "PENDING_OWNER_REVIEW",
  authorized_input: false,
  active_science_unchanged: true,
  items: [{ map_id:"map1",slug:"day-2019",scope:"CP05_PRE_APR2025_2018_24",title_tr:"Gündüz",title_en:"Day",coverage_pct:null }]
};
describe("same-HEAT review atlas", () => {
  it("keeps CP02/04 accepted Atlas separate and selects review groups within relevant checkpoints", () => {
    expect(reviewCheckpoints("CP01")).toEqual(["CP01-RECOMPUTE"]);
    expect(reviewCheckpoints("CP03")).toEqual(["CP03"]);
    expect(reviewCheckpoints("CP05")).toEqual(["CP05"]);
    expect(reviewCheckpoints("CP02")).toEqual([]);
    expect(reviewCheckpoints("CP04")).toEqual([]);
  });
  it("uses same-origin listing, sheet and thumbnail endpoints with encoded map IDs", () => {
    expect(reviewUrl("CP05")).toBe("/api/analysis/v1/heat/istanbul/review/CP05");
    expect(reviewUrl("CP01-OLI","map/a","sheet","tr")).toBe("/api/analysis/v1/heat/istanbul/review/CP01-OLI/map%2Fa/sheet?locale=tr");
    expect(reviewUrl("CP03","map1","thumb","en")).toContain("/CP03/map1/thumb?locale=en");
  });
  it("allows a pending CP05 local candidate with unavailable coverage, not invented zero", () => {
    expect(validReviewListing(candidate,"CP05")).toBe(true);
    expect(candidate.items[0].coverage_pct).toBeNull();
  });
  it("rejects candidate status or identity mismatch and prevents accepted input conflation", () => {
    expect(validReviewListing(candidate,"CP01")).toBe(false);
    expect(validReviewListing({...candidate,authorized_input:true},"CP05")).toBe(false);
    expect(validReviewListing({...candidate,status:"owner_accepted"},"CP05")).toBe(false);
    expect(validReviewListing({...candidate,active_science_unchanged:false},"CP05")).toBe(false);
    expect(validReviewListing({...candidate,items:[...candidate.items,...candidate.items]},"CP05")).toBe(false);
    expect(validReviewListing({...candidate,items:[]},"CP05")).toBe(false);
  });
});

describe("visual CP03 adoption is not scientific acceptance", () => {
  const selected = [
    ...["historical","protect","fixed-reference"].map(x => `heat-istanbul-cp03-jja-${x}-cov1-rev5-augmented`),
    ...["historical","protect","recent"].map(x => `heat-istanbul-cp03-lst-${x}-cov1-rev5-descriptive`)
  ];
  const qa = ["historical","protect","fixed-reference"].map(x => `heat-istanbul-cp03-jja-${x}-cov1-rev5-strict-oli`);
  const listing = { ...candidate, checkpoint:"CP03" as const, status:"PENDING_OWNER_REVIEW" as const,
    authorized_input:false as const, active_science_unchanged:true as const,
    items:[...selected,...qa].map(map_id => ({...candidate.items[0],map_id})),
    display_selection:{state:"OWNER_VISUAL_ADOPTED",selected_map_ids:selected,qa_map_ids:qa,
      authorized_input:false,scientific_acceptance:"PENDING_OWNER_REVIEW"} };
  it("selects six main maps and three optional quality maps exactly", () => {
    expect(cp03DisplaySelection(listing)?.main.map(x => x.map_id)).toEqual(selected);
    expect(cp03DisplaySelection(listing)?.qa.map(x => x.map_id)).toEqual(qa);
  });
  it("does not replace accepted display on missing, mismatched, duplicate, extra or scientific authority claims", () => {
    expect(cp03DisplaySelection({...listing,display_selection:undefined})).toBeNull();
    expect(cp03DisplaySelection({...listing,items:listing.items.slice(1)})).toBeNull();
    expect(cp03DisplaySelection({...listing,items:[...listing.items,{...listing.items[0],map_id:"extra"}]})).toBeNull();
    expect(cp03DisplaySelection({...listing,display_selection:{...listing.display_selection,selected_map_ids:[...selected.slice(1),qa[0]]}})).toBeNull();
    expect(cp03DisplaySelection({...listing,display_selection:{...listing.display_selection,qa_map_ids:[qa[0],qa[0],qa[2]]}})).toBeNull();
    expect(cp03DisplaySelection({...listing,display_selection:{...listing.display_selection,authorized_input:true}})).toBeNull();
  });
});

it("adopts precisely all 14 CP01 annual visual IDs with no science acceptance",()=>{
 const ids=Array.from({length:14},(_,i)=>`heat-istanbul-cp01-lst-${2013+i}-cov1-rev6-observed-jja`);
 const listing={...candidate,checkpoint:"CP01-RECOMPUTE" as const,status:"PENDING_OWNER_REVIEW" as const,authorized_input:false as const,active_science_unchanged:true as const,items:ids.map(map_id=>({...candidate.items[0],map_id})),display_selection:{version:"1.0.0",state:"OWNER_VISUAL_ADOPTED",authorized_input:false,scientific_acceptance:"PENDING_OWNER_REVIEW",selected_map_ids:ids,qa_map_ids:[]}};
 expect(cp01DisplaySelection(listing)?.main.map(x=>x.map_id)).toEqual(ids);
 expect(cp01DisplaySelection({...listing,items:listing.items.slice(1)})).toBeNull();
 expect(cp01DisplaySelection({...listing,display_selection:{...listing.display_selection,authorized_input:true}})).toBeNull();
});
it("adopts precisely CP03 revised seven and two unchanged descriptive IDs",()=>{
 const main=[...["historical","protect","fixed-reference"].map(x=>`heat-istanbul-cp03-jja-${x}-cov1-rev6-augmented`),"heat-istanbul-cp03-lst-historical-cov1-rev6-descriptive",...["protect","recent"].map(x=>`heat-istanbul-cp03-lst-${x}-cov1-rev5-descriptive`)];
 const qa=["historical","protect","fixed-reference"].map(x=>`heat-istanbul-cp03-jja-${x}-cov1-rev6-strict-oli`);
 const listing={...candidate,checkpoint:"CP03" as const,status:"PENDING_OWNER_REVIEW" as const,authorized_input:false as const,active_science_unchanged:true as const,items:[...main,...qa].map(map_id=>({...candidate.items[0],map_id})),display_selection:{version:"2.0.0",state:"OWNER_VISUAL_ADOPTED",authorized_input:false,scientific_acceptance:"PENDING_OWNER_REVIEW",selected_map_ids:main,qa_map_ids:qa}};
 expect(cp03DisplaySelection(listing)?.main.map(x=>x.map_id)).toEqual(main);
 expect(cp03DisplaySelection(listing)?.qa.map(x=>x.map_id)).toEqual(qa);
 expect(cp03DisplaySelection({...listing,display_selection:{...listing.display_selection,version:"1.0.0"}})).toBeNull();
});

it("routes all CP01–05 atlas views without obsolete fallback, independent of load/auth state",()=>{
 expect(["CP00","CP01","CP02","CP03","CP04","CP05","CP06"].map(primaryHeatAtlas)).toEqual(["none","review","accepted","review","accepted","review","working"]);
 expect(validPrimaryReviewListing(candidate,"CP05")).toBe(true);
 expect(validPrimaryReviewListing(candidate,"CP01-RECOMPUTE")).toBe(false);
 expect(validPrimaryReviewListing({...candidate,checkpoint:"CP03"},"CP03")).toBe(false);
 expect(validPrimaryReviewListing(null,"CP01-RECOMPUTE")).toBe(false);
});
