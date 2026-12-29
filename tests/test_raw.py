"""Raw files of cameras: shown through the picture they carry, never written to, never taken for a copy."""

import dataclasses
import io
import shutil
import struct

import pytest
from PIL import Image

from augenblick.app import create_app
from augenblick.media import read_image
from conftest import PASSWORD, browser

pytestmark = pytest.mark.skipif(not shutil.which("exiftool"), reason="exiftool is not installed")


def scene(size=(1920, 1280)) -> Image.Image:
    """Something with light and shade in it, so two of them can be found alike."""
    image = Image.radial_gradient("L").resize(size).convert("RGB")
    image.paste((200, 40, 30), (size[0] // 8, size[1] // 6, size[0] // 3, size[1] // 2))
    image.paste((20, 60, 180), (size[0] // 2, size[1] // 2, size[0] * 7 // 8, size[1] * 3 // 4))
    return image


def jpeg(image, orientation=1, model="X-Test") -> bytes:
    exif = Image.Exif()
    exif[0x010F], exif[0x0110], exif[0x0112] = "FUJIFILM", model, orientation
    exif[0x8769] = {0x9003: "2024:05:06 07:08:09"}
    out = io.BytesIO()
    image.save(out, "JPEG", exif=exif.tobytes(), quality=88)
    return out.getvalue()


def raf(picture: bytes) -> bytes:
    """The head of a Fujifilm raw file with its finished picture, and some sensor data behind it."""
    head = b"FUJIFILMCCD-RAW 0201FF159501X-Test".ljust(0x3c, b"\0") + b"0100" + bytes(0x54 - 0x40)
    start, end = 0x94, 0x94 + len(picture)
    head += struct.pack(">6I", start, len(picture), end, 4, end + 4, 64)
    return head.ljust(start, b"\0") + picture + bytes(4) + bytes(range(64))


@pytest.fixture
def rw(settings):
    settings = dataclasses.replace(settings, readonly=False)
    folder = settings.photos / "Familie/Roh"
    folder.mkdir(parents=True)
    (folder / "DSCF0001.RAF").write_bytes(raf(jpeg(scene())))
    (folder / "DSCF0001.JPG").write_bytes(jpeg(scene((4896, 3264))))        # the camera wrote both
    (folder / "DSCF0002.raf").write_bytes(raf(jpeg(scene(), orientation=6)))
    (folder / "kaputt.nef").write_bytes(b"kein Rohbild")
    app = create_app(settings, background=False)
    app.state.index.scan()
    client = browser(app)
    assert client.post("/api/setup", json={"username": "oliver", "password": PASSWORD}).status_code == 201
    client.app_ = app
    return client


def test_a_raw_file_is_shown_through_its_picture(rw):
    photo = rw.app_.state.index.by_path("Familie/Roh/DSCF0001.RAF")
    assert (photo["width"], photo["height"], photo["error"]) == (1920, 1280, "")
    assert photo["taken"] == "2024-05-06T07:08:09" and photo["model"] == "X-Test"
    lying = rw.app_.state.index.by_path("Familie/Roh/DSCF0002.raf")
    assert (lying["width"], lying["height"], lying["orientation"]) == (1280, 1920, 1)       # held upright
    for what, edge in (("thumb", 480), ("preview", 1920)):
        small = Image.open(io.BytesIO(rw.get(f"/api/photos/{lying['key']}/{what}").content))
        assert small.height == edge and small.height > small.width
    assert rw.app_.state.index.by_path("Familie/Roh/kaputt.nef")["error"]
    assert {a["id"]: a["count"] for a in rw.get("/api/auto").json()}["raw"] >= 2


def test_a_raw_file_is_never_written_to(rw):
    photo = rw.app_.state.index.by_path("Familie/Roh/DSCF0001.RAF")
    shown = rw.get(f"/api/photos/{photo['key']}").json()
    assert not shown["can_write"] and not shown["can_turn"] and not shown["can_develop"] and shown["can_delete"]
    assert rw.patch(f"/api/photos/{photo['key']}", json={"rating": 5}).status_code == 422


def test_raw_and_jpeg_of_one_shot_are_no_copies(rw):
    dupes, index = rw.app_.state.dupes, rw.app_.state.index
    dupes.search(["Familie"])
    names = [{row["name"] for row in bundle["files"]} for bundle in dupes.groups(["Familie"], "alike")]
    assert not any("DSCF0001.RAF" in bundle for bundle in names)
    shutil.copy(index.root / "Familie/Roh/DSCF0001.RAF", index.root / "Familie/2024/noch.raf")       # the very same data
    index.scan()
    names = [{row["name"] for row in bundle["files"]} for bundle in dupes.groups(["Familie"])]
    assert {"DSCF0001.RAF", "noch.raf"} in names


def dng(stamp: Image.Image, better: bytes = b"") -> bytes:
    """A camera's DNG: a small uncompressed picture in front, a finished JPEG in a directory further in."""
    pixels, head = stamp.tobytes(), 8
    def directory(at, entries, extra):                  # noqa: E306
        body, tail = struct.pack("<H", len(entries)), b""
        room = at + 2 + 12 * len(entries) + 4
        for tag, kind, count, value in sorted(entries):
            if isinstance(value, bytes):
                body += struct.pack("<HHII", tag, kind, count, room + len(tail))
                tail += value + b"\0" * (len(value) % 2)
            else:
                body += struct.pack("<HHII", tag, kind, count, value)
        return body + bytes(4) + tail + extra
    first = head + len(pixels) + len(pixels) % 2
    entries = [(254, 4, 1, 1), (256, 4, 1, stamp.width), (257, 4, 1, stamp.height), (258, 3, 3, struct.pack("<3H", 8, 8, 8)),
               (259, 3, 1, 1), (262, 3, 1, 2), (272, 2, 7, b"X-Test\0"), (273, 4, 1, head), (277, 3, 1, 3),
               (278, 4, 1, stamp.height), (279, 4, 1, len(pixels)), (50706, 1, 4, 0x00000401)]
    size = len(directory(first, entries + [(330, 4, 1, 0)], b""))
    sub = first + size
    if better:
        entries.append((330, 4, 1, sub))
    data = b"II*\0" + struct.pack("<I", first) + pixels + b"\0" * (len(pixels) % 2) + directory(first, entries, b"")
    if better:
        assert len(data) == sub
        inner = [(254, 4, 1, 1), (256, 4, 1, 1920), (257, 4, 1, 1280), (259, 3, 1, 7), (262, 3, 1, 6),
                 (273, 4, 1, 0), (279, 4, 1, len(better))]
        start = sub + len(directory(sub, inner, b""))
        inner[5] = (273, 4, 1, start)
        data += directory(sub, inner, b"") + better
    return data


def test_a_dng_with_only_a_stamp_in_front_shows_the_better_picture():
    stamp = scene((256, 171))
    assert Image.open(io.BytesIO(dng(stamp, jpeg(scene())))).size == (256, 171)       # what was shown before
    assert read_image(dng(stamp, jpeg(scene())), "dng")[0].size == (1920, 1280)
    assert read_image(dng(stamp), "dng")[0].size == (256, 171)                        # nothing better inside: it stays


def test_the_way_a_raw_file_is_held(tmp_path):
    """Pictures lying on their side are turned once – and those a camera has turned already are left alone."""
    assert read_image(raf(jpeg(scene(), orientation=8)), "raf")[0].size == (1280, 1920)
    assert read_image(raf(jpeg(scene((1280, 1920)), orientation=8)), "raf")[0].size == (1280, 1920)
    with pytest.raises(ValueError):
        read_image(b"FUJIFILMCCD-RAW nichts", "raf")
