"""What the AI is asked about photos and memories, and how its answers are read.

Providers, keys, prices and the monthly limit are the shared code (``fundament.ai``); here stands what
this app adds to its settings: the instructions on offer and what the AI may do by itself.
"""

from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass, field

from fundament import ai
from fundament.ai import AIError

from .lang import ANSWER_IN, PHOTO_TASK, PHOTO_TASK_BEFORE, known


@dataclass
class AIConfig(ai.AIConfig):
    prompts: list[dict] = field(default_factory=list)  # [{name, text}] for "KI fragen"; empty = the built-in one
    default_prompt: str = ""      # name of the instruction that is preselected
    memories: bool = False        # may be asked to name a memory and choose the picture that stands for it
    inbox_auto: bool = False      # looks at what arrives in the inbox by itself and proposes

    def apply(self, changes: dict) -> None:
        super().apply({key: value for key, value in changes.items() if key != "prompts"})
        self.take_prompts(changes, "prompts", "default_prompt")


# ------------------------------------------------------------------ photos

DEFAULT_PROMPT_NAME, DEFAULT_PROMPT = PHOTO_TASK["de"]
PHOTO_SYSTEM = (
    "Du hilfst, ein privates Fotoarchiv zu beschriften. Du bekommst ein Foto, einige Angaben dazu und einen Auftrag. "
    "Antworte ausschließlich mit einem JSON-Objekt in genau dieser Form, ohne Text davor oder danach:\n"
    '{"description": "Text oder leer", "keywords": ["Schlagwort", "..."], '
    '"date": "JJJJ-MM-TT, JJJJ-MM, JJJJ oder null", '
    '"place": {"name": "Ort, Land", "lat": Breite, "lon": Länge} oder null, '
    '"note": "kurzer Hinweis für den Menschen oder leer"}\n'
    "\"date\" nur füllen, wenn das Bild laut den Angaben kein Aufnahmedatum hat und du eines schätzen kannst; "
    "in \"note\" steht dann, woran du die Schätzung festmachst.\n"
    "\"place\" nur füllen, wenn du den Ort am Bild selbst oder an den Angaben (etwa dem Ordner) erkennst – ein Bauwerk, "
    "ein Schild, eine bekannte Landschaft –, mit den ungefähren Koordinaten in Dezimalgrad; sonst null. "
    "Stehen in den Angaben schon Koordinaten, fülle \"place\" nur, wenn das Bild deutlich woanders entstanden ist, "
    "und schreibe in \"note\", woran du das siehst. "
    "Erkennst du einen der festen Orte des Archivs wieder, nimm genau dessen Namen und Koordinaten."
)
_JSON = re.compile(r"\{.*\}", re.DOTALL)
_DATE = re.compile(r"^(\d{4})(?:-(\d\d))?(?:-(\d\d))?$")


def prompts_of(config: AIConfig, lang: str = "de") -> tuple[list[dict], str]:
    """The instructions on offer and the preselected one; without own ones the built-in,
    in the language of whoever asks."""
    name, text = PHOTO_TASK[known(lang)]
    if config.prompts:
        # a stored copy of the old built-in wording is nobody's own text: it follows the built-in one
        offered = [{**p, "text": text} if p["text"].strip() in PHOTO_TASK_BEFORE else p for p in config.prompts]
        return offered, config.default_prompt or offered[0]["name"]
    return [{"name": name, "text": text}], name


def in_language(system: str, lang: str = "de") -> str:
    """What the AI is told, with the wish to answer in the language of whoever asks."""
    return system + ANSWER_IN[known(lang)]


def photo_prompt(photo: dict, task: str, known_keywords: list[str], spots: list[dict] | None = None) -> str:
    facts = [f"Dateiname: {photo['name']}", f"Ordner: {photo['folder']}"]
    facts.append(f"Aufnahmedatum: {photo['taken']}" if photo["taken_src"] == "exif"
                 else "Aufnahmedatum: keines im Bild")
    if photo.get("lat") is not None:
        facts.append(f"Ort (Koordinaten): {photo['lat']:.5f}, {photo['lon']:.5f}")
        named = ", ".join(part for part in (photo.get("city"), photo.get("state"), photo.get("country")) if part)
        if named:
            facts.append(f"Nächster Ort laut Koordinaten: {named}")
    people = [name for name in (photo.get("people") or []) if name]
    if people:
        facts.append("Personen im Bild (von Menschen benannt, verlässlich): " + ", ".join(people))
    if photo.get("description"):
        facts.append(f"Bisherige Beschreibung: {photo['description']}")
    if photo.get("keywords"):
        facts.append("Bisherige Schlagworte: " + ", ".join(photo["keywords"]))
    if known_keywords:
        facts.append("Schlagworte, die im Archiv schon vorkommen: " + ", ".join(known_keywords))
    if spots:
        facts.append("Feste Orte des Archivs (Name: Breite, Länge): "
                     + "; ".join(f"{s['name']}: {s['lat']:.5f}, {s['lon']:.5f}" for s in spots))
    return "Angaben zum Foto:\n" + "\n".join(facts) + "\n\nAuftrag:\n" + task.strip()


def parse_suggestion(text: str) -> dict:
    """What the model answered, tidied up. Anything that is not the agreed JSON is an error."""
    found = _JSON.search(text or "")
    try:
        data = json.loads(found.group(0)) if found else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise AIError("the answer was not in the agreed form")
    words = data.get("keywords") if isinstance(data.get("keywords"), list) else []
    keywords: list[str] = []
    for word in words:
        word = " ".join(str(word).split())[:100]
        if word and word not in keywords:
            keywords.append(word)
    date = None
    match = _DATE.match(str(data.get("date") or "").strip())
    if match:
        year, month, day = match.group(1), match.group(2) or "01", match.group(3) or "01"
        try:
            time.strptime(f"{year}-{month}-{day}", "%Y-%m-%d")
            date = {"taken": f"{year}-{month}-{day}T12:00:00",
                    "precision": "day" if match.group(3) else "month" if match.group(2) else "year"}
        except ValueError:
            date = None
    return {"description": " ".join(str(data.get("description") or "").split())[:2000], "keywords": keywords[:30],
            "date": date, "place": _place(data.get("place")), "note": " ".join(str(data.get("note") or "").split())[:500]}


def _place(data) -> dict | None:
    """Where the model thinks the picture was taken: a name and coordinates, or nothing."""
    if not isinstance(data, dict):
        return None
    try:
        lat, lon = float(data.get("lat")), float(data.get("lon"))
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)) or abs(lat) > 90 or abs(lon) > 180 or (lat == 0 and lon == 0):
        return None
    return {"name": " ".join(str(data.get("name") or "").split())[:120], "lat": round(lat, 5), "lon": round(lon, 5)}


MEMORY_SYSTEM = (
    "Du siehst einige Fotos aus einer privaten Sammlung, die zusammengehören: eine Reise oder dieselbe Woche "
    "in einem früheren Jahr. Gib ihnen einen kurzen Titel und einen Satz, so wie man es in ein Fotoalbum schreibt: "
    "schlicht, warm, ohne Übertreibung. Erfinde nichts, was auf den Bildern nicht zu sehen ist oder "
    "in den Angaben steht; schätze kein Alter und bewerte keine Personen. Wähle das Bild, das am besten für alle steht. "
    'Antworte nur mit JSON: {"title": "höchstens 40 Zeichen", "text": "ein Satz, höchstens 160 Zeichen", "cover": Nummer des Bildes}'
)


def memory_prompt(memory: dict, photos: list[dict]) -> str:
    lines = [f"Gefunden wurde: {memory['title']}, {memory['sub']}, {memory['count']} Bilder."]
    for number, photo in enumerate(photos, 1):
        where = ", ".join(part for part in (photo.get("city"), photo.get("country")) if part)
        who = ", ".join(photo.get("people") or [])
        lines.append(f"Bild {number}: {photo['taken'][:10]}" + (f", {where}" if where else "") + (f", darauf: {who}" if who else ""))
    return "\n".join(lines)


def parse_memory(text: str, keys: list[str]) -> dict:
    """What the model said about a memory, tidied up – the cover as the key of the picture it chose."""
    found = _JSON.search(text or "")
    try:
        data = json.loads(found.group(0)) if found else None
    except ValueError:
        data = None
    if not isinstance(data, dict) or not str(data.get("title") or "").strip():
        raise AIError("the answer was not in the agreed form")
    try:
        cover = keys[int(data.get("cover")) - 1] if 1 <= int(data.get("cover")) <= len(keys) else ""
    except (TypeError, ValueError):
        cover = ""
    return {"title": " ".join(str(data["title"]).split())[:60], "text": " ".join(str(data.get("text") or "").split())[:240],
            "cover": cover}
