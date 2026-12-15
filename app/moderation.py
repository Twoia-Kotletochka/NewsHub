"""Read-only view of the publishing queue and its editorial checks."""

import json
from collections import Counter
from urllib.parse import urlencode

STATES = {
    "review": "На проверке",
    "queued": "Запланировано",
    "sent": "Опубликовано",
    "skipped": "Пропущено",
    "rejected": "Отклонено",
    "sending": "Передача",
    "obsolete": "Заменено",
}
REVIEW_REASON = """case when j.state in ('review','skipped') then
        case when j.version!=e.version then 'Материалы обновились'
             when json_extract(j.payload,'$.skip_reason') is not null then json_extract(j.payload,'$.skip_reason')
             when nullif(a.reason,'') is not null then a.reason
             when j.state='skipped' then 'Не прошла автопроверка или истёк срок'
             when json_extract(t.rule,'$.mode')='review' then 'По правилу площадки'
             else 'Без пометки' end end"""
PAGE_SIZE = 25
FILTERS = ("state", "reason", "target", "search")


def filters(query):
    return {key: query[key][:160] for key in FILTERS if query.get(key)}


def queue(c, query, tab, page):
    values = filters(query)
    state = values.get("state", "")
    if state not in STATES:
        state = ""
    reason = values.get("reason", "") if state in ("", "review", "skipped") else ""
    target = int(values.get("target", 0))
    search = values.get("search", "").strip().casefold()
    where, args = ["1"], []
    if target:
        where.append("j.target=?")
        args.append(target)
    if search:
        c.create_function("fold", 1, str.casefold)
        where.append("""instr(fold(json_extract(j.payload,'$.title')||' '||
            json_extract(j.payload,'$.body')), ?)""")
        args.append(search)
    source = """
        from jobs j join targets t on t.id=j.target
        join events e on e.id=j.event
        left join ai_checks a on a.event=j.event and a.version=j.version and a.lang=j.lang
        where """ + " and ".join(where)
    label = REVIEW_REASON
    counts, reasons = Counter(), Counter()
    for status, name, n in c.execute(
        f"select j.state,{label},count(*) {source} group by 1,2", args
    ):
        counts[status] += n
        if name and (not state or status == state):
            reasons[name] += n

    total = counts[state] if state else sum(counts.values())
    if state:
        source += " and j.state=?"
        args.append(state)
    if reason:
        total = reasons[reason]
        source += f" and ({label})=?"
        args.append(reason)
    page = min(page, max(0, (total - 1) // PAGE_SIZE))
    rows = c.execute(
        f"""
        select j.*, t.name, {label} reason, a.related, e.version current_version,
            (select title from events where id=a.related) related_title
        {source}
        order by (j.state='review') desc, j.id desc limit ? offset ?
    """,
        (*args, PAGE_SIZE, page * PAGE_SIZE),
    )
    jobs = [dict(row, story=json.loads(row["payload"])) for row in rows]
    scope = {k: v for k, v in values.items() if k in ("target", "search")}
    tabs = []
    for key, title in {"": "Все", **STATES}.items():
        if (
            key in ("sending", "obsolete", "review", "rejected", "skipped")
            and not counts[key]
            and state != key
        ):
            continue
        url = "?" + urlencode(dict(tab=tab, **scope, state=key)) + "#queue"
        tabs.append((key, title, counts[key] if key else sum(counts.values()), url))
    return dict(
        jobs=jobs,
        job_states=STATES,
        job_tabs=tabs,
        job_state=state,
        job_reason=reason,
        reasons=reasons.most_common(),
        job_target=target,
        job_total=total,
        page=page,
        job_next=(page + 1) * PAGE_SIZE < total,
    )
