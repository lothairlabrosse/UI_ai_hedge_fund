"""Logging : texte lisible en dev, une ligne JSON par événement en production.

Rien de sensible n'est journalisé : `httpx` est au niveau WARNING (l'URL d'un appel peut
contenir un nom de fonds, jamais le token — il vit dans l'en-tête, non loggé).
"""

from __future__ import annotations

import json
import logging

# Champs optionnels ajoutés par le code applicatif (`logger.info("…", extra={...})`).
EXTRA_FIELDS = ("request_id", "user", "job_id", "portfolio", "status", "duration_ms")


class JsonFormatter(logging.Formatter):
    """Une ligne JSON par enregistrement, directement exploitable par le collecteur."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for field in EXTRA_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def build_logging(*, json_output: bool, level: str = "INFO") -> dict:
    """Configuration `LOGGING` complète, identique en dev et en prod hors formatage."""
    formatter = "json" if json_output else "text"
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "text": {"format": "%(asctime)s %(levelname)-7s %(name)s %(message)s"},
            "json": {"()": "config.logging.JsonFormatter"},
        },
        "handlers": {"console": {"class": "logging.StreamHandler", "formatter": formatter}},
        "root": {"handlers": ["console"], "level": level},
        "loggers": {
            "django": {"handlers": ["console"], "level": level, "propagate": False},
            "django.request": {"handlers": ["console"], "level": "WARNING", "propagate": False},
            "django.server": {"handlers": ["console"], "level": "WARNING", "propagate": False},
            "httpx": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        },
    }
