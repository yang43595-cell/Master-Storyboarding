"""Check source windows and prompt exclusions for depth-reference delivery."""

import json
import subprocess
from fractions import Fraction

from .media_types import media_tool

DEPTH_REFERENCE_EXCLUSION = (
    "深度视频只参考构图、机位、运镜、站位和动作节拍。"
    "忽略其中的字幕、贴纸、界面文字、水印，不沿用参考原声。"
)
_LEGACY_DEPTH_REFERENCE_EXCLUSION = DEPTH_REFERENCE_EXCLUSION.replace(
    "水印，不沿用", "水印、旧商品及包装形态，不沿用"
)


def product_visible_frames(plan, *, required=False):
    """Return the registered product exclusion windows on the source time axis."""
    windows = plan.get("product_visible_frames")
    if windows is None and not required:
        return None
    if not isinstance(windows, list) or any(
        not isinstance(pair, list) or len(pair) != 2
        or any(type(frame) is not int for frame in pair)
        or not plan["first_frame"] <= pair[0] < pair[1] <= plan["end_frame"]
        for pair in windows
    ):
        raise ValueError("复刻计划须实看原片并登记连续产品段排除窗 product_visible_frames")
    return windows


def require_product_free_window(start, end, windows, label):
    if windows is not None and any(start < right and end > left for left, right in windows):
        raise ValueError(f"{label} 深度参考覆盖产品段排除窗，须先实际切除，产品画面按本轮决定另行写词")


def check_depth_coverage(plan, windows):
    """Exclude source-product frames from depth, whatever the target segment depicts."""
    for segment in plan["segments"]:
        mode = segment["mode"]
        label = segment["id"]
        if mode == "depth":
            require_product_free_window(*segment["frames"], windows, label)
        if mode == "text":
            reason = segment.get("depth_omission_reason")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError(f"{label} 未保留剧情深度，须补深度或登记本窗缺少可用深度的具体原因")


def check_depth_subclip(project, plan, segment, *, ffprobe="ffprobe"):
    """Probe the entire registered upload, not just the window used in the prompt."""
    sid = segment["id"]
    start, end = segment["frames"]
    ref = plan["references"][segment["motion"]]
    length = end - start
    recovery = f"请运行 prepare_depth_clips.py --segment-id {sid}，并将输出按本段重新登记"
    if (ref.get("source_start_frame") != start or ref.get("frame_count") != length
            or segment["reference_frames"] != [0, length]):
        raise ValueError(f"{sid} 登记参考覆盖母片或其他帧窗，须使用本段深度裁片。{recovery}")
    path = project / ref["path"]
    try:
        output = subprocess.run(
            [media_tool(ffprobe), "-v", "error", "-protocol_whitelist", "file", "-count_frames", "-select_streams",
             "V:0", "-show_entries",
             "stream=nb_read_frames,avg_frame_rate", "-of", "json", str(path)],
            check=True, capture_output=True, text=True, timeout=60,
        )
        stream, = json.loads(output.stdout)["streams"]
        frames = int(stream["nb_read_frames"])
        fps = Fraction(stream["avg_frame_rate"])
    except FileNotFoundError as exc:
        raise ValueError(f"{sid} 需要 ffprobe 核实正式上传的深度裁片") from exc
    except (subprocess.SubprocessError, KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"{sid} 无法读取深度裁片的实际帧数或帧率。{recovery}") from exc
    if frames != length or abs(float(fps) - plan["fps"]) > 0.01:
        raise ValueError(f"{sid} 实际深度片为 {frames} 帧、{float(fps):g} fps，登记窗为 {length} 帧、"
                         f"{plan['fps']:g} fps。{recovery}")


def check_depth_group(plan, group, windows):
    """The entire file is uploaded, so a clean logical sub-window is insufficient."""
    depth = [key for key in group["reference_keys"] if plan["references"][key]["role"] == "depth"]
    for key in depth:
        ref = plan["references"][key]
        start, length = ref.get("source_start_frame"), ref.get("frame_count")
        if type(start) is not int or type(length) is not int or length <= 0:
            raise ValueError(f"{key} 缺少实传深度片的原片起点或帧数")
        require_product_free_window(start, start + length, windows, key)
    if depth and not any(text in group["prompt"] for text in (
            DEPTH_REFERENCE_EXCLUSION, _LEGACY_DEPTH_REFERENCE_EXCLUSION)):
        raise ValueError(f"{group['id']} 正文须写明深度参考范围，并明确忽略其中的字幕等内容")
