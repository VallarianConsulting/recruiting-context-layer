"""The seeded sample-world generator.

One seed produces the whole world, byte for byte: every timestamp is derived
from a fixed anchor (never the wall clock), every id is a uuid5 of the seed,
and every random choice comes from a single `random.Random(seed)` stream in a
fixed call order. That is what makes the world reproducible and what the
determinism tests check.

The world is written to one output tree; the ground truth (identity clusters
for M3, held-out labels for M4) is written to a separate tree. World outputs
carry NO candidate ground-truth identifiers — a test checks that leak.
(Firm staff ARE world-visible in firm_staff.jsonl: they are the firm's own
roster, not the identity-resolution challenge.)

Counts at the default scale (the spec's M1 numbers):
3,000 candidates, 40 client companies, 120 searches, 20,000 emails,
3,000 meetings, 600 interview transcripts (Zoom VTT and CoRecruit JSON).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import random
import uuid
from datetime import datetime, timedelta, timezone

from . import documents, pools

# Fixed anchor: every timestamp in the world is derived from this, so two runs
# with the same seed are byte-identical regardless of when they run.
ANCHOR = datetime(2026, 12, 1, tzinfo=timezone.utc)

FIRM_NAME = "Harborlight Search Partners"

_NS = uuid.uuid5(uuid.NAMESPACE_URL, "recruiting-context-layer")


@dataclasses.dataclass(frozen=True)
class Scale:
    candidates: int = 3000
    companies: int = 40
    searches: int = 120
    emails: int = 20000
    meetings: int = 3000
    transcripts: int = 600
    # 60 staff x 600-record cap covers the spec's email volume (~32k
    # staff-facing records at 20,000 emails); see RecordBudget.
    staff: int = 60
    labeled_documents: int = 200


# A small scale for the structural tests (fast); the counts test uses DEFAULT.
SMALL = Scale(
    candidates=60, companies=8, searches=6, emails=400,
    meetings=60, transcripts=12, staff=5, labeled_documents=20,
)

DEFAULT = Scale()

STAGE_WEIGHTS = [
    ("sourced", 0.25), ("screening", 0.20), ("interview", 0.20),
    ("offer", 0.05), ("rejected", 0.20), ("withdrew", 0.10),
]

# Salary bands per seniority tier (whole currency units per year). Searches
# carry them so the bench's hard rules (compensation floor vs ceiling) and the
# wants domain have something to compare against.
SALARY_BANDS = {
    "c_suite": (280000, 450000),
    "vp": (200000, 300000),
    "director": (150000, 230000),
    "senior": (110000, 170000),
}

LEVER_STAGE_STATUS = {
    "sourced": "Submitted",
    "screening": "Screening",
    "interview": "Interview",
    "offer": "Offer",
    "hired": "Hired",
    "rejected": "Rejected",
    "withdrew": "Withdrew",
}


def _id(seed: int, kind: str, n: int) -> str:
    return str(uuid.uuid5(_NS, f"rcl|{seed}|{kind}|{n:06d}"))


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _typo(text: str, rng: random.Random) -> str:
    """One deterministic character-level misspelling of a name."""
    if len(text) < 3:
        return text
    op = rng.randint(0, 2)
    i = rng.randint(0, len(text) - 2)
    if op == 0:  # swap adjacent characters
        return text[:i] + text[i + 1] + text[i] + text[i + 2:]
    if op == 1:  # drop a character
        return text[:i] + text[i + 1:]
    return text[:i] + text[i] + text[i:]  # double a character


def _nick_flag(seed: int, n: int) -> bool:
    """A stable per-person boolean for nickname assignment, independent of
    call order: the same person gets the same flag in every context."""
    return uuid.uuid5(_NS, f"rcl|{seed}|nickname|{n:06d}").int % 2 == 0


class Person:
    """A candidate or a member of the search firm's own staff."""

    def __init__(self, seed: int, n: int, kind: str, first: str, last: str):
        self.person_id = _id(seed, "person", n)
        self.n = n
        self.kind = kind  # "candidate" | "staff"
        self.first = first
        self.last = last
        self.nickname = pools.NICKNAMES.get(first) if _nick_flag(seed, n) else None
        # Filled in by make_people.
        self.email_personal: str | None = None
        self.email_work: str | None = None
        self.phone: str | None = None
        self.city: tuple[str, str, str] | None = None
        self.title: str | None = None
        self.company: str | None = None
        self.prev_title: str | None = None
        self.prev_company: str | None = None
        self.prev_change_days_ago: int | None = None
        self.linkedin: str | None = None
        self.lever_id: str | None = None
        # Permanent identity (spec, cross-cutting): uuid + readable code,
        # assigned at first sight, never reused.
        self.id_code: str | None = None
        self.tier: str | None = None
        # M4 facts (candidates only), built once, used by every document.
        self.facts: dict = {}
        # Ground-truth identity observations (never written to world files).
        self.records: list[dict] = []


def name_variant(rng: random.Random, person: Person) -> str:
    """The name as it appears in one record: canonical, nickname, or typo'd."""
    first = person.first
    if person.nickname and rng.random() < 0.35:
        first = person.nickname
    if rng.random() < 0.12:
        first = _typo(first, rng)
    last = person.last
    if rng.random() < 0.06:
        last = _typo(last, rng)
    return f"{first} {last}"


def email_variant(rng: random.Random, person: Person) -> str:
    """One of the person's two emails, occasionally with a typo'd domain."""
    emails = [e for e in (person.email_personal, person.email_work) if e]
    email = rng.choice(emails)
    if rng.random() < 0.03:
        local, _, _domain = email.rpartition("@")
        domain = rng.choice(["gmial.com", "gmai.com", "outlok.com", "yahooo.com", "protonm.com"])
        email = f"{local}@{domain}"
    return email


# Records per person stay realistic: the old generator let the busiest staff
# accumulate thousands of identities (a Managing Partner carried 2,654 records
# at spec scale — 3.5M identity pairs from one person), which blew up pair
# counts and read wrong for a search firm. Caps are enforced at assignment
# time (who appears in which message/meeting), so world files and ground truth
# stay consistent by construction.
MAX_RECORDS_PER_STAFF = 600
MAX_RECORDS_PER_CANDIDATE = 200


class RecordBudget:
    """Per-person record caps, reserved at assignment time.

    Every slot that puts a person into a world file (email sender/receiver,
    meeting attendee, transcript speaker) reserves budget first; a person at
    their cap is never picked again. Picks are random among people with room,
    so the same seed always produces the same world.
    """

    def __init__(self, people: list[Person]):
        self._cap = {
            p.person_id: (
                MAX_RECORDS_PER_STAFF if p.kind == "staff"
                else MAX_RECORDS_PER_CANDIDATE
            )
            for p in people
        }
        self._used = {p.person_id: len(p.records) for p in people}

    def room(self, person: Person, n: int = 1) -> bool:
        pid = person.person_id
        return self._used[pid] + n <= self._cap[pid]

    def take(self, person: Person, n: int = 1) -> bool:
        """Reserve n records; False (and no change) when the cap is reached."""
        if not self.room(person, n):
            return False
        self._used[person.person_id] += n
        return True

    def pick(self, rng: random.Random, pool: list[Person], n: int = 1) -> Person | None:
        """Random pool member with room for n records, reserving them."""
        eligible = [p for p in pool if self.room(p, n)]
        if not eligible:
            return None
        person = rng.choice(eligible)
        self._used[person.person_id] += n
        return person


def make_companies(seed: int, rng: random.Random, scale: Scale) -> list[dict]:
    # Every industry in play gets at least two companies (round-robin over a
    # pool sized companies//2): the fits criterion requires industry match
    # AND not-employed-by-the-client, and an industry with a single company
    # would mark zero right fits — the benchmark grades against nothing.
    n_industries = max(2, min(len(pools.INDUSTRIES), scale.companies // 2))
    industry_pool = pools.INDUSTRIES[:n_industries]
    companies = []
    used: set[str] = set()
    while len(companies) < scale.companies:
        prefix = rng.choice(pools.COMPANY_PREFIXES)
        suffix = rng.choice(pools.COMPANY_SUFFIXES)
        form = rng.choice(pools.COMPANY_FORMS)
        name = form.format(prefix=prefix, suffix=suffix)
        if name in used:
            continue
        used.add(name)
        slug = (prefix + suffix).lower()
        companies.append({
            "id": _id(seed, "company", len(companies)),
            "name": name,
            "domain": f"{slug}.com",
            "industry": industry_pool[len(companies) % n_industries],
            "city": rng.choice(pools.CITIES)[0],
            "country": rng.choice(pools.CITIES)[2],
            "employee_count": rng.choice([45, 120, 300, 850, 2400, 9000]),
        })
    return companies


def make_people(
    seed: int, rng: random.Random, scale: Scale, companies: list[dict]
) -> tuple[list[Person], list[Person]]:
    staff: list[Person] = []
    candidates: list[Person] = []
    used_names: set[tuple[str, str]] = set()
    code_n = 0  # permanent readable codes, C-000001 upward, never reused

    def assign_code(p: Person) -> None:
        nonlocal code_n
        code_n += 1
        p.id_code = f"C-{code_n:06d}"

    def unique_name() -> tuple[str, str]:
        for _ in range(500):
            first = rng.choice(pools.FIRST_NAMES)
            last = rng.choice(pools.LAST_NAMES)
            if (first, last) not in used_names:
                used_names.add((first, last))
                return first, last
        raise RuntimeError("name pool exhausted; enlarge pools.FIRST_NAMES/LAST_NAMES")

    for n in range(scale.staff):
        first, last = unique_name()
        p = Person(seed, n, "staff", first, last)
        assign_code(p)
        local = f"{first}.{last}".lower()
        p.email_personal = f"{local}@{pools.FIRM_DOMAIN}"
        p.email_work = p.email_personal
        p.phone = f"+1-555-{2000 + p.n}"
        p.city = rng.choice(pools.CITIES)
        p.title = rng.choice(pools.RECRUITER_TITLES)
        staff.append(p)

    tiers = ["vp", "c_suite", "director", "senior"]
    tier_weights = [0.25, 0.10, 0.30, 0.35]
    for i in range(scale.candidates):
        n = scale.staff + i
        first, last = unique_name()
        p = Person(seed, n, "candidate", first, last)
        assign_code(p)
        p.lever_id = _id(seed, "lever_candidate", i)
        local = f"{first}.{last}".lower()
        provider = rng.choice(pools.EMAIL_PROVIDERS)
        p.email_personal = f"{local}@{provider}"
        company = rng.choice(companies)
        tier = rng.choices(tiers, weights=tier_weights)[0]
        p.tier = tier
        p.title = rng.choice(pools.TITLES_BY_SENIORITY[tier])
        p.company = company["name"]
        # Two emails per person, always: the personal one and a work one at
        # the current employer.
        work_style = rng.randint(0, 2)
        if work_style == 0:
            p.email_work = f"{first.lower()}@{company['domain']}"
        elif work_style == 1:
            p.email_work = f"{local}@{company['domain']}"
        else:
            p.email_work = f"{first.lower()}{last.lower()}@{company['domain']}"
        p.phone = f"+1-555-{3000 + i}"
        p.city = rng.choice(pools.CITIES)
        if rng.random() < 0.7:
            p.linkedin = (
                f"https://www.linkedin.com/in/{first.lower()}-{last.lower()}-{rng.randint(1000, 9999)}"
            )
        # Job changes: a previous employer and title, with a change date.
        if rng.random() < 0.25:
            prev = rng.choice([c for c in companies if c["name"] != company["name"]])
            p.prev_company = prev["name"]
            p.prev_title = rng.choice(pools.TITLES_BY_SENIORITY[rng.choice(tiers)])
            p.prev_change_days_ago = rng.randint(200, 900)
        # M4 facts, deterministic per person.
        base = {"vp": 230, "c_suite": 290, "director": 180, "senior": 160}[tier]
        lo = base + rng.randint(-10, 10)
        hi = lo + rng.randint(20, 60)
        relocating = rng.random() < 0.5
        other_city = rng.choice([c for c in pools.CITIES if c[0] != p.city[0]])
        p.facts = {
            "current_title": p.title,
            "current_company": p.company,
            "compensation": (lo, hi),
            "notice_period": rng.choice([2, 4, 4, 6, 8, 8, 12]),
            "location": f"{p.city[0]}, {p.city[1]}",
            "relocation": "open to relocating" if relocating else "not relocating",
            "relocation_city": f"{other_city[0]}, {other_city[1]}",
            "interest_level": rng.choices(["high", "medium", "low"], weights=[0.3, 0.5, 0.2])[0],
            "objections": rng.sample(pools.OBJECTIONS, k=rng.randint(1, 2)),
            "skills": rng.sample(pools.SKILLS, k=2),
        }
        candidates.append(p)
    return staff, candidates


def mention_context(
    rng: random.Random, person: Person, occurred: datetime
) -> tuple[str | None, str | None] | None:
    """The (title, company) a document would state for this person at a date.

    Job-changers' older documents can carry the previous employer — that is
    part of the deliberate messiness. Labeled documents never hit this path
    (they are recent and always state current facts).
    """
    if person.prev_company and person.prev_change_days_ago is not None:
        change = ANCHOR - timedelta(days=person.prev_change_days_ago)
        if occurred < change and rng.random() < 0.5:
            return person.prev_title, person.prev_company
    return person.title, person.company


def make_searches(
    seed: int,
    rng: random.Random,
    scale: Scale,
    companies: list[dict],
    candidates: list[Person],
    staff: list[Person],
) -> list[dict]:
    searches = []
    lead_pool = [
        s for s in staff
        if s.title in ("Partner", "Principal Recruiter", "Managing Partner", "Senior Recruiter")
    ] or staff
    for n in range(scale.searches):
        company = rng.choice(companies)
        tier = rng.choice(["vp", "c_suite", "director", "senior"])
        role = rng.choice(pools.TITLES_BY_SENIORITY[tier])
        status = rng.choices(["open", "filled", "cancelled"], weights=[0.40, 0.35, 0.25])[0]
        opened_days_ago = rng.randint(30, 540)
        opened = ANCHOR - timedelta(days=opened_days_ago)
        closed = None
        if status in ("filled", "cancelled"):
            closed = opened + timedelta(days=rng.randint(10, 120))
            if closed > ANCHOR:
                closed = ANCHOR - timedelta(days=rng.randint(0, 10))
        lead = rng.choice(lead_pool)
        pipeline_size = rng.randint(5, min(40, len(candidates)))
        picked = rng.sample(candidates, k=pipeline_size)
        pipeline = []
        for cand in picked:
            stage = rng.choices(
                [s for s, _ in STAGE_WEIGHTS], weights=[w for _, w in STAGE_WEIGHTS]
            )[0]
            if status == "open" and stage == "hired":
                stage = "offer"
            pipeline.append({
                "person": cand,
                "stage": stage,
                "score": rng.randint(40, 98),
                "application_id": _id(seed, "application", n * 1000 + len(pipeline)),
            })
        # A filled search has exactly one hire; the rest of the hires become rejections.
        if status == "filled":
            hires = [e for e in pipeline if e["stage"] == "hired"]
            if not hires:
                pipeline[rng.randrange(len(pipeline))]["stage"] = "hired"
            else:
                for extra in hires[1:]:
                    extra["stage"] = "rejected"
        salary_lo, salary_hi = SALARY_BANDS[tier]
        searches.append({
            "id": _id(seed, "search", n),
            "company": company,
            "role": role,
            "tier": tier,
            "status": status,
            "opened": opened,
            "closed": closed,
            "lead": lead,
            "pipeline": pipeline,
            # the role's location, pay band and target start — the bench's
            # hard rules and wants domain read these
            "location": rng.choice(pools.CITIES)[0],
            "salary_min": salary_lo,
            "salary_max": salary_hi,
            "timing": f"target start {_iso(opened + timedelta(days=rng.randint(60, 120)))}",
        })
    return searches


def _make_label(
    document_id: str, source: str, fmt: str, person: Person, fields: list[str]
) -> dict:
    facts = person.facts
    lo, hi = facts["compensation"]
    values = {
        "current_title": facts["current_title"],
        "current_company": facts["current_company"],
        "compensation": f"${lo}-{hi}k",
        "notice_period": f"{facts['notice_period']} weeks",
        "location": facts["location"],
        "relocation": facts["relocation"],
        "interest_level": facts["interest_level"],
        "objections": facts["objections"],
        "skills": facts["skills"],
    }
    return {
        "document_id": document_id,
        "source": source,
        "format": fmt,
        "held_out": True,
        "person_id": person.person_id,
        "person_ref": person.lever_id or person.email_personal,
        "fields": {f: values[f] for f in fields},
    }


def _labeled_fields(rng: random.Random) -> list[str]:
    fields = rng.sample(list(documents.FACT_FIELDS), k=rng.randint(2, 4))
    if "current_title" in fields or "current_company" in fields:
        fields = sorted(set(fields) | {"current_title", "current_company"})
    return fields


def make_emails(
    seed: int,
    rng: random.Random,
    scale: Scale,
    staff: list[Person],
    candidates: list[Person],
    searches: list[dict],
    budget: RecordBudget,
) -> tuple[list[dict], list[dict]]:
    """Two passes so the labeled set can be chosen among candidate-sent emails.

    Pass 1 fixes structure (who, when, thread, subject). Pass 2 writes bodies;
    labeled emails get their M4 facts stated. Returns (emails, labels).
    """
    n = scale.emails
    labeled_target = min(int(round(scale.labeled_documents * 0.6)), max(n // 4, 1))

    # Pass 1: structure. Conversations are kept per kind so a thread's
    # participants always match its kind.
    convos: dict[str, list[dict]] = {"candidate_recruiter": [], "internal": []}
    internal_staff = [s for s in staff if s.title != "Executive Assistant"] or staff
    # A deck so every candidate sends at least one email before the picks go
    # back to random — a candidate who never mails the firm has no skills or
    # wants text in the corpus at all.
    sender_deck = rng.sample(candidates, len(candidates))
    deck_i = 0
    metas: list[dict] = []
    for i in range(n):
        kind = rng.choices(["candidate_recruiter", "internal"], weights=[0.7, 0.3])[0]
        pool = convos[kind]
        thread_id = None
        if pool and rng.random() < 0.55:
            convo = rng.choice(pool)
            # a thread only continues while both of its people have room —
            # and each continuation email RESERVES a record for each of them
            if budget.room(convo["sender"]) and budget.room(convo["receiver"]):
                budget.take(convo["sender"])
                budget.take(convo["receiver"])
                thread_id = convo["thread_id"]
        if thread_id is None:
            if kind == "internal":
                sender = budget.pick(rng, internal_staff)
                receiver = budget.pick(
                    rng, [s for s in internal_staff if s is not sender] or internal_staff
                )
                search = None
            else:
                if deck_i < len(sender_deck):
                    sender = sender_deck[deck_i]
                    deck_i += 1
                    if not budget.take(sender):   # defensive: deck people have room
                        sender = budget.pick(rng, candidates)
                else:
                    sender = budget.pick(rng, candidates)
                search = rng.choice(searches)
                # Candidate mail spreads across all staff with room, not just
                # the search's lead — leads used to accumulate thousands of
                # identities while the rest of the firm saw few.
                receiver = budget.pick(rng, staff)
            thread_id = _id(seed, "thread", len(metas))
            pool.append({"thread_id": thread_id, "sender": sender, "receiver": receiver, "search": search})
        else:
            sender, receiver, search = convo["sender"], convo["receiver"], convo["search"]
        if sender is None or receiver is None:
            raise RuntimeError(
                "record caps exhausted — caps cannot cover the email volume"
            )
        occurred = ANCHOR - timedelta(
            days=rng.randint(0, 1000), hours=rng.randint(0, 14), minutes=rng.randint(0, 59)
        )
        metas.append({
            "i": i,
            "id": _id(seed, "email", i),
            "thread_id": thread_id,
            "kind": kind,
            "sender": sender,
            "receiver": receiver,
            "search": search,
            "occurred": occurred,
        })

    # Choose labeled emails among candidate-sent ones.
    candidate_sent = [m["i"] for m in metas if m["kind"] == "candidate_recruiter"]
    labeled = (
        set(rng.sample(candidate_sent, min(labeled_target, len(candidate_sent))))
        if candidate_sent else set()
    )

    # Pass 2: bodies + labels + ground-truth observations.
    emails: list[dict] = []
    labels: list[dict] = []
    for m in metas:
        sender, receiver, search, occurred = m["sender"], m["receiver"], m["search"], m["occurred"]
        sender_name = name_variant(rng, sender)
        receiver_name = name_variant(rng, receiver)
        sender_email = email_variant(rng, sender)
        receiver_email = email_variant(rng, receiver)
        if m["kind"] == "internal":
            subject = rng.choice([
                f"{FIRM_NAME} — search notes",
                "Search standup notes",
                "Debrief: pipeline hygiene",
                "Week planning",
                f"{FIRM_NAME} — ops",
            ])
        else:
            subject = rng.choice([
                f"{search['role']} — next steps",
                f"Following up: {search['company']['name']} {search['role']}",
                f"Interview schedule — {search['role']}",
                f"Your note re: {search['company']['name']}",
            ])
        if m["i"] in labeled and sender.kind == "candidate":
            fields = _labeled_fields(rng)
            body = documents.email_body(
                rng, f"Hi {receiver_name.split()[0]},", f"Best,\n{sender_name}",
                facts=sender.facts, fields=fields,
            )
            labels.append(_make_label(m["id"], "gmail", "plain", sender, fields))
        else:
            body = documents.email_body(rng, f"Hi {receiver_name.split()[0]},", f"Best,\n{sender_name}")
            if rng.random() < 0.4:
                ctx = mention_context(rng, sender, occurred)
                if ctx and ctx[0]:
                    body += f"\n\n(For context: {ctx[0]} at {ctx[1]}.)"
        if sender.kind == "candidate":
            body += "\n\n" + documents.candidate_background(rng, sender.facts)
        emails.append({
            "id": m["id"],
            "threadId": m["thread_id"],
            "from": {"name": sender_name, "email": sender_email},
            "to": [{"name": receiver_name, "email": receiver_email}],
            "date": _iso(occurred),
            "subject": subject,
            "snippet": body.split("\n")[0][:120],
            "body": body,
            "search_id": search["id"] if search else None,
        })
        for role, person, pname, pemail in (
            ("from", sender, sender_name, sender_email),
            ("to", receiver, receiver_name, receiver_email),
        ):
            person.records.append({
                "source": "gmail",
                "source_record_id": f"{m['id']}:{role}",
                "kind": "message_participant",
                "name_variant": pname,
                "email_used": pemail,
                "occurred_at": _iso(occurred),
            })
    return emails, labels


def make_meetings(
    seed: int,
    rng: random.Random,
    scale: Scale,
    staff: list[Person],
    candidates: list[Person],
    searches: list[dict],
    budget: RecordBudget,
) -> list[dict]:
    meetings = []
    interview_count = min(scale.transcripts, scale.meetings)
    for n in range(scale.meetings):
        is_interview = n < interview_count
        start = ANCHOR - timedelta(
            days=rng.randint(0, 700 if not is_interview else 300),
            hours=rng.randint(0, 12), minutes=rng.choice([0, 15, 30, 45]),
        )
        duration = rng.choice([30, 45, 60])
        end = start + timedelta(minutes=duration)
        # An interview also yields transcript speaker records for the
        # organizer and the candidate — reserve both slots up front so the
        # cap holds across calendar AND transcript.
        organizer = budget.pick(rng, staff, 2 if is_interview else 1)
        if organizer is None:
            raise RuntimeError("record caps exhausted — caps cannot cover meetings")
        attendees: list[tuple[Person, str]] = [(organizer, name_variant(rng, organizer))]
        if is_interview:
            search = rng.choice(searches)
            cand = budget.pick(rng, candidates, 2)
            if cand is None:
                raise RuntimeError("record caps exhausted — candidate caps cannot cover interviews")
            attendees.append((cand, name_variant(rng, cand)))
            if rng.random() < 0.3:
                second = budget.pick(rng, [s for s in staff if s is not organizer])
                if second is not None:
                    attendees.append((second, name_variant(rng, second)))
            summary = f"Interview: {cand.first} {cand.last} — {search['role']}"
            location = "Google Meet"
        elif rng.random() < 0.5:
            cand = budget.pick(rng, candidates)
            if cand is None:
                raise RuntimeError("record caps exhausted — candidate caps cannot cover screenings")
            attendees.append((cand, name_variant(rng, cand)))
            summary = f"Screening call: {cand.first} {cand.last}"
            location = "Google Meet"
        else:
            for _ in range(rng.randint(1, 3)):
                other = budget.pick(rng, [s for s in staff if s is not organizer])
                if other is None:
                    break
                attendees.append((other, name_variant(rng, other)))
            summary = rng.choice(["Team sync", "Search standup", "Pipeline review", "Ops check-in"])
            location = rng.choice(["Google Meet", "Office — 4th floor", "Phone"])
        hangout = None
        if location == "Google Meet":
            hangout = "https://meet.google.com/xxx-" + _id(seed, "meet", n)[:8]
        event = {
            "id": _id(seed, "event", n),
            "summary": summary,
            "start": _iso(start),
            "end": _iso(end),
            "organizer": {"name": attendees[0][1], "email": email_variant(rng, organizer)},
            "attendees": [],
            "location": location,
            "hangoutLink": hangout,
            # Internal, never serialized: the actual Person objects behind
            # each attendee, in order, for the transcript builder.
            "_attendees": attendees,
            "_is_interview": is_interview,
        }
        for j, (person, pname) in enumerate(attendees):
            pemail = email_variant(rng, person)
            event["attendees"].append({
                "email": pemail,
                "displayName": pname,
                "responseStatus": rng.choice(["accepted", "accepted", "accepted", "needsAction", "declined"]),
            })
            person.records.append({
                "source": "calendar",
                "source_record_id": f"{event['id']}:att:{j}",
                "kind": "event_attendee",
                "name_variant": pname,
                "email_used": pemail,
                "occurred_at": _iso(start),
            })
        meetings.append(event)
    return meetings


def _generic_turns(rng: random.Random, a: str, b: str, summary: str) -> list[tuple[str, str]]:
    kind = summary.split(":")[0].strip().lower()
    return [
        (a, f"Thanks for making time — this is the {kind} call."),
        (b, "Happy to be here. Quick intro from my side."),
        (a, "Great. Let's walk through the timeline and next steps."),
        (b, "Sounds good — what does the process look like from here?"),
        (a, "We'll debrief internally and be in touch within the week."),
        (b, "Perfect, thanks again."),
    ]


def _render_vtt(title: str, segments: list[dict]) -> str:
    """Render Zoom-style WebVTT the repo's own importer accepts.

    The title rides in a VTT-legal NOTE block (the importer skips those).
    Cue bodies are "Name: text" — the importer's speaker pattern. No "#"
    comment lines (the importer rejects any block without a timing line)
    and no <v ...> voice spans (the importer does not understand them).
    """
    def stamp(ms: int) -> str:
        h, rem = divmod(ms, 3_600_000)
        m, rem = divmod(rem, 60_000)
        s, ms2 = divmod(rem, 1000)
        return f"{h:02d}:{m:02d}:{s:02d}.{ms2:03d}"

    out = ["WEBVTT", "", "NOTE", title, ""]
    for seg in segments:
        out.append(f"{stamp(seg['start_ms'])} --> {stamp(seg['end_ms'])}")
        out.append(f"{seg['speaker']}: {seg['text']}")
        out.append("")
    return "\n".join(out)


def make_transcripts(
    seed: int,
    rng: random.Random,
    scale: Scale,
    meetings: list[dict],
) -> tuple[dict[str, str], list[dict]]:
    """Render interview meetings as Zoom VTT and CoRecruit JSON files.

    Returns (files, labels) where files maps relative path -> text content.
    """
    interview_meetings = [m for m in meetings if m["_is_interview"]][: scale.transcripts]
    labeled_target = min(
        scale.labeled_documents - int(round(scale.labeled_documents * 0.6)),
        len(interview_meetings),
    )
    labeled_idx = (
        set(rng.sample(range(len(interview_meetings)), labeled_target))
        if labeled_target > 0 else set()
    )

    files: dict[str, str] = {}
    labels: list[dict] = []
    for n, meeting in enumerate(interview_meetings):
        attendees = meeting["_attendees"]
        # Speaker names come from the event's attendee display names, so the
        # transcript and the calendar event agree on who spoke (and the
        # ground-truth observations below can map speakers back to persons).
        a_name = meeting["attendees"][0]["displayName"]
        cand_idx = next((i for i, (p, _) in enumerate(attendees) if p.kind == "candidate"), None)
        cand = attendees[cand_idx][0] if cand_idx is not None else None
        cand_name = meeting["attendees"][cand_idx]["displayName"] if cand_idx is not None else a_name
        recruiter = attendees[0][0]
        vendor = "zoom" if rng.random() < 0.66 else "corecruit"
        fmt = "vtt" if vendor == "zoom" else "json"
        transcript_id = _id(seed, "transcript", n)
        if n in labeled_idx and cand is not None:
            fields = _labeled_fields(rng)
            turns = documents.transcript_turns(
                rng, a_name, cand_name, cand.facts, fields,
            )
            labels.append(_make_label(transcript_id, vendor, fmt, cand, fields))
        else:
            b_name = meeting["attendees"][1]["displayName"] if len(meeting["attendees"]) > 1 else a_name
            turns = _generic_turns(rng, a_name, b_name, meeting["summary"])
        if cand is not None:
            # Every interview carries the candidate's self-description turn —
            # skills plus a rotation of wants facts, right after their first
            # answer. Same speakers as before, so ground truth is unchanged.
            first_cand = next((i for i, (spk, _) in enumerate(turns) if spk == cand_name),
                              len(turns) - 1)
            turns.insert(first_cand + 1, (cand_name, documents.candidate_background(rng, cand.facts)))
        start_ms = 0
        segments = []
        for speaker, text in turns:
            end_ms = start_ms + rng.randint(6, 22) * 1000
            segments.append({"speaker": speaker, "start_ms": start_ms, "end_ms": end_ms, "text": text})
            start_ms = end_ms + rng.randint(200, 1500)
        if vendor == "zoom":
            files[f"zoom/transcripts/{transcript_id}.vtt"] = _render_vtt(meeting["summary"], segments)
        else:
            files[f"corecruit/transcripts/{transcript_id}.json"] = json.dumps({
                "transcript_id": transcript_id,
                "interview_id": meeting["id"],
                "meeting_title": meeting["summary"],
                "created_at": meeting["end"],
                "participants": [{"name": a["displayName"], "email": a["email"]} for a in meeting["attendees"]],
                # the repo's CoRecruit importer is the contract: it reads
                # start_seconds/end_seconds (float seconds), not ms keys
                "segments": [
                    {"speaker": s["speaker"],
                     "start_seconds": s["start_ms"] / 1000.0,
                     "end_seconds": s["end_ms"] / 1000.0,
                     "text": s["text"]}
                    for s in segments
                ],
            }, sort_keys=True, ensure_ascii=True) + "\n"
        # Ground-truth identity observations: one per distinct speaker.
        seen: set[str] = set()
        speaker_idx = 0
        for seg in segments:
            if seg["speaker"] in seen:
                continue
            seen.add(seg["speaker"])
            person = next(
                (p for p, pname in attendees if pname == seg["speaker"]), None
            )
            if person is None:
                continue
            attendee = next(
                (a for a in meeting["attendees"] if a["displayName"] == seg["speaker"]), None
            )
            person.records.append({
                "source": vendor,
                "source_record_id": f"{transcript_id}:spk:{speaker_idx}",
                "kind": "transcript_speaker",
                "name_variant": seg["speaker"],
                "email_used": attendee["email"] if attendee else None,
                "occurred_at": meeting["start"],
            })
            speaker_idx += 1
    return files, labels


def _jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(r, sort_keys=True, ensure_ascii=True) + "\n" for r in rows)


def make_world(seed: int, scale: Scale = DEFAULT) -> tuple[dict[str, str], dict[str, str]]:
    """Generate the whole world.

    Returns (world_files, ground_truth_files), each a mapping of
    relative path -> text content. Ground truth is separate by construction:
    nothing in world_files references a candidate's person_id or the labels.
    """
    rng = random.Random(seed)
    companies = make_companies(seed, rng, scale)
    staff, candidates = make_people(seed, rng, scale, companies)
    budget = RecordBudget(staff + candidates)
    searches = make_searches(seed, rng, scale, companies, candidates, staff)
    emails, email_labels = make_emails(seed, rng, scale, staff, candidates, searches, budget)
    meetings = make_meetings(seed, rng, scale, staff, candidates, searches, budget)
    transcript_files, transcript_labels = make_transcripts(seed, rng, scale, meetings)

    world: dict[str, str] = {}
    world["companies.jsonl"] = _jsonl(companies)
    world["firm_staff.jsonl"] = _jsonl([
        {
            "id": p.person_id,
            "id_code": p.id_code,
            "name": f"{p.first} {p.last}",
            "title": p.title,
            "email": p.email_personal,
            "phone": p.phone,
            "city": p.city[0],
        }
        for p in staff
    ])
    world["searches.jsonl"] = _jsonl([
        {
            "id": s["id"],
            "company_id": s["company"]["id"],
            "company_name": s["company"]["name"],
            "role": s["role"],
            "status": s["status"],
            "opened_at": _iso(s["opened"]),
            "closed_at": _iso(s["closed"]) if s["closed"] else None,
            "lead_recruiter": f"{s['lead'].first} {s['lead'].last}",
            "pipeline_size": len(s["pipeline"]),
            "location": s["location"],
            "salary_min": s["salary_min"],
            "salary_max": s["salary_max"],
            "timing": s["timing"],
        }
        for s in searches
    ])
    # Lever-shaped candidate records + applications (the M2
    # Lever-API-compatible local server will serve exactly these).
    lever_rows, application_rows, score_rows, outcome_rows = [], [], [], []
    for cand in candidates:
        display = cand.company
        if cand.prev_company and rng.random() < 0.3:
            display = cand.prev_company  # an older record still shows the old employer
        lever_rows.append({
            "id": cand.lever_id,
            "name": name_variant(rng, cand),
            "company": display,
            "emails": [
                {"value": cand.email_personal, "type": "personal"},
                {"value": cand.email_work, "type": "work"},
            ],
            "phoneNumbers": [{"value": cand.phone}],
            "urls": ([{"related_type": "profile", "value": cand.linkedin}] if cand.linkedin else []),
            "tags": ["harborlight-import"],
            "sources": [{"source_type": "import", "description": f"{FIRM_NAME} import"}],
            "summary": documents.candidate_summary(rng, cand.facts),
            "created": int((ANCHOR - timedelta(days=rng.randint(300, 1100))).timestamp() * 1000),
            "meta": f"{FIRM_NAME} sample-world import",
        })
    for s in searches:
        for entry in s["pipeline"]:
            application_rows.append({
                "id": entry["application_id"],
                "candidate_id": entry["person"].lever_id,
                "search_id": s["id"],
                "company": s["company"]["name"],
                "name": s["role"],
                "status": LEVER_STAGE_STATUS[entry["stage"]],
                "created_at": _iso(s["opened"] + timedelta(days=rng.randint(0, 30))),
            })
            score_rows.append({
                "search_id": s["id"],
                "candidate_id": entry["person"].lever_id,
                "score": entry["score"],
                "model_version": "rcl-rulebook-0.1",
                "scored_at": _iso(s["opened"] + timedelta(days=rng.randint(1, 20))),
            })
            if entry["stage"] in ("hired", "rejected", "withdrew"):
                outcome_rows.append({
                    "search_id": s["id"],
                    "candidate_id": entry["person"].lever_id,
                    "outcome": {"hired": "placed", "rejected": "rejected", "withdrew": "withdrew"}[entry["stage"]],
                    "occurred_at": _iso((s["closed"] or ANCHOR) - timedelta(days=rng.randint(0, 20))),
                })
    world["lever/candidates.jsonl"] = _jsonl(lever_rows)
    world["lever/applications.jsonl"] = _jsonl(application_rows)
    world["gmail/messages.jsonl"] = _jsonl(emails)
    world["calendar/events.jsonl"] = _jsonl([
        {k: v for k, v in m.items() if not k.startswith("_")} for m in meetings
    ])
    world["scores.jsonl"] = _jsonl(score_rows)
    world["outcomes.jsonl"] = _jsonl(outcome_rows)
    world.update(transcript_files)

    # Ground truth: identity clusters (M3) and held-out labels (M4).
    gt: dict[str, str] = {}
    clusters = []
    for p in sorted(candidates + staff, key=lambda x: x.person_id):
        records = list(p.records)
        if p.lever_id:
            records.append({
                "source": "lever",
                "source_record_id": p.lever_id,
                "kind": "candidate_record",
                "name_variant": None,
                "email_used": None,
            })
        clusters.append({
            "person_id": p.person_id,
            "id_code": p.id_code,
            "kind": p.kind,
            "canonical": {
                "first": p.first,
                "last": p.last,
                "nickname": p.nickname,
                "id_code": p.id_code,
                "tier": p.tier,
                "relocation": p.facts.get("relocation"),
                "emails": sorted([e for e in (p.email_personal, p.email_work) if e]),
                "phone": p.phone,
                "city": f"{p.city[0]}, {p.city[1]}, {p.city[2]}",
                "current_title": p.title,
                "current_company": p.company,
                "prev_title": p.prev_title,
                "prev_company": p.prev_company,
                "linkedin": p.linkedin,
                "lever_id": p.lever_id,
            },
            "systems": sorted({r["source"] for r in records}),
            "records": sorted(records, key=lambda r: (r["source"], r["source_record_id"])),
        })
    gt["clusters.jsonl"] = _jsonl(clusters)
    gt["labels.jsonl"] = _jsonl(email_labels + transcript_labels)
    gt["fits.jsonl"] = _jsonl(make_fits(searches, candidates, companies))
    gt["document_people.jsonl"] = _jsonl(make_document_people(candidates + staff))
    return world, gt


FIT_CRITERION = ("same seniority tier AND candidate's current industry matches the "
                 "client's industry AND candidate is not employed by the client company "
                 "AND candidate lives in the search city or is open to relocating")


def make_fits(searches: list[dict], candidates: list[Person], companies: list[dict]) -> list[dict]:
    """Per-search ground truth: which candidates are the right fits.

    The before/after benchmark (old keyword search vs this system) grades
    recall against these marks on the same 120 searches. The criterion is
    deterministic and documented here and in fits.jsonl itself - no rng, no
    judgement calls: seniority tier must match, the candidate's current
    industry must match the client's industry, the candidate must not
    already be employed by the client, and the candidate must be willing and
    able to work in the search city — lives there, or relocation open. The
    location term is real-world logic: without it the
    hard rules flagged 40.7% of right fits as "won't relocate" and the truth
    contradicted the flags. The set stays in the tens per search: a criterion
    that marks half the pool makes bench recall/precision meaningless.
    """
    industry_by_name = {c["name"]: c["industry"] for c in companies}
    fits = []
    for s in searches:
        good = []
        for cand in candidates:
            tier_ok = cand.tier == s["tier"]
            industry_ok = industry_by_name.get(cand.company) == s["company"]["industry"]
            not_at_client = cand.company != s["company"]["name"]
            location_ok = (cand.city is not None and cand.city[0] == s["location"]
                           or cand.facts.get("relocation") == "open to relocating")
            if tier_ok and industry_ok and not_at_client and location_ok:
                good.append(cand.person_id)
        fits.append({
            "search_id": s["id"],
            "company_name": s["company"]["name"],
            "industry": s["company"]["industry"],
            "role": s["role"],
            "tier": s["tier"],
            "location": s["location"],
            "criterion": FIT_CRITERION,
            "good_fit_person_ids": sorted(good),
            "good_fit_count": len(good),
        })
    return fits


def make_document_people(people: list[Person]) -> list[dict]:
    """Every document tagged with its true author/speakers/attendees.

    Derived from the same identity observations the clusters carry, grouped
    by document: emails get their author (and recipients), calendar events
    their attendees, transcripts their speakers - each with the person's
    permanent id. This is what the chunking tests grade against: chunks
    must never blur candidates.
    """
    role_map = {"from": "author", "to": "recipient", "att": "attendee", "spk": "speaker"}
    rows = []
    for p in people:
        for r in p.records:
            doc_id, _, rest = r["source_record_id"].partition(":")
            role_key = rest.split(":")[0]
            rows.append({
                "document_id": doc_id,
                "source": r["source"],
                "role": role_map.get(role_key, role_key),
                "person_id": p.person_id,
                "id_code": p.id_code,
                "name_variant": r["name_variant"],
                "email_used": r["email_used"],
                "occurred_at": r["occurred_at"],
            })
    rows.sort(key=lambda r: (r["document_id"], r["role"], r["person_id"]))
    return rows


def build_manifest(seed: int, scale: Scale, files: dict[str, str]) -> dict:
    return {
        "seed": seed,
        "anchor": _iso(ANCHOR),
        "firm": FIRM_NAME,
        "scale": dataclasses.asdict(scale),
        "files": {
            path: hashlib.sha256(content.encode("utf-8")).hexdigest()
            for path, content in sorted(files.items())
        },
    }