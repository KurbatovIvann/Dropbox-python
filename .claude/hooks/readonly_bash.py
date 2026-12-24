#!/usr/bin/env python3
"""PreToolUse hook for read-only agent roles (reviewer, security, release).

Reads the Claude Code hook payload from stdin and blocks (exit 2) any Bash
command that is not on the read-only allowlist. Allowlist, not denylist: a
command we did not think of is refused, not allowed.

Allowed:
- read-only programs (cat, ls, grep, git diff/log/show, ...), joined by pipes,
  `&&` or `||`;
- `gh api` reads (GET), plus POST to the few endpoints of this repository a reviewer
  writes to: PR reviews (COMMENT or REQUEST_CHANGES), PR review comments, issue comments,
  review commit statuses, and the `agent-status` repository_dispatch that relays a status
  from cloud sessions (DRO-34). Only known `gh api` flags are accepted; attached forms
  (`-XPOST`) are normalised first.

Refused: programs given by a path, file redirection, command substitution, `;`, background
`&` (all outside quotes), `sort -o`, `--output`, `find -exec/-delete`, git writes and options
outside an allowlist, `gh` other than `gh api`, and everything else.
"""

from __future__ import annotations

import json
import re
import shlex
import sys

# No sed, awk, rg or uniq (DRO-35): each can run commands or write files through its own
# options (`sed 'e'`/`w`, `awk system`, `rg --pre`, `uniq in out`). Roles have Read/Grep/Glob.
READ_ONLY_PROGRAMS = {
    "cat",
    "head",
    "tail",
    "wc",
    "ls",
    "grep",
    "sort",
    "cut",
    "tr",
    "diff",
    "jq",
    "echo",
    "printf",
    "true",
    "pwd",
    "basename",
    "dirname",
    "stat",
    "find",
}
GIT_READ = {
    "diff",
    "log",
    "show",
    "status",
    "fetch",
    "rev-parse",
    "ls-files",
    "ls-tree",
    "blame",
    "grep",
    "branch",
    "merge-base",
    "cat-file",
    "describe",
}
# `sort` flags: short sort-order flags, `-k`/`-t` with a value. No long options
# (`--compress-program` runs a program) and no `-o`, `-T`, `-S`.
SORT_FLAG = re.compile(r"^-(?:[bdfghMnRruVz]+|[kt].*)$")
SORT_VALUE_FLAGS = frozenset({"-k", "-t"})
# git flags a read subcommand may use (DRO-35). Allowlist: anything else is refused, which
# covers `--upload-pack`, `--receive-pack`, `-O`/`--open-files-in-pager`, `--ext-diff`,
# `--textconv`, `--exec-path`, `--output` and options we did not think of. Options before
# the subcommand (`--git-dir`, `-c`, `-C`, `--exec-path`) are refused outright.
GIT_FLAG = re.compile(
    r"^(?:-[0-9]+|-U[0-9]+|-[MC][0-9]*%?|-[npqsrwbiaElLFHhWzte]+|--|"
    r"--(?:oneline|stat|shortstat|numstat|name-only|name-status|patch|raw|summary|check"
    r"|no-color|color=never|cached|staged|ignore-all-space|ignore-space-change|word-diff"
    r"|minimal|histogram|function-context|first-parent|no-merges|reverse|graph|decorate"
    r"|all|tags|always|verify|short|porcelain|abbrev-ref|show-toplevel|list|quiet"
    r"|count|line-number|heading|break|prune|exit-code|merges|follow|full-history"
    r"|unified|format|pretty|diff-filter|since|until|author|grep|depth|max-count"
    r"|abbrev|contains|merged|no-merged|points-at|date|relative-date|find-renames"
    r"|name-rev|show-signature|ignore-case|fixed-strings|extended-regexp|word-regexp"
    r"|files-with-matches|untracked-files)(?:=[^=]*)?)$"
)
FIND_ACTIONS = {
    "-exec",
    "-execdir",
    "-delete",
    "-ok",
    "-okdir",
    "-fprint",
    "-fprint0",
    "-fprintf",
    "-fls",
}
# POST targets a read-only role may write to. All are pinned to this repository, so a
# comment cannot carry local data to another repository (DRO-35 review).
GH_REPO = r"^/?repos/kurbatovivann/dropbox-python/"
GH_REVIEWS = re.compile(GH_REPO + r"pulls/\d+/reviews$", re.IGNORECASE)
GH_STATUSES = re.compile(GH_REPO + r"statuses/[0-9a-f]{40}$", re.IGNORECASE)
GH_COMMENTS = [
    re.compile(GH_REPO + r"pulls/\d+/comments(/\d+/replies)?$", re.IGNORECASE),
    re.compile(GH_REPO + r"issues/\d+/comments$", re.IGNORECASE),
]
# Agents act under the code owner's account: an APPROVE would count as the human's approval.
GH_REVIEW_EVENTS = frozenset({"event=COMMENT", "event=REQUEST_CHANGES"})
GH_STATUS_CONTEXTS = frozenset({"context=ai-review", "context=qa", "context=security-review"})
# repository_dispatch is allowed only for the review-status relay (agent-status.yml, DRO-34):
# cloud sessions cannot POST /statuses, so verdicts go through this event.
GH_DISPATCH = re.compile(GH_REPO + r"dispatches$", re.IGNORECASE)
# Multi-line comment bodies: `printf '...' | gh api ... -F body=@-` (backslash escapes and
# newlines are refused in the command itself).
GH_BODY_FROM_STDIN = "body=@-"
GH_DISPATCH_FIELD = "event_type=agent-status"
# Harmless redirections, removed before the checks below: fd duplication and /dev/null.
SAFE_REDIRECT = re.compile(r"(?:^|(?<=\s))(?:[12]?>&[12]|[12&]?>\s*/dev/null)(?=\s|$)")
# `(` and `)` too: `cat () (cmd) && cat` defines and runs a function (DRO-35 security review).
# `<` too: an input redirect overrides a pipe into `gh ... body=@-` and opens /dev/tcp.
UNSAFE_SYNTAX = re.compile(r"[`;\n<>()]")
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# Only a literal text can be piped into a comment body, never a file or the environment.
GH_STDIN_PRODUCERS = frozenset({"printf", "echo"})
# Characters bash expands (or treats differently from shlex) outside single quotes: variables
# and $IFS splitting, braces, globs, `~`, history `!`, backslash escapes and `#`. The hook must
# check the words bash will run, so any of these unquoted is refused (DRO-34 security review).
SHELL_EXPANSION_UNQUOTED = frozenset("${}#*?[]~!\\")
SHELL_EXPANSION_DOUBLE_QUOTED = frozenset("$`\\!")
# gh fills `{owner}`, `{repo}`, `{branch}` (and `:owner`...) in endpoints from local git state.
GH_ENDPOINT_PLACEHOLDER = re.compile(r"[{}#]|:(owner|repo|branch)\b")


def _deny(reason: str) -> None:
    print(f"Blocked by read-only role hook: {reason}", file=sys.stderr)
    sys.exit(2)


# `gh api` flags a read-only role may use, by what their value is. Anything else (notably
# `--input`, which sends a raw body, and `--hostname`) is refused: an allowlist, so an unknown
# or new flag cannot smuggle a write past the checks below.
GH_VALUE_FLAGS = {
    "-X": "method",
    "--method": "method",
    "-f": "field",
    "--raw-field": "field",
    "-F": "field",
    "--field": "field",
    "-H": "header",
    "--header": "header",
    "-q": "jq",
    "--jq": "jq",
    "-t": "template",
    "--template": "template",
    "--cache": "cache",
}
GH_BOOL_FLAGS = frozenset({"--paginate", "--slurp", "-i", "--include", "--silent", "--verbose"})


def _parse_gh_api(args: list[str]) -> tuple[dict[str, list[str]], list[str]] | str:
    """Split `gh api` args into {kind: [values]} and positionals, or return why they are refused.

    Attached forms (`-XPOST`, `-fk=v`, `--field=k=v`) are normalised first, so they are
    checked exactly like the spaced forms.
    """
    opts: dict[str, list[str]] = {}
    positionals: list[str] = []
    i = 2
    while i < len(args):
        a = args[i]
        name, value = a, None
        if a.startswith("--") and "=" in a:
            name, value = a.split("=", 1)
        elif not a.startswith("--") and a[:2] in GH_VALUE_FLAGS and a[2:]:
            name, value = a[:2], a[2:]
        if name in GH_VALUE_FLAGS:
            if value is None:
                if i + 1 >= len(args):
                    return f"`{name}` without a value"
                value = args[i + 1]
                i += 1
            opts.setdefault(GH_VALUE_FLAGS[name], []).append(value)
        elif name in GH_BOOL_FLAGS and value is None:
            pass
        elif a.startswith("-"):
            return f"`gh api {name}` is not an allowed flag for this role"
        else:
            positionals.append(a)
        i += 1
    return opts, positionals


def _is_relay_dispatch(fields: list[str]) -> bool:
    """Exactly one `event_type=agent-status`; every other field is `client_payload[...]`."""
    event_types = [f for f in fields if f.split("=", 1)[0] == "event_type"]
    others = [f for f in fields if f.split("=", 1)[0] != "event_type"]
    return event_types == [GH_DISPATCH_FIELD] and all(
        f.startswith("client_payload[") for f in others
    )


def _is_review_write(path: str, fields: list[str]) -> bool:
    """A comment, a COMMENT/REQUEST_CHANGES review, or a review status on this repository."""
    if any(p.match(path) for p in GH_COMMENTS):
        return True
    if GH_REVIEWS.match(path):
        events = [f for f in fields if f.split("=", 1)[0] == "event"]
        return len(events) == 1 and events[0] in GH_REVIEW_EVENTS
    if GH_STATUSES.match(path):
        contexts = [f for f in fields if f.split("=", 1)[0] == "context"]
        return len(contexts) == 1 and contexts[0] in GH_STATUS_CONTEXTS
    return False


def _check_gh(  # noqa: PLR0911, PLR0912 - one return per rule
    args: list[str], *, literal_stdin: bool = False
) -> str | None:
    if args[1:2] != ["api"]:
        return "only `gh api` is allowed"
    parsed = _parse_gh_api(args)
    if isinstance(parsed, str):
        return parsed
    opts, positionals = parsed
    if len(positionals) != 1:
        return "gh api needs exactly one endpoint"
    endpoint = positionals[0]
    methods = [m.upper() for m in opts.get("method", [])]
    method = methods[-1] if methods else "GET"
    fields = opts.get("field", [])
    if endpoint.startswith("graphql"):
        return "gh api graphql can mutate; use REST reads"
    if GH_ENDPOINT_PLACEHOLDER.search(endpoint):
        return "write the endpoint out: gh placeholders and `#` change where it goes"
    if any(not h.lower().startswith("accept:") for h in opts.get("header", [])):
        return "only `Accept:` headers are allowed"
    if any(("=@" in f or f.startswith("@")) and f != GH_BODY_FROM_STDIN for f in fields):
        return "`@file` field values would publish local files; only `body=@-` (stdin)"
    if GH_BODY_FROM_STDIN in fields and not literal_stdin:
        return "`body=@-` must read a literal: `printf '...' | gh api ... -F body=@-`"
    if "://" in endpoint:
        return "use a GitHub API path, not a full URL"
    if method == "GET" and not fields:
        return None
    if method == "GET":
        return "fields turn `gh api` into a POST; pass query params in the URL"
    if len(set(methods)) > 1 or "header" in opts:
        return "conflicting methods or headers on a write"
    if "?" in endpoint:
        return "a write endpoint takes no query string"
    path = endpoint
    if method == "POST" and _is_review_write(path, fields):
        return None
    if method == "POST" and GH_DISPATCH.match(path) and _is_relay_dispatch(fields):
        return None
    return f"`gh api -X {method} {endpoint}` is not a read or an allowed review write"


def _check_segment(  # noqa: PLR0911 - one return per rule
    words: list[str], *, literal_stdin: bool = False
) -> str | None:
    if not words:
        return None
    prog = words[0]
    if "/" in prog:
        return "run programs by name, not by path"
    if prog == "git":
        return _check_git(words)
    if prog == "gh":
        return _check_gh(words, literal_stdin=literal_stdin)
    if any(w.startswith("--output") for w in words[1:]):
        return "`--output` writes a file"
    if prog not in READ_ONLY_PROGRAMS:
        return f"`{prog}` is not on the read-only allowlist"
    if prog == "printf" and len(words) > 1 and words[1].startswith("-"):
        return "`printf` options are not allowed (`-v` assigns variables, even PATH)"
    if prog == "sort":
        return _check_sort(words)
    if prog == "find" and any(w in FIND_ACTIONS for w in words):
        return "`find` may not execute or delete"
    return None


def _check_git(words: list[str]) -> str | None:
    sub = words[1] if len(words) > 1 else ""
    if sub not in GIT_READ:
        return f"`git {sub}` is not read-only (no options before the subcommand)"
    args = words[2:]
    pathspec = "--" in args and args.index("--")
    flags = [w for w in (args[:pathspec] if pathspec is not False else args) if w.startswith("-")]
    bad = next((f for f in flags if not GIT_FLAG.match(f)), None)
    if bad:
        return f"`git {sub} {bad}` is not an allowed read flag"
    if sub == "branch" and (
        len(flags) != len(args) or any(f in ("-d", "-D", "-m", "-M", "-c", "-C") for f in flags)
    ):
        return "`git branch` may only list (flags only, no names)"
    if sub == "fetch" and any(":" in w or w.startswith("+") for w in args):
        return "`git fetch` may not update local refs (no refspec with `:` or `+`)"
    return None


def _check_sort(words: list[str]) -> str | None:
    skip = False
    for w in words[1:]:
        if skip:
            skip = False
            continue
        if not w.startswith("-") or w == "-":
            continue
        if not SORT_FLAG.match(w):
            return f"`sort {w}` is not an allowed flag"
        skip = w in SORT_VALUE_FLAGS
    return None


def _unquoted(command: str) -> str:
    """The command with the contents of quotes blanked, for checks of shell operators."""
    out: list[str] = []
    quote = ""
    for ch in command:
        if quote:
            out.append(ch if ch == quote else "_")
            if ch == quote:
                quote = ""
        else:
            out.append(ch)
            if ch in "'\"":
                quote = ch
    return "".join(out)


def _shell_expansion(command: str) -> str | None:
    """The first character bash would expand or reinterpret, or None (quote-aware)."""
    quote = ""
    for ch in command:
        if quote == "'":
            if ch == "'":
                quote = ""
        elif quote == '"':
            if ch == '"':
                quote = ""
            elif ch in SHELL_EXPANSION_DOUBLE_QUOTED:
                return ch
        elif ch in "'\"":
            quote = ch
        elif ch in SHELL_EXPANSION_UNQUOTED:
            return ch
    return None


def check(command: str) -> str | None:  # noqa: PLR0911 - one return per rule
    """Return a reason to block, or None when the command is read-only."""
    if CONTROL_CHARS.search(command):
        return "control characters are not allowed"
    command = SAFE_REDIRECT.sub(" ", command)
    # Operators count only outside quotes; inside quotes they are text (e.g. a comment body).
    # Inside double quotes `$` and backticks are still refused by _shell_expansion.
    if UNSAFE_SYNTAX.search(_unquoted(command)):
        return "command substitution, subshells, `;`, `>` redirection and newlines are not allowed"
    expanded = _shell_expansion(command)
    if expanded:
        return f"`{expanded}` would be expanded by the shell; single-quote it"
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars="|&")
        lexer.whitespace_split = True
        lexer.commenters = ""  # bash keeps `#` inside a word; never drop the rest of the line
        tokens = list(lexer)
    except ValueError as exc:
        return f"cannot parse command: {exc}"
    segments: list[list[str]] = [[]]
    operators: list[str] = []  # operators[i] joins segments[i] and segments[i + 1]
    for tok in tokens:
        if tok == "&" or (set(tok) <= {"|", "&"} and tok not in ("|", "||", "&&")):
            return "background `&` is not allowed"
        if tok in ("|", "||", "&&"):
            operators.append(tok)
            segments.append([])
        else:
            segments[-1].append(tok)
    for i, words in enumerate(segments):
        reason = _check_segment(words, literal_stdin=_reads_literal(segments, operators, i))
        if reason:
            return reason
    return None


def _reads_literal(segments: list[list[str]], operators: list[str], i: int) -> bool:
    """Segment i reads only the output of a `printf`/`echo` that itself reads nothing."""
    if i == 0 or operators[i - 1] != "|":
        return False
    producer = segments[i - 1]
    piped_into_producer = i >= 2 and operators[i - 2] == "|"  # noqa: PLR2004
    return bool(producer) and producer[0] in GH_STDIN_PRODUCERS and not piped_into_producer


def main() -> None:
    payload = json.load(sys.stdin)
    if payload.get("tool_name") != "Bash":
        return
    reason = check(str(payload.get("tool_input", {}).get("command", "")))
    if reason:
        _deny(reason)


if __name__ == "__main__":
    main()
