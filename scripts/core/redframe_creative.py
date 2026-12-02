"""Deliver adopted creative video.prompt segments to Redframe canvas and publish verified readback."""
from __future__ import annotations

import math
import re
import struct
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from typing import Any

from .artifacts import artifact_is_adopted, digest, load_manifest, project_path
from .asset_refs import resolve_final_images
from .canvas_readback import compare_creative_readback
from .draft_delivery import (DELIVERY_RECEIPT, clear_unobserved_draft, draft_delivery_lock, draft_record,
                             load_draft_receipt, plan_bindings, publish_draft_readback, read_draft_delivery,
                             store_creation_plan, update_draft_record)
from .io import read_json, sha256_json, write_json
from .media_types import MEDIA_EXTENSIONS
from .native_references import redframe_reference_labels
from .project_kickoff import load_kickoff, require_canvas_title, canvas_file_kwargs, resolve_canvas_file
from .prompt_body import reference_aliases as _aliases
from .quality_rules import is_featureless_layout_material
from .project_state import load_project_state
from .redframe_image_ui import _ident
from .redframe_draft_ui import (
    IMAGE_CARD_HEIGHT,
    _SEEDANCE_MODEL,
    _SEEDANCE_REFERENCE_MODES,
    GroupLayoutPlan,
    RedframeVideoDraftUI,
    clean_video_draft,
    _collect,
    _draft_data,
    _fit,
    _insert_references,
    _label,
    _media_kind,
    _native_content,
    _native_tokens,
    _nodes,
    _position,
    _read_images,
    _reload,
    _reuse_or_create,
    _set_duration,
    _upload_video,
    _verify_parameters,
    _video_data,
    _wire_image_slots,
    draft_row_columns,
    fallback_card_size,
    open_workspace,
    plan_template_canvas_layout,
    probe_canvas_media_sizes,
    verify_and_capture_layout,
)
from .redframe_workspace import _image_output_path, _video_output_path, validated_canvas_file


def _material_key(material: dict[str, Any]) -> str:
    if material.get("product_reference_id"):
        return f"PROD-{material['product_reference_id']}"
    if material.get("artifact_id"):
        return str(material["artifact_id"])
    if material.get("asset_id") and material.get("output_id"):
        return f"{material['asset_id']}@{material['output_id']}"
    return f"MAT-{material['sha256'][:12]}"


def _read_images_batched(ui, image_nodes: list[dict[str, Any]], batch_size: int = 12) -> dict[str, str]:
    out: dict[str, str] = {}
    for i in range(0, len(image_nodes), batch_size):
        for row in ui.workspace.digest_image_outputs(image_nodes[i:i + batch_size]):
            if row.get("status") == 200 and row.get("sha256"):
                out[row["node_id"]] = row["sha256"]
    return out


def _read_videos_batched(ui, video_nodes: list[dict[str, Any]], batch_size: int = 8) -> dict[str, str]:
    out: dict[str, str] = {}
    for i in range(0, len(video_nodes), batch_size):
        for row in ui.workspace.digest_video_outputs(video_nodes[i:i + batch_size]):
            if row.get("status") == 200 and row.get("sha256"):
                out[row["node_id"]] = row["sha256"]
    return out


def _cached_outputs(reader, output_path):
    cache = {}

    def read(ui, nodes):
        keys = {(n["id"], output_path(n)): n for n in nodes}
        missing = [n for key, n in keys.items() if key not in cache]
        if missing:
            hashes = reader(ui, missing)
            for n in missing:
                cache[n["id"], output_path(n)] = hashes.get(n["id"])
        return {ident: cache[ident, path] for ident, path in keys}
    return read


def _find_source_hashes(ui, candidates, materials, states, field, reader, output_path):
    # Resolve registered source cards first. Only search unknown cards while a hash is missing.
    indexed = {n["id"]: n for n in candidates}
    wanted = {m["sha256"] for m in materials.values()}
    hits = {}
    missing_keys = set(materials)
    for state in states:
        bindings = state.get(field, {})
        ids = {bindings.get(key) for key in missing_keys}
        pending = [indexed[i] for i in indexed if i in ids and i not in hits]
        if pending:
            hits.update(reader(ui, pending))
        missing_keys = {k for k in missing_keys if hits.get(bindings.get(k)) != materials[k]["sha256"]}
        if not missing_keys:
            return hits
    previous = {}
    for state in reversed(states):
        for row in state.get("rows", []):
            for media in row.get("ordered_media", []):
                previous[media["node_id"], media.get("path")] = media.get("sha256")
        for ident, media in state.get("source_outputs", {}).items():
            previous[ident, media["path"]] = media["sha256"]
    remaining = [n for n in candidates if n["id"] not in hits and
                 previous.get((n["id"], output_path(n))) in wanted | {None}]
    for start in range(0, len(remaining), 8):
        if wanted.issubset(hits.values()):
            break
        hits.update(reader(ui, remaining[start:start + 8]))
    return hits


def _restore_source_bindings(current, history, field, materials, hashes):
    for key, material in materials.items():
        for state in [current, *history]:
            ident = state.get(field, {}).get(key)
            if ident and hashes.get(ident) == material["sha256"]:
                current[field][key] = ident
                break


def _reusable_prompt(group, node, graph, image_ids, slots, canvas, prior_row):
    ident = node["id"]
    data = node["data"]
    sources = [image_ids.get(m["reference"][1:]) for m in group["materials"] if _media_kind(m) == "image"]
    incoming = [(e["source"], e.get("sourceHandle"), e.get("targetHandle"))
                for e in graph["edges"] if e["target"] == ident]
    if incoming != [(source, "image", "in") for source in sources]:
        return None
    if any(ref.get("dataType") != "VIDEO" for ref in data.get("localReferences", {}).get("in", [])):
        return None
    if any(slot.get("status") != 200 or not slot.get("sha256") for slot in slots):
        raise ValueError(f"{ident} 视频槽未读到实际字节")
    if [s["sha256"] for s in slots] != [m["sha256"] for m in group["materials"] if _media_kind(m) == "video"]:
        return None
    # An interleaved image/video reorder is invisible in either list considered alone.
    if prior_row and [r["node_id"] for r in prior_row["ordered_media"]] != [
        ident if _media_kind(m) == "video" else image_ids[m["reference"][1:]] for m in group["materials"]
    ]:
        return None
    try:
        _verify_parameters(data, data["duration"], canvas, populated=True)
        _, identities, tokens, _ = _collect(group, ident, graph, image_ids, slots, read_source=True)
    except (KeyError, TypeError, ValueError):
        return None
    return _serialize_creative(group, identities, tokens)


def _plan_draft_updates(workspace, groups, states, graph, available_images, canvas, existing, selected):
    state = states[0]
    nodes = _nodes(graph)
    prior_nodes = {}
    prior_rows = {}
    for prior in reversed(states):
        prior_nodes.update({sid: ident for sid, ident in prior.get("nodes", {}).items()
                            if ident in nodes or prior is state})
        prior_rows.update({r["node_id"]: r for r in prior.get("rows", [])})
    candidates = {prior_nodes[g["id"]] for g in groups if g["id"] in prior_nodes
                  and nodes.get(prior_nodes[g["id"]], {}).get("type") == "remote-videoGenerationNode"}
    prior_slots = _digest_slots_batched(workspace, [nodes[i] for i in candidates]) if candidates else {}
    configure = []
    durations = {}
    actions = {}
    for group in groups:
        sid = group["id"]
        ident = prior_nodes.get(sid)
        desired = None
        if ident in candidates:
            desired = _reusable_prompt(group, nodes[ident], graph, available_images,
                                       prior_slots[ident], canvas, prior_rows.get(ident))
        if desired is not None:
            data = nodes[ident]["data"]
            generated = not clean_video_draft(nodes[ident])
            # The native CLI label is revision｜segment｜title. An inherited card can
            # retain its origin revision when the business title and inputs match.
            old_label = data.get("label") or ""
            new_label = group["node_name"]
            prefix, sep, tail = old_label.partition("｜")
            new_prefix, _, new_tail = new_label.partition("｜")
            revision_only = (sep and tail.startswith(sid + "｜") and tail == new_tail
                             and re.fullmatch(r"R\d+", prefix) and re.fullmatch(r"R\d+", new_prefix))
            unchanged = (desired == (data.get("prompt"), data.get("promptModel"))
                         and data.get("duration") == group["generate_duration_seconds"])
            if unchanged and (generated or selected is not None and sid not in selected) and (
                    old_label == new_label or revision_only):
                actions[sid] = "generated_reused" if generated else "unchanged_reused"
                state["nodes"][sid] = ident
                continue
            if generated:
                desired = None
        if desired is not None:
            prompt, rich = desired
            data = nodes[ident]["data"]
            content_change = (data.get("prompt"), data.get("promptModel"), data["duration"]) != (
                prompt, rich, group["generate_duration_seconds"])
            if (content_change or data.get("label") != group["node_name"]) and selected is not None and sid not in selected:
                raise ValueError(f"{sid} 的名称、正文或时长变化，请加入 --segments")
            if data["duration"] != group["generate_duration_seconds"]:
                durations[ident] = group["generate_duration_seconds"]
            if content_change or data.get("label") != group["node_name"]:
                actions[sid] = "in_place_updated"
            else:
                actions[sid] = "unchanged_reused"
            state["nodes"][sid] = ident
        elif selected is not None and sid not in selected:
            raise ValueError(f"{sid} 缺可复用前版草稿，请加入 --segments")
        else:
            if (sid in state["nodes"] and (not clean_video_draft(nodes.get(ident))
                    or existing.get(sid, {}).get("status") == "complete")):
                raise ValueError(f"{sid} 本版绑定节点已生成、缺失或素材不兼容，请另开修订保留原回执")
            configure.append(group)
    if len(set(state["nodes"].values())) != len(state["nodes"]):
        raise ValueError("多个段绑定了同一原生草稿")
    return configure, durations, actions, prior_slots


def _mp4_dimensions(path: str | Path) -> tuple[int, int]:
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return (720, 1280)

    def walk(buf: bytes, start: int, end: int) -> tuple[int, int] | None:
        pos = start
        while pos + 8 <= end:
            size, btype = struct.unpack(">I4s", buf[pos:pos + 8])
            hdr = 8
            if size == 1:
                if pos + 16 > end:
                    break
                size = struct.unpack(">Q", buf[pos + 8:pos + 16])[0]
                hdr = 16
            elif size == 0:
                size = end - pos
            if size < hdr or pos + size > end:
                break
            if btype in (b"moov", b"trak", b"mdia"):
                found = walk(buf, pos + hdr, pos + size)
                if found:
                    return found
            elif btype == b"tkhd" and size >= hdr + 84:
                ver = buf[pos + hdr]
                off = pos + hdr + (88 if ver == 1 else 76)
                mat_off = pos + hdr + (52 if ver == 1 else 40)
                if off + 8 <= pos + size:
                    w_fp, h_fp = struct.unpack(">II", buf[off:off + 8])
                    w, h = w_fp >> 16, h_fp >> 16
                    if w > 0 and h > 0:
                        a, b = struct.unpack(">ii", buf[mat_off:mat_off + 8])
                        return (h, w) if (a == 0 and b != 0) else (w, h)
            pos += size
        return None

    return walk(raw, 0, len(raw)) or (720, 1280)


def _digest_slots_batched(workspace, draft_nodes: list[dict[str, Any]], batch_size: int = 6) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for i in range(0, len(draft_nodes), batch_size):
        out.update(workspace.digest_slots(draft_nodes[i:i + batch_size]))
    return out


def _resolve_file(project: Path, raw_path: str) -> Path:
    p = Path(raw_path)
    return p.resolve() if p.is_absolute() else (project / p).resolve()


def _creative_parameters(seg, selected, canvas):
    authored = seg.get("parameters") or {}
    expected = {"model": canvas["model"], "reference_mode": "reference",
                "aspect_ratio": canvas["aspect_ratio"], "resolution": canvas["resolution"].lower(),
                "duration": seg["duration_seconds"]}
    planned = {
        "model": authored.get("model", selected.get("id", expected["model"])),
        "reference_mode": authored.get("reference_mode", selected.get("reference_mode", expected["reference_mode"])),
        "aspect_ratio": authored.get("aspect_ratio", expected["aspect_ratio"]),
        "resolution": authored.get("resolution", expected["resolution"]).lower(),
        "duration": authored.get("duration_seconds", expected["duration"]),
    }
    if (planned != expected
            or any(key in authored and authored[key] != planned[canonical] for key, canonical in
                   (("mode", "reference_mode"), ("ratio", "aspect_ratio"), ("aspect", "aspect_ratio"),
                    ("duration", "duration")))
            or planned["model"] != selected.get("id", planned["model"])
            or planned["reference_mode"] != selected.get("reference_mode", planned["reference_mode"])
            or selected.get("platform", "redframe") != "redframe"):
        raise ValueError(f"{seg['segment_id']} 已采用参数与红帧画布不一致")
    return planned


def creative_packet(project: Path, *, require_title: bool = True) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    project = project.resolve()
    kickoff = load_kickoff(project)
    if not kickoff or not isinstance(kickoff.get("canvas"), dict):
        raise ValueError("缺少开工画布配置")
    canvas = kickoff["canvas"]
    if canvas.get("platform") != "redframe":
        raise ValueError("当前项目画布不是红帧")
    if require_title:
        canvas = {**canvas, "canvas_title": require_canvas_title(canvas)}
    state = load_project_state(project)
    manifest = load_manifest(project)
    entries = [
        row for row in manifest.get("artifacts", [])
        if row.get("logical_id") == "video.prompt"
        and row.get("status") == "current"
        and row.get("artifact_id") in state.get("current_artifacts", [])
    ]
    if len(entries) != 1 or not artifact_is_adopted(entries[0], state, project):
        raise ValueError("写红帧草稿前须先正式采用唯一当前版 video.prompt")
    entry = entries[0]
    prompt_path = project_path(project, entry["path_or_url"])
    if not prompt_path.is_file() or digest(prompt_path) != entry["checksum"]:
        raise ValueError("已采用视频提示词文件缺失或字节变化")
    payload = read_json(prompt_path)
    if payload.get("generation_authorized") is True:
        raise ValueError("默认草稿写入禁止开启 generation_authorized")
    segments = payload.get("generation_segments", [])
    fixed_assets = {
        _material_key(m) for seg in segments for m in seg.get("materials", [])
        if m.get("asset_id") and m.get("output_id") and not m.get("artifact_id") and not m.get("product_reference_id")
    }
    certified_assets = resolve_final_images(project, sorted(fixed_assets)) if fixed_assets else {}
    groups: list[dict[str, Any]] = []
    for seg in segments:
        seg_id = str(seg["segment_id"])
        raw_mats = list(seg.get("materials") or [])
        norm_mats: list[dict[str, Any]] = []
        ref_map: dict[str, str] = {}
        ref_keys: list[str] = []
        for m in raw_mats:
            key = _material_key(m)
            orig_ref = str(m["reference"])
            ref_map[orig_ref] = "@" + key
            ref_keys.append(key)
            fpath = _resolve_file(project, str(m["path"]))
            if not fpath.is_file() or digest(fpath) != m["sha256"]:
                raise ValueError(f"{seg_id} 素材文件缺失或字节不符：{m['path']}")
            fixed_output = certified_assets.get(key, {})
            if fixed_output and fixed_output["sha256"] != m["sha256"]:
                raise ValueError(f"{seg_id} 正式资产图字节已变化：{key}")
            fixed_face = fixed_output.get("requires_face_certification", bool(
                fixed_output and key.startswith("AST-CH-") and "无头" not in fpath.name
            ))
            norm_mats.append({
                **m,
                "orig_reference": orig_ref,
                "reference": "@" + key,
                "abs_path": str(fpath),
                "requires_face_certification": not is_featureless_layout_material(fixed_output or m) and bool(
                    m.get("requires_face_certification") or fixed_face
                    or (m.get("product_reference_id") and "上脸膜态" in fpath.parts)
                ),
            })
        prompt_text = str(seg["prompt"])
        if ref_map:
            pat = _aliases([ref[1:] for ref in ref_map])
            prompt_text = pat.sub(lambda match: ref_map[match[0]], prompt_text)
        groups.append({
            "id": seg_id,
            "node_name": f"{entry['revision']}｜{seg_id}｜{seg.get('title', seg_id)}",
            "generate_duration_seconds": int(seg["duration_seconds"]),
            "parameters": _creative_parameters(seg, payload.get("selected_video_model") or {}, canvas),
            "materials": norm_mats,
            "reference_keys": ref_keys,
            "prompt": prompt_text,
        })
    if not groups:
        raise ValueError("已采用视频提示词中无 generation_segments")
    packet = {
        "artifact_id": entry["artifact_id"],
        "revision": entry["revision"],
        "prompt_path": entry["path_or_url"],
        "prompt_sha256": entry["checksum"],
        "groups": groups,
    }
    return packet, canvas, entry


def _creative_state_key(packet):
    return f"creative_{packet['revision']}_{packet['prompt_sha256'][:8]}"


def creative_creation_plan(packet, canvas, entry):
    drafts = []
    for group in packet["groups"]:
        materials = group["materials"]
        labels = redframe_reference_labels(map(_media_kind, materials))
        names = dict(zip(group["reference_keys"], labels, strict=True))
        mentions = [m[0][1:] for m in _aliases(names).finditer(group["prompt"])]
        if set(mentions) != names.keys():
            raise ValueError(f"{group['id']} 提示词未引用全部素材")
        drafts.append({
            "source_segment_id": group["id"],
            "label": group["node_name"],
            "prompt": _aliases(names).sub(lambda m: names[m[0][1:]], group["prompt"]),
            "parameters": group["parameters"],
            "references": [
                {"key": key, "kind": _media_kind(material), "sha256": material["sha256"],
                 "requires_face_certification": _media_kind(material) == "image" and material["requires_face_certification"]}
                for key, material in zip(group["reference_keys"], materials, strict=True)
            ],
            "mentions": mentions,
        })
    if len({d["source_segment_id"] for d in drafts}) != len(drafts):
        raise ValueError("已采用视频提示词含重复段号")
    return {
        "mode": "creative_linked_v3",
        "target_url": canvas["target_url"],
        "target_project_id": canvas["target_project_id"],
        "canvas_file": resolve_canvas_file(canvas),
        "revision": entry["revision"],
        "source_artifacts": [{
            "artifact_id": entry["artifact_id"], "logical_id": "video.prompt", "revision": entry["revision"],
            "path_or_url": entry["path_or_url"], "sha256": entry["checksum"], "checksum": entry["checksum"],
        }],
        "drafts": drafts,
    }


def _creative_target_matches(receipt, canvas):
    fields = ("target_url", "target_project_id")
    return (all(receipt.get(field, canvas[field]) == canvas[field] for field in fields)
            and (not any(field in receipt for field in (*fields, "canvas_file"))
                 or validated_canvas_file(receipt.get("canvas_file")) == resolve_canvas_file(canvas)))


def _record_creative_attempt(project, receipt, plan, binding, marker):
    prior = draft_record(receipt, binding)
    plan_sha = sha256_json(plan)
    if prior and (prior.get("plan_sha256") != plan_sha
                  or prior.get("node_id") not in (None, marker.get("observed_id"))):
        raise ValueError(f"{binding['segment_id']} 创建记录与原写入目标不符")
    if not prior:
        update_draft_record(project, receipt, binding, phase="creation_unknown",
                            plan_sha256=plan_sha, plan_path=store_creation_plan(project, plan, plan_sha),
                            previous_node_ids=marker["before_ids"])
    elif prior["phase"] == "creation_unknown" and prior["previous_node_ids"] != marker["before_ids"]:
        raise ValueError(f"{binding['segment_id']} 创建前节点范围与原记录不符")
    if (node_id := marker.get("observed_id")) and (not prior or prior["phase"] == "creation_unknown"):
        update_draft_record(project, receipt, binding, phase="node_observed", node_id=node_id)


def resolve_creative_creation(project, plan, segment_id, *, host_browser, node_id, confirm_absent):
    """Confirm absence or bind the single newly persisted draft to the original attempt."""
    if (node_id is not None) == confirm_absent:
        raise ValueError("须明确选择核对原节点 ID 或确证未创建")
    project = Path(project).resolve()
    if node_id is not None:
        _ident(node_id)
    with draft_delivery_lock(project):
        packet, canvas, entry = creative_packet(project)
        current = creative_creation_plan(packet, canvas, entry)
        if plan is not None and current != plan:
            raise ValueError("原创草稿须使用已采用版本的原写入计划")
        receipt = load_draft_receipt(project)
        state = receipt.get(_creative_state_key(packet), {})
        marker = state.get("creating", {})
        if (not _creative_target_matches(receipt, canvas)
                or (marker.get("field"), marker.get("key")) != ("nodes", segment_id)
                or marker.get("observed_id")):
            raise ValueError(f"{segment_id} 缺原画布待核对的原创草稿创建记录")
        binding = plan_bindings(project, current)[segment_id]
        _record_creative_attempt(project, receipt, current, binding, marker)
        record = draft_record(receipt, binding)
        ids = record.get("previous_node_ids")
        if not isinstance(ids, list) or len(ids) != len(set(ids)):
            raise ValueError(f"{segment_id} 缺准确创建前节点范围")
        before = {_ident(ident) for ident in ids}
        with open_workspace(host_browser, current["target_url"], current["target_project_id"],
                            **canvas_file_kwargs(current["canvas_file"])) as workspace:
            ui = RedframeVideoDraftUI(workspace.page, current["target_project_id"], current["target_url"],
                                      workspace=workspace)
            _reload(ui)
            live = {nid: n for nid, n in _nodes(workspace.read_canvas()).items() if n.get("type") != "canvasGroup"}
        if before - live.keys():
            raise ValueError(f"{segment_id} 创建前节点已变化，保留未知并核对原画布")
        new_drafts = {ident for ident in live.keys() - before if live[ident]["type"] == "remote-videoGenerationNode"}
        if node_id is None:
            if new_drafts:
                raise ValueError(f"{segment_id} 仍有新增视频节点，不能按缺失释放")
            state.pop("creating")
            clear_unobserved_draft(project, receipt, binding)
            return {"ok": True, "segment_id": segment_id, "status": "confirmed_absent"}
        if new_drafts != {node_id}:
            raise ValueError(f"{segment_id} 实采新节点不唯一或不对应指定 ID，保留未知")
        _draft_data(live[node_id], node_id)
        marker["observed_id"] = node_id
        update_draft_record(project, receipt, binding, phase="node_observed", node_id=node_id)
        return {"ok": True, "segment_id": segment_id, "status": "resume", "node_id": node_id}


def _serialize_creative(group: dict[str, Any], identities: list[tuple[str, str]], tokens: dict[tuple[str, str], tuple[str, dict[str, Any]]]) -> tuple[str, list[list[dict[str, Any]]]]:
    names = group["reference_keys"]
    pattern = _aliases(names)
    lookup = {"@" + key: tokens[ident] for key, ident in zip(names, identities, strict=True)}
    rich = []
    for line in group["prompt"].split("\n"):
        parts, pos = [], 0
        for match in pattern.finditer(line):
            if pos < match.start():
                parts.append({"type": "Write", "text": line[pos:match.start()]})
            parts.append(deepcopy(lookup[match[0]][1]))
            pos = match.end()
        if pos < len(line) or not parts:
            parts.append({"type": "Write", "text": line[pos:]})
        rich.append(parts)
    return pattern.sub(lambda m: lookup[m[0]][0], group["prompt"]), rich


def _configure_creative(ui, group: dict[str, Any], ident: str, image_ids: dict[str, str], canvas: dict[str, Any]):
    graph = ui.workspace.read_canvas()
    draft = _nodes(graph)[ident]
    data = _video_data(draft)
    _verify_parameters(data, data["duration"], canvas)
    duration = group["generate_duration_seconds"]
    if data["duration"] != duration:
        _set_duration(ui, ident, duration)
        draft = _nodes(ui.workspace.read_canvas())[ident]
    videos = [m for m in group["materials"] if _media_kind(m) == "video"]
    slots = ui.workspace.digest_slots([draft])[ident]
    if [m["sha256"] for m in videos[:len(slots)]] != [slot["sha256"] for slot in slots] or len(slots) > len(videos):
        raise ValueError(f"{ident} 已有视频素材与目标顺序不符")
    for slot_count, material in enumerate(videos[len(slots):], len(slots) + 1):
        _upload_video(ui, ident, Path(material["abs_path"]), slot_count)
    labels = [label[1:] for label in redframe_reference_labels(map(_media_kind, group["materials"]))]
    data = _video_data(_nodes(ui.workspace.read_canvas())[ident])
    known = _native_tokens(data)
    direct_slots = iter(data.get("localReferences", {}).get("in", []))
    missing = []
    for label, material in zip(labels, group["materials"], strict=True):
        if _media_kind(material) == "image":
            source_id = image_ids[material["reference"][1:]]
            exists = any(source_id == node_id for node_id, _ in known)
        else:
            exists = (ident, next(direct_slots)["sourceHandle"]) in known
        if not exists:
            missing.append(label)
    if missing:
        _insert_references(ui, ident, missing)
    return ui._wait_canvas(
        lambda g: len(_native_tokens(_video_data(_nodes(g)[ident]))) == len(labels) or None,
        "保存原生引用", timeout=35,
    )


def _creative_edges(graph, node_id, ordered, references):
    incoming = [edge for edge in graph["edges"] if edge["target"] == node_id]
    edges = []
    for slot, (media, ref) in enumerate(zip(ordered, references, strict=True), 1):
        if ref["kind"] != "image":
            continue
        edge, = [edge for edge in incoming if edge["source"] == media["node_id"]
                 and edge["sourceHandle"] == "image" and edge["targetHandle"] == "in"]
        edges.append({"source_node_id": edge["source"], "source_port": edge["sourceHandle"],
                      "target_node_id": edge["target"], "target_port": edge["targetHandle"], "slot": slot})
    if len(incoming) != len(edges):
        raise ValueError(f"{node_id} 含写前计划以外的原生连线")
    return edges


def _freeze_creative_row(intent, graph, node_id, identities, slots):
    nodes = _nodes(graph)
    slots_by_handle = {slot["media_id"]: slot for slot in slots}
    ordered, by_key, face_slots, edges = [], {}, [], []
    for number, (ref, (source_id, media_id)) in enumerate(zip(intent["references"], identities, strict=True), 1):
        if ref["kind"] == "image":
            path = _image_output_path(nodes[source_id])
            if media_id != "image" or not path:
                raise ValueError(f"{node_id} 的图片引用未对应实际 image 端口输出")
            edges.append({"source_node_id": source_id, "source_port": "image",
                          "target_node_id": node_id, "target_port": "in", "slot": number})
        else:
            path = slots_by_handle[media_id]["path"]
        row = {"node_id": source_id, "media_id": media_id, "sha256": ref["sha256"], "path": path}
        ordered.append(row)
        by_key[ref["key"]] = row
        if ref["requires_face_certification"]:
            face_slots.append(number)
    return {
        **{key: intent[key] for key in ("source_segment_id", "label", "prompt", "parameters")},
        "node_id": node_id,
        "ordered_media": ordered,
        "edges": edges,
        "native_mentions": [
            {"node_id": by_key[key]["node_id"], "media_id": by_key[key]["media_id"],
             "entity_type": "reference", "native_noneditable_entity": True}
            for key in intent["mentions"]
        ],
        "realistic_face_slots": face_slots,
    }


def _observed_creative_row(intent, expected, graph, slots, image_outputs, state, group, models, *, read_source=False):
    node_id = expected["node_id"]
    nodes = _nodes(graph)
    data, identities, _, _ = _collect(group, node_id, graph, state["assets"], slots, read_source=read_source)
    slots_by_handle = {slot["media_id"]: slot for slot in slots}
    ordered, face_certifications = [], {}
    for slot, (ref, (source_id, media_id)) in enumerate(zip(intent["references"], identities, strict=True), 1):
        if ref["kind"] == "image":
            output = image_outputs[source_id]
            if (media_id != "image" or output["status"] != 200
                    or output["path"] != _image_output_path(nodes[source_id])):
                raise ValueError(f"{node_id} 未读到准确图片端口原件：{source_id}")
            if ref["requires_face_certification"]:
                face_certifications[str(slot)] = {
                    "node_id": source_id, "source_url": output["path"],
                    "faceCertification": nodes[source_id]["data"].get("faceCertification"),
                }
        else:
            output = slots_by_handle[media_id]
        ordered.append({"node_id": source_id, "media_id": media_id,
                        "sha256": output["sha256"], "path": output["path"]})
    prompt, parameters, mentions = _native_content(
        node_id, data, ordered, [ref["kind"] for ref in intent["references"]], models, linked=True, read_source=read_source)
    return {
        "source_segment_id": group["id"], "node_id": node_id, "label": data.get("label"),
        "prompt": prompt, "parameters": parameters, "ordered_media": ordered, "native_mentions": mentions,
        "edges": _creative_edges(graph, node_id, ordered, intent["references"]),
        "face_certifications": face_certifications,
        "position": nodes[node_id]["position"],
    }


# Includes the title and certification bars of a decoded 401.6 px image card.
_IMAGE_CARD_HEIGHT = 412.0


def _image_card_sizes(images: dict[str, dict[str, Any]], asset_id_map: dict[str, str]) -> dict[str, tuple[float, float]]:
    from PIL import Image

    sizes: dict[str, tuple[float, float]] = {}
    for key, mat in images.items():
        ident = asset_id_map.get(key)
        if not ident:
            continue
        try:
            with Image.open(mat["abs_path"]) as img:
                iw, ih = img.size
        except (OSError, ValueError):
            iw, ih = 3, 4
        ratio = (iw / ih) if ih else 1.0
        est_w = max(198.0, round(240.0 * ratio + 18.0, 1))
        sizes[ident] = (est_w, _IMAGE_CARD_HEIGHT)
    return sizes


def _video_card_sizes(videos: dict[str, dict[str, Any]], video_id_map: dict[str, str]) -> dict[str, tuple[float, float]]:
    sizes: dict[str, tuple[float, float]] = {}
    for key, mat in videos.items():
        ident = video_id_map.get(key)
        if not ident:
            continue
        vw, vh = _mp4_dimensions(mat["abs_path"])
        ratio = (vw / vh) if vh else 0.5625
        est_w = max(198.0, round(240.0 * ratio + 18.0, 1))
        est_h = 520.0 if vh >= vw else 400.0
        sizes[ident] = (est_w, est_h)
    return sizes


def _fallback_node_size(node: dict[str, Any]) -> tuple[float, float]:
    return fallback_card_size(node)


def _layout_module_rows(
    nodes: dict[str, dict[str, Any]],
    rows_of_ids: list[list[str]],
    *,
    start_x: float = 720.0,
    start_y: float = 50.0,
    min_w: float = 220.0,
    min_h: float = 242.0,
    gap_x: float = 36.0,
    gap_y: float = 40.0,
    size_hints: dict[str, tuple[float, float]] | None = None,
) -> tuple[dict[str, tuple[float, float]], float]:
    positions: dict[str, tuple[float, float]] = {}
    hints = size_hints or {}
    cur_y = start_y
    for row_ids in rows_of_ids:
        if not row_ids:
            continue
        cur_x = start_x
        row_h = min_h
        for nid in row_ids:
            node = nodes.get(nid) or {}
            fb_w, fb_h = _fallback_node_size(node)
            hw, hh = hints.get(nid, (0.0, 0.0))
            w = max(min_w, fb_w, float(hw))
            h = max(min_h, fb_h, float(hh))
            positions[nid] = (round(cur_x, 1), round(cur_y, 1))
            cur_x += w + gap_x
            row_h = max(row_h, h)
        cur_y += row_h + gap_y
    return positions, cur_y


def _asset_bucket(key: str, mat: dict[str, Any]) -> str:
    if mat.get("product_reference_id") or key.startswith("PROD-"):
        return "prop"
    if mat.get("artifact_id") or key.startswith(("SUP-", "VS-")):
        return "storyboard"
    role = str(mat.get("role") or "")
    roles = set(mat.get("roles") or []) | ({role} if role else set())
    path_s = str(mat.get("path") or mat.get("abs_path") or "")
    key_up = key.upper()
    if (
        key_up.startswith(("AST-CH-", "F1-", "F2-", "M1-"))
        or "@BRD-CHR" in key_up
        or "1×4" in path_s or "1x4" in path_s.lower() or "人物单图" in path_s
        or bool(roles & {"character", "identity"})
        or ("FILM-LOOK" in key_up)
    ):
        return "character"
    if (
        key_up.startswith(("AST-ENV-", "AST-LOC-"))
        or "@ENV" in key_up or "@LOC" in key_up
        or "SCENE" in key_up
        or any(tok in path_s for tok in ("长廊", "办公室", "客厅", "前厅", "卧室", "餐厅"))
        or bool(roles & {"environment", "scene", "layout", "scene_background"})
    ):
        return "scene"
    if "state_reference" in roles:
        return "storyboard"
    return "prop"


def _card_display_name(key: str, mat: dict[str, Any], media_kind: str = "image") -> str:
    clean = key.removeprefix("PROD-")
    if media_kind == "video":
        return f"动作·{clean}"
    bucket = _asset_bucket(key, mat)
    prefix = {
        "character": "人物",
        "scene": "场景",
        "storyboard": "分镜",
        "prop": "产品",
    }[bucket]
    return f"{prefix}·{clean}"


def _draft_columns(count: int) -> int:
    return draft_row_columns(count)


def _group_asset_rows(images: dict[str, dict[str, Any]], asset_id_map: dict[str, str]) -> list[list[str]]:
    char_ids = list(dict.fromkeys(asset_id_map[k] for k, m in images.items() if _asset_bucket(k, m) == "character"))
    scene_ids = list(dict.fromkeys(asset_id_map[k] for k, m in images.items() if _asset_bucket(k, m) == "scene"))
    prop_ids = list(dict.fromkeys(asset_id_map[k] for k, m in images.items() if _asset_bucket(k, m) == "prop"))
    sb_ids = list(dict.fromkeys(asset_id_map[k] for k, m in images.items() if _asset_bucket(k, m) == "storyboard"))
    prop_cols = 2 if len(prop_ids) <= 4 else 3
    buckets: list[tuple[int, list[str]]] = [
        (2, char_ids),
        (2, scene_ids),
        (prop_cols, prop_ids),
        (2, sb_ids),
    ]
    rows: list[list[str]] = []
    for cols, ids in buckets:
        for i in range(0, len(ids), cols):
            rows.append(ids[i:i + cols])
    return rows


def _layout_five_zones(
    graph: dict[str, Any],
    *,
    char_ids: list[str],
    scene_ids: list[str],
    prop_image_ids: list[str],
    action_video_ids: list[str],
    storyboard_ids: list[str],
    draft_ids: list[str] | None,
    retired_ids: list[str] | tuple[str, ...] = (),
    size_hints: dict[str, tuple[float, float]] | None = None,
    start_x: float = 120.0,
    top_y: float = 400.0,
) -> tuple[GroupLayoutPlan, list[str]]:
    """Arrange canvas into the 7-group modular template (+ optional history group)."""
    return plan_template_canvas_layout(
        graph,
        char_ids=char_ids,
        scene_ids=scene_ids,
        prop_image_ids=prop_image_ids,
        action_video_ids=action_video_ids,
        storyboard_ids=storyboard_ids,
        draft_ids=draft_ids,
        retired_ids=retired_ids,
        size_hints=size_hints,
        protect_generated=True,
        start_x=start_x,
        top_y=top_y,
    )


def _checkpoint_structured_readback(project, rb_dir, receipt, state, bindings, frozen, observed):
    write_json(project / rb_dir / "frozen.json", frozen)
    write_json(project / rb_dir / "observed.json", observed)
    for row in frozen["drafts"]:
        binding = bindings[row["source_segment_id"]]
        prior = draft_record(receipt, binding)
        if prior and prior["phase"] == "creation_unknown":
            raise ValueError("创建结果未知，先按实采节点解决原记录再收口")
        update_draft_record(project, receipt, binding, node_id=row["node_id"], phase="node_observed",
                            structured_readback_verified=True, readback_path=rb_dir.as_posix())
    state.update(phase="structured_readback_verified", readback_path=rb_dir.as_posix())
    state.pop("screenshots", None)
    write_json(project / DELIVERY_RECEIPT, receipt)


def write_creative(project: Path, *, host_browser, capture_dir: Path | None = None, segments=None) -> dict[str, Any]:
    project = project.resolve()
    with draft_delivery_lock(project), ExitStack() as session:
        packet, canvas, entry = creative_packet(project)
        url, project_id = canvas["target_url"], canvas["target_project_id"]
        groups = packet["groups"]
        selected = None
        if segments is not None:
            values = [segments] if isinstance(segments, str) else segments
            selected = {part.strip() for value in values for part in value.split(",")}
            unknown = selected - {g["id"] for g in groups}
            if unknown or not selected:
                raise ValueError(f"--segments 含空值或未知段号：{sorted(unknown)}")
        source = {
            "artifact_id": packet["artifact_id"],
            "revision": packet["revision"],
            "prompt_path": packet["prompt_path"],
            "prompt_sha256": packet["prompt_sha256"],
        }
        receipt = load_draft_receipt(project)
        if not _creative_target_matches(receipt, canvas):
            raise ValueError("画布回执指向其他目标")
        receipt_scoped = all(receipt.get(f) == canvas[f] for f in ("target_url", "target_project_id"))
        plan = creative_creation_plan(packet, canvas, entry)
        bindings = plan_bindings(project, plan)
        receipt.update(target_url=url, target_project_id=project_id, canvas_file=plan["canvas_file"])
        state_key = _creative_state_key(packet)
        state = receipt.setdefault(state_key, {**source, "nodes": {}, "assets": {}, "action_videos": {}})
        if any(state.get(f, receipt[f]) != receipt[f] for f in ("target_url", "target_project_id", "canvas_file")):
            raise ValueError("本版草稿回执指向其他画布")
        state.setdefault("action_videos", {})

        def save():
            marker = state.get("creating", {})
            if marker.get("field") == "nodes":
                _record_creative_attempt(project, receipt, plan, bindings[marker["key"]], marker)
            else:
                write_json(project / DELIVERY_RECEIPT, receipt)

        if state.get("creating", {}).get("field") == "nodes":
            save()
        existing = read_draft_delivery(project, plan, entry, bindings)
        for segment_id, record in existing.items():
            if record["status"] == "unknown":
                raise ValueError(f"{segment_id} 创建结果未知，先运行 resolve-creation 核原画布")
            marker = state.get("creating", {})
            if (marker.get("field"), marker.get("key")) != ("nodes", segment_id):
                original = state["nodes"].setdefault(segment_id, record["node_id"])
                if original != record["node_id"]:
                    raise ValueError(f"{segment_id} 已绑定原草稿节点 {record['node_id']}")

        materials = {m["reference"][1:]: m for g in groups for m in g["materials"]}
        images = {k: m for k, m in materials.items() if _media_kind(m) == "image"}
        action_videos = {k: m for k, m in materials.items() if _media_kind(m) == "video"}
        required_faces = {ref["key"] for draft in plan["drafts"] for ref in draft["references"]
                          if ref["requires_face_certification"]}

        image_preloads = ExitStack()
        workspace = session.enter_context(open_workspace(
            host_browser, url, project_id, image_preload_scope=image_preloads,
            **canvas_file_kwargs(resolve_canvas_file(canvas))))
        page = workspace.page
        page.set_viewport_size({"width": 2480, "height": 1660})
        page.get_by_role("button", name="适应视图", exact=True).wait_for(timeout=60000)
        ui = RedframeVideoDraftUI(page, project_id, url, workspace=workspace)
        ui.close_dialog()

        history = [v for k, v in reversed(receipt.items())
                   if receipt_scoped and k.startswith("creative_") and k != state_key and isinstance(v, dict)
                   and all(v.get(f, receipt[f]) == receipt[f] for f in ("target_url", "target_project_id", "canvas_file"))]
        def revision_number(prior):
            match = re.fullmatch(r"R(\d+)", str(prior.get("revision", "")), re.I)
            return int(match[1]) if match else -1

        history.sort(key=revision_number, reverse=True)
        state.update(target_url=url, target_project_id=project_id, canvas_file=plan["canvas_file"])
        states = [state, *history]
        prior_asset_ids = {aid for s in states for aid in s.get("assets", {}).values()}
        read_images = _cached_outputs(_read_images_batched, _image_output_path)
        read_videos = _cached_outputs(_read_videos_batched, _video_output_path)
        initial_graph = workspace.read_canvas()
        init_nodes = _nodes(initial_graph)
        cand_img_nodes = [
            n for n in init_nodes.values()
            if n.get("type") in {"remote-imageNode", "remote-imageGenerationNode"} and _image_output_path(n)
        ]
        init_hashes = _find_source_hashes(ui, cand_img_nodes, images, states, "assets", read_images, _image_output_path)
        _restore_source_bindings(state, history, "assets", images, init_hashes)
        by_hash: dict[str, str] = {}
        for n in sorted(
            cand_img_nodes,
            key=lambda x: (x.get("type") != "remote-imageGenerationNode", x["id"] not in prior_asset_ids, x["id"]),
        ):
            h = init_hashes.get(n["id"])
            if h and h not in by_hash:
                by_hash[h] = n["id"]

        available_images = {key: state["assets"].get(key) for key in images
                            if init_hashes.get(state["assets"].get(key)) == images[key]["sha256"]}
        for key, material in images.items():
            if material["sha256"] in by_hash:
                available_images.setdefault(key, by_hash[material["sha256"]])
        configure, durations, actions, prior_slots = _plan_draft_updates(
            workspace, groups, states, initial_graph, available_images, canvas, existing, selected)
        observed_canvas_title = ui.ensure_canvas_title(canvas["canvas_title"])
        created_asset_labels: dict[str, str] = {}
        for key, mat in images.items():
            if key in state["assets"] and state["assets"][key] in init_nodes and init_hashes.get(state["assets"][key]) == mat["sha256"]:
                aid = state["assets"][key]
                marker = state.get("creating")
                if isinstance(marker, dict) and (marker.get("field"), marker.get("key")) == ("assets", key):
                    state.pop("creating", None)
                    save()
                    created_asset_labels[aid] = _card_display_name(key, mat, "image")
                old_lbl = str(_label(init_nodes[aid]) or "")
                if init_nodes[aid].get("type") == "remote-imageNode" and old_lbl.startswith("1:1参考｜"):
                    created_asset_labels[aid] = _card_display_name(key, mat, "image")
                print("已绑定源卡", key, aid, flush=True)
                continue
            if mat["sha256"] in by_hash:
                aid = by_hash[mat["sha256"]]
                state["assets"][key] = aid
                marker = state.get("creating")
                if isinstance(marker, dict) and (marker.get("field"), marker.get("key")) == ("assets", key):
                    state.pop("creating", None)
                    created_asset_labels[aid] = _card_display_name(key, mat, "image")
                save()
                old_lbl = str(_label(init_nodes[aid]) or "")
                if init_nodes[aid].get("type") == "remote-imageNode" and old_lbl.startswith("1:1参考｜"):
                    created_asset_labels[aid] = _card_display_name(key, mat, "image")
                print("复用同哈希源卡", key, aid, flush=True)
                continue
            was_known = key in state["assets"]
            name = _card_display_name(key, mat, "image")
            ident = _reuse_or_create(
                ui, state, "assets", key, name,
                lambda x, y, p=Path(mat["abs_path"]): ui.upload_source(p, x, y),
                save, expected_hash=mat["sha256"], digest_media=read_images, reload_after_rename=False,
            )
            if not was_known:
                created_asset_labels[ident] = name
            print("素材卡", key, ident, flush=True)

        cand_vid_nodes = [
            n for n in init_nodes.values()
            if n.get("type") == "remote-videoNode" and _video_output_path(n)
        ]
        init_vid_hashes = _find_source_hashes(ui, cand_vid_nodes, action_videos, states, "action_videos", read_videos, _video_output_path)
        _restore_source_bindings(state, history, "action_videos", action_videos, init_vid_hashes)
        vid_by_hash: dict[str, str] = {}
        for n in sorted(cand_vid_nodes, key=lambda x: x["id"]):
            h = init_vid_hashes.get(n["id"])
            if h and h not in vid_by_hash:
                vid_by_hash[h] = n["id"]

        for key, mat in action_videos.items():
            if (
                key in state["action_videos"]
                and state["action_videos"][key] in init_nodes
                and init_vid_hashes.get(state["action_videos"][key]) == mat["sha256"]
            ):
                vid = state["action_videos"][key]
                marker = state.get("creating")
                if isinstance(marker, dict) and (marker.get("field"), marker.get("key")) == ("action_videos", key):
                    state.pop("creating", None)
                    save()
                    created_asset_labels[vid] = _card_display_name(key, mat, "video")
                print("已绑定动作视频卡", key, vid, flush=True)
                continue
            if mat["sha256"] in vid_by_hash:
                vid = vid_by_hash[mat["sha256"]]
                state["action_videos"][key] = vid
                marker = state.get("creating")
                if isinstance(marker, dict) and (marker.get("field"), marker.get("key")) == ("action_videos", key):
                    state.pop("creating", None)
                    created_asset_labels[vid] = _card_display_name(key, mat, "video")
                save()
                print("复用同哈希动作视频卡", key, vid, flush=True)
                continue
            was_known = key in state["action_videos"]
            name = _card_display_name(key, mat, "video")
            ident = _reuse_or_create(
                ui, state, "action_videos", key, name,
                lambda x, y, p=Path(mat["abs_path"]): ui.upload_video_source(p, x, y),
                save, expected_hash=mat["sha256"], reload_after_rename=False, expected_media="video", digest_media=read_videos,
            )
            if not was_known:
                created_asset_labels[ident] = name
            print("动作视频卡", key, ident, flush=True)

        if created_asset_labels:
            graph = workspace.read_canvas()
            staged_assets = deepcopy(graph)
            for ident, name in created_asset_labels.items():
                _nodes(staged_assets)[ident]["data"]["label"] = name
            if graph != staged_assets:
                workspace.write_canvas(graph, staged_assets)
            _reload(ui)

        graph = workspace.read_canvas()
        nodes = _nodes(graph)
        image_checks = {}
        video_checks = {}
        if images:
            image_checks = read_images(ui, [nodes[state["assets"][k]] for k in images])
            if any(image_checks.get(state["assets"][k]) != m["sha256"] for k, m in images.items()):
                raise ValueError("源素材卡的实际字节与视频提示词不符")
        if action_videos:
            video_checks = read_videos(ui, [nodes[state["action_videos"][k]] for k in action_videos])
            if any(video_checks.get(state["action_videos"][k]) != m["sha256"] for k, m in action_videos.items()):
                raise ValueError("动作视频卡的实际字节与视频提示词不符")

        state["source_outputs"] = {
            **{i: {"path": _image_output_path(nodes[i]), "sha256": sha} for i, sha in image_checks.items()},
            **{i: {"path": _video_output_path(nodes[i]), "sha256": sha} for i, sha in video_checks.items()}}
        attempts = receipt.setdefault("face_certification_attempts", {})
        for key in sorted(required_faces):
            aid = state["assets"][key]
            print("人脸认证", key, aid, flush=True)
            ui.ensure_face_certification(
                aid, images[key]["sha256"], attempts, save,
                verified_source=(_image_output_path(nodes[aid]), image_checks[aid]),
            )

        char_ids = [state["assets"][k] for k, m in images.items() if _asset_bucket(k, m) == "character"]
        scene_ids = [state["assets"][k] for k, m in images.items() if _asset_bucket(k, m) == "scene"]
        prop_image_ids = [state["assets"][k] for k, m in images.items() if _asset_bucket(k, m) == "prop"]
        storyboard_ids = [state["assets"][k] for k, m in images.items() if _asset_bucket(k, m) == "storyboard"]
        action_video_ids = [state["action_videos"][k] for k in action_videos]
        size_hints = probe_canvas_media_sizes(
            workspace,
            graph,
            _image_card_sizes(images, state["assets"]) | _video_card_sizes(action_videos, state["action_videos"]),
        )

        old_ids = {ident for prior in history for ident in prior.get("nodes", {}).values()}
        if configure and not prior_slots:
            pre_positions, _ = _layout_five_zones(
                graph, char_ids=char_ids, scene_ids=scene_ids, prop_image_ids=prop_image_ids,
                action_video_ids=action_video_ids, storyboard_ids=storyboard_ids,
                draft_ids=list(state["nodes"].values()), size_hints=size_hints)
            if pre_positions:
                _position(ui, pre_positions, True)
                _fit(ui)

        created_node_labels: dict[str, str] = {}
        for group in configure:
            was_known = group["id"] in state["nodes"]

            def save_baseline(before_ids):
                state["creating"]["before_ids"] = before_ids
                update_draft_record(project, receipt, bindings[group["id"]], previous_node_ids=before_ids)

            ident = _reuse_or_create(
                ui, state, "nodes", group["id"], group["node_name"],
                lambda x, y: ui._new_node(x, y, menu_name="视频", generation_kind="remote-videoGenerationNode",
                                          save_baseline=save_baseline),
                save, reload_after_rename=False, superseded_ids=old_ids,
            )
            actions[group["id"]] = "resumed" if was_known else "created"
            if not was_known:
                created_node_labels[ident] = group["node_name"]
            print("草稿节点", group["id"], ident, flush=True)
        if created_node_labels:
            graph = workspace.read_canvas()
            staged_nodes = deepcopy(graph)
            for ident, name in created_node_labels.items():
                _nodes(staged_nodes)[ident]["data"]["label"] = name
            for ident in created_node_labels:
                _video_data(_nodes(graph)[ident])
            if graph != staged_nodes:
                workspace.write_canvas(graph, staged_nodes)
            _reload(ui)

        draft_id_list = [state["nodes"][g["id"]] for g in groups]
        if configure:
            draft_positions, _ = _layout_five_zones(
                workspace.read_canvas(), char_ids=char_ids, scene_ids=scene_ids, prop_image_ids=prop_image_ids,
                action_video_ids=action_video_ids, storyboard_ids=storyboard_ids,
                draft_ids=draft_id_list, size_hints=size_hints)
            _position(ui, draft_positions, True)
            _wire_image_slots(ui, configure, state)
        for ident, seconds in durations.items():
            _video_data(_nodes(workspace.read_canvas())[ident])
            _set_duration(ui, ident, seconds)
        for group in configure:
            _configure_creative(ui, group, state["nodes"][group["id"]], state["assets"], canvas)
            print("已配置草稿素材与时长", group["id"], flush=True)

        graph = workspace.read_canvas()
        staged = deepcopy(graph)
        obs_nodes = _nodes(graph)
        next_nodes = _nodes(staged)
        slots = {i: prior_slots[i] for i in draft_id_list if i in prior_slots
                 and init_nodes[i]["data"].get("localReferences") == obs_nodes[i]["data"].get("localReferences")}
        missing_slots = [obs_nodes[i] for i in draft_id_list if i not in slots]
        if missing_slots:
            slots.update(_digest_slots_batched(workspace, missing_slots))
        expected_rows = []
        for group, intent in zip(groups, plan["drafts"], strict=True):
            ident = state["nodes"][group["id"]]
            if actions[group["id"]] in {"unchanged_reused", "in_place_updated"}:
                before = init_nodes[ident]["data"]
                current = _video_data(obs_nodes[ident])
                if (any(before.get(k) != current.get(k) for k in ("label", "prompt", "promptModel", "localReferences"))
                        or current["duration"] != group["generate_duration_seconds"]
                        or [e for e in graph["edges"] if e["target"] == ident] !=
                           [e for e in initial_graph["edges"] if e["target"] == ident]):
                    raise ValueError(f"{ident} 在复用期间发生变化，请重新核对草稿")
            protected = actions[group["id"]] == "generated_reused"
            if protected and obs_nodes[ident] != init_nodes[ident]:
                raise ValueError(f"{ident} 已生成节点在复用期间变化")
            _, identities, tokens, _ = _collect(group, ident, graph, state["assets"], slots[ident],
                                                 read_source=protected)
            inherited = actions[group["id"]] in {"generated_reused", "unchanged_reused"}
            expected_intent = {**intent, "label": init_nodes[ident]["data"]["label"]} if inherited else intent
            expected_rows.append(_freeze_creative_row(expected_intent, graph, ident, identities, slots[ident]))
            if inherited:
                continue
            prompt, rich = _serialize_creative(group, identities, tokens)
            next_nodes[ident]["data"].update(label=group["node_name"], prompt=prompt, promptModel=rich)
        obsolete = {i for i in old_ids.difference(draft_id_list) if clean_video_draft(obs_nodes.get(i))}
        if obsolete:
            staged["nodes"] = [n for n in staged["nodes"] if n["id"] not in obsolete]
            staged["edges"] = [e for e in staged["edges"] if e["source"] not in obsolete and e["target"] not in obsolete]
        frozen = {**plan, "drafts": expected_rows}
        frozen_sha = sha256_json(frozen)
        if graph != staged:
            workspace.write_canvas(graph, staged)
        if graph != staged or durations or configure:
            _reload(ui)
        observed_canvas_title = ui.ensure_canvas_title(canvas["canvas_title"])

        post_graph = workspace.read_canvas()
        final_positions, managed_assets = _layout_five_zones(
            post_graph,
            char_ids=char_ids,
            scene_ids=scene_ids,
            prop_image_ids=prop_image_ids,
            action_video_ids=action_video_ids,
            storyboard_ids=storyboard_ids,
            draft_ids=draft_id_list,
            size_hints=size_hints,
        )
        _position(ui, final_positions, True)

        graph = workspace.read_canvas()
        obs_nodes = _nodes(graph)
        slots = _digest_slots_batched(workspace, [obs_nodes[i] for i in draft_id_list])
        source_ids = sorted({state["assets"][key] for key in images})
        image_outputs = {}
        for i in range(0, len(source_ids), 12):
            image_outputs.update({output["node_id"]: output for output in workspace.digest_image_outputs(
                [obs_nodes[ident] for ident in source_ids[i:i + 12]])})
        if action_videos:
            checked_v = _read_videos_batched(ui, [obs_nodes[i] for i in sorted(set(action_video_ids))])
            if any(checked_v.get(state["action_videos"][k]) != m["sha256"] for k, m in action_videos.items()):
                raise ValueError("刷新后动作视频卡字节变化")
        models = {"reference": ("Seedance 2.5", {"providerId": _SEEDANCE_MODEL[0], "modelId": _SEEDANCE_MODEL[1], "mode": _SEEDANCE_REFERENCE_MODES})}
        rows = [
            _observed_creative_row(intent, expected, graph, slots[expected["node_id"]], image_outputs,
                                   state, group, models, read_source=actions[group["id"]] == "generated_reused")
            for group, intent, expected in zip(groups, plan["drafts"], expected_rows, strict=True)
        ]
        observed_doc = {
            "mode": plan["mode"],
            "phase": "after_refresh",
            "revision": entry["revision"],
            "target_url": url,
            "target_project_id": project_id,
            "canvas_file": plan["canvas_file"],
            "frozen_sha256": frozen_sha,
            "drafts": rows,
        }
        formal_report = compare_creative_readback(frozen, observed_doc)
        if not formal_report["ok"]:
            raise ValueError(f"刷新后红帧草稿与写前计划不符：{formal_report['differences']}")
        rb_dir = DELIVERY_RECEIPT.parent / "草稿回读" / f"creative-{frozen_sha[:16]}"
        _checkpoint_structured_readback(
            project, rb_dir, receipt, state, bindings, frozen, observed_doc)
        shot_dir = Path(capture_dir) if capture_dir is not None else (project / rb_dir / "screenshots")
        managed_asset_set = set(managed_assets) | set(state["assets"].values()) | set(state["action_videos"].values())
        label_map = (
            {nid: str(_label(obs_nodes[nid]) or nid) for nid in managed_asset_set if nid in obs_nodes}
            | {v: k for k, v in state["assets"].items()}
            | {v: k for k, v in state["action_videos"].items()}
            | {v: k for k, v in state["nodes"].items()}
        )
        img_wait_ids = {
            nid for nid, n in obs_nodes.items()
            if n.get("type") in {"remote-imageNode", "remote-imageGenerationNode"}
            and _image_output_path(n)
        }
        image_preloads.close()
        _reload(ui)
        layout_report = verify_and_capture_layout(
            page,
            asset_ids=managed_asset_set,
            image_ids=img_wait_ids,
            draft_ids=set(state["nodes"].values()),
            label_map=label_map,
            capture_dir=shot_dir,
        )
        if (digest(project_path(project, entry["path_or_url"])) != entry["checksum"]
                or entry not in load_manifest(project)["artifacts"]
                or not artifact_is_adopted(entry, load_project_state(project), project)):
            raise ValueError("草稿写入期间，已采用视频提示词发生变化，保留原节点待核")
        formal_report.update(canvas_title=observed_canvas_title, draft_count=len(rows), layout_verification=layout_report)
        receipt["canvas_title"] = observed_canvas_title
        state.update(
            phase="readback_complete",
            segment_actions=actions,
            canvas_title=observed_canvas_title,
            rows=rows,
            managed_assets=managed_assets,
            readback_path=rb_dir.as_posix(),
            screenshots=layout_report["screenshots"],
        )
        publish_draft_readback(project, plan, {"frozen": frozen, "observed": observed_doc,
                                              "formal_readback": formal_report}, directory=rb_dir, receipt=receipt)
        return {
            "ok": True,
            "canvas_title": observed_canvas_title,
            "draft_count": len(rows),
            "reused_unchanged_segments": sum(action in {"unchanged_reused", "generated_reused"} for action in actions.values()),
            "updated_in_place_segments": list(actions.values()).count("in_place_updated"),
            "created_segments": len(created_node_labels),
            "pruned_obsolete_draft_nodes": len(obsolete),
            "readback_path": rb_dir.as_posix(),
            "receipt_path": DELIVERY_RECEIPT.as_posix(),
            "min_gap_px": layout_report["min_gap_px"],
            "screenshots": layout_report["screenshots"],
        }


def verify_creative_canvas(project: Path, *, host_browser, capture_dir: Path | None = None) -> dict[str, Any]:
    project = project.resolve()
    packet, canvas, _ = creative_packet(project, require_title=False)
    url, project_id = canvas["target_url"], canvas["target_project_id"]
    receipt = load_draft_receipt(project)
    if not _creative_target_matches(receipt, canvas):
        raise ValueError("画布回执指向其他目标")
    state_key = _creative_state_key(packet)
    state = receipt.get(state_key)
    if not isinstance(state, dict) or not state.get("nodes"):
        raise ValueError(f"未找到修订 {packet['revision']} 已写入画布的草稿回执，请先运行 write-creative")
    rb_rel = state.get("readback_path") or (DELIVERY_RECEIPT.parent / "草稿回读" / f"verify-{packet['revision']}").as_posix()
    shot_dir = Path(capture_dir) if capture_dir is not None else (project / rb_rel / "screenshots")
    def _graph_signature(g: dict[str, Any]) -> tuple:
        ns = sorted(
            (n.get("id"), n.get("type"), round(float((n.get("position") or {}).get("x", 0)), 1),
             round(float((n.get("position") or {}).get("y", 0)), 1), (n.get("data") or {}).get("label"),
             (n.get("data") or {}).get("prompt"))
            for n in (g.get("nodes") or []) if isinstance(n, dict)
        )
        es = sorted(
            (e.get("source"), e.get("target"), e.get("sourceHandle"), e.get("targetHandle"))
            for e in (g.get("edges") or []) if isinstance(e, dict)
        )
        return (ns, es)

    with open_workspace(host_browser, url, project_id, **canvas_file_kwargs(resolve_canvas_file(canvas))) as workspace:
        before_graph = workspace.read_canvas()
        before_sig = _graph_signature(before_graph)
        obs_nodes = _nodes(before_graph)
        asset_ids = (
            set(state.get("managed_assets") or [])
            | set((state.get("assets") or {}).values())
            | set((state.get("action_videos") or {}).values())
        )
        missing = asset_ids - obs_nodes.keys()
        if missing:
            raise ValueError(f"登记的素材卡已缺失：{sorted(missing)}")
        images = {
            nid for nid, n in obs_nodes.items()
            if n.get("type") in {"remote-imageNode", "remote-imageGenerationNode"}
            and _image_output_path(n)
        }
        label_map = (
            {nid: str(_label(obs_nodes[nid]) or nid) for nid in asset_ids}
            | {v: k for k, v in (state.get("assets") or {}).items()}
            | {v: k for k, v in (state.get("action_videos") or {}).items()}
            | {v: k for k, v in (state.get("nodes") or {}).items()}
        )
        page = workspace.page
        layout_report = verify_and_capture_layout(
            page,
            asset_ids=asset_ids,
            image_ids=images,
            draft_ids=set((state.get("nodes") or {}).values()),
            label_map=label_map,
            capture_dir=shot_dir,
        )
        after_sig = _graph_signature(workspace.read_canvas())
        if before_sig != after_sig:
            raise ValueError("只读截图核验期间画布节点位置、标题正文或连线意外变动")
    return {
        "ok": True,
        "mode": "verify_only",
        "revision": packet["revision"],
        **layout_report,
    }
