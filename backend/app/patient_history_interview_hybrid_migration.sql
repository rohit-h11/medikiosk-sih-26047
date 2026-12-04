-- Hybrid, complaint-focused search for the interview's patient-history context.
-- Safe to re-run; this adds a search index and function without changing records.

BEGIN;
SET LOCAL search_path = public, extensions;

CREATE INDEX IF NOT EXISTS idx_patient_structured_vectors_content_fts
    ON public.patient_structured_vectors
    USING GIN (to_tsvector('simple'::regconfig, content));

CREATE OR REPLACE FUNCTION public.match_patient_history_hybrid(
    p_patient_id TEXT,
    p_query_embedding VECTOR(384),
    p_query_text TEXT,
    p_top_k INT DEFAULT 5,
    p_similarity_threshold REAL DEFAULT 0.35,
    p_category TEXT DEFAULT NULL,
    p_use_recency BOOLEAN DEFAULT TRUE
)
RETURNS TABLE (
    id UUID,
    patient_id TEXT,
    document_id TEXT,
    category TEXT,
    content TEXT,
    metadata JSONB,
    encounter_date DATE,
    similarity REAL,
    keyword_score REAL,
    recency REAL,
    final_score REAL
)
LANGUAGE SQL
STABLE
SECURITY INVOKER
SET search_path = public, extensions
AS $$
WITH query_data AS (
    SELECT CASE
        WHEN NULLIF(BTRIM(p_query_text), '') IS NULL THEN NULL
        ELSE websearch_to_tsquery('simple'::regconfig, p_query_text)
    END AS query
), candidates AS (
    SELECT
        v.id,
        v.patient_id,
        v.document_id,
        v.category,
        v.content,
        v.metadata,
        v.encounter_date,
        CASE
            WHEN p_query_embedding IS NULL THEN NULL
            ELSE (1 - (v.embedding <=> p_query_embedding))::REAL
        END AS similarity,
        CASE
            WHEN q.query IS NULL OR numnode(q.query) = 0 THEN 0::REAL
            ELSE ts_rank_cd(
                to_tsvector('simple'::regconfig, COALESCE(v.content, '')),
                q.query
            )::REAL
        END AS raw_keyword_score,
        CASE
            WHEN v.encounter_date IS NULL THEN 0::REAL
            ELSE (
                1.0 / (1.0 + GREATEST(0.0,
                    (CURRENT_DATE - v.encounter_date)::REAL / 365.25))
            )::REAL
        END AS recency
    FROM public.patient_structured_vectors AS v
    CROSS JOIN query_data AS q
    WHERE v.patient_id = p_patient_id
      AND (p_category IS NULL OR v.category = p_category)
      AND (
          (p_query_embedding IS NOT NULL
           AND 1 - (v.embedding <=> p_query_embedding) >= p_similarity_threshold)
          OR (q.query IS NOT NULL AND numnode(q.query) > 0
              AND to_tsvector('simple'::regconfig, COALESCE(v.content, '')) @@ q.query)
      )
), eligible AS (
    SELECT
        c.*,
        CASE
            WHEN c.raw_keyword_score <= 0 THEN 0::REAL
            ELSE (c.raw_keyword_score / (c.raw_keyword_score + 0.1))::REAL
        END AS normalized_keyword_score
    FROM candidates AS c
    WHERE COALESCE(c.similarity, 0) >= p_similarity_threshold
       OR c.raw_keyword_score > 0
)
SELECT
    e.id,
    e.patient_id,
    e.document_id,
    e.category,
    e.content,
    e.metadata,
    e.encounter_date,
    e.similarity,
    e.normalized_keyword_score AS keyword_score,
    e.recency,
    (
        CASE
            WHEN p_use_recency THEN
                (0.55 * COALESCE(e.similarity, 0)) +
                (0.35 * e.normalized_keyword_score) +
                (0.10 * e.recency)
            ELSE
                (0.65 * COALESCE(e.similarity, 0)) +
                (0.35 * e.normalized_keyword_score)
        END
    )::REAL AS final_score
FROM eligible AS e
ORDER BY final_score DESC, e.encounter_date DESC NULLS LAST
LIMIT GREATEST(1, LEAST(COALESCE(p_top_k, 5), 20));
$$;

REVOKE ALL ON FUNCTION public.match_patient_history_hybrid(
    TEXT, VECTOR(384), TEXT, INT, REAL, TEXT, BOOLEAN
) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.match_patient_history_hybrid(
    TEXT, VECTOR(384), TEXT, INT, REAL, TEXT, BOOLEAN
) TO service_role;

NOTIFY pgrst, 'reload schema';
COMMIT;
