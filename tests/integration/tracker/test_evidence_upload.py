"""POST/GET evidence file routes: flag, multipart, owner-only download, headers, no LLM."""

from uuid import UUID

import pytest

from app.modules.tracker import evidence
from tests.integration.test_m8_routes import HX, setup  # noqa: F401
from tests.m8_support import clock, env, make_activity, register  # noqa: F401
from tests.unit.tracker.conftest import mark_attended

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


@pytest.fixture
def enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("FEATURE_EVIDENCE_UPLOAD", "true")
    monkeypatch.setenv("EVIDENCE_STORAGE_DIR", str(tmp_path / "ev"))


def _participation(client, m8) -> str:
    act = register(make_activity())
    client.post(f"/tracker/track/{act.id}", headers=HX)
    page = client.get("/tracker").text
    pid = page.split('id="p-')[1].split('"')[0]
    with m8.session() as db:
        mark_attended(db, UUID(pid))
        db.commit()
    return pid


def test_upload_download_and_headers(setup, enabled, capture_gateway_payloads) -> None:  # noqa: F811
    client, users, m8 = setup
    pid = _participation(client, m8)
    resp = client.post(
        f"/tracker/{pid}/evidence/file", headers=HX, files={"file": ("x.png", PNG, "image/png")}
    )
    assert resp.status_code == 200 and "Tệp minh chứng" in resp.text
    eid = resp.text.split("/tracker/evidence/")[1].split("/file")[0]
    got = client.get(f"/tracker/evidence/{eid}/file")
    assert got.status_code == 200 and got.content == PNG
    assert got.headers["content-type"] == "image/png"
    assert got.headers["content-disposition"] == 'attachment; filename="minh-chung.png"'
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.headers["cache-control"] == "private, no-store"
    users.current = users.bob
    assert client.get(f"/tracker/evidence/{eid}/file").status_code == 404
    assert capture_gateway_payloads == []


def test_wrong_content_is_rejected_even_with_image_name(setup, enabled) -> None:  # noqa: F811
    client, _, m8 = setup
    pid = _participation(client, m8)
    resp = client.post(
        f"/tracker/{pid}/evidence/file",
        headers=HX,
        files={"file": ("x.png", b"<script>alert(1)</script>", "image/png")},
    )
    assert resp.status_code == 422 and "Chỉ nhận ảnh" in resp.text


def test_flag_off_shows_developing_and_rejects(setup, monkeypatch) -> None:  # noqa: F811
    monkeypatch.delenv("FEATURE_EVIDENCE_UPLOAD", raising=False)
    client, _, m8 = setup
    pid = _participation(client, m8)
    panel = client.get(f"/tracker/{pid}/panel", headers=HX).text
    assert "đang phát triển" in panel
    assert 'type="file"' not in panel
    assert "Nhập thủ công" not in panel  # no choice without uploads
    resp = client.post(
        f"/tracker/{pid}/evidence/file", headers=HX, files={"file": ("x.png", PNG, "image/png")}
    )
    assert resp.status_code == 422 and "đang phát triển" in resp.text


def test_flag_on_shows_form_and_kind_file_hint(setup, enabled) -> None:  # noqa: F811
    client, _, m8 = setup
    pid = _participation(client, m8)
    page = client.get(f"/tracker/{pid}/panel", headers=HX).text
    assert 'type="file"' in page and '<option value="file"' not in page
    # One choice, two ways: type it in, or upload a file (2026-12-13).
    assert "Nhập thủ công" in page and "Tải tệp lên (ảnh/PDF)" in page
    assert 'class="ev-manual"' in page and 'class="ev-file"' in page
    resp = client.post(f"/tracker/{pid}/evidence", headers=HX, data={"kind": "file"})
    assert resp.status_code == 422 and "ô tải tệp" in resp.text
    assert evidence.upload_enabled()
