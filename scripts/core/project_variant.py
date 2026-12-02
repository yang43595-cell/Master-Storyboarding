"""Preview and fork finalized projects using their current artifact manifest."""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import os
import re
import shutil

from .acceptance_rules import VARIANT, artifact_is_adopted
from .asset_refs import confirmed_images
from .draft_delivery import DELIVERY_RECEIPT
from .io import TRANSACTION_ROOT, read_json, sha256_file, sha256_json, utc_now, write_json, write_text
from .manifest_store import project_path
from .project_kickoff import REQUEST_PATH, canvas_target_identity, resolve_canvas_file, validate_kickoff
from .project_state import load_project_state, reconcile_current_artifacts, render_project_state_markdown
from .prompt_body import source_review_segments, source_shot_ids
from .recreation_segments import PLAN, PROMPTS
from .redframe_workspace import _canvas_id
from .quality_rules import is_featureless_layout_material
from .revision_store import CONTROL_RELATIVE, require_production

MANIFEST = Path("00_项目管理/artifact_manifest.json")
SEED_RECEIPT = Path("00_项目管理/variant_canvas_seed.json")
SEED_INTENT = SEED_RECEIPT.with_name("variant_canvas_seed_intent.json")
RECREATION_GROUPS = Path("06_视频/红帧分组稿_1比1.json")
EXCLUDED = ("06_视频/片段", "06_视频/草稿回读", "99_历史与废弃", DELIVERY_RECEIPT.as_posix(),
            SEED_RECEIPT.as_posix(), SEED_INTENT.as_posix(), TRANSACTION_ROOT.as_posix(), VARIANT.as_posix())


def seed_receipt_matches(project, canvas):
    try:
        receipt = read_json(project / SEED_RECEIPT)
        target = canvas_target_identity(canvas)
    except (KeyError, OSError, ValueError):
        return False
    modern_fields = {"target_url", "target_project_id", "target_expected_sha256"}
    return (isinstance(receipt, dict) and receipt.get("dry_run") is False
            and receipt.get("canvasId") == _canvas_id(target["target_url"])
            and receipt.get("canvas_file") == target["canvas_file"]
            and (modern_fields.isdisjoint(receipt) or (
                receipt.get("target_url") == target["target_url"]
                and receipt.get("target_project_id") == target["target_project_id"]
                and receipt.get("target_expected_sha256") == receipt.get("target_sha256")))
            and isinstance(receipt.get("target_sha256"), str)
            and re.fullmatch(r"[a-f0-9]{64}", receipt["target_sha256"]) is not None)


def prune_canvas_for_variant(graph) -> tuple[dict, dict]:
    pruned = deepcopy(graph)
    nodes = pruned["nodes"]
    edges = pruned["edges"]
    groups_with_children = {
        n.get("parentNode") for n in nodes if isinstance(n, dict) and n.get("parentNode")
    }
    removed = [n["id"] for n in nodes if n["type"] in {"remote-videoNode", "remote-videoGenerationNode"}]
    removed_ids = set(removed)
    kept = [n for n in nodes if n["id"] not in removed_ids]
    surviving_parents = {
        n.get("parentNode") for n in kept if isinstance(n, dict) and n.get("parentNode")
    }
    empty_groups = {
        n["id"] for n in kept
        if n.get("type") == "canvasGroup" and (n["id"] in groups_with_children) and (n["id"] not in surviving_parents)
    }
    if empty_groups:
        removed.extend(n["id"] for n in kept if n["id"] in empty_groups)
        removed_ids |= empty_groups
        kept = [n for n in kept if n["id"] not in empty_groups]
    pruned["nodes"] = kept
    pruned["edges"] = [e for e in edges if e["source"] not in removed_ids and e["target"] not in removed_ids]
    stats = dict(before_nodes=len(nodes), after_nodes=len(kept), before_edges=len(edges),
                 after_edges=len(pruned["edges"]), removed_node_ids=removed,
                 before_by_type=dict(Counter(n["type"] for n in nodes)),
                 after_by_type=dict(Counter(n["type"] for n in kept)),
                 face_certified_nodes=sum(bool((n.get("data") or {}).get("faceCertification")) for n in kept))
    return pruned, stats


def _ids(mapping, key, known):
    values = mapping.get(key)
    if not isinstance(values, list) or any(not isinstance(v, str) or v not in known for v in values):
        raise ValueError(f"{key} 必须是源项目中已存在的 ID 数组")
    return values


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for child in value.values() if isinstance(value, dict) else value:
            yield from _strings(child)


def _matches_segment(segment, pattern, dialogue_ids):
    values = list(_strings(segment))
    return bool((pattern and any(pattern.search(value) for value in values))
                or not dialogue_ids.isdisjoint(values))


def _recreation_impact(video, plan, groups, pattern, dialogue_ids, asset_paragraphs):
    prompts = {row["id"]: row for row in video.get("segments", [])}
    plan_segments = {row["id"]: row for row in plan.get("segments", [])}
    segments = {}
    for ident in dict.fromkeys([*plan_segments, *prompts]):
        planned = plan_segments.get(ident, {})
        names = [planned.get("motion"), *planned.get("technique_refs", []), *planned.get("appearance", [])]
        references = [plan.get("references", {}).get(name) for name in names if name]
        redo = (_matches_segment([planned, prompts.get(ident), references], pattern, dialogue_ids)
                or not asset_paragraphs.isdisjoint(planned.get("paragraph_ids", [])))
        segments[ident] = "redo" if redo else "reuse" if ident in prompts and planned else "review"
    group_impact = {}
    for group in groups.get("groups", []):
        states = {segments.get(ident, "review") for ident in group.get("source_segment_ids", [])}
        direct = _matches_segment(group, pattern, dialogue_ids)
        if direct and "redo" not in states:
            # A material may be present only in the group snapshot. Hold its
            # exact source prompts until the material-to-segment link is checked.
            for ident in group.get("source_segment_ids", []):
                if segments.get(ident) == "reuse":
                    segments[ident] = "review"
        group_impact[group["id"]] = ("redo" if direct or "redo" in states
                                     else "reuse" if states == {"reuse"} else "review")
    return segments, group_impact


def compute_impact(mapping, narrative, storyboard, video, requests, supplements, canvas_file="画布2.json",
                   *, recreation_plan=None, recreation_groups=None, request_hashes=None):
    if not isinstance(mapping, dict) or mapping.get("schema_version") != "1.0":
        raise ValueError("mapping.schema_version 须为 1.0")
    if not isinstance(mapping.get("label"), str) or not mapping["label"].strip() or not isinstance(mapping.get("notes"), str):
        raise ValueError("mapping 须有 label 和 notes")
    replacements = mapping.get("replacements")
    if not isinstance(replacements, list):
        raise ValueError("replacements 须为数组")
    asset_ids = {a["asset_id"] for a in narrative["asset_requirements"]}
    assets = {}
    for row in replacements:
        if not isinstance(row, dict) or not isinstance(row.get("asset_id"), str) or row["asset_id"] not in asset_ids:
            raise ValueError("未知的替换 asset_id")
        if row["asset_id"] in assets or row.get("kind") not in ("character", "wardrobe", "scene", "prop"):
            raise ValueError("资产重复或 kind 不合法")
        if not isinstance(row.get("direction"), str) or not row["direction"].strip():
            raise ValueError("替换资产须有 direction")
        tasks = ["1×4 角色设定拼板", "人脸认证"] if row["kind"] == "character" else []
        assets[row["asset_id"]] = {**row, "tasks": tasks}

    shots = [shot for scene in (storyboard or {}).get("scenes", []) for shot in scene["shots"]]
    dialogue = {line["dialogue_id"] for shot in shots for line in (shot.get("audio") or {}).get("dialogue", [])}
    dialogue.update(line["dialogue_id"] for line in narrative.get("dialogues", []))
    dialogue_ids = _ids(mapping, "dialogue_ids", dialogue)
    reframes = _ids(mapping, "reframe_shot_ids", {s["shot_id"] for s in shots})
    affected = {}
    for shot in shots:
        reasons = [a for a in shot.get("source_asset_requirement_ids", []) if a in assets]
        reasons.extend(line["dialogue_id"] for line in (shot.get("audio") or {}).get("dialogue", [])
                       if line["dialogue_id"] in dialogue_ids)
        if shot["shot_id"] in reframes:
            reasons.append("reframe")
        if reasons:
            affected[shot["shot_id"]] = reasons

    pattern = None
    if assets:
        alternatives = "|".join(map(re.escape, assets))
        pattern = re.compile(rf"(?<![A-Za-z0-9-])(?:{alternatives})(?![A-Za-z0-9-])")
    if recreation_plan is None:
        segments = {
            segment["segment_id"]: (
                "redo" if not affected.keys().isdisjoint(source_shot_ids(segment))
                or _matches_segment(segment, pattern, set(dialogue_ids)) else "reuse"
            )
            for segment in source_review_segments(video)
        }
        group_impact = {}
    else:
        asset_paragraphs = {ident for requirement in narrative["asset_requirements"]
                            if requirement["asset_id"] in assets
                            for ident in requirement.get("source_paragraph_ids", [])}
        segments, group_impact = _recreation_impact(
            video, recreation_plan, recreation_groups or {}, pattern, set(dialogue_ids), asset_paragraphs)

    by_request = defaultdict(list)
    by_base_id = {}
    evidenced = set()
    for artifact in supplements:
        suffix = "-" + artifact["revision"]
        by_base_id[artifact["artifact_id"].removesuffix(suffix)] = artifact["artifact_id"]
        evidence_sources = (artifact.get("quality_evidence") or {}).get("source_files") or []
        for source in evidence_sources:
            if not isinstance(source, dict):
                continue
            path = source.get("path")
            if path in requests and (request_hashes is None or source.get("sha256") == request_hashes[path]):
                by_request[path].append(artifact["artifact_id"])
                evidenced.add(artifact["artifact_id"])
    classifications = {}
    request_results = {}
    for path, request in requests.items():
        ident = request["request_id"]
        base_id = ident.replace("VS-", "SUP-", 1)
        linked = by_request[path] or [by_base_id.get(base_id, base_id)]
        direct = pattern and any(pattern.search(ref["ref_id"]) for ref in request["existing_references"])
        overlap = bool(affected.keys() & request["source_shot_ids"])
        for artifact_id in linked:
            if direct and not is_featureless_layout_material({"artifact_id": artifact_id}):
                status = "redo"
            else:
                status = "review" if direct or overlap else "reuse"
            # A supplement can have multiple source requests and vice versa.
            for results, key in ((classifications, artifact_id), (request_results, ident)):
                if results.get(key) != "redo" and (status != "reuse" or key not in results):
                    results[key] = status
    for artifact in supplements:
        ident = artifact["artifact_id"]
        if ident not in evidenced:
            classifications[ident] = "review"
        else:
            classifications.setdefault(ident, "reuse")

    hints = []
    if dialogue_ids:
        hints.append(["creative-director", "open-change，局部修订后确认", dialogue_ids])
    if reframes:
        hints.append(["storyboard-planner", "put-scene", reframes])
    if assets:
        hints.append(["asset-image-assistant", "制作新资产", list(assets)])
    images = [k for k, v in classifications.items() if v != "reuse"]
    if images:
        hints.append(["storyboard-director", "重做或复核补图", images])
    stage = (["voiceover-to-video-script", f"put-segment，随后写入 {canvas_file}"]
             if recreation_plan is None else
             ["depth-guided-recreation", f"put-prompt / build-groups，随后写入 {canvas_file}"])
    hints.append([*stage, [k for k, v in segments.items() if v != "reuse"]])
    return dict(affected_shots=affected, segments=segments, supplements=classifications,
                requests=request_results, assets_to_redo=list(assets.values()), ordered_stage_hints=hints,
                **({"recreation_groups": group_impact} if recreation_plan is not None else {}))


def _ignore(source, folder, names):
    relative = Path(folder).relative_to(source)
    return {name for name in names if name.endswith(".lock") or (relative / name).as_posix() in EXCLUDED}


def _copy_stats(source, folder, ancestors):
    """Follow file and directory links as copytree does, detecting recursive links."""
    actual = folder.resolve(strict=True)
    if actual in ancestors:
        raise ValueError(f"复制范围含循环目录链接：{folder}")
    children = list(folder.iterdir())
    excluded = _ignore(source, folder, [p.name for p in children])
    files = size = 0
    for path in children:
        if path.name in excluded:
            continue
        if path.is_dir():
            n, total = _copy_stats(source, path, ancestors | {actual})
            files += n
            size += total
        else:
            files += 1
            size += path.stat().st_size
    return files, size


def _checked_json(source, relative, expected=None):
    path = project_path(source, relative)
    if not path.is_relative_to(source):
        raise ValueError(f"变体来源不在项目目录内：{relative}")
    raw = path.read_bytes()
    checksum = hashlib.sha256(raw).hexdigest()
    if expected is not None and checksum != expected:
        raise ValueError(f"现行产物与登记校验值不一致：{relative}")
    return json.loads(raw), checksum


def _recreation_sources(source, narrative):
    receipt_path = source / DELIVERY_RECEIPT
    delivery = read_json(receipt_path).get("recreation", {}) if receipt_path.is_file() else {}
    groups_path = delivery.get("group_path") or RECREATION_GROUPS.as_posix()
    plan, plan_sha = _checked_json(source, PLAN)
    prompts, prompts_sha = _checked_json(source, PROMPTS)
    groups, groups_sha = _checked_json(source, groups_path, delivery.get("group_sha256"))
    for doc in (plan, prompts, groups):
        if (doc.get("narrative_id"), doc.get("narrative_sha256")) != (
                narrative["artifact_id"], narrative["checksum"]):
            raise ValueError("复刻分段、源提示词或分组稿与现行编导稿不一致")
    if (prompts.get("plan_sha256") != plan_sha
            or groups.get("plan_path") != PLAN.as_posix() or groups.get("plan_sha256") != plan_sha
            or groups.get("source_prompt_path") != PROMPTS.as_posix()
            or groups.get("source_prompt_sha256") != prompts_sha):
        raise ValueError("复刻分组稿与现行源提示词或分段字节不一致")
    sources = {PLAN.as_posix(): plan_sha, PROMPTS.as_posix(): prompts_sha, groups_path: groups_sha}
    return prompts, plan, groups, sources


def preview_variant(source, mapping, *, canvas_file="画布2.json"):
    source = Path(source).resolve(strict=True)
    require_production(source)
    manifest_bytes = (source / MANIFEST).read_bytes()
    manifest = json.loads(manifest_bytes)
    current = [a for a in manifest["artifacts"] if a["status"] == "current"]
    kickoff = read_json(source / REQUEST_PATH)["kickoff"]
    def package(lid):
        matches = [entry for entry in current if entry["logical_id"] == lid]
        if len(matches) != 1:
            raise ValueError(f"缺少唯一现行产物 {lid}")
        entry, = matches
        return entry, _checked_json(source, entry["path_or_url"], entry["checksum"])[0]

    narrative_entry, narrative = package("narrative.package")
    recreation = kickoff["creation"]["workflow"] == "depth-guided-recreation"
    if recreation:
        video, plan, groups, source_files = _recreation_sources(source, narrative_entry)
        storyboard = None
    else:
        _, storyboard = package("storyboard.package")
        _, video = package("video.prompt")
        plan, groups, source_files = None, None, {}

    origin = kickoff["canvas"]
    source_canvas = {k: origin[k] for k in ("target_url", "target_project_id")}
    source_canvas["canvas_file"] = resolve_canvas_file(origin)
    canvas = {**origin, "canvas_file": canvas_file, "variant_of_canvas": source_canvas, "variant_canvas_confirmed": False}
    validate_kickoff({**kickoff, "canvas": canvas})
    request_files = {p.relative_to(source).as_posix(): _checked_json(source, p)
                     for p in sorted((source / "05_分镜").glob("VS-*_视觉补充请求.json"))}
    requests = {path: row[0] for path, row in request_files.items()}
    request_hashes = {path: row[1] for path, row in request_files.items()}
    supplements = [a for a in current if a["type"] == "visual-supplement-image"]
    impact = compute_impact(mapping, narrative, storyboard, video, requests, supplements, canvas_file,
                            recreation_plan=plan, recreation_groups=groups, request_hashes=request_hashes)
    count, size = _copy_stats(source, source, set())
    paths = [Path(s) for s in _strings(video) if os.path.isabs(s)]
    return dict(source_project=str(source), source_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
                current_artifacts=[dict(id=a["artifact_id"], logical_id=a["logical_id"], revision=a["revision"],
                                        checksum=a["checksum"], entry_sha256=sha256_json(a)) for a in current],
                source_recreation_files=source_files,
                warnings=[] if str(origin.get("canvas_title", "")).startswith("定稿") else ["源画布标题未以定稿开头"],
                copy_stats=dict(files=count, bytes=size, excluded=["*.lock", *EXCLUDED]),
                absolute_path_references=len(paths), source_absolute_path_references=sum(p.is_relative_to(source) for p in paths),
                impact=impact, canvas=canvas)


def _artifact_pending(entry, mapping, impact):
    kind = entry.get("logical_id")
    if entry.get("type") == "visual-supplement-image":
        status = impact["supplements"].get(entry["artifact_id"], "review")
        return {"status": status} if status != "reuse" else {}
    if kind == "narrative.package" and mapping["dialogue_ids"]:
        return {"status": "redo", "dialogue_ids": mapping["dialogue_ids"]}
    if kind == "storyboard.package" and impact["affected_shots"]:
        return {"status": "redo", "shot_ids": list(impact["affected_shots"])}
    if kind == "video.prompt":
        segments = {ident: status for ident, status in impact["segments"].items() if status != "reuse"}
        if segments:
            return {"status": "redo" if "redo" in segments.values() else "review", "segments": segments}
    return {}


def _pending_recreation_prompts(dest, segments):
    path = dest / PROMPTS
    doc = read_json(path)
    pending = [ident for ident, status in segments.items() if status != "reuse"]
    if not pending:
        return
    previous = dict(doc.get("pending_previous_prompts", {}))
    active = []
    for row in doc["segments"]:
        ident = row["id"]
        if ident in pending:
            previous[ident] = {**row, "narrative_id": doc["narrative_id"],
                               "narrative_sha256": doc["narrative_sha256"]}
        else:
            active.append(row)
    doc.update(segments=active, pending_segments=list(dict.fromkeys([*doc.get("pending_segments", []), *pending])),
               pending_previous_prompts=previous)
    write_json(path, doc)


def _reset_fork_state(source, dest, record, manifest):
    state = load_project_state(dest)
    source_closure = {"project_status": state["project_status"], "finalization": state["finalization"],
                      "final_edit_confirmations": [r for r in state["user_confirmations"]
                                                   if r.get("kind") == "final-edit-confirmation"]}
    record["source_closure"] = source_closure
    pending, inherited = {}, {}
    for entry in manifest["artifacts"]:
        if entry.get("status") != "current":
            continue
        ident = entry["artifact_id"]
        scope = _artifact_pending(entry, record["mapping"], record["impact_at_fork"])
        if scope:
            scope["source_adopted"] = artifact_is_adopted(entry, state, source)
            pending[ident] = scope
            entry.update(status="stale", variant_pending=scope)
        elif entry.get("agent_acceptance") and artifact_is_adopted(entry, state, source):
            authorization_id = entry["agent_acceptance"]["authorization_id"]
            grant = next((a for a in state["workflow_authorizations"] if a["id"] == authorization_id), None)
            if grant is not None:
                inherited[ident] = {"authorization": grant}
    asset_ids = [item["asset_id"] for item in record["impact_at_fork"]["assets_to_redo"]]
    assets = confirmed_images(source, requests=asset_ids) if asset_ids else {}
    record.update(pending_artifacts=pending, inherited_agent_authorizations=inherited,
                  pending_asset_output_hashes={
                      ident: sorted({output["sha256"] for output in
                                     [*image["outputs"], *image["unavailable_outputs"]]})
                      for ident, image in assets.items()
                  })
    next_stage = next((hint[0] for hint in record["impact_at_fork"]["ordered_stage_hints"] if hint[2]), "")
    state = reconcile_current_artifacts({
        **state, "project_status": "active", "finalization": None, "workflow_authorizations": [],
        "current_stage": next_stage,
        "user_confirmations": [r for r in state["user_confirmations"] if r not in source_closure["final_edit_confirmations"]],
        "review_report": None, "accepted_issues": [], "next_stage": None,
    }, manifest)
    write_json(dest / MANIFEST, manifest)
    write_json(dest / "00_项目管理/project_state.json", state)
    write_text(dest / "00_项目管理/project_state.md", render_project_state_markdown(state))
    path = dest / CONTROL_RELATIVE
    if path.is_file():
        control = read_json(path)
        if control.get("active_change") is not None:
            write_json(path, {**control, "active_change": None})


def fork_variant(source, mapping, dest, *, label=None, canvas_file="画布2.json"):
    source = Path(source).resolve(strict=True)
    dest = Path(dest).absolute()
    if os.path.lexists(dest):
        raise FileExistsError(f"目标目录已存在：{dest}")
    dest = dest.resolve()
    if dest.is_relative_to(source):
        raise ValueError("目标目录不能位于源项目内")
    report = preview_variant(source, mapping, canvas_file=canvas_file)
    dest.mkdir(parents=True)
    try:
        shutil.copytree(source, dest, dirs_exist_ok=True, ignore=lambda d, n: _ignore(source, d, n))
        if sha256_file(dest / MANIFEST) != report["source_manifest_sha256"]:
            raise ValueError("复制期间源清单发生变更，请重新预览")
        for path, expected in report["source_recreation_files"].items():
            _checked_json(dest, path, expected)
        request = read_json(dest / REQUEST_PATH)
        request["project_name"] = dest.name
        request["kickoff"] = validate_kickoff({**request["kickoff"], "canvas": report["canvas"]})
        request["kickoff"].pop("image_generation", None)
        write_json(dest / REQUEST_PATH, request)
        record = {k: report[k] for k in (
            "source_project", "source_manifest_sha256", "current_artifacts", "canvas", "source_recreation_files")}
        record.update(schema_version="1.0", label=label or mapping["label"], created_at=utc_now(),
                      mapping=mapping, impact_at_fork=report["impact"])
        _reset_fork_state(source, dest, record, read_json(dest / MANIFEST))
        if record["source_recreation_files"]:
            _pending_recreation_prompts(dest, report["impact"]["segments"])
        write_json(dest / VARIANT, record)
    except BaseException:
        shutil.rmtree(dest)
        raise
    return {"dest": str(dest), "variant": str(dest / VARIANT), **report}
