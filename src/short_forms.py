"""Acronyms, as the documents themselves define them: "half wave plate (HWP)", or a table row "HWP | half wave plate".

Somebody asks about the half wave plate, and the page that answers says only HWP. With KB_SHORT_FORMS=on a question that spells a name out
is searched by meaning twice, as written and with the short forms in place, and each passage keeps the better of its two scores. The list is
collected from all passages whenever the index is made. Nobody keeps it, and nothing is embedded again. A pair counts if at least two
documents define it and the short form is made of the first letters; of several short forms for one name the most common one is taken.
"""

import os
import re
from collections import defaultdict

ON = os.environ.get("KB_SHORT_FORMS", "off").strip().lower() == "on"
DOCUMENTS = 2
SHORT = re.compile(r"\(([A-Z][A-Za-z]{1,5}?)s?\)")
BEFORE = re.compile(r"(?:[A-Za-z][\w/-]*[ \n]){1,6}$")           # the words before it; looked for from there, which is much quicker
IN_TABLE = re.compile(r"(?m)^\W*([A-Z][A-Za-z]{1,5}) ?\| ?([A-Z][\w-]+(?:[ -][\w-]+){1,5})\s*(?:\||$)")


def _spells(words: list[str], short: str) -> bool:
    return len(words) == len(short) >= 2 and "".join(w[:1] for w in words).lower() == short.lower()


class ShortForms:
    def __init__(self, items: list[dict]):
        found = defaultdict(set)                    # (name, short form) -> the documents that define it
        for p in items:
            text = p["text"]
            for m in SHORT.finditer(text) if "(" in text else ():
                if near := BEFORE.search(text, max(0, m.start() - 200), m.start()):
                    words = re.split(r"[\s-]+", near[0].strip())[-len(m[1]):]
                    if _spells(words, m[1]):
                        found[" ".join(words).lower().rstrip("s"), m[1]].add(p["path"])
            if "|" in text:
                for m in IN_TABLE.finditer(text):
                    words = re.split(r"[\s-]+", m[2].strip())
                    if _spells(words, m[1]):
                        found[" ".join(words).lower().rstrip("s"), m[1]].add(p["path"])
        self.of: dict[str, str] = {}
        for (name, short), where in found.items():
            if len(where) >= DOCUMENTS and len(where) > len(found.get((name, self.of.get(name, "")), ())):
                self.of[name] = short
        names = sorted((re.escape(n).replace(r"\ ", r"[\s-]+") for n in self.of), key=len, reverse=True)
        self.rx = re.compile(rf"\b({'|'.join(names)})(s?)\b", re.I) if names else None

    def shorten(self, question: str) -> str:
        """The question with every known name replaced by its short form; the same text if there is none."""
        return self.rx.sub(lambda m: self.of[re.sub(r"[\s-]+", " ", m[1]).lower()] + m[2], question) if self.rx else question
