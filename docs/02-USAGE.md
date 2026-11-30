# 02 — Usage

Every shipped command, grouped by what you are trying to do. Paths below assume you
are in the checkout; symlink `bin/exo-mail` onto your `PATH` and drop the `./bin/`.

Global flags on every `exo-mail` subcommand: `--json`, `--account <name>|all`
(default `all`), `--limit N` (default 50).

---

## Read your mail without opening a browser tab

```sh
exo-mail search "from:jordan@example.com and date:6M.."   # any notmuch query
exo-mail count "tag:inbox and tag:unread"
exo-mail box imbox                                        # imbox feed fins updates
exo-mail box feed --account personal --limit 10           # paper-trail vip
                                                          # needs-reply reply-later
exo-mail thread 0000000000012ab3 --markdown               # quote-stripped
exo-mail semantic "the contract redline thread last spring" --since 1y
```

`search` is exact and structured — it is notmuch, so the
[notmuch-search-terms](https://notmuchmail.org/manpages/notmuch-search-terms-7/)
syntax all works. `semantic` is for when you remember what a message was *about* but
not a word in it; it needs Ollama running and `exo-mail-index` to have run.

For an exact phrase you remember from a *text* rather than an email:

```sh
exo-imsg-search "let's push it to Thursday"
exo-imsg-search -n 30 invoice draft
```

---

## Know where someone stands before you reply

```sh
exo-mail contact list                        # top two-way relationships by volume
exo-mail contact show "Jordan Rivera"        # or an address; one whole person
exo-mail contact search acme
exo-mail contact drift --days 120            # quiet across ALL channels
```

`contact show` resolves through the mesh, so it answers for the *person*, not the
address you happened to type: every address and phone they own, per-channel counts
and recency, who tends to initiate, the linked person file if you keep one, and their
recent threads.

```sh
exo-mail bedrock candidates
exo-mail bedrock candidates --min-span 10 --alive-months 6 --json
```

Read-only. See [01-CONCEPTS.md](01-CONCEPTS.md#bedrock) for the four criteria and why
the fourth is yours.

### One person as a WHOM.md record

```sh
exo-mesh-whom jordan@acme.example              # or a phone number, or a full name
exo-mesh-whom "Jordan Rivera" --max-chars 1200  # cut to fit, in the format's own order
exo-mesh-whom jordan@acme.example --quotes      # allow their words, inside double quotes
exo-mesh-whom jordan@acme.example --save        # refresh your WHOM.md file about them
```

The answer to "who is this person to me?" as one WHOM.md record — the open format at
https://github.com/AaronRoeF/whom: Who, History, Open (what one of you said you will
do) and Mutual (what you both said), a source and a date on every line. What it finds
in mail is marked `unconfirmed`, and it never infers a Mutual entry. Someone it does not
know, or a name two people share, is a record too, never a guess. With `--save` it
keeps one WHOM.md file per person that you can correct by hand: a later run refreshes
it and leaves every line of yours as you wrote it. See
[06-COMMANDS.md](06-COMMANDS.md#you-want-who-someone-is-to-you-in-one-record--exo-mesh-whom).

---

## Make the pile navigable once, instead of every morning

```sh
exo-mail tag <message-id> +exo/reply-later -unread
exo-mail-filter add news@example.com feed     # allow rule: force bucket, retro-apply
exo-mail-filter remove news@example.com feed  # deny rule: forbid bucket, retro-strip
exo-mail-filter list
```

Tagging is limited to the `exo/*` namespace plus the standard notmuch flags
(`unread`, `flagged`, `inbox`, `replied`, `passed`, `draft`). Anything else is
refused with `FORBIDDEN`, so this command cannot mark mail deleted or spam. Every
`+` has a matching `-`.
`exo-mail-filter` writes `sender-rules.tsv` in the store and then retro-applies the
rule to existing mail, both in notmuch and as the matching Gmail label.

**Always dry-run a filter change first:** `EXO_DRY=1 exo-mail-filter add ...` prints
every notmuch call, every API call and the rule-file write, and performs none of them.

---

## Draft with what you actually promised them in front of you

```sh
exo-mail reply <thread-id> -m "Sounds good — Thursday works."
exo-mail compose --to jordan@example.com --subject "Follow-up" -m "..." --account work
exo-mail reconnect "Priya Shah"                  # context pack, no draft
exo-mail reconnect "Priya Shah" -m "It has been too long..."   # pack + draft
exo-mail draft list | exo-mail draft show <id> | exo-mail draft delete <id>
```

These create Gmail **drafts**. Nothing sends. `reply` gets the threading right
(`In-Reply-To`, `References`, the Gmail `threadId`) and prefixes `Re:` only when it
is missing.

Every draft opens with a review block that you delete before sending. It names who
you are writing, where the relationship stands across channels, your last few
exchanges, and — the useful part — **things you told them you would do**, extracted
from your own sent mail of the last 200 days. It is a checklist, not prose.

---

## See the whole day in one read

```sh
exo-mesh                 # the whole day, one local read
exo-mesh caps            # what you can do
exo-day --json           # the same, for a program
exo-mail brief           # reply queue + drifting relationships
exo-mail brief --drift-days 180 --json
```

`exo-day` composes the calendar replica, your Things 3 task counts (macOS only; the
section is omitted if Things is not installed), an `exo-mail brief` subprocess, and
whether today's dated note exists under `EXO_MAIL_NOTES`. It only reads.

---

## Ask what changed in your relationships since a window

```sh
exo-mesh since                                  # last 7 days, all three sections
exo-mesh since --since 26h --include diff       # just the enrichment candidates
exo-mesh since --horizon 3d --include meetings  # meetings ahead, attendees resolved
exo-mesh since --since 2026-09-01 --min-signal 2
```

`exo-mesh-since` answers the question an enrichment pass otherwise asks a model to
research. Three sections:

- **`people`** — everyone you interacted with inside `--since`, one row per person
  across mail, iMessage and calendar, with per-channel counts for that window, the
  mesh's current state, suppressed keys, a bedrock flag, and a `class` of
  `correspondent` · `inbound-only` · `broadcast` · `automated`. Filtering cold senders
  becomes a filter on `class` rather than a judgment call.
- **`meetings`** — events between now and the end of `--horizon`, with attendees split
  into `attendees_resolved` (matched to an identity, with state) and
  `attendees_unresolved` (addresses the mesh has never seen — the only ones worth
  researching).
- **`diff`** — the enrichment candidate list, computed: `missing_file`,
  `attribute_changed`, `attribute_missing`, `stale_file`, `ambiguous`. Every row
  carries the observation that produced it, so a caller can show its work.

It is deterministic, offline, and read-only: no model, no key, no network on the query
path, and it writes nothing — not a person file, not a tag, not a store. A person file
is your judgment; the mesh is derived evidence, and the diff reports the disagreement
without ever ranking one above the other.

---

## Answer calendar questions with the network off

```sh
exo-cal stats                     # what is in the replica
exo-cal pull-apple                # Apple Calendar -> calendar.db
exo-cal auth work                 # one-time Google consent (calendar.readonly)
exo-cal pull-google work
exo-cal pull-all                  # apple + every authed account
```

The window is 730 days back, 365 forward. Upserts are keyed on the event UID, so
re-running is idempotent — the row count does not grow.

---

## Find the text you half-remember from three years ago

```sh
exo-imsg snapshot          # WAL-consistent read-only copy + cursor + audit
exo-imsg status            # cursor, counts, freshness
exo-imsg test              # built-in self-checks
exo-imsg-search --build    # (re)build the FTS5 index
exo-imsg-index             # day-window embeddings into the shared vector store
exo-imsg-index --rollback  # delete only the imessage rows from vectors.db
```

Needs Full Disk Access. See [05-LIMITATIONS.md](05-LIMITATIONS.md).

---

## Keep it fresh without thinking about it

```sh
exo-mail doctor                   # the one to run when something is off
exo-mail storage                  # what is using disk, ranked ways to reclaim it
exo-mail-sync.sh                  # the whole pipeline, by hand
exo-mail-index                    # incremental embed of new mail
exo-mail-contacts                 # rebuild the correspondent index (~2 min)
exo-mail-contacts-merge           # rebuild the contact spine
exo-mesh-resolve                  # rebuild mesh.db
exo-mesh-resolve --test           # same computation, writes nothing
exo-mail-classify                 # bucket new mail (idempotent)
exo-mail-needsreply               # retag the needs-reply queue
exo-mail-archdoc --print          # generate an architecture doc from the live tools
exo-mail-archdoc --check          # diff it against the file on disk; exit 1 if stale
```

Two that write outside their own store, both documented in
[03-SAFETY.md](03-SAFETY.md):

```sh
EXO_DRY=1 exo-mail-ensure-labels  # would-create report; drop EXO_DRY to create
EXO_DRY=1 exo-mail-label-backfill
exo-mesh-bedrock-apply            # dry-run by default
exo-mesh-bedrock-apply --apply    # writes person files
```

---

## Hand the whole thing to an agent

```sh
exo-mail mcp                # stdio JSON-RPC
exo-mail mcp --read-only    # the same, without the two tools that write
```

Fourteen tools. Twelve only read: `search`, `conversation`, `relationship`, `semantic`,
`box`, `thread`, `contact`, `calendar`, `day`, `since`, `prep`, `whom`. Two leave something
behind: `tag` (local tags) and `reply_draft` (a Gmail draft). Irreversible verbs are not
served, because they do not exist ([03-SAFETY.md](03-SAFETY.md)).

`--read-only`, or `EXO_MAIL_MCP_READ_ONLY=1` in the environment or the config file,
serves the twelve: `tag` and `reply_draft` are not listed, and a call to either is
refused. Use it for an agent that should look and never touch.

A call a tool cannot make sense of (a missing argument, a wrong type, a value outside a
listed set) comes back as an error for that call, with `code: "USAGE"` and the name of
the argument. So does a tool that fails while it runs, with `code: "API"`. The server
keeps running in both cases.

The server tells the client which release it is: the version of the release it was
installed from, or `unreleased` when it runs from a tree that was never released.

`whom` returns the WHOM.md record itself as its text (https://github.com/AaronRoeF/whom),
not a JSON envelope, cut to 8000 characters unless the call says otherwise; set
`EXO_MAIL_MCP_WHOM_MAX_CHARS` to change that default. It never writes.

Register it with any MCP client by pointing the command at `bin/exo-mail` with the
argument `mcp` (add `"--read-only"` to `args` for the read-only server):

```json
{
  "mcpServers": {
    "exo-mail": {
      "command": "<absolute path to your checkout>/bin/exo-mail",
      "args": ["mcp"]
    }
  }
}
```

Print the absolute path with `echo "$PWD/bin/exo-mail"` from the checkout.

`exo-mail skill` prints a compact capability summary written for an agent to read.
