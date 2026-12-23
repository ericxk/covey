#!/usr/bin/env python3
"""网页接口约定对照台：同一批样本喂给两台服务，逐个接口比回答（用法和规矩见 docs/testing.md「网页接口约定对照台」）。

    scripts/web_contract.py list [--batch 1]             43 个接口、各自的用例，直连服务接上了哪些
    scripts/web_contract.py check --target old           现用服务端和标准答案对不对得上（先构建：web 下 npm run build:selfhost:server）
    scripts/web_contract.py check --target hub --batch 1 直连服务到第 1 批为止该答对的，差在哪
    scripts/web_contract.py record                       从现用服务端重录标准答案（改了样本或旧接口之后）
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]

from support.web_contract import registry, runner, servers  # noqa: E402 - 要先把 tests 加进搜索路径


def _listing(cases: list[registry.Case]) -> str:
    lines = []
    for endpoint in registry.ENDPOINTS:
        mine = [case for case in cases if case.endpoint == endpoint.id]
        if mine:
            lines.append(f"{endpoint.id}  {endpoint.what}")
            lines += [f"    批 {case.batch}  {case.id}{'  直连服务已接上' if case.id in registry.HUB_SERVES else ''}" for case in mine]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("list", "check", "record"))
    parser.add_argument("--target", choices=("old", "hub"), default="old", help="check 时问哪台服务")
    parser.add_argument("--batch", type=int, choices=sorted(registry.BATCHES), help="只看到这一批为止的用例")
    parser.add_argument("--case", action="append", default=[], choices=sorted(registry.by_id()), metavar="用例", help="只看这个用例，可以给几次")
    args = parser.parse_args()
    if args.action == "record" and (args.batch or args.case):
        parser.error("record 总是全部重录：分开录的答案出自不同的先后，对不上")
    cases = registry.up_to(args.batch) if args.batch else list(registry.CASES)
    if args.case:
        cases = [case for case in cases if case.id in args.case]
    if args.action == "list":
        print(_listing(cases))
        return 0
    asked = {case.id for case in cases}
    with servers.OldServer() if args.target == "old" else servers.HubServer() as server:
        answers = runner.run(server, runner.with_needed(cases))
    if args.action == "record":
        runner.record(answers)
        print(f"录了 {len(answers)} 个用例，在 {runner.ANSWERS.relative_to(REPO)}")
        return 0
    found = runner.differences({name: answer for name, answer in answers.items() if name in asked})
    print(runner.report(found) or f"{len(asked)} 个用例都和标准答案一致")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
