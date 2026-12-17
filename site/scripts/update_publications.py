#!/usr/bin/env python3
"""Fetch publications from HAL and write them to data/publications.json.

Citation counts are added from OpenAlex for publications that have a DOI.

Usage (from the `site/` directory):

    python3 scripts/update_publications.py

The Typst pages (index.typ, publications.typ) read the generated JSON file,
so re-run this script whenever new work is deposited on HAL, then rebuild.
"""

from __future__ import annotations

import json
import re
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

HAL_ID = "mathieu-aucejo"
USER_AGENT = "calepin-site-builder"
OPENALEX_BATCH = 50
OUTPUT = Path(__file__).resolve().parent.parent / "data" / "publications.json"

FIELDS = [
    "halId_s",
    "uri_s",
    "docType_s",
    "title_s",
    "authFullName_s",
    "authFirstName_s",
    "authLastName_s",
    "producedDateY_i",
    "journalTitle_s",
    "conferenceTitle_s",
    "bookTitle_s",
    "city_s",
    "country_s",
    "volume_s",
    "issue_s",
    "page_s",
    "doiId_s",
    "fileMain_s",
    "journalPublisher_s",
    "publisher_s",
    "authorityInstitution_s",
    "producedDate_s",
]

# HAL document types -> categories displayed on the site.
CATEGORIES = {
    "ART": "article",
    "COMM": "conference",
    "POSTER": "conference",
    "COUV": "chapter",
    "OUV": "chapter",
    "THESE": "thesis",
    "HDR": "thesis",
}


def first(value):
    if isinstance(value, list):
        return value[0] if value else ""
    return value or ""


def venue(doc: dict) -> str:
    kind = doc.get("docType_s")
    if kind == "ART":
        parts = [doc.get("journalTitle_s", "")]
        if doc.get("volume_s"):
            parts.append(f"vol. {doc['volume_s']}")
        if doc.get("page_s"):
            parts.append(f"p. {doc['page_s']}")
        return ", ".join(p for p in parts if p)
    if kind in ("COMM", "POSTER"):
        parts = [doc.get("conferenceTitle_s", ""), doc.get("city_s", "")]
        return ", ".join(p for p in parts if p)
    if kind in ("COUV", "OUV"):
        return doc.get("bookTitle_s", "")
    if kind == "THESE":
        return "PhD thesis"
    if kind == "HDR":
        return "Habilitation thesis (HDR)"
    return ""


# ---------------------------------------------------------------------------
# Citation exports (BibTeX, Hayagriva)
# ---------------------------------------------------------------------------

STOPWORDS = {
    "a", "an", "the", "of", "on", "in", "for", "and", "to", "with", "by", "from",
    "at", "via", "using", "towards", "toward", "le", "la", "les", "de", "des",
    "du", "un", "une", "et", "pour", "par", "sur", "au", "aux", "en", "l", "d",
}


def ascii_slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", text.lower())


def cite_key(doc: dict, year, used: set[str]) -> str:
    last = (doc.get("authLastName_s") or ["anon"])[0]
    words = re.split(r"[\s\-'’:,.;()/]+", first(doc.get("title_s")))
    word = next((w for w in words if ascii_slug(w) and ascii_slug(w) not in STOPWORDS), "")
    base = ascii_slug(last.split()[-1]) + str(year or "") + ascii_slug(word)
    key, n = base, 0
    while key in used:
        n += 1
        key = base + "abcdefghijklmnopqrstuvwxyz"[n - 1]
    used.add(key)
    return key


def initials(first_names: str) -> str:
    """'Jean-François' -> 'J.-F.', 'Jean Louis' -> 'J. L.', 'O.' -> 'O.'"""
    words = []
    for word in first_names.split():
        parts = [p.strip(".") for p in word.split("-") if p.strip(".")]
        words.append("-".join(p[0].upper() + "." for p in parts))
    return " ".join(words)


def people(doc: dict) -> list[str]:
    """Authors as 'Last, F.' (falls back to the full name)."""
    lasts = doc.get("authLastName_s") or []
    firsts = doc.get("authFirstName_s") or []
    if len(lasts) == len(firsts) and lasts:
        return [f"{l}, {initials(f)}" if f else l for l, f in zip(lasts, firsts)]
    names = []
    for full in doc.get("authFullName_s") or []:
        *given, last = full.split()
        names.append(f"{last}, {initials(' '.join(given))}" if given else last)
    return names


def meta(doc: dict) -> dict:
    """Bibliographic fields shared by both exports."""
    kind = doc.get("docType_s")
    country = (doc.get("country_s") or "").upper()
    city = doc.get("city_s", "")
    return {
        "kind": kind,
        "title": first(doc.get("title_s")).strip().rstrip("."),
        "authors": people(doc),
        "year": doc.get("producedDateY_i") or "",
        "journal": doc.get("journalTitle_s", ""),
        "publisher": doc.get("journalPublisher_s") or first(doc.get("publisher_s")),
        "volume": doc.get("volume_s", ""),
        "issue": doc.get("issue_s", ""),
        "pages": (doc.get("page_s") or "").replace("--", "-"),
        "conference": doc.get("conferenceTitle_s", ""),
        "book": doc.get("bookTitle_s", ""),
        "location": ", ".join(x for x in (city, country if country not in city else "") if x),
        "school": first(doc.get("authorityInstitution_s")),
        "doi": doc.get("doiId_s", ""),
        "url": doc.get("uri_s", ""),
    }


def bib_escape(text: str) -> str:
    return re.sub(r"(?<!\\)([&%#_$])", r"\\\1", str(text))


def bibtex(key: str, m: dict) -> str:
    kind = m["kind"]
    entry = {
        "ART": "article",
        "COMM": "inproceedings",
        "POSTER": "inproceedings",
        "COUV": "incollection",
        "OUV": "book",
        "THESE": "phdthesis",
        "HDR": "phdthesis",
    }.get(kind, "misc")
    fields = [
        ("title", "{" + bib_escape(m["title"]) + "}"),
        ("author", " and ".join(bib_escape(a) for a in m["authors"])),
    ]
    if kind == "ART":
        fields += [("journal", bib_escape(m["journal"])), ("volume", m["volume"]),
                   ("number", m["issue"]), ("pages", m["pages"].replace("-", "--")),
                   ("publisher", bib_escape(m["publisher"]))]
    elif kind in ("COMM", "POSTER"):
        fields += [("booktitle", bib_escape(m["conference"])), ("address", m["location"]),
                   ("pages", m["pages"].replace("-", "--"))]
        if kind == "POSTER":
            fields.append(("note", "Poster"))
    elif kind in ("COUV", "OUV"):
        fields += [("booktitle" if kind == "COUV" else "series", bib_escape(m["book"])),
                   ("publisher", bib_escape(m["publisher"])),
                   ("pages", m["pages"].replace("-", "--"))]
    elif kind in ("THESE", "HDR"):
        fields.append(("school", bib_escape(m["school"])))
        if kind == "HDR":
            fields.append(("type", "Habilitation à diriger des recherches"))
    fields += [("year", str(m["year"])), ("doi", m["doi"]), ("url", m["url"])]
    fields = [(k, v) for k, v in fields if v and v != "{}"]
    width = max(len(k) for k, _ in fields)
    body = ",\n".join(f"  {k.ljust(width)} = {{{v}}}" for k, v in fields)
    return f"@{entry}{{{key},\n{body}\n}}"


def yaml_str(value) -> str:
    text = str(value)
    if re.fullmatch(r"\d+", text):
        return text
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def hayagriva(key: str, m: dict) -> str:
    kind = m["kind"]
    own_type = {"ART": "article", "COMM": "article", "POSTER": "article",
                "COUV": "chapter", "OUV": "book", "THESE": "thesis", "HDR": "thesis"}.get(kind, "misc")
    lines = [f"{key}:", f"  type: {own_type}", f"  title: {yaml_str(m['title'])}"]
    if m["authors"]:
        lines.append("  author:")
        lines += [f"    - {yaml_str(a)}" for a in m["authors"]]
    if m["year"]:
        lines.append(f"  date: {m['year']}")
    if m["pages"] and kind != "OUV":
        lines.append(f"  page-range: {yaml_str(m['pages'])}")
    if kind in ("THESE", "HDR"):
        if m["school"]:
            lines.append(f"  organization: {yaml_str(m['school'])}")
        genre = "Habilitation à diriger des recherches" if kind == "HDR" else "PhD thesis"
        lines.append(f"  genre: {yaml_str(genre)}")
    if kind == "POSTER":
        lines.append('  genre: "Poster"')
    if kind == "OUV" and m["publisher"]:
        lines.append(f"  publisher: {yaml_str(m['publisher'])}")
    if m["doi"]:
        lines += ["  serial-number:", f"    doi: {yaml_str(m['doi'])}"]
    if m["url"]:
        lines.append(f"  url: {yaml_str(m['url'])}")

    parent: list[str] = []
    if kind == "ART" and m["journal"]:
        parent = ["type: periodical", f"title: {yaml_str(m['journal'])}"]
        if m["volume"]:
            parent.append(f"volume: {yaml_str(m['volume'])}")
        if m["issue"]:
            parent.append(f"issue: {yaml_str(m['issue'])}")
        if m["publisher"]:
            parent.append(f"publisher: {yaml_str(m['publisher'])}")
    elif kind in ("COMM", "POSTER") and m["conference"]:
        parent = ["type: proceedings", f"title: {yaml_str(m['conference'])}"]
        if m["location"]:
            parent.append(f"location: {yaml_str(m['location'])}")
    elif kind == "COUV" and m["book"]:
        parent = ["type: book", f"title: {yaml_str(m['book'])}"]
        if m["publisher"]:
            parent.append(f"publisher: {yaml_str(m['publisher'])}")
    if parent:
        lines.append("  parent:")
        lines += ["    " + p for p in parent]
    return "\n".join(lines)


def fetch_json(url: str):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def fetch_citations(dois: list[str]) -> dict[str, tuple[int, str]]:
    """Return {doi: (cited_by_count, openalex_url)} for the given DOIs."""
    found: dict[str, tuple[int, str]] = {}
    for start in range(0, len(dois), OPENALEX_BATCH):
        batch = dois[start : start + OPENALEX_BATCH]
        query = urllib.parse.urlencode(
            {
                "filter": "doi:" + "|".join(batch),
                "select": "id,doi,cited_by_count",
                "per-page": OPENALEX_BATCH,
            }
        )
        try:
            results = fetch_json(f"https://api.openalex.org/works?{query}")["results"]
        except Exception as exc:  # network or API error: keep going without citations
            print(f"Warning: OpenAlex request failed ({exc})")
            continue
        for work in results:
            doi = (work.get("doi") or "").lower().removeprefix("https://doi.org/")
            if doi:
                found[doi] = (int(work.get("cited_by_count") or 0), work.get("id", ""))
    return found


def main() -> None:
    query = urllib.parse.urlencode(
        {
            "q": f"authIdHal_s:{HAL_ID}",
            "fl": ",".join(FIELDS),
            "rows": 1000,
            "sort": "producedDateY_i desc",
            "wt": "json",
        }
    )
    docs = fetch_json(f"https://api.archives-ouvertes.fr/search/?{query}")["response"]["docs"]

    entries = []
    used_keys: set[str] = set()
    for doc in docs:
        category = CATEGORIES.get(doc.get("docType_s"))
        if category is None:
            continue
        entries.append(
            {
                "id": doc.get("halId_s", ""),
                "category": category,
                "type": doc.get("docType_s", ""),
                "title": first(doc.get("title_s")).strip().rstrip("."),
                "authors": doc.get("authFullName_s", []),
                "year": doc.get("producedDateY_i", 0),
                "venue": venue(doc),
                "doi": doc.get("doiId_s", ""),
                "hal": doc.get("uri_s", ""),
                "pdf": doc.get("fileMain_s", ""),
            }
        )
        key = cite_key(doc, doc.get("producedDateY_i"), used_keys)
        fields = meta(doc)
        entries[-1]["key"] = key
        entries[-1]["bibtex"] = bibtex(key, fields)
        entries[-1]["hayagriva"] = hayagriva(key, fields)

    dois = sorted({e["doi"].strip().lower() for e in entries if e["doi"]})
    citations = fetch_citations(dois)
    for entry in entries:
        count, openalex = citations.get(entry["doi"].strip().lower(), (None, ""))
        entry["citations"] = count
        entry["openalex"] = openalex

    entries.sort(key=lambda e: (-int(e["year"] or 0), e["title"].lower()))
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(entries, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Wrote {len(entries)} publications to {OUTPUT}")
    print(f"Citation counts found for {len(citations)}/{len(dois)} DOIs (OpenAlex)")


if __name__ == "__main__":
    main()
