"""The Brain link's envelopes (src/twin/brainlink/seal.py).

Anchor: the interface spec's annex B vector, as quoted in brain/tests/input/test_envelope.py.
If our signing code ever stops reproducing it, the real Brain would answer every message E_AUTH.
"""
import json

import pytest

from twin.brainlink.seal import EnvelopeError, body_text, open_envelope, seal_multi, seal_single, sign

VECTOR_KEY = b"test-secret-twin-brain"
VECTOR_BODY = ('{"correlation_id":"twin-000182","id":"twin-000182","sensor_id":"water-level-04",'
               '"source":"twin","timestamp":"2026-11-14T10:22:03.120Z","type":"water_level",'
               '"unit":"m","value":2.4,"zone_id":"port"}')
VECTOR_HMAC = "c97ecfbc4f3f1c82140c3bd78d804b3311af0bf051d5c98f025aef9f76b6771b"


def test_the_annex_b_vector_signs_to_the_known_hmac():
    assert sign(VECTOR_BODY, VECTOR_KEY) == VECTOR_HMAC


def test_seal_single_reproduces_the_annex_b_envelope():
    payload = seal_single(json.loads(VECTOR_BODY), VECTOR_KEY)
    assert json.loads(payload) == {"v": 1, "body": VECTOR_BODY, "hmac": VECTOR_HMAC}


def test_the_signed_text_is_compact_sorted_and_leaves_utf8_alone():
    assert body_text({"b": 1, "a": "café"}) == '{"a":"café","b":1}'


def test_a_multi_layer_envelope_opens_with_each_of_its_keys():
    body = {"id": "twin-000182", "value": 2.4}
    payload = seal_multi(body, {"brain": b"brain-key", "guardian": b"guardian-key"})
    envelope = json.loads(payload)
    assert envelope["v"] == 1
    assert set(envelope["hmacs"]) == {"brain", "guardian"}
    assert open_envelope(payload, b"brain-key", "brain") == body
    assert open_envelope(payload, b"guardian-key", "guardian") == body


def test_a_wrong_key_or_a_tampered_body_is_an_auth_error():
    payload = seal_single({"id": "twin-1"}, b"right-key")
    with pytest.raises(EnvelopeError) as wrong_key:
        open_envelope(payload, b"wrong-key", "brain")
    assert wrong_key.value.code == "E_AUTH"

    env = json.loads(payload)
    env["body"] = env["body"].replace("twin-1", "twin-2")
    with pytest.raises(EnvelopeError) as tampered:
        open_envelope(json.dumps(env), b"right-key", "brain")
    assert tampered.value.code == "E_AUTH"


def test_a_missing_tag_or_a_missing_layer_is_an_auth_error():
    with pytest.raises(EnvelopeError) as missing:
        open_envelope(json.dumps({"v": 1, "body": '{"id":"twin-1"}'}), b"key", "brain")
    assert missing.value.code == "E_AUTH"

    payload = seal_multi({"id": "twin-1"}, {"brain": b"key"})
    with pytest.raises(EnvelopeError) as layer:
        open_envelope(payload, b"key", "guardian")
    assert layer.value.code == "E_AUTH"


@pytest.mark.parametrize("payload", [
    "not json",
    "[1, 2]",
    '{"body": "{}", "hmac": "aa"}',
    '{"v": 2, "body": "{}", "hmac": "aa"}',
    '{"v": 1, "body": {"id": 1}, "hmac": "aa"}',
    '{"v": 1, "body": "{}", "hmac": 5}',
    '{"v": 1, "body": "{}", "hmacs": "aa"}',
    '{"v": 1, "body": "{}", "hmacs": {"brain": 5}}',
])
def test_malformed_envelopes_are_format_errors(payload):
    with pytest.raises(EnvelopeError) as error:
        open_envelope(payload, b"key", "brain")
    assert error.value.code == "E_FORMAT"

@pytest.mark.parametrize("body", ["not json", "[1, 2]"])
def test_a_signed_body_that_is_not_a_json_object_is_a_format_error(body):
    from twin.brainlink.seal import sign
    payload = json.dumps({"v": 1, "body": body, "hmac": sign(body, b"key")})
    with pytest.raises(EnvelopeError) as error:
        open_envelope(payload, b"key", "brain")
    assert error.value.code == "E_FORMAT"


@pytest.mark.parametrize("body", ["not json", "[1, 2]"])
def test_the_same_bodies_with_a_wrong_tag_are_an_auth_error(body):
    payload = json.dumps({"v": 1, "body": body, "hmac": "aa"})
    with pytest.raises(EnvelopeError) as error:
        open_envelope(payload, b"key", "brain")
    assert error.value.code == "E_AUTH"


def test_an_envelope_of_16_400_bytes_is_a_format_error_even_though_its_character_count_is_small():
    payload = "é" * 8200
    assert len(payload) == 8200
    assert len(payload.encode("utf-8")) == 16400
    with pytest.raises(EnvelopeError) as error:
        open_envelope(payload, b"key", "brain")
    assert error.value.code == "E_FORMAT"
    assert "larger than" in error.value.detail


def test_a_lone_surrogate_in_a_signed_body_is_a_format_error_not_an_encoding_error():
    payload = json.dumps({"v": 1, "body": "\ud800", "hmac": "ab"})
    with pytest.raises(EnvelopeError) as error:
        open_envelope(payload, b"key", "brain")
    assert error.value.code == "E_FORMAT"


def test_a_lone_surrogate_in_the_hmac_is_a_format_error_not_an_encoding_error():
    payload = json.dumps({"v": 1, "body": "{}", "hmac": "\ud800"})
    with pytest.raises(EnvelopeError) as error:
        open_envelope(payload, b"key", "brain")
    assert error.value.code == "E_FORMAT"


@pytest.mark.parametrize("body", ['{"a":NaN}', '{"a":1e999}'])
def test_a_correctly_signed_body_with_a_non_finite_number_is_a_format_error(body):
    payload = json.dumps({"v": 1, "body": body, "hmac": sign(body, b"key")})
    with pytest.raises(EnvelopeError) as error:
        open_envelope(payload, b"key", "brain")
    assert error.value.code == "E_FORMAT"


def test_sealing_a_non_finite_number_raises_a_value_error():
    with pytest.raises(ValueError):
        seal_single({"a": float("nan")}, b"key")
