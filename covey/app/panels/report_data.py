"""用量战报的数：从任务记录（jobs/ 和按月归档）和问题记录算出一期的脱敏数，一次读完全部历史（``scan``）各期共用。

v2 有五期（``V2_PERIODS``：日报、近 7 天、近 30 天、近 90 天和全部，``figures``、``report_day``，文末一节），只出大白话的
数；下面说的六期快照（``snapshot``）是 v1 的，只留给网页战报工坊读，网页换到 v2 后连同 core/report_style.py 一起删。

脱敏在源头：每条任务记录进来先投影成 ``Run``，只留时间、状态、步数、token 计数、引擎和模型、思考预算、轮次来源的种类、
动手计数这几样，话题只留 id 的哈希（数个数、对上它用到的仓库），用户亲口的话只留去重键的哈希，标题、原话、回复、路径和账号一律
不读出来；引擎只认 Claude Code、Codex、Antigravity 三家，其余并成“其他引擎”；模型名去掉日期尾巴（八位的和六位 YYMMDD
的，网关路由的 ``flux/gemini-4-neon-261118`` 就是六位）后只放行公开型号的写法（Opus、GPT-6 Astra、Gemini 4 Neon 这类，
``MODEL_NAMES``），认不出的并进“其他模型”。话题用到的仓库只读短名、所在专项只读名字（``Place``，主战场用，隐藏姓名时由
出图那头换成代号）。快照里因此只有数、日期和这几个受控名字，网页和海报拿到什么都不会多看见一个字。

一期是本地时间的一段：今天、昨天、本周（周一零点起）、上周、近 7 天、近 30 天（``PERIODS``，``bounds``）。口径：

- 工时：一轮从开始跑（core/metrics.py ``run_start``）到执行结束（``execution_finished``），还在跑的算到现在，截在本期
  里的那一段；几轮同时跑各算各的，所以一天能有几十小时。8 小时折 1 个工作日。
- 钟表时长、并行倍率、峰值：按所有起止点扫一遍（扫描线），至少一轮在跑的总时长是钟表时长，工时除以它是并行倍率，
  同一刻在跑的最多轮数是峰值（同一时刻先结束后开始）。至少两轮同时在跑的时长另记。
- 逐日、24 小时、96 格：工时按本地时钟切到每天、每小时、每 15 分钟；多日的 24 小时和 96 格把各天同一钟点加起来。
- 凌晨：0 点到 7 点的工时和占比；这段时间里用户自己发起的轮次另数（``night_owner_turns``，问题卡回答也算），
  一轮都没有才说“没人盯”。
- 轮次：本期新开、后端跑过的轮（weekly_usage ``counted``），做完、停住了、主动停（不进跑通率的分母）按
  weekly_usage ``ended`` 分；跑通率 = 做完 ÷（做完 + 停住了）。工具步数加 ``tool_step_count``。
- 省心放手比：本期新开轮数 ÷ 发给用户的问题卡数（weekly_usage ``asked_times``，同一口径）。
- Token：主任务加各层子任务（weekly_usage ``job_tokens``），合计是输入（含缓存）加输出，缓存命中率是命中 ÷ 输入，
  均速是主任务计时的输出 ÷ 生成秒数。没报计数的轮单数 ``untracked``，不当成零。
- 连续活跃天数：到本期最后一天为止，往前每天都有后端跑过的轮的天数（今天还没有就从昨天数起），jobs/ 里的和归档里的
  都按建立日期算。

只用标准库和 covey 的读记录接口；排名、分数、百分位一概不算。"""
from __future__ import annotations

import bisect
import collections
import dataclasses
import hashlib
import re
import threading
import time
from pathlib import Path

from covey.app.panels.weekly_usage import (asked_at, asked_records, counted, created_at, ended, harness_of, job_tokens,
                                          remember, topic_kind, use_of)
from covey.cards.weekly_usage import total_tokens
from covey.core import file_cache, job_archive, metrics, projects, report_style, state_router, topic_repos, topics, turn_source
from covey.core.jobs import jobs_dir
from covey.core.model_names import model_name
from covey.core.state import read_object
from covey.core.statuses import NOT_ENDED
from covey.core.store import directory_store

# compat: web UsageReportStudio (v1 six periods) until the v2 studio lands
PERIODS = ("today", "yesterday", "week", "last_week", "7d", "30d")
NIGHT_END = 7  # 凌晨按 0–7 点算。
QUARTERS = 96
MODEL_FLOOR = 0.002  # 占比不到 0.2% 的模型并进“其他模型”。
MODELS_MOST = 6
CROWD = 10  # 同时在跑这么多轮以上的时长另记（``over10_hours``）。
OTHER_MODEL, OTHER_ENGINE = "其他模型", "其他引擎"
ENGINES = (("claude", "Claude Code"), ("codex", "Codex"), ("agy", "Antigravity"))
MODEL_NAMES = re.compile(r"(?:Opus|Sonnet|Haiku|Fable)(?: \d+(?:\.\d+)?)?"
                         r"|GPT-\d+(?:\.\d+)?(?: [A-Z][a-z]+)?"
                         r"|Gemini \d+(?:\.\d+)?(?: [A-Z][a-z]+)?"
                         r"|DeepSeek V\d+(?:\.\d+)?(?: [A-Z][a-z]+)?")
# 模型 id 末尾的发布日期（claude-sonnet-4-5-20250929、gpt-5-codex-2025-09-15，网关路由的 flux/gemini-4-neon-261118 这种
# 六位 YYMMDD，可再跟 [1m] 这类窗口标记）：先去掉再起名，同一型号不同日期的并成一个。六位的只认像日期的（月 01–12、日
# 01–31），免得把型号里本来就有的一串数字当日期去掉。
DATE_TAIL = re.compile(r"[-_@](?:\d{8}|\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|\d{4}-\d{2}-\d{2})(?=\[[^\]]*\]$|$)")
# 重跑一轮时起的消息 id：带着原来那轮的来源，不是用户又说了一句（亲口的话按来源去重，这几种再挡一道）。
RETRIED = ("auto-retry-", "policy-retry-", "retry-")
# 话题的位置每次重算都看 topic.json 变没变的天数：近这么多天有活的话题还可能改仓库、换专项；更早的读过一次就沿用
# （长周期的主战场要读全部有活的话题，两千多个每 15 分钟各查一次属性，网络盘上要好几秒）。
RECHECK_DAYS = 8
HANDS = ("commands", "failed_commands", "edits", "files", "subagents")  # 任务记录 ``hands`` 的计数（core/trace.py hands）。
DEEP_EFFORTS = frozenset({"xhigh", "max", "ultra"})  # 算“高思考”的几档思考预算。
# Claude Code 的别名（opus、sonnet……）记录里不带版本，同一家写全的 id（claude-opus-5-5、claude-opus-5）又带着版本：战报上
# 并成家名（Opus），不猜别名当时指的是哪一版，也不让同一家在长周期里拆成两三行。别家的 id 都写版本，照原样。
VERSIONED_ALIAS = re.compile(r"(Opus|Sonnet|Haiku|Fable) \d+(?:\.\d+)?")


@dataclasses.dataclass(frozen=True)
class Run:
    """一条任务记录里战报用得着的全部：别的字段从这里起就不存在了。"""
    created: float | None  # 建立时刻
    start: float | None  # 开始跑的时刻（没跑过是 None）
    end: float | None  # 执行结束的时刻；还在跑是 None
    counted: bool  # 后端跑过（未开工的启动卡、并进别轮的补充不算）
    ended: str  # weekly_usage ``ended``：done、stopped、cancelled、running……
    number: int  # 任务号（状态目录里递增的 job_id，没有是 0）：同一时刻结束的轮按它排
    owner: bool  # 这一轮的话是用户自己说的
    steps: int
    tokens: tuple | None  # (输入含缓存, 缓存命中, 输出)；没报计数是 None
    rate: tuple | None  # (主任务计时的输出, 生成秒数)
    engine: str
    model: str
    effort: str  # 思考预算（xhigh、max……），没记是 ''
    topic: str  # 话题 id 的哈希，没有话题是 ''
    source: str  # 轮次来源的种类（core/turn_source.py ``kind``）：lead 是负责人派活
    lead: str  # 负责人派活的轮：派活的负责人话题的哈希；别的轮是 ''
    said: str  # 用户亲口说的话：去重键（来源消息 id、问题卡或这一轮的消息 id）的短哈希；不是亲口的、重跑的是 ''
    hands: tuple | None  # 动手计数（``HANDS`` 的次序），含各层子任务；这一轮结束时没记的是 None


@dataclasses.dataclass(frozen=True)
class Question:
    """一张问题卡里战报用得着的：什么时候问的、谁答的、用户亲自答花了多久、选没选推荐项。"""
    at: float
    by: str  # 作答方（answers.py ``answer_by`` 的 party：owner、butler、lead、bridge）；没答或说不清是 ''
    reply: float | None  # 用户亲自答的：从问到答的秒数；别的是 None
    picked: int  # 答了推荐项的单选题数（app/answers.py ``chose_recommended``）
    counted: int  # 有一个推荐项、答了其中一项的单选题数
    answered: bool = False  # 答了（不管记没记作答方）：作答方的覆盖率用它当分母


@dataclasses.dataclass(frozen=True)
class Place:
    """一个话题在主战场里的位置：角色、所在或负责的专项名、用到的仓库短名。"""
    role: str  # topic、lead、butler、proxy（weekly_usage ``topic_kind``）
    project: str
    repos: tuple


@dataclasses.dataclass(frozen=True)
class Scan:
    """一次读出来的东西：各轮、问题卡的时刻、有活的日期和最早那天；问题卡的作答、话题的位置和逐日账本。"""
    runs: tuple
    asked: tuple
    days: frozenset
    questions: tuple = ()  # Question，和 ``asked`` 是同一批
    places: tuple = ()  # (话题哈希, Place)：跑过的话题
    ledger: dict | None = None  # 逐日账本（app/panels/report_days.py ``attach``），没接上是 None
    first: str = ""  # 最早一轮后端跑过的轮建立的那天（``2026-10-17``），一轮都没有是 ''
    archive_whole: bool = True  # 归档清单这次都读到了（core/job_archive.py ``entries``）；没读全时账本不升版本


def engine_of(harness) -> str:
    for prefix, name in ENGINES:
        if harness == prefix or harness.startswith(prefix + "-"):
            return name
    return OTHER_ENGINE


def model_of(raw) -> str:
    """记录里的模型 id 在战报上的名字：公开型号的写法（去掉日期尾巴），Claude 家的并成家名（``VERSIONED_ALIAS``），认不出的
    是 OTHER_MODEL。"""
    name = model_name(DATE_TAIL.sub("", str(raw or "").strip()))
    if not MODEL_NAMES.fullmatch(name):
        return OTHER_MODEL
    family = VERSIONED_ALIAS.fullmatch(name)
    return family[1] if family else name


def hashed(value) -> str:
    """话题 id 这类内部 id 的短哈希：只拿来数个数、对上号，推不回原值；空的是 ''。"""
    return hashlib.sha256(f"covey-usage-report|{value}".encode()).hexdigest()[:12] if value else ""


def said_of(record) -> str:
    """用户亲口说的话的去重键（``Run.said``）：轮次来源等级是用户本人的（core/turn_source.py ``level``：他自己发的消息、
    问题卡作答后接着跑的那轮、管家转交的原话、并进别轮的补充），按来源消息 id 或问题卡去重，没有来源的用这一轮的消息 id；
    重跑的那轮（``RETRIED``）不算。"""
    message = str(record.get("message_id") or "")
    if turn_source.level(record) != turn_source.LEVEL_OWNER or message.startswith(RETRIED):
        return ""
    origin = turn_source.origin(record)
    # 用户本人等级的来源指向他发的消息或他答的问题卡（ORIGIN_KEYS，按这个先后取）。
    return next((origin[key] for key in turn_source.ORIGIN_KEYS if key in origin), message)


def hands_of(record) -> tuple | None:
    """任务记录的 ``hands``（core/trace.py ``hands``）按 ``HANDS`` 排成一组数；没记、记坏了是 None。"""
    found = record.get("hands")
    if not isinstance(found, dict) or not all(type(found.get(key)) is int and found[key] >= 0 for key in HANDS):
        return None
    return tuple(found[key] for key in HANDS)


def run_of(record) -> Run:
    """把一条任务记录投影成 ``Run``：白名单之外的字段不往下传。"""
    timings = metrics.timings_of(record)
    start = metrics.run_start(timings)
    end = timings.get("execution_finished")
    end = float(end) if metrics.finite(end) else None
    if end is None and start is not None and record.get("status") not in NOT_ENDED:
        elapsed = record.get("elapsed_seconds")
        # 结束了却没记执行结束的老记录：有用时就按用时补上，没有就当没跑过（不进工时，也不当成还在跑）。
        end, start = (start + float(elapsed), start) if metrics.finite(elapsed) and elapsed >= 0 else (None, None)
    counts = job_tokens(record)
    measured, seconds = record.get("measured_output_tokens"), record.get("generation_seconds")
    steps = record.get("tool_step_count")
    source = turn_source.kind(record)
    effort = record.get("effort")
    return Run(created=created_at(record), start=start, end=end if start is not None else None,
               counted=counted(record, float("-inf"), float("inf")), ended=ended(record),
               number=job_archive.job_number(record),
               owner=turn_source.behavior(record).owner_words,
               steps=steps if type(steps) is int and steps >= 0 else 0,
               tokens=(counts["input_tokens"], counts["cache_read_tokens"], counts["output_tokens"]) if counts else None,
               rate=(float(measured), float(seconds)) if metrics.finite(measured) and metrics.finite(seconds)
               and measured >= 0 and seconds > 0 else None,
               engine=engine_of(harness_of(record)), model=model_of(record.get("model")),
               effort=effort.strip().lower() if isinstance(effort, str) else "",
               topic=hashed(record.get("topic_id")), source=source,
               lead=hashed(turn_source.origin(record).get("topic")) if source == turn_source.LEAD else "",
               said=hashed(said_of(record)), hands=hands_of(record))


def question_of(record) -> Question:
    """把一张问题卡（weekly_usage ``asked_records`` 读出来的）投影成 ``Question``。"""
    at = asked_at(record)
    by = record.get("answer_by") if isinstance(record.get("answer_by"), dict) else {}
    party = by.get("party") if record.get("status") == "answered" and by.get("party") in turn_source.PARTIES else ""
    answered = record.get("answered_at")
    reply = (float(answered) - at if party == turn_source.PARTY_OWNER and metrics.finite(answered) and answered >= at
             else None)
    picks = record.get("chose_recommended") if isinstance(record.get("chose_recommended"), dict) else {}
    picks = [value for value in picks.values() if isinstance(value, bool)]
    return Question(at=at, by=party, reply=reply, picked=sum(picks), counted=len(picks),
                    answered=record.get("status") == "answered")


# 话题的位置：(状态目录, 话题) -> (topic.json 的 (mtime_ns, size), 角色, 专项 id, 仓库短名)。文件没变就不再读：每 15 分钟
# 重算一次，跑过的话题有几千个。存专项 id 不存名字：改名只改专项记录（core/projects.py set_name），名字每次现取。
_places = {}
# 归档里的轮：(状态目录, 文件名) -> (月份, Run, 话题 id, 会话 id)，``archived_runs`` 读过一次就留着。
_archived = {}
_archived_lock = threading.Lock()  # 后台重算和 /report 可能同时扫：一个在删走了的，另一个不能正在数它。


def place_of(state_dir, topic_id, chat_id, recheck=True, names=None) -> Place:
    """话题 ``topic_id`` 的 ``Place``：角色和专项照 weekly_usage ``topic_row``（``topic_kind``），仓库是 topic.json 里它真
    用过的那些（core/topic_repos.py ``works_with``：点名用的或写过的，只读过的不算）的短名。topic.json 只读一次，角色、专项和
    仓库都从这一次读到的来（冷启动时跑过的话题有几千个，网络盘上每读一次几毫秒；再读一次失败会把它当成不在专项里）；
    专项名每次从专项记录现取（按文件指纹缓存，没改就不读），改了名下一次出的战报就是新名。topic.json 在、这次查属性却出错（网络盘
    一时出错）时沿用上次读成功的那份，不记新指纹，下次再查；没有上次的就照读一次，不进缓存。``recheck`` 是 False（很久没活的
    话题）时读过的直接沿用，不再查属性。``names``（专项 id -> 名字）是同一次扫里已经取过的专项名：几千个话题只落在几十个
    专项里，每个专项取一次，新取的也记进去。"""
    path = topics.topic_file(Path(state_dir), topic_id)
    key = (str(state_dir), topic_id)
    kept, stamp, failed = _places.get(key), None, False
    try:
        if kept is None or recheck:
            if state_router.is_routed(path):  # A topics row in DB mode: its content's stamp.
                stamp = file_cache.stamp(path)
                if stamp is None:
                    raise FileNotFoundError(str(path))
            else:
                stat = path.stat()
                stamp = (stat.st_mtime_ns, stat.st_size)
    except (FileNotFoundError, NotADirectoryError):
        pass  # No topic.json: a topic with nothing in it.
    except OSError:
        failed = True
    as_was = kept is not None and (not recheck or failed or kept[0] == stamp)
    data = {} if as_was or (stamp is None and not failed) else read_object(path)
    if as_was or (kept is not None and stamp is not None and not data):
        _, role, project_id, repos = kept  # Unchanged, not looked at now, or changed and its read failed: again next time.
    else:
        role, project_id = topic_kind(topic_id, chat_id, data)
        shorts = {repo.name.rsplit("/", 1)[-1] for repo in topic_repos.of_topic(data) if topic_repos.works_with(repo)}
        repos = tuple(sorted(short for short in shorts if short))
        if stamp is not None and data:  # {}: a read that failed (core/state.py read_object), read again next time.
            _places[key] = (stamp, role, project_id, repos)
    names = {} if names is None else names
    if project_id not in names:
        project = projects.read_record(Path(state_dir), project_id, readonly=True).get("name") if project_id else ""
        names[project_id] = project.strip() if isinstance(project, str) else ""
    return Place(role=role, project=names[project_id], repos=repos)


def local(at, day=0, hour=0, minute=0) -> float:
    """``at`` 那天本地 ``hour``:``minute`` 再加 ``day`` 天的时刻（mktime 自己处理月底和夏令时）。"""
    t = time.localtime(at)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday + day, hour, minute, 0, 0, 0, -1))


def bounds(period, now) -> tuple:
    """``period`` 的起止（epoch 秒，左闭右开）和它是不是截到现在（``partial``）。"""
    today = local(now)
    monday = local(now, -time.localtime(now).tm_wday)
    return {"today": (today, now, True), "yesterday": (local(now, -1), today, False),
            "week": (monday, now, True), "last_week": (local(monday, -7), monday, False),
            "7d": (local(now, -6), now, True), "30d": (local(now, -29), now, True)}[period]


def archived_runs(state, hot) -> tuple[list, bool]:
    """归档清单上、``hot``（jobs/ 里的文件名）里没有的每条记录：(Run, 话题 id, 会话 id)，和清单这次读全了没有
    （core/job_archive.py ``entries``）。归档的记录不再变（写它之前先挪回 jobs/），新进清单的读一次、投影好留在 ``_archived``
    里，以后每次重算不再读；读不出的这次不算，下次再读。读盘时不占着锁（冷启动头一次要读上万条，同时来的 /report 不用干等）：
    锁里只挑出缺的、合进读到的，两边同时读了同一条合进去的也是同一份。同一个文件名两边都有时（正挪着）按 jobs/ 里的算，
    同一轮不算两次。读到的顺手交给网页的用量（weekly_usage ``remember``），它就不用再读一遍。"""
    key = str(state)
    listed, whole = job_archive.entries(state)
    with _archived_lock:
        kept = {name: _archived.get((key, name)) for name in listed if name not in hot}
    read, uses = {}, {}
    for name, each in kept.items():
        if each is None or each[0] != listed[name]:
            record = job_archive.read_entry(state, name, listed[name])
            if record is not None:
                read[name] = (listed[name], run_of(record), str(record.get("topic_id") or ""),
                              str(record.get("chat_id") or ""))
                uses[name] = (listed[name], use_of(record))
    remember(state, uses, listed)
    with _archived_lock:
        _archived.update(((key, name), each) for name, each in read.items())
        for gone in [each for each in _archived if each[0] == key and each[1] not in listed]:
            del _archived[gone]
    latest = {name: read.get(name, each) for name, each in kept.items()}  # 没读出来的旧月份那份不算
    return [each[1:] for name, each in latest.items() if each is not None and each[0] == listed[name]], whole


def scan(state_dir, now, log=None) -> Scan:
    """读一遍全部历史：jobs/ 里的任务记录（Bridge 里已在内存）加归档里的（``archived_runs``：读过的不再读），同一任务键只算
    一次；全部问题卡；后端跑过的轮按建立日期的有活日期（连续天数用）和最早那天；跑过的话题的位置（``place_of``：近
    RECHECK_DAYS 天有活的每次看 topic.json 变没变，更早的读过一次就沿用）。"""
    state = Path(state_dir)
    near = local(now, -RECHECK_DAYS)
    hot = directory_store(jobs_dir(state)).query(log=log, readonly=True)
    taken = [(run_of(record), str(record.get("topic_id") or ""), str(record.get("chat_id") or ""))
             for _, record in hot]
    archived, whole = archived_runs(state, {path.name for path, _ in hot})
    taken += archived
    seen, recent = {}, set()
    for run, topic_id, chat_id in taken:
        if run.topic and run.start is not None:
            seen.setdefault(run.topic, (topic_id, chat_id))
            if run.end is None or run.end >= near:
                recent.add(run.topic)
    runs = tuple(run for run, _, _ in taken)
    days = {time.strftime("%Y-%m-%d", time.localtime(run.created)) for run in runs if run.counted and run.created}
    questions = tuple(question_of(record) for record in asked_records(state, float("-inf"), now))
    names = {}
    return Scan(runs=runs, asked=tuple(question.at for question in questions), days=frozenset(days),
                questions=questions, first=min(days, default=""), archive_whole=whole,
                places=tuple((key, place_of(state, topic_id, chat_id, key in recent, names))
                             for key, (topic_id, chat_id) in seen.items()))


def quarter_starts(start, end) -> list:
    """``start``（某天零点）到 ``end`` 之间每 15 分钟的起点，按本地时钟。"""
    found, day = [], 0
    while (midnight := local(start, day)) < end:
        found.extend(local(midnight, 0, q // 4, q % 4 * 15) for q in range(QUARTERS))
        day += 1
    return [at for at in found if at < end]


def sweep(spans, start, end, day_starts) -> dict:
    """扫描线：钟表时长、至少两轮同时在跑的时长、CROWD 轮以上同时在跑的时长、峰值和它第一次出现的时刻、每天的峰值。"""
    events = collections.Counter()
    for s, e in spans:
        events[s] += 1
        events[e] -= 1
    busy = parallel = crowd = 0.0
    peak, peak_at, now_running = 0, None, 0
    day_peaks = [0] * len(day_starts)
    times = sorted(events)
    for at, after in zip(times, times[1:] + [end]):
        now_running += events[at]
        if after <= at or now_running <= 0:
            continue
        busy += after - at
        parallel += after - at if now_running >= 2 else 0
        crowd += after - at if now_running >= CROWD else 0
        if now_running > peak:
            peak, peak_at = now_running, at
        first = max(0, bisect.bisect_right(day_starts, at) - 1)
        last = bisect.bisect_left(day_starts, after)
        for day in range(first, min(last, len(day_starts))):
            day_peaks[day] = max(day_peaks[day], now_running)
    return {"busy": busy, "parallel": parallel, "crowd": crowd, "peak": peak, "peak_at": peak_at, "day_peaks": day_peaks}


def shares(rows, floor=0.0, most=None, other="") -> list:
    """{名字: token} 排成 [{name, share}]，多的在前；占比不到 ``floor`` 的和排在 ``most`` 名以后的并进 ``other``。"""
    total = sum(rows.values())
    if not total:
        return []
    kept, rest = [], 0
    for name, tokens in sorted(rows.items(), key=lambda item: (-item[1], item[0])):
        if name == other or tokens / total < floor or (most is not None and len(kept) >= most):
            rest += tokens
        else:
            kept.append({"name": name, "share": round(tokens / total, 4)})
    return kept + ([{"name": other, "share": round(rest / total, 4)}] if rest else [])


def streak(days, last, now) -> tuple:
    """到 ``last``（本地日期）为止往前连续有任务记录的天数和第一天；``last`` 是今天而今天还没有，从昨天数起。"""
    at = time.mktime(time.strptime(last, "%Y-%m-%d")) + 43200
    if last == time.strftime("%Y-%m-%d", time.localtime(now)) and last not in days:
        at -= 86400
    count, first = 0, None
    while (day := time.strftime("%Y-%m-%d", time.localtime(at))) in days:
        count, first, at = count + 1, day, at - 86400
    return count, first


def snapshot(period, now, found) -> dict:
    """一期的脱敏快照（数据约定见 docs/web.md 的 ``usage_report``）：``found`` 是 ``scan`` 读出来的。"""
    start, end, partial = bounds(period, now)
    quarters = quarter_starts(start, end)
    day_starts = quarters[::QUARTERS]
    dates = [time.strftime("%Y-%m-%d", time.localtime(at)) for at in day_starts]
    buckets = [0.0] * len(quarters)
    spans = []
    for run in found.runs:
        if run.start is None:
            continue
        s, e = max(run.start, start), min(run.end if run.end is not None else now, end)
        if e <= s:
            continue
        spans.append((s, e))
        q = max(0, bisect.bisect_right(quarters, s) - 1)
        while q < len(quarters) and quarters[q] < e:
            top = quarters[q + 1] if q + 1 < len(quarters) else end
            buckets[q] += (min(e, top) - max(s, quarters[q])) / 3600
            q += 1
    lines = sweep(spans, start, end, day_starts)
    tasks = [run for run in found.runs if run.counted and run.created is not None and start <= run.created < end]
    outcome = collections.Counter(run.ended for run in tasks)
    created_by_day = collections.Counter(bisect.bisect_right(day_starts, run.created) - 1 for run in tasks)
    done_by_day = collections.Counter(bisect.bisect_right(day_starts, run.created) - 1 for run in tasks if run.ended == "done")
    days = []
    for n, date in enumerate(dates):
        mine = buckets[n * QUARTERS:(n + 1) * QUARTERS]
        days.append({"date": date, "hours": round(sum(mine), 3), "tasks": created_by_day[n], "done": done_by_day[n],
                     "peak": lines["day_peaks"][n], "night": round(sum(mine[:NIGHT_END * 4]), 3),
                     "weekend": time.localtime(day_starts[n] + 43200).tm_wday >= 5})
    quarter = [round(sum(buckets[q::QUARTERS]), 3) for q in range(QUARTERS)]
    hourly = [round(sum(quarter[h * 4:h * 4 + 4]), 3) for h in range(24)]
    hours = sum(buckets)
    night_owner = sum(1 for run in found.runs if run.owner and run.created is not None and start <= run.created < end
                      and time.localtime(run.created).tm_hour < NIGHT_END)
    tracked = [run.tokens for run in tasks if run.tokens is not None]
    inputs, cache, output = (sum(part) for part in zip(*tracked)) if tracked else (0, 0, 0)
    rated = [run.rate for run in tasks if run.rate is not None]
    engines, models = collections.Counter(), collections.Counter()
    for run in tasks:
        if run.tokens is not None:
            amount = total_tokens({"input_tokens": run.tokens[0], "output_tokens": run.tokens[2]})
            engines[run.engine] += amount
            models[run.model] += amount
    asked = sum(1 for at in found.asked if start <= at < end)
    settled = outcome["done"] + outcome["stopped"]
    run_days, first = streak(found.days, dates[-1], now)
    peak_at = lines["peak_at"]
    snap = {
        "v": 1, "period": period, "since": dates[0], "until": dates[-1], "partial": partial,
        "cutoff": time.strftime("%H:%M", time.localtime(end)) if partial else "24:00",
        "generated_at": round(now), "tz": "UTC" + time.strftime("%z", time.localtime(now))[:3].replace("+0", "+").replace("-0", "-"),
        "days": days, "hourly": hourly, "quarter": quarter,
        "hours": round(hours, 3), "busy_hours": round(lines["busy"] / 3600, 3), "parallel_hours": round(lines["parallel"] / 3600, 3),
        "peak": lines["peak"],
        "peak_at": None if peak_at is None else time.strftime("%H:%M" if len(days) == 1 else "%m-%d %H:%M", time.localtime(peak_at)),
        "night_hours": round(sum(quarter[:NIGHT_END * 4]), 3), "night_days": sum(1 for day in days if day["night"] > 0),
        "night_owner_turns": night_owner,
        "tasks": {"created": len(tasks), "done": outcome["done"], "stopped": outcome["stopped"],
                  "cancelled": outcome["cancelled"], "open": len(tasks) - settled - outcome["cancelled"],
                  "settled": settled, "success": round(outcome["done"] / settled, 4) if settled else None},
        "tool_steps": sum(run.steps for run in tasks),
        "questions": asked, "autonomy": round(len(tasks) / asked, 2) if asked else None,
        "tokens": {"total": inputs + output, "input": inputs, "cache": cache, "output": output,
                   "cache_ratio": round(cache / inputs, 4) if inputs else None,
                   "speed": round(sum(r[0] for r in rated) / sum(r[1] for r in rated), 1) if rated else None,
                   "untracked": len(tasks) - len(tracked)},
        "engines": shares(engines, other=OTHER_ENGINE),
        "models": shares(models, MODEL_FLOOR, MODELS_MOST, OTHER_MODEL),
        "active_days": sum(1 for day in days if day["hours"] > 0), "active_hours": sum(1 for h in hourly if h > 0),
        "streak": run_days, "streak_from": first,
    }
    snap["facts"], snap["words"] = report_style.facts_words(snap)
    return snap


# v2：日报、近 7 天、近 30 天、近 90 天和全部 ----------------------------------------------------------------------------

V2_PERIODS = ("daily", "weekly_7d", "rolling_30d", "rolling_90d", "all")  # 网页、/report 和管家工具都是这五期。
# 滚动几天：到今天为止的近 N 天，刚用不满 N 天的从第一天有记录的那天起；全部是 None，从第一天起。
SPANS = {"weekly_7d": 7, "rolling_30d": 30, "rolling_90d": 90, "all": None}
MATRIX_DAYS = 31  # 逐日逐时的工时只给到 30 天这一档：90 天和全部画逐日、逐周，几千格的小时数不往网页推。
MIN_DAY_HOURS = 1.0  # 日报：一天至少这么多工时才算能看的一期；今天实时不到这个数先看最近一天的收版。
LOOKBACK_DAYS = 7  # 找最近一天收版最多往回看几天。
# 极端值降级：凌晨不到 2 小时不提夜班，峰值不到 2 不提并行，连跑不到 2 天不提连跑。
NIGHT_FLOOR, PEAK_FLOOR, STREAK_FLOOR = 2.0, 2, 2
# v2.2 扫描线三项的退路：钟表上有活不到 6 小时不说“24 小时里有几小时在转”，不到 1 小时不算平均同时在跑，CROWD 轮以上
# 同时跑累计不到半小时不提。
BUSY_FLOOR, PARALLEL_BUSY_FLOOR, CROWD_FLOOR = 6.0, 1.0, 0.5
WEEKDAYS = "一二三四五六日"


def clipped(run, start, end, now) -> tuple | None:
    """一轮在 [start, end) 里跑的那一段；没跑过或不在这段里是 None。"""
    if run.start is None:
        return None
    s, e = max(run.start, start), min(run.end if run.end is not None else now, end)
    return (s, e) if e > s else None


def hours_in(found, start, end, now) -> float:
    return sum(e - s for s, e in filter(None, (clipped(run, start, end, now) for run in found.runs))) / 3600


def report_day(now, found, live) -> tuple:
    """日报看哪一天：(那天零点, 是不是今天实时, 退回的说明)。``live`` 看今天，今天不到 MIN_DAY_HOURS 就退回收版并说明；
    收版是往回 LOOKBACK_DAYS 天里最近一个工时够数的完整天（周一早上看到的是上周五，不是没活的周日），都不够就是昨天。"""
    today = local(now)
    if live and hours_in(found, today, now, now) >= MIN_DAY_HOURS:
        return today, True, ""
    day = local(now, -1)
    for back in range(1, LOOKBACK_DAYS + 1):
        if hours_in(found, local(now, -back), local(now, 1 - back), now) >= MIN_DAY_HOURS:
            day = local(now, -back)
            break
    return day, False, ("今天还不到 1 小时，先看最近一天的收版" if live else "")


def figures(period, now, found, day=None) -> dict:
    """v2 一期的数（数据约定见 assets/usage_report/v2/README.md 和 docs/web.md 的 ``usage_report``）。``period`` 是 daily
    时 ``day`` 是那天零点（``report_day``）；别的是到现在为止的近 N 天（``SPANS``），刚用不满 N 天的从第一天有记录的那天起，
    少几天就是几天，全部从第一天起。``span_days`` 是这一期名义上的天数（全部是 None），``metrics.days`` 是实际算了几天。

    ``metrics`` 只有大白话的数：累计干活小时和折合工作日（8 小时一天）、峰值同时开动数和时刻、0–7 点的工时、完成轮次和
    一次跑通率（做完 ÷（做完 + 停住了），主动停的不算）、每 N 轮问 1 次、主力工具占比（按工时）、连跑天数、最猛的一天；
    v2.2 加了钟表上至少一轮在跑的小时（``busy_hours``）、平均同时在跑几个（``parallel_avg``）和 10 个以上同时跑的小时
    （``over10_hours``），别的新看点在 app/panels/report_points.py。``hidden`` 是降级藏起来不提的几项，``series`` 是画图用的
    24 小时、逐日和逐日逐时的工时（逐日逐时只给到 30 天：``MATRIX_DAYS``）。峰值时刻日报写 ``14:32``，近 7 天写
    ``周三 14:32``，更长的写 ``12-11 14:32``（几个周三分不清）。"""
    if period == "daily":
        start, end = day, min(local(day, 1), now)
    else:
        span = SPANS[period]
        start, end = local(now) if span is None else local(now, -(span - 1)), now
        if found.first:
            first = local(time.mktime(time.strptime(found.first, "%Y-%m-%d")) + 43200)
            start = min(first if span is None else max(start, first), local(now))
    midnights = [start]
    while (midnight := local(start, len(midnights))) < end:
        midnights.append(midnight)
    starts = [local(midnight, 0, hour) for midnight in midnights for hour in range(24)]
    buckets = [0.0] * len(starts)
    spans, tools = [], collections.Counter()
    for run in found.runs:
        span = clipped(run, start, end, now)
        if span is None:
            continue
        spans.append(span)
        s, e = span
        tools[run.engine] += (e - s) / 3600
        q = max(0, bisect.bisect_right(starts, s) - 1)
        while q < len(starts) and starts[q] < e:
            top = starts[q + 1] if q + 1 < len(starts) else local(midnights[-1], 1)
            buckets[q] += max(0.0, min(e, top) - max(s, starts[q])) / 3600
            q += 1
    lines = sweep(spans, start, end, midnights)
    tasks = [run for run in found.runs if run.counted and run.created is not None and start <= run.created < end]
    outcome = collections.Counter(run.ended for run in tasks)
    done_by_day = collections.Counter(bisect.bisect_right(midnights, run.created) - 1 for run in tasks if run.ended == "done")
    created_by_day = collections.Counter(bisect.bisect_right(midnights, run.created) - 1 for run in tasks)
    matrix = [[round(h, 3) for h in buckets[n * 24:(n + 1) * 24]] for n in range(len(midnights))]
    days = []
    for n, midnight in enumerate(midnights):
        noon = time.localtime(midnight + 43200)
        days.append({"date": time.strftime("%Y-%m-%d", noon), "weekday": "周" + WEEKDAYS[noon.tm_wday],
                     "hours": round(sum(matrix[n]), 3), "done": done_by_day[n], "created": created_by_day[n],
                     "night": round(sum(matrix[n][:NIGHT_END]), 3), "peak": lines["day_peaks"][n],
                     "weekend": noon.tm_wday >= 5})
    hourly = [round(sum(row[hour] for row in matrix), 3) for hour in range(24)]
    hours, night = sum(buckets), sum(sum(row[:NIGHT_END]) for row in matrix)
    busy = lines["busy"] / 3600
    questions = sum(1 for at in found.asked if start <= at < end)
    settled = outcome["done"] + outcome["stopped"]
    run_days, _ = streak(found.days, days[-1]["date"], now)
    best = max(days, key=lambda each: each["hours"])
    used = shares(tools)  # 按工时大小排，“其他引擎”不压到最后：它最多时主力工具就不提，不把小份额的写成主力。
    peak_at = lines["peak_at"]
    metrics = {
        "hours": round(hours, 1), "workdays": round(hours / 8, 1),
        "peak": lines["peak"],
        "peak_at": None if peak_at is None else
        time.strftime("%H:%M", time.localtime(peak_at)) if period == "daily" else
        days[max(0, bisect.bisect_right(midnights, peak_at) - 1)]["weekday"] + time.strftime(" %H:%M", time.localtime(peak_at))
        if period == "weekly_7d" else time.strftime("%m-%d %H:%M", time.localtime(peak_at)),
        "night_hours": round(night, 1), "night_days": sum(1 for each in days if each["night"] > 0),
        "weekend_hours": round(sum(each["hours"] for each in days if each["weekend"]), 1),
        "created": len(tasks), "done": outcome["done"], "stopped": outcome["stopped"], "settled": settled,
        "pass_rate": round(outcome["done"] / settled, 4) if settled else None,
        "questions": questions, "ask_every": round(len(tasks) / questions, 1) if questions else None,
        "tools": used, "top_tool": used[0] if used and used[0]["name"] != OTHER_ENGINE else None,
        "streak": run_days, "days": len(days), "active_days": sum(1 for each in days if each["hours"] > 0),
        "best_day": {"date": best["date"], "weekday": best["weekday"], "hours": round(best["hours"], 1)},
        "hot_hour": max(range(24), key=lambda hour: hourly[hour]) if hours else None,
        "busy_hours": round(busy, 1),
        "parallel_avg": round(hours / busy, 1) if busy >= PARALLEL_BUSY_FLOOR else None,
        "over10_hours": round(lines["crowd"] / 3600, 1),
    }
    hidden = [key for key, off in (("night_hours", night < NIGHT_FLOOR), ("peak", lines["peak"] < PEAK_FLOOR),
                                   ("ask_every", not questions), ("pass_rate", not settled),
                                   ("streak", run_days < STREAK_FLOOR), ("top_tool", metrics["top_tool"] is None),
                                   # 按印出来的一位小数比：0.47 印成 0.5，就和门槛 0.5 一样算够。
                                   ("busy_hours", metrics["busy_hours"] < BUSY_FLOOR),
                                   ("parallel_avg", metrics["parallel_avg"] is None),
                                   ("over10_hours", metrics["over10_hours"] < CROWD_FLOOR)) if off]
    partial = end >= now
    return {"since": days[0]["date"], "until": days[-1]["date"], "partial": partial,
            "cutoff": time.strftime("%H:%M", time.localtime(end)) if partial else "24:00",
            "span_days": 1 if period == "daily" else SPANS[period], "first_date": found.first or None,
            "metrics": metrics, "hidden": hidden, "no_interrupt": not questions and bool(tasks),
            "series": {"hourly": hourly, "days": days, "matrix": matrix if len(days) <= MATRIX_DAYS else []}}
