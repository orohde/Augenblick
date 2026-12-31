"""Open pages learn about changes: the counter, the stream and who reports what."""

import asyncio
import json

from fundament.changes import Changes, topics_for

from augenblick.app import ROUTE_TOPICS

from test_mcp import beach, call, rw  # noqa: F401  (fixture)


def _collect(changes: Changes, last_id: str | None, rounds: int) -> list[str]:
    """Run the stream for a few rounds, as a page would see it."""
    async def run():
        out, left = [], [rounds]

        async def gone():
            left[0] -= 1
            return left[0] <= 0
        async for chunk in changes.stream(last_id, gone):
            out.append(chunk)
        return out
    return asyncio.run(run())


def _events(chunks: list[str]) -> list[tuple[str, dict]]:
    found = []
    for chunk in chunks:
        lines = dict(line.split(": ", 1) for line in chunk.strip().split("\n") if ": " in line and not line.startswith(":"))
        if "event" in lines:
            found.append((lines["event"], json.loads(lines["data"])))
    return found


def test_topics_for_paths():
    assert topics_for("/api/photos/abc", ROUTE_TOPICS) == ("photos",)
    assert topics_for("/api/move", ROUTE_TOPICS) == ("photos",)
    assert topics_for("/api/inbox/accept", ROUTE_TOPICS) == ("inbox", "photos")
    assert topics_for("/api/upload", ROUTE_TOPICS) == ("inbox", "photos")
    assert topics_for("/api/users", ROUTE_TOPICS) == ("settings",)
    assert topics_for("/api/mcp/settings", ROUTE_TOPICS) == ("settings",)
    for quiet in ("/api/login", "/api/me/prefs", "/api/mcp", "/api/photos/zip", "/api/photos/abc/develop/preview",
                  "/api/job/seen", "/api/upload/keys", "/api/faces/search"):
        assert topics_for(quiet, ROUTE_TOPICS, ("/develop/preview",)) == (), quiet


def test_since_and_gaps():
    changes = Changes()
    assert changes.since(0) == []
    changes.notify("docs", origin="tab1")
    changes.notify("")                                   # nothing to say: no event
    assert changes.seq == 1
    assert [(s, set(t), o) for s, t, o in changes.since(0)] == [(1, {"docs"}, "tab1")]
    for _ in range(300):
        changes.notify("docs")
    assert changes.since(0) is None                      # too far behind: reload everything


def test_stream_hello_change_resync():
    changes = Changes()
    assert _events(_collect(changes, None, 1)) == [("hello", {})]
    changes.notify("docs", origin="a")
    changes.notify("inbox", origin="b")
    got = _events(_collect(changes, f"{changes.boot}-0", 1))
    assert ("change", {"topics": ["docs"], "origin": "a"}) in got
    assert ("change", {"topics": ["inbox"], "origin": "b"}) in got
    # an id from before a restart: the page reloads all
    assert _events(_collect(changes, "123-4", 1))[0][0] == "resync"


def test_stream_ends_on_shutdown():
    changes = Changes()
    changes.closing.set()
    assert _events(_collect(changes, None, 100)) == [("hello", {})]


def test_writes_are_reported(rw):
    changes = rw.app.state.changes
    seq = changes.seq
    rw.get("/api/timeline")
    assert changes.seq == seq                            # reading is no change
    res = rw.post("/api/folders", json={"path": "Familie/Neu"}, headers={"X-Client-Id": "tab-7"})
    assert res.status_code == 201, res.text
    [(_, topics, origin)] = changes.since(seq)
    assert set(topics) == {"photos"} and origin == "tab-7"
    seq = changes.seq
    assert rw.post("/api/folders", json={"path": "Familie/Neu"}).status_code >= 400
    assert changes.seq == seq                            # a refused write changed nothing


def test_mcp_writes_are_reported(rw):
    changes = rw.app.state.changes
    seq = changes.seq
    key = beach(rw)
    assert changes.seq == seq                            # reading tools stay quiet
    error, _ = call(rw, "trash_photos", keys=[key])
    assert not error
    assert [set(t) for _, t, _ in changes.since(seq)] == [{"photos"}]


def test_a_look_at_a_recipe_is_no_change(rw):
    changes, key = rw.app.state.changes, beach(rw)
    seq = changes.seq
    assert rw.post(f"/api/photos/{key}/develop/preview", json={"brightness": 10}).status_code == 200
    assert changes.seq == seq


def test_events_need_a_login(rw):
    rw.cookies.clear()
    assert rw.get("/api/events").status_code == 401
