"""Plan complete Seedance segments on existing director shot boundaries."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import inf, isfinite
import re


ELLIPSIS = re.compile(r"时间(?:省略|略过)|(?:略过|跳过|省略).{0,12}(?:时间|静待|分钟|小时)|(?:等待|静待|静置|静敷|过了)约?\s*[\d一二三四五六七八九十半几两N]+\s*(?:分钟|小时)|[\d一二三四五六七八九十半几两]+(?:分钟|小时)后")
MOTION = re.compile(r"动接动|动作匹配|匹配动作|连续.{0,5}(?:动势|动作)|动作延续|延续.{0,4}动作|借.{0,12}起幅|顺.{0,18}动作切|沿.{0,12}方向横接|顺.{0,10}笔触匹配|借.{0,12}动势顺切")
EVENT_COMPLETE = re.compile(r"收束|收尾|完成|结束|落定|告一段落")
PRODUCT_ACTION = re.compile(r"配料|掰管|挤料|搅拌|蘸取|刷涂|涂抹|薄涂")
COST = {"time_ellipsis": 0, "state_change": 1, "reaction_landed": 2,
        "event_complete": 2, "axis_change": 2, "sentence_end": 11, "shot_boundary": 16,
        "action_continues": 180, "question_answer": 65, "interruption": 65}
CUT_DENSITY_THRESHOLD = 0.32


@dataclass(frozen=True)
class Boundary:
    reason: str
    source: str = "inferred"

    @property
    def mandatory(self):
        return self.reason in {"time_ellipsis", "state_change"}


def shot_seconds(shot, default=0.0):
    raw = shot.get("duration_seconds")
    if isinstance(raw, (int, float)):
        return float(raw)
    match = re.search(r"(\d+(?:\.\d+)?)\s*秒", shot.get("rhythm", ""))
    return float(match[1]) if match else default


def _opens_after_wait(action):
    opening = re.split(r"[，。；,;→]", action, maxsplit=1)[0]
    return bool(ELLIPSIS.match(opening) and "后" in opening)


def ellipsis_source(left, right):
    """Locate the director quote on the correct side of the outgoing edit."""
    cut = left.get("cut", {})
    for container, name in ((cut, "cut.cut_hints"), (left, "cut_hints")):
        hints = container.get("cut_hints", [])
        if "time_ellipsis" in hints:
            return left, f"{name}.{hints.index('time_ellipsis')}", "time_ellipsis"
    for field in ("handoff", "exit"):
        if ELLIPSIS.search(cut.get(field, "")):
            return left, "cut." + field, cut[field]
    action = right.get("action", "")
    if _opens_after_wait(action):
        return right, "action", action
    action = left.get("action", "")
    if ELLIPSIS.search(action) and not _opens_after_wait(action):
        return left, "action", action
    return None


def event_complete_source(shot):
    cut = shot.get("cut", {})
    for container, field in ((cut, "cut.cut_hints"), (shot, "cut_hints")):
        hints = container.get("cut_hints", [])
        if "event_complete" in hints:
            return shot, f"{field}.{hints.index('event_complete')}", "event_complete"
    for field, text in (("cut.exit", cut.get("exit", "")), ("action", shot.get("action", ""))):
        if EVENT_COMPLETE.search(text):
            return shot, field, text
    return None


def classify_boundary(left, right, state_change=False):
    cut = left.get("cut", {})
    hints = [*cut.get("cut_hints", []), *left.get("cut_hints", [])]
    for reason, inferred in (("time_ellipsis", ellipsis_source(left, right)),
                             ("state_change", state_change)):
        if reason in hints or inferred:
            return Boundary(reason, "explicit" if reason in hints else "inferred")
    known = [h for h in hints if h in COST]
    if known:
        # A declared dependency takes precedence over a soft landing cue.
        protected = [h for h in known if COST[h] >= 65]
        return Boundary(protected[0] if protected else min(known, key=COST.get), "explicit")
    handoff = cut.get("handoff", "")
    ending = cut.get("exit", "")
    if MOTION.search(handoff):
        return Boundary("action_continues")
    if re.search("抢切|打断|支吾|卡壳|悬停", ending + handoff):
        return Boundary("interruption")
    lines = left.get("audio", {}).get("dialogue", [])
    last = lines[-1] if lines else {}
    words = last.get("text", "") if isinstance(last, dict) else str(last)
    if right.get("audio", {}).get("dialogue") and re.search(r"[?？]|反问|问句", words + ending):
        return Boundary("question_answer")
    landed = ending + " " + left.get("action", "")
    if re.search("收势|反应落定|无声.{0,5}落定", landed):
        return Boundary("reaction_landed")
    if event_complete_source(left):
        return Boundary("event_complete")
    return Boundary("sentence_end" if lines else "shot_boundary")


def narrative_asset_categories(narrative):
    return {row["asset_id"]: row["category"] for row in (narrative or {}).get("asset_requirements") or []
            if isinstance(row, dict) and row.get("asset_id") and row.get("category")}


def asset_kind(asset_id, categories=None, roles=(), output_id=""):
    category = ((categories or {}).get(asset_id) or "").strip().upper()
    if category:
        if category in {"LOCATION", "SCENE", "ENVIRONMENT"}:
            return "location"
        if category in {"PROP", "ORDINARY_PROP"}:
            return "prop"
        return "character" if category in {"CHARACTER", "PERSON"} else "other"
    if asset_id.startswith("AST-LOC-") or {"scene", "scene_background", "environment"}.intersection(roles):
        return "location"
    if asset_id.startswith("AST-PR-") or (not asset_id.startswith(("AST-PRD-", "SUP-")) and "prop" in roles):
        return "prop"
    if asset_id.startswith("AST-CH-"):
        return "character"
    if (not asset_id.startswith(("AST-PR-", "AST-PRD-", "SUP-")) and "character" in roles
            and not re.search(r"bowl|prop|product|brush|碗|道具|产品|刷具", output_id, re.I)):
        return "character"
    return "other"


def same_space_seam(left, right, left_scene, right_scene, state_conflict=False, *, asset_categories=None):
    if classify_boundary(left, right, state_conflict).mandatory:
        return False
    before, after = ({aid for aid in shot.get("source_asset_requirement_ids", [])
                      if asset_kind(aid, asset_categories) == "location"} for shot in (left, right))
    if before and after:
        return bool(before & after)
    return left_scene == right_scene


_FRAMING_TIERS = (
    (5, "微距", ("微距",)),
    (4, "特写", ("特写",)),
    (3, "近景", ("近景",)),
    (2, "中景", ("中全景", "中景")),
    (1, "全景", ("全景",)),
    (0, "远景", ("远景",)),
    (1, "全景", ("全身",)),
    (2, "中景", ("腰上", "膝上", "大半身")),
    (3, "近景", ("半身", "胸上", "肩上")),
)
_CUTAWAY = re.compile(
    r"空镜|静物|环境镜|围观|吃瓜|旁观反应|反应镜|纯手部"
    r"|(?:手部|双手|指尖|物件|道具)\w{0,12}?(?:插入|微距|特写)|插入(?:手部|物件|道具)"
)
_AXIS_CHANGE = re.compile(r"反打|对切|换轴")


def classify_framing_tier(framing: str) -> tuple[int, str] | None:
    for tier, name, terms in _FRAMING_TIERS:
        if any(term in framing for term in terms):
            return tier, name
    return None


def is_cutaway_or_empty_shot(shot: dict) -> bool:
    return any(_CUTAWAY.search(text) for text in (
        shot.get("camera", {}).get("framing", ""), shot.get("purpose", ""), shot.get("action", "")
    ))


def has_axis_change(left: dict, right: dict) -> bool:
    cut = left.get("cut", {})
    return ("axis_change" in left.get("cut_hints", []) or "axis_change" in cut.get("cut_hints", [])
            or any(_AXIS_CHANGE.search(text) for text in (
                cut.get("exit", ""), cut.get("handoff", ""), right.get("camera", {}).get("framing", "")
            )))


def evaluate_same_scene_seam(left: dict, right: dict) -> tuple[float, str | None]:
    if classify_boundary(left, right).mandatory:
        return 0.0, None
    if has_axis_change(left, right) or is_cutaway_or_empty_shot(left) or is_cutaway_or_empty_shot(right):
        return -1.5, None
    a, b = (classify_framing_tier(s.get("camera", {}).get("framing", "")) for s in (left, right))
    if a is None or b is None:
        return 0.0, None
    distance = abs(a[0] - b[0])
    if distance >= 2:
        return -1.5, None
    if distance == 1:
        return 8.0, f"同场景跨段切点景别仅差 1 档（{a[1]}→{b[1]}），建议优先选景别差≥2（特写/微距/空镜/反应镜）或标 axis_change 反打换轴"
    return 24.0, f"同场景跨段切点同为「{a[1]}」且未声明反打换轴，极易产生同机位跳切（Jump Cut）"


def product_refs(shot, catalog=()):
    """Resolve director action keys to clip IDs. Retain unresolved keys for budgeting."""
    refs = set()
    for visual in shot.get("required_visuals", []):
        action = visual.get("action_reference") or {}
        ref = action.get("reference_id")
        key = action.get("action_key")
        if ref:
            refs.add("PROD:" + ref.removeprefix("PROD:"))
        elif key:
            matches = {"PROD:" + entry["id"] for entry in catalog
                       if entry.get("action_key") == key and entry.get("role") in {"action", "technique"}}
            refs.update(matches or {key})
    return refs


def _duration_cost(seconds, target, product):
    low, high = (12, 20) if product else (18, 28)
    ideal = min(16, target) if product else target
    return (5 + ((seconds - ideal) / 7) ** 2
            + max(0, low - seconds) * 0.4 + max(0, seconds - high) ** 2
            + max(0, 6 - seconds) * 5)


def shot_visual_states(storyboard, supplements=()):
    """Index mutually exclusive states by shot and source entity."""
    states = defaultdict(dict)
    conflicts = set()

    def bind_state(sid, key, state_id):
        if states[sid].setdefault(key, state_id) != state_id:
            conflicts.add(sid)

    for scene in storyboard.get("scenes", []):
        for state in scene.get("scene_states", []):
            for sid in state["source_shot_ids"]:
                bind_state(sid, ("scene", state["entity_id"]), state["state_id"])
    for entry in supplements:
        evidence = entry.get("quality_evidence") or {}
        for use in evidence.get("uses", []):
            if "state_reference" in use.get("roles", []) and use.get("state_id"):
                for sid in use.get("source_shot_ids", []):
                    for entity in use.get("entity_ids", []):
                        bind_state(sid, ("supplement", entity), use["state_id"])
    return states, conflicts


def conflicting_states(before, after):
    return any(before[key] != after[key] for key in before.keys() & after.keys())


def validate_segment_hard_cuts(shot_ids, shots, visual_states, conflicting_shots):
    """Enforce the planner's mandatory boundaries in a hand-authored segment."""
    active = {}
    previous = None
    for shot_id in shot_ids:
        states = visual_states.get(shot_id, {})
        if shot_id in conflicting_shots:
            raise ValueError(f"{shot_id} 同镜存在互斥视觉状态")
        if previous is not None:
            boundary = classify_boundary(shots[previous], shots[shot_id], conflicting_states(active, states))
            if boundary.mandatory:
                raise ValueError(f"{previous}→{shot_id} 跨越 {boundary.reason} 硬切点，须分为独立生成段")
        active.update(states)
        previous = shot_id


def plan_segments(storyboard, *, supplements=(), product_catalog=(), asset_categories=None, target_duration=25.0, max_duration=30.0):
    if not (isfinite(target_duration) and target_duration > 0 and 4 <= max_duration <= 30):
        raise ValueError("分段软目标须为正数，有效上限须在 4–30 秒内")
    shots, scene_ids = [], []
    for scene in storyboard.get("scenes", []):
        scene_shots = scene.get("shots", [])
        shots.extend(scene_shots)
        scene_ids.extend([scene["scene_id"]] * len(scene_shots))
    states, conflicts = shot_visual_states(storyboard, supplements)

    durations = [shot_seconds(s) for s in shots]
    diagnostics = [{"shot_id": sid, "reason": "conflicting_visual_states"} for sid in sorted(conflicts)]
    for shot, seconds in zip(shots, durations):
        if not isfinite(seconds) or not 0 < seconds <= max_duration:
            diagnostics.append({"shot_id": shot["shot_id"], "reason": "shot_exceeds_max_duration"
                                if seconds > max_duration else "invalid_shot_duration"})
    if diagnostics:
        return {"segments": [], "diagnostics": diagnostics}

    shot_states = [states[s["shot_id"]] for s in shots]
    boundaries = []
    for i, (left, right) in enumerate(zip(shots, shots[1:])):
        before, after = shot_states[i:i + 2]
        boundaries.append(classify_boundary(left, right, conflicting_states(before, after)))
    boundaries.append(Boundary("event_complete"))
    same_space = [same_space_seam(left, right, scene_ids[i], scene_ids[i + 1], boundaries[i].mandatory,
                                 asset_categories=asset_categories)
                  for i, (left, right) in enumerate(zip(shots, shots[1:]))]
    space_crossings = [not same and "intercut" not in shots[i].get("cut_hints", [])
                       and "intercut" not in shots[i].get("cut", {}).get("cut_hints", [])
                       for i, same in enumerate(same_space)]
    seams = [evaluate_same_scene_seam(left, right) if same_space[i] else (0.0, None)
             for i, (left, right) in enumerate(zip(shots, shots[1:]))]
    references = [product_refs(s, product_catalog) for s in shots]
    operations = [len(PRODUCT_ACTION.findall(s.get("action", ""))) for s in shots]

    # Minimize space crossings before scoring duration and outgoing edits.
    # A short transition can still cross space when a legal split needs it.
    n = len(shots)
    unreachable = (inf, inf)
    best = [(0, 0.0)] + [unreachable] * n
    previous = [None] * (n + 1)
    for start in range(n):
        if best[start] == unreachable:
            continue
        crossings, prefix_cost = best[start]
        seconds, actions = 0.0, 0
        refs, active_states = set(), {}
        for i in range(start, n):
            seconds = round(seconds + durations[i], 9)
            if seconds > max_duration or conflicting_states(active_states, shot_states[i]):
                break
            if i > start and space_crossings[i - 1]:
                crossings += 1
            active_states.update(shot_states[i])
            refs.update(references[i])
            actions += operations[i]
            boundary = boundaries[i]
            if seconds >= 4:
                # Internal edits per second and distinct action clips are soft costs only.
                density = (i - start) / seconds
                warnings = []
                if density > CUT_DENSITY_THRESHOLD:
                    warnings.append(f"段内切点密度超过每秒 {CUT_DENSITY_THRESHOLD} 次")
                if len(refs) > 4:
                    warnings.append("产品动作视频超过 4 条")
                cost = prefix_cost + _duration_cost(seconds, target_duration, bool(refs) or actions >= 2)
                cost += max(0, density - CUT_DENSITY_THRESHOLD) * 8 + max(0, len(refs) - 4) * 2
                if i + 1 < n:
                    seam_cost, seam_warn = seams[i]
                    cost += COST[boundary.reason] + seam_cost
                    if seam_warn:
                        warnings.append(seam_warn)
                    if boundary.source == "explicit" and COST[boundary.reason] < 65:
                        cost -= 2
                score = (crossings, cost)
                if score < best[i + 1]:
                    best[i + 1] = score
                    previous[i + 1] = (start, seconds, warnings)
            if boundary.mandatory:
                break

    if best[n] == unreachable:
        stuck = max(i for i, score in enumerate(best) if score != unreachable)
        return {"segments": [], "diagnostics": [{"shot_id": shots[stuck]["shot_id"],
                "reason": "no_legal_partition", "max_duration": max_duration,
                "detail": "余下镜头无法在硬切点和相容状态范围内组成至少 4 秒的完整生成段"}]}
    segments = []
    end = n
    while end:
        start, seconds, warnings = previous[end]
        boundary = boundaries[end - 1]
        segments.append({"source_shots": [s["shot_id"] for s in shots[start:end]],
                         "suggested_duration_seconds": seconds, "cut_reason": boundary.reason,
                         "hint_source": boundary.source, "soft_warnings": warnings})
        end = start
    return {"segments": segments[::-1], "diagnostics": []}
