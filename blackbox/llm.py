import json
import logging

import ollama

from .config import AppConfig
from .sources.base import SESSION_SUMMARY_PROMPT, compact_transcript

log = logging.getLogger(__name__)

BACKGROUND_KEEP_ALIVE = "1m"
SUBJECT_TYPES = ("app", "game", "site", "browser", "project", "workout", "activity", "contact", "health", "sleep", "other")
CATEGORIES = (
    "coding",
    "gaming",
    "browsing",
    "media",
    "communication",
    "productivity",
    "health",
    "sleep",
    "system",
    "other",
)

CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "type": {"type": "string", "enum": list(SUBJECT_TYPES)},
        "category": {"type": "string", "enum": list(CATEGORIES)},
        "confidence": {"type": "number"},
    },
    "required": ["name", "type", "category"],
}

NOTE_CATEGORIES = ("offline", "health", "productivity", "media", "gaming", "communication", "other")

NOTE_SCHEMA = {
    "type": "object",
    "properties": {
        "events": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string"},
                    "title": {"type": "string"},
                    "category": {"type": "string", "enum": list(NOTE_CATEGORIES)},
                    "time": {"type": "string"},
                },
                "required": ["subject", "title", "category", "time"],
            },
        },
    },
    "required": ["events"],
}

TITLE_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
    },
    "required": ["title"],
}


class OllamaGateway:
    def __init__(self, cfg: AppConfig):
        self._cfg = cfg
        self._client = ollama.Client(host=cfg.ollama_host)

    @property
    def client(self) -> ollama.Client:
        return self._client

    def summarize_session(self, transcript: str) -> str:
        response = self._client.chat(
            model=self._cfg.models.summarize,
            messages=[
                {"role": "system", "content": SESSION_SUMMARY_PROMPT},
                {"role": "user", "content": compact_transcript(transcript)},
            ],
            options={"num_ctx": self._cfg.ollama_num_ctx},
            keep_alive=BACKGROUND_KEEP_ALIVE,
        )
        return response["message"]["content"].strip()

    def classify_identifier(
        self,
        identifier: str,
        sources: list[str],
        sample_titles: list[str],
        existing_subjects: list[dict],
    ) -> dict | None:
        existing_by_category: dict[str, list[str]] = {}
        for e in [e for e in existing_subjects if e["type"] != "contact"][:150]:
            existing_by_category.setdefault(e["category"], []).append(e["name"])
        prompt = (
            "Name the product, game, website, or app this activity identifier belongs to, as one clean subject.\n"
            "A subject is the thing itself, never a page, tab, profile, document, or section inside it: every "
            "launcher, client, and helper process of a game is that game, every page of a website is that website.\n"
            f"Identifier: {identifier}\n"
            f"Observed in sources: {', '.join(sources)}\n"
            f"Sample titles/metadata: {json.dumps(sample_titles[:8], ensure_ascii=False)}\n"
            f"Existing subjects by category: {json.dumps(existing_by_category, ensure_ascii=False)}\n"
            "If this identifier belongs to one of the existing subjects, return that name exactly. "
            "Categorize new subjects the same way similar existing subjects are categorized.\n"
            "Return JSON with:\n"
            "- name: the clean display name, with no file extension, build suffix, or type in parentheses "
            "(e.g. 'VS Code' for Code.exe, 'Elden Ring' for eldenring.exe and its launcher, 'YouTube' for youtube.com). "
            "Browser tab identifiers come from the page title, so use the sample titles to work out which site they are.\n"
            "- type: one of " + ", ".join(SUBJECT_TYPES) + ". A website or web app is 'site'. "
            "'contact' is only a person or group you message; a web page about a person belongs to its site.\n"
            "- category, by what the subject is used for:\n"
            "  coding: programming and developer tools (editors, terminals, shells, Git hosting, Docker, local dev servers)\n"
            "  gaming: games, their launchers, mods, wikis, guides, stats sites, stores, and esports\n"
            "  media: watching, listening, or reading for entertainment (video, streams, music, Reddit and other feeds, porn)\n"
            "  communication: messaging, email, calls, and social networks for keeping in touch\n"
            "  productivity: work, school, job hunting, finance and banking, government and personal admin, "
            "documents, spreadsheets, AI assistants\n"
            "  health: medical care, health records, fitness tracking, and workouts\n"
            "  system: the operating system, drivers, hardware and PC utilities, installers, file dialogs\n"
            "  browsing: every other website (search, reference, news, maps, shopping, travel and event booking, "
            "classifieds, listings, local businesses)\n"
            "  other: only when nothing above fits\n"
            "- confidence: 0.0 to 1.0"
        )
        try:
            response = self._client.chat(
                model=self._cfg.models.classify,
                messages=[{"role": "user", "content": prompt}],
                format=CLASSIFY_SCHEMA,
                options={"num_ctx": self._cfg.ollama_num_ctx, "temperature": 0.1},
                keep_alive=BACKGROUND_KEEP_ALIVE,
            )
            data = json.loads(response["message"]["content"])
            name = str(data.get("name") or "").strip()
            etype = str(data.get("type") or "other").strip()
            cat = str(data.get("category") or "other").strip()
            if not name:
                return None
            if etype not in SUBJECT_TYPES:
                etype = "other"
            if cat not in CATEGORIES:
                cat = "other"
            return {
                "name": name,
                "type": etype,
                "category": cat,
                "confidence": float(data.get("confidence", 0.8)),
            }
        except Exception as exc:
            log.warning("LLM classify failed for %s: %s", identifier, exc)
            return None

    def title_activity(self, context: dict) -> str | None:
        prompt = (
            "Write a short 3-8 word title for this activity, a continuous stretch of time.\n"
            "Be specific using the window titles, commit messages, or session summaries provided. "
            "No quotes, no timestamps, no filler.\n"
            f"Activity context: {json.dumps(context, ensure_ascii=False)}"
        )
        try:
            response = self._client.chat(
                model=self._cfg.models.title,
                messages=[{"role": "user", "content": prompt}],
                format=TITLE_SCHEMA,
                options={"num_ctx": self._cfg.ollama_num_ctx, "temperature": 0.2},
                keep_alive=BACKGROUND_KEEP_ALIVE,
            )
            content = response["message"]["content"].strip()
            try:
                title = str(json.loads(content).get("title") or "")
            except (json.JSONDecodeError, AttributeError):
                title = content
            title = title.strip().strip('"').strip("'")
            return title[:120] if title else None
        except Exception as exc:
            log.warning("LLM title_activity failed: %s", exc)
            return None

    def extract_note(self, text: str, start_clock: str, end_clock: str, existing: list[dict]) -> list[dict]:
        prompt = (
            "Someone was away from their computer and described, in their own words, what they did.\n"
            f"Away from {start_clock} to {end_clock}.\n"
            f"Their words: {text}\n"
            "Split it into the separate things they did, in the order they happened. "
            "Getting somewhere (driving, transit, walking) is its own entry. Keep the rest of what happened together as one; never invent things they did not say.\n"
            "For each, return:\n"
            "- subject: the generic kind of activity in 1-2 words, reusable on any day, like Driving, Cooking, "
            "Eating out, Socializing, Shopping, Errands, Chores, Exercise, Resting, Helping family, Work, Class. "
            "Never a specific event, person, or place. If one of their existing activities fits, return its name exactly.\n"
            f"  Existing activities: {json.dumps(existing, ensure_ascii=False)}\n"
            "- title: 2-6 words saying specifically what happened, with their own names for people, places, and events. "
            "Capitalize the first word and proper names. Never put times or durations in the title.\n"
            "- category, for a new subject:\n"
            "  offline: time out or at home away from screens: social events, meals, errands, shopping, travel, driving, chores, resting\n"
            "  health: exercise, sports, doctor and dentist visits, therapy\n"
            "  productivity: work, school, classes, studying, job interviews\n"
            "  media: watching TV or movies, reading, concerts\n"
            "  gaming: console or tabletop games\n"
            "  communication: phone or video calls\n"
            "  other: only when nothing above fits\n"
            "- time: the clock time they said this specific thing started, copied from their words, or empty if they did not say one"
        )
        known = {e["name"].casefold(): e for e in existing}
        try:
            response = self._client.chat(
                model=self._cfg.models.title,
                messages=[{"role": "user", "content": prompt}],
                format=NOTE_SCHEMA,
                options={"num_ctx": self._cfg.ollama_num_ctx, "temperature": 0.2},
            )
            items = json.loads(response["message"]["content"]).get("events") or []
        except Exception as exc:
            log.warning("LLM extract_note failed: %s", exc)
            items = []
        segments = []
        for item in items:
            if not isinstance(item, dict):
                continue
            subject = " ".join(str(item.get("subject") or "").split()).strip("\"'")[:40]
            title = " ".join(str(item.get("title") or "").split()).strip("\"'")[:80]
            if not subject:
                continue
            match = known.get(subject.casefold())
            category = match["category"] if match else str(item.get("category") or "")
            segments.append({
                "subject": match["name"] if match else subject[:1].upper() + subject[1:],
                "title": title or subject,
                "category": category if category in NOTE_CATEGORIES else "offline",
                "time": str(item.get("time") or ""),
            })
        return segments or [{"subject": "Away", "title": " ".join(text.split())[:60], "category": "offline", "time": ""}]

    def suggest_questions(self, context: dict, slots: dict[str, str]) -> dict[str, str] | None:
        schema = {
            "type": "object",
            "properties": {slot: {"type": "string"} for slot in slots},
            "required": list(slots),
        }
        prompt = (
            "Write example questions a person could ask about their own tracked activity, one per slot below.\n"
            "Each question must be short, start like a natural question, mention real names from the recent data where it fits, "
            "contain no numbers or dates, and be answerable from PC activity, sleep and health, or git commits.\n"
            "Slots, each with an example of its kind:\n"
            + "\n".join(f"- {slot}: {example}" for slot, example in slots.items())
            + f"\nRecent data: {json.dumps(context, ensure_ascii=False)}"
        )
        try:
            response = self._client.chat(
                model=self._cfg.models.ask,
                messages=[{"role": "user", "content": prompt}],
                format=schema,
                options={"num_ctx": self._cfg.ollama_num_ctx, "temperature": 0.7},
            )
            data = json.loads(response["message"]["content"])
            return {slot: str(data.get(slot) or "").strip() for slot in slots}
        except Exception as exc:
            log.warning("LLM suggest_questions failed: %s", exc)
            return None
