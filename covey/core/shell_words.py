"""How a shell command line falls into the simple commands it runs, read from its words alone (nothing runs): a script
read in one pass as the shell reads it (``parse_script``, ``split_script``), the script of ``sh -c`` (``shell_script``), a wrapper's own options skipped to the
command it runs (``WRAPPERS``, ``skip_options``), a program's first word that is not an option (``subcommand``). Shared by
the device channel's dangerous commands (core/device_access.py G4) and the local guard of a topic's own shell
(core/danger_guard.py). Standard library only: a guard's hook loads it on every tool call."""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass

SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "fish"})
# A program that runs the command after its own options: name -> (its options that take a value, positional words before
# the command: timeout's duration, chrt's priority, taskset's mask).
WRAPPERS = {
    "sudo": (frozenset({"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "-T", "--user", "--group", "--host",
                        "--prompt", "--close-from", "--chdir", "--role", "--type", "--other-user", "--command-timeout"}), 0),
    "doas": (frozenset({"-u", "-C"}), 0),
    "env": (frozenset({"-u", "-C", "--unset", "--chdir"}), 0),
    "nohup": (frozenset(), 0), "setsid": (frozenset(), 0), "unbuffer": (frozenset(), 0), "busybox": (frozenset(), 0),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "ionice": (frozenset({"-c", "-n", "--class", "--classdata"}), 0),
    "timeout": (frozenset({"-s", "-k", "--signal", "--kill-after"}), 1),
    "time": (frozenset({"-f", "-o", "--format", "--output"}), 0),
    "stdbuf": (frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}), 0),
    "command": (frozenset(), 0), "builtin": (frozenset(), 0), "exec": (frozenset({"-a"}), 0),
    "xargs": (frozenset({"-I", "-n", "-P", "-L", "-s", "-d", "-E", "-a", "--max-args", "--max-procs", "--max-lines",
                         "--max-chars", "--delimiter", "--eof", "--arg-file", "--replace"}), 0),
    "chrt": (frozenset(), 1), "taskset": (frozenset(), 1),
    "caffeinate": (frozenset({"-t", "-w"}), 0),
}
SSH_VALUED = frozenset({"-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m", "-O", "-o", "-p", "-Q",
                        "-R", "-S", "-W", "-w"})

DEPTH_MAX = 8  # Shells within shells: deeper than this is taken as one to ask about.
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.S)
# What arithmetic never holds: a name then a word (``rm -rf``, ``echo hi``), a command's separators, quotes, a path from
# home, a substitution (``(( $(cmd) ))`` runs cmd) or ``${…}`` (``rm${IFS}-rf``). Arithmetic read as commands is
# harmless.
NOT_ARITHMETIC = re.compile(r"(?<![\w.$])[A-Za-z_][\w.]*[ \t]+-?[A-Za-z_./~]|[;\n`'\"]|~/|\$[({]")


def short_has(word, letters) -> bool:
    """Whether ``word`` is a cluster of short options (``-rf``) with one of ``letters``."""
    return word.startswith("-") and not word.startswith("--") and len(word) > 1 and any(c in word[1:] for c in letters)


def long_opt_prefix(word: str, full: str, min_prefix: str) -> tuple[bool, bool, str]:
    """Match a GNU/git unambiguous long-option prefix abbreviation (with optional ``=value``)."""
    opt, eq, val = word.partition("=")
    if opt.startswith(min_prefix) and full.startswith(opt):
        return True, bool(eq), val
    return False, False, ""


@dataclass(frozen=True)
class EnvParse:
    """What an ``env`` invocation runs after its own POSIX/GNU options and ``NAME=VALUE`` assignments."""
    command: tuple[str, ...] = ()
    assignments: tuple[tuple[str, str], ...] = ()
    unsets: tuple[str, ...] = ()
    chdirs: tuple[str, ...] = ()
    clear_env: bool = False
    too_deep: bool = False


def parse_env(rest, depth: int = 0) -> EnvParse:
    """Parse GNU/POSIX ``env`` options (``-``, combined short flags like ``-iu``/``-iS``, ``-S`` nested options, and
    unambiguous GNU long-option prefixes ``--s``/``--u``/``--c``/``--ignore-e``/``--a``) in one place for both the
    local command guard (core/danger_guard.py) and device channel G4 (core/device_access.py)."""
    if depth > DEPTH_MAX:
        return EnvParse(too_deep=True)
    words = [str(w) for w in rest]
    assignments: list[tuple[str, str]] = []
    unsets: list[str] = []
    chdirs: list[str] = []
    clear_env = False
    at = 0
    while at < len(words):
        word = words[at]
        if word == "--":
            at += 1
            break
        if word == "-":
            clear_env = True
            at += 1
            continue
        if ASSIGNMENT.fullmatch(word):
            key, _, val = word.partition("=")
            assignments.append((key, val))
            at += 1
            continue
        if not word.startswith("-"):
            break
        if word.startswith("--"):
            split_ok, split_eq, split_val = long_opt_prefix(word, "--split-string", "--s")
            if split_ok:
                text = split_val if split_eq else (words[at + 1] if at + 1 < len(words) else "")
                tail = words[at + (1 if split_eq else 2):]
                split = [part for found in parse_script(text) for part in found.words]
                nested = parse_env(split + tail, depth=depth + 1)
                return EnvParse(
                    command=nested.command,
                    assignments=(*assignments, *nested.assignments),
                    unsets=(*unsets, *nested.unsets),
                    chdirs=(*chdirs, *nested.chdirs),
                    clear_env=clear_env or nested.clear_env,
                    too_deep=nested.too_deep,
                )
            ign_ok, _, _ = long_opt_prefix(word, "--ignore-environment", "--ignore-e")
            if ign_ok:
                clear_env = True
                at += 1
                continue
            unset_ok, unset_eq, unset_val = long_opt_prefix(word, "--unset", "--u")
            if unset_ok:
                target = unset_val if unset_eq else (words[at + 1] if at + 1 < len(words) else "")
                if target:
                    unsets.append(target)
                at += 1 if unset_eq else 2
                continue
            chdir_ok, chdir_eq, chdir_val = long_opt_prefix(word, "--chdir", "--c")
            if chdir_ok:
                target = chdir_val if chdir_eq else (words[at + 1] if at + 1 < len(words) else "")
                if target:
                    chdirs.append(target)
                at += 1 if chdir_eq else 2
                continue
            argv0_ok, argv0_eq, _ = long_opt_prefix(word, "--argv0", "--a")
            if argv0_ok:
                at += 1 if argv0_eq else 2
                continue
            at += 2 if word in WRAPPERS["env"][0] else 1
            continue
        valued_opt, opt_tail = "", ""
        for idx, ch in enumerate(word[1:]):
            if ch == "i":
                clear_env = True
            elif ch in ("u", "C", "S", "a"):
                valued_opt = ch
                opt_tail = word[idx + 2:]
                break
        if valued_opt == "S":
            text = opt_tail if opt_tail else (words[at + 1] if at + 1 < len(words) else "")
            tail = words[at + (1 if opt_tail else 2):]
            split = [part for found in parse_script(text) for part in found.words]
            nested = parse_env(split + tail, depth=depth + 1)
            return EnvParse(
                command=nested.command,
                assignments=(*assignments, *nested.assignments),
                unsets=(*unsets, *nested.unsets),
                chdirs=(*chdirs, *nested.chdirs),
                clear_env=clear_env or nested.clear_env,
                too_deep=nested.too_deep,
            )
        if valued_opt == "u":
            target = opt_tail if opt_tail else (words[at + 1] if at + 1 < len(words) else "")
            if target:
                unsets.append(target)
            at += 1 if opt_tail else 2
            continue
        if valued_opt == "C":
            target = opt_tail if opt_tail else (words[at + 1] if at + 1 < len(words) else "")
            if target:
                chdirs.append(target)
            at += 1 if opt_tail else 2
            continue
        if valued_opt == "a":
            at += 1 if opt_tail else 2
            continue
        at += 1
    return EnvParse(
        command=tuple(words[at:]),
        assignments=tuple(assignments),
        unsets=tuple(unsets),
        chdirs=tuple(chdirs),
        clear_env=clear_env,
    )


def program(word) -> str:
    return posixpath.basename(str(word).lstrip("\\"))


def skip_options(rest, valued, positional=0) -> list:
    """``rest`` after a wrapper's own options (``valued`` ones with their values, and ``NAME=value`` words for env) and
    its ``positional`` words: the command it runs, [] when there is none."""
    at = 0
    while at < len(rest):
        word = rest[at]
        if word == "--":
            at += 1
            break
        if word.startswith("-") and len(word) > 1:
            at += 2 if (word in valued and "=" not in word) else 1
            continue
        if ASSIGNMENT.fullmatch(word):
            at += 1
            continue
        break
    return rest[at + positional:]


# What a command substitution (``$(…)``, backticks, ``<(…)``) leaves in its word: a value no one knows before it runs
# (``X=$(mktemp -d)`` is not an empty X), while the commands inside are parsed out like the rest.
SUBSTITUTED = "$__covey_substituted"
# The one word of a command nested deeper than DEPTH_MAX (substitutions within substitutions): taken as one to ask about.
TOO_DEEP = "__covey_too_deep"
# Words that only open, close or join commands: skipped when one is a command's first word.
RESERVED = frozenset({"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "case", "esac", "time", "!",
                      "{", "}", "in", "function", "coproc"})
QUOTE_ESCAPES = frozenset('$`"\\\n')  # What a backslash escapes inside double quotes (else it stays).
ANSI_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "e": "\x1b", "0": "\0"}


@dataclass(frozen=True)
class Command:
    """One simple command of a script: its words (quotes gone, a substitution's value SUBSTITUTED); the subshell it runs
    in (``scope``: the numbers of the subshells it is in, () the script's own shell: an ``export`` in one ends with it);
    the files it reads on its standard input (``< file``); and the bodies of its here-documents."""
    words: tuple
    scope: tuple = ()
    inputs: tuple = ()
    heredocs: tuple = ()


class _Builder:
    __slots__ = ("words", "scope", "inputs", "heredocs")

    def __init__(self, scope):
        self.words, self.scope, self.inputs, self.heredocs = [], scope, [], []


def _closing(text, at, depth=0) -> int:
    """The index of the ``)`` that closes the ``(`` at ``at`` (quotes, escapes and nested parentheses skipped, a double
    quote's own substitutions too), len(text) when none does or the nesting goes past DEPTH_MAX twice over (the rest is
    then one substitution, too deep for its parse: ``_Parser.nested``)."""
    if depth > 2 * DEPTH_MAX:
        return len(text)
    level, index = 0, at
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == "'":
            found = text.find("'", index + 1)
            index = len(text) if found < 0 else found + 1
            continue
        if char == '"':
            index = _quote_end(text, index, depth + 1)
            continue
        if char == "(":
            level += 1
        elif char == ")":
            level -= 1
            if level == 0:
                return index
        index += 1
    return len(text)


def _quote_end(text, at, depth=0) -> int:
    """Where the script goes on after the double-quoted string opening at ``at``: past its ``$(…)`` and backticks, whose
    own quotes may hold a ``"``."""
    index = at + 1
    while index < len(text) and text[index] != '"':
        if text[index] == "\\":
            index += 2
        elif text.startswith("$(", index):
            index = _closing(text, index + 1, depth + 1) + 1
        elif text[index] == "`":
            index = _backtick_end(text, index) + 1
        else:
            index += 1
    return min(index + 1, len(text))


def _arithmetic(text, at, end) -> bool:
    """Whether the ``((`` at ``at``, its first ``(`` closed at ``end``, is arithmetic (``(( i++ ))``) and not a subshell
    within a subshell (dash runs ``((rm -rf ~))``): its second ``(`` closes just before, and nothing in it is a
    command's."""
    return _closing(text, at + 1) == end - 1 and not NOT_ARITHMETIC.search(text, at + 2, end - 1)


def _brace_end(text, at, in_quotes=False) -> int:
    """The index of the ``}`` that closes the ``${`` whose ``{`` is at ``at``, len(text) when none does. Outside double
    quotes a single-quoted ``}`` closes nothing (``${X:-'a}b'}``); inside them bash and dash differ, and the first ``}``
    is taken (dash's: what follows is then read as the script)."""
    level, index = 0, at
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == "'" and not in_quotes:
            found = text.find("'", index + 1)
            index = len(text) if found < 0 else found + 1
            continue
        if text.startswith("$(", index):
            index = _closing(text, index + 1) + 1
            continue
        if char in '"`':
            index = _quote_end(text, index) if char == '"' else _backtick_end(text, index) + 1
            continue
        if char == "{":
            level += 1
        elif char == "}":
            level -= 1
            if level == 0:
                return index
        index += 1
    return len(text)


def _backtick_end(text, at) -> int:
    """The index of the backtick that closes the one at ``at`` (escapes skipped), len(text) when none does."""
    index = at + 1
    while index < len(text) and text[index] != "`":
        index += 2 if text[index] == "\\" else 1
    return min(index, len(text))


class _Parser:
    """One pass over a script (``parse_script``): quotes, escapes, comments, substitutions to any depth, here-documents,
    redirections and subshells, as the shell reads them."""

    def __init__(self, text, scope, depth, counter):
        self.text, self.depth, self.counter = text, depth, counter
        self.done, self.stack = [], [scope]
        self.current = _Builder(scope)
        self.word, self.quoted, self.pending, self.braces = None, False, "", 0  # braces: ``${`` open around here.
        self.wanted = []  # (delimiter, tabs stripped, builder): here-documents whose body starts after the next newline.

    def nested(self, inner) -> None:
        """Parse ``inner`` (a substitution's commands) in a subshell of its own; its commands run before this one."""
        if self.depth >= DEPTH_MAX:
            self.too_deep()
            return
        scope = (*self.current.scope, next(self.counter))
        self.done += _Parser(inner, scope, self.depth + 1, self.counter).builders()

    def too_deep(self) -> None:
        self.done.append(_Builder(self.current.scope))
        self.done[-1].words.append(TOO_DEEP)

    def add(self, chars) -> None:
        self.word = (self.word or "") + chars

    def end_word(self) -> None:
        if self.word is None:
            return
        word, quoted, pending = self.word, self.quoted, self.pending
        self.word, self.quoted, self.pending = None, False, ""
        if pending == "in":
            self.current.inputs.append(word)
        elif pending in ("here", "here-"):
            self.wanted.append((word, pending == "here-", quoted, self.current))
        elif pending:
            pass  # Where output goes, a here-string's text, a file descriptor: no word of the command's.
        elif quoted or self.current.words or word not in RESERVED:
            self.current.words.append(word)

    def end_command(self) -> None:
        self.end_word()
        self.pending = ""
        if self.current.words or self.current.inputs:
            self.done.append(self.current)
        self.current = _Builder(self.stack[-1])

    def bodies(self, at) -> int:
        """Read the bodies of the here-documents asked for on the line that ended at ``at`` (its newline); where the
        script goes on."""
        lines_at = at + 1
        for delimiter, tabs, quoted, builder in self.wanted:
            body = []
            while lines_at < len(self.text):
                end = self.text.find("\n", lines_at)
                end = len(self.text) if end < 0 else end
                line = self.text[lines_at:end]
                lines_at = end + 1
                if (line.lstrip("\t") if tabs else line) == delimiter:
                    break
                body.append(line)
            builder.heredocs.append("\n".join(body))
            if not quoted:  # ``<<EOF``: the shell runs the substitutions in its body (not ``<<'EOF'``'s).
                self.substitutions("\n".join(body))
        self.wanted = []
        return lines_at

    def substitutions(self, body) -> None:
        index = 0
        while True:
            found = min((at for at in (body.find("$(", index), body.find("`", index)) if at >= 0), default=-1)
            if found < 0:
                return
            if body[found] == "`":
                end = _backtick_end(body, found)
                self.nested(body[found + 1:end])
            else:
                end = _closing(body, found + 1)
                self.nested(body[found + 2:end])
            index = end + 1

    def double_quoted(self, at) -> int:
        """Add the double-quoted string opening at ``at`` to the word; where the script goes on after it."""
        text, index = self.text, at + 1
        self.quoted = True
        self.add("")
        while index < len(text):
            char = text[index]
            if char == '"':
                return index + 1
            if char == "\\" and index + 1 < len(text):
                if text[index + 1] != "\n":
                    self.add(text[index + 1] if text[index + 1] in QUOTE_ESCAPES else text[index:index + 2])
                index += 2
                continue
            if char == "$" or char == "`":
                index = self.dollar(index, in_quotes=True) if char == "$" else self.backtick(index)
                continue
            self.add(char)
            index += 1
        return index

    def dollar(self, at, in_quotes=False) -> int:
        """Add what the ``$`` at ``at`` opens: a substitution, arithmetic, ``${…}``, ``$'…'`` (not inside double quotes,
        where it is a ``$`` and a ``'``); where the script goes on."""
        text = self.text
        following = text[at + 1:at + 2]
        if text.startswith("$((", at):
            end = _closing(text, at + 1)
            if _arithmetic(text, at + 1, end):
                self.add(SUBSTITUTED)
                return end + 1
        if following == "(":
            end = _closing(text, at + 1)
            self.nested(text[at + 2:end])
            self.add(SUBSTITUTED)
            return end + 1
        if following == "{":  # ``${X:-$(…)}``: the substitutions in its word run.
            end = _brace_end(text, at + 1, in_quotes)
            if self.braces >= DEPTH_MAX:
                self.too_deep()
                self.add(SUBSTITUTED)
                return end + 1
            self.braces += 1
            saved, substituted, index = (self.word, self.quoted), False, at + 2
            while index < end:
                if text[index] == "\\":
                    index += 2
                elif text.startswith("$", index) or text[index] == "`":
                    before = len(self.done)
                    index = self.dollar(index, in_quotes) if text[index] == "$" else self.backtick(index)
                    substituted = substituted or len(self.done) > before
                else:
                    index += 1
            self.word, self.quoted, self.braces = *saved, self.braces - 1
            self.add(SUBSTITUTED if substituted else text[at:end + 1])
            return end + 1
        if following == "'" and not in_quotes:
            index, chars = at + 2, []
            while index < len(text) and text[index] != "'":
                if text[index] == "\\" and index + 1 < len(text):
                    chars.append(ANSI_ESCAPES.get(text[index + 1], text[index + 1]))
                    index += 2
                    continue
                chars.append(text[index])
                index += 1
            self.quoted = True
            self.add("".join(chars))
            return index + 1
        self.add("$")
        return at + 1

    def backtick(self, at) -> int:
        end = _backtick_end(self.text, at)
        self.nested(self.text[at + 1:end].replace("\\`", "`"))
        self.add(SUBSTITUTED)
        return end + 1

    def redirection(self, at) -> int:
        """Read the redirection (or process substitution) starting at ``at``; where the script goes on."""
        text = self.text
        if text.startswith(("<(", ">("), at):  # A process substitution: a word, its commands run.
            end = _closing(text, at + 1)
            self.nested(text[at + 2:end])
            self.add(SUBSTITUTED)
            return end + 1
        if self.word is not None and not self.quoted and self.word.isdigit():
            self.word = None  # ``2>``: the descriptor, not a word.
        self.end_word()
        for operator, pending in (("<<<", "string"), ("<<-", "here-"), ("<<", "here"), ("<&", "fd"), ("<>", "in"),
                                  ("<", "in"), (">>", "out"), (">|", "out"), (">&", "out"), (">", "out")):
            if text.startswith(operator, at):
                self.pending = pending
                return at + len(operator)
        return at + 1

    def builders(self) -> list:
        text, index = self.text, 0
        while index < len(text):
            char = text[index]
            if char in " \t":
                self.end_word()
                index += 1
            elif char == "\n":
                self.end_command()
                index = self.bodies(index) if self.wanted else index + 1
            elif char == "#" and self.word is None:
                found = text.find("\n", index)
                index = len(text) if found < 0 else found
            elif char == "\\":
                if text[index + 1:index + 2] != "\n":  # A quoted character: ``<<\EOF``'s body is not expanded.
                    self.quoted = True
                    self.add(text[index + 1:index + 2])
                index += 2
            elif char == "'":
                found = text.find("'", index + 1)
                found = len(text) if found < 0 else found
                self.quoted = True
                self.add(text[index + 1:found])
                index = found + 1
            elif char == '"':
                index = self.double_quoted(index)
            elif char == "$":
                index = self.dollar(index)
            elif char == "`":
                index = self.backtick(index)
            elif char in "<>":
                index = self.redirection(index)
            elif char == "&" and text.startswith(("&>>", "&>"), index):
                self.end_word()
                self.pending = "out"
                index += 3 if text.startswith("&>>", index) else 2
            elif char in ";&|":
                self.end_command()
                index += 2 if text[index:index + 2] in (";;", "&&", "||", "|&", ";&") else 1
            elif char == "(":
                if (text.startswith("((", index) and self.word is None and not self.current.words
                        and len(self.stack) <= DEPTH_MAX):
                    end = _closing(text, index)
                    if _arithmetic(text, index, end):
                        index = end + 1  # ``(( i++ ))``: arithmetic, no command.
                        continue
                self.end_command()
                if len(self.stack) > DEPTH_MAX:  # Subshells within subshells past the depth: asked about, not walked.
                    self.too_deep()
                self.stack.append(self.stack[-1] if len(self.stack) > DEPTH_MAX else (*self.stack[-1], next(self.counter)))
                self.current = _Builder(self.stack[-1])
                index += 1
            elif char == ")":
                self.end_command()
                if len(self.stack) > 1:
                    self.stack.pop()
                self.current = _Builder(self.stack[-1])
                index += 1
            else:
                self.add(char)
                index += 1
        self.end_command()
        for _, _, _, builder in self.wanted:  # A here-document the script ends before: empty.
            builder.heredocs.append("")
        return self.done


def parse_script(script, scope=(), depth=0) -> list:
    """The simple commands of a shell script (``Command``), as the shell reads it, in the order they run: a command
    anywhere in it is seen (after ``;``, ``&&``, ``|``, newlines, in subshells, ``$(…)``, backticks and ``<(…)`` at any
    depth, inside double quotes too); comments, a redirection's target and the reserved words are no command's words, and
    a here-document's body is its command's. A quote left open runs to the end of the script."""
    from itertools import count
    built = _Parser(str(script or ""), tuple(scope), depth, count(1)).builders()
    return [Command(tuple(item.words), item.scope, tuple(item.inputs), tuple(item.heredocs)) for item in built]


def split_script(script) -> list:
    """The words of each simple command of a shell script (``parse_script``)."""
    return [list(command.words) for command in parse_script(script) if command.words]


def shell_script(rest):
    """The script a shell runs with ``-c`` (``bash -lc '…'``), None when it runs a file or reads its input."""
    at, has_c = 0, False
    while at < len(rest):
        word = rest[at]
        if word == "--":
            at += 1
            break
        if word in ("--rcfile", "--init-file", "-o", "-O", "+O", "+o"):
            at += 2
            continue
        if word.startswith(("-", "+")) and len(word) > 1:
            if not word.startswith("--") and "c" in word[1:]:
                has_c = True
            at += 1
            continue
        break
    return rest[at] if has_c and at < len(rest) else None


def subcommand(rest, valued=frozenset()) -> tuple:
    """(the first word of ``rest`` that is not an option, the words after it), skipping ``valued`` options' values."""
    at = 0
    while at < len(rest):
        word = rest[at]
        if word.startswith("-") and len(word) > 1:
            at += 2 if (word in valued and "=" not in word) else 1
            continue
        return word, rest[at + 1:]
    return "", []
