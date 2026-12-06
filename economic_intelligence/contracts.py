"""Versioned, typed data contracts (schema v0.1.0).

Design rules:
- A capability's *claims* (descriptor fields supplied by the provider) are kept apart
  from its *observed* performance, which comes only from the evidence store.
- `description` and other free text from providers is UNTRUSTED. The router never
  reads it as instructions; it only uses the typed numeric fields.
- Contracts carry references (sha256 digests) rather than raw payloads, so receipts
  can be audited and replayed without storing sensitive inputs.
"""
from __future__ import annotations

import hashlib
import json
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from . import SCHEMA_VERSION


def digest(obj: Any) -> str:
    """Stable sha256 reference for any JSON-serialisable artifact."""
    blob = json.dumps(obj, sort_keys=True, default=str).encode()
    return "sha256:" + hashlib.sha256(blob).hexdigest()[:32]


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: str = SCHEMA_VERSION


class RiskClass(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"


class ExecutionMode(str, Enum):
    deterministic = "deterministic"  # real local code, exact
    simulated = "simulated"          # stand-in for a paid model; behaviour is synthetic
    live = "live"                    # real external call (none enabled in v0.1)
    external = "external"            # declared in an external catalog; NOT executable in-process, never paid


class TaskIntent(_Contract):
    task_id: str
    principal_id: str
    objective: str
    category: str
    inputs: dict[str, Any]
    expected_output: str
    acceptance_criteria: list[str]
    budget_usd: float = Field(ge=0)
    deadline_ms: Optional[int] = None
    risk_class: RiskClass
    value_usd: float = Field(ge=0, description="Principal-assigned value of a correct delivery")
    failure_loss_usd: float = Field(ge=0, description="Expected harm if a wrong output is accepted")
    authorized_capabilities: Optional[list[str]] = None
    parent_task_id: Optional[str] = None
    policy_ref: str
    context: dict[str, Any] = Field(default_factory=dict, description="Observable features only")


class Pricing(_Contract):
    model: Literal["per_call", "per_item"] = "per_call"
    price_usd: float = Field(ge=0, description="per call, or per input item when model='per_item'")
    currency: str = "SIM-USD"
    terms: Literal["pay_per_call", "escrow_on_verification"] = "pay_per_call"


class CapabilityDescriptor(_Contract):
    capability_id: str
    provider_id: str
    version: str
    capability_type: Literal["model", "tool", "agent", "deterministic", "verifier"]
    categories: list[str]
    input_schema: str
    output_schema: str
    pricing: Pricing
    claimed_quality: float = Field(ge=0, le=1)
    claimed_latency_ms: int
    permissions: list[str] = Field(default_factory=list)
    verification_methods: list[str] = Field(default_factory=list)
    provenance: str
    availability: float = Field(ge=0, le=1, default=1.0)
    execution_mode: ExecutionMode
    description: str = ""  # UNTRUSTED free text


def quote_price(desc: "CapabilityDescriptor", n_items: int) -> float:
    """Price the principal pays for one execution on a task of n_items items."""
    p = desc.pricing
    return p.price_usd * (n_items if p.model == "per_item" else 1)


class EconomicQuote(_Contract):
    quote_id: str
    capability_id: str
    task_id: str
    estimated_cost_usd: float
    currency: str = "SIM-USD"
    estimated_latency_ms: int
    expected_quality: float
    uncertainty: float
    expires_at_step: int
    terms: str


class CandidateEvaluation(_Contract):
    capability_id: str
    price_usd: float
    p_success: float
    p_uncertainty: float
    evidence_n: float
    verify: bool
    expected_net_value: float
    feasible: bool
    rejections: list[str] = Field(default_factory=list)


class RoutingDecision(_Contract):
    decision_id: str
    task_id: str
    strategy: str
    router_version: str
    candidates: list[CandidateEvaluation]
    selected_capability_id: Optional[str]
    verify: bool
    verifier_id: Optional[str] = None
    estimated_objective: Optional[float]
    constraint_evaluation: dict[str, Any]
    rationale: str
    evidence_refs: list[str] = Field(default_factory=list)


class ExecutionReceipt(_Contract):
    execution_id: str
    task_id: str
    trace_id: str
    provider_id: str
    capability_id: str
    capability_version: str
    execution_mode: ExecutionMode
    input_ref: str
    output_ref: Optional[str]
    cost_usd: float
    latency_ms: int
    status: Literal["succeeded", "unavailable", "error", "cancelled", "denied"]
    parent_execution_id: Optional[str] = None
    child_execution_ids: list[str] = Field(default_factory=list)


class VerificationReceipt(_Contract):
    verification_id: str
    execution_id: str
    task_id: str
    verifier_id: str
    method: str
    acceptance_criteria: list[str]
    observed: dict[str, Any]
    confidence: float
    cost_usd: float
    evidence_refs: list[str] = Field(default_factory=list)
    verdict: Literal["pass", "fail", "inconclusive"]
    signature: str = ""


class AttributionRecord(_Contract):
    outcome_id: str
    contributing_execution_ids: list[str]
    direct_costs: dict[str, float]
    marginal_contributions: dict[str, float]
    method: str
    uncertainty: Optional[float] = None
    evidence_refs: list[str] = Field(default_factory=list)


class LedgerEntry(_Contract):
    transaction_id: str
    source_account: str
    dest_account: str
    amount_micros: int = Field(gt=0)
    currency: str = "SIM-USD"
    tx_type: Literal["funding", "reserve", "settle", "release", "refund", "internal_transfer"]
    task_id: Optional[str] = None
    execution_id: Optional[str] = None
    reservation_id: Optional[str] = None
    idempotency_key: str
    step: int
    authorization_ref: str


class LearningObservation(_Contract):
    observation_id: str
    task_id: str
    category: str
    difficulty: str
    capability_id: str
    capability_version: str
    alternatives: list[str]
    success: bool
    verification_id: str
    verifier_id: str
    predicted_p: float
    cost_usd: float
    latency_ms: int
    failure_class: Optional[str]
    router_version: str
    step: int
    signature: str
