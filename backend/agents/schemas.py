"""Pydantic schemas for constrained HEA candidate search and agentic research."""

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator, model_validator


class AlloyConstraints(BaseModel):
    """Composition and property constraints for alloy candidate generation."""

    allowed_elements: Optional[List[str]] = Field(
        default=None,
        description="Optional whitelist of element symbols from ELEM_DB.",
    )
    required_elements: List[str] = Field(
        default_factory=list,
        description="Elements that must appear in every generated candidate.",
    )
    excluded_elements: List[str] = Field(
        default_factory=list,
        description="Elements forbidden from generated candidates.",
    )
    min_elements: int = Field(default=4, ge=2, le=10)
    max_elements: int = Field(default=5, ge=2, le=10)
    min_pct: float = Field(default=5.0, ge=0.5, le=50.0)
    max_pct: float = Field(default=45.0, ge=5.0, le=95.0)
    max_density: Optional[float] = Field(default=None, gt=0.0, le=25.0)
    min_ys: Optional[float] = Field(default=None, ge=0.0)
    min_hv: Optional[float] = Field(default=None, ge=0.0)
    target_phase: Optional[str] = Field(default=None)

    @field_validator("target_phase")
    @classmethod
    def check_target_phase(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        normalized = v.strip().upper()
        if normalized in ("", "ANY"):
            return None
        allowed = {"FCC", "BCC", "FCC+BCC", "MIXED"}
        if normalized not in allowed:
            raise ValueError(f"target_phase must be one of {sorted(allowed)} or 'any'")
        return "FCC+BCC" if normalized == "MIXED" else normalized

    @model_validator(mode="after")
    def check_feasibility(self) -> "AlloyConstraints":
        if self.min_elements > self.max_elements:
            raise ValueError("min_elements cannot exceed max_elements.")
        if self.min_pct > self.max_pct:
            raise ValueError("min_pct cannot exceed max_pct.")
        if self.min_elements * self.min_pct > 100.0 + 1e-6:
            raise ValueError(
                f"Infeasible bounds: min_elements ({self.min_elements}) * min_pct ({self.min_pct}%) > 100%."
            )
        if self.max_elements * self.max_pct < 100.0 - 1e-6:
            raise ValueError(
                f"Infeasible bounds: max_elements ({self.max_elements}) * max_pct ({self.max_pct}%) < 100%."
            )
        overlap = set(self.required_elements) & set(self.excluded_elements)
        if overlap:
            raise ValueError(f"Elements cannot be both required and excluded: {sorted(overlap)}")
        if len(self.required_elements) > self.max_elements:
            raise ValueError(
                f"Number of required_elements ({len(self.required_elements)}) exceeds max_elements ({self.max_elements})."
            )
        if self.allowed_elements is not None:
            allowed_set = set(self.allowed_elements) - set(self.excluded_elements)
            missing_req = [el for el in self.required_elements if el not in allowed_set]
            if missing_req:
                raise ValueError(f"Required elements {missing_req} are not in allowed_elements.")
            if len(allowed_set) < self.min_elements:
                raise ValueError(
                    f"Only {len(allowed_set)} usable elements after exclusions, fewer than min_elements ({self.min_elements})."
                )
        return self


class ReliabilityAssessment(BaseModel):
    """Scientific reliability & out-of-distribution metadata for ML predictions."""

    confidence: float
    nearest_distance: Optional[float] = None
    ys_uncertainty: float
    hv_uncertainty: float
    relative_ys_uncertainty: float
    relative_hv_uncertainty: float
    out_of_distribution: bool
    reliability_tier: str
    warnings: List[str] = Field(default_factory=list)


class EvaluatedCandidate(BaseModel):
    """Single alloy candidate evaluated by physics descriptors + KNN ML model."""

    id: str
    formula: str
    composition: Dict[str, float]
    source: str = "ml_prediction"
    is_experimental: bool = False
    physics: Dict[str, Any]
    ml: Dict[str, float]
    reliability: ReliabilityAssessment
    closest_experimental_match: Optional[Dict[str, Any]] = None
    score: float
    score_breakdown: Dict[str, float]
    rank: int = 0


class ToolTraceStep(BaseModel):
    """Observable trace of an agent planning or tool-calling step."""

    step: int
    tool: str
    status: str
    summary: str
    inputs: Dict[str, Any] = Field(default_factory=dict)
    metrics: Dict[str, Any] = Field(default_factory=dict)


class ResearchRequest(BaseModel):
    """Input payload for /api/agent/research and /api/agent/chat."""

    goal: str = Field(
        default="Discover balanced high-strength solid-solution high-entropy alloys",
        min_length=3,
        max_length=1500,
    )
    constraints: Optional[AlloyConstraints] = None
    objectives: Optional[Dict[str, float]] = None
    n_candidates: int = Field(default=30, ge=5, le=150)
    top_k: int = Field(default=8, ge=1, le=25)
    seed: Optional[int] = None
    include_ood: bool = True
    use_llm: bool = True
    history: List[Dict[str, str]] = Field(default_factory=list)


class ResearchResponse(BaseModel):
    """Structured output returned by the research endpoint and agent orchestrator."""

    goal: str
    mode: str
    plan: Dict[str, Any]
    constraints_applied: Dict[str, Any]
    candidates_evaluated: int
    candidates_failed: int
    ood_count: int
    top_candidates: List[EvaluatedCandidate]
    comparison_summary: Dict[str, Any]
    interpretation: str
    scientific_caveats: List[str]
    tool_trace: List[ToolTraceStep]
