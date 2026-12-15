"""Secret scan (TRD section 9). Standard library only.

Scans every file git would add (tracked, staged, untracked and not ignored) and
fails on secret-looking values or on files that must never be committed.
It prints path:line and a rule name, never the matched value.

    python scripts/check_secrets.py            scan the repository
    python scripts/check_secrets.py a.txt b    scan only these paths

shortcut: scans the working tree, not the staged blobs, upgrade if partial staging ever matters.
"""
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
MAX_BYTES = 1_000_000
SECRET_ENV_NAMES = "OPENROUTER_API_KEY|CF_AIG_TOKEN|LITELLM_MASTER_KEY|CF_API_TOKEN|TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID"

LINE_RULES = [
    ("openrouter-key", re.compile(r"sk-or-[A-Za-z0-9_-]{10,}")),
    ("sk-key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("bearer-token", re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{20,}")),
    ("env-assignment", re.compile(rf"\b(?:{SECRET_ENV_NAMES})\b\s*=\s*[\"']?[^<\s#\"'$]")),  # $name is a variable reference
    ("telegram-bot-token", re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}")),
    ("telegram-chat-id", re.compile(r"\bchat_id\s*:\s*-?\d{5,}")),  # a chat id belongs in a git-ignored file, never a config
]
TOKEN = re.compile(r"[A-Za-z0-9+/_-]{32,}")
HEX = re.compile(r"[0-9a-fA-F]{32,}")
HASH_WORDS = re.compile(r"hash|sha|commit|digest", re.I)  # committed run metadata holds legitimate hashes


def line_rule(line: str) -> str | None:
    """Return the first rule this line breaks, or None."""
    for name, pattern in LINE_RULES:
        if pattern.search(line):
            return name
    for tok in TOKEN.findall(line):
        if HEX.fullmatch(tok):
            if not HASH_WORDS.search(line) and any(c.isdigit() for c in tok):
                return "hex-token"
        elif tok.isalnum() or "+" in tok or "/" in tok:
            if any(c.isdigit() for c in tok) and tok != tok.lower() and tok != tok.upper():
                return "random-token"
    return None


def scan_text(text: str) -> list[tuple[int, str]]:
    """Return (line number, rule name), one finding per offending line."""
    return [(n, r) for n, line in enumerate(text.splitlines(), 1) if (r := line_rule(line))]


def forbidden(rel: str) -> str | None:
    """Return a rule name if this path must never be committed."""
    p = PurePosixPath(rel.replace("\\", "/"))
    if p.name == ".env" or (p.name.startswith(".env.") and p.name != ".env.example"):
        return "env-file"
    if p.parts[0] in ("data", ".venv", "tools") or p.parts[:2] == ("monitoring", "runtime"):
        return "forbidden-folder"
    if p.suffix in (".db", ".sqlite", ".sqlite3"):
        return "database-file"
    return None


def check_files(root: Path, rels: list[str]) -> list[str]:
    problems = []
    for rel in rels:
        rule = forbidden(rel)
        if rule:
            problems.append(f"{rel}: {rule}")
        path = root / rel
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # binary file
        problems += [f"{rel}:{n}: {name}" for n, name in scan_text(text)]
    return problems


def git_files(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root, capture_output=True, check=True,
    ).stdout.decode("utf-8")
    return sorted(set(f for f in out.split("\0") if f))


def main(argv: list[str]) -> int:
    rels = argv or git_files(ROOT)
    problems = check_files(ROOT, rels)
    for p in problems:
        print(p)
    print(f"secret scan: {len(rels)} files, {len(problems)} findings: {'FAIL' if problems else 'PASS'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
