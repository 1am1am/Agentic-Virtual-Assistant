"""sender.py + fake_receiver.py: ky HMAC, multipart, thu lai, idempotency, va mot vong gui that."""

import io
import threading
import urllib.error

import pytest
from fake_receiver import check_payload, make_server, parse_multipart
from payload import build_payload
from PIL import Image
from sender import (
    PermanentSendError,
    SendError,
    check_endpoint,
    encode_multipart,
    send,
    sign,
    verify,
)

SECRET = "test-secret-khong-dung-that"


def sample_payload(post_id: str = "99"):
    out = io.BytesIO()
    Image.new("RGB", (800, 600), "blue").save(out, format="PNG")
    return build_payload(
        {
            "id": "x",
            "permalink": f"https://www.facebook.com/a/posts/{post_id}",
            "text": "Ngày 14/12",
        },
        {"name": "Trang A"},
        "https://www.facebook.com/a",
        [out.getvalue()],
        "2026-12-05T15:00:00+07:00",
    )


def test_signature_changes_with_body_and_secret():
    assert verify(b"body", SECRET, sign(b"body", SECRET))
    assert not verify(b"body2", SECRET, sign(b"body", SECRET))
    assert not verify(b"body", "other", sign(b"body", SECRET))
    assert not verify(b"body", SECRET, None)
    assert not verify(b"body", "", sign(b"body", ""))


def test_multipart_roundtrip():
    p = sample_payload()
    body, ctype = encode_multipart(p.meta, p.images)
    parts = parse_multipart(body, ctype)
    assert set(parts) == {"meta", "image0"}
    assert parts["image0"] == p.images[0].data
    assert check_payload(parts)["post_id"] == "99"


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/hook",
        "ftp://x/y",
        "",
        "http://192.168.1.5/hook",
        "http://app.evil.io/hook",
        "http://campusquest.online/internal/ingest/facebook",
    ],
)
def test_check_endpoint_rejects_insecure(url):
    with pytest.raises(PermanentSendError):
        check_endpoint(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://cq.example.id.vn/internal/ingest/facebook",
        "http://127.0.0.1:8900/x",
        "http://host.docker.internal:8000/internal/ingest/facebook",
        "http://app:8000/internal/ingest/facebook",
    ],
)
def test_check_endpoint_accepts(url):
    check_endpoint(url)


class FakeResp:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code):
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b"err"))


def test_send_retries_5xx_then_succeeds():
    calls, sleeps = [], []

    def opener(req, timeout):
        calls.append(req)
        if len(calls) < 3:
            raise http_error(503)
        return FakeResp(201)

    code = send(sample_payload(), "https://x.test/h", SECRET, opener=opener, sleep=sleeps.append)
    assert code == 201
    assert len(calls) == 3 and sleeps == [2, 4]


def test_send_gives_up_after_attempts():
    def opener(req, timeout):
        raise urllib.error.URLError("down")

    with pytest.raises(SendError) as exc:
        send(sample_payload(), "https://x.test/h", SECRET, opener=opener, sleep=lambda s: None)
    assert not isinstance(exc.value, PermanentSendError)


@pytest.mark.parametrize("code", [400, 401, 413])
def test_send_does_not_retry_4xx(code):
    calls = []

    def opener(req, timeout):
        calls.append(req)
        raise http_error(code)

    with pytest.raises(PermanentSendError):
        send(sample_payload(), "https://x.test/h", SECRET, opener=opener, sleep=lambda s: None)
    assert len(calls) == 1


def test_send_requires_secret():
    with pytest.raises(PermanentSendError):
        send(sample_payload(), "https://x.test/h", "")


@pytest.fixture
def receiver(tmp_path):
    server = make_server(0, SECRET, tmp_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/internal/ingest/facebook"
    yield url, tmp_path
    server.shutdown()


def test_end_to_end_created_then_duplicate(receiver):
    url, out = receiver
    p = sample_payload()
    assert send(p, url, SECRET) == 201
    assert send(p, url, SECRET) == 200
    assert (out / "99" / "meta.json").exists()
    assert (out / "99" / "image0.jpg").read_bytes() == p.images[0].data


def test_end_to_end_wrong_secret_is_401(receiver):
    url, _ = receiver
    with pytest.raises(PermanentSendError, match="401"):
        send(sample_payload(), url, "wrong-secret")
