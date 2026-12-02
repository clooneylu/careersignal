"""Create the DB roles for the team and (optionally) per-person users. Run as the ADMIN user.

Roles (MySQL 8 roles, so permissions are managed in one place):
  team_dev   SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP on careersignal.*  (analysts and developers)
  team_read  SELECT on careersignal.*                                                      (reviewers, graders)
Service users stay separate: etl_rw (refresh job) and app_ro (Streamlit app).

Usage (DB_USER/DB_PASSWORD must be the admin credentials):
  python 11_team_access.py                      create roles only, print grants
  python 11_team_access.py alice:team_dev bob:team_read   also create users; passwords are generated and
                                                          printed ONCE (hand them over privately)
Idempotent: roles use IF NOT EXISTS; an existing user is left alone (its password is NOT changed).
"""
import secrets
import sys

from sqlalchemy import text

from common import get_engine

ROLES = {
    "team_dev": "SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP",
    "team_read": "SELECT",
}


def main(args):
    with get_engine().begin() as c:
        for role, privs in ROLES.items():
            c.execute(text(f"CREATE ROLE IF NOT EXISTS '{role}'"))
            c.execute(text(f"GRANT {privs} ON careersignal.* TO '{role}'"))
        for a in args:
            name, role = a.split(":")
            if role not in ROLES or not name.replace("_", "").isalnum():
                raise SystemExit(f"bad spec {a!r} (name:role, role in {list(ROLES)})")
            exists = c.execute(text("SELECT COUNT(*) FROM mysql.user WHERE user=:u"), {"u": name}).scalar()
            if exists:
                print(f"user {name}: already exists, unchanged")
                continue
            pw = secrets.token_urlsafe(14)
            c.execute(text(f"CREATE USER '{name}'@'%' IDENTIFIED BY :p"), {"p": pw})
            c.execute(text(f"GRANT '{role}' TO '{name}'@'%'"))
            c.execute(text(f"SET DEFAULT ROLE '{role}' TO '{name}'@'%'"))
            print(f"user {name}: role {role}, password {pw}")
        for role in ROLES:
            print(role, [r[0] for r in c.execute(text(f"SHOW GRANTS FOR '{role}'")).fetchall()])
        users = c.execute(text("SELECT user FROM mysql.user WHERE host='%' ORDER BY user")).fetchall()
        print("users:", [u[0] for u in users])


if __name__ == "__main__":
    main(sys.argv[1:])
