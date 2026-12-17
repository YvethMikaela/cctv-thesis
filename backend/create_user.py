"""Create a professor account (run on the processing computer).

    python create_user.py prof_santos
Prompts for the password so it never appears in shell history.
"""
import sys
from getpass import getpass

from auth import hash_password
from database import Base, SessionLocal, engine
from models import User


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: python create_user.py <username>")
    username = sys.argv[1].strip().lower()
    if not username:
        sys.exit("Username cannot be blank.")

    password = getpass("Password (min 8 characters): ")
    if len(password) < 8:
        sys.exit("Password must be at least 8 characters.")
    if password != getpass("Repeat password: "):
        sys.exit("Passwords do not match.")

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if db.query(User).filter(User.username == username).first():
            sys.exit(f"User '{username}' already exists.")
        db.add(User(username=username, password_hash=hash_password(password)))
        db.commit()
        print(f"Created user '{username}'.")
    finally:
        db.close()


if __name__ == "__main__":
    main()
