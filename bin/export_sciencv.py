#!/usr/bin/env python3
"""Export clean ORCID BibTeX and PubMed My Bibliography query from website files.

Reads:
  - _bibliography/papers.bib

Writes:
  - _sciencv/orcid_works.bib   (clean BibTeX ready for ORCID -> Works -> Add BibTeX)
  - _sciencv/pubmed_query.txt  (1-line PubMed query for batch import to My Bibliography)
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BIB = REPO_ROOT / "_bibliography" / "papers.bib"
OUT_DIR = REPO_ROOT / "_sciencv"

KEEP_FIELDS = (
    "author",
    "title",
    "journal",
    "booktitle",
    "year",
    "month",
    "volume",
    "number",
    "pages",
    "doi",
    "issn",
    "url",
)

PUBMED_RE = re.compile(r"ncbi\.nlm\.nih\.gov/pubmed/(\d+)")
ISSN_RE = re.compile(r"\b\d{4}-\d{3}[\dXx]\b")


def split_entries(text: str) -> list[str]:
    """Split a BibTeX file (with optional Jekyll frontmatter) into raw entries."""
    lines = text.splitlines()
    if len(lines) >= 2 and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                lines = lines[i + 1 :]
                break
    body = "\n".join(lines)

    entries: list[str] = []
    idx = 0
    n = len(body)
    while idx < n:
        at = body.find("@", idx)
        if at == -1:
            break
        brace = body.find("{", at)
        if brace == -1:
            break
        depth = 0
        end = brace
        while end < n:
            ch = body[end]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    entries.append(body[at : end + 1].strip())
                    idx = end + 1
                    break
            end += 1
        else:
            break
    return entries


def parse_entry(raw: str) -> tuple[str, str, dict[str, str]]:
    """Parse a single BibTeX entry into (entry_type, cite_key, fields)."""
    header_match = re.match(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", raw)
    if not header_match:
        raise ValueError(f"Could not parse entry header: {raw[:60]}")
    entry_type = header_match.group(1).lower()
    cite_key = header_match.group(2)

    body = raw[header_match.end() :].rstrip()
    if body.endswith("}"):
        body = body[:-1]

    fields: dict[str, str] = {}
    i = 0
    n = len(body)
    while i < n:
        while i < n and body[i] in " \t\r\n,":
            i += 1
        if i >= n:
            break
        name_start = i
        while i < n and body[i] not in "= \t\r\n":
            i += 1
        key = body[name_start:i].strip().lower()
        while i < n and body[i] in " \t\r\n":
            i += 1
        if i >= n or body[i] != "=":
            break
        i += 1
        while i < n and body[i] in " \t\r\n":
            i += 1
        if i >= n:
            break

        if body[i] == "{":
            depth = 0
            val_start = i + 1
            while i < n:
                if body[i] == "{":
                    depth += 1
                elif body[i] == "}":
                    depth -= 1
                    if depth == 0:
                        val = body[val_start:i].strip()
                        i += 1
                        break
                i += 1
            else:
                val = body[val_start:].strip()
        elif body[i] == '"':
            val_start = i + 1
            i += 1
            while i < n and body[i] != '"':
                i += 1
            val = body[val_start:i].strip()
            i += 1
        else:
            val_start = i
            while i < n and body[i] not in ",\r\n":
                i += 1
            val = body[val_start:i].strip()

        if key:
            fields[key] = val

    return entry_type, cite_key, fields


def clean_entry(entry_type: str, cite_key: str, fields: dict[str, str]) -> tuple[str, str, dict[str, str]]:
    """Normalize entry type and fields for ORCID BibTeX ingestion."""
    cleaned: dict[str, str] = {}

    # Use @inproceedings when a conference/workshop booktitle is present.
    if "booktitle" in fields and entry_type == "article":
        entry_type = "inproceedings"

    for key in KEEP_FIELDS:
        if key not in fields:
            continue
        val = fields[key].strip()
        if not val:
            continue

        if key == "author":
            # Strip co-first-author asterisks like "Zhong*, G." -> "Zhong, G."
            val = val.replace("*", "")
        elif key == "doi":
            val = re.sub(r"^https?://(dx\.)?doi\.org/", "", val, flags=re.IGNORECASE)
        elif key == "issn":
            match = ISSN_RE.search(val)
            if not match:
                continue
            val = match.group(0)
        elif key == "journal" and entry_type == "inproceedings":
            # Avoid duplicate venue fields on @inproceedings
            continue

        cleaned[key] = val

    # Fall back to pdf URL when url is missing (e.g., workshop papers).
    if "url" not in cleaned and "pdf" in fields and fields["pdf"].startswith("http"):
        cleaned["url"] = fields["pdf"].strip()

    return entry_type, cite_key, cleaned


def format_entry(entry_type: str, cite_key: str, fields: dict[str, str]) -> str:
    lines = [f"@{entry_type}{{{cite_key},"]
    items = list(fields.items())
    for idx, (k, v) in enumerate(items):
        comma = "," if idx < len(items) - 1 else ""
        lines.append(f"  {k} = {{{v}}}{comma}")
    lines.append("}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_BIB, help="Path to source papers.bib")
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR, help="Output directory")
    parser.add_argument(
        "--include-corrections",
        action="store_true",
        help="Include errata / Author Corrections entries in orcid_works.bib",
    )
    args = parser.parse_args()

    raw_text = args.input.read_text(encoding="utf-8")
    raw_entries = split_entries(raw_text)

    formatted_entries: list[str] = []
    pmids: list[str] = []
    skipped: list[str] = []

    for raw in raw_entries:
        entry_type, cite_key, fields = parse_entry(raw)
        title = fields.get("title", "")
        is_correction = title.lower().startswith("author correction") or cite_key.lower().endswith("_corr")

        url = fields.get("url", "")
        pmid_match = PUBMED_RE.search(url)
        if pmid_match and (args.include_corrections or not is_correction):
            pmids.append(pmid_match.group(1))

        if is_correction and not args.include_corrections:
            skipped.append(f"{cite_key} ({title})")
            continue

        c_type, c_key, c_fields = clean_entry(entry_type, cite_key, fields)
        formatted_entries.append(format_entry(c_type, c_key, c_fields))

    args.out_dir.mkdir(parents=True, exist_ok=True)
    bib_out = args.out_dir / "orcid_works.bib"
    bib_out.write_text("\n\n".join(formatted_entries) + "\n", encoding="utf-8")

    query_out = args.out_dir / "pubmed_query.txt"
    pubmed_query = " OR ".join(f"{pmid}[uid]" for pmid in pmids)
    query_out.write_text(pubmed_query + "\n", encoding="utf-8")

    print(f"Wrote {len(formatted_entries)} BibTeX entries to {bib_out}")
    print(f"Wrote {len(pmids)} PMIDs to {query_out}")
    if skipped:
        print("Skipped correction entries (pass --include-corrections to keep):")
        for item in skipped:
            print(f"  - {item}")


if __name__ == "__main__":
    main()
