"""Create or update a login:  python scripts/add_user.py alice approver --limit 25000
Roles: clerk (upload, correct), approver (also approve up to --limit), admin (everything, imports, audit log).
Then run the app with  AUTH=basic  (browser asks for the login)."""
import argparse, getpass, hashlib, json, os
from pathlib import Path
a = argparse.ArgumentParser(); a.add_argument("name"); a.add_argument("role", choices=["clerk", "approver", "admin"]); a.add_argument("--limit", type=float); a.add_argument("--password")
x = a.parse_args(); pw = x.password or getpass.getpass("Password: ")
f = Path(__file__).resolve().parent.parent / "data" / "users.json"; users = json.loads(f.read_text()) if f.exists() else {}
salt = os.urandom(16); users[x.name] = {"salt": salt.hex(), "hash": hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000).hex(), "role": x.role, "limit": x.limit}
f.write_text(json.dumps(users, indent=1)); print("saved", x.name, x.role)
