"""ACP agents of harnesses.json (``acp_agents``): the programs the ACP Harness drives, each a provider of it.

ACP (Agent Client Protocol) is the JSON-RPC over stdio that Cursor CLI, Gemini CLI, Qwen Code and others speak. One ACP
agent is one provider of the Harness ``acp`` (core/providers.py): its models carry its name as a prefix
(``cursor/composer-2.5``), the way a model gateway's do. Nothing is configured by default: with no ``acp_agents`` the
Harness is not started, offers no model and runs no process (app/harnesses.py ``enabled_names``).

An entry (name: lower-case letters, digits and hyphens) has these fields, all but ``command`` optional:

- ``command``: the program and its arguments, a list of strings (``["/absolute/bin/cursor-agent", "acp"]``).
  ``"{approve_args}"`` and ``"{model_args}"`` may stand in it as items of their own: where the arguments of the two fields
  below go (a program that wants them before its ``acp``); without them, they go on the end.
- ``display``: its name on the cards (default: the name).
- ``env``: environment variables for its process, name to text (no credential: those stay in the service's own
  environment, which the process inherits).
- ``approve_args``: arguments added when the turn runs fully automatic (a program that has a flag to skip its own
  confirmations); ``model_args``: arguments that choose the model, ``{model}`` the model's id in them.
- ``models``: the models, a list of ids or an id-to-name object, when the agent does not say them in ``session/new``;
  ``models_command``: a program that prints them (one id a line, or a JSON list/object) as the other way.
- ``auth_method``: the ``authenticate`` method to use when the agent asks for authentication (default: its first).
- ``error_map``: regular expression of an error's message to one of core/result.py's failure codes, tried before the
  built-in words (``AGENT_WORDS`` in core/failure_rules.py, backends/acp/errors.py); ``stderr_ignore``: regular
  expressions of stderr lines that are noise and never show as the agent's words.
- ``permission``: ``"auto"`` or ``"safe"``, overriding the Harness's own setting for this agent (default: follow it).

Only the standard library: the deploy checks and the task runner import this.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")
FIELDS = {"command", "display", "env", "approve_args", "model_args", "models", "models_command", "auth_method", "error_map",
          "stderr_ignore", "permission"}
APPROVE, MODEL = "{approve_args}", "{model_args}"
PERMISSIONS = ("auto", "safe")


@dataclass(frozen=True)
class Agent:
    name: str
    command: tuple
    display: str = ""
    env: tuple = ()  # ((name, text), ...)
    approve_args: tuple = ()
    model_args: tuple = ()
    models: tuple = ()  # ((id, name), ...)
    models_command: tuple = ()
    auth_method: str = ""
    error_map: tuple = ()  # ((regular expression, failure code), ...)
    stderr_ignore: tuple = ()
    permission: str = ""

    @property
    def prefix(self) -> str:
        return self.name + "/"

    @property
    def title(self) -> str:
        return self.display or self.name

    def argv(self, model="", auto=False) -> list:
        """The command of a turn: the placeholders filled, or the arguments on the end; ``model`` is the agent's own id of it."""
        approve = list(self.approve_args) if auto else []
        chosen = [part.replace("{model}", model) for part in self.model_args] if model else []
        argv = []
        for part in self.command:
            if part == APPROVE:
                argv += approve
            elif part == MODEL:
                argv += chosen
            else:
                argv.append(part)
        if APPROVE not in self.command:
            argv += approve
        if MODEL not in self.command:
            argv += chosen
        return argv

    def auto(self, harness_auto: bool) -> bool:
        """Whether its turns approve every request: its own ``permission`` else the Harness's (skip_permissions)."""
        return harness_auto if not self.permission else self.permission == "auto"


def parse(name, fields) -> Agent:
    """An Agent from its harnesses.json entry, checked for shape; a bad one raises ValueError."""
    def bad(why):
        return ValueError(f"acp_agents {name!r}: {why}")

    def strings(key, *, need=False):
        value = fields.get(key, [])
        if not isinstance(value, (list, tuple)) or not all(isinstance(each, str) and each for each in value) or (need and not value):
            raise bad(f"{key} must be a list of strings" + (" and not empty" if need else ""))
        return tuple(value)

    def pairs(key):
        value = fields.get(key, {})
        if not isinstance(value, dict) or not all(isinstance(k, str) and k and isinstance(v, str) for k, v in value.items()):
            raise bad(f"{key} must map strings to strings")
        return tuple(value.items())

    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise bad("the name must be lower-case letters, digits and hyphens")
    if not isinstance(fields, dict) or set(fields) - FIELDS:
        raise bad(f"must be a dict with the fields {sorted(FIELDS)}")
    command = strings("command", need=True)
    models = fields.get("models", [])
    if isinstance(models, (list, tuple)) and all(isinstance(each, str) and each for each in models):
        models = tuple((each, each) for each in models)
    elif isinstance(models, dict) and all(isinstance(k, str) and k and isinstance(v, str) for k, v in models.items()):
        models = tuple((k, v or k) for k, v in models.items())
    else:
        raise bad("models must be a list of ids or an object of id to name")
    for key in ("display", "auth_method", "permission"):
        if not isinstance(fields.get(key, ""), str):
            raise bad(f"{key} must be a string")
    if fields.get("permission", "") not in ("", *PERMISSIONS):
        raise bad(f"permission must be one of {list(PERMISSIONS)}")
    error_map = pairs("error_map")
    ignore = strings("stderr_ignore")
    for expression in [*(k for k, _ in error_map), *ignore]:
        try:
            re.compile(expression)
        except re.error:
            raise bad(f"{expression!r} is not a regular expression") from None
    return Agent(name=name, command=command, display=fields.get("display", ""), env=pairs("env"),
                 approve_args=strings("approve_args"), model_args=strings("model_args"), models=models,
                 models_command=strings("models_command"), auth_method=fields.get("auth_method", ""), error_map=error_map,
                 stderr_ignore=ignore, permission=fields.get("permission", ""))


_configured: dict = {}  # name -> Agent: harnesses.json's acp_agents, taken when the Bridge starts (``configure``).


def configure(rows) -> None:
    """Take harnesses.json's ``acp_agents`` (name -> fields; None for none); a bad entry raises ValueError."""
    if rows is None:
        rows = {}
    if not isinstance(rows, dict):
        raise ValueError("harnesses.json acp_agents must be an object")
    found = {name: parse(name, fields) for name, fields in rows.items()}
    _configured.clear()
    _configured.update(found)


def agents() -> dict:
    """name -> Agent, in the order harnesses.json lists them; {} when nothing is configured."""
    return dict(_configured)


def configured(config) -> bool:
    """Whether ``config`` (the parsed harnesses.json) has at least one entry: the Harness is only started then."""
    return isinstance(config, dict) and isinstance(config.get("acp_agents"), dict) and bool(config["acp_agents"])


def for_model(model):
    """(Agent, the agent's own id of the model) for a model id carrying an agent's prefix; (None, model) otherwise."""
    text = str(model or "")
    for agent in _configured.values():
        if text.startswith(agent.prefix):
            return agent, text[len(agent.prefix):]
    return None, text
