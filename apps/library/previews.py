"""Local, compressed cover stills matched to approved recording sources."""
import json
from pathlib import Path

from django.db.models import Prefetch

from .services import current


AVAILABLE = frozenset(json.loads(Path(__file__).with_name("preview_index.json").read_text(encoding="utf-8")))


def sources_with_previews():
    return Prefetch("sources", queryset=current().only("id", "material_id", "provider", "external_id", "priority", "external_only"),
                    to_attr="preview_sources")


def cover_path(sources):
    for source in sources:
        key = f"{source.provider}-{source.external_id}"
        if key in AVAILABLE:
            return f"kclc/previews/{key}.webp"
    return ""
