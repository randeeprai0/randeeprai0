"""Build SVG profile charts from public GitHub repository data."""

from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

API_ROOT = "https://api.github.com"
RAW_ROOT = "https://raw.githubusercontent.com"
PROFILE_REPOSITORY = "randeeprai0"
MAX_MANIFEST_SIZE = 512_000

BACKGROUND = "#0d1117"
PANEL = "#161b22"
BORDER = "#30363d"
TEXT = "#e6edf3"
MUTED = "#8b949e"
TRACK = "#30363d"
ACCENT = "#58a6ff"

LANGUAGE_COLORS = {
    "C": "#555555",
    "C++": "#f34b7d",
    "CSS": "#663399",
    "HTML": "#e34c26",
    "JavaScript": "#f1e05a",
    "Python": "#3572a5",
    "TypeScript": "#3178c6",
}

TECHNOLOGY_SPECS = [
    ("Angular", "Frameworks & Libraries", "#dd0031"),
    ("AngularJS", "Frameworks & Libraries", "#e23237"),
    ("React", "Frameworks & Libraries", "#61dafb"),
    ("Vue.js", "Frameworks & Libraries", "#42b883"),
    ("Django", "Frameworks & Libraries", "#44b78b"),
    ("Node.js", "Frameworks & Libraries", "#339933"),
    ("Express.js", "Frameworks & Libraries", "#c9d1d9"),
    ("Spring", "Frameworks & Libraries", "#6db33f"),
    ("Tailwind CSS", "Frameworks & Libraries", "#38bdf8"),
    ("NumPy", "Frameworks & Libraries", "#4dabcf"),
    ("Pandas", "Frameworks & Libraries", "#9b7ede"),
    ("Git", "Tools & Platforms", "#f05032"),
    ("GitHub", "Tools & Platforms", "#c9d1d9"),
    ("GitLab", "Tools & Platforms", "#fc6d26"),
    ("npm", "Tools & Platforms", "#cb3837"),
    ("Nodemon", "Tools & Platforms", "#76d04b"),
    ("Vite", "Tools & Platforms", "#a78bfa"),
    ("Vercel", "Tools & Platforms", "#c9d1d9"),
]


def request_bytes(url: str, *, github_api: bool = False) -> bytes:
    headers = {"User-Agent": "randeeprai0-profile-charts"}
    if github_api:
        headers["Accept"] = "application/vnd.github+json"
        headers["X-GitHub-Api-Version"] = "2022-11-28"
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
    request = Request(url, headers=headers)
    try:
        with urlopen(request, timeout=30) as response:
            return response.read()
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(
            f"Request failed with HTTP {error.code} for {url}: {detail}"
        ) from error
    except URLError as error:
        raise RuntimeError(f"Request failed for {url}: {error.reason}") from error


def request_json(url: str) -> dict | list:
    payload = request_bytes(url, github_api=True)
    try:
        return json.loads(payload)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"GitHub returned invalid JSON for {url}") from error


def public_project_repositories(username: str) -> list[dict]:
    repositories = []
    page = 1
    while True:
        query = urlencode(
            {"type": "owner", "per_page": 100, "page": page, "sort": "updated"}
        )
        url = f"{API_ROOT}/users/{quote(username)}/repos?{query}"
        page_repositories = request_json(url)
        if not isinstance(page_repositories, list):
            raise RuntimeError(f"Unexpected repository response from {url}")
        repositories.extend(page_repositories)
        if len(page_repositories) < 100:
            break
        page += 1

    owner = username.casefold()
    return [
        repository
        for repository in repositories
        if repository.get("owner", {}).get("login", "").casefold() == owner
        and not repository.get("fork", False)
        and repository.get("name", "").casefold() != owner
    ]


def repository_tree(repository: dict) -> list[str]:
    reference = quote(repository["default_branch"], safe="")
    full_name = quote(repository["full_name"], safe="/")
    url = f"{API_ROOT}/repos/{full_name}/git/trees/{reference}?recursive=1"
    tree_response = request_json(url)
    if not isinstance(tree_response, dict) or not isinstance(
        tree_response.get("tree"), list
    ):
        raise RuntimeError(f"Unexpected tree response for {repository['full_name']}")
    if tree_response.get("truncated"):
        raise RuntimeError(
            f"Repository tree was truncated for {repository['full_name']}; "
            "the technology scan cannot be complete."
        )
    return [
        entry["path"]
        for entry in tree_response["tree"]
        if entry.get("type") == "blob" and isinstance(entry.get("path"), str)
    ]


def is_project_path(path: str) -> bool:
    ignored_parts = {
        ".git",
        ".next",
        ".nuxt",
        ".venv",
        "build",
        "dist",
        "node_modules",
        "vendor",
    }
    return not any(part.casefold() in ignored_parts for part in path.split("/"))


def is_manifest(path: str) -> bool:
    filename = path.rsplit("/", 1)[-1].casefold()
    return (
        filename == "package.json"
        or filename == "pyproject.toml"
        or filename == "pipfile"
        or filename == "pom.xml"
        or filename in {"build.gradle", "build.gradle.kts"}
        or filename == "requirements.txt"
        or (filename.startswith("requirements-") and filename.endswith(".txt"))
    )


def manifest_contents(repository: dict, paths: list[str]) -> dict[str, str]:
    candidates = sorted(path for path in paths if is_manifest(path))
    if len(candidates) > 100:
        raise RuntimeError(
            f"{repository['full_name']} has {len(candidates)} dependency manifests; "
            "refusing to make an incomplete scan."
        )

    branch = quote(repository["default_branch"], safe="/")
    full_name = quote(repository["full_name"], safe="/")
    contents = {}
    for path in candidates:
        encoded_path = quote(path, safe="/")
        url = f"{RAW_ROOT}/{full_name}/{branch}/{encoded_path}"
        payload = request_bytes(url)
        if len(payload) > MAX_MANIFEST_SIZE:
            print(
                f"Skipping oversized manifest {repository['full_name']}:{path}",
                file=sys.stderr,
            )
            continue
        contents[path] = payload.decode("utf-8", errors="replace")
    return contents


def package_dependencies(contents: dict[str, str]) -> tuple[set[str], set[str]]:
    dependencies = set()
    package_managers = set()
    for path, content in contents.items():
        if path.rsplit("/", 1)[-1].casefold() != "package.json":
            continue
        try:
            package = json.loads(content)
        except json.JSONDecodeError:
            print(f"Warning: invalid JSON in {path}", file=sys.stderr)
            continue
        if not isinstance(package, dict):
            continue
        for section in (
            "dependencies",
            "devDependencies",
            "optionalDependencies",
            "peerDependencies",
        ):
            values = package.get(section, {})
            if isinstance(values, dict):
                dependencies.update(str(name).casefold() for name in values)
        manager = package.get("packageManager")
        if isinstance(manager, str):
            package_managers.add(manager.casefold())
    return dependencies, package_managers


def python_dependencies(contents: dict[str, str]) -> set[str]:
    dependencies = set()
    for path, content in contents.items():
        filename = path.rsplit("/", 1)[-1].casefold()
        if filename == "requirements.txt" or (
            filename.startswith("requirements-") and filename.endswith(".txt")
        ):
            for line in content.splitlines():
                match = re.match(r"\s*([A-Za-z0-9_.-]+)", line)
                if match and not line.lstrip().startswith("#"):
                    dependencies.add(match.group(1).replace("_", "-").casefold())
        elif filename in {"pyproject.toml", "pipfile"}:
            normalized = content.casefold().replace("_", "-")
            for name in ("django", "numpy", "pandas"):
                if re.search(rf"(?<![a-z0-9_-]){name}(?![a-z0-9_-])", normalized):
                    dependencies.add(name)
    return dependencies


def technology_evidence(paths: list[str], contents: dict[str, str]) -> set[str]:
    project_paths = [path.casefold() for path in paths if is_project_path(path)]
    basenames = {path.rsplit("/", 1)[-1] for path in project_paths}
    package_names, package_managers = package_dependencies(contents)
    python_names = python_dependencies(contents)
    dependencies = package_names | python_names
    text = "\n".join(contents.values()).casefold()

    evidence = {"Git", "GitHub"}
    if "@angular/core" in dependencies or "angular.json" in basenames:
        evidence.add("Angular")
    if "angular" in package_names:
        evidence.add("AngularJS")
    if "react" in package_names:
        evidence.add("React")
    if "vue" in package_names:
        evidence.add("Vue.js")
    if "django" in dependencies:
        evidence.add("Django")
    if any(path.endswith("/package.json") or path == "package.json" for path in project_paths):
        evidence.add("Node.js")
    if "express" in package_names:
        evidence.add("Express.js")
    if "org.springframework" in text or "spring-boot-starter" in text:
        evidence.add("Spring")
    if "tailwindcss" in package_names or any(
        path.rsplit("/", 1)[-1].startswith("tailwind.config.")
        for path in project_paths
    ):
        evidence.add("Tailwind CSS")
    if "numpy" in python_names:
        evidence.add("NumPy")
    if "pandas" in python_names:
        evidence.add("Pandas")

    if ".gitlab-ci.yml" in basenames or any(
        "/.gitlab/" in f"/{path}/" for path in project_paths
    ):
        evidence.add("GitLab")
    if (
        "package-lock.json" in basenames
        or "npm-shrinkwrap.json" in basenames
        or any(manager.startswith("npm@") for manager in package_managers)
    ):
        evidence.add("npm")
    if "nodemon.json" in basenames or "nodemon" in package_names:
        evidence.add("Nodemon")
    if "vite" in package_names or any(
        path.rsplit("/", 1)[-1].startswith("vite.config.")
        for path in project_paths
    ):
        evidence.add("Vite")
    if (
        "vercel.json" in basenames
        or ".vercel/project.json" in project_paths
        or "@vercel/node" in package_names
        or "vercel" in package_names
    ):
        evidence.add("Vercel")
    return evidence


def language_statistics(repositories: list[dict]) -> dict[str, int]:
    totals: dict[str, int] = {}
    for repository in repositories:
        full_name = quote(repository["full_name"], safe="/")
        url = f"{API_ROOT}/repos/{full_name}/languages"
        languages = request_json(url)
        if not isinstance(languages, dict):
            raise RuntimeError(f"Unexpected language response for {repository['full_name']}")
        for language, byte_count in languages.items():
            if isinstance(byte_count, int) and byte_count > 0:
                totals[language] = totals.get(language, 0) + byte_count
    return totals


def format_count(value: int) -> str:
    return f"{value:,}"


def svg_header(height: int, title: str) -> list[str]:
    safe_title = html.escape(title)
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="{height}" viewBox="0 0 1000 {height}" role="img" aria-labelledby="title description">',
        f"<title id=\"title\">{safe_title}</title>",
        f'<desc id="description">{safe_title}, generated from public GitHub repositories.</desc>',
        "<defs>",
        '<linearGradient id="accent" x1="0" y1="0" x2="1" y2="0">',
        '<stop offset="0%" stop-color="#58a6ff"/>',
        '<stop offset="100%" stop-color="#a78bfa"/>',
        "</linearGradient>",
        "</defs>",
        f'<rect width="1000" height="{height}" rx="24" fill="{BACKGROUND}"/>',
        f'<rect width="1000" height="5" rx="3" fill="url(#accent)"/>',
        f'<rect x="1" y="1" width="998" height="{height - 2}" rx="23" fill="none" stroke="{BORDER}"/>',
        '<style>text{font-family:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}</style>',
    ]


def generate_overview_svg(
    repositories: list[dict], language_count: int
) -> str:
    height = 235
    parts = svg_header(height, "GitHub project overview")
    parts.extend(
        [
            f'<text x="40" y="52" fill="{TEXT}" font-size="24" font-weight="700">Open-source snapshot</text>',
            f'<text x="40" y="79" fill="{MUTED}" font-size="13">Public, non-fork repositories · automatically refreshed daily</text>',
        ]
    )
    stars = sum(repository.get("stargazers_count", 0) for repository in repositories)
    forks = sum(repository.get("forks_count", 0) for repository in repositories)
    stats = [
        ("PUBLIC PROJECTS", format_count(len(repositories)), "#58a6ff"),
        ("STARS", format_count(stars), "#f2cc60"),
        ("FORKS", format_count(forks), "#a78bfa"),
        ("LANGUAGES", format_count(language_count), "#3fb950"),
    ]
    for index, (label, value, color) in enumerate(stats):
        x = 32 + index * 236
        parts.extend(
            [
                f'<rect x="{x}" y="105" width="220" height="96" rx="16" fill="{PANEL}" stroke="{BORDER}"/>',
                f'<circle cx="{x + 22}" cy="128" r="4" fill="{color}"/>',
                f'<text x="{x + 35}" y="133" fill="{MUTED}" font-size="11" font-weight="600" letter-spacing="1">{label}</text>',
                f'<text x="{x + 20}" y="176" fill="{TEXT}" font-size="30" font-weight="700">{value}</text>',
            ]
        )
    parts.append("</svg>")
    return "\n".join(parts)


def generate_language_svg(languages: dict[str, int], repository_count: int) -> str:
    ordered = sorted(languages.items(), key=lambda item: item[1], reverse=True)
    height = max(390, 154 + max(len(ordered), 1) * 38 + 30)
    parts = svg_header(height, "Language share across public repositories")
    parts.extend(
        [
            f'<text x="40" y="53" fill="{TEXT}" font-size="23" font-weight="700">Language mix</text>',
            f'<text x="40" y="80" fill="{MUTED}" font-size="13">Share of source-code bytes across {repository_count} public projects</text>',
        ]
    )
    total_bytes = sum(languages.values())
    if not ordered or total_bytes == 0:
        parts.append(
            f'<text x="40" y="132" fill="{MUTED}" font-size="14">No language data is available yet.</text>'
        )
    else:
        center_x = 280
        center_y = height // 2 + 16
        radius = 118
        stroke_width = 34
        circumference = 2 * math.pi * radius
        gap = 3
        drawable_circumference = circumference - len(ordered) * gap
        accumulated = 0.0
        parts.append(
            f'<circle cx="{center_x}" cy="{center_y}" r="{radius}" fill="none" stroke="{TRACK}" stroke-width="{stroke_width}"/>'
        )
        for index, (name, byte_count) in enumerate(ordered):
            percentage = byte_count * 100 / total_bytes
            segment_length = drawable_circumference * percentage / 100
            color = LANGUAGE_COLORS.get(name, "#8b949e")
            parts.append(
                f'<circle cx="{center_x}" cy="{center_y}" r="{radius}" fill="none" stroke="{color}" stroke-width="{stroke_width}" stroke-dasharray="{segment_length:.2f} {circumference - segment_length:.2f}" stroke-dashoffset="{-accumulated:.2f}" transform="rotate(-90 {center_x} {center_y})"/>'
            )
            accumulated += segment_length + gap
        parts.extend(
            [
                f'<text x="{center_x}" y="{center_y - 7}" text-anchor="middle" fill="{TEXT}" font-size="31" font-weight="700">{len(ordered)}</text>',
                f'<text x="{center_x}" y="{center_y + 17}" text-anchor="middle" fill="{MUTED}" font-size="12">languages</text>',
            ]
        )
        legend_x = 540
        legend_y = center_y - (len(ordered) - 1) * 19
        for index, (name, byte_count) in enumerate(ordered):
            y = legend_y + index * 38
            percentage = byte_count * 100 / total_bytes
            color = LANGUAGE_COLORS.get(name, "#8b949e")
            parts.extend(
                [
                    f'<circle cx="{legend_x}" cy="{y - 4}" r="5" fill="{color}"/>',
                    f'<text x="{legend_x + 18}" y="{y}" fill="{TEXT}" font-size="14" font-weight="600">{html.escape(name)}</text>',
                    f'<text x="940" y="{y}" text-anchor="end" fill="{TEXT}" font-size="13" font-weight="700">{percentage:.1f}%</text>',
                ]
            )
    parts.append("</svg>")
    return "\n".join(parts)


def generate_technology_svg(
    repositories: list[dict], usage_by_name: dict[str, set[str]]
) -> str:
    total = len(repositories)
    categories = ("Frameworks & Libraries", "Tools & Platforms")
    visible = {
        category: [
            (name, color, usage_by_name.get(name, set()))
            for name, item_category, color in TECHNOLOGY_SPECS
            if item_category == category and usage_by_name.get(name)
        ]
        for category in categories
    }
    columns = 4
    card_width = 220
    card_gap = 16
    grid_left = 32
    rows_per_category = {
        category: math.ceil(len(rows) / columns) for category, rows in visible.items()
    }
    height = 112 + sum(
        22 + (max(rows_per_category[category], 1) * 100 + 14)
        for category in categories
    ) + 64
    parts = svg_header(height, "Framework and tool usage across repositories")
    parts.extend(
        [
            f'<text x="40" y="53" fill="{TEXT}" font-size="23" font-weight="700">Frameworks &amp; tools</text>',
            f'<text x="40" y="80" fill="{MUTED}" font-size="13">Repositories with detectable dependency or configuration evidence · {total} projects scanned</text>',
        ]
    )
    current_y = 112
    for category in categories:
        rows = sorted(visible[category], key=lambda row: (-len(row[2]), row[0].casefold()))
        parts.append(
            f'<text x="42" y="{current_y}" fill="{ACCENT}" font-size="11" font-weight="700" letter-spacing="1">{html.escape(category.upper())}</text>'
        )
        current_y += 22
        if not rows:
            parts.append(
                f'<text x="48" y="{current_y + 13}" fill="{MUTED}" font-size="13">No matching project files detected.</text>'
            )
            current_y += 42
            continue
        for index, (name, color, repository_names) in enumerate(rows):
            count = len(repository_names)
            percentage = count * 100 / total if total else 0
            column = index % columns
            row = index // columns
            card_x = grid_left + column * (card_width + card_gap)
            card_y = current_y + row * 100
            center_x = card_x + 43
            center_y = card_y + 42
            radius = 25
            circumference = 2 * math.pi * radius
            segment_length = circumference * percentage / 100
            parts.extend(
                [
                    f'<rect x="{card_x}" y="{card_y}" width="{card_width}" height="88" rx="16" fill="{PANEL}" stroke="{BORDER}"/>',
                    f'<circle cx="{center_x}" cy="{center_y}" r="{radius}" fill="none" stroke="{TRACK}" stroke-width="6"/>',
                    f'<circle cx="{center_x}" cy="{center_y}" r="{radius}" fill="none" stroke="{color}" stroke-width="6" stroke-linecap="round" stroke-dasharray="{segment_length:.2f} {circumference - segment_length:.2f}" transform="rotate(-90 {center_x} {center_y})"/>',
                    f'<text x="{center_x}" y="{center_y + 4}" text-anchor="middle" fill="{TEXT}" font-size="12" font-weight="700">{percentage:.0f}%</text>',
                    f'<text x="{card_x + 82}" y="{card_y + 38}" fill="{TEXT}" font-size="12" font-weight="600">{html.escape(name)}</text>',
                    f'<text x="{card_x + 82}" y="{card_y + 59}" fill="{MUTED}" font-size="11">{count} of {total} repos</text>',
                ]
            )
        current_y += rows_per_category[category] * 100 + 14
    parts.extend(
        [
            f'<line x1="40" y1="{height - 48}" x2="960" y2="{height - 48}" stroke="{BORDER}"/>',
            f'<text x="40" y="{height - 25}" fill="{MUTED}" font-size="11">Repository share is not a skill rating. Apps without detectable project files are omitted from this chart.</text>',
            "</svg>",
        ]
    )
    return "\n".join(parts)


def write_chart(path: Path, svg: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(svg + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", required=True, help="GitHub account to scan")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("assets/profile"),
        help="Directory for generated SVG charts",
    )
    args = parser.parse_args()

    repositories = public_project_repositories(args.username)
    if not repositories:
        raise RuntimeError(f"No public project repositories found for {args.username}")

    languages = language_statistics(repositories)
    usage_by_name = {name: set() for name, _, _ in TECHNOLOGY_SPECS}
    for index, repository in enumerate(repositories, start=1):
        paths = repository_tree(repository)
        contents = manifest_contents(repository, paths)
        for name in technology_evidence(paths, contents):
            if name in usage_by_name:
                usage_by_name[name].add(repository["full_name"])
        print(
            f"Scanned {index}/{len(repositories)}: {repository['full_name']}",
            file=sys.stderr,
        )

    write_chart(
        args.output_dir / "overview.svg",
        generate_overview_svg(repositories, len(languages)),
    )
    write_chart(
        args.output_dir / "languages.svg",
        generate_language_svg(languages, len(repositories)),
    )
    write_chart(
        args.output_dir / "technology-usage.svg",
        generate_technology_svg(repositories, usage_by_name),
    )
    print(
        f"Generated profile charts from {len(repositories)} public repositories "
        f"for {args.username} in {args.output_dir}"
    )


if __name__ == "__main__":
    main()
