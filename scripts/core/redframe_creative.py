"""Deliver adopted creative video.prompt segments to Redframe canvas and publish verified readback."""
from __future__ import annotations

import math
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
    _SEEDANCE_MODEL,
    _SEEDANCE_REFERENCE_MODES,
    RedframeVideoDraftUI,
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
    open_workspace,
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
            live = _nodes(workspace.read_canvas())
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


def _observed_creative_row(intent, expected, graph, slots, image_outputs, state, group, models):
    node_id = expected["node_id"]
    nodes = _nodes(graph)
    data, identities, _, _ = _collect(group, node_id, graph, state["assets"], slots)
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
        node_id, data, ordered, [ref["kind"] for ref in intent["references"]], models, linked=True)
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
    ntype = node.get("type")
    data = node.get("data") or {}
    label = str(data.get("label") or "").lower()
    if ntype == "remote-videoGenerationNode":
        ratio_s = str(data.get("ratio") or "9:16")
        if ratio_s in {"9:16", "2:3", "3:4"}:
            return (220.0, 480.0)
        return (220.0, 340.0)
    if ntype == "remote-videoNode":
        return (198.0, 520.0)
    if ntype == "remote-imageGenerationNode":
        ratio_s = str(data.get("ratio") or "")
        if ratio_s == "4:3" or "outfit" in label:
            return (338.0, 410.0)
        if ratio_s == "16:9":
            return (445.0, 410.0)
        if ratio_s == "1:1":
            return (258.0, 410.0)
        if ratio_s == "9:16" or label.startswith("sup-"):
            return (220.0, 450.0)
        return (220.0, 410.0)
    height = _IMAGE_CARD_HEIGHT if ntype == "remote-imageNode" else 360.0
    if "outfit" in label:
        return (338.0, height)
    if "head" in label:
        return (198.0, height)
    return (240.0, height)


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
    if (
        key.startswith(("AST-CH-", "F1-", "F2-", "M1-"))
        or bool(roles & {"character", "identity"})
        or ("FILM-LOOK" in key)
    ):
        return "character"
    if (
        key.startswith(("AST-ENV-", "AST-LOC-"))
        or "SCENE" in key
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
    if count <= 2:
        return max(1, count)
    if count <= 6:
        return 3
    if count <= 12:
        return 4
    return 5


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
    draft_ids: list[str],
    size_hints: dict[str, tuple[float, float]] | None = None,
    start_x: float = 120.0,
    top_y: float = 400.0,
) -> tuple[dict[str, tuple[float, float]], list[str]]:
    """Arrange canvas left-to-right: Character -> Environment -> Product/Action -> Storyboard -> Video Drafts."""
    nodes = _nodes(graph)
    edges = graph.get("edges") or []
    hints = size_hints or {}
    c_ids = list(dict.fromkeys(char_ids))
    s_ids = list(dict.fromkeys(scene_ids))
    p_ids = list(dict.fromkeys(prop_image_ids))
    v_ids = list(dict.fromkeys(action_video_ids))
    sb_ids = list(dict.fromkeys(storyboard_ids))
    d_ids = list(dict.fromkeys(draft_ids))
    explicit = set(c_ids) | set(s_ids) | set(p_ids) | set(v_ids) | set(sb_ids) | set(d_ids)

    head_gen_ids = sorted(
        (nid for nid, n in nodes.items()
         if nid not in explicit and n.get("type") == "remote-imageGenerationNode"
         and "HEAD" in str(_label(n) or "").upper()),
        key=lambda nid: str(_label(nodes[nid]) or nid),
    )
    outfit_gen_ids = sorted(
        (nid for nid, n in nodes.items()
         if nid not in explicit and n.get("type") == "remote-imageGenerationNode"
         and "OUTFIT" in str(_label(n) or "").upper()),
        key=lambda nid: str(_label(nodes[nid]) or nid),
    )
    gen_set = set(head_gen_ids) | set(outfit_gen_ids)
    out_targets: dict[str, set[str]] = {}
    for e in edges:
        src, tgt = e.get("source"), e.get("target")
        if src and tgt:
            out_targets.setdefault(src, set()).add(tgt)

    tpl_ids = sorted(
        (nid for nid, n in nodes.items()
         if nid not in explicit and n.get("type") == "remote-imageNode"
         and bool(out_targets.get(nid)) and out_targets[nid] <= gen_set),
        key=lambda nid: (0 if "head" in str(_label(nodes[nid]) or "").lower() else 1, str(_label(nodes[nid]) or nid)),
    )
    sb_set = set(sb_ids)
    extra_prop_ids = sorted(
        (nid for nid, n in nodes.items()
         if nid not in explicit and nid not in set(tpl_ids)
         and n.get("type") == "remote-imageNode"
         and bool(out_targets.get(nid, set()) & sb_set)),
        key=lambda nid: str(_label(nodes[nid]) or nid),
    )
    all_managed = explicit | gen_set | set(tpl_ids) | set(extra_prop_ids)
    history_ids = sorted(
        (nid for nid in nodes if nid not in all_managed),
        key=lambda nid: str(_label(nodes[nid]) or nid),
    )

    eff_y = top_y
    positions: dict[str, tuple[float, float]] = {}

    def place_grid(ids: list[str], cols: int, gx: float, gy: float, x0: float, y0: float) -> tuple[float, float]:
        if not ids:
            return x0, y0
        max_r = x0
        cur_y = y0
        for r_idx in range(0, len(ids), cols):
            row = ids[r_idx:r_idx + cols]
            cx = x0
            row_h = 0.0
            for nid in row:
                fb_w, fb_h = _fallback_node_size(nodes.get(nid) or {})
                hw, hh = hints.get(nid, (0.0, 0.0))
                w = max(fb_w, float(hw))
                h = max(fb_h, float(hh))
                positions[nid] = (round(cx, 1), round(cur_y, 1))
                max_r = max(max_r, cx + w)
                cx += w + gx
                row_h = max(row_h, h)
            cur_y += row_h + gy
        return max_r, cur_y - gy

    INTRA_X, INTRA_Y = 36.0, 48.0
    SUB_X, ZONE_X = 64.0, 140.0
    band_left = -1200.0 if (tpl_ids or gen_set) else start_x
    cur_x = band_left
    main_bottom = eff_y

    # Zone 1: Character generation chain (Template -> Headshot -> Outfit) + 1x4 Character Boards (2 per row)
    z1_touched = False
    for chain_col, after_gap in ((tpl_ids, INTRA_X), (head_gen_ids, INTRA_X), (outfit_gen_ids, 48.0)):
        if chain_col:
            r_edge, b_edge = place_grid(chain_col, 1, INTRA_X, INTRA_Y, cur_x, eff_y)
            cur_x = r_edge + after_gap
            main_bottom = max(main_bottom, b_edge)
            z1_touched = True
    if c_ids:
        r_edge, b_edge = place_grid(c_ids, 2, INTRA_X, INTRA_Y, cur_x, eff_y)
        cur_x = r_edge
        main_bottom = max(main_bottom, b_edge)
        z1_touched = True
    elif z1_touched:
        cur_x -= 48.0
    if z1_touched:
        cur_x += ZONE_X

    # Zone 2: Environment assets (2 per row)
    if s_ids:
        r_edge, b_edge = place_grid(s_ids, 2, INTRA_X, INTRA_Y, cur_x, eff_y)
        cur_x = r_edge + ZONE_X
        main_bottom = max(main_bottom, b_edge)

    # Zone 3: Product stills / props + Action/Application reference videos
    all_props = p_ids + extra_prop_ids
    z3_right = cur_x
    if all_props:
        p_cols = 2 if len(all_props) <= 6 else 3
        r_stills, b_edge = place_grid(all_props, p_cols, INTRA_X, INTRA_Y, cur_x, eff_y)
        z3_right = r_stills
        main_bottom = max(main_bottom, b_edge)
        vid_x = r_stills + SUB_X
    else:
        vid_x = cur_x
    if v_ids:
        v_cols = 2 if len(v_ids) <= 4 else 3
        r_vids, b_edge = place_grid(v_ids, v_cols, INTRA_X, INTRA_Y, vid_x, eff_y)
        z3_right = max(z3_right, r_vids)
        main_bottom = max(main_bottom, b_edge)
    if all_props or v_ids:
        cur_x = z3_right + ZONE_X

    # Zone 4: Storyboard supplements (2 per row)
    if sb_ids:
        r_edge, b_edge = place_grid(sb_ids, 2, INTRA_X, INTRA_Y, cur_x, eff_y)
        cur_x = r_edge + ZONE_X
        main_bottom = max(main_bottom, b_edge)

    # Zone 5: Video generation draft nodes (flexible columns by segment count)
    if d_ids:
        _, b_edge = place_grid(d_ids, _draft_columns(len(d_ids)), 60.0, 78.0, cur_x, eff_y)
        main_bottom = max(main_bottom, b_edge)

    managed_assets = [nid for nid in positions if nid not in set(d_ids)]

    # History / Superseded candidates: neatly parked below the main 5-zone band
    if history_ids:
        hist_y = round(main_bottom + 240.0, 1)
        place_grid(history_ids, 4, 48.0, 56.0, band_left, hist_y)

    return positions, managed_assets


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


def write_creative(project: Path, *, host_browser, capture_dir: Path | None = None) -> dict[str, Any]:
    project = project.resolve()
    with draft_delivery_lock(project), ExitStack() as session:
        packet, canvas, entry = creative_packet(project)
        url, project_id = canvas["target_url"], canvas["target_project_id"]
        groups = packet["groups"]
        source = {
            "artifact_id": packet["artifact_id"],
            "revision": packet["revision"],
            "prompt_path": packet["prompt_path"],
            "prompt_sha256": packet["prompt_sha256"],
        }
        receipt = load_draft_receipt(project)
        if not _creative_target_matches(receipt, canvas):
            raise ValueError("画布回执指向其他目标")
        plan = creative_creation_plan(packet, canvas, entry)
        bindings = plan_bindings(project, plan)
        receipt.update(target_url=url, target_project_id=project_id, canvas_file=plan["canvas_file"])
        state_key = _creative_state_key(packet)
        state = receipt.setdefault(state_key, {**source, "nodes": {}, "assets": {}, "action_videos": {}})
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
        observed_canvas_title = ui.ensure_canvas_title(canvas["canvas_title"])

        prior_asset_ids = {
            aid
            for k, v in receipt.items()
            if k != state_key and isinstance(v, dict) and isinstance(v.get("assets"), dict)
            for aid in v["assets"].values()
        }
        init_nodes = _nodes(workspace.read_canvas())
        cand_img_nodes = [
            n for n in init_nodes.values()
            if n.get("type") in {"remote-imageNode", "remote-imageGenerationNode"} and _image_output_path(n)
        ]
        init_hashes = _read_images_batched(ui, cand_img_nodes) if cand_img_nodes else {}
        by_hash: dict[str, str] = {}
        for n in sorted(
            cand_img_nodes,
            key=lambda x: (x.get("type") != "remote-imageGenerationNode", x["id"] not in prior_asset_ids, x["id"]),
        ):
            h = init_hashes.get(n["id"])
            if h and h not in by_hash:
                by_hash[h] = n["id"]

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
                save, expected_hash=mat["sha256"], reload_after_rename=False,
            )
            if not was_known:
                created_asset_labels[ident] = name
            print("素材卡", key, ident, flush=True)

        cand_vid_nodes = [
            n for n in init_nodes.values()
            if n.get("type") == "remote-videoNode" and _video_output_path(n)
        ]
        init_vid_hashes = _read_videos_batched(ui, cand_vid_nodes) if cand_vid_nodes else {}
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
                save, expected_hash=mat["sha256"], reload_after_rename=False, expected_media="video",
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
        if images:
            image_checks = _read_images_batched(ui, [nodes[state["assets"][k]] for k in images])
            if any(image_checks.get(state["assets"][k]) != m["sha256"] for k, m in images.items()):
                raise ValueError("源素材卡的实际字节与视频提示词不符")
        if action_videos:
            video_checks = _read_videos_batched(ui, [nodes[state["action_videos"][k]] for k in action_videos])
            if any(video_checks.get(state["action_videos"][k]) != m["sha256"] for k, m in action_videos.items()):
                raise ValueError("动作视频卡的实际字节与视频提示词不符")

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
        size_hints = _image_card_sizes(images, state["assets"]) | _video_card_sizes(action_videos, state["action_videos"])

        pre_positions, _ = _layout_five_zones(
            graph,
            char_ids=char_ids,
            scene_ids=scene_ids,
            prop_image_ids=prop_image_ids,
            action_video_ids=action_video_ids,
            storyboard_ids=storyboard_ids,
            draft_ids=[state["nodes"][g["id"]] for g in groups if g["id"] in state["nodes"]],
            size_hints=size_hints,
        )
        if pre_positions:
            _position(ui, pre_positions)
            _fit(ui)

        created_node_labels: dict[str, str] = {}
        for group in groups:
            was_known = group["id"] in state["nodes"]

            def save_baseline(before_ids):
                state["creating"]["before_ids"] = before_ids
                update_draft_record(project, receipt, bindings[group["id"]], previous_node_ids=before_ids)

            ident = _reuse_or_create(
                ui, state, "nodes", group["id"], group["node_name"],
                lambda x, y: ui._new_node(x, y, menu_name="视频", generation_kind="remote-videoGenerationNode",
                                          save_baseline=save_baseline),
                save, reload_after_rename=False,
            )
            if not was_known:
                created_node_labels[ident] = group["node_name"]
            print("草稿节点", group["id"], ident, flush=True)
        if created_node_labels:
            graph = workspace.read_canvas()
            staged_nodes = deepcopy(graph)
            for ident, name in created_node_labels.items():
                _nodes(staged_nodes)[ident]["data"]["label"] = name
            if graph != staged_nodes:
                workspace.write_canvas(graph, staged_nodes)
            _reload(ui)

        graph_now = workspace.read_canvas()
        draft_id_list = [state["nodes"][g["id"]] for g in groups]
        draft_positions, _ = _layout_five_zones(
            graph_now,
            char_ids=char_ids,
            scene_ids=scene_ids,
            prop_image_ids=prop_image_ids,
            action_video_ids=action_video_ids,
            storyboard_ids=storyboard_ids,
            draft_ids=draft_id_list,
            size_hints=size_hints,
        )
        _position(ui, draft_positions)
        _wire_image_slots(ui, groups, state)
        for group in groups:
            _configure_creative(ui, group, state["nodes"][group["id"]], state["assets"], canvas)
            print("已配置草稿素材与时长", group["id"], flush=True)

        graph = workspace.read_canvas()
        staged = deepcopy(graph)
        obs_nodes = _nodes(graph)
        next_nodes = _nodes(staged)
        slots = _digest_slots_batched(workspace, [obs_nodes[i] for i in draft_id_list])
        expected_rows = []
        for group, intent in zip(groups, plan["drafts"], strict=True):
            ident = state["nodes"][group["id"]]
            _, identities, tokens, _ = _collect(group, ident, graph, state["assets"], slots[ident])
            expected_rows.append(_freeze_creative_row(intent, graph, ident, identities, slots[ident]))
            prompt, rich = _serialize_creative(group, identities, tokens)
            next_nodes[ident]["data"].update(label=group["node_name"], prompt=prompt, promptModel=rich)
        frozen = {**plan, "drafts": expected_rows}
        frozen_sha = sha256_json(frozen)
        if graph != staged:
            workspace.write_canvas(graph, staged)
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
        _position(ui, final_positions)

        graph = workspace.read_canvas()
        obs_nodes = _nodes(graph)
        slots = _digest_slots_batched(workspace, [obs_nodes[i] for i in draft_id_list])
        source_ids = sorted({state["assets"][key] for key in images})
        image_outputs = {}
        for i in range(0, len(source_ids), 12):
            image_outputs.update({output["node_id"]: output for output in workspace.digest_image_outputs(
                [obs_nodes[ident] for ident in source_ids[i:i + 12]])})
        if action_videos:
            checked_v = _read_videos_batched(ui, [obs_nodes[state["action_videos"][k]] for k in action_videos])
            if any(checked_v.get(state["action_videos"][k]) != m["sha256"] for k, m in action_videos.items()):
                raise ValueError("刷新后动作视频卡字节变化")
        models = {"reference": ("Seedance 2.5", {"providerId": _SEEDANCE_MODEL[0], "modelId": _SEEDANCE_MODEL[1], "mode": _SEEDANCE_REFERENCE_MODES})}
        rows = [
            _observed_creative_row(intent, expected, graph, slots[expected["node_id"]], image_outputs,
                                   state, group, models)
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
            nid for nid in set(state["assets"].values())
            if (obs_nodes.get(nid) or {}).get("type") in {"remote-imageNode", "remote-imageGenerationNode"}
            and _image_output_path(obs_nodes[nid])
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
            nid for nid in set((state.get("assets") or {}).values())
            if obs_nodes[nid].get("type") in {"remote-imageNode", "remote-imageGenerationNode"}
            and _image_output_path(obs_nodes[nid])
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
