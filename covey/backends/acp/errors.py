"""What an ACP agent's failure means in Covey's failure codes (core/result.py): its error answer's code and words, then the
last words it wrote on stderr, by the agent's own ``error_map`` first and the words most agents use after
(core/failure_rules.py AGENT_WORDS).

ACP has no error codes of its own beyond JSON-RPC's (-32000 ``auth_required`` is the one ACP names), so a rate limit or an
expired login is told by what the agent says. A word list is a guess: a failure it cannot place is ``root_failed``, which is
never retried (docs/harnesses.md ACP).
"""
from __future__ import annotations

from covey.core.failure_rules import AGENT_WORDS, Rules
from covey.core.result import ERROR_CODES

AUTH_REQUIRED = -32000  # ACP's ``auth_required``.


def classify(agent, message, code=None, stderr="") -> str:
    """The failure code of an error of ``agent``: ``message`` is the error's words, ``code`` its JSON-RPC code."""
    if code == AUTH_REQUIRED:
        return "authentication_error"
    return (Rules.mapped(agent.error_map, ERROR_CODES) + AGENT_WORDS).first_of((message, stderr)) or "root_failed"
