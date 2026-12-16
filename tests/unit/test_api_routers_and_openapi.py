from __future__ import annotations

import ast
import base64
import importlib.util
import json
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace, TracebackType
from typing import Protocol, cast
from uuid import uuid4

import httpx
import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from pydantic import ValidationError as PydanticValidationError

from api.app import create_app
from api.deps import get_current_doctor, require_csrf
from api.schemas.clinical import CreateDoctorConsultationRequest
from api.schemas.patients import QuietHoursSchema, UpdatePatientRequest
from application.auth import AuthStorePort, hash_token
from application.consultations.queries import get_consultation_detail, list_consultations
from application.pagination import (
    MAX_CURSOR_LEN,
    MAX_PAGE_LIMIT,
    decode_keyset_cursor,
    encode_keyset_cursor,
    validate_page_limit,
)
from application.ports import NullTaskDispatcher
from application.uow import UnitOfWorkFactory
from domain.errors import ValidationError
from domain.ids import ConsultationId, DoctorId, DoctorSessionId
from infrastructure.clock import MutableClock
from infrastructure.config import Settings
from infrastructure.db.models import Consultation, Doctor, DoctorAudit, DoctorSession
from infrastructure.storage import AttachmentStorage

PROJECT_ROOT = Path(__file__).resolve().parents[2]
API_ROUTERS_DIR = PROJECT_ROOT / "src" / "api" / "routers"
APPLICATION_DIR = PROJECT_ROOT / "src" / "application"
EXPORT_SCRIPT_PATH = PROJECT_ROOT / "scripts" / "export_openapi.py"
OPENAPI_SNAPSHOT = PROJECT_ROOT / "web" / "openapi.json"
MAX_ROUTER_FUNCTION_LINES = 25


class _ExportOpenApiModule(Protocol):
    def render_openapi_json(self) -> str: ...
    def main(self, argv: Sequence[str] | None = None) -> int: ...


def _load_export_openapi_module() -> _ExportOpenApiModule:
    spec = importlib.util.spec_from_file_location("export_openapi_script", EXPORT_SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return cast(_ExportOpenApiModule, module)


_HTTP_METHODS: frozenset[str] = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_MUTATING_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})

EXPECTED_OPERATIONS: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/v1/health/live"),
        ("GET", "/api/v1/health/ready"),
        ("POST", "/api/v1/auth/login"),
        ("POST", "/api/v1/auth/logout"),
        ("GET", "/api/v1/auth/me"),
        ("PATCH", "/api/v1/doctor/settings"),
        ("POST", "/api/v1/doctor/telegram-bind-token"),
        ("GET", "/api/v1/protocols"),
        ("GET", "/api/v1/protocols/{id}"),
        ("GET", "/api/v1/patients"),
        ("POST", "/api/v1/patients"),
        ("GET", "/api/v1/patients/{id}"),
        ("PATCH", "/api/v1/patients/{id}"),
        ("POST", "/api/v1/patients/{id}/invites"),
        ("POST", "/api/v1/patients/{id}/plan/versions"),
        ("GET", "/api/v1/patients/{id}/plan/versions"),
        ("POST", "/api/v1/patients/{id}/plan/pause"),
        ("POST", "/api/v1/patients/{id}/plan/complete"),
        ("POST", "/api/v1/patients/{id}/consultations"),
        ("GET", "/api/v1/patients/{id}/triage"),
        ("GET", "/api/v1/patients/{id}/metrics"),
        ("GET", "/api/v1/consultations"),
        ("GET", "/api/v1/consultations/{id}"),
        ("POST", "/api/v1/consultations/{id}/messages"),
        ("POST", "/api/v1/consultations/{id}/close"),
        ("GET", "/api/v1/consultations/{id}/attachments/{att_id}"),
        ("GET", "/api/v1/escalations"),
        ("POST", "/api/v1/escalations/{id}/ack"),
        ("POST", "/api/v1/escalations/{id}/close"),
        ("GET", "/api/v1/metrics/overview"),
        ("GET", "/api/v1/metrics/export.csv"),
        ("POST", "/api/v1/consultations/{id}/llm-draft"),
        ("POST", "/api/v1/patients/{id}/llm-summary"),
        ("GET", "/api/v1/llm-artifacts/{artifact_id}"),
    }
)


class _StubAuthStore:
    async def ping(self) -> bool:
        return True

    async def increment_window(self, key: str, *, window_seconds: int) -> int:
        del key, window_seconds
        return 1

    async def set_ephemeral(self, key: str, value: str, *, ttl_seconds: int) -> None:
        del key, value, ttl_seconds

    async def pop_ephemeral(self, key: str) -> str | None:
        del key
        return None

    async def aclose(self) -> None:
        return None


class _FakeExecuteResult:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def first(self) -> object:
        return self._rows[0] if self._rows else None

    def all(self) -> list[object]:
        return list(self._rows)


class _QueuedSession:
    def __init__(
        self,
        *,
        execute_batches: list[list[object]] | None = None,
        scalar_values: list[object] | None = None,
    ) -> None:
        self._execute_batches = list(execute_batches) if execute_batches is not None else []
        self._scalar_values = list(scalar_values) if scalar_values is not None else []
        self.added: list[object] = []

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def execute(self, stmt: object) -> _FakeExecuteResult:
        del stmt
        rows = self._execute_batches.pop(0) if self._execute_batches else []
        return _FakeExecuteResult(rows)

    async def scalar(self, stmt: object) -> object:
        del stmt
        return self._scalar_values.pop(0) if self._scalar_values else None

    async def commit(self) -> None:
        return None


class _FakeUoW:
    def __init__(self, session: _QueuedSession) -> None:
        self.session = session

    async def __aenter__(self) -> _FakeUoW:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        del exc_type, exc, tb

    async def commit(self) -> None:
        await self.session.commit()


class _FakeUoWFactory:
    def __init__(self, sessions: list[_QueuedSession]) -> None:
        self._sessions = sessions
        self._index = 0

    def __call__(self) -> _FakeUoW:
        idx = min(self._index, len(self._sessions) - 1)
        self._index += 1
        return _FakeUoW(self._sessions[idx])


def _make_uow_factory(sessions: list[_QueuedSession]) -> UnitOfWorkFactory:
    return cast(UnitOfWorkFactory, _FakeUoWFactory(sessions))


def _collect_imports(source: str, filename: str) -> list[tuple[int, str]]:
    tree = ast.parse(source, filename=filename)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            found.append((node.lineno, node.module))
    return found


class _RouteWithDependant(Protocol):
    path: str
    methods: set[str] | None
    dependant: Dependant


def _iter_api_routes(routes: Sequence[object]) -> list[_RouteWithDependant]:
    found: list[_RouteWithDependant] = []
    for route in routes:
        if isinstance(route, APIRoute):
            found.append(cast(_RouteWithDependant, route))
            continue
        contexts_fn = getattr(route, "effective_route_contexts", None)
        if callable(contexts_fn):
            contexts = cast(Iterable[object], contexts_fn())
            for ctx in contexts:
                if isinstance(getattr(ctx, "dependant", None), Dependant):
                    found.append(cast(_RouteWithDependant, ctx))
    return found


def _collect_dep_callables(dependant: Dependant) -> set[Callable[..., object]]:
    found: set[Callable[..., object]] = set()
    if dependant.call is not None:
        found.add(dependant.call)
    for sub in dependant.dependencies:
        found.update(_collect_dep_callables(sub))
    return found


def _make_auth_pair(
    *,
    now: datetime,
    raw_token: str,
    csrf_token: str,
    llm_enabled: bool = False,
) -> tuple[DoctorSession, Doctor]:
    doctor = Doctor(
        id=uuid4(),
        name="Врач Беляева Н.И.",
        email="doc@example.test",
        password_hash="$argon2id$stub",
        telegram_chat_id=None,
        llm_enabled=llm_enabled,
        is_active=True,
        created_at=now,
    )
    session = DoctorSession(
        id=DoctorSessionId(uuid4()),
        doctor_id=doctor.id,
        token_hash=hash_token(raw_token),
        csrf_token=csrf_token,
        expires_at=now + timedelta(hours=24),
        revoked_at=None,
        created_at=now,
    )
    return session, doctor


def test_all_10_routers_ast_max_25_lines_and_zero_sqlalchemy() -> None:
    router_files = sorted(API_ROUTERS_DIR.glob("*.py"))
    assert len(router_files) == 11

    line_violations: list[str] = []
    router_import_violations: list[str] = []
    for path in router_files:
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node.end_lineno is not None
                line_count = node.end_lineno - node.lineno + 1
                if line_count > MAX_ROUTER_FUNCTION_LINES:
                    line_violations.append(
                        f"{rel}:{node.lineno} {node.name} has {line_count} lines "
                        f"(max {MAX_ROUTER_FUNCTION_LINES})"
                    )
        for lineno, mod in _collect_imports(source, rel):
            top = mod.split(".", 1)[0]
            if (
                top == "sqlalchemy"
                or mod == "infrastructure.db"
                or mod.startswith("infrastructure.db.")
            ):
                router_import_violations.append(f"{rel}:{lineno}: forbidden import '{mod}'")

    assert line_violations == [], "\n".join(line_violations)
    assert router_import_violations == [], "\n".join(router_import_violations)

    app_violations: list[str] = []
    for path in sorted(APPLICATION_DIR.rglob("*.py")):
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        for lineno, mod in _collect_imports(source, rel):
            top = mod.split(".", 1)[0]
            if top in {"api", "fastapi", "bot", "worker", "aiogram"}:
                app_violations.append(f"{rel}:{lineno}: forbidden import '{mod}'")
    assert app_violations == [], "\n".join(app_violations)


def test_openapi_exact_34_operations_and_deterministic_export(tmp_path: Path) -> None:
    app = create_app(settings=Settings(app_env="test"))
    schema = app.openapi()
    paths = schema.get("paths")
    assert isinstance(paths, dict)

    actual_ops: set[tuple[str, str]] = set()
    for path_str, path_item in paths.items():
        assert isinstance(path_item, dict)
        for method_name in path_item:
            upper = str(method_name).upper()
            if upper in _HTTP_METHODS:
                actual_ops.add((upper, str(path_str)))

    assert len(actual_ops) == 34
    assert actual_ops == EXPECTED_OPERATIONS

    cons_get = paths["/api/v1/consultations"]["get"]
    cons_params = {p["name"] for p in cons_get.get("parameters", []) if isinstance(p, dict)}
    assert "patient_id" in cons_params

    exporter = _load_export_openapi_module()
    first_render = exporter.render_openapi_json()
    second_render = exporter.render_openapi_json()
    assert first_render == second_render
    assert "\r\n" not in first_render
    parsed = json.loads(first_render)
    assert isinstance(parsed, dict)
    assert OPENAPI_SNAPSHOT.exists()
    assert OPENAPI_SNAPSHOT.read_bytes() == first_render.encode("utf-8")

    assert exporter.main(["--check", "--output", str(OPENAPI_SNAPSHOT)]) == 0
    missing = tmp_path / "missing.json"
    assert exporter.main(["--check", "--output", str(missing)]) == 1
    drifted = tmp_path / "drifted.json"
    drifted.write_text('{"drifted": true}\n', encoding="utf-8")
    assert exporter.main(["--check", "--output", str(drifted)]) == 1


def test_csrf_and_auth_dependencies_on_every_route() -> None:
    app = create_app(settings=Settings(app_env="test"))
    unprotected = {
        ("GET", "/api/v1/health/live"),
        ("GET", "/api/v1/health/ready"),
        ("POST", "/api/v1/auth/login"),
    }

    protected_count = 0
    csrf_count = 0
    for route in _iter_api_routes(app.routes):
        if not route.path.startswith("/api/v1/"):
            continue
        deps = _collect_dep_callables(route.dependant)
        for method in sorted(route.methods or ()):
            if method not in _HTTP_METHODS:
                continue
            key = (method, route.path)
            if key not in unprotected:
                assert get_current_doctor in deps, f"Missing get_current_doctor on {key}"
                protected_count += 1
            if method in _MUTATING_METHODS and key != ("POST", "/api/v1/auth/login"):
                assert require_csrf in deps, f"Missing require_csrf on {key}"
                csrf_count += 1

    assert protected_count == 31
    assert csrf_count == 16


def test_keyset_cursor_roundtrip_and_invalid_edge_cases() -> None:
    tz_msk = timezone(timedelta(hours=3))
    original_dt = datetime(2026, 12, 12, 15, 30, 45, 123456, tzinfo=tz_msk)
    item_id = uuid4()

    encoded = encode_keyset_cursor(original_dt, item_id)
    assert "=" not in encoded
    decoded = decode_keyset_cursor(encoded)
    assert decoded.id == item_id
    assert decoded.created_at == original_dt.astimezone(UTC)
    assert decoded.created_at.tzinfo == UTC

    assert validate_page_limit(1) == 1
    assert validate_page_limit(MAX_PAGE_LIMIT) == MAX_PAGE_LIMIT
    for bad_limit in (0, -5, MAX_PAGE_LIMIT + 1, True, False):
        with pytest.raises(ValidationError):
            validate_page_limit(bad_limit)

    with pytest.raises(ValidationError):
        encode_keyset_cursor(datetime(2026, 12, 12, 12, 0), item_id)

    def _b64(payload: object) -> str:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    bad_cursors = [
        "",
        "кириллица",
        "not!valid!base64***",
        "a" * (MAX_CURSOR_LEN + 1),
        _b64(["not", "a", "dict"]),
        _b64({"i": str(item_id), "t": original_dt.isoformat(), "extra": 1}),
        _b64({"i": str(item_id)}),
        _b64({"i": str(item_id), "t": "2026-12-12T12:00:00"}),
        _b64({"i": str(item_id), "t": "9999-12-31T23:59:59-10:00"}),
        _b64({"i": str(item_id), "t": "0001-01-01T00:00:00+10:00"}),
        _b64({"i": "not-a-uuid", "t": original_dt.isoformat()}),
        _b64({"i": 123, "t": original_dt.isoformat()}),
        encoded + "=",
    ]
    for raw_bad in bad_cursors:
        with pytest.raises(ValidationError) as exc_info:
            decode_keyset_cursor(raw_bad)
        assert exc_info.value.code == "INVALID_CURSOR", f"Unexpected code for {raw_bad!r}"


async def test_llm_endpoints_return_409_when_globally_or_doctor_disabled(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    clock = MutableClock(now)
    raw_token = "unit-session-token"
    csrf_token = "unit-csrf-token"
    auth_store: AuthStorePort = _StubAuthStore()

    auth_pair_off = _make_auth_pair(
        now=now, raw_token=raw_token, csrf_token=csrf_token, llm_enabled=True
    )
    uow_global_off = _make_uow_factory(
        [
            _QueuedSession(execute_batches=[[auth_pair_off]]),
            _QueuedSession(execute_batches=[[auth_pair_off]]),
        ]
    )
    app_global_off = create_app(
        settings=Settings(app_env="test", uploads_dir=tmp_path, llm_enabled=False),
        uow_factory=uow_global_off,
        clock=clock,
        auth_store=auth_store,
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
    )

    transport = httpx.ASGITransport(app=app_global_off)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        client.cookies.set("adh_session", raw_token)
        headers = {"X-CSRF-Token": csrf_token}
        r_draft = await client.post(f"/api/v1/consultations/{uuid4()}/llm-draft", headers=headers)
        r_sum = await client.post(f"/api/v1/patients/{uuid4()}/llm-summary", headers=headers)

    assert r_draft.status_code == 409
    assert r_draft.json()["error"]["code"] == "FEATURE_DISABLED"
    assert r_sum.status_code == 409
    assert r_sum.json()["error"]["code"] == "FEATURE_DISABLED"

    auth_pair_doc_off = _make_auth_pair(
        now=now, raw_token=raw_token, csrf_token=csrf_token, llm_enabled=False
    )
    uow_doc_off = _make_uow_factory(
        [
            _QueuedSession(execute_batches=[[auth_pair_doc_off]]),
            _QueuedSession(scalar_values=[False]),
            _QueuedSession(execute_batches=[[auth_pair_doc_off]]),
            _QueuedSession(scalar_values=[False]),
        ]
    )
    app_doc_off = create_app(
        settings=Settings(app_env="test", uploads_dir=tmp_path, llm_enabled=True),
        uow_factory=uow_doc_off,
        clock=clock,
        auth_store=auth_store,
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
    )

    transport_doc = httpx.ASGITransport(app=app_doc_off)
    async with httpx.AsyncClient(transport=transport_doc, base_url="http://test") as client:
        client.cookies.set("adh_session", raw_token)
        headers = {"X-CSRF-Token": csrf_token}
        r_draft2 = await client.post(f"/api/v1/consultations/{uuid4()}/llm-draft", headers=headers)
        r_sum2 = await client.post(f"/api/v1/patients/{uuid4()}/llm-summary", headers=headers)

    assert r_draft2.status_code == 409
    assert r_draft2.json()["error"]["code"] == "FEATURE_DISABLED"
    assert r_sum2.status_code == 409
    assert r_sum2.json()["error"]["code"] == "FEATURE_DISABLED"


async def test_llm_endpoints_return_409_consent_required_for_withdrawn_patient(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    clock = MutableClock(now)
    raw_token = "consent-session-token"
    csrf_token = "consent-csrf-token"
    auth_pair = _make_auth_pair(
        now=now, raw_token=raw_token, csrf_token=csrf_token, llm_enabled=True
    )
    cons_id = uuid4()
    pat_id = uuid4()
    pseudo_id = uuid4()

    uow = _make_uow_factory(
        [
            _QueuedSession(execute_batches=[[auth_pair]]),
            _QueuedSession(
                scalar_values=[True],
                execute_batches=[[(cons_id, "open", pat_id, pseudo_id, "withdrawn", None)]],
            ),
            _QueuedSession(execute_batches=[[auth_pair]]),
            _QueuedSession(
                scalar_values=[True],
                execute_batches=[[(pat_id, pseudo_id, "withdrawn", None)]],
            ),
        ]
    )
    app = create_app(
        settings=Settings(app_env="test", uploads_dir=tmp_path, llm_enabled=True),
        uow_factory=uow,
        clock=clock,
        auth_store=_StubAuthStore(),
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        client.cookies.set("adh_session", raw_token)
        headers = {"X-CSRF-Token": csrf_token}
        r_draft = await client.post(f"/api/v1/consultations/{cons_id}/llm-draft", headers=headers)
        r_sum = await client.post(f"/api/v1/patients/{pat_id}/llm-summary", headers=headers)

    assert r_draft.status_code == 409
    assert r_draft.json()["error"]["code"] == "CONSENT_REQUIRED"
    assert r_sum.status_code == 409
    assert r_sum.json()["error"]["code"] == "CONSENT_REQUIRED"


async def test_metrics_csv_headers_content_type_and_zero_pii(tmp_path: Path) -> None:
    now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    clock = MutableClock(now)
    raw_token = "csv-session-token"
    csrf_token = "csv-csrf-token"
    auth_pair = _make_auth_pair(now=now, raw_token=raw_token, csrf_token=csrf_token)

    patient_id = uuid4()
    patient_pseudo_id = uuid4()
    secret_display_name = "Секретное Имя Пациента"
    secret_telegram_id = "987654321"

    uow = _make_uow_factory(
        [
            _QueuedSession(execute_batches=[[auth_pair]]),
            _QueuedSession(
                execute_batches=[
                    [(patient_id, patient_pseudo_id, "active")],
                    [],
                    [],
                    [],
                    [],
                ]
            ),
        ]
    )
    app = create_app(
        settings=Settings(app_env="test", uploads_dir=tmp_path),
        uow_factory=uow,
        clock=clock,
        auth_store=_StubAuthStore(),
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        client.cookies.set("adh_session", raw_token)
        resp = await client.get("/api/v1/metrics/export.csv?days=30")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv; charset=utf-8")
    assert resp.headers["content-disposition"] == 'attachment; filename="adherence_metrics.csv"'
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["cache-control"] == "private, no-store"

    csv_body = resp.text
    first_line = csv_body.splitlines()[0]
    assert first_line.startswith("patient_pseudo_id,patient_status,period_days,")
    assert str(patient_pseudo_id) in csv_body
    assert secret_display_name not in csv_body
    assert secret_telegram_id not in csv_body
    assert "display_name" not in csv_body
    assert "telegram_user_id" not in csv_body


def test_schema_validators_quiet_hours_update_patient_and_doctor_consult() -> None:
    # QuietHoursSchema rejects start == end
    with pytest.raises(PydanticValidationError):
        QuietHoursSchema(start="22:00", end="22:00")
    qh = QuietHoursSchema(start="22:00", end="08:00")
    assert qh.start == "22:00"

    with pytest.raises(PydanticValidationError):
        UpdatePatientRequest()
    with pytest.raises(PydanticValidationError):
        UpdatePatientRequest(display_name="   ")
    with pytest.raises(PydanticValidationError):
        UpdatePatientRequest(display_name=None)
    with pytest.raises(PydanticValidationError):
        UpdatePatientRequest(timezone=None)
    with pytest.raises(PydanticValidationError):
        UpdatePatientRequest(timezone="Mars/Phobos")
    with pytest.raises(PydanticValidationError):
        UpdatePatientRequest.model_validate({"display_name": "Роман", "extra_field": 1})

    clear_qh = UpdatePatientRequest(quiet_hours=None)
    assert "quiet_hours" in clear_qh.model_fields_set
    assert clear_qh.quiet_hours is None

    valid_upd = UpdatePatientRequest(display_name="Роман Крылов", timezone="Asia/Omsk")
    assert valid_upd.timezone == "Asia/Omsk"

    with pytest.raises(PydanticValidationError):
        CreateDoctorConsultationRequest(body="   ")
    assert CreateDoctorConsultationRequest(body=None).body is None
    assert CreateDoctorConsultationRequest(body="Здравствуйте").body == "Здравствуйте"


async def test_patch_patient_rejects_invalid_payload_with_422(tmp_path: Path) -> None:
    now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    raw_token = "patch-val-session"
    csrf_token = "patch-val-csrf"
    auth_pair = _make_auth_pair(now=now, raw_token=raw_token, csrf_token=csrf_token)
    uow = _make_uow_factory([_QueuedSession(execute_batches=[[auth_pair]])])
    app = create_app(
        settings=Settings(app_env="test", uploads_dir=tmp_path),
        uow_factory=uow,
        clock=MutableClock(now),
        auth_store=_StubAuthStore(),
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        client.cookies.set("adh_session", raw_token)
        resp = await client.patch(
            f"/api/v1/patients/{uuid4()}",
            json={"quiet_hours": {"start": "22:00", "end": "22:00"}},
            headers={"X-CSRF-Token": csrf_token},
        )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_def029_def043_consultations_open_filter_and_poll_skips_audit(
    tmp_path: Path,
) -> None:

    now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    clock = MutableClock(now)
    doc_id = DoctorId(uuid4())
    cons_id = ConsultationId(uuid4())
    cons_row = Consultation(
        id=cons_id,
        patient_id=uuid4(),
        doctor_id=doc_id,
        status="queued",
        source="button",
        created_at=now,
    )

    seen_sql: list[str] = []

    class _ConsSession:
        def __init__(self, *, rows: list[object]) -> None:
            self._rows = rows
            self.added: list[object] = []
            self.committed = False

        async def execute(self, stmt: object) -> _FakeExecuteResult:
            seen_sql.append(str(stmt))
            return _FakeExecuteResult(self._rows)

        async def scalars(self, stmt: object) -> SimpleNamespace:
            seen_sql.append(str(stmt))
            return SimpleNamespace(all=lambda: [])

        async def scalar(self, stmt: object) -> object:
            seen_sql.append(str(stmt))
            return None

        def add(self, obj: object) -> None:
            self.added.append(obj)

        async def commit(self) -> None:
            self.committed = True

    class _ConsUoW:
        def __init__(self, session: _ConsSession) -> None:
            self.session = session

        async def __aenter__(self) -> _ConsUoW:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def commit(self) -> None:
            await self.session.commit()

    # 1. status="open" translates to consultation.status != 'closed'
    list_sess = _ConsSession(rows=[(cons_row, "Иванов И.")])
    page = await list_consultations(
        cast(UnitOfWorkFactory, lambda: _ConsUoW(list_sess)),
        doctor_id=doc_id,
        status="open",
    )
    assert len(page.items) == 1
    assert "consultation.status !=" in seen_sql[-1]

    # 2. poll=True skips DoctorAudit(view_consultation) and commit
    poll_sess = _ConsSession(rows=[(cons_row, "Иванов И.")])
    await get_consultation_detail(
        cast(UnitOfWorkFactory, lambda: _ConsUoW(poll_sess)),
        clock,
        doctor_id=doc_id,
        consultation_id=cons_id,
        poll=True,
    )
    assert poll_sess.added == []
    assert poll_sess.committed is False

    # 3. poll=False writes DoctorAudit(view_consultation)
    view_sess = _ConsSession(rows=[(cons_row, "Иванов И.")])
    await get_consultation_detail(
        cast(UnitOfWorkFactory, lambda: _ConsUoW(view_sess)),
        clock,
        doctor_id=doc_id,
        consultation_id=cons_id,
        poll=False,
    )
    assert len(view_sess.added) == 1
    assert isinstance(view_sess.added[0], DoctorAudit)
    assert view_sess.added[0].action == "view_consultation"
    assert view_sess.committed is True

    # 4. Router accepts status=open and poll=true
    raw_token = "cons-open-poll-token"
    csrf_token = "cons-open-poll-csrf"
    auth_pair = _make_auth_pair(now=now, raw_token=raw_token, csrf_token=csrf_token)
    uow = _make_uow_factory(
        [
            _QueuedSession(execute_batches=[[auth_pair]]),
            _QueuedSession(execute_batches=[[(cons_row, "Иванов И.")]]),
        ]
    )
    app = create_app(
        settings=Settings(app_env="test", uploads_dir=tmp_path),
        uow_factory=uow,
        clock=clock,
        auth_store=_StubAuthStore(),
        storage=AttachmentStorage(tmp_path),
        dispatcher=NullTaskDispatcher(),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        client.cookies.set("adh_session", raw_token)
        resp = await client.get("/api/v1/consultations?status=open")
    assert resp.status_code == 200
    assert len(resp.json()["items"]) == 1
