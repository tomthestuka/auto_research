"""Config-driven role-to-model registry."""

from pathlib import Path

import yaml
from pydantic import ValidationError

from auto_research.config_paths import models_yaml
from auto_research.models.providers import provider_for
from auto_research.models.types import ModelGroupHandle, ModelHandle, ModelsConfig


REQUIRED_ROLES = frozenset(
    {
        "reviewer",
        "analyst_lead",
        "analyst_worker",
        "librarian_io",
        # Phase-2 tool-authoring roles — required now that the gated author→review flow is
        # built. Non-required roles will be re-introduced only as the system grows.
        "coder",
        "analyst_colead",
        # The `/status` reporter. Required because it is the only way a human sees inside a
        # live run: with no deterministic fallback left, a config missing this role must fail
        # at launch rather than at the moment someone reaches for it.
        "status_monitor",
        # The overseer (opt-in per run, ``units.overseer``): its template is loaded with every unit
        # definition, so its role resolves in every configuration, used or not.
        "overseer",
    }
)


class ModelRegistry:
    """Validated model registry loaded from YAML."""

    def __init__(self, config: ModelsConfig):
        self.config = config

    @classmethod
    def from_file(cls, path: str | Path | None = None) -> "ModelRegistry":
        """Load and validate a model registry from YAML.

        ``path=None`` reads the configured ``models.yaml``, resolved per call: a default argument
        would be evaluated at import and pin the answer before a process could be pointed at
        another configuration.
        """

        path = Path(path) if path is not None else models_yaml()
        with Path(path).open("r", encoding="utf-8") as stream:
            data = yaml.safe_load(stream)
        config = ModelsConfig.model_validate(data)
        missing = REQUIRED_ROLES - set(config.roles)
        if missing:
            missing_list = ", ".join(sorted(missing))
            raise ValueError(f"models config missing required roles: {missing_list}")
        return cls(config)

    def resolve(self, name: str) -> ModelGroupHandle:
        """Resolve a model name to its group: a role (``analyst_worker``: its members, the first the one
        a seat runs) or one member of it (``analyst_worker/gpt_5_6``: a group of that member alone). The
        one resolution every reader of a seat's or a spawn's ``model`` goes through (row 6a M). Raises
        ``KeyError`` naming the unknown role or member."""

        role, member_name = split_model(name)
        try:
            group = self.config.roles[role]
        except KeyError as exc:
            raise KeyError(f"unknown model role: {role}") from exc
        members = group.members
        if member_name is not None:
            members = [member for member in members if member.name == member_name]
            if not members:
                known = ", ".join(f"{role}/{m.name}" for m in group.members)
                raise KeyError(f"unknown member {member_name!r} of model role {role} (its members: {known})")
        handles = tuple(
            ModelHandle(role=role, config=member, provider=provider_for(member.provider))
            for member in members
        )
        return ModelGroupHandle(role=role, handles=handles)

    def problem(self, name: str) -> str | None:
        """Why ``name`` names no role or member (:meth:`resolve`), or ``None``."""

        try:
            self.resolve(name)
        except KeyError as exc:
            return str(exc.args[0]) if exc.args else str(exc)
        return None


#: A model named as one member of a role: ``<role>/<member>`` (row 6a M).
MEMBER_SEPARATOR = "/"


def split_model(name: str) -> tuple[str, str | None]:
    """``name`` as (role, member): ``analyst_worker`` -> (``analyst_worker``, ``None``);
    ``analyst_worker/gpt_5_6`` -> (``analyst_worker``, ``gpt_5_6``)."""

    role, separator, member = str(name).partition(MEMBER_SEPARATOR)
    return role, (member if separator else None)


def model_role(name: str) -> str:
    """The role a model name belongs to (a ``cost.call`` line's ``role``, ``ModelHandle.role``)."""

    return split_model(name)[0]


def load_registry(path: str | Path | None = None) -> ModelRegistry:
    """Load the configured model registry (``None`` = whatever this process is configured with)."""

    return ModelRegistry.from_file(path)


def resolve(name: str, path: str | Path | None = None) -> ModelGroupHandle:
    """Resolve a role or ``<role>/<member>`` (:meth:`ModelRegistry.resolve`) from a model config file
    (``None`` = the configured one)."""

    try:
        return load_registry(path).resolve(name)
    except ValidationError:
        raise
