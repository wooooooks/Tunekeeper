"""계층 침범 검사: tunekeeper 안의 import가 허용된 방향만 향하는지 확인한다."""
import ast
import unittest
from pathlib import Path

PKG = "tunekeeper"
SRC = Path(__file__).resolve().parent.parent / "src" / PKG

# 각 계층이 참조해도 되는 계층 (자기 자신은 항상 허용)
ALLOWED = {
    "domain": set(),
    "device": {"domain"},
    "library": {"domain"},
    "storage": {"domain"},
    "online": {"domain"},
    "desktop": {"domain"},
    "app": {"domain", "device", "library", "storage", "online", "desktop"},
    "ui": {"app", "domain"},
}


def _module_parts(path: Path) -> list[str]:
    rel = path.relative_to(SRC.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return parts


def _imported_modules(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    is_pkg = path.name == "__init__.py"
    here = _module_parts(path)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(node.lineno, a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = here if is_pkg else here[:-1]
                base = base[: len(base) - (node.level - 1)]
                mod = ".".join(base + ([node.module] if node.module else []))
                if node.module is None:  # from . import x → 각 이름이 하위 모듈일 수 있음
                    found += [(node.lineno, f"{mod}.{a.name}") for a in node.names]
                    continue
            else:
                mod = node.module or ""
            found.append((node.lineno, mod))
    return found


def find_violations() -> list[str]:
    violations = []
    for path in SRC.rglob("*.py"):
        parts = _module_parts(path)
        if len(parts) < 2 or parts[1] not in ALLOWED:
            continue
        layer = parts[1]
        for lineno, mod in _imported_modules(path):
            mp = mod.split(".")
            if mp[0] != PKG or len(mp) < 2:
                continue
            target = mp[1]
            if target != layer and target not in ALLOWED[layer]:
                rel = path.relative_to(SRC.parent)
                violations.append(f"{rel}:{lineno} {layer} → {target} ({mod})")
    return violations


class LayerRuleTest(unittest.TestCase):
    def test_every_layer_dir_is_known(self):
        dirs = {p.name for p in SRC.iterdir() if p.is_dir() and not p.name.startswith("__")}
        self.assertEqual(dirs - set(ALLOWED), set(), "규칙에 없는 계층 폴더가 있습니다")

    def test_no_layer_violations(self):
        v = find_violations()
        self.assertEqual(v, [], "계층 규칙 위반:\n" + "\n".join(v))


if __name__ == "__main__":
    unittest.main()
