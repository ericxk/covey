"""A turn's reply looked at against what is there, without a model (实查): the files it names, the commits it names, the
tests it says passed and whether the commits it delivers were checked before review, in about BUDGET seconds once the
turn has ended. The finding goes on the job's record (``FIELD``); when something the reply says was not found it goes
into the log too, and ``note`` puts it in one line the owner sees under the reply (app/turns/turn_delivery.py texts) and the lead in the turn's 专项回执 (app/project/project_loop.py end_receipt).
The reply that goes out is never held back for it, its saved text unchanged (a working turn's may have been sent back
once before, see 实查退回 below).

- Files: a path the reply names (``covey/app/x.py``, ``/abs/dir/y.md``, with or without ``:12``) is found when it exists
  under a root (the turn's workdir, each repository the topic uses: core/topic_repos.py ``where``) or one level below
  a repository (below the workdir only when the topic uses none: ``_bases``), when a step of the turn read or wrote a
  path that ends with it (core/topic_repos.py ``paths_of``), or when a command of the turn has it in its words. Only a
  path whose place is here is held to it: a relative one whose first directory is under a root, an absolute one whose
  directory is there; one relative to a place the reply does not say (``r4/record.md`` of a topic's outputs) or on
  another machine is not. Numbers (``14/22.7``, ``42.6/60.2ms``), two
  names for one (``a.ts/b.ts``) and git's own files are no paths.
- Commits: an id of 7 to 40 hex digits with a digit and a letter is known when a step named it or a repository at hand
  has it (one ``git cat-file --batch-check`` each, a worktree and its repository asked once); one after "sha256", "镜像",
  "话题" and the like is a digest or an id, not a commit. When the budget runs out before every repository was asked,
  none is unknown (``cut``).
- Tests: the reply says tests passed (``TEST_CLAIM`` within one clause, not "若测试通过", "测试没有通过", "未能通过测试",
  "需要测试全部通过", "测试通过环境变量控制" or "全量下载并通过校验") and no command of the turn ran tests (``TEST_RUN``, an
  acceptance script and the repository's checks too). A turn that passes on others' results (a lead's wake-up, the
  Bridge's wake-up of a topic: core/turn_source.py WAKE, BRIDGE_WAKE) is not held to it.
- 送审前检查: a commit the checkpoint delivers, in a repository with that check, that nothing says passed
  (core/land_checks.py ``unchecked``). The delivery is the turn's own whoever woke it, so a woken topic is held to it.

``check`` stops looking when the budget is spent and says so (``cut``); a device's turn is looked at for its tests only
(its files and repositories are not on this machine).

实查退回: a working turn's reply is looked at once more before it goes out, for three things only (``SENT_BACK``): tests it
says passed that no command ran, a relative path here that is nowhere, and a delivered commit that was not checked.
``send_back`` finds them (no model; git only for the last, asked when the checkpoint delivers a commit; waited for BUDGET
seconds at most, HOLD with such a commit), only for a turn that changed a file (``working``, ``wrote``: told from its
steps alone, before anything is read from disk; a turn that only wrote its plans into the topic's outputs is let go
once that is read), and app/turns/fact_bounce.py runs the turn once more on its session, told what to fix. Whatever
the second run ends with, the look above still runs on the reply that goes out.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from covey.core import home, land_checks, topic_repos, turn_source
from covey.core.background import FACT_CHECK, FACT_SEND_BACK
from covey.core.checkpoint import HEX, checkpoint_delivery, delivery_commits, read_checkpoint
from covey.core.jobs import housekeep_job_record, job_key
from covey.core.reply_check import strip_code
from covey.core.topics import read_topic
from covey.core.trace import CHECKPOINT_STEP, HAND_TITLES, edited_paths

FIELD = "fact_check"  # A job record's: what ``check`` found, when the reply named anything it looks at.
BUDGET = 0.4  # Seconds for one reply, git included.
HOLD = 1.0  # Seconds the reply waits for its note at most: git on a stuck network disk outlasts its own timeout.
MAX_NAMED = 30  # Paths, and commits, looked at per reply; the rest is counted as cut.
SHOWN = 5  # Unfound ones kept on the record.
NOTED = 2  # Unfound paths, and unknown commits, ``note`` names; more are an "等".
ITEM_CHARS = 60  # Characters of one of them ``note`` shows, its end kept (a file's name is at the end of its path).
PATH = re.compile(r"(?<![\w:/.~@-])(/?(?:[\w.-]+/)+[\w.-]*\.(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{1,8})(?::\d+(?:-\d+)?)?"
                  r"(?![\w/])")
NUMBERS = re.compile(r"[-+]?\d[\d.]*[a-z%]{0,3}(?:/[-+]?\d[\d.]*[a-z%]{0,3})+", re.I)  # 42.6/60.2ms, 66.63s/95.66s
# A directory of a path that is a file's name: "a.ts/b.ts" names two files, not one in a.ts.
FILE_NAMED = re.compile(r"\.(?:py|ts|tsx|js|jsx|mjs|cjs|json|jsonl|md|txt|ya?ml|toml|css|html|sh|go|rs|java|png|jpe?g|csv|log)\Z")
URL = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.I)
COMMIT = re.compile(r"(?<![0-9A-Za-z_/.-])(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}(?![0-9A-Za-z_/-])")
# Words just before a hex id that say it is no commit: a digest, an image, a topic's, a job's or a session's id.
NOT_COMMIT = re.compile(r"(?:sha\d*|md5|digest|hash|哈希|镜像|image|话题|topic|任务键|job|session|会话|token)\W{0,3}"
                        r"(?:前缀|摘要|值|号|id)?\W{0,3}\Z", re.I)
# Within one clause: a claim never runs past 。，；！？： or a line's end ("本轮未跑测试。修改已通过语法检查" claims no test),
# spaces within it are its words ("pytest 全部通过", "all tests passed"), and "test" is a word of its own (not "latest").
_CLAUSE = r"[^\n。；;！？!?，,：:]"
TEST_CLAIM = re.compile(
    rf"(?:测试|用例|单测|全量(?:测试|用例|单测|检查)|(?<![A-Za-z])(?:py|unit)?tests?(?![A-Za-z])){_CLAUSE}{{0,12}}?"
    r"(?:全部|都|全)?(?:通过|过了|全过|没有失败|passed|pass\b|green)"
    rf"|(?:通过|过了)(?!的){_CLAUSE}{{0,4}}(?:测试|用例|单测)|(?<![\d,])\d[\d,]*\s*(?:例|个用例|项测试|个测试|tests?)\s*"
    r"(?:全部|都)?(?:通过|过了|passed|ok)",
    re.I)
_W = r"(?<![\w-])"  # A command word's start (a word boundary that a hyphenated name does not have).
# Each part starts only where a word does and runs a bounded way: no part is tried again at every character of a long
# word (a 10 KB command took seconds to search).
TEST_RUN = re.compile(
    rf"pytest|unittest|test_map\.py|land\.py|scripts/test|vitest|jest|{_W}playwright\s+test"
    rf"|{_W}(?:p?npm|yarn|bun|deno)\s(?:[^;&|\n]{{0,60}}\s)?(?:run\s+)?test(?![\w-])"  # pnpm --filter web test
    rf"|{_W}go test|{_W}cargo test|{_W}make (?:test|check)|{_W}tox(?![\w-])|{_W}ctest|{_W}mvn test|{_W}gradle test"
    rf"|{_W}p?npm run (?:lint|check|build)|{_W}tsc(?![\w-])"
    # A package script named test:x, a project's test.sh, a repository's own checks, a test file run as it is, an
    # acceptance or end-to-end script (node's own runner: NODE_TEST).
    rf"|{_W}test:[\w-]+|test\.sh\b|code_taste_check|prompt_eval|formal_check|privacy_check"
    # Lint, type and the repository's map checks: what a turn runs as its checks before it says they passed.
    rf"|(?:code_map|concepts)\.py\s+--check|{_W}pyflakes|{_W}ruff\s+check|{_W}mypy(?![\w-])"
    rf"|{_W}python[\d.]*\s+(?:-\S+\s+)*[\"']?(?=\S*(?:tests?/|test_))[^\s\"']*\.py(?=$|[\s\"'`;&|)])"
    rf"|(?:verify|accept|smoke|e2e)\w{{0,40}}\.(?:py|sh)"
    rf"|check_\w{{1,60}}\.py",
    re.I)
NODE_TEST = (re.compile(rf"{_W}node\b"), re.compile(r"\s--test\b"))  # node, then --test in the same command of a line.
# A command cut short ("…": Antigravity's steps keep some 600 characters) whose purpose says it ran tests.
RAN_SAID = re.compile(r"(?:跑|运行|执行|复跑|实跑|重跑|\brun\b)[^·]{0,30}(?:单测|单元测试|测试|用例|\btests?\b)", re.I)
# A claim that is no fact of the turn: a condition, a plan or a rule before it in its sentence or inside it ("若测试
# 通过", "要求测试全过", "测试若全部通过"), a step to follow after it ("测试通过后再合并"), or no pass in it ("测试没有通过").
IF_WORDS = r"(?:若|如果|假如|即使|就算|哪怕|只要|一旦|要求|等待|正等|等到|确保|才能|是否|能否|直到|否则)"
IF_BEFORE = re.compile(IF_WORDS + r"[^。；;\n]{0,26}\Z")
THEN_AFTER = re.compile(r"\s*(?:后|之后|以后|再|才|就)")
NOT_PASSED = re.compile(r"没|未|不(?!仅)|失败|fail", re.I)
# Before it in its clause: no pass ("未能通过测试", "不保证测试全部通过", "无法确认测试通过"), or one still to come ("待测试通过",
# "需要测试全部通过", "为了让单测通过", "请你确认通过测试").
NOT_YET = re.compile(r"没|未|不(?!仅)|无法|很难|难以|待|需|为了|让|请|(?<!已)确认|计划|打算|准备|应该|应当|争取|希望|预计|预期")
CLAUSE_END = re.compile(r"[。；;！？!?，,：:\n]")
# What a claim that ends with 通过 may go on with, after spaces on its line: its end, a mark, or a word of these; a letter,
# a digit or another word makes 通过 "by way of" ("测试通过环境变量控制", "单测通过 mock 隔离", "测试通过 2 个样本验证"), no
# pass. The spaces are never taken back to stand for the mark.
PASSED_THEN = re.compile(r"[ \t]*(?:$|\n|[^\sA-Za-z0-9\u4e00-\u9fff]|[了啦啊呀并且和与及也就再后无都全等])")
ESCAPED = re.compile(r"\\([`*_\[\]\\])")  # A step's detail is kept with Markdown's escapes (core/text.py safe_text).
# ... and html.escape's, undone in this order (&amp; last): a plain replace, as a script fed to a command has thousands.
ENTITIES = (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&#x27;", "'"), ("&amp;", "&"))
TESTS, FILES, CHECKS = "tests", "files", "checks"  # What a reply is sent back for (``SendBack.reasons``), in this order.
# What a working turn's reply goes back for once before it goes out (实查退回), of the contradictions ``check`` finds: tests
# it says passed that no command ran, a relative path here that is nowhere, a delivered commit not checked before review.
# Not a commit git does not know (it may be on a remote or in a clone the turn did not name) nor an absolute path (it may
# be another machine's): those are only noted.
# () sends nothing back, every finding only noted under the reply as before.
SENT_BACK = (TESTS, FILES, CHECKS)
BOUNCE_FIELD = "fact_bounce"  # A job record's (and a job's): {"reasons": what it went back for, "how": what came of it}.
# What of a command's words the shell does not run as its own, for ``wrote``: a heredoc's body (the lines after
# ``<<EOF``, ``<<'EOF'`` or ``<<\EOF`` up to the line that is ``EOF``, tabs before it only after ``<<-``: a script fed to
# python), a comment (a ``#`` that starts a word, not in quotes), a test or a sum (``[[ a > b ]]``, ``(( a > b ))``) and
# an arrow or a comparison (``->``, ``=>``, ``>=``): none of them writes a file.
HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*\\?(['\"]?)([A-Za-z_][\w-]*)\2|'[^']*'|\"(?:[^\"\\]|\\.)*\"")
COMMENT = re.compile(r"""('[^']*'|"(?:[^"\\]|\\.)*"|\\.)|(?:^|(?<=[\s;&|(]))#.*""")
COMPARED = re.compile(r"\[\[.*?\]\]|\(\(.*?\)\)|(?<=[-=])>|>(?==)")


@dataclass(frozen=True)
class SendBack:
    """What a working turn's reply is sent back for (``hard``): ``reasons``, of SENT_BACK in its order; ``files``, the
    relative paths here that are nowhere (FILES); ``commits``, the delivered ones not checked before review (CHECKS)."""

    reasons: tuple[str, ...]
    files: tuple[str, ...] = ()
    commits: tuple[str, ...] = ()

    def prompt(self) -> str:
        """What the turn is told: each contradiction and how to set it right, then that its reply is written again whole."""
        fix = []
        if TESTS in self.reasons:
            fix.append("回复说测试通过了，但这一轮的命令里没有跑过测试：现在把相关测试跑一遍，按实际结果写；"
                       "不跑就把“测试通过”改成实际情况（没跑就写没跑）。")
        if FILES in self.reasons:
            fix.append(f"回复提到的 {'、'.join(f'`{path}`' for path in self.files)} 在工作目录和相关仓库里都找不到，"
                       "这一轮也没读写过：核对路径，改成真实的路径，或者删掉。")
        if CHECKS in self.reasons:
            fix.append(f"交付里的提交 {_shown(self.commits)} 没有送审前检查的通过记录：在它的工作区里前台跑 "
                       "`python3 -B scripts/land.py check`（命令超时给到 600 秒，没跑完就再跑一次，会接着跑），"
                       "没过的修好、提交、再跑，检查点和回复里的提交号换成通过的那个；"
                       "确实过不了就照实写哪一项没过、为什么。")
        return ("[Bridge 退回实查] 这一轮的回复还没发给用户。不调模型对过这一轮的执行记录和本机文件，有对不上的地方：" + "".join(fix)
                + "检查点里写了同样说法的一并改；改好后把这一轮的最终回复完整写一遍：它会替换刚才那条发给用户。")

    @property
    def note(self) -> str:
        """The task card's line while the turn sets it right."""
        why = "、".join({TESTS: "说测试通过但这一轮没跑测试", FILES: "提到的文件本机没找到",
                        CHECKS: "交付的提交没过送审前检查"}[reason] for reason in self.reasons)
        return f"交付前实查有对不上的（{why}），先退回核对一次，改好再发给你"


def _shown(commits) -> str:
    """Commit ids as the owner and the turn are told them: eight characters each."""
    return "、".join(f"`{commit[:8]}`" for commit in commits)


def _named(prose: str) -> tuple[list[str], list[str]]:
    """The paths and commit ids ``prose`` names, each once, in order: no numbers, two names for one or git's own files
    (``NUMBERS``, ``FILE_NAMED``), no id said to be a digest or another id (``NOT_COMMIT``)."""
    paths = [path for path in dict.fromkeys(match.group(1) for match in PATH.finditer(prose))
             if not (NUMBERS.fullmatch(path) or any(FILE_NAMED.search(part) for part in path.split("/")[:-1])
                     or "/.git/" in f"/{path}" or path.endswith(".lock"))]
    commits = [match.group(0) for match in COMMIT.finditer(prose)
               if not NOT_COMMIT.search(prose[max(0, match.start() - 12):match.start()])]
    return paths, list(dict.fromkeys(commits))


def _claims(prose: str) -> bool:
    """Whether ``prose`` says tests passed as what was done (``TEST_CLAIM``, none of ``IF_BEFORE``, ``THEN_AFTER``,
    ``NOT_PASSED``, nor ``NOT_YET`` before it in its clause; a 通过 that goes on as ``PASSED_THEN`` says)."""
    for match in TEST_CLAIM.finditer(prose):
        claim = match.group(0)
        if NOT_PASSED.search(claim.removesuffix("没有失败")) or re.search(IF_WORDS, claim):
            continue
        before = prose[max(0, match.start() - 30):match.start()]
        if IF_BEFORE.search(before) or THEN_AFTER.match(prose, match.end()) or NOT_YET.search(CLAUSE_END.split(before)[-1]):
            continue
        if claim.endswith("通过") and not PASSED_THEN.match(prose, match.end()):
            continue
        return True
    return False


def _node_test(command: str) -> bool:
    """Whether ``command`` runs node's own test runner: ``node … --test`` within one of its commands (NODE_TEST), each
    line and command looked at once."""
    node, flag = NODE_TEST
    for part in re.split(r"[;&|\n]", command):
        found = node.search(part)
        if found and flag.search(part, found.end()):
            return True
    return False


def _git_known(repo: str, ids: list[str], seconds: float) -> set[str] | None:
    """Which of ``ids`` repository ``repo`` has as a commit, within ``seconds``; None when git could not say (an error,
    a timeout, no time left)."""
    if seconds <= 0:
        return None
    try:
        done = subprocess.run(["git", "-C", repo, "cat-file", "--batch-check"], input="".join(f"{i}\n" for i in ids),
                              capture_output=True, text=True, timeout=seconds, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = done.stdout.splitlines()  # "<full id> <type> <size>", "<asked> ambiguous" or "<asked> missing".
    if done.returncode or len(lines) != len(ids):
        return None
    # A short id several objects share is there (git says "missing" for it when asked for ``<id>^{commit}``).
    return {ident for ident, line in zip(ids, lines) if line.split()[1:2] in (["commit"], ["ambiguous"])}


def _checkouts(roots: list[Path]) -> list[Path]:
    """Those of ``roots`` that are git checkouts, one for each repository: a linked worktree's ``.git`` file names its
    repository's, whose objects it shares (asking both would ask the same twice)."""
    chosen = {}
    for root in roots:
        dot = root / ".git"
        try:
            gitdir = str(root / dot.read_text().split("gitdir:", 1)[1].strip()) if dot.is_file() else ""
        except (OSError, IndexError):
            continue  # Not a worktree's file git would read either.
        store = gitdir.rsplit("/worktrees/", 1)[0] if gitdir else str(dot) if dot.is_dir() else ""
        if store:
            chosen.setdefault(os.path.normpath(store), root)
    return list(chosen.values())


def _bases(roots: list[Path], repos) -> list[Path]:
    """Each root and the directories one level below the repositories among them (``repos``; a repository's package
    beside its tests), hidden ones left out. With no repository at hand the workdir's own: a workdir that holds many
    repositories (the home) is not opened when the topic names its own, or one of the others would hold a path to it."""
    named = {os.path.normpath(repo) for repo in repos}
    opened = [root for root in roots if str(root) in named] or roots
    found = list(roots)
    for root in opened:
        try:
            found += sorted(child for child in root.iterdir() if child.is_dir() and not child.name.startswith("."))
        except OSError:
            continue
    return found


def _said(trace):
    """(title, status, detail) of each step of ``trace``, its detail as the step said it (the Markdown and HTML escapes
    core/text.py safe_text keeps it with undone)."""
    for step in topic_repos.steps_of(trace):
        detail = ESCAPED.sub(r"\1", str(step.get("detail") or ""))
        for entity, char in ENTITIES:
            detail = detail.replace(entity, char)
        yield step.get("title"), step.get("status"), detail


def check(reply: str, *, trace=None, workdir: str = "", repos=(), device: bool = False, relayed: bool = False,
          commits: bool = True, unchecked=(), budget: float = BUDGET) -> dict:
    """What ``reply`` says that was not found: {"files": {"named", "unfound"}, "commits": {"named", "unknown"},
    "tests": {"claimed", "ran"}, "checks": {"unchecked"}, "cut", "ms"}, every key there; {} when it names nothing this
    looks at. ``trace``: the turn's ToolTrace, ``repos``: the directories of the repositories the topic uses, ``relayed``:
    the turn passes on others' results (its claims of tests are not looked at), ``commits``: False leaves its commit ids
    alone (no git), ``unchecked``: the delivered commits not checked before review (``_unchecked``)."""
    started = time.monotonic()
    prose = URL.sub(" ", strip_code(str(reply or "")))
    paths, named = _named(prose)
    named = named if commits else []
    claimed = not relayed and _claims(prose)
    if not (paths or named or claimed or unchecked):
        return {}
    said = list(_said(trace))
    details = " ".join(text for _, _, text in said)
    # A command step's "<purpose> · <command>" (or the command alone): only the command says what ran; one that failed
    # passed no test, and 更新检查点 writes the checkpoint whatever its words.
    commands = [text.split(" · ", 1) if " · " in text else ["", text] for title, status, text in said
                if title in topic_repos.COMMAND_TITLES and title != CHECKPOINT_STEP and status != "failed"]
    ran = any(TEST_RUN.search(command) or _node_test(command) or (command.endswith("…") and RAN_SAID.search(purpose))
              for purpose, command in commands)
    found: dict = {"tests": {"claimed": claimed, "ran": ran}, "checks": {"unchecked": list(unchecked)}, "cut": False}
    if device:
        paths, named = [], []
    roots = [Path(root) for root in dict.fromkeys(filter(None, (workdir, *repos))) if Path(root).is_dir()]
    cut = len(paths) > MAX_NAMED or len(named) > MAX_NAMED
    steps = {"steps": {n: {"title": title, "detail": text} for n, (title, _, text) in enumerate(said)}}
    touched = [path for path, _ in topic_repos.paths_of(steps, workdir=workdir or None)] if paths else []
    bases = _bases(roots, repos) if paths else []
    unfound = []
    for path in paths[:MAX_NAMED]:
        if time.monotonic() - started > budget:
            cut = True
            break
        if path.startswith("/"):  # Held to it when its directory is here.
            if os.path.exists(path) or not os.path.isdir(os.path.dirname(path)):
                continue
        elif (any((base / path).exists() for base in bases)
              or not any((base / path.split("/", 1)[0]).is_dir() for base in bases)):  # ... its first directory.
            continue
        if path.lstrip("/") not in details and not any(seen.endswith(path.lstrip("/")) for seen in touched):
            unfound.append(path)
    checkouts = _checkouts(roots) if named else []  # With none at hand, no commit is unknown.
    unknown = [ident for ident in named[:MAX_NAMED] if ident not in details] if checkouts else []
    for root in checkouts if unknown else ():
        known = _git_known(str(root), unknown, budget - (time.monotonic() - started))
        if known is None:  # Not every repository was asked: none is unknown.
            cut, unknown = True, []
            break
        unknown = [ident for ident in unknown if ident not in known]
        if not unknown:
            break
    found.update(files={"named": len(paths), "unfound": unfound[:SHOWN]},
                 commits={"named": len(named), "unknown": unknown[:SHOWN]},
                 cut=cut, ms=round((time.monotonic() - started) * 1000))
    return found


def _left_unchecked(found: dict) -> list[str]:
    """The delivered commits a ``check`` result says were not checked (a record from before this was looked at: none)."""
    return found.get("checks", {}).get("unchecked", [])


def doubtful(found: dict) -> bool:
    """Whether ``check`` (a non-empty result) found something the reply says that it could not back."""
    return bool(found["files"]["unfound"] or found["commits"]["unknown"] or _left_unchecked(found)
                or (found["tests"]["claimed"] and not found["tests"]["ran"]))


def note(found: dict) -> str:
    """The 实查 line of a ``check`` result ``found`` that is ``doubtful``, in the owner's words: what was not found, the
    first NOTED of each; '' for one that is not (or {})."""
    if not found or not doubtful(found):
        return ""
    parts = []
    for named, words in ((found["files"]["unfound"], "提到的 {}在本机没找到"), (found["commits"]["unknown"], "提交号 {}在相关仓库里查不到")):
        if named:
            shown = (item if len(item) <= ITEM_CHARS else "…" + item[1 - ITEM_CHARS:] for item in named[:NOTED])
            parts.append(words.format("、".join(f"`{item}`" for item in shown) + (" 等" if len(named) > NOTED else " ")))
    if found["tests"]["claimed"] and not found["tests"]["ran"]:
        parts.append("说测试通过了，但这一轮没跑过测试命令")
    if _left_unchecked(found):
        parts.append(f"交付的提交 {_shown(_left_unchecked(found))} 没有送审前检查的通过记录")
    return f"（实查提醒：{'；'.join(parts)}，请再核对一下。）"


def hard(found: dict, delivery_only: bool = False) -> SendBack | None:
    """The SendBack of a ``check`` result ``found`` ({} too): the SENT_BACK contradictions it has, None for none. Of the
    paths not found only the relative ones count: an absolute path may be named for another machine. ``delivery_only``: a
    turn that passes on others' results goes back for its own delivery alone."""
    if not found:
        return None
    files = tuple(path for path in found["files"]["unfound"] if not path.startswith("/"))
    commits = tuple(_left_unchecked(found))
    hits = {TESTS: found["tests"]["claimed"] and not found["tests"]["ran"], FILES: bool(files), CHECKS: bool(commits)}
    reasons = tuple(reason for reason in SENT_BACK if hits[reason] and (reason == CHECKS or not delivery_only))
    if not reasons:
        return None
    return SendBack(reasons, files if FILES in reasons else (), commits if CHECKS in reasons else ())


def _run_words(detail: str) -> str:
    """The command of a step's ``detail`` without what of it the shell does not run as its own (HEREDOC's bodies,
    COMMENT, COMPARED). The detail is "<purpose> · <command>" or the command alone, and a purpose is one line: the
    purpose ends at the last " · " of the first line outside quotes and comments (a purpose may hold " · " too, and so
    may a commit's message, a word echoed or a script's line, which stay)."""
    first, newline, rest = detail.partition("\n")
    masked = topic_repos.QUOTED.sub(lambda match: " " * len(match.group(0)), first)
    masked = COMMENT.sub(lambda match: match.group(1) or " " * len(match.group(0)), masked)
    cut = masked.rfind(" · ")
    kept, ends = [], []
    for line in ((first[cut + 3:] if cut >= 0 else first) + newline + rest).split("\n"):
        if ends:
            dash, end = ends[0]
            if (line.lstrip("\t") if dash else line) == end:
                ends.pop(0)
            continue
        line = COMMENT.sub(lambda match: match.group(1) or "", line)
        kept.append(line)
        ends = [(match.group(1), match.group(3)) for match in HEREDOC.finditer(line) if match.group(3)]
    return COMPARED.sub(" ", "\n".join(kept))


def wrote(trace, workdir: str = "", away=()) -> bool:
    """Whether the turn of ``trace`` (a ToolTrace or a copy of its steps) changed a file outside ``away`` (directories
    that hold no work of the turn: the Bridge's state with the checkpoint, the topic's outputs with its plans and
    drafts): a file tool's change (core/trace.py HAND_TITLES' edits: Edit, Write, MultiEdit, NotebookEdit, Codex's and
    Antigravity's), or a command that writes one (core/topic_repos.py paths_of: a commit, a redirection into a file, an
    edit in place; of the words the shell runs, ``_run_words``). A step that failed changed nothing, 更新检查点 is the
    Bridge's bookkeeping, a note is words: a turn that only read, searched and answered changed nothing. A relative
    path is taken from ``workdir`` (from / without one: a write all the same)."""
    here = workdir or os.sep
    fences = tuple(os.path.join(os.path.normpath(str(root)), "") for root in away if root)
    for title, status, detail in _said(trace):
        if status in ("note", "failed") or title == CHECKPOINT_STEP:
            continue
        if HAND_TITLES.get(title) == "edits":
            # One that names no file changed one all the same (os.sep: in no directory of ``away``).
            changed = [os.path.join(here, os.path.expanduser(path))
                       for path in edited_paths({"title": title, "detail": detail})] or [os.sep]
        elif title in topic_repos.COMMAND_TITLES:
            # paths_of takes a detail's command after its first " · ": an empty purpose keeps one the command holds.
            command = " · " + _run_words(detail)
            changed = [path for path, what in topic_repos.paths_of({"steps": {0: {"title": title, "detail": command}}},
                                                                    workdir=here) if what == "write"]
        else:
            continue
        if any(not os.path.join(os.path.normpath(path), "").startswith(fences) for path in changed):
            return True
    return False


def _steps(job) -> dict:
    """A copy of the steps of ``job``'s trace, its subtasks' too, taken under the trace's lock: its delivery goes on
    changing them while a thread of FACT_CHECK reads."""
    with job.trace_lock:
        return {"steps": {n: dict(step) for n, step in enumerate(topic_repos.steps_of(getattr(job, "tool_trace", None)))}}


def _within(work, seconds: float, log, what: str, then: str, name: str):
    """``work()`` in a thread of its own named ``name`` (core/background.py: FACT_CHECK a task runner waits for a while
    before it exits, FACT_SEND_BACK it does not): its value when it is done within ``seconds``, else None, and the log
    says ``what`` was late or could not start (no thread to be had) and ``then`` what of the reply. ``work`` logs its
    own failures."""
    done = []
    looking = threading.Thread(target=lambda: done.append(work()), daemon=True, name=name)
    try:
        looking.start()
    except RuntimeError as exc:
        log(f"{what} not started ({exc}): {then}")
        return None
    looking.join(seconds)
    if looking.is_alive():
        log(f"{what} still running after {seconds}s: {then}")
        return None
    return done[0] if done else None


def _scope(ctx, job, topic: dict) -> dict | None:
    """``check``'s keywords for ``job``'s turn (``topic``: its topic.json): its workdir, its repositories (the topic's and
    those this turn asked for: ``covey repo use``, its task's ``repos.json``, folded into the topic only after its reply
    is out), whether it ran on a device and whether it passes on others' results (a lead's wake-up, the Bridge's wake-up
    of a topic). None for a 代答 topic's: its replies go to other people and name no work of the turn."""
    if topic.get("proxy"):
        return None
    task_dir = topic_repos.task_dir_of(ctx.state_dir, job)
    asked = topic_repos.requests(task_dir) if task_dir else []  # Each with the repository's path and its worktree.
    repos = [topic_repos.where(repo) for repo in (*topic_repos.of_topic(topic), *map(topic_repos.from_dict, asked)) if repo]
    return {"workdir": str(getattr(ctx, "workdir", "") or ""), "repos": repos, "device": bool(getattr(ctx, "device", "")),
            "relayed": turn_source.kind(job) in (turn_source.WAKE, turn_source.BRIDGE_WAKE)}


def _delivered(job) -> list[str]:
    """The commits the checkpoint of ``job``'s turn delivers; none for a lead's wake-up, whose reply sums up its topics'."""
    if not job.checkpoint_path or turn_source.kind(job) == turn_source.WAKE:
        return []
    delivery = checkpoint_delivery(read_checkpoint(Path(job.checkpoint_path)))
    return [commit for commit in delivery_commits(delivery) if HEX.fullmatch(commit)]


def _unchecked(commits: list[str], scope: dict) -> tuple[str, ...]:
    """Those of ``commits`` (``_delivered``) not checked before review (core/land_checks.py); none on a device (its
    repositories are not on this machine)."""
    return tuple(land_checks.unchecked(scope["repos"], commits)) if commits and not scope["device"] else ()


def working(ctx, job, log) -> dict | None:
    """A copy of the steps of ``job``'s turn (``_steps``) when its reply may be sent back for what it says (实查退回):
    SENT_BACK is not empty, the turn ran on this machine, is no lead's wake-up, and changed a file outside the Bridge's
    state (``wrote``; its outputs directory is known only from disk, ``send_back``); None otherwise. Only the turn's own
    steps are read, nothing on disk: a question answered, a look around or a plan costs no more than this."""
    if not SENT_BACK or getattr(ctx, "device", "") or turn_source.kind(job) == turn_source.WAKE:
        return None
    try:
        steps = _steps(job)
    except Exception as exc:  # noqa: BLE001 - as ``settle``'s: the reply goes as it is
        log(f"fact send-back of job #{job.job_id} skipped: {type(exc).__name__}")
        return None
    return steps if wrote(steps, str(getattr(ctx, "workdir", "") or ""), (ctx.state_dir,)) else None


def send_back(ctx, job, reply: str, steps: dict, log) -> SendBack | None:
    """The SendBack of ``job``'s reply before it goes out (app/turns/fact_bounce.py; ``steps``: ``working``'s), None when
    it goes as it is: a 代答 topic's, one whose files changed are all in the topic's outputs directory (a plan or a draft
    written there: ``wrote``), or ``check`` finds nothing ``hard``. The look is ``check``'s without the commits the reply
    names (no git), in a thread of its own (FACT_SEND_BACK) waited for BUDGET seconds at most, HOLD when git is asked
    about a commit the checkpoint delivers: one that failed or did not finish by then sends nothing back, logged, and the
    note after the turn still says what it finds. A turn that passes on others' results (the Bridge's wake-up of a topic)
    goes back for its own delivery alone."""
    try:
        commits = _delivered(job)
    except Exception as exc:  # noqa: BLE001 - as ``look_hard``'s: the rest is looked at all the same
        log(f"fact send-back of job #{job.job_id} without its delivery: {type(exc).__name__}")
        commits = []

    def look_hard():
        try:
            topic = read_topic(ctx)
            scope = _scope(ctx, job, topic)
            if scope is None or not wrote(steps, scope["workdir"], (home.outputs_for(ctx, topic), ctx.state_dir)):
                return None
            found = check(reply, trace=steps, commits=False, unchecked=_unchecked(commits, scope), **scope)
            return hard(found, delivery_only=scope["relayed"])
        except Exception as exc:  # noqa: BLE001 - a look at the reply; the reply goes as it is
            log(f"fact send-back of job #{job.job_id} skipped: {type(exc).__name__}")
            return None

    sent = _within(look_hard, HOLD if commits else BUDGET, log, f"fact send-back of job #{job.job_id}",
                   "the reply goes as it is", FACT_SEND_BACK)
    if sent is not None:
        log(f"fact send-back job=#{job.job_id} reasons={','.join(sent.reasons)} files={list(sent.files)}"
            + (f" unchecked={list(sent.commits)}" if sent.commits else ""))
    return sent


def settle(ctx, job, reply: str, log) -> str:
    """``look`` at the reply of ``job``'s ended turn in a thread of its own (``_within``): its note when it is done within
    HOLD seconds, else '' (the reply goes without it; what is found still goes on the record, and the log says so)."""
    try:
        steps = _steps(job)
    except Exception as exc:  # noqa: BLE001 - as ``look``'s: the reply goes all the same
        log(f"fact check of job #{job.job_id} skipped: {type(exc).__name__}")
        return ""
    return _within(lambda: look(ctx, job, reply, log, steps), HOLD, log, f"fact check of job #{job.job_id}",
                   "the reply goes without its note", FACT_CHECK) or ""


def look(ctx, job, reply: str, log, steps) -> str:
    """``check`` the reply of ``job``'s ended turn (``steps``: a copy of its trace's, ``settle``) and keep what it found
    on the job's record, as bookkeeping (its ``updated_at`` stays: core/jobs.py housekeep_job_record); its ``note`` (''
    for none). Logs and returns '' when it cannot, and for a 代答 topic's (``_scope``)."""
    try:
        scope = _scope(ctx, job, read_topic(ctx))
        found = check(reply, trace=steps, unchecked=_unchecked(_delivered(job), scope), **scope) if scope is not None else {}
        if not found:
            return ""
        housekeep_job_record(ctx.state_dir, job_key(job.message_id, job.job_id), **{FIELD: found})
        if doubtful(found):
            log(f"fact check job=#{job.job_id} unfound={found['files']['unfound']} unknown={found['commits']['unknown']} "
                f"tests={found['tests']} unchecked={found['checks']['unchecked']} ms={found['ms']}")
        return note(found)
    except Exception as exc:  # noqa: BLE001 - a look at the reply; the turn's delivery never waits on it
        log(f"fact check of job #{job.job_id} skipped: {type(exc).__name__}")
        return ""
