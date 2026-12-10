from app.services.agent_council import (
    AGENT_REGISTRY,
    AgentCouncilError,
    build_agent_plan,
    consolidate_findings,
)


def test_registry_has_40_unique_specialist_roles():
    ids = [role.id for role in AGENT_REGISTRY]
    assert len(ids) == 40
    assert len(set(ids)) == 40


def test_plan_assigns_all_40_roles_and_disables_execution():
    plan = build_agent_plan({
        "objective": "Analyze BTC trend and risk",
        "market": "crypto",
        "symbol": "BTCUSDT",
    })
    assert plan["agent_count"] == 40
    assert len(plan["assignments"]) == 40
    assert plan["execution_enabled"] is False
    assert "risk_supervisor" in plan["required_reviewers"]


def test_missing_required_reviewers_cannot_produce_candidate():
    result = consolidate_findings(
        {"objective": "test"},
        [{"agent_id": "technical", "stance": "bullish", "confidence": 0.8}],
    )
    assert result["decision"] == "no_trade"
    assert result["execution_authorized"] is False
    assert "required_reviewers_missing" in result["blocking_reasons"]


def test_risk_supervisor_can_block_candidate():
    findings = [
        {"agent_id": agent_id, "stance": "bullish", "confidence": 0.8}
        for agent_id in (
            "technical", "quant", "market_regime", "portfolio",
            "contrarian", "data_quality", "compliance", "audit",
        )
    ]
    findings.append({
        "agent_id": "risk_supervisor",
        "stance": "bearish",
        "confidence": 1.0,
        "finding": "Risk limit breached",
    })
    result = consolidate_findings({"objective": "test"}, findings)
    assert result["decision"] == "no_trade"
    assert "risk_supervisor_block" in result["blocking_reasons"]


def test_conflicting_directional_findings_fail_closed():
    findings = [
        {"agent_id": agent_id, "stance": stance, "confidence": 0.7}
        for agent_id, stance in (
            ("technical", "bullish"),
            ("quant", "bullish"),
            ("market_regime", "bearish"),
            ("portfolio", "bullish"),
            ("risk_supervisor", "neutral"),
            ("data_quality", "neutral"),
            ("compliance", "neutral"),
            ("contrarian", "neutral"),
            ("audit", "neutral"),
        )
    ]
    result = consolidate_findings({"objective": "test"}, findings)
    assert result["decision"] == "no_trade"
    assert "specialist_disagreement" in result["blocking_reasons"]


def test_unknown_or_duplicate_agent_is_rejected():
    try:
        consolidate_findings(
            {"objective": "test"},
            [{"agent_id": "not_registered", "stance": "neutral"}],
        )
    except AgentCouncilError:
        pass
    else:
        raise AssertionError("unknown agent must be rejected")
