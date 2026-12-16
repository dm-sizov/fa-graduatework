from __future__ import annotations

from typing import cast
from uuid import UUID

import pytest

from bot.callbacks import (
    MAX_CALLBACK_BYTES,
    CheckinAnswerCallback,
    CheckinSelectCallback,
    ConsentCallback,
    ConsentManageCallback,
    ConsultationConfirmCallback,
    EscalationAckCallback,
    FaqSelectCallback,
    MedNamesSettingCallback,
    MetricSelectCallback,
    ParsedCallback,
    QuietHoursPreset,
    QuietHoursPresetCallback,
    ReminderCallback,
    SettingsMenuCallback,
    SettingsMenuSection,
    SkipFollowupAction,
    SkipFollowupCallback,
    SkipReasonCallback,
    SkipReasonCode,
    TimezoneSelectCallback,
    encode_callback,
    parse_callback,
)
from domain.errors import ValidationError
from domain.ids import EscalationId, OccurrenceId

SAMPLE_HEX = "0123456789abcdef0123456789abcdef"
SAMPLE_OCC_ID = OccurrenceId(UUID(hex=SAMPLE_HEX))
SAMPLE_ESC_ID = EscalationId(UUID(hex=SAMPLE_HEX))


@pytest.mark.parametrize(
    ("callback", "expected_wire", "expected_bytes"),
    [
        (ReminderCallback(SAMPLE_OCC_ID, "taken"), f"r:{SAMPLE_HEX}:t", 36),
        (ReminderCallback(SAMPLE_OCC_ID, "skipped"), f"r:{SAMPLE_HEX}:s", 36),
        (ReminderCallback(SAMPLE_OCC_ID, "snoozed"), f"r:{SAMPLE_HEX}:z", 36),
        (ConsentCallback("rem"), "c:rem", 5),
        (ConsentCallback("doc"), "c:doc", 5),
        (ConsentCallback("ok"), "c:ok", 4),
        (ConsentCallback("no"), "c:no", 4),
        (CheckinAnswerCallback(0, 0), "q:0:0", 5),
        (CheckinAnswerCallback(12, 99), "q:12:99", 7),
        (CheckinSelectCallback(0), "cs:0", 4),
        (CheckinSelectCallback(99), "cs:99", 5),
        (MetricSelectCallback(0), "m:0", 3),
        (MetricSelectCallback(99), "m:99", 4),
        (FaqSelectCallback(7), "f:7", 3),
        (ConsultationConfirmCallback("open"), "k:open", 6),
        (ConsultationConfirmCallback("cancel"), "k:cancel", 8),
        (ConsentManageCallback("pause"), "p:pause", 7),
        (ConsentManageCallback("resume"), "p:resume", 8),
        (ConsentManageCallback("stop_ok"), "p:stop_ok", 9),
        (ConsentManageCallback("del_step2"), "p:del_step2", 11),
        (ConsentManageCallback("del_ok"), "p:del_ok", 8),
        (ConsentManageCallback("cancel"), "p:cancel", 8),
        (MedNamesSettingCallback(True), "s:med:1", 7),
        (MedNamesSettingCallback(False), "s:med:0", 7),
        (SettingsMenuCallback("qh"), "s:qh", 4),
        (SettingsMenuCallback("tz"), "s:tz", 4),
        (SettingsMenuCallback("back"), "s:back", 6),
        (QuietHoursPresetCallback("2208"), "s:q:2208", 8),
        (QuietHoursPresetCallback("2307"), "s:q:2307", 8),
        (QuietHoursPresetCallback("off"), "s:q:off", 7),
        (QuietHoursPresetCallback("cust"), "s:q:cust", 8),
        (TimezoneSelectCallback(0), "s:t:0", 5),
        (TimezoneSelectCallback(9), "s:t:9", 5),
        (SkipReasonCallback(SAMPLE_OCC_ID, "forgot"), f"sr:{SAMPLE_HEX}:f", 37),
        (SkipReasonCallback(SAMPLE_OCC_ID, "inconvenient_time"), f"sr:{SAMPLE_HEX}:t", 37),
        (SkipReasonCallback(SAMPLE_OCC_ID, "side_effect"), f"sr:{SAMPLE_HEX}:s", 37),
        (SkipReasonCallback(SAMPLE_OCC_ID, "out_of_stock"), f"sr:{SAMPLE_HEX}:m", 37),
        (SkipFollowupCallback(SAMPLE_OCC_ID, "checkin"), f"sf:{SAMPLE_HEX}:c", 37),
        (SkipFollowupCallback(SAMPLE_OCC_ID, "ask"), f"sf:{SAMPLE_HEX}:a", 37),
        (EscalationAckCallback(SAMPLE_ESC_ID), f"e:{SAMPLE_HEX}:a", 36),
    ],
)
def test_callback_round_trip_and_byte_budget(
    callback: ParsedCallback,
    expected_wire: str,
    expected_bytes: int,
) -> None:
    encoded = encode_callback(callback)
    assert encoded == expected_wire
    byte_len = len(encoded.encode("utf-8"))
    assert byte_len == expected_bytes
    assert byte_len <= MAX_CALLBACK_BYTES
    assert parse_callback(encoded) == callback


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "a" * 65,
        "я" * 33,  # 66 байт в UTF-8
        f"r:{SAMPLE_HEX.upper()}:t",
        f"r:{SAMPLE_HEX[:-1]}:t",
        f"r:{SAMPLE_HEX}0:t",
        f"r:{UUID(hex=SAMPLE_HEX)}:t",
        f"r:{SAMPLE_HEX}:x",
        f"r:{SAMPLE_HEX}:t:extra",
        f"e:{SAMPLE_HEX.upper()}:a",
        f"e:{SAMPLE_HEX}:x",
        "q:-1:0",
        "q:01:0",
        "q:0:01",
        "q:100:0",
        "cs:-1",
        "cs:01",
        "cs:100",
        "cs:0:1",
        "m:100",
        "m:01",
        "f:-2",
        "s:med:2",
        "s:other:1",
        "s:unknown",
        "s:q:bad",
        "s:q:2208:x",
        "s:t:-1",
        "s:t:01",
        "s:t:100",
        f"sr:{SAMPLE_HEX.upper()}:f",
        f"sr:{SAMPLE_HEX[:-1]}:f",
        f"sr:{SAMPLE_HEX}:x",
        f"sr:{SAMPLE_HEX}:f:extra",
        f"sf:{SAMPLE_HEX.upper()}:c",
        f"sf:{SAMPLE_HEX[:-1]}:c",
        f"sf:{SAMPLE_HEX}:x",
        f"sf:{SAMPLE_HEX}:c:extra",
        "c:unknown",
        "k:maybe",
        "p:pause:extra",
        "p:unknown",
        "x:1",
        " c:ok",
        "c:ok\n",
    ],
)
def test_parse_callback_rejects_invalid_inputs(raw: str) -> None:
    with pytest.raises(ValidationError):
        parse_callback(raw)


@pytest.mark.parametrize(
    "bad_callback",
    [
        CheckinAnswerCallback(-1, 0),
        CheckinAnswerCallback(0, 100),
        CheckinSelectCallback(-1),
        CheckinSelectCallback(100),
        MetricSelectCallback(-1),
        MetricSelectCallback(100),
        FaqSelectCallback(100),
        TimezoneSelectCallback(-1),
        TimezoneSelectCallback(100),
    ],
)
def test_encode_callback_rejects_out_of_range_indices(bad_callback: ParsedCallback) -> None:
    with pytest.raises(ValidationError):
        encode_callback(bad_callback)


def test_encode_callback_rejects_invalid_enum_literals() -> None:
    invalid_callbacks: tuple[ParsedCallback, ...] = (
        SettingsMenuCallback(cast(SettingsMenuSection, "other")),
        QuietHoursPresetCallback(cast(QuietHoursPreset, "9999")),
        SkipReasonCallback(SAMPLE_OCC_ID, cast(SkipReasonCode, "unknown")),
        SkipFollowupCallback(SAMPLE_OCC_ID, cast(SkipFollowupAction, "other")),
    )
    for bad in invalid_callbacks:
        with pytest.raises(ValidationError):
            encode_callback(bad)
