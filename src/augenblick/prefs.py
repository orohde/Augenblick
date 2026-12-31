"""What this app remembers per person beyond the shared settings (``fundament.prefs``): the albums pinned
to the start page and the questions not to be asked again. Text size and page width it does not have."""

from pydantic import BaseModel, Field

from fundament import prefs
from fundament.prefs import MAX_PATH_LEN

MAX_PINS = 100
MAX_QUIET = 50


class PrefsStore(prefs.PrefsStore):
    def shown(self, p: dict) -> dict:
        shared = super().shown(p)
        lists = {key: [one for one in p[key] if isinstance(one, str)] if isinstance(p.get(key), list) else []
                 for key in ("pins", "quiet")}
        return {**{key: shared[key] for key in ("tree_open", "language", "accent")}, **lists}

    def checked(self, key: str, value):
        if key == "pins":                 # the albums pinned to the start page, in their order
            return list(dict.fromkeys(str(a).strip("/") for a in value if a and len(str(a)) <= MAX_PATH_LEN))[:MAX_PINS]
        if key == "quiet":                # the questions before a change not wanted any more, by their short names
            return sorted({str(n) for n in value
                           if n and len(str(n)) <= 40 and str(n).replace("-", "").isalnum()})[:MAX_QUIET]
        return super().checked(key, value)


class TreePrefs(BaseModel):
    tree_open: list[str] | None = Field(None, max_length=5000)
    language: str | None = Field(None, max_length=5)
    accent: str | None = Field(None, max_length=20, description="colour of the look: one of palette.css, '' = the app's own")
    pins: list[str] | None = Field(None, max_length=100, description="albums pinned to the start page, in order")
    quiet: list[str] | None = Field(None, max_length=50, description="questions this person no longer wants asked")
