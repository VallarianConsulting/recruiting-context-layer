"""Vocabulary pools for the seeded sample world.

Company names are assembled from invented word parts. The pools exist so the
generator can produce a large, deliberately messy, plausible world (nicknames,
two emails per person, typos, job changes, duplicates across systems) from a
single seed. The world is sample data; the system built on top of it is real.
"""

from __future__ import annotations

FIRST_NAMES = [
    "Ada", "Amara", "Anika", "Bianca", "Caleb", "Camille", "Darius", "Devon",
    "Elena", "Elias", "Farah", "Gideon", "Harper", "Hector", "Ines", "Iris",
    "Jonas", "Jonna", "Kofi", "Lara", "Marcus", "Meredith", "Nadia", "Nils",
    "Olivia", "Omar", "Priya", "Quinn", "Rafael", "Rosa", "Sana", "Silas",
    "Tomas", "Tara", "Ulrich", "Ursula", "Vera", "Victor", "Renata", "Ximena",
    "Yusuf", "Zara", "Adele", "Bruno", "Chiara", "Dmitri", "Esme", "Felix",
    "Greta", "Hugo", "Imani", "Jasper", "Kara", "Leon", "Maeve", "Nikolai",
    "Opal", "Pablo", "Rhea", "Stefan", "Tania", "Viktor", "Willa", "Yara",
    # Names whose NICKNAMES entries below can fire (the messiness the spec
    # asks for: people who answer to a shorter name).
    "Robert", "William", "Margaret", "Katherine", "Christopher", "Elizabeth",
    "Theodore", "Zachary", "Alexander", "Nathaniel", "Rebecca", "Jennifer",
    "Michael", "Matthew", "Andrew", "Charles", "Richard", "Daniel", "Samuel",
    "Anthony", "Edward", "Stephen", "Benjamin", "Nicholas", "Victoria",
    "Lawrence",
]

LAST_NAMES = [
    "Aldridge", "Bramble", "Castellanos", "Dunmore", "Eversholt", "Farrow",
    "Gallagher", "Halloway", "Ironside", "Jindal", "Kingsolver", "Lindqvist",
    "Marchetti", "Northmore", "Oyelaran", "Pemberton", "Quintero", "Rasmussen",
    "Silverstone", "Thornbury", "Underwood", "Vasquez", "Whitlock", "Xeros",
    "Yardley", "Zielinski", "Ashcombe", "Beaumont", "Carrow", "Delacroix",
    "Ellsworth", "Fenwick", "Grimaldi", "Hartwell", "Ivanov", "Jorgensen",
    "Kowalski", "Lautenberg", "Moreau", "Nakashima", "Ortega", "Prendergast",
    "Ravensworth", "Sinclair", "Tremblay", "Ulloa", "Vandenberg", "Wexler",
    "Yarrow", "Zabala", "Amherst", "Brightwell", "Caldwell", "Drazen",
    "Erikson", "Fontaine", "Glasscock", "Hollingsworth", "Ibsen", "Kavanagh",
]

# Canonical first name -> the nickname people actually answer to.
NICKNAMES = {
    "Robert": "Bob", "William": "Bill", "Margaret": "Peggy", "Katherine": "Kathy",
    "Christopher": "Chris", "Elizabeth": "Liz", "Theodore": "Ted", "Zachary": "Zac",
    "Alexander": "Xander", "Nathaniel": "Nate", "Rebecca": "Becca", "Jennifer": "Jen",
    "Michael": "Mike", "Matthew": "Matt", "Andrew": "Drew", "Charles": "Charlie",
    "Richard": "Rick", "Daniel": "Dan", "Samuel": "Sam", "Anthony": "Tony",
    "Edward": "Ed", "Stephen": "Steve", "Kenneth": "Ken", "Ronald": "Ron",
    "Deborah": "Debbie", "Barbara": "Barb", "Susan": "Sue", "Kimberly": "Kim",
    "Victoria": "Vicky", "Gerald": "Jerry", "Lawrence": "Larry", "Nicholas": "Nick",
    "Benjamin": "Ben", "Timothy": "Tim", "Douglas": "Doug", "Gregory": "Greg",
    "Jeffrey": "Jeff", "Peter": "Pete", "Philip": "Phil", "Raymond": "Ray",
}

CITIES = [
    ("Austin", "Texas", "United States"),
    ("Denver", "Colorado", "United States"),
    ("Chicago", "Illinois", "United States"),
    ("Seattle", "Washington", "United States"),
    ("Boston", "Massachusetts", "United States"),
    ("Atlanta", "Georgia", "United States"),
    ("Phoenix", "Arizona", "United States"),
    ("Raleigh", "North Carolina", "United States"),
    ("Minneapolis", "Minnesota", "United States"),
    ("Miami", "Florida", "United States"),
    ("Portland", "Oregon", "United States"),
    ("Nashville", "Tennessee", "United States"),
    ("Salt Lake City", "Utah", "United States"),
    ("Pittsburgh", "Pennsylvania", "United States"),
    ("Cincinnati", "Ohio", "United States"),
    ("Toronto", "Ontario", "Canada"),
    ("Vancouver", "British Columbia", "Canada"),
    ("Montreal", "Quebec", "Canada"),
    ("London", "England", "United Kingdom"),
    ("Manchester", "England", "United Kingdom"),
    ("Dublin", "Leinster", "Ireland"),
    ("Berlin", "Berlin", "Germany"),
    ("Munich", "Bavaria", "Germany"),
    ("Amsterdam", "North Holland", "Netherlands"),
    ("Barcelona", "Catalonia", "Spain"),
    ("Milan", "Lombardy", "Italy"),
    ("Stockholm", "Stockholm", "Sweden"),
    ("Singapore", "Singapore", "Singapore"),
    ("Sydney", "New South Wales", "Australia"),
    ("Bengaluru", "Karnataka", "India"),
]

# Invented word parts for company names in the sample world.
COMPANY_PREFIXES = [
    "Alder", "Bright", "Cedar", "Dolomite", "Ember", "Fern", "Granite",
    "Harbor", "Iron", "Juniper", "Kestrel", "Lantern", "Meridian", "North",
    "Onyx", "Pinnacle", "Quartz", "Redwood", "Silver", "Timber", "Umber",
    "Vault", "West", "Yield", "Zephyr", "Cobalt", "Delta", "Echo",
]
COMPANY_SUFFIXES = [
    "works", "labs", "systems", "ventures", "partners", "collective",
    "holdings", "dynamics", "logistics", "analytics", "health", "financial",
    "robotics", "materials", "energy", "commerce", "bio", "cloud", "grid",
]
COMPANY_FORMS = ["{prefix} {suffix}", "{prefix}{suffix}", "The {prefix} {suffix} Group", "{prefix} & {suffix}"]

INDUSTRIES = [
    "fintech", "healthcare", "logistics", "climate", "retail", "manufacturing",
    "media", "biotech", "energy", "insurance", "real estate", "education",
    "cybersecurity", "agriculture", "aerospace", "hospitality",
]

EMAIL_PROVIDERS = ["gmail.com", "outlook.com", "yahoo.com", "proton.me", "icloud.com", "fastmail.com"]

# The search firm's own domain, for firm staff addresses.
FIRM_DOMAIN = "harborlight-search.com"

TITLES_BY_SENIORITY = {
    "vp": ["VP of Engineering", "VP of Product", "VP of Sales", "VP of Marketing",
           "VP of Operations", "VP of Finance", "VP of People", "VP of Data"],
    "c_suite": ["Chief Operating Officer", "Chief Financial Officer", "Chief Marketing Officer",
                "Chief Information Officer", "Chief Product Officer", "Chief Revenue Officer"],
    "director": ["Director of Engineering", "Director of Product", "Director of Finance",
                 "Director of Operations", "Director of People", "Director of Sales"],
    "senior": ["Senior Engineering Manager", "Senior Product Manager", "Principal Engineer",
               "Staff Engineer", "Senior Director of Engineering", "Head of Data"],
}

SKILLS = [
    "distributed systems", "Kubernetes", "data warehousing", "machine learning",
    "contract negotiation", "P&L management", "team building", "due diligence",
    "go-to-market strategy", "product roadmapping", "fundraising", "M&A integration",
    "supply chain", "regulatory compliance", "cloud migration", "cost reduction",
    "hiring and org design", "customer retention", "pricing strategy", "API design",
]

OBJECTIONS = [
    "the on-call load", "the commute", "the equity package", "relocation costs",
    "the travel expectations", "reporting-line ambiguity", "the comp structure",
    "the remote policy",
]

RECRUITER_TITLES = [
    "Managing Partner", "Partner", "Principal Recruiter", "Senior Recruiter",
    "Recruiter", "Recruiting Coordinator", "Executive Assistant", "Research Analyst",
]