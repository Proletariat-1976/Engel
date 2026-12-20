"""Shared result and machine-readable conditions for offline replacement checks."""
import json
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Derivation:
    verdict: Literal['valid_synonym', 'miss', 'unknown']
    reason: str
    relation: str | None = None
    note: str = ''
    cluster_id: str = ''
    candidate_profile: str = ''
    target_profile: str = ''


def rules_for(condition):
    if isinstance(condition, dict):
        return condition
    try:
        rules = json.loads(condition)
    except (TypeError, ValueError):
        return {}
    if not isinstance(rules,dict) or not isinstance(rules.get('forbidden_left',[]),list):
        return {}
    return rules
