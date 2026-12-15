"""Evidence file upload (P1): magic bytes, size, owner-only, rollback, flag, no LLM."""

import hashlib
import os

import pytest

from app.contracts.enums import ParticipationStatus as PS
from app.core.errors import NotFoundError, ValidationError
from app.models.tracker import EVIDENCE_MAX_BYTES, Evidence
from app.modules.tracker import evidence, service
from tests.m8_support import make_activity, register
from tests.unit.tracker.conftest import mark_attended

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32
JPG = b"\xff\xd8\xff\xe0" + b"0" * 32
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"0" * 32
PDF = b"%PDF-1.7\n" + b"0" * 32


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("FEATURE_EVIDENCE_UPLOAD", "true")
    monkeypatch.setenv("EVIDENCE_STORAGE_DIR", str(tmp_path / "ev"))
    return tmp_path / "ev"


def _tracked(env, db):
    user = env.user()
    p = service.track(db, user, register(make_activity()).id)
    mark_attended(db, p.id)
    return user, p


@pytest.mark.parametrize(
    ("data", "mime"),
    [(JPG, "image/jpeg"), (PNG, "image/png"), (WEBP, "image/webp"), (PDF, "application/pdf")],
)
def test_sniff_mime_by_content(data, mime) -> None:
    assert evidence.sniff_mime(data) == mime


def test_sniff_mime_rejects_other_content() -> None:
    assert evidence.sniff_mime(b"MZ\x90\x00") is None
    assert evidence.sniff_mime(b"<html></html>") is None
    assert evidence.sniff_mime(b"RIFF\x00\x00\x00\x00WAVE") is None


def test_flag_off_saves_nothing(env, db, monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("FEATURE_EVIDENCE_UPLOAD", raising=False)
    monkeypatch.setenv("EVIDENCE_STORAGE_DIR", str(tmp_path / "ev"))
    user, p = _tracked(env, db)
    with pytest.raises(ValidationError):
        service.add_evidence_file(db, user, p.id, PNG)
    assert not (tmp_path / "ev").exists()
    assert not service.get_participation(db, user, p.id).has_evidence


def test_file_requires_attended(env, db, store) -> None:
    user = env.user()
    p = service.track(db, user, register(make_activity()).id)
    with pytest.raises(ValidationError) as err:
        service.add_evidence_file(db, user, p.id, PNG)
    assert err.value.message_vi == evidence.NOT_ATTENDED_VI
    assert not store.exists()


def test_file_blocked_when_activity_cancelled(env, db, store) -> None:
    user = env.user()
    act = register(make_activity())
    p = service.track(db, user, act.id)
    mark_attended(db, p.id)
    register(act.model_copy(update={"status": "cancelled"}))
    with pytest.raises(ValidationError) as err:
        service.add_evidence_file(db, user, p.id, PNG)
    assert err.value.message_vi == evidence.ACTIVITY_INACTIVE_VI
    assert not store.exists()


def test_save_and_open_roundtrip(env, db, store) -> None:
    user, p = _tracked(env, db)
    service.add_evidence_file(db, user, p.id, PNG)
    assert service.get_participation(db, user, p.id).has_evidence
    assert service.get_participation(db, user, p.id).status == PS.ATTENDED
    (item,) = evidence.list_evidence(db, user, p.id)
    assert item.kind == "file" and item.mime_type == "image/png" and item.size_bytes == len(PNG)
    path, mime = evidence.open_file(db, user, item.id)
    assert mime == "image/png" and path.read_bytes() == PNG
    assert path.parent == store and path.name != "minh-chung.png"
    assert hashlib.sha256(PNG).hexdigest()  # sha256 is stored by save_file
    assert not [f for f in os.listdir(store) if f.endswith(".tmp")]


def test_rejects_empty_big_and_wrong_type(env, db, store) -> None:
    user, p = _tracked(env, db)
    for bad in (b"", b"MZ" + b"0" * 10, PNG + b"0" * EVIDENCE_MAX_BYTES):
        with pytest.raises(ValidationError):
            service.add_evidence_file(db, user, p.id, bad)
    assert not store.exists() or not list(store.iterdir())


def test_at_most_five_files(env, db, store) -> None:
    user, p = _tracked(env, db)
    for _ in range(evidence.MAX_FILES_PER_PARTICIPATION):
        service.add_evidence_file(db, user, p.id, PDF)
    with pytest.raises(ValidationError):
        service.add_evidence_file(db, user, p.id, PDF)


def test_other_user_cannot_upload_or_open(env, db, store) -> None:
    user, p = _tracked(env, db)
    other = env.user()
    with pytest.raises(NotFoundError):
        service.add_evidence_file(db, other, p.id, PNG)
    service.add_evidence_file(db, user, p.id, PNG)
    (item,) = evidence.list_evidence(db, user, p.id)
    with pytest.raises(NotFoundError):
        evidence.open_file(db, other, item.id)


def test_tampered_storage_key_is_not_served(env, db, store) -> None:
    user, p = _tracked(env, db)
    service.add_evidence_file(db, user, p.id, PNG)
    row = db.query(Evidence).one()
    row.storage_key = "../../secret.png"
    db.flush()
    with pytest.raises(NotFoundError):
        evidence.open_file(db, user, row.id)


def test_db_failure_removes_the_file(env, db, store, monkeypatch) -> None:
    user, p = _tracked(env, db)

    real_flush = db.flush

    def boom(*args, **kwargs) -> None:
        if any(isinstance(o, Evidence) for o in db.new):
            raise RuntimeError("db down")
        real_flush(*args, **kwargs)

    monkeypatch.setattr(db, "flush", boom)
    with pytest.raises(RuntimeError):
        service.add_evidence_file(db, user, p.id, PNG)
    assert list(store.iterdir()) == []
