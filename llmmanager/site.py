"""The site file: the single input describing the company environment.

`site.json` names the two models, where they are served, their real limits,
which model takes which role, run limits, the engine command line and the
install locations. Everything generated or executed derives from it.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from llmmanager.errors import SiteError
from llmmanager.invocation import DEFAULT_INVOCATION

SITE_VERSION = 1
DEFAULT_SITE_PATH = "site.json"
SITE_ENV = "LLMMANAGER_SITE"  # site file to use when --site is not given and ./site.json does not exist
HOME_ENV = "LLMMANAGER_HOME"  # overrides "~" (used by tests and by sandboxed installs)

ALIAS_STRONG = "strong"
ALIAS_FAST = "fast"
ALIASES = (ALIAS_STRONG, ALIAS_FAST)

THINKING_TOGGLE = "toggle"  # server accepts chat_template_kwargs.enable_thinking
THINKING_OFF = "off"  # always send enable_thinking=false
THINKING_NONE = "none"  # send nothing about thinking
THINKING_MODES = (THINKING_TOGGLE, THINKING_OFF, THINKING_NONE)

ROLE_OPPOSITE = "opposite"  # review only: the model that did not do the work
ROLE_AUTO = "auto"  # compaction only: fast if its context >= strong's, else strong

FINGERPRINT_MARKER = "llmmanager-fingerprint:"

# Provider ids become config keys ("providers.<id>.base_url"), so no dots or spaces.
_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

DEFAULT_ROLES: dict[str, str] = {
    "plan": ALIAS_STRONG,
    "execute": ALIAS_STRONG,
    "review": ROLE_OPPOSITE,
    "explore": ALIAS_FAST,
    "title": ALIAS_FAST,
    "compaction": ROLE_AUTO,
    "vision": ALIAS_STRONG,
    "delegate": ALIAS_STRONG,
}

DEFAULT_LIMITS: dict[str, Any] = {
    "max_attempts": 3,
    "attempt_order": [ALIAS_STRONG, ALIAS_STRONG, ALIAS_FAST],
    "execute_timeout_s": 1800,
    "review_timeout_s": 600,
    "check_timeout_s": 900,
    "plan_timeout_s": 900,
    "agent_steps": 60,
    "concurrency": 2,
    "hermes_max_turns": 150,
    "hermes_delegation_max_iterations": 60,
}

DEFAULT_ENGINES: dict[str, Any] = {
    "opencode": {
        # {agent} {model} {prompt} {brief} are substituted per call.
        "command": [
            "opencode",
            "run",
            "--agent",
            "{agent}",
            "--model",
            "{model}",
            "--format",
            "json",
            "--auto",
            "{prompt}",
        ],
        # "file-reference": the brief is written to a file and {prompt} tells
        # the agent to read it. "inline": {prompt} is the whole brief.
        "prompt_mode": "file-reference",
        "output": "json-lines",  # or "text"
    }
}

DEFAULT_PATHS: dict[str, str] = {
    "opencode_dir": "~/.config/opencode",
    "opencode_config": "~/.config/opencode/opencode.jsonc",
    "hermes_dir": "~/.hermes",
    "omo_dir": "~/.omo",
    "skills_dir": "~/.agents/skills",
    "state_dir": "~/.llmmanager",
}

LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")
# Model entry names inside the proxy provider of the generated OpenCode config.
PROXY_MODEL_KEYS = {"interactive": "strong", "internal": "strong-internal"}

DEFAULT_TRANSLATION: dict[str, Any] = {
    "enabled": False,
    "listen_host": "127.0.0.1",
    "listen_port": 8790,
    "provider_id": "llmm-ko",
    "alias": "nemotron-ko",
    "internal_alias": "nemotron-en",
    "translator": ALIAS_FAST,
    "rule_in_files": True,
    "hermes_cron": "direct",
    "upstream": {
        "connect_timeout_s": 10,
        "read_timeout_s": 600,
        "keepalive_s": 15,
    },
    "input": {
        "min_hangul_share": 0.2,
        "timeout_s": 30,
        "temperature": 0.2,
        "chunk_chars": 4000,
        "parallel": 4,
        "polarity_check": True,
        "breaker_failures": 3,
        "breaker_s": 60,
    },
    "answer": {
        "enforce": True,
        "instruction": (
            "The user reads Korean. Write your replies to the user in Korean. This applies to conversational "
            "text only: keep code, file contents, code comments, commit messages, tool arguments, file paths, "
            "identifiers, commands and quoted output in the language they already use or that the user asked for."
        ),
        "hold_chars": 200,
        "hold_max_s": 2.0,
        "hold_extend_s": 10.0,
        "min_letters": 20,
        "min_hangul_share": 0.3,
        "remedy": "translate",
        "timeout_s": 60,
        "failure_notice": False,
    },
    "log_text": False,
}

TRANSLATION_REMEDIES = ("translate", "rewrite", "none")
TRANSLATION_CRON_MODES = ("direct", "proxy")


def home_dir(env: Mapping[str, str] | None = None) -> Path:
    """The directory "~" stands for. ``LLMMANAGER_HOME`` overrides the real home."""
    env = os.environ if env is None else env
    override = env.get(HOME_ENV)
    return Path(override) if override else Path.home()


def expand_path(value: str, env: Mapping[str, str] | None = None) -> Path:
    """Expand a leading "~" using :func:`home_dir`. Other paths are returned as given."""
    if value == "~":
        return home_dir(env)
    if value.startswith("~/") or value.startswith("~\\"):
        return home_dir(env) / value[2:]
    return Path(value)


@dataclass
class ModelSpec:
    alias: str
    provider_id: str
    base_url: str
    model_id: str
    context: int
    output: int
    api_key_env: str = ""
    image_input: bool = False
    thinking: str = THINKING_NONE
    family: str = "other"  # "nemotron" | "gemma" | "other"
    sampling: dict[str, Any] = field(default_factory=dict)
    display_name: str = ""

    def api_key(self, env: Mapping[str, str] | None = None) -> str:
        """The key from the environment, or "" when none is configured or set."""
        env = os.environ if env is None else env
        return env.get(self.api_key_env, "") if self.api_key_env else ""


@dataclass
class Provider:
    """Models served from one endpoint with one credential."""

    id: str
    base_url: str
    api_key_env: str
    models: list[ModelSpec] = field(default_factory=list)


@dataclass
class Site:
    models: dict[str, ModelSpec]
    roles: dict[str, str]
    limits: dict[str, Any]
    engines: dict[str, Any]
    paths: dict[str, str]
    queue_dir: str = "queue"
    runs_dir: str = "runs"
    omo_refs: dict[str, str] = field(default_factory=dict)
    version: int = SITE_VERSION
    raw: dict[str, Any] = field(default_factory=dict)
    invocation: list[str] = field(default_factory=lambda: list(DEFAULT_INVOCATION))
    uv_path: str | None = None
    translation: dict[str, Any] = field(default_factory=lambda: copy.deepcopy(DEFAULT_TRANSLATION))

    # ---- models -----------------------------------------------------------

    def model(self, alias: str) -> ModelSpec:
        try:
            return self.models[alias]
        except KeyError:
            raise SiteError("unknown model alias: %r" % (alias,)) from None

    def opposite(self, alias: str) -> str:
        """The other model's alias."""
        self.model(alias)
        return ALIAS_FAST if alias == ALIAS_STRONG else ALIAS_STRONG

    def role_model(self, role: str, worked_by: str | None = None) -> str:
        """Resolve a role to a model alias.

        ``worked_by`` is required when the role is configured as "opposite"
        (the review role): it is the alias that produced the work.
        """
        try:
            value = self.roles[role]
        except KeyError:
            raise SiteError("unknown role: %r" % (role,)) from None
        if value == ROLE_OPPOSITE:
            if worked_by is None:
                raise SiteError("role %r is 'opposite' and needs worked_by" % (role,))
            return self.opposite(worked_by)
        if value == ROLE_AUTO:
            strong, fast = self.model(ALIAS_STRONG), self.model(ALIAS_FAST)
            return ALIAS_FAST if fast.context >= strong.context else ALIAS_STRONG
        return value

    def providers(self) -> list[Provider]:
        """Group models by provider id, in strong-then-fast order."""
        result: list[Provider] = []
        by_id: dict[str, Provider] = {}
        for alias in ALIASES:
            spec = self.models[alias]
            provider = by_id.get(spec.provider_id)
            if provider is None:
                provider = Provider(spec.provider_id, spec.base_url, spec.api_key_env)
                by_id[spec.provider_id] = provider
                result.append(provider)
            provider.models.append(spec)
        return result

    # ---- translation proxy ------------------------------------------------

    def translation_enabled(self) -> bool:
        return bool(self.translation["enabled"])

    def proxy_base_url(self) -> str:
        host = str(self.translation["listen_host"])
        if ":" in host:
            host = "[%s]" % host
        return "http://%s:%d/v1" % (host, self.translation["listen_port"])

    def agent_endpoint(self, alias: str, use: Literal["interactive", "internal", "direct"]) -> tuple[str, str, str]:
        """(provider_id, base_url, model_id) an agent should use for ``alias``."""
        spec = self.model(alias)
        if self.translation_enabled() and alias == ALIAS_STRONG and use != "direct":
            name = self.translation["alias" if use == "interactive" else "internal_alias"]
            return self.translation["provider_id"], self.proxy_base_url(), name
        return spec.provider_id, spec.base_url, spec.model_id

    def opencode_model_ref(
        self, alias: str, variant: str = "", use: Literal["interactive", "internal", "direct"] = "direct"
    ) -> str:
        """The model string OpenCode uses: ``<provider_id>/<alias>[#variant]``.

        With the translation proxy on, ``use`` "interactive" or "internal" points the strong model at
        the proxy provider's model entry of that name (``strong`` or ``strong-internal``).
        """
        spec = self.model(alias)
        if self.translation_enabled() and alias == ALIAS_STRONG and use != "direct":
            ref = "%s/%s" % (self.translation["provider_id"], PROXY_MODEL_KEYS[use])
        else:
            ref = "%s/%s" % (spec.provider_id, spec.alias)
        return "%s#%s" % (ref, variant) if variant else ref

    def omo_model_ref(self, alias: str) -> str:
        """The ``provider/model`` string OmO Native uses (registered via ``omo setup``)."""
        spec = self.model(alias)
        return self.omo_refs.get(alias) or "%s/%s" % (spec.provider_id, spec.model_id)

    # ---- limits and paths -------------------------------------------------

    def limit(self, name: str) -> Any:
        try:
            return self.limits[name]
        except KeyError:
            raise SiteError("unknown limit: %r" % (name,)) from None

    def attempt_order(self) -> list[str]:
        """Model alias per attempt, exactly ``max_attempts`` long (last entry repeats)."""
        order = list(self.limits["attempt_order"])
        count = int(self.limits["max_attempts"])
        while len(order) < count:
            order.append(order[-1])
        return order[:count]

    def path(self, name: str, env: Mapping[str, str] | None = None) -> Path:
        try:
            return expand_path(self.paths[name], env)
        except KeyError:
            raise SiteError("unknown path: %r" % (name,)) from None

    # ---- identity ---------------------------------------------------------

    @property
    def fingerprint(self) -> str:
        """Stable id of this site file's content; stamped into generated files."""
        canonical = json.dumps(self.raw, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        from llmmanager.invocation import GENERATOR_VERSION, invocation_text

        material = "%s\0%s\0%s" % (canonical, invocation_text(self), GENERATOR_VERSION)
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]

    def fingerprint_line(self) -> str:
        return "%s %s" % (FINGERPRINT_MARKER, self.fingerprint)


# --------------------------------------------------------------------------
# Parsing and validation
# --------------------------------------------------------------------------


def _merged(defaults: Mapping[str, Any], given: Any, where: str, problems: list[str]) -> dict[str, Any]:
    result = copy.deepcopy(dict(defaults))
    if given is None:
        return result
    if not isinstance(given, dict):
        problems.append("%s must be an object" % where)
        return result
    result.update(given)
    return result


def _parse_model(alias: str, data: Any, problems: list[str]) -> ModelSpec | None:
    where = "models.%s" % alias
    if not isinstance(data, dict):
        problems.append("%s is required and must be an object" % where)
        return None
    ok = True
    for key in ("base_url", "model_id"):
        if not isinstance(data.get(key), str) or not data.get(key):
            problems.append("%s.%s is required" % (where, key))
            ok = False
    for key in ("context", "output"):
        value = data.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            problems.append("%s.%s must be a positive integer" % (where, key))
            ok = False
    thinking = data.get("thinking", THINKING_NONE)
    if thinking not in THINKING_MODES:
        problems.append("%s.thinking must be one of %s" % (where, ", ".join(THINKING_MODES)))
        ok = False
    sampling = data.get("sampling", {})
    if not isinstance(sampling, dict):
        problems.append("%s.sampling must be an object" % where)
        ok = False
    provider_id = data.get("provider_id") or "corp"
    # fullmatch: "$" alone would also accept an id that ends with a line break.
    if not isinstance(provider_id, str) or not _ID_RE.fullmatch(provider_id):
        problems.append("%s.provider_id may only contain letters, digits, '-' and '_'" % where)
        ok = False
    if not ok:
        return None
    if data["output"] >= data["context"]:
        problems.append("%s.output must be smaller than context" % where)
        return None
    return ModelSpec(
        alias=alias,
        provider_id=str(data.get("provider_id") or "corp"),
        base_url=data["base_url"].rstrip("/"),
        model_id=data["model_id"],
        context=data["context"],
        output=data["output"],
        api_key_env=str(data.get("api_key_env") or ""),
        image_input=bool(data.get("image_input", False)),
        thinking=thinking,
        family=str(data.get("family") or "other"),
        sampling=dict(sampling),
        display_name=str(data.get("display_name") or data["model_id"]),
    )


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_section(
    section: dict[str, Any], defaults: Mapping[str, Any], rules: Mapping[str, Any], where: str, problems: list[str]
) -> None:
    """Reject unknown keys and check each known key against its rule (a predicate plus a message)."""
    for key in sorted(section):
        if key not in defaults:
            problems.append("%s.%s is not a known key" % (where, key))
            continue
        rule = rules.get(key)
        if rule is not None and not rule[0](section[key]):
            problems.append("%s.%s %s" % (where, key, rule[1]))


def _parse_translation(given: Any, models: Mapping[str, ModelSpec], problems: list[str]) -> dict[str, Any]:
    nested = ("upstream", "input", "answer")
    section = _merged(DEFAULT_TRANSLATION, given, "translation", problems)
    for name in nested:
        section[name] = _merged(DEFAULT_TRANSLATION[name], section[name], "translation.%s" % name, problems)
    if any(not isinstance(section[name], dict) for name in nested):
        return section

    def text(v: Any) -> bool:
        return isinstance(v, str) and bool(v)

    def flag(v: Any) -> bool:
        return isinstance(v, bool)

    def ratio(v: Any) -> bool:
        return _is_number(v) and 0 <= v <= 1

    def positive(v: Any) -> bool:
        return _is_number(v) and v > 0

    def nonneg(v: Any) -> bool:
        return _is_number(v) and v >= 0

    def count(v: Any) -> bool:
        return _is_int(v) and v >= 1

    def length(v: Any) -> bool:
        return _is_int(v) and v >= 0

    def ident(v: Any) -> bool:
        return isinstance(v, str) and bool(_ID_RE.fullmatch(v))

    def one_of(values: tuple[str, ...]) -> tuple[Any, str]:
        return (lambda v: v in values), "must be one of %s" % ", ".join(values)

    top_rules: dict[str, Any] = {
        "enabled": (flag, "must be true or false"),
        "listen_host": (lambda v: v in LOOPBACK_HOSTS, "must be a loopback host (%s)" % ", ".join(LOOPBACK_HOSTS)),
        "listen_port": (lambda v: _is_int(v) and 1 <= v <= 65535, "must be an integer from 1 to 65535"),
        "provider_id": (ident, "may only contain letters, digits, '-' and '_'"),
        "alias": (text, "must be a non-empty string"),
        "internal_alias": (text, "must be a non-empty string"),
        "translator": one_of(ALIASES),
        "rule_in_files": (flag, "must be true or false"),
        "hermes_cron": one_of(TRANSLATION_CRON_MODES),
        "log_text": (flag, "must be true or false"),
    }
    _check_section(section, DEFAULT_TRANSLATION, top_rules, "translation", problems)
    _check_section(
        section["upstream"],
        DEFAULT_TRANSLATION["upstream"],
        {
            "connect_timeout_s": (positive, "must be a positive number"),
            "read_timeout_s": (nonneg, "must be 0 (no limit) or a positive number"),
            "keepalive_s": (positive, "must be a positive number"),
        },
        "translation.upstream",
        problems,
    )
    _check_section(
        section["input"],
        DEFAULT_TRANSLATION["input"],
        {
            "min_hangul_share": (ratio, "must be a number from 0 to 1"),
            "timeout_s": (positive, "must be a positive number"),
            "temperature": (nonneg, "must be a non-negative number"),
            "chunk_chars": (count, "must be a positive integer"),
            "parallel": (count, "must be an integer of at least 1"),
            "polarity_check": (flag, "must be true or false"),
            "breaker_failures": (count, "must be a positive integer"),
            "breaker_s": (positive, "must be a positive number"),
        },
        "translation.input",
        problems,
    )
    _check_section(
        section["answer"],
        DEFAULT_TRANSLATION["answer"],
        {
            "enforce": (flag, "must be true or false"),
            "instruction": (text, "must be a non-empty string"),
            "hold_chars": (length, "must be a non-negative integer"),
            "hold_max_s": (positive, "must be a positive number"),
            "hold_extend_s": (positive, "must be a positive number"),
            "min_letters": (length, "must be a non-negative integer"),
            "min_hangul_share": (ratio, "must be a number from 0 to 1"),
            "remedy": one_of(TRANSLATION_REMEDIES),
            "timeout_s": (positive, "must be a positive number"),
            "failure_notice": (flag, "must be true or false"),
        },
        "translation.answer",
        problems,
    )

    provider_id, alias, internal = section["provider_id"], section["alias"], section["internal_alias"]
    for spec in models.values():
        if provider_id == spec.provider_id:
            problems.append(
                "translation.provider_id %r must differ from models.%s.provider_id" % (provider_id, spec.alias)
            )
    if ALIAS_STRONG in models and alias == models[ALIAS_STRONG].model_id:
        problems.append("translation.alias must differ from models.strong.model_id")
    if alias == internal:
        problems.append("translation.alias and translation.internal_alias must differ")
    elif ALIAS_STRONG in models and internal == models[ALIAS_STRONG].model_id:
        problems.append("translation.internal_alias must differ from models.strong.model_id")
    return section


def _parse_invocation(data: dict[str, Any], problems: list[str]) -> tuple[list[str], str | None]:
    invocation = list(DEFAULT_INVOCATION)
    if "invocation" in data:
        given = data["invocation"]
        if not isinstance(given, list) or not all(isinstance(part, str) for part in given) or "llmmanager" not in given:
            problems.append("invocation must be a list of strings that includes 'llmmanager'")
        else:
            invocation = list(given)
    uv_path = None
    if data.get("uv_path") is not None:
        given = data["uv_path"]
        if not isinstance(given, str) or not given:
            problems.append("uv_path must be a non-empty string")
        else:
            uv_path = given.replace("\\", "/")  # generated commands use forward slashes on every OS
    return invocation, uv_path


def site_from_dict(data: Any) -> Site:
    """Build a :class:`Site`, filling defaults. Raises :class:`SiteError` listing every problem."""
    if not isinstance(data, dict):
        raise SiteError("the site file must contain a JSON object")
    problems: list[str] = []

    version = data.get("version", SITE_VERSION)
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        problems.append("version must be a positive integer")
    elif version > SITE_VERSION:
        problems.append(
            "site file version %d is newer than this tool supports (%d); update llmmanager" % (version, SITE_VERSION)
        )

    models_data = data.get("models")
    models: dict[str, ModelSpec] = {}
    if not isinstance(models_data, dict):
        problems.append("models is required and must be an object with 'strong' and 'fast'")
    else:
        for alias in ALIASES:
            spec = _parse_model(alias, models_data.get(alias), problems)
            if spec is not None:
                models[alias] = spec
        for extra in sorted(set(models_data) - set(ALIASES)):
            problems.append("models.%s is not supported (only 'strong' and 'fast')" % extra)

    if len(models) == len(ALIASES):
        strong, fast = models[ALIAS_STRONG], models[ALIAS_FAST]
        if strong.provider_id == fast.provider_id and (
            strong.base_url != fast.base_url or strong.api_key_env != fast.api_key_env
        ):
            problems.append(
                "models share provider_id %r but differ in base_url or api_key_env; give them different provider_id"
                % strong.provider_id
            )

    roles = _merged(DEFAULT_ROLES, data.get("roles"), "roles", problems)
    for role, value in sorted(roles.items()):
        if role not in DEFAULT_ROLES:
            problems.append("roles.%s is not a known role" % role)
            continue
        allowed = set(ALIASES)
        if role == "review":
            allowed.add(ROLE_OPPOSITE)
        if role == "compaction":
            allowed.add(ROLE_AUTO)
        if value not in allowed:
            problems.append("roles.%s must be one of %s" % (role, ", ".join(sorted(allowed))))

    limits = _merged(DEFAULT_LIMITS, data.get("limits"), "limits", problems)
    for name, value in sorted(limits.items()):
        if name not in DEFAULT_LIMITS:
            problems.append("limits.%s is not a known limit" % name)
        elif name == "attempt_order":
            if not isinstance(value, list) or not value or any(v not in ALIASES for v in value):
                problems.append("limits.attempt_order must be a non-empty list of 'strong'/'fast'")
        elif not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            problems.append("limits.%s must be a positive integer" % name)

    engines = _merged(DEFAULT_ENGINES, data.get("engines"), "engines", problems)
    opencode = engines.get("opencode")
    if not isinstance(opencode, dict):
        problems.append("engines.opencode must be an object")
    else:
        opencode = _merged(DEFAULT_ENGINES["opencode"], opencode, "engines.opencode", problems)
        engines["opencode"] = opencode
        command = opencode.get("command")
        if not isinstance(command, list) or not command or not all(isinstance(c, str) for c in command):
            problems.append("engines.opencode.command must be a non-empty list of strings")
        elif not any("{prompt}" in c or "{brief}" in c for c in command):
            problems.append("engines.opencode.command must contain {prompt} or {brief}")
        if opencode.get("prompt_mode") not in ("file-reference", "inline"):
            problems.append("engines.opencode.prompt_mode must be 'file-reference' or 'inline'")
        if opencode.get("output") not in ("json-lines", "text"):
            problems.append("engines.opencode.output must be 'json-lines' or 'text'")

    paths = _merged(DEFAULT_PATHS, data.get("paths"), "paths", problems)
    for name, value in sorted(paths.items()):
        if name not in DEFAULT_PATHS:
            problems.append("paths.%s is not a known path" % name)
        elif not isinstance(value, str) or not value:
            problems.append("paths.%s must be a non-empty string" % name)

    omo = data.get("omo", {})
    omo_refs: dict[str, str] = {}
    if not isinstance(omo, dict):
        problems.append("omo must be an object")
    else:
        refs = omo.get("refs", {})
        if not isinstance(refs, dict) or any(k not in ALIASES or not isinstance(v, str) for k, v in refs.items()):
            problems.append("omo.refs must map 'strong'/'fast' to 'provider/model' strings")
        else:
            omo_refs = dict(refs)

    for key in ("queue_dir", "runs_dir"):
        if key in data and (not isinstance(data[key], str) or not data[key]):
            problems.append("%s must be a non-empty string" % key)

    translation = _parse_translation(data.get("translation"), models, problems)
    invocation, uv_path = _parse_invocation(data, problems)

    if problems:
        raise SiteError(problems)

    return Site(
        models=models,
        roles=roles,
        limits=limits,
        engines=engines,
        paths=paths,
        queue_dir=data.get("queue_dir", "queue"),
        runs_dir=data.get("runs_dir", "runs"),
        omo_refs=omo_refs,
        version=version,
        raw=copy.deepcopy(data),
        invocation=invocation,
        uv_path=uv_path,
        translation=translation,
    )


def load_site(path: Any = DEFAULT_SITE_PATH) -> Site:
    """Read and validate a site file. Raises :class:`SiteError`."""
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise SiteError("site file not found: %s (copy site.example.json to site.json and fill it in)" % file) from None
    except OSError as exc:
        raise SiteError("cannot read site file %s: %s" % (file, exc)) from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise SiteError("site file %s is not valid JSON: %s" % (file, exc)) from exc
    return site_from_dict(data)
