#!/usr/bin/env python3
"""Build dist/dashboard.svg from live GitHub data + data/profile.json.

Stdlib only.
    GITHUB_TOKEN=... python scripts/generate_dashboard.py
    python scripts/generate_dashboard.py --demo     # offline preview, sample data
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from html import escape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "data", "profile.json")
OUT_PATH = os.path.join(ROOT, "dist", "dashboard.svg")
API = "https://api.github.com"
NOW = datetime.now(timezone.utc)
RECENT_DAYS = 30   # "currently building" + activity chart window
ACTIVE_DAYS = 90   # a stack item is "lit" if used in repos pushed this recently

BG, CARD, BORDER = "#0D1117", "#161B22", "#30363D"
TEXT, MUTED, ACCENT, GREEN = "#C9D1D9", "#8B949E", "#58A6FF", "#3FB950"
LANG_COLORS = {
    "Java": "#b07219", "Go": "#00ADD8", "Python": "#3572A5", "TypeScript": "#3178c6",
    "JavaScript": "#f1e05a", "C#": "#178600", "HTML": "#e34c26", "CSS": "#563d7c",
    "Shell": "#89e051", "C++": "#f34b7d", "C": "#555555", "Kotlin": "#A97BFF",
    "Rust": "#dea584", "PLpgSQL": "#336790",
}


# ----------------------------------------------------------------- data ----
def load_config():
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def gh(path, **params):
    url = API + path
    if params:
        url += "?" + "&".join(f"{k}={v}" for k, v in params.items())
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "profile-dashboard"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
            return json.load(r)
    except urllib.error.URLError as e:
        print(f"warn: {url}: {e}", file=sys.stderr)
        return None


def parse(ts):
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def norm(s):
    return re.sub(r"[^a-z0-9#+]", "", s.lower())


def tokens(text):
    words = [w for w in re.split(r"[^A-Za-z0-9#+.]+", text) if w]
    out = {norm(w) for w in words}
    out |= {norm(a + b) for a, b in zip(words, words[1:])}  # "spring" "boot" -> "springboot"
    return out


def graphql(query, variables):
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        return None
    req = urllib.request.Request(
        API + "/graphql", data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"Bearer {token}", "User-Agent": "profile-dashboard",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r).get("data")
    except urllib.error.URLError as e:
        print(f"warn: graphql: {e}", file=sys.stderr)
        return None


STATS_Q = """query($login:String!,$from:DateTime!,$to:DateTime!){user(login:$login){
contributionsCollection(from:$from,to:$to){totalCommitContributions totalPullRequestContributions
totalIssueContributions totalPullRequestReviewContributions
contributionCalendar{weeks{contributionDays{date contributionCount}}}}repositoriesContributedTo(first:1,contributionTypes:[COMMIT,ISSUE,PULL_REQUEST,REPOSITORY]){totalCount}}}"""


def fetch_stats(user, created_year, off):
    """All-time commits/PRs/issues/reviews + streaks, one GraphQL call per calendar year."""
    tot = Counter()
    days = {}
    contributed = 0
    for y in range(created_year, NOW.year + 1):
        to = min(NOW, datetime(y, 12, 31, 23, 59, 59, tzinfo=timezone.utc))
        data = graphql(STATS_Q, {"login": user, "from": f"{y}-01-01T00:00:00Z",
                                 "to": to.strftime("%Y-%m-%dT%H:%M:%SZ")})
        uu = (data or {}).get("user") or {}
        cc = uu.get("contributionsCollection")
        if not cc:
            return None
        contributed = (uu.get("repositoriesContributedTo") or {}).get("totalCount", contributed)
        tot["commits"] += cc["totalCommitContributions"]
        tot["prs"] += cc["totalPullRequestContributions"]
        tot["issues"] += cc["totalIssueContributions"]
        tot["reviews"] += cc["totalPullRequestReviewContributions"]
        for w in cc["contributionCalendar"]["weeks"]:
            for dd in w["contributionDays"]:
                days[dd["date"]] = dd["contributionCount"]
    today = (NOW + off).date()
    ordered = sorted(days)
    fmt = lambda x: f"{x:%b} {x.day}" + ("" if x.year == today.year else f", {x.year}")
    longest = run = 0
    prev = run_start = None
    best = (None, None)
    first = None
    for k in ordered:
        d = datetime.strptime(k, "%Y-%m-%d").date()
        if days[k] > 0:
            first = first or d
            if prev and (d - prev).days == 1:
                run += 1
            else:
                run, run_start = 1, d
            if run > longest:
                longest, best = run, (run_start, d)
            prev = d
        else:
            run, prev = 0, None
    cur, d = 0, today
    if days.get(d.isoformat(), 0) == 0:   # today not committed yet: streak is still alive
        d -= timedelta(days=1)
    cur_end = d
    while days.get(d.isoformat(), 0) > 0:
        cur += 1
        d -= timedelta(days=1)
    cur_range = f"{fmt(d + timedelta(days=1))} – {fmt(cur_end)}" if cur else "no active streak"
    long_range = f"{fmt(best[0])} – {fmt(best[1])}" if longest else "—"
    since = fmt(first) + (f", {first.year}" if first and first.year == today.year else "") if first else "—"
    year = sum(v for k, v in days.items() if k.startswith(str(today.year)))
    return {**tot, "total": sum(days.values()), "year": year, "year_label": today.year,
            "current": cur, "longest": longest, "contributed": contributed,
            "cur_range": cur_range, "long_range": long_range, "since": since}


# ------------------------------------------------------- stack detection ----
SKIP_LANGS = {"HTML", "CSS", "SCSS", "Dockerfile", "Makefile", "Batchfile", "PLpgSQL",
              "Jupyter Notebook", "Shell", "PowerShell"}
MANIFEST = re.compile(r"(^|/)(requirements[^/]*\.txt|pyproject\.toml|pom\.xml|build\.gradle(\.kts)?|"
                      r"package\.json|go\.mod|[^/]+\.csproj|docker-compose[^/]*\.ya?ml|Cargo\.toml)$", re.I)
TECH_RULES = [(name, re.compile(rx, re.I)) for name, rx in [
    ("Spring Boot", r"spring-boot|springframework\.boot"), ("FastAPI", r"\bfastapi\b"),
    ("Django", r"\bdjango\b"), ("Flask", r"\bflask\b"), ("Pydantic", r"\bpydantic\b"),
    ("SQLAlchemy", r"sqlalchemy"), ("Hono", r"[\"']hono[\"'/]"), ("Express", r"[\"']express[\"']"),
    ("React", r"[\"']react[\"']"), ("Next.js", r"[\"']next[\"']"), ("Tailwind CSS", r"tailwindcss"),
    ("PostgreSQL", r"postgres|psycopg|asyncpg|pgx|org\.postgresql"),
    ("MongoDB", r"mongodb|mongoose|pymongo|\bmotor\b"), ("Redis", r"\bredis|jedis|lettuce|ioredis"),
    ("RabbitMQ", r"rabbitmq|amqp|\bpika\b"), ("Kafka", r"kafka"), ("ChromaDB", r"chromadb"),
    ("LangChain", r"langchain"), ("scikit-learn", r"scikit-learn|sklearn"), ("PyTorch", r"\btorch\b"),
    ("Gin", r"gin-gonic"), ("ASP.NET Core", r"microsoft\.aspnetcore"),
    ("Hibernate/JPA", r"hibernate|spring-boot-starter-data-jpa"), ("JWT", r"jjwt|pyjwt|jsonwebtoken|golang-jwt"),
]]


def gh_raw(path):
    headers = {"Accept": "application/vnd.github.raw+json", "User-Agent": "profile-dashboard"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    try:
        with urllib.request.urlopen(urllib.request.Request(API + path, headers=headers), timeout=30) as r:
            return r.read(200_000).decode("utf-8", "ignore")
    except urllib.error.URLError:
        return ""


def detect_stack(user, repos, repo_langs, c30):
    """Infer technologies per repo from languages, topics, file names and dependency manifests."""
    uses = {}
    for r in repos:
        if parse(r["pushed_at"]) < NOW - timedelta(days=365):
            break
        techs = set()
        bytes_ = repo_langs.get(r["name"], {})
        tot = sum(bytes_.values()) or 1
        techs |= {k for k, v in bytes_.items() if v / tot >= 0.05 and k not in SKIP_LANGS}
        for topic in r.get("topics", []):
            techs |= {n for n, rx in TECH_RULES if rx.search(f'"{topic}"') or rx.search(topic)}
        tree = gh(f"/repos/{user}/{r['name']}/git/trees/{r.get('default_branch', 'HEAD')}", recursive=1) or {}
        paths = [e["path"] for e in tree.get("tree", []) if e.get("type") == "blob"
                 and not re.search(r"node_modules|/vendor/|/dist/", "/" + e["path"])]
        low = [p.lower() for p in paths]
        if any(p.endswith("dockerfile") or "docker-compose" in p for p in low):
            techs.add("Docker")
        if any(p.startswith(".github/workflows/") for p in low):
            techs.add("GitHub Actions")
        if any(p.endswith("tsconfig.json") for p in low):
            techs.add("TypeScript")
        manifests = sorted((p for p in paths if MANIFEST.search(p)), key=lambda p: p.count("/"))[:6]
        for m in manifests:
            text = gh_raw(f"/repos/{user}/{r['name']}/contents/{m}")
            techs |= {n for n, rx in TECH_RULES if rx.search(text)}
        for tname in techs:
            u = uses.setdefault(tname, {"repos": 0, "last": None, "first": None, "c30": 0})
            u["repos"] += 1
            u["c30"] += c30.get(r["name"], 0)
            pushed, created = parse(r["pushed_at"]), parse(r["created_at"])
            u["last"] = max(u["last"] or pushed, pushed)
            u["first"] = min(u["first"] or created, created)
    return uses


def derive(uses):
    """-> (stack names by recency, set of names used in last ACTIVE_DAYS, 'new to you' learning items)"""
    ranked = sorted(uses, key=lambda k: (uses[k]["last"], uses[k]["repos"]), reverse=True)
    active = {norm(k) for k in ranked if uses[k]["last"] >= NOW - timedelta(days=ACTIVE_DAYS)}
    fresh = [k for k in ranked if uses[k]["first"] >= NOW - timedelta(days=120) and uses[k]["c30"] > 0
             and k not in ("GitHub Actions", "Docker")]
    fresh.sort(key=lambda k: -uses[k]["c30"])
    top = max([uses[k]["c30"] for k in fresh], default=1)
    learn = [{"name": k, "progress": round(100 * uses[k]["c30"] / top),
              "label": f"{uses[k]['c30']} commits · 30d"} for k in fresh[:4]]
    return ranked, active, learn


def collect(user, cfg):
    profile = gh(f"/users/{user}")
    if not profile:
        sys.exit("GitHub API unreachable; refusing to publish an empty dashboard.")
    repos = gh(f"/users/{user}/repos", per_page=100, type="owner", sort="pushed") or []
    hidden = set(cfg.get("hide_repos", []))
    repos = [r for r in repos
             if not r["fork"] and r["name"].lower() != user.lower() and r["name"] not in hidden]

    ignore = set(cfg.get("ignore_languages", []))
    langs = Counter()
    repo_langs = {}
    for r in repos[:40]:
        rl = gh(f"/repos/{user}/{r['name']}/languages") or {}
        repo_langs[r["name"]] = rl
        for k, v in rl.items():
            if k not in ignore:
                langs[k] += v

    since = (NOW - timedelta(days=RECENT_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    off = timedelta(hours=cfg.get("utc_offset_hours", 0))
    recent, days = [], Counter()
    for r in repos:  # sorted by last push, newest first
        if parse(r["pushed_at"]) < NOW - timedelta(days=RECENT_DAYS):
            break
        commits = gh(f"/repos/{user}/{r['name']}/commits", author=user, since=since, per_page=100) or []
        if not commits:
            continue
        for c in commits:
            days[(parse(c["commit"]["author"]["date"]) + off).date()] += 1
        recent.append({
            "name": r["name"], "count": len(commits), "lang": r.get("language"),
            "msg": commits[0]["commit"]["message"].splitlines()[0],
        })
    recent.sort(key=lambda x: -x["count"])

    active = set()
    for r in repos:
        if parse(r["pushed_at"]) < NOW - timedelta(days=ACTIVE_DAYS):
            break
        active |= tokens(" ".join([r["name"], r.get("description") or "",
                                   r.get("language") or "", *r.get("topics", [])]))

    uses = detect_stack(user, repos[:40], repo_langs, {r["name"]: r["count"] for r in recent})
    stack_auto, active_auto, learn_auto = derive(uses)
    active |= active_auto

    return {
        "name": profile.get("name") or user, "bio": profile.get("bio") or "",
        "stack_auto": stack_auto, "learn_auto": learn_auto,
        "repos": len(repos), "stars": sum(r["stargazers_count"] for r in repos),
        "followers": profile.get("followers", 0), "langs": langs,
        "recent": recent, "days": days, "active": active,
        "stats": fetch_stats(user, int((profile.get("created_at") or "2020")[:4]),
                             timedelta(hours=cfg.get("utc_offset_hours", 0))),
    }


def demo(cfg):
    off = timedelta(hours=cfg.get("utc_offset_hours", 0))
    today = (NOW + off).date()
    days = Counter()
    for i in range(30):
        days[today - timedelta(days=i)] = [0, 3, 5, 2, 0, 7, 4, 1, 6, 2][i % 10]
    return {
        "repos": 14, "stars": 23, "followers": 41,
        "langs": Counter({"Java": 182000, "Python": 141000, "Go": 64000,
                          "TypeScript": 58000, "C#": 22000, "JavaScript": 9000}),
        "recent": [
            {"name": "demo-api", "count": 41, "lang": "Python", "msg": "feat: add checkout endpoint"},
            {"name": "demo-tracker", "count": 27, "lang": "Python", "msg": "fix: pagination on list view"},
            {"name": "demo-limiter", "count": 14, "lang": "Go", "msg": "test: sliding window edge cases"},
            {"name": "demo-bank", "count": 6, "lang": "Java", "msg": "refactor: ledger service"},
        ],
        "days": days, "name": "Saumik Talukdar", "bio": "",
        "stack_auto": ["Python", "FastAPI", "PostgreSQL", "Pydantic", "React", "Java", "Spring Boot",
                       "Redis", "Go", "Docker", "GitHub Actions", "TypeScript", "MongoDB", "Hono"],
        "learn_auto": [{"name": "Hono", "progress": 100, "label": "22 commits · 30d"},
                       {"name": "Pydantic", "progress": 55, "label": "12 commits · 30d"}],
        "stats": {"commits": 1240, "prs": 58, "issues": 17, "reviews": 9, "total": 1510,
                  "year": 812, "year_label": today.year, "current": 12, "longest": 34,
                  "contributed": 9, "cur_range": "Dec 9 – Dec 20", "long_range": "Mar 2 – Apr 4",
                  "since": "Jul 11, 2023"},
        "active": tokens("java spring-boot go python fastapi postgresql redis docker react"),
    }


# --------------------------------------------------------------- render ----
def trunc(s, n):
    return s if len(s) <= n else s[: n - 1] + "…"


def t(x, y, s, cls="lbl", anchor=None):
    a = f' text-anchor="{anchor}"' if anchor else ""
    return f'<text x="{x}" y="{y}" class="{cls}"{a}>{escape(str(s))}</text>'


def card(x, y, w, h, title, sub=""):
    s = f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{CARD}" stroke="{BORDER}"/>'
    s += t(x + 20, y + 32, title, "ct")
    if sub:
        s += t(x + w - 20, y + 32, sub, "mut", "end")
    return s


def chips(x, y, maxw, items, active, always):
    parts, cx, cy = [], 0, 0
    for it in items:
        w = round(len(it) * 7.3 + 22)
        if cx + w > maxw:
            cx, cy = 0, cy + 30
        on = norm(it) in active or it in always
        fill, stroke, col = ("#1F6FEB", ACCENT, ACCENT) if on else ("#21262D", BORDER, MUTED)
        fop = "0.2" if on else "1"
        parts.append(
            f'<rect x="{x + cx}" y="{y + cy}" width="{w}" height="24" rx="12" fill="{fill}" fill-opacity="{fop}" stroke="{stroke}"/>'
            f'<text x="{x + cx + w / 2}" y="{y + cy + 16}" class="chip" text-anchor="middle" fill="{col}">{escape(it)}</text>'
        )
        cx += w + 8
    return "".join(parts), cy + 24


def calc_rank(commits, prs, issues, reviews, stars, followers):
    """Same weighting scheme as github-readme-stats: -> (grade, top-percent)."""
    exp_cdf = lambda x: 1 - 2 ** -x
    ln_cdf = lambda x: x / (1 + x)
    parts = [(2, exp_cdf(commits / 1000)), (3, exp_cdf(prs / 50)), (1, exp_cdf(issues / 25)),
             (1, exp_cdf(reviews / 2)), (4, ln_cdf(stars / 50)), (1, ln_cdf(followers / 10))]
    rank = 1 - sum(w * v for w, v in parts) / 12
    pct = rank * 100
    levels = ["S", "A+", "A", "A-", "B+", "B", "B-", "C+", "C"]
    limits = [1, 12.5, 25, 37.5, 50, 62.5, 75, 87.5, 100]
    return next(l for l, t_ in zip(levels, limits) if pct <= t_), pct


def render(cfg, d):
    W = 900
    off = timedelta(hours=cfg.get("utc_offset_hours", 0))
    o = []
    add = o.append

    # header
    add(t(24, 46, d.get("name") or "Saumik Talukdar", "title"))
    add(t(24, 70, trunc(cfg.get("tagline") or d.get("bio") or "", 80), "sub"))
    stamp = f"live · updated {NOW.strftime('%d %b %Y %H:%M')} UTC"
    add(t(W - 24, 46, stamp, "mut", "end"))
    add(f'<circle class="pulse" cx="{W - 24 - len(stamp) * 6.6 - 12:.0f}" cy="42" r="4" fill="{GREEN}"/>')

    # stat tiles
    total30 = sum(r["count"] for r in d["recent"])
    tiles = [("Public repos", d["repos"]), ("Stars earned", d["stars"]),
             ("Commits · 30d", total30), ("Followers", d["followers"])]
    tw = (W - 32 - 3 * 16) / 4
    for i, (label, val) in enumerate(tiles):
        x = 16 + i * (tw + 16)
        add(f'<rect x="{x:.0f}" y="96" width="{tw:.0f}" height="72" rx="12" fill="{CARD}" stroke="{BORDER}"/>')
        add(t(f"{x + 20:.0f}", 134, val, "big"))
        add(t(f"{x + 20:.0f}", 156, label, "mut"))

    # github stats + rank + streak
    sy, sh = 188, 212
    st = d.get("stats")
    add(card(16, sy, 424, sh, "GITHUB STATS", "all time"))
    add(card(460, sy, 424, sh, "STREAK", "daily contributions"))
    circ = 2 * 3.14159265 * 42
    if st:
        cells = [("Commits", st["commits"]), ("Pull requests", st["prs"]),
                 ("Issues", st["issues"]), ("Code reviews", st["reviews"]),
                 ("Stars earned", d["stars"]), ("Contributed to", st["contributed"])]
        for i, (label, val) in enumerate(cells):
            cx0, cy0 = 36 + (i % 2) * 135, sy + 74 + (i // 2) * 48
            add(t(cx0, cy0, f"{val:,}", "big"))
            add(t(cx0, cy0 + 17, label, "mut"))
        grade, pct = calc_rank(st["commits"], st["prs"], st["issues"], st["reviews"],
                               d["stars"], d["followers"])
        add(f'<circle cx="368" cy="{sy + 104}" r="42" fill="none" stroke="#21262D" stroke-width="8"/>')
        add(f'<circle class="ring" cx="368" cy="{sy + 104}" r="42" fill="none" stroke="{ACCENT}" stroke-width="8" '
            f'stroke-linecap="round" stroke-dasharray="{circ * (100 - pct) / 100:.1f} {circ:.1f}" '
            f'transform="rotate(-90 368 {sy + 104})"/>')
        add(t(368, sy + 114, grade, "big", "middle"))
        add(t(368, sy + 180, f"Rank · top {max(1, round(pct))}%", "mut", "middle"))

        cur, lon = st["current"], st["longest"]
        frac = min(1.0, cur / lon) if lon else 0
        add(f'<circle cx="530" cy="{sy + 104}" r="42" fill="none" stroke="#21262D" stroke-width="8"/>')
        add(f'<circle class="ring" cx="530" cy="{sy + 104}" r="42" fill="none" stroke="{GREEN}" stroke-width="8" '
            f'stroke-linecap="round" stroke-dasharray="{circ * frac:.1f} {circ:.1f}" '
            f'transform="rotate(-90 530 {sy + 104})"/>')
        add(t(530, sy + 112, cur, "big", "middle"))
        add(t(530, sy + 180, "day streak", "mut", "middle"))
        rows = [("Current streak", f"{cur} days", st["cur_range"]),
                ("Longest streak", f"{lon} days", st["long_range"]),
                ("Contributions", f"{st['total']:,}", f"{st['since']} – present")]
        for i, (label, val, sub) in enumerate(rows):
            y0 = sy + 84 + i * 48
            add(t(610, y0, label, "mut"))
            add(t(864, y0, val, "nm", "end"))
            add(t(610, y0 + 17, sub, "mut"))
    else:
        add(t(36, sy + 80, "Stats appear after the first run in GitHub Actions", "mut"))

    # top languages
    cy, ch, cw = sy + sh + 16, 300, 424
    lx, rx = 16, 460
    add(card(lx, cy, cw, ch, "TOP LANGUAGES", "public repos"))
    langs = d["langs"].most_common(7)
    total = sum(d["langs"].values()) or 1
    top = langs[0][1] if langs else 1
    for i, (name, b) in enumerate(langs):
        y0 = cy + 68 + i * 32
        col = LANG_COLORS.get(name, MUTED)
        add(t(lx + 20, y0, trunc(name, 11), "lbl"))
        add(f'<rect x="{lx + 110}" y="{y0 - 10}" width="220" height="10" rx="5" fill="#21262D"/>')
        add(f'<rect class="grow" style="animation-delay:{i * 90}ms" x="{lx + 110}" y="{y0 - 10}" '
            f'width="{220 * b / top:.1f}" height="10" rx="5" fill="{col}"/>')
        add(t(lx + 342, y0, f"{100 * b / total:.1f}%", "mut"))
    if not langs:
        add(t(lx + 20, cy + 70, "No language data yet", "mut"))

    # currently building
    add(card(rx, cy, cw, ch, "CURRENTLY BUILDING", "last 30 days"))
    rec = d["recent"][:5]
    mx = max([r["count"] for r in rec], default=1)
    for i, r in enumerate(rec):
        y0 = cy + 68 + i * 46
        col = LANG_COLORS.get(r["lang"], MUTED)
        add(f'<circle cx="{rx + 25}" cy="{y0 - 4}" r="4" fill="{col}"/>')
        add(t(rx + 38, y0, trunc(r["name"], 24), "nm"))
        add(t(rx + cw - 20, y0, f"{r['count']} commit{'s' if r['count'] != 1 else ''}", "mut", "end"))
        add(t(rx + 20, y0 + 17, trunc(r["msg"], 52), "mut"))
        add(f'<rect class="grow" style="animation-delay:{i * 90}ms" x="{rx + 20}" y="{y0 + 24}" '
            f'width="{384 * r["count"] / mx:.1f}" height="3" rx="1.5" fill="{col}"/>')
    if not rec:
        add(t(rx + 20, cy + 70, "No public commits in the last 30 days", "mut"))

    # activity chart
    ay, ah = cy + ch + 16, 140
    add(card(16, ay, W - 32, ah, "COMMIT ACTIVITY"))
    today = (NOW + off).date()
    series = [d["days"].get(today - timedelta(days=29 - i), 0) for i in range(30)]
    peak = max(series + [1])
    add(t(W - 36, ay + 32, f"{total30} commits · {sum(1 for s in series if s)}/30 active days · peak {max(series)}/day",
          "mut", "end"))
    base = ay + ah - 34
    slot = (W - 72) / 30
    for i, c in enumerate(series):
        h = max(3, 56 * c / peak)
        op = 0.25 if c == 0 else 0.4 + 0.6 * c / peak
        add(f'<rect class="rise" style="animation-delay:{i * 25}ms" x="{36 + i * slot + (slot - 18) / 2:.1f}" '
            f'y="{base - h:.1f}" width="18" height="{h:.1f}" rx="3" fill="{ACCENT}" fill-opacity="{op:.2f}"/>')
    add(t(36, base + 20, "30 days ago", "mut"))
    add(t(W - 36, base + 20, "today", "mut", "end"))

    # stack + learning
    by = ay + ah + 16
    always = set(cfg.get("always_active", []))
    hide = {norm(x) for x in cfg.get("hide_stack", [])}
    stack, seen = [], set()
    for name in list(d.get("stack_auto", [])) + list(cfg.get("stack", [])):
        if norm(name) not in seen and norm(name) not in hide:
            seen.add(norm(name))
            stack.append(name)
    stack = stack[:24]
    chip_svg, chip_h = chips(lx + 20, by + 56, cw - 40, stack, d["active"], always)
    learn = (list(cfg.get("learning", [])) + d.get("learn_auto", []))[:5]
    bh = max(170, 56 + chip_h + 44, 60 + len(learn) * 40 + 16)
    add(card(lx, by, cw, bh, "TECH I KNOW", "auto-detected"))
    add(chip_svg)
    ly = by + bh - 16
    add(f'<circle cx="{lx + 25}" cy="{ly - 4}" r="4" fill="{ACCENT}"/>')
    add(t(lx + 36, ly, "used in the last 90 days", "mut"))
    add(f'<circle cx="{lx + 215}" cy="{ly - 4}" r="4" fill="#21262D" stroke="{BORDER}"/>')
    add(t(lx + 226, ly, "known, not recent", "mut"))

    add(card(rx, by, cw, bh, "CURRENTLY LEARNING", "new tech + goals"))
    for i, item in enumerate(learn):
        y0 = by + 66 + i * 40
        p = max(0, min(100, item.get("progress", 0)))
        add(t(rx + 20, y0, trunc(item["name"], 34), "lbl"))
        add(t(rx + cw - 20, y0, item.get("label") or f"{p}%", "mut", "end"))
        add(f'<rect x="{rx + 20}" y="{y0 + 8}" width="384" height="6" rx="3" fill="#21262D"/>')
        add(f'<rect class="grow" style="animation-delay:{i * 120}ms" x="{rx + 20}" y="{y0 + 8}" '
            f'width="{384 * p / 100:.1f}" height="6" rx="3" fill="{GREEN}"/>')

    H = by + bh + 16
    style = f"""
text{{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,'Liberation Mono',monospace}}
.title{{font-size:26px;font-weight:700;fill:#fff}}
.sub{{font-size:13px;fill:{MUTED}}}
.ct{{font-size:13px;font-weight:700;fill:{ACCENT};letter-spacing:1px}}
.lbl{{font-size:12px;fill:{TEXT}}}
.mut{{font-size:11px;fill:{MUTED}}}
.big{{font-size:26px;font-weight:700;fill:#fff}}
.nm{{font-size:13px;font-weight:700;fill:{TEXT}}}
.chip{{font-size:12px}}
.grow{{transform-box:fill-box;transform-origin:left;animation:gx 1.1s cubic-bezier(.2,.8,.2,1) both}}
.rise{{transform-box:fill-box;transform-origin:bottom;animation:gy .9s cubic-bezier(.2,.8,.2,1) both}}
.ring{{animation:rg 1.2s cubic-bezier(.2,.8,.2,1) both}}
.pulse{{animation:pl 2s ease-in-out infinite}}
@keyframes gx{{from{{transform:scaleX(0)}}to{{transform:scaleX(1)}}}}
@keyframes gy{{from{{transform:scaleY(0)}}to{{transform:scaleY(1)}}}}
@keyframes rg{{from{{stroke-dashoffset:264}}to{{stroke-dashoffset:0}}}}
@keyframes pl{{0%,100%{{opacity:1}}50%{{opacity:.25}}}}
"""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img">'
            f'<title>Developer dashboard: languages, current projects, commit activity, stack</title>'
            f'<style>{style}</style><rect width="{W}" height="{H}" rx="16" fill="{BG}" stroke="{BORDER}"/>'
            + "".join(o) + "</svg>")


def main():
    cfg = load_config()
    user = os.environ.get("GH_USER") or os.environ.get("GITHUB_REPOSITORY_OWNER") or cfg["github_user"]
    data = demo(cfg) if "--demo" in sys.argv else collect(user, cfg)
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        f.write(render(cfg, data))
    print(f"wrote {OUT_PATH}")


if __name__ == "__main__":
    main()