"""First-name canonicalisation: nickname -> canonical name.

Identity resolution routinely meets the same person under a short form
("Peggy" for "Margaret"). Canonicalising before scoring turns those pairs
into exact matches for the name comparison, which is what keeps recall high
on name-variant messiness. The table is general naming knowledge (the same
pairs a human recruiter would know); it is deliberately independent of the
world generator so the resolver never depends on generator internals.
"""

from __future__ import annotations

import re

# nickname/short form (lowercase) -> canonical name (lowercase)
NICK_TO_CANONICAL = {
    "bob": "robert", "rob": "robert", "robbie": "robert",
    "bill": "william", "billy": "william", "will": "william", "willy": "william",
    "peggy": "margaret", "meg": "margaret", "maggie": "margaret", "marge": "margaret",
    "kathy": "katherine", "kate": "katherine", "katie": "katherine", "kat": "katherine",
    "chris": "christopher",
    "liz": "elizabeth", "beth": "elizabeth", "eliza": "elizabeth", "lizzie": "elizabeth",
    "ted": "theodore", "teddy": "theodore", "theo": "theodore",
    "zac": "zachary", "zach": "zachary",
    "xander": "alexander", "alex": "alexander",
    "nate": "nathaniel", "nat": "nathaniel",
    "becca": "rebecca", "becky": "rebecca", "reba": "rebecca",
    "jen": "jennifer", "jenny": "jennifer", "jenn": "jennifer",
    "mike": "michael", "mikey": "michael", "mick": "michael",
    "matt": "matthew",
    "drew": "andrew",
    "charlie": "charles", "chas": "charles", "chuck": "charles",
    "rick": "richard", "rich": "richard", "dick": "richard", "ricky": "richard",
    "dan": "daniel", "danny": "daniel",
    "sam": "samuel", "sammy": "samuel",
    "tony": "anthony",
    "ed": "edward", "eddie": "edward",
    "steve": "stephen", "stevie": "stephen",
    "ken": "kenneth", "kenny": "kenneth",
    "ron": "ronald", "ronnie": "ronald",
    "debbie": "deborah", "deb": "deborah",
    "barb": "barbara", "barbie": "barbara",
    "sue": "susan", "susie": "susan",
    "kim": "kimberly",
    "vicky": "victoria", "vicki": "victoria", "tori": "victoria",
    "jerry": "gerald",
    "larry": "lawrence",
    "nick": "nicholas", "nicky": "nicholas",
    "ben": "benjamin", "benny": "benjamin",
    "tim": "timothy",
    "doug": "douglas",
    "greg": "gregory",
    "jeff": "jeffrey",
    "pete": "peter",
    "phil": "philip",
    "ray": "raymond",
    "jim": "james", "jimmy": "james",
    "joe": "joseph", "joey": "joseph",
    "tom": "thomas", "tommy": "thomas",
    "dave": "david", "davey": "david",
    "hank": "henry",
    "jack": "john", "johnny": "john",
    "art": "arthur",
    "fred": "frederick", "freddy": "frederick",
    "harry": "harold",
    "don": "donald", "donnie": "donald",
}

_NON_ALPHA = re.compile(r"[^a-z]", re.UNICODE)


def canonicalise_first_name(name: str | None) -> str:
    """Lowercase, strip punctuation, map nicknames to their canonical name.

    Unknown names pass through untouched (lowercased).
    """
    if not name:
        return ""
    cleaned = _NON_ALPHA.sub("", name.lower())
    return NICK_TO_CANONICAL.get(cleaned, cleaned)