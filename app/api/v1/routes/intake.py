"""Case intake endpoints: upload the papers, the platform does the rest.

POST /cases/intake   - multipart upload of case files (+ optional text). Extracts
                       text (with Arabic OCR for scans), classifies the case,
                       structures its components, and runs the full RAG pipeline
                       to a draft judgment.
POST /cases/classify - classify a case from text alone (no files, no judgment).
POST /cases/extract  - structure a case from text alone, without submitting it.
GET  /cases/lexicon  - the case-type catalogue and the codes each one searches.
"""
from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Header, HTTPException, UploadFile, status
from starlette.concurrency import run_in_threadpool

from app.api.deps import CurrentUserDep, N8NDep
from app.core.case_access import build_scope
from app.core.config import settings
from app.core.errors import ValidationError
from app.core.legal_lexicon import CASE_TYPES, case_type_label
from app.core.logging import get_logger
from app.db.repositories import case_repository
from app.schemas.intake import (
    CaseClassificationOut,
    CaseClassifyRequest,
    CaseExtractRequest,
    CaseExtractResponse,
    IntakeResponse,
)
from app.services.document_extraction import SUPPORTED_SUFFIXES, ocr_status
from app.services.intake import (
    describe_routing,
    intake_service,
    run_intake_pipeline,
)
from app.services.r2_storage import (
    create_intake_upload,
    delete_case_document,
    r2_is_configured,
    read_intake_upload,
    upload_case_document,
)

router = APIRouter(prefix="/cases", tags=["intake"])
logger = get_logger(__name__)



@router.post("/uploads/presign", summary="إنشاء رابط رفع مباشر وآمن إلى R2")
async def presign_intake_upload(
    user: CurrentUserDep,
    filename: Annotated[str, Form()],
    content_type: Annotated[str, Form()] = "application/octet-stream",
    size: Annotated[int, Form(ge=1)] = 1,
) -> dict[str, Any]:
    if not r2_is_configured():
        raise HTTPException(status_code=503, detail="التخزين الآمن R2 غير مهيأ")
    suffix = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    # Mobile file managers sometimes append a collision suffix after the real
    # extension (for example, "case.pdf_01"). In that case the browser still
    # reports the actual MIME type. Accept only MIME types that map to formats
    # handled by the extractor; the file bytes are still sniffed/validated
    # during extraction, so the client-provided MIME is not trusted as content.
    mime = (content_type or "").split(";", 1)[0].strip().lower()
    supported_mime = (
        mime == "application/pdf"
        or mime in {
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "text/plain",
            "text/markdown",
            "text/csv",
            "application/json",
            "application/rtf",
            "text/rtf",
            "image/png",
            "image/jpeg",
            "image/tiff",
            "image/bmp",
            "image/webp",
            "image/gif",
        }
    )
    if suffix not in SUPPORTED_SUFFIXES and not supported_mime:
        raise HTTPException(status_code=415, detail="صيغة الملف غير مدعومة")
    if size > settings.max_upload_mb * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"الحد الأقصى للملف {settings.max_upload_mb} م.ب")
    try:
        return await run_in_threadpool(
            create_intake_upload,
            user_id=str(user.get("id") or user.get("username") or "authenticated-user"),
            filename=filename, content_type=content_type, size=size,
        )
    except Exception as exc:
        logger.exception("R2 presigned intake URL creation failed")
        raise HTTPException(status_code=503, detail="تعذر تجهيز التخزين لاستقبال الملف") from exc


@router.post(
    "/intake",
    response_model=IntakeResponse,
    status_code=status.HTTP_201_CREATED,
    summary="استلام قضية من ملفات مرفوعة وتفصيلها وتصنيفها وإصدار مسودة الحكم",
    description=(
        "ارفع أوراق القضية (PDF أو صورة ممسوحة أو Word أو نص) وسيقوم النظام تلقائياً بـ:\n"
        "1) استخراج النص (مع التعرّف الضوئي OCR للنصوص العربية الممسوحة)،\n"
        "2) تفصيل الدعوى (الأطراف، المحكمة، رقم القضية، الطلبات، الدفوع، الوقائع)،\n"
        "3) تصنيف الدعوى (مدني/تجاري/جنائي/أسري/عمالي/إداري/عقاري/تنفيذ) وتحديد القوانين الواجبة التطبيق،\n"
        "4) إجراء الاسترجاع الدلالي (RAG) على النصوص القانونية اليمنية،\n"
        "5) تقييم الأدلة وفق قانون الإثبات، وتوليد مسودة حكم مُسنَدة إلى نصوص المواد.\n\n"
        "يمكن تجاوز أي حقل مستخرج بإرساله ضمن النموذج (form fields)."
    ),
)
async def submit_intake(
    user: CurrentUserDep,
    n8n: N8NDep,
    files: Annotated[list[UploadFile] | None, File(description="أوراق القضية")] = None,
    uploaded_file_keys: Annotated[list[str] | None, Form()] = None,
    text: Annotated[str | None, Form(description="نص القضية (اختياري، يُضاف للملفات)")] = None,
    declared_case_type: Annotated[
        str | None, Form(description="النوع المصرَّح به؛ يُعالج كقرينة لا كحكم")
    ] = None,
    case_number: Annotated[str | None, Form()] = None,
    court_name: Annotated[str | None, Form()] = None,
    circuit: Annotated[str | None, Form()] = None,
    judge_name: Annotated[str | None, Form()] = None,
    subject_matter: Annotated[str | None, Form()] = None,
    claim_value: Annotated[float | None, Form(ge=0)] = None,
    currency: Annotated[str | None, Form()] = None,
    facts_summary: Annotated[str | None, Form()] = None,
    plaintiff_name: Annotated[str | None, Form()] = None,
    defendant_name: Annotated[str | None, Form()] = None,
    generate_judgment: Annotated[bool, Form()] = True,
    use_llm_classification: Annotated[bool, Form()] = False,
    max_retrieved_articles: Annotated[int, Form(ge=1, le=40)] = 12,
    include_full_text: Annotated[bool, Form()] = False,
    x_n8n_secret: Annotated[str | None, Header(alias="X-N8N-Secret")] = None,
) -> IntakeResponse:
    if not n8n.inbound_allowed(x_n8n_secret):
        raise HTTPException(status_code=401, detail="X-N8N-Secret غير صحيح")

    import time

    started = time.perf_counter()
    warnings: list[str] = []

    # 1. read the uploaded papers -----------------------------------------
    payloads: list[tuple[str, bytes, str | None]] = []
    total_bytes = 0
    limit = settings.max_upload_mb * 1024 * 1024
    for upload in files or []:
        if not upload.filename:
            continue
        data = await upload.read()
        total_bytes += len(data)
        if len(data) > limit:
            warnings.append(
                f"«{upload.filename}»: تجاوز حجم الملف الحد الأقصى ({settings.max_upload_mb} م.ب) وتم تجاهله."
            )
            continue
        payloads.append((upload.filename, data, upload.content_type))
    if total_bytes > limit * settings.max_upload_files:
        raise ValidationError(
            f"إجمالي حجم الملفات تجاوز الحد المسموح ({settings.max_upload_mb * settings.max_upload_files} م.ب)"
        )
    # Direct-to-R2 uploads bypass the Vercel multipart body limit. Keys are
    # strictly scoped to the authenticated uploader before any object is read.
    if uploaded_file_keys:
        if len(uploaded_file_keys) > settings.max_upload_files:
            raise ValidationError("عدد الملفات تجاوز الحد المسموح")
        if not r2_is_configured():
            raise ValidationError("التخزين الآمن غير متاح لاستلام الملفات")
        owner_id = str(user.get("id") or user.get("username") or "authenticated-user")
        for object_key in uploaded_file_keys:
            try:
                filename, data, mime = await run_in_threadpool(
                    read_intake_upload, object_key=object_key, user_id=owner_id
                )
            except Exception as exc:
                logger.exception("R2 intake object verification/read failed")
                raise ValidationError("تعذر التحقق من أحد الملفات المرفوعة إلى التخزين الآمن") from exc
            total_bytes += len(data)
            if total_bytes > limit * settings.max_upload_files:
                raise ValidationError("إجمالي حجم الملفات تجاوز الحد المسموح")
            payloads.append((filename, data, mime))
    if not payloads and not (text and text.strip()):
        raise ValidationError(
            "لم يتم إرسال أي ملف أو نص. ارفع أوراق القضية أو أرسل حقل text."
        )

    # PDF rendering, DOCX parsing and OCR are synchronous/blocking operations.
    # Keep them off the ASGI event loop so one large scan cannot stall unrelated
    # requests handled by this worker. Durable background jobs are a separate
    # deployment concern; this only protects request concurrency.
    documents, doc_warnings = await run_in_threadpool(
        intake_service.read_documents, payloads
    )
    warnings.extend(doc_warnings)

    # 2. combine + structure ----------------------------------------------
    # The combined text is built before the per-document full text is dropped:
    # the response keeps only a preview by default to stay small, but the
    # pipeline needs the whole document.
    combined = intake_service.combine_text(documents, text)
    if not include_full_text:
        for document in documents:
            document.text = None
    if not combined.strip():
        # Distinguish "the server cannot OCR" from "this page would not read".
        # The generic message told a clerk to enable OCR that was already
        # enabled, when the engine is simply absent from the runtime; that
        # sends them to re-scan a file that no scan can fix.
        ocr = ocr_status()
        if not settings.ocr_enabled:
            raise ValidationError(
                "تعذّر استخراج أي نص من الملفات، والتعرّف الضوئي (OCR) معطّل في "
                "إعدادات الخادم. أرسل نص القضية في حقل text، أو ارفع ملفاً يحتوي "
                "نصاً قابلاً للتحديد."
            )
        if not ocr.get("available"):
            raise ValidationError(
                "تعذّر قراءة الملفات لأن محرّك التعرّف الضوئي (OCR) غير متاح على "
                "الخادم الحالي، وهذه الملفات لا تحتوي طبقة نص. أرسل نص القضية في "
                "حقل text، أو ارفع ملفاً يحتوي نصاً قابلاً للتحديد. هذه مشكلة في "
                "بيئة النشر لا في الملف."
            )
        raise ValidationError(
            "تعذّر استخراج أي نص من الملفات المرفوعة. لا نص في الملفات ولم يُستخرج "
            "شيء بالتعرّف الضوئي؛ يُرجى إعادة تصويرها بجودة أعلى، أو إرسال نص "
            "القضية في حقل text."
        )
    if len(combined) > settings.max_case_text_chars:
        combined = combined[: settings.max_case_text_chars]
        warnings.append("تم اقتطاع النص لطوله الشديد؛ راجع الحقول المستخرجة بعناية.")

    details = intake_service.extractor.extract(combined)

    # 3. classify ----------------------------------------------------------
    classification = intake_service.classify(
        combined, declared_case_type=declared_case_type, details=details
    )
    if use_llm_classification:
        classification = await _refine_classification(classification, combined, warnings)

    # 4. assemble + run the pipeline ---------------------------------------
    evidence = intake_service.build_evidence(documents)
    submission = intake_service.build_submission(
        details=details,
        classification=classification,
        evidence=evidence,
        declared_case_type=declared_case_type,
        case_number=case_number,
        court_name=court_name,
        circuit=circuit,
        judge_name=judge_name,
        subject_matter=subject_matter,
        claim_value=claim_value,
        currency=currency,
        facts_summary=facts_summary,
        plaintiff_name=plaintiff_name,
        defendant_name=defendant_name,
        generate_judgment=generate_judgment,
        max_retrieved_articles=max_retrieved_articles,
    )

    response = await run_intake_pipeline(
        submission=submission,
        documents=documents,
        classification=classification,
        details=details,
        warnings=warnings,
        combined_text=combined,
        started=started,
        scope=build_scope(user),
    )

    # Persist original uploads only after the pipeline has created a real case.
    # Classification-only runs intentionally have no case_id and never create
    # untracked R2 objects.
    if response.case_id and payloads:
        if not r2_is_configured():
            response.warnings.append(
                "تم تحليل الملفات، لكن تخزين النسخ الأصلية غير مفعّل؛ لم تُرفع الملفات إلى التخزين الدائم."
            )
        else:
            stored_rows = await case_repository.list_evidence(
                str(response.case_id), scope=build_scope(user)
            )
            available: dict[tuple[str, int], list[bytes]] = {}
            for filename, data, _mime in payloads:
                available.setdefault((filename, len(data)), []).append(data)
            for row in stored_rows:
                identity = (str(row.get("title") or ""), int(row.get("file_size") or 0))
                candidates = available.get(identity) or []
                if not candidates:
                    continue
                data = candidates.pop(0)
                object_key: str | None = None
                try:
                    stored_object = await run_in_threadpool(
                        upload_case_document,
                        case_id=str(response.case_id),
                        user_id=str(user.get("id") or user.get("username") or "authenticated-user"),
                        filename=identity[0],
                        content_type=row.get("mime_type"),
                        payload=data,
                    )
                    object_key = str(stored_object["key"])
                    updated = await case_repository.update_evidence_storage(
                        str(row["id"]),
                        document_ref=object_key,
                        sha256=str(stored_object["sha256"]),
                        file_size=int(stored_object["size"]),
                    )
                    if updated is None:
                        raise RuntimeError("Evidence row disappeared before R2 reference update")
                except Exception:
                    if object_key:
                        try:
                            await run_in_threadpool(delete_case_document, object_key=object_key)
                        except Exception:
                            logger.exception("R2 orphan cleanup failed", extra={"object_key": object_key})
                    logger.exception(
                        "R2 evidence upload failed",
                        extra={"case_id": str(response.case_id), "evidence_id": str(row.get("id"))},
                    )
                    response.warnings.append(
                        f"تعذّر حفظ النسخة الأصلية للدليل «{identity[0]}» في التخزين الآمن؛ بقي النص المستخرج محفوظاً. راجع إعدادات التخزين."
                    )

    elif payloads and not response.case_id:
        response.warnings.append(
            "اكتمل التفصيل/التصنيف، لكن لم تُنشأ قضية؛ لم تُحفظ الملفات الأصلية في التخزين الدائم."
        )

    if response.judgment_id:
        await n8n.emit_judgment(
            str(response.case_id),
            {
                "source": "intake",
                "classification": classification.case_type,
                "grounding_score": response.pipeline.grounding_score
                if response.pipeline
                else None,
                "warnings": response.warnings,
            },
        )
    logger.info(
        "case intake completed",
        extra={
            "user": user.get("username"),
            "documents": len(documents),
            "case_type": classification.case_type,
            "status": response.status,
            "duration_ms": response.processing_ms,
        },
    )
    return response


@router.post(
    "/classify",
    response_model=CaseClassificationOut,
    summary="تصنيف دعوى من نصها دون تقديمها",
    description="يحدد نوع الدعوى (مدني/تجاري/جنائي/أسري/عمالي/إداري/عقاري/تنفيذ) والقوانين الواجبة التطبيق.",
)
async def classify_case(
    payload: CaseClassifyRequest, _user: CurrentUserDep
) -> CaseClassificationOut:
    classification = intake_service.classify(
        payload.text,
        declared_case_type=payload.declared_case_type,
        details=None,
    )
    if payload.subject_matter:
        # Re-run with the subject as an extra hint when one was supplied.
        from app.services.case_details import ExtractedDetails

        hint_details = ExtractedDetails(subject_matter=payload.subject_matter)
        classification = intake_service.classify(
            payload.text,
            declared_case_type=payload.declared_case_type,
            details=hint_details,
        )
    if payload.use_llm:
        warnings: list[str] = []
        classification = await _refine_classification(classification, payload.text, warnings)
        classification.notes.extend(warnings)
    return intake_service.classification_out(classification)


@router.post(
    "/extract",
    response_model=CaseExtractResponse,
    summary="تفصيل دعوى من نصها (الأطراف والطلبات والدفوع والوقائع)",
    description="يستخرج مكونات القضية ويصنّفها دون تقديمها أو إصدار مسودة حكم.",
)
async def extract_case(
    payload: CaseExtractRequest, _user: CurrentUserDep
) -> CaseExtractResponse:
    details = intake_service.extractor.extract(payload.text)
    classification = intake_service.classify(
        payload.text, declared_case_type=payload.declared_case_type, details=details
    )
    warnings = list(details.notes)
    warnings.extend(intake_service.assess_gaps(details, classification))
    return CaseExtractResponse(
        details=intake_service.details_out(details),
        classification=intake_service.classification_out(classification),
        warnings=warnings,
    )


@router.get(
    "/lexicon",
    summary="دليل أنواع الدعاوى والقوانين الواجبة التطبيق",
    description="يعرض أنواع الدعاوى المدعومة والمؤشرات اللفظية والقوانين التي يُبحث فيها لكل نوع.",
)
async def get_lexicon(_user: CurrentUserDep) -> dict[str, Any]:
    return {
        "case_types": [
            {
                "key": profile.key,
                "label_ar": profile.label_ar,
                "description": profile.description,
                "criminal": profile.criminal,
                "default_court": profile.default_court,
                "source_types": list(profile.source_types),
                "indicators": {
                    "strong": list(profile.strong)[:15],
                    "weak": list(profile.weak)[:15],
                },
            }
            for profile in CASE_TYPES
        ],
        "ocr": ocr_status(),
        "supported_formats": sorted(SUPPORTED_SUFFIXES),
        "classification_min_confidence": settings.classification_min_confidence,
    }


async def _refine_classification(classification, text: str, warnings: list[str]):
    """Ask the LLM to refine a classification, within the lexicon's candidates."""
    from app.llm.chains import build_classification_chain

    try:
        chain = build_classification_chain()
        candidates = ", ".join(
            f"{s.case_type} (درجة {s.score:.1f})" for s in classification.scores[:4]
        )
        result = await chain.run(
            [
                f"«نص القضية»:\n{text[:4000]}",
                f"«المرشحون»: {candidates}",
                f"«التصنيف المبدئي»: {classification.case_type}",
                "«المطلوب»: أخرج JSON بالمفتاحين case_type و reason.",
            ]
        )
        data = result.data or {}
        classification = intake_service.classifier.apply_llm_refinement(
            classification,
            suggested=data.get("case_type"),
            reason=data.get("reason"),
        )
    except Exception as exc:
        warnings.append(f"تعذّر تحسين التصنيف بالنموذج اللغوي: {exc}")
    return classification


# Re-exported for the lexicon endpoint documentation.
__all__ = ["case_type_label", "describe_routing", "router", "uuid"]
