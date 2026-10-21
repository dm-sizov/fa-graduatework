from __future__ import annotations

from collections.abc import Hashable, Mapping

import pydantic
import yaml

from domain.errors import ProtocolValidationError
from domain.protocol.schema import ProtocolSpec


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """Подкласс YAML SafeLoader, запрещающий слияние (<<) и дубликаты ключей."""

    def construct_mapping(
        self,
        node: yaml.MappingNode,
        deep: bool = False,
    ) -> dict[Hashable, object]:
        mapping: dict[Hashable, object] = {}
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    "YAML merge keys are not allowed",
                    key_node.start_mark,
                )
            key: object = self.construct_object(key_node, deep=deep)
            if not isinstance(key, Hashable):
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    "found unhashable key",
                    key_node.start_mark,
                )
            if key in mapping:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"found duplicate key {key!r}",
                    key_node.start_mark,
                )
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def _safe_load_unique(raw_text: str) -> object:
    loader = _UniqueKeySafeLoader(raw_text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def parse_protocol_dict(data: Mapping[str, object]) -> ProtocolSpec:
    if not isinstance(data, Mapping):
        raise ProtocolValidationError("Protocol payload must be a mapping.")
    try:
        return ProtocolSpec.model_validate(data)
    except pydantic.ValidationError as exc:
        raise ProtocolValidationError(
            "Protocol schema validation failed.",
            details={"errors": [e["msg"] for e in exc.errors()]},
        ) from exc


def parse_protocol_yaml(raw_text: str) -> ProtocolSpec:
    if not raw_text.strip():
        raise ProtocolValidationError("Protocol YAML text must not be empty.")
    try:
        parsed = _safe_load_unique(raw_text)
    except (yaml.YAMLError, RecursionError, ValueError) as exc:
        raise ProtocolValidationError(
            "Failed to parse protocol YAML.",
            details={"reason": str(exc)},
        ) from exc

    if not isinstance(parsed, dict):
        raise ProtocolValidationError("Protocol YAML root must be a mapping.")

    typed_mapping: dict[str, object] = {}
    for key, value in parsed.items():
        if not isinstance(key, str):
            raise ProtocolValidationError(
                "Protocol YAML mapping keys must be strings.",
                details={"key_type": type(key).__name__},
            )
        typed_mapping[key] = value

    return parse_protocol_dict(typed_mapping)


__all__ = [
    "parse_protocol_dict",
    "parse_protocol_yaml",
]
