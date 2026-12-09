"""Two-tower candidate-to-job matching with cross-encoder re-ranking and self-explaining scores."""
from .domains import DEFAULT_WEIGHTS, DOMAINS, blend, candidate_domain_texts, describe, effective_weights, search_domain_texts
from .facts import Fact, extract_facts, seniority_tier
from .matcher import Match, Reason, TwoTowerMatcher
from .profile import CandidateProfile, EvidenceChunk, SearchBrief, build_profile, search_text
from .rerank import CrossEncoderReranker, Reranker, StubReranker
from .rules import FactSource, SearchRequirements, StaticFactSource, apply_rules, flags_for
from .strip import strip_identity

__all__ = ["DEFAULT_WEIGHTS", "DOMAINS", "blend", "candidate_domain_texts", "describe", "effective_weights", "search_domain_texts", "CandidateProfile", "CrossEncoderReranker", "EvidenceChunk", "Fact", "FactSource", "Match", "Reason", "Reranker",
           "SearchBrief", "SearchRequirements", "StaticFactSource", "StubReranker", "TwoTowerMatcher", "apply_rules", "build_profile", "flags_for", "extract_facts", "search_text",
           "seniority_tier", "strip_identity"]
