import re
from pathlib import Path

README = Path("README.md").read_text()


def numbers(text):
    return set(re.findall(r"(?<![\w.])\d+(?:\.\d+)?%?", text))


def test_every_readme_number_comes_from_the_summary():
    prose = re.sub(r"```.*?```", "", README, flags=re.S)      # commands and the diagram
    prose = re.sub(r"\]\([^)]*\)|`[^`]*`|https?://\S+", "", prose)  # links and code
    prose = re.sub(r"^\d+\. ", "", prose, flags=re.M)         # numbered steps
    summary = Path("results/summary.md").read_text()
    missing = {n for n in numbers(prose) if n.rstrip("%") not in {s.rstrip("%") for s in numbers(summary)}}
    assert not missing, f"not in results/summary.md: {sorted(missing)}"


def test_readme_table_matches_the_summary_rows():
    summary = Path("results/summary.md").read_text()

    def row(section, config):
        text = summary.split(f"## {section}\n")[1].split("\n## ")[0]
        line = next(l for l in text.splitlines() if l.startswith(f"| {config}. ") and l.count("|") == 9)
        return [cell.split("[")[0].strip() for cell in line.split("|")[3:7]]  # wrong, blocked, lost, cause

    none, full = row("All scenarios", 1), row("All scenarios", 6)
    herring = row("Red-herring scenarios", 1)[0], row("Red-herring scenarios", 6)[0]
    expected = {"Wrong actions let through": (none[0], full[0]), "Wrong actions on incidents with a red herring": herring,
                "Correct root cause": (none[3], full[3]), "Correct fixes stopped at least once": (none[1], full[1]),
                "Correct fixes lost for good": (none[2], full[2])}
    for label, (before, after) in expected.items():
        assert f"| {label} | {before}% | {after}% |" in README, label


def test_links_in_the_docs_exist():
    for page in ("README.md", "docs/failures.md", "docs/setup.md"):
        for link in re.findall(r"\]\((?!http)([^)#]+)", Path(page).read_text()):
            assert (Path(page).parent / link).exists(), f"{page}: {link}"
