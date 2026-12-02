"""Local reference formats and media tools shared by submission checks.

Extensions identify supported paths, not codecs, trusted bytes or platform support.
"""

import shutil
import sys
from pathlib import Path


MEDIA_EXTENSIONS = {
    'image': frozenset({'.png', '.jpg', '.jpeg', '.webp'}),
    'video': frozenset({'.mp4', '.mov', '.mkv', '.webm'}),
    'audio': frozenset({'.wav', '.mp3', '.m4a'}),
}

LOCAL_REFERENCE_EXTENSIONS = frozenset({'.json', '.md', '.txt', '.pdf'}).union(
    *MEDIA_EXTENSIONS.values())


def media_tool(tool):
    """Prefer PATH. MeowLoad on macOS installs the two tools in separate versioned folders."""
    if tool != "ffprobe" or shutil.which(tool) or sys.platform != "darwin":
        return tool
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        version = Path(ffmpeg).resolve().parent
        if version.parent.name == "ffmpeg" and version.parent.parent.parent.name == "com.meowload.desktop":
            probe = version.parent.parent / "ffprobe" / version.name / "ffprobe"
            if probe.is_file():
                return str(probe)
    return tool
