"""CI compatibility for OpenTelemetry 1.46+ and FastAPI 0.165+ TestClient.

The Deploy to Production workflow installs unpinned fastapi, which pulls
opentelemetry-api. 1.46.0 (2026-12-04) made get_logger() keyword-only
after the name, so FastAPI's native telemetry call

    _logs.get_logger("fastapi", version, provider, schema_url=...)

raises TypeError and every TestClient test fails. Production still uses
fastapi==0.109.0 and is unaffected. This wrapper restores the 1.45
positional signature for tests only.
"""
from __future__ import annotations

import inspect


def _patch_otel_get_logger() -> None:
    try:
        from opentelemetry import _logs
    except Exception:
        return
    original = getattr(_logs, "get_logger", None)
    if original is None:
        return
    try:
        params = list(inspect.signature(original).parameters.values())
    except (TypeError, ValueError):
        return
    # 1.45 and earlier already accept positional version/provider.
    if len(params) >= 2 and params[1].kind != inspect.Parameter.KEYWORD_ONLY:
        return

    def get_logger(name, version=None, logger_provider=None, schema_url=None, attributes=None, **kwargs):
        return original(
            name,
            version=kwargs["version"] if version is None and "version" in kwargs else version,
            schema_url=kwargs["schema_url"] if schema_url is None and "schema_url" in kwargs else schema_url,
            attributes=kwargs["attributes"] if attributes is None and "attributes" in kwargs else attributes,
            logger_provider=(
                kwargs["logger_provider"]
                if logger_provider is None and "logger_provider" in kwargs
                else logger_provider
            ),
        )

    _logs.get_logger = get_logger


_patch_otel_get_logger()
