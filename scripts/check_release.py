"""Inspect the Git index without printing secret values. Run after staging a change."""
from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
CASE = "examples/cases/gt417/"
PRIVATE = {"data", "uploads", "backups", "private", "secrets", "research", "claude outputs", ".venv", "__pycache__"}
SENSITIVE = re.compile(
    r"(?i)(?:^|/)(?:\.env(?:\..*)?|[^/]+\.env(?:\..*)?|credentials.*\.json|service-account.*\.json"
    r"|[^/]+\.(?:db(?:-.*)?|sqlite3?(?:-.*)?|pem|key|pfx|p12|log|bak|dump|zip|tgz|gz|7z|csv|xlsx?))$"
)
CHECKS = {
    "local user path": re.compile(r"(?i)(?:[A-Z]:[\\/]+Users[\\/]+|/(?:Users|home)/)[^/\\\s]+[/\\]"),
    "private IP address": re.compile(r"(?<![\d.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2}(?![\d.])"),
    "token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{28,}|github_pat_[A-Za-z0-9_]{40,}|sk-[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16})\b"),
    "private key": re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
    "embedded credential": re.compile(r"(?i)\b(?:https?|postgres(?:ql)?|mysql)://[^/\s@:]+:[^/\s@]+@"),
    "environment assignment": re.compile(r"(?m)^[ \t]*(?:export +)?(?:LLM_API_KEY|SECRET_KEY|GH_TOKEN|GITHUB_TOKEN)[ \t]*=[ \t]*[^\s#]{8,}"),
}


def index_files() -> dict[str, bytes]:
    """Read staged blobs in one batch, including Unicode filenames on Windows."""
    rows = subprocess.check_output(["git", "ls-files", "--stage", "-z"], cwd=ROOT).split(b"\0")
    files = {}
    for row in filter(None, rows):
        fields, raw = row.split(b"\t", 1)
        mode, sha, stage = fields.split()
        name = raw.decode("utf-8")
        if stage != b"0" or mode not in (b"100644", b"100755"):
            raise ValueError(f"Unresolved or unsupported entry: {name}")
        files[name] = sha
    batch = subprocess.check_output(["git", "cat-file", "--batch"], cwd=ROOT,
                                    input=b"".join(sha + b"\n" for sha in files.values()))
    stream = io.BytesIO(batch)
    result = {}
    for name in files:
        header = stream.readline().split()
        if len(header) != 3 or header[1] != b"blob":
            raise ValueError(f"Missing staged content: {name}")
        result[name] = stream.read(int(header[2]))
        stream.read(1)
    return result


def text_of(name: str, data: bytes) -> str:
    if name.endswith(".docx"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            parts = []
            for part in archive.namelist():
                if part.endswith((".xml", ".rels")):
                    xml = ElementTree.fromstring(archive.read(part))
                    parts.append("".join(v for v in xml.itertext() if v.strip()))
                    if part.endswith(".rels"):
                        parts.extend(link.get("Target", "") for link in xml)
            return "\n".join(parts)
    if name.endswith(".pdf"):
        from pypdf import PdfReader

        doc = PdfReader(io.BytesIO(data))
        return "\n".join([str(doc.metadata), *(page.extract_text() for page in doc.pages)])
    if name.endswith((".png", ".jpg", ".webp")):
        return ""  # Screenshots still require manual review.
    return data.decode("utf-8-sig")


def check(files: dict[str, bytes]) -> list[str]:
    errors = []
    manifest = json.loads(files[CASE + "case.json"])
    samples = {CASE + "files/" + item["file"] for item in manifest["files"] + manifest["supplements"]}
    for missing in sorted(samples - files.keys()):
        errors.append(f"{missing}: missing synthetic document")
    for name, data in files.items():
        path = PurePosixPath(name)
        if (PRIVATE.intersection(part.lower() for part in path.parts)
                or (name != ".env.example" and SENSITIVE.search(name))):
            errors.append(f"{name}: private file type or directory")
            continue
        if path.suffix.lower() in (".pdf", ".doc", ".docx") and name not in samples:
            errors.append(f"{name}: document outside synthetic fixture manifest")
            continue
        try:
            text = text_of(name, data)
        except (ValueError, zipfile.BadZipFile, ElementTree.ParseError):
            errors.append(f"{name}: unexpected binary or unreadable document")
            continue
        if name in samples and "虚构" not in text:
            errors.append(f"{name}: missing synthetic data notice")
        for reason, pattern in CHECKS.items():
            if pattern.search(text):
                errors.append(f"{name}: {reason}")
        if name == ".env.example":
            for key in ("SECRET_KEY", "LLM_API_KEY", "LLM_BASE_URL", "LLM_REVIEW_MODEL"):
                if not re.search(rf"^{key}=$", text, re.M):
                    errors.append(f"{name}: keep {key} empty")
        if name.endswith(".md"):
            for target in re.findall(r"!?\[[^\]]*\]\(([^)]+)\)", text):
                target = target.split("#")[0]
                if not target or "://" in target or target.startswith("mailto:"):
                    continue
                linked = (ROOT / path.parent / target).resolve()
                if not linked.is_relative_to(ROOT):
                    errors.append(f"{name}: link leaves repository")
                    continue
                rel = linked.relative_to(ROOT).as_posix()
                if rel not in files and not any(p.startswith(rel.rstrip("/") + "/") for p in files):
                    errors.append(f"{name}: missing link target {target}")
    return errors


def main() -> int:
    files = index_files()
    errors = check(files)
    for problem in errors:
        print(problem, file=sys.stderr)
    print(f"Checked {len(files)} tracked files, {len(errors)} issue(s). Review screenshots and diffs manually.")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
