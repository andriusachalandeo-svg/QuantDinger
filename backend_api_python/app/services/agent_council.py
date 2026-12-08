"""Deterministic registry and coordination contracts for the 40-agent council.

This module does not instantiate LLM agents and has no broker/exchange integration.
It plans specialist work and consolidates submitted findings into a review-only
candidate. Human approval and the independent risk gate remain mandatory.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence


@dataclass(frozen=True)
class AgentRole:
    id: str
    name: str
    domain: str
    mandate: str


_AGENT_ROWS = (
    ("market_regime", "Market Regime Analyst", "market", "Classify trend, range, volatility and regime transitions."),
    ("macro", "Macro Analyst", "macro", "Assess macroeconomic drivers and event risk."),
    ("fundamental", "Fundamental Analyst", "fundamental", "Assess asset fundamentals and material disclosures."),
    ("technical", "Technical Analyst", "technical", "Evaluate price structure, levels and technical signals."),
    ("price_action", "Price Action Analyst", "technical", "Evaluate candles, swings, breakouts and rejection."),
    ("trend", "Trend Analyst", "technical", "Measure trend direction, strength and persistence."),
    ("momentum", "Momentum Analyst", "technical", "Evaluate momentum and divergence."),
    ("volume", "Volume Analyst", "market_microstructure", "Evaluate volume, participation and confirmation."),
    ("volatility", "Volatility Analyst", "risk", "Estimate volatility and volatility regime."),
    ("liquidity", "Liquidity Analyst", "market_microstructure", "Assess liquidity and execution feasibility."),
    ("orderbook", "Order Book Analyst", "market_microstructure", "Inspect depth, imbalance and spread evidence."),
    ("spread", "Spread Analyst", "market_microstructure", "Assess spread conditions and transaction costs."),
    ("sentiment", "Sentiment Analyst", "sentiment", "Assess sentiment without treating it as proof."),
    ("news", "News Analyst", "events", "Identify relevant news and source confidence."),
    ("calendar", "Economic Calendar Analyst", "events", "Flag scheduled events and blackout windows."),
    ("correlation", "Correlation Analyst", "portfolio", "Measure cross-asset correlation and concentration."),
    ("intermarket", "Intermarket Analyst", "macro", "Evaluate related markets and cross-market signals."),
    ("onchain", "On-chain Analyst", "crypto", "Assess on-chain evidence when applicable."),
    ("derivatives", "Derivatives Analyst", "derivatives", "Assess funding, basis, options and open interest."),
    ("funding", "Funding Analyst", "derivatives", "Evaluate funding rates and carry costs."),
    ("options", "Options Analyst", "derivatives", "Assess options-implied expectations and exposures."),
    ("market_structure", "Market Structure Analyst", "technical", "Map structural highs, lows and invalidation."),
    ("support_resistance", "Levels Analyst", "technical", "Identify support, resistance and level quality."),
    ("patterns", "Pattern Analyst", "technical", "Evaluate chart patterns and failure conditions."),
    ("statistics", "Statistical Analyst", "quantitative", "Check statistical significance and sample quality."),
    ("quant", "Quantitative Analyst", "quantitative", "Evaluate quantitative evidence and model assumptions."),
    ("backtest", "Backtest Analyst", "research", "Review backtest integrity, leakage and out-of-sample results."),
    ("strategy", "Strategy Analyst", "research", "Assess strategy logic, parameters and applicability."),
    ("portfolio", "Portfolio Analyst", "portfolio", "Assess portfolio fit, exposure and diversification."),
    ("position_sizing", "Position Sizing Analyst", "risk", "Evaluate sizing assumptions and capital exposure."),
    ("drawdown", "Drawdown Analyst", "risk", "Assess drawdown, loss streak and recovery risk."),
    ("tail_risk", "Tail Risk Analyst", "risk", "Assess gaps, jumps and tail scenarios."),
    ("execution", "Execution Quality Analyst", "execution_review", "Estimate slippage and execution constraints; never place orders."),
    ("scenario", "Scenario Analyst", "research", "Build base, adverse and invalidation scenarios."),
    ("contrarian", "Contrarian Analyst", "challenge", "Challenge the leading thesis and seek disconfirming evidence."),
    ("data_quality", "Data Quality Analyst", "data", "Check freshness, completeness and source consistency."),
    ("compliance", "Policy Analyst", "policy", "Check configured policy constraints and restricted conditions."),
    ("risk_supervisor", "Risk Supervisor", "risk_supervision", "Independently block unsafe, incomplete or contradictory proposals."),
    ("consensus", "Consensus Analyst", "coordination", "Summarize agreement, disagreement and evidence strength."),
    ("audit", "Audit Analyst", "audit", "Check traceability, reproducibility and decision records."),
)

AGENT_REGISTRY: tuple[AgentRole, ...] = tuple(AgentRole(*row) for row in _AGENT_ROWS)
AGENT_BY_ID = {agent.id: agent for agent in AGENT_REGISTRY}
REQUIRED_REVIEWERS = ("risk_supervisor", "data_quality", "compliance", "contrarian", "audit")
EXECUTION_ENABLED = False


class AgentCouncilError(ValueError):
    """Invalid council input; callers must fail closed."""


def build_agent_plan(task: Mapping[str, Any]) -> dict[str, Any]:
    """Create a deterministic work plan for all 40 specialist roles."""
    if not isinstance(task, Mapping):
        raise AgentCouncilError("task must be an object")
    objective = str(task.get("objective") or "").strip()
    if not objective or len(objective) > 4000:
        raise AgentCouncilError("objective is required and must be <= 4000 characters")
    market = str(task.get("market") or "unspecified").strip()[:40]
    symbol = str(task.get("symbol") or "unspecified").strip()[:40]
    assignments = [
        {
            "agent_id": role.id,
            "agent_name": role.name,
            "domain": role.domain,
            "mandate": role.mandate,
            "input": {"objective": objective, "market": market, "symbol": symbol},
            "output_contract": ["finding", "stance", "confidence", "evidence", "limitations"],
        }
        for role in AGENT_REGISTRY
    ]
    return {
        "registry_version": "1",
        "agent_count": len(AGENT_REGISTRY),
        "task": {"objective": objective, "market": market, "symbol": symbol},
        "assignments": assignments,
        "required_reviewers": list(REQUIRED_REVIEWERS),
        "execution_enabled": False,
    }


def consolidate_findings(
    task: Mapping[str, Any], findings: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Consolidate completed specialist findings into a non-executable candidate."""
    if not isinstance(task, Mapping) or not isinstance(findings, Sequence) or isinstance(findings, (str, bytes)):
        raise AgentCouncilError("invalid task or findings")
    seen: set[str] = set()
    normalized = []
    blocked = []
    stances = {"bullish": 0, "bearish": 0, "neutral": 0}
    for item in findings:
        if not isinstance(item, Mapping):
            raise AgentCouncilError("each finding must be an object")
        agent_id = str(item.get("agent_id") or "")
        if agent_id not in AGENT_BY_ID or agent_id in seen:
            raise AgentCouncilError("unknown or duplicate agent_id")
        seen.add(agent_id)
        stance = str(item.get("stance") or "neutral").lower()
        if stance not in stances:
            raise AgentCouncilError("invalid stance")
        try:
            confidence = float(item.get("confidence", 0))
        except (TypeError, ValueError):
            raise AgentCouncilError("invalid confidence") from None
        if not 0 <= confidence <= 1:
            raise AgentCouncilError("confidence must be between 0 and 1")
        finding = {
            "agent_id": agent_id,
            "stance": stance,
            "confidence": confidence,
            "finding": str(item.get("finding") or "")[:2000],
            "evidence": list(item.get("evidence") or [])[:10],
            "limitations": list(item.get("limitations") or [])[:10],
        }
        normalized.append(finding)
        stances[stance] += 1
        if agent_id == "risk_supervisor" and stance == "bearish":
            blocked.append("risk_supervisor_block")
        if agent_id == "data_quality" and stance == "bearish":
            blocked.append("data_quality_block")
        if agent_id == "compliance" and stance == "bearish":
            blocked.append("compliance_block")

    missing_reviewers = sorted(set(REQUIRED_REVIEWERS) - seen)
    directional = stances["bullish"] + stances["bearish"]
    if stances["bullish"] and stances["bearish"]:
        blocked.append("specialist_disagreement")
    if missing_reviewers:
        blocked.append("required_reviewers_missing")
    if len(normalized) < 5:
        blocked.append("insufficient_findings")

    decision = "no_trade"
    if not blocked and directional >= 5 and stances["bullish"] > stances["bearish"]:
        decision = "candidate_long"
    elif not blocked and directional >= 5 and stances["bearish"] > stances["bullish"]:
        decision = "candidate_short"

    return {
        "task": {
            "objective": str(task.get("objective") or "")[:4000],
            "market": str(task.get("market") or "unspecified")[:40],
            "symbol": str(task.get("symbol") or "unspecified")[:40],
        },
        "status": "review_only",
        "decision": decision,
        "counts": {"bullish": stances["bullish"], "bearish": stances["bearish"],
                   "neutral": stances["neutral"], "received": len(normalized)},
        "findings": normalized,
        "missing_reviewers": missing_reviewers,
        "blocking_reasons": sorted(set(blocked)),
        "execution_enabled": False,
        "execution_authorized": False,
        "requires_human_approval": True,
    }
