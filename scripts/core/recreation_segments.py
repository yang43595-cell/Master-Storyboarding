"""Segment-scoped inputs for ordinary depth-guided prompt drafting."""

import hashlib
import json
import re
from pathlib import Path

from .artifacts import digest, project_path
from .depth_reference_review import product_visible_frames, require_product_free_window
from .io import read_json, sha256_json
from .director_inputs import job_input, job_path, return_binding
from .asset_refs import MASTER_DIR, confirmed_images, effective, read_choices
from .recreation_assets import segment_asset_problems
from .media_types import MEDIA_EXTENSIONS
from .product_reference_pack import resolve_product_pack
from .project_kickoff import load_kickoff, load_project_request
from .prompt_body import reference_aliases, submitted_body_issues
from .revision_store import guard_action, inspect_revision_status

PLAN = Path("01_原始资料/复刻分段.json")
PROMPTS = Path("06_视频/复刻视频提示词.json")
CANVAS_RECEIPT = "06_视频/画布交付回执.json"


class PendingPackaging(ValueError):
    """The selected product is known and its appearance still needs binding."""


def checked_file(root, item, hashes):
    path = project_path(root, item["path"])
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"缺本项目参考 {item['path']}")
    if path not in hashes:
        hashes[path] = digest(path)
    if hashes[path] != item["sha256"]:
        raise ValueError(f"参考已换版 {item['path']}")


def segment_reference_keys(segment):
    motion = segment.get("motion")
    return [*([motion] if motion else []), *segment.get("technique_refs", []), *segment["appearance"]]


def require_recreation_unfrozen(root, *, formal_delivery=False):
    """Apply the ordinary handoff freeze to direct CLI entry points."""
    _, _, blockers = inspect_revision_status(root)
    if blockers:
        raise ValueError("；".join(blockers))
    scope = ["narrative.package"]
    if formal_delivery:
        scope += ["video.prompt"]
    guard_action(root, logical_ids=scope)


def require_reference_use(root, segment, plan, kickoff, installed):
    sid, mode = segment["id"], segment["mode"]
    if mode not in {"text", "depth", "product", "product-display"}:
        raise ValueError(f"{sid} 须先完成局部导演回传或修正参考职责")
    refs = plan["references"]
    motion = segment.get("motion")
    technique = segment.get("technique_refs", [])
    appearance = segment["appearance"]
    for keys in (technique, appearance):
        if not isinstance(keys, list) or any(not isinstance(key, str) or not key for key in keys):
            raise ValueError(f"{sid} 的 technique_refs 或 appearance 参考名无效")
    keys = segment_reference_keys(segment)
    if len(set(keys)) != len(keys):
        raise ValueError(f"{sid} 的参考重复或同时承担多个槽位用途")
    if mode in {"text", "product-display"} and (motion is not None or segment["reference_frames"] != [] or technique):
        raise ValueError(f"{sid} 仅用文字和外观的段落不能带视频动作参考")
    if any(key not in refs for key in keys):
        raise ValueError(f"{sid} 引用了未登记的参考：" + "、".join(key for key in keys if key not in refs))
    if mode in {"depth", "product"} and (not motion or refs[motion].get("role") != mode):
        raise ValueError(f"{sid} 主参考职责与段落不符")
    if mode == "depth":
        require_product_free_window(*segment["frames"], product_visible_frames(plan), sid)
    if any(refs[key].get("role") in {"depth", "product", "technique"} for key in appearance):
        raise ValueError(f"{sid} 的外观槽不能使用深度或动作参考")
    if mode == "text" and any(Path(refs[key]["path"]).suffix.lower() in MEDIA_EXTENSIONS["video"] for key in appearance):
        raise ValueError(f"{sid} 纯文字段只允许使用图像外观参考")
    product = kickoff.get("product") or {}
    bundle = plan.get("product_pack") or {}
    if product.get("mode") == "none" and any(
        key in bundle.get("packaging", []) or refs[key].get("role") == "packaging" for key in appearance
    ):
        raise ValueError(f"{sid} 开工为无产品，本段不能引用产品包装")
    if technique:
        allowed = {row["sha256"] for row in (installed or {}).get("references", []) if row["role"] in {"action", "technique"}}
        if (mode != "product" or product.get("product_usage") != "real_use"
                or any(refs[key].get("role") not in {"product", "technique"}
                       or Path(refs[key]["path"]).suffix.lower() not in MEDIA_EXTENSIONS["video"]
                       or key not in bundle.get("operations", [])
                       or (installed and refs[key]["sha256"] not in allowed) for key in technique)):
            raise ValueError(f"{sid} technique_refs 须为本段开工选用商品所登记的同款实操视频")
    if keys:
        _require_source_scope(root, sid, refs, keys, kickoff)


def _require_source_scope(root, sid, refs, keys, kickoff):
    scope = (kickoff.get("creation") or {}).get("reference_scope")
    grants = scope.get("generation", []) if isinstance(scope, dict) else []
    sources = load_project_request(root).get("source_files", [])
    source_paths = set()
    for source in sources if isinstance(sources, list) else []:
        path = source.get("path") if isinstance(source, dict) else source
        if isinstance(path, str) and Path(path).suffix.lower() in MEDIA_EXTENSIONS["video"]:
            source_paths.add(project_path(root, path))
    for key in keys:
        ref = refs[key]
        role = ref.get("role", "appearance")
        original = ref.get("origin") == "source" or project_path(root, ref["path"]) in source_paths
        source_frames = ref.get("source_frames")
        if source_frames is None and type(ref.get("source_start_frame")) is int and type(ref.get("frame_count")) is int:
            source_frames = [ref["source_start_frame"], ref["source_start_frame"] + ref["frame_count"]]
        if not (role == "depth" or original or source_frames is not None):
            continue
        if scope is None and not original:
            continue  # Legacy clip plans without an explicit scope still use their registered windows.
        if (not isinstance(grants, list) or not any(
            isinstance(grant, dict) and grant.get("reference") == key and grant.get("role") == role
            and (grant.get("segment_ids") is None or (isinstance(grant["segment_ids"], list) and sid in grant["segment_ids"]))
            and _covers_frames(grant.get("source_frames"), source_frames)
            for grant in grants
        )):
            raise ValueError(f"{sid} 的原片参考 {key} 缺开工 reference_scope 中对应帧窗和用途的生成授权")


def _covers_frames(allowed, actual):
    return (isinstance(allowed, list) and isinstance(actual, list) and len(allowed) == len(actual) == 2
            and all(type(frame) is int for frame in [*allowed, *actual])
            and allowed[0] <= actual[0] < actual[1] <= allowed[1])


def require_action_chain(segment, plan):
    sid = segment["id"]
    chain = segment.get("causal_action_chain")
    if not isinstance(chain, list) or not chain:
        raise ValueError(f"{sid} 缺少原片因果动作链 causal_action_chain")
    triggered = []
    for beat in chain:
        if (not isinstance(beat, dict)
                or any(not isinstance(beat.get(k), str) or not beat[k].strip() for k in ("action", "observer"))
                or not isinstance(beat.get("dialogue_ids"), list)):
            raise ValueError(f"{sid} 因果动作链须逐项登记动作、目击者及触发的对白编号（无对白填 []）")
        triggered.extend(beat["dialogue_ids"])
    if triggered != segment["dialogue_ids"]:
        raise ValueError(f"{sid} 因果动作链对白编号须与分段顺序一致")
    if segment["mode"] == "product":
        if (not isinstance(segment.get("target_product_action"), str) or not segment["target_product_action"].strip()
                or segment.get("motion") not in (plan.get("product_pack") or {}).get("operations", [])):
            raise ValueError(f"{sid} 须写明目标商品真实使用动作并绑定同款实操")
    if segment["mode"] in {"product", "product-display"} and type(segment.get("face_application")) is not bool:
        raise ValueError(f"{sid} 须标明是否上脸 face_application")
    if segment.get("face_application") and segment.get("face_state_ref") not in segment["appearance"]:
        raise ValueError(f"{sid} 上脸段须引用专属膜态素材卡 face_state_ref")


def require_recreation_body(sid, prompt, keys, dialogue_ids, lines, *, inventory_only=False):
    if not isinstance(prompt, str) or (not inventory_only and prompt.splitlines()[:1] != ["### 素材职责"]):
        raise ValueError(f"{sid} 正文首行须为 ### 素材职责")
    issues = [] if inventory_only else submitted_body_issues(prompt)
    if issues:
        raise ValueError(f"{sid} 正文未过门禁：" + "；".join(issues))
    tags = reference_aliases(keys).findall(prompt)
    if prompt.count("@") != len(tags) or set(tags) != {"@" + key for key in keys}:
        raise ValueError(f"{sid} 的正文引用缺失或超出本组")
    cursor = 0
    for did in dialogue_ids:
        line = lines.get(did)
        index = prompt.find(line, cursor) if line else -1
        if index < 0:
            raise ValueError(f"{sid} 未按原文和顺序保留 {did}")
        cursor = index + len(line)


def validate_prompt_sources(source, plan, narrative, *, inventory_only=False):
    if not inventory_only and source.get("pending_segments"):
        raise ValueError("仍待核对或写词的复刻段：" + "、".join(source["pending_segments"]))
    rows = source.get("segments")
    if not isinstance(rows, list) or [r["id"] for r in rows] != [s["id"] for s in plan["segments"]]:
        raise ValueError("源提示词须逐段同序完整覆盖复刻分段")
    lines = {row["dialogue_id"]: row["text"] for row in narrative["dialogues"]}
    for row, seg in zip(rows, plan["segments"], strict=True):
        require_recreation_body(seg["id"], row["prompt"], segment_reference_keys(seg), seg["dialogue_ids"],
                                lines, inventory_only=inventory_only)
        if not inventory_only:
            require_segment_action(seg, plan, row["prompt"])
    if not inventory_only:
        entry = {"checksum": source["narrative_sha256"]}
        for row, seg in zip(rows, plan["segments"], strict=True):
            if not prompt_binding_matches(row, entry, plan, seg, same_plan=True):
                raise ValueError(f"{seg['id']} 写词依据或相邻接缝有变化，须重新核对并交稿")


def require_segment_action(segment, plan, prompt):
    require_action_chain(segment, plan)
    if segment["mode"] == "product" and segment["target_product_action"] not in prompt:
        raise ValueError(f"{segment['id']} 正文缺少已核目标商品动作")


def segment_basis(entry, plan, segment):
    rows = plan["segments"]
    index = next(i for i, row in enumerate(rows) if row["id"] == segment["id"])
    adjacent = []
    for i, state, frame_index in ((index - 1, "exit_state", 1), (index + 1, "entry_state", 0)):
        if 0 <= i < len(rows):
            adjacent.append([rows[i]["frames"][frame_index], _seam_side(rows[i], state, {segment["id"]})])
    return sha256_json([entry["checksum"], plan["fps"], segment, adjacent,
                        [plan["references"][k] for k in segment_reference_keys(segment)]])


def prompt_binding_matches(row, entry, plan, segment, *, same_plan=False):
    if any(key not in plan["references"] for key in segment_reference_keys(segment)):
        return False
    stored = row.get("segment_sha256")
    if stored and stored == segment_basis(entry, plan, segment):
        return True
    if not same_plan:
        return False
    legacy = sha256_json([entry["checksum"], plan["fps"], segment,
                          [plan["references"][k] for k in segment_reference_keys(segment)]])
    return stored is None or stored == legacy


def _require_plan_source(plan, entry):
    if (plan["narrative_id"], plan["narrative_sha256"]) != (entry["artifact_id"], entry["checksum"]):
        raise ValueError("复刻分段与当前编导稿不符")


def _seam_side(segment, state_key, selected):
    side = {"id": segment["id"]}
    if segment.get(state_key):
        side[state_key] = segment[state_key]
    elif segment["id"] not in selected and segment.get("event"):
        side["event"] = segment["event"]
    return side


def _dialogue_declaration(dialogue_id, text):
    return (rf"[（(]{re.escape(dialogue_id)}[）)]\s*[：:]\s*"
            rf'["“「『]?{re.escape(text)}["”」』]?(?=[ \t]*(?:\r?\n|$))')


def narrative_action_text(text, dialogues):
    """Compare action prose independently of standalone, explicitly numbered dialogue lines."""
    for line in dialogues:
        declaration = _dialogue_declaration(line["dialogue_id"], line["text"])
        text = re.sub(rf"(?m)^[^\r\n。！？；：:]*?{declaration}[ \t]*(?:\r?\n|$)", "", text)
    return text.strip()


def prompt_context(root, narrative, entry, segment_ids):
    """Project exact source data into one read-only input for local prompt writing."""
    requested = set(segment_ids)
    if not requested or len(requested) != len(segment_ids):
        raise ValueError("须指定不重复的复刻写词段号")
    plan_path = project_path(root, PLAN.as_posix())
    if not plan_path.is_relative_to(root):
        raise ValueError("复刻分段路径越出项目")
    plan_bytes = plan_path.read_bytes()
    plan = json.loads(plan_bytes)
    _require_plan_source(plan, entry)
    rows = plan["segments"]
    known = {row["id"] for row in rows}
    if len(known) != len(rows) or requested - known:
        raise ValueError("复刻分段有重复编号或指定了不存在的段号")

    segments = [row for row in rows if row["id"] in requested]
    if any(row["mode"] == "rewrite" for row in segments):
        raise ValueError("所选段须先完成当前局部导演回传")
    shared = {pid for row in rows if row["id"] not in requested for pid in row["paragraph_ids"]}
    paragraph_ids = {pid for row in segments for pid in row["paragraph_ids"]}
    if not paragraph_ids or not paragraph_ids <= {p["paragraph_id"] for p in narrative["story_paragraphs"]}:
        raise ValueError("所选段缺准确编导段落")
    # A shared paragraph can contain whole shots outside this task. Use the
    # plan's registered per-shot action when it covers the selected portion.
    prose_ids = paragraph_ids - shared
    prose = {p["paragraph_id"]: p["text"] for p in narrative["story_paragraphs"] if p["paragraph_id"] in prose_ids}
    source_dialogues = {d["dialogue_id"]: d for d in narrative["dialogues"]}
    names = {a["entity_id"].removeprefix("CHR-"): a["name"] for a in narrative.get("asset_requirements", [])
             if a["category"] == "CHARACTER"}
    dialogues = {}
    for row in segments:
        for did in row["dialogue_ids"]:
            line = source_dialogues.get(did)
            if line is None or line["source_paragraph_id"] not in row["paragraph_ids"] or did in dialogues:
                raise ValueError(f"{row['id']} 对白编号不符或重复：{did}")
            item = dict(line)
            if name := names.get(line["speaker_id"].removeprefix("CHR-")):
                item["speaker_name"] = name
            paragraph = prose.get(line["source_paragraph_id"], "")
            if re.search(_dialogue_declaration(did, line["text"]), paragraph):
                item.pop("text")
                item["text_in_paragraph"] = True
            dialogues[did] = item

    refs = plan["references"]
    keys = dict.fromkeys(k for row in segments for k in segment_reference_keys(row))
    operation_keys = (plan.get("product_pack") or {}).get("operations", [])
    for row in segments:
        for note in row.get("product_technique_notes", []):
            for key in operation_keys:
                if key in note:
                    keys.setdefault(key, None)
    references = {}
    hashes = {}
    kickoff = load_kickoff(root) or {}
    product = kickoff.get("product")
    installed = resolve_product_pack(product) if product and product.get("mode") != "none" else None
    bundle = plan.get("product_pack") or {}
    packaging = bundle.get("packaging", []) if product and bundle.get("product_id") == product.get("product_id") else []
    pending = segment_asset_problems(root, narrative, plan, installed, packaging, lambda: confirmed_images(root))
    pending = {row["id"]: list(pending[row["id"]]) for row in segments if pending.get(row["id"])}
    for row in segments:
        require_reference_use(root, row, plan, kickoff, installed)
        if row["mode"] == "product-display" and packaging and not set(packaging).intersection(row["appearance"]):
            pending.setdefault(row["id"], []).append("待挂所选产品包的包装外观")
    for key in keys:
        if key not in refs:
            raise ValueError(f"所选段缺已登记的参考：{key}")
        try:
            checked_file(root, refs[key], hashes)
        except (OSError, ValueError) as exc:
            affected = [row["id"] for row in segments if key in row["appearance"]]
            if not affected or any(key == row.get("motion") for row in segments):
                raise
            for sid in affected:
                pending.setdefault(sid, []).append(str(exc))
            continue
        references[key] = refs[key]
    seams = [
        {"frame": right["frames"][0],
         "from": _seam_side(left, "exit_state", requested),
         "to": _seam_side(right, "entry_state", requested)}
        for left, right in zip(rows, rows[1:])
        if (left["id"] in requested) != (right["id"] in requested)
    ]
    questions = [q for q in narrative.get("open_questions", [])
                 if set(re.findall(r"\b(?:DLG|STP)-[A-Z0-9-]+\b", q)) & (dialogues.keys() | paragraph_ids)]
    result = dict(narrative_id=entry["artifact_id"], narrative_sha256=entry["checksum"],
                  plan_sha256=hashlib.sha256(plan_bytes).hexdigest(), fps=plan["fps"], segments=segments,
                  story_paragraphs=[{"paragraph_id": pid, "text": body} for pid, body in prose.items()],
                  dialogues=list(dialogues.values()), seams=seams, references=references)
    if missing := {row["id"]: sorted(shared.intersection(row["paragraph_ids"]))
                   for row in segments
                   if not row.get("event") and shared.intersection(row["paragraph_ids"])}:
        result["story_needs_source_review"] = missing
    if questions:
        result["open_questions"] = questions
    if pending:
        requirements = effective(narrative, read_choices(root))
        result["pending_asset_bindings"] = {
            row["id"]: {"issues": pending[row["id"]],
                        "assets": [{key: item[key] for key in ("asset_id", "name", "category", "narrative_purpose")
                                    if key in item}
                                   for item in requirements
                                   if (item["asset_id"] in row.get("visible_asset_ids", [])
                                       or ("visible_asset_ids" not in row and
                                           set(item.get("source_paragraph_ids", [])) & set(row["paragraph_ids"])))]}
            for row in segments if row["id"] in pending}
    return result


def product_inputs(root, product, plan, segment, hashes, installed):
    if not product or product["mode"] == "none":
        raise ValueError("请用户先确认本段使用的准确商品")
    bundle = plan.get("product_pack") or {}
    if bundle.get("product_id") != product["product_id"]:
        raise ValueError("本段缺与用户所选商品一致的产品包")

    refs = plan["references"]
    packaging = bundle.get("packaging")
    if (not isinstance(packaging, list) or not packaging
            or any(not isinstance(key, str) or key not in refs for key in packaging)
            or len(set(packaging)) != len(packaging)):
        raise ValueError("产品包须登记用于画布交付的实物包装参考")
    action = segment["motion"]
    real_use = segment["mode"] == "product"
    operations = bundle.get("operations", [])
    if real_use and (product["product_usage"] != "real_use" or not isinstance(operations, list)
                     or action not in operations):
        raise ValueError("本段动作参考须为该产品包登记的同款真实操作视频")
    if installed:
        allowed = {(row["role"], row["sha256"]) for row in installed["references"]}
        if any(("packaging", refs[key]["sha256"]) not in allowed for key in packaging):
            raise ValueError("包装参考与开工锁定的产品包不符")
        if real_use and not any((role, refs[action]["sha256"]) in allowed for role in ("action", "technique")):
            raise ValueError("实操参考与开工锁定的产品包不符")
    else:
        evidence = bundle.get("source")
        if not isinstance(evidence, dict) or not evidence.get("path") or not evidence.get("sha256"):
            raise ValueError("项目专用实物包须登记可核的来源文件和 SHA-256")
        checked_file(root, evidence, hashes)

    for key in packaging:
        if Path(refs[key]["path"]).suffix.lower() not in (MEDIA_EXTENSIONS["image"] | MEDIA_EXTENSIONS["video"]):
            raise ValueError(f"产品包包装参考须为图像或视频：{key}")
        checked_file(root, refs[key], hashes)
    if not real_use and not set(packaging).intersection(segment["appearance"]):
        raise PendingPackaging("商品展示段须引用所选产品包的包装外观")
    return packaging


def product_canvas_step(root, plan, segment, packing, canvas, entry):
    """Keep written prompts separate from product media actually read back on canvas."""
    result = dict(action="product-canvas", status="ready", skill="voiceover-to-video-script",
                  from_skill="depth-guided-recreation", segment_ids=[segment["id"]],
                  artifact_ids=[entry["artifact_id"]],
                  reason="把已核的产品包装放入素材区，绑定本段实操和所用实物参考并刷新回读")
    if not canvas or not canvas.get("target_url"):
        return {**result, "status": "waiting", "reason": "请用户选择视频平台和画布，再交付产品包"}
    bundle = plan["product_pack"]
    path = project_path(root, bundle.get("canvas_receipt", CANVAS_RECEIPT))
    if not path.is_relative_to(root) or not path.is_file():
        return result
    try:
        receipt = read_json(path)
    except (OSError, ValueError):
        return result
    if not isinstance(receipt, dict):
        return result
    observed_pack = receipt.get("product_pack", {})
    uploaded = observed_pack.get("packaging", {})
    segment_receipt = receipt.get("segments", {}).get(segment["id"], {})
    inputs = segment_receipt.get("verified_product_inputs", {})
    expected_inputs = set(segment["appearance"]) & set(packing)
    if segment["mode"] == "product":
        expected_inputs.add(segment["motion"])
    identities = segment_receipt.get("reference_identities", {})
    if (receipt.get("target_url") == canvas["target_url"]
            and receipt.get("target_project_id") == canvas.get("target_project_id")
            and receipt.get("phase") == "after_refresh"
            and receipt.get("plan_sha256") == digest(root / PLAN)
            and observed_pack.get("product_id") == bundle["product_id"]
            and all(uploaded.get(key, {}).get("node_id")
                    and uploaded[key].get("sha256") == plan["references"][key]["sha256"] for key in packing)
            and all(key in identities and inputs.get(key) == plan["references"][key]["sha256"]
                    for key in expected_inputs)):
        return {**result, "status": "complete", "reason": "产品包素材卡和本段实际输入已刷新回读"}
    return result


def prompt_narrative_issue(draft, entry):
    if not isinstance(draft, dict):
        return "复刻源提示词须为 JSON 对象"
    if draft.get("narrative_id") != entry["artifact_id"]:
        return "复刻源提示词的 narrative_id 与当前采用编导稿不符"
    if not draft.get("narrative_sha256"):
        return "复刻源提示词缺少 narrative_sha256，须核对当前采用编导稿后补齐"
    if draft["narrative_sha256"] != entry["checksum"]:
        return "复刻源提示词的 narrative_sha256 与当前采用编导稿不符，须重新核对写词依据"
    return None


def written_prompts(root, entry, plan):
    if not (root / PROMPTS).is_file():
        return {}, None, False
    draft = read_json(root / PROMPTS)
    if issue := prompt_narrative_issue(draft, entry):
        return {}, issue, False
    same_plan = draft.get("plan_sha256") == digest(root / PLAN)
    prompts = {}
    segments = {s["id"] for s in plan["segments"]}
    for row in draft["segments"]:
        sid = row["id"]
        if sid in prompts:
            raise ValueError("提示词段号重复")
        if sid not in segments and same_plan:
            raise ValueError("提示词含无来源段号")
        prompts[sid] = row
    return prompts, None, same_plan


def _segment_intervals(segment_ids):
    intervals = []
    first_id = last_id = previous = None
    for segment_id in segment_ids:
        suffix = re.fullmatch(r"(.*?)([0-9]+)", segment_id)
        current = (suffix[1], len(suffix[2]), int(suffix[2])) if suffix else None
        if not (current and previous and current[:2] == previous[:2] and current[2] == previous[2] + 1):
            if first_id is not None:
                intervals.append(first_id if first_id == last_id else f"{first_id}–{last_id}")
            first_id = segment_id
        last_id, previous = segment_id, current
    if first_id is not None:
        intervals.append(first_id if first_id == last_id else f"{first_id}–{last_id}")
    return "、".join(intervals)


def group_steps(steps):
    grouped, reasons = {}, {}
    for step in steps:
        key = (step["action"], step["status"])
        if key not in grouped:
            grouped[key] = step.copy()
            grouped[key]["segment_ids"] = []
            reasons[key] = {}
        grouped[key]["segment_ids"].extend(step["segment_ids"])
        reasons[key].setdefault(step["reason"], []).extend(step["segment_ids"])
        if "pending_asset_bindings" in step:
            grouped[key].setdefault("pending_asset_bindings", {}).update(step["pending_asset_bindings"])
    for key, step in grouped.items():
        if len(step["segment_ids"]) > 1:
            step["reason"] = "；".join(f"{_segment_intervals(ids)}：{reason}" for reason, ids in reasons[key].items())
    return list(grouped.values())


def segment_steps(root, narrative, entry, *, plan=None, kickoff=None, asset_images=None, allow_pending_assets=False):
    if not (root / PLAN).exists():
        return [
            dict(
                action="recreation",
                status="ready",
                skill="depth-guided-recreation",
                reason=f"按采用稿定段并登记参考到 {PLAN}",
                artifact_ids=[entry["artifact_id"]],
            )
        ]
    proposed = plan is not None
    if not proposed:
        plan = read_json(root / PLAN)
    _require_plan_source(plan, entry)
    dialogue = {r["dialogue_id"]: r for r in narrative["dialogues"]}
    paragraphs = {r["paragraph_id"] for r in narrative["story_paragraphs"]}
    refs = plan["references"]
    kickoff = kickoff or load_kickoff(root) or {}
    product = kickoff.get("product")
    cursor = plan["first_frame"]
    fps = plan["fps"]
    if not isinstance(fps, (int, float)) or not 0 < fps <= 240:
        raise ValueError("原片帧率无效")
    ids, lines, hashes, steps, deliveries = set(), [], {}, [], []
    written, prompt_issue, same_plan = ({}, None, False) if proposed else written_prompts(root, entry, plan)
    installed = resolve_product_pack(product) if product and product.get("mode") != "none" else None
    custom_packaging = []
    bundle = plan.get("product_pack") or {}
    if not installed and product and product.get("mode") != "none" and product.get("product_id") == bundle.get("product_id"):
        source = bundle.get("source")
        if isinstance(source, dict) and source.get("path") and source.get("sha256"):
            try:
                checked_file(root, source, hashes)
                custom_packaging = bundle.get("packaging", [])
            except (OSError, ValueError):
                pass  # Affected product segments report their missing source via product_inputs.

    def load_images():
        nonlocal asset_images
        if asset_images is None:
            asset_images = confirmed_images(root)
        return asset_images

    asset_problems = segment_asset_problems(root, narrative, plan, installed, custom_packaging, load_images)
    masters = None
    for index, row in enumerate(plan["segments"]):
        sid = row["id"]
        start, end = row["frames"]
        if (
            type(start) is not int
            or type(end) is not int
            or sid in ids
            or not sid
            or cursor != start
            or not 0 < end - start <= 30 * fps
        ):
            raise ValueError("复刻段重复、不连续或超过30秒")
        if not row["paragraph_ids"] or set(row["paragraph_ids"]) - paragraphs:
            raise ValueError(f"{sid} 缺准确编导段")
        ids.add(sid)
        cursor = end
        for line in row["dialogue_ids"]:
            if dialogue[line]["source_paragraph_id"] not in row["paragraph_ids"]:
                raise ValueError(f"{sid} 对白与编导段不符")
            lines.append(line)
        step = dict(
            action="video",
            skill="voiceover-to-video-script",
            from_skill="depth-guided-recreation",
            status="ready",
            reason=prompt_issue or f"按 {PLAN} 的指定段号直接写词",
            segment_ids=[sid],
            artifact_ids=[entry["artifact_id"]],
        )
        if row["mode"] == "rewrite":
            if not row.get("change"):
                raise ValueError("局部改戏须写清戏剧冲突")
            step.update(action="director", skill="storyboard-planner", reason=row["change"])
        else:
            try:
                require_reference_use(root, row, plan, kickoff, installed)
                pending = list(asset_problems.get(sid, []))
                if pending and (not allow_pending_assets or any(issue.startswith("visible_asset_ids") for issue in pending)):
                    raise ValueError("；".join(pending))
                packaging = None
                if row["mode"] in ("product", "product-display"):
                    try:
                        packaging = product_inputs(root, product, plan, row, hashes, installed)
                    except PendingPackaging as exc:
                        if not allow_pending_assets:
                            raise
                        pending.append(str(exc))
                ticket = job_path(root, sid)
                saved_job = read_json(ticket) if ticket.is_file() else None
                current_job = (
                    saved_job
                    and saved_job["input"]["source_narrative"]["artifact_id"] == entry["artifact_id"]
                    and saved_job["input"]["source_narrative"]["checksum"] == entry["checksum"]
                )
                if current_job or row.get("change"):
                    if not ticket.is_file():
                        raise ValueError("改戏须先按 rewrite 派单")
                    job = saved_job
                    if (
                        job["input"]["source_narrative"]["checksum"] != entry["checksum"]
                        or job["input"]["source_narrative"]["artifact_id"] != entry["artifact_id"]
                        or not row.get("director_return")
                        or row["director_return"] != return_binding(row, refs, job["job_sha256"])
                    ):
                        raise ValueError("局部导演改法缺失或已变化，请按原段回传")
                    dispatched = {**plan, "segments": [*plan["segments"]]}
                    dispatched["segments"][index] = job["input"]["segment"]
                    if sha256_json(job_input(root, dispatched, index, entry)) != job["job_sha256"]:
                        raise ValueError("局部导演任务的编导、原参考或相邻接缝已变化，请重新派单")
                if row["mode"] in ("depth", "product"):
                    window = row["reference_frames"]
                    if len(window) != 2 or not all(type(frame) is int for frame in window):
                        raise ValueError("参考帧界无效")
                    if not 0 <= window[0] < window[1] <= refs[row["motion"]]["frame_count"]:
                        raise ValueError("动作参考窗越界")
                    if row["mode"] == "depth" and window[1] - window[0] != end - start:
                        raise ValueError("深度窗与剧情窗帧数不同")
                    motion = refs[row["motion"]]
                    if Path(motion["path"]).suffix.lower() not in {".mp4", ".mov", ".webm", ".mkv", ".m4v"}:
                        raise ValueError("动作参考须为视频")
                    if (
                        row["mode"] == "depth"
                        and "source_start_frame" in motion
                        and motion["source_start_frame"] + window[0] != start
                    ):
                        raise ValueError("深度参考窗与原片起点不符")
                for key in segment_reference_keys(row):
                    ref = refs[key]
                    try:
                        checked_file(root, ref, hashes)
                    except (OSError, ValueError) as exc:
                        if not allow_pending_assets or key not in row["appearance"] or key == row.get("motion"):
                            raise
                        pending.append(str(exc))
                        continue
                    path = project_path(root, ref["path"])
                    if path.is_relative_to(root / MASTER_DIR) or (
                        key in row["appearance"] and not path.is_relative_to(root / "01_原始资料")
                    ):
                        if masters is None:
                            masters = {
                                Path(o["path"])
                                for a in load_images().values()
                                if a["status"] == "confirmed"
                                for o in a["outputs"]
                            }
                        if path not in masters:
                            if not allow_pending_assets or key not in row["appearance"] or key == row.get("motion"):
                                raise ValueError(f"资产确认已失效 {key}")
                            pending.append(f"资产确认已失效 {key}")
                if pending:
                    step["pending_asset_bindings"] = {sid: list(dict.fromkeys(pending))}
                    step["reason"] = "按计划资产用途先写本地提示词，资产补齐后挂图"
                if sid in written:
                    stored = written[sid]
                    if not prompt_binding_matches(stored, entry, plan, row, same_plan=same_plan):
                        step["reason"] = "本段输入或相邻接缝变化，须核对并更新交稿依据"
                        steps.append(step)
                        continue
                    prompt = stored["prompt"]
                    if (
                        not isinstance(prompt, str)
                        or not prompt.strip()
                        or any("@" + k not in prompt for k in segment_reference_keys(row))
                        or any(dialogue[k]["text"] not in prompt for k in row["dialogue_ids"])
                    ):
                        step["reason"] = "提示词须补齐参考或原对白"
                    else:
                        step.update(status="complete", reason="本地提示词已写，待补挂资产" if pending else "分段提示词已交稿")
                        if packaging and not pending:
                            deliveries.append(product_canvas_step(root, plan, row, packaging, kickoff.get("canvas"), entry))
            except (OSError, KeyError, ValueError) as exc:
                step.update(status="waiting", reason=str(exc))
        steps.append(step)
    if not ids or cursor != plan["end_frame"] or lines != list(dialogue):
        raise ValueError("复刻段未覆盖选定全片或对白遗漏、重复、顺序不符")
    return group_steps(steps + deliveries)
