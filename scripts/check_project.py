"""Keep hardware control independent of emulators and check the offline handbook."""

import ast
import re
from pathlib import Path

FORBIDDEN = {
    "firmware": {"host", "factory", "sim", "tests", "hardware", "scripts"},
    "host": {"factory", "sim", "tests", "hardware", "scripts"},
    "sim": {"tests", "scripts"},
}


def check_dependencies():
    for package, blocked in FORBIDDEN.items():
        for path in Path(package).rglob("*.py"):
            if path.name == "sitecfg.py":
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Import):
                    imports = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imports = [node.module]
                else:
                    continue
                for mod in imports:
                    if mod.split(".")[0] in blocked:
                        raise ValueError(f"{path}:{node.lineno}: forbidden dependency {mod}")


def check_links():
    for path in [Path("README.md"), *Path("docs").rglob("*.md")]:
        for link in re.findall(r"\]\(([^)]+)\)", path.read_text()):
            if "://" in link:
                continue
            relative, _, anchor = link.partition("#")
            target = path.parent / relative if relative else path
            if not target.is_file() or "build" in target.parts:
                raise FileNotFoundError(f"{path}: {link}")
            if anchor and target.suffix == ".md":
                headings = re.findall(r"^#{1,6} (.+)$", target.read_text(), re.M)
                if anchor not in [
                    re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings
                ]:
                    raise ValueError(f"{path}: missing heading {link}")


if __name__ == "__main__":
    check_dependencies()
    check_links()
    print("Package boundaries and documentation links OK")
