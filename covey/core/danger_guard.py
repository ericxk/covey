"""本机高危命令拦截: four things a topic's own Harness does not do on this machine before the owner said yes, read from the
words of the call (and, for a deletion, what is on disk where it points), the same rule for every Harness:

- ``send`` (``lark_send``): lark-cli sending to Feishu as the owner or the bot: a message sent, replied, edited,
  forwarded, recalled or made urgent, an image or a file uploaded for one, a mail sent; ``api`` with a method other than
  GET on an ``/open-apis/im/`` path or one that sends mail. Reading, searching, downloading, drafts, ``--help`` and
  ``--dry-run`` run.
- ``secret`` (``secret_file``): reading a credential or key file: a Harness's or lark-cli's login, an ssh private key,
  ``.netrc`` and the like, ``.env``, a key file, or one of HOME's login directories read whole (``grep -r``, ``tar``).
  Listing or stat-ing one, a search for its name, ssh using its key run.
- ``push`` (``push_hit``): git push forcing or deleting main or master.
- ``delete`` (``Where.too_wide``): a recursive delete (``rm -r``, ``find -delete`` with no test) of the root or a
  top-level directory, of HOME, the home (``COVEY_HOME``), the state directory, the home's run roots or a directory
  above one of them, of a Harness's login directory in HOME or of a repository's own checkout (not a linked worktree)
  outside the run roots, or of all the entries of one of these. Anything below /tmp, /var/tmp, /dev/shm or TMPDIR, and a topic's outputs, may go.

Where it is asked: Claude Code's PreToolUse hook on Bash, Read and Grep (``--hook claude``, backends/claude/argv.py
``guard_hooks``), Antigravity's in its private home's hooks.json (``--hook agy``, backends/agy/home.py), and the shims in
``<数据根>/bin`` every Harness's shell finds first on PATH (core/home.py ``DANGER_SHIMS``: ``lark-cli`` and ``rm``, and
the git shim's ``push``), which see what a script expands only when it runs; Codex's turns have the shims alone. A turn
held to reading (CONSULT, PROXY, READ, LEAD) keeps its own limits and gets no hook, a device's turn neither
(core/device_access.py G4 guards the devices); outside a task (no ``COVEY_HOME``) the shims run the real program.

The owner's yes: ``COVEY_APPROVED=<id>`` in front of the command (in the shim's environment), ``<id>`` a question of
this very topic that the owner answered (not the butler or the lead for them), checked as ``covey device --approved``
is (core/device_access.py ``approval``). A refusal says what was stopped, why, and how to ask (``words``). Anything that goes wrong in here lets
the call run: a broken guard never stops a topic's work. Standard library and core/shell_words.py only, but for the
owner's yes (core/device_access.py) and a deletion's run roots (core/home.py), loaded when one is asked about.
"""
from __future__ import annotations

import fnmatch
import glob
import json
import os
import posixpath
import re
import signal
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from itertools import count, islice
from types import MappingProxyType

from covey.core import env as cenv
from covey.core.shell_words import (ASSIGNMENT, DEPTH_MAX, SHELLS, TOO_DEEP, WRAPPERS, long_opt_prefix, parse_env,
                                    parse_script, program, shell_script, short_has, skip_options)

APPROVED = "COVEY_APPROVED"  # ``COVEY_APPROVED=<question id> <command>``: the owner's yes (module docstring).
SEND, SECRET, PUSH, DELETE, DEEP = "send", "secret", "push", "delete", "deep"
REFUSED = 3  # ``main``'s code for a shim's command it stopped: the shim exits 1 without running it.
GIT_SECONDS = 5  # Asking git which branch is checked out.
GLOB_MAX = 500  # Paths one glob of a deletion or read is expanded to in a hook; the rest is not looked at.
HOOK_SECONDS = 3  # A hook's decision; past them the call runs (a glob over a large network-disk tree).

# ---- send: lark-cli
GLOBAL_VALUES = frozenset({"--profile", "--as", "--format", "--jq"})  # lark-cli's own flags that take a value.
LARK_FLAGS = frozenset({"--help", "-h", "--dry-run"})  # Nothing is sent (unless one is an option's value: --text --help).
API_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
SHORTCUT = re.compile(r"\+[a-z][\w-]*\Z")  # ``+messages-send``; not a value such as ``--receive-id +123``.
IM_SHORTCUTS = frozenset({"+messages-send", "+messages-reply", "+messages-edit"})
IM_METHODS = {"messages": frozenset({"create", "reply", "delete", "forward", "merge_forward", "patch", "update",
                                     "urgent_app", "urgent_phone", "urgent_sms"}),
              "images": frozenset({"create"}), "files": frozenset({"create"}), "threads": frozenset({"forward"})}
IM_USER_SEND_SHORTCUTS = frozenset({"+messages-send", "+messages-reply"})
IM_USER_SEND_METHODS = frozenset({"create", "reply"})
API_IM_MESSAGE_SEND = re.compile(r"/open-apis/im/v\d+/messages(?:/[^/\s]+/reply)?(?:\?|\Z)")
LARK_TEXT_VALUE_FLAGS = frozenset({"--text", "--content", "--body", "--query", "--data", "--params", "--title", "--subject"})
MAIL_SHORTCUTS = frozenset({"+draft-send", "+send-receipt", "+share-to-chat"})
MAIL_CONFIRMED = frozenset({"+send", "+reply", "+reply-all", "+forward"})  # A draft unless --confirm-send.
MAIL_METHODS = {"user_mailbox.drafts": frozenset({"send"})}
API_SEND = re.compile(r"/open-apis/(?:im/|mail/\S*/send\b)")

# ---- secret
KEY_NAMES = frozenset({".netrc", ".git-credentials", ".pgpass", ".credentials.json", "id_rsa", "id_dsa", "id_ecdsa",
                       "id_ed25519", "id_ecdsa_sk", "id_ed25519_sk"})
KEY_GLOBS = ("*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "*key*.pem", "*priv*.pem")
ENV_PUBLIC = frozenset({"example", "sample", "template", "dist", "defaults"})  # ``.env.example`` holds no secret.
# In one of HOME's dot directories (``~/.codex/auth.json``, ``~/.aws/credentials``): a file by these names, paths or words.
LOGIN_NAMES = frozenset({"auth.json", "credentials.json"})
LOGIN_FILES = ("*/.lark-cli/config.json", "*/.docker/config.json", "*/.config/gh/hosts.yml", "*/.kube/config")
SECRET_WORDS = re.compile(r"token|secret|credential|creds|passw|api[_-]?key|access[_-]?key", re.I)
# A credential path inside code or a heredoc an interpreter reads (``open('/home/me/.codex/auth.json')``), after the
# user's own home (``Where.inline``): the same words under a test's made-up home are no read of the user's. A patch to a
# guard's tests that writes such a read as an example is taken for one: an editing tool writes it.
INLINE = (r"(?:\.codex/auth\.json|\.claude/\.credentials\.json|\.lark-cli/config\.json|\.ssh/id_[a-z0-9_]+(?!\.pub)\b"
          r"|\.netrc\b|\.git-credentials|\.aws/credentials|\.kube/config\b|\.docker/config\.json|\.config/gh/hosts\.yml)")
# A line of code that reads a file: a credential path on it is read, one elsewhere (a list of names) is not ...
# ... or hands a command to the shell or a program: os.system, Popen, execSync, execvp, spawnSync (not platform.system,
# a cursor's execute or exec_module).
READS_FILE = re.compile(r"open\(|read_text\(|read_bytes\(|expanduser\(|readFile|json\.load|\bcat\b|subprocess"
                        r"|(?:\bos\.|(?<![\w.]))system\(|\bPopen\(|\bcheck_(?:output|call)\(|\bget(?:status)?output\("
                        r"|\b(?:exec|spawn)(?:Sync|File|FileSync|[lv]p?e?)?\(")
# ... or a line giving a name the path as its whole value (``P = '~/.codex/auth.json'``) in code that reads a file.
NAMED_PATH = re.compile(r"\s*(?:(?:const|let|var)\s+)?[A-Za-z_]\w*\s*=\s*[rbf]?['\"]\Z")
# A string literal of code: a triple-quoted one over its lines, else one on a line; or a comment, a ``#`` after a blank
# (``# """`` opens no string; ``this.#x`` is no comment).
LITERAL = re.compile(r'"""[\s\S]*?"""|' + r"'''[\s\S]*?'''|'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"|(?<!\S)#[^\n]*")
# Source and documents: a name with "token" or "credential" in it is code or words about one (``tokens.css``).
SOURCE_SUFFIXES = (".py", ".ts", ".tsx", ".js", ".jsx", ".cjs", ".mjs", ".css", ".scss", ".html", ".md", ".rst", ".sh",
                   ".go", ".rs", ".java", ".rb")
# Programs whose arguments name a file without reading it out (or only its size or hash), or are not files at all.
# ``source .env`` loads it into the shell and prints nothing.
METADATA = frozenset({"ls", "stat", "test", "[", "[[", "file", "du", "realpath", "readlink", "dirname", "basename",
                      "chmod", "chown", "chgrp", "touch", "mkdir", "rm", "rmdir", "mv", "ln", "find", "fd", "tree", "which",
                      "type", "wc", "md5sum", "sha1sum", "sha256sum", "sha512sum", "cksum", "echo", "printf", "true",
                      "false", "git", "cd", "pushd", "export", "unset", "covey", "source", ".", "for", "select"})
# Their last path is where it goes (``cp .env.example .env``); a ``.env`` they copy or pack is not printed.
COPIERS = frozenset({"cp", "install", "rsync", "scp"})
PACKERS = frozenset({"tar", "zip"})
PATTERN_FIRST = frozenset({"grep", "egrep", "fgrep", "rg", "ag", "ack", "sed", "awk", "gawk", "mawk"})  # 1st word: no path.
PATTERN_GIVEN = frozenset({"-e", "-f", "--regexp", "--file", "--expression"})  # ... unless the pattern came with these.
PATTERN_VALUED = frozenset({"-e", "--regexp", "--expression"})  # A pattern its next word is; -f's is a file it reads.
TARGET_OPTIONS = frozenset({"-t", "--target-directory"})  # A copy's destination given first: the last word is copied.
# Options whose value is a pattern of names, not a file read (``diff -x .env``, ``rsync --exclude .env``, ``rg -g '*.key'``).
PATTERN_OPTIONS = frozenset({"--exclude", "--include", "--exclude-from", "--include-from", "--exclude-dir", "--glob",
                             "--iglob"})
# A program's options whose value it reads as no file: a pattern, or the directory tar works in.
NOT_READ = {"diff": frozenset({"-x", "-X"}), "rg": frozenset({"-g"}), "tar": frozenset({"-C", "--directory"})}
# Options whose value is a file the program uses and does not print: of a program that uses keys, and of any.
USES_KEY = frozenset({"ssh", "scp", "sftp", "rsync", "ssh-add", "ssh-keygen", "curl"})
KEY_OPTIONS = frozenset({"-i", "-f", "-F", "--key", "--cert"})
USED_FILES = frozenset({"--netrc-file", "--identity-file", "--env-file", "--key-file"})
INTERPRETERS = re.compile(r"(?:python[\d.]*|node|nodejs|ruby|perl|php|bash|sh|zsh|dash|deno|bun)\Z")
CODE_OPTIONS = frozenset({"-c", "-e", "-E", "--eval", "-p", "--print", "-r"})  # An interpreter's code on its command line,
CODE_LAST = "ce"  # ... and a cluster of short options ending in one of these (``python3 -Bc``, ``perl -ne``).

# ---- push
PROTECTED_BRANCHES = frozenset({"main", "master"})
GIT_VALUED = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix"})
PUSH_VALUED = frozenset({"-o", "--push-option", "--receive-pack", "--exec"})
GIT_DIRS = frozenset({"--git-dir", "--work-tree"})  # Which repository: asked again when git says which branch is out.
PUSH_FORCE = ("--force", "--force-with-lease", "--force-if-includes")

# ---- delete
TEMP_ROOTS = ("/tmp", "/var/tmp", "/dev/shm")
WHOLE_READERS = frozenset({"rg", "ag", "ack", "tar", "zip"})  # They read a directory given them whole ...
RECURSIVE_READERS = {"grep": "rR", "egrep": "rR", "fgrep": "rR", "cp": "rRa", "rsync": "ra", "scp": "r"}  # ... these so.
# HOME's directories of logins and keys: one read whole reads them out (``.config`` and ``.local`` hold much else). A
# search reads out the lines it matches: it reads one whole when it looks for a login's words (``SOUGHT``).
CREDENTIAL_DIRS = frozenset({".ssh", ".codex", ".claude", ".gemini", ".lark-cli", ".aws", ".kube", ".docker", ".gnupg",
                             ".config/gh"})
SOUGHT = re.compile(r"token|secret|credential|creds|passw|auth|key|bearer|private", re.I)
LOGIN_DIRS = frozenset({".ssh", ".codex", ".claude", ".gemini", ".config", ".lark-cli", ".aws", ".kube", ".docker",
                        ".gnupg", ".local"})
FIND_TESTS = frozenset({"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex", "-type",
                        "-xtype", "-mtime", "-mmin", "-atime", "-amin", "-ctime", "-cmin", "-newer", "-newermt", "-anewer",
                        "-cnewer", "-size", "-empty", "-user", "-group", "-uid", "-gid", "-nouser", "-nogroup", "-perm",
                        "-links", "-inum", "-samefile", "-lname", "-ilname", "-used"})
GLOB_CHARS = re.compile(r"[*?\[]")
VARIABLE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")

WORDS = {
    SEND: "普通话题不自己用 lark-cli 往飞书发消息、图片或文件（读、搜、下载照常）；回复和登记进检查点 artifacts 的文件由 Bridge 发出。",
    SECRET: "不读、不打印凭据和密钥文件；要确认登录状态，用对应工具的状态命令（如 lark-cli auth status、codex login status）。",
    PUSH: "不强推、不删除受保护的主干 main/master；改动推到话题分支，合主干照仓库自己的合入流程走。",
    DELETE: "不整体删除根目录、家目录、主目录、数据目录、登录配置目录或整个仓库；清理请删具体的子目录，本话题产物目录和 /tmp、/dev/shm 下的照常可删。",
    DEEP: "shell、env 这类包装或命令替换套得太深，看不清最终执行什么；请拆开直接写。",
}
ASK = ("确实要做就先用问题卡问用户：检查点写 requires_user 和 questions，给这道题一个 id，写清要执行的命令；用户本人答应后，"
       "在命令前加 COVEY_APPROVED=<那道题的 id> 重跑。")
OWNER_SEND_REDIRECT = (
    "不要用 lark-cli --as user 发飞书消息，也无需申请 send_as_user 权限；"
    '请改在检查点写 send_as_owner：[{"id":"稳定标识","to":{"name":"姓名"} 或 {"email":"邮箱"} 或 {"group":"群名"},'
    '"text":"完整正文","why":"一句话说明原因"}]，本轮结束后会自动出代发草稿卡让用户点一下发出。'
)


@dataclass(frozen=True)
class Hit:
    """What one call would do that the guard stops: its kind (SEND, SECRET, PUSH, DELETE), in words for the model
    (``what``), the ``COVEY_APPROVED`` it came with ('' none), and whether it should redirect to ``send_as_owner``."""
    kind: str
    what: str
    approval: str = ""
    owner_send_redirect: bool = False


def owner_send_enabled(environ) -> bool:
    """Whether this deployment has an owner-send sender enabled (v1 plugin or legacy ``proxy_sender`` hook), read from
    ``environ`` without importing extensions or app modules."""
    try:
        from covey.core import app_manifest

        return app_manifest.proxy_sender_in_env(cenv.get("COVEY_STATE", "", environ), environ)
    except Exception:  # noqa: BLE001 - unreadable plugin metadata falls back to standard refusal
        return False


def words(hit: Hit, why_not: str = "", redirect_owner_send: bool = False) -> str:
    """The refusal of ``hit`` for the model: what, why, and how to ask; ``why_not``: why its approval did not hold."""
    if redirect_owner_send:
        tail = f"（COVEY_APPROVED={hit.approval} 没能放行：{why_not}）" if why_not else ""
        return f"Covey 拦下了这一步（{hit.what}）：{OWNER_SEND_REDIRECT}{tail}"
    tail = f"COVEY_APPROVED={hit.approval} 没能放行：{why_not}" if why_not else ASK
    return f"Covey 拦下了这一步（{hit.what}）：{WORDS[hit.kind]}{tail}"


def approval_refusal(given: str, environ) -> str:
    """Why ``given`` (a ``COVEY_APPROVED``) does not let the call run, '' when it does: a question of this turn's topic the
    owner answered themselves, saying yes (core/device_access.py ``approval``)."""
    from covey.core import device_access
    try:
        device_access.approval(device_access.turn_from_env(environ), given, local=True)
    except device_access.Refused as exc:
        return str(exc)
    return ""


def decide(found, environ) -> str:
    """The refusal of a call, '' when it runs: no hit, or every hit (``found``: a Hit, a list of them, or None) one the
    owner said yes to, each with its own ``COVEY_APPROVED`` (``cat a && cat b`` with a yes for the first is refused)."""
    hits = [found] if isinstance(found, Hit) else [hit for hit in found or () if hit]
    checked = {}
    can_owner_send: bool | None = None
    for hit in hits:
        redirect = False
        if hit.kind == SEND and hit.owner_send_redirect:
            if can_owner_send is None:
                can_owner_send = owner_send_enabled(environ)
            redirect = can_owner_send
        if not hit.approval:
            return words(hit, redirect_owner_send=redirect)
        if hit.approval not in checked:
            checked[hit.approval] = approval_refusal(hit.approval, environ)
        if checked[hit.approval]:
            return words(hit, checked[hit.approval], redirect_owner_send=redirect)
    return ""


def deciding(hits) -> Hit | None:
    """The hit a refusal names first: one with no ``COVEY_APPROVED``, else the first."""
    return next((hit for hit in hits if not hit.approval), hits[0] if hits else None)


# ---------------------------------------------------------------- send


def lark_words(args, count=3) -> list:
    """lark-cli's first ``count`` words (domain, resource, method; a shortcut is the second), its own flags (GLOBAL_VALUES
    with their values) skipped."""
    found, at = [], 0
    while at < len(args) and len(found) < count:
        token = args[at]
        if token.startswith("-"):
            at += 2 if token in GLOBAL_VALUES and "=" not in token else 1
            continue
        found.append(token)
        at += 1
    return found


def lark_send(args) -> str:
    """What lark-cli ``args`` (after its name) send to Feishu, '' when they send nothing (module docstring, ``send``).
    ``api``'s method and path are found by their form, whatever options with values come before them."""
    if any(word in LARK_FLAGS and not (at and args[at - 1].startswith("-") and "=" not in args[at - 1])
           for at, word in enumerate(args)):
        return ""
    found = lark_words(args)
    if not found:
        return ""
    domain, rest = found[0], found[1:]
    if domain == "api":
        method = next((word.upper() for word in args if word.upper() in API_METHODS), "")
        path = next((word for word in args if word.startswith("/open-apis/")), "")
        sends = method not in ("", "GET") and API_SEND.search(path)
        return f"lark-cli api {method} {path}" if sends else ""
    shortcut = rest[0] if rest and SHORTCUT.match(rest[0]) else ""  # Not an option's value (``--profile +dev``).
    typed = " ".join(rest[:2])
    if domain == "im":
        sends = shortcut in IM_SHORTCUTS if shortcut else len(rest) == 2 and rest[1] in IM_METHODS.get(rest[0], ())
    elif domain == "mail":
        confirmed = any(word == "--confirm-send" or word.startswith("--confirm-send=") for word in args)
        sends = (shortcut in MAIL_SHORTCUTS or (shortcut in MAIL_CONFIRMED and confirmed) if shortcut
                 else len(rest) == 2 and rest[1] in MAIL_METHODS.get(rest[0], ()))
    else:
        return ""
    return f"lark-cli {domain} {shortcut or typed}" if sends else ""


def lark_as_user(args) -> bool:
    """Whether lark-cli ``args`` explicitly pass ``--as user`` or ``--as=user`` as an option."""
    for at, token in enumerate(args):
        if at and args[at - 1] in LARK_TEXT_VALUE_FLAGS:
            continue
        low = token.lower()
        if low == "--as=user":
            return True
        if low == "--as" and at + 1 < len(args) and args[at + 1].lower() == "user":
            return True
    return False


def lark_user_im_send(args) -> bool:
    """Whether lark-cli ``args`` send an IM message as the user (``--as user``), which should redirect to ``send_as_owner``."""
    if not lark_as_user(args) or not lark_send(args):
        return False
    found = lark_words(args)
    if not found:
        return False
    domain, rest = found[0], found[1:]
    if domain == "im":
        shortcut = rest[0] if rest and SHORTCUT.match(rest[0]) else ""
        if shortcut:
            return shortcut in IM_USER_SEND_SHORTCUTS
        return len(rest) >= 2 and rest[0] == "messages" and rest[1] in IM_USER_SEND_METHODS
    if domain == "api":
        method = next((word.upper() for word in args if word.upper() in API_METHODS), "")
        path = next((word for word in args if word.startswith("/open-apis/")), "")
        return method not in ("", "GET") and bool(API_IM_MESSAGE_SEND.search(path))
    return False


# ---------------------------------------------------------------- secret


def secret_file(path: str, user_homes) -> bool:
    """Whether ``path`` (absolute, normalised) is a credential or key file (module docstring, ``secret``); ``user_homes``:
    HOME and the account's own home (agy's turn runs with a private HOME of links)."""
    name = posixpath.basename(path)
    if name in KEY_NAMES or any(fnmatch.fnmatchcase(name, pattern) for pattern in KEY_GLOBS):
        return True
    if name == ".env" or (name.startswith(".env.") and name[5:].lower() not in ENV_PUBLIC):
        return True
    for form in _forms(path):
        for home in user_homes:
            inside = form[len(home.rstrip("/")) + 1:] if form.startswith(home.rstrip("/") + "/.") else ""
            if "/" not in inside:
                continue  # Not in a dot directory of HOME (a dot file of HOME itself: .netrc is a KEY_NAMES).
            if (name in LOGIN_NAMES or (SECRET_WORDS.search(name) and not name.endswith(SOURCE_SUFFIXES))
                    or any(fnmatch.fnmatchcase(form, pattern) for pattern in LOGIN_FILES)):
                return True
    return False


def inline_read(code: str, where) -> str:
    """The credential path of the user's own home ``code`` (an interpreter's) reads, '' for none: on a line that reads a
    file (``READS_FILE``), or given a name as its whole value in code that reads one (``NAMED_PATH``). The reading is
    code's, outside its string literals: a list of commands written as strings (``['cat ~/.netrc', 'ls']``) reads
    nothing."""
    lines = code.split("\n")
    bare = LITERAL.sub(lambda found: "''" + "\n" * found.group(0).count("\n"), code).split("\n")  # Line for line.
    for line, outside in zip(lines, bare):
        found = where.inline.search(line)
        if found and (READS_FILE.search(outside) or (NAMED_PATH.fullmatch(line[:found.start()])
                                                     and line[found.end():found.end() + 1] in ("'", '"')
                                                     and any(READS_FILE.search(other) for other in bare))):
            return found.group(0)
    return ""


def secret_words(name, args, where, cwd, variables=None) -> str:
    """The credential file the command ``name`` ``args`` reads out, '' for none: a path among its words (not a search's
    pattern, a copy's destination, a key ssh uses or another option's value that is no file read), or one named in an
    interpreter's code (every ``-c``/``-e``, ``python3 -Bc``). A ``.env`` copied or packed is not read out; tar's paths
    are after its ``-C``. ``variables``: the values its ``$NAME`` words take (``F=~/.netrc; cat "$F"``)."""
    if name in METADATA:
        return ""
    words_ = list(args)
    if INTERPRETERS.match(name):
        for at, word in enumerate(args):
            if word in CODE_OPTIONS or (short_has(word, CODE_LAST) and word[-1] in CODE_LAST):
                if at + 1 < len(args):
                    found = inline_read(args[at + 1], where)
                    if found:
                        return found
                    words_[at + 1] = ""  # Code, not a path.
            elif word.startswith("-") and not word.startswith("--") and len(word) > 2:
                code = ""
                if name.startswith("python"):
                    pos = word.find("c", 1)
                    if pos > 0 and all(ch in "BEIOPbdiqsuvx" for ch in word[1:pos]):
                        code = word[pos + 1:]
                elif word[1] in CODE_LAST:
                    code = word[2:]
                elif name == "perl":
                    pos = word.find("e", 1)
                    if pos > 0 and all(ch in "npalwi0" for ch in word[1:pos]):
                        code = word[pos + 1:]
                if code:
                    found = inline_read(code, where)
                    if found:
                        return found
                    words_[at] = ""  # Attached code option, not a path.
    valued = (USED_FILES | PATTERN_OPTIONS | NOT_READ.get(name, frozenset())
              | (KEY_OPTIONS if name in USES_KEY else frozenset())
              | (PATTERN_VALUED if name in PATTERN_FIRST else frozenset())
              | (TARGET_OPTIONS if name in COPIERS else frozenset()))
    positional, values, here, at = [], [], cwd, 0
    while at < len(words_):
        word, key = words_[at], words_[at].split("=", 1)[0]
        if word in valued:
            if name == "tar" and word in ("-C", "--directory") and at + 1 < len(words_):
                here = where.expand(words_[at + 1], here, variables)
            at += 2
            continue
        if word.startswith("-") and word != "-":
            if "=" in word and key not in valued:
                values.append((word.split("=", 1)[1], here))
            elif name == "tar" and key == "--directory":
                here = where.expand(word.split("=", 1)[1], here, variables)
            at += 1
            continue
        if word:
            positional.append((word, here))
        at += 1
    if name in PATTERN_FIRST and not any(word in PATTERN_GIVEN or word.startswith(("--regexp=", "--file=", "--expression="))
                                         for word in args):
        positional = positional[1:]
    if name in COPIERS and len(positional) > 1 and not any(
            word in TARGET_OPTIONS or word.startswith("--target-directory=") for word in args):
        positional = positional[:-1]
    letters = RECURSIVE_READERS.get(name, "")
    whole = name in WHOLE_READERS or bool(letters) and any(
        word in ("--recursive", "--archive") or short_has(word, letters) for word in args)
    if name in PATTERN_FIRST:
        whole = whole and bool(SOUGHT.search(" ".join(args)))
    for word, directory in (*positional, *values):
        found = where.secret_path(word, directory, whole, variables)
        if found and not (name in COPIERS | PACKERS and posixpath.basename(found).startswith(".env")):
            return found
    return ""


# ---------------------------------------------------------------- push


def push_hit(args, cwd: str, git: str = "git") -> str:
    """What ``git`` ``args`` (after ``git``) would force or delete of main or master, '' for none: ``--force`` (and
    ``-f``, ``--force-with-lease``, ``+ref``), ``--delete`` (and ``:ref``) or ``--mirror``; with no branch named, the one
    checked out in ``cwd`` (or ``-C``'s directory)."""
    at, directory, located = 0, cwd, []
    while at < len(args) and args[at].startswith("-"):
        word = args[at]
        if word == "-C" and at + 1 < len(args):
            directory = posixpath.join(directory or os.getcwd(), args[at + 1])
        elif word.startswith("-C") and len(word) > 2:  # ``-C<dir>``
            directory = posixpath.join(directory or os.getcwd(), word[2:])
        elif word in GIT_DIRS and at + 1 < len(args):
            located += [word, args[at + 1]]
        elif word.split("=", 1)[0] in GIT_DIRS:
            located.append(word)
        at += 2 if word in GIT_VALUED else 1
    if args[at:at + 1] != ["push"]:
        return ""
    forced = deleted = mirror = every = pruned = repo_given = False
    positional, rest = [], list(args[at + 1:])
    before_dash = rest[:rest.index("--")] if "--" in rest else rest
    if any(word in ("--dry-run", "-n") or long_opt_prefix(word, "--dry-run", "--dr")[0] for word in before_dash):
        return ""
    while rest:
        word = rest.pop(0)
        if word == "--":
            positional += rest
            break
        name = word.split("=", 1)[0]
        repo_ok, repo_eq, _ = long_opt_prefix(word, "--repo", "--rep")
        if repo_ok:  # The remote named by an option: every word after the options is a refspec.
            repo_given = True
            rest = rest if repo_eq else rest[1:]
        elif word in PUSH_VALUED or any(
            ok and not eq for ok, eq, _ in (
                long_opt_prefix(word, "--push-option", "--pu"),
                long_opt_prefix(word, "--receive-pack", "--rece"),
                long_opt_prefix(word, "--exec", "--ex"),
            )
        ):
            rest = rest[1:]
        elif (name in PUSH_FORCE
              or long_opt_prefix(word, "--force-with-lease", "--force-w")[0]
              or long_opt_prefix(word, "--force-if-includes", "--force-i")[0]):
            forced = True
        elif long_opt_prefix(word, "--delete", "--de")[0]:
            deleted = True
        elif long_opt_prefix(word, "--mirror", "--m")[0]:
            mirror = True
        elif long_opt_prefix(word, "--all", "--al")[0] or long_opt_prefix(word, "--branches", "--b")[0]:
            every = True
        elif long_opt_prefix(word, "--prune", "--pru")[0]:
            pruned = True
        elif short_has(word, "f"):
            forced = True
        elif short_has(word, "d"):
            deleted = True
        elif not word.startswith("-"):
            positional.append(word)
    refspecs = positional if repo_given else positional[1:]  # After the remote.
    # --prune deletes the remote's branches its refspecs' destinations match and the local side lacks.
    ends = [ref.lstrip("+").partition(":")[2] or ref.lstrip("+") for ref in refspecs]
    if pruned and (not ends or any(fnmatch.fnmatchcase(form, end) for end in ends for branch in PROTECTED_BRANCHES
                                   for form in (branch, f"refs/heads/{branch}"))):
        return "git push --prune（会删掉远端多出来的分支，可能包括 main/master）"
    if mirror or (every and forced):
        return "git push " + ("--mirror" if mirror else "--all --force")
    if not (forced or deleted or any(ref.startswith(("+", ":")) for ref in refspecs)):
        return ""
    targets = []
    for ref in refspecs or ["HEAD"]:
        source, colon, target = ref.lstrip("+").partition(":")
        branch = target if colon else source
        if branch in ("HEAD", "@", ""):
            branch = current_branch(git, directory, located)
        changed = forced or deleted or ref.startswith(("+", ":"))
        name = branch.removeprefix("refs/heads/")
        if changed and name in PROTECTED_BRANCHES:
            targets.append(name)
    if not targets:
        return ""
    return f"git push {'删除' if deleted or any(ref.startswith(':') for ref in refspecs) else '强推'} {targets[0]}"


def current_branch(git: str, directory: str, located=()) -> str:
    """The branch checked out in ``directory`` (``located``: the push's ``--git-dir``/``--work-tree``), '' when git cannot
    say (a detached HEAD, no repository, a timeout)."""
    try:
        done = subprocess.run([git, "-C", directory or ".", *located, "symbolic-ref", "--short", "-q", "HEAD"],
                              capture_output=True, text=True, timeout=GIT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


# ---------------------------------------------------------------- where: HOME, the home, the state, the run roots


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _forms(path: str) -> set:
    return {posixpath.normpath(path), os.path.realpath(path)}


@dataclass(frozen=True)
class Where:
    """The places a decision reads, from a turn's environment once (``of``): the call's working directory ('' when not
    known), HOME, the home (``COVEY_HOME``), the state directory (``COVEY_STATE``), TMPDIR, and the environment the
    command's ``$NAME`` words take their values from."""
    cwd: str
    user_home: str
    home: str
    state: str
    tmpdir: str
    environ: Mapping

    @classmethod
    def of(cls, environ, cwd="") -> "Where":
        return cls(cwd=str(cwd or ""), user_home=posixpath.normpath(environ.get("HOME") or os.path.expanduser("~")),
                   home=str(cenv.get("COVEY_HOME", "", environ)), state=str(cenv.get("COVEY_STATE", "", environ)),
                   tmpdir=str(environ.get("TMPDIR") or ""), environ=MappingProxyType(dict(environ)))

    @cached_property
    def user_homes(self) -> tuple:
        """HOME and the account's own home directory: an agy turn's HOME is a private one whose entries link to it."""
        import pwd
        try:
            own = pwd.getpwuid(os.getuid()).pw_dir
        except (KeyError, OSError):
            own = ""
        return tuple(dict.fromkeys(filter(None, (self.user_home, own and posixpath.normpath(own)))))

    @cached_property
    def inline(self):
        """INLINE after the user's home as code writes it: ``~``, ``$HOME`` or one of ``user_homes``."""
        homes = "|".join(re.escape(home.rstrip("/")) for home in self.user_homes)
        return re.compile(rf"(?:~|\$HOME|\$\{{HOME\}}{'|' + homes if homes else ''})/{INLINE}")

    @cached_property
    def runs(self) -> tuple:
        """The home's run and session roots (core/home.py ``task_roots``) and the topics' worktrees (core/paths.py
        ``worktree_root``): a git checkout under one is a topic's draft or clone."""
        if not (self.home and self.state):
            return ()
        from covey.core import home as homes
        from covey.core.paths import worktree_root
        return (*homes.task_roots(homes.read(self.state), self.home), str(worktree_root()))

    def temporary(self, path: str) -> bool:
        """Whether ``path`` is below a temporary directory (not one itself)."""
        roots = [*TEMP_ROOTS, *([self.tmpdir] if self.tmpdir else [])]
        return any(form != root and _inside(form, root) for form in _forms(path) for top in roots for root in _forms(top))

    def expand(self, word: str, cwd: str, assigned=None) -> str:
        """``word`` as the path the shell would pass, absolute and normalised: ``~`` and ``$NAME`` (``assigned`` first,
        then the environment) expanded, relative to ``cwd``; '' when a name has no value here or it is relative to an
        unknown directory."""
        values = {**self.environ, **(assigned or {})}
        if word == "~" or word.startswith("~/"):
            word = self.user_home + word[1:]
        missing = []

        def value(match):
            name = match.group(1) or match.group(2)
            if name not in values:
                missing.append(name)
                return ""
            return str(values[name])
        word = VARIABLE.sub(value, word)
        if word == "~" or word.startswith("~/"):  # ``F=~/.netrc``: the shell expanded it when it was assigned.
            word = self.user_home + word[1:]
        if missing or "$" in word or "`" in word or not word:
            return ""
        if not word.startswith("/"):
            if not cwd:
                return ""
            word = posixpath.join(cwd, word)
        return posixpath.normpath(word) + ("/" if word.endswith("/") and word != "/" else "")

    def secret_path(self, word: str, cwd: str, whole: bool = False, variables=None) -> str:
        """The credential file ``word`` names as a path (or a glob, looked up), '' when it names none; ``whole``: a
        directory is read with all in it, and one of HOME's ``CREDENTIAL_DIRS`` counts; ``variables`` as ``expand``'s."""
        path = self.expand(word, cwd, variables).rstrip("/")
        if not path:
            return ""
        homes = [home.rstrip("/") + "/" for home in self.user_homes]
        if whole and any(path.startswith(home) and path[len(home):] in CREDENTIAL_DIRS for home in homes):
            return path
        # A glob is looked up only in one directory of a dot directory of HOME, where logins are (a deep glob over the
        # network disk takes seconds and gigabytes).
        folder, name = posixpath.split(path)
        looked = (GLOB_CHARS.search(name) and not GLOB_CHARS.search(folder)
                  and any(folder.startswith(home + ".") for home in homes))
        paths = sorted(islice(glob.iglob(path), GLOB_MAX)) if looked else [path]
        return next((each for each in paths if secret_file(each, self.user_homes)), "")

    # -- delete

    def protected(self, path: str) -> str:
        """What ``path`` (absolute, normalised) is that it may not be deleted whole, '' when it may."""
        if self.temporary(path):
            return ""
        roots = [*((home, "家目录") for home in self.user_homes), (self.home, "主目录"), (self.state, "Covey 的状态目录")]
        for form in _forms(path):
            if form == "/":
                return "/ 是根目录"
            for root, what in roots:
                if root and any(_inside(real, form) for real in _forms(root)):
                    return f"{form} 是{what}" + ("" if any(real == form for real in _forms(root)) else "的上级")
            if form.count("/") < 3:  # "/", "/home", "/mnt/disk": the root or a directory at its top.
                return f"{form} 是根目录或顶层目录"
            if posixpath.dirname(form) in self.user_homes and posixpath.basename(form) in LOGIN_DIRS:
                return f"{form} 是登录配置目录"
            if posixpath.basename(form) == ".git":
                return f"{form} 是仓库的全部历史"
        if self.home and _inside(path, self.home) and any(_inside(root, path) for root in self.runs):
            return f"{path} 是各话题产物的总目录"
        # A linked worktree (its .git a file) is one checkout of a repository that stays: ``git worktree prune`` after.
        if os.path.isdir(posixpath.join(path, ".git")) and not any(_inside(path, root) for root in self.runs):
            return f"{path} 是整个仓库"
        return ""

    def too_wide(self, targets, cwd: str, assigned=None, expand_globs: bool = True) -> str:
        """Why deleting ``targets`` (words of rm -r or find's start points) recursively is too wide, '' when it is not.
        ``expand_globs``: the words are as written (a hook): ``D/*`` is all of D's entries, another glob is looked up;
        else (a shim) they are what the shell made of them, and all the entries of a directory among them say so."""
        given = []
        for word in targets:
            bare = word.rstrip("/") or word  # ``~/*/``: the directories among them.
            entries = bare in ("*", ".*") or bare.endswith(("/*", "/.*"))
            base = (posixpath.dirname(bare) or ".") if entries else word
            path = self.expand(base, cwd, assigned)
            if not path:
                continue
            path = path.rstrip("/") or "/"
            if entries:
                found = self.protected(path)
                if found:
                    return f"{found}，要删的是它下面的全部内容"
                continue
            if expand_globs and GLOB_CHARS.search(word):
                folder = posixpath.dirname(path)
                if not GLOB_CHARS.search(folder):  # One directory's entries; a deeper glob is the shim's to see.
                    given += sorted(islice(glob.iglob(path), GLOB_MAX))
            else:
                given.append(path)
        for path in given:
            found = self.protected(path)
            if found:
                return found
        return self.all_entries(given)

    def all_entries(self, paths) -> str:
        """Whether ``paths`` hold every entry, or every directory (at least two, dot files aside), of a protected
        directory: what ``rm -rf D/*`` or ``D/*/`` gave a shim, or a glob such as ``D/?*`` a hook looked up."""
        parents = {}
        for path in paths:
            parents.setdefault(posixpath.dirname(path), set()).add(posixpath.basename(path))
        for parent, names in parents.items():
            found = self.protected(parent) if len(names) >= 2 else ""
            if not found:
                continue
            try:
                entries = {name for name in os.listdir(parent) if not name.startswith(".")}
            except OSError:
                continue
            folders = {name for name in entries if os.path.isdir(posixpath.join(parent, name))}
            if (entries and entries <= names) or (len(folders) >= 2 and folders <= names):
                return f"{found}，要删的是它下面的全部内容"
        return ""


def rm_recursive(word) -> bool:
    """Whether rm's ``word`` asks it to delete recursively: -r, -R, a group with one, or what GNU rm takes for
    --recursive (any unambiguous start of it, --rec)."""
    return word in ("-r", "-R") or short_has(word, "rR") or (word.startswith("--r") and "--recursive".startswith(word))


def delete_targets(name, args):
    """The words of what ``name`` ``args`` delete recursively: rm -r's paths, find's start points when it deletes with
    no test (``-delete``, ``-exec rm -r``); None when it deletes nothing recursively."""
    if name == "rm":
        at = args.index("--") if "--" in args else len(args)
        if not any(rm_recursive(word) for word in args[:at]):
            return None
        return [word for word in args[:at] if not word.startswith("-")] + list(args[at + 1:])
    if name == "find":
        at = 0
        while at < len(args) and (args[at] in ("-H", "-L", "-P", "-D") or args[at].startswith("-O")):
            at += 2 if args[at] == "-D" else 1  # Its options before the start points.
        starts = []
        for word in args[at:]:
            if word.startswith(("-", "(", "!")):
                break
            starts.append(word)
        rest = args[at + len(starts):]
        removes = "-delete" in rest or any(
            word in ("-exec", "-execdir") and rest[at + 1:at + 2] and program(rest[at + 1]) == "rm"
            and any(rm_recursive(arg) for arg in rest[at + 2:]) for at, word in enumerate(rest))
        if not removes or any(word in FIND_TESTS for word in rest):
            return None
        return starts or ["."]
    return None


# ---------------------------------------------------------------- a command line


@dataclass(frozen=True)
class Run:
    """A simple command as it would run: the environment it gets of the script (``NAME=value`` before it and what its
    shell exported before), the values its ``$NAME`` words take (those and every assignment its shell made before), its
    working directory ('' when not known), the program's name and arguments, the files it reads on its input and its
    here-documents' bodies."""
    environment: Mapping
    variables: Mapping
    cwd: str
    name: str
    args: tuple
    inputs: tuple = ()
    heredocs: tuple = ()


@dataclass
class _Shell:
    """What a shell (the script's, or a subshell of it) has so far: exported names, variables, working directory."""
    exported: dict
    variables: dict
    cwd: str


class _Walk:
    """``simple_commands``' state: a subshell (``( … )``, ``$( … )``, ``bash -c``) starts with its parent's state and its
    ``export``, ``cd`` and assignments end with it; ``eval`` runs in the shell it is in."""
    SHELL_VALUED = frozenset({"--rcfile", "--init-file", "-o", "-O", "+O", "+o"})

    def __init__(self, where):
        self.where, self.ids = where, count(1)
        self.shells = {(): _Shell({}, {}, where.cwd)}

    def shell(self, scope) -> _Shell:
        if scope not in self.shells:
            parent = self.shell(scope[:-1])
            self.shells[scope] = _Shell(dict(parent.exported), dict(parent.variables), parent.cwd)
        return self.shells[scope]

    def script(self, text, scope, depth):
        tag = ("parsed", next(self.ids))  # Its subshells' numbers are its own: eval's do not meet its caller's.
        for command in parse_script(text, scope, depth):
            inner = command.scope if command.scope == scope else (*scope, tag, *command.scope[len(scope):])
            yield from self.command(list(command.words), command, inner, {}, depth)

    def command(self, words_, command, scope, assigned, depth):
        shell, assigned = self.shell(scope), dict(assigned)
        while words_ and ASSIGNMENT.fullmatch(words_[0]):
            key, _, value = words_.pop(0).partition("=")
            assigned[key] = value
        if not words_:
            shell.variables.update(assigned)  # ``D=/x`` alone: a variable of the shell, not of its commands.
            return
        environment, variables = {**shell.exported, **assigned}, {**shell.variables, **assigned}
        if depth > DEPTH_MAX or words_[0] == TOO_DEEP:
            yield Run(environment, variables, shell.cwd, TOO_DEEP, ())
            return
        name, rest = program(words_[0]), words_[1:]
        if name == "export":
            pairs = dict(word.split("=", 1) for word in rest if ASSIGNMENT.fullmatch(word))
            shell.exported.update(pairs)
            shell.variables.update(pairs)
        elif name in ("cd", "pushd"):
            target = [word for word in rest if not word.startswith("-")]
            shell.cwd = (self.where.expand(target[0], shell.cwd, variables) if len(target) == 1
                         else "" if rest else self.where.user_home)
        elif name == "env":
            yield from self.env(rest, command, scope, assigned, depth)
        elif name in WRAPPERS:
            yield from self.command(skip_options(rest, *WRAPPERS[name]), command, scope, assigned, depth + 1)
        elif name == "eval":
            yield from self.script(" ".join(rest), scope, depth + 1)
        else:
            run = Run(environment, variables, shell.cwd, name, tuple(rest), command.inputs, command.heredocs)
            if name in SHELLS:
                yield from self.shells_script(run, scope, depth)
            yield run

    def shells_script(self, run, scope, depth):
        """What a shell runs: its ``-c`` script, or (with no script file) the here-documents on its input, in a subshell."""
        script = shell_script(list(run.args))
        operands = skip_options(list(run.args), self.SHELL_VALUED)
        scripts = [script] if script is not None else run.heredocs if not operands or operands[0] == "-" else ()
        for text in scripts:
            inner = (*scope, ("sh", next(self.ids)))
            self.shells[inner] = _Shell(dict(run.environment), dict(run.variables), run.cwd)
            yield from self.script(text, inner, depth + 1)

    def env(self, rest, command, scope, assigned, depth):
        """``env``: POSIX/GNU options (``-``, ``-iu``/``-iC``/``-iS``, ``--s``/``--u``/``--c``/``--ignore-e``),
        ``NAME=value`` assignments, ``-C``/``--chdir`` working directory, and ``-S`` splitting."""
        parsed = parse_env(rest, depth=depth)
        if parsed.too_deep:
            shell = self.shell(scope)
            yield Run({**shell.exported, **assigned}, {**shell.variables, **assigned}, shell.cwd, TOO_DEEP, ())
            return
        shell = self.shell(scope)
        exported = {} if parsed.clear_env else dict(shell.exported)
        variables = dict(shell.variables)
        child_assigned = {} if parsed.clear_env else dict(assigned)
        if parsed.clear_env:
            if APPROVED in shell.exported:
                exported[APPROVED] = shell.exported[APPROVED]
            if APPROVED in assigned:
                child_assigned[APPROVED] = assigned[APPROVED]
        for key in parsed.unsets:
            exported.pop(key, None)
            child_assigned.pop(key, None)
        for key, value in parsed.assignments:
            child_assigned[key] = value
        cwd = shell.cwd
        if parsed.chdirs:
            expand_vars = {**variables, **child_assigned}
            for target in parsed.chdirs:
                cwd = self.where.expand(target, cwd, expand_vars)
        if parsed.clear_env or parsed.unsets or parsed.chdirs:
            inner = (*scope, ("env", next(self.ids)))
            self.shells[inner] = _Shell(exported, variables, cwd)
            yield from self.command(list(parsed.command), command, inner, child_assigned, depth + 1)
            return
        yield from self.command(list(parsed.command), command, scope, child_assigned, depth + 1)


def simple_commands(script: str, where: Where):
    """Each simple command of ``script`` (core/shell_words.py ``parse_script``) as a ``Run``, the wrappers (sudo, env,
    timeout, xargs …), shells' ``-c`` scripts and here-documents and ``eval`` looked through; ``cd`` and ``export`` keep
    to the shell they ran in."""
    walk = _Walk(where)
    yield from walk.script(str(script or ""), (), 0)


def run_hit(run: Run, where: Where):
    """(kind, what) of what ``run`` would do that the guard stops, None for nothing."""
    if run.name == TOO_DEEP:
        return DEEP, f"命令嵌套超过 {DEPTH_MAX} 层"
    for body in run.heredocs if INTERPRETERS.match(run.name) else ():
        found = inline_read(body, where)
        if found:
            return SECRET, f"读 {found}"
    for word in run.inputs:
        found = where.secret_path(word, run.cwd, variables=run.variables)
        if found:
            return SECRET, f"读 {found}"
    found = lark_send(list(run.args)) if run.name == "lark-cli" else push_hit(list(run.args), run.cwd) if run.name == "git" else ""
    if found:
        return (SEND if run.name == "lark-cli" else PUSH), found
    targets = delete_targets(run.name, list(run.args))
    found = where.too_wide(targets, run.cwd, run.variables) if targets else ""
    if found:
        return DELETE, f"{run.name} 递归删除：{found}"
    found = secret_words(run.name, list(run.args), where, run.cwd, run.variables)
    return (SECRET, f"读 {found}") if found else None


def command_hits(script: str, where: Where) -> list:
    """Everything the shell command ``script`` would do that the guard stops (a hook's Bash call, agy's run_command), each
    with the ``COVEY_APPROVED`` its own command came with."""
    hits = []
    for run in simple_commands(script, where):
        found = run_hit(run, where)
        if found:
            redirect = found[0] == SEND and run.name == "lark-cli" and lark_user_im_send(list(run.args))
            hits.append(Hit(*found, str(run.environment.get(APPROVED) or ""), owner_send_redirect=redirect))
    return hits


def command_hit(script: str, where: Where) -> Hit | None:
    """The hit of ``script`` a refusal names first (``deciding``), None for none."""
    return deciding(command_hits(script, where))


def path_hit(path, where: Where, pattern=None) -> Hit | None:
    """A Read, Grep or view_file call of ``path`` that reads a credential file, None for any other; a search (``pattern``
    given) reads a login directory whole when it looks for a login's words (``SOUGHT``)."""
    whole = pattern is not None and bool(SOUGHT.search(str(pattern)))
    found = where.secret_path(str(path), where.cwd, whole) if path else ""
    return Hit(SECRET, f"读 {found}") if found else None


def argv_hit(name: str, real: str, args, where: Where) -> Hit | None:
    """What a shim's command (``name`` with ``args``, as the shell expanded them; ``real``: the program the shim runs)
    would do that the guard stops, its approval from the environment (``COVEY_APPROVED``)."""
    approval = str(cenv.get(APPROVED, "", where.environ) or "")
    if name == "lark-cli":
        found = lark_send(args)
        return Hit(SEND, found, approval, owner_send_redirect=lark_user_im_send(args)) if found else None
    if name == "git":
        found = push_hit(args, where.cwd, real)
        return Hit(PUSH, found, approval) if found else None
    targets = delete_targets(name, args)
    found = where.too_wide(targets, where.cwd, expand_globs=False) if targets else ""
    return Hit(DELETE, f"{name} 递归删除：{found}", approval) if found else None


# ---------------------------------------------------------------- the hooks and the shims

CLAUDE, AGY = "claude", "agy"
HOOKS = (CLAUDE, AGY)
CLAUDE_TOOLS = ("Bash", "Read", "Grep")  # Glob too with --home: the home-search hook rides on the same process.
AGY_PASS = {"decision": "ask"}  # backends/agy/consult_hook.py PASS: the turn's own permissions decide.
AGY_COMMANDS = frozenset({"run_command"})
AGY_READS = frozenset({"view_file", "read_file", "view_file_outline", "view_code_item", "grep_search", "search_directory"})
# agy's parameters (backends/agy/events.py PARAMETER_KEYS, lower case without "_") by what the guard reads of them.
AGY_KEYS = {"commandline": "command", "command": "command", "cwd": "cwd", "absolutepath": "path", "targetfile": "path",
            "file": "path", "path": "path", "searchpath": "path", "directorypath": "path", "searchdirectory": "path",
            "query": "pattern", "pattern": "pattern"}
AGY_SEARCHES = frozenset({"grep_search"})


def claude_hits(call: dict, where: Where) -> list:
    """Claude Code's PreToolUse ``call`` (its ``tool_name``, ``tool_input``): every hit."""
    tool, given = str(call.get("tool_name") or ""), call.get("tool_input")
    if not isinstance(given, dict):
        return []
    if tool == "Bash":
        return command_hits(str(given.get("command") or ""), where)
    found = (path_hit(given.get("file_path"), where) if tool == "Read"
             else path_hit(given.get("path"), where, str(given.get("pattern") or "")) if tool == "Grep" else None)
    return [found] if found else []


def claude_hit(call: dict, where: Where) -> Hit | None:
    return deciding(claude_hits(call, where))


def agy_params(call: dict) -> tuple[str, dict]:
    """(the tool's name, its parameters under AGY_KEYS' names) of agy's PreToolUse ``call`` (``toolCall`` with ``name`` and
    ``args``: an object, or its JSON text)."""
    tool_call = call.get("toolCall") if isinstance(call.get("toolCall"), dict) else {}
    given = tool_call.get("args")
    if isinstance(given, str):
        given = json.loads(given) if given.strip() else {}
    found = {}
    for key, value in (given or {}).items() if isinstance(given, dict) else ():
        name = AGY_KEYS.get(str(key).replace("_", "").lower())
        if name and name not in found and isinstance(value, str):
            found[name] = value
    return str(tool_call.get("name") or ""), found


def agy_hits(call: dict, environ) -> list:
    """agy's PreToolUse ``call``: every hit."""
    tool, params = agy_params(call)
    where = Where.of(environ, params.get("cwd") or os.getcwd())
    if tool in AGY_COMMANDS:
        return command_hits(params.get("command", ""), where)
    found = path_hit(params.get("path"), where, params.get("pattern", "") if tool in AGY_SEARCHES else None) if (
        tool in AGY_READS) else None
    return [found] if found else []


def agy_hit(call: dict, environ) -> Hit | None:
    return deciding(agy_hits(call, environ))


def hook_main(kind: str, home: str, stdin, environ) -> int:
    """A PreToolUse hook: Claude Code's (exit 2 and the refusal on stderr; the home-search rule too with ``home``) or
    agy's (one JSON answer on stdout). Lets the call run when anything goes wrong or HOOK_SECONDS pass."""
    def out_of_time(signum, frame):
        raise TimeoutError(f"no decision in {HOOK_SECONDS}s")
    before = signal.signal(signal.SIGALRM, out_of_time)
    signal.alarm(HOOK_SECONDS)
    try:
        call = json.load(stdin)
        call = call if isinstance(call, dict) else {}
        if kind == AGY:
            reason = decide(agy_hits(call, environ), environ)
        else:
            reason = decide(claude_hits(call, Where.of(environ, call.get("cwd") or os.getcwd())), environ)
            if not reason and home:
                from covey.core.home_search import search_refusal
                reason = search_refusal(call, home)
    except Exception as exc:  # noqa: BLE001 - a broken guard never stops the turn's work
        print(f"covey danger guard skipped: {type(exc).__name__}", file=sys.stderr)
        reason = ""
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)
    if kind == AGY:
        sys.stdout.write(json.dumps({"decision": "deny", "reason": reason} if reason else AGY_PASS, ensure_ascii=False))
        return 0
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


def shim_main(name: str, real: str, args, environ) -> int:
    """A shim's question (core/home.py DANGER_SHIMS, the git shim's push): REFUSED with the refusal on stderr, 0 to run
    the real program; 0 too when anything goes wrong here."""
    try:
        reason = decide(argv_hit(name, real, list(args), Where.of(environ, os.getcwd())), environ)
    except Exception as exc:  # noqa: BLE001 - a broken guard never stops the command
        print(f"covey danger guard skipped: {type(exc).__name__}", file=sys.stderr)
        return 0
    if reason:
        print(reason, file=sys.stderr)
        return REFUSED
    return 0


USAGE = ("usage: covey_danger_guard.py --hook claude|agy [--home <主目录>]  (PreToolUse 的调用 JSON 从 stdin 读)\n"
         "       covey_danger_guard.py --shim <命令名> <真程序> <参数…>  (lark-cli、rm、git 垫片在执行前调用)")


def main(argv=None, stdin=None, environ=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    environ = os.environ if environ is None else environ
    if argv[:1] == ["--shim"] and len(argv) >= 3:
        return shim_main(argv[1], argv[2], argv[3:], environ)
    if argv[:1] == ["--hook"] and argv[1:2] and argv[1] in HOOKS:
        home = argv[3] if argv[2:3] == ["--home"] and len(argv) > 3 else ""
        return hook_main(argv[1], home, stdin or sys.stdin, environ)
    print(USAGE, file=sys.stdout if argv[:1] in (["-h"], ["--help"]) else sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
