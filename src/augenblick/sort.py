"""Folders and file names by rule.

A rule says: below this folder, photos belong into a folder and carry a name built from
their date. Without a rule nothing is ever moved or renamed. Moving is a rename on the
same disk; it never overwrites, and every move is in the journal.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import secrets
import shutil
import threading
from pathlib import Path

from .index import Index
from .journal import Journal
from .media import file_hash

TOKEN = re.compile(r"\{([^{}]*)\}")
FORBIDDEN = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
MODES = ("ask", "auto")
CHUNK = 4 << 20


def _date(photo: dict) -> tuple[str, str, str, str, str, str]:
    taken = photo["taken"]
    return taken[0:4], taken[5:7], taken[8:10], taken[11:13], taken[14:16], taken[17:19]


TOKENS = {
    "Jahr": lambda p: _date(p)[0],
    "Monat": lambda p: _date(p)[1],
    "Tag": lambda p: _date(p)[2],
    "JJJJMMTT": lambda p: "".join(_date(p)[:3]),
    "JJJJ-MM-TT": lambda p: "-".join(_date(p)[:3]),
    "HHMMSS": lambda p: "".join(_date(p)[3:]),
    "HH-MM-SS": lambda p: "-".join(_date(p)[3:]),
    "Ordner": lambda p: p["folder"].rsplit("/", 1)[-1],
    "Kamera": lambda p: p.get("model") or "ohne Kamera",
    "Alt": lambda p: p["name"].rsplit(".", 1)[0],
}


class SortError(Exception):
    pass


def check_template(template: str, levels: bool) -> str:
    """A template as a person typed it, tidied – or an error that says what is wrong."""
    template = template.strip().strip("/") if levels else template.strip()
    for name in TOKEN.findall(template):
        if name not in TOKENS:
            raise SortError(f"unknown building block: {{{name}}}")
    rest = TOKEN.sub("", template)
    if "{" in rest or "}" in rest:
        raise SortError("unbalanced braces")
    if FORBIDDEN.search(rest.replace("/", "") if levels else rest):
        raise SortError("characters that file names cannot have")
    if levels and any(part in ("", ".", "..") for part in template.split("/") if template):
        raise SortError("invalid folder")
    return template


def render(template: str, photo: dict) -> str:
    def piece(match: re.Match) -> str:
        return FORBIDDEN.sub("_", TOKENS[match.group(1)](photo)).strip() or "_"
    return TOKEN.sub(piece, template).strip(" .")


def clean_rules(rules) -> list[dict]:
    result, seen = [], set()
    for rule in rules or []:
        scope = "/".join(part for part in str(rule.get("scope") or "").split("/") if part)
        if not scope or any(part in (".", "..") for part in scope.split("/")):
            raise SortError("a rule needs a folder it applies to")
        if scope.casefold() in seen:
            raise SortError(f"two rules for the same folder: {scope}")
        seen.add(scope.casefold())
        result.append({"scope": scope, "folder": check_template(str(rule.get("folder") or ""), True),
                       "name": check_template(str(rule.get("name") or ""), False)})
    return sorted(result, key=lambda r: r["scope"].lower())


class Rules:
    def __init__(self, rules: list[dict] | None = None):
        self.rules = sorted(rules or [], key=lambda r: -len(r["scope"]))     # the most specific first

    def rule_for(self, folder: str) -> dict | None:
        for rule in self.rules:
            if folder == rule["scope"] or folder.startswith(rule["scope"] + "/"):
                return rule
        return None

    def target(self, photo: dict) -> str:
        """Where the photo belongs, as a path below the photo root – '' if no rule has a say.

        Only photos that carry their own date are sorted; a file date is no ground for it.
        """
        rule = self.rule_for(photo["folder"])
        if not rule or photo.get("taken_src") != "exif" or not (rule["folder"] or rule["name"]):
            return ""
        folder = f"{rule['scope']}/{render(rule['folder'], photo)}" if rule["folder"] else photo["folder"]
        stem, dot, ext = photo["name"].rpartition(".")
        if not dot:
            stem, ext = photo["name"], ""
        if rule["name"]:
            stem = render(rule["name"], photo)
        return f"{folder}/{stem}{'.' + ext if ext else ''}"

    @staticmethod
    def fits(path: str, target: str) -> bool:
        """In place – also when it carries the number that keeps two photos of one second apart."""
        if not target or path == target:
            return True
        folder, _, name = path.rpartition("/")
        want_folder, _, want_name = target.rpartition("/")
        if folder != want_folder:
            return False
        stem, ext = os.path.splitext(name)
        want_stem, want_ext = os.path.splitext(want_name)
        return ext == want_ext and re.fullmatch(re.escape(want_stem) + r"-\d+", stem) is not None


def mount_points(table: str = "/proc/self/mountinfo") -> list[str]:
    """Where file systems are put in, as Linux tells it – nothing elsewhere."""
    try:
        with open(table, encoding="utf-8", errors="replace") as handle:
            fields = [line.split() for line in handle]
    except OSError:
        return []
    return [re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), f[4]) for f in fields if len(f) > 4]


def mount_of(path: Path, points: list[str]) -> str:
    """The mount point a path lies under: the longest one that is in front of it."""
    text = str(path)
    best = ""
    for point in points:
        if (text == point or text.startswith(point.rstrip("/") + "/")) and len(point) > len(best):
            best = point
    return best


class Sorter:
    def __init__(self, root: Path, index: Index, journal: Journal, lock: threading.Lock):
        self.root = root
        self.index = index
        self.journal = journal
        self._lock = lock          # shared with the editor and the trash
        self._ready: dict[str, tuple[Path, tuple[int, int], str]] = {}    # copies made ahead: source -> copy, what the source looked like, hash
        self._hashes: dict[str, str] = {}       # what a file just carried over hashes to: no need to read it a third time

    def _free(self, target: str, company: list[tuple[dict, str]] = ()) -> str:
        """The wished path, or the same with -2, -3 … if something else lies there – or where what
        goes with the photo (the film of a Live Photo, the original of a picture worked on) would
        have to go, which takes the name of its photo."""
        stem, ext = os.path.splitext(target)

        def taken(name: str) -> bool:
            if (self.root / f"{name}{ext}").exists():
                return True
            return any(self._beside(f"{name}{ext}", mate, added) != mate["path"]
                       and (self.root / self._beside(f"{name}{ext}", mate, added)).exists() for mate, added in company)

        if not taken(stem):
            return target
        number = 2
        while taken(f"{stem}-{number}"):
            number += 1
        return f"{stem}-{number}{ext}"

    @staticmethod
    def _beside(photo_path: str, mate: dict, added: str = "") -> str:
        """Where a file that goes with a photo lies once the photo lies at this path: beside it, under its name."""
        return os.path.splitext(photo_path)[0] + added + os.path.splitext(mate["path"])[1]

    def plan(self, photo: dict) -> str:
        """Where a move would really put the photo – '' if it stays."""
        target = photo.get("target") or ""
        if Rules.fits(photo["path"], target):
            return ""
        return self._free(target, self.index.company(photo))

    def _go(self, current: dict, new: str, user: str, batch: str | None, across: bool = False) -> dict:
        """Move one photo, and what goes with it. All or nothing."""
        old = current["path"]
        company = [(mate["path"], self._beside(new, mate, added)) for mate, added in self.index.company(current)]
        self._rename(old, new, across)
        done: list[tuple[str, str]] = []
        try:
            for was, now in company:
                if was != now:
                    self._rename(was, now, across)
                    done.append((was, now))
        except SortError:
            for was, now in reversed(done):             # the photo does not go without what belongs to it
                self._rename(now, was, across)
            self._rename(new, old, across)
            raise
        for was, now in done:
            self.index.moved(was, now)
        before, after = {"path": old}, {"path": new}
        if done:
            before["with"], after["with"] = [was for was, _ in done], [now for _, now in done]
        self.journal.repath(old, new)
        record = self.index.moved(old, new)
        self.journal.add(user=user, batch=batch or secrets.token_hex(6), action="move", path=new,
                         before=before, after=after, tags={},
                         sha_after=self._hashes.pop(str(self.root / new), None) or file_hash(self.root / new))
        return record

    def _rename(self, old: str, new: str, across: bool = False) -> None:
        root = self.root.resolve()
        src, dst = (root / old).resolve(), (root / new)
        if root not in src.parents or not src.is_file():
            raise SortError("file not found")
        if root not in dst.resolve().parents or (not across and old.split("/", 1)[0] != new.split("/", 1)[0]):
            raise SortError("photos stay inside their area")
        if dst.exists():
            raise SortError("the place is taken")
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.rename(src, dst)
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
                self._carry(src, dst)       # the areas lie on different disks
        except OSError as exc:
            raise SortError("file is not writable") from exc
        self._tidy(src.parent, root / old.split("/", 1)[0])

    def far(self, path: str, folder: str) -> bool:
        """Whether the file would have to be copied to get into that folder: it lies on another disk."""
        try:
            src, there = (self.root / path).resolve(), (self.root / folder).resolve()
            if src.stat().st_dev != there.stat().st_dev:
                return True
        except OSError:
            return False
        # the same file system can be put into the program in two places (two volumes of a container):
        # it gives the same number then, and still nothing can be renamed from one into the other
        points = mount_points()
        return bool(points) and mount_of(src, points) != mount_of(there, points)

    def prepare(self, path: str, folder: str, tell=None) -> None:
        """Copy a file to the disk of the folder it is to go to, ahead of the move and without holding
        the lock: a film of many gigabytes takes minutes, and nothing else should wait for it. The copy
        is compared with the file; the move itself then only puts it in place. `tell(done, total)` hears
        how far it is, in bytes – copying and comparing each count once."""
        src, there = self.root / path, self.root / folder
        if not src.is_file() or not there.is_dir() or not self.far(path, folder):
            return
        self.forget(path)
        before = src.stat()
        total, done = before.st_size * 2, 0
        temp = there / f".augenblick-{secrets.token_hex(4)}{src.suffix}"
        digest = hashlib.sha256()
        try:
            with src.open("rb") as source, temp.open("xb") as goal:
                for chunk in iter(lambda: source.read(CHUNK), b""):
                    digest.update(chunk)
                    goal.write(chunk)
                    done += len(chunk)
                    if tell:
                        tell(done, total)
                goal.flush()
                os.fsync(goal.fileno())
            check = hashlib.sha256()
            with temp.open("rb") as copy:
                for chunk in iter(lambda: copy.read(CHUNK), b""):
                    check.update(chunk)
                    done += len(chunk)
                    if tell:
                        tell(min(done, total), total)
            if check.digest() != digest.digest():
                raise SortError("the copy differs from the file")
            shutil.copystat(src, temp)
            after = src.stat()
            if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
                raise SortError("the file has changed since")
        except OSError as exc:
            temp.unlink(missing_ok=True)
            raise SortError("file is not writable") from exc
        except SortError:
            temp.unlink(missing_ok=True)
            raise
        self._ready[str(src.resolve())] = (temp, (before.st_size, before.st_mtime_ns), digest.hexdigest())

    def forget(self, path: str) -> None:
        """A copy made ahead that was not needed after all goes away."""
        ready = self._ready.pop(str((self.root / path).resolve()), None)
        if ready:
            ready[0].unlink(missing_ok=True)

    def _carry(self, src: Path, dst: Path) -> None:
        """Move to another disk: copy beside the goal, compare, put in place – only then the source goes.
        Where the copy was made ahead and the file is still what it was, only the last step is left."""
        ready = self._ready.pop(str(src), None)
        if ready:
            temp, looked, digest = ready
            now = src.stat()
            if temp.is_file() and (now.st_size, now.st_mtime_ns) == looked:
                try:
                    if dst.exists():                # never overwrite
                        raise OSError(errno.EEXIST, "the place is taken")
                    os.rename(temp, dst)
                finally:
                    temp.unlink(missing_ok=True)
                self._hashes[str(dst)] = digest
                src.unlink()
                return
            temp.unlink(missing_ok=True)
        temp = dst.with_name(f".augenblick-{secrets.token_hex(4)}{dst.suffix}")
        try:
            shutil.copy2(src, temp)
            if file_hash(temp) != file_hash(src):
                raise OSError(errno.EIO, "the copy differs from the file")
            if dst.exists():                # never overwrite
                raise OSError(errno.EEXIST, "the place is taken")
            os.rename(temp, dst)
        finally:
            temp.unlink(missing_ok=True)
        src.unlink()

    @staticmethod
    def _tidy(folder: Path, area: Path) -> None:
        """Remove folders that are left without a single file – never the area itself."""
        while folder != area and area in folder.parents:
            try:
                folder.rmdir()         # refuses unless really empty
            except OSError:
                return
            folder = folder.parent

    def move(self, photo: dict, user: str, batch: str | None = None) -> dict:
        with self._lock:
            current = self.index.by_path(photo["path"])
            if not current:
                raise SortError("file not found")
            new = self.plan(current)
            if not new:
                return current
            return self._go(current, new, user, batch)

    def transfer(self, photo: dict, folder: str, user: str, batch: str | None = None) -> dict:
        """Put a photo into another folder, of its own area or another one. Where a rule has a say
        over that folder, the rule decides where exactly it lands; else it lies in the folder itself."""
        with self._lock:
            current = self.index.by_path(photo["path"])
            if not current:
                raise SortError("file not found")
            parts = folder.split("/")
            if not folder or any(not part or part.startswith((".", "@")) or part == ".." for part in parts) \
                    or not (self.root / folder).is_dir():
                raise SortError("unknown folder")
            planner = self.index.planner
            there = dict(current, area=parts[0], folder=folder, path=f"{folder}/{current['name']}")
            want = (planner.target(there) if planner else "") or there["path"]
            old = current["path"]
            if want == old or Rules.fits(old, want):
                return current                  # it lies there already
            return self._go(current, self._free(want, self.index.company(current)), user, batch, across=True)

    def undo(self, entry: dict, user: str) -> dict:
        if entry["undone"]:
            raise SortError("already taken back")
        with self._lock:
            now, old = entry["path"], entry["before"]["path"]
            # where a file lies does not depend on what is in it: later changes to the photo do not block this
            if not (self.root / now).is_file():
                raise SortError("file not found")
            mates = list(zip(entry["after"].get("with") or [], entry["before"].get("with") or []))
            if entry["after"].get("film"):                  # written like this for a short while
                mates.append((entry["after"]["film"], entry["before"]["film"]))
            mates = [(there, home) for there, home in mates if (self.root / there).is_file()]
            if any((self.root / home).exists() for _, home in mates):
                raise SortError("the place is taken")
            for there, home in mates:                       # what went with the photo goes back with it
                self._rename(there, home, across=True)
                self.index.moved(there, home)
            self._rename(now, old, across=True)      # back to where the journal says it came from
            self.journal.repath(now, old)
            self.journal.mark_undone(entry["id"], user)
            return self.index.moved(now, old)
