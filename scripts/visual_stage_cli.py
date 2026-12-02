#!/usr/bin/env python3
"""Convenience CLI for Stage 4 (storyboard-director / 05_分镜), model capability capture, and creative dialogue evidence."""
from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image

if __package__:
    from .core.agent_acceptance import acceptance_binding
    from .core.artifacts import artifact_is_adopted, load_manifest, project_path, register_workspace_artifact
    from .core.asset_refs import resolve_confirmed_images, resolve_final_images
    from .core.io import project_lock, project_locked, write_json
    from .core.production_handoff import _asset_readiness, load_kickoff
    from .core.product_reference_pack import resolve_product_pack
    from .core.project_kickoff import check_supplement_generation_readiness, normalize_redframe_image_model, requires_dialogue_source, resolve_canvas_file
    from .core.project_state import load_project_state
    from .core.redframe_image_ui import project_receipt_sources
    from .core.redframe_workspace import _canvas_id
    from .core.segment_planner import asset_kind, evaluate_same_scene_seam, narrative_asset_categories, plan_segments, same_space_seam
    from .core.quality_evidence import validate_image_evidence
    from .core.quality_rules import IMAGE_ASPECTS, is_spatial_anchor
    from .core.schema_contracts import validate_visual_supplement_request
    from .core.stage_guidance import build_stage_guidance
else:
    from core.agent_acceptance import acceptance_binding
    from core.artifacts import artifact_is_adopted, load_manifest, project_path, register_workspace_artifact
    from core.asset_refs import resolve_confirmed_images, resolve_final_images
    from core.io import project_lock, project_locked, write_json
    from core.production_handoff import _asset_readiness, load_kickoff
    from core.product_reference_pack import resolve_product_pack
    from core.project_kickoff import check_supplement_generation_readiness, normalize_redframe_image_model, requires_dialogue_source, resolve_canvas_file
    from core.project_state import load_project_state
    from core.redframe_image_ui import project_receipt_sources
    from core.redframe_workspace import _canvas_id
    from core.segment_planner import asset_kind, evaluate_same_scene_seam, narrative_asset_categories, plan_segments, same_space_seam
    from core.quality_evidence import validate_image_evidence
    from core.quality_rules import IMAGE_ASPECTS, is_spatial_anchor
    from core.schema_contracts import validate_visual_supplement_request
    from core.stage_guidance import build_stage_guidance


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _project_path(project: Path, name: str | Path) -> Path:
    path = project_path(project, name)
    if path == project or not path.is_relative_to(project):
        raise SystemExit(f"文件须位于项目内：{name}")
    return path


def _director_binding(ctx):
    entry = ctx["dir_entry"]
    return {
        "artifact_id": entry["artifact_id"], "logical_id": "storyboard.package",
        "revision": entry["revision"], "path": entry["path_or_url"],
        "status": "confirmed" if entry.get("user_approved") is True else "agent_accepted",
    }


def _check_request_binding(project, ctx, request, shots):
    validate_visual_supplement_request(request, project_root=project)
    director = _director_binding(ctx)
    actual = request["source_storyboard"]
    director_path = _project_path(project, director["path"])
    known = {shot["shot_id"] for scene in ctx["storyboard"].get("scenes", []) for shot in scene["shots"]}
    expected_sha = ctx["dir_sha256"]
    if (any(actual[key] != director[key] for key in director if key != "path")
            or _project_path(project, actual["path"]) != director_path
            or _sha256(director_path) != expected_sha
            or request["project_id"] != (ctx["storyboard"].get("project_id") or project.name)
            or request.get("visual_review", {}).get("storyboard_sha256", expected_sha) != expected_sha):
        raise SystemExit("视觉补充请求须绑定当前导演包的项目、ID、修订、路径和字节")
    if (not set(request["source_shot_ids"]) <= known or not shots
            or not set(shots) <= set(request["source_shot_ids"])):
        raise SystemExit("视觉补充请求或登记用途的镜号与当前导演包不符")


def _ctx(project: Path) -> dict[str, Any]:
    manifest = load_manifest(project)
    directors = [entry for entry in manifest["artifacts"] if entry.get("logical_id") == "storyboard.package"
                 and entry.get("status") == "current"]
    narratives = [entry for entry in manifest["artifacts"] if entry.get("logical_id") == "narrative.package"
                  and entry.get("status") == "current"]
    if len(directors) != 1 or len(narratives) != 1:
        raise SystemExit("缺少唯一当前正式采用的编导稿或导演包")
    dir_entry, nar_entry = directors[0], narratives[0]
    dir_path = _project_path(project, dir_entry["path_or_url"])
    if not artifact_is_adopted(dir_entry, load_project_state(project), project):
        raise SystemExit("当前导演包缺少真实采用依据")
    storyboard = _load_json(dir_path)
    narrative = _load_json(_project_path(project, nar_entry["path_or_url"]))
    asset_index, ready_assets, waiting_assets = _asset_readiness(project, narrative)
    resolved_map: dict[str, dict[str, Any]] = {}
    all_bindings = []
    chosen_by_ast: dict[str, str] = {}
    for ast_id, cands in ready_assets.items():
        pick = next((c for c in cands if "1x4" in c or "三视图" in c), cands[0])
        chosen_by_ast[ast_id] = pick
        all_bindings.append(pick)
    if all_bindings:
        resolved_map = resolve_final_images(project, all_bindings)
    kickoff = load_kickoff(project) or {}
    pack = resolve_product_pack(kickoff["product"]) if isinstance(kickoff.get("product"), dict) else None
    return {
        "project": project,
        "dir_entry": dir_entry,
        "dir_path": dir_path,
        "dir_sha256": str(dir_entry.get("checksum") or _sha256(dir_path)),
        "storyboard": storyboard,
        "narrative": narrative,
        "asset_categories": narrative_asset_categories(narrative),
        "confirmed_outputs": {
            f"{aid}@{out['output_id']}": out
            for aid, asset in asset_index.items() for out in (asset.get("image") or {}).get("outputs", [])
            if out.get("path_exists") and out.get("sha256")
        },
        "chosen_by_ast": chosen_by_ast,
        "resolved_map": resolved_map,
        "waiting_assets": waiting_assets,
        "kickoff": kickoff,
        "product_pack": pack,
    }


def _preview_segments(ctx, current):
    categories = ctx["asset_categories"]
    plan = plan_segments(ctx["storyboard"], supplements=current, asset_categories=categories,
                         product_catalog=(ctx["product_pack"] or {}).get("references", []))
    shots = {s["shot_id"]: (sc["scene_id"], s) for sc in ctx["storyboard"]["scenes"] for s in sc["shots"]}
    segments = []
    recommendations = {}
    for index, part in enumerate(plan["segments"], 1):
        ids = part["source_shots"]
        segments.append({"segment_id": f"SEG-{index:02}", "shot_ids": ids,
                         "scene_ids": list(dict.fromkeys(shots[s][0] for s in ids)),
                         **{k: part[k] for k in ("suggested_duration_seconds", "cut_reason", "soft_warnings")}})
    chains = []
    for i, (left, right) in enumerate(zip(segments, segments[1:])):
        required = list(dict.fromkeys(left["shot_ids"] + right["shot_ids"]))
        boundary = [left["shot_ids"][-1], right["shot_ids"][0]]
        (left_scene, tail), (right_scene, head) = (shots[s] for s in boundary)
        if not same_space_seam(tail, head, left_scene, right_scene, left["cut_reason"] == "state_change",
                               asset_categories=categories):
            continue
        left_assets, right_assets = (
            {a for sid in segment["shot_ids"] for a in shots[sid][1].get("source_asset_requirement_ids", [])}
            for segment in (left, right)
        )
        chars = sorted(a for a in left_assets & right_assets if asset_kind(a, categories) == "character")
        if len(chars) < 2:
            continue
        if chains and chains[-1][-1] == i and all(
                same_space_seam(shots[a][1], shots[b][1], shots[a][0], shots[b][0], asset_categories=categories)
                for a, b in zip(left["shot_ids"], left["shot_ids"][1:])):
            chains[-1].append(i + 1)
        else:
            chains.append([i, i + 1])
        covered_by = []
        for entry in current:
            evidence = entry.get("quality_evidence") or {}
            if not entry["artifact_id"].startswith("SUP-") or not set(required).issubset(evidence.get("source_shot_ids", [])):
                continue
            material = dict(entry)
            for field in ("roles", "entity_ids"):
                material[field] = set(entry.get(field) or []) | {
                    value for use in evidence.get("uses", []) for value in use.get(field, [])}
            if is_spatial_anchor(material, set(chars), categories):
                covered_by.append(entry["artifact_id"])
        if covered_by:
            continue
        _, warning = evaluate_same_scene_seam(tail, head)
        boundary_locs = {a for s in (tail, head) for a in s.get("source_asset_requirement_ids", [])
                         if asset_kind(a, categories) == "location"}
        locations = sorted(boundary_locs or (a for a in left_assets | right_assets if asset_kind(a, categories) == "location"))
        refs = {key: Path(out["path"]).relative_to(ctx["project"]).as_posix()
                for key, out in ctx["confirmed_outputs"].items() if key.split("@")[0] in locations}
        recommendations[i] = {
            "scene_id": left_scene, "seam": f"{left['segment_id']}->{right['segment_id']}",
            "boundary_shots": boundary, "required_source_shot_ids": required, "seam_warning": warning,
            "covering_supplements": covered_by, "character_assets": chars, "location_assets": locations,
            "confirmed_references": refs,
            "recommended_modes": [
                {"mode": mode, "roles": roles,
                 "composition": "按导演指定的平视主导机位绘制纯白底空心黑线构图约束图（凡有已确认场景母版必须传入作家具结构基准，"
                                "严禁脱离场景母版纯文本盲画家具，实看须与场景母版逐件核对沙发、躺椅、桌椅与墙面地标一致）。锁定 180° 同侧轴线和屏幕左中右，"
                                "禁止以俯视替代平视左右。用对应角色的发型轮廓、身高姿态、所靠或坐卧的具体家具、"
                                "头脚与视线朝向区分身份。禁止彩色服装色块、五官和中英文标签。"
                                "跨区移位或换座按 scene_states 分段绑定对应状态图。9:16 中近景和特写只约束框内可见角色，"
                                "远处角色可留在画外，回全景核验原位。仅作方位约束，免人脸认证，禁止作为成片分镜。"}
                for mode, roles in (("scene_position_map", ["layout", "spatial_anchor"]),
                                    ("featureless_layout_anchor", ["layout", "state_reference"]))
            ],
        }
    for chain in chains:
        if len(chain) >= 3:
            ids = list(dict.fromkeys(s for i in chain for s in segments[i]["shot_ids"]))
            for edge in chain[:-1]:
                if edge in recommendations:
                    recommendations[edge]["room_chain_shot_ids"] = ids
    return {"planned_segments": segments, "recommended_seam_supplements": list(recommendations.values()),
            "segment_plan_diagnostics": plan["diagnostics"]}


def cmd_build_create_request(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    ctx = _ctx(project)
    sources = [v.strip() for v in args.sources.split(",")] if args.sources.strip() else []
    raw_roles = args.source_roles.strip()
    roles = []
    if raw_roles:
        roles = json.loads(raw_roles) if raw_roles.startswith("[") else [r.strip() for r in raw_roles.split("||")]
    elif len(sources) == 1 and asset_kind(sources[0].split("@")[0], ctx["asset_categories"]) == "location":
        roles = ["全屋空间与家具方位"]
    if not isinstance(roles, list) or len(roles) != len(sources) or not all(isinstance(r, str) and r.strip() for r in roles):
        raise ValueError("source-roles 须与 sources 一一对应并说明每张图的职责")
    if not args.target.startswith("SUP-") or not args.prompt.strip():
        raise ValueError("须指定 SUP-* 补图目标与提示词")
    confirmed = ctx["confirmed_outputs"]
    by_path = {Path(o["path"]).resolve(): key for key, o in confirmed.items()}
    bindings = []
    files = []
    for source in sources:
        binding = ctx["chosen_by_ast"].get(source, source)
        if binding in confirmed:
            local = Path(confirmed[binding]["path"]).resolve()
        else:
            local = (project / source).resolve()
            binding = by_path.get(local)
        if not local.is_relative_to(project) or not local.is_file():
            raise ValueError(f"找不到项目内参考图或已确认资产输出：{source}")
        bindings.append(binding)
        files.append(local)
    resolved = resolve_confirmed_images(project, list(dict.fromkeys(b for b in bindings if b)))
    source_assets = []
    for binding in bindings:
        output = resolved.get(binding, {})
        asset = ([binding.split("@")[0], output.get("output_kind")]
                 if output.get("requires_face_certification") else None)
        source_assets.append(asset)
    model, _ = normalize_redframe_image_model(args.model or (ctx["kickoff"].get("image_generation") or {}).get("model"))
    out = (project / args.out).resolve().relative_to(project)
    dest = (project / args.output_image).resolve().relative_to(project)
    if out.suffix.lower() != ".json" or dest.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise ValueError("须分别指定请求 JSON 与输出图片路径")
    receipt = out.with_name(out.stem + "_回执.json")
    request = {"target": args.target, "output_path": dest.as_posix(), "prompt": args.prompt,
               "source_files": [p.resolve().relative_to(project).as_posix() for p in files],
               "source_roles": roles, "source_assets": source_assets,
               "settings": {"model": model, "ratio": args.ratio, "size": args.size, "count": 1}}
    readiness = check_supplement_generation_readiness(ctx["kickoff"])
    if readiness["ready"]:
        canvas_id = _canvas_id(ctx["kickoff"]["canvas"]["target_url"])
        known = project_receipt_sources(project, canvas_id, require_canvas=True)
        nodes = {name: known[digest] for name, file in zip(request["source_files"], files)
                 if (digest := _sha256(file)) in known}
        if nodes:
            request["source_node_ids"] = nodes
    write_json(project / out, request)
    command = [sys.executable, "-m", "scripts.redframe_image_revision", "create", "--project", str(project),
               "--request", str(out), "--receipt", str(receipt), "--output", str(dest)]
    if readiness["ready"]:
        command.append("--apply")
    print(json.dumps({"request": str(out), "next_command": shlex.join(command),
                      "supplement_generation_readiness": readiness},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_outline(args: argparse.Namespace) -> int:
    ctx = _ctx(Path(args.project).resolve())
    board_refs = set()
    for ref, output in ctx["confirmed_outputs"].items():
        descriptor = f"{ref} {output.get('output_kind', '')} {Path(output['path']).name}".lower().replace("×", "x")
        if any(token in descriptor for token in ("1x4", "三视图", "四宫格")):
            board_refs.add(ref)
    scenes = []
    for sc in ctx["storyboard"].get("scenes", []):
        shots = sc.get("shots", [])
        ast_ids = sorted({a for s in shots for a in (s.get("source_asset_requirement_ids") or [])})
        scenes.append({
            "scene_id": sc["scene_id"],
            "location": sc.get("location", ""),
            "shot_ids": [s["shot_id"] for s in shots],
            "assets": [
                {
                    "asset_id": a,
                    "category": ctx["asset_categories"].get(a, ""),
                    "ref_id": ctx["chosen_by_ast"].get(a),
                    "layout": "1x4_board" if ctx["chosen_by_ast"].get(a) in board_refs else "single",
                    "needs_visual_check": bool(
                        any(sh.get("required_visuals") for sh in shots if a in (sh.get("source_asset_requirement_ids") or []))
                        or ctx["chosen_by_ast"].get(a) in board_refs
                    ),
                    "path": (
                        Path(ctx["resolved_map"][ctx["chosen_by_ast"][a]]["path"]).resolve().relative_to(ctx["project"]).as_posix()
                        if ctx["chosen_by_ast"].get(a) in ctx["resolved_map"] else None
                    ),
                }
                for a in ast_ids
            ],
        })
    manifest = load_manifest(ctx["project"])
    existing_sups = []
    for e in manifest.get("artifacts", []):
        if e.get("type") == "visual-supplement-image" and e.get("status") in {"current", "stale", "candidate"}:
            qe = e.get("quality_evidence") or {}
            existing_sups.append({
                "artifact_id": e.get("artifact_id"),
                "logical_id": e.get("logical_id"),
                "revision": e.get("revision"),
                "status": e.get("status"),
                "path": e.get("path_or_url"),
                "source_shot_ids": qe.get("source_shot_ids") or [],
                "uses": qe.get("uses") or [],
            })
    print(json.dumps({
        "must_read": build_stage_guidance(ctx["project"], "storyboard-director"),
        "storyboard": ctx["dir_entry"]["artifact_id"],
        "storyboard_sha256": ctx["dir_sha256"],
        "waiting_assets": ctx["waiting_assets"],
        "existing_supplements": existing_sups,
        "supplement_generation_readiness": check_supplement_generation_readiness(ctx["kickoff"]),
        **_preview_segments(ctx, [e for e in manifest.get("artifacts", [])
                                  if e.get("type") == "visual-supplement-image" and e.get("status") == "current"]),
        "scenes": scenes,
    }, ensure_ascii=False, indent=2))
    return 0


def _save_one_check(project: Path, ctx: dict[str, Any], inp: dict[str, Any], out_override: str | None = None) -> dict[str, Any]:
    req_id = str(inp["request_id"])
    decision = str(inp.get("decision") or "reuse_existing")
    default_status = {"request_supplement": "ready", "return_upstream": "blocked"}
    status = str(inp.get("status") or default_status.get(decision, "not_needed"))
    raw_refs = inp.get("existing_references")
    if raw_refs is None and inp.get("assets"):
        raw_refs = [{"asset_id": a, "coverage": "覆盖本镜人物/场景/道具固定外观基准"} for a in inp["assets"]]
    refs = []
    for r in raw_refs or []:
        if "path" in r and "kind" in r:
            refs.append(r)
        else:
            ast_key = str(r.get("asset_id") or r.get("ref_id") or "")
            binding = ast_key if "@" in ast_key else ctx["chosen_by_ast"].get(ast_key, "")
            info = ctx["resolved_map"].get(binding)
            if not info:
                raise SystemExit(f"未找到已确认资产输出：{ast_key}")
            rel_p = Path(str(info["path"])).resolve().relative_to(project).as_posix()
            refs.append({
                "kind": "confirmed_asset",
                "ref_id": binding,
                "path": rel_p,
                "coverage": str(r.get("coverage") or "覆盖本镜人物/场景/道具固定外观基准"),
            })
    obs = inp.get("observation")
    obs = obs.strip() if isinstance(obs, str) else ""
    upstream = inp.get("return_upstream") or {"required": False, "target": "none", "reason": ""}
    if decision == "return_upstream":
        reason = upstream.get("reason") if isinstance(upstream, dict) else None
        if not isinstance(reason, str) or not reason.strip():
            raise SystemExit("退回上游须填写非空 return_upstream.reason")
        upstream = {**upstream, "required": True, "reason": reason.strip()}
        obs = obs or reason.strip()
    if decision == "request_supplement" and not obs:
        evidence = (inp.get("gap") or {}).get("observed_evidence")
        obs = evidence.strip() if isinstance(evidence, str) else ""
    if not obs:
        raise SystemExit("须提供本轮实看的非空 observation")
    doc: dict[str, Any] = {
        "schema_version": "1.0",
        "project_id": str(ctx["storyboard"].get("project_id") or project.name),
        "request_id": req_id,
        "status": status,
        "source_storyboard": _director_binding(ctx),
        "source_shot_ids": list(inp["source_shot_ids"]),
        "visual_review": {"storyboard_sha256": ctx["dir_sha256"], "observation": obs},
        "target_state": str(inp.get("target_state") or "沿用已确认基础资产与既有状态参考，无需新增独立补图"),
        "must_appear": list(inp.get("must_appear") or ["本组镜头对应已确认人物、场景与道具特征"]),
        "must_not_appear": list(inp.get("must_not_appear") or ["未登记服饰、多余标识或跨场穿帮物件"]),
        "preserve": list(inp.get("preserve") or ["人物面部身份、服装版型与空间陈设连续性"]),
        "existing_references": refs,
        "decision": decision,
        "max_images": int(inp.get("max_images", 1 if decision == "request_supplement" else 0)),
        "return_upstream": upstream,
    }
    for extra in ("gap", "creator_mask_face_effect", "source_paths", "relationship_reference", "roles"):
        if extra in inp:
            doc[extra] = inp[extra]
    if decision == "request_supplement":
        raw_gap = doc.get("gap") if isinstance(doc.get("gap"), dict) else {}
        doc["gap"] = {
            "type": str(raw_gap.get("type") or "critical_state"),
            "observed_evidence": str(raw_gap.get("observed_evidence") or obs),
            "why_existing_is_insufficient": str(raw_gap.get("why_existing_is_insufficient") or "现有确认资产未包含该关键中间外观状态，直接进视频易导致状态失真或身份漂移"),
            "downstream_consequence": str(raw_gap.get("downstream_consequence") or "缺少该静态状态锚点将导致多镜连续状态与边界不一致"),
        }
    _check_request_binding(project, ctx, doc, doc["source_shot_ids"])
    out_rel = out_override or inp.get("output") or f"05_分镜/{req_id}_视觉补充请求.json"
    write_json(_project_path(project, out_rel), doc)
    return {"saved": out_rel, "request_id": req_id, "decision": decision, "status": status}


def cmd_save_check(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    inp = _load_json(Path(args.input).resolve())
    with project_lock(project):
        result = _save_one_check(project, _ctx(project), inp, args.output)
    print(json.dumps(result, ensure_ascii=False))
    return 0


def cmd_batch_save_checks(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    raw = _load_json(Path(args.input).resolve())
    items = raw if isinstance(raw, list) else list(raw.get("items") or [])
    with project_lock(project):
        ctx = _ctx(project)
        results = [_save_one_check(project, ctx, item) for item in items]
    print(json.dumps({"count": len(results), "saved": results}, ensure_ascii=False, indent=2))
    return 0


def cmd_capture_redframe_capability(args: argparse.Namespace) -> int:
    if __package__:
        from .core.redframe_draft_ui import open_workspace
    else:
        from core.redframe_draft_ui import open_workspace
    sys.path.insert(0, str(Path.home() / ".local/share/codex-headless-browser"))
    from headless_edge import task_browser

    project = Path(args.project).resolve()
    kickoff = load_kickoff(project) or {}
    canvas = kickoff.get("canvas") or {}
    url, pid = canvas.get("target_url"), canvas.get("target_project_id")
    if not url or not pid:
        raise SystemExit("缺少红帧 target_url 或 target_project_id")
    with open_workspace(task_browser, url, pid, canvas_file=resolve_canvas_file(canvas)) as ws:
        raw = ws.page.evaluate("""async () => {
            const r = await fetch('/api/ai/media/models', { credentials: 'include' });
            if (!r.ok) throw new Error('HTTP ' + r.status);
            return await r.json();
        }""")
    items = raw if isinstance(raw, list) else (raw.get("data") or raw.get("models") or [])
    want = str(args.model_keyword or canvas.get("model") or "Seedance 2.5").lower()
    hit = next((m for m in items if isinstance(m, dict) and m.get("type") == "video" and want in json.dumps(m, ensure_ascii=False).lower()), None)
    if not hit:
        raise SystemExit(f"未在 /api/ai/media/models 中匹配到视频模型：{want}")
    out_doc = {
        "captured_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "source_url": "https://redframe-ai.xmpaohong.com:28888/api/ai/media/models",
        "canvas_url": url,
        "model": hit,
    }
    write_json(project / args.output, out_doc)
    print(json.dumps({"saved": args.output, "modelId": hit.get("modelId"), "sha256": _sha256(project / args.output)}, ensure_ascii=False))
    return 0


def cmd_init_dialogue_evidence(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    nar_path = _project_path(project, args.narrative)
    nar = _load_json(nar_path)
    rev = str(nar.get("revision") or "R01")
    kickoff = load_kickoff(project) or {}
    if any(field in nar for field in ("dialogue_evidence_path", "dialogue_evidence_sha256", "dialogue_evidence")):
        print(json.dumps({"already_bound": True, "dialogue_evidence": nar.get("dialogue_evidence_path"),
                          "sha256": nar.get("dialogue_evidence_sha256")}, ensure_ascii=False))
        return 0
    if nar.get("dialogues") and requires_dialogue_source(kickoff):
        raise SystemExit("本项目对白须保留原始来源；请登记真实对白证据及 dialogue_evidence_path / dialogue_evidence_sha256")
    ref_text = str(args.reference or kickoff.get("decision_ref") or "project_request.json#kickoff.decision_ref")
    dlgs = []
    for d in nar.get("dialogues") or []:
        dlgs.append({
            "dialogue_id": d["dialogue_id"],
            "speaker_id": d["speaker_id"],
            "speaker_status": "verified",
            "text": d["text"],
            "source_paragraph_id": d["source_paragraph_id"],
            "source_ids": [],
            "origin": {
                "kind": "authored_addition",
                "reference": ref_text,
                "scope": str(args.scope or "原创剧情台词"),
                "author": f"creative-director-{rev}",
                "purpose": str(d.get("dramatic_purpose") or "推动本场剧情与人物关系"),
                "revision": rev,
            },
        })
    out_rel = args.output or f"02_编导/最终对白/{rev}_对白审核记录.json"
    out_path = _project_path(project, out_rel)
    if out_path == nar_path or out_path.exists():
        raise SystemExit("对白证据须另存为未占用的项目内 JSON")
    write_json(out_path, {
        "schema_version": "1.0",
        "project_id": str(nar.get("project_id") or project.name),
        "revision": rev,
        "sources": [],
        "dialogues": dlgs,
    })
    sha = _sha256(out_path)
    nar["dialogue_evidence_path"] = out_rel
    nar["dialogue_evidence_sha256"] = sha
    nar.pop("dialogue_evidence", None)
    write_json(nar_path, nar)
    print(json.dumps({"dialogue_evidence": out_rel, "sha256": sha, "count": len(dlgs)}, ensure_ascii=False))
    return 0


def _deviation_confirmation(inp, artifact, use):
    """Bind the actual human decision to the exact failed observations and their permitted use."""
    decision = inp.get("accepted_deviation")
    if decision is None:
        return None
    if not isinstance(decision, dict):
        raise SystemExit("accepted_deviation 须为用户决定对象")
    for key in ("quote", "decision_ref", "at"):
        if not isinstance(decision.get(key), str) or not decision[key].strip():
            raise SystemExit(f"接受偏差须提供真实用户原话、消息引用和时间，缺少 {key}")
    try:
        if datetime.fromisoformat(decision["at"]).utcoffset() is None:
            raise ValueError("missing UTC offset")
    except ValueError as exc:
        raise SystemExit("接受偏差的用户决定时间须含时区") from exc
    if (decision.get("artifact_id", artifact["artifact_id"]) != artifact["artifact_id"]
            or decision.get("image_sha256") != artifact["checksum"] or decision.get("use") != use):
        raise SystemExit("接受偏差须绑定本图准确字节、镜号、职责、实体及状态")
    return {
        "kind": "visual-supplement-confirmation", "scope": "artifact",
        "artifact_id": artifact["artifact_id"], "revision": artifact["revision"],
        "sha256": artifact["checksum"], "at": decision["at"], "quote": decision["quote"],
        "approval_ref": decision["decision_ref"],
        "usage": {"source_shot_ids": use["source_shot_ids"], "accepted_deviations": [decision]},
    }


def _adopt_manual_supplement(project, manifest, entry, state, confirmation):
    if __package__:
        from .core.acceptance_rules import validate_current_dependencies
        from .core.manifest_store import MANIFEST_PATH
        from .core.revision_store import _commit_json_transaction_unlocked
    else:
        from core.acceptance_rules import validate_current_dependencies
        from core.manifest_store import MANIFEST_PATH
        from core.revision_store import _commit_json_transaction_unlocked
    validate_current_dependencies(entry, manifest, state, project)
    entry.update(status="current", user_approved=True, confirmation_ref=confirmation["approval_ref"])
    state["current_artifacts"].append(entry["artifact_id"])
    state["user_confirmations"].append(confirmation)
    _commit_json_transaction_unlocked(project, {
        project / MANIFEST_PATH: manifest,
        project / "00_项目管理/project_state.json": state,
    }, reason="adopt exact user-confirmed visual supplement")


@project_locked
def _register_one_supplement(
    project: Path, ctx: dict[str, Any], inp: dict[str, Any],
    *, auth_id_override: str | None = None, chg_id_override: str | None = None, auto_accept: bool = False,
) -> dict[str, Any]:
    if __package__:
        from .core import revision_control as rc
        from .core.agent_acceptance import accept_artifact
    else:
        from core import revision_control as rc
        from core.agent_acceptance import accept_artifact
    manifest = load_manifest(project)
    current_directors = [entry for entry in manifest["artifacts"] if entry.get("logical_id") == "storyboard.package"
                         and entry.get("status") == "current"]
    if current_directors != [ctx["dir_entry"]]:
        raise SystemExit("当前导演包已变化，请重新核对 VS 请求")
    rev = str(inp.get("revision") or ctx["dir_entry"]["revision"])
    rebind_from = inp.get("rebind_from")
    prev_entry = None
    if rebind_from:
        prev_entry = next((e for e in reversed(manifest.get("artifacts", [])) if e.get("artifact_id") == rebind_from or e.get("logical_id") == rebind_from), None)
    elif inp.get("logical_id"):
        prev_entry = next((e for e in reversed(manifest.get("artifacts", [])) if e.get("logical_id") == inp["logical_id"]), None)
    if rebind_from and not prev_entry:
        raise SystemExit(f"找不到 rebind_from 补图：{rebind_from}")
    if prev_entry and prev_entry.get("type") != "visual-supplement-image":
        raise SystemExit("换绑目标必须是分镜补图")
    prev_qe = (prev_entry or {}).get("quality_evidence") or {}
    prev_use = (prev_qe.get("uses") or [{}])[0] if isinstance(prev_qe.get("uses"), list) and prev_qe.get("uses") else {}
    art_id = inp.get("artifact_id", f"{prev_entry['artifact_id']}-{rev}" if prev_entry else "")
    if not isinstance(art_id, str) or not art_id.strip():
        raise SystemExit("缺少 artifact_id（或 rebind_from）")
    img_rel = str(inp.get("image_path") or inp.get("path") or (prev_entry or {}).get("path_or_url") or "")
    img_abs = _project_path(project, img_rel)
    if not img_rel or not img_abs.is_file():
        raise SystemExit(f"补图文件不存在：{img_rel}")
    img_rel = img_abs.relative_to(project).as_posix()
    if img_abs.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise SystemExit("补图须为项目内图片文件")
    img_sha = _sha256(img_abs)
    req_rel = str(inp.get("request_path") or inp.get("request") or "")
    if not req_rel:
        raise SystemExit(f"缺少 request_path：{art_id}")
    req_abs = _project_path(project, req_rel)
    if not req_abs.is_file():
        raise SystemExit(f"补图请求文件不存在：{req_rel}")
    req_rel = req_abs.relative_to(project).as_posix()
    req_bytes = req_abs.read_bytes()
    request = json.loads(req_bytes)
    if (not isinstance(request, dict) or not isinstance(request.get("request_id"), str)
            or not request["request_id"].startswith("VS-")
            or "target" in request or "image_targets" in request):
        raise SystemExit("request_path 须指向 VS 视觉补充请求，红帧生图请求只可作为另附来源")
    observation = inp.get("observation", "")
    checks_obj = inp.get("checks", {})
    if not isinstance(observation, str) or not isinstance(checks_obj, dict):
        raise SystemExit("observation 须为实看记录，checks 须为逐项观察对象")
    for key, check in checks_obj.items():
        if (key not in IMAGE_ASPECTS or not isinstance(check, dict)
                or check.get("result") not in {"pass", "not_applicable", "unknown", "fail"}
                or any(not isinstance(check.get(k), str) or not check[k].strip() for k in ("observation", "locator"))):
            raise SystemExit(f"checks 缺少真实观察、位置或结论：{key}")
    shot_ids = inp.get("source_shot_ids", prev_qe.get("source_shot_ids", []))
    if (not isinstance(shot_ids, list) or not all(isinstance(shot, str) for shot in shot_ids)
            or len(set(shot_ids)) != len(shot_ids)):
        raise SystemExit("source_shot_ids 须为准确且唯一的镜号列表")
    _check_request_binding(project, ctx, request, shot_ids)
    if request["decision"] != "request_supplement" or request["status"] not in {"ready", "confirmed"}:
        raise SystemExit("仅可登记已就绪、确有补图缺口的 VS 请求")
    explicit_decision = inp.get("accepted_deviation")
    if isinstance(explicit_decision, dict):
        decision_use = explicit_decision.get("use")
        if not isinstance(decision_use, dict):
            raise SystemExit("接受偏差须登记准确 use 对象")
        entity_ids = inp.get("entity_ids", decision_use.get("entity_ids"))
        roles = inp.get("roles", decision_use.get("roles"))
        state_id = inp.get("state_id", decision_use.get("state_id"))
    else:
        entity_ids = inp.get("entity_ids", prev_use.get("entity_ids", ["AST-001"]))
        roles = inp.get("roles", request.get("roles", prev_use.get("roles", ["state_reference"])))
        state_id = inp.get("state_id", prev_use.get("state_id"))
    if any(not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values)
           or len(set(values)) != len(values) for values in (entity_ids, roles)):
        raise SystemExit("entity_ids 和 roles 须列明准确且唯一的用途")
    if not roles:
        raise SystemExit("roles 至少须列一个准确用途")
    use = {"source_shot_ids": sorted(shot_ids), "roles": sorted(roles), "entity_ids": sorted(entity_ids), "state_id": state_id}
    logical_id = str(inp.get("logical_id") or (prev_entry or {}).get("logical_id")
                     or f"visual.supplement.{art_id.lower().replace('-', '_')}")
    pstate = load_project_state(project)
    existing = next((e for e in manifest["artifacts"] if e.get("artifact_id") == art_id), None)
    req_sha = hashlib.sha256(req_bytes).hexdigest()
    if existing and existing.get("status") == "current":
        previous_evidence = existing.get("quality_evidence") or {}
        if (existing.get("logical_id") == logical_id and existing.get("type") == "visual-supplement-image"
                and existing.get("revision") == rev and existing.get("checksum") == img_sha
                and _project_path(project, existing["path_or_url"]) == img_abs
                and art_id in pstate["current_artifacts"] and artifact_is_adopted(existing, pstate, project)
                and use in previous_evidence.get("uses", [])
                and {"path": req_rel, "sha256": req_sha} in previous_evidence.get("source_files", [])):
            return {"registered": art_id, "logical_id": logical_id, "accepted": True, "already_current": True}
    reuse = False
    if (rebind_from and not checks_obj and prev_entry.get("checksum") == img_sha
            and prev_qe.get("image_sha256") == img_sha):
        try:
            validate_image_evidence(project, img_abs, prev_qe, shot_ids, reference=use, allow_narrower_use=True)
        except ValueError:
            pass  # Changed source bytes or incomplete upstream receipt require fresh observations.
        else:
            reuse = True
            checks_obj = prev_qe["checks"]
            observation = f"复用同字节上游核验 {prev_entry['artifact_id']}：{prev_qe.get('observation') or prev_qe['view']['locator']}。{observation}".strip()
    if not observation.strip():
        raise SystemExit("新图或未绑定有效同字节核验记录，须提供实看 observation")
    complete = set(checks_obj) == set(IMAGE_ASPECTS) and all(
        c["result"] in {"pass", "not_applicable"} for c in checks_obj.values())
    manual = inp.get("accepted_deviation") is not None
    if manual and (auto_accept or inp.get("auto_accept")):
        raise SystemExit("用户接受具体偏差走人工确认，不能同时使用 --auto-accept")
    if (auto_accept or inp.get("auto_accept")) and not complete:
        raise SystemExit("自动采用需要七项明确的 checks 观察与结论")
    if existing and (existing.get("logical_id") != logical_id or existing.get("type") != "visual-supplement-image"
                     or existing.get("status") != "candidate" or existing.get("user_approved")
                     or existing.get("agent_acceptance") or existing.get("revision_managed")):
        raise SystemExit(f"artifact_id 已被占用，请为新补图指定新编号：{art_id}")
    active = rc.show_change(project).get("active_change")
    chg_id = chg_id_override or inp.get("change_id")
    same_target = bool(active and [t.get("logical_id") for t in active["targets"]] == [logical_id])
    if chg_id and not (same_target and chg_id == active["change_id"]):
        raise SystemExit("指定的变更单与当前补图目标不一致，请先处理当前活动变更单")
    if active and not same_target:
        # Even an independent registration changes the manifest hash pinned by this change.
        raise SystemExit(f"请先处理当前活动变更单 {active['change_id']}，再登记 {logical_id}")
    if same_target and not any(
        entry.get("artifact_id") == active["targets"][0].get("artifact_id")
        and entry.get("logical_id") == logical_id and entry.get("type") == "visual-supplement-image"
        for entry in manifest["artifacts"]
    ):
        raise SystemExit("当前活动变更单的基线产物不是本补图，请先处理当前活动变更单")
    if same_target and active["status"] == "awaiting_candidate":
        chg_id = active["change_id"]
    elif same_target:
        raise SystemExit(f"请先处理当前活动变更单 {active['change_id']}（{active['status']}）")
    active_wf_ids = [
        str(g["id"]) for g in (pstate.get("workflow_authorizations") or [])
        if isinstance(g, dict) and g.get("status") == "active" and "storyboard-director" in (g.get("skills") or []) and g.get("id")
    ]
    auth_id = str(
        auth_id_override
        or inp.get("authorization_id")
        or ((active.get("workflow_authorization") or {}).get("id") if same_target else None)
        or ((ctx.get("kickoff") or {}).get("workflow_authorization") or {}).get("id")
        or (active_wf_ids[-1] if active_wf_ids else "FLOW-R01")
    )
    has_adopted_prev = any(
        e.get("logical_id") == logical_id and (e.get("status") in {"current", "stale", "superseded"} or e.get("user_approved") or e.get("agent_acceptance"))
        for e in manifest.get("artifacts", [])
    )
    if (chg_id or has_adopted_prev) and existing:
        raise SystemExit(f"变更单的候选 artifact_id 已存在：{art_id}")
    src_files = [
        {"path": req_rel, "sha256": req_sha},
        {"path": str(ctx["dir_entry"]["path_or_url"]), "sha256": ctx["dir_sha256"]},
    ]
    for extra_src in inp.get("extra_source_paths") or []:
        ep = _project_path(project, extra_src)
        if ep.is_file():
            src_files.append({"path": str(extra_src), "sha256": _sha256(ep)})
    now_iso = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    qe = {
        "status": "pass" if complete else "fail" if any(c["result"] == "fail" for c in checks_obj.values()) else "unknown",
        "observation": observation,
        "observer": prev_qe["observer"] if reuse else str(inp.get("observer") or "storyboard-director"),
        "checked_at": prev_qe["checked_at"] if reuse else now_iso,
        "image_sha256": img_sha, "source_files": src_files, "source_shot_ids": shot_ids,
        "uses": [use],
        "view": prev_qe["view"] if reuse else {"resolution": "original", "locator": img_rel}, "checks": checks_obj,
    }
    candidate = {
        "artifact_id": art_id, "logical_id": logical_id, "type": "visual-supplement-image", "path_or_url": img_rel,
        "revision": rev, "depends_on": ["storyboard.package", "visual.asset.manifest"],
        "checksum": img_sha, "user_approved": False, "quality_evidence": qe,
    }
    confirmation = _deviation_confirmation(inp, candidate, use)
    if confirmation:
        if complete or active and active.get("workflow_authorization"):
            raise SystemExit("接受具体偏差须有真实失败观察，且只能用于人工采用的独立分镜图")
        try:
            with Image.open(img_abs) as image:
                image.verify()
        except (OSError, ValueError) as exc:
            raise SystemExit("接受偏差须绑定可读取的真实成图") from exc
        preview_state = {**pstate, "user_confirmations": [*pstate.get("user_confirmations", []), confirmation]}
        result = validate_image_evidence(project, img_abs, qe, shot_ids, reference=use,
                                         artifact=candidate, state=preview_state)
        if not result["accepted_deviations"]:
            raise SystemExit("用户决定未接受当前逐项观察中的具体问题")
    sc_rel = str(inp.get("self_check_output") or f"00_项目管理/分镜补图{art_id}自查.json")
    sc_abs = _project_path(project, sc_rel)
    reserved = {project_path(project, entry["path_or_url"]) for entry in manifest["artifacts"]
                if entry.get("path_or_url") and "://" not in entry["path_or_url"]}
    reserved.update(project / "00_项目管理" / name for name in ("artifact_manifest.json", "project_state.json",
                                                              "project_request.json", "change_control.json"))
    if sc_abs.suffix.lower() != ".json" or sc_abs in reserved or sc_abs in {img_abs, req_abs}:
        raise SystemExit("自查须使用独立的项目内 JSON")
    if has_adopted_prev and not chg_id:
        chg_id = f"CHG-{art_id}"
        rc.open_change(
            project, change_id=chg_id, tier="T1", logical_ids=[logical_id],
            reason=str(inp.get("reason") or f"重绑或更新分镜补图 {art_id} 至 {ctx['dir_entry']['artifact_id']}"),
            authorization_id=None if confirmation else auth_id,
        )
        if confirmation:
            rc.confirm_impact(project, change_id=chg_id, approval_ref=confirmation["approval_ref"])
    if chg_id:
        rc.record_candidate(
            project, change_id=chg_id, artifact_id=art_id, logical_id=logical_id,
            artifact_type="visual-supplement-image", candidate_path=img_rel, revision=rev,
            depends_on=candidate["depends_on"], artifact_metadata={"quality_evidence": qe}, expected_checksum=img_sha,
        )
    else:
        if existing:
            if __package__:
                from .core.artifacts import save_manifest
            else:
                from core.artifacts import save_manifest
            manifest["artifacts"] = [e for e in manifest["artifacts"] if e.get("artifact_id") != art_id]
            save_manifest(project, manifest)
        register_workspace_artifact(project, candidate)
    manifest = load_manifest(project)
    entry = next(e for e in manifest["artifacts"] if e["artifact_id"] == art_id)
    prof_path = Path(__file__).resolve().parent.parent / "skills/storyboard-director/review-profile.json"
    prof = _load_json(prof_path)
    sc_doc = {
        "schema_version": "1.0", "kind": "agent-self-check", "scope": "artifact", "verdict": "pass" if complete else "unknown",
        "authorization_id": auth_id, "agent_id": "storyboard-director", "checked_at": now_iso,
        "review_profile_sha256": _sha256(prof_path), **acceptance_binding(project, entry),
        "usage": {"source_shot_ids": shot_ids},
        "checks": [
            {"id": str(c["id"]), "requirement": str(c.get("text") or ""), "result": "pass" if complete else "unknown", "observation": observation, "locator": f"{img_rel} + {req_rel}"}
            for c in prof.get("production_artifact_checks", [])
        ],
    }
    write_json(sc_abs, sc_doc)
    chg_flag = f" --change-id '{chg_id}'" if chg_id else ""
    out_res: dict[str, Any] = {
        "registered": art_id, "change_id": chg_id, "logical_id": logical_id, "self_check": sc_rel,
        "accept_command": f".venv/bin/python scripts/stage_context_cli.py accept-artifact --project '{project}' --artifact-id '{art_id}'{chg_flag} --self-check-json '{sc_rel}'",
    }
    if confirmation:
        if chg_id:
            if rc.show_change(project)["active_change"]["status"] == "awaiting_review":
                rc.record_review(project, change_id=chg_id, verdict="approved", report_ref=confirmation["approval_ref"])
            rc.confirm_candidate(project, change_id=chg_id, approval_ref=confirmation["approval_ref"],
                                 usage=confirmation["usage"])
            rc.commit_change(project, change_id=chg_id)
        else:
            _adopt_manual_supplement(project, manifest, entry, pstate, confirmation)
        out_res.update(accepted=True, user_accepted_deviations=result["accepted_deviations"], visual_quality_verified=False)
        out_res.pop("accept_command")
    elif auto_accept or bool(inp.get("auto_accept")):
        adopted = accept_artifact(argparse.Namespace(project=str(project), artifact_id=art_id, self_check_json=sc_rel, change_id=chg_id, preflight_json=None))
        out_res["accepted"] = adopted.get("ok", True)
    return out_res


def cmd_register_supplement(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    ctx = _ctx(project)
    inp = _load_json(Path(args.input).resolve())
    if args.accepted_deviation_json:
        inp["accepted_deviation"] = _load_json(Path(args.accepted_deviation_json).resolve())
    res = _register_one_supplement(project, ctx, inp, auth_id_override=args.authorization_id, chg_id_override=args.change_id, auto_accept=args.auto_accept)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_batch_register_supplements(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    ctx = _ctx(project)
    raw = _load_json(Path(args.input).resolve())
    items = raw if isinstance(raw, list) else list(raw.get("items") or [])
    if args.accepted_deviation_json:
        decisions = _load_json(Path(args.accepted_deviation_json).resolve())
        decisions = decisions if isinstance(decisions, list) else [decisions]
        by_id = {decision["artifact_id"]: decision for decision in decisions}
        if len(by_id) != len(decisions) or not by_id.keys() <= {item.get("artifact_id") for item in items}:
            raise SystemExit("接受偏差批次须为每条决定指定唯一的本批 artifact_id")
        for item in items:
            if item.get("artifact_id") in by_id:
                item["accepted_deviation"] = by_id[item["artifact_id"]]
    results = [
        _register_one_supplement(project, ctx, item, auth_id_override=args.authorization_id, auto_accept=args.auto_accept)
        for item in items
    ]
    print(json.dumps({"count": len(results), "results": results}, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("outline", help="输出各场镜号及已确认资产精确绑定路径")
    p1.add_argument("--project", required=True)
    p1.set_defaults(func=cmd_outline)

    create = sub.add_parser("build-create-request", help="按确认参考构建红帧单张补图请求")
    for name in ("project", "target", "output-image", "prompt", "out"):
        create.add_argument("--" + name, required=True)
    create.add_argument("--sources", default="")
    create.add_argument("--source-roles", default="")
    create.add_argument("--ratio", default="9:16")
    create.add_argument("--size", default="2K")
    create.add_argument("--model")
    create.set_defaults(func=cmd_build_create_request)

    p2 = sub.add_parser("save-check", help="自动补齐来源哈希与资产路径并校验保存 VS-*.json")
    p2.add_argument("--project", required=True)
    p2.add_argument("--input", required=True)
    p2.add_argument("--output")
    p2.set_defaults(func=cmd_save_check)

    p2b = sub.add_parser("batch-save-checks", help="一键批量保存多条 VS-*.json 视觉核对记录")
    p2b.add_argument("--project", required=True)
    p2b.add_argument("--input", required=True, help="JSON 数组或 {'items': [...]}")
    p2b.set_defaults(func=cmd_batch_save_checks)

    p3 = sub.add_parser("capture-redframe-capability", help="一键抓取红帧原生视频模型能力证据 JSON")
    p3.add_argument("--project", required=True)
    p3.add_argument("--output", default="06_视频/红帧Seedance25原生模型能力取证.json")
    p3.add_argument("--model-keyword", default="Seedance 2.5")
    p3.set_defaults(func=cmd_capture_redframe_capability)

    p4 = sub.add_parser("init-dialogue-evidence", help="为原创叙事包一键生成并回绑对白审核记录 JSON")
    p4.add_argument("--project", required=True)
    p4.add_argument("--narrative", required=True)
    p4.add_argument("--output")
    p4.add_argument("--reference")
    p4.add_argument("--scope")
    p4.set_defaults(func=cmd_init_dialogue_evidence)

    p5 = sub.add_parser("register-supplement", help="登记已实看的补图候选并生成自查报告与采用命令（支持活动变更案与一键采用）")
    p5.add_argument("--project", required=True)
    p5.add_argument("--input", required=True)
    p5.add_argument("--change-id", help="可选：绑定活动变更案编号（省略时自动检测或创建）")
    p5.add_argument("--authorization-id", help="可选：工作流授权 ID")
    p5.add_argument("--auto-accept", action="store_true", help="一键完成自查与 accept-artifact 正式采用")
    p5.add_argument("--accepted-deviation-json", help="用户接受准确分镜图具体偏差及限定用途的决定文件")
    p5.set_defaults(func=cmd_register_supplement)

    p5b = sub.add_parser("batch-register-supplements", help="一键批量重绑/登记新旧补图并支持自动开变更单与正式采用")
    p5b.add_argument("--project", required=True)
    p5b.add_argument("--input", required=True, help="JSON 数组或 {'items': [...]}")
    p5b.add_argument("--authorization-id", help="可选：工作流授权 ID")
    p5b.add_argument("--auto-accept", action="store_true", help="一键完成全部条目的变更单、自查与 accept-artifact 正式采用")
    p5b.add_argument("--accepted-deviation-json", help="本批各独立分镜图的用户决定，逐项指定 artifact_id")
    p5b.set_defaults(func=cmd_batch_register_supplements)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
