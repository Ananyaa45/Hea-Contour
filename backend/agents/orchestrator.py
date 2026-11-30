"""Agentic AI orchestrator for iterative HEA discovery, tool calling, and interpretation."""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Callable, Dict, List, Optional

from backend.agents.schemas import (
    AlloyConstraints,
    EvaluatedCandidate,
    ResearchRequest,
    ResearchResponse,
    ToolTraceStep,
)
from backend.agents.tools import (
    LLM_TOOL_SCHEMAS,
    compare_candidates,
    parse_research_goal,
    tool_find_similar_experimental,
    tool_refine_alloys,
    tool_search_alloys,
)

log = logging.getLogger("hea.agents.orchestrator")


def _build_interpretation(
    goal: str,
    plan: Dict[str, Any],
    top_candidates: List[EvaluatedCandidate],
    total_evaluated: int,
    ood_count: int,
    experimental_neighbors: List[Dict[str, Any]],
) -> str:
    """Generate a grounded scientific summary distinguishing ML predictions from experimental data."""
    if not top_candidates:
        return (
            f"No feasible candidates matched the constraints for '{goal}'. "
            "Try relaxing density, phase, or atomic-percentage bounds."
        )

    best = top_candidates[0]
    best_ys = best.ml.get("YS_pred", 0)
    best_ys_u = best.ml.get("YS_uncertainty", 0)
    best_hv = best.ml.get("HV_pred", 0)
    best_hv_u = best.ml.get("HV_uncertainty", 0)
    rho = best.physics.get("rho", "N/A")
    phase = best.physics.get("predicted_phase", "Unknown")
    conf = best.reliability.confidence

    lines = [
        f"Evaluated {total_evaluated} constrained alloy compositions for goal: \"{goal}\".",
        (
            f"Top ML-ranked candidate: {best.formula} (Score {best.score:.1f}/100) — "
            f"Predicted YS: {best_ys} ± {best_ys_u} MPa, Predicted HV: {best_hv} ± {best_hv_u} HV, "
            f"Calculated ρ: {rho} g/cm³, Phase regime: {phase}, Confidence: {conf:.2f} "
            f"[{best.reliability.reliability_tier}]."
        ),
    ]

    if best.reliability.out_of_distribution:
        lines.append(
            "Reliability notice: the top-ranked candidate lies outside the dense training region "
            f"(OOD; {ood_count}/{total_evaluated} evaluated candidates flagged as OOD). "
            "Treat its mechanical properties as exploratory extrapolation rather than verified behavior."
        )
    elif ood_count > 0:
        lines.append(
            f"Reliability summary: {ood_count} of {total_evaluated} evaluated candidates were flagged "
            "as out-of-distribution (low KNN proximity); in-distribution candidates were prioritized where possible."
        )

    if best.closest_experimental_match:
        cm = best.closest_experimental_match
        exp_parts = []
        if cm.get("ys") is not None:
            exp_parts.append(f"Expt. YS={cm['ys']} MPa")
        if cm.get("hv") is not None:
            exp_parts.append(f"Expt. HV={cm['hv']} HV")
        exp_str = ", ".join(exp_parts) if exp_parts else "no measured YS/HV recorded"
        lines.append(
            f"Closest experimental literature match (hea_database.csv): {cm.get('name')} "
            f"(feature distance={cm.get('distance')}, {exp_str}, ref={cm.get('ref') or 'N/A'})."
        )
    elif experimental_neighbors:
        top_exp = experimental_neighbors[0]
        lines.append(
            f"Nearest experimental reference alloy: {top_exp.get('name')} "
            f"(distance={top_exp.get('distance')})."
        )

    return " ".join(lines)


def _call_openai_chat(
    messages: List[Dict[str, Any]],
    tools: List[Dict[str, Any]],
    api_key: str,
    model: str,
) -> Dict[str, Any]:
    """Call OpenAI-compatible chat completions endpoint with tool calling."""
    import httpx

    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    resp = httpx.post(
        f"{base_url}/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": 0.2,
        },
        timeout=25.0,
    )
    resp.raise_for_status()
    return resp.json()


def _merge_pool_and_rank(
    primary_pool: List[EvaluatedCandidate],
    refined_pool: List[EvaluatedCandidate],
    top_k: int,
    include_ood: bool,
) -> List[EvaluatedCandidate]:
    """Merge primary and refined candidates, deduplicate by formula, and assign ranks."""
    by_formula: Dict[str, EvaluatedCandidate] = {}
    for cand in primary_pool + refined_pool:
        existing = by_formula.get(cand.formula)
        if existing is None or cand.score > existing.score:
            by_formula[cand.formula] = cand

    merged = list(by_formula.values())
    if not include_ood:
        in_dist = [c for c in merged if not c.reliability.out_of_distribution]
        if in_dist:
            merged = in_dist

    merged.sort(key=lambda c: (-c.score, -c.reliability.confidence, c.formula))
    top = merged[:top_k]
    for idx, cand in enumerate(top, start=1):
        cand.rank = idx
    return top


def _run_llm_tool_loop(
    req: ResearchRequest,
    plan: Dict[str, Any],
    api_key: str,
    llm_caller: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Execute an iterative LLM tool-calling loop (up to 4 tool rounds) using
    search_alloys, refine_top_candidates, and find_similar_experimental.
    Returns None if LLM call fails so caller can fall back cleanly.
    """
    caller = llm_caller or _call_openai_chat
    model = os.environ.get("HEA_LLM_MODEL", "gpt-4o-mini")
    constraints: AlloyConstraints = plan["constraints"]
    objectives: Dict[str, float] = plan["objectives"]

    system_prompt = (
        "You are an expert materials scientist orchestrating High-Entropy Alloy (HEA) discovery. "
        "You MUST use the provided tools to search constrained compositions, refine top candidates, "
        "and compare against experimental literature matches. Never fabricate numbers; always distinguish "
        "KNN ML predictions (with uncertainty) from experimental measurements, and call out out-of-distribution flags."
    )

    messages: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for item in req.history[-6:]:
        role = item.get("role")
        content = item.get("content")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content})

    messages.append(
        {
            "role": "user",
            "content": (
                f"Research goal: {req.goal}\n"
                f"Parsed constraints: {json.dumps(constraints.model_dump())}\n"
                f"Objective weights: {json.dumps(objectives)}\n"
                f"Candidate budget: {req.n_candidates}, return top {req.top_k}."
            ),
        }
    )

    all_evaluated: List[EvaluatedCandidate] = []
    total_evaluated = 0
    total_failed = 0
    trace: List[ToolTraceStep] = []
    step_num = 1
    final_text: Optional[str] = None
    exp_neighbors: List[Dict[str, Any]] = []

    for _round in range(4):
        try:
            raw = caller(messages, LLM_TOOL_SCHEMAS, api_key, model)
            choice = raw["choices"][0]["message"]
        except Exception as exc:
            log.warning("LLM agent round failed, falling back to scientific planner: %s", exc)
            return None

        messages.append(choice)
        tool_calls = choice.get("tool_calls") or []
        if not tool_calls:
            final_text = choice.get("content")
            break

        for tc in tool_calls:
            fn_info = tc.get("function", {})
            fn_name = fn_info.get("name", "")
            try:
                args = json.loads(fn_info.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}

            if fn_name == "search_alloys":
                search_constraints = AlloyConstraints(
                    allowed_elements=args.get("allowed_elements", constraints.allowed_elements),
                    required_elements=args.get("required_elements", constraints.required_elements),
                    excluded_elements=args.get("excluded_elements", constraints.excluded_elements),
                    min_elements=args.get("min_elements", constraints.min_elements),
                    max_elements=args.get("max_elements", constraints.max_elements),
                    min_pct=args.get("min_pct", constraints.min_pct),
                    max_pct=args.get("max_pct", constraints.max_pct),
                    max_density=constraints.max_density,
                    min_ys=constraints.min_ys,
                    min_hv=constraints.min_hv,
                    target_phase=constraints.target_phase,
                )
                n_cand = min(int(args.get("n_candidates", req.n_candidates)), req.n_candidates)
                res = tool_search_alloys(
                    constraints=search_constraints,
                    objectives=objectives,
                    n_candidates=n_cand,
                    top_k=req.top_k,
                    seed=req.seed,
                    include_ood=req.include_ood,
                )
                all_evaluated.extend(res["all_evaluated"])
                total_evaluated += res["candidates_evaluated"]
                total_failed += res["candidates_failed"]
                tool_payload = {
                    "candidates_evaluated": res["candidates_evaluated"],
                    "ood_count": res["ood_count"],
                    "top_candidates": [
                        {
                            "formula": c.formula,
                            "score": c.score,
                            "YS_pred": c.ml.get("YS_pred"),
                            "YS_uncertainty": c.ml.get("YS_uncertainty"),
                            "HV_pred": c.ml.get("HV_pred"),
                            "rho": c.physics.get("rho"),
                            "phase": c.physics.get("predicted_phase"),
                            "confidence": c.reliability.confidence,
                            "out_of_distribution": c.reliability.out_of_distribution,
                        }
                        for c in res["top_candidates"][:5]
                    ],
                }
                trace.append(
                    ToolTraceStep(
                        step=step_num,
                        tool="search_alloys",
                        status="ok",
                        summary=f"LLM invoked search_alloys on {res['candidates_evaluated']} candidates.",
                        inputs={"n_candidates": n_cand},
                        metrics={"ood_count": res["ood_count"], "failed": res["candidates_failed"]},
                    )
                )
                step_num += 1

            elif fn_name == "refine_top_candidates":
                seeds = sorted(all_evaluated, key=lambda c: (-c.score, -c.reliability.confidence))[:4]
                res = tool_refine_alloys(
                    seed_candidates=seeds,
                    constraints=constraints,
                    objectives=objectives,
                    max_total=min(int(args.get("max_total", 20)), 30),
                    seed=req.seed,
                )
                all_evaluated.extend(res["candidates"])
                total_evaluated += res["candidates_evaluated"]
                total_failed += res["candidates_failed"]
                tool_payload = {
                    "refined_evaluated": res["candidates_evaluated"],
                    "best_refined": [
                        {"formula": c.formula, "score": c.score, "YS_pred": c.ml.get("YS_pred")}
                        for c in sorted(res["candidates"], key=lambda x: -x.score)[:3]
                    ],
                }
                trace.append(
                    ToolTraceStep(
                        step=step_num,
                        tool="refine_top_candidates",
                        status="ok",
                        summary=f"LLM refined {res['candidates_evaluated']} local compositional neighbors.",
                        inputs={"seed_count": len(seeds)},
                        metrics={"evaluated": res["candidates_evaluated"]},
                    )
                )
                step_num += 1

            elif fn_name == "find_similar_experimental":
                comp = args.get("composition") or (all_evaluated[0].composition if all_evaluated else {"Al": 20, "Co": 20, "Cr": 20, "Fe": 20, "Ni": 20})
                res = tool_find_similar_experimental(comp, top_k=int(args.get("top_k", 3)))
                exp_neighbors = res["experimental_matches"]
                tool_payload = res
                trace.append(
                    ToolTraceStep(
                        step=step_num,
                        tool="find_similar_experimental",
                        status="ok",
                        summary=f"Retrieved {len(exp_neighbors)} closest experimental alloys.",
                        inputs={"elements": sorted(comp.keys())},
                        metrics={"matches": len(exp_neighbors)},
                    )
                )
                step_num += 1
            else:
                tool_payload = {"error": f"Unknown tool: {fn_name}"}

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.get("id", f"call_{step_num}"),
                    "content": json.dumps(tool_payload),
                }
            )

    if not all_evaluated:
        return None

    top = _merge_pool_and_rank(all_evaluated, [], req.top_k, req.include_ood)
    ood_count = sum(1 for c in all_evaluated if c.reliability.out_of_distribution)
    return {
        "mode": "llm_agent",
        "top_candidates": top,
        "candidates_evaluated": total_evaluated,
        "candidates_failed": total_failed,
        "ood_count": ood_count,
        "interpretation": final_text
        or _build_interpretation(req.goal, plan, top, total_evaluated, ood_count, exp_neighbors),
        "trace": trace,
    }


def run_research_agent(
    req: ResearchRequest,
    llm_caller: Optional[Callable[..., Dict[str, Any]]] = None,
) -> ResearchResponse:
    """
    Execute the end-to-end HEA research agent:
    1. Parse natural-language goal & validate constraints/elements
    2. Run LLM tool-calling loop if configured (or deterministic multi-step scientific planner)
    3. Compare candidates, attach experimental neighbors, and return grounded interpretation
    """
    trace: List[ToolTraceStep] = []
    plan = parse_research_goal(
        req.goal,
        explicit_constraints=req.constraints,
        explicit_objectives=req.objectives,
    )
    constraints: AlloyConstraints = plan["constraints"]
    objectives: Dict[str, float] = plan["objectives"]

    trace.append(
        ToolTraceStep(
            step=1,
            tool="parse_research_goal",
            status="ok",
            summary=f"Parsed goal into objectives ({', '.join(plan['focus_tags'])}) and validated constraints.",
            inputs={"goal": req.goal},
            metrics={
                "min_elements": constraints.min_elements,
                "max_elements": constraints.max_elements,
                "min_pct": constraints.min_pct,
                "max_pct": constraints.max_pct,
                "required_elements": constraints.required_elements,
            },
        )
    )

    api_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("HEA_LLM_API_KEY")
    if req.use_llm and (api_key or llm_caller is not None):
        llm_res = _run_llm_tool_loop(req, plan, api_key or "mock-key", llm_caller=llm_caller)
        if llm_res is not None:
            for item in llm_res["trace"]:
                item.step = len(trace) + 1
                trace.append(item)
            comp_summary = compare_candidates(llm_res["top_candidates"])
            return ResearchResponse(
                goal=req.goal,
                mode=llm_res["mode"],
                plan={
                    "focus_tags": plan["focus_tags"],
                    "objectives": objectives,
                    "strategy": plan["strategy"],
                },
                constraints_applied=constraints.model_dump(),
                candidates_evaluated=llm_res["candidates_evaluated"],
                candidates_failed=llm_res["candidates_failed"],
                ood_count=llm_res["ood_count"],
                top_candidates=llm_res["top_candidates"],
                comparison_summary=comp_summary,
                interpretation=llm_res["interpretation"],
                scientific_caveats=[
                    "ML property values (YS_pred, HV_pred) are distance-weighted KNN estimates, not experimental measurements.",
                    "Candidates marked out_of_distribution=True lie far from training alloys and carry higher extrapolation risk.",
                    "Phase predictions use empirical VEC/delta/omega rules and should be verified with CALPHAD or XRD.",
                ],
                tool_trace=trace,
            )

    # Deterministic multi-step scientific planner & iterative discovery
    explore_budget = max(5, min(req.n_candidates, 120))
    refine_budget = min(20, max(5, req.n_candidates // 3))

    search_res = tool_search_alloys(
        constraints=constraints,
        objectives=objectives,
        n_candidates=explore_budget,
        top_k=req.top_k,
        seed=req.seed,
        include_ood=req.include_ood,
    )
    trace.append(
        ToolTraceStep(
            step=len(trace) + 1,
            tool="search_alloys",
            status="ok",
            summary=(
                f"Generated and evaluated {search_res['candidates_evaluated']} bounded compositions "
                f"via extract_physics() + KNN ML."
            ),
            inputs={"n_candidates": explore_budget},
            metrics={
                "evaluated": search_res["candidates_evaluated"],
                "failed": search_res["candidates_failed"],
                "ood_count": search_res["ood_count"],
            },
        )
    )

    primary_pool: List[EvaluatedCandidate] = search_res["all_evaluated"]
    # Prefer non-OOD seeds for local refinement when available
    reliable_seeds = [c for c in primary_pool if not c.reliability.out_of_distribution]
    seed_pool = (reliable_seeds or primary_pool)[:4]

    refine_res = tool_refine_alloys(
        seed_candidates=seed_pool,
        constraints=constraints,
        objectives=objectives,
        max_total=refine_budget,
        seed=None if req.seed is None else req.seed + 17,
    )
    trace.append(
        ToolTraceStep(
            step=len(trace) + 1,
            tool="refine_alloys",
            status="ok",
            summary=(
                f"Explored {refine_res['candidates_evaluated']} local perturbations around "
                f"{len(seed_pool)} top seed alloys."
            ),
            inputs={"seeds": [s.formula for s in seed_pool]},
            metrics={
                "evaluated": refine_res["candidates_evaluated"],
                "failed": refine_res["candidates_failed"],
            },
        )
    )

    top_candidates = _merge_pool_and_rank(
        primary_pool,
        refine_res["candidates"],
        top_k=req.top_k,
        include_ood=req.include_ood,
    )

    exp_neighbors: List[Dict[str, Any]] = []
    if top_candidates:
        sim_res = tool_find_similar_experimental(top_candidates[0].composition, top_k=3)
        exp_neighbors = sim_res["experimental_matches"]
        trace.append(
            ToolTraceStep(
                step=len(trace) + 1,
                tool="find_similar_experimental",
                status="ok",
                summary=f"Cross-checked {top_candidates[0].formula} against {len(exp_neighbors)} experimental database alloys.",
                inputs={"formula": top_candidates[0].formula},
                metrics={"matches_found": len(exp_neighbors)},
            )
        )

    comp_summary = compare_candidates(top_candidates)
    trace.append(
        ToolTraceStep(
            step=len(trace) + 1,
            tool="compare_candidates",
            status="ok",
            summary=f"Ranked and summarized top {len(top_candidates)} candidates.",
            metrics={"top_formula": top_candidates[0].formula if top_candidates else None},
        )
    )

    total_evaluated = search_res["candidates_evaluated"] + refine_res["candidates_evaluated"]
    total_failed = search_res["candidates_failed"] + refine_res["candidates_failed"]
    combined_unique = {c.formula: c for c in primary_pool + refine_res["candidates"]}
    ood_count = sum(1 for c in combined_unique.values() if c.reliability.out_of_distribution)

    interpretation = _build_interpretation(
        req.goal,
        plan,
        top_candidates,
        len(combined_unique),
        ood_count,
        exp_neighbors,
    )

    return ResearchResponse(
        goal=req.goal,
        mode="scientific_planner",
        plan={
            "focus_tags": plan["focus_tags"],
            "objectives": objectives,
            "strategy": plan["strategy"],
        },
        constraints_applied=constraints.model_dump(),
        candidates_evaluated=total_evaluated,
        candidates_failed=total_failed,
        ood_count=ood_count,
        top_candidates=top_candidates,
        comparison_summary=comp_summary,
        interpretation=interpretation,
        scientific_caveats=[
            "ML property values (YS_pred, HV_pred) are distance-weighted KNN estimates, not experimental measurements.",
            "Candidates marked out_of_distribution=True lie far from training alloys and carry higher extrapolation risk.",
            "Phase predictions use empirical VEC/delta/omega rules and should be verified with CALPHAD or XRD.",
        ],
        tool_trace=trace,
    )
