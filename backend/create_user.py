"""Create or reset a professor account (there is no sign-up endpoint).

Usage:
    python create_user.py prof.santos "Prof. Santos"
    python create_user.py prof.santos --reset      # change the password
    python create_user.py prof.santos --disable    # block logins

The password is asked for at the prompt and never shown or saved in plain text.
"""
import argparse
import getpass
import sys

from database import Base, SessionLocal, engine, upgrade_sqlite_schema
from models import User
from security import hash_password

MIN_PASSWORD_LENGTH = 8


def ask_password() -> str:
    pw = getpass.getpass("Password: ")
    if len(pw) < MIN_PASSWORD_LENGTH:
        sys.exit(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if getpass.getpass("Repeat password: ") != pw:
        sys.exit("Passwords do not match.")
    return pw


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("username")
    parser.add_argument("full_name", nargs="?")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--reset", action="store_true", help="set a new password")
    group.add_argument("--disable", action="store_true", help="block this account")
    args = parser.parse_args()

    Base.metadata.create_all(bind=engine)
    upgrade_sqlite_schema(engine)

    with SessionLocal() as db:
        user = db.query(User).filter(User.username == args.username).first()
        if args.disable:
            if user is None:
                sys.exit("No such user.")
            user.is_active = False
            db.commit()
            print(f"Disabled {user.username}.")
            return
        if user is not None and not args.reset:
            sys.exit("User already exists. Use --reset to change the password.")
        if user is None and args.reset:
            sys.exit("No such user.")

        password_hash = hash_password(ask_password())
        if user is None:
            user = User(username=args.username, full_name=args.full_name,
                        password_hash=password_hash)
            db.add(user)
        else:
            user.password_hash = password_hash
            user.is_active = True
            if args.full_name:
                user.full_name = args.full_name
        db.commit()
        print(f"Saved professor account '{user.username}' (id {user.id}).")


if __name__ == "__main__":
    main()
