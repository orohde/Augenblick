"""Who the app is and who is asking. The work itself is done in the shared package ``fundament``."""

from __future__ import annotations

from fastapi import Request

from fundament.auth import Auth, User, client_ip
from fundament.identity import App

from .lang import LANGUAGES, known

APP = App(name="Augenblick!", slug="augenblick", key_prefix="agb_")

auth = Auth(APP, read_areas=lambda request: [a["name"] for a in request.app.state.index.areas()],
            # JSON-RPC always comes as POST; the tools check the right themselves
            reading_posts=("/api/mcp",))
current_user, require_admin = auth.current_user, auth.require_admin


def request_lang(request: Request) -> str:
    """The language of whoever asks: the browser says which one it shows (X-Language); a script that
    says nothing gets the language the notifications are set to."""
    asked = request.headers.get("x-language", "")
    return asked if asked in LANGUAGES else known(request.app.state.security.load().language)


__all__ = ["APP", "User", "auth", "client_ip", "current_user", "request_lang", "require_admin"]
