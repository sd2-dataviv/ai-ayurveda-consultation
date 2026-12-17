"""Build dist/ai-ayurveda-consultation.zip for a WorkflowHub upload:  python scripts/make_zip.py

The zip holds the app's source plus the root .env (secrets: keep the zip private; dist/ is git-ignored).
Everything local stays out: .git, virtualenvs, node_modules, builds, tests, backend/.env.
"""
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "dist" / "ai-ayurveda-consultation.zip"
INCLUDE = ["node.yaml", "docker-compose.yml", ".env", ".env.example", ".dockerignore", "README.md",
           "backend", "frontend", "docs"]
SKIP_DIRS = {"node_modules", "dist", "var", "tests", "__pycache__", "user-guide"}
TEXT = {".py", ".ts", ".tsx", ".js", ".json", ".yml", ".yaml", ".toml", ".ini", ".md", ".html", ".css", ".conf", ".mako"}


def skipped(rel: Path) -> bool:
    if any(p in SKIP_DIRS or p.startswith((".venv", "node_modules")) or p.endswith((".egg-info", "_cache"))
           for p in rel.parts):
        return True
    return rel.name.endswith((".pyc", ".log")) or (rel.name.startswith(".env") and rel.name != ".env.example"
                                                   and rel != Path(".env"))


def main() -> int:
    env = ROOT / ".env"
    if not env.exists():
        print("No .env in the project root. Copy .env.example to .env and fill it in first.")
        return 1
    values = dict(re.findall(r"^([A-Z_]+)=(.*)$", env.read_text(encoding="utf-8"), re.M))
    if len(values.get("JWT_SECRET", "").strip()) < 32 or "replace-with" in values["JWT_SECRET"]:
        print("JWT_SECRET in .env is missing, too short or still the placeholder.")
        return 1

    files = []
    for name in INCLUDE:
        p = ROOT / name
        files += [p] if p.is_file() else [f for f in p.rglob("*") if f.is_file()]
    files = sorted(f for f in files if not skipped(f.relative_to(ROOT)))
    OUT.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            data = f.read_bytes()
            if f.suffix in TEXT or f.name in {".env", ".env.example", "Dockerfile", ".dockerignore"}:
                data = data.replace(b"\r\n", b"\n")  # Linux containers: a stray \r would end up inside .env values
            z.writestr(zipfile.ZipInfo.from_file(f, f.relative_to(ROOT).as_posix()), data, zipfile.ZIP_DEFLATED)
    print(f"{OUT}  ({len(files)} files, {OUT.stat().st_size / 1e6:.1f} MB)")
    if values.get("LLM_PROVIDER", "").strip() != "scripted" and not values.get("LLM_API_KEY", "").strip():
        print("WARNING: LLM_API_KEY is empty in .env, so the scripted assistant will answer instead of the AI model.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
