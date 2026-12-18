import json
import logging

import ollama

from .config import AppConfig
from .sources.base import SESSION_SUMMARY_PROMPT, compact_transcript

log = logging.getLogger(__name__)

ENTITY_TYPES = ("app", "game", "browser", "project", "workout", "contact", "health", "sleep", "other")
ENTITY_CATEGORIES = (
    "coding",
    "gaming",
    "browsing",
    "media",
    "communication",
    "productivity",
    "health",
    "sleep",
    "other",
)

CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "type": {"type": "string", "enum": list(ENTITY_TYPES)},
        "category": {"type": "string", "enum": list(ENTITY_CATEGORIES)},
        "confidence": {"type": "number"},
    },
    "required": ["name", "type", "category"],
}

LABEL_SCHEMA = {
    "type": "object",
    "properties": {
        "label": {"type": "string"},
    },
    "required": ["label"],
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
        existing_entities: list[dict],
    ) -> dict | None:
        existing_names = [f"{e['name']} ({e['type']}/{e['category']})" for e in existing_entities[:80]]
        prompt = (
            "Classify this personal activity identifier into a clean human-readable entity.\n"
            f"Identifier: {identifier}\n"
            f"Observed in sources: {', '.join(sources)}\n"
            f"Sample titles/metadata: {json.dumps(sample_titles[:8], ensure_ascii=False)}\n"
            f"Existing entities (reuse an exact name if this is an alias for one): {json.dumps(existing_names, ensure_ascii=False)}\n"
            "Return JSON with:\n"
            "- name: clean display name (e.g. 'VS Code' for Code.exe, 'Elden Ring' for eldenring.exe, 'Google Chrome' for chrome.exe)\n"
            "- type: one of app, game, browser, project, workout, contact, health, sleep, other\n"
            "- category: one of coding, gaming, browsing, media, communication, productivity, health, sleep, other\n"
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
            if etype not in ENTITY_TYPES:
                etype = "other"
            if cat not in ENTITY_CATEGORIES:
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

    def label_segment(self, context: dict) -> str | None:
        prompt = (
            "Write a short 3-8 word descriptive label for this continuous activity segment.\n"
            "Be specific using the window titles, commit messages, or session summaries provided. "
            "No quotes, no timestamps, no filler.\n"
            f"Segment context: {json.dumps(context, ensure_ascii=False)}"
        )
        try:
            response = self._client.chat(
                model=self._cfg.models.label,
                messages=[{"role": "user", "content": prompt}],
                format=LABEL_SCHEMA,
                options={"num_ctx": min(self._cfg.ollama_num_ctx, 8192), "temperature": 0.2},
            )
            data = json.loads(response["message"]["content"])
            label = str(data.get("label") or "").strip().strip('"').strip("'")
            return label[:120] if label else None
        except Exception as exc:
            log.warning("LLM label_segment failed: %s", exc)
            return None

    def generate_diary(self, day_str: str, timeline_text: str, kinds: set[str]) -> str:
        health_rules = []
        if "vitals" in kinds:
            health_rules.append(
                "- For daily vitals (resting HR, HRV): mention briefly if notable."
            )
        if "workout" in kinds:
            health_rules.append(
                "- For workouts: always mention type, duration, and calories/distance if available."
            )
        health_rules.append(
            "- Open with sleep duration and quality if sleep was recorded."
            if "sleep" in kinds
            else "- Open with the first meaningful activity of the day."
        )
        system = (
            "You are writing a personal daily diary entry from automatically logged activity data.\n"
            "Write in first person, past tense, natural and honest voice — like a real diary, not a report. "
            "Length should match the day: quiet days get 2 paragraphs, busy days get 4-5. "
            "Plain text only. No markdown, no bullet points, no headers, no filler.\n"
            "Name specific games, videos, projects, and people from the timeline.\n"
            + "\n".join(health_rules)
        )
        response = self._client.chat(
            model=self._cfg.models.diary,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": f"Date: {day_str}\n\nTIMELINE:\n{timeline_text}\nTIMELINE END"},
            ],
            options={"num_ctx": self._cfg.ollama_num_ctx},
        )
        body = response["message"]["content"].strip()
        return f"# {day_str}\n\n{body}\n"
