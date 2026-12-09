"""Before/after benchmark harness: runner, metrics and report format.

The harness compares two retrievers on the same searches against ground truth:
``before`` (keyword search over ATS + mailbox text) and ``after`` (the system).
"""
from .groundtruth import GroundTruthError, JsonGroundTruth, load_dataset
from .interfaces import Dataset, GroundTruth, Person, RetrievalResult, Retriever, SearchSpec
from .keyword import KeywordRetriever
from .metrics import brief_accuracy, percentile, recall_at_k
from .runner import AfterNotBuilt, run_benchmark, write_report

__all__ = [
    "AfterNotBuilt", "Dataset", "GroundTruth", "GroundTruthError", "JsonGroundTruth",
    "KeywordRetriever", "Person", "RetrievalResult", "Retriever", "SearchSpec",
    "brief_accuracy", "load_dataset", "percentile", "recall_at_k", "run_benchmark", "write_report",
]
