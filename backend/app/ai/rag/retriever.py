# backend/app/ai/rag/retriever.py
import asyncio
import logging
import threading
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


async def retrieve_dual_context_async(
    patient_id: str,
    query_text: str,
    domain: Optional[str] = None,
    top_k: int = 5,
    similarity_threshold: float = 0.35,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Strict interview retrieval: both sources succeed or the turn reports an error.

    A successful empty result is valid. DNS, missing RPCs, timeouts and embedding
    failures are never converted to empty results or chronological substitutes.
    """
    started = time.perf_counter()
    log_event("rag.started", patient_id=patient_id, domain=domain, top_k=top_k,
              similarity_threshold=similarity_threshold, content={"query": query_text})

    async def retrieve():
        if _embedding_model is None and _embedding_model_lock.locked():
            raise PipelineError("rag", "embedding_initializing",
                                "Record search is still initializing. Please try again shortly.",
                                status_code=503, retryable=True)
        model = await asyncio.to_thread(get_embedding_model)
        if model is None:
            raise PipelineError("rag", "embedding_unavailable", "The record search model could not be loaded.", status_code=503)
        vector = await asyncio.to_thread(model.encode, query_text, normalize_embeddings=True, show_progress_bar=False)
        vector = vector.tolist()
        supabase = get_supabase_client()

        async def source(collection, rpc, params):
            result = await asyncio.to_thread(lambda: supabase.rpc(rpc, params).execute())
            rows = result.data
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise PipelineError("rag", "invalid_response", "Record search returned an invalid result.")
            log_event("rag.source", source=collection, count=len(rows),
                      matches=[{k: row.get(k) for k in ("id", "similarity", "category", "domain")} for row in rows],
                      content=rows)
            return rows

        shared = {"p_query_embedding": vector, "p_top_k": top_k, "p_similarity_threshold": similarity_threshold}
        async def guideline_sources():
            # Filter before top-k, so code cards cannot crowd out guideline evidence.
            groups = await asyncio.gather(*[
                source("guidelines", "match_clinical_guidelines", {
                    **shared, "p_domain": domain, "p_category": category, "p_urgency_level": None})
                for category in ("treatment_protocol", "diagnostic_criteria")
            ])
            rows = {row["id"]: row for group in groups for row in group
                    if row.get("category") != "morbidity_code"}
            return sorted(rows.values(), key=lambda r: r.get("similarity", 0), reverse=True)[:top_k]

        results = await asyncio.gather(
            guideline_sources(),
            source("patient_history", "match_patient_history", {
                **shared, "p_patient_id": patient_id, "p_category": None, "p_use_recency": True}),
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
    encounter_date: Optional[str] = None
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
                "type": "interview_summary"
            },
            "encounter_date": iso_date,
            "embedding": embedding
        }

        await asyncio.to_thread(lambda: supabase.table("patient_structured_vectors").upsert(row, on_conflict="id").execute())
        logger.info(f"Stored completed interview summary in RAG vector store for patient {patient_id}")
        return True
    except Exception as e:
        logger.error(f"Failed to store interview summary in RAG: {e}")
        return False

# Global flag to track if match_clinical_guidelines RPC exists in Supabase
_guidelines_rpc_available: Optional[bool] = None

async def retrieve_clinical_guidelines_async(
    query_text: str,
    top_k: int = 5,
    similarity_threshold: float = 0.35,
    domain: Optional[str] = None,
    category: Optional[str] = None,
    urgency_level: Optional[str] = None,
    precomputed_embedding: Optional[List[float]] = None
) -> List[Dict[str, Any]]:
    """
    Performs vector similarity search against static clinical guidelines (Collection 1)
    via Supabase match_clinical_guidelines RPC.
    If the RPC does not exist in Supabase, fails fast and disables subsequent calls (0ms).
    """
    global _guidelines_rpc_available
    if _guidelines_rpc_available is False:
        return []

    if not query_text or not query_text.strip() or is_supabase_offline():
        return []

    try:
        supabase = get_supabase_client()
    except Exception as e:
        mark_supabase_offline(str(e))
        return []

    try:
        if precomputed_embedding is not None:
            query_vector = precomputed_embedding
        else:
            query_vector = await generate_embedding_async(query_text)

        rpc_params = {
            "p_query_embedding": query_vector,
            "p_top_k": top_k,
            "p_similarity_threshold": similarity_threshold,
            "p_domain": domain,
            "p_category": category,
            "p_urgency_level": urgency_level
        }

        response = await asyncio.to_thread(
            lambda: supabase.rpc("match_clinical_guidelines", rpc_params).execute()
        )
        _guidelines_rpc_available = True
        results = response.data or []
        logger.info(f"Retrieved {len(results)} clinical guideline chunks for query: '{query_text[:40]}...'")
        return results
    except Exception as e:
        err_str = str(e)
        if "getaddrinfo failed" in err_str or "11001" in err_str or "ConnectError" in err_str:
            mark_supabase_offline(err_str)
        elif "PGRST202" in err_str or "PGRST205" in err_str or "does not exist" in err_str or "Could not find the function" in err_str:
            logger.info("match_clinical_guidelines RPC not configured in Supabase. Disabling further guidelines lookups to preserve 0ms latency.")
            _guidelines_rpc_available = False
        else:
            logger.warning(f"Clinical guidelines RAG retrieval error: {e}")
        return []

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


