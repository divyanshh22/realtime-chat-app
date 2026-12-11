"""Restore users/messages/profile pics from local db.sqlite3 into the
currently-configured DATABASE_URL (Supabase on Render).

Run via Render Shell (DATABASE_URL is already set there):
    python manage.py shell -c "exec(open('restore_backup.py').read())"

Or locally with DATABASE_URL pointing at the target DB.

What it does:
- Reads raw SQLite rows from db.sqlite3 (schema is older than current models:
  missing connection_count/presence_heartbeat/is_delivered -> defaults used).
- Creates CustomUser rows reusing the SAME numeric ids + original password
  hashes, so old passwords keep working.
- Creates ProfilePic + Message rows with original timestamps (update via
  queryset .update() because timestamp/date_joined are auto_now/auto_now_add).
- Skips rows that already exist (idempotent: safe to re-run).
- Does NOT copy media files (profile pics/chat photos) — those live on disk
  and would need Cloudinary/Supabase Storage upload separately; the DB rows
  keep pointing at the same relative paths.

No user needs a password reset: hashes are copied verbatim, so everyone logs
in with their OLD password. divyansh22f is promoted to staff+superuser so you
get an /admin/ login (none existed in the backup).
"""

import os
import sqlite3
from datetime import datetime, timezone

from django.contrib.auth import get_user_model
from django.utils import timezone as dj_tz

from chat.models import Message
from login.models import ProfilePic

from django.conf import settings as _dj_settings

_here = str(_dj_settings.BASE_DIR)
BACKUP = os.environ.get(
    "BACKUP_DB", os.path.join(_here, "backup_db.sqlite3")
)
if not os.path.exists(BACKUP):
    BACKUP = os.environ.get("BACKUP_DB", os.path.join(_here, "db.sqlite3"))
ADMIN_USERNAME = "divyansh22f"


def _dt(value):
    """SQLite stores 'YYYY-MM-DD HH:MM:SS[.ffffff]' (naive UTC) -> aware dt."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).replace(" ", "T"))
    if dj_tz.is_naive(dt):
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def restore():
    if not os.path.exists(BACKUP):
        raise SystemExit(f"Backup not found: {BACKUP}")
    src = sqlite3.connect(BACKUP)
    src.row_factory = sqlite3.Row
    User = get_user_model()

    # ---------- users ----------
    created_users = skipped_users = 0
    for r in src.execute(
        "SELECT id, password, last_login, is_superuser, username, first_name,"
        " last_name, email, is_staff, is_active, date_joined, is_online,"
        " last_seen FROM login_customuser ORDER BY id"
    ):
        if User.objects.filter(pk=r["id"]).exists():
            skipped_users += 1
            continue
        u = User(
            id=r["id"],
            password=r["password"],  # original hash -> old password still works
            last_login=_dt(r["last_login"]),
            is_superuser=bool(r["is_superuser"]),
            username=r["username"],
            first_name=r["first_name"],
            last_name=r["last_name"],
            email=r["email"],
            is_staff=bool(r["is_staff"]),
            is_active=bool(r["is_active"]),
            date_joined=_dt(r["date_joined"]) or dj_tz.now(),
            is_online=bool(r["is_online"]),
            last_seen=_dt(r["last_seen"]),
            connection_count=0,
            presence_heartbeat=None,
        )
        u.save()
        created_users += 1
    # date_joined is auto_now_add on save via ORM for new rows in some paths;
    # force the original values back.
    for r in src.execute("SELECT id, date_joined, last_login FROM login_customuser"):
        User.objects.filter(pk=r["id"]).update(
            date_joined=_dt(r["date_joined"]), last_login=_dt(r["last_login"])
        )

    # ---------- profile pics ----------
    created_pics = 0
    for r in src.execute(
        "SELECT id, profile_pic, joined_date, user_id FROM login_profilepic ORDER BY id"
    ):
        if ProfilePic.objects.filter(pk=r["id"]).exists():
            continue
        if not User.objects.filter(pk=r["user_id"]).exists():
            print(f"  skip ProfilePic {r['id']}: user {r['user_id']} missing")
            continue
        p = ProfilePic(id=r["id"], user_id=r["user_id"], profile_pic=r["profile_pic"])
        p.save()
        ProfilePic.objects.filter(pk=r["id"]).update(joined_date=_dt(r["joined_date"]))
        created_pics += 1

    # ---------- messages ----------
    created_msgs = 0
    for r in src.execute(
        "SELECT id, text, photo, timestamp, is_read, receiver_id, sender_id"
        " FROM chat_message ORDER BY id"
    ):
        if Message.objects.filter(pk=r["id"]).exists():
            continue
        if not (
            User.objects.filter(pk=r["sender_id"]).exists()
            and User.objects.filter(pk=r["receiver_id"]).exists()
        ):
            print(f"  skip Message {r['id']}: sender/receiver missing")
            continue
        m = Message(
            id=r["id"],
            sender_id=r["sender_id"],
            receiver_id=r["receiver_id"],
            text=r["text"] or "",
            photo=r["photo"] or "",
            is_read=bool(r["is_read"]),
            is_delivered=bool(r["is_read"]),  # old schema had no flag; read => delivered
        )
        m.save()
        Message.objects.filter(pk=r["id"]).update(timestamp=_dt(r["timestamp"]))
        created_msgs += 1

    # ---------- admin promotion (backup had no superuser) ----------
    admin_note = ""
    admin = User.objects.filter(username=ADMIN_USERNAME).first()
    if admin and not (admin.is_staff and admin.is_superuser):
        admin.is_staff = True
        admin.is_superuser = True
        admin.save(update_fields=["is_staff", "is_superuser"])
        admin_note = f" | promoted '{ADMIN_USERNAME}' to staff+superuser"

    src.close()
    print(
        f"RESTORE DONE: users +{created_users} (skipped {skipped_users}), "
        f"profile_pics +{created_pics}, messages +{created_msgs}{admin_note}"
    )
    print(f"Totals now: users={User.objects.count()} "
          f"messages={Message.objects.count()} "
          f"profile_pics={ProfilePic.objects.count()}")


restore()
