from __future__ import annotations

import ast
from pathlib import Path

DOMAIN_ROOT: Path = Path(__file__).resolve().parents[2] / "src" / "domain"

FORBIDDEN_MODULES: frozenset[str] = frozenset(
    {
        "sqlalchemy",
        "aiogram",
        "fastapi",
        "redis",
        "httpx",
        "structlog",
        "taskiq",
        "taskiq_redis",
        "asyncpg",
        "alembic",
        "uvicorn",
        "typer",
        "argon2",
        "urllib",
        "urllib3",
        "requests",
        "socket",
        "subprocess",
        "asyncio",
        "aiohttp",
        "sqlite3",
        "psycopg",
        "psycopg2",
        "logging",
        "os",
        "pathlib",
        "io",
        "shutil",
        "tempfile",
        "random",
        "openai",
        "anthropic",
        "yandex_cloud_ml_sdk",
        "infrastructure",
        "application",
        "bot",
        "api",
        "worker",
        "cli",
        "i18n",
        "src",
    }
)

PROTOCOL_ONLY_THIRD_PARTY: frozenset[str] = frozenset({"pydantic", "yaml"})

FORBIDDEN_CALL_NAMES: frozenset[str] = frozenset(
    {
        "now",
        "utcnow",
        "today",
        "time",
        "monotonic",
        "perf_counter",
        "uuid4",
        "uuid1",
        "open",
    }
)


def _check_source_purity(
    source_code: str,
    *,
    filename: str,
    allow_protocol_third_party: bool,
) -> list[str]:
    tree = ast.parse(source_code, filename=filename)
    violations: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                if top in FORBIDDEN_MODULES:
                    violations.append(f"{filename}:{node.lineno}: forbidden import '{alias.name}'")
                if not allow_protocol_third_party and top in PROTOCOL_ONLY_THIRD_PARTY:
                    violations.append(
                        f"{filename}:{node.lineno}: third-party import '{alias.name}' "
                        "is allowed only in src/domain/protocol/"
                    )
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            top = node.module.split(".", 1)[0]
            if top in FORBIDDEN_MODULES:
                violations.append(
                    f"{filename}:{node.lineno}: forbidden import from '{node.module}'"
                )
            if not allow_protocol_third_party and top in PROTOCOL_ONLY_THIRD_PARTY:
                violations.append(
                    f"{filename}:{node.lineno}: third-party import from '{node.module}' "
                    "is allowed only in src/domain/protocol/"
                )
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr in FORBIDDEN_CALL_NAMES:
                violations.append(f"{filename}:{node.lineno}: forbidden call '.{node.func.attr}()'")
            elif isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALL_NAMES:
                violations.append(f"{filename}:{node.lineno}: forbidden call '{node.func.id}()'")

    return violations


def test_domain_package_ast_purity() -> None:
    domain_files = sorted(DOMAIN_ROOT.rglob("*.py"))
    assert len(domain_files) >= 15, (
        f"Expected at least 15 Python files under {DOMAIN_ROOT}, found {len(domain_files)}"
    )

    all_violations: list[str] = []
    protocol_dir = DOMAIN_ROOT / "protocol"
    for path in domain_files:
        is_protocol = protocol_dir in path.parents
        source = path.read_text(encoding="utf-8")
        rel = path.relative_to(DOMAIN_ROOT.parents[1]).as_posix()
        all_violations.extend(
            _check_source_purity(
                source,
                filename=rel,
                allow_protocol_third_party=is_protocol,
            )
        )

    assert all_violations == [], "Domain purity violations:\n" + "\n".join(all_violations)


def test_purity_checker_catches_synthetic_violations() -> None:
    v_sql = _check_source_purity(
        "import sqlalchemy\n",
        filename="synthetic_sql.py",
        allow_protocol_third_party=False,
    )
    assert any("sqlalchemy" in v for v in v_sql)

    v_i18n = _check_source_purity(
        "from i18n import t\n",
        filename="synthetic_i18n.py",
        allow_protocol_third_party=False,
    )
    assert any("i18n" in v for v in v_i18n)

    v_now = _check_source_purity(
        "from datetime import datetime\nx = datetime.now()\n",
        filename="synthetic_now.py",
        allow_protocol_third_party=False,
    )
    assert any(".now()" in v for v in v_now)

    v_uuid = _check_source_purity(
        "from uuid import uuid4\nx = uuid4()\n",
        filename="synthetic_uuid.py",
        allow_protocol_third_party=False,
    )
    assert any("uuid4()" in v for v in v_uuid)

    v_pydantic_outside = _check_source_purity(
        "import pydantic\n",
        filename="synthetic_pydantic.py",
        allow_protocol_third_party=False,
    )
    assert any("pydantic" in v for v in v_pydantic_outside)
