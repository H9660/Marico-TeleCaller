"""Telephony service (M13): consent, do-not-call, the per-call token and status dedupe.
The provider is FakeTelephonyClient; nothing is dialled."""

import pytest
from pydantic import SecretStr

from app.campaigns import service as campaigns
from app.campaigns.models import CallJob
from app.core.errors import AppError
from app.telephony import service as telephony
from app.telephony.client import FakeTelephonyClient
from app.telephony.models import TelephonyCall
from tests.campaigns.conftest import at

pytestmark = pytest.mark.db
TEST_PHONE = "+910000000001"  # not a real number


def phone_settings(base, **overrides):
    values = dict(
        telephony_provider="exotel",
        exotel_api_key=SecretStr("key"),
        exotel_api_token=SecretStr("token"),
        exotel_account_sid="acct",
        exotel_caller_id="08000000000",
        public_base_url="https://demo.example.org/",
        phone_test_numbers={"R002": SecretStr(TEST_PHONE), "R001": SecretStr(TEST_PHONE)},
    )
    values.update(overrides)
    return base.model_copy(update=values)


def test_a_consented_retailer_is_called_with_per_call_urls(db_session, test_settings):
    settings, client, clock = phone_settings(test_settings), FakeTelephonyClient(), at(18)
    call = telephony.place_call(db_session, clock, settings, client, "R002")

    (placed,) = client.placed
    assert (placed.to_number, placed.caller_id) == (TEST_PHONE, "08000000000")
    prefix = f"wss://demo.example.org/telephony/exotel/stream/{call.session_id}/"
    assert placed.stream_url.startswith(prefix) and placed.stream_url.endswith("?sample-rate=8000")
    token = placed.stream_url.removeprefix(prefix).split("?")[0]
    assert placed.status_callback == (
        f"https://demo.example.org/telephony/exotel/status/{call.session_id}/{token}"
    )
    row = db_session.get(TelephonyCall, call.session_id)
    assert row.call_sid == call.call_sid and row.token_hash != token and len(token) >= 32
    live = campaigns.get_session(db_session, call.session_id)
    assert live.status == "ACTIVE" and live.retailer_id == "R002"
    job = (
        db_session.query(CallJob)
        .filter(CallJob.retailer_id == "R002")
        .order_by(CallJob.created_at.desc())
        .first()
    )
    assert job.note == "PHONE_CALL"


def test_do_not_call_is_never_dialled_even_with_a_test_number(db_session, test_settings):
    client = FakeTelephonyClient()
    with pytest.raises(AppError) as exc:
        telephony.place_call(db_session, at(18), phone_settings(test_settings), client, "R001")
    assert exc.value.code == "DO_NOT_CALL" and client.placed == []


def test_a_retailer_without_a_consenting_number_is_never_dialled(db_session, test_settings):
    client = FakeTelephonyClient()
    with pytest.raises(AppError) as exc:
        telephony.place_call(db_session, at(18), phone_settings(test_settings), client, "R003")
    assert exc.value.code == "NOT_A_TEST_NUMBER" and exc.value.http_status == 403
    assert client.placed == []


@pytest.mark.parametrize(
    "overrides",
    [{"exotel_caller_id": None}, {"public_base_url": None}, {"exotel_api_token": None}],
)
def test_phone_calls_need_the_whole_configuration(db_session, test_settings, overrides):
    with pytest.raises(AppError) as exc:
        telephony.place_call(
            db_session,
            at(18),
            phone_settings(test_settings, **overrides),
            FakeTelephonyClient(),
            "R002",
        )
    assert exc.value.code == "TELEPHONY_NOT_CONFIGURED"


def test_a_plain_http_public_address_is_refused(db_session, test_settings):
    settings = phone_settings(test_settings, public_base_url="http://demo.example.org")
    with pytest.raises(AppError) as exc:
        telephony.place_call(db_session, at(18), settings, FakeTelephonyClient(), "R002")
    assert exc.value.code == "TELEPHONY_NOT_CONFIGURED"


def test_only_the_issued_token_opens_the_call(db_session, test_settings):
    client = FakeTelephonyClient()
    call = telephony.place_call(db_session, at(18), phone_settings(test_settings), client, "R002")
    token = client.placed[0].stream_url.split("/")[-1].split("?")[0]
    assert telephony.verify(db_session, call.session_id, token).call_sid == call.call_sid
    for session_id, guess in ((call.session_id, "wrong"), ("SESSION_UNKNOWN", token)):
        with pytest.raises(AppError) as exc:
            telephony.verify(db_session, session_id, guess)
        assert exc.value.code == "TELEPHONY_FORBIDDEN" and exc.value.http_status == 403


def test_a_status_is_applied_once(db_session, test_settings):
    client = FakeTelephonyClient()
    call = telephony.place_call(db_session, at(18), phone_settings(test_settings), client, "R002")
    row = db_session.get(TelephonyCall, call.session_id)
    assert telephony.record_status(db_session, at(18), row, "in-progress") is True
    assert telephony.record_status(db_session, at(18), row, "In-Progress") is False  # replay
    assert telephony.record_status(db_session, at(18), row, "completed") is True
    assert row.status == "completed"


def test_callable_retailers_lists_ids_only_and_only_when_configured(test_settings):
    assert telephony.callable_retailers(phone_settings(test_settings)) == ["R001", "R002"]
    assert telephony.callable_retailers(test_settings) == []


def test_exotel_settings_read_from_the_environment(monkeypatch):
    """Docker passes every setting as text (the first M13 container failed on this)."""
    from app.core.config import Settings

    monkeypatch.setenv("EXOTEL_SAMPLE_RATE", "16000")
    monkeypatch.setenv("EXOTEL_TEST_NUMBERS", '{"R002": "+910000000001"}')
    settings = Settings(_env_file=None)
    assert settings.exotel_sample_rate == 16000
    assert settings.phone_test_numbers["R002"].get_secret_value() == "+910000000001"
    monkeypatch.setenv("EXOTEL_SAMPLE_RATE", "11025")
    with pytest.raises(ValueError):
        Settings(_env_file=None)
