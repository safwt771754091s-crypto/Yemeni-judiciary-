"""Tests for the role portals, the legal assistant, the workspace and drafting.

These run fully offline against the in-memory vector store and the deterministic
mock LLM, so they exercise the real retrieval, grounding, citation-validation,
permission and portal-assembly code paths.
"""
from __future__ import annotations

import uuid

import httpx
import pytest

from app.core.permissions import Role
from app.db.user_repository import user_repository
from app.llm.provider import Completion
from app.main import app
from app.schemas.common import LegalSourceType
from app.schemas.legal import RetrievedArticle
from app.schemas.workspace import DraftRequest, DraftType
from app.services.assistant import assistant_service
from app.services.auth import auth_service
from app.services.drafting import drafting_service

OWNER = "owner"
OWNER_PW = "Owner@Yemen2026"


@pytest.fixture
async def client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _make_token(client: httpx.AsyncClient, username: str, role: Role) -> str:
    await user_repository.create(username=username, password="Secret@12345", role=role)
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": "Secret@12345"}
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


# --------------------------------------------------------------------------- #
# Portals
# --------------------------------------------------------------------------- #
async def test_portal_me_reflects_role(client: httpx.AsyncClient, seeded_store) -> None:
    judge = await _make_token(client, "judge_p", Role.JUDGE)
    lawyer = await _make_token(client, "lawyer_p", Role.LAWYER)

    r_judge = await client.get("/api/v1/portals/me", headers=_auth(judge))
    assert r_judge.status_code == 200
    assert r_judge.json()["portal"] == "judge"
    tool_keys = {t["key"] for t in r_judge.json()["tools"]}
    assert "sessions" in tool_keys and "draft" in tool_keys

    r_lawyer = await client.get("/api/v1/portals/me", headers=_auth(lawyer))
    assert r_lawyer.status_code == 200
    assert r_lawyer.json()["portal"] == "lawyer"
    assert {t["key"] for t in r_lawyer.json()["tools"]} >= {"contracts", "defences"}


async def test_portal_catalogue_lists_all_specialized_portals(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/portals/catalogue")
    assert response.status_code == 200
    assert {p["portal"] for p in response.json()} == {
        "admin", "judge", "lawyer", "prosecution", "researcher",
        "execution", "registry",
    }


async def test_foreign_portal_is_forbidden(client: httpx.AsyncClient) -> None:
    # A viewer has no judge-portal tool permissions, so the judge portal is refused.
    viewer = await _make_token(client, "viewer_x", Role.VIEWER)
    response = await client.get("/api/v1/portals/judge", headers=_auth(viewer))
    assert response.status_code == 403


# --------------------------------------------------------------------------- #
# Workspace
# --------------------------------------------------------------------------- #
async def test_session_requires_schedule(client: httpx.AsyncClient) -> None:
    from app.db.court_repository import court_repository

    court = await court_repository.create({
        "code": "sanaa-primary-test", "name_ar": "المحكمة الابتدائية - صنعاء"
    })
    judge = await _make_token(client, "judge_w", Role.JUDGE)
    judge_user = await user_repository.get_by_username("judge_w")
    await user_repository.update(judge_user["id"], court_id=court["id"], set_court=True)
    response = await client.post(
        "/api/v1/workspace",
        headers=_auth(judge),
        json={"kind": "session", "title": "جلسة بلا موعد"},
    )
    assert response.status_code == 422

    ok = await client.post(
        "/api/v1/workspace",
        headers=_auth(judge),
        json={
            "kind": "session",
            "title": "جلسة المرافعة",
            "scheduled_at": "2026-11-10T09:00:00Z",
        },
    )
    assert ok.status_code == 201
    assert ok.json()["kind"] == "session"
    assert ok.json()["kind_label_ar"] == "جلسة"




async def test_shared_workspace_isolated_between_courts(client: httpx.AsyncClient) -> None:
    from app.db.court_repository import court_repository

    court_a = await court_repository.create({"code": "court-a", "name_ar": "محكمة أ"})
    court_b = await court_repository.create({"code": "court-b", "name_ar": "محكمة ب"})
    token_a = await _make_token(client, "judge_court_a", Role.JUDGE)
    token_b = await _make_token(client, "judge_court_b", Role.JUDGE)
    user_a = await user_repository.get_by_username("judge_court_a")
    user_b = await user_repository.get_by_username("judge_court_b")
    await user_repository.update(user_a["id"], court_id=court_a["id"], set_court=True)
    await user_repository.update(user_b["id"], court_id=court_b["id"], set_court=True)

    created = await client.post(
        "/api/v1/workspace", headers=_auth(token_a),
        json={"kind": "session", "title": "جلسة المحكمة أ",
              "scheduled_at": "2026-12-10T09:00:00Z"},
    )
    assert created.status_code == 201, created.text
    item_id = created.json()["id"]

    listed_b = await client.get("/api/v1/workspace?kind=session", headers=_auth(token_b))
    assert listed_b.status_code == 200
    assert listed_b.json()["total"] == 0
    detail_b = await client.get(f"/api/v1/workspace/{item_id}", headers=_auth(token_b))
    assert detail_b.status_code == 403
    update_b = await client.patch(
        f"/api/v1/workspace/{item_id}", headers=_auth(token_b),
        json={"title": "محاولة تعديل من محكمة أخرى"},
    )
    assert update_b.status_code == 403
    delete_b = await client.delete(f"/api/v1/workspace/{item_id}", headers=_auth(token_b))
    assert delete_b.status_code == 403

    detail_a = await client.get(f"/api/v1/workspace/{item_id}", headers=_auth(token_a))
    assert detail_a.status_code == 200
    assert detail_a.json()["court_id"] == str(court_a["id"])


async def test_shared_workspace_denies_unassigned_user(client: httpx.AsyncClient) -> None:
    judge = await _make_token(client, "judge_no_court", Role.JUDGE)
    response = await client.post(
        "/api/v1/workspace", headers=_auth(judge),
        json={"kind": "session", "title": "جلسة بلا محكمة",
              "scheduled_at": "2026-12-10T09:00:00Z"},
    )
    assert response.status_code == 403


async def test_contract_is_private_to_author(client: httpx.AsyncClient) -> None:
    lawyer = await _make_token(client, "lawyer_priv", Role.LAWYER)
    judge = await _make_token(client, "judge_priv", Role.JUDGE)

    created = await client.post(
        "/api/v1/workspace",
        headers=_auth(lawyer),
        json={"kind": "contract", "title": "عقد إيجار"},
    )
    assert created.status_code == 201

    # The judge holds no contracts.draft permission at all.
    forbidden = await client.get(
        "/api/v1/workspace?kind=contract", headers=_auth(judge)
    )
    assert forbidden.status_code == 403

    own = await client.get("/api/v1/workspace?kind=contract", headers=_auth(lawyer))
    assert own.status_code == 200
    assert own.json()["total"] == 1


async def test_workspace_kind_requires_permission(client: httpx.AsyncClient) -> None:
    researcher = await _make_token(client, "researcher_w", Role.RESEARCHER)
    # A researcher may keep notes but not create a hearing session.
    denied = await client.post(
        "/api/v1/workspace",
        headers=_auth(researcher),
        json={
            "kind": "session",
            "title": "جلسة",
            "scheduled_at": "2026-11-10T09:00:00Z",
        },
    )
    assert denied.status_code == 403

    allowed = await client.post(
        "/api/v1/workspace",
        headers=_auth(researcher),
        json={"kind": "note", "title": "ملاحظة بحث"},
    )
    assert allowed.status_code == 201


# --------------------------------------------------------------------------- #
# Grounded drafting
# --------------------------------------------------------------------------- #
async def test_lawyer_drafts_contract_but_not_charge(
    client: httpx.AsyncClient, seeded_store
) -> None:
    lawyer = await _make_token(client, "lawyer_d", Role.LAWYER)

    contract = await client.post(
        "/api/v1/workspace/draft",
        headers=_auth(lawyer),
        json={"draft_type": "contract", "brief": "عقد بيع سيارة بثمن محدد وشرط غرامة تأخير"},
    )
    assert contract.status_code == 200, contract.text
    body = contract.json()
    assert body["draft_type_label_ar"] == "عقد"
    assert body["markdown"].strip()
    assert body["cited_articles"], "a grounded draft must cite retrieved articles"
    # Every citation must resolve to a retrieved article with a real law title.
    assert all(c["law_title"] for c in body["cited_articles"])

    charge = await client.post(
        "/api/v1/workspace/draft",
        headers=_auth(lawyer),
        json={"draft_type": "charge", "brief": "اتهام بالاستيلاء على مال الغير"},
    )
    assert charge.status_code == 403


async def test_judge_drafts_judgment_note(
    client: httpx.AsyncClient, seeded_store
) -> None:
    judge = await _make_token(client, "judge_d", Role.JUDGE)
    response = await client.post(
        "/api/v1/workspace/draft",
        headers=_auth(judge),
        json={"draft_type": "judgment_note", "brief": "نزاع على تنفيذ التزام تعاقدي"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["draft_type"] == "judgment_note"


async def test_prosecutor_drafts_charge(client: httpx.AsyncClient, seeded_store) -> None:
    prosecutor = await _make_token(client, "pros_d", Role.PROSECUTOR)
    response = await client.post(
        "/api/v1/workspace/draft",
        headers=_auth(prosecutor),
        json={"draft_type": "charge", "brief": "الاستيلاء على مال الغير بالاحتيال"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["draft_type"] == "charge"


async def test_draft_without_corpus_is_flagged(client: httpx.AsyncClient) -> None:
    # No seeded corpus: the draft must be flagged for review, never fabricated.
    lawyer = await _make_token(client, "lawyer_empty", Role.LAWYER)
    response = await client.post(
        "/api/v1/workspace/draft",
        headers=_auth(lawyer),
        json={"draft_type": "contract", "brief": "عقد بيع سيارة"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["needs_review"] is True
    assert body["cited_articles"] == []


# --------------------------------------------------------------------------- #
# Legal assistant
# --------------------------------------------------------------------------- #
async def test_assistant_grounds_answer_and_keeps_conversation(
    client: httpx.AsyncClient, seeded_store
) -> None:
    lawyer = await _make_token(client, "lawyer_a", Role.LAWYER)
    first = await client.post(
        "/api/v1/assistant/ask",
        headers=_auth(lawyer),
        json={"question": "ما حكم الإخلال بتنفيذ الالتزام التعاقدي؟"},
    )
    assert first.status_code == 200, first.text
    answer = first.json()
    assert answer["answer"].strip()
    assert answer["cited_articles"], "the assistant must cite retrieved statutes"
    conv_id = answer["conversation_id"]

    # A follow-up in the same conversation must be recorded, not start a new one.
    second = await client.post(
        "/api/v1/assistant/ask",
        headers=_auth(lawyer),
        json={"question": "وهل يشترط الإعذار؟", "conversation_id": conv_id},
    )
    assert second.status_code == 200
    assert second.json()["conversation_id"] == conv_id

    listing = await client.get("/api/v1/assistant/conversations", headers=_auth(lawyer))
    assert listing.status_code == 200
    assert listing.json()["total"] >= 1

    detail = await client.get(
        f"/api/v1/assistant/conversations/{conv_id}", headers=_auth(lawyer)
    )
    assert detail.status_code == 200
    roles = [m["role"] for m in detail.json()["messages"]]
    assert roles.count("user") == 2
    assert roles.count("assistant") == 2


async def test_assistant_rejects_case_outside_users_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.errors import NotFoundError
    from app.db.repositories import case_repository

    calls: list[dict] = []

    async def _hidden_case(case_id: str, *, scope):
        calls.append({"case_id": case_id, "scope": scope})
        return None

    monkeypatch.setattr(case_repository, "get_case", _hidden_case)

    with pytest.raises(NotFoundError, match="القضية غير موجودة"):
        await assistant_service.ask(
            user={
                "id": str(uuid.uuid4()),
                "username": "assistant_case_scope",
                "role": Role.LAWYER,
            },
            question="ما الوضع القانوني للقضية؟",
            case_id=str(uuid.uuid4()),
        )

    assert len(calls) == 1
    assert calls[0]["scope"] is not None


async def test_assistant_conversation_is_private_between_users(
    client: httpx.AsyncClient, seeded_store
) -> None:
    owner_token = await _make_token(client, "assistant_owner", Role.LAWYER)
    other_token = await _make_token(client, "assistant_other", Role.LAWYER)

    created = await client.post(
        "/api/v1/assistant/ask",
        headers=_auth(owner_token),
        json={"question": "ما حكم الالتزام التعاقدي؟"},
    )
    assert created.status_code == 200, created.text
    conversation_id = created.json()["conversation_id"]

    foreign_detail = await client.get(
        f"/api/v1/assistant/conversations/{conversation_id}",
        headers=_auth(other_token),
    )
    assert foreign_detail.status_code == 404

    foreign_follow_up = await client.post(
        "/api/v1/assistant/ask",
        headers=_auth(other_token),
        json={
            "question": "اعرض سياق المحادثة السابقة",
            "conversation_id": conversation_id,
        },
    )
    assert foreign_follow_up.status_code == 404

    owner_detail = await client.get(
        f"/api/v1/assistant/conversations/{conversation_id}",
        headers=_auth(owner_token),
    )
    assert owner_detail.status_code == 200
    assert len(owner_detail.json()["messages"]) == 2


# --------------------------------------------------------------------------- #
# Admin monitoring
# --------------------------------------------------------------------------- #
async def test_admin_overview_and_audit_require_permission(
    client: httpx.AsyncClient,
) -> None:
    user_repository.reset()
    from app.services.auth import auth_service

    await auth_service.ensure_owner()
    login = await client.post(
        "/api/v1/auth/login", json={"username": OWNER, "password": OWNER_PW}
    )
    owner = login.json()["access_token"]

    overview = await client.get("/api/v1/admin/overview", headers=_auth(owner))
    assert overview.status_code == 200
    body = overview.json()
    assert "users" in body and "corpus" in body

    # A viewer may not read the admin monitoring surface.
    viewer = await _make_token(client, "viewer_m", Role.VIEWER)
    denied = await client.get("/api/v1/admin/overview", headers=_auth(viewer))
    assert denied.status_code == 403


async def test_workspace_mutations_are_audited(client: httpx.AsyncClient) -> None:
    user_repository.reset()
    from app.services.auth import auth_service

    await auth_service.ensure_owner()
    login = await client.post(
        "/api/v1/auth/login", json={"username": OWNER, "password": OWNER_PW}
    )
    owner = login.json()["access_token"]

    created = await client.post(
        "/api/v1/workspace",
        headers=_auth(owner),
        json={"kind": "note", "title": "ملاحظة تدقيق"},
    )
    assert created.status_code == 201

    audit = await client.get("/api/v1/admin/audit?entity=workspace", headers=_auth(owner))
    assert audit.status_code == 200
    assert any(a["action"] == "created" for a in audit.json())


# --------------------------------------------------------------------------- #
# Static assets and PWA
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "path",
    [
        "/ui/landing.html",
        "/ui/index.html",
        "/ui/install.html",
        "/ui/offline.html",
        "/ui/login.html",
        "/ui/forbidden.html",
        "/ui/portal.css",
        "/ui/portal.js",
        "/ui/portal-app.js",
        "/ui/workspace.css",
        "/ui/workspace.js",
    ],
)
async def test_public_assets_are_served(client: httpx.AsyncClient, path: str) -> None:
    response = await client.get(path)
    assert response.status_code == 200, path


#: Pages behind the Harvey-style per-page permission gate.
GATED_PAGES = [
    "/ui/admin.html",
    "/ui/judge.html",
    "/ui/lawyer.html",
    "/ui/prosecution.html",
    "/ui/researcher.html",
    "/ui/assistant.html",
    "/ui/workspace.html",
]


@pytest.mark.parametrize("path", GATED_PAGES)
async def test_gated_pages_require_a_session(client: httpx.AsyncClient, path: str) -> None:
    response = await client.get(path)
    # No session: the server redirects to the login page instead of serving it.
    assert response.status_code == 302, path
    assert "/ui/login.html" in response.headers["location"]


async def test_owner_opens_every_gated_page(client: httpx.AsyncClient) -> None:
    await auth_service.ensure_owner()
    login = await client.post(
        "/api/v1/auth/login", json={"username": OWNER, "password": OWNER_PW}
    )
    assert login.status_code == 200
    # The login set the HttpOnly session cookie on the client; the owner holds
    # every permission, so every gated page is served.
    for path in GATED_PAGES:
        response = await client.get(path)
        assert response.status_code == 200, path


async def test_root_serves_the_landing_page(client: httpx.AsyncClient) -> None:
    response = await client.get("/")
    assert response.status_code == 200
    body = response.text
    # The public front door is the marketing/landing page, not the raw tool.
    assert "منصة الذكاء الاصطناعي القانوني" in body
    assert "/ui/workspace.html" in body
    assert 'id="installBtn"' in body


async def test_workspace_page_is_chat_first_and_grounded(client: httpx.AsyncClient) -> None:
    await auth_service.ensure_owner()
    await client.post("/api/v1/auth/login", json={"username": OWNER, "password": OWNER_PW})
    response = await client.get("/ui/workspace.html")
    assert response.status_code == 200
    body = response.text
    assert "مساحة العمل القانونية" in body
    # The workspace shell (and its grounding panel) is rendered by workspace.js.
    js = (await client.get("/ui/workspace.js")).text
    assert "/assistant/ask" in js
    assert "cited_articles" in js and "grounding_score" in js
    assert "المحادثات" in js and "السياق والأسانيد" in js


async def test_install_page_documents_android_flow(client: httpx.AsyncClient) -> None:
    response = await client.get("/ui/install.html")
    assert response.status_code == 200
    body = response.text
    assert "أندرويد" in body and "إضافة إلى الشاشة الرئيسية" in body
    assert "/ui/install.js" in body


async def test_pwa_manifest_and_worker_at_root(client: httpx.AsyncClient) -> None:
    manifest = await client.get("/manifest.json")
    assert manifest.status_code == 200
    assert manifest.json()["name"]
    assert manifest.json()["start_url"]

    worker = await client.get("/sw.js")
    assert worker.status_code == 200
    # The worker must be served with a root scope or it cannot cache the origin.
    assert worker.headers.get("service-worker-allowed") == "/"


# --------------------------------------------------------------------------- #
# Citation relevance floor on the assistant and drafting paths
#
# The judgment path passed ``min_similarity`` to ``validate_citations`` but the
# assistant and drafting paths passed nothing, so ``min_similarity`` defaulted to
# 0.0 and every article the retriever returned counted as a verified citation.
# An article with 0.02 similarity — same case, but a different statute about
# appellate jurisdiction — was reported as grounded and ``grounding_score`` read
# 1.0 on an ungrounded answer. These two tests drive each service end to end with
# the real ``validate_citations`` and a retrieval layer returning one relevant
# and one weak article.
# --------------------------------------------------------------------------- #
def _relevance_fixture_articles() -> list[RetrievedArticle]:
    """One article on point, one real article with almost no relevance to the case.

    Similarities are set explicitly so the test states the numbers the floor is
    compared against, instead of depending on the embedder's scoring.
    """
    return [
        RetrievedArticle(
            article_id="rel-146",
            document_id="doc-civil",
            source_type=LegalSourceType.civil_law,
            law_title="القانون المدني اليمني",
            law_number="14",
            promulgation_year=2002,
            article_number="146",
            article_label="المادة (146)",
            content="العقد شريعة المتعاقدين، فلا يجوز نقضه ولا تعديله إلا باتفاق الطرفين.",
            similarity=0.80,
        ),
        RetrievedArticle(
            article_id="weak-12",
            document_id="doc-procedure",
            source_type=LegalSourceType.civil_procedure,
            law_title="قانون المرافعات",
            article_number="12",
            article_label="المادة (12)",
            content="تختص محكمة الاستئناف بالنظر في الأحكام الصادرة عن المحاكم الابتدائية.",
            similarity=0.02,
        ),
    ]


class _CitationStubChain:
    """Stands in for the LLM only; ``validate_citations`` runs for real.

    The provider is the boundary under test, not the validator: the test must not
    replace the verification logic, only supply what a model would have returned.
    """

    def __init__(self, data: dict) -> None:
        self._data = data

    async def run(self, _blocks) -> Completion:
        return Completion(text="", data=self._data, model="stub", provider="stub")


def _stub_citation(label: str, law_title: str, quote: str) -> dict:
    return {"article_label": label, "law_title": law_title, "quote": quote}


async def test_assistant_rejects_a_weakly_relevant_citation(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    articles = _relevance_fixture_articles()

    async def _retrieve(**_kwargs):
        return articles, ["استعلام"]

    monkeypatch.setattr(assistant_service.retrieval, "retrieve_for_case", _retrieve)
    monkeypatch.setattr(
        assistant_service,
        "_chain",
        _CitationStubChain(
            {
                "answer": "الأصل إلزام العقد، ولا يجوز نقضه إلا بالاتفاق.",
                "reasoning": ["مبدأ العقد شريعة المتعاقدين."],
                "cited_articles": [
                    _stub_citation(
                        "المادة (146)", "القانون المدني اليمني", "العقد شريعة المتعاقدين"
                    ),
                    # Exists, resolves, and is quoted correctly — but is about
                    # appellate jurisdiction, not this contract dispute.
                    _stub_citation(
                        "المادة (12)", "قانون المرافعات", "تختص محكمة الاستئناف"
                    ),
                ],
            }
        ),
    )

    answer = await assistant_service.ask(
        user={"id": str(uuid.uuid4()), "username": "lawyer_rel", "role": Role.LAWYER},
        question="ما حكم الإخلال بتنفيذ الالتزام التعاقدي؟",
    )

    # 1. The on-point article is still accepted.
    labels = [c.article_label for c in answer.cited_articles]
    assert labels == ["المادة (146)"], labels
    # 2. The weak article is not counted as verified, and the reason is recorded.
    assert answer.needs_review is True
    # 3. A single weak citation cannot inflate the score to 1.0.
    assert answer.grounding_score < 1.0
    assert answer.grounding_score == pytest.approx(0.5)


async def test_drafting_rejects_a_weakly_relevant_citation(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    articles = _relevance_fixture_articles()

    async def _retrieve(**_kwargs):
        return articles, ["استعلام"]

    monkeypatch.setattr(drafting_service.retrieval, "retrieve_for_case", _retrieve)
    monkeypatch.setattr(
        drafting_service,
        "_chain",
        _CitationStubChain(
            {
                "title": "عقد بيع سيارة",
                "markdown": "# عقد بيع\n\nالبند الأول: يلتزم البائع بتسليم المبيع.",
                "notes": [],
                "cited_articles": [
                    _stub_citation(
                        "المادة (146)", "القانون المدني اليمني", "العقد شريعة المتعاقدين"
                    ),
                    _stub_citation(
                        "المادة (12)", "قانون المرافعات", "تختص محكمة الاستئناف"
                    ),
                ],
            }
        ),
    )

    response = await drafting_service.draft(
        user={"id": str(uuid.uuid4()), "username": "lawyer_draft", "role": Role.LAWYER},
        request=DraftRequest(draft_type=DraftType.contract, brief="عقد بيع سيارة مستعملة"),
    )

    # 1. The on-point article is still accepted.
    labels = [c.article_label for c in response.cited_articles]
    assert labels == ["المادة (146)"], labels
    # 2. The weak article is not counted as verified.
    assert response.needs_review is True
    # 3. A single weak citation cannot inflate the score to 1.0.
    assert response.grounding_score < 1.0
    assert response.grounding_score == pytest.approx(0.5)


async def test_the_assistant_keeps_the_pleaded_exemption(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A provision a party pleaded stays citable even with low wording similarity.

    The floor is a relevance filter for articles the model chose on its own; a
    provision invoked by number in a party's pleading is relevant on the
    pleadings. This must survive the change that applies the floor.
    """
    pleaded = _relevance_fixture_articles()[1].model_copy(
        update={"pleaded": True, "similarity": 0.02}
    )

    async def _retrieve(**_kwargs):
        return [pleaded], ["استعلام"]

    monkeypatch.setattr(assistant_service.retrieval, "retrieve_for_case", _retrieve)
    monkeypatch.setattr(
        assistant_service,
        "_chain",
        _CitationStubChain(
            {
                "answer": "الدفع بعدم الاختصاص مردود شكلاً.",
                "cited_articles": [
                    _stub_citation(
                        "المادة (12)", "قانون المرافعات", "تختص محكمة الاستئناف"
                    )
                ],
            }
        ),
    )

    answer = await assistant_service.ask(
        user={"id": str(uuid.uuid4()), "username": "lawyer_pleaded", "role": Role.LAWYER},
        question="هل يختص الاستئناف بنظر هذا الحكم؟",
    )

    assert [c.article_label for c in answer.cited_articles] == ["المادة (12)"]
    assert answer.grounding_score == pytest.approx(1.0)
