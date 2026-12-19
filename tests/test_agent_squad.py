from app.services.agent_squad import AGENT_ROSTER, WORKFLOW_STAGES, squad_status


def test_squad_registers_eight_distinct_specialist_roles():
    assert len(AGENT_ROSTER) == 8
    assert len({agent["id"] for agent in AGENT_ROSTER}) == 8
    assert len(WORKFLOW_STAGES) == 7


def test_squad_never_claims_autonomous_execution_before_integration():
    status = squad_status(ocr_available=False, llm_configured=False)

    assert status["registered_agents"] == 8
    assert status["autonomous_execution_enabled"] is False
    assert all(agent["autonomous_execution_enabled"] is False for agent in status["agents"])
    assert status["global_safety_rules"]["final_judgment_authority"] is False
    assert status["global_safety_rules"]["production_and_database_mutations"] == (
        "disabled_without_explicit_approval"
    )


def test_runtime_dependencies_are_reported_separately_from_registration():
    status = squad_status(ocr_available=False, llm_configured=False)
    by_id = {agent["id"]: agent for agent in status["agents"]}

    assert by_id["arabic_ocr"]["runtime_dependency_ready"] is False
    assert by_id["judgment_drafter_and_auditor"]["runtime_dependency_ready"] is False

    ready = squad_status(ocr_available=True, llm_configured=True)
    ready_by_id = {agent["id"]: agent for agent in ready["agents"]}
    assert ready_by_id["arabic_ocr"]["runtime_dependency_ready"] is True
    assert ready_by_id["judgment_drafter_and_auditor"]["runtime_dependency_ready"] is True
