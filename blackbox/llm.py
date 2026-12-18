import json
import logging

import ollama

from .config import AppConfig
from .sources.base import SESSION_SUMMARY_PROMPT, compact_transcript

log = logging.getLogger(__name__)

SUBJECT_TYPES = ("app", "game", "site", "browser", "project", "workout", "contact", "health", "sleep", "other")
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
        )
        return response["message"]["content"].strip()

    def classify_identifier(
        self,
        identifier: str,
        sources: list[str],
        sample_titles: list[str],
        existing_subjects: list[dict],
    ) -> dict | None:
        existing_names = sorted({e["name"] for e in existing_subjects})[:150]
        prompt = (
            "Name the product, game, website, or app this activity identifier belongs to, as one clean subject.\n"
            "A subject is the thing itself, never a page, tab, profile, document, or section inside it: every "
            "launcher, client, and helper process of a game is that game, every page of a website is that website.\n"
            f"Identifier: {identifier}\n"
            f"Observed in sources: {', '.join(sources)}\n"
            f"Sample titles/metadata: {json.dumps(sample_titles[:8], ensure_ascii=False)}\n"
            f"Existing subjects: {json.dumps(existing_names, ensure_ascii=False)}\n"
            "If this identifier belongs to one of the existing subjects, return that name exactly.\n"
            "Return JSON with:\n"
            "- name: the clean display name, with no file extension, build suffix, or type in parentheses "
            "(e.g. 'VS Code' for Code.exe, 'Elden Ring' for eldenring.exe and its launcher, 'YouTube' for youtube.com). "
            "Browser tab identifiers come from the page title, so use the sample titles to work out which site they are.\n"
            "- type: one of " + ", ".join(SUBJECT_TYPES) + ". A website or web app is 'site'.\n"
            "- category: one of " + ", ".join(CATEGORIES) + ". Categorize a site by what it is used for "
            "(video sites are media, email and chat are communication, game guides are gaming), not as browsing.\n"
            "- confidence: 0.0 to 1.0"
        )
        try:
            response = self._client.chat(
                model=self._cfg.models.classify,
                messages=[{"role": "user", "content": prompt}],
                format=CLASSIFY_SCHEMA,
                options={"num_ctx": min(self._cfg.ollama_num_ctx, 8192), "temperature": 0.1},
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
                options={"num_ctx": min(self._cfg.ollama_num_ctx, 8192), "temperature": 0.2},
            )
            data = json.loads(response["message"]["content"])
            title = str(data.get("title") or "").strip().strip('"').strip("'")
            return title[:120] if title else None
        except Exception as exc:
            log.warning("LLM title_activity failed: %s", exc)
            return None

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
                options={"num_ctx": min(self._cfg.ollama_num_ctx, 8192), "temperature": 0.7},
            )
            data = json.loads(response["message"]["content"])
            return {slot: str(data.get(slot) or "").strip() for slot in slots}
        except Exception as exc:
            log.warning("LLM suggest_questions failed: %s", exc)
            return None
