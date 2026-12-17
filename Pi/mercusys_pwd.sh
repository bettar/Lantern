python3 - <<'PY'
import getpass, os
password = getpass.getpass("Router password: ")
if not password:
    raise SystemExit("Password not saved: it was empty.")
path = os.path.expanduser("~/.mercusys-password")
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as f:
    f.write(password)
PY
