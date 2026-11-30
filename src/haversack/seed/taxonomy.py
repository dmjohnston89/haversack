"""The built-in category tree and a keyword classifier that places a model name in it.

Pure: no database and no filesystem access beyond reading the tree file(s).
"""

import logging
import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

log = logging.getLogger(__name__)

_EXT_RE = re.compile(r"\.(stl|zip|7z|rar|obj|3mf)$", re.IGNORECASE)
_CAMEL_RE = re.compile(r"(?<=[a-z])(?=[A-Z])")
_SEPARATORS = str.maketrans({c: " " for c in "_-.+()[]#,&'"})
_MIN_SUFFIX_LEN = 5


def _words(text: str) -> list[str]:
    text = _EXT_RE.sub("", text.strip())
    text = _CAMEL_RE.sub(" ", text).lower().translate(_SEPARATORS)
    words = []
    for word in text.split():
        if any(c.isdigit() for c in word):  # sizes and counts ("32mm", "2")
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        words.append(word)
    return words


def normalize(text: str) -> str:
    """Lowercased, camelCase-split, de-punctuated, digit-free, singularized words, space-padded."""
    words = _words(text)
    return " " + " ".join(words) + " " if words else " "


class KeywordMatcher[T]:
    """Maps a name to the target whose keyword phrase matches it best (None if none or a tie)."""

    def __init__(self, entries: Iterable[tuple[T, Iterable[str]]]):
        self._phrases: list[tuple[T, str, str, int, bool]] = []  # target, original, normalized, words, suffix-ok
        for target, phrases in entries:
            for phrase in phrases:
                words = _words(phrase)
                if not words:
                    continue
                suffix_ok = len(words) == 1 and len(words[0]) >= _MIN_SUFFIX_LEN
                self._phrases.append((target, phrase, " " + " ".join(words) + " ", len(words), suffix_ok))

    def match(self, name: str) -> tuple[T, str] | None:
        words = _words(name)
        padded = " " + " ".join(words) + " "
        best: tuple[int, int] | None = None
        hits: list[tuple[T, str]] = []
        for target, phrase, norm, count, suffix_ok in self._phrases:
            if norm in padded:
                score = (count, 1)
            elif suffix_ok and any(w.endswith(norm.strip()) for w in words):
                score = (count, 0)
            else:
                continue
            if best is None or score > best:
                best, hits = score, [(target, phrase)]
            elif score == best:
                hits.append((target, phrase))
        if best is None or len({t for t, _ in hits}) > 1:
            return None
        return hits[0]


@dataclass(frozen=True)
class Node:
    path: str
    name: str
    parent: str | None
    keywords: tuple[str, ...]


class Taxonomy:
    def __init__(self, nodes: dict[str, Node]):
        self.nodes = nodes
        self._matcher: KeywordMatcher[str] = KeywordMatcher((p, n.keywords) for p, n in nodes.items())

    def classify(self, name: str) -> tuple[str, str] | None:
        """(node path, matched phrase) for a model name, or None."""
        return self._matcher.match(name)

    def children(self, path: str) -> list[str]:
        return [p for p, n in self.nodes.items() if n.parent == path]

    def is_leaf(self, path: str) -> bool:
        return not self.children(path)


def load_taxonomy(extra: Path | None = None) -> Taxonomy:
    """The built-in tree, plus keywords from an optional TOML file mapping node path -> list of keywords."""
    text = resources.files("haversack.seed").joinpath("taxonomy.toml").read_text(encoding="utf-8")
    nodes: dict[str, Node] = {}
    for item in tomllib.loads(text).get("node", []):
        path = item["path"]
        parent = path.rsplit("/", 1)[0] if "/" in path else None
        nodes[path] = Node(path, path.rsplit("/", 1)[-1], parent, tuple(item.get("keywords", [])))
    if extra is not None:
        with open(extra, "rb") as f:
            raw = tomllib.load(f)
        for path, words in raw.items():
            node = nodes.get(path)
            if node is None:
                log.warning("keywords file %s: unknown category path %r, skipped", extra, path)
                continue
            nodes[path] = Node(node.path, node.name, node.parent, node.keywords + tuple(words))
    return Taxonomy(nodes)
