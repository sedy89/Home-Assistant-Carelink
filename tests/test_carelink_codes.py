"""CareLink faultId mapping used by Home Assistant and Nightscout."""
from __future__ import annotations

from pathlib import Path

from custom_components.carelink.const import CARELINK_CODE_MAP, carelink_message_id

_COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "carelink"


def test_shipped_labels_are_unchanged():
    assert CARELINK_CODE_MAP[817] == "BC_SID_SG_APPROACH_HIGH_LIMIT_CHECK_BG"
    assert CARELINK_CODE_MAP[820] == "BC_MESSAGE_BASAL_STARTED"
    assert CARELINK_CODE_MAP[798] == "BC_SID_IF_NEW_SENSR_SELCT_START_NEW_ELSE_REWIND"
    assert CARELINK_CODE_MAP[781] == "BC_SID_MOVE_AWAY_FROM_ELECTR_DEVICES"
    assert CARELINK_CODE_MAP[802] == "BC_SID_LOW_SD_CHECK_BG"
    assert CARELINK_CODE_MAP[105] == "BC_MESSAGE_TIME_REMAINING_CHANGE_RESERVOIR"


def test_observed_unmapped_alerts_have_source_backed_names():
    expired = "BC_SID_SENSOR_EXPIRED_CHANGE_SENSOR"
    bg_required = "BC_MESSAGE_BG_REQUIRED"
    assert carelink_message_id(794) == expired
    assert carelink_message_id("794") == expired
    assert carelink_message_id("0794") == expired
    assert carelink_message_id(829) == bg_required
    assert carelink_message_id(830) == bg_required
    assert carelink_message_id("831") == bg_required
    assert carelink_message_id(" 831 ") == bg_required


def test_aliases_share_the_published_sentence():
    assert carelink_message_id(777) == carelink_message_id(778) == "BC_SID_CHANGE_SENSOR"
    assert carelink_message_id(810) == carelink_message_id(811)
    assert carelink_message_id(823) == carelink_message_id(824)
    assert carelink_message_id(11) == carelink_message_id("073")
    assert carelink_message_id(106) == CARELINK_CODE_MAP[105]
    assert carelink_message_id(8) == "BC_MESSAGE_NO_DELIVERY_AFTER_ESTIMATE"
    assert carelink_message_id(806) == "BC_MESSAGE_BASAL_DELIVERY_RESUMED_QUIET"
    assert carelink_message_id(808) == "BC_MESSAGE_BASAL_RESUMED_MAX_SUSPEND_REACHED"


def test_unmapped_codes_keep_the_raw_id_and_do_not_mutate_the_map():
    before = dict(CARELINK_CODE_MAP)
    assert carelink_message_id(789) == "UNKNOWN_789"
    assert carelink_message_id("900") == "UNKNOWN_900"
    assert carelink_message_id(None) == "UNKNOWN"
    assert carelink_message_id("") == "UNKNOWN"
    assert carelink_message_id("   ") == "UNKNOWN"
    assert carelink_message_id(True) == "UNKNOWN"
    assert carelink_message_id("alert.sg.threshold.low") == "alert.sg.threshold.low"
    assert CARELINK_CODE_MAP == before
    assert 789 not in CARELINK_CODE_MAP
    assert 900 not in CARELINK_CODE_MAP


def test_home_assistant_and_nightscout_share_the_lookup():
    init_src = (_COMPONENT / "__init__.py").read_text()
    uploader_src = (_COMPONENT / "nightscout_uploader.py").read_text()
    assert "carelink_message_id(" in init_src
    assert "carelink_message_id(" in uploader_src
    assert "CARELINK_CODE_MAP.setdefault" not in init_src
    assert "CARELINK_CODE_MAP.setdefault" not in uploader_src
