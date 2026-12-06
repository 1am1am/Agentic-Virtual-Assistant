"""Reset an existing active admin locally, using interactive input from a trusted operator."""

import sys
import warnings
from getpass import GetPassWarning, getpass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.accounts import new_password_error, set_password
from app.core.security import normalize_email
from app.db import get_session_factory
from app.models.platform import User


def reset_admin(db: Session, email: str, password: str, confirmation: str) -> bool:
    """Reset only active admins and leave transaction ownership to the caller."""

    if new_password_error(password, confirmation):
        return False
    user = db.scalar(
        select(User)
        .where(User.email == normalize_email(email), User.role == "admin", User.is_active.is_(True))
        .with_for_update()
    )
    if user is None:
        return False
    set_password(db, user, password)
    return True


def main() -> int:
    if not sys.stdin.isatty():
        print("Hãy chạy lệnh khôi phục trong terminal tương tác.")
        return 2
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            email = getpass("Email quản trị viên: ")
            new = getpass("Mật khẩu mới: ")
            confirmation = getpass("Nhập lại mật khẩu mới: ")
    except (GetPassWarning, EOFError, KeyboardInterrupt):
        print("Đã dừng khôi phục tài khoản.")
        return 2
    if error := new_password_error(new, confirmation):
        print(error)
        return 2
    try:
        with get_session_factory()() as db, db.begin():
            if not reset_admin(db, email, new, confirmation):
                print("Không tìm thấy tài khoản quản trị đang hoạt động.")
                return 1
    except Exception:
        print("Không thể đặt lại mật khẩu quản trị. Kiểm tra kết nối và schema cơ sở dữ liệu.")
        return 1
    print("Đã đặt mật khẩu mới và thu hồi các phiên đăng nhập cũ.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
