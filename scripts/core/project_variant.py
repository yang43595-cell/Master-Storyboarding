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

from .draft_delivery import DELIVERY_RECEIPT
from .io import read_json, sha256_file, utc_now, write_json
from .project_kickoff import REQUEST_PATH, resolve_canvas_file, validate_kickoff
from .redframe_workspace import _canvas_id
from .quality_rules import is_featureless_layout_material

MANIFEST = Path("00_项目管理/artifact_manifest.json")
VARIANT = Path("00_项目管理/variant.json")
SEED_RECEIPT = Path("00_项目管理/variant_canvas_seed.json")
EXCLUDED = ("06_视频/片段", "06_视频/草稿回读", "99_历史与废弃", DELIVERY_RECEIPT.as_posix(), SEED_RECEIPT.as_posix())


def seed_receipt_matches(project, canvas):
    try:
        receipt = read_json(project / SEED_RECEIPT)
    except (OSError, ValueError):
        return False
    return (isinstance(receipt, dict) and receipt.get("dry_run") is False
            and receipt.get("canvasId") == _canvas_id(canvas["target_url"])
            and receipt.get("canvas_file") == canvas["canvas_file"]
            and bool(receipt.get("target_sha256")))


def prune_canvas_for_variant(graph) -> tuple[dict, dict]:
    pruned = deepcopy(graph)
    nodes = pruned["nodes"]
    edges = pruned["edges"]
    removed = [n["id"] for n in nodes if n["type"] in {"remote-videoNode", "remote-videoGenerationNode"}]
    removed_ids = set(removed)
    kept = [n for n in nodes if n["id"] not in removed_ids]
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


def compute_impact(mapping, narrative, storyboard, video, requests, supplements, canvas_file="画布2.json"):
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

    shots = [shot for scene in storyboard["scenes"] for shot in scene["shots"]]
    dialogue = {line["dialogue_id"] for shot in shots for line in shot["audio"]["dialogue"]}
    dialogue.update(line["dialogue_id"] for line in narrative.get("dialogues", []))
    dialogue_ids = _ids(mapping, "dialogue_ids", dialogue)
    reframes = _ids(mapping, "reframe_shot_ids", {s["shot_id"] for s in shots})
    affected = {}
    for shot in shots:
        reasons = [a for a in shot["source_asset_requirement_ids"] if a in assets]
        reasons.extend(line["dialogue_id"] for line in shot["audio"]["dialogue"] if line["dialogue_id"] in dialogue_ids)
        if shot["shot_id"] in reframes:
            reasons.append("reframe")
        if reasons:
            affected[shot["shot_id"]] = reasons

    pattern = None
    if assets:
        alternatives = "|".join(map(re.escape, assets))
        pattern = re.compile(rf"(?<![A-Za-z0-9-])(?:{alternatives})(?!\d)")
    segments = {}
    for segment in video["generation_segments"]:
        touches_shot = not affected.keys().isdisjoint(segment["source_shots"])
        mentions_asset = pattern and any(pattern.search(s) for s in _strings(segment))
        redo = touches_shot or mentions_asset
        segments[segment["segment_id"]] = "redo" if redo else "reuse"

    by_request = defaultdict(list)
    by_base_id = {}
    for artifact in supplements:
        suffix = "-" + artifact["revision"]
        by_base_id[artifact["artifact_id"].removesuffix(suffix)] = artifact["artifact_id"]
        for source in artifact.get("quality_evidence", {}).get("source_files", []):
            by_request[source["path"]].append(artifact["artifact_id"])
    classifications = {}
    request_results = {}
    for path, request in requests.items():
        ident = request["request_id"]
        base_id = ident.replace("VS-", "SUP-", 1)
        linked = by_request[path] or [by_base_id.get(base_id, base_id)]
        direct = any(ref["ref_id"].split("@", 1)[0] in assets for ref in request["existing_references"])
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
        classifications.setdefault(artifact["artifact_id"], "reuse")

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
    hints.append(["voiceover-to-video-script", f"put-segment，随后写入 {canvas_file}",
                  [k for k, v in segments.items() if v == "redo"]])
    return dict(affected_shots=affected, segments=segments, supplements=classifications,
                requests=request_results, assets_to_redo=list(assets.values()), ordered_stage_hints=hints)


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


def preview_variant(source, mapping, *, canvas_file="画布2.json"):
    source = Path(source).resolve(strict=True)
    manifest_bytes = (source / MANIFEST).read_bytes()
    manifest = json.loads(manifest_bytes)
    current = [a for a in manifest["artifacts"] if a["status"] == "current"]
    by_id = {a["logical_id"]: a for a in current}
    docs = []
    for lid in ("narrative.package", "storyboard.package", "video.prompt"):
        if lid not in by_id:
            raise ValueError(f"缺少现行产物 {lid}")
        entry = by_id[lid]
        raw = (source / entry["path_or_url"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != entry["checksum"]:
            raise ValueError(f"现行产物与清单校验值不一致：{lid}")
        docs.append(json.loads(raw))
    kickoff = read_json(source / REQUEST_PATH)["kickoff"]
    origin = kickoff["canvas"]
    source_canvas = {k: origin[k] for k in ("target_url", "target_project_id")}
    source_canvas["canvas_file"] = resolve_canvas_file(origin)
    canvas = {**origin, "canvas_file": canvas_file, "variant_of_canvas": source_canvas, "variant_canvas_confirmed": False}
    validate_kickoff({**kickoff, "canvas": canvas})
    requests = {p.relative_to(source).as_posix(): read_json(p) for p in sorted((source / "05_分镜").glob("VS-*_视觉补充请求.json"))}
    supplements = [a for a in current if a["type"] == "visual-supplement-image"]
    impact = compute_impact(mapping, *docs, requests, supplements, canvas_file)
    count, size = _copy_stats(source, source, set())
    paths = [Path(s) for s in _strings(docs[2]) if os.path.isabs(s)]
    return dict(source_project=str(source), source_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
                current_artifacts=[dict(id=a["artifact_id"], logical_id=a["logical_id"], revision=a["revision"],
                                        checksum=a["checksum"]) for a in current],
                warnings=[] if str(origin.get("canvas_title", "")).startswith("定稿") else ["源画布标题未以定稿开头"],
                copy_stats=dict(files=count, bytes=size, excluded=["*.lock", *EXCLUDED]),
                absolute_path_references=len(paths), source_absolute_path_references=sum(p.is_relative_to(source) for p in paths),
                impact=impact, canvas=canvas)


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
        request = read_json(dest / REQUEST_PATH)
        request["project_name"] = dest.name
        request["kickoff"] = validate_kickoff({**request["kickoff"], "canvas": report["canvas"]})
        request["kickoff"].pop("image_generation", None)
        write_json(dest / REQUEST_PATH, request)
        record = {k: report[k] for k in ("source_project", "source_manifest_sha256", "current_artifacts", "canvas")}
        record.update(schema_version="1.0", label=label or mapping["label"], created_at=utc_now(),
                      mapping=mapping, impact_at_fork=report["impact"])
        write_json(dest / VARIANT, record)
    except BaseException:
        shutil.rmtree(dest)
        raise
    return {"dest": str(dest), "variant": str(dest / VARIANT), **report}
