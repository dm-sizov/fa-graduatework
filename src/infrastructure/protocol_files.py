from __future__ import annotations

from pathlib import Path

from domain.errors import ProtocolValidationError
from domain.protocol.loader import parse_protocol_yaml
from domain.protocol.schema import ProtocolSpec


def load_protocol_file(path: Path) -> ProtocolSpec:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProtocolValidationError(
            "Failed to read protocol YAML file.",
            details={"reason": str(exc)},
        ) from exc
    return parse_protocol_yaml(raw_text)


__all__ = ["load_protocol_file"]
