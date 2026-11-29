"""The platform profile: what the columns are called, before anything else.

A profile is data, not code.  ``platforms/jd.yaml`` names every field we need,
the aliases a real export might use for it, its dtype and whether it is
mandatory.  A user override file (``profiles/<name>.yaml``) is deep-merged on
top, so a shop that renamed one column never has to fork the whole profile.

Matching is by *normalised* name: whitespace removed, full-width converted,
case folded.  Two rounds, in order -- exact alias, then the same normalisation
that strips a trailing unit such as ``（元）``.  We deliberately do not guess:
a column that matches no alias stays unmapped and is reported, because a wrong
mapping is worse than a missing one.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ..ingest.reader import RawTable

DEFAULT_PROFILE = Path(__file__).resolve().parent.parent / "platforms" / "jd.yaml"

_UNIT_SUFFIX = re.compile(r"\((元|个|件|天|次|%)\)$")


def normalize_header(value: Any) -> str:
    """Fold a header cell to its comparison form."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = "".join(text.split())
    return text.casefold()


def normalize_alias_loose(value: Any) -> str:
    """The second round: also drop a trailing unit in parentheses."""
    text = normalize_header(value)
    return _UNIT_SUFFIX.sub("", text)


@dataclass(frozen=True)
class FieldSpec:
    name: str
    aliases: tuple[str, ...]
    dtype: str
    required: bool

    @classmethod
    def from_mapping(cls, name: str, spec: Mapping[str, Any]) -> FieldSpec:
        aliases = spec.get("aliases") or []
        return cls(
            name=name,
            aliases=tuple(str(alias) for alias in aliases),
            dtype=str(spec.get("dtype") or "text"),
            required=bool(spec.get("required", False)),
        )


@dataclass(frozen=True)
class Resolution:
    """Which column index feeds which field."""

    fields: Mapping[str, FieldSpec]
    mapping: Mapping[str, int]
    via_alias: Mapping[str, str]
    unmapped_columns: tuple[str, ...]
    missing_required: tuple[str, ...]
    duplicates: Mapping[str, tuple[str, ...]]

    def index(self, field: str) -> int:
        return self.mapping[field]

    def has(self, field: str) -> bool:
        return field in self.mapping

    def names(self) -> dict[str, str]:
        """field -> the alias (i.e. the export's own column name) that matched."""
        return dict(self.via_alias)

    def with_overrides(self, columns: Sequence[str], overrides: Mapping[str, str]) -> Resolution:
        """A copy where ``overrides`` (field -> column name) wins over the aliases.

        The person at the UI can see a column the alias table does not know, so a
        field can be pointed at any column of *this file*.  Unknown names and
        fields that do not exist on this slot are ignored rather than raised: the
        mapping screen shows the result either way, and refusing here would make
        a stale profile patch un-editable.
        """
        index_of = {str(name).strip(): position for position, name in enumerate(columns)}
        mapping = dict(self.mapping)
        via_alias = dict(self.via_alias)
        for field, column in overrides.items():
            if field not in self.fields:
                continue
            position = index_of.get(str(column).strip())
            if position is None:
                continue
            mapping[field] = position
            via_alias[field] = str(column)
        missing = tuple(name for name in self.missing_required if name not in mapping)
        return Resolution(
            fields=self.fields,
            mapping=mapping,
            via_alias=via_alias,
            unmapped_columns=self.unmapped_columns,
            missing_required=missing,
            duplicates=self.duplicates,
        )


def _deep_merge(base: dict[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in patch.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = _deep_merge(dict(out[key]), value)
        else:
            out[key] = value
    return out


@dataclass(frozen=True)
class Profile:
    data: Mapping[str, Any]
    path: str

    # -- identity ---------------------------------------------------------
    @property
    def profile_id(self) -> str:
        return str(self.data["profile_id"])

    @property
    def schema_version(self) -> str:
        return str(self.data.get("schema_version", ""))

    @property
    def platform(self) -> str:
        return str(self.data.get("platform", ""))

    # -- sections ---------------------------------------------------------
    def section(self, *keys: str, default: Any = None) -> Any:
        node: Any = self.data
        for key in keys:
            if not isinstance(node, Mapping) or key not in node:
                return default
            node = node[key]
        return node

    @property
    def ingest(self) -> Mapping[str, Any]:
        return self.section("ingest", default={})

    @property
    def cleaning(self) -> Mapping[str, Any]:
        return self.section("cleaning", default={})

    def slot_config(self, slot: str) -> Mapping[str, Any]:
        return self.section("slots", slot, default={})

    def fields(self, slot: str) -> dict[str, FieldSpec]:
        raw = self.section("fields", slot, default={}) or {}
        return {name: FieldSpec.from_mapping(name, spec) for name, spec in raw.items()}

    def aliases(self, slot: str) -> list[str]:
        return [alias for spec in self.fields(slot).values() for alias in spec.aliases]

    # -- resolution -------------------------------------------------------
    def resolve(self, slot: str, columns: Iterable[str]) -> Resolution:
        fields = self.fields(slot)
        normalized = [normalize_header(c) for c in columns]
        loose = [normalize_alias_loose(c) for c in columns]

        mapping: dict[str, int] = {}
        via: dict[str, str] = {}
        dupes: dict[str, tuple[str, ...]] = {}

        for name, spec in fields.items():
            hits: list[int] = []
            matched_alias = ""
            for alias in spec.aliases:
                target = normalize_header(alias)
                found = [i for i, col in enumerate(normalized) if col == target]
                if not found:
                    target = normalize_alias_loose(alias)
                    found = [i for i, col in enumerate(loose) if col == target and col]
                if found:
                    hits = found
                    matched_alias = alias
                    break
            if hits:
                mapping[name] = hits[0]
                via[name] = matched_alias
                if len(hits) > 1:
                    dupes[name] = tuple(str(columns[i]) for i in hits)

        mapped_columns = set(mapping.values())
        unmapped = tuple(str(c) for i, c in enumerate(columns) if i not in mapped_columns)
        missing = tuple(
            name for name, spec in fields.items() if spec.required and name not in mapping
        )
        return Resolution(
            fields=fields,
            mapping=mapping,
            via_alias=via,
            unmapped_columns=unmapped,
            missing_required=missing,
            duplicates=dupes,
        )

    def resolve_table(self, slot: str, table: RawTable) -> Resolution:
        return self.resolve(slot, table.columns)

    # -- loading ----------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path | None = None, overrides: str | Path | None = None) -> Profile:
        path = Path(path) if path else DEFAULT_PROFILE
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "profile_id" not in data:
            raise ValueError(f"{path} is not a jdreport profile (no profile_id)")
        if overrides:
            patch = yaml.safe_load(Path(overrides).read_text(encoding="utf-8")) or {}
            data = _deep_merge(data, patch)
        return cls(data=data, path=str(path))

    def with_patch(self, patch: Mapping[str, Any]) -> Profile:
        return Profile(data=_deep_merge(dict(self.data), patch), path=self.path)


__all__ = [
    "DEFAULT_PROFILE",
    "FieldSpec",
    "Profile",
    "Resolution",
    "normalize_alias_loose",
    "normalize_header",
]
