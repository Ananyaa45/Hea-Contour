import json
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, ".")

from backend.agents.orchestrator import run_research_agent
from backend.agents.schemas import AlloyConstraints, ResearchRequest
from backend.agents.search import (
    MAX_CANDIDATES_LIMIT,
    assess_reliability,
    evaluate_candidate,
    generate_constrained_candidates,
    run_alloy_search,
    validate_elements,
)
from backend.agents.tools import parse_research_goal
from backend.main import ELEM_DB, app

client = TestClient(app)


# ── Phase 1 & 2: Element Validation & Atomic % Constraints ───────────────────


def test_validate_elements_accepts_supported():
    res = validate_elements(["Al", "Co", "Cr", "Fe", "Ni"])
    assert res == ["Al", "Co", "Cr", "Fe", "Ni"]


def test_validate_elements_rejects_unknown():
    with pytest.raises(ValueError, match="Unsupported element"):
        validate_elements(["Al", "Xx", "Ni"])


def test_infeasible_constraints_rejected():
    with pytest.raises(ValueError):
        AlloyConstraints(min_elements=5, max_elements=5, min_pct=25.0, max_pct=40.0)
    with pytest.raises(ValueError):
        AlloyConstraints(required_elements=["Al"], excluded_elements=["Al"])


def test_generate_constrained_candidates_respects_all_bounds():
    constraints = AlloyConstraints(
        allowed_elements=["Al", "Co", "Cr", "Fe", "Ni", "Ti"],
        required_elements=["Al", "Ti"],
        excluded_elements=["Co"],
        min_elements=4,
        max_elements=5,
        min_pct=10.0,
        max_pct=40.0,
    )
    comps = generate_constrained_candidates(constraints, n_candidates=20, seed=42)
    assert len(comps) == 20
    for comp in comps:
        assert 4 <= len(comp) <= 5
        assert "Al" in comp and "Ti" in comp
        assert "Co" not in comp
        assert abs(sum(comp.values()) - 100.0) <= 0.2
        for el, val in comp.items():
            assert el in ELEM_DB
            assert 10.0 <= val <= 40.0


def test_candidate_generation_is_bounded():
    constraints = AlloyConstraints(min_elements=4, max_elements=5, min_pct=5.0, max_pct=45.0)
    comps = generate_constrained_candidates(constraints, n_candidates=999, seed=1)
    assert len(comps) <= MAX_CANDIDATES_LIMIT


# ── Phase 2: ML Coupling, Reliability & Error Handling ───────────────────────


def test_evaluate_candidate_connects_ml_and_physics():
    cand = evaluate_candidate({"Al": 20, "Co": 20, "Cr": 20, "Fe": 20, "Ni": 20})
    assert cand.source == "ml_prediction"
    assert cand.is_experimental is False
    assert cand.ml["YS_pred"] > 0
    assert cand.ml["HV_pred"] > 0
    assert cand.physics["VEC"] > 0
    assert cand.physics["predicted_phase"] in {"FCC", "BCC", "FCC+BCC", "Intermetallic"}
    assert cand.reliability.out_of_distribution is False
    assert cand.closest_experimental_match is not None
    assert cand.closest_experimental_match["is_experimental"] is True


def test_ood_candidate_flagged_with_warning():
    cand = evaluate_candidate({"Al": 20, "Li": 20, "Mg": 20, "Sc": 20, "Ti": 20})
    assert cand.reliability.out_of_distribution is True
    assert cand.reliability.reliability_tier == "low_ood"
    assert len(cand.reliability.warnings) >= 1


def test_assess_reliability_flags_high_uncertainty():
    rel = assess_reliability(
        {"YS_pred": 500, "HV_pred": 200, "YS_uncertainty": 250, "HV_uncertainty": 90},
        confidence=0.6,
        closest_match={"distance": 12.0},
    )
    assert rel.out_of_distribution is False
    assert any("Yield Strength" in w for w in rel.warnings)
    assert any("Hardness" in w for w in rel.warnings)


def test_run_alloy_search_handles_partial_prediction_errors():
    calls = {"n": 0}

    def flaky_predict(req):
        calls["n"] += 1
        if calls["n"] % 3 == 0:
            raise RuntimeError("Simulated predictor transient error")
        return {
            "ml": {"YS_pred": 950, "HV_pred": 380, "YS_uncertainty": 40, "HV_uncertainty": 20},
            "physics": {"VEC": 7.4, "delta": 4.2, "omega": 2.1, "dChi": 0.12, "Tm": 1700.0, "rho": 7.1},
            "confidence": 0.8,
            "closest_match": {"name": "AlCoCrFeNi", "ys": None, "hv": 484.0, "ref": "7", "phases": "BCC", "distance": 8.0},
        }

    res = run_alloy_search(
        constraints=AlloyConstraints(min_elements=4, max_elements=5),
        n_candidates=12,
        top_k=5,
        seed=7,
        predict_fn=flaky_predict,
    )
    assert res["candidates_failed"] == 4
    assert res["candidates_evaluated"] == 8
    assert len(res["top_candidates"]) == 5
    assert res["top_candidates"][0].rank == 1


# ── Phase 3: Agentic AI Planning & Tool Calling ──────────────────────────────


def test_parse_research_goal_extracts_constraints():
    parsed = parse_research_goal(
        "Find lightweight FCC alloys with Al and Ti without Co and density < 6.5"
    )
    c = parsed["constraints"]
    assert "Al" in c.required_elements and "Ti" in c.required_elements
    assert "Co" in c.excluded_elements
    assert c.max_density == 6.5
    assert c.target_phase == "FCC"
    assert parsed["objectives"]["lightweight"] > 0.2


def test_scientific_planner_agent_workflow():
    req = ResearchRequest(
        goal="Discover high strength 5-element Al Co Cr Fe Ni alloys",
        n_candidates=15,
        top_k=4,
        seed=11,
        use_llm=False,
    )
    resp = run_research_agent(req)
    assert resp.mode == "scientific_planner"
    assert resp.candidates_evaluated >= 15
    assert len(resp.top_candidates) == 4
    assert resp.top_candidates[0].rank == 1
    tools_called = [t.tool for t in resp.tool_trace]
    assert "parse_research_goal" in tools_called
    assert "search_alloys" in tools_called
    assert "refine_alloys" in tools_called
    assert "find_similar_experimental" in tools_called
    assert "compare_candidates" in tools_called


def test_llm_tool_calling_loop_with_mock_caller():
    turn = {"i": 0}

    def mock_llm_caller(messages, tools, api_key, model):
        turn["i"] += 1
        if turn["i"] == 1:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "search_alloys",
                                        "arguments": json.dumps({"n_candidates": 10}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        if turn["i"] == 2:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {
                                        "name": "refine_top_candidates",
                                        "arguments": json.dumps({"max_total": 8}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "Completed iterative LLM tool-calling search and local refinement.",
                    }
                }
            ]
        }

    req = ResearchRequest(
        goal="High strength Co Cr Fe Ni Ti alloy",
        n_candidates=10,
        top_k=3,
        seed=3,
        use_llm=True,
    )
    resp = run_research_agent(req, llm_caller=mock_llm_caller)
    assert resp.mode == "llm_agent"
    assert "Completed iterative LLM tool-calling" in resp.interpretation
    assert len(resp.top_candidates) == 3
    tools_called = [t.tool for t in resp.tool_trace]
    assert "search_alloys" in tools_called
    assert "refine_top_candidates" in tools_called


# ── Phase 5: FastAPI Integration Tests ───────────────────────────────────────


def test_api_agent_research_endpoint():
    r = client.post(
        "/api/agent/research",
        json={
            "goal": "Find balanced Co Cr Fe Ni Al alloys",
            "n_candidates": 12,
            "top_k": 4,
            "seed": 5,
            "use_llm": False,
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["mode"] == "scientific_planner"
    assert len(data["top_candidates"]) == 4
    assert data["top_candidates"][0]["source"] == "ml_prediction"
    assert data["top_candidates"][0]["is_experimental"] is False
    assert "reliability" in data["top_candidates"][0]
    assert len(data["tool_trace"]) >= 4


def test_api_agent_research_rejects_unknown_elements():
    r = client.post(
        "/api/agent/research",
        json={
            "goal": "Test invalid element",
            "constraints": {
                "required_elements": ["Xx"],
                "min_elements": 4,
                "max_elements": 5,
            },
            "n_candidates": 10,
        },
    )
    assert r.status_code == 422


def test_api_agent_chat_endpoint():
    r = client.post(
        "/api/agent/chat",
        json={
            "goal": "Design lightweight Al Ti V Cr alloy",
            "n_candidates": 10,
            "top_k": 3,
            "seed": 9,
            "use_llm": False,
            "history": [{"role": "user", "content": "Looking for aerospace alloys"}],
        },
    )
    assert r.status_code == 200
    assert len(r.json()["top_candidates"]) == 3


def test_api_batch_predict_endpoint():
    r = client.post(
        "/api/batch_predict",
        json=[
            {"Al": 20, "Co": 20, "Cr": 20, "Fe": 20, "Ni": 20},
            {"Xx": 50, "Ni": 50},
        ],
    )
    assert r.status_code == 200
    results = r.json()["results"]
    assert len(results) == 2
    assert "ml" in results[0]
    assert "error" in results[1]
