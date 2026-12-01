#!/usr/bin/env python3
"""Reference reader for WHOM.md, version 0.1. Standard library only.

    python3 whom.py lint [--file] FILE...     check records against the spec; with --file, check whole files
    python3 whom.py json FILE                 print the JSON view of a record
    python3 whom.py serve FILE                print the record a program may be handed: no private notes
    python3 whom.py trim FILE --max-chars N   print the record cut to fit N characters
    python3 whom.py merge FILE FRESH          refresh a file with a newly produced record
    python3 whom.py match "STATEMENT" DATE    print a Mutual entry's match code

A file is the whole file its owner keeps, Private section included. A record
is what a program is handed: the four sections and nothing private.

This file is the executable form of SPEC.md. Where the two disagree, that is a
bug in one of them: please report it.
"""
import hashlib
import json
import re
import sys

VERSION = "0.1"
SECTIONS = ["Who", "History", "Open", "Mutual"]
IDENTITY = {"confirmed", "probable", "ambiguous", "unknown"}
KNOWN = {"confirmed", "probable"}  # the identities that mean a known person
QUOTES = {"no", "yes"}
OPEN_MARKS = {"done", "dropped"}
MUTUAL_WORDS = {"proposed", "done", "superseded"}  # an entry with none of these words is agreed
MUTUAL_KEYS = {"why", "instead of", "mine", "theirs", "done", "supersedes", "superseded by", "match"}
# Where a marked Open line is filed in History, by who said it and how it was marked.
FILED = {("me", "done"): "Kept", ("them", "done"): "They kept",
         ("me", "dropped"): "Dropped", ("them", "dropped"): "They dropped"}
LIST_KEYS = {"emails", "phones", "handles", "candidates", "omitted"}
# Front-matter keys the format defines. Any other key in a file is the owner's own.
DEFINED_KEYS = ("whom", "owner", "as_of", "fresh_until", "identity", "quotes", "name", "emails", "phones", "handles",
                "org", "title", "uid", "query", "candidates", "max_chars", "omitted", "purpose")
# Of those, the ones a program rewrites when it refreshes a file.
PROGRAM_KEYS = ("whom", "owner", "as_of", "fresh_until", "identity", "quotes", "name", "emails", "phones", "handles",
                "org", "title", "purpose")
HEADER_FLOOR = ("whom", "owner", "as_of", "identity", "quotes", "name", "query", "candidates", "max_chars", "omitted")

DATE = r"\d{4}-\d{2}-\d{2}"
TAG = re.compile(r"\[([^\[\]]+?) (%s)\]" % DATE)
TAGS_AT_END = re.compile(r"((?:\s*\[[^\[\]]+\])+)\s*$")
OPEN = re.compile(r"^(O\d+) (I will|They will): (.+?)(?: \(([^()]*)\))?$")
MUTUAL = re.compile(r"^(M\d+)(?: ([A-Za-z]+))? (%s): (.+)$" % DATE)
DATED = re.compile(r"^(%s)(?: (\d{2}:\d{2}))?: (.+)$" % DATE)
QUOTE = re.compile(r'"([^"]*)"')
LABEL = re.compile(r"^([A-Z][A-Za-z]*(?: [A-Za-z]+){0,2}): (.+)$")
UNCONFIRMED = re.compile(r"\s*\(unconfirmed\)$")


class WhomError(ValueError):
    """The text is not a WHOM.md document at all (as opposed to a lint finding)."""


# ---------------------------------------------------------------- parsing

def _scalar(text):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    if text in ("true", "false"):
        return text == "true"
    if re.fullmatch(r"\d+", text):
        return int(text)
    return text


def _inline_list(text):
    """Split "[a, "b, c", d]" on commas that are outside quotes."""
    items, current, quote = [], "", None
    for ch in text.strip()[1:-1]:
        if quote:
            current += ch
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            current += ch
        elif ch == ",":
            items.append(current)
            current = ""
        else:
            current += ch
    if current.strip():
        items.append(current)
    return [str(_scalar(i)) for i in items]


def _split(text):
    """Return (front-matter lines, body lines). Raises WhomError if there is no front matter."""
    lines = text.lstrip("\ufeff").replace("\r\n", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)  # blank lines before the front matter are skipped (SPEC section 2)
    if not lines or lines[0].strip() != "---":
        raise WhomError("a WHOM.md document starts with a front-matter block between --- lines")
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[1:i], lines[i + 1:]
    raise WhomError("front matter is not closed with ---")


def _front_matter(lines):
    meta = {}
    for number, line in enumerate(lines, 2):
        if not line.strip():
            continue
        if ":" not in line:
            raise WhomError("front matter line %d is not `key: value`" % number)
        key, value = line.split(":", 1)
        key, value = key.strip(), value.strip()
        if value.startswith("[") and value.endswith("]"):
            meta[key] = _inline_list(value)
        elif key in LIST_KEYS:
            meta[key] = [str(_scalar(value))] if value else []
        else:
            meta[key] = _scalar(value)
    return meta


def _body(text):
    """Everything after the front matter, as one string."""
    try:
        return "\n".join(_split(text)[1])
    except WhomError:
        return ""


def _split_sources(text):
    """Return (text without trailing source tags, [{label, date}, ...])."""
    match = TAGS_AT_END.search(text)
    if not match:
        return text.strip(), []
    sources = [{"label": label.strip(), "date": date} for label, date in TAG.findall(match.group(1))]
    if not sources:
        return text.strip(), []
    return text[: match.start()].strip(), sources


def _same(text):
    """Text as it is compared: case and white space do not count."""
    return " ".join(text.lower().split())


def parse(text):
    """Parse a document into a plain dict. Raises WhomError if it has no usable shape.

    `sections` holds the four sections the format defines. Any other `## `
    section is the owner's private notes: its name is listed in `private`
    and its content is not interpreted.
    """
    front, body = _split(text)
    record = {"meta": _front_matter(front), "title": None, "sections": {}, "order": [], "private": [], "notes": []}
    section, item, private = None, None, False
    for raw in body:
        if raw.startswith("## "):
            section = raw[3:].strip()
            record["order"].append(section)
            private = section not in SECTIONS
            if private:
                record["private"].append(section)
            else:
                record["sections"][section] = []
            item = None
            continue
        if private or not raw.strip():
            continue
        if raw.startswith("# "):
            record["title"] = raw[2:].strip()
        elif raw.startswith("- ") and section:
            item = {"line": raw[2:].strip(), "sub": []}
            record["sections"][section].append(item)
        elif re.match(r"^\s+- ", raw) and item is not None:
            item["sub"].append(raw.strip()[2:].strip())
        else:
            record["notes"].append(raw.strip())
    return record


# ---------------------------------------------------------------- reading items

def _claim(line):
    """A Who or History line as (text, confirmed, sources). `(unconfirmed)` comes last, before the source tags."""
    text, sources = _split_sources(line)
    marked = UNCONFIRMED.search(text)
    if marked:
        return text[: marked.start()].strip(), False, sources
    return text, True, sources


def _label(text):
    """Split `Label: text` into (label, text). Any label is allowed. The label is None when there is none."""
    match = LABEL.match(text)
    if match:
        return match.group(1), match.group(2)
    return None, text


def read_who(item):
    """A Who line: a claim, which may begin with a label (`Family: Two children.`)."""
    text, confirmed, sources = _claim(item["line"])
    label, text = _label(text)
    return {"label": label, "text": text, "confirmed": confirmed, "sources": sources}


def read_entry(item):
    """A History line. One of three kinds, told apart by how the line begins:

    a dated entry (`2026-12-03 10:00: Contract review call.`), a labelled line
    (`Next: Send the deck.`), or a summary line (anything else).
    """
    text, confirmed, sources = _claim(item["line"])
    out = {"label": None, "date": None, "time": None, "text": text, "confirmed": confirmed, "sources": sources}
    match = DATED.match(text)
    if match:
        out["date"], out["time"], out["text"] = match.groups()
    else:
        out["label"], out["text"] = _label(text)
    return out


def read_open(item):
    """An Open line: `O1 I will: what. (due 2026-11-30, from M2)`. The parentheses are optional."""
    text, sources = _split_sources(item["line"])
    match = OPEN.match(text)
    if not match:
        return None
    ident, who, what, detail = match.groups()
    out = {"id": ident, "by": "me" if who == "I will" else "them", "text": what, "state": "open",
           "confirmed": True, "due": None, "from": None, "sources": sources, "marks": [], "unknown": []}
    for part in [p.strip() for p in (detail or "").split(",") if p.strip()]:
        if part in OPEN_MARKS:
            out["marks"].append(part)
        elif part == "unconfirmed":
            # A program wrote the line; the owner has not said it is real.
            out["confirmed"] = False
        elif part.startswith("due "):
            out["due"] = part[4:].strip()
        elif part.startswith("from "):
            out["from"] = part[5:].strip()
        else:
            out["unknown"].append(part)
    if len(set(out["marks"])) == 1:
        out["state"] = out["marks"][0]
    return out


def _open_line(entry):
    """Write an Open line from its parts."""
    detail = ["due %s" % entry["due"]] if entry["due"] else []
    detail += ["from %s" % entry["from"]] if entry["from"] else []
    detail += entry["marks"] + ([] if entry["confirmed"] else ["unconfirmed"]) + entry["unknown"]
    line = "%s %s: %s" % (entry["id"], "I will" if entry["by"] == "me" else "They will", entry["text"])
    if detail:
        line += " (%s)" % ", ".join(detail)
    return " ".join([line] + ["[%s %s]" % (s["label"], s["date"]) for s in entry["sources"]])


def read_mutual(item):
    """A Mutual entry. With no status word on its first line the entry is agreed."""
    match = MUTUAL.match(item["line"])
    if not match:
        return None
    ident, word, date, statement = match.groups()
    out = {"id": ident, "status": word or "agreed", "date": date, "statement": statement.strip(),
           "word": word, "fields": {}, "unknown": []}
    for sub in item["sub"]:
        if ":" not in sub:
            out["unknown"].append(sub)
            continue
        key, value = sub.split(":", 1)
        out["fields"][key.strip().lower()] = value.strip()
    return out


def _evidence(value):
    """A `mine:` / `theirs:` value: optional words, optional quote, source tags."""
    text, sources = _split_sources(value)
    quote = QUOTE.search(text)
    return {"text": text, "quote": quote.group(1) if quote else None, "sources": sources}


def match_code(statement, date):
    """A short hash of an agreed statement and its date. Two people who recorded the same thing get the same code."""
    canonical = " ".join(statement.lower().split()).rstrip(".") + "|" + date
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- lint

def lint(text, file=False):
    """Return a list of problems. An empty list means the text conforms.

    A record is what a program is handed: the four sections and the defined
    keys only. A file (`file=True`) is the whole file its owner keeps, and
    may also hold a Private section and anything else of the owner's.
    """
    try:
        record = parse(text)
    except WhomError as error:
        return [str(error)]
    meta, problems = record["meta"], []
    say = problems.append

    if str(meta.get("whom")) != VERSION:
        say("front matter: `whom` must be %s" % VERSION)
    for key in ("owner", "as_of", "identity", "quotes"):
        if key not in meta or meta[key] == "":
            say("front matter: `%s` is required" % key)
    for key in ("as_of", "fresh_until"):
        if meta.get(key) and not re.fullmatch(DATE, str(meta[key])):
            say("front matter: `%s` must be a date, YYYY-MM-DD" % key)
    if meta.get("identity") and meta["identity"] not in IDENTITY:
        say("front matter: `identity` must be one of %s" % ", ".join(sorted(IDENTITY)))
    if meta.get("quotes", "") != "" and meta["quotes"] not in QUOTES:
        say("front matter: `quotes` must be no or yes")
    if not record["title"]:
        say("the body must start with a `# ` title")

    if meta.get("identity") in KNOWN:
        if not meta.get("name"):
            say("front matter: a known person needs `name`")
    elif meta.get("identity") in IDENTITY:
        if meta["identity"] == "ambiguous" and len(meta.get("candidates") or []) < 2:
            say("front matter: an ambiguous answer lists at least two `candidates`")
        if record["sections"]:
            say("a record for an unknown or ambiguous person has no sections")

    if not file and meta.get("identity") in KNOWN and record["notes"]:
        say("a record for a known person holds no text outside its sections")
    if not file:
        for name in record["private"]:
            say("`## %s` is not one of %s. Private sections belong in the file and are removed before a record "
                "is handed to a program (`whom.py serve`)" % (name, ", ".join(SECTIONS)))
        for key in meta:
            if key not in DEFINED_KEYS:
                say("front matter: `%s` is not a key the format defines. The owner's own keys stay in the file" % key)
    seen = [s for s in record["order"] if s in SECTIONS]
    if seen != sorted(seen, key=SECTIONS.index) or len(seen) != len(set(seen)):
        say("the sections %s must appear at most once each and in that order" % ", ".join(SECTIONS))
    for name in meta.get("omitted") or []:
        if name.capitalize() not in SECTIONS:
            say("front matter: `omitted` names an unknown section `%s`" % name)
        elif name.capitalize() in record["sections"]:
            say("front matter: `omitted` lists `%s`, but that section is present" % name)

    def need_sources(where, sources):
        if not sources:
            say("%s: every claim ends with a source and a date, like [mail 2026-11-17]" % where)

    for section in ("Who", "History"):
        for n, item in enumerate(record["sections"].get(section, []), 1):
            need_sources("%s line %d" % (section, n), _claim(item["line"])[2])

    open_ids, mutual_ids = set(), set()
    opens = [read_open(i) for i in record["sections"].get("Open", [])]
    mutual = [read_mutual(i) for i in record["sections"].get("Mutual", [])]
    for n, entry in enumerate(opens, 1):
        if entry is None:
            say("Open line %d: expected `O1 I will: what. (due 2026-11-30, from M1) [source date]`" % n)
            continue
        if entry["id"] in open_ids:
            say("Open: %s is used twice" % entry["id"])
        open_ids.add(entry["id"])
        if len(set(entry["marks"])) > 1:
            say("Open %s: a line is marked `done` or `dropped`, not both" % entry["id"])
        if entry["due"] and not re.fullmatch(DATE, entry["due"]):
            say("Open %s: `due` must be a date" % entry["id"])
        if entry["unknown"]:
            say("Open %s: did not understand `%s`. The parentheses hold `due DATE`, `from M1`, `done`, `dropped` "
                "or `unconfirmed`" % (entry["id"], "`, `".join(entry["unknown"])))
        need_sources("Open %s" % entry["id"], entry["sources"])

    for n, entry in enumerate(mutual, 1):
        if entry is None:
            say("Mutual line %d: expected `M1 2026-11-17: the statement both people made.`" % n)
            continue
        ident, fields, status = entry["id"], entry["fields"], entry["status"]
        if ident in mutual_ids:
            say("Mutual: %s is used twice" % ident)
        mutual_ids.add(ident)
        if entry["word"] and entry["word"] not in MUTUAL_WORDS:
            say("Mutual %s: `%s` is not a status word. The words are %s; an agreed entry has none"
                % (ident, entry["word"], ", ".join(sorted(MUTUAL_WORDS))))
        for key in fields:
            if key not in MUTUAL_KEYS:
                say("Mutual %s: unknown line `%s:`" % (ident, key))
        for line in entry["unknown"]:
            say("Mutual %s: did not understand `%s`" % (ident, line))
        sides = {side: _evidence(fields[side]) for side in ("mine", "theirs") if side in fields}
        for side, evidence in sides.items():
            need_sources("Mutual %s `%s`" % (ident, side), evidence["sources"])
        # Agreement is never inferred from one side.
        if status in ("agreed", "done", "superseded") and len(sides) < 2:
            say("Mutual %s: %s needs evidence from both people (`mine:` and `theirs:`); with one it is `proposed`"
                % (ident, "an entry with no status word" if status == "agreed" else "`%s`" % status))
        if status == "proposed" and not sides:
            say("Mutual %s: a proposed entry needs `mine:` or `theirs:`" % ident)
        if status == "superseded" and "superseded by" not in fields:
            say("Mutual %s: a superseded entry names its successor with `superseded by:`" % ident)
        if status == "done" and not _split_sources(fields.get("done", ""))[1]:
            say("Mutual %s: a `done` entry says what happened on a `done:` line, with a source" % ident)
        if status != "done" and "done" in fields:
            say("Mutual %s: a `done:` line belongs on an entry marked `done`" % ident)
        if "match" in fields and fields["match"] != match_code(entry["statement"], entry["date"]):
            say("Mutual %s: `match` is not the code for this statement and date" % ident)

    omitted = {name.lower() for name in meta.get("omitted") or []}
    trimmed = bool(meta.get("max_chars"))
    for entry in [m for m in mutual if m]:
        for key in ("supersedes", "superseded by"):
            target = entry["fields"].get(key)
            if target and target not in mutual_ids and not trimmed:
                say("Mutual %s: `%s: %s` points at a Mutual entry that is not here" % (entry["id"], key, target))
    for entry in [o for o in opens if o]:
        if entry["from"] and entry["from"] not in mutual_ids and "mutual" not in omitted and not trimmed:
            say("Open %s: `from %s` points at a Mutual entry that is not here" % (entry["id"], entry["from"]))

    # In a file, the rule about quotes covers the record a program would be handed, not the private notes.
    handed = serve(text) if file and (record["private"] or record["notes"]) else text
    if meta.get("quotes") == "no" and '"' in _body(handed):
        say("`quotes` is no, but there is quoted text; set `quotes: yes` or remove the quotes")
    # A header with every section left out is the floor: it may exceed a size limit too small to hold it.
    if isinstance(meta.get("max_chars"), int) and len(text) > meta["max_chars"] and record["sections"]:
        say("the record is %d characters, over its stated max_chars of %d" % (len(text), meta["max_chars"]))
    return problems


# ---------------------------------------------------------------- JSON view

def to_json(text):
    """The JSON view of a record. Holds everything the format defines, and nothing private."""
    record = parse(text)
    meta, sections = record["meta"], record["sections"]
    person_keys = ("name", "emails", "phones", "handles", "org", "title", "uid")
    out = {
        "whom": str(meta.get("whom")),
        "owner": meta.get("owner"),
        "as_of": meta.get("as_of"),
        "identity": meta.get("identity"),
        "quotes": meta.get("quotes"),
        "person": {k: meta[k] for k in person_keys if k in meta},
    }
    for key in ("fresh_until", "query", "candidates", "max_chars", "omitted", "purpose"):
        if key in meta:
            out[key] = meta[key]
    if meta.get("identity") not in KNOWN:
        return out
    out["who"] = [read_who(i) for i in sections.get("Who", [])]
    out["history"] = [read_entry(i) for i in sections.get("History", [])]
    out["open"] = []
    for entry in (read_open(i) for i in sections.get("Open", [])):
        if entry:
            del entry["marks"], entry["unknown"]
            out["open"].append(entry)
    out["mutual"] = []
    for entry in (read_mutual(i) for i in sections.get("Mutual", [])):
        if not entry:
            continue
        fields = entry.pop("fields")
        del entry["word"], entry["unknown"]
        entry["why"] = fields.get("why")
        entry["instead_of"] = [p.strip().rstrip(".") for p in fields.get("instead of", "").split(";") if p.strip()]
        for side in ("mine", "theirs"):
            entry[side] = _evidence(fields[side]) if side in fields else None
        entry["done"] = dict(zip(("text", "sources"), _split_sources(fields["done"]))) if "done" in fields else None
        entry["supersedes"] = fields.get("supersedes")
        entry["superseded_by"] = fields.get("superseded by")
        entry["match"] = fields.get("match") or match_code(entry["statement"], entry["date"])
        out["mutual"].append(entry)
    return out


# ---------------------------------------------------------------- writing

def _meta_line(key, value):
    if isinstance(value, bool):
        value = "true" if value else "false"
    elif isinstance(value, list):
        value = "[" + ", ".join('"%s"' % v if re.search(r"[,<>\[\]:]|^\+|^@", v) else v for v in value) + "]"
    elif isinstance(value, str) and (_scalar(value) != value or re.search(r"[,:\[\]]", value)):
        # Quoted: a string that would read back as something else (digits, true, a quoted string),
        # and one that holds a comma, a colon or a bracket (SPEC section 3).
        value = '"%s"' % value
    return "%s: %s" % (key, value)


def render(record):
    """Write a parsed document (the dict `parse` returns) as WHOM.md text: the four sections, in order."""
    return _render(record)


def body(text):
    """Everything after the front matter, as one string."""
    return _body(text)


def _render(record):
    """Write a record with the four sections only, in order."""
    lines = ["---"] + [_meta_line(k, v) for k, v in record["meta"].items()] + ["---", "", "# %s" % record["title"]]
    for note in record["notes"]:
        lines += ["", note]
    for name in SECTIONS:
        items = record["sections"].get(name)
        if not items:
            continue
        lines += ["", "## %s" % name]
        for item in items:
            lines.append("- " + item["line"])
            lines += ["  - " + sub for sub in item["sub"]]
    return "\n".join(lines) + "\n"


def serve(text):
    """The record made from a file: what may be handed to a program.

    It holds the four sections and the defined keys. The owner's private
    sections, their own front-matter keys, and any loose text outside list
    items are left behind.
    """
    record = parse(text)
    record["meta"] = {k: v for k, v in record["meta"].items() if k in DEFINED_KEYS}
    if record["meta"].get("identity") in KNOWN:
        record["notes"] = []
    return _render(record)


# ---------------------------------------------------------------- size limit

def trim(text, max_chars):
    """Cut a record to at most `max_chars` characters, least important first.

    The order is fixed by the spec so two producers trim the same way. Whatever
    is dropped whole is named in `omitted`, so a reader can tell "left out"
    from "nothing known". Private content is removed first: trimming is for
    records about to be handed to a program.
    """
    record = parse(serve(text))
    meta, sections = record["meta"], record["sections"]
    meta["max_chars"] = max_chars
    omitted = list(meta.get("omitted") or [])
    had_quotes = '"' in _body(_render(record))
    as_of = str(meta.get("as_of") or "")

    def fits():
        if omitted:
            meta["omitted"] = omitted
        if had_quotes and '"' not in _body(_render(record)):
            meta["quotes"] = "no"  # trimming removed the last quoted text
        return len(_render(record)) <= max_chars

    def drop_section(name):
        if name in sections:
            del sections[name]
            if name.lower() not in omitted:
                omitted.append(name.lower())

    def keep(name, predicate, reader):
        if name in sections:
            sections[name] = [i for i in sections[name] if predicate(reader(i))]
            if not sections[name]:
                drop_section(name)

    def scheduled(entry):
        # A dated History entry later than the record's own date: on the calendar, not in the log.
        return bool(entry["date"]) and entry["date"] > as_of

    def drop_log():
        # One log entry at a time, oldest first, until the record fits or the log is gone.
        while not fits():
            log = [(entry["date"], entry["time"] or "", -n) for n, entry in
                   enumerate(read_entry(i) for i in sections.get("History", [])) if entry["date"] and not scheduled(entry)]
            if not log:
                return
            del sections["History"][-min(log)[2]]
            if not sections["History"]:
                drop_section("History")

    def strip_sub(keys):
        for item in sections.get("Mutual", []):
            item["sub"] = [s for s in item["sub"] if s.split(":", 1)[0].strip().lower() not in keys]

    def unquote():
        # Keep the pointer to the evidence, drop the words.
        for item in sections.get("Mutual", []):
            subs = []
            for sub in item["sub"]:
                key = sub.split(":", 1)[0].strip().lower()
                if ":" in sub and key in ("mine", "theirs"):
                    _, sources = _split_sources(sub.split(":", 1)[1])
                    sub = "%s: %s" % (key, " ".join("[%s %s]" % (s["label"], s["date"]) for s in sources))
                subs.append(sub)
            item["sub"] = subs

    def shrink_header():
        # The floor: who the record is about and that everything else was left out.
        for key in [k for k in meta if k not in HEADER_FLOOR]:
            del meta[key]

    steps = [
        drop_log,
        lambda: keep("History", lambda e: e["label"] == "Next" or scheduled(e), read_entry),
        lambda: keep("Open", lambda o: o is None or o["state"] == "open", read_open),
        lambda: keep("Mutual", lambda m: m is None or m["status"] != "superseded", read_mutual),
        lambda: keep("Mutual", lambda m: m is None or m["status"] != "done", read_mutual),
        lambda: strip_sub(("instead of",)),
        lambda: strip_sub(("why", "match")),
        lambda: sections.__setitem__("Who", sections["Who"][:1]) if "Who" in sections else None,
        unquote,
        lambda: keep("Mutual", lambda m: m is None or m["status"] != "proposed", read_mutual),
        lambda: keep("Open", lambda o: o is None or o["confirmed"], read_open),
        lambda: drop_section("Who"),
        lambda: drop_section("History"),
        lambda: drop_section("Mutual"),
        lambda: drop_section("Open"),
        shrink_header,
    ]
    if not fits():
        for step in steps:
            step()
            if fits():
                break
    return _render(record)


# ---------------------------------------------------------------- keeping a file

def _segments(body):
    """Split body lines into [[heading or None, lines], ...], keeping every line."""
    segments = [[None, []]]
    for line in body:
        if line.startswith("## "):
            segments.append([line[3:].strip(), []])
        else:
            segments[-1][1].append(line)
    return segments


def _items(lines):
    """Group a section's lines into (first line, [continuation lines]) per list item; other lines stand alone."""
    out = []
    for line in lines:
        if re.match(r"^\s+- ", line) and out and out[-1][0].startswith("- "):
            out[-1][1].append(line)
        else:
            out.append((line, []))
    return out


def _content(lines):
    """A section's lines without the blank lines that only separate it from the next heading."""
    lines = list(lines)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def _read(first, reader):
    """Read the first line of a list item as it stands in a file. None if the line is not a list item."""
    return reader({"line": first[2:].strip(), "sub": []}) if first.startswith("- ") else None


def merge(file, fresh):
    """Refresh a file with a newly produced record.

    The owner's content comes back exactly as written: Who lines, Open lines
    without `unconfirmed`, every Mutual entry, labelled History lines without
    `(unconfirmed)`, private sections, their own front-matter keys, and loose
    text. The log (dated History entries up to the fresh record's date) is
    only ever added to. The program's content is replaced: the defined
    front-matter keys, summary lines and scheduled entries in History, and
    every line marked `unconfirmed` in History and Open.

    One of the owner's lines is rewritten, and only as its mark asks: an Open
    line marked `done` or `dropped` is filed under History.
    """
    new, old = parse(fresh), parse(file)  # parse(file) raises if the file is not a WHOM.md document at all
    if new["meta"].get("identity") not in KNOWN:
        return file  # the producer no longer recognizes the person; the owner's file stands
    today, before = str(new["meta"].get("as_of") or ""), str(old["meta"].get("as_of") or "")
    if not re.fullmatch(DATE, today) or (re.fullmatch(DATE, before) and today < before):
        return file  # the fresh record's date is what tells the log from what is scheduled
    front, body = _split(file)
    fresh_sections = {name: _content(lines) for name, lines in _segments(_split(fresh)[1]) if name in SECTIONS}
    segments = _segments(body)
    by_name = {name: lines for name, lines in segments if name in SECTIONS}

    def has_items(name):
        return any(line.startswith("- ") for line in by_name.get(name, []))

    # --- Mutual: the owner's entries stay; a program may only add proposed ones.
    held = [entry for entry in (_read(first, read_mutual) for first, _ in _items(by_name.get("Mutual", []))) if entry]
    codes = {match_code(m["statement"], m["date"]) for m in held}
    m_number = max([int(m["id"][1:]) for m in held], default=0)
    renamed, proposals = {}, []
    for first, rest in _items(fresh_sections.get("Mutual", [])):
        entry = _read(first, read_mutual)
        if entry is None or entry["status"] != "proposed" or match_code(entry["statement"], entry["date"]) in codes:
            continue
        m_number += 1
        renamed[entry["id"]] = "M%d" % m_number
        proposals += [re.sub(r"^- M\d+", "- " + renamed[entry["id"]], first)] + rest

    # --- Open, the file's lines: the owner's stay, and a line marked done or dropped is filed under History.
    settled, owners_open, used, filed = set(), [], [], []
    for first, rest in _items(by_name.get("Open", [])):
        entry = _read(first, read_open)
        if entry is not None and entry["state"] != "open":
            # The owner marked this line. Moving it is all the mark asks for.
            tags = TAGS_AT_END.search(first)
            filed += ["- %s: %s%s" % (FILED[entry["by"], entry["state"]], entry["text"],
                                       " " + tags.group(1).strip() if tags else "")] + rest
            settled.add(_same(entry["text"]))
            continue
        if entry is not None and not entry["confirmed"]:
            continue  # the program's: replaced by what it finds now
        owners_open += [first] + rest
        if entry is not None:
            settled.add(_same(entry["text"]))
            used.append(int(entry["id"][1:]))

    # --- History, the file's lines: the log and the owner's labelled lines stay.
    loose, labelled, dated, logged = [], [], [], set()
    for first, rest in _items(by_name.get("History", [])):
        entry = _read(first, read_entry)
        if entry is None:
            loose += [first] if first.strip() else []  # text the owner typed between the list items
        elif entry["date"]:
            if entry["date"] <= today:  # the log: a refresh never removes an entry
                dated.append((entry, [first] + rest))
                logged.add((entry["date"], entry["time"], _same(entry["text"])))
        elif entry["label"] and entry["confirmed"]:
            labelled += [first] + rest  # the owner's: exactly as written
            if entry["label"] in FILED.values():
                settled.add(_same(entry["text"]))  # a kept or dropped promise is not found again

    # --- History, the fresh lines: summary lines, suggestions, what is scheduled, and new log entries.
    summary, suggested = [], []
    for first, rest in _items(fresh_sections.get("History", [])):
        entry = _read(first, read_entry)
        if entry is None:
            continue
        key = (entry["date"], entry["time"], _same(entry["text"]))
        if entry["date"]:
            if key not in logged:
                dated.append((entry, [first] + rest))
                logged.add(key)
        elif not entry["label"]:
            summary += [first] + rest
        elif not entry["confirmed"]:
            suggested += [first] + rest  # a labelled line without the mark would pass for the owner's
    dated.sort(key=lambda pair: (pair[0]["date"], pair[0]["time"] or ""), reverse=True)  # newest first
    history = loose + summary + suggested + labelled + filed + [line for _, lines in dated for line in lines]

    # --- Open, the fresh lines: only what is new, and only marked unconfirmed.
    o_number, found = max(used, default=0), []
    for first, rest in _items(fresh_sections.get("Open", [])):
        entry = _read(first, read_open)
        if entry is None or entry["confirmed"] or entry["state"] != "open":
            continue  # a program does not confirm a promise, or settle one, on the owner's behalf
        if _same(entry["text"]) in settled:
            continue  # the owner already has this promise: open, kept or dropped
        settled.add(_same(entry["text"]))
        o_number += 1
        entry["id"] = "O%d" % o_number
        entry["from"] = renamed.get(entry["from"])  # the Mutual entry's new id; no pointer if it was not added
        found.append("- " + _open_line(entry))

    who = by_name.get("Who", [])
    if not has_items("Who"):
        # A program fills Who only when the owner has no lines there.
        who = (fresh_sections.get("Who") or []) + [line for line in who if line.strip()]
    replacement = {
        "Who": who,
        "History": history,
        "Open": _content(owners_open) + found,
        "Mutual": _content(by_name.get("Mutual", [])) + proposals,
    }

    out, placed = [], set()
    for name, lines in segments:
        if name is None:
            out.append((None, lines))
        elif name not in SECTIONS:
            out.append((name, lines))  # private: exactly as written
        elif name == "Who" and has_items("Who"):
            out.append((name, lines))
            placed.add(name)
        elif replacement.get(name):
            out.append((name, _content(replacement[name]) + [""]))
            placed.add(name)
        # else: a section with nothing in it now is removed
    for name in SECTIONS:
        if name in placed or not replacement.get(name):
            continue
        later = SECTIONS[SECTIONS.index(name) + 1:]
        position = next((i for i, (n, _) in enumerate(out) if n in later), None)
        if position is None:
            last = [i for i, (n, _) in enumerate(out) if n in SECTIONS]
            # After the last section of the format; with none yet, before the first private section.
            position = last[-1] + 1 if last else next((i for i, (n, _) in enumerate(out) if n is not None), len(out))
        if position > 0 and out[position - 1][1] and out[position - 1][1][-1].strip():
            out[position - 1] = (out[position - 1][0], out[position - 1][1] + [""])
        out.insert(position, (name, _content(replacement[name]) + [""]))

    body_out = []
    for name, lines in out:
        if name is not None:
            body_out.append("## %s" % name)
        body_out += lines

    # --- front matter: the program's keys are rewritten in place; the owner's lines are left as typed.
    fresh_meta = {k: v for k, v in new["meta"].items() if k in PROGRAM_KEYS}
    front_out, seen = [], set()
    for line in front:
        key = line.split(":", 1)[0].strip() if ":" in line else None
        if key in ("max_chars", "omitted", "query", "candidates"):
            continue
        if key in PROGRAM_KEYS:
            if key in fresh_meta:
                front_out.append(_meta_line(key, fresh_meta[key]))
            seen.add(key)
        else:
            front_out.append(line)
    front_out += [_meta_line(k, v) for k, v in fresh_meta.items() if k not in seen]

    result = "\n".join(["---"] + front_out + ["---"] + body_out)
    if '"' in _body(serve(result)):
        result = re.sub(r"(?m)^quotes: .*$", "quotes: yes", result, count=1)
    return result if result.endswith("\n") else result + "\n"


# ---------------------------------------------------------------- command line

def _slurp(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def main(argv):
    if len(argv) < 2 or argv[1] not in ("lint", "json", "serve", "trim", "merge", "match"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    command, args = argv[1], argv[2:]
    if command == "match":
        if len(args) != 2:
            print('usage: whom.py match "STATEMENT" DATE', file=sys.stderr)
            return 2
        print(match_code(args[0], args[1]))
        return 0
    if command == "lint":
        whole_file = "--file" in args
        paths = [a for a in args if a != "--file"]
        failed = False
        for path in paths:
            problems = lint(_slurp(path), file=whole_file)
            print("%s: %s" % (path, "ok" if not problems else "%d problem(s)" % len(problems)))
            for problem in problems:
                print("  - " + problem)
            failed = failed or bool(problems)
        return 1 if failed or not paths else 0
    if command == "json":
        print(json.dumps(to_json(_slurp(args[0])), indent=2, ensure_ascii=False))
        return 0
    if command == "serve":
        sys.stdout.write(serve(_slurp(args[0])))
        return 0
    if command == "merge":
        if len(args) != 2:
            print("usage: whom.py merge FILE FRESH", file=sys.stderr)
            return 2
        sys.stdout.write(merge(_slurp(args[0]), _slurp(args[1])))
        return 0
    if command == "trim":
        if len(args) != 3 or args[1] != "--max-chars" or not args[2].isdigit():
            print("usage: whom.py trim FILE --max-chars N", file=sys.stderr)
            return 2
        sys.stdout.write(trim(_slurp(args[0]), int(args[2])))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
