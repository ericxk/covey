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
from itertools import islice
from types import MappingProxyType

from covey.core import env as cenv
from covey.core.shell_words import (ASSIGNMENT, DEPTH_MAX, SHELLS, WRAPPERS, program, shell_script, short_has,
                                    skip_options, split_script)

APPROVED = "COVEY_APPROVED"  # ``COVEY_APPROVED=<question id> <command>``: the owner's yes (module docstring).
SEND, SECRET, PUSH, DELETE = "send", "secret", "push", "delete"
REFUSED = 3  # ``main``'s code for a shim's command it stopped: the shim exits 1 without running it.
GIT_SECONDS = 5  # Asking git which branch is checked out.
GLOB_MAX = 500  # Paths one glob of a deletion or read is expanded to in a hook; the rest is not looked at.
HOOK_SECONDS = 3  # A hook's decision; past them the call runs (a glob over a large network-disk tree).

# ---- send: lark-cli
GLOBAL_VALUES = frozenset({"--profile", "--as", "--format", "--jq"})  # lark-cli's own flags that take a value.
IM_SHORTCUTS = frozenset({"+messages-send", "+messages-reply", "+messages-edit"})
IM_METHODS = {"messages": frozenset({"create", "delete", "forward", "merge_forward", "patch", "update", "urgent_app",
                                     "urgent_phone", "urgent_sms"}),
              "images": frozenset({"create"}), "files": frozenset({"create"}), "threads": frozenset({"forward"})}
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
          r"|\.netrc\b|\.git-credentials|\.aws/credentials|\.kube/config\b|\.docker/config\.json)")
# A line of code that reads a file: a credential path on it is read, one elsewhere (a list of names) is not ...
READS_FILE = re.compile(r"open\(|read_text\(|read_bytes\(|expanduser\(|readFileSync|json\.load|\bcat\b|subprocess")
# ... or a line giving a name the path as its whole value (``P = '~/.codex/auth.json'``) in code that reads a file.
NAMED_PATH = re.compile(r"\s*(?:(?:const|let|var)\s+)?[A-Za-z_]\w*\s*=\s*[rbf]?['\"]\Z")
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
CODE_OPTIONS = frozenset({"-c", "-e", "-E", "--eval", "-p", "--print", "-r"})  # An interpreter's code on its command line.
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][\w-]*)\1")
INPUT = re.compile(r"(?<![<0-9])<(?![<(&])\s*([^\s<>|&;()]+)")

# ---- push
PROTECTED_BRANCHES = frozenset({"main", "master"})
GIT_VALUED = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix"})
PUSH_VALUED = frozenset({"-o", "--push-option", "--receive-pack", "--exec", "--repo"})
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
}
ASK = ("确实要做就先用问题卡问用户：检查点写 requires_user 和 questions，给这道题一个 id，写清要执行的命令；用户本人答应后，"
       "在命令前加 COVEY_APPROVED=<那道题的 id> 重跑。")


@dataclass(frozen=True)
class Hit:
    """What one call would do that the guard stops: its kind (SEND, SECRET, PUSH, DELETE), in words for the model
    (``what``), and the ``COVEY_APPROVED`` it came with ('' none)."""
    kind: str
    what: str
    approval: str = ""


def words(hit: Hit, why_not: str = "") -> str:
    """The refusal of ``hit`` for the model: what, why, and how to ask; ``why_not``: why its approval did not hold."""
    tail = f"COVEY_APPROVED={hit.approval} 没能放行：{why_not}" if why_not else ASK
    return f"Covey 拦下了这一步（{hit.what}）：{WORDS[hit.kind]}{tail}"


def approval_refusal(given: str, environ) -> str:
    """Why ``given`` (a ``COVEY_APPROVED``) does not let the call run, '' when it does: a question of this turn's topic the
    owner answered, not someone on their behalf (core/device_access.py ``approval``)."""
    from covey.core import device_access
    try:
        device_access.approval(device_access.turn_from_env(environ), given)
    except device_access.Refused as exc:
        return str(exc)
    return ""


def decide(hit: Hit | None, environ) -> str:
    """The refusal of the call ``hit`` was found in, '' when it runs: no hit, or one the owner said yes to."""
    if hit is None:
        return ""
    if not hit.approval:
        return words(hit)
    why_not = approval_refusal(hit.approval, environ)
    return words(hit, why_not) if why_not else ""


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
    """What lark-cli ``args`` (after its name) send to Feishu, '' when they send nothing (module docstring, ``send``)."""
    if any(word in ("--help", "-h", "--dry-run") for word in args):
        return ""
    found = lark_words(args)
    if not found:
        return ""
    domain, rest = found[0], found[1:]
    if domain == "api":
        method, path = (rest + ["", ""])[:2]
        sends = method.upper() not in ("", "GET") and API_SEND.search(path)
        return f"lark-cli api {method.upper()} {path}" if sends else ""
    shortcut = next((word for word in args if word.startswith("+")), "")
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
    file (``READS_FILE``), or given a name as its whole value in code that reads one (``NAMED_PATH``)."""
    for line in code.splitlines():
        found = where.inline.search(line)
        if found and (READS_FILE.search(line) or (NAMED_PATH.fullmatch(line[:found.start()])
                                                  and line[found.end():found.end() + 1] in ("'", '"')
                                                  and READS_FILE.search(code))):
            return found.group(0)
    return ""


def secret_words(name, args, where, cwd) -> str:
    """The credential file the command ``name`` ``args`` reads out, '' for none: a path among its words (not a search's
    pattern, a copy's destination or a key ssh uses), or one named in an interpreter's code (``python3 -c``). A ``.env``
    copied or packed is not read out."""
    if name in METADATA:
        return ""
    words_ = list(args)
    if INTERPRETERS.match(name):
        at = next((at + 1 for at, word in enumerate(args[:-1]) if word in CODE_OPTIONS), None)
        if at is not None:
            found = inline_read(args[at], where)
            if found:
                return found
            words_[at] = ""  # Code, not a path.
    positional = [at for at, word in enumerate(words_) if not word.startswith("-")]
    if name in PATTERN_FIRST and positional and not any(
            word in PATTERN_GIVEN or word.startswith(("--regexp=", "--file=")) for word in words_):
        words_[positional[0]] = ""
    if name in COPIERS and len(positional) > 1:
        words_[positional[-1]] = ""
    letters = RECURSIVE_READERS.get(name, "")
    whole = name in WHOLE_READERS or bool(letters) and any(
        word in ("--recursive", "--archive") or short_has(word, letters) for word in args)
    if name in PATTERN_FIRST:
        whole = whole and bool(SOUGHT.search(" ".join(args)))
    valued = USED_FILES | PATTERN_OPTIONS | NOT_READ.get(name, frozenset())
    skip = False
    for word in words_:
        if skip:
            skip = False
            continue
        if word in valued or (name in USES_KEY and word in KEY_OPTIONS):
            skip = True
            continue
        if not word or (word.startswith("-") and "=" not in word) or word.split("=", 1)[0] in valued:
            continue
        found = where.secret_path(word.split("=", 1)[1] if word.startswith("-") else word, cwd, whole)
        if found and not (name in COPIERS | PACKERS and posixpath.basename(found).startswith(".env")):
            return found
    return ""


# ---------------------------------------------------------------- push


def push_hit(args, cwd: str, git: str = "git") -> str:
    """What ``git`` ``args`` (after ``git``) would force or delete of main or master, '' for none: ``--force`` (and
    ``-f``, ``--force-with-lease``, ``+ref``), ``--delete`` (and ``:ref``) or ``--mirror``; with no branch named, the one
    checked out in ``cwd`` (or ``-C``'s directory)."""
    at, directory = 0, cwd
    while at < len(args) and args[at].startswith("-"):
        if args[at] == "-C" and at + 1 < len(args):
            directory = posixpath.join(directory or os.getcwd(), args[at + 1])
        at += 2 if args[at] in GIT_VALUED else 1
    if args[at:at + 1] != ["push"]:
        return ""
    forced = deleted = mirror = every = False
    positional, rest = [], list(args[at + 1:])
    if any(word in ("--dry-run", "-n") for word in rest):
        return ""
    while rest:
        word = rest.pop(0)
        if word == "--":
            positional += rest
            break
        name = word.split("=", 1)[0]
        if word in PUSH_VALUED:
            rest = rest[1:]
        elif name in PUSH_FORCE:
            forced = True
        elif name == "--delete":
            deleted = True
        elif name == "--mirror":
            mirror = True
        elif name in ("--all", "--branches"):
            every = True
        elif short_has(word, "f"):
            forced = True
        elif short_has(word, "d"):
            deleted = True
        elif not word.startswith("-"):
            positional.append(word)
    refspecs = positional[1:]  # After the remote.
    if mirror or (every and forced):
        return "git push " + ("--mirror" if mirror else "--all --force")
    if not (forced or deleted or any(ref.startswith(("+", ":")) for ref in refspecs)):
        return ""
    targets = []
    for ref in refspecs or ["HEAD"]:
        source, colon, target = ref.lstrip("+").partition(":")
        branch = target if colon else source
        if branch in ("HEAD", "@", ""):
            branch = current_branch(git, directory)
        changed = forced or deleted or ref.startswith(("+", ":"))
        name = branch.removeprefix("refs/heads/")
        if changed and name in PROTECTED_BRANCHES:
            targets.append(name)
    if not targets:
        return ""
    return f"git push {'删除' if deleted or any(ref.startswith(':') for ref in refspecs) else '强推'} {targets[0]}"


def current_branch(git: str, directory: str) -> str:
    """The branch checked out in ``directory``, '' when git cannot say (a detached HEAD, no repository, a timeout)."""
    try:
        done = subprocess.run([git, "-C", directory or ".", "symbolic-ref", "--short", "-q", "HEAD"], capture_output=True,
                              text=True, timeout=GIT_SECONDS, check=False)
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
        if missing or "$" in word or "`" in word or not word:
            return ""
        if not word.startswith("/"):
            if not cwd:
                return ""
            word = posixpath.join(cwd, word)
        return posixpath.normpath(word) + ("/" if word.endswith("/") and word != "/" else "")

    def secret_path(self, word: str, cwd: str, whole: bool = False) -> str:
        """The credential file ``word`` names as a path (or a glob, looked up), '' when it names none; ``whole``: a
        directory is read with all in it, and one of HOME's ``CREDENTIAL_DIRS`` counts."""
        path = self.expand(word, cwd).rstrip("/")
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
            entries = word in ("*", ".*") or word.endswith(("/*", "/.*"))
            base = (posixpath.dirname(word) or ".") if entries else word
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
                given += sorted(islice(glob.iglob(path), GLOB_MAX))
            else:
                given.append(path)
        for path in given:
            found = self.protected(path)
            if found:
                return found
        return "" if expand_globs else self.all_entries(given)

    def all_entries(self, paths) -> str:
        """Whether ``paths`` hold every entry (at least two, dot files aside) of a protected directory: what ``rm -rf
        D/*`` gave a shim."""
        parents = {}
        for path in paths:
            parents.setdefault(posixpath.dirname(path), set()).add(posixpath.basename(path))
        for parent, names in parents.items():
            if len(names) < 2:
                continue
            try:
                entries = {name for name in os.listdir(parent) if not name.startswith(".")}
            except OSError:
                continue
            if entries and entries <= names:
                found = self.protected(parent)
                if found:
                    return f"{found}，要删的是它下面的全部内容"
        return ""


def delete_targets(name, args):
    """The words of what ``name`` ``args`` delete recursively: rm -r's paths, find's start points when it deletes with
    no test (``-delete``, ``-exec rm -r``); None when it deletes nothing recursively."""
    if name == "rm":
        at = args.index("--") if "--" in args else len(args)
        if not any(word in ("-r", "-R", "--recursive") or short_has(word, "rR") for word in args[:at]):
            return None
        return [word for word in args[:at] if not word.startswith("-")] + list(args[at + 1:])
    if name == "find":
        starts = []
        for word in args:
            if word.startswith(("-", "(", "!")):
                break
            starts.append(word)
        rest = args[len(starts):]
        removes = "-delete" in rest or any(
            word in ("-exec", "-execdir") and rest[at + 1:at + 2] and program(rest[at + 1]) == "rm"
            and any(short_has(arg, "rR") or arg == "--recursive" for arg in rest[at + 2:]) for at, word in enumerate(rest))
        if not removes or any(word in FIND_TESTS for word in rest):
            return None
        return starts or ["."]
    return None


# ---------------------------------------------------------------- a command line


def without_heredocs(script: str) -> tuple[str, list]:
    """``script`` with its here-documents' bodies taken out, and the bodies an interpreter reads (``python3 - <<'EOF'``):
    a file a heredoc writes (``cat > notes.md <<EOF``) is not read for credentials."""
    lines, kept, code = script.split("\n"), [], []
    at = 0
    while at < len(lines):
        line = lines[at]
        kept.append(line)
        at += 1
        for match in HEREDOC.finditer(line):
            # Its end: the word alone on a line, or followed by what closes a script around it (``bash -lc "…⏎PY"``).
            ending = re.compile(rf"\s*{re.escape(match.group(2))}([\"'`);]*)\s*")
            end = next((index for index in range(at, len(lines)) if ending.fullmatch(lines[index])), len(lines))
            body = "\n".join(lines[at:end])
            first = next(iter(split_script(line[:match.start()])), [""])
            if INTERPRETERS.match(program(first[0]) if first else ""):
                code.append(body)
            if end < len(lines):
                kept.append(ending.fullmatch(lines[end]).group(1))
            at = end + 1 if end < len(lines) else end
    return "\n".join(kept), code


def simple_commands(script: str, depth: int = 0):
    """Each simple command of ``script``: (the environment it gets of the script: ``NAME=value`` before it and what was
    exported before; the variables its ``$NAME`` words take: those and every assignment before it; the program's name; its
    arguments), the wrappers (sudo, env, timeout, xargs …), shells' ``-c`` scripts and ``eval`` looked through."""
    exported, variables = {}, {}
    for words_ in split_script(script):
        for assigned, name, args in _unwrap(list(words_), {}, depth):
            if name == "export":
                pairs = dict(word.split("=", 1) for word in args if ASSIGNMENT.fullmatch(word))
                exported.update(pairs)
                variables.update(pairs)
            elif not name:
                variables.update(assigned)  # ``D=/x`` alone: a variable of the script, not of its commands.
            else:
                yield {**exported, **assigned}, {**variables, **assigned}, name, args


def _unwrap(words_, assigned, depth):
    assigned = dict(assigned)
    while words_ and ASSIGNMENT.fullmatch(words_[0]):
        key, _, value = words_.pop(0).partition("=")
        assigned[key] = value
    if not words_ or depth > DEPTH_MAX:
        if not words_:
            yield assigned, "", []
        return
    name, rest = program(words_[0]), words_[1:]
    if name in WRAPPERS:
        if name == "env":
            assigned.update(word.split("=", 1) for word in rest if ASSIGNMENT.fullmatch(word))
        yield from _unwrap(skip_options(rest, *WRAPPERS[name]), assigned, depth + 1)
    elif name in SHELLS and shell_script(rest) is not None:
        for inner in split_script(shell_script(rest)):
            yield from _unwrap(list(inner), assigned, depth + 1)
    elif name == "eval":
        for inner in split_script(" ".join(rest)):
            yield from _unwrap(list(inner), assigned, depth + 1)
    else:
        yield assigned, name, rest


def command_hit(script: str, where: Where) -> Hit | None:
    """The first thing the shell command ``script`` would do that the guard stops, None for none (a hook's Bash call,
    agy's run_command)."""
    text, code = without_heredocs(str(script or ""))
    for body in code:
        found = inline_read(body, where)
        if found:
            return Hit(SECRET, f"读 {found}")
    cwd = where.cwd
    for match in INPUT.finditer(text):
        found = where.secret_path(match.group(1), cwd)
        if found:
            return Hit(SECRET, f"读 {found}")
    for exported, variables, name, args in simple_commands(text):
        approval = str(exported.get(APPROVED) or "")
        if name in ("cd", "pushd"):
            target = [word for word in args if not word.startswith("-")]
            cwd = where.expand(target[0], cwd, variables) if len(target) == 1 else ""
            continue
        found = lark_send(args) if name == "lark-cli" else push_hit(args, cwd) if name == "git" else ""
        if found:
            return Hit(SEND if name == "lark-cli" else PUSH, found, approval)
        targets = delete_targets(name, args)
        found = where.too_wide(targets, cwd, variables) if targets else ""
        if found:
            return Hit(DELETE, f"{name} 递归删除：{found}", approval)
        found = secret_words(name, args, where, cwd)
        if found:
            return Hit(SECRET, f"读 {found}", approval)
    return None


def path_hit(path, where: Where) -> Hit | None:
    """A Read, Grep or view_file call of ``path`` that reads a credential file, None for any other."""
    found = where.secret_path(str(path), where.cwd) if path else ""
    return Hit(SECRET, f"读 {found}") if found else None


def argv_hit(name: str, real: str, args, where: Where) -> Hit | None:
    """What a shim's command (``name`` with ``args``, as the shell expanded them; ``real``: the program the shim runs)
    would do that the guard stops, its approval from the environment (``COVEY_APPROVED``)."""
    approval = str(cenv.get(APPROVED, "", where.environ) or "")
    if name == "lark-cli":
        found = lark_send(args)
        return Hit(SEND, found, approval) if found else None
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
            "file": "path", "path": "path", "searchpath": "path", "directorypath": "path", "searchdirectory": "path"}


def claude_hit(call: dict, where: Where) -> Hit | None:
    """Claude Code's PreToolUse ``call`` (its ``tool_name``, ``tool_input``)."""
    tool, given = str(call.get("tool_name") or ""), call.get("tool_input")
    if not isinstance(given, dict):
        return None
    if tool == "Bash":
        return command_hit(str(given.get("command") or ""), where)
    if tool == "Read":
        return path_hit(given.get("file_path"), where)
    if tool == "Grep":
        return path_hit(given.get("path"), where)
    return None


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


def agy_hit(call: dict, environ) -> Hit | None:
    tool, params = agy_params(call)
    where = Where.of(environ, params.get("cwd") or os.getcwd())
    if tool in AGY_COMMANDS:
        return command_hit(params.get("command", ""), where)
    if tool in AGY_READS:
        return path_hit(params.get("path"), where)
    return None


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
            reason = decide(agy_hit(call, environ), environ)
        else:
            reason = decide(claude_hit(call, Where.of(environ, call.get("cwd") or os.getcwd())), environ)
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
