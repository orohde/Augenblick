"""What the shared package brings into this app, and what the app adds to it."""

import dataclasses
import json
import os
import subprocess
import sys
import time

import pytest

from augenblick.app import create_app
from conftest import PASSWORD, browser
from test_ai import FakeModel, model  # noqa: F401 – the stand-in model is a fixture

BROKEN = '{"trash_days": 0, "ke'


@pytest.fixture
def rw(settings):
    app = create_app(dataclasses.replace(settings, readonly=False), background=False)
    app.state.index.scan()
    client = browser(app)
    assert client.post("/api/setup", json={"username": "oliver", "password": PASSWORD}).status_code == 201
    return client


def again(settings, signed_in):
    """The same folders after a restart, with the browser still signed in."""
    client = browser(create_app(dataclasses.replace(settings, readonly=False), background=False))
    client.cookies.update(signed_in.cookies)
    return client


# ------------------------------------------------------------------ damaged files


def refused(answer, name: str) -> bool:
    return answer.status_code == 503 and answer.json()["detail"] == {"code": "damaged file", "file": name}


def test_damaged_settings_are_said_and_kept(rw, settings):
    """A damaged file is no fresh installation: 30 days would empty a trash somebody wanted to keep."""
    assert rw.put("/api/trash/settings", json={"days": 0}).json() == {"days": 0}
    path = settings.data / "settings.json"
    assert path.stat().st_mode & 0o777 == 0o600
    path.write_text(BROKEN)
    after = again(settings, rw)                              # it starts all the same, to say so
    for client in (rw, after):
        assert refused(client.get("/api/me"), "settings.json") and refused(client.get("/api/trash"), "settings.json")
        assert refused(client.put("/api/trash/settings", json={"days": 5}), "settings.json")
        assert refused(client.put("/api/mcp/settings", json={"on": True}), "settings.json")
    assert path.read_text() == BROKEN
    path.write_text(json.dumps({"trash_days": 0}))           # repaired: goes on without a restart
    assert rw.get("/api/trash").json()["days"] == 0


@pytest.mark.parametrize("wrong", [{"trash_days": "0"}, {"mcp": "false"}, {"faces": False}, {"sort_rules": {}},
                                   {"sort_rules": [{"scope": "Familie"}]}, {"covers": {"Oma": 1}}])
def test_settings_of_the_wrong_kind_count_as_damaged(rw, settings, wrong):
    (settings.data / "settings.json").write_text(json.dumps(wrong))
    assert refused(rw.get("/api/trash"), "settings.json")


def test_a_damaged_list_of_upload_keys_stays(rw, settings):
    """Otherwise the next save would take the keys off every phone."""
    rw.put("/api/upload", json={"area": "Familie"})
    key = rw.post("/api/upload/keys", json={"name": "Telefon"}).json()["key"]
    path, phone = settings.data / "upload.json", {"Authorization": f"Bearer {key}", "Depth": "0"}
    good = path.read_text()
    assert rw.request("PROPFIND", "/dav", headers=phone).status_code == 207
    for bad in (good[:-9], '{"keys": 5}', '{"keys": [{"name": "Telefon"}]}'):
        path.write_text(bad)
        assert refused(rw.get("/api/upload"), "upload.json")
        assert refused(rw.post("/api/upload/keys", json={"name": "Neu"}), "upload.json")
        for method in ("PROPFIND", "PUT"):
            assert rw.request(method, "/dav/neu.jpg", headers=phone, content=b"x").status_code == 503
        assert path.read_text() == bad and not list(settings.photos.glob("Familie/neu*"))
    path.write_text(good)
    assert rw.request("PROPFIND", "/dav", headers=phone).status_code == 207


def test_damaged_accounts_and_ai_settings_are_kept(rw, settings):
    for name, address in (("ai", "/api/ai"), ("security", "/api/security"), ("users", "/api/users")):
        path = settings.data / f"{name}.json"
        good = path.read_text() if path.exists() else None
        path.write_text(BROKEN)
        assert refused(rw.get(address), f"{name}.json"), name
        assert path.read_text() == BROKEN
        path.unlink() if good is None else path.write_text(good)
    assert rw.get("/api/users").status_code == 200


def test_the_start_page_does_without_damaged_titles(rw, settings):
    path = settings.data / "memories.json"
    path.write_text(BROKEN)
    assert rw.get("/api/memories").status_code == 200
    [kept] = settings.data.glob("memories.damaged-*.json")
    assert kept.read_text() == BROKEN and not path.exists()


# ------------------------------------------------------------------ one process


def test_a_second_process_does_not_touch_the_index(tmp_path):
    """Turned away before anything is opened: not one file appears."""
    data, photos = tmp_path / "data", tmp_path / "photos"
    data.mkdir()
    code = ("import fundament.files as f, sys; f.only_one_process(__import__('pathlib').Path(sys.argv[1]), wait=0); "
            "print('da', flush=True); sys.stdin.read()")
    first = subprocess.Popen([sys.executable, "-c", code, data], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert first.stdout.readline() == "da\n"
        second = subprocess.Popen([sys.executable, "-m", "augenblick"], stderr=subprocess.DEVNULL,
                                  env={**os.environ, "AUGENBLICK_DATA": str(data), "AUGENBLICK_PHOTOS": str(photos),
                                       "AUGENBLICK_PORT": "0", "VERSIONSPRUEFUNG": "0"})
        time.sleep(5)                    # it waits up to 20 seconds for a predecessor to leave
        assert second.poll() is None and [p.name for p in data.iterdir()] == [".lock"] and not photos.exists()
        second.kill()
        second.wait()
    finally:
        first.kill()
        first.wait()


# ------------------------------------------------------------------ what the app adds


def test_accounts_keep_their_mail_fields(rw, settings):
    """Nothing in the app sets them, but an installation may have them: they must not get lost."""
    path = settings.data / "users.json"
    raw = json.loads(path.read_text())
    raw["users"][0].update(emails=["oliver@example.org"], mail_area="Familie")
    path.write_text(json.dumps(raw))
    [shown] = rw.get("/api/users").json()
    assert shown["emails"] == ["oliver@example.org"] and shown["mail_target"] == "Familie"
    assert rw.patch("/api/users/oliver", json={"display_name": "Oliver R."}).status_code == 200
    [stored] = json.loads(path.read_text())["users"]
    assert stored["emails"] == ["oliver@example.org"] and stored["mail_area"] == "Familie"


def test_personal_settings(rw):
    assert rw.get("/api/me/prefs").json() == {"tree_open": [], "language": "", "accent": "", "pins": [], "quiet": []}
    saved = rw.put("/api/me/prefs", json={"pins": ["/Reisen/", "Alt", "Reisen"], "quiet": ["b-1", "a", "no good", "a"],
                                          "tree_open": ["b", "a"], "accent": "lagune"}).json()
    assert saved == {"tree_open": ["a", "b"], "language": "", "accent": "lagune", "pins": ["Reisen", "Alt"],
                     "quiet": ["a", "b-1"]}
    assert rw.put("/api/me/prefs", json={"pins": [], "accent": "pink"}).status_code == 400
    assert rw.get("/api/me/prefs").json() == saved                       # all or nothing
    assert rw.put("/api/me/prefs", json={"pins": [str(n) for n in range(101)]}).status_code == 422


def test_limits_of_the_ai_settings(rw):
    assert rw.put("/api/ai", json={"monthly_limit_usd": 100000}).json()["monthly_limit_usd"] == 100000
    for wrong in (-1, 100001, "viel"):
        assert rw.put("/api/ai", json={"monthly_limit_usd": wrong}).status_code == 422
    assert rw.put("/api/ai", json={"base_url": "ftp://x", "provider": "ollama"}).status_code == 400
    assert rw.put("/api/ai", json={"provider": "anderswo"}).status_code == 400
    state = rw.get("/api/ai").json()
    assert state["provider"] == "anthropic" and state["monthly_limit_usd"] == 100000


def test_the_connection_test_answers_with_ok_or_a_reason(rw, model):  # noqa: F811
    assert rw.post("/api/ai/test").json() == {"ok": False, "error": "no API key"}
    rw.put("/api/ai", json={"provider": "ollama", "base_url": model, "model": "sehmodell"})
    done = rw.post("/api/ai/test").json()                                # also while the AI is switched off
    assert done["ok"] is True and done["model"] == "sehmodell" and done["text"]
    assert FakeModel.seen


def test_the_shared_menu_is_served(rw):
    page = rw.get("/").text
    assert "data-settings-menu" in page and page.index("fundament/menu.js") < page.index('src="app.js')
    assert page.index("style.css") < page.index("fundament/menu.css")
    for name in ("menu.js", "menu.css"):
        assert rw.get(f"/fundament/{name}").status_code == 200
