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
from .draft_delivery import DELIVERY_RECEIPT, _binding, draft_delivery_lock, load_draft_receipt
from .io import read_json, sha256_json, write_json
from .media_types import MEDIA_EXTENSIONS
from .native_references import redframe_reference_labels
from .project_kickoff import load_kickoff, require_canvas_title, canvas_file_kwargs, resolve_canvas_file
from .quality_rules import is_featureless_layout_material
from .project_state import load_project_state
from .redframe_image_ui import _valid_face_certificate
from .redframe_draft_ui import (
    _SEEDANCE_MODEL,
    _SEEDANCE_REFERENCE_MODES,
    RedframeVideoDraftUI,
    _check_layout,
    _collect,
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
from .redframe_workspace import _image_output_path, _video_output_path


def _aliases(names):
    ordered = sorted(names, key=len, reverse=True)
    return re.compile(r'@(?:' + '|'.join(re.escape(n) for n in ordered) + r')(?![A-Za-z0-9_])')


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
    groups: list[dict[str, Any]] = []
    for seg in payload.get("generation_segments", []):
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
            norm_mats.append({
                **m,
                "orig_reference": orig_ref,
                "reference": "@" + key,
                "abs_path": str(fpath),
            })
        prompt_text = str(seg["prompt"])
        if ref_map:
            pat = re.compile("|".join(re.escape(k) for k in sorted(ref_map, key=len, reverse=True)))
            prompt_text = pat.sub(lambda match: ref_map[match[0]], prompt_text)
        groups.append({
            "id": seg_id,
            "node_name": f"{entry['revision']}｜{seg_id}｜{seg.get('title', seg_id)}",
            "generate_duration_seconds": int(seg["duration_seconds"]),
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
        sizes[ident] = (est_w, 360.0)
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
    if "outfit" in label:
        return (338.0, 360.0)
    if "head" in label:
        return (198.0, 360.0)
    return (240.0, 360.0)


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
    if key.startswith("AST-ENV-") or ("SCENE" in key) or bool(roles & {"environment", "scene", "layout"}):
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

    INTRA_X, INTRA_Y = 36.0, 40.0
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
        receipt.update(target_url=url, target_project_id=project_id)
        state_key = f"creative_{packet['revision']}_{packet['prompt_sha256'][:8]}"
        state = receipt.setdefault(state_key, {**source, "nodes": {}, "assets": {}, "action_videos": {}})
        state.setdefault("action_videos", {})

        def save():
            write_json(project / DELIVERY_RECEIPT, receipt)

        materials = {m["reference"][1:]: m for g in groups for m in g["materials"]}
        images = {k: m for k, m in materials.items() if _media_kind(m) == "image"}
        action_videos = {k: m for k, m in materials.items() if _media_kind(m) == "video"}
        required_faces = {
            k for k, m in images.items()
            if m.get("requires_face_certification") and not is_featureless_layout_material(m)
        }

        workspace = session.enter_context(open_workspace(host_browser, url, project_id, **canvas_file_kwargs(resolve_canvas_file(canvas))))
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

        attempts = receipt.setdefault("face_certification_attempts", {})
        for key in sorted(required_faces):
            print("人脸认证", key, state["assets"][key], flush=True)
            ui.ensure_face_certification(state["assets"][key], images[key]["sha256"], attempts, save)

        created_node_labels: dict[str, str] = {}
        for group in groups:
            was_known = group["id"] in state["nodes"]
            ident = _reuse_or_create(
                ui, state, "nodes", group["id"], group["node_name"],
                lambda x, y: ui._new_node(x, y, menu_name="视频", generation_kind="remote-videoGenerationNode"),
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
        slots = _digest_slots_batched(workspace, [obs_nodes[i] for i in state["nodes"].values()])
        for group in groups:
            ident = state["nodes"][group["id"]]
            _, identities, tokens, _ = _collect(group, ident, graph, state["assets"], slots[ident])
            prompt, rich = _serialize_creative(group, identities, tokens)
            next_nodes[ident]["data"].update(label=group["node_name"], prompt=prompt, promptModel=rich)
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
        slots = _digest_slots_batched(workspace, [obs_nodes[i] for i in state["nodes"].values()])
        if images:
            checked = _read_images_batched(ui, [obs_nodes[state["assets"][k]] for k in images])
            if any(checked.get(state["assets"][k]) != m["sha256"] for k, m in images.items()):
                raise ValueError("刷新后图片源卡字节变化")
        if action_videos:
            checked_v = _read_videos_batched(ui, [obs_nodes[state["action_videos"][k]] for k in action_videos])
            if any(checked_v.get(state["action_videos"][k]) != m["sha256"] for k, m in action_videos.items()):
                raise ValueError("刷新后动作视频卡字节变化")
        for key in sorted(required_faces):
            node = obs_nodes[state["assets"][key]]
            if not _valid_face_certificate(node["data"].get("faceCertification"), _image_output_path(node), images[key]["sha256"]):
                raise ValueError(f"刷新后人物源卡缺本图认证：{key}")

        models = {"reference": ("Seedance 2.5", {"providerId": _SEEDANCE_MODEL[0], "modelId": _SEEDANCE_MODEL[1], "mode": _SEEDANCE_REFERENCE_MODES})}
        rows = []
        for group in groups:
            ident = state["nodes"][group["id"]]
            data, _, _, ordered = _collect(group, ident, graph, state["assets"], slots[ident])
            _verify_parameters(data, group["generate_duration_seconds"], canvas, populated=True)
            if (data["prompt"], data["promptModel"]) != (next_nodes[ident]["data"]["prompt"], next_nodes[ident]["data"]["promptModel"]):
                raise ValueError(f"刷新后正文或引用结构发生变化：{ident}")
            prompt, parameters, mentions = _native_content(ident, data, ordered, list(map(_media_kind, group["materials"])), models, linked=True)
            labels = redframe_reference_labels(map(_media_kind, group["materials"]))
            label_by_key = dict(zip(group["reference_keys"], labels, strict=True))
            expected = _aliases(label_by_key).sub(lambda m: label_by_key[m[0][1:]], group["prompt"])
            if prompt != expected or len(mentions) < len(ordered):
                raise ValueError(f"刷新后的原生正文、引用或素材身份核对失败：{ident}")
            rows.append({
                "source_segment_id": group["id"],
                "node_id": ident,
                "parameters": parameters,
                "ordered_media": ordered,
                "native_mentions": mentions,
                "prompt": prompt,
                "position": obs_nodes[ident]["position"],
            })
        frozen = {
            "mode": "creative_linked_v2",
            **canvas_file_kwargs(resolve_canvas_file(canvas)),
            "revision": entry["revision"],
            "target_url": url,
            "target_project_id": project_id,
            "source_artifacts": [{
                "artifact_id": entry["artifact_id"],
                "logical_id": "video.prompt",
                "revision": entry["revision"],
                "path_or_url": entry["path_or_url"],
                "checksum": entry["checksum"],
                "sha256": entry["checksum"],
            }],
            "drafts": rows,
        }
        frozen_sha = sha256_json(frozen)
        observed_doc = {
            "mode": "creative_linked_v2",
            "phase": "after_refresh",
            "revision": entry["revision"],
            "target_url": url,
            "target_project_id": project_id,
            "frozen_sha256": frozen_sha,
            "drafts": rows,
        }
        observed_sha = sha256_json(observed_doc)
        rb_dir = DELIVERY_RECEIPT.parent / "草稿回读" / f"creative-{frozen_sha[:16]}"
        shot_dir = Path(capture_dir) if capture_dir is not None else (project / rb_dir / "screenshots")
        managed_asset_set = set(managed_assets) | set(state["assets"].values()) | set(state["action_videos"].values())
        label_map = (
            {nid: str(_label(obs_nodes[nid]) or nid) for nid in managed_asset_set if nid in obs_nodes}
            | {v: k for k, v in state["assets"].items()}
            | {v: k for k, v in state["action_videos"].items()}
            | {v: k for k, v in state["nodes"].items()}
        )
        img_wait_ids = {
            nid for nid in managed_asset_set
            if (obs_nodes.get(nid) or {}).get("type") in {"remote-imageNode", "remote-imageGenerationNode"}
            and _image_output_path(obs_nodes[nid])
        }
        layout_report = verify_and_capture_layout(
            page,
            asset_ids=managed_asset_set,
            image_ids=img_wait_ids,
            draft_ids=set(state["nodes"].values()),
            label_map=label_map,
            capture_dir=shot_dir,
        )
        formal_report = {
            "ok": True,
            "mode": "creative_linked_v2",
            "native_refresh_binding": "selected_fields_match",
            "revision": entry["revision"],
            "canvas_title": observed_canvas_title,
            "draft_count": len(rows),
            "frozen_sha256": frozen_sha,
            "observed_sha256": observed_sha,
            "layout_verification": layout_report,
        }
        for fname, doc in (("frozen", frozen), ("observed", observed_doc), ("formal_readback", formal_report)):
            write_json(project / rb_dir / f"{fname}.json", doc)

        records = receipt.setdefault("draft_receipts", {})
        for row in rows:
            binding = _binding(canvas, entry, row["source_segment_id"])
            records[sha256_json(binding)] = {
                "binding": binding,
                "node_id": row["node_id"],
                "phase": "readback_complete",
                "plan_sha256": frozen_sha,
                "readback_path": rb_dir.as_posix(),
            }
        receipt["canvas_title"] = observed_canvas_title
        state.update(
            phase="after_refresh",
            canvas_title=observed_canvas_title,
            rows=rows,
            managed_assets=managed_assets,
            readback_path=rb_dir.as_posix(),
            screenshots=layout_report["screenshots"],
        )
        save()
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
    state_key = f"creative_{packet['revision']}_{packet['prompt_sha256'][:8]}"
    state = receipt.get(state_key)
    if not isinstance(state, dict) or not state.get("nodes"):
        candidates = [
            v for k, v in receipt.items()
            if k.startswith(f"creative_{packet['revision']}_") and isinstance(v, dict) and v.get("nodes")
        ]
        state = candidates[-1] if candidates else None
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
            nid for nid in asset_ids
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
