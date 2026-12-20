"""Package data: SKILL files bundled with the image."""
from pathlib import Path

SKILLS_DIR = Path(__file__).parent


def read(name: str) -> str:
    """Read a bundled SKILL file, e.g. read('triage.SKILL.md')."""
    return (SKILLS_DIR / name).read_text(encoding="utf-8")
