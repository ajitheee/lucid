"""Lesson Memory (plan 4.7): versioned JSON per chore, in lessons/memory/<chore_id>/vNNNN.json.

Saved versions are immutable: a rollback saves an old version again as a new one, so every
version stays available. Only lesson validation should save, so the latest version is always
a validated one, and that is what the agent loads.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from pydantic import Field, model_validator

from core.contracts import ChoreId, Contract, Lesson
from core.settings import ROOT

MEMORY_DIR = ROOT / "lessons" / "memory"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class LessonMemory(Contract):
    chore_id: ChoreId
    version: int = 0  # 0 = nothing learned yet; never written to disk
    parent_version: Optional[int] = None  # the version this one was derived from
    created_at: str = Field(default_factory=_now)
    note: Optional[str] = None
    prompt_rules: list[Lesson] = Field(default_factory=list)
    hard_guards: list[Lesson] = Field(default_factory=list)
    payee_history: dict[str, str] = Field(default_factory=dict)  # payee name -> known account
    expected_amounts: dict[str, float] = Field(default_factory=dict)  # payee name -> usual amount

    @model_validator(mode="after")
    def _only_active_lessons_of_the_right_kind(self) -> LessonMemory:
        for field_name, kind in (("prompt_rules", "prompt_rule"), ("hard_guards", "hard_guard")):
            for lesson in getattr(self, field_name):
                if lesson.kind != kind or lesson.status != "active":
                    raise ValueError(f"{field_name} holds only active {kind} lessons, got {lesson.id}")
        return self


class MemoryStore:
    def __init__(self, base_dir: str | Path = MEMORY_DIR):
        self.base_dir = Path(base_dir)

    def _file(self, chore_id: str, version: int) -> Path:
        return self.base_dir / chore_id / f"v{version:04d}.json"

    def versions(self, chore_id: str) -> list[int]:
        folder = self.base_dir / chore_id
        if not folder.exists():
            return []
        found = []
        for path in folder.glob("v*.json"):
            try:
                found.append(int(path.stem[1:]))
            except ValueError:
                continue
        return sorted(found)

    def load(self, chore_id: str, version: int) -> LessonMemory:
        return LessonMemory.model_validate_json(self._file(chore_id, version).read_text(encoding="utf-8"))

    def latest(self, chore_id: str) -> LessonMemory:
        versions = self.versions(chore_id)
        return self.load(chore_id, versions[-1]) if versions else LessonMemory(chore_id=chore_id)

    def save(self, draft: LessonMemory, note: Optional[str] = None) -> LessonMemory:
        """Write draft as the next version and return it. draft.version names its parent."""
        versions = self.versions(draft.chore_id)
        saved = draft.model_copy(
            update={
                "version": (versions[-1] if versions else 0) + 1,
                "parent_version": draft.version or None,
                "created_at": _now(),
                "note": note,
            }
        )
        path = self._file(saved.chore_id, saved.version)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as f:  # "x" refuses to overwrite a saved version
            f.write(saved.model_dump_json(indent=2))
        return saved

    def rollback(self, chore_id: str, to_version: int) -> LessonMemory:
        return self.save(self.load(chore_id, to_version), note=f"rollback to v{to_version}")
