from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from api.app import create_app
from infrastructure.config import Settings

DEFAULT_OUTPUT: Path = Path(__file__).resolve().parents[1] / "web" / "openapi.json"
_HTTP_METHODS: frozenset[str] = frozenset(
    {"get", "post", "put", "patch", "delete", "options", "head", "trace"}
)


def _count_operations(schema: object) -> int:
    if not isinstance(schema, dict):
        return 0
    paths = schema.get("paths")
    if not isinstance(paths, dict):
        return 0
    total = 0
    for path_item in paths.values():
        if isinstance(path_item, dict):
            total += sum(1 for method in path_item if str(method).lower() in _HTTP_METHODS)
    return total


def render_openapi_json() -> str:
    """Формирует детерминированный JSON-снимок OpenAPI без обращений к БД и Redis."""
    app = create_app(settings=Settings(app_env="test"))
    schema = app.openapi()
    return json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export deterministic OpenAPI schema JSON.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    output_path: Path = args.output
    rendered = render_openapi_json()
    op_count = _count_operations(json.loads(rendered))

    if args.check:
        if not output_path.exists() or output_path.read_bytes() != rendered.encode("utf-8"):
            sys.stderr.write(
                f"ERROR: OpenAPI schema drift detected at {output_path}. "
                "Run scripts/export_openapi.py to regenerate.\n"
            )
            return 1
        sys.stdout.write(f"OK: {output_path} is up to date ({op_count} operations).\n")
        return 0

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(rendered)
    sys.stdout.write(f"Wrote {output_path} ({op_count} operations).\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
