"""Local preferences and wallpaper for Archer's default page."""
import base64
import binascii
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

JPEG_PREFIX = "data:image/jpeg;base64,"
MAX_IMAGE_LENGTH = 1_500_000
MAX_BODY_LENGTH = MAX_IMAGE_LENGTH + 4096


class HomeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    mode: Literal["both", "search", "ai"] = "both"
    background: Literal["default", "color", "photo", "dots"] = "default"
    color: str = Field(default="#172921", pattern=r"^#[0-9a-fA-F]{6}$")
    wallpaper: str = Field(default="", max_length=MAX_IMAGE_LENGTH)
    animation: bool = True
    logo: bool = True
    greeting: bool = True
    headline: str = Field(default="", max_length=80)
    subtitle: str = Field(default="", max_length=80)

    def validate_wallpaper(self):
        if not self.wallpaper:
            if self.background in ("photo", "dots"):
                raise ValueError("Choose a wallpaper image first.")
            return self
        if not self.wallpaper.startswith(JPEG_PREFIX):
            raise ValueError("Choose a valid wallpaper image.")
        try:
            data = base64.b64decode(self.wallpaper[len(JPEG_PREFIX):], validate=True)
            with Image.open(BytesIO(data), formats=["JPEG"]) as image:
                if max(image.size) > 1600:
                    raise ValueError("Wallpaper dimensions are too large.")
                image.load()
        except (OSError, binascii.Error, Image.DecompressionBombError) as exc:
            raise ValueError("Choose a valid wallpaper image.") from exc
        return self


def load(directory: Path) -> HomeSettings:
    try:
        # The file was validated when saved. Avoid decoding its JPEG on every Home visit.
        return HomeSettings.model_validate_json((directory / "home-settings.json").read_bytes())
    except (OSError, ValueError, TypeError):
        return HomeSettings()


def save(directory: Path, prefs: HomeSettings) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as file:
        temp = Path(file.name)
    try:
        temp.write_text(prefs.model_dump_json(), encoding="utf-8")
        temp.replace(directory / "home-settings.json")
    finally:
        temp.unlink(missing_ok=True)
