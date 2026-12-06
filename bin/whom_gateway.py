"""whom_gateway.py — the one module that opens a WHOM file or a people file.

Every program that wants a person's file asks here and says which tool it is. The owner gives each
tool one of three levels in `<config dir>/whom-access.json`:

  none     nothing
  record   the record made from the file (`whom_md.serve`): no line of the Private section
  file     the file, byte for byte

A WHOM file is `<whom dir>/<slug>.whom.md`; a people file not yet converted is
`<people dir>/<slug>.md`. When a person has both, the WHOM file answers and the people file is not
read.

Who is asking is the `caller` argument and nothing else. The command takes it from `--as`; this
module never reads the environment to decide it. A caller that is not named, or whose name is not
a tool name, is unidentified and gets nothing.

Lookup of a level: the exact name; else `job:*` for a job name (`job:<name>`); else none. Exo
(`exo`) has `file` unless the owner sets another level for it. A settings file that cannot be read
as settings gives every caller, Exo included, nothing.

Every call that asks for a person appends one line to `<store>/whom-access.jsonl` (mode 600):
`at`, `tool`, `op`, `person`, `level`, `refused`. `level` is the level of what was returned. A call
whose line cannot be written is refused. Nothing here prints or records content: not a line of a
file, not a path. A message names the op, and no more.

A file is found by its slug, or by an address its front matter lists. An address that two WHOM
files list finds neither: every call refuses it (WHY_SEVERAL) and names both by slug to the
program that asks. A WHOM file whose front matter cannot be read is still found, by its slug and
by an address in the lines above its title: it is handed out whole to a caller at `file` and
nothing else is done with it (WHY_INVALID), and no new file is ever made beside it under its name.
`headers` leaves such a file out, as it does a people file whose front matter cannot be followed;
`withheld` names them, so that a reader that guards on front matter can tell "unknown" from
"absent". `header --field KEY --every`, for a caller at `file` only, answers with the key's value
from every file of the person, a people file that a WHOM file shadows included, and refuses the
whole answer when one of those files cannot be followed: a gate must not be blind to a people
file's `status` once the person has a WHOM file, which never carries one.

A write goes through the reader's merge, so a value it replaces stays in the History log, and a
people file is never written by it. Exo and a fleet job (`job:<name>`) are trusted writers,
whatever level the owner gave them: their record is merged as the record it is, its lines
confirmed. For a person with no file it is not written as sent: the file is a baseline, rendered
again by the reader from the record without the change entries in its History, with `since` its
own `as_of`, since a file's starting values are not changes. The first such write to a file the
gateway never compared with a record (every file an earlier release saved) takes a single value the
file holds, where the record's differs, for the owner's: it is logged as the owner's edit and
stands until evidence dated later (`_last_seen`). Any
other tool with a level writes a proposal: its lines land marked `unconfirmed`, its person keys
become `Changed:` lines to check, and nothing else of its record is used. The gateway keeps three
state files in the store, each mode 600 and each replaced whole by a rename:

  whom-proposals.json  the proposed lines each file holds, so a refresh does not sweep them away
  whom-last-seen.json  each file's person keys as the gateway last saw them, so an edit by the
                       owner is told from a value a program wrote; kept at the first read of a
                       file, and marked `first_sight` until Exo or a job has written to it
  whom-private.json    a fingerprint of each Private section, kept at the first read of a file,
                       so a change to it can be logged as "Changed private notes." and nothing more

A state file that cannot be read as what the gateway wrote stops the write: it is never replaced
by an empty one. The person's file is written first and the state after it. `annotate` is Exo's
alone: it adds the owner's own keys and one dated note to a WHOM file or a people file.

The draft check (`check_draft`) says whether a draft holds a person's private notes. It runs for a
tool whose settings say `draft_check: true` and for every caller whose level is none (an
unidentified one, a name the settings do not hold, a tool set to none, any caller under settings
that cannot be read), and never for a draft that goes to the owner alone. A private line is a line of
the Private section of a WHOM file: a list item with any marker, a numbered item, a paragraph, or
the words of a heading inside the section. The lines an item or a paragraph is wrapped over are one private line and each
is one by itself, a sub-item is its own, and a source tag is no part of one wherever it stands. Text is compared as
words: HTML entities read as their characters, compatibility forms folded (NFKC), format characters
(a soft hyphen, a zero-width space) dropped, lowercased, and every run of characters that are not
letters or digits read as one space. A draft is blocked when it holds, in order and adjacent, all
the words of a private line of three words or more, or any eight adjacent words of one. The answer
names the files with a match by slug, to a tool whose own level is record or file; a caller with no
level is told the draft is blocked and not for whom. It holds nothing else: no word, no count, no
place. A check that cannot be finished (a file that cannot be read, an access entry that cannot be
written) answers blocked.

The command (`exo-mail whom-gateway <op> --as <tool> ...`) exits 0 answered, 3 no such person,
4 refused or blocked, 2 usage. The answer to a write names a slug and says what was done; no answer
and no message holds a line, a value or a path.
"""
import argparse
import collections
import contextlib
import datetime
import fcntl
import hashlib
import html
import json
import os
import re
import stat
import sys
import tempfile
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import exomail_config as CFG  # noqa: E402
import whom_md as W  # noqa: E402

# ── the names, defined once ─────────────────────────────────────────────────────────────────────
NONE, RECORD, FILE = "none", "record", "file"
LEVELS = (NONE, RECORD, FILE)
EXO = "exo"
JOB_ANY = "job:*"
SETTINGS_NAME = "whom-access.json"
ACCESS_NAME = "whom-access.jsonl"
FILE_MAX_BYTES = 1 << 20  # a longer file is not read whole, and so is not handed out
DRAFT_MAX_BYTES = 8 << 20  # a longer draft is not read by the command, and so is blocked
LINE_FLOOR = 3  # a private line of fewer words blocks nothing
RUN_WORDS = 8   # this many adjacent words of a private line block a draft
WHOM, PEOPLE = "whom", "people"
SUFFIX = {WHOM: ".whom.md", PEOPLE: ".md"}
# What a contact card holds: the only front-matter keys a record-level tool sees in a header.
CARD_KEYS = ("name", "emails", "email", "phones", "org", "title", "identity", "as_of")
# The front-matter keys an address is looked for in.
ADDRESS_KEYS = ("email", "emails", "work_email", "personal_email", "alias", "aliases")
EVERYONE = "*"  # the `person` of an access entry for a call that reads every file
UNNAMED = "?"   # the `person` of an access entry when what was asked for is not a slug
EXIT_OK, EXIT_USAGE, EXIT_NO_PERSON, EXIT_REFUSED = 0, 2, 3, 4
OK, NO_PERSON, REFUSED = "ok", "no-person", "refused"
OPS = ("read", "header", "headers", "withheld", "search", "levels", "write", "annotate", "proposals", "check-draft")
# The gateway's own state, in the store.
STATE_PROPOSALS, STATE_SEEN, STATE_PRIVATE = "whom-proposals.json", "whom-last-seen.json", "whom-private.json"
STATE_MADE = "whom-tool-files.json"  # the files a write made and nobody has yet taken up: who made each, by which address
LOCK_NAME = "whom-gateway.lock"
STATE_MAX_BYTES = 32 << 20
# What bounds an outside tool. Each is small enough that the worst a tool can do stays far inside
# FILE_MAX_BYTES and STATE_MAX_BYTES, and large enough that an honest tool does not meet it.
LINE_MAX = 500            # the characters of one proposed line: the length of an annotate note
PROPOSALS_MAX = 100       # the proposed lines one file may hold at a time
TOOL_PROPOSALS_MAX = 2000  # the proposed lines one tool may have pending in all its files
TOOL_FILES_MAX = 50       # the files one tool may have made that Exo or a job has not yet written to
WHO, HISTORY, OPEN = "Who", "History", "Open"
ENTRIES_SETTING = "private_change_entries"  # the owner's setting: false turns the Private change entry off
ENTRIES_KEY = "private_log"                 # the same for one file: `private_log: off` in its front matter
OFF = ("off", "false", "no")
REPLACEABLE = ("bedrock", "bedrock_confirmed")  # the only keys `annotate` changes when told to replace
OWNER_LABELS = ("owner", "refresh")  # the source labels only the owner's edits and a refresh carry
# In a file's last-seen state: its values were kept at first sight and no write by Exo or a job has
# yet compared them with a record. Which of them a program wrote is not known.
FIRST_SIGHT = "first_sight"
# Why a write was refused: fixed words, said to the caller. None holds anything of a file.
WHY_ANNOTATE = "a people file is not written by write; add a key or a note with annotate"
WHY_RECORD = "what was sent is not a record this write can use"
WHY_OTHER = "the record is for another owner or another person"
WHY_ADDRESS = "the record names an address that another person's file holds"
WHY_NAME = "a file of that name is already there; ask for it by its slug"
WHY_LINT = "the result does not pass the reader's lint; nothing was written"
WHY_STATE = "the gateway's own state cannot be read or written"
WHY_FILE = "the person's file cannot be read or written"
WHY_FULL = "a file holds at most %d proposals at a time; the owner settles them first" % PROPOSALS_MAX
WHY_TOOL_FULL = "a tool has at most %d proposals pending in all; the owner settles them first" % TOOL_PROPOSALS_MAX
WHY_TOOL_FILES = "a tool makes at most %d files that nobody else has written to yet" % TOOL_FILES_MAX
WHY_LINE = "a proposed line has at most %d characters" % LINE_MAX
WHY_SIZE = "the file would be longer than the %d bytes a file may have; nothing was written" % FILE_MAX_BYTES
WHY_CHECK = "the draft could not be checked against private notes"
WHY_PRIVATE = "the draft holds private notes"
WHY_STALE = "the record is dated before a change the file has logged; nothing was written"
WHY_SEVERAL = "more than one WHOM file lists this address; none is handed out or written"
WHY_INVALID = "the WHOM file's front matter cannot be read; it is handed out whole only, and never written"
WHY_UNREAD = "a folder of people's files cannot be listed, or a file in it cannot be read; nothing is answered"

# A tool name: letters, digits and `: . _ -`. A name with `*` in it is not a name, so nobody can ask
# as `job:*` itself. Every pattern here is matched whole (`fullmatch`): `$` would also match before
# a line end, and a name with a line end after it is not a name.
_TOOL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,95}$")
# A job as the fleet names one: only such a name falls back to the `job:*` entry.
_JOB = re.compile(r"^job:[a-z0-9][a-z0-9-]{0,63}$")
# A slug is a file's name without its suffix: no separator, no control character, no `@` (that is
# an address), no leading dot.
_SLUG = re.compile(r"^[^\x00-\x1f\x7f/\\@.][^\x00-\x1f\x7f/\\@]{,199}$")
_ADDRESS = re.compile(r"[^\s<>,;:()\[\]\"']+@[^\s<>,;:()\[\]\"']+")
_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_ -]*$")
# A first-column line of a people file's front matter: `key:` or `key: value`, the key without a space
# and in lowercase. A people file's keys are lowercase; a line such as `Title: ...` is a body line.
_PEOPLE_LINE = re.compile(r"^([a-z0-9_.-]+):(?:[ \t]+(.*))?$")
# What `annotate` may write: a key of the owner's own, a plain value, a note and a name of one line.
_OWN_KEY = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_OWN_VALUE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9 ._/@+-]{,198}[A-Za-z0-9._/@+-])?$")
_ONE_LINE = re.compile(r"^[^\x00-\x1f\x7f\u2028\u2029]+$")
_PRINT = re.compile(r"^[0-9a-f]{64}$")
_ITEM = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])(?:[ \t]+|$)")  # the marker that opens a list item, as the reader tells one

Answer = collections.namedtuple("Answer", "status value")
_NOTHING = {"level": NONE, "draft_check": False}


class Why(str):
    """The fixed words that say why a call was refused (WHY_SEVERAL, WHY_INVALID), and `slugs`: the
    files they are about, each by its slug. A slug is a file's name without its suffix, never a
    line, a value or a path. Printed, a Why is its words and nothing else; `slugs` is for a program
    that names the files itself, such as the whom command."""

    def __new__(cls, words, slugs=()):
        self = str.__new__(cls, words)
        self.slugs = tuple(slugs)
        return self


# ── the owner's settings ────────────────────────────────────────────────────────────────────────
def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key is written twice")
        out[key] = value
    return out


def _settings():
    """(state, settings, fault) for the owner's settings file; `load_settings` gives the first two.
    `fault` says, for a "broken" file, what is wrong with it, in words that hold a tool's name as
    the settings write it and nothing of a person's file; it is None otherwise."""
    unread = "the settings file (%s) cannot be read as settings; every caller gets nothing" % SETTINGS_NAME
    path = os.path.join(CFG.config_dir(), SETTINGS_NAME)
    try:
        with open(path, "rb") as handle:
            raw = handle.read(FILE_MAX_BYTES + 1)
    except (FileNotFoundError, NotADirectoryError):
        return "absent", None, None
    except OSError:
        return "broken", None, unread
    if len(raw) > FILE_MAX_BYTES:
        return "broken", None, unread
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (ValueError, RecursionError):
        return "broken", None, unread
    if not isinstance(data, dict) or not isinstance(data.get("tools"), dict):
        return "broken", None, unread
    if not isinstance(data.get(ENTRIES_SETTING, True), bool):
        return "broken", None, unread
    for name, entry in data["tools"].items():
        if name != JOB_ANY and not (_TOOL.fullmatch(name) and (_JOB.fullmatch(name) or not name.lower().startswith("job:"))):
            return "broken", None, ("the settings file (%s) names a tool nobody can ask as: %s (a tool is letters, digits "
                                    "and : . _ -, and a job is job:<name> in lowercase letters, digits and hyphens); "
                                    "every caller gets nothing until it is corrected" % (SETTINGS_NAME, json.dumps(name[:100])))
        if not isinstance(entry, dict) or not isinstance(entry.get("level"), str) or entry["level"] not in LEVELS:
            return "broken", None, unread
        if not isinstance(entry.get("draft_check", False), bool):
            return "broken", None, unread
    return "ok", data, None


def load_settings():
    """(state, settings). state is "absent" (there is no settings file), "ok", or "broken" (there
    is one and it cannot be read as settings); settings is the parsed file only when "ok".

    Settings are valid when the top level is an object, `tools` is an object, every tool's name is
    one a caller can have (`job:*`, a job name as the fleet writes one, or any other tool name that
    does not begin with `job:`), every tool is an object whose `level` is one of the three, and a
    `draft_check` or a `private_change_entries` is true or false. A key written twice is broken
    too: which one the owner meant cannot be told. So is a name nobody can ask as
    (`job:com.example.reader`, `Job:Reader`, `job:mail_reader`): read as valid, it would set
    nothing, and the job the owner meant would get the level of `job:*` instead."""
    return _settings()[:2]


def settings_fault():
    """What is wrong with the owner's settings file, or None: for a command to say on its error
    output, since settings that are broken answer every caller with nothing."""
    return _settings()[2]


def tool_name(caller):
    """The caller as a tool name, or None when it is unidentified: not named, or not a name."""
    if isinstance(caller, str) and _TOOL.fullmatch(caller):
        return caller
    return None


def _entry(name, state, data):
    """A tool's level and draft check under settings already loaded (`load_settings`)."""
    if state == "broken":
        return dict(_NOTHING)
    entry = None
    if state == "ok":
        entry = data["tools"].get(name)
        if entry is None and _JOB.fullmatch(name):
            entry = data["tools"].get(JOB_ANY)
    if entry is None:
        return {"level": FILE, "draft_check": False} if name == EXO else dict(_NOTHING)
    return {"level": entry["level"], "draft_check": entry.get("draft_check", False)}


def level_of(caller):
    """{"level": "none" | "record" | "file", "draft_check": bool} for a caller (None: unidentified)."""
    name = tool_name(caller)
    if name is None:
        return dict(_NOTHING)
    return _entry(name, *load_settings())


# ── the access record ───────────────────────────────────────────────────────────────────────────
def record_access(tool, op, person, level, refused):
    """Append one entry to the access record. Raises OSError when it cannot be written."""
    line = json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "tool": tool, "op": op,
                       "person": person, "level": level, "refused": bool(refused)}) + "\n"
    data = line.encode("utf-8")
    os.makedirs(CFG.store(), mode=0o700, exist_ok=True)
    fd = os.open(CFG.store_path(ACCESS_NAME),
                 os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if stat.S_IMODE(os.fstat(fd).st_mode) != 0o600:
            os.fchmod(fd, 0o600)
        if os.write(fd, data) != len(data):
            raise OSError("the access entry was not written whole")
    finally:
        os.close(fd)


def _recorded(tool, op, person, level, refused):
    try:
        record_access(tool, op, person, level, refused)
    except OSError:
        return False
    return True


def _refuse(tool, op, person):
    """Record a refusal and answer with nothing. The answer is a refusal whether or not the entry
    could be written."""
    _recorded(tool, op, person, NONE, True)
    return Answer(REFUSED, None)


def _asked(person):
    """What was asked for, as the access record may hold it: the slug of a file that exists, of
    either kind, and `?` for anything else. An address is not written down, and neither is text
    that names no file: what a caller typed can be anything, and the record never holds content."""
    if isinstance(person, str) and _SLUG.fullmatch(person.strip()) and _exists(person.strip()):
        return person.strip()
    return UNNAMED


def record_refusal(caller, op, person):
    """Record that `caller` was refused `op` for `person`: one entry, level none, refused, the
    person as the access record may hold it (a slug that names a file, else `?`). For a program
    that refuses on the gateway's behalf before it asks, such as the MCP server for a tool with no
    level. True when the entry was written; it never raises."""
    return _recorded(tool_name(caller), op, _asked(person), NONE, True)


# ── the files ───────────────────────────────────────────────────────────────────────────────────
def _folder(kind):
    return CFG.whom_dir() if kind == WHOM else CFG.people_dir()


class _Unread(Exception):
    """A folder that is there and cannot be listed, or a file in it that cannot be read, for an answer
    that must not be built without it (`header --every`, `search`): what is there and unseen could be
    the one file that answers, so the answer is a refusal, never "no such person" or "no match". It
    holds no path."""


def _slugs(kind, strict=False):
    """The slugs of one kind, sorted: each name the folder holds that has the kind's suffix, a stem
    that is a slug, and is a regular file. A folder that is not configured, or not there
    (FileNotFoundError, NotADirectoryError), holds no file.

    Not strict (every op but `header --every` and `search`): a folder that cannot be listed holds
    no file, and a name whose file cannot be stat'ed is passed over (`os.path.isfile`).

    Strict (`header --every`, `search`): a folder that is there and cannot be listed raises
    _Unread, and so does a name whose file cannot be stat'ed for any reason but that it is gone
    since the listing (a folder that can be listed and not searched, mode 600 or 644). A name gone
    since the listing, a directory and any other entry that is not a regular file are passed over.

    A name whose stem is not a slug (`.hidden.md`, `a@b.md`) names no file anyone can ask for, and
    is passed over. Not so in the people folder when strict: a regular file there may be a person's,
    with a `status` no call reads, so it raises _Unread. A gate that asks whether anyone at an
    address is terminated is then refused, and blocks, where it would have been told nobody is."""
    folder = _folder(kind)
    if not folder:
        return []
    try:
        names = os.listdir(folder)
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError:
        if strict:
            raise _Unread()
        return []
    out = []
    for name in names:
        if not name.endswith(SUFFIX[kind]) or (kind == PEOPLE and name.endswith(SUFFIX[WHOM])):
            continue
        slug = name[:-len(SUFFIX[kind])]
        path = os.path.join(folder, name)
        if not _SLUG.fullmatch(slug):
            if strict and kind == PEOPLE and not os.path.islink(path) and os.path.isfile(path):
                raise _Unread()  # a people file no call can read
            continue
        if not strict:
            if os.path.isfile(path):
                out.append(slug)
            continue
        try:
            mode = os.stat(path).st_mode
        except FileNotFoundError:
            continue  # gone since the listing
        except OSError:
            raise _Unread()  # there, and cannot be looked at: isfile would read it as absent
        if stat.S_ISREG(mode):
            out.append(slug)
    return sorted(out)


def _exists(slug):
    """Whether a file of either kind has this slug, as `_slugs` would list it. Nothing is opened."""
    for kind in (WHOM, PEOPLE):
        folder, name = _folder(kind), slug + SUFFIX[kind]
        if folder and not (kind == PEOPLE and name.endswith(SUFFIX[WHOM])) and os.path.isfile(os.path.join(folder, name)):
            return True
    return False


def _everyone(strict=False):
    """(slug, kind, path) for every person, WHOM files first. A people file whose person has a WHOM
    file is left out. strict: a folder that cannot be listed raises _Unread (`_slugs`)."""
    seen = set()
    for kind in (WHOM, PEOPLE):
        for slug in _slugs(kind, strict):
            if slug not in seen:
                seen.add(slug)
                yield slug, kind, os.path.join(_folder(kind), slug + SUFFIX[kind])


def _slurp(path):
    """(bytes, whole): at most FILE_MAX_BYTES of a file, and whether that is all of it. (None,
    False) when it cannot be read."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(FILE_MAX_BYTES + 1)
    except OSError:
        return None, False
    return raw[:FILE_MAX_BYTES], len(raw) <= FILE_MAX_BYTES


def _front_lines(text):
    """The lines between the first two `---` lines, or None when the text does not open with such a
    block or never closes it. Nothing after the closing line is looked at."""
    lines = text.lstrip("﻿").replace("\r\n", "\n").split("\n")
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    if start >= len(lines) or lines[start].strip() != "---":
        return None
    for end in range(start + 1, len(lines)):
        if lines[end].strip() == "---":
            return lines[start + 1:end]
    return None


def _unquoted(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _people_front(text):
    """(meta, addresses) for a people file. A people file is not a WHOM file and does not pass the
    reader's parse, so its front matter is read here, line by line.

    Only a line that starts in the first column is judged. It is `key:` or `key: value`, the key
    without a space (lowercase letters, digits, `_`, `-`, `.`), every value text. Blank lines,
    lines that start with `#`, and indented lines are passed over: a folded value, a nested map.
    `[a, b]`, and the `- item` lines under a key with no value, indented or not, are lists.

    meta is None when the block cannot be followed: it is never closed, or a first-column line is
    anything else (prose, a key with a capital in it, a list item under no key), which means it
    runs on into the body. Such a file has no header to hand out. addresses is still the addresses
    its address keys name, for finding whose file it is and for nothing else. In a block that is
    never closed they are looked for only down to the first first-column line that is not a key
    line, a list item under one or a `#` line (prose, a capitalised line that is no address key):
    nothing below it is an address of the file. For finding the file, and for that alone, an
    address key is known in any case (`Email:`); the block is rejected for it all the same. A file that opens with no `---` line has no front matter: ({}, no
    addresses)."""
    lines = text.lstrip("\ufeff").replace("\r\n", "\n").split("\n")
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    if start >= len(lines) or lines[start].strip() != "---":
        return {}, set()
    region, closed = lines[start + 1:], False
    for end in range(start + 1, len(lines)):
        if lines[end].strip() == "---":
            region, closed = lines[start + 1:end], True
            break
    sound, meta, addresses, open_key = closed, {}, set(), None

    def note(key, value):
        if key in ADDRESS_KEYS:
            addresses.update(found.lower() for found in _ADDRESS.findall(value))

    for line in region:
        if not line.strip() or line.startswith("#"):
            continue
        if line[0] in " \t" or (open_key and line.startswith("- ")):
            item = line.strip()
            if open_key and item.startswith("- "):
                if open_key in meta:
                    if not isinstance(meta[open_key], list):
                        meta[open_key] = []
                    meta[open_key].append(_unquoted(item[2:]))
                note(open_key, item[2:])
            continue
        found, open_key = _PEOPLE_LINE.fullmatch(line.rstrip()), None
        if not found:
            sound = False
            # An address key with a capital in it (`Email:`) is no key, and the block is rejected.
            # Its addresses still find the file, so the answer is a refusal and never "no such
            # person". Nothing of it goes into meta.
            head, _, rest = line.rstrip().partition(":")
            capital = _PEOPLE_LINE.fullmatch(head.lower() + ":" + rest)
            if capital and capital.group(1) in ADDRESS_KEYS:
                value = (capital.group(2) or "").strip()
                note(capital.group(1), value)
                if not value:
                    open_key = capital.group(1)
                continue
            if not closed:
                break  # the block runs on into the body: what is below is not looked at
            continue
        key, value = found.group(1), (found.group(2) or "").strip()
        note(key, value)
        if value.startswith("[") and value.endswith("]"):
            meta[key] = [_unquoted(item) for item in value[1:-1].split(",") if item.strip()]
        else:
            meta[key] = _unquoted(value)
            if not value:
                open_key = key
    return (meta if sound else None), addresses


def _meta(kind, text):
    """Every top-level front-matter key of a file, and never a line of its body. The answer is None
    for a file whose front matter cannot be read: a people file whose block cannot be followed, a
    WHOM file the reader cannot parse. There is a file, and no header of it may be handed out."""
    if kind != WHOM:
        return _people_front(text)[0]
    front = _front_lines(text)
    if front is None:
        return None
    for line in front:
        # A WHOM file's front matter is `key: value` lines and nothing else. A heading or a list
        # item in it means the block was never closed and runs on into the body.
        if line.strip() and not _KEY.fullmatch(line.partition(":")[0].strip()):
            return None
    try:
        meta = W.parse(text)["meta"]
    except Exception:
        return None
    return meta if isinstance(meta, dict) else None


def _front_addresses(text):
    """The addresses in the lines above a WHOM file's title, for a file whose front matter cannot be
    read: the first 60 lines at most, and none from the first line that starts with `#` on. Nothing
    below the title, and so no line of a Private section, is looked at."""
    found = set()
    for line in text.lstrip("\ufeff").replace("\r\n", "\n").split("\n")[:60]:
        if line.startswith("#"):
            break
        found.update(one.lower() for one in _ADDRESS.findall(line))
    return found


def _addresses(meta):
    found = set()
    for key in ADDRESS_KEYS:
        value = meta.get(key)
        for item in (value if isinstance(value, list) else [value]):
            if isinstance(item, str):
                found.update(a.lower() for a in _ADDRESS.findall(item))
    return found


def _text(raw):
    return raw.decode("utf-8", "replace")


FOUND, NOWHERE, SEVERAL = "found", "nowhere", "several"   # what `_locate` says


def _locate(person):
    """(state, found) for a person. `person` is a slug, or an address (it holds `@`) matched against
    the address keys of each file's front matter, any ` (label)` left out.

      found    found is (slug, kind, path)
      nowhere  found is None
      several  found is the slugs, sorted, of the WHOM files that list the address

    A WHOM file wins over a people file. A WHOM file whose front matter cannot be read is found by
    its slug, and by an address in the lines above its title (`_front_addresses`); it is found all
    the same, and each call then refuses what it may not do with it. An address that more than one
    WHOM file lists is `several`: no call hands out or writes any of them. Of two people files that
    list an address, the first by name; a people file whose front matter cannot be followed
    answers for an address only when no people file that can be followed lists it.

    Private to this module: every other file asks `read` or `header`."""
    if not isinstance(person, str):
        return NOWHERE, None
    person = person.strip()
    if "@" in person:
        wanted = person.lower()
        if len(wanted) > 320 or not _ADDRESS.fullmatch(wanted):
            return NOWHERE, None
        whom, unsound = [], None
        for slug, kind, path in _everyone():
            if kind == PEOPLE and whom:
                break  # a WHOM file lists it: no people file answers
            raw, _ = _slurp(path)
            if raw is None:
                continue
            text = _text(raw)
            if kind == WHOM:
                meta = _meta(kind, text)
                if wanted in (_addresses(meta) if meta is not None else _front_addresses(text)):
                    whom.append((slug, kind, path))
                continue
            meta, addresses = _people_front(text)
            if wanted in addresses:
                if meta is not None:
                    return FOUND, (slug, kind, path)
                unsound = unsound or (slug, kind, path)
        if len(whom) > 1:
            return SEVERAL, sorted(slug for slug, _, _ in whom)
        if whom:
            return FOUND, whom[0]
        return (FOUND, unsound) if unsound else (NOWHERE, None)
    if not _SLUG.fullmatch(person):
        return NOWHERE, None
    for kind in (WHOM, PEOPLE):
        if person in _slugs(kind):
            return FOUND, (person, kind, os.path.join(_folder(kind), person + SUFFIX[kind]))
    return NOWHERE, None


def _front_unread(path):
    """For a WHOM file: True when its front matter cannot be read, False when it can, and None when
    the file itself cannot be read."""
    raw, _ = _slurp(path)
    if raw is None:
        return None
    return _meta(WHOM, _text(raw)) is None


def _why_about(tool, op, person, why, slugs):
    """Record a refusal and answer with the fixed words that say why, carrying the slugs they are
    about (`Why`)."""
    _recorded(tool, op, person, NONE, True)
    return Answer(REFUSED, Why(why, slugs))


def _header(slug, kind, text, level):
    """A person's header at a level, or None for a people file whose front matter cannot be followed."""
    meta = _meta(kind, text)
    if meta is None:
        return None
    if level != FILE:
        meta = {key: value for key, value in meta.items() if key in CARD_KEYS}
    return {"slug": slug, "kind": kind, "meta": meta}


# ── the reads ───────────────────────────────────────────────────────────────────────────────────
def read_answer(person, caller):
    """`read`, with why there is no answer: Answer(status, value), status "ok", "no-person" or
    "refused"."""
    tool, level = tool_name(caller), level_of(caller)["level"]
    if level == NONE:
        return _refuse(tool, "read", _asked(person))  # no file is opened for a caller with no level
    state, found = _locate(person)
    if state == SEVERAL:
        return _why_about(tool, "read", _asked(person), WHY_SEVERAL, found)
    if not found:
        if not _recorded(tool, "read", _asked(person), NONE, False):
            return Answer(REFUSED, None)
        return Answer(NO_PERSON, None)
    slug, kind, path = found
    raw, whole = _slurp(path)
    if raw is None or not whole:
        return _refuse(tool, "read", slug)
    if level == FILE:
        value = raw.decode("utf-8", "surrogateescape")
    else:
        if kind != WHOM:
            return _refuse(tool, "read", slug)  # a people file has no record
        if _meta(WHOM, _text(raw)) is None:
            return _why_about(tool, "read", slug, WHY_INVALID, [slug])  # handed out whole only
        try:
            value = W.serve(_text(raw))
            sound = not W.lint(value)
        except Exception:
            sound = False
        if not sound:
            return _refuse(tool, "read", slug)  # what the reader's record lint does not pass is not handed out
    if not _recorded(tool, "read", slug, level, False):
        return Answer(REFUSED, None)
    if kind == WHOM:
        _first_sight(slug, raw)
    return Answer(OK, value)


def read(person, caller):
    """What the caller may have of a person's file, or None. At `file`, the file as text that
    encodes back to its bytes (UTF-8, surrogateescape). At `record`, the record of a WHOM file, and
    nothing for a people file. At `none`, nothing."""
    return read_answer(person, caller).value


def header_answer(person, caller):
    """`header`, with why there is no answer: Answer(status, value)."""
    tool, level = tool_name(caller), level_of(caller)["level"]
    if level == NONE:
        return _refuse(tool, "header", _asked(person))
    state, found = _locate(person)
    if state == SEVERAL:
        return _why_about(tool, "header", _asked(person), WHY_SEVERAL, found)
    if not found:
        if not _recorded(tool, "header", _asked(person), NONE, False):
            return Answer(REFUSED, None)
        return Answer(NO_PERSON, None)
    slug, kind, path = found
    raw, _ = _slurp(path)  # front matter is at the top: a file too long to read whole still has it
    if raw is None:
        return _refuse(tool, "header", slug)
    value = _header(slug, kind, _text(raw), level)
    if value is None and kind == WHOM:
        return _why_about(tool, "header", slug, WHY_INVALID, [slug])
    if value is None:
        return _refuse(tool, "header", slug)  # the file is there and unreadable: a refusal, never "no such person"
    if not _recorded(tool, "header", slug, level, False):
        return Answer(REFUSED, None)
    if kind == WHOM:
        _first_sight(slug, raw)
    return Answer(OK, value)


def header(person, caller):
    """{"slug", "kind", "meta"} or None. At `file`, `meta` is every top-level front-matter key. At
    `record`, only the keys a contact card holds. Never a line of the body."""
    return header_answer(person, caller).value


def _every(person):
    """[(slug, kind, raw, meta)] for every file a person's slug or address finds, of both kinds, a
    people file that a WHOM file of the same slug shadows included. By address: each WHOM file whose
    front matter lists it (or, front matter unreadable, whose lines above the title do) and each
    people file whose address keys list it. By slug: the WHOM file and the people file of that slug.
    meta is None for a file whose front matter cannot be followed, raw None for one that cannot be
    read. Raises _Unread when a folder of either kind is there and cannot be listed, or holds a name
    whose file cannot be stat'ed (`_slugs` strict), and, by address, when any listed file cannot be
    opened: it could be the one that lists the address (`_locate` passes such a file over; this
    must not). By slug, a file that cannot be opened comes back with raw None, and the
    answer refuses it."""
    if not isinstance(person, str) or not person.strip():
        return []
    person, out = person.strip(), []
    if "@" in person:
        wanted = person.lower()
        if len(wanted) > 320 or not _ADDRESS.fullmatch(wanted):
            return []
        for kind in (WHOM, PEOPLE):
            for slug in _slugs(kind, strict=True):
                raw, _ = _slurp(os.path.join(_folder(kind), slug + SUFFIX[kind]))
                if raw is None:
                    raise _Unread()
                text = _text(raw)
                if kind == WHOM:
                    meta = _meta(kind, text)
                    listed = _addresses(meta) if meta is not None else _front_addresses(text)
                else:
                    meta, listed = _people_front(text)
                if wanted in listed:
                    out.append((slug, kind, raw, meta))
        return out
    if not _SLUG.fullmatch(person):
        return []
    for kind in (WHOM, PEOPLE):
        if person in _slugs(kind, strict=True):
            raw, _ = _slurp(os.path.join(_folder(kind), person + SUFFIX[kind]))
            out.append((person, kind, raw, _meta(kind, _text(raw)) if raw is not None else None))
    return out


def header_every_answer(person, key, caller):
    """`header --field KEY --every`: Answer(status, [value, ...]), the values KEY has in
    EVERY file of the person (`_every`): every WHOM file and every people file the address or slug
    finds, a people file that a WHOM file shadows included; a list value gives each item, a file
    without the key gives nothing. For a gate that must not be blind to a people file once the
    person has a WHOM file: a WHOM file never carries `status`. For a caller at `file` only. A file
    it finds and cannot follow (front matter that cannot be read, a file that cannot be read), an
    address that two WHOM files list, and a folder that is there and cannot be listed or a file in
    it that cannot be read (WHY_UNREAD) refuse the whole answer. One access entry for each file read;
    plain `header` is unchanged (the WHOM file answers, the people file is not read)."""
    tool, level = tool_name(caller), level_of(caller)["level"]
    if level != FILE:
        return _refuse(tool, "header", _asked(person))
    try:
        found = _every(person)
    except _Unread:
        return _why_about(tool, "header", _asked(person), WHY_UNREAD, [])  # never "no such person"
    whom = sorted(slug for slug, kind, _, _ in found if kind == WHOM)
    if len(whom) > 1:
        return _why_about(tool, "header", _asked(person), WHY_SEVERAL, whom)
    if not found:
        if not _recorded(tool, "header", _asked(person), NONE, False):
            return Answer(REFUSED, None)
        return Answer(NO_PERSON, None)
    for slug, kind, raw, meta in found:
        if raw is None or meta is None:
            if kind == WHOM and raw is not None:
                return _why_about(tool, "header", slug, WHY_INVALID, [slug])
            return _refuse(tool, "header", slug)  # there and not followed: refused, never "no such person"
    values = []
    for slug, kind, raw, meta in found:
        if not _recorded(tool, "header", slug, FILE, False):
            return Answer(REFUSED, None)
        if kind == WHOM:
            _first_sight(slug, raw)
        value = meta.get(key)
        if value is not None:
            values.extend(value if isinstance(value, list) else [value])
    return Answer(OK, values)


def headers_answer(caller):
    """`headers`, with why there is no answer: Answer(status, list)."""
    tool, level = tool_name(caller), level_of(caller)["level"]
    if level == NONE:
        return _refuse(tool, "headers", EVERYONE)
    out = []
    for slug, kind, path in _everyone():
        raw, _ = _slurp(path)
        one = _header(slug, kind, _text(raw), level) if raw is not None else None
        if one is not None:
            out.append(one)
    if not _recorded(tool, "headers", EVERYONE, level, False):
        return Answer(REFUSED, None)
    return Answer(OK, out)


def headers(caller):
    """`header` for every person, in one pass, with one access entry whose person is `*`. A file
    whose front matter cannot be read is left out: `withheld` names it."""
    return headers_answer(caller).value or []


def withheld_answer(caller):
    """`withheld`, with why there is no answer: Answer(status, list)."""
    tool, level = tool_name(caller), level_of(caller)["level"]
    if level != FILE:
        return _refuse(tool, "withheld", EVERYONE)
    out = []
    for slug, kind, path in _everyone():
        raw, _ = _slurp(path)
        if raw is None or _header(slug, kind, _text(raw), level) is None:
            out.append(slug)
    if not _recorded(tool, "withheld", EVERYONE, level, False):
        return Answer(REFUSED, None)
    return Answer(OK, out)


def withheld(caller):
    """The slugs of the files the gateway finds and `headers` leaves out: a people file whose front
    matter cannot be followed, a WHOM file whose front matter cannot be read, a file that cannot be
    read at all. Each is there, and none of its front matter is handed out, so a reader that guards
    on front matter (BEDROCK) reads such a person as unknown, never as absent. For a caller at
    `file` only, in one pass, with one access entry whose person is `*`; None when refused."""
    answer = withheld_answer(caller)
    return answer.value if answer.status == OK else None


def search_answer(pattern, caller):
    """`search`, with why there is no answer: Answer(status, list). Raises ValueError for a pattern
    that is not a regular expression."""
    tool, level = tool_name(caller), level_of(caller)["level"]
    if level != FILE:
        return _refuse(tool, "search", EVERYONE)
    try:
        wanted = re.compile(pattern)
    except (re.error, TypeError, RecursionError, OverflowError):
        raise ValueError("the pattern is not a regular expression")
    out = []
    try:
        for slug, _, path in _everyone(strict=True):
            raw, whole = _slurp(path)
            if raw is None:
                raise _Unread()  # a file that is there and unseen: no answer, never "no match"
            if not whole:
                continue
            for line in _text(raw).splitlines():
                out.extend((slug, match.group(0)) for match in wanted.finditer(line) if match.group(0))
    except _Unread:
        return _why_about(tool, "search", EVERYONE, WHY_UNREAD, [])
    if not _recorded(tool, "search", EVERYONE, level, False):
        return Answer(REFUSED, None)
    return Answer(OK, out)


def search(pattern, caller):
    """[(slug, match)] for every match of a regular expression (Python `re`) in a line of any file.
    For a caller at `file` only; one access entry whose person is `*`. A folder that is there and
    cannot be listed, a name in it whose file cannot be stat'ed, and a file that cannot be opened
    refuse the search (WHY_UNREAD). A file too long to read whole (over FILE_MAX_BYTES) is passed
    over, and so is a people file that a WHOM file of the same slug shadows (`_everyone`)."""
    return search_answer(pattern, caller).value or []


# ── the draft check ─────────────────────────────────────────────────────────────────────────────
class _Unchecked(Exception):
    """The draft check cannot be finished. It never holds a line, a word or a path."""


def _words(text):
    """Text as the draft check compares it. HTML entities are read as their characters,
    compatibility forms are folded (NFKC) and format characters (category Cf: a soft hyphen, a
    zero-width space or joiner, a byte order mark) are dropped. Then: lowercased, every run of
    characters that are not letters or digits one space, and a word what lies between spaces."""
    text = html.unescape(text)
    if not text.isascii():
        text = unicodedata.normalize("NFKC", text)
        text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return re.sub(r"[\W_]+", " ", text.lower()).split()


def _private_lines(text):
    """The private lines of a WHOM file's text: every line of its Private section that is not
    blank. A heading inside the section is a line of its own, by its words. A list item (`-`, `*`, `+` or a number) starts a line, without its marker,
    and so does the first line of a paragraph; the lines that follow, up to the next item, blank
    line or heading, are joined to it, and each of the lines so joined is a private line by itself
    as well: a short note is not hidden by the line under it. A source tag `[label DATE]` is taken
    out wherever it stands."""
    out, held = [], []

    def close():
        if held:
            out.append(W.TAG.sub(" ", " ".join(held)))
            if len(held) > 1:
                out.extend(W.TAG.sub(" ", one) for one in held)  # each line as written is guarded by itself too
            del held[:]

    for line, mark in _private_body(text, headless=True):
        if mark or not line.strip():
            close()
            if mark and mark[0] == "owner":
                out.append(W.TAG.sub(" ", mark[2]))  # a heading inside the section: its words are guarded too
            continue
        item = _ITEM.match(line)
        if item:
            close()
            line = line[item.end():]
        held.append(line.strip())
    close()
    return out


def _whom_files():
    """(slug, path) for every WHOM file by the names the directory holds, sorted. A file whose name
    is not a slug is listed too, as `?`: the check passes over no file. Raises _Unchecked when the
    directory cannot be listed; a directory that is not there holds no file."""
    folder = _folder(WHOM)
    if not folder:
        return []
    try:
        names = sorted(os.listdir(folder))
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError:
        raise _Unchecked()
    out = []
    for name in names:
        path = os.path.join(folder, name)
        if name.endswith(SUFFIX[WHOM]) and not os.path.isdir(path):
            slug = name[:-len(SUFFIX[WHOM])]
            out.append((slug if _SLUG.fullmatch(slug) else UNNAMED, path))
    return out


def _private_runs():
    """{number of words: {the words, joined by a space: the slugs whose Private section holds
    them}}: each private line of LINE_FLOOR words or more and fewer than RUN_WORDS, whole, and
    every RUN_WORDS adjacent words of a longer one. Every WHOM file is read, once. Raises
    _Unchecked when one cannot be read whole."""
    runs = {}
    for slug, path in _whom_files():
        raw, whole = _slurp(path)
        if raw is None or not whole:
            raise _Unchecked()
        try:
            lines = _private_lines(_text(raw))
        except Exception:
            raise _Unchecked()
        for line in lines:
            words = _words(line)
            if len(words) < LINE_FLOOR:
                continue
            size = min(len(words), RUN_WORDS)
            for at in range(len(words) - size + 1):
                runs.setdefault(size, {}).setdefault(" ".join(words[at:at + size]), set()).add(slug)
    return runs


def _draft_people(text):
    """The slugs of the files whose private lines the draft holds, sorted. Raises _Unchecked."""
    if not isinstance(text, str):
        raise _Unchecked()
    runs = _private_runs()
    words, people = _words(text) if runs else [], set()
    for size, held in runs.items():
        for at in range(len(words) - size + 1):
            found = held.get(" ".join(words[at:at + size]))
            if found:
                people |= found
    return sorted(people)


def _to_the_owner_alone(recipients):
    """Whether there is a recipient and every one is, exactly, an address of the owner's."""
    if isinstance(recipients, str):
        recipients = [recipients]
    try:
        own = CFG.self_emails()
        return bool(recipients) and all(isinstance(one, str) and one.strip().lower() in own for one in recipients)
    except Exception:
        return False


def check_draft_answer(recipients, text, caller):
    """`check_draft`, with whether the check was finished: Answer(status, the answer). The status is
    "refused" when the check had to run and could not be finished; the answer is then blocked, and
    `people` holds the files found before it stopped, or none. It never raises."""
    answer = {"checked": True, "blocked": True, "people": []}
    try:
        tool = tool_name(caller)
        state, data = load_settings()
        mine = _entry(tool, state, data) if tool is not None else dict(_NOTHING)
        if mine["level"] != NONE and not mine["draft_check"]:
            return Answer(OK, {"checked": False, "blocked": False, "people": []})  # only a tool with a level skips it
        if _to_the_owner_alone(recipients):
            return Answer(OK, {"checked": False, "blocked": False, "people": []})
        try:
            people = _draft_people(text)
            finished = True
        except _Unchecked:
            people, finished = [], False
        answer["blocked"] = bool(people) or not finished
        if mine["level"] != NONE:
            answer["people"] = people  # only a tool with a level of its own is told whose notes
        if not _recorded(tool, "check-draft", people[0] if people else EVERYONE, NONE, answer["blocked"]):
            answer["blocked"], finished = True, False
        return Answer(OK if finished else REFUSED, answer)
    except Exception:
        answer["blocked"] = True
        return Answer(REFUSED, answer)


def check_draft(recipients, text, caller):
    """{"checked": bool, "blocked": bool, "people": [slug, ...]} for a draft's text and the
    addresses it goes to. `checked` is false, and no file is opened, for a tool whose level is
    record or file and whose settings do not turn the draft check on, and for a draft to the owner
    alone. Every caller at none is checked: an unidentified one, a name the settings do not hold,
    a tool set to none, and every caller under broken settings. `people` names every file with
    a match and nothing else about it, and only to a tool whose level is record or file: an
    unidentified caller, a tool at none and every caller under broken settings get an empty list.
    One access entry for a check that ran: op `check-draft`, person the first slug or `*`, refused
    when blocked."""
    return check_draft_answer(recipients, text, caller).value


def draft_refusal(recipients, text, caller):
    """Why a draft may not be made, in words that hold no line and no path, or None when it may:
    for the commands that make one."""
    answer = check_draft_answer(recipients, text, caller)
    if not answer.value["blocked"]:
        return None
    if answer.value["people"]:
        return "%s about: %s" % (WHY_PRIVATE, ", ".join(answer.value["people"]))
    return WHY_PRIVATE if answer.status == OK else WHY_CHECK


# ── the gateway's own state ─────────────────────────────────────────────────────────────────────
class _StateError(Exception):
    """A state file, or the lock, cannot be read or written as what the gateway keeps."""


def _same(text):
    """Text as it is compared: case and white space do not count."""
    return " ".join(str(text).lower().split())


def _item(line):
    return {"line": line, "sub": []}


def _key(section, line):
    """(key, owners) for a History or Open line without its `- `. Two lines with one key are one
    line: an Open line by who promised and what, a History line by its date, time, label and
    words. `owners` is whether the line reads as the owner's: it has no `unconfirmed` mark, or it
    is an Open line the owner settled. (None, False) for an Open line that is not one."""
    if section == OPEN:
        entry = W.read_open(_item(line))
        if entry is None:
            return None, False
        return (OPEN, entry["by"], _same(entry["text"])), entry["confirmed"] or entry["state"] != "open"
    entry = W.read_entry(_item(line))
    return (HISTORY, entry["date"], entry["time"], entry["label"], _same(entry["text"])), entry["confirmed"]


def _shaped(name, data):
    """Whether a state file holds what the gateway writes there."""
    if not isinstance(data, dict) or not all(isinstance(slug, str) and _SLUG.fullmatch(slug) for slug in data):
        return False
    for value in data.values():
        if name == STATE_PRIVATE:
            good = isinstance(value, str) and bool(_PRINT.fullmatch(value))
        elif name == STATE_SEEN:
            good = isinstance(value, dict) and all(
                held is True if key == FIRST_SIGHT else key in W.PERSON_KEYS and (isinstance(held, str) or (
                    isinstance(held, list) and all(isinstance(one, str) for one in held)))
                for key, held in value.items())
        elif name == STATE_MADE:
            good = (isinstance(value, dict) and sorted(value) == ["asked", "tool"] and isinstance(value["tool"], str)
                    and isinstance(value["asked"], str) and (not value["asked"] or bool(_ADDRESS.fullmatch(value["asked"]))))
        else:
            good = isinstance(value, list) and all(_proposal_shaped(one) for one in value)
        if not good:
            return False
    return True


def _proposal_shaped(one):
    """A kept proposal: the tool that sent it, its section, and its line, marked `unconfirmed`. A
    line that reads as the owner's is not one, and is never added to a record as if it were."""
    if not isinstance(one, dict) or sorted(one) != ["line", "section", "tool"]:
        return False
    tool, section, line = one["tool"], one["section"], one["line"]
    if not isinstance(tool, str) or section not in (HISTORY, OPEN) or not isinstance(line, str):
        return False
    if not line.startswith("- ") or not _ONE_LINE.fullmatch(line) or len(line) > LINE_MAX + 2:
        return False
    try:
        key, owners = _key(section, line[2:])
    except Exception:
        return False
    return key is not None and not owners


def _load_state(name):
    """One state file as a dict: {} when there is none. Raises _StateError when there is one and
    it is not what the gateway wrote, so that nobody takes it for an empty one."""
    try:
        fd = os.open(CFG.store_path(name), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return {}
    except OSError:
        raise _StateError(name)
    try:
        with os.fdopen(fd, "rb") as handle:
            raw = handle.read(STATE_MAX_BYTES + 1)
        if len(raw) > STATE_MAX_BYTES:
            raise ValueError("too long")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (OSError, ValueError, RecursionError):
        raise _StateError(name)
    if not _shaped(name, data):
        raise _StateError(name)
    return data


def _put(folder, name, data, mode=0o600):
    """Write one file whole: a temporary file beside it, then a rename over it. Raises OSError."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".whom-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, os.path.join(folder, name))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _state_bytes(name, data):
    """A state file as it is written. Raises _StateError for one `_load_state` would refuse to
    read: too long, or not the shape the gateway keeps."""
    try:
        raw = (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8")
    except (TypeError, ValueError):
        raise _StateError(name)
    if len(raw) > STATE_MAX_BYTES or not _shaped(name, data):
        raise _StateError(name)
    return raw


def _save_state(name, data):
    raw = _state_bytes(name, data)
    try:
        _put(CFG.store(), name, raw)
    except (OSError, ValueError):
        raise _StateError(name)


@contextlib.contextmanager
def _locked():
    """One writer at a time: every change to a person's file or to the state is made inside."""
    try:
        os.makedirs(CFG.store(), mode=0o700, exist_ok=True)
        fd = os.open(CFG.store_path(LOCK_NAME), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError:
        raise _StateError(LOCK_NAME)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError:
            raise _StateError(LOCK_NAME)
        yield
    finally:
        os.close(fd)


def _person_values(meta):
    """Every person key of a file as the gateway keeps it: text, or a list of text; a key the file
    lacks is empty, so that a value the owner types in later is seen as theirs."""
    out = {}
    for key in W.PERSON_KEYS:
        value = meta.get(key)
        if key in W.LIST_KEYS:
            out[key] = [str(one) for one in (value if isinstance(value, list) else [] if value in (None, "") else [value])]
        else:
            out[key] = "" if value is None else str(value)
    return out


def _sighted(meta):
    """`_person_values` for a file no write by Exo or a job has yet compared with a record: marked
    FIRST_SIGHT, since which of its values a program wrote is not known (`_last_seen`)."""
    return dict(_person_values(meta), **{FIRST_SIGHT: True})


def _last_seen(kept, old, new):
    """What the merge is told a program last wrote to a file, for a write by Exo or a job.

    A file such a write has compared before: what the gateway kept then. A file it has not (kept at
    first sight only, or never seen: every file an earlier release saved): nobody knows which of its
    values a program wrote, so a single value it holds that differs from the fresh record's is the
    owner's. The merge is told the program last wrote the fresh record's value: it logs the file's
    as the owner's edit, dated the day of the refresh, and the value then stands until evidence
    dated later. Not so for a value that already differs from the one kept at first sight (that
    edit is found as it is), for a key either side lacks, or for a list, which a refresh only adds
    to. A key with a change entry in the file's log is dated by that entry, whatever is said here."""
    held = _person_values(old["meta"])
    if kept is not None and not kept.get(FIRST_SIGHT):
        return kept
    out = {key: value for key, value in (held if kept is None else kept).items() if key != FIRST_SIGHT}
    offered = _person_values(new["meta"])
    for key in W.PERSON_KEYS:
        if key in W.LIST_KEYS or not held[key] or not offered[key]:
            continue
        if _same(out.get(key, held[key])) == _same(held[key]):
            out[key] = offered[key]
    return out


def _first_sight(slug, raw):
    """Keep the person keys of a WHOM file the gateway has not seen before, as it holds them now,
    and the fingerprint of its Private section. From then on a value the owner types over is told
    from the one the file had, and a change to Private from no change. A read is never stopped by
    it: when the state cannot be read or written, nothing is kept and nothing replaced."""
    try:
        if slug in _load_state(STATE_SEEN) and slug in _load_state(STATE_PRIVATE):
            return
        with _locked():
            _seed(slug, raw)
    except Exception:
        return


def _seed(slug, raw):
    """`_first_sight` for a caller that already holds the lock. Each of the two is kept only when
    the file can be read for it; the fingerprint only while Private change entries are on for the
    file, as a write keeps it."""
    try:
        text = raw.decode("utf-8")
        meta = W.parse(text)["meta"]
    except Exception:
        return
    try:
        seen = _load_state(STATE_SEEN)
        if slug not in seen:
            seen[slug] = _sighted(meta)
            _save_state(STATE_SEEN, seen)
    except Exception:
        pass
    try:
        prints = _load_state(STATE_PRIVATE)
        if slug not in prints and _entries_on(meta):
            prints[slug] = _private_print(text)
            _save_state(STATE_PRIVATE, prints)
    except Exception:
        return


def _layout(text):
    """(lines, start, end): the text split at its line ends (a line keeps its carriage return),
    and where the two `---` lines of its front matter are. None when it has no such block."""
    lines = text.split("\n")
    start = 0
    while start < len(lines) and not lines[start].lstrip("﻿").strip():
        start += 1
    if start >= len(lines) or lines[start].lstrip("﻿").strip() != "---":
        return None
    for end in range(start + 1, len(lines)):
        if lines[end].strip() == "---":
            return lines, start, end
    return None


def _private_body(text, headless=False):
    """[(line, mark)] for the lines under a WHOM file's Private heading, blank ones too, each with
    what the reader's outline says it is. The section is told as the reader tells it: from a
    heading that names Private to the next heading written exactly. Raises W.WhomError for a text
    with no front matter, unless `headless`: then all of it is read as the body."""
    try:
        body = W._split(text)[1]
    except W.WhomError:
        if not headless:
            raise
        body = text.lstrip("\ufeff").replace("\r\n", "\n").split("\n")
    out, inside = [], False
    for line, mark in zip(body, W._outline(body)):
        named = bool(mark and mark[0] == "owner" and re.match(r"private\b", re.sub(r"^[\W_]+", "", mark[2]).lower()))
        if named or (mark and (mark[0] == "section" or (mark[0] == "owner" and re.match(r"## \S", line)))):
            inside = named
        elif inside:
            out.append((line, mark))
    return out


def _private_section(text, headless=False):
    """The lines of a WHOM file's Private section that are not blank, each stripped."""
    return [line.strip() for line, _ in _private_body(text, headless) if line.strip()]


def _private_print(text):
    """The fingerprint of a WHOM file's Private section: sha256 of its lines that are not blank,
    each stripped, joined by a line end. It is kept in the gateway's state and never in a file."""
    return hashlib.sha256("\n".join(_private_section(text)).encode("utf-8")).hexdigest()


def _logged_line(text, line, date):
    """A WHOM file's text with `line` in its History log as the newest entry of `date`: above every
    dated entry of that date or before it, below what is dated later. A file with no History
    section gains one, where the format puts it. None when the text has no front matter."""
    found = _layout(text)
    if not found:
        return None
    lines, _, end = found
    cr = "\r" if lines[end].endswith("\r") else ""
    first = end + 1
    marks = W._outline([one.rstrip("\r") for one in lines[first:]])
    heads = [n for n, mark in enumerate(marks) if mark and mark[0] in ("section", "owner")]

    def after(n):
        return min([head for head in heads if head > n], default=len(marks))

    history = [n for n in heads if marks[n] == ("section", HISTORY)]
    if history:
        at, last = None, history[0]
        for n in range(history[0] + 1, after(history[0])):
            one = lines[first + n].rstrip("\r")
            if one.startswith("- "):
                entry = W.read_entry(_item(one[2:].strip()))
                if entry["date"] and entry["date"] <= date:
                    at = n
                    break
            if one.strip():
                last = n
        lines.insert(first + (last + 1 if at is None else at), line + cr)
        return "\n".join(lines)
    later = [n for n in heads if marks[n] in (("section", OPEN), ("section", "Mutual"))]
    who = [n for n in heads if marks[n] == ("section", WHO)]
    at = first + (later[0] if later else after(who[0]) if who else heads[0] if heads else len(marks))
    while at > first and not lines[at - 1].strip():
        at -= 1  # back over the blank lines, so the new section sits right under what is above it
    block = ([cr] if at > first else []) + ["## History" + cr, line + cr]
    if at < len(lines) and lines[at].strip():
        block.append(cr)
    lines[at:at] = block
    return "\n".join(lines)


# ── the writes ──────────────────────────────────────────────────────────────────────────────────
def slug_for(name):
    """The file name a person's name gives: lowercase, every run of other characters a `-`."""
    slug = re.sub(r"[\W_]+", "-", (name or "").lower(), flags=re.UNICODE).strip("-")[:80].strip("-")
    return slug if slug and _SLUG.fullmatch(slug) else "person"


def _taken(slug):
    """Whether a file of either kind has this slug. A new WHOM file never takes the slug of a
    people file: it would answer in that file's place."""
    return any(_folder(kind) and os.path.lexists(os.path.join(_folder(kind), slug + SUFFIX[kind]))
               for kind in (WHOM, PEOPLE))


def _free_slug(base):
    """`base`, or `base-2`, `base-3` ... : the first that no file has."""
    slug, n = base, 1
    while _taken(slug):
        n += 1
        slug = "%s-%d" % (base, n)
    return slug


def _why(tool, op, person, why):
    """Record a refusal and answer with the fixed words that say why."""
    _recorded(tool, op, person, NONE, True)
    return Answer(REFUSED, why)


def _is_person(person):
    return isinstance(person, str) and bool(
        _SLUG.fullmatch(person.strip()) or (len(person) <= 320 and _ADDRESS.fullmatch(person.strip())))


class _NotARecord(Exception):
    """What an outside tool sent cannot be made into a proposal. `why` is the fixed words for it."""

    def __init__(self, why=WHY_RECORD):
        Exception.__init__(self, why)
        self.why = why


def _marked(line, tag):
    """A Who or History line (without its `- `) marked `unconfirmed` as the reader writes the mark:
    last, before the source tags. A line with no source tag gets `tag`. None for a line of no words."""
    run = W._tag_run(line)
    words, tags = (line[:run[0]].rstrip(), run[1].strip()) if run else (line.strip(), tag)
    if not W.UNCONFIRMED.sub("", words).strip():
        return None
    if not W.UNCONFIRMED.search(words):
        words += " (unconfirmed)"
    return "%s %s" % (words, tags)


def _outsiders(sources):
    """Refuse a line that says the owner, or a refresh, is its source: an outside tool is neither."""
    if any(_same(source["label"]) in OWNER_LABELS for source in sources):
        raise _NotARecord()


def _proposal(new, old, tool, today):
    """What an outside tool's record proposes, as (meta, lines): the front matter of the record
    the merge is given, and [(section, line)] for History and Open.

    Nothing of the record is used but its `owner`, its `as_of` as the date of a tag, its person
    keys and its Who, History and Open lines. Every line is marked `unconfirmed`. A person key
    never reaches the front matter: one that differs from the file's is a `Changed:` line in
    History to check. A Who line is a History line labelled `Who:`: the Who section is filled by
    a program only while it is empty, and a proposal must not take it. A History line with no date
    and no label takes the date of its first source tag: every refresh replaces an undated line
    that has no label, so the owner could not keep one by confirming it. No line is longer than
    LINE_MAX. Left out: the title, a Mutual entry (the format has no mark for one), a line
    under another line, text outside the list items, a change entry (a fresh record's is evidence,
    and a proposal is not), an Open line already settled, and every other key and section.
    `old` is the parsed file, or None for a person with no file. Raises _NotARecord."""
    sent, held = new["meta"], (old["meta"] if old else {})
    if sent.get("identity") not in W.KNOWN or not all(
            isinstance(sent.get(key), str) and sent[key].strip() and _ONE_LINE.fullmatch(sent[key]) for key in ("owner", "name")):
        raise _NotARecord()
    stamp = str(sent.get("as_of") or "")
    if not re.fullmatch(W.DATE, stamp) or stamp > today:
        stamp = today
    label = "proposal" if tool.lower() in OWNER_LABELS else tool
    tag = "[%s %s]" % (label, stamp)
    lines = []
    for key in W.PERSON_KEYS:
        offered = sent.get(key)
        if offered in (None, "", []) or (key == "name" and not old):
            continue
        mine = held.get(key)
        words = W._difference(key, mine if mine not in (None, "", []) else [] if key in W.LIST_KEYS else "", offered)
        if words:
            # No double quote: the line must not turn a file without quotes into one with them.
            words = re.sub("[%s]" % re.escape(W.QUOTE_MARKS), "'", words).rstrip(".")
            lines.append((HISTORY, "Changed: %s. (unconfirmed) %s" % (words, tag)))
    for item in new["sections"].get(HISTORY, []):
        entry = W.read_entry(_item(item["line"]))
        if W.read_change(entry):
            continue
        _outsiders(entry["sources"])
        line = _marked(item["line"], tag)
        if line and not entry["date"] and not entry["label"]:
            dates = [source["date"] for source in entry["sources"] if source["date"] <= today]
            line = "%s: %s" % (dates[0] if dates else stamp, line)
            if W.read_change(W.read_entry(_item(line))):
                continue  # with a date it reads as a change entry, and a proposal is never one
        if line:
            lines.append((HISTORY, line))
    for item in new["sections"].get(OPEN, []):
        entry = W.read_open(_item(item["line"]))
        if entry is None or entry["unknown"]:
            raise _NotARecord()
        if entry["state"] != "open":
            continue
        _outsiders(entry["sources"])
        entry.update({"confirmed": False, "from": None, "marks": [],
                      "sources": entry["sources"] or [{"label": label, "date": stamp}]})
        lines.append((OPEN, W._open_line(entry)))
    for item in new["sections"].get(WHO, []):
        _outsiders(W.read_who(_item(item["line"]))["sources"])
        line = _marked(item["line"], tag)
        if line:
            lines.append((HISTORY, "Who: " + line))
    for section, line in lines:
        if len(line) > LINE_MAX:
            raise _NotARecord(WHY_LINE)
        if not _ONE_LINE.fullmatch(line) or _key(section, line)[1]:
            raise _NotARecord()  # a line the reader would take for the owner's is not proposed
    # The front matter: the file's own bookkeeping keys, so that the merge changes none of them,
    # and the file's own name. `as_of` is the file's own too: an outside tool never moves it, or a
    # record of Exo's dated before the tool's write would be taken for an old one and left out.
    # (What the file holds dated after its `as_of` is handed back to the merge in `_write`.) A new
    # file takes the date of the tool's record, today at the latest.
    meta = {"whom": held.get("whom") or W.VERSION, "owner": sent.get("owner"),
            "as_of": str(held.get("as_of") or "") if old else stamp}
    for key in ("fresh_until", "identity", "quotes", "purpose"):
        if held.get(key) not in (None, ""):
            meta[key] = held[key]
    if not old:
        meta.update({"identity": "probable", "quotes": "no"})
    meta["name"] = held.get("name") if old else " ".join(str(sent["name"]).split())
    if not _ONE_LINE.fullmatch(str(meta["name"] or "")) or len(str(meta["name"])) > 200:
        raise _NotARecord()
    return meta, lines


def _programs(old, today):
    """The lines of a file that are a program's and that a merge replaces with the fresh record's:
    History's summary lines, its labeled lines marked `unconfirmed` and what is dated after today,
    and Open's lines marked `unconfirmed`. An outside tool's record is given them back, so that its
    write adds to the file and takes nothing of a program's away. [(section, item)]."""
    out = []
    for item in old["sections"].get(HISTORY, []):
        entry = W.read_entry(_item(item["line"]))
        if (entry["date"] and entry["date"] > today) or (not entry["date"] and not (entry["label"] and entry["confirmed"])):
            out.append((HISTORY, item))
    for item in old["sections"].get(OPEN, []):
        entry = W.read_open(_item(item["line"]))
        if entry is not None and entry["state"] == "open" and not entry["confirmed"]:
            out.append((OPEN, item))
    return out


def _held(record):
    """{key: owners} for the History and Open lines a parsed file holds."""
    out = {}
    for section in (HISTORY, OPEN):
        for item in record["sections"].get(section, []):
            key, owners = _key(section, item["line"])
            if key is not None:
                out[key] = out.get(key, False) or owners
    return out


def _numbered(items):
    """Open items with ids that differ, and no pointer at a Mutual entry: a merge gives each line
    it adds an id of the file's own."""
    out = []
    for n, item in enumerate(items, 1):
        entry = W.read_open(_item(item["line"]))
        if entry is None:
            continue
        entry.update({"id": "O%d" % n, "from": None})
        out.append({"line": W._open_line(entry), "sub": []})
    return out


def _with(record, additions, renumber):
    """A parsed record with lines added to its History and Open, each once: a line whose key the
    record already holds is not added. `additions` is [(section, item)]. `renumber` gives the Open
    lines ids of their own; it is for a record the gateway builds, never for one Exo or a job
    sent, whose lines are passed on as they are."""
    seen = set(_held(record))
    for section, item in additions:
        key = _key(section, item["line"])[0]
        if key is None or key in seen:
            continue
        seen.add(key)
        record["sections"].setdefault(section, []).append(item)
    if renumber and record["sections"].get(OPEN):
        record["sections"][OPEN] = _numbered(record["sections"][OPEN])
    return record


def _history_span(text):
    """(lines, start, stop): the text split at its line ends, and where the lines under its
    `## History` heading are, told as the reader tells a section. start == stop when it has none."""
    found = _layout(text)
    if not found:
        return text.split("\n"), 0, 0
    lines, _, end = found
    first = end + 1
    marks = W._outline([one.rstrip("\r") for one in lines[first:]])
    heads = [n for n, mark in enumerate(marks) if mark and mark[0] in ("section", "owner")]
    for n in heads:
        if marks[n] == ("section", HISTORY):
            return lines, first + n + 1, first + min([head for head in heads if head > n], default=len(marks))
    return lines, 0, 0


def _without_new_changes(merged, text):
    """A merge's result without the change entries it added to History. An outside tool's record
    carries no person key and no dated evidence, so a change entry the merge adds can only be the
    merge logging an edit of the owner's. Only the History section is looked at, in the file
    before (`text`) and in the result: a line anywhere else is never touched here. Lines are
    counted, not looked up: when the result's History holds a change line more often than the
    file's History did (an edit that reads the same as one already logged), the copies beyond the
    file's own are taken out, from the top, where the merge puts what is new."""
    before, start, stop = _history_span(text)
    had = collections.Counter(line.rstrip("\r") for line in before[start:stop])
    lines, start, stop = _history_span(merged)
    extra = collections.Counter(line.rstrip("\r") for line in lines[start:stop]) - had
    kept = lines[:start]
    for line in lines[start:stop]:
        bare = line.rstrip("\r")
        if extra[bare] > 0 and bare.startswith("- ") and W.read_change(W.read_entry(_item(bare[2:].strip()))):
            extra[bare] -= 1
            continue
        kept.append(line)
    return "\n".join(kept + lines[stop:])


def _baseline(record):
    """What Exo's or a job's record becomes as a person's first file: a baseline. A file's starting
    values are not changes, so every History entry that reads as a change entry is left out (in a
    fresh record such an entry is the evidence a refresh weighs, and a new file has no value for it
    to weigh against), and `since`, the day the file's values are known from, is the record's
    `as_of`, placed after it as a refresh places it. Every other line is as sent: the summary lines,
    the scheduled entries and any other dated entry of History among them. `record` is a parsed
    record that passed the reader's record lint, so it holds nothing that `W.render` leaves out."""
    meta = {}
    for key, value in record["meta"].items():
        if key != "since":
            meta[key] = value
        if key == "as_of":
            meta["since"] = value
    sections = dict(record["sections"])
    kept = [one for one in sections.get(HISTORY, []) if W.read_change(W.read_entry(one)) is None]
    if kept:
        sections[HISTORY] = kept
    else:
        sections.pop(HISTORY, None)
    return dict(record, meta=meta, sections=sections)


def _owners_front(record):
    """The front matter of a parsed file without the keys a merge writes: what is the owner's."""
    return {key: value for key, value in record["meta"].items() if key not in W.PROGRAM_KEYS and key != "since"}


def _entries_on(meta):
    """Whether a change to this file's Private section is logged: the owner's setting is not false,
    and the file's front matter does not say `private_log: off`."""
    state, data = load_settings()
    if state == "ok" and data.get(ENTRIES_SETTING, True) is False:
        return False
    return str(meta.get(ENTRIES_KEY, "")).strip().lower() not in OFF


def write_answer(person, fresh, caller):
    """`write`, with why there is no answer: Answer(status, value). For "ok" the value is {"slug",
    "created", "written"}; for "refused" it is the fixed words that say why, or None."""
    op = "write"
    tool, level = tool_name(caller), level_of(caller)["level"]
    if level == NONE:
        return _refuse(tool, op, _asked(person))  # no file is opened for a caller with no level
    try:
        if not isinstance(fresh, str) or len(fresh.encode("utf-8")) > FILE_MAX_BYTES:
            raise ValueError("not a record")
        new = W.parse(fresh)
    except Exception:
        return _why(tool, op, _asked(person), WHY_RECORD)
    try:
        with _locked():
            return _write(tool, level, person, fresh, new)
    except _StateError:
        return _why(tool, op, _asked(person), WHY_STATE)


def _write(tool, level, person, fresh, new):
    op, today = "write", datetime.date.today().isoformat()
    trusted = tool == EXO or bool(_JOB.fullmatch(tool))  # Exo and a fleet job: merged as a record, not as a proposal
    state, found = _locate(person)
    if state == SEVERAL:
        return _why_about(tool, op, _asked(person), WHY_SEVERAL, found)
    if found and found[1] == PEOPLE:
        return _why(tool, op, found[0], WHY_ANNOTATE)
    if found and _front_unread(found[2]):
        return _why_about(tool, op, found[0], WHY_INVALID, [found[0]])
    if not found and not _is_person(person):
        if not _recorded(tool, op, UNNAMED, NONE, False):
            return Answer(REFUSED, None)
        return Answer(NO_PERSON, None)
    proposals, seen, prints = _load_state(STATE_PROPOSALS), _load_state(STATE_SEEN), _load_state(STATE_PRIVATE)
    made = _load_state(STATE_MADE)
    before = json.dumps([proposals, seen, prints, made], sort_keys=True)
    for slug in [slug for slug in made if not os.path.isfile(os.path.join(CFG.whom_dir(), slug + SUFFIX[WHOM]))]:
        del made[slug]  # the file is gone, and what was kept about it with it
    address = person.strip().lower() if "@" in person else ""
    if not found and address:
        # A file a write made for this address, which does not hold the address itself: the same
        # address is sent to the same file. Only a write is routed so: no read looks here.
        routed = sorted(slug for slug, entry in made.items() if entry["asked"] == address)
        if routed and (not trusted or slug_for(new["meta"].get("name")) == routed[0]):
            found = (routed[0], WHOM, os.path.join(CFG.whom_dir(), routed[0] + SUFFIX[WHOM]))
        elif routed:
            # Exo's or a job's record goes to a tool-made file only when its own name gives that
            # file's slug. A tool never chooses the name of the file a trusted write lands in: this
            # write makes its own file, the tool's stays apart, and the address is no longer
            # kept for it (the new file holds the address, or is kept by it below).
            for slug in routed:
                made[slug]["asked"] = ""
    asked = found[0] if found else _asked(person)
    text = old = None
    compared = False
    if found:
        raw, whole = _slurp(found[2])
        try:
            if raw is None or not whole:
                raise ValueError("not read whole")
            text = raw.decode("utf-8")
            old = W.parse(text)
            was_private = _private_print(text)
        except Exception:
            return _why(tool, op, asked, WHY_FILE)
    else:
        # A record that lists an address some file already holds is not about someone new. A second
        # file for it could answer in the first one's place.
        listed = _addresses(new["meta"]) | ({address} if address else set())
        if any(_locate(one)[0] != NOWHERE for one in sorted(listed)):
            return _why(tool, op, asked, WHY_ADDRESS)
        if not trusted and sum(1 for entry in made.values() if entry["tool"] == tool) >= TOOL_FILES_MAX:
            return _why(tool, op, asked, WHY_TOOL_FILES)

    # ── the record the merge is given ──
    sent = []
    try:
        if trusted:
            if W.lint(fresh) or (not found and new["meta"].get("identity") not in W.KNOWN):
                raise _NotARecord()
            given = new
            if not found:
                # A first save is a baseline (`_baseline`); it is linted as a file below.
                given = _baseline(new)
                fresh = W.render(given)
        else:
            uids = [_same(record["meta"]["uid"]) for record in (old, new) if record and record["meta"].get("uid") not in (None, "")]
            if found and len(uids) == 2 and uids[0] != uids[1]:
                return _why(tool, op, asked, WHY_OTHER)  # as the merge refuses it: the record is about someone else
            if not found and CFG.owner_name().strip() and _same(CFG.owner_name()) != _same(new["meta"].get("owner") or ""):
                return _why(tool, op, asked, WHY_OTHER)
            meta, sent = _proposal(new, old, tool, today)
            given = {"meta": meta, "title": meta["name"], "notes": [], "sections": {}}
            if found:
                _with(given, _programs(old, today), True)
    except _NotARecord as error:
        return _why(tool, op, asked, error.why)
    except Exception:
        return _why(tool, op, asked, WHY_RECORD)

    # ── what the file logged after the record's own date ──
    # The merge keeps a file's dated entry only up to the fresh record's `as_of`: a later one it
    # takes for something scheduled, and drops. A record built yesterday and written today would so
    # erase a note the owner made today. Each such entry, up to the gateway's today, is handed
    # back with the record, and the merge adds it to the log again. (A change entry cannot be
    # handed back, the merge never copies one; the check on the log below stops that write.)
    dated = str(given["meta"].get("as_of") or "")
    back = []
    if found and re.fullmatch(W.DATE, dated):
        for item in old["sections"].get(HISTORY, []):
            entry = W.read_entry(_item(item["line"]))
            if entry["date"] and dated < entry["date"] <= today and not W.read_change(entry):
                back.append((HISTORY, item))

    # ── the proposals this file holds: one the owner confirmed, settled or deleted is let go ──
    slug = found[0] if found else None
    pending = []
    if found:
        holds = _held(old)
        pending = [one for one in proposals.get(slug, [])
                   if holds.get(_key(one["section"], one["line"][2:])[0]) is False]
    offered = pending + [{"tool": tool, "section": section, "line": "- " + line} for section, line in sent]
    if len(offered) > PROPOSALS_MAX:
        return _why(tool, op, asked, WHY_FULL)
    try:
        if offered or back or not trusted:
            fresh = W.render(_with(given, back + [(one["section"], _item(one["line"][2:])) for one in offered], not trusted))
        if found and trusted:
            sent_now = W.parse(fresh)
            merged = W.merge(text, fresh, last_seen=_last_seen(seen.get(slug), old, sent_now))
            # Whether the merge weighed the record at all: it hands the file back unread for a
            # record of a person the producer no longer knows, or one dated before the file.
            dates = [str(record["meta"].get("as_of") or "") for record in (sent_now, old)]
            compared = (sent_now["meta"].get("identity") in W.KNOWN and bool(re.fullmatch(W.DATE, dates[0]))
                        and not (re.fullmatch(W.DATE, dates[1]) and dates[0] < dates[1]))
        elif found:
            # An outside write never finds or logs an edit of the owner's: the next write by Exo or
            # a job does, and dates it. The merge is told the file is as it was last seen; an edit
            # it still finds, from the file's own log, is taken out of its result again.
            merged = _without_new_changes(W.merge(text, fresh, last_seen=_person_values(old["meta"])), text)
        else:
            merged = fresh if fresh.endswith("\n") else fresh + "\n"
        after, moved = W.parse(merged), not found or merged != text
    except W.WhomError:
        return _why(tool, op, asked, WHY_OTHER)  # the merge refuses a record made for another owner or person
    except Exception:
        return _why(tool, op, asked, WHY_RECORD)

    # ── a change to Private since the last write is logged, and nothing of it ──
    # Only by a write of Exo's or a job's: an outside write logs nothing of the owner's and leaves
    # the fingerprint as it is, so that the next trusted write finds the change and dates it.
    if found and not trusted:
        if _entries_on(after["meta"]):
            prints.setdefault(slug, was_private)  # first sight only
    elif not _entries_on(after["meta"]):
        prints.pop(slug, None)
    elif found:
        if prints.get(slug) not in (None, was_private):
            date = str(after["meta"].get("as_of") or "")
            date = date if re.fullmatch(W.DATE, date) and date <= today else today
            line = W.private_change_line(date, "owner")
            if line not in [one.rstrip("\r") for one in merged.split("\n")]:
                merged = _logged_line(merged, line, date) or merged
        prints[slug] = was_private

    if len(merged.encode("utf-8")) > FILE_MAX_BYTES:
        return _why(tool, op, asked, WHY_SIZE)  # a longer file could not be read again, by anyone
    try:
        after = W.parse(merged)
        if found:
            # The log is only ever added to: every dated entry the file held, up to today, is in the result.
            holds = _held(after)
            for item in old["sections"].get(HISTORY, []):
                entry = W.read_entry(_item(item["line"]))
                if entry["date"] and entry["date"] <= today and _key(HISTORY, item["line"])[0] not in holds:
                    return _why(tool, op, asked, WHY_STALE)
        sound = not W.lint(merged, file=True)
        if found:
            # What no write may do: change the Private section. And what an outside tool's may not:
            # change a front-matter line other than the bookkeeping keys the merge writes.
            sound = sound and _private_print(merged) == was_private
            if not trusted:
                sound = sound and _owners_front(after) == _owners_front(old) and all(
                    after["meta"].get(key) == old["meta"].get(key) for key in W.PROGRAM_KEYS if key != "whom")
    except Exception:
        sound = False
    if not sound:
        return _why(tool, op, asked, WHY_LINT)

    if not found:
        base = slug_for(after["meta"].get("name"))
        beside = os.path.join(CFG.whom_dir(), base + SUFFIX[WHOM])
        if os.path.lexists(beside) and _front_unread(beside) is not False:
            # A file of this name whose front matter cannot be read (or that cannot be read at all)
            # may be this person's: a second file is never made beside it, where every later read
            # would find the new one.
            return _why_about(tool, op, base, WHY_INVALID, [base])
        slug = _free_slug(base)
        prints.pop(slug, None)
        if _entries_on(after["meta"]):
            prints[slug] = _private_print(merged)
    holds = _held(after)
    kept, known = [], set()
    for one in offered:
        key = _key(one["section"], one["line"][2:])[0]
        if holds.get(key) is False and key not in known:
            known.add(key)
            kept.append(one)
    proposals.pop(slug, None)
    if not trusted and TOOL_PROPOSALS_MAX < sum(
            1 for one in kept + [other for others in proposals.values() for other in others] if one["tool"] == tool):
        return _why(tool, op, asked, WHY_TOOL_FULL)
    if kept:
        proposals[slug] = kept
    # A file a write made is remembered until it holds the address it was asked by, or, asked by
    # no address, until Exo or a job has written to it.
    if not found:
        made[slug] = {"tool": tool, "asked": address}
    if slug in made and (made[slug]["asked"] in _addresses(after["meta"]) or (trusted and (found or not address))):
        del made[slug]
    if not found or compared:
        # What a write by Exo or a job compared and wrote, or a file a write made: a program's values.
        seen[slug] = _person_values(after["meta"])
    elif slug not in seen:
        # An outside write to a file the gateway has seen leaves what it saw alone, as above. So does
        # a merge that did not weigh the record (one older than the file): it has logged nothing, and
        # an edit of the owner's is still found at the next write. A file not seen before is kept as
        # at first sight.
        seen[slug] = _sighted(after["meta"])
    written = not found or merged != text
    states = ((STATE_PROPOSALS, proposals), (STATE_SEEN, seen), (STATE_PRIVATE, prints), (STATE_MADE, made))
    for name, data in states:
        _state_bytes(name, data)  # a state that could not be read back stops the write before the file is touched
    if not _recorded(tool, op, slug, level, False):
        return Answer(REFUSED, None)
    if written:
        try:
            _put(CFG.whom_dir(), slug + SUFFIX[WHOM], merged.encode("utf-8"))
        except (OSError, ValueError):
            return _why(tool, op, slug, WHY_FILE)
    # The file first, the state after it. If the state cannot be written the caller is told so.
    if json.dumps([proposals, seen, prints, made], sort_keys=True) != before:
        for name, data in states:
            _save_state(name, data)
    return Answer(OK, {"slug": slug, "created": not found, "written": written})


def write(person, fresh, caller):
    """Write a newly produced record for a person. Returns {"slug", "created", "written"}, and
    with "refused" (the words that say why) when nothing was written.

    `person` is a slug or an address. For a person with a WHOM file the record goes through the
    reader's merge, so nothing the owner wrote is lost and a replaced value stays in the log. For
    a person with no file a new `.whom.md` file is made, named from the record's `name`: from Exo's
    or a job's record, a baseline (`_baseline`). A people file is never written here: the answer
    names `annotate`.

    Exo's and a fleet job's record is merged as the record it is (for a person with no file, as
    the baseline the reader renders from it, never the bytes sent). Any other tool with a level writes a proposal
    (`_proposal`), which stays in the file across later writes until the owner confirms it (the
    line without its mark), settles it or deletes it."""
    answer = write_answer(person, fresh, caller)
    if answer.status == OK:
        return answer.value
    why = answer.value or ("no such person" if answer.status == NO_PERSON else "refused")
    return {"slug": None, "created": False, "written": False, "refused": why}


# ── annotate: the owner's own keys and a dated note, by Exo alone ───────────────────────────────
def _annotate_whom(text, keys, note, replace, today):
    """A WHOM file's text with each absent key added to its front matter and the note as a dated
    History entry. None when it cannot be done."""
    found = _layout(text)
    if not found:
        return None
    lines, start, end = found
    cr = "\r" if lines[end].endswith("\r") else ""
    was = []
    for key, value in keys.items():
        at = [n for n in range(start + 1, end) if ":" in lines[n] and lines[n].split(":", 1)[0].strip().lower() == key]
        if not at:
            lines.insert(end, "%s: %s%s" % (key, value, cr))
            end += 1
        elif key in replace:
            old = lines[at[0]].split(":", 1)[1].strip()
            if _unquoted(old) != value:
                lines[at[0]] = "%s: %s%s" % (key, value, cr)
                was.append((key, old or "empty"))
    line = "- %s: %s [owner %s]" % (today, _noted(note, was), today)
    entry = W.read_entry(_item(line[2:]))
    if not _ONE_LINE.fullmatch(line) or W.read_change(entry) or entry["date"] != today:
        return None  # the note would read as a change to a person key, or to the private notes
    return _logged_line("\n".join(lines), line, today)


def _noted(note, was):
    """The note, and after it the value each replaced key had: nothing is changed without a trace."""
    return note + "".join(" Before this, %s was %s." % pair for pair in was)


def _annotate_people(text, keys, note, replace, today):
    """A people file's text with each absent key added to its front matter and the note as one
    line under `## Interactions`. None when its front matter cannot be followed."""
    found = _layout(text)
    if _people_front(text)[0] is None or not found:
        return None
    lines, start, end = found
    cr = "\r" if lines[end].endswith("\r") else ""
    was = []
    for key, value in keys.items():
        at = [n for n in range(start + 1, end)
              if (_PEOPLE_LINE.fullmatch(lines[n].rstrip()) or [None, None])[1] == key]
        if not at:
            lines.insert(end, "%s: %s%s" % (key, value, cr))
            end += 1
        elif key in replace:
            below = lines[at[0] + 1] if at[0] + 1 < end else ""
            old = (_PEOPLE_LINE.fullmatch(lines[at[0]].rstrip()).group(2) or "").strip()
            if not old and below.strip() and (below[0] in " \t" or below.startswith("- ")):
                return None  # the key holds a list or a map: not a value to replace
            if _unquoted(old) != value:
                lines[at[0]] = "%s: %s%s" % (key, value, cr)
                was.append((key, old or "empty"))
    line = "- [%s] %s" % (today, _noted(note, was))
    heads = [n for n in range(end + 1, len(lines)) if lines[n].rstrip() == "## Interactions"]
    if heads:
        stop = next((n for n in range(heads[0] + 1, len(lines)) if re.match(r"#{1,2} ", lines[n])), len(lines))
        at = max([n for n in range(heads[0], stop) if lines[n].strip()]) + 1
        lines.insert(at, line + cr)
    else:
        at = len(lines)
        while at > end + 1 and not lines[at - 1].strip():
            at -= 1
        lines[at:at] = [cr, "## Interactions" + cr, line + cr]
    return "\n".join(lines)


def _new_people_file(name, address, keys, note, today):
    """The people file made for a person who has none: the form `exo-mesh-bedrock-apply` writes."""
    shown = '"%s"' % name.replace('"', "'") if re.search(r"[:#\[\]{}\"]|^['&*!|>%@`-]", name) else name
    front = ["name: %s" % shown, "org:", "title:", "type: other", 'email: "%s"' % address if address else "email:",
             "last_updated: %s" % today] + ["%s: %s" % pair for pair in keys.items()]
    return "\n".join(["---"] + front + ["---", "", "# %s" % name, "", "## Interactions", "- [%s] %s" % (today, note), ""])


def _people_slug(name):
    """A people file's name: the person's name in ASCII lowercase, every other run a `-`."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")


def annotate_answer(person, keys, note, caller, replace=(), name=None):
    """`annotate`, with why there is no answer: Answer(status, value). Raises ValueError for a key,
    a value, a note or a `replace` that annotate does not take; nothing is changed then."""
    op = "annotate"
    tool, level = tool_name(caller), level_of(caller)["level"]
    if tool != EXO or level != FILE:
        return _refuse(tool, op, _asked(person))  # Exo alone, with the whole-file level
    keys, replace = dict(keys or {}), tuple(replace or ())
    for key, value in keys.items():
        if not isinstance(key, str) or not _OWN_KEY.fullmatch(key) or key in W.DEFINED_KEYS or key in ADDRESS_KEYS:
            raise ValueError("a key is not one of the owner's own")
        if not isinstance(value, str) or not _OWN_VALUE.fullmatch(value):
            raise ValueError("a value is not plain text of one line")
    if any(key not in REPLACEABLE or key not in keys for key in replace):
        raise ValueError("only %s may be replaced, each with a value to set" % " and ".join(REPLACEABLE))
    if not isinstance(note, str) or not note.strip() or len(note) > 500 or not _ONE_LINE.fullmatch(note):
        raise ValueError("the note is one line of text")
    if name is not None and (not isinstance(name, str) or name != name.strip() or len(name) > 120
                             or not _ONE_LINE.fullmatch(name) or not _people_slug(name)):
        raise ValueError("the name is one line of text")
    note = note.strip()
    if W.read_change(W.read_entry(_item("2000-01-01: " + note))) or W.PRIVATE_ENTRY.match(note):
        # As a dated History entry the note would read as a change to a person key, or to the
        # private notes: the log of changes is the merge's to write, never a note's.
        raise ValueError("the note reads as a change entry")
    try:
        with _locked():
            return _annotate(tool, level, person, keys, note, replace, name)
    except _StateError:
        return _why(tool, op, _asked(person), WHY_STATE)


def _annotate(tool, level, person, keys, note, replace, name):
    op, today = "annotate", datetime.date.today().isoformat()
    state, found = _locate(person)
    if state == SEVERAL:
        return _why_about(tool, op, _asked(person), WHY_SEVERAL, found)
    if found and found[1] == WHOM and _front_unread(found[2]):
        return _why_about(tool, op, found[0], WHY_INVALID, [found[0]])
    if not found:
        if not _is_person(person) or name is None:
            if not _recorded(tool, op, _asked(person), NONE, False):
                return Answer(REFUSED, None)
            return Answer(NO_PERSON, None)
        address = person.strip() if "@" in person else ""
        slug = _people_slug(name)  # the new file is named from the name, never from the argument
        if not address and person.strip() != slug:
            # A slug that is not this name's own names nobody: a slip of the hand makes no file.
            if not _recorded(tool, op, _asked(person), NONE, False):
                return Answer(REFUSED, None)
            return Answer(NO_PERSON, None)
        if not CFG.people_dir() or not _SLUG.fullmatch(slug):
            return _why(tool, op, _asked(person), WHY_FILE)
        if _taken(slug):
            return _why(tool, op, slug, WHY_NAME)
        kind, text, out = PEOPLE, None, _new_people_file(name, address, keys, note, today)
        if _people_front(out)[0] is None:
            return _why(tool, op, slug, WHY_LINT)
    else:
        slug, kind, path = found
        raw, whole = _slurp(path)
        try:
            if raw is None or not whole:
                raise ValueError("not read whole")
            text = raw.decode("utf-8")
            if kind == WHOM:
                was_private = _private_print(text)
                out = _annotate_whom(text, keys, note, replace, today)
                sound = out is not None and not W.lint(out, file=True) and _private_print(out) == was_private
            else:
                out = _annotate_people(text, keys, note, replace, today)
                sound = out is not None and _people_front(out)[0] is not None
        except Exception:
            return _why(tool, op, slug, WHY_FILE)
        if not sound:
            return _why(tool, op, slug, WHY_LINT)
    if len(out.encode("utf-8")) > FILE_MAX_BYTES:
        return _why(tool, op, slug, WHY_SIZE)
    if not _recorded(tool, op, slug, level, False):
        return Answer(REFUSED, None)
    try:
        mode = 0o600
        if text is not None and kind == PEOPLE:
            mode = stat.S_IMODE(os.stat(path).st_mode)  # a people file keeps the mode its owner gave it
        _put(_folder(kind), slug + SUFFIX[kind], out.encode("utf-8"), mode)
    except (OSError, ValueError):
        return _why(tool, op, slug, WHY_FILE)
    if kind == WHOM:
        _seed(slug, raw)  # the file as it was before this call: annotate changes no person key
    return Answer(OK, {"slug": slug, "kind": kind, "created": text is None, "written": True})


def annotate(person, keys, note, caller, replace=(), name=None):
    """Add the owner's own keys and one dated note to a person's file. Exo only. Returns {"slug",
    "kind", "created", "written"}, and with "refused" when nothing was written.

    Each key that is absent is added to the front matter; a key that is present is left as it is.
    The one exception is the owner's own decision about BEDROCK: a key named in `replace` (only
    `bedrock` and `bedrock_confirmed`, each with a value in `keys`) is changed, and the value it
    had is written into the note line. The note is one line: a dated History entry `[owner DATE]`
    in a WHOM file, a line under `## Interactions` in a people file. A key the format defines (a
    person key, `pinned`, `owner` ...) and an address key are not annotate's to write.

    For a person with no file, and a `name`, a people file is made in the people directory."""
    answer = annotate_answer(person, keys, note, caller, replace, name)
    if answer.status == OK:
        return answer.value
    why = answer.value or ("no such person" if answer.status == NO_PERSON else "refused")
    return {"slug": None, "kind": None, "created": False, "written": False, "refused": why}


# ── the proposals the gateway holds ─────────────────────────────────────────────────────────────
def proposals_answer(caller, person=None, drop=None):
    """`proposals`, with why there is no answer: Answer(status, value). Raises ValueError for a
    `drop` that is not the number of a proposal."""
    op = "proposals"
    tool, level = tool_name(caller), level_of(caller)["level"]
    if tool != EXO or level != FILE:
        return _refuse(tool, op, _asked(person) if person else EVERYONE)
    try:
        with _locked():
            held = _load_state(STATE_PROPOSALS)
            slug = None
            if person is not None:
                state, found = _locate(person)
                if state == SEVERAL:
                    return _why_about(tool, op, _asked(person), WHY_SEVERAL, found)
                slug = found[0] if found else person.strip() if isinstance(person, str) and person.strip() in held else None
                if slug is None:
                    if not _recorded(tool, op, _asked(person), NONE, False):
                        return Answer(REFUSED, None)
                    return Answer(NO_PERSON, None)
            if drop is not None:
                if slug is None or not isinstance(drop, int) or isinstance(drop, bool) or not 1 <= drop <= len(held.get(slug, [])):
                    raise ValueError("no proposal has that number")
                del held[slug][drop - 1]
                if not held[slug]:
                    del held[slug]
                if not _recorded(tool, op, slug, level, False):
                    return Answer(REFUSED, None)
                _save_state(STATE_PROPOSALS, held)
                return Answer(OK, {"slug": slug, "dropped": 1, "pending": len(held.get(slug, []))})
            if not _recorded(tool, op, slug or EVERYONE, level, False):
                return Answer(REFUSED, None)
            return Answer(OK, [{"slug": one, "n": n, "tool": kept["tool"], "section": kept["section"]}
                               for one in sorted(held) if slug in (None, one)
                               for n, kept in enumerate(held[one], 1)])
    except _StateError:
        return _why(tool, op, _asked(person) if person else EVERYONE, WHY_STATE)


def proposals(caller, person=None, drop=None):
    """The proposals the gateway holds, for Exo only: [{"slug", "n", "tool", "section"}], one for
    each proposed line, of one person or of everyone. It names whose file, which tool and which
    section, and never the line: the line is in the file, for a caller that may read the file.

    `drop=N`, with a person, lets go of that person's proposal number N and returns {"slug",
    "dropped", "pending"}. Nothing is taken out of the file: the line stays there until the owner
    deletes it, or until the next refresh, which keeps only the dated entries of the log."""
    answer = proposals_answer(caller, person, drop)
    return answer.value if answer.status == OK else None


# ── the command ─────────────────────────────────────────────────────────────────────────────────
USAGE = ("read PERSON | header PERSON [--field KEY [--every]] | headers | withheld | search -E PATTERN | levels | write PERSON < RECORD | "
         "annotate PERSON [--set KEY=VALUE]... [--replace KEY]... [--name NAME] --note TEXT | proposals [PERSON] [--drop N] | "
         "check-draft [--to ADDRESS,...] < DRAFT")
# The options, and the one op each belongs to.
_OPTIONS = {"field": "header", "every": "header", "pattern": "search", "sets": "annotate", "replace": "annotate", "note": "annotate",
            "name": "annotate", "drop": "proposals", "to": "check-draft"}


def _parser():
    parser = argparse.ArgumentParser(
        prog="exo-mail whom-gateway",
        description="Read or write a person's WHOM file, or people file, at the level the owner gave the tool named by --as.",
        epilog="Exit codes: 0 answered, 3 no such person, 4 refused or blocked, 2 usage.")
    parser.add_argument("op", choices=OPS, help=USAGE)
    parser.add_argument("person", nargs="?", help="a slug, or an address")
    parser.add_argument("--as", dest="caller", default=None, metavar="TOOL",
                        help="the tool that asks: exo, job:<name>, or another tool's name. Without it the caller is unidentified.")
    parser.add_argument("--field", default=None, metavar="KEY", help="header: print the value of one key")
    parser.add_argument("--every", action="store_true", default=None,
                        help="header --field: the key's value from every file of the person, a shadowed people file included (file level only)")
    parser.add_argument("-E", dest="pattern", default=None, metavar="PATTERN", help="search: a regular expression")
    parser.add_argument("--set", dest="sets", action="append", default=None, metavar="KEY=VALUE",
                        help="annotate: add this key of the owner's own if the file lacks it (repeatable)")
    parser.add_argument("--replace", action="append", default=None, metavar="KEY",
                        help="annotate: change the key even if it is present; only bedrock and bedrock_confirmed (repeatable)")
    parser.add_argument("--note", default=None, metavar="TEXT", help="annotate: the one dated line to add")
    parser.add_argument("--name", default=None, metavar="NAME", help="annotate: the person's name, to make a people file for someone with none")
    parser.add_argument("--drop", type=int, default=None, metavar="N", help="proposals: let go of the person's proposal number N")
    parser.add_argument("--to", default=None, metavar="ADDRESS,...",
                        help="check-draft: the addresses the draft goes to; without it the draft is checked whoever it is for")
    return parser


def _say(op, what):
    sys.stderr.write("whom-gateway: %s: %s\n" % (op, what))


def _print(text):
    sys.stdout.buffer.write(text.encode("utf-8", "surrogateescape"))
    sys.stdout.buffer.flush()


def _field(value):
    """One front-matter value as lines of text: a list is one item to a line."""
    def one(item):
        return {True: "true", False: "false"}.get(item, str(item)) if isinstance(item, bool) else str(item)
    if value is None:
        return ""
    return "".join(one(item) + "\n" for item in (value if isinstance(value, list) else [value]))


def _well_asked(args):
    """Whether the words of the command fit its op."""
    op = args.op
    if any(getattr(args, option) is not None and op != owner for option, owner in _OPTIONS.items()):
        return False
    if op in ("read", "header", "write", "annotate") and not args.person:
        return False
    if op in ("headers", "withheld", "search", "levels", "check-draft") and args.person:
        return False
    if (op == "search" and args.pattern is None) or (op == "annotate" and args.note is None):
        return False
    if args.every and args.field is None:
        return False  # --every answers for one key
    return not (op == "proposals" and args.drop is not None and not args.person)


def _run(args):
    op, caller = args.op, args.caller
    if not _well_asked(args):
        _say(op, "usage: " + USAGE)
        return EXIT_USAGE
    fault = settings_fault()
    if fault:
        _say(op, fault)  # said at every call: under such settings nobody is answered, Exo included
    if op == "levels":
        _print(json.dumps(level_of(caller)) + "\n")
        return EXIT_OK
    if op == "check-draft":
        raw = sys.stdin.buffer.read(DRAFT_MAX_BYTES + 1)
        answer = check_draft_answer([one.strip() for one in (args.to or "").split(",") if one.strip()],
                                    _text(raw) if len(raw) <= DRAFT_MAX_BYTES else None, caller)
        _print(json.dumps(answer.value) + "\n")
        if answer.status != OK:
            _say(op, "refused: " + WHY_CHECK)
        return EXIT_REFUSED if answer.value["blocked"] else EXIT_OK
    if op == "read":
        answer = read_answer(args.person, caller)
        text = answer.value
    elif op == "header" and args.every:
        answer = header_every_answer(args.person, args.field, caller)
        if answer.status == OK:
            text = "".join(_field(value) for value in answer.value)
    elif op == "header":
        answer = header_answer(args.person, caller)
        if answer.status == OK:
            text = _field(answer.value["meta"].get(args.field)) if args.field is not None else json.dumps(answer.value) + "\n"
    elif op == "headers":
        answer = headers_answer(caller)
        if answer.status == OK:
            text = "".join(json.dumps(one) + "\n" for one in answer.value)
    elif op == "withheld":
        answer = withheld_answer(caller)  # file level only; one entry, person "*"
        if answer.status == OK:
            text = "".join(slug + "\n" for slug in answer.value)
    elif op == "search":
        try:
            answer = search_answer(args.pattern, caller)
        except ValueError:
            _say(op, "the pattern is not a regular expression")
            return EXIT_USAGE
        if answer.status == OK:
            text = "".join("%s\t%s\n" % pair for pair in answer.value)
    elif op == "write":
        try:
            fresh = sys.stdin.buffer.read(FILE_MAX_BYTES + 1).decode("utf-8")
        except UnicodeDecodeError:
            fresh = None  # not text: the write refuses it, and records that it did
        answer = write_answer(args.person, fresh, caller)
        if answer.status == OK:
            text = json.dumps(answer.value) + "\n"
    elif op == "annotate":
        pairs = [one.partition("=") for one in args.sets or []]
        try:
            if any(not sep for _, sep, _ in pairs) or len({key for key, _, _ in pairs}) != len(pairs):
                raise ValueError("--set takes KEY=VALUE, each key once")
            answer = annotate_answer(args.person, {key: value for key, _, value in pairs}, args.note, caller,
                                     replace=args.replace or (), name=args.name)
        except ValueError as error:
            _say(op, "usage: %s" % error)  # the words are the gateway's own: no key, no value
            return EXIT_USAGE
        if answer.status == OK:
            text = json.dumps(answer.value) + "\n"
    else:
        try:
            answer = proposals_answer(caller, args.person, args.drop)
        except ValueError as error:
            _say(op, "usage: %s" % error)
            return EXIT_USAGE
        if answer.status == OK:
            text = json.dumps(answer.value) + "\n" if args.drop is not None else \
                "".join("%(slug)s\t%(n)d\t%(tool)s\t%(section)s\n" % one for one in answer.value)
    if answer.status == NO_PERSON:
        _say(op, "no such person")
        return EXIT_NO_PERSON
    if answer.status != OK:
        _say(op, "refused: %s" % answer.value if isinstance(answer.value, str) else "refused")
        return EXIT_REFUSED
    _print(text)
    return EXIT_OK


def main(argv):
    """The `exo-mail whom-gateway` command. Returns its exit code."""
    args = _parser().parse_intermixed_args(argv)
    try:
        return _run(args)
    except BrokenPipeError:
        return EXIT_REFUSED
    except Exception:
        # Whatever went wrong, say the op and nothing else: a traceback could hold a path or a line.
        _say(args.op, "failed")
        return EXIT_REFUSED
