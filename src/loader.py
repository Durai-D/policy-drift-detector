"""Load synthetic policy Markdown documents and parse frontmatter + clauses."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
import re

REQUIRED_METADATA_FIELDS = (
    "doc_id",
    "source_tier",
    "effective_from",
    "supersedes",
    "status",
)

_FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|\Z)", re.DOTALL)
_THRESHOLD_RE = re.compile(
    r"(?:manual review[^.\n]*?above|above)\s*£([\d,]+)", re.IGNORECASE
)
_NO_MANUAL_REVIEW_RE = re.compile(r"\bno manual review\b", re.IGNORECASE)
_RETRY_HOURS_RE = re.compile(
    r"(?:auto-?retry|standard retry|automated retry|retry)\s+after\s+(\d+)\s+hours?",
    re.IGNORECASE,
)
_CUTOFF_RE = re.compile(
    r"(?:cut-?off)[^.\n]*?(\b\d{1,2}:\d{2}\s*(?:GMT|UTC|BST|EST|PST)\b)",
    re.IGNORECASE,
)
_ESCALATION_OWNER_RE = re.compile(
    r"escalation\s+owner\s*:\s*([^\.\r\n]+)", re.IGNORECASE
)


@dataclass
class PolicyDocument:
    """Structured representation of a Markdown policy document."""

    path: str
    doc_id: str
    source_tier: str | None
    effective_from: str | None
    supersedes: str | None
    status: str | None
    body: str
    missing_metadata: list[str] = field(default_factory=list)
    superseded_by: list[str] = field(default_factory=list)
    manual_review_threshold: int | None = None
    no_manual_review: bool = False
    retry_hours: int | None = None
    cutoff_times: list[str] = field(default_factory=list)
    escalation_owner: str | None = None

    @property
    def is_active(self) -> bool:
        return (self.status or "").lower() == "active" and not self.superseded_by

    @property
    def is_superseded(self) -> bool:
        return (self.status or "").lower() == "superseded" or bool(self.superseded_by)


def _parse_frontmatter(raw_text: str) -> tuple[dict[str, str], str]:
    """Extract simple key: value YAML frontmatter without external dependencies."""
    text = raw_text.lstrip("\ufeff")
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text.strip()

    meta: dict[str, str] = {}
    for line in match.group(1).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        meta[key.strip()] = value.strip().strip('"').strip("'")

    body = text[match.end() :].strip()
    return meta, body


_ISO_DATE_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")


def _validate_iso_date(value: str | None) -> str | None:
    if not value or not _ISO_DATE_RE.match(value):
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        return None
    return value


def _extract_threshold(body: str) -> int | None:
    for sentence in re.split(r"(?<=[.!?])\s+|\r?\n+", body):
        if "manual review" not in sentence.lower():
            continue
        match = _THRESHOLD_RE.search(sentence)
        if match:
            return int(match.group(1).replace(",", ""))
    return None


def parse_document(path: Path) -> PolicyDocument:
    """Parse a single Markdown policy file into a PolicyDocument."""
    raw_text = path.read_text(encoding="utf-8")
    meta, body = _parse_frontmatter(raw_text)

    missing: list[str] = []
    for field_name in REQUIRED_METADATA_FIELDS:
        if not meta.get(field_name):
            missing.append(field_name)

    raw_effective = meta.get("effective_from")
    effective_from = _validate_iso_date(raw_effective)
    if raw_effective and effective_from is None and "effective_from" not in missing:
        missing.append("effective_from")

    raw_supersedes = meta.get("supersedes")
    supersedes: str | None = None
    if raw_supersedes and raw_supersedes.lower() != "none":
        supersedes = raw_supersedes

    doc_id = meta.get("doc_id") or path.stem
    retry_match = _RETRY_HOURS_RE.search(body)
    owner_match = _ESCALATION_OWNER_RE.search(body)

    return PolicyDocument(
        path=str(path),
        doc_id=doc_id,
        source_tier=meta.get("source_tier") or None,
        effective_from=effective_from,
        supersedes=supersedes,
        status=meta.get("status") or None,
        body=body,
        missing_metadata=missing,
        manual_review_threshold=_extract_threshold(body),
        no_manual_review=bool(_NO_MANUAL_REVIEW_RE.search(body)),
        retry_hours=int(retry_match.group(1)) if retry_match else None,
        cutoff_times=_CUTOFF_RE.findall(body),
        escalation_owner=owner_match.group(1).strip() if owner_match else None,
    )


def load_documents(data_dir: str | Path) -> list[PolicyDocument]:
    """Load all Markdown policy files from data_dir and link supersession chains."""
    directory = Path(data_dir)
    if not directory.is_dir():
        raise FileNotFoundError(f"Policy data directory not found: {directory}")

    docs = [parse_document(path) for path in sorted(directory.glob("*.md"))]
    by_id = {doc.doc_id: doc for doc in docs}
    for doc in docs:
        if (
            doc.supersedes
            and doc.supersedes in by_id
            and (doc.status or "").lower() not in {"draft", "unknown"}
        ):
            target = by_id[doc.supersedes]
            if doc.doc_id not in target.superseded_by:
                target.superseded_by.append(doc.doc_id)

    return docs
