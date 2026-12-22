"""``lark-cli`` as a scripted program: ``scripted_lark_cli.py <world> <lark-cli's own arguments>``. It never reaches Feishu.
tests/support/real_bridge.py puts a wrapper of it on PATH as ``lark-cli``.

Each call is one line of ``<world>/lark.jsonl``: its arguments and what it answered. A call whose arguments hold every word
of a rule's ``match`` in ``<world>/lark-rules.json`` is refused with the rule's ``error`` the first ``times`` times.
"""
import fcntl
import json
import os
import sys
import time

WORLD, ARGS = sys.argv[1], sys.argv[2:]
OWNER, BOT, APP = "ou_owner", "ou_bot", "cli_test"  # As tests/support/real_bridge.py has them.


def refused():
    try:
        with open(os.path.join(WORLD, "lark-rules.json"), encoding="utf-8") as handle:
            rules = json.load(handle)
    except FileNotFoundError:
        return None
    line = " ".join(ARGS)
    for rule in rules:
        if all(word in line for word in rule["match"]):
            for turn in range(rule["times"]):
                try:  # One file a refusal: calls of several processes at once are counted right.
                    os.close(os.open(os.path.join(WORLD, f"refused-{rule['id']}-{turn}"), os.O_CREAT | os.O_EXCL))
                    return rule["error"]
                except FileExistsError:
                    pass
    return None


def has(*words):
    return all(any(word in arg for arg in ARGS) for word in words)


def answer():
    new = f"{time.time_ns():x}{os.getpid():x}"
    if ARGS[:2] == ["auth", "status"] or has("auth", "status"):
        return {"appId": APP, "verified": True, "identities": {"user": {"openId": OWNER, "status": "ready", "userName": "Owner"}}}
    if has("/bot/v3/info"):
        return {"code": 0, "bot": {"open_id": BOT}}
    if has("/members"):
        return {"code": 0, "data": {"items": [{"member_id": OWNER, "name": "Owner"}, {"member_id": BOT, "name": "Bot"}]}}
    if has("GET", "/im/v1/chats/"):
        return {"code": 0, "data": {"name": "Team", "owner_id": OWNER, "external": False}}
    if has("GET"):
        return {"code": 0, "data": {"items": []}}
    return {"ok": True, "code": 0, "data": {"message_id": "om_" + new, "card_id": "card_" + new, "reaction_id": "r_" + new}}


error = refused()
said = {"ok": False, "error": error} if error else answer()
with open(os.path.join(WORLD, "lark.jsonl"), "a", encoding="utf-8") as handle:
    fcntl.flock(handle, fcntl.LOCK_EX)  # Whole lines, whoever else writes one now.
    handle.write(json.dumps({"args": ARGS, "answer": said, "at": time.time()}, ensure_ascii=False) + "\n")
print(json.dumps(said, ensure_ascii=False))
sys.exit(1 if error else 0)
