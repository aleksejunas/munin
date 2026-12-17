"""Static checks of the repository. Run: python3 -I tests/check_repo.py

- manifest.json and every i18n catalog parse, and the manifest id matches
  PLUGIN_ID in Model.js
- every catalog has exactly the keys en.json has, with the same plural forms
  where a language needs them, and the same %N placeholders
- every strings.t()/strings.tn() key used in the QML exists in en.json
- the files the Omarchy marketplace's Automated Security Baseline scans never
  mention what it flags for review (sudo, package managers, service
  management, downloads), so the listing stays "passed" and verifies itself
"""

import json
import os
import re
import sys

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
failures = []


def fail(message):
    failures.append(message)


def load(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return json.load(handle)


def placeholders(value):
    texts = value.values() if isinstance(value, dict) else [value]
    return sorted({p for t in texts for p in re.findall(r"%\d", str(t))})


# ------------------------------------------------------------------ manifest

manifest = load("manifest.json")
model = open(os.path.join(ROOT, "Model.js"), encoding="utf-8").read()
plugin_id = re.search(r'var PLUGIN_ID = "([^"]+)"', model)
if not plugin_id or plugin_id.group(1) != manifest.get("id"):
    fail("PLUGIN_ID in Model.js does not match manifest.json id")
for kind, entry in (manifest.get("entryPoints") or {}).items():
    if not os.path.isfile(os.path.join(ROOT, entry)):
        fail(f"entry point {kind} -> {entry} is missing")
for field in ("id", "name", "version", "author", "description", "license", "homepage"):
    if not manifest.get(field):
        fail(f"manifest.json has no {field}")

# ------------------------------------------------------------------ i18n

i18n_dir = os.path.join(ROOT, "i18n")
english = load("i18n/en.json")
for name in sorted(os.listdir(i18n_dir)):
    if not name.endswith(".json"):
        continue
    catalog = load(f"i18n/{name}")
    if name == "en.json":
        continue
    missing = sorted(set(english) - set(catalog))
    extra = sorted(set(catalog) - set(english))
    if missing:
        fail(f"{name} is missing {missing}")
    if extra:
        fail(f"{name} has keys en.json lacks: {extra}")
    for key in set(english) & set(catalog):
        if isinstance(english[key], dict) != isinstance(catalog[key], dict):
            fail(f"{name}: {key} must be {'a plural object' if isinstance(english[key], dict) else 'a string'}")
        elif isinstance(catalog[key], dict) and "other" not in catalog[key]:
            fail(f"{name}: plural {key} has no 'other' form")
        if placeholders(english[key]) != placeholders(catalog[key]):
            fail(f"{name}: {key} placeholders differ from en.json")

# Keys built at runtime: "level." + name, "reason." + id, "panel.title." + level.
DYNAMIC = {
    "level.": ["ok", "warning", "critical"],
    "panel.title.": ["ok", "warning", "critical"],
    "reason.": ["available", "zram", "swap", "psi", "tmp"],
}
for prefix, suffixes in DYNAMIC.items():
    for suffix in suffixes:
        if prefix + suffix not in english:
            fail(f"en.json lacks the runtime key {prefix + suffix}")

for name in sorted(os.listdir(ROOT)):
    if not name.endswith(".qml"):
        continue
    source = open(os.path.join(ROOT, name), encoding="utf-8").read()
    for key in re.findall(r'strings\.tn?\("([^"]+)"', source):
        if not key.endswith(".") and key not in english:
            fail(f"{name} uses {key}, which en.json lacks")
    # Every Text the plugin owns must be plain text: dynamic values reach them.
    for match in re.finditer(r"\bText\s*\{", source):
        block = source[match.end():match.end() + 400]
        if "textFormat: Text.PlainText" not in block.split("}")[0] and "component" not in source[max(0, match.start() - 30):match.start()]:
            line = source.count("\n", 0, match.start()) + 1
            fail(f"{name}:{line} Text without textFormat: Text.PlainText")

# ------------------------------------------------------------------ baseline

# What the marketplace scans: scripts, configuration, the root README,
# manifest entry points and executables. Tests and CI are excluded there and
# here; they may install tools and run services inside a throwaway VM.
FLAGGED = [
    (r"\bsudo\b", "privilege"),
    (r"\bpkexec\b", "privilege"),
    (r"\bsystemctl\b", "service-management"),
    (r"\bsystemd-run\b", "service-management"),
    (r"\bsudoers\b|\bNOPASSWD\b", "sudoers-modification"),
    (r"\b(curl|wget)\b", "download"),
    (r"\b(pacman|yay|paru|apt(-get)?|dnf|brew)\s+(-S|install)\b", "package-manager"),
    (r"\b(npm|pip3?|cargo)\s+install\b", "package-manager"),
]
SKIP_DIRS = {".git", "tests", ".github", "node_modules", "__pycache__"}
SCANNED = re.compile(r"\.(qml|js|mjs|py|sh|json|toml|ya?ml|conf)$|^README\.md$|^manifest\.json$")

for root, dirs, files in os.walk(ROOT):
    dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    for name in files:
        path = os.path.join(root, name)
        rel = os.path.relpath(path, ROOT)
        if not (SCANNED.search(name) or os.access(path, os.X_OK)):
            continue
        try:
            text = open(path, encoding="utf-8").read()
        except (UnicodeDecodeError, OSError):
            fail(f"{rel} is not readable text; the marketplace would flag a binary")
            continue
        for pattern, capability in FLAGGED:
            for match in re.finditer(pattern, text):
                line = text.count("\n", 0, match.start()) + 1
                fail(f"{rel}:{line} mentions '{match.group(0)}' ({capability})")
        if re.search(r"(^|/)(un)?install|setup", rel, re.I):
            fail(f"{rel}: setup- or install-named files are flagged as installers")

if failures:
    print("\n".join(f"FAIL {f}" for f in failures))
    sys.exit(1)
print("repository checks passed")
