"""Constrained alloy candidate generation, ML-coupled evaluation, and ranking."""

from __future__ import annotations

import hashlib
import logging
import math
import random
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from backend.agents.schemas import (
    AlloyConstraints,
    EvaluatedCandidate,
    ReliabilityAssessment,
)

log = logging.getLogger("hea.agents.search")

MAX_CANDIDATES_LIMIT = 150
OOD_DISTANCE_THRESHOLD = 26.0
LOW_CONFIDENCE_THRESHOLD = 0.35
HIGH_CONFIDENCE_THRESHOLD = 0.65
HIGH_REL_UNCERTAINTY_THRESHOLD = 0.35

DEFAULT_OBJECTIVE_WEIGHTS: Dict[str, float] = {
    "ys": 0.35,
    "hv": 0.25,
    "lightweight": 0.15,
    "stability": 0.15,
    "confidence": 0.10,
    "refractory": 0.0,
}


def _get_backend():
    """Lazy import of backend.main to avoid circular import at module load."""
    import backend.main as ml_backend

    return ml_backend


def validate_elements(
    elements: Iterable[str],
    elem_db: Optional[Dict[str, dict]] = None,
) -> List[str]:
    """Validate that all element symbols exist in ELEM_DB and return unique ordered list."""
    db = elem_db if elem_db is not None else _get_backend().ELEM_DB
    cleaned: List[str] = []
    seen = set()
    invalid: List[str] = []
    for raw in elements:
        sym = str(raw).strip()
        if not sym:
            continue
        if sym not in db:
            invalid.append(sym)
        elif sym not in seen:
            seen.add(sym)
            cleaned.append(sym)
    if invalid:
        supported = ", ".join(sorted(db.keys()))
        raise ValueError(
            f"Unsupported element(s): {invalid}. Supported elements in ELEM_DB: [{supported}]"
        )
    return cleaned


def validate_constraints(
    constraints: AlloyConstraints,
    elem_db: Optional[Dict[str, dict]] = None,
) -> AlloyConstraints:
    """Validate element lists in AlloyConstraints against ELEM_DB."""
    db = elem_db if elem_db is not None else _get_backend().ELEM_DB
    req = validate_elements(constraints.required_elements, db)
    exc = validate_elements(constraints.excluded_elements, db)
    allowed = (
        validate_elements(constraints.allowed_elements, db)
        if constraints.allowed_elements is not None
        else None
    )
    return AlloyConstraints(
        allowed_elements=allowed,
        required_elements=req,
        excluded_elements=exc,
        min_elements=constraints.min_elements,
        max_elements=constraints.max_elements,
        min_pct=constraints.min_pct,
        max_pct=constraints.max_pct,
        max_density=constraints.max_density,
        min_ys=constraints.min_ys,
        min_hv=constraints.min_hv,
        target_phase=constraints.target_phase,
    )


def composition_to_formula(comp: Dict[str, float]) -> str:
    """Format a normalised composition dict into a readable atomic-percent formula."""
    parts = [
        f"{el}{round(val, 1):g}"
        for el, val in sorted(comp.items(), key=lambda kv: (-kv[1], kv[0]))
        if val > 0.05
    ]
    return "".join(parts)


def predict_phase_from_physics(phys: Dict[str, float]) -> str:
    """Estimate solid-solution phase regime from VEC, delta, and omega."""
    vec = float(phys.get("VEC", 0.0) or 0.0)
    delta = float(phys.get("delta", 0.0) or 0.0)
    omega = float(phys.get("omega", 0.0) or 0.0)
    if delta > 6.6 and omega < 1.1:
        return "Intermetallic"
    if vec >= 8.0:
        return "FCC"
    if vec <= 6.87:
        return "BCC"
    return "FCC+BCC"


def _sample_bounded_simplex(
    k: int,
    min_pct: float,
    max_pct: float,
    rng: random.Random,
) -> List[float]:
    """Sample k percentages in [min_pct, max_pct] summing to exactly 100.0 (to 0.1%)."""
    if k * min_pct > 100.0 + 1e-6 or k * max_pct < 100.0 - 1e-6:
        raise ValueError(
            f"Cannot distribute 100% across {k} elements with bounds [{min_pct}, {max_pct}]."
        )

    values = [min_pct] * k
    remaining = 100.0 - sum(values)
    caps = [max_pct - min_pct] * k

    # Iteratively distribute remaining mass using random weights clipped to capacities
    for _ in range(25):
        if remaining <= 1e-6:
            break
        active = [i for i in range(k) if caps[i] > 1e-6]
        if not active:
            break
        weights = [rng.random() + 0.05 for _ in active]
        w_sum = sum(weights)
        allocated = 0.0
        for idx, w in zip(active, weights):
            share = min(caps[idx], remaining * (w / w_sum))
            values[idx] += share
            caps[idx] -= share
            allocated += share
        remaining -= allocated

    # Round to 0.1% while keeping each element within [min_pct, max_pct] and sum == 100.0
    rounded = [round(v, 1) for v in values]
    rounded = [max(min_pct, min(max_pct, v)) for v in rounded]
    diff_tenths = round((100.0 - sum(rounded)) * 10)
    step = 0.1 if diff_tenths > 0 else -0.1
    guard = 0
    while diff_tenths != 0 and guard < 1000:
        guard += 1
        order = list(range(k))
        rng.shuffle(order)
        moved = False
        for i in order:
            candidate = round(rounded[i] + step, 1)
            if min_pct - 1e-9 <= candidate <= max_pct + 1e-9:
                rounded[i] = candidate
                diff_tenths += -1 if step > 0 else 1
                moved = True
                break
        if not moved:
            break
    return rounded


def generate_constrained_candidates(
    constraints: AlloyConstraints,
    n_candidates: int = 30,
    seed: Optional[int] = None,
    elem_db: Optional[Dict[str, dict]] = None,
) -> List[Dict[str, float]]:
    """
    Generate up to MAX_CANDIDATES_LIMIT diverse alloy compositions respecting
    supported elements, required/excluded elements, element-count bounds, and
    atomic-percentage bounds.
    """
    db = elem_db if elem_db is not None else _get_backend().ELEM_DB
    validated = validate_constraints(constraints, db)

    bounded_n = max(1, min(int(n_candidates), MAX_CANDIDATES_LIMIT))
    rng = random.Random(seed)

    pool_base = (
        list(validated.allowed_elements)
        if validated.allowed_elements is not None
        else sorted(db.keys())
    )
    excluded = set(validated.excluded_elements)
    required = list(validated.required_elements)
    optional_pool = [el for el in pool_base if el not in excluded and el not in required]

    usable_total = len(required) + len(optional_pool)
    if usable_total < validated.min_elements:
        raise ValueError(
            f"Only {usable_total} usable elements available, fewer than min_elements={validated.min_elements}."
        )

    eff_min_el = max(validated.min_elements, len(required))
    eff_max_el = min(validated.max_elements, usable_total)
    if eff_min_el > eff_max_el:
        raise ValueError("No feasible element count satisfies required_elements and min/max_elements.")

    # Filter element counts that are simultaneously feasible with [min_pct, max_pct]
    feasible_counts = [
        k
        for k in range(eff_min_el, eff_max_el + 1)
        if k * validated.min_pct <= 100.0 + 1e-6 and k * validated.max_pct >= 100.0 - 1e-6
    ]
    if not feasible_counts:
        raise ValueError(
            "No element count in [min_elements, max_elements] can sum to 100% under [min_pct, max_pct]."
        )

    candidates: List[Dict[str, float]] = []
    seen_formulas = set()
    max_attempts = bounded_n * 8

    for _ in range(max_attempts):
        if len(candidates) >= bounded_n:
            break
        k = rng.choice(feasible_counts)
        extra_needed = k - len(required)
        chosen = list(required) + rng.sample(optional_pool, extra_needed)
        pcts = _sample_bounded_simplex(k, validated.min_pct, validated.max_pct, rng)
        comp = {el: round(pct, 1) for el, pct in zip(chosen, pcts)}
        sig = tuple(sorted((el, round(v, 0)) for el, v in comp.items()))
        if sig in seen_formulas and len(candidates) < bounded_n // 2:
            continue
        seen_formulas.add(sig)
        candidates.append(comp)

    return candidates


def assess_reliability(
    ml_result: Dict[str, Any],
    confidence: float,
    closest_match: Optional[Dict[str, Any]],
) -> ReliabilityAssessment:
    """Assess KNN prediction reliability and flag out-of-distribution candidates."""
    ys_pred = float(ml_result.get("YS_pred", 0.0) or 0.0)
    hv_pred = float(ml_result.get("HV_pred", 0.0) or 0.0)
    ys_unc = float(ml_result.get("YS_uncertainty", 0.0) or 0.0)
    hv_unc = float(ml_result.get("HV_uncertainty", 0.0) or 0.0)

    rel_ys = round(ys_unc / max(abs(ys_pred), 1.0), 3)
    rel_hv = round(hv_unc / max(abs(hv_pred), 1.0), 3)
    nearest_dist = (
        float(closest_match["distance"])
        if closest_match and closest_match.get("distance") is not None
        else None
    )

    warnings: List[str] = []
    is_ood = confidence < LOW_CONFIDENCE_THRESHOLD or (
        nearest_dist is not None and nearest_dist > OOD_DISTANCE_THRESHOLD
    )

    if is_ood:
        dist_msg = f"{nearest_dist:.1f}" if nearest_dist is not None else "unknown"
        warnings.append(
            f"Out-of-distribution composition (nearest training alloy distance={dist_msg}, "
            f"confidence={confidence:.2f}); treat ML values as exploratory extrapolation."
        )
    if rel_ys > HIGH_REL_UNCERTAINTY_THRESHOLD:
        warnings.append(
            f"High KNN neighbor spread on Yield Strength (±{ys_unc:.0f} MPa, {rel_ys * 100:.0f}% relative)."
        )
    if rel_hv > HIGH_REL_UNCERTAINTY_THRESHOLD:
        warnings.append(
            f"High KNN neighbor spread on Hardness (±{hv_unc:.0f} HV, {rel_hv * 100:.0f}% relative)."
        )

    if is_ood:
        tier = "low_ood"
    elif confidence >= HIGH_CONFIDENCE_THRESHOLD and rel_ys <= 0.25 and rel_hv <= 0.25:
        tier = "high"
    else:
        tier = "moderate"

    return ReliabilityAssessment(
        confidence=round(float(confidence), 3),
        nearest_distance=round(nearest_dist, 3) if nearest_dist is not None else None,
        ys_uncertainty=round(ys_unc, 1),
        hv_uncertainty=round(hv_unc, 1),
        relative_ys_uncertainty=rel_ys,
        relative_hv_uncertainty=rel_hv,
        out_of_distribution=is_ood,
        reliability_tier=tier,
        warnings=warnings,
    )


def score_candidate(
    physics: Dict[str, Any],
    ml: Dict[str, Any],
    reliability: ReliabilityAssessment,
    objectives: Optional[Dict[str, float]] = None,
    constraints: Optional[AlloyConstraints] = None,
) -> Tuple[float, Dict[str, float]]:
    """Compute weighted multi-objective score (0-100 scale) and component breakdown."""
    weights = dict(DEFAULT_OBJECTIVE_WEIGHTS)
    if objectives:
        for k, v in objectives.items():
            if k in weights and v is not None:
                weights[k] = max(0.0, float(v))

    w_sum = sum(weights.values())
    if w_sum <= 0:
        weights = dict(DEFAULT_OBJECTIVE_WEIGHTS)
        w_sum = sum(weights.values())
    norm_w = {k: v / w_sum for k, v in weights.items()}

    ys = float(ml.get("YS_pred", 0.0) or 0.0)
    hv = float(ml.get("HV_pred", 0.0) or 0.0)
    rho = float(physics.get("rho", 8.0) or 8.0)
    omega = float(physics.get("omega", 1.0) or 1.0)
    delta = float(physics.get("delta", 6.0) or 6.0)
    tm = float(physics.get("Tm", 1500.0) or 1500.0)

    ys_score = max(0.0, min(1.0, ys / 1600.0))
    hv_score = max(0.0, min(1.0, hv / 650.0))
    lightweight_score = max(0.0, min(1.0, (12.5 - rho) / 10.0))
    refractory_score = max(0.0, min(1.0, (tm - 1200.0) / 1800.0))

    # Solid-solution stability (Zhang & Yang criterion: omega >= 1.1, delta <= 6.6%)
    omega_term = min(1.0, omega / 2.0)
    delta_term = max(0.0, min(1.0, 1.0 - max(0.0, delta - 4.0) / 6.0))
    stability_score = 0.5 * omega_term + 0.5 * delta_term

    conf_score = reliability.confidence
    if reliability.out_of_distribution:
        conf_score *= 0.4

    breakdown = {
        "ys": round(ys_score, 3),
        "hv": round(hv_score, 3),
        "lightweight": round(lightweight_score, 3),
        "stability": round(stability_score, 3),
        "confidence": round(conf_score, 3),
        "refractory": round(refractory_score, 3),
    }

    raw = sum(norm_w[k] * breakdown[k] for k in norm_w)

    # Apply soft penalty for property/phase constraint misses so compliant candidates rank first
    penalty = 0.0
    if constraints:
        if constraints.max_density is not None and rho > constraints.max_density:
            penalty += min(0.35, (rho - constraints.max_density) * 0.08)
        if constraints.min_ys is not None and ys < constraints.min_ys:
            penalty += min(0.35, (constraints.min_ys - ys) / max(constraints.min_ys, 100.0) * 0.5)
        if constraints.min_hv is not None and hv < constraints.min_hv:
            penalty += min(0.35, (constraints.min_hv - hv) / max(constraints.min_hv, 50.0) * 0.5)
        if constraints.target_phase and physics.get("predicted_phase") != constraints.target_phase:
            penalty += 0.15

    final_score = max(0.0, min(100.0, (raw - penalty) * 100.0))
    breakdown["constraint_penalty"] = round(penalty * 100.0, 2)
    return round(final_score, 2), breakdown


def evaluate_candidate(
    composition: Dict[str, float],
    objectives: Optional[Dict[str, float]] = None,
    constraints: Optional[AlloyConstraints] = None,
    predict_fn: Optional[Callable[[Any], dict]] = None,
    extract_physics_fn: Optional[Callable[[Dict[str, float]], Dict[str, float]]] = None,
) -> EvaluatedCandidate:
    """
    Evaluate one composition using backend.main's extract_physics() and
    predict_properties() (which calls knn_predict_with_uncertainty()).
    """
    ml_backend = _get_backend()
    validate_elements(composition.keys(), ml_backend.ELEM_DB)

    total = sum(v for v in composition.values() if v > 0)
    if total <= 0:
        raise ValueError("Composition must have positive elemental percentages.")
    comp_norm = {k: round((v / total) * 100.0, 2) for k, v in composition.items() if v > 0}

    req = ml_backend.PredictionRequest(composition=comp_norm)
    pred_callable = predict_fn or ml_backend.predict_properties
    phys_callable = extract_physics_fn or ml_backend.extract_physics

    ml_out = pred_callable(req)
    full_phys = phys_callable(comp_norm)
    merged_phys = {**ml_out.get("physics", {}), **full_phys}
    merged_phys["predicted_phase"] = predict_phase_from_physics(merged_phys)

    ml_metrics = dict(ml_out.get("ml", {}))
    confidence = float(ml_out.get("confidence", 0.0) or 0.0)
    closest = ml_out.get("closest_match")
    if closest is not None:
        closest = {**closest, "source": "experimental_database", "is_experimental": True}

    reliability = assess_reliability(ml_metrics, confidence, closest)
    score, breakdown = score_candidate(merged_phys, ml_metrics, reliability, objectives, constraints)

    formula = composition_to_formula(comp_norm)
    cid = hashlib.sha1(formula.encode()).hexdigest()[:10]

    return EvaluatedCandidate(
        id=cid,
        formula=formula,
        composition=comp_norm,
        source="ml_prediction",
        is_experimental=False,
        physics=merged_phys,
        ml=ml_metrics,
        reliability=reliability,
        closest_experimental_match=closest,
        score=score,
        score_breakdown=breakdown,
        rank=0,
    )


def run_alloy_search(
    constraints: Optional[AlloyConstraints] = None,
    objectives: Optional[Dict[str, float]] = None,
    n_candidates: int = 30,
    top_k: int = 8,
    seed: Optional[int] = None,
    include_ood: bool = True,
    predict_fn: Optional[Callable[[Any], dict]] = None,
    extract_physics_fn: Optional[Callable[[Dict[str, float]], Dict[str, float]]] = None,
) -> Dict[str, Any]:
    """
    Generate constrained alloy candidates, evaluate them via the ML & physics
    backend with bounded evaluation and error handling, and return ranked results.
    """
    active_constraints = validate_constraints(constraints or AlloyConstraints())
    bounded_n = max(1, min(int(n_candidates), MAX_CANDIDATES_LIMIT))
    bounded_top_k = max(1, min(int(top_k), 25))

    raw_compositions = generate_constrained_candidates(
        active_constraints,
        n_candidates=bounded_n,
        seed=seed,
    )

    evaluated: List[EvaluatedCandidate] = []
    failed = 0
    errors: List[str] = []

    for comp in raw_compositions:
        try:
            cand = evaluate_candidate(
                comp,
                objectives=objectives,
                constraints=active_constraints,
                predict_fn=predict_fn,
                extract_physics_fn=extract_physics_fn,
            )
            evaluated.append(cand)
        except Exception as exc:
            failed += 1
            if len(errors) < 5:
                errors.append(str(exc))
            log.warning("Candidate evaluation failed: %s", exc)

    ood_count = sum(1 for c in evaluated if c.reliability.out_of_distribution)

    pool = evaluated if include_ood else [c for c in evaluated if not c.reliability.out_of_distribution]
    if not pool and evaluated:
        # Never return empty if all candidates were OOD; return evaluated with OOD warnings intact
        pool = evaluated

    pool.sort(key=lambda c: (-c.score, -c.reliability.confidence, c.formula))
    top = pool[:bounded_top_k]
    for idx, cand in enumerate(top, start=1):
        cand.rank = idx

    return {
        "constraints_applied": active_constraints.model_dump(),
        "candidates_generated": len(raw_compositions),
        "candidates_evaluated": len(evaluated),
        "candidates_failed": failed,
        "ood_count": ood_count,
        "errors": errors,
        "all_evaluated": pool,
        "top_candidates": top,
    }


def refine_around_candidates(
    seed_candidates: List[EvaluatedCandidate],
    constraints: AlloyConstraints,
    objectives: Optional[Dict[str, float]] = None,
    variations_per_seed: int = 5,
    max_total: int = 25,
    seed: Optional[int] = None,
    predict_fn: Optional[Callable[[Any], dict]] = None,
    extract_physics_fn: Optional[Callable[[Dict[str, float]], Dict[str, float]]] = None,
) -> Dict[str, Any]:
    """
    Perform bounded local composition perturbation around top candidates while
    strictly preserving element support and [min_pct, max_pct] constraints.
    """
    validated = validate_constraints(constraints)
    rng = random.Random(seed)
    perturbed_comps: List[Dict[str, float]] = []
    seen = {c.formula for c in seed_candidates}

    budget = min(max_total, MAX_CANDIDATES_LIMIT)
    for base in seed_candidates[:4]:
        els = list(base.composition.keys())
        if len(els) < 2:
            continue
        for _ in range(variations_per_seed):
            if len(perturbed_comps) >= budget:
                break
            comp = dict(base.composition)
            donor, receiver = rng.sample(els, 2)
            delta = round(rng.uniform(1.5, 6.0), 1)
            new_donor = round(comp[donor] - delta, 1)
            new_recv = round(comp[receiver] + delta, 1)
            if new_donor >= validated.min_pct and new_recv <= validated.max_pct:
                comp[donor] = new_donor
                comp[receiver] = new_recv
                formula = composition_to_formula(comp)
                if formula not in seen:
                    seen.add(formula)
                    perturbed_comps.append(comp)

    evaluated: List[EvaluatedCandidate] = []
    failed = 0
    for comp in perturbed_comps:
        try:
            evaluated.append(
                evaluate_candidate(
                    comp,
                    objectives=objectives,
                    constraints=validated,
                    predict_fn=predict_fn,
                    extract_physics_fn=extract_physics_fn,
                )
            )
        except Exception:
            failed += 1

    return {
        "candidates_evaluated": len(evaluated),
        "candidates_failed": failed,
        "candidates": evaluated,
    }
