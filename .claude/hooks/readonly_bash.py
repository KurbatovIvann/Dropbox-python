#!/usr/bin/env python3
"""PreToolUse hook for read-only agent roles (reviewer, security, release).

Reads the Claude Code hook payload from stdin and blocks (exit 2) any Bash
command that is not on the read-only allowlist. Allowlist, not denylist: a
command we did not think of is refused, not allowed.

Allowed:
- read-only programs (cat, ls, grep, git diff/log/show, ...), joined by pipes,
  `&&` or `||`;
- `gh api` reads (GET), plus POST to the few endpoints a reviewer writes to:
  PR reviews, PR review comments, issue comments, commit statuses, and the
  `agent-status` repository_dispatch that relays a status from cloud sessions (DRO-34).
  Only known `gh api` flags are accepted; attached forms (`-XPOST`) are normalised first.

Refused: file redirection, command substitution, `;`, background `&`,
`sed -i`, `sort -o`, `--output`, `find -exec/-delete`, git writes, `gh` other than `gh api`, and
everything else.
"""

from __future__ import annotations

import json
import re
import shlex
import sys

READ_ONLY_PROGRAMS = {
    "cat",
    "head",
    "tail",
    "wc",
    "ls",
    "grep",
    "rg",
    "sort",
    "uniq",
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
    "sed",
    "awk",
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
# POST targets a read-only role may write to (relative to repos/<owner>/<repo>/).
GH_POST_ALLOWED = [
    re.compile(r"^/?repos/[^/]+/[^/]+/pulls/\d+/reviews$"),
    re.compile(r"^/?repos/[^/]+/[^/]+/pulls/\d+/comments(/\d+/replies)?$"),
    re.compile(r"^/?repos/[^/]+/[^/]+/issues/\d+/comments$"),
    re.compile(r"^/?repos/[^/]+/[^/]+/statuses/[0-9a-f]{7,40}$"),
]
# repository_dispatch is allowed only for the review-status relay (agent-status.yml, DRO-34):
# cloud sessions cannot POST /statuses, so verdicts go through this event.
GH_DISPATCH = re.compile(r"^/?repos/[^/]+/[^/]+/dispatches$")
GH_DISPATCH_FIELD = "event_type=agent-status"
# Harmless redirections, removed before the checks below: fd duplication and /dev/null.
SAFE_REDIRECT = re.compile(r"(?:^|(?<=\s))(?:[12]?>&[12]|[12&]?>\s*/dev/null)(?=\s|$)")
UNSAFE_SYNTAX = re.compile(r"\$\(|`|<\(|;|\n")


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


def _check_gh(args: list[str]) -> str | None:  # noqa: PLR0911 - one return per rule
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
    if any("=@" in f or f.startswith("@") for f in fields):
        return "`@file` field values would publish local files"
    if method == "GET" and not fields:
        return None
    if method == "GET":
        return "fields turn `gh api` into a POST; pass query params in the URL"
    if len(set(methods)) > 1 or "header" in opts:
        return "conflicting methods or headers on a write"
    path = endpoint.split("?")[0]
    if method == "POST" and any(p.match(path) for p in GH_POST_ALLOWED):
        return None
    if method == "POST" and GH_DISPATCH.match(path) and _is_relay_dispatch(fields):
        return None
    return f"`gh api -X {method} {endpoint}` is not a read or an allowed review write"


def _check_segment(words: list[str]) -> str | None:  # noqa: PLR0911 - one return per rule
    if not words:
        return None
    prog = words[0].rsplit("/", 1)[-1]
    if prog == "git":
        sub = next((w for w in words[1:] if not w.startswith("-")), "")
        if sub not in GIT_READ or "-C" in words or any(w.startswith("--output") for w in words):
            return f"`git {sub}` is not read-only"
        if sub == "branch" and any(w in ("-d", "-D", "-m", "-M", "-c", "-C") for w in words):
            return "`git branch` may only list"
        return None
    if prog == "gh":
        return _check_gh(words)
    if any(w.startswith("--output") for w in words[1:]):
        return "`--output` writes a file"
    if prog not in READ_ONLY_PROGRAMS:
        return f"`{prog}` is not on the read-only allowlist"
    if prog == "sort" and any(w == "-o" or w.startswith("-o") for w in words[1:]):
        return "`sort -o` writes a file"
    if prog == "sed" and any(w.startswith("-i") or w == "--in-place" for w in words):
        return "`sed -i` edits files"
    if prog == "find" and any(w in FIND_ACTIONS for w in words):
        return "`find` may not execute or delete"
    if prog == "awk" and any("system(" in w or "|" in w for w in words[1:]):
        return "`awk` may not run commands or write files"
    return None


def check(command: str) -> str | None:
    """Return a reason to block, or None when the command is read-only."""
    command = SAFE_REDIRECT.sub(" ", command)
    if UNSAFE_SYNTAX.search(command):
        return "command substitution, `;` and newlines are not allowed"
    if ">" in command:
        return "output redirection to a file is not allowed"
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars="|&")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError as exc:
        return f"cannot parse command: {exc}"
    segment: list[str] = []
    for tok in [*tokens, "|"]:
        if tok == "&" or (set(tok) <= {"|", "&"} and tok not in ("|", "||", "&&")):
            return "background `&` is not allowed"
        if tok in ("|", "||", "&&"):
            reason = _check_segment(segment)
            if reason:
                return reason
            segment = []
        else:
            segment.append(tok)
    return None


def main() -> None:
    payload = json.load(sys.stdin)
    if payload.get("tool_name") != "Bash":
        return
    reason = check(str(payload.get("tool_input", {}).get("command", "")))
    if reason:
        _deny(reason)


if __name__ == "__main__":
    main()
