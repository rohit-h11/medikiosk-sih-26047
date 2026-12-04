# backend/app/ai/rag/retriever.py
import asyncio
import logging
import re
import threading
import unicodedata
from app.ai.rag.history_quality import has_value, history_id, validate_embedding
from typing import List, Dict, Any, Optional
from app.db import get_supabase_client
from app.config import settings
from app.core.pipeline import PipelineError, log_event
import time
try:
    from app.ai.rag.utils import normalize_clinical_date
except ImportError:
    from utils import normalize_clinical_date  # type: ignore

logger = logging.getLogger("medikiosk.rag.retriever")

# Global circuit-breaker: if Supabase DNS/network fails, bypass remote calls instantly (0ms)
_supabase_offline: bool = False

def is_supabase_offline() -> bool:
    return _supabase_offline

def mark_supabase_offline(reason: str = ""):
    global _supabase_offline
    if not _supabase_offline:
        logger.warning(f"Supabase unreachable ({reason}). Circuit breaker tripped: bypassing remote RAG to protect kiosk latency.")
        _supabase_offline = True

# Global singleton for SentenceTransformer embedding model
_embedding_model = None
_embedding_model_lock = threading.Lock()
EMBEDDING_MODEL_NAME = "BAAI/bge-small-en-v1.5"

def get_embedding_model():
    """Loads and caches the BAAI/bge-small-en-v1.5 model (384 dimensions)."""
    global _embedding_model
    if _embedding_model is None:
        with _embedding_model_lock:
            if _embedding_model is None:
                try:
                    from sentence_transformers import SentenceTransformer

                    try:
                        _embedding_model = SentenceTransformer(EMBEDDING_MODEL_NAME, local_files_only=True)
                    except OSError:
                        logger.info("Retrieval model is unavailable locally. Downloading %s.", EMBEDDING_MODEL_NAME)
                        _embedding_model = SentenceTransformer(EMBEDDING_MODEL_NAME)
                except Exception as e:
                    logger.warning("Could not load retrieval model: %s", e)
                    _embedding_model = None
    return _embedding_model

def generate_embedding(text: str) -> List[float]:
    """Generates a 384-dimensional vector embedding for given text (synchronous)."""
    model = get_embedding_model()
    if model is None:
        # Return dummy 384-dim zero vector if model is uninstalled
        return [0.0] * 384
    emb = model.encode(text, normalize_embeddings=True)
    return emb.tolist()

async def generate_embedding_async(text: str) -> List[float]:
    """
    Asynchronously generates a 384-dimensional vector embedding for given text,
    offloading CPU-bound PyTorch inference to a background thread to keep FastAPI non-blocking.
    """
    model = get_embedding_model()
    if model is None:
        return [0.0] * 384
    emb = await asyncio.to_thread(model.encode, text, normalize_embeddings=True)
    return emb.tolist()

async def generate_embeddings_batch_async(texts: List[str]) -> List[List[float]]:
    """
    Asynchronously generates 384-dimensional vector embeddings for a list of texts in a single batch,
    offloading CPU-bound PyTorch inference to a background thread to keep FastAPI non-blocking.
    """
    if not texts:
        return []
    model = get_embedding_model()
    if model is None:
        return [[0.0] * 384 for _ in texts]
    embs = await asyncio.to_thread(model.encode, texts, normalize_embeddings=True)
    return embs.tolist()

async def retrieve_patient_history_async(
    patient_id: str,
    query_text: str,
    top_k: int = 5,
    similarity_threshold: float = 0.35,
    category: Optional[str] = None,
    precomputed_embedding: Optional[List[float]] = None
) -> List[Dict[str, Any]]:
    """
    Performs patient-scoped vector similarity search via Supabase pgvector RPC.
    If the embedding model is unavailable or vector search encounters an error,
    it gracefully falls back to a chronological SQL query for the patient's records.
    
    Returns a list of relevant medical context records (past diagnoses, medications, labs, etc.).
    """
    if not patient_id or not query_text or not query_text.strip() or is_supabase_offline():
        return []

    try:
        supabase = get_supabase_client()
    except Exception as e:
        mark_supabase_offline(str(e))
        return []

    def _chronological_fallback() -> List[Dict[str, Any]]:
        """Fallback: retrieves patient's most recent structured clinical records by date."""
        try:
            logger.info(f"Executing chronological SQL fallback for patient {patient_id}...")
            query = supabase.table("patient_structured_vectors") \
                .select("id, patient_id, category, content, metadata, encounter_date") \
                .eq("patient_id", patient_id)
            if category:
                query = query.eq("category", category)
            res = query.order("encounter_date", desc=True).limit(top_k).execute()
            return res.data or []
        except Exception as sql_err:
            logger.error(f"SQL fallback also failed: {sql_err}")
            return []

    # Check if embedding model is available
    model = get_embedding_model()
    if model is None and precomputed_embedding is None:
        logger.warning(f"Embedding model unavailable. Using chronological SQL fallback for patient {patient_id}.")
        return await asyncio.to_thread(_chronological_fallback)

    try:
        if precomputed_embedding is not None:
            query_vector = precomputed_embedding
        else:
            query_vector = await generate_embedding_async(query_text)

        rpc_params = {
            "p_patient_id": patient_id,
            "p_query_embedding": query_vector,
            "p_top_k": top_k,
            "p_similarity_threshold": similarity_threshold,
            "p_category": category,
            "p_use_recency": True
        }

        response = await asyncio.to_thread(
            lambda: supabase.rpc("match_patient_history", rpc_params).execute()
        )
        results = response.data or []
        logger.info(f"Retrieved {len(results)} relevant RAG chunks for patient {patient_id}")
        return results
    except Exception as e:
        if "getaddrinfo failed" in str(e) or "11001" in str(e) or "ConnectError" in str(e):
            mark_supabase_offline(str(e))
            return []
        logger.warning(f"RAG vector search encountered error: {e}. Executing chronological SQL fallback...")
        return await asyncio.to_thread(_chronological_fallback)


def build_patient_history_query(
    primary_complaint: Optional[str] = None,
    patient_utterance: Optional[str] = None,
) -> str:
    """Keep chart search focused on the complaint instead of a short answer."""
    complaint = re.sub(r"\s+", " ", str(primary_complaint or "")).strip()
    if complaint and complaint.casefold() not in {"under investigation", "unknown", "symptoms"}:
        return complaint
    return re.sub(r"\s+", " ", str(patient_utterance or "")).strip()


_CHART_QUERY_FILLER = {
    "about", "after", "again", "all", "am", "are", "been", "can", "done", "dont", "else", "felt",
    "had", "has", "how", "just", "know", "last", "like", "more", "only", "since", "some", "sure",
    "tell", "than", "that", "their", "them", "there", "these", "they", "think", "this", "time",
    "today", "was", "well", "were", "what", "when", "which", "with", "would", "yesterday",
}


def interview_chart_keywords(query):
    # The SQL RPC treats adjacent words as AND. Broad lexical retrieval should
    # find partial matches. Preserve priority because chart follow-up terms
    # are placed first, ahead of longer patient answers.
    tokens = dict.fromkeys(token for token in _ordered_search_tokens(query) if token not in _CHART_QUERY_FILLER)
    return " OR ".join(list(tokens)[:24])


async def retrieve_dual_context_async(
    patient_id: str,
    query_text: str,
    domain: Optional[str] = None,
    top_k: int = 5,
    similarity_threshold: float = 0.35,
    patient_age: Optional[int] = None,
    patient_history_query: Optional[str] = None,
    include_guidelines: bool = True,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Strict interview retrieval for each enabled source.

    A successful empty result is valid. DNS, missing RPCs, timeouts and embedding
    failures are never converted to empty results or chronological substitutes.
    """
    started = time.perf_counter()
    patient_query = (patient_history_query or query_text).strip() or query_text
    log_event("rag.started", patient_id=patient_id, domain=domain, top_k=top_k,
              similarity_threshold=similarity_threshold,
              content={"guideline_query": query_text, "patient_history_query": patient_query})

    async def retrieve():
        if _embedding_model is None and _embedding_model_lock.locked():
            raise PipelineError("rag", "embedding_initializing",
                                "Record search is still initializing. Please try again shortly.",
                                status_code=503, retryable=True)
        model = await asyncio.to_thread(get_embedding_model)
        if model is None:
            raise PipelineError("rag", "embedding_unavailable", "The record search model could not be loaded.", status_code=503)
        query_texts = [patient_query]
        if include_guidelines and patient_query != query_text:
            query_texts.insert(0, query_text)
        encoded_vectors = await asyncio.to_thread(
            model.encode, query_texts, normalize_embeddings=True, show_progress_bar=False
        )
        if hasattr(encoded_vectors, "tolist"):
            encoded_vectors = encoded_vectors.tolist()
        if encoded_vectors and isinstance(encoded_vectors[0], (int, float)):
            encoded_vectors = [encoded_vectors]
        if len(encoded_vectors) != len(query_texts):
            raise PipelineError("rag", "embedding_invalid", "The record search model returned an invalid embedding.")
        guideline_vector = encoded_vectors[0]
        patient_vector = encoded_vectors[-1]
        supabase = get_supabase_client()

        async def source(collection, rpc, params):
            result = await asyncio.to_thread(lambda: supabase.rpc(rpc, params).execute())
            rows = result.data
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise PipelineError("rag", "invalid_response", "Record search returned an invalid result.")
            log_event("rag.source", source=collection, count=len(rows),
                      matches=[{k: row.get(k) for k in (
                          "id", "document_id", "similarity", "keyword_score", "final_score",
                          "category", "encounter_date", "domain",
                      )} for row in rows],
                      content=rows)
            return rows

        shared = {"p_top_k": top_k, "p_similarity_threshold": similarity_threshold}

        async def patient_source():
            return await source("patient_history", "match_patient_history_hybrid", {
                **shared, "p_patient_id": patient_id, "p_query_embedding": patient_vector,
                "p_query_text": interview_chart_keywords(patient_query) if domain == "allopathy" else patient_query,
                "p_category": None, "p_use_recency": True,
            })

        if not include_guidelines:
            return [], await patient_source()

        async def guideline_sources():
            return await retrieve_clinical_guidelines_async(
                query_text=query_text,
                top_k=top_k,
                similarity_threshold=similarity_threshold,
                domain=domain,
                patient_age=patient_age,
                precomputed_embedding=guideline_vector,
            )

        results = await asyncio.gather(
            guideline_sources(), patient_source(),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, Exception):
                raise result
        return tuple(results)

    try:
        results = await asyncio.wait_for(retrieve(), timeout=settings.RAG_TIMEOUT_SECONDS)
    except PipelineError:
        raise
    except asyncio.TimeoutError:
        log_event("rag.failed", level=logging.ERROR, code="timeout", timeout_seconds=settings.RAG_TIMEOUT_SECONDS)
        raise PipelineError("rag", "timeout", "Record search timed out. Please try again.", status_code=504, retryable=True) from None
    except Exception as exc:
        detail = str(exc).lower()
        code = "dns_failed" if "getaddrinfo" in detail or "11001" in detail else "retrieval_failed"
        log_event("rag.failed", level=logging.ERROR, code=code, exception_type=type(exc).__name__,
                  database_code=getattr(exc, "code", None))
        raise PipelineError("rag", code, "Patient records and guidelines could not be retrieved. Ask the operator to check the database connection and search functions.", status_code=503, retryable=True) from None
    log_event("rag.completed", elapsed_ms=round((time.perf_counter()-started)*1000, 1),
              guidelines_count=len(results[0]), patient_history_count=len(results[1]))
    return results


async def store_dialogue_summary_in_rag_async(
    patient_id: str,
    session_id: str,
    clinical_summary: str,
    socrates_state: Dict[str, Any],
    encounter_date: Optional[str] = None,
    review_metadata: Optional[Dict[str, Any]] = None,
) -> bool:
    """
    Embeds and stores a completed clinical interview transcript into patient_structured_vectors
    for future visits and doctor Q&A RAG.
    """
    if not patient_id or not session_id or not has_value(clinical_summary):
        logger.info("Skipped empty interview summary")
        return False

    try:
        supabase = get_supabase_client()

        # Format contextual chunk header as per MediKiosk standard
        iso_date = normalize_clinical_date(encounter_date)
        header = f"[Patient: {patient_id} | Document: Clinical Intake Interview | Encounter Date: {iso_date or 'Recent'} | Status: Completed]\n\n"
        full_content = header + clinical_summary.strip()

        embedding = await generate_embedding_async(full_content)
        validate_embedding(embedding)

        row = {
            "id": history_id(patient_id, "interview", session_id, "summary"),
            "patient_id": patient_id,
            "document_id": session_id,
            "category": "clinical_interview",
            "content": full_content,
            "metadata": {
                "session_id": session_id,
                "socrates_state": socrates_state,
                "type": "interview_summary",
                **(review_metadata or {}),
            },
            "encounter_date": iso_date,
            "embedding": embedding
        }

        conflict = {"ignore_duplicates": True} if review_metadata else {}
        await asyncio.to_thread(lambda: supabase.table("patient_structured_vectors").upsert(
            row, on_conflict="id", **conflict
        ).execute())
        logger.info(f"Stored completed interview summary in RAG vector store for patient {patient_id}")
        return True
    except Exception as e:
        logger.error(f"Failed to store interview summary in RAG: {e}")
        return False

# Global flag to track if match_clinical_guidelines RPC exists in Supabase
_guidelines_rpc_available: Optional[bool] = None

_GUIDELINE_STOPWORDS = {
    "a", "about", "am", "an", "and", "are", "as", "at", "been", "but", "by",
    "can", "could", "did", "do", "does", "for", "from", "had", "has", "have",
    "how", "i", "in", "is", "it", "me", "my", "of", "on", "or", "patient",
    "please", "the", "then", "there", "this", "to", "was", "we", "what", "when",
    "where", "with", "you", "your", "doctor", "question", "answer", "complaint",
    "मुझे", "में", "है", "हो", "रहा", "रही", "क्या", "कब", "से", "का", "के", "की",
}

_GUIDELINE_SCOPE_TERMS = {
    "gastrointestinal": (
        "stomach", "tummy", "abdominal", "abdomen", "diarrhea", "diarrhoea", "loose stool",
        "constipation", "vomit", "nausea", "gallstone", "jaundice", "पेट", "दस्त", "उल्टी",
        "कब्ज", "पीलिया",
    ),
    "respiratory": (
        "cough", "cold", "runny nose", "sore throat", "sinus", "breathless", "breathing",
        "pneumonia", "खांसी", "जुकाम", "गले में", "सांस",
    ),
    "cardiovascular": (
        "chest", "heart", "angina", "palpitation", "sweating", "jaw", "left arm",
        "छाती", "सीने", "दिल",
    ),
}


def _search_text(value: Any) -> str:
    value = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]+", " ", value)).strip()


def _ordered_search_tokens(value: Any):
    return (
        token for token in re.findall(r"[a-z0-9]+|[\u0900-\u097f]+", _search_text(value))
        if token not in _GUIDELINE_STOPWORDS and len(token) > 1
    )


def _search_tokens(value: Any) -> set[str]:
    return set(_ordered_search_tokens(value))


def _query_clinical_scope(query_text: str) -> Optional[str]:
    query = _search_text(query_text)
    hits = {
        scope: sum(1 for term in terms if _search_text(term) in query)
        for scope, terms in _GUIDELINE_SCOPE_TERMS.items()
    }
    scope, count = max(hits.items(), key=lambda item: item[1])
    return scope if count else None


def _guideline_row_scope(row: Dict[str, Any]) -> Optional[str]:
    metadata = row.get("metadata") or {}
    if isinstance(metadata, dict) and metadata.get("clinical_scope"):
        return metadata["clinical_scope"]
    title = _search_text(row.get("title"))
    if any(term in title for term in ("angina", "cardiac", "heart", "bradyarrhythmia", "atrial fibrillation")):
        return "cardiovascular"
    if any(term in title for term in ("respiratory", "pneumonia", "sinusitis", "pharyngitis", "asthma", "copd")):
        return "respiratory"
    if any(term in title for term in ("gastrointestinal", "diarrhea", "constipation", "appendicitis", "jaundice", "gall", "liver")):
        return "gastrointestinal"
    if "triage" in title or "advisory" in title:
        return "general"
    return None


def _guideline_lexical_score(query_text: str, row: Dict[str, Any]) -> float:
    query = _search_text(query_text)
    query_tokens = _search_tokens(query_text)
    triggers = row.get("symptom_triggers") or []
    if not isinstance(triggers, list):
        triggers = []
    trigger_tokens = set().union(*(_search_tokens(term) for term in triggers)) if triggers else set()
    exact_trigger = any(_search_text(term) and _search_text(term) in query for term in triggers)
    if exact_trigger:
        return 1.0
    if not query_tokens:
        return 0.0
    trigger_overlap = len(query_tokens & trigger_tokens) / max(1, min(4, len(query_tokens)))
    title_overlap = len(query_tokens & _search_tokens(row.get("title"))) / max(1, min(4, len(query_tokens)))
    return min(1.0, max(trigger_overlap * 0.9, title_overlap * 0.65))


def _rank_guideline_candidates(
    query_text: str,
    rows: List[Dict[str, Any]],
    top_k: int,
    similarity_threshold: float,
    patient_age: Optional[int] = None,
) -> List[Dict[str, Any]]:
    query_scope = _query_clinical_scope(query_text)
    scored: list[Dict[str, Any]] = []
    for row in rows:
        if row.get("category") == "morbidity_code":
            continue
        metadata = row.get("metadata") or {}
        age_group = metadata.get("age_group") if isinstance(metadata, dict) else None
        if age_group == "children" and (patient_age is None or patient_age >= 18):
            continue
        if age_group == "adults" and (patient_age is None or patient_age < 18):
            continue
        try:
            similarity = float(row.get("similarity") or 0.0)
        except (TypeError, ValueError):
            similarity = 0.0
        lexical = _guideline_lexical_score(query_text, row)
        if similarity < similarity_threshold and lexical < 0.2:
            continue

        vector_score = max(0.0, min(1.0, (similarity - 0.15) / 0.65))
        score = 0.55 * vector_score + 0.45 * lexical
        row_scope = _guideline_row_scope(row)
        if query_scope and row_scope and row_scope not in {query_scope, "general"}:
            query = _search_text(query_text)
            atypical_cardiac_screen = (
                query_scope == "gastrointestinal"
                and row_scope == "cardiovascular"
                and any(term in query for term in ("epigastric", "upper abdomen", "chest", "sweating", "jaw"))
            )
            score *= 0.55 if atypical_cardiac_screen else 0.12

        row["similarity"] = similarity
        row["_vector_score"] = round(vector_score, 4)
        row["_lexical_score"] = round(lexical, 4)
        row["_hybrid_score"] = round(score, 4)
        scored.append(row)

    scored.sort(key=lambda row: row.get("_hybrid_score", 0), reverse=True)
    selected: list[Dict[str, Any]] = []
    per_workflow: Dict[str, int] = {}
    for row in scored:
        metadata = row.get("metadata") or {}
        workflow = metadata.get("workflow_id") if isinstance(metadata, dict) else None
        workflow = workflow or row.get("title", "").split(" — ", 1)[0]
        if per_workflow.get(workflow, 0) >= 2:
            continue
        selected.append(row)
        per_workflow[workflow] = per_workflow.get(workflow, 0) + 1
        if len(selected) >= top_k:
            break
    return selected

async def retrieve_clinical_guidelines_async(
    query_text: str,
    top_k: int = 5,
    similarity_threshold: float = 0.35,
    domain: Optional[str] = None,
    category: Optional[str] = None,
    urgency_level: Optional[str] = None,
    precomputed_embedding: Optional[List[float]] = None,
    patient_age: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Rank static guideline candidates with vector and keyword evidence.

    The existing RPC supplies semantic candidates. A lightweight PostgREST read
    supplies lexical candidates using stored titles and symptom triggers. Keeping
    both paths here avoids requiring a schema migration or another model call.
    """
    global _guidelines_rpc_available
    if not query_text or not query_text.strip() or is_supabase_offline():
        return []

    try:
        supabase = get_supabase_client()
    except Exception as e:
        mark_supabase_offline(str(e))
        return []

    if precomputed_embedding is not None:
        query_vector = precomputed_embedding
    else:
        query_vector = await generate_embedding_async(query_text)

    categories = [category] if category else ["treatment_protocol", "diagnostic_criteria"]

    async def vector_candidates() -> List[Dict[str, Any]]:
        global _guidelines_rpc_available
        if _guidelines_rpc_available is False:
            return []
        params = {
            "p_query_embedding": query_vector,
            "p_top_k": min(25, max(top_k * 5, 20)),
            "p_similarity_threshold": similarity_threshold,
            "p_domain": domain,
            "p_category": category,
            "p_urgency_level": urgency_level,
        }
        try:
            response = await asyncio.to_thread(
                lambda: supabase.rpc("match_clinical_guidelines", params).execute()
            )
            _guidelines_rpc_available = True
            return response.data or []
        except Exception as exc:
            message = str(exc)
            if "getaddrinfo failed" in message or "11001" in message or "ConnectError" in message:
                mark_supabase_offline(message)
            elif any(token in message for token in ("PGRST202", "PGRST205", "does not exist", "Could not find the function")):
                logger.warning("Guideline vector RPC is unavailable; using lexical candidates only.")
                _guidelines_rpc_available = False
            else:
                logger.warning("Guideline vector candidates failed: %s", type(exc).__name__)
            return []

    async def lexical_candidates() -> List[Dict[str, Any]]:
        try:
            query = supabase.table("clinical_reference_vectors").select(
                "id,chunk_id,domain,category,title,content,symptom_triggers,urgency_level,metadata"
            ).in_("category", categories).limit(500)
            if domain:
                query = query.eq("domain", domain)
            if urgency_level:
                query = query.eq("urgency_level", urgency_level)
            response = await asyncio.to_thread(query.execute)
            return response.data or []
        except Exception as exc:
            logger.warning("Guideline lexical candidates failed: %s", type(exc).__name__)
            return []

    vector_rows, lexical_rows = await asyncio.gather(vector_candidates(), lexical_candidates())
    by_id: Dict[str, Dict[str, Any]] = {}
    for row in lexical_rows + vector_rows:
        if category and row.get("category") != category:
            continue
        if domain and row.get("domain") != domain:
            continue
        if urgency_level and row.get("urgency_level") != urgency_level:
            continue
        key = str(row.get("chunk_id") or row.get("id") or "")
        if key:
            by_id.setdefault(key, {}).update(row)

    results = _rank_guideline_candidates(
        query_text, list(by_id.values()), top_k=top_k,
        similarity_threshold=similarity_threshold, patient_age=patient_age,
    )
    log_event(
        "rag.source", source="guidelines_hybrid", count=len(results),
        matches=[{
            "chunk_id": row.get("chunk_id"), "title": row.get("title"),
            "similarity": row.get("similarity"), "lexical_score": row.get("_lexical_score"),
            "hybrid_score": row.get("_hybrid_score"),
            "source_page": (row.get("metadata") or {}).get("source_page"),
        } for row in results],
        content=results,
    )
    logger.info(
        "Hybrid guideline search returned %d results from %d vector and %d lexical candidates.",
        len(results), len(vector_rows), len(lexical_rows),
    )
    return results

def build_conversational_rag_query(
    primary_complaint: Optional[str] = None,
    last_doctor_question: Optional[str] = None,
    patient_utterance: Optional[str] = None
) -> str:
    """
    Constructs a clinically grounded, context-enriched RAG query by pairing:
    1. Primary Complaint (global anatomical/disease anchor)
    2. Last Doctor/Kiosk Question (clinical inquiry focus, e.g. chest radiation, exertion, bowel habits)
    3. Patient Utterance (symptom response, e.g. 'sharp burn', 'yes, walking', 'sour burping')
    
    This solves the 'Conversational Anaphora & Ellipsis' problem where isolated
    patient responses lack the clinical anchors posed by the question.
    """
    parts = []
    if primary_complaint and primary_complaint.strip():
        parts.append(f"Complaint: {primary_complaint.strip()}")
    if last_doctor_question and last_doctor_question.strip():
        parts.append(f"Doctor Question: {last_doctor_question.strip()}")
    if patient_utterance and patient_utterance.strip():
        parts.append(f"Patient Answer: {patient_utterance.strip()}")

    if parts:
        return " | ".join(parts)
    return "symptoms"


