"""Column sorting of the HTML tables, read from the ``sort`` query parameter.

``sort`` holds a column key, prefixed with ``-`` for the descending order (``name``, ``-updated``).
Each table declares its keys; the headers are rendered by the ``sortable_th`` template tag.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Sort:
    key: str
    descending: bool = False

    @classmethod
    def from_query(cls, value: str | None, keys: Iterable[str], default: Sort) -> Sort:
        """An unknown column falls back to ``default`` rather than being rejected: the page always renders."""
        value = (value or '').strip()
        sort = cls(key=value.removeprefix('-'), descending=value.startswith('-'))
        return sort if sort.key in keys else default

    def __str__(self) -> str:
        return f'-{self.key}' if self.descending else self.key

    def toggled_for(self, key: str) -> Sort:
        """The sort a click on the ``key`` header asks for: ascending first, then the other direction of the current column."""
        if key == self.key:
            return Sort(key=key, descending=not self.descending)
        return Sort(key=key)

    def sorted(self, items: Iterable, keys: Mapping[str, Callable[[Any], Any]]) -> list:
        """``items`` sorted in Python by the key function of the column. The sort is stable: ties keep the order of ``items``."""
        return sorted(items, key=keys[self.key], reverse=self.descending)
