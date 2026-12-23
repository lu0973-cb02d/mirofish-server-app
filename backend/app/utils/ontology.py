"""Helpers for validating LLM-generated ontology structures."""

import re
from typing import Any, Dict, List, Optional


MAX_ONTOLOGY_TYPES = 10
MAX_ONTOLOGY_ATTRIBUTES = 10
MAX_ONTOLOGY_SOURCE_TARGETS = 10
RESERVED_ONTOLOGY_ATTRIBUTE_NAMES = frozenset({
    "uuid",
    "name",
    "group_id",
    "graph_id",
    "name_embedding",
    "summary",
    "created_at",
})

_FALLBACK_ATTRIBUTE = {
    "name": "details",
    "type": "text",
    "description": "Additional details about this ontology type.",
}

_KINDS = {
    "person": "person", "individual": "person", "个人": "person",
    "organization": "organization", "organisation": "organization", "institution": "organization",
    "group": "organization", "机构": "organization", "组织": "organization",
}

# The last word of an English type name says what it is: a GovernmentAgency is an agency,
# a GovernmentOfficial and a SchoolTeacher are people.
_ORGANIZATION_WORDS = frozenset("""
    agency alliance army association authority bank board brand bureau center centre chamber channel church club
    coalition college commission committee community company congress consortium cooperative corporation council
    court department enterprise factory federation firm forum foundation fund government group hospital institute
    institution laboratory league manufacturer media ministry network newspaper ngo office operator organisation
    organization outlet parliament party platform press publisher regulator retailer school society startup station
    store studio supplier team union university vendor website
""".split())


def entity_kind(type_name: str, kind: Any = None) -> str:
    """``person`` or ``organization``: whose voice an entity of this type speaks with.

    The ontology says so itself. Projects from before it did are judged by the name of the type.
    """
    if type_name in ("Person", "Organization"):
        return type_name.lower()
    declared = _KINDS.get(kind.strip().lower()) if isinstance(kind, str) else None
    if declared:
        return declared
    words = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", type_name)
    return "organization" if words and words[-1].lower() in _ORGANIZATION_WORDS else "person"


def entity_kinds(ontology: Optional[Dict[str, Any]]) -> Dict[str, str]:
    return {item["name"]: entity_kind(item["name"], item.get("kind"))
            for item in (ontology or {}).get("entity_types") or [] if item.get("name")}


def normalize_ontology_attribute(attribute: Any) -> Optional[Dict[str, Any]]:
    """Return a safe attribute definition, or ``None`` for unusable values."""

    if isinstance(attribute, str):
        if not attribute.strip():
            return None
        return {
            "name": attribute,
            "type": "text",
            "description": attribute,
        }

    if not isinstance(attribute, dict):
        return None

    name = attribute.get("name")
    if not isinstance(name, str) or not name.strip():
        return None

    normalized = dict(attribute)
    description = normalized.get("description")
    if not isinstance(description, str) or not description:
        normalized["description"] = name
    return normalized


def normalize_ontology_attributes(attributes: Any) -> List[Dict[str, Any]]:
    """Return a non-empty Zep-compatible attribute list within service limits."""

    if not isinstance(attributes, list):
        attributes = []

    normalized_attributes: List[Dict[str, Any]] = []
    for attribute in attributes:
        normalized = normalize_ontology_attribute(attribute)
        if normalized is None:
            continue
        normalized_attributes.append(normalized)
        if len(normalized_attributes) == MAX_ONTOLOGY_ATTRIBUTES:
            break

    if not normalized_attributes:
        normalized_attributes.append(dict(_FALLBACK_ATTRIBUTE))

    return normalized_attributes


def normalize_ontology_source_targets(
    source_targets: Any,
    *,
    limit: int | None = MAX_ONTOLOGY_SOURCE_TARGETS,
) -> List[Dict[str, str]]:
    """Return unique, structurally valid source-target pairs within Zep limits."""

    if not isinstance(source_targets, list):
        return []

    normalized_targets: List[Dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for source_target in source_targets:
        if not isinstance(source_target, dict):
            continue
        source = source_target.get("source")
        target = source_target.get("target")
        if not isinstance(source, str) or not source.strip():
            continue
        if not isinstance(target, str) or not target.strip():
            continue

        pair = (source.strip(), target.strip())
        if pair in seen:
            continue
        seen.add(pair)
        normalized_targets.append({"source": pair[0], "target": pair[1]})
        if limit is not None and len(normalized_targets) == limit:
            break

    return normalized_targets
