"""Load policy/tiers.yml and compute the path tier of a set of changed files."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import Any

import yaml


class Tier(IntEnum):
    """Risk tiers in increasing order, so `max()` picks the stricter one."""

    LOW = 0
    MEDIUM = 1
    HIGH = 2
    CRITICAL = 3

    @classmethod
    def parse(cls, name: str) -> Tier:
        return cls[name.strip().upper()]

    def __str__(self) -> str:
        return self.name.lower()


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Translate a repo-root glob (`*`, `**`, `?`) into an anchored regex."""
    out: list[str] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


@dataclass(frozen=True)
class ChangedFile:
    path: str
    status: str = "modified"  # GitHub's values: added, removed, modified, renamed, ...
    previous_path: str | None = None


def _patterns(raw: Any) -> tuple[re.Pattern[str], ...]:
    if not isinstance(raw, list) or not all(isinstance(p, str) for p in raw):
        raise ValueError(f"expected a list of glob strings, got {raw!r}")
    return tuple(glob_to_regex(p) for p in raw)


@dataclass(frozen=True)
class Policy:
    default: Tier
    rules: tuple[tuple[Tier, tuple[re.Pattern[str], ...]], ...]
    deleted_tests_tier: Tier
    deleted_tests: tuple[re.Pattern[str], ...]
    required_statuses: dict[Tier, tuple[str, ...]]
    trusted_status_creators: frozenset[str]

    @classmethod
    def load(cls, path: Path) -> Policy:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        rules = tuple((Tier.parse(t), _patterns(p)) for t, p in data["rules"].items())
        required = {
            Tier.parse(t): tuple(str(s) for s in names)
            for t, names in data["required_statuses"].items()
        }
        if set(required) != set(Tier):
            raise ValueError("required_statuses must list every tier")
        deleted = data["deleted_tests"]
        return cls(
            default=Tier.parse(data["default"]),
            rules=rules,
            deleted_tests_tier=Tier.parse(deleted["tier"]),
            deleted_tests=_patterns(deleted["paths"]),
            required_statuses=required,
            trusted_status_creators=frozenset(data.get("trusted_status_creators") or ()),
        )

    def path_tier(self, path: str) -> Tier:
        matched = [tier for tier, pats in self.rules if any(p.match(path) for p in pats)]
        return max(matched) if matched else self.default

    def file_tier(self, f: ChangedFile) -> Tier:
        tier = self.path_tier(f.path)
        if f.previous_path:
            tier = max(tier, self.path_tier(f.previous_path))
        if f.status == "removed" and any(p.match(f.path) for p in self.deleted_tests):
            tier = max(tier, self.deleted_tests_tier)
        return tier

    def diff_tier(self, files: list[ChangedFile]) -> tuple[Tier, str | None]:
        """Highest tier among the files, and the first file that sets it."""
        best, why = Tier.LOW, None
        for f in files:
            tier = self.file_tier(f)
            if why is None or tier > best:
                best, why = tier, f.path
        return best, why
