import re
from typing import Iterable, Optional
from uuid import UUID

ALIAS_PREFIX = "R"
_ALIAS_RE = re.compile(rf"(?<![A-Za-z0-9]){ALIAS_PREFIX}\d+(?![0-9])")
# A trailing fragment that may still grow into an alias in the next chunk.
_PARTIAL_ALIAS_RE = re.compile(rf"(?<![A-Za-z0-9]){ALIAS_PREFIX}\d*$")
# Hebrew one-letter prefixes that attach directly to a name ("לדנה", "ושירה").
_HEBREW_PREFIXES = "והלבשמכ"


class Pseudonymizer:
    """Maps staff members to stable aliases (R1, R2, ...) so real names and
    ids never leave the backend. Aliases are assigned in id order, so the
    same unit always produces the same mapping."""

    def __init__(self, staff: Iterable[tuple[UUID, str]]):
        ordered = sorted(staff, key=lambda member: str(member[0]))
        self._alias_by_id: dict[UUID, str] = {}
        self._id_by_alias: dict[str, UUID] = {}
        self._name_by_alias: dict[str, str] = {}
        for index, (staff_id, name) in enumerate(ordered, start=1):
            alias = f"{ALIAS_PREFIX}{index}"
            self._alias_by_id[staff_id] = alias
            self._id_by_alias[alias] = staff_id
            self._name_by_alias[alias] = name
        self._name_patterns = self._build_name_patterns()

    def _build_name_patterns(self) -> list[tuple[re.Pattern[str], str]]:
        full_names: dict[str, str] = {}
        first_names: dict[str, set[str]] = {}
        for alias, name in self._name_by_alias.items():
            full = " ".join(name.split())
            if not full:
                continue
            full_names[full] = alias
            first = full.split()[0]
            if first != full:
                first_names.setdefault(first, set()).add(alias)
        candidates = dict(full_names)
        for first, owners in first_names.items():
            # A first name only counts when it is unique in the unit.
            if len(owners) == 1 and first not in full_names:
                candidates[first] = next(iter(owners))
        patterns = []
        for text, alias in sorted(candidates.items(), key=lambda item: len(item[0]), reverse=True):
            pattern = re.compile(rf"(?:^|(?<=[^\w])|(?<=[{_HEBREW_PREFIXES}])){re.escape(text)}(?!\w)")
            patterns.append((pattern, alias))
        return patterns

    @property
    def aliases(self) -> list[str]:
        return list(self._id_by_alias)

    def alias(self, staff_id: UUID) -> Optional[str]:
        return self._alias_by_id.get(staff_id)

    def staff_id(self, alias: str) -> Optional[UUID]:
        return self._id_by_alias.get(alias.strip())

    def pseudonymize_text(self, text: str) -> str:
        """Replaces staff names written in free text with their aliases."""
        for pattern, alias in self._name_patterns:
            text = pattern.sub(alias, text)
        return text

    def restore_text(self, text: str) -> str:
        """Replaces aliases in model output with the real names."""
        return _ALIAS_RE.sub(lambda match: self._name_by_alias.get(match.group(0), match.group(0)), text)


class StreamingAliasRestorer:
    """Restores aliases in streamed text, holding back a trailing fragment
    (e.g. "R1" that may become "R12") until the next chunk settles it."""

    def __init__(self, pseudonymizer: Pseudonymizer):
        self._pseudonymizer = pseudonymizer
        self._pending = ""

    def feed(self, chunk: str) -> str:
        text = self._pending + chunk
        partial = _PARTIAL_ALIAS_RE.search(text)
        cut = partial.start() if partial else len(text)
        self._pending = text[cut:]
        return self._pseudonymizer.restore_text(text[:cut])

    def flush(self) -> str:
        text, self._pending = self._pending, ""
        return self._pseudonymizer.restore_text(text)
