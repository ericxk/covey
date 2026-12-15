"""How a shell command line falls into the simple commands it runs, read from its words alone (nothing runs): a script
split at its joins (``split_script``), the script of ``sh -c`` (``shell_script``), a wrapper's own options skipped to the
command it runs (``WRAPPERS``, ``skip_options``), a program's first word that is not an option (``subcommand``). Shared by
the device channel's dangerous commands (core/device_access.py G4) and the local guard of a topic's own shell
(core/danger_guard.py). Standard library only: a guard's hook loads it on every tool call."""
from __future__ import annotations

import posixpath
import re
import shlex

# A word of a shell script that only joins or opens commands (``split_script`` splits a script at these).
SHELL_JOINS = frozenset({";", ";;", "&", "&&", "|", "||", "|&", "(", ")", "{", "}", "!", "if", "then", "else", "elif",
                         "fi", "do", "done", "while", "until", "case", "esac", "time"})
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
SSH_VALUED = frozenset("-B -b -c -D -E -e -F -I -i -J -L -l -m -O -o -p -Q -R -S -W -w".split())

DEPTH_MAX = 8  # Shells within shells: deeper than this is taken as one to ask about.
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.S)


def short_has(word, letters) -> bool:
    """Whether ``word`` is a cluster of short options (``-rf``) with one of ``letters``."""
    return word.startswith("-") and not word.startswith("--") and len(word) > 1 and any(c in word[1:] for c in letters)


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


# A comment (``#`` starting a word, to the end of its line), or a quoted string or an escaped character it may not start in.
COMMENT = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|(?:^|(?<=[\s;&|()]))#[^\n]*""", re.M)
# What a command substitution leaves in its place: a value no one knows before it runs (``X=$(mktemp -d)`` is not
# an empty X), while the commands inside are split out like the rest.
SUBSTITUTED = "$__covey_substituted"
DOUBLE_QUOTED = re.compile(r'"(?:\\.|[^"\\])*"')
# A command substitution inside double quotes ("$(cat x)", "`cat x`"): the shell runs it, the quotes hide it from shlex.
QUOTED_SUBSTITUTION = re.compile(r"\$\(((?:[^()]|\([^()]*\))*)\)|`([^`]*)`")


def split_script(script) -> list:
    """The simple commands of a shell script, each a list of words (quotes gone): split at ``;``, ``&&``, ``|``, newlines,
    ``$(…)``, backticks and the reserved words, so a command anywhere in it is seen; comments are left out, and so is
    the word after a redirection; a substitution's value is SUBSTITUTED, and one inside double quotes is split out too. A
    script shlex cannot read (a quote not closed) is split at blanks and those marks instead."""
    text = COMMENT.sub(lambda found: "" if found.group(0).startswith("#") else found.group(0),
                       str(script).replace("\\\n", " "))
    inner = [found.group(1) or found.group(2) or "" for quoted in DOUBLE_QUOTED.finditer(text)
             for found in QUOTED_SUBSTITUTION.finditer(quoted.group(0))]
    # find's escaped parentheses group its tests: no subshell to split at.
    text = text.replace("\\(", " ").replace("\\)", " ")
    text = re.sub(r"`([^`]*)`", lambda found: f"{SUBSTITUTED} ; {found.group(1)} ; ", text)
    text = text.replace("$(", f"{SUBSTITUTED} ; ( ").replace("\n", " ; ")
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>")
        lexer.whitespace_split = True
        lexer.commenters = ""  # Taken out above, line by line: here a "#" would hide every line after it.
        words = list(lexer)
    except ValueError:  # Its joins and redirections kept as words (the loop below splits at them), its quotes dropped.
        words = [re.sub("[\'\"]", "", word) for word in re.findall(r"[;&|()<>]+|[^\s;&|()<>]+", text)]
    commands, current, redirected = [], [], False
    for word in words:
        if word in SHELL_JOINS or (word and set(word) <= set(";&|()")):
            if current:
                commands.append(current)
            current, redirected = [], False
            continue
        if word and set(word) <= set("<>&"):
            redirected = True  # The next word is where the output goes (or comes from), not a command's.
            continue
        if redirected:
            redirected = False
            continue
        current.append(word)
    if current:
        commands.append(current)
    return commands + [command for script_ in inner if script_.strip() for command in split_script(script_)]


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
