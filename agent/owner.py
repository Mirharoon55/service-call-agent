"""The owner's page: who to call back, who drives where, and every call word for word."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from html import escape as e
from statistics import median

from .business import clock, shown
from .desk import Desk

STYLE = """
:root{--ink:#1d2624;--soft:#5d6a66;--line:#d9dfdc;--bg:#f3f5f4;--card:#fff;--copper:#a8480f;--red:#b3261e;--green:#1f6f4a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 "Segoe UI",system-ui,sans-serif}
main{max-width:1160px;margin:0 auto;padding:28px 24px 60px}h1{font-size:24px;margin:0}h2{font-size:18px;margin:0 0 12px}
header{display:flex;justify-content:space-between;align-items:baseline;gap:16px;flex-wrap:wrap;margin-bottom:22px}
header span,.soft{color:var(--soft)}.figures{display:grid;grid-template-columns:repeat(4,1fr);gap:1px;background:var(--line);
border:1px solid var(--line);border-radius:10px;overflow:hidden;margin-bottom:28px}.figures div{background:var(--card);padding:14px 18px}
.figures b{display:block;font-size:28px;line-height:1.2;font-variant-numeric:tabular-nums}.two{display:grid;grid-template-columns:1fr 1fr;gap:28px;margin-bottom:32px}
.box{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px 20px}.trouble{margin:0 0 22px;border-color:var(--red);color:var(--red)}.row{padding:12px 0;border-top:1px solid var(--line)}
.row:first-of-type{border-top:0;padding-top:0}.top{display:flex;justify-content:space-between;gap:12px;align-items:baseline}
.tag{font-size:13px;font-weight:600;color:var(--copper);white-space:nowrap}.tag.alarm{color:var(--red)}.tag.good{color:var(--green)}
a{color:inherit}button{font:inherit;font-size:14px;border:1px solid var(--line);background:none;border-radius:6px;padding:3px 10px;cursor:pointer}
button:hover{border-color:var(--ink)}h3{font-size:15px;margin:16px 0 4px}h3:first-of-type{margin-top:0}
details{border-top:1px solid var(--line)}details:first-of-type{border-top:0}summary{display:grid;grid-template-columns:150px 150px 1fr auto;gap:12px;padding:11px 0;cursor:pointer}
summary>span:nth-child(3){overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.talk{padding:4px 0 16px;max-width:70ch}
.talk p{margin:0 0 8px;padding-left:92px;position:relative}.talk p b{position:absolute;left:0;font-weight:600;font-size:14px;color:var(--soft)}
:focus-visible{outline:2px solid var(--copper);outline-offset:2px}
@media(max-width:800px){.two{grid-template-columns:1fr}.figures{grid-template-columns:1fr 1fr}summary{grid-template-columns:1fr auto}summary>span:nth-child(3){grid-column:1/-1;order:3}}
"""

ALARMS = ("gas alarm", "urgent")


def _when(stamp: str) -> str:
    t = datetime.fromisoformat(stamp)
    return f"{t:%a} {t:%b} {t.day}, {clock(f'{t:%H:%M}')}"


def _link(phone: str) -> str:
    return f'<a href="tel:{e(phone)}">{e(shown(phone))}</a>' if phone.startswith("+") else "No number"


def _tag(outcome: str) -> str:
    kind = " alarm" if outcome in ALARMS else " good" if outcome == "booked" else ""
    return f'<span class="tag{kind}">{e(outcome)}</span>'


def _sec(ms: int) -> str:
    return f"{ms / 1000:.1f} s"


def _p95(values: list[int]) -> int:
    ordered = sorted(values)
    return ordered[max(0, (len(ordered) * 95 + 99) // 100 - 1)]


def _turn_line(rows: list, sounds: list[int], words: list[int]) -> str:
    if not rows:
        return ""
    def pair(values: list[int]) -> str:
        if not values:
            return "median –, 95th percentile –"
        return f"median {_sec(median(values))}, 95th percentile {_sec(_p95(values))}"
    return (f'<p class="soft">{len(rows)} turns in the last 7 days: first sound {pair(sounds)}; '
            f'first words {pair(words)}.</p>')


def owner_page(desk: Desk, trouble: str = "") -> str:
    q = lambda sql, *a: desk.db.execute(sql, a).fetchall()
    now = desk.now()
    week = (now - timedelta(days=7)).isoformat(timespec="seconds")
    calls = q("SELECT * FROM calls WHERE started >= ? ORDER BY started DESC, rowid DESC LIMIT 200", week)
    booked = q("SELECT COUNT(*) n FROM visits WHERE made_at >= ? AND status = 'booked'", week)[0]["n"]
    waits = [r["wait_ms"] for r in q("SELECT wait_ms FROM lines WHERE at >= ? AND wait_ms IS NOT NULL", week)]
    turns = q("SELECT first_sound_ms, first_words_ms FROM turn_times WHERE at >= ?", week)
    sounds = [r["first_sound_ms"] for r in turns if r["first_sound_ms"] is not None]
    words = [r["first_words_ms"] for r in turns if r["first_words_ms"] is not None]
    leads = q("SELECT * FROM leads WHERE done = 0 ORDER BY why IN ('gas alarm','urgent') DESC, id DESC")
    visits = q("SELECT * FROM visits WHERE status = 'booked' AND day >= ? ORDER BY day, start, tech",
               now.date().isoformat())
    wait = f"{median(waits) / 1000:.1f} s" if waits else "–"
    figures = "".join(f"<div><b>{n}</b>{t}</div>" for n, t in (
        (len(calls), "calls and chats in 7 days"), (booked, "visits booked"), (len(leads), "to call back"),
        (wait, "until the first word")))
    turn_line = _turn_line(turns, sounds, words)

    lead_rows = "".join(
        f'<div class="row"><div class="top"><b>{e(l["name"]) or "No name"}</b>{_tag(l["why"])}</div>'
        f'<div>{e(l["what"])}</div><div class="top soft"><span>{_link(l["phone"])}'
        f' · {_when(l["at"])}</span><form method="post" action="/owner/leads/{l["id"]}/done"><button>Done</button></form>'
        f"</div></div>" for l in leads) or '<p class="soft">Nobody is waiting for a call.</p>'

    diary, last = "", None
    for v in visits:
        if v["day"] != last:
            d, last = date.fromisoformat(v["day"]), v["day"]
            diary += f"<h3>{d:%A}, {d:%B} {d.day}</h3>"
        note = f' <span class="soft">{e(v["note"])}</span>' if v["note"] else ""
        diary += (f'<div class="row"><div class="top"><b>{clock(v["start"])} to {clock(v["end"])}</b>'
                  f'<span class="tag">{e(v["tech"])}</span></div>'
                  f'<div>{e(desk.b.services[v["service"]].label.capitalize())}.{note}</div>'
                  f'<div class="soft">{e(v["name"])}, {e(v["street"])}, {e(v["zip"])} · {e(shown(v["phone"]))}</div></div>')

    call_rows = ""
    for c in calls:
        lines = q("SELECT who, text FROM lines WHERE call_id = ? ORDER BY rowid", c["id"])
        first = next((l["text"] for l in lines if l["who"] == "caller"), "said nothing")
        people = {"caller": "Visitor" if c["caller"] == "website" else "Caller", "assistant": "Assistant"}
        talk = "".join(f"<p><b>{people[l['who']]}</b>{e(l['text'])}</p>" for l in lines)
        call_rows += (f'<details><summary><span>{_when(c["started"])}</span><span class="soft">{e(shown(c["caller"]))}</span>'
                      f'<span>{e(first)}</span>{_tag(c["outcome"])}</summary><div class="talk">{talk}</div></details>')

    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Calls - {e(desk.b.name)}</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><style>{STYLE}</style></head><body><main>
<header><h1>{e(desk.b.name)}</h1><span>{now:%A}, {now:%B} {now.day}, {clock(f'{now:%H:%M}')}</span></header>
{f'<p class="box trouble">{e(trouble)}</p>' if trouble else ""}<div class="figures">{figures}</div>{turn_line}
<div class="two"><section class="box"><h2>Call back</h2>{lead_rows}</section>
<section class="box"><h2>Diary</h2>{diary or '<p class="soft">No visits yet.</p>'}</section></div>
<section class="box"><h2>Calls and chats</h2>{call_rows or '<p class="soft">No calls yet.</p>'}</section>
</main></body></html>"""
