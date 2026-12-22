"""Write the results as JSON and as a single self-contained HTML page."""

import json
from collections import Counter
from dataclasses import asdict
from html import escape
from pathlib import Path

ORDER = ["broken", "warning", "flaky", "safe", "pinned", "skipped"]
LABELS = {
    "broken": "Breaks",
    "warning": "New deprecation warnings",
    "flaky": "Unclear",
    "safe": "No breakage found",
    "pinned": "Not affected",
    "skipped": "Could not test",
}
SHOWN_FAILURES = 10

CSS = """
:root{--bg:#fbfaf7;--ink:#1d1f21;--soft:#5d6166;--line:#dcd9d1;--panel:#fff;--broken:#b3261e;--warning:#8a5a00;--safe:#1f6b3a}
@media(prefers-color-scheme:dark){:root{--bg:#16181a;--ink:#eceae5;--soft:#a5a9ae;--line:#33373b;--panel:#1e2124;--broken:#ff8a80;--warning:#f0bd5c;--safe:#7fd19b}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,sans-serif}
main{max-width:880px;margin:0 auto;padding:48px 20px 80px}
h1{font-size:30px;line-height:1.2;margin:0 0 8px;text-wrap:balance}
h2{font-size:15px;margin:44px 0 0;padding-bottom:8px;border-bottom:2px solid var(--ink)}
p{margin:0}.soft{color:var(--soft)}
article{padding:18px 0;border-bottom:1px solid var(--line)}
article header{display:flex;flex-wrap:wrap;gap:4px 16px;align-items:baseline;justify-content:space-between}
h3{font-size:18px;margin:0}a{color:inherit;text-underline-offset:3px}
.broken{color:var(--broken)}.warning{color:var(--warning)}.safe{color:var(--safe)}
.cause{margin-top:14px}
code,pre{font:13.5px/1.5 ui-monospace,Consolas,monospace}
code{overflow-wrap:anywhere}
pre{background:var(--panel);border:1px solid var(--line);padding:12px;margin:8px 0;overflow-x:auto;white-space:pre-wrap;overflow-wrap:anywhere}
details{margin-top:8px}summary{cursor:pointer}li{margin:4px 0}
"""


def ordered(results):
    return sorted(results, key=lambda r: (ORDER.index(r.status), -r.downloads))


def headline(results) -> str:
    count = Counter(r.status for r in results)
    tested = len(results) - count["skipped"] - count["pinned"]
    if not tested:
        return "No projects could be tested"
    return f"Breaks {count['broken']} of {tested} tested projects"


def first_line(failure) -> str:
    return failure.message.partition("\n")[0]


def group_failures(failures):
    """Group failures with the same cause, largest group first."""
    groups = {}
    for f in failures:
        key = (f.blame["file"], f.blame["symbol"]) if f.blame else first_line(f)
        groups.setdefault(key, []).append(f)
    return sorted(groups.values(), key=len, reverse=True)


def plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def describe(blame) -> str:
    return f"{blame['symbol']} was {blame['kind']} ({blame['file']}:{blame['line']})"


def _cause(group) -> str:
    first = group[0]
    if b := first.blame:
        title = (f"<p><strong><code>{escape(b['symbol'])}</code> was {b['kind']}</strong> in "
                 f"<code>{escape(b['file'])}:{b['line']}</code></p>"
                 f"<p class=soft>Likely cause, {b['confidence']} confidence: {escape(b['reason'])}.</p>")
    else:
        title = "<p><strong>Cause not identified</strong></p>"
    items = "".join(f"<li><code>{escape(f.id)}</code></li>" for f in group[:SHOWN_FAILURES])
    if len(group) > SHOWN_FAILURES:
        items += f"<li class=soft>and {len(group) - SHOWN_FAILURES} more</li>"
    return (f"<div class=cause>{title}<pre>{escape(first.message[:900])}</pre>"
            f"<details><summary>{len(group)} affected</summary><ul>{items}</ul></details>"
            f"<details><summary>Full error</summary><pre>{escape(first.text)}</pre></details></div>")


def _project(r) -> str:
    facts = []
    if r.passed:
        facts.append(f"{r.passed:,} tests passed before")
    if r.downloads:
        facts.append(f"{r.downloads:,} downloads")
    if r.commit:
        facts.append(f"commit {r.commit[:8]}")
    body = f"<p>{escape(r.reason)}</p>" if r.reason else ""
    body += "".join(_cause(g) for g in group_failures(r.failures))
    if r.unconfirmed:
        body += f"<p class=soft>{plural(r.unconfirmed, 'more failure')} not rerun.</p>"
    if r.flaky:
        body += f"<p class=soft>{plural(len(r.flaky), 'failure')} ignored as flaky.</p>"
    if r.notes:
        body += "<details><summary>Setup notes</summary><ul>" + "".join(f"<li>{escape(n)}</li>" for n in r.notes) + "</ul></details>"
    if r.detail:
        body += f"<details><summary>Output</summary><pre>{escape(r.detail)}</pre></details>"
    return (f"<article><header><h3><a href='{escape(r.repo, quote=True)}'>{escape(r.name)}</a></h3>"
            f"<p class=soft>{' · '.join(map(escape, facts))}</p></header>{body}</article>")


def to_html(meta: dict, results) -> str:
    sections = ""
    for status in ORDER:
        if rows := [r for r in ordered(results) if r.status == status]:
            sections += f"<section><h2 class={status}>{LABELS[status]} ({len(rows)})</h2>{''.join(map(_project, rows))}</section>"
    title = f"{meta['package']} {meta['candidate']}"
    dated = f" Projects as of {escape(meta['as_of'])}." if meta.get("as_of") else ""
    return (f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>Ripple: {escape(title)}</title><style>{CSS}</style><main><h1>{escape(title)}: {escape(headline(results).lower())}</h1>"
            f"<p class=soft>Compared with {escape(meta['baseline'])} on Python {escape(meta['python'])}.{dated} "
            f"Only failures that repeated, and that pass with {escape(meta['baseline'])}, are counted.</p>{sections}</main></html>")


def _md(text: str) -> str:
    """Make text from other projects safe inside a Markdown table cell."""
    text = escape(" ".join(text.split())[:300], quote=False)
    for char in "\\`|[]*_~@":
        text = text.replace(char, f"&#{ord(char)};")
    return text


def to_markdown(meta: dict, results) -> str:
    lines = [f"## {_md(meta['package'])} {_md(meta['candidate'])}: {headline(results).lower()}", "",
             f"Compared with {_md(meta['baseline'])} on Python {meta['python']}.", "",
             "| Project | Result | Details |", "|---|---|---|"]
    for r in ordered(results):
        details = [_md(r.reason)] if r.reason else []
        for group in group_failures(r.failures):
            b = group[0].blame
            details.append(f"{plural(len(group), 'failure')}: {_md(describe(b) if b else first_line(group[0]))}")
        lines.append(f"| {_md(r.name)} | {LABELS[r.status]} | {'<br>'.join(details)} |")
    return "\n".join(lines) + "\n"


def write(out: Path, meta: dict, results) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    data = {**meta, "results": [asdict(r) for r in ordered(results)]}
    (out / "report.json").write_text(json.dumps(data, indent=2), "utf-8")
    (out / "report.md").write_text(to_markdown(meta, results), "utf-8")
    page = out / "report.html"
    page.write_text(to_html(meta, results), "utf-8")
    return page
