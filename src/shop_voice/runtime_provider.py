"""Private operator configuration for request-driven entry points.

The launcher binds settings before supervised workers load them; never construct
configuration from HTTP payloads.
The binding is immutable through this API, not protection from a local operator
who can modify the runtime files. Missing/malformed bindings never fall back.
"""

import asyncio
import json
import os
import sqlite3
import tempfile
from dataclasses import asdict
from pathlib import Path

from shop_voice import provider
from shop_voice.conversation import interpret_offline
from shop_voice.provider import ProviderConfig
from shop_voice.sessions import runtime_lock
from shop_voice.workflow import BEDROCK_WORKFLOW_PROVIDER, WORKFLOW_MODEL_ID, WORKFLOW_PROVIDER

_FIELDS = {"mode", "model_id", "aws_region", "aws_profile"}


def workflow_config(config: ProviderConfig) -> dict:
    """Map one immutable interpretation configuration to checkpoint CONFIG_KEYS."""
    return {
        "provider": BEDROCK_WORKFLOW_PROVIDER if config.mode == "bedrock" else WORKFLOW_PROVIDER,
        "model_id": config.model_id if config.mode == "bedrock" else WORKFLOW_MODEL_ID,
        "aws_region": config.aws_region,
        "aws_profile": config.aws_profile,
    }


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate runtime provider field")
        result[key] = value
    return result


def load_runtime_provider(runtime_dir: Path) -> ProviderConfig:
    """Read only an explicitly bound configuration; do not discover credentials."""
    path = runtime_dir / "provider.json"
    if not path.is_file():
        raise ValueError("Missing runtime provider binding")
    try:
        data = json.loads(path.read_text(), object_pairs_hook=_object)
        if type(data) is not dict or set(data) != _FIELDS:
            raise ValueError
        config = ProviderConfig(**data)
        # Bindings store resolved defaults, never re-resolve a missing model/region.
        if asdict(config) != data:
            raise ValueError
        return config
    except (ValueError, TypeError):
        raise ValueError("Invalid runtime provider binding") from None


def runtime_interpreter(runtime_dir: Path):
    """Load trusted settings now; defer all model/credential work until a new turn.

    The synchronous callback is intended for a supervised worker. Its caller must
    finish receipt lookup and release SQLite transactions before invoking it.
    Configuration is captured immutably, with no request overrides or fallback.
    """
    config = load_runtime_provider(runtime_dir)

    def interpret(state, text, *, calendar):
        if config.mode == "offline":
            return interpret_offline(text)
        try:
            model = provider.build_model(config)
        except Exception:  # noqa: BLE001 — never expose credential/provider diagnostics
            raise provider.InterpretationError("Model initialization failed") from None
        return asyncio.run(
            provider.ModelInterpreter(config, model=model).interpret(state, text, calendar=calendar)
        )

    return interpret


def bind_runtime_provider(runtime_dir: Path, config: ProviderConfig) -> ProviderConfig:
    """Atomically bind trusted operator settings; refuse conflicting restarts.

    Existing sessions must match too, including explicit versus absent profile.
    A caller must hold no runtime_lock; the launcher binds before starting workers.
    """
    if type(config) is not ProviderConfig:
        raise ValueError("Trusted ProviderConfig required")
    runtime_dir.mkdir(parents=True, exist_ok=True)
    with runtime_lock(runtime_dir):
        path = runtime_dir / "provider.json"
        if path.exists() and load_runtime_provider(runtime_dir) != config:
            raise ValueError("Runtime provider configuration mismatch")
        expected = workflow_config(config)
        if (runtime_dir / "shop.db").exists():
            # Read-only preflight: inspect every provenance record, not just
            # pending SDK sessions. Never initialize/migrate a legacy database.
            with sqlite3.connect(
                (runtime_dir / "shop.db").resolve().as_uri() + "?mode=ro", uri=True
            ) as connection:
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                if "workflow_sessions" in tables:
                    for (raw,) in connection.execute("SELECT binding FROM workflow_sessions"):
                        checkpoint = json.loads(raw)
                        if (
                            not isinstance(checkpoint, dict)
                            or {key: checkpoint.get(key) for key in expected} != expected
                        ):
                            raise ValueError("Existing session configuration mismatch")
                if "conversations" in tables:
                    for (raw,) in connection.execute("SELECT payload FROM conversations"):
                        try:
                            mode = json.loads(raw)["conversation"]["mode"]
                        except (ValueError, KeyError, TypeError):
                            raise ValueError("Invalid existing conversation mode") from None
                        if mode != config.mode:
                            raise ValueError("Existing conversation mode mismatch")
        if path.exists():
            return config
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=runtime_dir, delete=False) as stream:
                temporary = Path(stream.name)
                os.fchmod(stream.fileno(), 0o600)
                stream.write(json.dumps(asdict(config), sort_keys=True) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return config
