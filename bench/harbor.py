"""Harbor installed-agent adapter for Lucid (personal-agent-bench).

Usage from a machine with Docker, uv, and harbor==0.27.0 installed:
  export PYTHONPATH=/path/to/lucid:/path/to/personal-agent-bench
  harbor run -p tasks -i pay-rent -a bench.harbor:LucidAgent -m openai/gpt-4o -y -n 1 -k 1
"""
from __future__ import annotations

import json
import shlex
import uuid
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Optional, override

from pydantic import Field

LUCID_AGENT_DIR = "/tmp/lucid-agent"
LUCID_VENV_DIR = "/tmp/lucid-venv"
LUCID_CONFIG_PATH = f"{LUCID_AGENT_DIR}/config.json"
LUCID_SESSION_EXPORT_FILENAME = "lucid-session.json"
LUCID_AGENT_VERSION = "0.1.0"

_REPO_ROOT = Path(__file__).resolve().parents[1]


def build_lucid_config(
    *,
    instruction: str,
    model_name: str,
    mcp_servers: Iterable[Any] = (),
    workspace_dir: str = "/workspace",
    max_steps: int = 40,
    reasoning_effort: Optional[str] = None,
    base_url: Optional[str] = None,
    session_id: Optional[str] = None,
    session_log_path: str = f"/logs/agent/{LUCID_SESSION_EXPORT_FILENAME}",
) -> dict[str, Any]:
    """Build the runtime config.json consumed by bench.worker inside the main container."""
    servers = []
    for server in mcp_servers:
        get = server.get if isinstance(server, Mapping) else lambda k, d=None: getattr(server, k, d)
        entry: dict[str, Any] = {
            "name": str(get("name") or ""),
            "url": str(get("url") or ""),
            "transport": str(get("transport") or "streamable-http"),
        }
        if get("headers"):
            entry["headers"] = dict(get("headers"))
        servers.append(entry)

    cfg: dict[str, Any] = {
        "instruction": instruction,
        "model_name": model_name,
        "workspace_dir": workspace_dir,
        "max_steps": max_steps,
        "mcp_servers": servers,
        "session_id": session_id or str(uuid.uuid4()),
        "session_log_path": session_log_path,
    }
    if reasoning_effort:
        cfg["reasoning_effort"] = reasoning_effort
    if base_url:
        cfg["base_url"] = base_url
    return cfg


def build_atif_trajectory(
    session_payload: Mapping[str, Any],
    *,
    agent_version: str = LUCID_AGENT_VERSION,
    model_name: Optional[str] = None,
    session_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Convert lucid-session.json into Harbor ATIF-v1.7 trajectory dictionary."""
    steps = list(session_payload.get("steps") or [])
    if not steps:
        return None
    resolved_model = model_name or session_payload.get("model_name")
    agent_info: dict[str, Any] = {"name": "lucid", "version": agent_version}
    if resolved_model:
        agent_info["model_name"] = str(resolved_model)
    metrics = dict(session_payload.get("final_metrics") or {"total_steps": len(steps)})
    return {
        "schema_version": "ATIF-v1.7",
        "session_id": str(session_id or session_payload.get("session_id") or uuid.uuid4()),
        "agent": agent_info,
        "steps": steps,
        "final_metrics": metrics,
    }


def _bundle_files() -> list[tuple[Path, str]]:
    """Minimal repo files needed inside the Harbor main container."""
    files = [
        (_REPO_ROOT / "core" / "contracts.py", "core/contracts.py"),
        (_REPO_ROOT / "scanner" / "analyze.py", "scanner/analyze.py"),
    ]
    for path in sorted((_REPO_ROOT / "bench").glob("*.py")):
        files.append((path, f"bench/{path.name}"))
    return files


try:
    from harbor.agents.agent_auth_resolution import (
        ModelConnectionSpec,
        ProviderAccess,
        require_model_api_key,
        with_api_key_destination,
    )
    from harbor.agents.capabilities import AgentCapabilities
    from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template
    from harbor.agents.options import InstalledAgentOptions
    from harbor.environments.base import BaseEnvironment
    from harbor.models.agent.context import AgentContext
    from harbor.models.model_api_format import ModelApiFormat
    from harbor.models.trajectories import Trajectory

    _HARBOR_AVAILABLE = True
except ModuleNotFoundError:  # pragma: no cover - local unit tests run without harbor installed
    _HARBOR_AVAILABLE = False


if _HARBOR_AVAILABLE:

    class LucidAgentOptions(InstalledAgentOptions):
        max_steps: int = Field(default=40, ge=1, description="Maximum agent loop turns.")
        workspace_dir: str = Field(default="/workspace", description="Trial workspace path.")

    class LucidAgent(BaseInstalledAgent):
        """Harbor installed-agent adapter for Lucid."""

        DEFAULT_SETUP_TIMEOUT_SEC = 300.0

        capabilities = AgentCapabilities(
            base_url=True,
            reasoning_effort=True,
            atif=True,
            mcp_servers=True,
            mcp_http_headers=True,
        )

        MODEL_CONNECTION = ModelConnectionSpec(
            supported_api_formats=[
                ModelApiFormat.OPENAI_CHAT_COMPLETIONS,
                ModelApiFormat.OPENAI_RESPONSES,
            ],
            base_url_destination_names={"default": None},
            agent_provider_access=ProviderAccess(
                api_key_candidate_names=["OPENAI_API_KEY"],
                base_url_candidate_names=["OPENAI_BASE_URL", "OPENAI_API_BASE"],
            ),
        )

        options_model = LucidAgentOptions
        options: LucidAgentOptions

        def __init__(
            self,
            logs_dir: Path,
            prompt_template_path: Path | str | None = None,
            version: str | None = None,
            extra_env: dict[str, str] | None = None,
            *args: Any,
            **kwargs: Any,
        ) -> None:
            super().__init__(
                logs_dir,
                prompt_template_path=prompt_template_path,
                version=version or LUCID_AGENT_VERSION,
                extra_env=extra_env,
                *args,
                **kwargs,
            )

        @staticmethod
        @override
        def name() -> str:
            return "lucid"

        @classmethod
        @override
        def check_model_credentials(cls, connection, *, kwargs, env, explicit_env=None) -> None:
            require_model_api_key(connection, cls.name(), allow_empty=True)

        @classmethod
        @override
        def resolve_model_connection_config(cls, model_name: str | None, resolve_env, **connection_kwargs):
            if not model_name:
                raise ValueError("Model name must be specified (e.g. openai/gpt-4o)")
            access = super().resolve_model_connection_config(model_name, resolve_env, **connection_kwargs)
            if access.api_key is not None:
                access = with_api_key_destination(access, "OPENAI_API_KEY")
            return access

        @override
        def get_version_command(self) -> str | None:
            return f"[ -x {shlex.quote(LUCID_VENV_DIR)}/bin/python ] && echo {shlex.quote(LUCID_AGENT_VERSION)}"

        @override
        async def install(self, environment: BaseEnvironment) -> None:
            await self.exec_as_agent(
                environment,
                command=(
                    f"mkdir -p {shlex.quote(LUCID_AGENT_DIR)}/core {shlex.quote(LUCID_AGENT_DIR)}/scanner "
                    f"{shlex.quote(LUCID_AGENT_DIR)}/bench /logs/agent && "
                    f"touch {shlex.quote(LUCID_AGENT_DIR)}/core/__init__.py {shlex.quote(LUCID_AGENT_DIR)}/scanner/__init__.py && "
                    f"if [ ! -x {shlex.quote(LUCID_VENV_DIR)}/bin/python ]; then "
                    f"python3 -m venv {shlex.quote(LUCID_VENV_DIR)} && "
                    f"{shlex.quote(LUCID_VENV_DIR)}/bin/pip install --no-cache-dir 'openai>=1.40' 'httpx>=0.27' 'pydantic>=2.6'; "
                    f"fi"
                ),
            )
            for src, rel in _bundle_files():
                await environment.upload_file(src, f"{LUCID_AGENT_DIR}/{rel}")

        @override
        def populate_context_post_run(self, context: AgentContext) -> None:
            session_path = self.logs_dir / LUCID_SESSION_EXPORT_FILENAME
            if not session_path.is_file():
                return
            try:
                payload = json.loads(session_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            atif = build_atif_trajectory(
                payload,
                agent_version=self.version() or LUCID_AGENT_VERSION,
                model_name=self.model_name,
                session_id=self.session_id,
            )
            if atif is None:
                return
            trajectory = Trajectory.model_validate(atif)
            (self.logs_dir / "trajectory.json").write_text(
                json.dumps(trajectory.to_json_dict(), indent=2),
                encoding="utf-8",
            )
            if trajectory.final_metrics:
                context.n_input_tokens = trajectory.final_metrics.total_prompt_tokens or 0
                context.n_output_tokens = trajectory.final_metrics.total_completion_tokens or 0

        @with_prompt_template
        async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
            if not self.model_name:
                raise ValueError("Model name must be specified (e.g. openai/gpt-4o)")
            access = self.model_connection
            if access.api_key is None:
                raise ValueError("No API key found; set OPENAI_API_KEY.")

            env: dict[str, str] = {
                **access.env,
                **self.mcp_header_env.env,
                "OPENAI_API_KEY": access.api_key,
                "PYTHONPATH": LUCID_AGENT_DIR,
            }
            cfg = build_lucid_config(
                instruction=instruction,
                model_name=self.model_name,
                mcp_servers=self.mcp_servers,
                workspace_dir=self.options.workspace_dir,
                max_steps=self.options.max_steps,
                reasoning_effort=self.options.reasoning_effort,
                base_url=access.user_supplied_base_url or access.execution_base_url,
                session_id=self.session_id,
            )
            cfg_json = json.dumps(cfg, indent=2)
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            (self.logs_dir / "lucid.config.json").write_text(cfg_json, encoding="utf-8")
            (self.logs_dir / "instruction.txt").write_text(instruction, encoding="utf-8")

            marker = f"LUCID_CFG_{uuid.uuid4().hex[:8]}"
            await self.exec_as_agent(
                environment,
                command=f"cat > {shlex.quote(LUCID_CONFIG_PATH)} << '{marker}'\n{cfg_json}\n{marker}",
                env=env,
                timeout_sec=15,
            )
            await self.exec_as_agent(
                environment,
                command=f"{shlex.quote(LUCID_VENV_DIR)}/bin/python -m bench.worker --config {shlex.quote(LUCID_CONFIG_PATH)}",
                env=env,
                cwd=self.options.workspace_dir,
            )

else:  # pragma: no cover
    LucidAgent = None  # type: ignore[assignment,misc]
