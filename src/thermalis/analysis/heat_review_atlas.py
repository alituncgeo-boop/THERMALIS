"""Separate, read-only CP03/CP01 review gallery. No active accepted science selection is changed."""
from __future__ import annotations
import hashlib,json,re
from pathlib import Path
from fastapi import FastAPI,Request
from fastapi.responses import FileResponse,HTMLResponse,JSONResponse,RedirectResponse
from ..cloud import derived
DS={"CP03-D2":"THERMALIS_DERIVED/HEAT_CP03_D2_TARGETED_REVIEW/ISTANBUL","CP03":"THERMALIS_DERIVED/HEAT_CP03_FULL_SUMMER_CANDIDATE/ISTANBUL","CP01":"THERMALIS_DERIVED/HEAT_CP01_SOURCE_IMPROVEMENT/ISTANBUL","CP01-OLI":"THERMALIS_DERIVED/HEAT_CP01_OLI_INCREMENT_REVIEW/ISTANBUL","CP01-RECOMPUTE":"THERMALIS_DERIVED/HEAT_CP01_OBSERVED_JJA_RECOMPUTE/ISTANBUL"}
VER="5.0.0-rc1"
LOCALES={"tr":"tr-TR","en":"en"}
HEADERS={"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff","Cross-Origin-Resource-Policy":"same-origin"}

def sha(p):
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()

def register_review_atlas(app:FastAPI,analysis_root,verification_channel,error):
    base="/api/analysis/v1/heat/istanbul/review"
    def state(cp,request):
        if not verification_channel(request):raise error(403,"verification_required")
        if cp not in DS:raise error(404,"review_not_found")
        root=Path(analysis_root());dataset=DS[cp];version="6.0.0-rc1" if cp in ("CP01-RECOMPUTE","CP03-D2") else VER
        try:
            report=derived.describe(root.parent,dataset,version);folder,loc,commit=derived._mirror_state(root.parent,dataset,version)
        except derived.DerivedError:raise error(404,"review_not_published") from None
        if report.get("status")!="historical" or report.get("authorized_input") or report.get("acceptance",{}).get("state")!="technically_validated":raise error(409,"review_scope_mismatch")
        pref=loc["release_prefix"];objs={o["key"]:o for o in commit["objects"]};p=folder/"records/review_atlas.json"
        want=objs.get(pref+"records/review_atlas.json",{}).get("sha256")
        if not want or not p.is_file() or sha(p)!=want:raise error(502,"review_index_integrity")
        idx=json.loads(p.read_bytes())
        if idx.get("schema")!="thermalis.heat.review-atlas/1" or idx.get("dataset_id")!=dataset or idx.get("version")!=version or idx.get("checkpoint")!=("CP03" if cp=="CP03-D2" else cp) or idx.get("science_acceptance")!="PENDING_OWNER_REVIEW":raise error(502,"review_index_integrity")
        maps=idx.get("maps") or [];mapping={m.get("map_id"):m for m in maps}
        if not maps or len(maps)!=len(mapping) or (cp=="CP03" and len(maps)!=9) or (cp=="CP01-RECOMPUTE" and len(maps)!=14) or (cp=="CP03-D2" and len(maps)!=7):raise error(502,"review_map_count")
        if cp=="CP01-OLI":
            refs=idx.get("reused_maps") or []
            if len(maps)!=8 or len(refs)!=4 or {x.get("year") for x in refs}!={2023,2024,2025,2026}:raise error(502,"review_map_count")
            _,previous,_,_,oldmaps=state("CP01",request)
            if previous.get("release_id")!=idx.get("reused_from_release"):raise error(502,"review_reference_integrity")
            for ref in refs:
                mid=ref.get("map_id");m=oldmaps.get(mid)
                if mid in mapping or not m or ref.get("dataset_id")!=DS["CP01"] or ref.get("version")!=VER or ref.get("release_id")!=previous["release_id"] or ref.get("raster_sha256")!=m.get("raster_sha256") or ref.get("artifacts")!=m.get("artifacts"):raise error(502,"review_reference_integrity")
                mapping[mid]={**m,"scope":"oli_increment_exact_reused","_reused_from_cp":"CP01"}
            if len(mapping)!=12:raise error(502,"review_map_count")
        if cp=="CP03-D2":
            refs=idx.get("reused_maps") or []
            if len(refs)!=2 or {x.get("slug") for x in refs}!={"lst-protect-descriptive","lst-recent-descriptive"}:raise error(502,"review_map_count")
            _,previous,_,_,oldmaps=state("CP03",request)
            if previous.get("release_id")!=idx.get("reused_from_release"):raise error(502,"review_reference_integrity")
            for ref in refs:
                mid=ref.get("map_id");m=oldmaps.get(mid)
                if mid in mapping or not m or ref.get("dataset_id")!=DS["CP03"] or ref.get("version")!=VER or ref.get("release_id")!=previous["release_id"] or ref.get("raster_sha256")!=m.get("raster_sha256") or ref.get("artifacts")!=m.get("artifacts"):raise error(502,"review_reference_integrity")
                mapping[mid]={**m,"_reused_from_cp":"CP03"}
            if len(mapping)!=9:raise error(502,"review_map_count")
        return root,report,pref,objs,mapping
    def cp05_local(request):
        if not verification_channel(request):raise error(403,"verification_required")
        root=Path(analysis_root())/"_reports/20261231_CP05_EPOCH_CANDIDATE"
        p=root/"cp05_ui_candidate_manifest.json"
        if not p.is_file():raise error(404,"review_not_published")
        expected="30e71e8344fc5f77c0e445f53b7dfb7894caa855060d042e0c0cd5d8bc204af9"
        if sha(p)!=expected:raise error(502,"review_index_integrity")
        idx=json.loads(p.read_bytes())
        if idx.get("schema")!="thermalis.heat.local-review-atlas/1" or idx.get("checkpoint")!="CP05" or idx.get("science_acceptance")!="PENDING_OWNER_REVIEW":raise error(502,"review_index_integrity")
        maps=idx.get("maps") or [];mapping={m.get("map_id"):m for m in maps}
        if len(maps)!=77 or len(mapping)!=77:raise error(502,"review_map_count")
        for m in maps:
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,180}",m.get("map_id","")) or len(m.get("artifacts",[]))!=4:raise error(502,"review_index_integrity")
        return root,expected,mapping
    @app.get(base+"/{cp}")
    def listing(cp:str,request:Request):
        if cp=="CP05":
            _,manifest,maps=cp05_local(request)
            items=[{k:m.get(k) for k in ("map_id","slug","scope","title_tr","title_en","coverage_pct")} for m in maps.values()]
            return JSONResponse({"checkpoint":cp,"release_id":manifest,"status":"PENDING_OWNER_REVIEW","authorized_input":False,"active_science_unchanged":True,"local_review_only":True,"items":items},headers=HEADERS)
        root,report,pref,objs,maps=state("CP03-D2" if cp=="CP03" else cp,request)
        items=[{k:m[k] for k in ("map_id","slug","scope","title_tr","title_en","coverage_pct")} for m in maps.values()]
        payload={"checkpoint":cp,"release_id":report["release_id"],"status":"PENDING_OWNER_REVIEW","authorized_input":False,"active_science_unchanged":True,"items":items}
        if cp=="CP03":
            p=root/"_reports/CP03_REV5_REVIEW/CP03_VISUAL_PRESENTATION_SELECTION_v2.json"
            if not p.is_file() or sha(p)!="50714d1051281ea77f4edf4d9c9b6f3c61206d9c40e7c815e7654f010def6c4e":raise error(502,"review_display_selection_integrity")
            d=json.loads(p.read_bytes())
            if d.get("state")!="OWNER_VISUAL_ADOPTED" or d.get("release_id")!=report["release_id"] or d.get("review_index_sha256")!=objs[pref+"records/review_atlas.json"]["sha256"] or d.get("authorized_input") is not False or d.get("scientific_acceptance")!="PENDING_OWNER_REVIEW":raise error(502,"review_display_selection_integrity")
            selected=d.get("selected_map_ids",[]);qa=d.get("qa_map_ids",[])
            if len(selected)!=6 or len(qa)!=3 or set(selected)!= {k for k,m in maps.items() if m["scope"] in ("augmented","descriptive")} or set(qa)!= {k for k,m in maps.items() if m["scope"]=="strict_oli"}:raise error(502,"review_display_selection_integrity")
            payload["display_selection"]={k:d[k] for k in ("version","state","selected_map_ids","qa_map_ids","authorized_input","scientific_acceptance","limitations_tr","limitations_en","old_accepted_visuals_archived")}
        if cp=="CP01-RECOMPUTE":
            p=root/"_reports/CP03_REV5_REVIEW/CP01_VISUAL_PRESENTATION_SELECTION_v1.json"
            if not p.is_file() or sha(p)!="db733d0b9231801d4657b1e123052da17e34f142116247597f119aa7dfdc3a5f":raise error(502,"review_display_selection_integrity")
            d=json.loads(p.read_bytes())
            expected={f"heat-istanbul-cp01-lst-{y}-cov1-rev6-observed-jja" for y in range(2013,2027)}
            if d.get("state")!="OWNER_VISUAL_ADOPTED" or d.get("release_id")!=report["release_id"] or d.get("review_index_sha256")!=objs[pref+"records/review_atlas.json"]["sha256"] or d.get("authorized_input") is not False or d.get("scientific_acceptance")!="PENDING_OWNER_REVIEW" or len(d.get("selected_map_ids",[]))!=14 or set(d["selected_map_ids"])!=expected or set(maps)!=expected or d.get("qa_map_ids")!=[]:raise error(502,"review_display_selection_integrity")
            payload["display_selection"]={k:d[k] for k in ("version","state","selected_map_ids","qa_map_ids","authorized_input","scientific_acceptance","limitations_tr","limitations_en","old_accepted_visuals_archived")}
        return JSONResponse(payload,headers=HEADERS)
    @app.get(base+"/{cp}/{map_id}/{kind}")
    def artifact(cp:str,map_id:str,kind:str,request:Request,locale:str="tr"):
        if cp=="CP05":
            root,manifest,maps=cp05_local(request)
            if map_id not in maps or locale not in LOCALES or kind not in ("thumb","sheet"):raise error(404,"review_map_not_found")
            rows=[x for x in maps[map_id]["artifacts"] if x.get("locale")==locale and x.get("kind")==kind]
            if len(rows)!=1:raise error(502,"review_artifact_integrity")
            item=rows[0];path=root/item["relpath"];scope=(root/"sheets_v3/bundles").resolve()
            if not path.is_file() or not path.resolve().is_relative_to(scope) or path.suffix.lower()!=".png" or path.stat().st_size!=item["bytes"] or sha(path)!=item["sha256"]:raise error(502,"review_artifact_integrity")
            return FileResponse(path,media_type="image/png",headers=HEADERS)
        if cp=="CP03":cp="CP03-D2"
        root,report,pref,objs,maps=state(cp,request)
        if map_id not in maps or locale not in LOCALES or kind not in ("thumb","sheet"):raise error(404,"review_map_not_found")
        m=maps[map_id]
        if m.get("_reused_from_cp") in ("CP01","CP03"):
            cp=m["_reused_from_cp"];root,report,pref,objs,oldmaps=state(cp,request);m=oldmaps[map_id]
        slug=m.get("slug","")
        if not re.fullmatch(r"[a-z0-9-]{1,100}",slug.replace("_","-")):raise error(502,"review_index_integrity")
        name=f"{LOCALES[locale]}_{'screen_preview' if kind=='thumb' else 'publication_300_png'}.png";rel=f"archive_figures/{('CP03' if cp=='CP03-D2' else cp).lower()}/{slug}/{name}"
        item=next((x for x in m.get("artifacts",[]) if x.get("relpath")==rel),None);want=objs.get(pref+"payload/"+rel,{}).get("sha256")
        local=root/"_reports/CP03_REV5_REVIEW"/cp;path=local/rel
        if not item or not want or item.get("sha256")!=want or not path.is_file() or not path.resolve().is_relative_to(local.resolve()) or sha(path)!=want:raise error(502,"review_artifact_integrity")
        return FileResponse(path,media_type="image/png",headers=HEADERS)
    @app.get("/candidate-review",include_in_schema=False)
    def page():
        return RedirectResponse("/lab/heat")
