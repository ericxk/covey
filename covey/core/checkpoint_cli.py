"""``covey checkpoint``: a topic's turn writes its checkpoint with this command instead of by hand.

Run as ``bin/covey_checkpoint.py`` through ``<数据根>/bin/covey`` (core/home.py SHIM_TEXT). The turn is the one the command
runs in (core/turn_cli.py resolve_turn): its checkpoint is ``<state>/checkpoints/<job key>.json``, the file the task runner
seeded and the Bridge reads, never a path given on the command line. ``set``, ``add``, ``step`` and ``ask`` change it
through core/checkpoint_write.py: a slip the Bridge would read other than meant exits 2 with every reason at once and leaves
the file as it was; ``show`` prints it and ``help`` how each field is written (the formats the rules no longer spell
out, core/checkpoint.py CHECKPOINT_RULES). JSON comes as one argument or on standard input (``<<'EOF'``), so a turn whose
words hold a quote need not escape it. No options, no environment variable of its own: the model is its only user.
Standard library and core only.
"""
from __future__ import annotations

import json
import sys

from covey.core import ask_kinds, checkpoint_write, handoff_gate, revisit_checks, revisits, shown_images, topic_wake
from covey.core.checkpoint import KIND_RULE, MAX_STEPS, STEP_TITLE_CHARS
from covey.core.jobs import checkpoint_file
from covey.core.locks import resource_lock
from covey.core.state import utc_now_iso
from covey.core.turn_cli import resolve_turn

COMMAND = "covey checkpoint"
BAD = 2  # Wrong input: nothing written.
REFUSED = 3  # Not a turn that keeps a checkpoint (as core/bg_cli.py REFUSED).
OPS = ("set", "add", "step", "ask", "show", "help")
STDIN_HINT = "JSON 里有单引号时改从标准输入给：covey checkpoint set <<'EOF' … EOF"

BASICS = ("phase：用户语言的短语，不写英文状态码。next_step：下一步做什么。\n"
          "completed：已完成项，子 Agent 交回后记一句它的结论，长报告登记进 artifacts。\n"
          "artifacts：交付文件的绝对路径（还不存在的会提示）。external_tasks：提交出去的外部任务和查询方式，恢复时先查状态，不重复提交。\n"
          "列表字段可以整份用 set 写，也可以用 covey checkpoint add <字段> <一条> 一条条加。")
HELP = {
    "": "\n".join((
        "covey checkpoint set '<JSON 对象>'   改给出的字段，其余不动；也可从标准输入读（<<'EOF'）。值写 null 删掉该字段。",
        f"covey checkpoint add {'|'.join(checkpoint_write.LISTS)} <一条>   往列表末尾加一条（已有的不再加）。",
        "covey checkpoint ask '<JSON>'        出问题卡：写 questions，自动设 requires_user 和摘要 question。",
        "covey checkpoint step <序号|标题> doing|done|todo   改一步的状态；设 doing 时别的 doing 自动回 todo。",
        "covey checkpoint show                打印本轮检查点。",
        "covey checkpoint help <字段>          看某个字段的写法：phase completed artifacts external_tasks next_step steps ask "
        "delivery acceptance show_images revisit topic_gist，其余字段照本轮规则里讲它的那段写。",
        "updated_at 自动补，不用写。写错时退出码 2，逐条列出哪个字段错在哪，原文件不动；只有提示（如步骤标题过长会被截短）时照常写入，"
        "退出码 0。")),
    "phase": BASICS,
    "steps": (f'steps：[{{"title":"短语，{STEP_TITLE_CHARS} 字内","state":"done|doing|todo"}}]，最多 {MAX_STEPS} 步，'
              "同时只有一个 doing（多了直接报错）。改一步用 covey checkpoint step <序号|标题> <状态>。"),
    "ask": "\n".join((
        'covey checkpoint ask \'{"questions":[{"id":"唯一标识","header":"短标题","question":"完整问题",'
        '"options":[{"label":"选项（推荐）","description":"不选它的代价"}]}],"question":"可省，摘要"}\'',
        '多选加 "multiple":true；自由回答省 options；缺背景加 "context"；' + KIND_RULE,
        f"最多 {checkpoint_write.ASK_MAX} 题。单选题推荐项排第一、label 末加“（推荐）”且一题只标一个；"
        "低风险单选题要写不选推荐项的代价：写在推荐项的 description，或写在这题的 cost，两处都没有会报错。",
        '决策类题（kind 为 decision 或 owner_asked）可附加紧凑决策包字段：evidence（实测依据）、cost（不选推荐代价）、'
        'plan_url（合规 https:// 方案链接）、plan_title（链接标题）；单选题选项可带 sample（图片绝对路径或卡片 JSON 路径，支持 {"path","caption"}）。',
        f'自动推进：允许的题加 "night_auto":true 并写 "kind":"{ask_kinds.OTHER}"（卡住才问的写 "{ask_kinds.BLOCKED}"，'
        "只能单独一张卡），且有唯一推荐；几道题的卡每道都要标；不合规会报错。")),
    "delivery": ('delivery：{"commit":"完整提交号","deployed":"生效环境/第几代","verified":"实测检查与结果"}；没做的留空。\n'
                 'acceptance：{"what":"30 字内可见变化","where":"回复里给过的链接","how":"怎么验"}；'
                 '独立验收话题另写 "passed":true/false。'),
    "show_images": ('show_images：[{"path":"绝对路径","note":"说明","urgent":false}]；路径要存在、是图片、'
                    f"不超过 {shown_images.MAX_BYTES // (1024 * 1024)} MB，一次最多 {shown_images.MOST} 张。"
                    "urgent 只给登录二维码这类当下要处理的图。"),
    "revisit": "\n".join((
        f'revisit：{{"minutes":30,"look":"回来看什么"}}，minutes {revisits.MIN_MINUTES} 到 {revisits.MAX_MINUTES}。'
        '条件回看加 "check":{"run":["test","-e","/abs/path"],"every":10,"when":"ok","cwd":"/abs"}：',
        f"run 是参数列表、不经 shell（不写 bash -c、管道、分号、重定向；文件用 test -e，网页用 curl -fsS），"
        f"every {revisit_checks.EVERY_MIN} 到 {revisit_checks.EVERY_MAX} 分钟，默认 {revisit_checks.EVERY_DEFAULT}；"
        f'when 默认 "ok"（退出码 0 提前叫醒，1 是还没有），"changed" 是结果变了就叫醒（约下时的结果算看过）；cwd 默认主目录。',
        f"别的退出码或 {revisit_checks.TIMEOUT} 秒没跑完算出错，连着 {revisit_checks.ERRORS_MAX} 次也叫醒；"
        "到 minutes 还没满足也会回来看一次。被叫醒那一轮没变化写 {\"unchanged\":true}。")),
    "topic_gist": ('topic_gist：{"essence":"本质，对象 + 要达成的事，一句话","goal":"现在的目标：要做成什么，不写进度和状态；'
                   '做完了照抄原来的目标","involves":"涉及的仓库、系统、环节","related":["相关话题的 T 号"],'
                   '"changed":"和上次比变了什么，第一次写就写“第一次”"}'),
}
ALIASES = {"completed": "phase", "artifacts": "phase", "external_tasks": "phase", "next_step": "phase",
           "questions": "ask", "question": "ask", "requires_user": "ask", "acceptance": "delivery", "unchanged": "revisit"}


def help_text(field) -> str:
    """What ``covey checkpoint help [field]`` prints; None for a field it has no words of."""
    name = ALIASES.get(field, field)
    if name in HELP:
        return HELP[name]
    if field in checkpoint_write.TYPES:
        return f"{field}：照本轮规则里讲它的那段写；这里只核对它是{checkpoint_write.type_words(field)}。"
    return None


def _payload(args):
    """The JSON a call gives: its words joined, else standard input; ValueError saying where it does not parse."""
    text = " ".join(args) if args else ("" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.read())
    if not text.strip():
        raise ValueError("没给 JSON：写在命令后面（单引号包起来），或从标准输入给。" + STDIN_HINT)
    try:
        return json.loads(text)
    except ValueError as exc:
        where = f"第 {exc.lineno} 行第 {exc.colno} 列" if isinstance(exc, json.JSONDecodeError) else ""
        raise ValueError(f"JSON 解析不了（{where}：{getattr(exc, 'msg', exc)}）。{STDIN_HINT}") from exc


def _fail(lines) -> int:
    print("检查点没有写入，原文件没动：", file=sys.stderr)
    for line in lines:
        print("- " + line, file=sys.stderr)
    return BAD


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    op = args[0] if args else ""
    if op in ("-h", "--help"):  # What every entry of bin/ answers (tests/test_structure.py EntrypointTests).
        print(f"usage: covey_checkpoint.py {'|'.join(OPS)} …\n" + HELP[""])
        return 0
    if op == "help" or not args:
        words = help_text(args[1] if len(args) > 1 else "")
        if words is None:
            print(f"没有“{args[1]}”这个字段的说明。\n" + HELP[""], file=sys.stderr)
            return BAD
        print(words)
        return 0 if args else BAD
    if op not in OPS:
        print(f"不认识“{op}”。\n" + HELP[""], file=sys.stderr)
        return BAD
    turn, refusal = resolve_turn(COMMAND, topic_wake.checkpoint_refusal)
    if turn is not None and not turn.job_key:
        turn, refusal = None, "本轮任务记录里没有任务键，找不到本轮检查点。"
    if turn is None:
        print(f"[{COMMAND}] {refusal}", file=sys.stderr)
        return REFUSED
    path = checkpoint_file(turn.state_dir, turn.job_key)
    # The Bridge and the task runner change this file too (core/locks.py "checkpoint"): what this command read is
    # what it writes over.
    with resource_lock("checkpoint", path):
        try:
            current, note = checkpoint_write.read(path)
        except ValueError as exc:
            return _fail([str(exc)])
        if op == "show":
            print(json.dumps(current, ensure_ascii=False, indent=2))
            print(f"（{path}；{note or checkpoint_write.summary(current).removeprefix('已写入：')}）")
            return 0
        now = utc_now_iso()
        try:
            if op == "set":
                patch = _payload(args[1:])
                result = checkpoint_write.merged(current, patch, now)
                if isinstance(patch, dict):
                    touched = [
                        name for name in handoff_gate.FIELDS
                        if name in patch and handoff_gate.has_field_value(patch, name)
                    ]
                    if touched:
                        base_ok = handoff_gate.topic_allowed_core(
                            turn.state_dir, turn.topic_id, turn.chat_id,
                            harness_config=turn.harness_config, owner_id=turn.owner_id,
                        )
                        priv_ok = handoff_gate.core_agent_chat(
                            turn.state_dir, turn.chat_id, group=False,
                            harness_config=turn.harness_config, owner_id=turn.owner_id,
                        )
                        refusals = handoff_gate.check_checkpoint_fields(
                            touched,
                            state_dir=turn.state_dir,
                            topic_id=turn.topic_id,
                            chat_id=turn.chat_id,
                            job_record=turn.job_record,
                            topic_allowed=base_ok,
                            agent_chat_private=priv_ok,
                        )
                        if refusals:
                            extra_errors = tuple(item.line() for item in refusals)
                            result = checkpoint_write.Result(
                                result.data,
                                tuple(dict.fromkeys((*extra_errors, *result.errors))),
                                result.notes,
                            )
            elif op == "ask":
                result = checkpoint_write.asked(current, _payload(args[1:]), now)
            elif op == "add":
                if len(args) < 3:
                    raise ValueError(f"用法：covey checkpoint add {'|'.join(checkpoint_write.LISTS)} <一条>")
                result = checkpoint_write.added(current, args[1], " ".join(args[2:]), now)
            else:
                if len(args) != 3:
                    raise ValueError("用法：covey checkpoint step <序号|标题> doing|done|todo（标题有空格时用引号包起来）")
                result = checkpoint_write.stepped(current, args[1], args[2], now)
        except ValueError as exc:
            return _fail([str(exc)])
        if result.errors:
            for line in result.notes:
                print("提示：" + line, file=sys.stderr)
            return _fail(result.errors)
        try:
            checkpoint_write.write(path, result.data)
        except OSError as exc:
            return _fail([f"写不进去：{type(exc).__name__}：{exc}"])
        print(checkpoint_write.summary(result.data))
        for line in ((note,) if note else ()) + result.notes:
            print("提示：" + line)
        return 0


if __name__ == "__main__":
    sys.exit(main())
