"""Focused tests for Phase A central visual foundation (tsukina/ui/embeds.py)."""

from __future__ import annotations

import discord

from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_ERROR,
    CYBER_VOID_NEUTRAL,
    CYBER_VOID_PRIMARY,
    CYBER_VOID_SUCCESS,
    CYBER_VOID_WARNING,
    MAX_DESCRIPTION_LENGTH,
    MAX_EMBED_FIELDS,
    MAX_FIELD_NAME_LENGTH,
    MAX_FIELD_VALUE_LENGTH,
    MAX_TITLE_LENGTH,
    add_safe_field,
    cyber_embed,
    error_embed,
    info_embed,
    punishment_dm_embed,
    success_embed,
    truncate_description,
    truncate_field_name,
    truncate_field_value,
    truncate_text,
    truncate_title,
    warning_embed,
)


def test_palette_values() -> None:
    assert CYBER_VOID_PRIMARY.value == 0xA78BFA
    assert CYBER_VOID_ACCENT.value == 0x22D3EE
    assert CYBER_VOID_SUCCESS.value == 0x34D399
    assert CYBER_VOID_WARNING.value == 0xFBBF24
    assert CYBER_VOID_ERROR.value == 0xFB4565
    assert CYBER_VOID_NEUTRAL.value == 0x11111B


def test_embed_factories_and_backwards_compatibility() -> None:
    e1 = cyber_embed("Title")
    assert e1.title == "Title"
    assert e1.description == ""
    assert e1.color == CYBER_VOID_PRIMARY
    assert e1.footer.text == "TSUKINA"
    assert e1.timestamp is not None

    custom = discord.Color(0x123456)
    e2 = cyber_embed("Custom", "Desc", color=custom, footer=None, include_timestamp=False)
    assert e2.color == custom
    assert e2.footer.text is None
    assert e2.timestamp is None

    assert error_embed("Err", "Msg").color == CYBER_VOID_ERROR
    assert success_embed("Ok", "Msg").color == CYBER_VOID_SUCCESS
    assert warning_embed("Warn", "Msg").color == CYBER_VOID_WARNING
    assert info_embed("Info", "Msg").color == CYBER_VOID_ACCENT

    dm = punishment_dm_embed(
        punishment_type="timeout",
        server_name="Dev",
        violation_display="Spam",
        reason="Too fast",
        case_id=7,
        duration_seconds=60,
        duration_formatted="1m",
    )
    assert dm.color == CYBER_VOID_WARNING
    assert dm.footer.text == "TSUKINA • AUTOMATED MODERATION"


def test_truncation_and_field_limits() -> None:
    assert truncate_text(None, 10) == ""
    assert truncate_text("", 10) == ""
    assert truncate_text("hello", 10) == "hello"
    shortened = truncate_text("a" * 20, 10)
    assert len(shortened) == 10
    assert shortened.endswith("…")

    assert len(truncate_title("t" * 500)) == MAX_TITLE_LENGTH
    assert len(truncate_description("d" * 5000)) == MAX_DESCRIPTION_LENGTH
    assert len(truncate_field_name("n" * 500)) == MAX_FIELD_NAME_LENGTH
    assert len(truncate_field_value("v" * 2000)) == MAX_FIELD_VALUE_LENGTH
    assert truncate_field_name("") == "\u200b"
    assert truncate_field_value("") == "\u200b"

    embed = cyber_embed("Fields")
    for i in range(MAX_EMBED_FIELDS):
        assert add_safe_field(embed, f"F{i}", "V") is True
    assert add_safe_field(embed, "Overflow", "V") is False
    assert len(embed.fields) == MAX_EMBED_FIELDS
