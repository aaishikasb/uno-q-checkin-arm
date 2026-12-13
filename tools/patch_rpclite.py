"""Apply the exact-tag dispatch repair to the pinned Arduino_RPClite 0.3.1 header."""
import argparse
import hashlib
from pathlib import Path

ORIGINAL_SHA = "c1111eca01bcd56ad358cdfcc1abb3271a6795039aaf44df05e2be4a5706bb1c"
OLD = b'        if (tag != "" && !dispatcher.hasTag(method, tag)) return false;'
NEW = b'        if (dispatcher.isBound(method) ? !dispatcher.hasTag(method, tag) : tag != "") return false;'


def repair(path, restore=False):
    path = Path(path)
    current = path.read_bytes()
    original = current.replace(NEW, OLD)
    if hashlib.sha256(original).hexdigest() != ORIGINAL_SHA:
        raise ValueError("Header differs from verified RPClite 0.3.1; refusing to modify it.")
    desired = original if restore else original.replace(OLD, NEW)
    if desired == current:
        return False
    backup = path.with_name(path.name + ".braccio-original")
    if backup.exists() and backup.read_bytes() != original:
        raise ValueError("Existing backup differs; refusing to overwrite it.")
    if not backup.exists():
        backup.write_bytes(original)
    temporary = path.with_name(path.name + ".braccio-pending")
    temporary.write_bytes(desired)
    temporary.chmod(path.stat().st_mode & 0o777)
    temporary.replace(path)
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("header", type=Path)
    parser.add_argument("--restore", action="store_true")
    args = parser.parse_args()
    print("Updated" if repair(args.header, args.restore) else "Already correct")
