"""Tool registry and scientific NLP goal parser for the HEA Contour research agent."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from backend.agents.schemas import AlloyConstraints, EvaluatedCandidate
from backend.agents.search import (
    DEFAULT_OBJECTIVE_WEIGHTS,
    _get_backend,
    refine_around_candidates,
    run_alloy_search,
    validate_constraints,
)

ELEMENT_NAME_TO_SYMBOL: Dict[str, str] = {
    "aluminum": "Al",
    "aluminium": "Al",
    "nickel": "Ni",
    "iron": "Fe",
    "chromium": "Cr",
    "cobalt": "Co",
    "manganese": "Mn",
    "copper": "Cu",
    "lithium": "Li",
    "magnesium": "Mg",
    "scandium": "Sc",
    "titanium": "Ti",
    "molybdenum": "Mo",
    "niobium": "Nb",
    "tantalum": "Ta",
    "tungsten": "W",
    "zirconium": "Zr",
    "hafnium": "Hf",
    "vanadium": "V",
    "silicon": "Si",
    "tin": "Sn",
    "zinc": "Zn",
    "carbon": "C",
    "boron": "B",
    "yttrium": "Y",
}

REFRACTORY_ELEMENTS = ["Mo", "Nb", "Ta", "W", "Ti", "V", "Zr", "Hf", "Cr"]
LIGHTWEIGHT_ELEMENTS = ["Al", "Ti", "Mg", "Li", "Sc", "V", "Cr", "Fe", "Si"]
TRANSITIONAL_3D_ELEMENTS = ["Al", "Co", "Cr", "Fe", "Ni", "Mn", "Cu", "Ti"]


def parse_research_goal(
    goal: str,
    explicit_constraints: Optional[AlloyConstraints] = None,
    explicit_objectives: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    Parse natural-language alloy research goals into structured constraints,
    objective weights, and an interpretable discovery plan.
    Explicit UI/API constraints always take precedence over inferred defaults.
    """
    text = (goal or "").strip()
    lower = text.lower()
    ml_backend = _get_backend()
    supported = set(ml_backend.ELEM_DB.keys())

    weights = dict(DEFAULT_OBJECTIVE_WEIGHTS)
    inferred_allowed: Optional[List[str]] = None
    inferred_required: List[str] = []
    inferred_excluded: List[str] = []
    inferred_max_density: Optional[float] = None
    inferred_min_ys: Optional[float] = None
    inferred_min_hv: Optional[float] = None
    inferred_target_phase: Optional[str] = None
    inferred_min_el = 4
    inferred_max_el = 5
    inferred_min_pct = 5.0
    inferred_max_pct = 45.0
    focus_tags: List[str] = []

    # 1. Objective emphasis from natural language
    if any(k in lower for k in ["lightweight", "light weight", "low density", "aerospace", "light"]):
        weights.update({"lightweight": 0.40, "ys": 0.30, "hv": 0.10, "stability": 0.10, "confidence": 0.10})
        inferred_allowed = LIGHTWEIGHT_ELEMENTS
        inferred_max_density = 6.5
        focus_tags.append("lightweight")

    if any(k in lower for k in ["refractory", "high temperature", "high-temperature", "creep", "melting"]):
        weights.update({"refractory": 0.35, "ys": 0.30, "hv": 0.15, "stability": 0.10, "confidence": 0.10})
        inferred_allowed = REFRACTORY_ELEMENTS
        focus_tags.append("refractory")

    if any(k in lower for k in ["high strength", "strong", "yield strength", "ultra-strong", "high ys"]):
        weights["ys"] = max(weights["ys"], 0.45)
        focus_tags.append("high_strength")

    if any(k in lower for k in ["hard", "hardness", "wear", "coating", "hv"]):
        weights["hv"] = max(weights["hv"], 0.40)
        focus_tags.append("high_hardness")

    if any(k in lower for k in ["reliable", "confident", "in-distribution", "low uncertainty", "validated"]):
        weights["confidence"] = max(weights["confidence"], 0.25)
        focus_tags.append("high_confidence")

    if any(k in lower for k in ["equiatomic", "near-equiatomic", "near equiatomic"]):
        inferred_min_pct = 12.0
        inferred_max_pct = 32.0
        focus_tags.append("near_equiatomic")

    # 2. Target phase detection
    if "fcc+bcc" in lower or "dual phase" in lower or "dual-phase" in lower or "mixed phase" in lower:
        inferred_target_phase = "FCC+BCC"
    elif re.search(r"\bfcc\b|ductile", lower):
        inferred_target_phase = "FCC"
        if not inferred_allowed:
            inferred_allowed = TRANSITIONAL_3D_ELEMENTS
    elif re.search(r"\bbcc\b", lower):
        inferred_target_phase = "BCC"

    # 3. Numeric thresholds in text (density, YS, HV, element count)
    dens_match = re.search(r"(?:density|rho)\s*(?:<=|<|below|under|max)\s*([0-9]+(?:\.[0-9]+)?)", lower)
    if dens_match:
        val = float(dens_match.group(1))
        if 1.0 <= val <= 22.0:
            inferred_max_density = val

    ys_match = re.search(r"(?:ys|yield strength)\s*(?:>=|>|above|over|min)\s*([0-9]+(?:\.[0-9]+)?)", lower)
    if ys_match:
        inferred_min_ys = float(ys_match.group(1))

    hv_match = re.search(r"(?:hv|hardness)\s*(?:>=|>|above|over|min)\s*([0-9]+(?:\.[0-9]+)?)", lower)
    if hv_match:
        inferred_min_hv = float(hv_match.group(1))

    el_count_match = re.search(r"\b([3-6])\s*(?:-|\s)?(?:element|component|principal)", lower)
    if el_count_match:
        cnt = int(el_count_match.group(1))
        inferred_min_el = cnt
        inferred_max_el = cnt

    # 4. Detect excluded elements ("without Co", "no Ni", "cobalt-free", "exclude Cu")
    for name, sym in ELEMENT_NAME_TO_SYMBOL.items():
        if re.search(rf"(?:without|no|exclude|excluding|avoid)\s+{name}\b|{name}-free", lower):
            if sym not in inferred_excluded:
                inferred_excluded.append(sym)
    for sym in supported:
        if re.search(rf"(?:without|no|exclude|excluding|avoid)\s+{re.escape(sym)}\b|\b{re.escape(sym)}-free\b", text):
            if sym not in inferred_excluded:
                inferred_excluded.append(sym)

    # 5. Detect explicitly requested elements ("contain Al and Ti", "with Cr, Fe, Ni", "Al-Ti-Nb")
    for name, sym in ELEMENT_NAME_TO_SYMBOL.items():
        if sym in inferred_excluded:
            continue
        if re.search(rf"\b{name}\b", lower):
            if sym not in inferred_required:
                inferred_required.append(sym)

    for sym in sorted(supported, key=len, reverse=True):
        if sym in inferred_excluded:
            continue
        # Match standalone element symbols (case-sensitive) like Al, Ti, Nb, Cr
        if re.search(rf"(?<![A-Za-z]){re.escape(sym)}(?![a-z])", text):
            if sym not in inferred_required:
                inferred_required.append(sym)

    # If user named >= 4 specific elements, use them + optional family context
    if len(inferred_required) > 5:
        inferred_required = inferred_required[:4]
    if len(inferred_required) > inferred_max_el:
        inferred_max_el = min(6, len(inferred_required))

    # Default to transitional 3d palette when no family was triggered, keeping exploration focused & reliable
    if inferred_allowed is None and not inferred_required:
        inferred_allowed = TRANSITIONAL_3D_ELEMENTS
    elif inferred_allowed is not None:
        # Ensure all required elements are part of allowed pool
        for req in inferred_required:
            if req not in inferred_allowed:
                inferred_allowed = list(inferred_allowed) + [req]

    if explicit_constraints is not None:
        constraints = validate_constraints(explicit_constraints, ml_backend.ELEM_DB)
    else:
        # Ensure feasibility of element count vs available pool
        usable_pool = [
            el
            for el in (inferred_allowed if inferred_allowed is not None else sorted(supported))
            if el not in inferred_excluded
        ]
        if len(usable_pool) < inferred_min_el:
            inferred_allowed = None
        constraints = validate_constraints(
            AlloyConstraints(
                allowed_elements=inferred_allowed,
                required_elements=inferred_required,
                excluded_elements=inferred_excluded,
                min_elements=inferred_min_el,
                max_elements=inferred_max_el,
                min_pct=inferred_min_pct,
                max_pct=inferred_max_pct,
                max_density=inferred_max_density,
                min_ys=inferred_min_ys,
                min_hv=inferred_min_hv,
                target_phase=inferred_target_phase,
            ),
            ml_backend.ELEM_DB,
        )

    if explicit_objectives:
        for k, v in explicit_objectives.items():
            if k in weights and v is not None:
                weights[k] = max(0.0, float(v))

    # Normalize weights for clear reporting
    w_sum = sum(weights.values()) or 1.0
    norm_weights = {k: round(v / w_sum, 3) for k, v in weights.items()}

    return {
        "focus_tags": focus_tags or ["balanced_solid_solution"],
        "objectives": norm_weights,
        "constraints": constraints,
        "strategy": [
            "1. Validate element palette against ELEM_DB and enforce atomic % & count bounds.",
            "2. Generate bounded alloy compositions and evaluate via extract_physics() + KNN ML.",
            "3. Iteratively perturb top low-uncertainty candidates to refine property trade-offs.",
            "4. Cross-check top candidate against experimental alloys in hea_database.csv.",
        ],
    }


def tool_search_alloys(
    constraints: AlloyConstraints,
    objectives: Dict[str, float],
    n_candidates: int = 30,
    top_k: int = 8,
    seed: Optional[int] = None,
    include_ood: bool = True,
) -> Dict[str, Any]:
    """Execute constrained alloy search coupled to physics + KNN ML."""
    return run_alloy_search(
        constraints=constraints,
        objectives=objectives,
        n_candidates=n_candidates,
        top_k=top_k,
        seed=seed,
        include_ood=include_ood,
    )


def tool_refine_alloys(
    seed_candidates: List[EvaluatedCandidate],
    constraints: AlloyConstraints,
    objectives: Dict[str, float],
    max_total: int = 20,
    seed: Optional[int] = None,
) -> Dict[str, Any]:
    """Run local perturbation around promising seed candidates."""
    return refine_around_candidates(
        seed_candidates=seed_candidates,
        constraints=constraints,
        objectives=objectives,
        variations_per_seed=5,
        max_total=max_total,
        seed=seed,
    )


def tool_find_similar_experimental(composition: Dict[str, float], top_k: int = 3) -> Dict[str, Any]:
    """Look up nearest experimental alloys from the backend database."""
    ml_backend = _get_backend()
    req = ml_backend.PredictionRequest(composition=composition)
    res = ml_backend.find_similar(req, top_k=top_k)
    matches = []
    for item in res.get("similar", []):
        matches.append({**item, "source": "experimental_database", "is_experimental": True})
    return {"experimental_matches": matches}


def compare_candidates(candidates: List[EvaluatedCandidate]) -> Dict[str, Any]:
    """Build structured side-by-side comparison metrics for ranked candidates."""
    if not candidates:
        return {"count": 0}

    best_ys = max(candidates, key=lambda c: c.ml.get("YS_pred", 0))
    best_hv = max(candidates, key=lambda c: c.ml.get("HV_pred", 0))
    lightest = min(candidates, key=lambda c: c.physics.get("rho", 99.0))
    most_reliable = max(candidates, key=lambda c: c.reliability.confidence)

    return {
        "count": len(candidates),
        "best_score": {"formula": candidates[0].formula, "score": candidates[0].score},
        "highest_ys": {
            "formula": best_ys.formula,
            "YS_pred": best_ys.ml.get("YS_pred"),
            "YS_uncertainty": best_ys.ml.get("YS_uncertainty"),
        },
        "highest_hv": {
            "formula": best_hv.formula,
            "HV_pred": best_hv.ml.get("HV_pred"),
            "HV_uncertainty": best_hv.ml.get("HV_uncertainty"),
        },
        "lowest_density": {
            "formula": lightest.formula,
            "rho": lightest.physics.get("rho"),
        },
        "highest_confidence": {
            "formula": most_reliable.formula,
            "confidence": most_reliable.reliability.confidence,
        },
    }


LLM_TOOL_SCHEMAS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_alloys",
            "description": (
                "Generate bounded random HEA compositions respecting element and atomic % constraints, "
                "evaluate them with extract_physics() and the KNN ML predictor, and return top ranked candidates."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "n_candidates": {"type": "integer", "minimum": 5, "maximum": 100},
                    "min_elements": {"type": "integer", "minimum": 2, "maximum": 8},
                    "max_elements": {"type": "integer", "minimum": 2, "maximum": 8},
                    "min_pct": {"type": "number", "minimum": 1.0, "maximum": 40.0},
                    "max_pct": {"type": "number", "minimum": 10.0, "maximum": 90.0},
                    "required_elements": {"type": "array", "items": {"type": "string"}},
                    "excluded_elements": {"type": "array", "items": {"type": "string"}},
                    "allowed_elements": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "refine_top_candidates",
            "description": (
                "Perform bounded local perturbations around the best evaluated candidates from the previous search "
                "to improve score and reliability."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "max_total": {"type": "integer", "minimum": 5, "maximum": 40},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_similar_experimental",
            "description": "Retrieve the closest experimental literature alloys from hea_database.csv for a composition.",
            "parameters": {
                "type": "object",
                "properties": {
                    "composition": {
                        "type": "object",
                        "additionalProperties": {"type": "number"},
                    },
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 10},
                },
                "required": ["composition"],
            },
        },
    },
]
