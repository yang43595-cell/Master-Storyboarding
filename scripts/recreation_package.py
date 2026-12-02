#!/usr/bin/env python3
"""Progressive auto-packager CLI for 1:1 recreation (depth-guided-recreation)."""
from __future__ import annotations

import argparse
import json
import math
import shlex
import sys
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.core.artifacts import digest, load_manifest
from scripts.core.asset_refs import resolve_confirmed_images, resolve_final_images
from scripts.core.io import project_lock, read_json, write_json
from scripts.core.product_reference_pack import resolve_product_pack
from scripts.core.project_kickoff import load_kickoff
from scripts.core.recreation_assets import film_state_keys
from scripts.core.recreation_segments import (
    PLAN, PROMPTS, checked_file, narrative_action_text, product_inputs, prompt_binding_matches, prompt_narrative_issue,
    require_action_chain, require_recreation_body, require_recreation_unfrozen, require_reference_use,
    require_segment_action, segment_basis, segment_reference_keys, validate_prompt_sources,
)
from scripts.core.redframe_recreation import current_recreation_narrative, recreation_groups
from scripts.core.draft_delivery import draft_delivery_lock, load_draft_receipt
from scripts.core.stage_guidance import build_stage_guidance

GROUPS = "06_视频/红帧分组稿_1比1.json"


def _inside(project, relative):
    path = (project / relative).resolve()
    if not path.is_relative_to(project):
        raise ValueError(f"路径越出项目：{relative}")
    return path


def cmd_outline(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    entry, nar = current_recreation_narrative(project)
    kickoff = load_kickoff(project) or {}
    pack = resolve_product_pack(kickoff["product"]) if isinstance(kickoff.get("product"), dict) and kickoff["product"].get("mode") != "none" else None
    plan_path = _inside(project, PLAN)
    prompt_path = _inside(project, PROMPTS)
    group_path = _inside(project, args.groups or GROUPS)
    plan_segs = [s["id"] for s in (read_json(plan_path).get("segments") or [])] if plan_path.is_file() else []
    prompt_doc = read_json(prompt_path) if prompt_path.is_file() else {}
    written_segs = [s["id"] for s in prompt_doc.get("segments", [])] if not prompt_narrative_issue(prompt_doc, entry) else []
    print(json.dumps({
        "must_read": build_stage_guidance(project, "depth-guided-recreation"),
        "narrative": {"artifact_id": entry["artifact_id"], "revision": entry["revision"], "sha256": entry["checksum"]},
        "plan_exists": plan_path.is_file(),
        "plan_segments": plan_segs,
        "written_prompt_segments": written_segs,
        "pending_prompt_segments": [sid for sid in plan_segs if sid not in written_segs],
        "groups_exists": group_path.is_file(),
        "product_references": [
            {"id": r["id"], "role": r.get("role"), "action_key": r.get("action_key"), "path": r["path"]}
            for r in (pack or {}).get("references", [])
        ],
        "dialogue_count": len(nar.get("dialogues") or []),
    }, ensure_ascii=False, indent=2))
    return 0


def _source_facts(story):
    by_paragraph = defaultdict(list)
    dialogue = {}
    for line in story["dialogues"]:
        pid = line["source_paragraph_id"]
        by_paragraph[pid].append(line)
        dialogue[line["dialogue_id"]] = (line["text"], line.get("speaker_id"), pid, line.get("performance_intent"))
    action = {row["paragraph_id"]: narrative_action_text(row["text"], by_paragraph[row["paragraph_id"]])
              for row in story["story_paragraphs"]}
    return action, dialogue


def _segment_facts(facts, segment):
    action, dialogue = facts
    if set(segment["paragraph_ids"]) - action.keys() or set(segment["dialogue_ids"]) - dialogue.keys():
        return None
    return ([action[pid] for pid in segment["paragraph_ids"]],
            [dialogue[did] for did in segment["dialogue_ids"]])


def _carry_segment_prompts(project, draft, previous_plan, previous_plan_hash, plan, entry, narrative):
    old_id, old_sha = draft.get("narrative_id"), draft.get("narrative_sha256")
    sources = [row for row in load_manifest(project)["artifacts"] if row["logical_id"] == "narrative.package"
               and (row["artifact_id"], row["checksum"]) == (old_id, old_sha)]
    if len(sources) != 1:
        return []
    source, = sources
    path = _inside(project, source["path_or_url"])
    if not path.is_file() or digest(path) != old_sha:
        return []
    old_facts = _source_facts(read_json(path))
    current_facts = _source_facts(narrative)
    prompts = {row["id"]: row for row in draft["segments"]}
    if len(prompts) != len(draft["segments"]):
        raise ValueError("源稿段号重复")
    old_segments = {row["id"]: row for row in previous_plan["segments"]}
    same_plan = draft.get("plan_sha256") == previous_plan_hash
    carried = []
    for segment in plan["segments"]:
        sid = segment["id"]
        old_segment_facts = _segment_facts(old_facts, segment)
        if (sid in prompts and sid in old_segments and old_segment_facts is not None
                and old_segment_facts == _segment_facts(current_facts, segment) and not segment.get("director_return")
                and prompt_binding_matches(prompts[sid], source, previous_plan, old_segments[sid], same_plan=same_plan)
                and segment_basis(source, previous_plan, old_segments[sid]) == segment_basis(source, plan, segment)):
            carried.append({**prompts[sid], "segment_sha256": segment_basis(entry, plan, segment)})
    return carried


def _save_prompts(path, entry, plan_sha, rows, pending, previous):
    doc = {"narrative_id": entry["artifact_id"], "narrative_sha256": entry["checksum"],
           "plan_sha256": plan_sha, "segments": rows, "pending_segments": pending}
    old = dict(previous.get("pending_previous_prompts", {}))
    for row in previous.get("segments", []):
        old[row["id"]] = {**row, "narrative_id": previous.get("narrative_id"),
                          "narrative_sha256": previous.get("narrative_sha256")}
    if retained := {sid: old[sid] for sid in pending if sid in old}:
        doc["pending_previous_prompts"] = retained
    write_json(path, doc)


def cmd_sync_plan(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    require_recreation_unfrozen(project)
    entry, narrative = current_recreation_narrative(project)
    plan_path = _inside(project, args.plan or PLAN)
    if not plan_path.is_file():
        raise ValueError(f"未找到复刻分段文件：{plan_path.relative_to(project)}")
    previous_plan_hash = digest(plan_path)
    previous_plan = read_json(plan_path)
    plan = deepcopy(previous_plan)
    plan["narrative_id"] = entry["artifact_id"]
    plan["narrative_sha256"] = entry["checksum"]
    refs = plan.get("references") or {}
    bindings = {
        key: f"{v['asset_id']}@{v['output_id']}"
        for key, v in refs.items()
        if isinstance(v, dict) and v.get("asset_id") and v.get("output_id")
    }
    faces = film_state_keys(plan)
    finals = sorted({binding for key, binding in bindings.items() if key not in faces})
    states = sorted({binding for key, binding in bindings.items() if key in faces})
    resolved = resolve_final_images(project, finals) if finals else {}
    if states:
        resolved.update(resolve_confirmed_images(project, states))
    updated_refs = 0
    for key, val in refs.items():
        if not isinstance(val, dict) or bool(val.get("asset_id")) != bool(val.get("output_id")):
            raise ValueError(f"参考项或资产绑定不完整：{key}")
        if val.get("asset_id") and val.get("output_id"):
            b = f"{val['asset_id']}@{val['output_id']}"
            if b not in resolved:
                raise ValueError(f"资产未确认：{b}")
            val["path"] = Path(resolved[b]["path"]).resolve().relative_to(project).as_posix()
            val["sha256"] = resolved[b]["sha256"]
            if digest(project / val["path"]) != val["sha256"]:
                raise ValueError(f"已确认资产字节变化：{b}")
        else:
            val["sha256"] = digest(_inside(project, val["path"]))
        updated_refs += 1
    for seg in plan["segments"]:
        require_action_chain(seg, plan)
    prompt_path = _inside(project, PROMPTS)
    draft = read_json(prompt_path) if prompt_path.is_file() else None
    if draft is not None and not isinstance(draft, dict):
        raise ValueError("复刻源提示词须为 JSON 对象")
    rebase = draft is not None and prompt_narrative_issue(draft, entry)
    carried = _carry_segment_prompts(project, draft, previous_plan, previous_plan_hash, plan, entry, narrative) if rebase else []
    write_json(plan_path, plan)
    reused = [row["id"] for row in carried]
    pending = [segment["id"] for segment in plan["segments"] if segment["id"] not in reused]
    if rebase:
        _save_prompts(prompt_path, entry, digest(plan_path), carried, pending, draft)
    print(json.dumps({
        "synced_plan": plan_path.relative_to(project).as_posix(),
        "plan_sha256": digest(plan_path),
        "updated_references": updated_refs,
        "segment_count": len(plan.get("segments") or []),
        **({"reused_prompt_segments": reused, "pending_prompt_segments": pending} if rebase else {}),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_put_prompt(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    require_recreation_unfrozen(project)
    entry, nar = current_recreation_narrative(project)
    plan_path = _inside(project, PLAN)
    if not plan_path.is_file():
        raise ValueError("请先准备并运行 sync-plan 生成 01_原始资料/复刻分段.json")
    plan = read_json(plan_path)
    plan_sha = digest(plan_path)
    segs_by_id = {s["id"]: s for s in plan.get("segments") or []}
    dlg_by_id = {d["dialogue_id"]: d["text"] for d in nar.get("dialogues") or []}

    raw_in = json.loads(Path(args.input).read_text(encoding="utf-8"))
    items = raw_in if isinstance(raw_in, list) else [raw_in]
    if plan.get("narrative_id") != entry["artifact_id"] or plan.get("narrative_sha256") != entry["checksum"]:
        raise ValueError("复刻分段与当前编导稿不符，请先核对并 sync-plan")
    if len(segs_by_id) != len(plan["segments"]) or not items:
        raise ValueError("分段编号重复或输入为空")
    ordered_lines = [did for seg in plan["segments"] for did in seg["dialogue_ids"]]
    if ordered_lines != list(dlg_by_id):
        raise ValueError("分段对白编号须按原序覆盖编导稿")
    updated = {}
    hashes = {}
    kickoff = load_kickoff(project) or {}
    product = kickoff.get("product")
    product_pack = resolve_product_pack(product) if product and product["mode"] != "none" else None
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("每段输入须为 id、prompt 对象")
        sid = item.get("id") or item.get("segment_id")
        if sid not in segs_by_id or sid in updated:
            raise ValueError(f"未知或重复的复刻段 ID：{sid}")
        seg = segs_by_id[sid]
        require_reference_use(project, seg, plan, kickoff, product_pack)
        keys = segment_reference_keys(seg)
        for key in keys:
            checked_file(project, plan["references"][key], hashes)
        if seg["mode"] in {"product", "product-display"}:
            product_inputs(project, product, plan, seg, hashes, product_pack)
        prompt = item.get("prompt")
        require_recreation_body(sid, prompt, keys, seg["dialogue_ids"], dlg_by_id)
        require_segment_action(seg, plan, prompt)
        updated[sid] = {"id": sid, "prompt": prompt, "segment_sha256": segment_basis(entry, plan, seg)}

    prompt_path = _inside(project, PROMPTS)
    doc = read_json(prompt_path) if prompt_path.is_file() else {}
    if not isinstance(doc, dict):
        raise ValueError("复刻源提示词须为 JSON 对象")
    existing = {}
    if doc and not prompt_narrative_issue(doc, entry):
        for row in doc["segments"]:
            sid = row["id"]
            if sid in existing:
                raise ValueError(f"源稿段号重复：{sid}")
            if sid in segs_by_id and prompt_binding_matches(row, entry, plan, segs_by_id[sid],
                                                           same_plan=doc.get("plan_sha256") == plan_sha):
                existing[sid] = {**row, "segment_sha256": segment_basis(entry, plan, segs_by_id[sid])}
    existing.update(updated)
    ordered_rows = [existing[sid] for sid in segs_by_id if sid in existing]
    remaining = [s for s in segs_by_id if s not in existing]
    _save_prompts(prompt_path, entry, plan_sha, ordered_rows, remaining, doc)
    print(json.dumps({
        "saved": PROMPTS.as_posix(),
        "updated_segments": list(updated),
        "written_count": len(ordered_rows),
        "remaining_segments": remaining,
    }, ensure_ascii=False, indent=2))
    return 0


def _group_windows(segments, fps):
    """Keep cuts wherever possible, merging short shots only at existing boundaries."""
    if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not 0 < fps <= 240:
        raise ValueError("原片帧率无效")
    ends = {len(segments): (0, None)}
    for start in reversed(range(len(segments))):
        for stop in range(start + 1, len(segments) + 1):
            duration = (segments[stop - 1]["frames"][1] - segments[start]["frames"][0]) / fps
            if duration > 30:
                break
            if duration >= 4 and stop in ends:
                count = ends[stop][0] + 1
                if start not in ends or count > ends[start][0]:
                    ends[start] = (count, stop)
    if not segments or 0 not in ends:
        raise ValueError("现有切点无法组成 4–30 秒生成组，请核对分段帧界")
    start = 0
    while start < len(segments):
        stop = ends[start][1]
        yield segments[start:stop]
        start = stop


def cmd_build_groups(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    require_recreation_unfrozen(project, formal_delivery=True)
    entry, narrative = current_recreation_narrative(project)
    kickoff = load_kickoff(project) or {}
    canvas = kickoff.get("canvas")
    if not isinstance(canvas, dict) or not canvas.get("target_url"):
        raise ValueError("项目尚未配置红帧画布地址，请先运行 stage_context_cli.py set-canvas")
    plan_path = _inside(project, PLAN)
    prompt_path = _inside(project, PROMPTS)
    if not plan_path.is_file() or not prompt_path.is_file():
        raise ValueError("请先完成 01_原始资料/复刻分段.json 与 06_视频/复刻视频提示词.json")
    plan = read_json(plan_path)
    prompt_doc = read_json(prompt_path)
    prompts_by_id = {r["id"]: r["prompt"] for r in (prompt_doc.get("segments") or [])}
    fps = plan["fps"]
    refs = plan["references"]

    if issue := prompt_narrative_issue(prompt_doc, entry):
        raise ValueError(issue)
    if prompt_doc.get("plan_sha256") != digest(plan_path):
        raise ValueError("源提示词的 plan_sha256 与当前分段不符")
    validate_prompt_sources(prompt_doc, plan, narrative)
    groups = []
    for rows in _group_windows(plan["segments"], fps):
        ids = [seg["id"] for seg in rows]
        sid = "+".join([ids[0], *(key.removeprefix("SEG-") for key in ids[1:])])
        uses = {}
        for seg in rows:
            keys = list(dict.fromkeys(segment_reference_keys(seg)))
            for key in keys:
                uses.setdefault(key, []).append(seg["id"])
        frames = [rows[0]["frames"][0], rows[-1]["frames"][1]]
        groups.append({
            "id": sid, "node_name": f"1:1复刻｜{sid}", "source_segment_ids": ids,
            "source_frames": frames, "reference_keys": list(uses),
            "dialogue_ids": [did for seg in rows for did in seg["dialogue_ids"]],
            "generate_duration_seconds": math.ceil((frames[1] - frames[0]) / fps),
            "materials": [{"reference": "@" + k, **{f: refs[k][f] for f in ("path", "sha256", "role")},
                           "uses_by_source_segment": members} for k, members in uses.items()],
            "prompt": "\n".join(prompts_by_id[key] for key in ids),
        })

    out_rel = args.output or GROUPS
    out_path = _inside(project, out_rel)
    inputs = [PLAN, PROMPTS, entry["path_or_url"], *(ref["path"] for ref in refs.values())]
    if out_path in {_inside(project, path) for path in inputs}:
        raise ValueError("分组稿输出不能覆盖上游输入")
    packet = {
        "canvas": canvas,
        "fps": fps,
        "narrative_id": entry["artifact_id"],
        "narrative_revision": entry["revision"],
        "narrative_sha256": entry["checksum"],
        "plan_path": PLAN.as_posix(),
        "plan_sha256": digest(plan_path),
        "source_prompt_path": PROMPTS.as_posix(),
        "source_prompt_sha256": digest(prompt_path),
        "groups": groups,
    }
    with draft_delivery_lock(project), TemporaryDirectory(dir=project) as temp:
        candidate = Path(temp) / "groups.json"
        write_json(candidate, packet)
        verified, _ = recreation_groups(project, candidate, for_write=True)
        receipt = load_draft_receipt(project)
        if out_path.is_file() and digest(out_path) != digest(candidate):
            bound = [receipt.get(field) or {} for field in ("recreation", "recreation_pending")]
            if any(state.get("group_path") == out_path.relative_to(project).as_posix() for state in bound):
                raise ValueError("原分组稿已绑定画布回执，请用 --output 指定新版分组稿文件名")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        candidate.replace(out_path)
    print(json.dumps({
        "ok": True,
        "groups_path": out_rel,
        "group_sha256": digest(out_path),
        "group_count": len(verified["groups"]),
        "next_command": shlex.join([".venv/bin/python", "scripts/redframe_draft.py", "write-recreation",
                                    "--project", str(project), "--groups", str(out_rel)]),
    }, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p0 = sub.add_parser("outline", help="查看 1:1 复刻必读小抄、分段进度与可用产品参考")
    p0.add_argument("--project", required=True)
    p0.add_argument("--groups", default="06_视频/红帧分组稿_1比1.json")
    p0.set_defaults(func=cmd_outline)

    p1 = sub.add_parser("sync-plan", help="自动同步复刻分段中的编导稿哈希与已确认资产路径/sha256")
    p1.add_argument("--project", required=True)
    p1.add_argument("--plan")
    p1.set_defaults(func=cmd_sync_plan)

    p2 = sub.add_parser("put-prompt", help="逐段写入并即时校验复刻视频提示词（自动绑定 plan/narrative 哈希）")
    p2.add_argument("--project", required=True)
    p2.add_argument("--input", required=True)
    p2.set_defaults(func=cmd_put_prompt)

    p3 = sub.add_parser("build-groups", help="一键生成红帧分组稿_1比1.json 并通过全量预检门禁")
    p3.add_argument("--project", required=True)
    p3.add_argument("--output", default="06_视频/红帧分组稿_1比1.json")
    p3.set_defaults(func=cmd_build_groups)

    args = ap.parse_args(argv)
    try:
        if args.cmd == "outline":
            return args.func(args)
        with project_lock(Path(args.project).resolve()):
            return args.func(args)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
