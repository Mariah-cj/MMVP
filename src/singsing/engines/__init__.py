"""外部/本地推理引擎封装（FasterLivePortrait 虚拟形象驱动 + 故事原画生成 + 按需动态短片 I2V）。"""

from singsing.engines.i2v import (
    I2VGenResult,
    generate_i2v_clips,
)
from singsing.engines.liveportrait import (
    AvatarDrivePreset,
    DriveAvatarResult,
    LivePortraitOptions,
    drive_avatar,
    get_default_avatar_path,
    prepare_avatar_portrait_square,
    resolve_project_avatar_path,
)
from singsing.engines.story import (
    ComfyUIClient,
    ShotLockedError,
    StoryGenResult,
    generate_story_images,
)

__all__ = [
    "AvatarDrivePreset",
    "ComfyUIClient",
    "DriveAvatarResult",
    "I2VGenResult",
    "LivePortraitOptions",
    "ShotLockedError",
    "StoryGenResult",
    "drive_avatar",
    "generate_i2v_clips",
    "generate_story_images",
    "get_default_avatar_path",
    "prepare_avatar_portrait_square",
    "resolve_project_avatar_path",
]
