#!/usr/bin/env python3
"""Reference reader for WHOM.md, version 0.2; it also reads 0.1. Standard library only.

    python3 whom.py lint [--file] FILE...     check records against the spec; with --file, check whole files
    python3 whom.py json FILE                 print the JSON view of a record
    python3 whom.py serve FILE                print the record a program may be handed: no private notes
    python3 whom.py trim FILE --max-chars N   print the record cut to fit N characters
    python3 whom.py merge FILE FRESH [--last-seen PATH]
                                              refresh a file with a newly produced record; PATH holds, as a
                                              JSON object, the person keys as the program last wrote them
    python3 whom.py match "STATEMENT" DATE    print a Mutual entry's match code

A file is the whole file its owner keeps, Private section included. A record
is what a program is handed: the four sections and nothing private.

This file is the executable form of SPEC.md. Where the two disagree, that is a
bug in one of them: please report it.
"""
import datetime
import hashlib
import json
import re
import sys

VERSIONS = ("0.1", "0.2")  # the versions a reader accepts, compared as text: 0.1 and 0.10 differ
VERSION = "0.2"  # what a new document says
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
LIST_KEYS = {"emails", "phones", "handles", "candidates", "omitted", "pinned"}
# Front-matter keys the format defines. Any other key in a file is the owner's own.
DEFINED_KEYS = ("whom", "owner", "as_of", "since", "fresh_until", "identity", "quotes", "name", "emails", "phones",
                "handles", "org", "title", "uid", "query", "candidates", "max_chars", "omitted", "purpose", "pinned",
                "private")
# Of those, the person keys: the ones that describe the person. One a file holds is the owner's.
PERSON_KEYS = ("name", "emails", "phones", "handles", "org", "title", "uid")
# The bookkeeping keys a program rewrites when it refreshes a file. `owner` is not one: a refresh never changes it.
PROGRAM_KEYS = ("whom", "as_of", "fresh_until", "identity", "quotes", "purpose")
HEADER_FLOOR = ("whom", "owner", "as_of", "identity", "quotes", "name", "query", "candidates", "private", "max_chars",
                "omitted")

DATE = r"\d{4}-\d{2}-\d{2}"
TAG = re.compile(r"\[([^\[\]]+?) (%s)\]" % DATE)
OPEN = re.compile(r"^(O\d+) (I will|They will): (.+?)(?: \(([^()]*)\))?$")
MUTUAL = re.compile(r"^(M\d+)(?: ([A-Za-z]+))? (%s): (.+)$" % DATE)
DATED = re.compile(r"^(%s)(?: (\d{2}:\d{2}))?: (.+)$" % DATE)
QUOTE_MARKS = '"\u201c\u201d'  # a straight or a curly double quotation mark, defined once
QUOTE = re.compile("[{0}]([^{0}]*)[{0}]".format(re.escape(QUOTE_MARKS)))
LABEL = re.compile(r"^([A-Z][A-Za-z]*(?: [A-Za-z]+){0,2}): (.+)$")
UNCONFIRMED = re.compile(r"\s*\(unconfirmed\)$")
LIST_LABEL = re.compile(r"^(.*\S) \(([a-z][a-z -]{0,19})\)$")  # `+1 555 0142 (mobile)`: a value and its label
LABELED_KEYS = ("emails", "phones", "handles")  # the list keys whose items may carry a label
PRIVATE_CHANGE = "Changed private notes"  # a change to the Private section is logged as these words and a period
PRIVATE_ENTRY = re.compile(r"^\s*changed\s+private\s+notes", re.IGNORECASE)  # what lint takes for an attempt at one
# A line Markdown shows as a heading: one to six `#` and then white space or the end of the line, however far
# the line is indented. A line that starts `##` with no space after is taken for one too, so a slip of the hand
# never puts the notes under it into a record.
HEADING = re.compile(r"^[ \t]*(?:#{1,6}(?=[ \t]|$)|##)")
UNDERLINE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")  # under a line of text, it makes that line a heading
LIST_ITEM = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])(?:[ \t]|$)")
OTHER_BULLET = re.compile(r"^[ \t]*(?:[*+]|\d+[.)])[ \t]")  # a list item Markdown accepts and this format does not
# The keys that open the front matter, in the order the format lists them. `private` is written after `quotes`.
NAMED = {name.lower() for name in SECTIONS} | {"private"}  # the names a heading must be written exactly to carry
# A line that is the word Private made to look like a heading, with emphasis or a colon. It starts no section.
STAND_IN = re.compile(r"^[ \t]*(?:[-*+][ \t]+)?[*_`~ \t]*private[*_`~ \t]*:?[*_`~ \t]*$", re.IGNORECASE)
HEADER_KEYS = ("whom", "owner", "as_of", "since", "fresh_until", "identity", "quotes")


class WhomError(ValueError):
    """The text is not a WHOM.md document at all (as opposed to a lint finding)."""


# ---------------------------------------------------------------- parsing

def _text(text):
    """A front-matter value as text: the quotes around it come off, and it is never a number or a truth value."""
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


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
    """Split "[a, "b, c", d]" on commas that are outside quotes. Every item is text.

    A quotation mark opens a quoted item only at the start of an item. Anywhere
    else it is text: `[o'brien@acme.example, pat@acme.example]` is two items.
    """
    items, current, quote = [], "", None
    for ch in text.strip()[1:-1]:
        if quote:
            current += ch
            if ch == quote:
                quote = None
        elif ch in "\"'" and not current.strip():
            quote = ch
            current += ch
        elif ch == ",":
            items.append(current)
            current = ""
        else:
            current += ch
    if current.strip():
        items.append(current)
    return [_text(i) for i in items]


def split_label(item):
    """Split a list item into (value, label): `dana@acme.example (work)` is the value with the label `work`.

    A label is a trailing ` (label)` in lowercase, at most 20 characters, as a
    contact card has it. The label is None when there is none.
    """
    match = LIST_LABEL.match(item)
    if match:
        return match.group(1), match.group(2)
    return item, None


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
            meta[key] = [_text(value)] if value else []
        elif key in PERSON_KEYS:
            meta[key] = _text(value)  # a person key is text: `uid: 007` is those three characters (SPEC section 3)
        else:
            meta[key] = _scalar(value)
    return meta


def _body(text):
    """Everything after the front matter, as one string."""
    try:
        return "\n".join(_split(text)[1])
    except WhomError:
        return ""


def _tag_run(text):
    """(where it starts, the tags) for the run of real source tags at the end of text, or None. A
    bracketed group that is not a [label date] tag is not one, and ends the run."""
    end = len(text.rstrip())
    start = end
    while True:
        match = re.search(r"\s*\[[^\[\]]+\]$", text[:start])
        if not match or not TAG.fullmatch(match.group(0).strip()):
            break
        start = match.start()
    return (start, text[start:end]) if start < end else None


def _split_sources(text):
    """Return (text without trailing source tags, [{label, date}, ...])."""
    run = _tag_run(text)
    if not run:
        return text.strip(), []
    sources = [{"label": label.strip(), "date": date} for label, date in TAG.findall(run[1])]
    return text[: run[0]].strip(), sources


def _quoted(body):
    """True when the body holds quoted text: a straight or a curly double quotation mark."""
    return any(mark in body for mark in QUOTE_MARKS)


def _same(text):
    """Text as it is compared: case and white space do not count."""
    return " ".join(text.lower().split())


def _heading_name(line):
    """The words of a heading line: without the `#` before them, and without the `#` Markdown lets close it."""
    return re.sub(r"[ \t]+#+[ \t]*$", "", line.strip().lstrip("#")).strip()


def _outline(body):
    """What each body line is: None for an ordinary line, else (kind, name) (SPEC section 2).

    The kinds are `title` (the first `# ` line, before any section), `section`
    (exactly `## ` and one of the four names), `owner` (any other line that
    Markdown shows as a heading, or that starts `##`), and `under` (the
    underline that makes the line above it a heading). Every `owner`
    heading starts a section of the owner's, whose lines no record holds. So
    a heading that is nearly right, like `### Private`, hides what is under
    it: the reader fails closed. An `owner` mark also holds the heading's
    words as written, which may be the name of one of the four sections.
    """
    marks, titled, started = [None] * len(body), False, False
    for n, line in enumerate(body):
        if line.startswith("## ") and line[3:].strip() in SECTIONS:
            marks[n], started = ("section", line[3:].strip()), True
        elif line.startswith("# ") and not titled and not started:
            marks[n], titled = ("title", line[2:].strip()), True
        elif HEADING.match(line):
            name = _heading_name(line)
            marks[n], started = ("owner", line.strip() if name in SECTIONS else name, name), True
        elif (UNDERLINE.match(line) and n and body[n - 1].strip() and marks[n - 1] is None
              and not LIST_ITEM.match(body[n - 1])):
            name = body[n - 1].strip()
            marks[n - 1], marks[n], started = ("owner", name + " " + line.strip() if name in SECTIONS else name, name), ("under", None), True
    return marks


def parse(text):
    """Parse a document into a plain dict. Raises WhomError if it has no usable shape.

    `sections` holds the four sections the format defines. Any other heading
    starts a section of the owner's: its name is listed in `private` and its
    content is not interpreted (`_outline`). `headings` lists the headings
    lint reports, each as (line, why): one that names a section of the format
    or Private and is not written exactly, and one that is not `## ` and a
    name inside one of the four sections, which it ends. A heading of the
    owner's inside a section of the owner's is theirs and is not listed.
    `stand_ins` lists the served lines that are the word Private and no
    heading. `bullets` lists the list items under a
    section that do not start with `- `, and `front` each front-matter line
    as (key, value as written); lint reports from them.
    """
    front, body = _split(text)
    record = {"meta": _front_matter(front), "title": None, "sections": {}, "order": [], "private": [], "notes": [],
              "headings": [], "bullets": [], "stand_ins": [],
              "front": [tuple(part.strip() for part in line.split(":", 1)) for line in front if ":" in line]}
    section, item, private = None, None, False
    for raw, mark in zip(body, _outline(body)):
        if mark and mark[0] == "title":
            record["title"] = mark[1]
            continue
        if mark and mark[0] == "under":
            continue
        if mark:
            inside = section if not private else None  # the served section this heading ends, if any
            section, private = mark[1], mark[0] == "owner"
            record["order"].append(section)
            if private:
                record["private"].append(section)
                exact = bool(re.match(r"## \S", raw))
                if mark[2].lower() in NAMED and not (exact and mark[2].lower() == "private"):
                    record["headings"].append((raw.strip(), "name"))
                elif inside and not exact:
                    record["headings"].append((raw.strip(), inside))
            else:
                record["sections"][section] = []
            item = None
            continue
        if private or not raw.strip():
            continue
        if STAND_IN.match(raw):
            record["stand_ins"].append(raw.strip())
        if raw.startswith("- ") and section:
            item = {"line": raw[2:].strip(), "sub": []}
            record["sections"][section].append(item)
        elif re.match(r"^\s+- ", raw) and item is not None:
            item["sub"].append(raw.strip()[2:].strip())
        else:
            if section and OTHER_BULLET.match(raw):
                record["bullets"].append((section, raw.strip()))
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

    a dated entry (`2026-12-03 10:00: Contract review call.`), a labeled line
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


# A change entry: a dated History entry whose text is one of five fixed sentences. The key is a person key, so
# `Set`, `Added` and `Removed` split one way only. In `Changed`, the old value ends at the first ` to `; an old value
# that holds ` to ` is written between backticks.
_KEY = "(?P<key>%s)" % "|".join(PERSON_KEYS)
CHANGE_FORMS = (
    ("changed", re.compile(r"^Changed %s from `(?P<old>.+?)` to (?P<new>.+)\.$" % _KEY)),
    ("changed", re.compile(r"^Changed %s from (?P<old>.+?) to (?P<new>.+)\.$" % _KEY)),
    ("set", re.compile(r"^Set %s to (?P<new>.+)\.$" % _KEY)),
    ("added", re.compile(r"^Added (?P<new>.+) to %s\.$" % _KEY)),
    ("removed", re.compile(r"^Removed (?P<old>.+) from %s\.$" % _KEY)),
)


def read_change(entry):
    """The change a History entry records, or None when the entry is not a change entry.

    Takes what `read_entry` returns. Gives `{"key", "kind", "old", "new"}`; `kind` is `changed`, `set`, `added`,
    `removed` or `private`. A value the form does not have is None; a Private change has no key and no values.
    The key is a person key. `old` and `new` are text, as the value of a person key is in the front matter
    (`uid: 12345` is five characters). The entry may be marked `unconfirmed` or dated after `as_of`; `changes`
    leaves those out.
    """
    if not entry or not entry["date"]:
        return None
    if entry["text"] == PRIVATE_CHANGE + ".":
        return {"key": None, "kind": "private", "old": None, "new": None}
    for kind, form in CHANGE_FORMS:
        match = form.match(entry["text"])
        if match:
            found = match.groupdict()
            return {"key": found["key"], "kind": kind, "old": found.get("old"), "new": found.get("new")}
    return None


def change_line(date, key, kind, old, new, source):
    """The History line for one change: `- DATE: Changed title from Founder to CEO. [source DATE]`.

    Values are written as given, label and all; one that is not text (a number from the front matter) is
    written as `str` gives it. Raises WhomError for a change that would not read back as given.
    """
    if kind == "private":
        return private_change_line(date, source)
    old = str(old) if kind in ("changed", "removed") and old is not None else None
    new = str(new) if kind in ("changed", "set", "added") and new is not None else None
    if kind == "changed":
        marked = "`%s`" % old if old and (" to " in old or old.startswith("`")) else old
        words = "Changed %s from %s to %s." % (key, marked, new)
    elif kind == "set":
        words = "Set %s to %s." % (key, new)
    elif kind == "added":
        words = "Added %s to %s." % (new, key)
    elif kind == "removed":
        words = "Removed %s from %s." % (old, key)
    else:
        raise WhomError("a change is changed, set, added, removed or private, not `%s`" % kind)
    line = "- %s: %s [%s %s]" % (date, words, source, date)
    wanted = {"key": key, "kind": kind, "old": old, "new": new}
    entry = read_entry({"line": line[2:], "sub": []})
    if read_change(entry) != wanted or entry["sources"] != [{"label": source, "date": date}]:
        raise WhomError("this change cannot be written as one History entry that reads back as given: %s" % words)
    return line


def private_change_line(date, source):
    """The History line for a change to the Private section. It says that the notes changed and nothing of what."""
    return "- %s: %s. [%s %s]" % (date, PRIVATE_CHANGE, source, date)


def changes(record, key, as_of=None):
    """The change entries for `key` in a parsed record, newest first. `key` None gives the Private changes.

    Each is what `read_change` gives, with the entry's `date` and `sources`. Newest is by date, then by place
    in the file: of two entries with one date, the higher one is the newer. A clock time never orders entries.
    This is the one order of the log: a refresh writes it and a size limit cuts it the same way. An entry
    marked `unconfirmed` is something to check, and one dated after `as_of` has not happened: neither is a
    change. `as_of` is the record's own unless one is given: a refresh reads the file's log up to the day of
    the refresh.
    """
    found, as_of = [], str(as_of or record["meta"].get("as_of") or "")
    for item in record["sections"].get("History", []):
        entry = read_entry(item)
        change = read_change(entry)
        if change and change["key"] == key and entry["confirmed"] and not (as_of and entry["date"] > as_of):
            found.append(dict(change, date=entry["date"], sources=entry["sources"]))
    return sorted(found, key=lambda change: change["date"], reverse=True)  # stable: file order within a date


def value_date(record, key, as_of=None):
    """The date the value of `key` dates from: its newest change entry, else `since`, else `as_of`."""
    found = changes(record, key, as_of)
    if found:
        return found[0]["date"]
    dated = record["meta"].get("since") or record["meta"].get("as_of")
    return str(dated) if dated else None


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


def _private(text, meta):
    """Whether the record made from this document says `private: yes` (SPEC section 3).

    It does when the Private section holds a line that is not blank, or when
    the document already says so. A mark once written stays: a wrong one costs
    little, and a lost one hides that the record is partial.

    The Private section runs from a heading that names Private to the next
    heading written exactly, `## ` and a name. The heading names Private in
    any capitals, at any level, with words or punctuation after the word:
    `### Private`, `## Private notes`, `## *Private*`. Every line in between
    that is not blank counts, a sub-heading too (`### Family`): `_outline`
    starts a section of the owner's there, and the notes under it are still
    private notes.
    """
    if meta.get("private") == "yes":
        return True
    body, inside = _split(text)[1], False
    for line, mark in zip(body, _outline(body)):
        named = bool(mark and mark[0] == "owner" and re.match(r"private\b", re.sub(r"^[\W_]+", "", mark[2]).lower()))
        if named or (mark and (mark[0] == "section" or (mark[0] == "owner" and re.match(r"## \S", line)))):
            inside = named
        elif inside and line.strip():
            return True
    return False


def _place_private(meta):
    """The front matter with `private: yes` in its one place: the line after `quotes` (SPEC section 3).

    A fixed place makes a record cut twice the same as one cut once. With no
    `quotes`, it follows the last of the keys that open the front matter.
    """
    rest = [(key, value) for key, value in meta.items() if key != "private"]
    keys = [key for key, _ in rest]
    at = keys.index("quotes") + 1 if "quotes" in keys else max([keys.index(k) + 1 for k in HEADER_KEYS if k in keys], default=0)
    return dict(rest[:at] + [("private", "yes")] + rest[at:])


def _mistyped_pin(meta):
    """The front-matter keys that are `pinned` in other capitals. One pins nothing, though its owner meant it to."""
    return [key for key in meta if key != "pinned" and key.lower() == "pinned"]


def _is_date(text):
    """True for a day of the calendar written YYYY-MM-DD. `2026-13-45` has the shape and is no day."""
    text = str(text)
    try:
        return bool(re.fullmatch(DATE, text)) and bool(datetime.date(int(text[:4]), int(text[5:7]), int(text[8:])))
    except ValueError:
        return False


def _private_leak(item):
    """Whether a History item tries to be a private change entry and is not exactly one (SPEC section 11.1).

    It begins with the words `changed private notes` in any capitals and
    spacing, with a date before them or none, whatever white space follows
    the date's colon. And it is not the entry itself: it has no date, or it
    holds something besides the sentence and one-word source labels (more
    text, a line under it, a label of several words). Any of those may carry
    what the private notes say, so lint reports the item and no record
    holds it (`_without_leaks`).
    """
    entry = read_entry(item)
    words = re.sub(r"^%s(?: \d{2}:\d{2})?:\s*" % DATE, "", _claim(item["line"])[0])
    return bool(PRIVATE_ENTRY.match(words) and (
        not entry["date"] or entry["text"] != PRIVATE_CHANGE + "." or item["sub"]
        or any(len(source["label"].split()) != 1 for source in entry["sources"])))


def _without_leaks(record):
    """Drop from a parsed document every History item `_private_leak` finds. A section left empty goes too."""
    history = record["sections"].get("History")
    if history:
        record["sections"]["History"] = [item for item in history if not _private_leak(item)]
        if not record["sections"]["History"]:
            del record["sections"]["History"]
    return record


def _new_in_0_2(meta, private):
    """What a record holds that a 0.1 record may not (SPEC section 3). An empty list when there is nothing.

    `meta` is the record's front matter, and `private` whether it holds
    `private`. The things are `since`, `pinned`, `private` and a labeled
    item in `emails`, `phones` or `handles`.
    """
    found = ["`%s`" % key for key in ("since", "pinned") if key in meta] + (["`private`"] if private else [])
    if any(split_label(str(item))[1] for key in LABELED_KEYS for item in meta.get(key) or []):
        found.append("a labeled list item")
    return found


def _record_version(version, meta, private):
    """The version a record says, given the version of the document it was made from (SPEC section 3).

    A record that holds something a 0.1 record may not (`_new_in_0_2`) says
    0.2. Any other record keeps the document's version.
    """
    return "0.2" if _new_in_0_2(meta, private) and str(version) == "0.1" else version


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

    if str(meta.get("whom")) not in VERSIONS:
        say("front matter: `whom` must be %s" % " or ".join(VERSIONS))
    for key in ("owner", "as_of", "identity", "quotes"):
        if key not in meta or meta[key] == "":
            say("front matter: `%s` is required" % key)
    for key in ("as_of", "since", "fresh_until"):
        if meta.get(key) and not _is_date(meta[key]):
            say("front matter: `%s` must be a date, YYYY-MM-DD" % key)
    if _is_date(meta.get("since")) and _is_date(meta.get("as_of")) and str(meta["since"]) > str(meta["as_of"]):
        say("front matter: `since` is later than `as_of`; the values are known from a date on or before it")
    for key in _mistyped_pin(meta):
        say("front matter: `%s` is not `pinned`; the key is written in lower case, and this one pins nothing" % key)
    written = [key for key, _ in record["front"]]
    for key in sorted(set(written), key=written.index):
        if written.count(key) > 1:
            say("front matter: `%s` is there %d times; a key is written once" % (key, written.count(key)))
    for key, value in record["front"]:
        if key in LIST_KEYS and value.startswith("[") and not value.endswith("]"):
            say("front matter: `%s` opens a list with `[` and does not close it with `]`" % key)
        elif key in LIST_KEYS and "," in value and value[0] not in "[\"'":
            say("front matter: `%s` holds a comma and no brackets; a list is written `[a, b]`" % key)
    if meta.get("identity") and meta["identity"] not in IDENTITY:
        say("front matter: `identity` must be one of %s" % ", ".join(sorted(IDENTITY)))
    if meta.get("quotes", "") != "" and meta["quotes"] not in QUOTES:
        say("front matter: `quotes` must be no or yes")
    if "private" in meta and meta["private"] != "yes":
        say("front matter: `private` must be yes, or left out")
    for key in meta.get("pinned") or []:
        if str(key).strip().lower() not in PERSON_KEYS:  # in any capitals, as a refresh reads a pin
            say("front matter: `pinned` lists `%s`, which is not a person key (%s)" % (key, ", ".join(PERSON_KEYS)))
    if not record["title"]:
        say("the body must start with a `# ` title")
    for line, why in record["headings"]:
        if why == "name":
            say("the heading `%s` names a section and is not written exactly, as `## Name`. What is under it is kept "
                "out of every record; write `## Private` for private notes" % " ".join(line.split()))
        else:
            say("the heading `%s` ends the %s section: what follows it is not served. Only `## ` and a name starts "
                "a section" % (" ".join(line.split()), why))
    for line in record["stand_ins"]:
        say("the line `%s` is not a heading, so what follows it is served. Private notes go under `## Private`" % line)
    for section, line in record["bullets"]:
        say("%s: a list item starts with `- `; `%s` starts another way and is not read" % (section, line[:20]))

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
        newer = _new_in_0_2(meta, "private" in meta)
        if str(meta.get("whom")) == "0.1" and newer:
            say("front matter: a 0.1 record may not hold %s; a record that does says `whom: 0.2`" % ", ".join(newer))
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
    for n, item in enumerate(record["sections"].get("History", []), 1):
        entry = read_entry(item)
        # A change to the Private section is logged as that sentence alone: nothing of the notes goes with it.
        if _private_leak(item):
            say("History line %d: an entry for a change to the private notes reads `%s.`, has one-word source "
                "labels and holds nothing else" % (n, PRIVATE_CHANGE))
        if read_change(entry) and meta.get("as_of") and entry["date"] > str(meta["as_of"]):
            say("History line %d: a change entry is dated after `as_of`; a change is logged once it is made" % n)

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
        if entry["due"] and not _is_date(entry["due"]):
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
    if meta.get("quotes") == "no" and _quoted(_body(handed)):
        say("`quotes` is no, but there is quoted text; set `quotes: yes` or remove the quotes")
    # A header with every section left out is the floor: it may exceed a size limit too small to hold it.
    if isinstance(meta.get("max_chars"), int) and len(text) > meta["max_chars"] and record["sections"]:
        say("the record is %d characters, over its stated max_chars of %d" % (len(text), meta["max_chars"]))
    return problems


# ---------------------------------------------------------------- JSON view

def to_json(text):
    """The JSON view of a record. Holds everything the format defines, and nothing private."""
    record = _without_leaks(parse(text))  # the view of a file is the view of the record made from it
    meta, sections = record["meta"], record["sections"]
    private = _private(text, meta)
    out = {
        "whom": str(_record_version(meta.get("whom"), meta, private)),
        "owner": meta.get("owner"),
        "as_of": meta.get("as_of"),
        "identity": meta.get("identity"),
        "quotes": meta.get("quotes"),
        "person": {k: meta[k] for k in PERSON_KEYS if k in meta},
    }
    # The values without their labels, so a consumer that matches an address still finds it. The labels go apart,
    # one map for each list: an address may be an email with one label and a handle with another.
    labels = {}
    for key in [k for k in LABELED_KEYS if k in out["person"]]:
        pairs = [split_label(item) for item in out["person"][key]]
        out["person"][key] = [value for value, _ in pairs]
        if any(label for _, label in pairs):
            labels[key] = {value: label for value, label in pairs if label}
    if labels:
        out["person"]["labels"] = labels
    for key in ("since", "fresh_until", "query", "candidates", "max_chars", "omitted", "purpose", "pinned"):
        if key in meta:
            out[key] = meta[key]
    if private:
        out["private"] = True
    if meta.get("identity") not in KNOWN:
        return out
    out["who"] = [read_who(i) for i in sections.get("Who", [])]
    out["history"] = [read_entry(i) for i in sections.get("History", [])]
    for entry in out["history"]:
        change = read_change(entry)
        if change:
            entry["change"] = change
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

def _list_item(item):
    """A list item as it is written (SPEC section 3): between quotation marks when it needs them.

    The mark is `"`, or `'` for an item that holds a `"` and no `'`, so the
    item reads back whole. One that holds both marks and a comma has no
    way to be written as one item: WhomError, and not a list that reads back
    split in two.
    """
    if not re.search(r"[,<>\[\]:]|^[+@\"']", item):
        return item
    if '"' in item and "'" in item and "," in item:
        raise WhomError("a list item that holds both quotation marks and a comma cannot be written: %s" % item)
    mark = "'" if '"' in item and "'" not in item else '"'
    return mark + item + mark


def _meta_line(key, value):
    if isinstance(value, bool):
        value = "true" if value else "false"
    elif isinstance(value, list):
        value = "[" + ", ".join(_list_item(v) for v in value) + "]"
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
    items are left behind. When the Private section holds anything, or the
    text already says `private: yes`, the record says `private: yes`, so a
    consumer knows it is partial. A History entry that tries to log a change to
    the private notes and holds more than the bare sentence is left behind too
    (`_private_leak`): the file keeps it and lint reports it there. It keeps
    the document's version, unless it holds something a 0.1 record may not;
    then it says 0.2 (`_record_version`).
    """
    record = _without_leaks(parse(text))
    private = _private(text, record["meta"])
    record["meta"] = {k: v for k, v in record["meta"].items() if k in DEFINED_KEYS}
    record["meta"].pop("private", None)  # written only as `yes`, and in one place
    if private:
        record["meta"] = _place_private(record["meta"])
    if "whom" in record["meta"]:
        record["meta"]["whom"] = _record_version(record["meta"]["whom"], record["meta"], private)
    if record["meta"].get("identity") in KNOWN:
        record["notes"] = []
    return _render(record)


# ---------------------------------------------------------------- size limit

def trim(text, max_chars):
    """Cut a record to at most `max_chars` characters, least important first.

    The order is fixed by the spec so two producers trim the same way. Whatever
    is dropped whole is named in `omitted`, so a reader can tell "left out"
    from "nothing known". Private content is removed first: trimming is for
    records about to be handed to a program. The record keeps the version of
    the text it was cut from, unless what is left needs 0.2 (`_record_version`).
    """
    version = parse(text)["meta"].get("whom")  # serve may have raised it; the floor can drop the reason why
    record = parse(serve(text))
    meta, sections = record["meta"], record["sections"]
    meta["max_chars"] = max_chars
    omitted = list(meta.get("omitted") or [])
    had_quotes = _quoted(_body(_render(record)))
    as_of = str(meta.get("as_of") or "")

    def fits():
        if omitted:
            meta["omitted"] = omitted
        if had_quotes and not _quoted(_body(_render(record))):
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
        # One log entry at a time until the record fits or the log is gone: the change entries, oldest first,
        # then the interaction entries, oldest first. Oldest is by date; of two on one date, the lower in the
        # file is the older. A clock time never orders entries.
        while not fits():
            log = [(read_change(entry) is None, entry["date"], -n) for n, entry in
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
    if "whom" in meta:
        meta["whom"] = _record_version(version, meta, meta.get("private") == "yes")
    return _render(record)


# ---------------------------------------------------------------- keeping a file

def _segments(body):
    """Split body lines into [[name or None, lines, heading lines], ...], keeping every line.

    The headings are told as `parse` tells them (`_outline`). A heading is one
    line, or two when it is a line of text and its underline.
    """
    segments = [[None, [], []]]
    for line, mark in zip(body, _outline(body)):
        if mark and mark[0] in ("section", "owner"):
            segments.append([mark[1], [], [line]])
        elif mark and mark[0] == "under":
            segments[-1][2].append(line)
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


def _difference(key, held, fresh):
    """What a refresh reports, for a pinned person key, when the fresh value differs from the one the file holds.

    None when it does not differ. A list key differs when the fresh record
    lists a value the file does not. Items are compared by value: a label,
    case and white space do not count.
    """
    if key in LIST_KEYS:
        held, fresh = [value if isinstance(value, list) else [value] for value in (held, fresh)]
        listed, extra = {_same(split_label(str(item))[0]) for item in held}, []
        for item in fresh:
            value = _same(split_label(str(item))[0])
            if value and value not in listed:
                listed.add(value)
                extra.append(str(item))
        return "%s may also include %s" % (key, ", ".join(extra)) if extra else None
    held, fresh = [", ".join(map(str, value)) if isinstance(value, list) else str(value) for value in (held, fresh)]
    return None if _same(held) == _same(fresh) else "%s may now be %s" % (key, fresh)


def _blank(value):
    """True when a front-matter key has no value."""
    return value in (None, "", [])


def _items_of(value):
    """The value of a list key as a list of text items."""
    if _blank(value):
        return []
    return [str(item) for item in (value if isinstance(value, list) else [value])]


def _item(item):
    """A list item as it is compared: by its value. A label, case and white space do not count."""
    return _same(split_label(str(item))[0])


def _logged(date, key, kind, old, new, sources):
    """The change entry `merge` writes: `change_line`, with every source tag given. Raises WhomError as it does.

    It has a date and never a time: the refresh saw no clock, and a time does not order the log.
    """
    line = change_line(date, key, kind, old, new, sources[0]["label"])
    return line[: _tag_run(line)[0]] + " " + " ".join("[%s %s]" % (source["label"], source["date"]) for source in sources)


def _evidence_for(change):
    """Whether a change entry in a fresh record is dated evidence. One whose source is `owner` is not: only the
    refresh writes that label, for an edit it found in the file, so a fresh record cannot pass as the owner."""
    return not any(source["label"].strip().lower() == "owner" for source in change["sources"])


def _seen(seen, held):
    """A last-seen value as text. A number stands for the text the file holds when that text reads as the number
    (JSON gives `7` for a `uid` of `007`), so a value that only lost its form is not taken for an edit."""
    if isinstance(seen, bool):
        return "true" if seen else "false"
    if isinstance(seen, (int, float)):
        try:
            if float(str(held)) == seen:
                return str(held)
        except ValueError:
            pass
    return str(seen)


def _last_named(found):
    """{item: its newest change} for the change entries of a list key, as `changes` gives them, newest first.

    An item's newest change is `added` when the entry gave the item to the list and `removed` when it took it out.
    """
    last = {}
    for change in reversed(found):  # oldest first, so the newest is the one that stays
        if change["old"] is not None:
            last[_item(change["old"])] = dict(change, kind="removed")
        if change["new"] is not None:
            last[_item(change["new"])] = dict(change, kind="added")
    return last


def _refresh_value(key, record, held, offered, evidence, known, seen, today):
    """One single-value person key at a refresh (SPEC section 11.3). Returns (the value to write, entries).

    The value is None when the key stays as it is. `entries` are the change entries to add to the log, newest
    first. `record` is the parsed file, `held` and `offered` the file's and the fresh record's values, `evidence`
    the fresh record's change entries for the key, and `seen` the value the program last wrote, if `known`.
    """
    held = "" if _blank(held) else str(held)
    log, dated, entries = changes(record, key, today), value_date(record, key, today), []
    removed = bool(log) and log[0]["kind"] == "removed"
    owner, refresh = [{"label": "owner", "date": today}], [{"label": "refresh", "date": today}]
    # The owner's edit is logged first. What was last written is the newest change entry's value; a key with
    # no change entry has the last-seen value, and with neither the file's value is its baseline.
    last = (log[0]["new"] or "") if log else ("" if _blank(seen) else _seen(seen, held)) if known else held
    if _same(last) != _same(held):
        kind = "removed" if not held else "changed" if last else "set"
        entries = [_logged(today, key, kind, last, held, owner)]
        dated, removed = today, not held
    if _blank(offered):
        return None, entries  # a fresh record that lacks the key never removes it
    offered = str(offered)
    if _same(offered) == _same(held):
        return None, entries
    # The fresh value is dated when the fresh record's newest change entry for the key gives that value.
    proof = evidence[0] if evidence and evidence[0]["new"] is not None and _same(evidence[0]["new"]) == _same(offered) else None
    proof = proof if proof and _evidence_for(proof) else None
    empty = not held and not removed  # a key that has no value, and that nobody cleared
    if proof and (empty or not dated or proof["date"] > dated):
        kind = "changed" if held else "set"
        written = _logged(proof["date"], key, kind, held, offered, proof["sources"] or refresh)
        return offered, [written] + entries
    if not proof and empty:  # an undated value fills a blank
        return offered, [_logged(today, key, "set", None, offered, refresh)] + entries
    return None, entries


def _refresh_list(key, record, held, offered, evidence, known, seen, today, undated=True):
    """One list person key at a refresh (SPEC section 11.3). Returns (the list to write, entries), as `_refresh_value`.

    A list only gains items from a fresh record. An item the owner took out comes back only with evidence dated
    after the `Removed` entry. `undated` is False for a fresh record that is only probably this person: its
    undated items are not added.
    """
    log = changes(record, key, today)
    value, entries, last = _items_of(held), [], _last_named(log)
    listed = {_item(item): item for item in value}
    owner, refresh = [{"label": "owner", "date": today}], [{"label": "refresh", "date": today}]
    if known:  # the owner's edits: what the list holds now against what the program last wrote
        seen = [] if _blank(seen) else seen if isinstance(seen, list) else [seen]
        was = {}
        for item in reversed(seen):
            # A number stands for the item the file holds that reads as that number (`_seen`).
            text = next((_seen(item, held_item) for held_item in value if _seen(item, held_item) == held_item), _seen(item, ""))
            was[_item(text)] = text
        for item in value:
            if _item(item) not in was and last.get(_item(item), {}).get("kind") != "added":
                entries.insert(0, _logged(today, key, "added", None, item, owner))
                last[_item(item)] = {"kind": "added", "date": today}
        for name, item in reversed(list(was.items())):
            if name not in listed and last.get(name, {}).get("kind") != "removed":
                entries.insert(0, _logged(today, key, "removed", item, None, owner))
                last[name] = {"kind": "removed", "date": today}
    found, gained = _last_named(evidence), False
    for item in _items_of(offered):
        name = _item(item)
        if not name or name in listed:
            continue
        gone = last[name] if last.get(name, {}).get("kind") == "removed" else None
        proof = found[name] if found.get(name, {}).get("kind") == "added" and _evidence_for(found[name]) else None
        if proof and (not gone or proof["date"] > gone["date"]):
            entries.insert(0, _logged(proof["date"], key, "added", None, item, proof["sources"] or refresh))
        elif not proof and not gone and undated:  # undated: it adds, and never adds back
            entries.insert(0, _logged(today, key, "added", None, item, refresh))
        else:
            continue
        listed[name] = item
        value.append(item)
        gained = True
    return (value if gained else None), entries


def merge(file, fresh, last_seen=None):
    """Refresh a file with a newly produced record.

    The owner's content comes back exactly as written: Who lines, Open lines
    without `unconfirmed`, every Mutual entry, labeled History lines without
    `(unconfirmed)`, private sections, `owner`, `pinned`, their own
    front-matter keys, and loose text. The log (dated History entries up to
    the fresh record's date) is only ever added to. The program's content is
    replaced: the bookkeeping keys, summary lines and scheduled entries in
    History, and every line marked `unconfirmed` in History and Open.

    A person key (`name`, `emails`, `phones`, `handles`, `org`, `title`,
    `uid`) follows the newest dated evidence (SPEC section 11.3):

    - A key listed in `pinned` never changes. A fresh value that differs is
      reported on a `Changed:` line in History, marked `unconfirmed`.
    - A value the owner typed over is logged first, with the source `owner`
      and the date of the refresh. The program finds the edit only when it
      knows what was last written: the newest change entry of a single-value
      key says so, and `last_seen` maps a person key to the value the
      program last wrote, for a key with no change entry and for a list.
    - A change entry in the fresh record's History is dated evidence, unless
      its source is `owner`, and is nothing else: it is never copied. The
      file's own change entries count up to the day of the refresh, whatever
      its `as_of` says. Evidence dated later than the key's
      value (`value_date`) replaces the value, and the entry written holds
      the value the file had.
    - A fresh value with no such entry is undated. It only fills a key that
      has no value, and never one the owner cleared.
    - A fresh record that lacks a key never removes it. A list only gains
      items, and from a record whose identity is `probable` only the items
      with dated evidence.
    - `whom` is the higher of the two versions, and a file without `since`
      gains it: the file's `as_of` before the refresh.

    Every change to a person key adds a change entry to the log, so the value
    a key had before is never lost.

    One of the owner's lines is rewritten, and only as its mark asks: an Open
    line marked `done` or `dropped` is filed under History.

    Raises WhomError, and changes nothing, when the fresh record is not for
    this file: its `owner` is not the file's, or both give a `uid` and the
    two differ. It does the same when `pinned` lists something that is not a
    person key, since the owner meant to pin a key and the program cannot
    tell which. The result has the file's line endings and its byte-order
    mark.
    """
    new, old = parse(fresh), parse(file)  # parse(file) raises if the file is not a WHOM.md document at all
    owners = [_same(str(record["meta"].get("owner") or "")) for record in (old, new)]
    if owners[0] != owners[1]:
        raise WhomError("the fresh record's `owner` (%s) is not the file's (%s): a file is refreshed with a record "
                        "made for its owner" % (new["meta"].get("owner") or "none", old["meta"].get("owner") or "none"))
    uids = [str(record["meta"]["uid"]) for record in (old, new) if not _blank(record["meta"].get("uid"))]
    if len(uids) == 2 and _same(uids[0]) != _same(uids[1]):
        raise WhomError("the fresh record's `uid` (%s) is not the file's (%s): the record is about someone else"
                        % (uids[1], uids[0]))
    # The file's own bytes around the text: a byte-order mark, blank lines before the front matter, CRLF endings.
    lead = re.match(r"\ufeff?(?:[ \t]*\r?\n)*", file).group(0)
    ending = "\r\n" if re.match(r"[^\n]*\r\n", file[len(lead):]) else "\n"
    if new["meta"].get("identity") not in KNOWN:
        return file  # the producer no longer recognizes the person; the owner's file stands
    today, before = str(new["meta"].get("as_of") or ""), str(old["meta"].get("as_of") or "")
    if not re.fullmatch(DATE, today) or (re.fullmatch(DATE, before) and today < before):
        return file  # the fresh record's date is what tells the log from what is scheduled
    front, body = _split(file)
    fresh_sections = {name: _content(lines) for name, lines, _ in _segments(_split(fresh)[1]) if name in SECTIONS}
    segments = _segments(body)
    by_name = {name: lines for name, lines, _ in segments if name in SECTIONS}

    def has_items(name):
        return any(line.startswith("- ") for line in by_name.get(name, []))

    # --- The person keys: each follows the newest dated evidence, and every change is logged (SPEC section 11.3).
    pinned = {str(key).strip().lower() for key in old["meta"].get("pinned") or []}  # `Title` pins title
    if _mistyped_pin(old["meta"]):
        raise WhomError("the file writes `pinned` as `%s`, which pins nothing. Nothing is refreshed until the key is "
                        "written in lower case" % _mistyped_pin(old["meta"])[0])
    wrong = [str(key) for key in old["meta"].get("pinned") or [] if str(key).strip().lower() not in PERSON_KEYS]
    if wrong:
        raise WhomError("the file's `pinned` lists `%s`, which is not a person key (%s). Nothing is refreshed until "
                        "it names the key the owner meant to pin" % ("`, `".join(wrong), ", ".join(PERSON_KEYS)))
    sure = new["meta"].get("identity") == "confirmed"  # a record that is only probably this person adds no undated item
    values, changed, change_entries = {}, [], []
    for key in PERSON_KEYS:
        held, offered = old["meta"].get(key), new["meta"].get(key)
        report = key in pinned  # a pinned key never changes: what the program found is reported
        if not report:
            try:
                given = (key, old, held, offered, changes(new, key), key in (last_seen or {}), (last_seen or {}).get(key), today)
                value, entries = _refresh_list(*given, undated=sure) if key in LIST_KEYS else _refresh_value(*given)
                if value is not None:
                    _meta_line(key, value)  # raises for a list that cannot be written
            except WhomError:
                report = True  # a change that cannot be logged is not made
            else:
                change_entries += entries
                if value is not None:
                    values[key] = value
        if report and not _blank(offered):
            words = _difference(key, held if not _blank(held) else [] if key in LIST_KEYS else "", offered)
            if words:
                # No double quote: the line must not turn a file without quotes into one with them.
                words = re.sub("[%s]" % QUOTE_MARKS, "'", words).rstrip(".")
                changed.append("- Changed: %s. (unconfirmed) [refresh %s]" % (words, today))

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
            tags = _tag_run(first)
            filed += ["- %s: %s%s" % (FILED[entry["by"], entry["state"]], entry["text"],
                                       " " + tags[1].strip() if tags else "")] + rest
            settled.add(_same(entry["text"]))
            continue
        if entry is not None and not entry["confirmed"]:
            continue  # the program's: replaced by what it finds now
        owners_open += [first] + rest
        if entry is not None:
            settled.add(_same(entry["text"]))
            used.append(int(entry["id"][1:]))

    # --- History, the file's lines: the log and the owner's labeled lines stay.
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
    summary, suggested, added = [], [], []
    for first, rest in _items(fresh_sections.get("History", [])):
        entry = _read(first, read_entry)
        if entry is None:
            continue
        key = (entry["date"], entry["time"], _same(entry["text"]))
        if entry["date"]:
            if read_change(entry):
                continue  # a change entry in a fresh record is evidence, read above. It is never copied
            if key not in logged:
                added.append((entry, [first] + rest))
                logged.add(key)
        elif not entry["label"]:
            summary += [first] + rest
        elif not entry["confirmed"]:
            suggested += [first] + rest  # a labeled line without the mark would pass for the owner's
    # The one order of the log: by date, then by place, the higher line being the newer. A clock time never
    # orders entries. What is new goes above what the file has for its date, the change entries written now first.
    dated = [(_read(line, read_entry), [line]) for line in change_entries] + added + dated
    dated.sort(key=lambda pair: pair[0]["date"], reverse=True)  # stable
    history = loose + summary + suggested + changed + labelled + filed + [line for _, lines in dated for line in lines]

    # --- Open, the fresh lines: only what is new, and only marked unconfirmed.
    o_number, found = max(used, default=0), []
    for first, rest in _items(fresh_sections.get("Open", [])):
        entry = _read(first, read_open)
        if entry is None or entry["state"] != "open":
            continue  # a program does not settle a promise on the owner's behalf
        entry["confirmed"] = False  # nor confirm one: a line the fresh record does not mark is written with the mark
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

    out, placed = [], set()  # (name, lines, heading lines)
    for name, lines, heading in segments:
        if name is None:
            out.append((None, lines, []))
        elif name not in SECTIONS:
            out.append((name, lines, heading))  # private: exactly as written
        elif name == "Who" and has_items("Who"):
            out.append((name, lines, ["## Who"]))
            placed.add(name)
        elif replacement.get(name):
            out.append((name, _content(replacement[name]) + [""], ["## %s" % name]))
            placed.add(name)
        # else: a section with nothing in it now is removed
    for name in SECTIONS:
        if name in placed or not replacement.get(name):
            continue
        later = SECTIONS[SECTIONS.index(name) + 1:]
        position = next((i for i, (n, _, _) in enumerate(out) if n in later), None)
        if position is None:
            last = [i for i, (n, _, _) in enumerate(out) if n in SECTIONS]
            # After the last section of the format; with none yet, before the first private section.
            position = last[-1] + 1 if last else next((i for i, (n, _, _) in enumerate(out) if n is not None), len(out))
        if position > 0 and out[position - 1][1] and out[position - 1][1][-1].strip():
            out[position - 1] = (out[position - 1][0], out[position - 1][1] + [""], out[position - 1][2])
        out.insert(position, (name, _content(replacement[name]) + [""], ["## %s" % name]))

    body_out = []
    for name, lines, heading in out:
        body_out += heading + lines

    # --- front matter: the program writes the bookkeeping keys and the person keys that changed above.
    # Every other line is left as typed: `owner`, `pinned`, a person key that did not change, the owner's own keys.
    fresh_meta = {k: v for k, v in new["meta"].items() if k in PROGRAM_KEYS}
    stated = [str(record["meta"]["whom"]) for record in (old, new) if not _blank(record["meta"].get("whom"))]
    if stated:  # the higher of the two versions
        fresh_meta["whom"] = max(stated, key=lambda version: VERSIONS.index(version) if version in VERSIONS else -1)
    fresh_meta.update(values)
    if _blank(old["meta"].get("since")) and re.fullmatch(DATE, before):
        fresh_meta["since"] = before  # the date the file's values were known from, before this refresh moves `as_of`
    front_out, seen = [], set()
    for line in front:
        key = line.split(":", 1)[0].strip() if ":" in line else None
        if key in ("max_chars", "omitted", "query", "candidates"):
            continue
        if key in PROGRAM_KEYS or key in fresh_meta:
            if key in fresh_meta:
                front_out.append(_meta_line(key, fresh_meta[key]))
            seen.add(key)
        else:
            front_out.append(line)
    if "since" in fresh_meta and "since" not in seen and "as_of" in seen:
        at = next(i for i, line in enumerate(front_out) if line.startswith("as_of:"))
        front_out.insert(at + 1, _meta_line("since", fresh_meta["since"]))
        seen.add("since")
    # A key the file lacked goes with its kind, never after the owner's own keys: a person key among the person
    # keys, in the order the format lists them, and a bookkeeping key after the keys that open the front matter.
    for key, value in fresh_meta.items():
        if key in seen:
            continue
        keys = [line.split(":", 1)[0].strip() if ":" in line else None for line in front_out]
        if key in PERSON_KEYS:
            order = PERSON_KEYS.index(key)
            before = [i for i, k in enumerate(keys) if k in PERSON_KEYS and PERSON_KEYS.index(k) < order]
            after = [i for i, k in enumerate(keys) if k in PERSON_KEYS and PERSON_KEYS.index(k) > order]
            defined = [i for i, k in enumerate(keys) if k in DEFINED_KEYS]
            at = before[-1] + 1 if before else after[0] if after else defined[-1] + 1 if defined else len(keys)
        else:
            opening = [i for i, k in enumerate(keys) if k in HEADER_KEYS or k == "purpose"]
            at = opening[-1] + 1 if opening else 0
        front_out.insert(at, _meta_line(key, value))

    result = "\n".join(["---"] + front_out + ["---"] + body_out)
    if _quoted(_body(serve(result))):
        result = re.sub(r"(?m)^quotes: .*$", "quotes: yes", result, count=1)
    # A file that holds what a 0.1 record may not (`since`, `pinned`, a label, private notes) says 0.2.
    meta = _front_matter(front_out)
    if "whom" in meta and _record_version(meta["whom"], meta, _private(result, meta)) != str(meta["whom"]):
        result = re.sub(r"(?m)^whom: .*$", "whom: 0.2", result, count=1)
    result = result if result.endswith("\n") else result + "\n"
    return lead + (result if ending == "\n" else result.replace("\n", ending))


# ---------------------------------------------------------------- command line

def _slurp(path, as_written=False):
    """The text of a file. `as_written` keeps its line endings, for a file that `merge` writes back."""
    with open(path, encoding="utf-8", newline="" if as_written else None) as handle:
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
        last_seen = None
        if "--last-seen" in args:
            at = args.index("--last-seen")
            try:
                last_seen = json.loads(_slurp(args[at + 1])) if at + 1 < len(args) else None
            except (OSError, ValueError):
                last_seen = None  # no such file, or not JSON
            if not isinstance(last_seen, dict):
                print("usage: whom.py merge FILE FRESH [--last-seen PATH]; PATH names a file that holds a JSON object",
                      file=sys.stderr)
                return 2
            args = args[:at] + args[at + 2:]
        if len(args) != 2:
            print("usage: whom.py merge FILE FRESH [--last-seen PATH]", file=sys.stderr)
            return 2
        try:
            merged = merge(_slurp(args[0], as_written=True), _slurp(args[1]), last_seen)
        except WhomError as refusal:
            print("whom.py merge: %s" % refusal, file=sys.stderr)  # nothing is written: the file stands
            return 1
        sys.stdout.write(merged)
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
