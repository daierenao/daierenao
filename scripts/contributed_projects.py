#!/usr/bin/env python3
"""Render a light/dark SVG card listing public projects the user contributed to.

Public-only: private repositories are filtered out. Data comes from the GitHub
GraphQL API (repositoriesContributedTo + contributionsCollection), using
GITHUB_TOKEN in Actions. Per-project counts sum public commits, issues, pull
requests and pull request reviews across all contribution years.
Usage: python3 scripts/contributed_projects.py [login]
"""

import html
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone

LOGIN = sys.argv[1] if len(sys.argv) > 1 else "daierenao"

QUERY = """
query($login: String!, $cursor: String) {
  user(login: $login) {
    repositoriesContributedTo(
      first: 100
      after: $cursor
      contributionTypes: [COMMIT, ISSUE, PULL_REQUEST, PULL_REQUEST_REVIEW, REPOSITORY]
      includeUserRepositories: false
      orderBy: {field: STARGAZERS, direction: DESC}
    ) {
      pageInfo { hasNextPage endCursor }
      edges {
        node {
          nameWithOwner
          isPrivate
          description
          primaryLanguage { name color }
        }
      }
    }
  }
}
"""

YEARS_QUERY = """
query($login: String!) {
  user(login: $login) {
    contributionsCollection { contributionYears }
  }
}
"""

CONTRIBUTIONS_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    contributionsCollection(from: $from, to: $to) {
      commitContributionsByRepository(maxRepositories: 100) {
        repository { nameWithOwner isPrivate }
        contributions(first: 1) { totalCount }
      }
      issueContributionsByRepository(maxRepositories: 100) {
        repository { nameWithOwner isPrivate }
        contributions(first: 1) { totalCount }
      }
      pullRequestContributionsByRepository(maxRepositories: 100) {
        repository { nameWithOwner isPrivate }
        contributions(first: 1) { totalCount }
      }
      pullRequestReviewContributionsByRepository(maxRepositories: 100) {
        repository { nameWithOwner isPrivate }
        contributions(first: 1) { totalCount }
      }
    }
  }
}
"""


def get_token():
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        token = subprocess.check_output(["gh", "auth", "token"], text=True).strip()
    return token


def graphql(token, query, variables):
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={
            "Authorization": f"bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "daierenao-profile",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.load(resp)
    if payload.get("errors"):
        raise RuntimeError(payload["errors"])
    return payload["data"]


def fetch_stars(token, name_with_owner):
    """Fetch stargazers through REST (GraphQL stargazers is forbidden to the Actions token)."""
    req = urllib.request.Request(
        f"https://api.github.com/repos/{name_with_owner}",
        headers={
            "Authorization": f"bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "daierenao-profile",
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.load(resp)
            return int(data.get("stargazers_count") or 0)
        except Exception as exc:  # noqa: BLE001
            print(f"Warning: could not fetch stars for {name_with_owner} (attempt {attempt + 1}/3): {exc}")
            if attempt == 2:
                return 0
            time.sleep(1.5 * (attempt + 1))


def fetch_contribution_counts(token):
    """Sum public commit/issue/PR/review contributions per repository, all years."""
    now = datetime.now(timezone.utc)
    try:
        data = graphql(token, YEARS_QUERY, {"login": LOGIN})
        years = data["user"]["contributionsCollection"]["contributionYears"] or [now.year]
    except Exception as exc:  # noqa: BLE001
        print(f"Warning: could not load contribution years: {exc}")
        years = [now.year]

    counts = {}
    fields = (
        "commitContributionsByRepository",
        "issueContributionsByRepository",
        "pullRequestContributionsByRepository",
        "pullRequestReviewContributionsByRepository",
    )
    for year in sorted(set(years)):
        date_from = f"{year}-01-01T00:00:00Z"
        date_to = now.strftime("%Y-%m-%dT%H:%M:%SZ") if year == now.year else f"{year}-12-31T23:59:59Z"
        try:
            data = graphql(token, CONTRIBUTIONS_QUERY, {"login": LOGIN, "from": date_from, "to": date_to})
        except Exception as exc:  # noqa: BLE001
            print(f"Warning: could not load contributions for {year}: {exc}")
            continue
        collection = data["user"]["contributionsCollection"]
        for field in fields:
            for entry in collection.get(field) or []:
                repo = entry["repository"]
                if repo.get("isPrivate"):
                    continue
                name = repo["nameWithOwner"]
                counts[name] = counts.get(name, 0) + int(entry["contributions"]["totalCount"])
    return counts


def fetch_projects(token):
    projects = []
    cursor = None
    while True:
        data = graphql(token, QUERY, {"login": LOGIN, "cursor": cursor})
        conn = data["user"]["repositoriesContributedTo"]
        for edge in conn["edges"]:
            node = edge["node"]
            if node.get("isPrivate"):
                continue
            lang = node.get("primaryLanguage") or {}
            projects.append(
                {
                    "name": node["nameWithOwner"],
                    "description": (node.get("description") or "").strip(),
                    "stars": 0,
                    "language": lang.get("name") or "",
                    "color": lang.get("color") or "#8b949e",
                    "contributions": 0,
                }
            )
        if not conn["pageInfo"]["hasNextPage"]:
            break
        cursor = conn["pageInfo"]["endCursor"]
    for project in projects:
        project["stars"] = fetch_stars(token, project["name"])

    # Counts are only attached to the public projects we list.
    try:
        counts = fetch_contribution_counts(token)
    except Exception as exc:  # noqa: BLE001
        print(f"Warning: could not load contribution counts: {exc}")
        counts = {}
    by_name = {project["name"].lower(): project for project in projects}
    for name, count in counts.items():
        project = by_name.get(name.lower())
        if project:
            project["contributions"] += count
    projects.sort(key=lambda p: (-p["stars"], p["name"].lower()))
    return projects


# ---- SVG helpers -----------------------------------------------------------

def esc(text):
    return html.escape(str(text), quote=True)


def compact(n):
    if n >= 100000:
        return f"{round(n / 1000):d}k"
    if n >= 1000:
        value = n / 1000
        text = f"{value:.1f}".rstrip("0").rstrip(".")
        return f"{text}k"
    return str(n)


def text_width(text, size, bold=False):
    """Rough text width estimate in px (good enough for truncation)."""
    total = 0.0
    for ch in text:
        cp = ord(ch)
        if cp > 0x2E80:
            total += size * 1.0
        elif ch in "ilI.,:;|!'`":
            total += size * 0.28
        elif ch in "mwMW@":
            total += size * 0.86
        elif ch == " ":
            total += size * 0.3
        elif ch.isupper():
            total += size * 0.68
        elif ch.isdigit():
            total += size * 0.56
        else:
            total += size * 0.54
    if bold:
        total *= 1.05
    return total


def truncate(text, size, max_width, bold=False):
    if text_width(text, size, bold) <= max_width:
        return text
    out = ""
    for ch in text:
        if text_width(out + ch + "…", size, bold) > max_width:
            break
        out += ch
    return out.rstrip() + "…"


PALETTES = {
    "light": {
        "text": "#1f2328",
        "muted": "#656d76",
        "subtle": "#8c959f",
        "row_bg": "#f6f8fa",
        "row_border": "#e4e9ee",
        "divider": "#d8dee4",
        "star": "#bf8700",
    },
    "dark": {
        "text": "#e6edf3",
        "muted": "#9198a1",
        "subtle": "#6e7681",
        "row_bg": "#161b22",
        "row_border": "#262c36",
        "divider": "#30363d",
        "star": "#e3b341",
    },
}


def render_svg(projects, theme_name):
    theme = PALETTES[theme_name]
    W = 850
    PAD = 26
    COLS = 2
    GAP_X = 16
    COL_W = (W - 2 * PAD - GAP_X) / COLS
    ROW_H = 42
    ROW_GAP = 6
    rows = (len(projects) + COLS - 1) // COLS

    title_y = 40
    subtitle_y = 58
    divider_y = 72
    grid_y = 86
    height = grid_y + rows * ROW_H + (rows - 1) * ROW_GAP + 42

    updated = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    total_contributions = sum(project["contributions"] for project in projects)

    def count_label(n):
        return f"{n:,} contribution" + ("" if n == 1 else "s")

    max_count_width = max((text_width(count_label(p["contributions"]), 10) for p in projects), default=0)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{height}" '
        f'viewBox="0 0 {W} {height}" role="img" '
        f'aria-labelledby="title desc" font-family="-apple-system, BlinkMacSystemFont, '
        f"'Segoe UI', 'Noto Sans', Helvetica, Arial, sans-serif\">",
        f'<title id="title">Public projects contributed to by {esc(LOGIN)}</title>',
        f'<desc id="desc">{esc(", ".join(p["name"] for p in projects))}</desc>',
        f'<text x="{PAD}" y="{title_y}" font-size="15.5" font-weight="700" '
        f'letter-spacing="1.6" fill="{theme["text"]}">CONTRIBUTED PROJECTS</text>',
        f'<text x="{W - PAD}" y="{title_y}" font-size="11.5" fill="{theme["muted"]}" '
        f'text-anchor="end">{len(projects)} public project{"s" if len(projects) != 1 else ""} · '
        f'{total_contributions:,} contributions</text>',
        f'<text x="{PAD}" y="{subtitle_y}" font-size="11.5" fill="{theme["muted"]}">'
        f"Open-source projects I've contributed to · public only, sorted by stars</text>",
        f'<line x1="{PAD}" y1="{divider_y}" x2="{W - PAD}" y2="{divider_y}" '
        f'stroke="{theme["divider"]}" stroke-width="1"/>',
    ]

    for idx, project in enumerate(projects):
        col = idx % COLS
        row = idx // COLS
        x = PAD + col * (COL_W + GAP_X)
        y = grid_y + row * (ROW_H + ROW_GAP)
        owner, _, repo = project["name"].partition("/")
        display_owner = owner + "/"

        stars_text = compact(project["stars"])
        star_area = 58
        name_max = COL_W - 22 - 12 - star_area - 10
        repo_max = name_max - text_width(display_owner, 12.5)
        repo_show = truncate(repo, 12.5, max(repo_max, 60), bold=True)
        if repo_show.endswith("…") and repo_max < 70:
            owner_show = truncate(display_owner, 12.5, name_max * 0.45)
            repo_show = truncate(repo, 12.5, name_max - text_width(owner_show, 12.5), bold=True)
        else:
            owner_show = display_owner

        desc_max = COL_W - 22 - 12 - max_count_width - 12
        desc = project["description"] or (project["language"] or "Public project")
        desc = " ".join(desc.split())
        desc_show = truncate(desc, 10, desc_max)

        n = project["contributions"]
        count_phrase = "" if n == 1 else "s"
        accent = project["color"]
        parts.extend(
            [
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{COL_W:.1f}" height="{ROW_H}" rx="9" '
                f'fill="{theme["row_bg"]}" stroke="{theme["row_border"]}" stroke-width="1"/>',
                f'<rect x="{x + 9:.1f}" y="{y + 11:.1f}" width="3.5" height="20" rx="1.75" '
                f'fill="{esc(accent)}"/>',
                f'<text x="{x + 20:.1f}" y="{y + 17:.1f}" font-size="12.5" fill="{theme["text"]}">'
                f'<tspan fill="{theme["muted"]}">{esc(owner_show)}</tspan>'
                f'<tspan font-weight="600">{esc(repo_show)}</tspan></text>',
                f'<text x="{x + COL_W - 12:.1f}" y="{y + 17:.1f}" font-size="10.5" '
                f'fill="{theme["muted"]}" text-anchor="end">'
                f'<tspan fill="{theme["star"]}">★</tspan> {esc(stars_text)}</text>',
                f'<text x="{x + 20:.1f}" y="{y + 33:.1f}" font-size="10" '
                f'fill="{theme["muted"]}">{esc(desc_show)}</text>',
                f'<text x="{x + COL_W - 12:.1f}" y="{y + 33:.1f}" font-size="10" '
                f'fill="{theme["muted"]}" text-anchor="end">'
                f'<tspan font-weight="600" fill="{theme["text"]}">{n:,}</tspan> contribution{count_phrase}</text>',
            ]
        )

    footer_y = height - 16
    parts.append(
        f'<text x="{PAD}" y="{footer_y}" font-size="10" fill="{theme["subtle"]}">'
        f"Public only · counts = commits + issues + PRs + reviews across all years · private excluded</text>"
    )
    parts.append(
        f'<text x="{W - PAD}" y="{footer_y}" font-size="10" fill="{theme["subtle"]}" '
        f'text-anchor="end">Updated {updated} UTC</text>'
    )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def main():
    token = get_token()
    projects = fetch_projects(token)
    print(f"Fetched {len(projects)} public contributed projects for {LOGIN}")
    for theme in ("light", "dark"):
        filename = f"contributed-projects-{theme}.svg"
        svg = render_svg(projects, theme)
        with open(filename, "w", encoding="utf-8") as fh:
            fh.write(svg)
        print(f"Wrote {filename} ({len(svg)} bytes)")


if __name__ == "__main__":
    main()
