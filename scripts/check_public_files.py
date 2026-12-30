"""Check the Git index without reading local-only files or printing matched values."""

import re
import subprocess
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
LOCAL_DIRS = {".idea", ".venv", "venv", ".vscode", ".impeccable", "__pycache__"}
LOCAL_NAME = re.compile(
    r"(?:^\.env(?:\..*)?$|^demo-password\.txt$|^update_resume_pdf\.py$|简历|项目优化版\.pdf$"
    r"|\.(?:sqlite3?|db)(?:-.*)?$|\.(?:key|pem|pfx|p12|log|bak|dump|sql\.gz)$)",
    re.IGNORECASE,
)
TOKEN = re.compile(
    rb"\b(?:sk-[a-zA-Z0-9_-]{24,}|gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{25,}"
    rb"|AKIA[A-Z0-9]{16})\b|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
    rb"|(?im:^[ \t]*(?:export\s+)?(?:[A-Z0-9_]+_)?(?:PASSWORD|API_KEY|SECRET|STORAGE_KEY|ACCESS_TOKEN)"
    rb"[ \t]*=[ \t]*['\"]?[A-Za-z0-9_/+@!=.-]{12,}['\"]?[ \t]*(?:#.*)?\r?$)"
)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def local_only(path):
    return (
        path.parts[0] in {"archive", "data", "runtime"}
        or bool(set(path.parts) & LOCAL_DIRS)
        or any(part.startswith(".venv-") for part in path.parts)
        or (
            path.name not in {".env.example", ".env.full.example"}
            and LOCAL_NAME.search(path.name)
        )
    )


def main():
    errors = []
    entries = git("ls-files", "--stage", "-z").rstrip(b"\0").split(b"\0")
    if not entries[0]:
        raise SystemExit("No files in the Git index. Stage the intended files first.")
    for entry in entries:
        meta, name = entry.split(b"\t", 1)
        mode, blob, stage = meta.decode("ascii").split()
        path = PurePosixPath(name.decode("utf-8"))
        if stage != "0" or mode not in {"100644", "100755"} or local_only(path):
            errors.append(f"{path}: review local file or unsupported Git entry")
            continue
        data = git("cat-file", "blob", blob)
        if b"\0" in data[:8192]:
            continue
        if match := TOKEN.search(data):
            line = data.count(b"\n", 0, match.start()) + 1
            errors.append(f"{path}:{line}: possible credential")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Checked {len(entries)} Git index entries.")


if __name__ == "__main__":
    main()
