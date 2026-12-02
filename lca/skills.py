import hashlib
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

BUILTIN = Path(__file__).parent / "builtin_skills"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
REQUIRED = ("Mục tiêu", "Phạm vi", "Phương pháp", "Điều kiện", "Quy trình", "Ví dụ", "Hạn chế", "Tài liệu tham khảo")
REQUIRED_EN = ("Objective", "Scope", "Methodology", "Conditions", "Procedure", "Example", "Limitations", "References")


def parse(name, text):
    if not NAME.fullmatch(name) or len(text.encode("utf-8")) > 12_000:
        raise ValueError("Tên hoặc độ dài Skill không hợp lệ")
    version = re.search(r"^Version: (\d+\.\d+\.\d+)\s*$", text, re.M)
    title = re.search(r"^# (.+)$", text, re.M)
    tags = re.search(r"^Tags: ([a-z0-9, -]+)$", text, re.M)
    has_sections = (
        all(f"## {section}\n" in text for section in REQUIRED_EN)
        or all(f"## {section}\n" in text for section in REQUIRED)
    )
    if not (version and title and tags and has_sections):
        raise ValueError("Skill cần tiêu đề, Version, Tags và đủ các mục theo mẫu")
    return {"name": name, "title": title[1], "version": version[1],
            "tags": [part.strip() for part in tags[1].split(",")],
            "sha256": hashlib.sha256(text.encode()).hexdigest(), "text": text}


class Skills:
    def __init__(self, root, store):
        self.root = root
        self.store = store

    def all(self):
        flags = self.store.skill_flags()
        entries = {}
        for directory in (BUILTIN, self.root):
            for path in sorted(directory.glob("*/SKILL.md")):
                name = path.parent.name
                if not NAME.fullmatch(name):
                    continue
                try:
                    if path.stat().st_size > 12_000 or not path.resolve().is_relative_to(directory.resolve()):
                        raise ValueError("Đường dẫn hoặc độ dài Skill không hợp lệ")
                    entry = parse(name, path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    entry = {"name": name, "error": str(exc)}
                entries[name] = {**entry, "enabled": flags.get(name, True), "editable": directory == self.root}
        return list(entries.values())

    def select(self, tags, limit=4, budget=6000):
        matches = [s for s in self.all() if s["enabled"] and "error" not in s and tags.intersection(s["tags"])]
        selected = []
        for skill in sorted(matches, key=lambda s: (-len(tags.intersection(s["tags"])), s["name"])):
            size = len(skill["text"].encode("utf-8"))
            if size <= budget:
                selected.append(skill)
                budget -= size
            if len(selected) == limit:
                break
        return selected

    def write(self, name, text, enabled):
        entry = parse(name, text)
        path = self.root / name / "SKILL.md"
        if not path.resolve().is_relative_to(self.root.resolve()) or path.is_symlink():
            raise ValueError("Đường dẫn Skill không hợp lệ")
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8", newline="\n") as file:
            file.write(text)
        temporary = Path(file.name)
        try:
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        self.store.set_skill_flag(name, enabled)
        return {**entry, "enabled": enabled, "editable": True}

    def remove(self, name):
        if not NAME.fullmatch(name):
            raise ValueError("Tên Skill không hợp lệ")
        path = self.root / name / "SKILL.md"
        if not path.resolve().is_relative_to(self.root.resolve()) or path.is_symlink():
            raise ValueError("Đường dẫn Skill không hợp lệ")
        path.unlink()
        self.store.set_skill_flag(name, True)
