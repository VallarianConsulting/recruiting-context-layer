"""Writes lever_compat_small.json deterministically: python generate_fixture.py > lever_compat_small.json"""

import json
import uuid

NS = uuid.UUID("5d1c0f3e-0000-4000-8000-00000000a001")


def uid(name: str) -> str:
    return str(uuid.uuid5(NS, name))


STAGES = ["New applicant", "New lead", "Recruiter Screen", "Phone Interview", "On-Site Interview",
          "Background Check", "Offer"]
FIRST = ["Ada", "Ben", "Chen", "Dara", "Eli", "Fay", "Gus", "Hana", "Ivo", "Jun", "Kai", "Lena", "Mo"]
LAST = ["Alder", "Brook", "Cole", "Dunn", "Ellis"]
ORIGINS = ["applied", "sourced", "referred", "agency", "internal"]
BASE = 1_700_000_000_000
N = 25


def build() -> dict:
    stages = [{"id": uid(f"stage-{i}"), "text": t} for i, t in enumerate(STAGES)]
    reasons = [{"id": uid("reason-hired"), "text": "Hired", "status": "active", "type": "hired"},
               {"id": uid("reason-withdrew"), "text": "Candidate withdrew", "status": "active", "type": "non-hired"}]
    contacts, opps, notes = [], [], {}
    for i in range(N):
        name = f"{FIRST[i % len(FIRST)]} {LAST[i % len(LAST)]}"
        cid, oid = uid(f"contact-{i}"), uid(f"opp-{i}")
        email = f"person{i}@example.com"
        contacts.append({"id": cid, "name": name, "headline": f"Candidate {i}", "location": {"name": "Remote"},
                         "emails": [email], "phones": [], "isAnonymized": False})
        created = BASE + i * 86_400_000
        archived = i % 7 == 0
        opps.append({
            "id": oid, "name": name, "headline": f"Candidate {i}", "contact": cid,
            "stage": stages[i % len(stages)]["id"], "stageChanges": [], "confidentiality":
            "confidential" if i == 3 else "non-confidential", "location": "Remote", "emails": [email],
            "phones": [], "links": [], "tags": ["priority"] if i % 5 == 0 else [], "sources": ["LinkedIn"],
            "origin": ORIGINS[i % len(ORIGINS)], "owner": None, "followers": [], "applications": [uid(f"app-{i}")],
            "archived": {"archivedAt": created + 3_600_000 if archived else None,
                         "reason": reasons[1]["id"] if archived else None},
            "createdAt": created, "updatedAt": created + 3_600_000, "lastInteractionAt": created,
            "lastAdvancedAt": created, "snoozedUntil": None, "isAnonymized": False,
        })
        if i % 4 == 0:
            notes[oid] = [{"id": uid(f"note-{i}"), "text": "Intro call went well", "user": None, "secret": False,
                           "createdAt": created + 1000, "completedAt": created + 1000, "deletedAt": None,
                           "fields": [{"type": "note", "text": "Note", "value": "Intro call went well",
                                       "createdAt": created + 1000, "user": None, "score": None,
                                       "stage": stages[i % len(stages)]["id"]}]}]
    return {"stages": stages, "archiveReasons": reasons, "contacts": contacts, "opportunities": opps, "notes": notes}


if __name__ == "__main__":
    print(json.dumps(build(), indent=1, sort_keys=True))
