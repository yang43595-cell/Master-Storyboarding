#!/usr/bin/env python3
"""Progressive auto-packager CLI for 1:1 recreation (depth-guided-recreation)."""
from __future__ import annotations

import argparse
import json
import math
import shlex
import sys
from pathlib import Path
from typing import Any

if __package__:
    from .core.artifacts import digest, load_manifest
    from .core.asset_refs import resolve_final_images
    from .core.io import project_lock, read_json, write_json
    from .core.redframe_draft_ui import _aliases
    from .core.product_reference_pack import resolve_product_pack
    from .core.project_kickoff import load_kickoff
    from .core.prompt_body import submitted_body_issues
    from .core.recreation_segments import PLAN, PROMPTS, segment_reference_keys
    from .core.redframe_recreation import recreation_groups
    from .core.stage_guidance import build_stage_guidance
else:
    from core.artifacts import digest, load_manifest
    from core.asset_refs import resolve_final_images
    from core.io import project_lock, read_json, write_json
    from core.redframe_draft_ui import _aliases
    from core.product_reference_pack import resolve_product_pack
    from core.project_kickoff import load_kickoff
    from core.prompt_body import submitted_body_issues
    from core.recreation_segments import PLAN, PROMPTS, segment_reference_keys
    from core.redframe_recreation import recreation_groups
    from core.stage_guidance import build_stage_guidance


def _current_narrative(project: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = load_manifest(project)
    hits = [e for e in manifest.get("artifacts", []) if e.get("logical_id") == "narrative.package" and e.get("status") == "current"]
    if len(hits) != 1:
        raise SystemExit("缺少唯一当前正式采用的 narrative.package")
    entry = hits[0]
    nar_path = project / str(entry["path_or_url"])
    return entry, read_json(nar_path)


def cmd_outline(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    entry, nar = _current_narrative(project)
    kickoff = load_kickoff(project) or {}
    pack = resolve_product_pack(kickoff["product"]) if isinstance(kickoff.get("product"), dict) and kickoff["product"].get("mode") != "none" else None
    plan_path = project / PLAN
    prompt_path = project / PROMPTS
    group_path = project / (args.groups or "06_视频/红帧分组稿_1比1.json")
    plan_segs = [s["id"] for s in (read_json(plan_path).get("segments") or [])] if plan_path.is_file() else []
    written_segs = [s["id"] for s in (read_json(prompt_path).get("segments") or [])] if prompt_path.is_file() else []
    print(json.dumps({
        "must_read": build_stage_guidance(project, "depth-guided-recreation"),
        "narrative": {"artifact_id": entry["artifact_id"], "revision": entry["revision"], "sha256": entry["checksum"]},
        "plan_exists": plan_path.is_file(),
        "plan_segments": plan_segs,
        "written_prompt_segments": written_segs,
        "groups_exists": group_path.is_file(),
        "product_references": [
            {"id": r["id"], "role": r.get("role"), "action_key": r.get("action_key"), "path": r["path"]}
            for r in (pack or {}).get("references", [])
        ],
        "dialogue_count": len(nar.get("dialogues") or []),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_sync_plan(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    entry, _ = _current_narrative(project)
    plan_path = project / (args.plan or PLAN)
    if not plan_path.is_file():
        raise SystemExit(f"未找到复刻分段文件：{plan_path.relative_to(project)}")
    with project_lock(project):
        plan = read_json(plan_path)
        plan["narrative_id"] = entry["artifact_id"]
        plan["narrative_sha256"] = entry["checksum"]
        refs = plan.get("references") or {}
        bindings = [
            f"{v['asset_id']}@{v['output_id']}"
            for v in refs.values()
            if isinstance(v, dict) and v.get("asset_id") and v.get("output_id")
        ]
        resolved = resolve_final_images(project, sorted(set(bindings))) if bindings else {}
        updated_refs = 0
        for key, val in refs.items():
            if not isinstance(val, dict):
                continue
            if val.get("asset_id") and val.get("output_id"):
                b = f"{val['asset_id']}@{val['output_id']}"
                if b in resolved:
                    rel_p = Path(resolved[b]["path"]).resolve().relative_to(project).as_posix()
                    val["path"] = rel_p
                    val["sha256"] = resolved[b]["sha256"]
                    updated_refs += 1
            elif val.get("path") and (project / val["path"]).is_file():
                val["sha256"] = digest(project / val["path"])
                updated_refs += 1
        write_json(plan_path, plan)
    print(json.dumps({
        "synced_plan": plan_path.relative_to(project).as_posix(),
        "plan_sha256": digest(plan_path),
        "updated_references": updated_refs,
        "segment_count": len(plan.get("segments") or []),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_put_prompt(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    entry, nar = _current_narrative(project)
    plan_path = project / PLAN
    if not plan_path.is_file():
        raise SystemExit("请先准备并运行 sync-plan 生成 01_原始资料/复刻分段.json")
    plan = read_json(plan_path)
    plan_sha = digest(plan_path)
    segs_by_id = {s["id"]: s for s in plan.get("segments") or []}
    dlg_by_id = {d["dialogue_id"]: d["text"] for d in nar.get("dialogues") or []}

    raw_in = json.loads(Path(args.input).read_text(encoding="utf-8"))
    items = raw_in if isinstance(raw_in, list) else [raw_in]
    validated: list[dict[str, str]] = []
    for item in items:
        sid = str(item.get("id") or item.get("segment_id") or "").strip()
        prompt = str(item.get("prompt") or "").strip()
        if sid not in segs_by_id:
            raise SystemExit(f"未知复刻段 ID：{sid}")
        if "### 素材职责" not in prompt:
            raise SystemExit(f"{sid} 提示词开头须包含 `### 素材职责` 逐一写清每张参考图/视频用途")
        errs = submitted_body_issues(prompt)
        if errs:
            raise SystemExit(f"{sid} 正文未过门禁：{'；'.join(errs)}")
        seg = segs_by_id[sid]
        expected_keys = list(dict.fromkeys(segment_reference_keys(seg)))
        aliases = _aliases(expected_keys)
        found_tags = aliases.findall(prompt)
        if prompt.count("@") != len(found_tags) or any("@" + k not in found_tags for k in expected_keys):
            missing_k = [f"@{k}" for k in expected_keys if "@" + k not in found_tags]
            raise SystemExit(f"{sid} 引用标签不匹配：缺少 {missing_k} 或混入了本段未登记的 @ 引用")
        last_idx = -1
        for did in seg.get("dialogue_ids") or []:
            d_txt = dlg_by_id[did]
            pos = prompt.find(d_txt, last_idx + 1)
            if pos < 0:
                raise SystemExit(f"{sid} 未按原文和顺序完整保留对白 {did}：「{d_txt}」")
            last_idx = pos
        validated.append({"id": sid, "prompt": prompt})

    prompt_path = project / PROMPTS
    order = {s["id"]: i for i, s in enumerate(plan.get("segments") or [])}
    with project_lock(project):
        doc = read_json(prompt_path) if prompt_path.is_file() else {"segments": []}
        existing = {r["id"]: r for r in (doc.get("segments") or []) if isinstance(r, dict) and r.get("id")}
        for v in validated:
            existing[v["id"]] = v
        ordered_rows = [existing[k] for k in sorted(existing, key=lambda x: order.get(x, 10**6))]
        out_doc = {
            "narrative_id": entry["artifact_id"],
            "narrative_sha256": entry["checksum"],
            "plan_sha256": plan_sha,
            "segments": ordered_rows,
        }
        write_json(prompt_path, out_doc)
    remaining = [s for s in segs_by_id if s not in existing]
    print(json.dumps({
        "saved": PROMPTS.as_posix(),
        "updated_segments": [v["id"] for v in validated],
        "written_count": len(ordered_rows),
        "remaining_segments": remaining,
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_build_groups(args: argparse.Namespace) -> int:
    project = Path(args.project).resolve()
    entry, _ = _current_narrative(project)
    kickoff = load_kickoff(project) or {}
    canvas = kickoff.get("canvas")
    if not isinstance(canvas, dict) or not canvas.get("target_url"):
        raise SystemExit("项目尚未配置红帧画布地址，请先运行 stage_context_cli.py set-canvas")
    plan_path = project / PLAN
    prompt_path = project / PROMPTS
    if not plan_path.is_file() or not prompt_path.is_file():
        raise SystemExit("请先完成 01_原始资料/复刻分段.json 与 06_视频/复刻视频提示词.json")
    plan = read_json(plan_path)
    prompt_doc = read_json(prompt_path)
    prompts_by_id = {r["id"]: r["prompt"] for r in (prompt_doc.get("segments") or [])}
    fps = plan["fps"]
    refs = plan["references"]

    groups = []
    for seg in plan.get("segments") or []:
        sid = seg["id"]
        if sid not in prompts_by_id:
            raise SystemExit(f"06_视频/复刻视频提示词.json 缺少分段正文：{sid}")
        expected = list(dict.fromkeys(segment_reference_keys(seg)))
        frames = list(seg["frames"])
        duration = (frames[1] - frames[0]) / fps
        materials = [
            {
                "reference": f"@{k}",
                "path": refs[k]["path"],
                "sha256": refs[k]["sha256"],
                "role": refs[k]["role"],
                "uses_by_source_segment": [sid],
            }
            for k in expected
        ]
        groups.append({
            "id": sid,
            "node_name": f"1:1复刻｜{sid}",
            "source_segment_ids": [sid],
            "source_frames": frames,
            "reference_keys": expected,
            "dialogue_ids": list(seg.get("dialogue_ids") or []),
            "generate_duration_seconds": math.ceil(duration),
            "materials": materials,
            "prompt": prompts_by_id[sid],
        })

    out_rel = args.output or "06_视频/红帧分组稿_1比1.json"
    out_path = project / out_rel
    packet = {
        "canvas": deepcopy_json(canvas),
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
    with project_lock(project):
        write_json(out_path, packet)
    verified, _ = recreation_groups(project, out_path)
    print(json.dumps({
        "ok": True,
        "groups_path": out_rel,
        "group_sha256": digest(out_path),
        "group_count": len(verified["groups"]),
        "next_command": shlex.join([".venv/bin/python", "scripts/redframe_draft.py", "write-recreation",
                                    "--project", str(project), "--groups", str(out_rel)]),
    }, ensure_ascii=False, indent=2))
    return 0


def deepcopy_json(obj: Any) -> Any:
    return json.loads(json.dumps(obj, ensure_ascii=False))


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
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
