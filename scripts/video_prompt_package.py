#!/usr/bin/env python3
"""Progressive builder and validator for creative video.prompt (v2.0) packages."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import sys
from pathlib import Path
from typing import Any

from copy import deepcopy
if __package__:
    from .core import revision_control as rc
    from .core.agent_acceptance import acceptance_binding, accept_artifact, add_patch_arguments, patch_revision, prepare_self_check_template
    from .core.artifacts import (
        _read_confirmed_package_source,
        load_manifest,
        project_path,
        require_writable_package_path,
        upsert_package_candidate,
        validate_candidate_submission,
        video_prompt_dependencies,
    )
    from .core.asset_refs import resolve_final_images
    from .core.boundary_rules import diagnose_scene_state_plan
    from .core.generation_boundaries import _CREATOR_BOWL_BRUSH_OFFER
    from .core.io import project_lock, write_json
    from .core.production_handoff import _asset_readiness, load_kickoff
    from .core.product_reference_pack import resolve_product_pack
    from .core.project_state import load_project_state
    from .core.prompt_body import (dialogue_body_issues, narrative_speaker_names, source_review_segments,
                                  submitted_body_issues, submitted_prompt_body)
    from .core.quality_rules import is_faceless_scene_supplement, scan_cross_segment_seam_issues, seam_state_reference_issue
    from .core.quality_evidence import (
        director_shot_audio,
        is_featureless_layout_material,
        scan_segment_craft_warnings,
        scan_segment_pacing_issues,
        source_shot_ids,
        validate_required_visuals,
        validate_shot_durations,
    )
    from .core.segment_planner import (asset_kind, classify_boundary, ellipsis_source, event_complete_source,
                                       narrative_asset_categories, plan_segments, product_refs, same_space_seam,
                                       shot_seconds as _shot_seconds, shot_visual_states, validate_segment_hard_cuts)
    from .core.stage_guidance import build_stage_guidance
    from .core.visual_handoff import require_handoff_visual_inputs
else:
    from core import revision_control as rc
    from core.agent_acceptance import acceptance_binding, accept_artifact, add_patch_arguments, patch_revision, prepare_self_check_template
    from core.artifacts import (
        _read_confirmed_package_source,
        load_manifest,
        project_path,
        require_writable_package_path,
        upsert_package_candidate,
        validate_candidate_submission,
        video_prompt_dependencies,
    )
    from core.asset_refs import resolve_final_images
    from core.boundary_rules import diagnose_scene_state_plan
    from core.generation_boundaries import _CREATOR_BOWL_BRUSH_OFFER
    from core.io import project_lock, write_json
    from core.production_handoff import _asset_readiness, load_kickoff
    from core.product_reference_pack import resolve_product_pack
    from core.project_state import load_project_state
    from core.prompt_body import (dialogue_body_issues, narrative_speaker_names, source_review_segments,
                                 submitted_body_issues, submitted_prompt_body)
    from core.quality_rules import is_faceless_scene_supplement, scan_cross_segment_seam_issues, seam_state_reference_issue
    from core.quality_evidence import (
        director_shot_audio,
        is_featureless_layout_material,
        scan_segment_craft_warnings,
        scan_segment_pacing_issues,
        source_shot_ids,
        validate_required_visuals,
        validate_shot_durations,
    )
    from core.segment_planner import (asset_kind, classify_boundary, ellipsis_source, event_complete_source,
                                      narrative_asset_categories, plan_segments, product_refs, same_space_seam,
                                      shot_seconds as _shot_seconds, shot_visual_states, validate_segment_hard_cuts)
    from core.stage_guidance import build_stage_guidance
    from core.visual_handoff import require_handoff_visual_inputs

REPO = Path(__file__).resolve().parent.parent


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, data: dict[str, Any]) -> None:
    write_json(path, data)


def _current_entry(manifest: dict[str, Any], logical_id: str) -> dict[str, Any] | None:
    hits = [e for e in manifest.get("artifacts", []) if e.get("logical_id") == logical_id and e.get("status") == "current"]
    return hits[0] if len(hits) == 1 else None


def _shot_index(storyboard):
    scenes = {shot["shot_id"]: scene for scene in storyboard.get("scenes", []) for shot in scene.get("shots", [])}
    shots = [shot for scene in storyboard.get("scenes", []) for shot in scene.get("shots", [])]
    return {"shots_ordered": shots, "shot_by_id": {shot["shot_id"]: shot for shot in shots}, "shot_scene": scenes}


def _context(project: Path) -> dict[str, Any]:
    manifest = load_manifest(project)
    kickoff = load_kickoff(project)
    dir_entry = _current_entry(manifest, "storyboard.package")
    nar_entry = _current_entry(manifest, "narrative.package")
    if not dir_entry or not nar_entry:
        raise SystemExit("缺少已正式采用的编导稿或导演包")
    storyboard = _load_json(project / dir_entry["path_or_url"])
    narrative = _load_json(project / nar_entry["path_or_url"])
    _, ready_assets, _ = _asset_readiness(project, narrative)
    supplements: dict[str, dict[str, Any]] = {}
    for entry in manifest.get("artifacts", []):
        if entry.get("type") == "visual-supplement-image" and entry.get("status") == "current":
            aid = str(entry.get("artifact_id") or entry.get("id"))
            lid = str(entry.get("logical_id") or entry.get("id") or aid)
            supplements[aid] = entry
            supplements[lid] = entry
    kickoff = kickoff or {}
    product_pack = resolve_product_pack(kickoff["product"]) if isinstance(kickoff.get("product"), dict) else None
    real_product_asset_id = next(
        (str(a["asset_id"]) for a in narrative.get("asset_requirements", []) if isinstance(a, dict) and a.get("category") == "REAL_PRODUCT"),
        "AST-PR-01",
    )
    return {
        "project": project,
        "manifest": manifest,
        "kickoff": kickoff,
        "dir_entry": dir_entry,
        "storyboard": storyboard,
        "narrative": narrative,
        "ready_assets": ready_assets,
        "supplements": supplements,
        "product_pack": product_pack,
        "real_product_asset_id": real_product_asset_id,
        **_shot_index(storyboard),
    }


def _resolve_materials(ctx: dict[str, Any], specs: list[dict[str, Any]], source_shots: list[str], *, copy_actions=True) -> tuple[list[dict[str, Any]], set[str]]:
    project: Path = ctx["project"]
    ready_assets = ctx["ready_assets"]
    supplements = ctx["supplements"]
    product_pack = ctx["product_pack"]
    img_idx = 0
    vid_idx = 0
    materials: list[dict[str, Any]] = []
    ext_roots: set[str] = set()
    role_defaults = {
        "action": "action", "technique": "action",
        "packaging": "appearance", "material": "appearance", "state": "state_reference",
    }
    for item in specs:
        ref_key = str(item.get("ref") or "").strip()
        shot_ids = list(item.get("source_shot_ids") or source_shots)
        if ref_key.startswith("PROD:"):
            prod_id = ref_key.split(":", 1)[1]
            if not product_pack:
                raise SystemExit(f"项目未绑定产品资料包，无法解析 {ref_key}")
            hit = next((f for f in product_pack.get("references", []) if f.get("id") == prod_id), None)
            if not hit:
                raise SystemExit(f"产品资料包中未找到 {prod_id}")
            abs_p = Path(hit["path"]).resolve()
            kind = "video" if abs_p.suffix.lower() in {".mp4", ".mov", ".webm", ".m4v"} else "image"
            if kind == "video":
                vid_idx += 1
                ref_tag = f"@视频{vid_idx}"
            else:
                img_idx += 1
                ref_tag = f"@图片{img_idx}"
            role = str(item.get("role") or role_defaults.get(str(hit.get("role")), "appearance"))
            ext_roots.add(str(Path(product_pack["manifest_path"]).resolve().parent))
            mat_path = str(abs_p)
            if hit.get("role") in {"action", "technique"} and hit.get("action_key"):
                staged_rel = Path("04_资产/产品参考") / f"{prod_id}_{abs_p.name}"
                staged_abs = project / staged_rel
                if staged_abs.is_file() and _sha256(staged_abs) == str(hit["sha256"]):
                    mat_path = staged_rel.as_posix()
                elif copy_actions:
                    staged_abs.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(abs_p, staged_abs)
                    mat_path = staged_rel.as_posix()
            mat_entry: dict[str, Any] = {
                "reference": ref_tag, "kind": kind, "role": role, "roles": [role],
                "asset_id": str(item.get("asset_id") or ctx["real_product_asset_id"]),
                "entity_ids": list(item.get("entity_ids") or [str(item.get("asset_id") or ctx["real_product_asset_id"])]),
                "product_reference_id": prod_id, "path": mat_path,
                "sha256": str(hit["sha256"]),
                "source_shot_ids": shot_ids,
            }
            if kind == "image" and (hit.get("requires_face_certification")
                                    or item.get("requires_face_certification")
                                    or ("上脸膜态" in abs_p.parts and hit.get("role") == "state")):
                mat_entry["requires_face_certification"] = True
            if hit.get("role") in {"action", "technique"} and hit.get("action_key"):
                mat_entry["action_references"] = [
                    {"shot_id": s, "action_key": str(hit["action_key"])} for s in shot_ids
                ]
            materials.append(mat_entry)
        elif ref_key in supplements:
            sup = supplements[ref_key]
            img_idx += 1
            rel_p = str(sup.get("path_or_url") or sup.get("path"))
            sup_shots = (
                sup.get("quality_evidence", {}).get("source_shot_ids")
                or sup.get("visual_supplement", {}).get("source_shot_ids")
                or sup.get("source_shot_ids")
                or []
            )
            explicit_item_shots = [str(s) for s in (item.get("source_shot_ids") or [])]
            if explicit_item_shots:
                missing_shots = sorted(set(explicit_item_shots) - set(sup_shots)) if sup_shots else []
                if missing_shots:
                    raise SystemExit(
                        f"补图 {ref_key} 的 quality_evidence 仅覆盖 {sup_shots}，未覆盖显式请求的镜号 {missing_shots}；"
                        "请缩窄该素材的 source_shot_ids 或在分镜阶段重绑扩充补图适用镜号"
                    )
                allowed = explicit_item_shots
            else:
                matched_shots = [s for s in shot_ids if s in set(sup_shots)] if sup_shots else list(shot_ids)
                if not matched_shots:
                    raise SystemExit(
                        f"补图 {ref_key} 的 quality_evidence 适用镜号为 {sup_shots}，与本段镜号 {shot_ids} 无交集；"
                        "请移除无关补图引用或在分镜阶段重绑扩充补图适用镜号"
                    )
                allowed = matched_shots
            allowed_set = set(allowed)
            raw_uses = (sup.get("quality_evidence") or {}).get("uses")
            if isinstance(raw_uses, list) and raw_uses and not any(
                isinstance(u, dict) and allowed_set <= set(u.get("source_shot_ids") or [])
                for u in raw_uses
            ):
                raise SystemExit(
                    f"补图 {ref_key} 的 quality_evidence.uses 未存在单一用途同时覆盖 {allowed}；"
                    "请按实际用途指定 source_shot_ids 或在分镜阶段重绑扩充补图 uses 镜号范围"
                )
            matching_uses = [
                u for u in (raw_uses or [])
                if isinstance(u, dict) and set(u.get("source_shot_ids") or []) & allowed_set
            ]
            explicit_roles = item.get("roles")
            if isinstance(explicit_roles, list) and explicit_roles:
                roles = [str(r) for r in explicit_roles if str(r).strip()]
                role = str(item.get("role") or roles[0])
            elif item.get("role"):
                role = str(item["role"])
                roles = [role]
            else:
                use_roles = [str(r) for u in matching_uses for r in (u.get("roles") or []) if str(r).strip()]
                roles = list(dict.fromkeys(use_roles)) or ["state_reference"]
                role = roles[0]
            entity_ids = list(item.get("entity_ids") or sorted({
                str(e) for u in matching_uses for e in (u.get("entity_ids") or []) if str(e).strip()
            }))
            if not entity_ids and sup.get("asset_id"):
                entity_ids = [str(sup["asset_id"])]
            state_ids = [str(u["state_id"]) for u in matching_uses if u.get("state_id")]
            state_id = item.get("state_id") or (state_ids[0] if len(set(state_ids)) == 1 else None)
            artifact_id_val = str(sup.get("artifact_id") or sup.get("id"))
            default_sup_face = not is_faceless_scene_supplement({
                "entity_ids": entity_ids,
                "role": role,
                "roles": roles,
                "artifact_id": artifact_id_val,
                "path": rel_p,
            })
            sup_entry: dict[str, Any] = {
                "reference": f"@图片{img_idx}", "kind": "image", "role": role, "roles": roles,
                "artifact_id": artifact_id_val,
                "revision": str(sup["revision"]),
                "path": rel_p, "sha256": str(sup.get("checksum") or _sha256(project / rel_p)),
                "source_shot_ids": allowed,
                "requires_face_certification": bool(item.get("requires_face_certification", default_sup_face)),
            }
            if is_featureless_layout_material(sup_entry):
                sup_entry["requires_face_certification"] = False
            if entity_ids:
                sup_entry["entity_ids"] = entity_ids
            if state_id:
                sup_entry["state_id"] = str(state_id)
            materials.append(sup_entry)
        else:
            role = str(item.get("role") or "character")
            ast_key = ref_key.split("@", 1)[0]
            candidates = list(ready_assets.get(ast_key) or [])
            board_cands = [c for c in candidates if any(tok in c.lower() for tok in ("1x4", "1×4", "三视图", "四宫格"))]
            effective_cands = board_cands or candidates
            if "@" not in ref_key and len(effective_cands) > 1:
                raise SystemExit(f"资产 {ast_key} 存在多套已确认造型 {effective_cands}，请显式指定 AST@输出")
            preferred = effective_cands[0] if effective_cands else ""
            binding = ref_key if "@" in ref_key else preferred
            if not binding:
                raise SystemExit(f"资产 {ref_key} 未找到已确认正式图绑定")
            cache = ctx.get("resolved_patch_assets")
            if cache is not None:
                if binding not in cache:
                    cache.update(resolve_final_images(project, [binding]))
                resolved = cache[binding]
            else:
                resolved = resolve_final_images(project, [binding])[binding]
            img_idx += 1
            ast_part, out_part = binding.split("@", 1)
            default_face = bool(
                resolved.get("requires_face_certification")
                if "requires_face_certification" in resolved
                else (ast_part.startswith("AST-CH-") and "无头" not in Path(str(resolved["path"])).name)
            )
            base_entry: dict[str, Any] = {
                "reference": f"@图片{img_idx}", "kind": "image", "role": role, "roles": [role],
                "asset_id": ast_part, "output_id": out_part,
                "entity_ids": list(item.get("entity_ids") or [ast_part]),
                "path": str(resolved["path"]), "sha256": str(resolved["sha256"]),
                "source_shot_ids": shot_ids,
            }
            is_layout = is_featureless_layout_material(resolved if default_face else base_entry)
            base_entry["requires_face_certification"] = not is_layout and (
                default_face or item.get("requires_face_certification") is True
            )
            if item.get("state_id"):
                base_entry["state_id"] = str(item["state_id"])
            materials.append(base_entry)
        if "physical_scope" in item:
            materials[-1]["physical_scope"] = deepcopy(item["physical_scope"])
    return materials, ext_roots


def _refresh_scope_and_continuity(ctx: dict[str, Any], pkg: dict[str, Any], *, selected_shots=None) -> None:
    segs = pkg.get("generation_segments", [])
    shot_by_id = ctx["shot_by_id"]
    shot_scene = ctx["shot_scene"]
    all_shot_ids = [s["shot_id"] for s in ctx["shots_ordered"]]
    shot_order = {shot: index for index, shot in enumerate(all_shot_ids)}
    successors = dict(zip(all_shot_ids, all_shot_ids[1:]))
    existing_scope = pkg.get("scope") or {}
    if selected_shots is None and existing_scope.get("type") == "selected_ranges":
        retained = [shot for span in existing_scope.get("independent_ranges", []) for shot in span.get("shot_ids", [])]
        if retained == [shot for row in segs for shot in source_shot_ids(row)]:
            selected_shots = retained
    if selected_shots is not None:
        written = [shot for row in segs for shot in source_shot_ids(row)]
        if (not selected_shots or len(set(selected_shots)) != len(selected_shots)
                or any(shot not in shot_order for shot in selected_shots)
                or written != sorted(selected_shots, key=shot_order.__getitem__)):
            raise ValueError("--selected-shots 须准确列出已写的全部镜号，每个镜号只能使用一次")
    ranges = []
    covered: list[str] = []
    edit_cursor = 0.0
    source_cursor = 0
    authored_seconds = 0.0
    for idx, seg in enumerate(segs):
        s_ids = source_shot_ids(seg)
        if selected_shots is not None:
            first, last = shot_order[s_ids[0]], shot_order[s_ids[-1]]
            if s_ids != all_shot_ids[first:last + 1]:
                raise ValueError(f"{seg['segment_id']} 的生成段内存在未覆盖的导演镜号")
            if idx == 0 or first > source_cursor:
                gap_seconds = [_shot_seconds(shot_by_id[sid]) for sid in all_shot_ids[source_cursor:first]]
                if any(not math.isfinite(value) or value <= 0 for value in gap_seconds):
                    raise ValueError("未制作范围缺准确导演镜头时长，不能计算剪辑空档")
                edit_cursor = round(edit_cursor + sum(gap_seconds), 9)
                ranges.append({"segment_ids": [], "shot_ids": [], "edit_range_seconds": [edit_cursor, edit_cursor]})
            source_cursor = last + 1
        covered.extend(s_ids)
        dur = float(seg.get("target_edit_duration_seconds") or seg.get("duration_seconds") or 0)
        seg["edit_in_seconds"] = edit_cursor
        edit_cursor = round(edit_cursor + dur, 9)
        seg["edit_out_seconds"] = edit_cursor
        authored_seconds += dur
        if selected_shots is not None:
            ranges[-1]["segment_ids"].append(seg["segment_id"])
            ranges[-1]["shot_ids"].extend(s_ids)
            ranges[-1]["edit_range_seconds"][1] = edit_cursor
        if idx > 0 and s_ids:
            prev = segs[idx - 1]
            prev_shots = source_shot_ids(prev)
            if prev_shots and successors.get(prev_shots[-1]) == s_ids[0]:
                prev_tail = prev_shots[-1]
                curr_head = s_ids[0]
                prev_sc = shot_scene[prev_tail]["scene_id"]
                curr_sc = shot_scene[curr_head]["scene_id"]
                cut_exit = str(shot_by_id[prev_tail].get("cut", {}).get("exit") or "").strip()
                if cut_exit:
                    prev_field, prev_exit = "cut.exit", cut_exit[:36]
                else:
                    prev_field, prev_exit = "action", str(shot_by_id[prev_tail].get("action") or "")[:36]
                curr_act = str(shot_by_id[curr_head].get("action") or "")[:36]
                left, right = shot_by_id[prev_tail], shot_by_id[curr_head]
                boundary = classify_boundary(left, right)
                continues = boundary.reason == "action_continues"
                if continues and left.get("cut", {}).get("handoff"):
                    prev_field, prev_exit = "cut.handoff", left["cut"]["handoff"]
                if prev_sc != curr_sc and not isinstance(seg.get("cross_scene_continuity"), dict):
                    seg["cross_scene_continuity"] = {
                        "from_segment_id": prev["segment_id"],
                        "decision": "action_continues" if continues else "new_action_or_time_jump",
                        "basis": (left.get("cut", {}).get("handoff") or prev_exit),
                        "previous_source": {"shot_id": prev_tail, "field": prev_field, "quote": prev_exit},
                        "current_source": {"shot_id": curr_head, "field": "action", "quote": curr_act},
                    }
                elif prev_sc == curr_sc and not isinstance(seg.get("same_scene_split"), dict):
                    evidence = event_complete_source(left) if boundary.reason == "event_complete" else ellipsis_source(left, right)
                    if evidence:
                        source, field, quote = evidence
                        seg["same_scene_split"] = {"from_segment_id": prev["segment_id"], "reason": boundary.reason,
                                                   "evidence": quote, "source_boundary": {
                                                       "shot_id": source["shot_id"], "field": field, "quote": quote}}
    covered_set = set(covered)
    unwritten = [sid for sid in all_shot_ids if sid not in covered_set]
    pkg["scope"] = {
        "type": ("selected_ranges" if selected_shots is not None else
                 "full_local_authored" if covered == all_shot_ids else "partial_in_progress"),
        "authored_segment_count": len(segs),
        "authored_shot_count": len(covered),
        "scope_seconds": round(authored_seconds, 9),
        "unwritten_shot_ids": [] if selected_shots is not None else unwritten,
    }
    if selected_shots is not None:
        pkg["scope"].update(independent_ranges=ranges, omitted_shot_ids=unwritten)


def _sync_reconciliation(project: Path, manifest: dict[str, Any], pkg: dict[str, Any], reason: str | None = None) -> None:
    active = rc.show_change(project).get("active_change") or {}
    target_aid = next((t.get("artifact_id") for t in (active.get("targets") or []) if t.get("logical_id") == "video.prompt"), None)
    if target_aid:
        prior = next((e for e in manifest.get("artifacts", []) if e.get("artifact_id") == target_aid), None)
    else:
        priors = [e for e in manifest.get("artifacts", []) if e.get("logical_id") == "video.prompt" and e.get("status") in {"current", "stale"}]
        prior = priors[0] if len(priors) == 1 else None
    if not prior or not prior.get("path_or_url") or not prior.get("checksum"):
        pkg.pop("segment_reconciliation", None)
        return
    old_path = project / str(prior["path_or_url"])
    if not old_path.is_file():
        return
    old_rows = list((_load_json(old_path).get("generation_segments")) or [])
    new_rows = list(pkg.get("generation_segments") or [])
    if not old_rows or not new_rows:
        return
    why = str(reason or active.get("reason") or f"{pkg.get('revision', 'R02')} 按上游修订同步更新生成段")
    old_ids = [r["segment_id"] for r in old_rows]
    new_ids = [r["segment_id"] for r in new_rows]
    old_by_id = {r["segment_id"]: r for r in old_rows}
    new_by_id = {r["segment_id"]: r for r in new_rows}
    common = sorted(set(old_by_id) & set(new_by_id))
    changes: list[dict[str, Any]] = []
    for sid in sorted(set(old_ids) - set(new_ids)):
        changes.append({"action": "remove", "segment_id": sid, "reason": why})
    for sid in sorted(set(new_ids) - set(old_ids)):
        changes.append({"action": "add", "segment_id": sid, "reason": why})
    if [i for i in old_ids if i in common] != [i for i in new_ids if i in common]:
        changes.append({"action": "reorder", "before": old_ids, "after": new_ids, "reason": why})
    for sid in common:
        for field in ("source_shot_ids", "source_dialogue_ids", "source_paragraph_ids"):
            b = (source_shot_ids(old_by_id[sid]) or None) if field == "source_shot_ids" else old_by_id[sid].get(field)
            a = (source_shot_ids(new_by_id[sid]) or None) if field == "source_shot_ids" else new_by_id[sid].get(field)
            if b != a:
                changes.append({"action": "coverage", "segment_id": sid, "field": field, "before": b, "after": a, "reason": why})
        old_p, new_p = submitted_prompt_body(old_by_id[sid]), submitted_prompt_body(new_by_id[sid])
        if " ".join(old_p.split()) != " ".join(new_p.split()):
            changes.append({
                "action": "revise", "segment_id": sid,
                "before_sha256": hashlib.sha256(old_p.encode("utf-8")).hexdigest(),
                "after_sha256": hashlib.sha256(new_p.encode("utf-8")).hexdigest(),
                "reason": why,
            })
    if changes:
        pkg["segment_reconciliation"] = {
            "baseline": {"artifact_id": prior["artifact_id"], "sha256": prior["checksum"]},
            "changes": changes,
        }
    else:
        pkg.pop("segment_reconciliation", None)


def _segment_plan(ctx, **limits):
    return plan_segments(ctx["storyboard"], supplements=ctx["supplements"].values(),
                         asset_categories=narrative_asset_categories(ctx.get("narrative", {})),
                         product_catalog=(ctx["product_pack"] or {}).get("references", []), **limits)


def cmd_outline(args: argparse.Namespace) -> int:
    ctx = _context(Path(args.project).resolve())
    scenes_out = []
    for sc in ctx["storyboard"].get("scenes", []):
        shots = sc.get("shots", [])
        dur = round(sum(_shot_seconds(s, 0.0) for s in shots), 2)
        req = [rv.get("prompt_clause") for s in shots for rv in (s.get("required_visuals") or []) if isinstance(rv, dict)]
        scenes_out.append({
            "scene_id": sc["scene_id"],
            "location": sc.get("location", ""),
            "shot_ids": [s["shot_id"] for s in shots],
            "shot_count": len(shots),
            "total_seconds": dur,
            "required_visual_clauses": req,
        })
    plan = _segment_plan(ctx)
    print(json.dumps({
        "must_read": build_stage_guidance(ctx["project"], "voiceover-to-video-script"),
        "storyboard_revision": ctx["dir_entry"]["revision"],
        "total_shots": len(ctx["shots_ordered"]),
        "ready_assets": sorted(ctx["ready_assets"].keys()),
        "adopted_supplements": sorted({str(v.get("artifact_id") or v.get("id")): str(v.get("path_or_url") or v.get("path")) for v in ctx["supplements"].values()}.items()),
        "product_files": [{"id": f["id"], "role": f.get("role"), "action_key": f.get("action_key"), "path": f["path"]} for f in (ctx["product_pack"] or {}).get("references", [])],
        "scenes": scenes_out,
        "recommended_segments": plan["segments"],
        "diagnostics": plan["diagnostics"],
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_plan_acts(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    ctx = _context(project)
    target = float(args.target_duration)
    maximum = getattr(args, "max_duration", None)
    if maximum is None:
        maximum = target if target < 18 else 30.0
    plan = _segment_plan(ctx, target_duration=target, max_duration=maximum)
    if plan["diagnostics"]:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 1
    supp_by_shot: dict[str, list[str]] = {}
    seen_supps = set()
    for v in ctx["supplements"].values():
        aid = str(v.get("artifact_id") or v.get("id"))
        if aid in seen_supps:
            continue
        seen_supps.add(aid)
        for sid in ((v.get("quality_evidence") or {}).get("source_shot_ids")
                    or (v.get("visual_supplement") or {}).get("source_shot_ids") or v.get("source_shot_ids") or []):
            supp_by_shot.setdefault(sid, []).append(aid)

    planned_segs: list[dict[str, Any]] = []
    for idx, segment in enumerate(plan["segments"], 1):
        ids = segment["source_shots"]
        shots = [ctx["shot_by_id"][sid] for sid in ids]
        scene_ids = list(dict.fromkeys(ctx["shot_scene"][sid]["scene_id"] for sid in ids))
        planned_segs.append({
            **segment, **_planned_materials(shots, supp_by_shot, ctx["product_pack"]),
            "segment_id": f"SEG-{idx:02d}", "scene_id": scene_ids[0], "scene_ids": scene_ids,
        })

    for i, pseg in enumerate(planned_segs):
        pseg["seam_in"] = planned_segs[i - 1]["seam_out"] if i > 0 else "全片开场起幅"

    step = max(1, int(args.max_segments_per_act))
    acts = []
    for a_idx, start in enumerate(range(0, len(planned_segs), step), 1):
        chunk = planned_segs[start:start + step]
        acts.append({
            "act_id": f"ACT-{a_idx:02d}",
            "segment_range": f"{chunk[0]['segment_id']}..{chunk[-1]['segment_id']}",
            "segments": chunk,
        })
    plan_doc = {
        "schema_version": "1.0",
        "storyboard_id": ctx["dir_entry"]["artifact_id"],
        "total_segments": len(planned_segs),
        "acts": acts,
    }
    out_rel = args.output or "06_视频/分幕接口卡.json"
    with project_lock(project):
        _save_json(project / out_rel, plan_doc)
    print(json.dumps({
        "saved_plan": out_rel,
        "total_segments": len(planned_segs),
        "acts": [{"act_id": a["act_id"], "segment_range": a["segment_range"], "count": len(a["segments"])} for a in acts],
    }, ensure_ascii=False, indent=2))
    return 0


def _planned_materials(shots, supp_by_shot, product_pack):
    s_ids = [s["shot_id"] for s in shots]
    asts = sorted({a for s in shots for a in (s.get("source_asset_requirement_ids") or [])})
    supps = sorted({sp for sid in s_ids for sp in supp_by_shot.get(sid, [])})
    catalog = (product_pack or {}).get("references", [])
    prods = {ref for shot in shots for ref in product_refs(shot, catalog) if ref.startswith("PROD:")}
    req_clauses = []
    for s in shots:
        for rv in s.get("required_visuals") or []:
            if isinstance(rv, dict):
                if rv.get("prompt_clause"):
                    req_clauses.append(str(rv["prompt_clause"]))
    tail = shots[-1]
    exit_txt = str((tail.get("cut") or {}).get("exit") or tail.get("action") or "")[:60]
    return {
        "suggested_materials": asts + supps + sorted(prods),
        "required_visual_clauses": req_clauses,
        "seam_out": f"{tail['shot_id']} 尾态：{exit_txt}",
    }


def _narrative_asset_meta(narrative: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    meta: dict[str, dict[str, Any]] = {}
    for req in (narrative or {}).get("asset_requirements") or []:
        if not isinstance(req, dict) or not req.get("asset_id"):
            continue
        aid = str(req["asset_id"])
        ws_by_out = {
            str(w["output_id"]): {"name": str(w.get("name") or ""), "evidence": str(w.get("evidence") or "")}
            for w in (req.get("wardrobe_states") or [])
            if isinstance(w, dict) and w.get("output_id")
        }
        meta[aid] = {
            "name": str(req.get("name") or ""),
            "category": str(req.get("category") or ""),
            "identity_constraints": list(req.get("identity_constraints") or []),
            "wardrobe_states": ws_by_out,
        }
    return meta


def _build_asset_profiles(ctx: dict[str, Any], shot_ids: list[str]) -> list[dict[str, Any]]:
    """Carry upstream asset layout, usage, and visual caveats into segment-source."""
    shots = [ctx["shot_by_id"][sid] for sid in shot_ids if sid in ctx["shot_by_id"]]
    wanted_asts = sorted({a for sh in shots for a in (sh.get("source_asset_requirement_ids") or [])})
    profiles: list[dict[str, Any]] = []
    ready = ctx.get("ready_assets") or {}
    req_meta_map = _narrative_asset_meta(ctx.get("narrative"))
    board_tokens = ("1x4", "1×4", "三视图", "四宫格")
    effective_by_ast: dict[str, list[str]] = {}
    all_bindings: list[str] = []
    for ast_id in wanted_asts:
        cands = list(ready.get(ast_id) or [])
        if not cands:
            continue
        board_cands = [c for c in cands if any(tok in c.lower() for tok in board_tokens)]
        eff = board_cands or cands
        effective_by_ast[ast_id] = eff
        for b in eff:
            if b not in all_bindings:
                all_bindings.append(b)
    resolved = resolve_final_images(ctx["project"], all_bindings) if all_bindings else {}
    for ast_id, eff_cands in effective_by_ast.items():
        req_meta = req_meta_map.get(ast_id) or {}
        ws_map = req_meta.get("wardrobe_states") or {}
        char_name = str(req_meta.get("name") or "")
        is_char = req_meta.get("category") == "CHARACTER" or ast_id.startswith("AST-CH-")
        if len(eff_cands) == 1:
            chosen = eff_cands[0]
            info = resolved.get(chosen) or {}
            rel_path = str(info.get("path") or "")
            out_id = chosen.split("@", 1)[1] if "@" in chosen else ""
            is_board = any(tok in f"{chosen} {rel_path}".lower() for tok in board_tokens)
            prof: dict[str, Any] = {
                "ref": ast_id,
                "binding": chosen,
                "layout": "1x4_board" if is_board else "single",
            }
            if is_char and char_name:
                prof["character_name"] = char_name
            if info.get("observation"):
                prof["observation"] = str(info["observation"])
            ws = ws_map.get(out_id)
            if ws:
                prof["wardrobe_name"] = ws["name"]
                prof["wardrobe_evidence"] = ws.get("evidence", "")
            notes: list[str] = []
            if is_board:
                notes.append("多格拼板：左侧定面部五官，右侧多格定对应服装与状态，提示词须说明勿把拼板白底/分割线带入画面")
            if ws and ws.get("name"):
                notes.append(f"[素材分工] 基准行请直接带出该造型名「{ws['name']}」")
            if notes:
                prof["usage_note"] = "；".join(notes)
            profiles.append(prof)
        else:
            is_board = any(
                any(tok in f"{c} {(resolved.get(c) or {}).get('path', '')}".lower() for tok in board_tokens)
                for c in eff_cands
            )
            prof = {
                "ref": ast_id,
                "selection_required": True,
                "layout": "1x4_board" if is_board else "single",
            }
            if char_name:
                prof["character_name"] = char_name
            wc_rows: list[dict[str, Any]] = []
            for c in eff_cands:
                out_id = c.split("@", 1)[1] if "@" in c else ""
                ws = ws_map.get(out_id) or {}
                c_info = resolved.get(c) or {}
                row: dict[str, Any] = {
                    "binding": c,
                    "output_id": out_id,
                    "name": ws.get("name", ""),
                    "evidence": ws.get("evidence", ""),
                }
                if c_info.get("observation"):
                    row["observation"] = str(c_info["observation"])
                wc_rows.append(row)
            prof["wardrobe_candidates"] = wc_rows
            prof["usage_note"] = (
                "多套造型候选：须按镜头剧情阶段显式传 AST@输出（跨换装点优先拆段；"
                "同段换装须同挂前后两套并在 [素材分工] 按前后镜号范围指派，且核对资产板图面实际呈现状态而非仅凭标题字面）"
            )
            profiles.append(prof)
    shot_set = set(shot_ids)
    seen_supps: set[str] = set()
    for entry in (ctx.get("supplements") or {}).values():
        aid = str(entry.get("artifact_id") or entry.get("id") or "")
        if not aid or aid in seen_supps:
            continue
        qe = entry.get("quality_evidence") or {}
        if not (shot_set & set(qe.get("source_shot_ids") or [])):
            continue
        seen_supps.add(aid)
        prof = {
            "ref": aid,
            "layout": "supplement",
            "source_shot_ids": qe.get("source_shot_ids") or [],
            "uses": qe.get("uses") or [],
        }
        if qe.get("observation"):
            prof["observation"] = qe["observation"]
        profiles.append(prof)
    return profiles


def _build_same_scene_earlier_props(ctx: dict[str, Any], shot_ids: list[str]) -> list[dict[str, Any]]:
    if not shot_ids:
        return []
    all_shots = ctx.get("shots_ordered") or []
    first_idx = next((i for i, s in enumerate(all_shots) if s.get("shot_id") == shot_ids[0]), None)
    if not first_idx:
        return []
    states: dict[str, dict[str, str]] = {}
    for scene in (ctx.get("storyboard") or {}).get("scenes", []):
        for state in scene.get("scene_states", []):
            for sid in state.get("source_shot_ids", []):
                states.setdefault(sid, {})[state["entity_id"]] = state["state_id"]
    categories = narrative_asset_categories(ctx.get("narrative"))
    shot_scene = ctx.get("shot_scene") or {}
    earlier_shots: list[dict[str, Any]] = []
    for k in range(first_idx - 1, -1, -1):
        left, right = all_shots[k], all_shots[k + 1]
        left_sc = (shot_scene.get(left["shot_id"]) or {}).get("scene_id", "")
        right_sc = (shot_scene.get(right["shot_id"]) or {}).get("scene_id", "")
        a_st, b_st = states.get(left["shot_id"], {}), states.get(right["shot_id"], {})
        conflict = any(a_st[key] != b_st[key] for key in a_st.keys() & b_st.keys())
        if not same_space_seam(left, right, left_sc, right_sc, conflict, asset_categories=categories):
            break
        earlier_shots.append(left)
    earlier_shots.reverse()
    if not earlier_shots:
        return []
    curr_shots = [ctx["shot_by_id"][sid] for sid in shot_ids if sid in ctx["shot_by_id"]]
    wanted_asts = {a for sh in curr_shots for a in (sh.get("source_asset_requirement_ids") or [])}
    req_meta_map = _narrative_asset_meta(ctx.get("narrative"))
    ready = ctx.get("ready_assets") or {}
    prop_seen: dict[str, tuple[str, str]] = {}
    for sh in earlier_shots:
        sid = str(sh.get("shot_id") or "")
        last_act = str((sh.get("cut") or {}).get("exit") or sh.get("action") or "").strip()
        for aid in sh.get("source_asset_requirement_ids") or []:
            if isinstance(aid, str) and aid.startswith("AST-") and asset_kind(aid, categories) == "prop":
                prop_seen[aid] = (sid, last_act)
    result: list[dict[str, Any]] = []
    for pid, (last_sid, last_act) in prop_seen.items():
        meta = req_meta_map.get(pid) or {}
        cands = list(ready.get(pid) or [])
        result.append({
            "asset_id": pid,
            "binding": cands[0] if cands else None,
            "name": str(meta.get("name") or pid),
            "identity_constraints": list(meta.get("identity_constraints") or []),
            "in_current_shots": pid in wanted_asts,
            "last_seen_shot": last_sid,
            "last_action": last_act,
            "state_source": "director_plan",
            "continuity_note": "开合/盛装等轻量尾态仅随该具体道具承接（再次入画才写）；若前段已有采用成片则以实拍末帧为准",
        })
    return result


def _segment_shots_for_pacing(
    source_shots: list[str],
    source_audio: list[dict[str, Any]] | None,
    shot_by_id: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    base = shot_by_id or {}
    if isinstance(source_audio, list) and source_audio:
        if any(isinstance(item, dict) and "dialogue" in item for item in source_audio):
            by_sid = {
                str(item.get("shot_id") or ""): list(item.get("dialogue") or [])
                for item in source_audio
                if isinstance(item, dict)
            }
            return [{**(base.get(sid) or {}), "shot_id": sid, "audio": {"dialogue": by_sid.get(sid, [])}} for sid in source_shots]
        grouped: dict[str, list[dict[str, Any]]] = {sid: [] for sid in source_shots}
        fallback_sid = source_shots[0] if source_shots else ""
        for item in source_audio:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("source_shot_id") or fallback_sid)
            grouped.setdefault(sid, []).append(item)
        return [{**(base.get(sid) or {}), "shot_id": sid, "audio": {"dialogue": grouped.get(sid, [])}} for sid in source_shots]
    if shot_by_id:
        return [shot_by_id[sid] for sid in source_shots if sid in shot_by_id]
    return [{"shot_id": sid, "audio": {"dialogue": []}} for sid in source_shots]


def _available_supplements(ctx, shot_ids):
    requested = set(shot_ids)
    result = []
    for entry in ctx["manifest"].get("artifacts", []):
        aid = entry.get("artifact_id", "")
        if entry.get("type") != "visual-supplement-image" or entry.get("status") != "current" or not aid.startswith("SUP-"):
            continue
        evidence = entry.get("quality_evidence") or {}
        covered = evidence.get("source_shot_ids") or []
        if not requested.intersection(covered):
            continue
        uses = [u for u in evidence.get("uses", []) if requested.intersection(u.get("source_shot_ids", []))]
        states = {u["state_id"] for u in uses if u.get("state_id")}
        result.append({"artifact_id": aid, "path": entry["path_or_url"], "source_shot_ids": covered,
                       "roles": sorted({r for u in uses for r in u.get("roles", [])}),
                       "entity_ids": sorted({e for u in uses for e in u.get("entity_ids", [])}),
                       "state_id": next(iter(states)) if len(states) == 1 else None,
                       "covers_all_requested_shots": requested.issubset(covered) and (
                           not evidence.get("uses") or any(requested.issubset(u["source_shot_ids"]) for u in uses))})
    return result


def cmd_segment_source(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    ctx = _context(project)
    shot_ids = [s.strip() for s in args.shots.split(",") if s.strip()]
    shots = [ctx["shot_by_id"][sid] for sid in shot_ids if sid in ctx["shot_by_id"]]
    missing = [sid for sid in shot_ids if sid not in ctx["shot_by_id"]]
    if missing:
        raise SystemExit(f"导演包中不存在镜头：{missing}")
    suggested_dur = round(sum(_shot_seconds(s, 0.0) for s in shots), 9)
    pacing = scan_segment_pacing_issues(shots, suggested_dur if suggested_dur > 0 else 1.0)
    visual_readiness = {}
    for shot_id in shot_ids:
        try:
            require_handoff_visual_inputs(project, ctx["storyboard"], ctx["dir_entry"], [shot_id],
                                          manifest=ctx["manifest"])
            visual_readiness[shot_id] = {"ready": True, "blockers": []}
        except ValueError as exc:
            visual_readiness[shot_id] = {"ready": False, "blockers": [str(exc)]}
    print(json.dumps({
        "shot_ids": shot_ids,
        "suggested_duration_seconds": suggested_dur,
        "spoken_chars": pacing["spoken_chars"],
        "recommended_min_duration_seconds": pacing["recommended_min_duration_seconds"],
        "pacing_note": "若有对标视频，本段生成时长须比对标对应区间留长 15%–25%（抵消原片后期加速）；不得压缩时长塞入高密台词。",
        "available_supplements": _available_supplements(ctx, shot_ids),
        "asset_profiles": _build_asset_profiles(ctx, shot_ids),
        "same_scene_earlier_props": _build_same_scene_earlier_props(ctx, shot_ids),
        "visual_readiness": visual_readiness,
        "shots": shots,
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    with project_lock(project):
        out_path = project / args.output
        if out_path.is_file():
            pkg = _load_json(out_path)
            print(json.dumps({"already_exists": True, "initialized": args.output, "revision": pkg["revision"],
                              "segment_count": len(pkg.get("generation_segments", [])),
                              "unwritten_shot_ids": (pkg.get("scope") or {}).get("unwritten_shot_ids", []),
                              "next_command": f"status --project '{project}' --package '{args.output}'",
                              "resume": "put-segment"}, ensure_ascii=False))
            return 0
        return _init(project, out_path, args)


def _init(project, out_path, args):
    ctx = _context(project)
    dir_entry = ctx["dir_entry"]
    dir_rel = str(dir_entry.get("path_or_url") or dir_entry.get("path"))
    dir_path = project / dir_rel
    cap_rel = args.capability_evidence
    cap_path = project / cap_rel
    if not cap_path.is_file():
        raise SystemExit(f"模型能力取证文件不存在：{cap_rel}")
    cap_json = _load_json(cap_path)
    canvas = ctx["kickoff"].get("canvas") or {}
    init_roots: set[str] = set()
    narrative = ctx["narrative"]
    dlg_ev = narrative.get("dialogue_evidence_path") or (narrative.get("dialogue_evidence") or {}).get("path")
    if dlg_ev:
        ev_doc = _load_json(project / dlg_ev)
        for rows_key, path_key in (("sources", "evidence_path"), ("source_files", "path")):
            for row in ev_doc.get(rows_key, []):
                if row.get(path_key):
                    source = (project / row[path_key]).resolve()
                    if source.is_file() and not source.is_relative_to(project):
                        init_roots.add(str(source.parent))
    pkg = {
        "schema_version": "2.0",
        "kind": "video.prompt",
        "project_id": ctx["manifest"].get("project_id") or project.name,
        "revision": args.revision,
        "status": "candidate",
        "review_status": "unreviewed",
        "production_blocked": False,
        "generation_authorized": False,
        "open_questions": [],
        "source_storyboard": {
            "artifact_id": str(dir_entry.get("artifact_id") or dir_entry.get("id")),
            "logical_id": "storyboard.package",
            "revision": str(dir_entry["revision"]),
            "path": dir_rel,
            "sha256": str(dir_entry.get("checksum") or _sha256(dir_path)),
        },
        "selected_video_model": {
            "id": str(canvas.get("model") or "Seedance 2.5"),
            "platform": str(canvas.get("platform") or "redframe"),
            "entry_point": "redframe_canvas",
            "reference_mode": "reference",
            "confirmed_by_user": True,
            "min_duration_seconds": int(args.min_duration),
            "max_duration_seconds": int(args.max_duration),
            "capability_evidence": {
                "path": cap_rel,
                "sha256": _sha256(cap_path),
                "locator": str(args.capability_locator),
                "checked_at": str(cap_json.get("captured_at") or cap_json.get("checkedAt") or cap_json.get("checked_at") or "2026-11-26T23:38:56+08:00"),
            },
        },
        "input_roots": sorted(init_roots),
        "generation_segments": [],
    }
    from_pkg = getattr(args, "from_package", None)
    if from_pkg:
        base = _load_json(project / from_pkg)
        shot_audio_map = director_shot_audio([ctx["storyboard"]])
        roots = init_roots | set(base.get("input_roots") or [])
        cloned_segs = []
        for old_seg in deepcopy(base.get("generation_segments") or []):
            s_shots = [s for s in (old_seg.get("source_shots") or []) if s in ctx["shot_by_id"]]
            specs = []
            for m in old_seg.get("materials") or []:
                if m.get("product_reference_id"):
                    specs.append({"ref": f"PROD:{m['product_reference_id']}", "role": m["role"], "source_shot_ids": m.get("source_shot_ids")})
                    if "requires_face_certification" in m:
                        specs[-1]["requires_face_certification"] = m["requires_face_certification"]
                elif m.get("artifact_id"):
                    aid = str(m["artifact_id"])
                    if aid not in ctx["supplements"]:
                        want = set(m.get("source_shot_ids") or s_shots)
                        hit = next((str(v.get("artifact_id") or v.get("id")) for v in ctx["supplements"].values()
                                    if want & set((v.get("quality_evidence") or {}).get("source_shot_ids") or [])), aid)
                        aid = hit
                    spec_item: dict[str, Any] = {"ref": aid, "role": m["role"], "source_shot_ids": m.get("source_shot_ids")}
                    if "roles" in m:
                        spec_item["roles"] = m["roles"]
                    if "requires_face_certification" in m and not is_featureless_layout_material(m):
                        spec_item["requires_face_certification"] = m["requires_face_certification"]
                    specs.append(spec_item)
                else:
                    specs.append({"ref": f"{m['asset_id']}@{m['output_id']}", "role": m["role"], "source_shot_ids": m.get("source_shot_ids"),
                                  "requires_face_certification": m.get("requires_face_certification", True)})
                if "physical_scope" in m:
                    specs[-1]["physical_scope"] = m["physical_scope"]
            mats, ext = _resolve_materials(ctx, specs, s_shots)
            roots |= ext
            old_seg["materials"] = mats
            old_seg["source_audio"] = [{"shot_id": sid, "dialogue": shot_audio_map.get(sid, [])} for sid in s_shots]
            cloned_segs.append(old_seg)
        pkg["input_roots"] = sorted(roots)
        pkg["generation_segments"] = cloned_segs
        for key in ("audio_policy", "voice_reference_manifest_path", "scope"):
            if key in base:
                pkg[key] = base[key]
    _refresh_scope_and_continuity(ctx, pkg)
    _sync_reconciliation(project, ctx["manifest"], pkg)
    _save_json(out_path, pkg)
    print(json.dumps({
        "must_read": build_stage_guidance(project, "voiceover-to-video-script"),
        "initialized": str(out_path.relative_to(project)),
        "revision": args.revision,
        "cloned_from": from_pkg,
    }, ensure_ascii=False, indent=2))
    return 0


def _build_segment(ctx, seg_in, *, copy_actions=True):
    source_shots = source_shot_ids(seg_in)
    if not source_shots:
        raise SystemExit("source_shots 不能为空")
    for sid in source_shots:
        if sid not in ctx["shot_by_id"]:
            raise SystemExit(f"未知镜头 ID：{sid}")
    try:
        states, conflicts = shot_visual_states(ctx["storyboard"], ctx.get("supplements", {}).values())
        validate_segment_hard_cuts(source_shots, ctx["shot_by_id"], states, conflicts)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    edit_seconds = float(seg_in["duration_seconds"])
    # The canvas takes whole seconds. Keep the source edit and put any padding on the tail.
    duration = math.ceil(edit_seconds)
    shot_durations = seg_in.get("shot_durations")
    if not shot_durations:
        raw_durs = [_shot_seconds(ctx["shot_by_id"][s], 1.0) for s in source_shots]
        if any(not math.isfinite(d) or d <= 0 for d in raw_durs):
            raise SystemExit(f"导演镜头时长无效：{source_shots}")
        scale = edit_seconds / sum(raw_durs)
        shot_durations = [round(d * scale, 2) for d in raw_durs]
        shot_durations[-1] = round(duration - sum(shot_durations[:-1]), 2)
    elif duration != edit_seconds and math.isclose(sum(shot_durations), edit_seconds):
        shot_durations[-1] = round(shot_durations[-1] + duration - edit_seconds, 9)
    if len(shot_durations) != len(source_shots):
        raise SystemExit(f"shot_durations 长度 ({len(shot_durations)}) 必须与 source_shots ({len(source_shots)}) 一致")
    materials, ext_roots = _resolve_materials(ctx, list(seg_in.get("materials") or []), source_shots, copy_actions=copy_actions)
    prompt = str(seg_in.get("prompt") or "").strip()
    body_errs = submitted_body_issues(prompt)
    if __package__:
        from .check_video_prompt_focal_intent import FOCAL_RE, _focal_measurements, _has_optical_purpose
    else:
        from check_video_prompt_focal_intent import FOCAL_RE, _focal_measurements, _has_optical_purpose
    if FOCAL_RE.search(prompt) and not _has_optical_purpose(prompt):
        body_errs.append("出现定性焦段词但缺少可观察光学目的（请在同句写出保持/突出/压缩/看清/纵深/层次等目的，或加「光学目的：…」）")
    if _focal_measurements(prompt):
        body_errs.append("生成正文出现未标来源的精确毫米数（请改用广角/标准焦段/中长焦等定性焦段倾向）")
    prod = (ctx["kickoff"] or {}).get("product") or {}
    if isinstance(prod, dict) and prod.get("product_id") == "creator-polishing-mask-2" and _CREATOR_BOWL_BRUSH_OFFER.search(prompt):
        body_errs.append("赠品口播请在视频生成正文使用「还送高定条膜碗刷」")
    if "source_audio" in seg_in:
        source_audio = seg_in["source_audio"]
    else:
        shot_audio_map = director_shot_audio([ctx["storyboard"]])
        source_audio = [{"shot_id": sid, "dialogue": shot_audio_map.get(sid, [])} for sid in source_shots]
    pacing = scan_segment_pacing_issues(
        _segment_shots_for_pacing(source_shots, source_audio, ctx["shot_by_id"]),
        edit_seconds,
    )
    if pacing["blocking_errors"]:
        raise SystemExit("分段语速超出自然上限，已拦截：" + "；".join(pacing["blocking_errors"]))
    body_errs.extend(dialogue_body_issues(prompt, source_audio, source_shots,
                                         speaker_names=narrative_speaker_names(ctx.get("narrative") or {})))
    if body_errs:
        raise SystemExit("提示词正文未过门禁：" + "；".join(body_errs))
    canvas = ctx["kickoff"].get("canvas") or {}
    built: dict[str, Any] = {
        "segment_id": str(seg_in["segment_id"]),
        "title": str(seg_in.get("title") or seg_in["segment_id"]),
        "source_shots": source_shots,
        "duration_seconds": duration,
        "shot_durations": shot_durations,
        "target_edit_duration_seconds": float(seg_in.get("target_edit_duration_seconds") or edit_seconds),
        "parameters": {
            "model": str(canvas.get("model") or "Seedance 2.5"),
            "aspect_ratio": str(canvas.get("aspect_ratio") or "9:16"),
            "resolution": str(canvas.get("resolution") or "480p"),
            "duration_seconds": duration,
            "reference_mode": "reference",
        },
        "source_audio": source_audio,
        "materials": materials,
        "prompt": prompt,
    }
    for key in ("continuity", "cross_scene_continuity", "same_scene_split", "physical_continuity",
                "departed_character_ids", "prompt_state_control", "speaking_characters"):
        if key in seg_in:
            built[key] = deepcopy(seg_in[key])
    if issue := seam_state_reference_issue(built, source_shots[0]):
        raise SystemExit(issue)
    seg_errs: list[str] = []
    try:
        validate_shot_durations(built, built["parameters"])
    except ValueError as exc:
        seg_errs.append(str(exc))
    req_visuals = {
        sid: reqs
        for sid in source_shots
        if isinstance(reqs := ctx["shot_by_id"][sid].get("required_visuals"), list) and reqs
    }
    try:
        validate_required_visuals([built], req_visuals, shot_order=source_shots, project=ctx["project"])
    except ValueError as exc:
        seg_errs.append(str(exc))
    if seg_errs:
        raise SystemExit("分段镜头时长/必现画面校验未通过：" + "；".join(seg_errs))
    return built, ext_roots, pacing


def cmd_put_segment(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    with project_lock(project):
        return _put_segment(project, args)


def _put_segment(project: Path, args: argparse.Namespace) -> int:
    pkg_path = project_path(project, args.package)
    require_writable_package_path(project, pkg_path)
    ctx = _context(project)
    seg_in = _load_json(Path(args.input).resolve())
    built, ext_roots, pacing = _build_segment(ctx, seg_in)
    source_shots = built["source_shots"]
    materials, prompt, source_audio = built["materials"], built["prompt"], built["source_audio"]
    prod = (ctx["kickoff"] or {}).get("product") or {}
    shot_rank = {s["shot_id"]: i for i, s in enumerate(ctx["shots_ordered"])}
    pkg = _load_json(pkg_path)
    segs = list(pkg.get("generation_segments") or [])
    idx = next((i for i, s in enumerate(segs) if s.get("segment_id") == built["segment_id"]), None)
    if idx is None:
        segs.append(built)
    else:
        segs[idx] = built
    segs.sort(key=lambda s: (
        shot_rank.get((s.get("source_shots") or [""])[0], 10**6),
        s.get("segment_id", ""),
    ))
    pkg["generation_segments"] = segs
    roots = set(pkg.get("input_roots") or []) | ext_roots
    pkg["input_roots"] = sorted(roots)
    _refresh_scope_and_continuity(ctx, pkg)
    _sync_reconciliation(project, ctx["manifest"], pkg, getattr(args, "reconcile_reason", None))
    _save_json(pkg_path, pkg)
    scene_diag = diagnose_scene_state_plan(
        {"generation_segments": [built]},
        ctx["storyboard"],
        segment_ids=[built["segment_id"]],
        project=project,
        source_artifact=ctx.get("dir_entry"),
    )
    scene_warnings = [
        str(row["issue"])
        for row in (scene_diag.get("segments") or [])
        if row.get("status") == "needs_review" and row.get("issue")
    ]
    prod_id = str(prod.get("product_id") or "") if isinstance(prod, dict) else ""
    prod_usage = str(prod.get("product_usage") or "") if isinstance(prod, dict) else ""
    craft_warnings = scan_segment_craft_warnings(
        prompt,
        product_id=prod_id,
        product_usage=prod_usage,
        duration_seconds=float(built.get("target_edit_duration_seconds") or built.get("duration_seconds") or 0),
        source_audio=source_audio,
        materials=materials,
        segment_id=built["segment_id"],
        narrative=ctx.get("narrative"),
        director_shots=[ctx["shot_by_id"][sid] for sid in source_shots if sid in ctx["shot_by_id"]],
    )
    out_payload: dict[str, Any] = {
        "seam_warnings": scan_cross_segment_seam_issues(
            ctx["storyboard"],
            segs,
            asset_categories=narrative_asset_categories(ctx.get("narrative")),
            narrative=ctx.get("narrative"),
        ),
        "saved_segment": built["segment_id"],
        "shots": source_shots,
        "materials": [f"{m['reference']}->{Path(m['path']).name}" for m in materials],
        "scope": pkg["scope"],
    }
    if scene_warnings:
        out_payload["scene_state_warnings"] = scene_warnings
    if pacing["warnings"]:
        out_payload["pacing_warnings"] = pacing["warnings"]
    if craft_warnings:
        out_payload["craft_warnings"] = craft_warnings
    print(json.dumps(out_payload, ensure_ascii=False, indent=2))
    return 0


def _load_package_storyboard(project: Path, pkg: dict[str, Any]) -> dict[str, Any] | None:
    source = pkg.get("source_storyboard") or {}
    rel = source.get("path") or source.get("path_or_url") or ""
    if not isinstance(rel, str) or not rel:
        return None
    path = (project / rel).resolve()
    if not path.is_relative_to(project) or not path.is_file():
        return None
    try:
        board = _load_json(path)
        return board if isinstance(board, dict) else None
    except (OSError, ValueError):
        return None


def _load_package_narrative(project: Path, pkg: dict[str, Any]) -> dict[str, Any] | None:
    def from_source(source):
        if isinstance(source, dict):
            if "asset_requirements" in source:
                return source
            source = source.get("path") or source.get("path_or_url")
        if isinstance(source, str) and source:
            path = (project / source).resolve()
            if path.is_relative_to(project) and path.is_file():
                narrative = _load_json(path)
                if isinstance(narrative, dict):
                    return narrative
        return None

    try:
        nar = from_source(pkg.get("source_narrative"))
        if nar and narrative_asset_categories(nar):
            return nar
    except (OSError, ValueError):
        pass
    try:
        current = _current_entry(load_manifest(project), "narrative.package")
        if current:
            nar = from_source(current)
            if nar:
                return nar
        historical = project / "00_管理" / "artifact-manifest.json"
        if historical.is_file():
            return from_source(_current_entry(_load_json(historical), "narrative.package"))
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def _package_seam_warnings(project, pkg):
    segments = pkg.get("generation_segments") or []
    if len(segments) < 2:
        return []
    storyboard = _load_package_storyboard(project, pkg)
    if storyboard is None:
        return []  # Source errors belong to package validation.
    narrative = _load_package_narrative(project, pkg)
    categories = narrative_asset_categories(narrative) if narrative else None
    return scan_cross_segment_seam_issues(storyboard, segments, asset_categories=categories, narrative=narrative)


def _package_asset_categories(project, pkg):
    narrative = _load_package_narrative(project, pkg)
    return narrative_asset_categories(narrative) if narrative else None


def cmd_status(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    pkg_path = project / args.package
    pkg = _load_json(pkg_path)
    kickoff = load_kickoff(project) or {}
    prod = kickoff.get("product") if isinstance(kickoff.get("product"), dict) else {}
    prod_id = str(prod.get("product_id") or "")
    prod_usage = str(prod.get("product_usage") or "")
    storyboard = _load_package_storyboard(project, pkg)
    narrative = _load_package_narrative(project, pkg)
    shot_by_id = _shot_index(storyboard)["shot_by_id"] if isinstance(storyboard, dict) else {}
    errs: list[str] = []
    pacing_warnings: list[str] = []
    craft_warnings: list[str] = []
    for seg in pkg.get("generation_segments") or []:
        if not isinstance(seg, dict):
            continue
        raw_shot_ids = [str(s) for s in (seg.get("source_shots") or [])]
        seg_shots = _segment_shots_for_pacing(
            raw_shot_ids,
            seg.get("source_audio"),
            shot_by_id,
        )
        seg_dur = seg.get("target_edit_duration_seconds") or seg.get("duration_seconds") or 0
        seg_pacing = scan_segment_pacing_issues(seg_shots, float(seg_dur))
        errs.extend(seg_pacing["blocking_errors"])
        pacing_warnings.extend(seg_pacing["warnings"])
        seg_dir_shots = [shot_by_id[s] for s in raw_shot_ids if s in shot_by_id] if shot_by_id else None
        craft_warnings.extend(
            scan_segment_craft_warnings(
                str(seg.get("prompt") or ""),
                product_id=prod_id,
                product_usage=prod_usage,
                duration_seconds=float(seg_dur),
                source_audio=seg.get("source_audio") if isinstance(seg.get("source_audio"), list) else None,
                materials=seg.get("materials") if isinstance(seg.get("materials"), list) else None,
                segment_id=str(seg.get("segment_id") or ""),
                narrative=narrative,
                director_shots=seg_dir_shots,
            )
        )
    try:
        manifest = load_manifest(project)
        entry = next((row for row in manifest["artifacts"] if row.get("logical_id") == "video.prompt"
                      and project_path(project, row.get("path_or_url", "")) == pkg_path.resolve()), None)
        validate_candidate_submission(
            project,
            entry or {
                "artifact_id": f"VID-{pkg.get('revision', 'R01')}",
                "logical_id": "video.prompt",
                "type": "video.prompt",
                "revision": str(pkg.get("revision", "R01")),
                "path_or_url": args.package,
            },
            manifest,
            check_registered_dependencies=entry is not None,
        )
    except Exception as exc:
        errs.append(str(exc))
    print(json.dumps({
        "package": args.package,
        "scope": pkg.get("scope"),
        "segment_count": len(pkg.get("generation_segments") or []),
        "segment_ids": [seg.get("segment_id") for seg in pkg.get("generation_segments") or []],
        "validation_ok": not errs,
        "validation_errors": errs,
        "pacing_warnings": pacing_warnings,
        "craft_warnings": craft_warnings,
        "seam_warnings": _package_seam_warnings(project, pkg),
    }, ensure_ascii=False, indent=2))
    return 0 if not errs else 2


def cmd_register(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    with project_lock(project):
        return _register(project, args)


def _register(project, args):
    pkg_path = (project / args.package).resolve()
    rel = pkg_path.relative_to(project).as_posix()
    manifest = load_manifest(project)
    for row in manifest['artifacts']:
        if (row.get('path_or_url') and (project / row['path_or_url']).resolve() == pkg_path
                and (row.get('artifact_id') != args.artifact_id or row.get('status') != 'candidate'
                     or row.get('user_approved') or 'agent_acceptance' in row)):
            raise ValueError(f"候选路径已绑定 {row['artifact_id']}，请使用原候选或另存返修文件")
    pkg = _load_json(pkg_path)
    old_pkg = deepcopy(pkg)
    director = _current_entry(manifest, "storyboard.package")
    if not director:
        raise ValueError("视频稿登记须有唯一当前导演包")
    state = load_project_state(project)
    storyboard, _ = _read_confirmed_package_source(
        project, manifest, state, pkg.get("source_storyboard"), "storyboard.package")
    selected_shots = getattr(args, "selected_shots", None)
    if selected_shots is not None:
        _refresh_scope_and_continuity(_shot_index(storyboard), pkg,
                                      selected_shots=[shot.strip() for shot in selected_shots.split(",") if shot.strip()])
    scope = pkg.get("scope") or {}
    selected = scope.get("type") == "selected_ranges"
    if scope.get("type") != "full_local_authored" and not selected:
        raise SystemExit(f"尚未写完全片镜头，剩余：{pkg.get('scope', {}).get('unwritten_shot_ids')}")
    segments = source_review_segments(pkg)
    if selected:
        if scope.get("unwritten_shot_ids") or not scope.get("independent_ranges") or pkg.get("production_blocked"):
            raise ValueError("视频稿所选范围仍有阻塞或未写镜号")
        if any(row.get("production_blocked") is True or row.get("submit_ready") is False or row.get("blockers")
               for row in segments):
            raise ValueError("所选范围中有未就绪的视频段")
        require_handoff_visual_inputs(project, storyboard, director,
                                      list(dict.fromkeys(shot for row in segments for shot in source_shot_ids(row))),
                                      rows=segments, manifest=manifest, state=state)
    depends_on, snapshots = video_prompt_dependencies(project, pkg, segments, storyboard, manifest, state)
    if snapshots:
        pkg["source_voice_references"] = snapshots
    else:
        pkg.pop("source_voice_references", None)
    active = rc.show_change(project).get("active_change")
    chg_id = getattr(args, "change_id", None) or (
        active["change_id"] if active and any(t.get("logical_id") == "video.prompt" for t in active["targets"])
        else None
    )
    existing = next((row for row in manifest["artifacts"] if row["artifact_id"] == args.artifact_id), None)
    reason = getattr(args, "reconcile_reason", None)
    if not (chg_id and existing and existing.get("checksum") == _sha256(pkg_path) and not reason):
        _sync_reconciliation(project, manifest, pkg, reason)
    if old_pkg != pkg:
        _save_json(pkg_path, pkg)
    checksum = _sha256(pkg_path)
    result = {"registered": args.artifact_id, "sha256": checksum, "seam_warnings": _package_seam_warnings(project, pkg)}
    if chg_id:
        rc.record_candidate(
            project, change_id=chg_id, artifact_id=args.artifact_id, logical_id="video.prompt",
            artifact_type="video.prompt", candidate_path=rel, revision=str(pkg["revision"]),
            depends_on=depends_on,
        )
        print(json.dumps({**result, "change_id": chg_id, "status": "candidate"}, ensure_ascii=False, indent=2))
        return 0
    record = upsert_package_candidate(project, {
        "artifact_id": args.artifact_id,
        "logical_id": "video.prompt",
        "type": "video.prompt",
        "path_or_url": rel,
        "revision": str(pkg["revision"]),
        "depends_on": depends_on,
        "checksum": checksum,
        "user_approved": False,
    })
    result["status"] = record.get("status")
    if any(row.get("logical_id") == "video.prompt" and row.get("status") in {"current", "stale"}
           for row in manifest["artifacts"]):
        result["next_action"] = "用 stage_context_cli.py open-change 开案，再以同一 artifact-id 运行 register --change-id；随后办理修订采用"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_self_check_template(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    with project_lock(project):
        result = _self_check_template(project, args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _self_check_template(project, args, *, segment_observations=None, write_report=_save_json):
    from datetime import datetime, timezone

    entry, out_path, resumed = prepare_self_check_template(
        project, args.artifact_id, args.output, auto_accept=args.auto_accept,
    )
    rel_sc = out_path.relative_to(project).as_posix()
    if resumed is not None:
        return {"self_check": rel_sc, "accepted": resumed["ok"], "resumed": resumed["resumed"], "change_id": None}
    obs_txt = str(args.observation or "").strip()
    if args.auto_accept and not obs_txt:
        raise SystemExit("--auto-accept 须同时提供 --observation 真实复核结论")
    profile_path = REPO / "skills/voiceover-to-video-script/review-profile.json"
    profile = _load_json(profile_path)
    checks = []
    for c in profile.get("production_artifact_checks", []):
        cid = str(c["id"])
        na = cid in {"VIDEO-SUBMISSION", "VIDEO-MEDIA"}
        checks.append({
            "id": cid,
            "requirement": str(c.get("text") or ""),
            "result": "not_applicable" if na else "pass",
            "reason": "当前仅采用视频提示词并交付红帧未点击生成草稿，不发起视频生成任务" if na else "",
            "observation": (obs_txt if not na else "本次按默认草稿收口边界不提交视频生成、不验收成片媒体"),
            "locator": f"{entry['path_or_url']}#generation_segments",
        })
        if not na:
            checks[-1].pop("reason", None)
    report = {
        "schema_version": "1.0",
        "kind": "agent-self-check",
        "scope": "artifact",
        "verdict": "pass" if obs_txt else "",
        "authorization_id": args.authorization_id,
        "agent_id": args.agent_id,
        "checked_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "review_profile_sha256": _sha256(profile_path),
        **acceptance_binding(project, entry),
        "checks": checks,
    }
    if segment_observations is not None:
        report["segment_observations"] = segment_observations
    write_report(out_path, report)
    active = rc.show_change(project).get("active_change") or {}
    chg_id = active.get("change_id") if (active.get("candidate_receipt") or {}).get("artifact_id") == args.artifact_id else None
    res: dict[str, Any] = {
        "self_check": rel_sc,
        "fill": "逐项核实并填写各 pass 项的真实 observation 与 locator 后，将 verdict 设为 pass，再执行 stage_context_cli.py accept-artifact",
    }
    if args.auto_accept:
        adopted = accept_artifact(argparse.Namespace(project=str(project), artifact_id=args.artifact_id, self_check_json=rel_sc, change_id=chg_id, preflight_json=None))
        res["accepted"] = adopted.get("ok", True)
        res["change_id"] = chg_id
    return res


def _material_spec(ctx, material):
    if "ref" in material:
        return material
    if product := material.get("product_reference_id"):
        ref = "PROD:" + product
    elif artifact := material.get("artifact_id"):
        prior = next((e for e in ctx["manifest"]["artifacts"] if e["artifact_id"] == artifact), {})
        ref = artifact if artifact in ctx["supplements"] else prior.get("logical_id")
        if ref not in ctx["supplements"]:
            raise ValueError(f"补图 {artifact} 缺已采用的同一逻辑产物，请明确替换")
    else:
        asset = material["asset_id"]
        binding = f"{asset}@{material['output_id']}"
        available = ctx["ready_assets"].get(asset, [])
        if binding not in available and len(available) != 1:
            raise ValueError(f"{binding} 缺唯一已确认的替代输出，请在 patch 中明确指定素材")
        ref = binding if binding in available else available[0]
    return {**material, "ref": ref}


def _patch_video(project, base, patch, args, baseline):
    ctx = _context(project)
    ctx["resolved_patch_assets"] = {}
    director = ctx["dir_entry"]
    adopted = _load_json(project / baseline["path_or_url"])
    old = base["generation_segments"]
    by_id = {s["segment_id"]: s for s in old}
    removed = patch.get("remove_segment_ids", [])
    if "segment_id" in patch:
        if "segments" in patch:
            raise ValueError("请使用单个段或 segments 列表")
        incoming = [{k: v for k, v in patch.items() if k != "remove_segment_ids"}]
    else:
        if set(patch) - {"segments", "remove_segment_ids"}:
            raise ValueError("视频 patch 仅接受 segments 和 remove_segment_ids")
        incoming = patch.get("segments", [])
    if not isinstance(incoming, list) or not isinstance(removed, list) or not (incoming or removed):
        raise ValueError("请传入需要替换、新增或删除的生成段")
    ids = [row["segment_id"] for row in incoming] + removed
    if len(set(ids)) != len(ids) or set(removed) - by_id.keys():
        raise ValueError("patch 含重复或待删除的未知段号")
    for sid in removed:
        del by_id[sid]
    by_id.update({s["segment_id"]: s for s in incoming})
    changed = set(ids)
    source = {"logical_id": "storyboard.package", "artifact_id": director["artifact_id"],
              "revision": director["revision"], "path": director["path_or_url"], "sha256": director["checksum"]}
    pkg = {**base, "revision": args.revision, "status": "candidate", "source_storyboard": source}
    roots = set(pkg.get("input_roots", []))
    audio = director_shot_audio([ctx["storyboard"]])
    rank = {shot["shot_id"]: i for i, shot in enumerate(ctx["shots_ordered"])}
    old_audio = {}
    if base["source_storyboard"]["artifact_id"] != director["artifact_id"]:
        path = project_path(project, base["source_storyboard"]["path"])
        if path.is_relative_to(project) and path.is_file():
            old_audio = director_shot_audio([_load_json(path)])
    for sid, segment in by_id.items():
        shots = source_shot_ids(segment)
        if not shots or set(shots) - rank.keys():
            raise ValueError(f"{sid} 缺当前导演镜号")
        if not submitted_prompt_body(segment).strip():
            raise ValueError(f"{sid} 缺少 prompt 正文")
        originals = segment.get("materials", [])
        specs = [_material_spec(ctx, m) for m in originals]
        if sid in changed and "source_shots" in segment:
            if "duration_seconds" not in segment:
                raise ValueError(f"{sid} 缺少 duration_seconds")
            built, extra, _ = _build_segment(ctx, {**segment, "materials": specs}, copy_actions=False)
            parameters = segment.get("parameters", {})
            if any(parameters.get(k, v) != v for k, v in built["parameters"].items()):
                raise ValueError(f"{sid} 的参数与本版画布或生成时长不一致")
            by_id[sid] = segment = {**segment, **built, "parameters": {**parameters, **built["parameters"]}}
            roots.update(extra)
        elif specs:
            segment["materials"], extra = _resolve_materials(ctx, specs, shots, copy_actions=False)
            roots.update(extra)
        # Preserve authored fields on unchanged bindings, including older receipts that
        # predate optional resolver defaults. A changed source uses freshly resolved evidence.
        for i, original in enumerate(originals):
            resolved = segment["materials"][i]
            binding_fields = ("kind", "reference", "asset_id", "output_id", "artifact_id", "revision",
                              "product_reference_id", "path", "sha256")
            if all(original.get(k) == resolved.get(k) for k in binding_fields):
                segment["materials"][i] = original
        if "source_shots" in segment and sid not in changed and (
                base["source_storyboard"].get("artifact_id") != director["artifact_id"]
                and any(old_audio.get(shot, []) != audio.get(shot, []) for shot in shots)):
            segment["source_audio"] = [{"shot_id": shot, "dialogue": audio.get(shot, [])} for shot in shots]
        if pkg.get("schema_version") == "2.0" or "duration_seconds" in segment:
            duration = segment["duration_seconds"]
            seconds = segment.get("target_edit_duration_seconds") or duration
            pacing = scan_segment_pacing_issues(_segment_shots_for_pacing(shots, segment.get("source_audio"),
                                                                           ctx["shot_by_id"]), seconds)
            if pacing["blocking_errors"]:
                raise ValueError(f"{sid} 分段语速超出自然上限：" + "；".join(pacing["blocking_errors"]))
    pkg["generation_segments"] = sorted(by_id.values(), key=lambda s: rank[source_shot_ids(s)[0]])
    if roots or "input_roots" in pkg:
        pkg["input_roots"] = sorted(roots)
    adopted_scope = adopted.get("scope") or {}
    if pkg.get("schema_version") == "2.0" or "scope" in pkg or adopted_scope.get("type") == "selected_ranges":
        selection = getattr(args, "selected_shots", None)
        if selection is not None:
            selection = [shot.strip() for shot in selection.split(",")]
        elif adopted_scope.get("type") == "selected_ranges":
            original_shots = {shot for span in adopted_scope["independent_ranges"] for shot in span["shot_ids"]}
            selection = [shot for segment in pkg["generation_segments"] for shot in source_shot_ids(segment)]
            if set(selection) - original_shots:
                raise ValueError("新增镜头超出原已采用选区，请显式指定 --selected-shots")
        _refresh_scope_and_continuity(ctx, pkg, selected_shots=selection)
    _sync_reconciliation(project, ctx["manifest"], pkg, args.reason)
    deps, snapshots = video_prompt_dependencies(project, pkg, pkg["generation_segments"],
                                               ctx["storyboard"], ctx["manifest"], load_project_state(project))
    if snapshots:
        pkg["source_voice_references"] = snapshots
    else:
        pkg.pop("source_voice_references", None)
    # Credit inheritance only for exact segment content from the adopted baseline.
    verified = {s["segment_id"]: s for s in adopted["generation_segments"]}
    details = {s["segment_id"]: ("changed" if s["segment_id"] in changed or s != verified.get(s["segment_id"])
                                 else "inherited") for s in pkg["generation_segments"]}
    return pkg, deps, details


def _review_patch(project, artifact_id, authorization, report, observation, details, write_report):
    args = argparse.Namespace(artifact_id=artifact_id, authorization_id=authorization, output=report,
                              agent_id="voiceover-to-video-script", observation=observation, auto_accept=True)
    return _self_check_template(project, args, write_report=write_report, segment_observations={
        sid: observation if kind == "changed" else "继承上版已采用段，逐字段一致，本版已通过全包校验"
        for sid, kind in details.items()})


def cmd_patch_revision(args):
    try:
        result = patch_revision(Path(args.project).resolve(), args, "video.prompt", "VID", _patch_video, _review_patch)
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from None
    print(json.dumps(result, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_patch = sub.add_parser("patch-revision", help="克隆已采用视频稿，局部替换或删除生成段")
    p_patch.add_argument("--project", required=True)
    p_patch.add_argument("--out", required=True)
    p_patch.add_argument("--selected-shots", help="新选区的全部镜号，以逗号分隔")
    add_patch_arguments(p_patch)
    p_patch.set_defaults(func=cmd_patch_revision)

    p_out = sub.add_parser("outline", help="输出场次镜头概览、已确认资产、补图与产品参考清单")
    p_out.add_argument("--project", required=True)
    p_out.set_defaults(func=cmd_outline)

    p_plan = sub.add_parser("plan-acts", help="自动按导演镜间切点与时长预算生成锁死首尾接缝的多幕并行分段接口卡")
    p_plan.add_argument("--project", required=True)
    p_plan.add_argument("--max-segments-per-act", type=int, default=8)
    p_plan.add_argument("--target-duration", type=float, default=25.0)
    p_plan.add_argument("--max-duration", type=float, help="生成段上限，默认 30 秒；兼容短目标时可显式放宽至 30")
    p_plan.add_argument("--output", default="06_视频/分幕接口卡.json")
    p_plan.set_defaults(func=cmd_plan_acts)

    p_src = sub.add_parser("segment-source", help="按镜头列表读取导演包分镜原文与建议时长")
    p_src.add_argument("--project", required=True)
    p_src.add_argument("--shots", required=True, help="逗号分隔镜头 ID，如 S01-001,S01-002")
    p_src.set_defaults(func=cmd_segment_source)

    p_init = sub.add_parser("init", help="初始化或从旧版克隆 v2.0 视频提示词包骨架")
    p_init.add_argument("--project", required=True)
    p_init.add_argument("--revision", required=True)
    p_init.add_argument("--output", required=True, help="如 06_视频/R07_视频提示词.json")
    p_init.add_argument("--from-package", help="可选：从旧版视频提示词包克隆分段并自动重绑最新导演包与补图")
    p_init.add_argument("--capability-evidence", required=True, help="如 06_视频/红帧Seedance25原生模型能力取证.json")
    p_init.add_argument("--capability-locator", default="model.durationResolutionMap")
    p_init.add_argument("--min-duration", type=int, default=4)
    p_init.add_argument("--max-duration", type=int, default=30)
    p_init.set_defaults(func=cmd_init)

    p_put = sub.add_parser("put-segment", help="写入或更新单个生成段并立即校验门禁")
    p_put.add_argument("--project", required=True)
    p_put.add_argument("--package", required=True)
    p_put.add_argument("--input", required=True, help="单段 JSON 输入文件")
    p_put.add_argument("--reconcile-reason", help="可选：生成段返修对账理由")
    p_put.set_defaults(func=cmd_put_segment)

    p_st = sub.add_parser("status", help="检查完成度与全包候选门禁")
    p_st.add_argument("--project", required=True)
    p_st.add_argument("--package", required=True)
    p_st.set_defaults(func=cmd_status)

    p_reg = sub.add_parser("register", help="登记全片或已选镜号候选，同一未审 ID 可续办修订",
                           description="已有采用版时先 stage_context_cli.py open-change，再 register --change-id。已单独登记的同路径、同字节普通候选沿用原 ID。")
    p_reg.add_argument("--project", required=True)
    p_reg.add_argument("--package", required=True)
    p_reg.add_argument("--artifact-id", required=True)
    p_reg.add_argument("--change-id", help="可选：绑定活动变更案编号（省略时自动检测）")
    p_reg.add_argument("--reconcile-reason", help="可选：生成段返修对账理由")
    p_reg.add_argument("--selected-shots", help="逗号分隔的已写镜号，登记这些就绪范围")
    p_reg.set_defaults(func=cmd_register)

    p_sc = sub.add_parser("self-check-template", help="生成绑定好指纹的自查表骨架（支持 --observation 与 --auto-accept）")
    p_sc.add_argument("--project", required=True)
    p_sc.add_argument("--artifact-id", required=True)
    p_sc.add_argument("--authorization-id", default="FLOW-R01")
    p_sc.add_argument("--agent-id", default="voiceover-to-video-script")
    p_sc.add_argument("--output", required=True)
    p_sc.add_argument("--observation", help="可选：填入真实全包复核结论以直接生成 pass 自查报告")
    p_sc.add_argument("--auto-accept", action="store_true", help="配合 --observation 一键完成 accept-artifact 正式采用")
    p_sc.set_defaults(func=cmd_self_check_template)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
